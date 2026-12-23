"""Tests for the in-app notification overlay widget and manager."""

from __future__ import annotations

import contextlib
import gc
import weakref

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QSize

from pytodo_qt.core.bar_palette import contrast_ratio
from pytodo_qt.gui.styles.themes import Theme, apply_theme, remove_dropdown_configurator
from pytodo_qt.gui.widgets.notification_overlay import (
    _MAX_HEIGHT,
    _MIN_HEIGHT,
    NotificationManager,
    NotificationOverlay,
)


class TestNotificationOverlayConstruction:
    """Overlay widget constructs with title, body, and timeout."""

    def test_title_and_body_stored(self, qtbot):
        overlay = NotificationOverlay("Focus Session Complete", "Time for a break!")
        qtbot.addWidget(overlay)
        assert overlay._title == "Focus Session Complete"
        assert overlay._body == "Time for a break!"

    def test_default_timeout_ms(self, qtbot):
        overlay = NotificationOverlay("t", "b")
        qtbot.addWidget(overlay)
        assert overlay._timeout_ms == 5000
        assert overlay._timeout_timer.isActive()

    def test_zero_timeout_means_no_auto_dismiss(self, qtbot):
        overlay = NotificationOverlay("t", "b", timeout_ms=0)
        qtbot.addWidget(overlay)
        assert overlay._timeout_timer.isActive() is False

    def test_top_level_window_flags(self, qtbot):
        """The overlay is a top-level tool window that stays on top and
        does not steal focus — otherwise it would interrupt the user's
        active keyboard session."""
        from PyQt6.QtCore import Qt

        overlay = NotificationOverlay("t", "b")
        qtbot.addWidget(overlay)
        flags = overlay.windowFlags()
        assert bool(flags & Qt.WindowType.FramelessWindowHint)
        assert bool(flags & Qt.WindowType.WindowStaysOnTopHint)
        assert bool(flags & Qt.WindowType.WindowDoesNotAcceptFocus)

    def test_shown_while_another_application_is_active(self, qtbot):
        """macOS hides a tool window while its application is inactive;
        a reminder must show while another application is in front."""
        from PyQt6.QtCore import Qt

        overlay = NotificationOverlay("t", "b")
        qtbot.addWidget(overlay)
        assert overlay.testAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)

    def test_not_dismissed_at_construction(self, qtbot):
        overlay = NotificationOverlay("t", "b")
        qtbot.addWidget(overlay)
        assert overlay._dismissing is False


class TestNotificationOverlayLogo:
    """Each banner shows the application's logo, so a banner floating
    over other windows says which application it belongs to."""

    def test_logo_is_shown(self, qtbot):
        overlay = NotificationOverlay("t", "b")
        qtbot.addWidget(overlay)
        pixmap = overlay._logo_label.pixmap()
        assert not pixmap.isNull()
        assert overlay._logo_label.size() == QSize(36, 36)

    def test_logo_sits_between_the_text_and_the_close_glyph(self, qtbot):
        overlay = NotificationOverlay("Title", "Body text")
        qtbot.addWidget(overlay)
        overlay.show()
        logo = overlay._logo_label.geometry()
        assert overlay._body_scroll.geometry().right() < logo.left()
        assert logo.right() < overlay._close_btn.geometry().left()

    def test_logo_is_vertically_centered(self, qtbot):
        overlay = NotificationOverlay("Title", "Body text")
        qtbot.addWidget(overlay)
        overlay.show()
        logo = overlay._logo_label.geometry()
        assert abs(logo.center().y() - overlay.rect().center().y()) <= 1

    def test_click_on_the_logo_counts_as_a_body_click(self, qtbot):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest

        overlay = NotificationOverlay("Title", "Body text")
        overlay.show()
        with qtbot.waitSignal(overlay.body_clicked, timeout=2000):
            QTest.mouseClick(
                overlay,
                Qt.MouseButton.LeftButton,
                pos=overlay._logo_label.geometry().center(),
            )


class TestNotificationOverlayTitle:
    """A title wider than the banner ends with an ellipsis instead of
    being cut at the edge."""

    LONG = "A very long task title that goes on and on well past the width of any banner"

    def test_short_title_is_shown_whole(self, qtbot):
        overlay = NotificationOverlay("Call mum", "Due at 15:00")
        qtbot.addWidget(overlay)
        overlay.show()
        assert overlay._title_label.displayed_text() == "Call mum"

    def test_long_title_ends_with_an_ellipsis(self, qtbot):
        overlay = NotificationOverlay(self.LONG, "Due at 15:00")
        qtbot.addWidget(overlay)
        overlay.show()
        shown = overlay._title_label.displayed_text()
        assert shown.endswith("\u2026")
        assert self.LONG.startswith(shown[:-1])

    def test_long_title_does_not_widen_the_banner_past_its_maximum(self, qtbot):
        overlay = NotificationOverlay(self.LONG, "Due at 15:00")
        qtbot.addWidget(overlay)
        overlay.show()
        assert overlay.width() <= overlay.maximumWidth()
        assert overlay._logo_label.geometry().right() < overlay._close_btn.geometry().left()

    def test_banner_grows_before_the_title_is_shortened(self, qtbot):
        # A title that fits within the maximum width is shown whole.
        title = "Submit the quarterly expense report"
        overlay = NotificationOverlay(title, "Due at 15:00")
        qtbot.addWidget(overlay)
        overlay.show()
        assert overlay._title_label.displayed_text() == title


class TestNotificationOverlayDismissal:
    """Dismissal path via close-glyph click and auto-dismiss timer."""

    def test_close_button_triggers_dismiss(self, qtbot):
        # Do NOT call qtbot.addWidget — this overlay self-destructs via
        # deleteLater() after the dismiss animation, and qtbot's teardown
        # would then call close() on an already-deleted C++ object.
        overlay = NotificationOverlay("t", "b")
        with qtbot.waitSignal(overlay.dismissed, timeout=2000):
            overlay._close_btn.click()
        assert overlay._dismissing is True

    def test_auto_dismiss_fires_on_timeout(self, qtbot):
        overlay = NotificationOverlay("t", "b", timeout_ms=50)
        with qtbot.waitSignal(overlay.dismissed, timeout=2000):
            pass  # timer should fire on its own
        assert overlay._dismissing is True

    def test_second_dismiss_is_a_noop(self, qtbot):
        overlay = NotificationOverlay("t", "b")
        qtbot.addWidget(overlay)
        overlay._start_dismiss("a test")
        # A second call must not restart the animation or re-emit.
        previous_anim = overlay._slide_anim
        overlay._start_dismiss("a test")
        assert overlay._slide_anim is previous_anim


class TestNotificationOverlayBodyClick:
    """Clicking the body area (not the close glyph) emits body_clicked
    and then dismisses."""

    def test_body_click_emits_and_dismisses(self, qtbot):
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QMouseEvent

        overlay = NotificationOverlay("t", "b")
        qtbot.addWidget(overlay)
        overlay.show()

        # Click on the left side of the widget (far from close glyph on
        # the right). We synthesize a press event at a point inside the
        # body region.
        press = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            overlay.rect().center().toPointF(),
            overlay.mapToGlobal(overlay.rect().center()).toPointF(),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )

        with qtbot.waitSignal(overlay.body_clicked, timeout=500):
            overlay.mousePressEvent(press)
        assert overlay._dismissing is True


class TestNotificationOverlayHoverPause:
    """The auto-dismiss timer pauses while the cursor is over the
    banner and resumes when the cursor leaves."""

    def test_enter_stops_timer_leave_restarts(self, qtbot):
        overlay = NotificationOverlay("t", "b", timeout_ms=5000)
        qtbot.addWidget(overlay)
        assert overlay._timeout_timer.isActive()

        overlay.enterEvent(None)
        assert overlay._timeout_timer.isActive() is False
        assert overlay._paused is True

        overlay.leaveEvent(None)
        assert overlay._timeout_timer.isActive() is True
        assert overlay._paused is False

    def test_leave_without_pause_does_nothing(self, qtbot):
        """If leaveEvent fires without a prior enterEvent (edge case
        during dismiss animation), the timer state is not mutated."""
        overlay = NotificationOverlay("t", "b", timeout_ms=5000)
        qtbot.addWidget(overlay)
        overlay._timeout_timer.stop()
        overlay.leaveEvent(None)
        assert overlay._timeout_timer.isActive() is False


class TestNotificationManagerQueueing:
    """Manager respects max_visible cap and promotes queued items as
    slots free up."""

    def test_first_banner_becomes_visible(self, qtbot):
        mgr = NotificationManager(max_visible=3)
        banner = mgr.show("a", "b", timeout_ms=0)
        assert banner is not None
        qtbot.addWidget(banner)
        assert mgr.visible_count == 1
        assert mgr.queued_count == 0

    def test_beyond_max_visible_goes_to_queue(self, qtbot):
        mgr = NotificationManager(max_visible=2)
        first = mgr.show("1", "one", timeout_ms=0)
        second = mgr.show("2", "two", timeout_ms=0)
        third = mgr.show("3", "three", timeout_ms=0)
        for b in (first, second):
            if b is not None:
                qtbot.addWidget(b)
        assert mgr.visible_count == 2
        assert mgr.queued_count == 1
        assert third is None

    def test_dismissal_promotes_from_queue(self, qtbot):
        mgr = NotificationManager(max_visible=1)
        first = mgr.show("1", "one", timeout_ms=0)
        _ = mgr.show("2", "two", timeout_ms=0)
        assert first is not None
        assert mgr.visible_count == 1
        assert mgr.queued_count == 1

        # Trigger dismissal and let the animation complete so the
        # `dismissed` signal reaches the manager's slot.
        with qtbot.waitSignal(first.dismissed, timeout=2000):
            first._start_dismiss("a test")

        assert mgr.queued_count == 0
        assert mgr.visible_count == 1
        # Clean up the promoted banner before the test ends.
        mgr.dismiss_all()
        qtbot.wait(50)

    def test_dismiss_all_clears_queue(self, qtbot):
        mgr = NotificationManager(max_visible=1)
        first = mgr.show("1", "one", timeout_ms=0)
        _ = mgr.show("2", "two", timeout_ms=0)
        assert first is not None
        assert mgr.queued_count == 1

        mgr.dismiss_all()
        assert mgr.queued_count == 0
        qtbot.wait(50)  # let the deleteLater cycles run


class TestNotificationManagerGeometry:
    """Position math places banners in the top-right corner of the
    primary screen, stacked downward with fixed spacing."""

    def test_first_slot_anchors_top_right(self, qtbot):
        del qtbot  # fixture only needed for the application singleton
        mgr = NotificationManager()
        size = QSize(360, 88)
        pos = mgr._slot_position(0, size)
        screen = mgr._primary_screen_geometry()
        assert pos.x() == screen.right() - size.width() - 16
        assert pos.y() == screen.top() + 16

    def test_second_slot_below_first(self, qtbot):
        del qtbot
        mgr = NotificationManager()
        size = QSize(360, 88)
        first = mgr._slot_position(0, size)
        second = mgr._slot_position(1, size)
        assert second.x() == first.x()
        # spacing constant is 10; banner height 88 → delta is 98
        assert second.y() - first.y() == 88 + 10

    def test_stacking_accounts_for_mixed_heights(self, qtbot):
        """When existing visible banners have different heights (because
        they sized to content), a new banner's slot position must walk
        through the actual heights of preceding banners — not assume a
        uniform height. Pre-fix this used `index * uniform_height`,
        which mis-stacks any two-different-size pair.
        """
        mgr = NotificationManager()
        # Build two visible banners with deliberately different heights.
        first = NotificationOverlay("short", "short body")
        qtbot.addWidget(first)
        second = NotificationOverlay("long", "long body " * 50)
        qtbot.addWidget(second)
        first.adjustSize()
        second.adjustSize()
        first.resize(first.width(), 88)
        second.resize(second.width(), 200)

        mgr._visible.append(first)
        mgr._visible.append(second)

        # A third banner's slot must be positioned below the cumulative
        # heights of the first two, not at index * uniform_height.
        third_size = QSize(360, 88)
        third_pos = mgr._slot_position(2, third_size)
        screen = mgr._primary_screen_geometry()
        # spacing constant = 10; cumulative = 88 + 10 + 200 + 10 = 308
        expected_y = screen.top() + 16 + 88 + 10 + 200 + 10
        assert third_pos.y() == expected_y


class TestNotificationOverlayBodySizing:
    """Banners size to content between _MIN_HEIGHT and _MAX_HEIGHT so
    long text doesn't clip — closes the second half of #43."""

    def test_minimum_height_preserved_for_short_body(self, qtbot):
        """Short body keeps the original 88 px visual baseline."""
        overlay = NotificationOverlay("Title", "short")
        qtbot.addWidget(overlay)
        overlay.adjustSize()
        assert overlay.height() >= _MIN_HEIGHT

    def test_long_body_grows_beyond_minimum(self, qtbot):
        """A multi-line body produces a banner taller than the minimum
        baseline so the content is visible. The pre-fix overlay used a
        fixed height of 88 px regardless of body length, which clipped
        anything past two wrapped lines."""
        long_body = (
            "Conference call with the engineering team to discuss the "
            "next sprint, the mobile roadmap, and how the new sync "
            "protocol changes affect downstream consumers across the "
            "release pipeline."
        )
        overlay = NotificationOverlay("Long-body banner", long_body)
        qtbot.addWidget(overlay)
        overlay.adjustSize()
        # Show is required for layout/font-metrics to resolve in some
        # offscreen QPA configurations.
        overlay.show()
        # On the offscreen QPA platform some Qt builds never emit an
        # expose event; the size is already resolved by adjustSize() so
        # the wait is best-effort.
        with contextlib.suppress(Exception):
            qtbot.waitExposed(overlay, timeout=1000)
        assert overlay.height() > _MIN_HEIGHT

    def test_height_capped_at_maximum(self, qtbot):
        """Pathologically long body still respects the maximum-height
        bound so a single banner can't take over the screen."""
        pathological_body = "very long word " * 500
        overlay = NotificationOverlay("Pathological body", pathological_body)
        qtbot.addWidget(overlay)
        overlay.adjustSize()
        overlay.show()
        with contextlib.suppress(Exception):
            qtbot.waitExposed(overlay, timeout=1000)
        assert overlay.height() <= _MAX_HEIGHT


class TestNotificationOverlayBodyScroll:
    """Body content past the maximum-growth cap scrolls inside the overlay's
    text area rather than clipping at the overlay edge — the second-half
    fidelity gap from the 2026-05-02 #28 gripe."""

    def test_short_body_does_not_show_scroll_bar(self, qtbot):
        """When the body fits inside the cap, the vertical scroll bar
        stays hidden so the overlay looks like a plain banner."""
        from PyQt6.QtCore import Qt

        overlay = NotificationOverlay("Title", "short body")
        qtbot.addWidget(overlay)
        overlay.adjustSize()
        overlay.show()
        with contextlib.suppress(Exception):
            qtbot.waitExposed(overlay, timeout=1000)
        bar = overlay._body_scroll.verticalScrollBar()
        # AsNeeded policy + content fits → bar is not visible. Use the
        # policy as the authoritative check; visibility may not have
        # propagated synchronously on every QPA backend.
        assert (
            overlay._body_scroll.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        # Belt-and-suspenders: when the inner label fits inside the
        # viewport, the scroll bar should not be active.
        assert bar.maximum() == 0

    def test_pathological_body_makes_label_taller_than_viewport(self, qtbot):
        """When the body cannot fit inside the cap, the inner label is
        sized to its natural full height and the scroll area's viewport
        is the smaller window onto it. Scroll bar becomes meaningful."""
        pathological_body = "very long word " * 500
        overlay = NotificationOverlay("Pathological body", pathological_body)
        qtbot.addWidget(overlay)
        overlay.adjustSize()
        overlay.show()
        with contextlib.suppress(Exception):
            qtbot.waitExposed(overlay, timeout=1000)
        viewport = overlay._body_scroll.viewport()
        assert viewport is not None
        assert overlay._body_label.height() > viewport.height()
        # Maximum > 0 means the user can scroll.
        assert overlay._body_scroll.verticalScrollBar().maximum() > 0

    def test_scroll_position_starts_at_top(self, qtbot):
        """The first word of the first line is what the user sees on
        arrival — no auto-scroll-to-bottom or partway-through anchoring."""
        pathological_body = "very long word " * 500
        overlay = NotificationOverlay("Pathological body", pathological_body)
        qtbot.addWidget(overlay)
        overlay.adjustSize()
        overlay.show()
        with contextlib.suppress(Exception):
            qtbot.waitExposed(overlay, timeout=1000)
        assert overlay._body_scroll.verticalScrollBar().value() == 0

    def test_body_click_on_scroll_area_still_dismisses(self, qtbot):
        """Pre-wrap, body clicks on the bare QLabel cascaded up to the
        overlay's mousePressEvent (the label has WA_TransparentForMouseEvents).
        Post-wrap, the QScrollArea swallows those clicks; the overlay
        re-emits them via _BodyScrollArea.body_clicked so dismissal still
        fires when the user clicks the body."""
        overlay = NotificationOverlay("t", "b")
        with qtbot.waitSignal(overlay.dismissed, timeout=2000):
            overlay._body_scroll.body_clicked.emit()
        assert overlay._dismissing is True

    def test_body_label_top_left_aligned(self, qtbot):
        """Top-left alignment guarantees that short-body banners (where
        the label is shorter than the viewport) place the first line at
        the top of the visible area, not vertically centered."""
        from PyQt6.QtCore import Qt

        overlay = NotificationOverlay("t", "short")
        qtbot.addWidget(overlay)
        alignment = overlay._body_label.alignment()
        assert bool(alignment & Qt.AlignmentFlag.AlignTop)
        assert bool(alignment & Qt.AlignmentFlag.AlignLeft)


class TestNotificationManagerDismissAllRace:
    """Regression: ``dismiss_all`` on a stack of multiple banners must drive
    every banner all the way through ``_finalize_dismiss``. Pre-fix, the
    first banner's dismiss completion fired the manager's ``_on_dismissed``
    → ``_reflow``, which called ``slide_to`` on still-dismissing siblings.
    The new ``slide_to`` animations replaced the dismiss-animation
    references on ``_slide_anim``; without a QObject parent on the
    animation those references were the only thing keeping the dismiss
    animations alive, so they were GC'd and ``_finalize_dismiss`` never
    ran. The siblings stayed on screen indefinitely with
    ``_dismissing=True`` blocking every close path. Reproducible with
    mixed-height bodies via the manual harness scenario 8.
    """

    def test_dismiss_all_finishes_for_every_banner_with_mixed_heights(self, qtbot):
        mgr = NotificationManager(max_visible=3)
        b1 = mgr.show("short", "short body", timeout_ms=0)
        b2 = mgr.show("medium", "medium body " * 30, timeout_ms=0)
        b3 = mgr.show("long", "long body " * 200, timeout_ms=0)
        assert b1 is not None and b2 is not None and b3 is not None
        assert mgr.visible_count == 3

        mgr.dismiss_all()
        # All three dismiss animations must complete and finalize. Wait
        # comfortably past the animation duration (240 ms) plus event-
        # loop slack so the assertion fails clearly if any banner gets
        # stranded mid-dismiss.
        qtbot.waitUntil(lambda: mgr.visible_count == 0, timeout=3000)
        assert mgr.visible_count == 0

    def test_reflow_skips_dismissing_siblings(self, qtbot):
        """Direct unit-level assertion that ``_reflow`` does not call
        ``slide_to`` on banners whose ``_dismissing`` flag is set. Guards
        against a future refactor that drops the survivor filter and
        reintroduces the GC race even with parented animations."""
        mgr = NotificationManager(max_visible=3)
        first = NotificationOverlay("a", "first")
        second = NotificationOverlay("b", "second")
        qtbot.addWidget(first)
        qtbot.addWidget(second)
        mgr._visible.extend([first, second])

        # Mark `first` as mid-dismiss and capture each banner's pre-reflow
        # position; reflow must move neither.
        first._dismissing = True
        original_first_pos = first.pos()
        original_second_pos = second.pos()

        mgr._reflow()

        # `first` is dismissing → reflow skipped it, no slide_to spawned.
        # `second` is the only survivor; it gets slid to slot 0 (the
        # top-right anchor), which differs from its current (0, 0)
        # default position, so a slide_to animation is created.
        assert first.pos() == original_first_pos
        # `second` may have begun animating; we assert that its
        # ``_slide_anim`` is now a fresh QPropertyAnimation pointed at
        # slot 0, not whatever it had before.
        slot_zero = mgr._slot_position(0, second.size())
        # The animation may not have started painting yet at end-value;
        # accept either the start or the eventual end of the animation.
        assert second._slide_anim is not None
        assert second._slide_anim.endValue() == slot_zero
        del original_second_pos  # unused beyond capture-for-clarity


@pytest.fixture(params=[Theme.LIGHT, Theme.DARK], ids=["light", "dark"])
def themed(request, qapp):
    """The application in one of its themes, and as it was afterward."""
    sheet, palette = qapp.styleSheet(), qapp.palette()
    apply_theme(qapp, request.param)
    yield request.param
    remove_dropdown_configurator(qapp)
    qapp.setStyleSheet(sheet)
    qapp.setPalette(palette)


@pytest.fixture(autouse=True)
def _clean_manager_shutdown(qtbot):
    """Make sure no overlays leak between tests — `deleteLater` runs
    on the next event loop spin, so force one."""
    yield
    qtbot.wait(10)


class TestNotificationOverlayActions:
    """A banner about one task carries its buttons (#60): pressed, one
    says which action it is and the banner leaves."""

    ACTIONS = (("done", "Done"), ("snooze", "Snooze"), ("join", "Join"))

    def test_a_banner_without_actions_has_no_buttons(self, qtbot):
        overlay = NotificationOverlay("t", "b")
        qtbot.addWidget(overlay)
        assert overlay._action_buttons == []

    def test_the_buttons_are_the_actions_in_order(self, qtbot):
        overlay = NotificationOverlay("t", "b", timeout_ms=0, actions=self.ACTIONS)
        qtbot.addWidget(overlay)
        assert [button.text() for button in overlay._action_buttons] == ["Done", "Snooze", "Join"]
        assert [button.accessibleName() for button in overlay._action_buttons] == [
            "Done",
            "Snooze",
            "Join",
        ]

    def test_a_button_says_its_action_and_the_banner_leaves(self, qtbot):
        overlay = NotificationOverlay("t", "b", timeout_ms=0, actions=self.ACTIONS)
        qtbot.addWidget(overlay)
        overlay.show()
        with qtbot.waitSignal(overlay.action_pressed, timeout=500) as signal:
            overlay._action_buttons[1].click()
        assert signal.args == ["snooze"]
        assert overlay._dismissing is True

    def test_a_banner_already_leaving_says_nothing_more(self, qtbot):
        overlay = NotificationOverlay("t", "b", timeout_ms=0, actions=self.ACTIONS)
        qtbot.addWidget(overlay)
        pressed = []
        overlay.action_pressed.connect(pressed.append)
        overlay._start_dismiss("a test")
        overlay._action_buttons[0].click()
        assert pressed == []

    @pytest.mark.parametrize(
        "body",
        ["Due at 14:30 · in 15 min", "Snoozed · due at 14:30\nsecond line\nthird line"],
    )
    def test_the_buttons_fit_under_the_whole_text(self, qtbot, body):
        overlay = NotificationOverlay("Call the bank", body, timeout_ms=0, actions=self.ACTIONS)
        qtbot.addWidget(overlay)
        overlay.adjustSize()
        overlay.show()
        qtbot.wait(10)
        assert overlay.height() <= _MAX_HEIGHT
        # The text is shown whole, without a scroll bar, above the row.
        assert overlay._body_scroll.viewport().height() >= overlay._body_label.sizeHint().height()
        assert not overlay._body_scroll.verticalScrollBar().isVisible()
        text_bottom = overlay._body_scroll.geometry().bottom()
        for button in overlay._action_buttons:
            assert overlay.rect().contains(button.geometry())
            assert button.geometry().top() > text_bottom
        # Side by side, apart: none overlaps the next.
        buttons = overlay._action_buttons
        for left, right in zip(buttons, buttons[1:], strict=False):
            assert left.geometry().right() < right.geometry().left()


class TestLettingABannerGo:
    """The close mark says that a person closed the banner; a timeout and
    a withdrawal do not (#131)."""

    FOUR = (("done", "Done"), ("snooze", "Snooze"), ("join", "Join"), ("dismiss", "Dismiss"))

    def test_only_the_close_mark_says_closed(self, qtbot):
        for leave, expected in (
            (lambda o: (o._close_btn.click(), o._close_btn.click()), [True]),
            (lambda o: o._start_dismiss("its timeout"), []),
            (lambda o: o._action_buttons[1].click(), []),
        ):
            overlay = NotificationOverlay("t", "b", timeout_ms=0, actions=self.FOUR)
            qtbot.addWidget(overlay)
            closed: list[bool] = []
            overlay.closed.connect(lambda closed=closed: closed.append(True))
            leave(overlay)
            assert closed == expected

    def test_the_manager_passes_it_on(self, qtbot):
        mgr = NotificationManager(max_visible=1)
        closed: list[str] = []
        first = mgr.show("1", "one", timeout_ms=0, on_close=lambda: closed.append("1"))
        mgr.show("2", "two", timeout_ms=0, on_close=lambda: closed.append("2"))
        assert first is not None
        with qtbot.waitSignal(first.dismissed, timeout=2000):
            first._close_btn.click()
        (promoted,) = mgr._visible
        promoted._close_btn.click()
        assert closed == ["1", "2"]
        mgr.dismiss_all()
        qtbot.wait(50)

    def test_three_buttons_take_one_row_and_four_take_two(self, qtbot, themed):
        for names, rows in ((("done", "snooze", "dismiss"), 1), (None, 2)):
            actions = [a for a in self.FOUR if names is None or a[0] in names]
            overlay = NotificationOverlay(
                "Stand-up", "Starts at 14:30 \u00b7 in 15 min", timeout_ms=0, actions=actions
            )
            qtbot.addWidget(overlay)
            overlay.adjustSize()
            overlay.show()
            qtbot.wait(10)
            buttons = overlay._action_buttons
            places = [button.geometry() for button in buttons]
            # Where a platform's font makes three too wide, they take two
            # rows as well.
            needed = sum(b.sizeHint().width() for b in buttons) + 8 * (len(buttons) - 1)
            assert len({place.top() for place in places}) == (rows if needed <= 388 else 2)
            assert overlay.height() <= _MAX_HEIGHT
            assert not overlay._body_scroll.verticalScrollBar().isVisible()
            for button, place in zip(buttons, places, strict=True):
                assert overlay.rect().contains(place)
                assert button.width() >= button.sizeHint().width()
            for i, place in enumerate(places):
                assert not any(place.intersects(other) for other in places[i + 1 :])

    def test_the_close_mark_can_be_hit_and_seen(self, qtbot, themed):
        """At least 24 px (WCAG 2.5.8), and 4.5:1 on the banner."""
        from PyQt6.QtGui import QPalette

        overlay = NotificationOverlay("t", "b", timeout_ms=0, actions=self.FOUR)
        qtbot.addWidget(overlay)
        overlay.show()
        qtbot.wait(10)
        assert min(overlay._close_btn.width(), overlay._close_btn.height()) >= 24
        assert overlay._close_btn.accessibleName() == "Close"
        palette = overlay.palette()
        ink = palette.color(QPalette.ColorRole.PlaceholderText).name()
        ground = palette.color(QPalette.ColorRole.Window).name()
        assert contrast_ratio(ink, ground) >= 4.5


class TestNotificationManagerActions:
    """The manager connects a banner's buttons and text to the callers'
    callbacks, also for a banner that waited in the queue, and takes
    banners away by their tag."""

    def test_the_callbacks_are_connected(self, qtbot):
        mgr = NotificationManager(max_visible=3)
        pressed: list[str] = []
        clicked: list[bool] = []
        banner = mgr.show(
            "t",
            "b",
            timeout_ms=0,
            actions=(("done", "Done"),),
            on_action=pressed.append,
            on_click=lambda: clicked.append(True),
            tag="task-1",
        )
        assert banner is not None
        banner._action_buttons[0].click()
        banner.body_clicked.emit()
        assert pressed == ["done"]
        assert clicked == [True]
        mgr.dismiss_all()
        qtbot.wait(50)

    def test_a_queued_banner_keeps_its_buttons_and_callbacks(self, qtbot):
        mgr = NotificationManager(max_visible=1)
        pressed: list[str] = []
        first = mgr.show("1", "one", timeout_ms=0)
        assert (
            mgr.show(
                "2", "two", timeout_ms=0, actions=(("snooze", "Snooze"),), on_action=pressed.append
            )
            is None
        )
        assert first is not None
        with qtbot.waitSignal(first.dismissed, timeout=2000):
            first._start_dismiss("a test")
        (promoted,) = mgr._visible
        assert [b.text() for b in promoted._action_buttons] == ["Snooze"]
        promoted._action_buttons[0].click()
        assert pressed == ["snooze"]
        mgr.dismiss_all()
        qtbot.wait(50)

    def test_dismiss_tagged_takes_away_that_banner_only_and_its_queued_twin(self, qtbot):
        mgr = NotificationManager(max_visible=2)
        one = mgr.show("1", "one", timeout_ms=0, tag="task-1")
        two = mgr.show("2", "two", timeout_ms=0, tag="task-2")
        mgr.show("3", "three", timeout_ms=0, tag="task-1")
        assert one is not None and two is not None
        assert mgr.queued_count == 1
        mgr.dismiss_tagged("task-1")
        assert one._dismissing is True
        assert two._dismissing is False
        assert mgr.queued_count == 0
        mgr.dismiss_all()
        qtbot.wait(50)


class TestOneClickIsOneOpen:
    """A click on a banner is reported once, wherever on the banner it
    lands: on the body text it used to reach the banner a second time,
    and the task was opened twice."""

    def _clicks(self, qtbot, target_of) -> int:
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest

        overlay = NotificationOverlay("Call the bank", "Due at 14:30 · in 15 min", timeout_ms=0)
        overlay.show()
        clicks: list[bool] = []
        overlay.body_clicked.connect(lambda: clicks.append(True))
        QTest.mouseClick(target_of(overlay), Qt.MouseButton.LeftButton)
        qtbot.wait(10)
        return len(clicks)

    def test_on_the_body_text(self, qtbot):
        assert self._clicks(qtbot, lambda o: o._body_scroll.viewport()) == 1

    def test_on_the_title(self, qtbot):
        assert self._clicks(qtbot, lambda o: o._title_label) == 1


class TestTheBannerLog:
    """Each banner says in the log when it is shown and what closed it, so
    that a banner gone from the screen can be accounted for."""

    LOGGER = "pytodo_qt.gui.widgets.notification_overlay"
    ACTIONS = (("done", "Done"), ("snooze", "Snooze"))

    def _shown(self, qtbot, caplog, **kwargs) -> NotificationOverlay:
        import logging

        caplog.set_level(logging.INFO, logger=self.LOGGER)
        overlay = NotificationOverlay("Call the bank", "Due at 14:30", **kwargs)
        overlay.show()
        qtbot.wait(10)
        return overlay

    @pytest.mark.parametrize(
        ("kwargs", "lifetime"),
        [
            ({"timeout_ms": 0, "actions": ACTIONS}, "buttons Done, Snooze; stays until acted on"),
            ({"timeout_ms": 10_000}, "leaves after 10 s"),
            ({"timeout_ms": 0}, "stays until closed"),
        ],
    )
    def test_the_showing(self, qtbot, caplog, kwargs, lifetime):
        overlay = self._shown(qtbot, caplog, **kwargs)
        assert f'Banner {overlay.number} shown: "Call the bank"; {lifetime}' in caplog.text
        overlay._start_dismiss("a test")
        qtbot.wait(400)

    def test_banners_have_numbers_of_their_own(self, qtbot, caplog):
        first = self._shown(qtbot, caplog)
        second = self._shown(qtbot, caplog)
        assert second.number == first.number + 1
        for overlay in (first, second):
            overlay._start_dismiss("a test")
        qtbot.wait(400)

    @pytest.mark.parametrize(
        ("close", "reason"),
        [
            (lambda o: o._close_btn.click(), "its close mark"),
            (lambda o: o._action_buttons[0].click(), "its Done button"),
            (lambda o: o._action_buttons[1].click(), "its Snooze button"),
            (lambda o: o._body_scroll.body_clicked.emit(), "a click on its text"),
        ],
    )
    def test_what_closed_it(self, qtbot, caplog, close, reason):
        overlay = self._shown(qtbot, caplog, timeout_ms=0, actions=self.ACTIONS)
        with qtbot.waitSignal(overlay.dismissed, timeout=2000):
            close(overlay)
        assert f'Banner {overlay.number} closed by {reason}: "Call the bank"' in caplog.text

    def test_closed_by_its_timeout(self, qtbot, caplog):
        import logging

        # Not shown: a pointer over a shown banner holds its timeout.
        caplog.set_level(logging.INFO, logger=self.LOGGER)
        overlay = NotificationOverlay("Call the bank", "Due at 14:30", timeout_ms=50)
        with qtbot.waitSignal(overlay.dismissed, timeout=2000):
            pass
        assert f"Banner {overlay.number} closed by its timeout" in caplog.text

    def test_closed_by_a_click_on_its_title(self, qtbot, caplog):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest

        overlay = self._shown(qtbot, caplog, timeout_ms=0)
        with qtbot.waitSignal(overlay.dismissed, timeout=2000):
            QTest.mouseClick(overlay._title_label, Qt.MouseButton.LeftButton)
        assert f"Banner {overlay.number} closed by a click on its text" in caplog.text

    def test_withdrawn_and_cleared(self, qtbot, caplog):
        import logging

        caplog.set_level(logging.INFO, logger=self.LOGGER)
        mgr = NotificationManager(max_visible=3)
        one = mgr.show("one", "b", timeout_ms=0, tag="task-1")
        two = mgr.show("two", "b", timeout_ms=0, tag="task-2")
        assert one is not None and two is not None
        mgr.dismiss_tagged("task-1")
        mgr.dismiss_all()
        qtbot.waitUntil(lambda: mgr.visible_count == 0, timeout=3000)
        assert f'Banner {one.number} closed by being withdrawn: "one"' in caplog.text
        assert f'Banner {two.number} closed by all banners being cleared: "two"' in caplog.text

    def test_a_queued_banner(self, qtbot, caplog):
        import logging

        caplog.set_level(logging.INFO, logger=self.LOGGER)
        mgr = NotificationManager(max_visible=1)
        mgr.show("one", "b", timeout_ms=0)
        assert mgr.show("two", "b", timeout_ms=0) is None
        assert 'Banner queued behind the 1 shown: "two"' in caplog.text
        mgr.dismiss_all()
        qtbot.waitUntil(lambda: mgr.visible_count == 0, timeout=3000)

    def test_hidden_while_still_open(self, qtbot, caplog):
        overlay = self._shown(qtbot, caplog, timeout_ms=0)
        qtbot.addWidget(overlay)
        overlay.hide()
        assert f'Banner {overlay.number} hidden while still open: "Call the bank"' in caplog.text

    def test_a_closed_banner_is_not_said_to_be_hidden_while_open(self, qtbot, caplog):
        overlay = self._shown(qtbot, caplog, timeout_ms=0)
        with qtbot.waitSignal(overlay.dismissed, timeout=2000):
            overlay._close_btn.click()
        assert "hidden while still open" not in caplog.text


class TestOnlyQtDestroysABanner:
    """The garbage collector may run while an event is delivered to a part
    of a banner; a banner freed at that moment crashes the application
    (#185)."""

    def test_an_open_banner_outlives_its_last_reference(self, qtbot):
        overlay = NotificationOverlay("t", "b", timeout_ms=0)
        reference = weakref.ref(overlay)
        del overlay
        gc.collect()
        kept = reference()
        assert kept is not None
        assert not sip.isdeleted(kept)
        qtbot.addWidget(kept)

    def test_a_closed_banner_is_there_until_qt_deletes_it(self, qtbot):
        mgr = NotificationManager()
        banner = mgr.show("t", "b", timeout_ms=0)
        assert banner is not None
        banner._dismissing = True
        banner._finalize_dismiss()
        assert mgr.visible_count == 0
        reference = weakref.ref(banner)
        del banner
        gc.collect()
        kept = reference()
        assert kept is not None
        assert not sip.isdeleted(kept)

        qtbot.wait(20)
        assert sip.isdeleted(kept)
        del kept
        gc.collect()
        assert reference() is None
