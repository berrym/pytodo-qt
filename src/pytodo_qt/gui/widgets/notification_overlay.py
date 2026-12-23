"""In-app notification overlay: frameless banner widgets stacked vertically
in the top-right of the primary screen.

Provides cross-platform notification rendering without depending on OS
notification centers. Each `NotificationOverlay` is an independent
top-level window painted directly by the application, so the banner
renders identically on macOS, Linux, and Windows without permission
prompts, bundle-identity constraints, or distribution signing.

`NotificationManager` owns the placement math, the visible-count cap,
and the overflow queue. It is idempotent against main-window hide/show
cycles because each overlay is its own top-level window with the
WindowStaysOnTopHint flag.

Public API is minimal: `NotificationManager.show(title, body, timeout)`
enqueues or displays a banner; the manager handles the rest.
"""

from __future__ import annotations

import itertools
import logging
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from PyQt6 import sip
from PyQt6.QtCore import (
    QEasingCurve,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..macos_window import show_on_every_space, window_number
from .elided_label import ElidedLabel

_log = logging.getLogger(__name__)

# Each banner's number in the log, so that its lines can be told apart
# from those of the other banners on screen.
_banner_numbers = itertools.count(1)

_MIN_WIDTH = 360
_MAX_WIDTH = 420
# Banners size to content within these bounds. _MIN_HEIGHT preserves the
# visual baseline that short single-line bodies always landed at; _MAX_HEIGHT
# caps growth so a pathologically long body can't take over the screen.
# Bodies past the cap are scrollable inside the body's QScrollArea wrap
# rather than clipped — short and medium bodies render in a fully-expanded
# banner with no scroll bar; only pathological lengths trigger one.
_MIN_HEIGHT = 88
_MAX_HEIGHT = 240
_HORIZONTAL_MARGIN = 16
_TOP_MARGIN = 16
_STACK_SPACING = 10
_CORNER_RADIUS = 10
_ANIMATION_DURATION_MS = 240
_DEFAULT_TIMEOUT_MS = 5000
_MAX_VISIBLE_DEFAULT = 4
# The application's logo, shown in each banner. A banner floats above
# whatever is on screen, often with the main window hidden, so it has
# to say which application it belongs to.
_LOGO_SIZE = 36
# The close mark's side: the least target of WCAG 2.5.8.
_CLOSE_SIZE = 24
# The banner's margins beside its content, and beside its buttons.
_MARGIN_LEFT = 16
_MARGIN_RIGHT = 10
_BUTTONS_MARGIN_RIGHT = 6
_BUTTON_SPACING = 8
_LOGO_PATH = Path(__file__).parent.parent / "icons" / "pytodo-qt-256.png"


class _BodyScrollArea(QScrollArea):
    """QScrollArea that delegates ``sizeHint`` and ``heightForWidth`` to its
    wrapped widget so the parent layout grows to fit body content naturally,
    capped only by the overlay's overall ``_MAX_HEIGHT``. Past the cap, the
    vertical scroll bar appears and the body scrolls inside the area rather
    than clipping at the overlay edge.

    Re-emits left mouse presses on the viewport as ``body_clicked`` so the
    overlay's existing click-to-dismiss behavior survives the wrap — the
    inner ``QLabel`` carries ``WA_TransparentForMouseEvents`` and clicks fall
    through the viewport to this widget instead of bubbling to the overlay.
    """

    body_clicked = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        viewport = self.viewport()
        if viewport is not None:
            viewport.setAutoFillBackground(False)
        self.setStyleSheet("QScrollArea { background: transparent; border: 0; }")
        sp = self.sizePolicy()
        sp.setHorizontalPolicy(QSizePolicy.Policy.Expanding)
        sp.setVerticalPolicy(QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def sizeHint(self) -> QSize:  # noqa: N802
        widget = self.widget()
        if widget is None:
            return super().sizeHint()
        return widget.sizeHint()

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        # Allow the layout to shrink the area below the inner widget's natural
        # height so the overall overlay can hit ``_MAX_HEIGHT``; the scroll
        # bar exposes the rest of the body once that happens.
        return QSize(0, 0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        widget = self.widget()
        return widget is not None and widget.hasHeightForWidth()

    def heightForWidth(self, a0: int) -> int:  # noqa: N802
        widget = self.widget()
        if widget is None or not widget.hasHeightForWidth():
            return super().heightForWidth(a0)
        # Reserve scroll-bar width unconditionally — over-allocates a few
        # pixels of vertical space when no bar appears, which is preferable
        # to under-allocating and clipping the last line.
        bar = self.verticalScrollBar()
        bar_width = bar.sizeHint().width() if bar is not None else 0
        return widget.heightForWidth(max(0, a0 - bar_width))

    def mousePressEvent(self, a0) -> None:  # noqa: N802
        if a0 is not None and a0.button() == Qt.MouseButton.LeftButton:
            self.body_clicked.emit()
            # The press is the banner's click: accepted here, it is not
            # passed on to the banner to be counted a second time.
            a0.accept()
            return
        super().mousePressEvent(a0)


class NotificationOverlay(QWidget):
    """Frameless banner window for a single notification.

    Renders a rounded-rectangle panel containing a bold title line, a
    body paragraph, and a close glyph in the corner. The widget is a
    top-level tool window so it floats above the application's own
    windows and remains visible when the main window is minimized or
    hidden to the system tray.

    Signals
    -------
    body_clicked : emitted when the user clicks anywhere on the body
        area (not on the close glyph). Consumers use this to route to
        an action (e.g. open a task detail).
    dismissed : emitted when the user clicks the close glyph OR when
        the auto-dismiss timer elapses. Either path triggers the
        slide-out animation and destruction.
    closed : emitted when the close glyph is clicked, before
        ``dismissed``: a person let the banner go.
    action_pressed : emitted with an action's id when one of the
        banner's buttons is pressed (``actions``: (id, label) pairs, in
        order); the banner then leaves. A banner with buttons is one a
        person acts on, and is usually given no timeout.
    """

    body_clicked = pyqtSignal()
    dismissed = pyqtSignal()
    closed = pyqtSignal()
    action_pressed = pyqtSignal(str)

    def __init__(
        self,
        title: str,
        body: str,
        *,
        timeout_ms: int = _DEFAULT_TIMEOUT_MS,
        actions: Sequence[tuple[str, str]] = (),
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        # macOS hides a tool window while its application is not the
        # active one: a banner shown while another application is in
        # front would appear only once the window is clicked.
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        # Size to content between min and max so long bodies don't clip;
        # short bodies still settle at the original 88 px visual baseline.
        self.setMinimumHeight(_MIN_HEIGHT)
        self.setMaximumHeight(_MAX_HEIGHT)
        self.setMinimumWidth(_MIN_WIDTH)
        self.setMaximumWidth(_MAX_WIDTH)

        self.number = next(_banner_numbers)
        self._title = title
        self._body = body
        self._actions = tuple(actions)
        self._dismissing = False
        self._paused = False

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 90))
        self.setGraphicsEffect(shadow)

        self._build_layout()

        self._timeout_timer = QTimer(self)
        self._timeout_timer.setSingleShot(True)
        self._timeout_timer.timeout.connect(lambda: self._start_dismiss("its timeout"))
        if timeout_ms > 0:
            self._timeout_timer.start(timeout_ms)
        self._timeout_ms = timeout_ms

        self._slide_anim: QPropertyAnimation | None = None

        # Qt alone destroys a banner, in ``deleteLater``. Owned by Python,
        # one that nothing refers to any longer is freed whenever the
        # garbage collector runs, which can be while an event is on its
        # way to one of its parts: the application then crashes (#185).
        # Its own owner, not None: with None the banner would stay on
        # screen without the Python object that closes it.
        sip.transferto(self, self)

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------

    def _build_layout(self) -> None:
        # The text, the logo and the close glyph side by side; under
        # them, the whole width of the banner, the action buttons.
        frame = QVBoxLayout(self)
        frame.setContentsMargins(_MARGIN_LEFT, 12, _MARGIN_RIGHT, 12)
        frame.setSpacing(8)
        outer = QHBoxLayout()
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        frame.addLayout(outer)

        text_column = QVBoxLayout()
        text_column.setContentsMargins(0, 0, 0, 0)
        text_column.setSpacing(3)

        title_label = ElidedLabel(self._title)
        title_font = QFont()
        title_font.setBold(True)
        title_font.setPointSize(title_font.pointSize() + 1)
        title_label.setFont(title_font)
        title_label.setStyleSheet("color: palette(window-text);")
        title_label.setWordWrap(False)
        title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        body_label = QLabel(self._body)
        body_label.setStyleSheet("color: palette(window-text); background: transparent;")
        body_label.setWordWrap(True)
        body_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        body_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        body_scroll = _BodyScrollArea(self)
        body_scroll.setWidget(body_label)
        body_scroll.body_clicked.connect(self._on_body_area_clicked)

        text_column.addWidget(title_label)
        text_column.addWidget(body_scroll, 1)
        outer.addLayout(text_column, 1)

        # The actions under the rest: buttons as the rest of the
        # application draws them, in one row where the widest banner has
        # room for it, and otherwise in rows of two.
        self._action_buttons: list[QPushButton] = []
        if self._actions:
            for action_id, label in self._actions:
                button = QPushButton(label, self)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setAccessibleName(label)
                button.clicked.connect(lambda _=False, a=action_id: self._on_action(a))
                self._action_buttons.append(button)
            rows = QGridLayout()
            rows.setContentsMargins(0, 0, _BUTTONS_MARGIN_RIGHT, 0)
            rows.setSpacing(_BUTTON_SPACING)
            columns = self._button_columns()
            for i, button in enumerate(self._action_buttons):
                rows.addWidget(button, i // columns, i % columns)
            frame.addLayout(rows)

        logo_label = QLabel(self)
        logo_label.setFixedSize(_LOGO_SIZE, _LOGO_SIZE)
        logo_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        logo = QIcon(str(_LOGO_PATH)).pixmap(
            QSize(_LOGO_SIZE, _LOGO_SIZE), self.devicePixelRatioF()
        )
        if logo.isNull():
            logo_label.hide()
        else:
            logo_label.setPixmap(logo)
            outer.addWidget(logo_label, 0, Qt.AlignmentFlag.AlignVCenter)

        close_btn = QPushButton("\u2715", self)
        close_btn.setFlat(True)
        close_btn.setFixedSize(_CLOSE_SIZE, _CLOSE_SIZE)
        close_btn.setAccessibleName(self.tr("Close"))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        # The application stylesheet gives every QPushButton a filled
        # background, padding and a minimum width, and stylesheet sizes
        # take precedence over setFixedSize. Reset them so the glyph
        # stays a bare mark and the text keeps the banner's width.
        close_btn.setStyleSheet(
            "QPushButton { border: none; background: transparent; padding: 0;"
            f" min-width: {_CLOSE_SIZE}px; max-width: {_CLOSE_SIZE}px;"
            f" min-height: {_CLOSE_SIZE}px; max-height: {_CLOSE_SIZE}px;"
            " color: palette(placeholder-text); font-size: 14px; }"
            "QPushButton:hover { background: transparent; color: palette(window-text); }"
        )
        close_btn.clicked.connect(self._on_close_mark)

        close_column = QVBoxLayout()
        close_column.setContentsMargins(0, 0, 0, 0)
        close_column.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignTop)
        close_column.addStretch(1)
        outer.addLayout(close_column)

        self._close_btn = close_btn
        self._title_label = title_label
        self._logo_label = logo_label
        self._body_label = body_label
        self._body_scroll = body_scroll

    def _button_columns(self) -> int:
        """How many of the buttons stand side by side."""
        count = len(self._action_buttons)
        needed = (count - 1) * _BUTTON_SPACING
        for button in self._action_buttons:
            button.ensurePolished()
            needed += button.sizeHint().width()
        room = _MAX_WIDTH - _MARGIN_LEFT - _MARGIN_RIGHT - _BUTTONS_MARGIN_RIGHT
        return count if needed <= room else 2

    def _on_close_mark(self) -> None:
        if self._dismissing:
            return
        self.closed.emit()
        self._start_dismiss("its close mark")

    def _on_action(self, action_id: str) -> None:
        if self._dismissing:
            return
        self.action_pressed.emit(action_id)
        label = dict(self._actions).get(action_id, action_id)
        self._start_dismiss(f"its {label} button")

    def _on_body_area_clicked(self) -> None:
        # Body-click semantic preserved across the QScrollArea wrap: the
        # scroll area swallows clicks that the bare QLabel previously let
        # bubble up to the overlay's mousePressEvent. Re-emit and dismiss.
        if self._dismissing:
            return
        self.body_clicked.emit()
        self._start_dismiss("a click on its text")

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------

    def paintEvent(self, a0) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(0, 0, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(
            float(rect.x()),
            float(rect.y()),
            float(rect.width()),
            float(rect.height()),
            _CORNER_RADIUS,
            _CORNER_RADIUS,
        )
        fill = self.palette().window().color()
        painter.fillPath(path, fill)
        border = self.palette().mid().color()
        pen = QPen(border)
        pen.setWidth(1)
        painter.setPen(pen)
        painter.drawPath(path)

    # ------------------------------------------------------------------
    # Interaction
    # ------------------------------------------------------------------

    def mousePressEvent(self, a0) -> None:  # noqa: N802
        if a0 is None:
            return
        if a0.button() != Qt.MouseButton.LeftButton:
            return
        if self._dismissing:
            return
        if self._close_btn.geometry().contains(a0.pos()):
            return
        self.body_clicked.emit()
        self._start_dismiss("a click on its text")

    def showEvent(self, a0) -> None:  # noqa: N802
        # Before the window is ordered in: macOS admits a panel to another
        # application's full-screen Space only if it does not activate its
        # application, and keeps it in view on a Space entered later only
        # if it belongs to every Space (#128). A click on it then leaves
        # pytodo-qt where it was; Open brings the main window forward
        # itself.
        show_on_every_space(self)
        super().showEvent(a0)
        number = window_number(self)
        _log.info(
            'Banner %d shown%s: "%s"; %s',
            self.number,
            "" if number is None else f" (window {number})",
            self._title,
            self._lifetime(),
        )

    def hideEvent(self, a0) -> None:  # noqa: N802
        # A banner leaves through _start_dismiss, which says why. One hidden
        # any other way, by the window system or by a caller, is noted:
        # it is gone from the screen while it is still one of the banners.
        if not self._dismissing:
            _log.info(
                'Banner %d hidden while still open%s: "%s"',
                self.number,
                " (by the window system)" if a0 is not None and a0.spontaneous() else "",
                self._title,
            )
        super().hideEvent(a0)

    def _lifetime(self) -> str:
        """How the banner is to leave, for the log."""
        if self._actions:
            buttons = ", ".join(label for _, label in self._actions)
            return f"buttons {buttons}; stays until acted on"
        if self._timeout_ms > 0:
            return f"leaves after {self._timeout_ms / 1000:g} s"
        return "stays until closed"

    def enterEvent(self, event) -> None:  # noqa: N802
        # Pause auto-dismiss while the cursor hovers — the user is
        # presumably reading. Timer restarts on leave.
        if self._timeout_timer.isActive():
            self._timeout_timer.stop()
            self._paused = True

    def leaveEvent(self, a0) -> None:  # noqa: N802
        if self._paused and not self._dismissing and self._timeout_ms > 0:
            self._timeout_timer.start(self._timeout_ms)
        self._paused = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def slide_in(self, target: QPoint) -> None:
        """Animate from off-screen right to the target position."""
        start_x = target.x() + self.width() + 40
        self.move(start_x, target.y())
        self.show()
        # Parent the animation to ``self`` so it stays alive as long as the
        # widget does. A bare-Python reference (no QObject parent) would be
        # GC'd the moment ``self._slide_anim`` is reassigned by a follow-up
        # ``slide_to`` or ``_start_dismiss``; the destructor calls ``stop()``
        # and the previous animation's ``finished`` connection never fires.
        # That race stranded multi-dismiss banners on screen pre-fix.
        anim = QPropertyAnimation(self, b"pos", self)
        anim.setDuration(_ANIMATION_DURATION_MS)
        anim.setStartValue(self.pos())
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.start()
        self._slide_anim = anim

    def slide_to(self, target: QPoint) -> None:
        """Animate from current position to a new target (e.g. when a
        banner above is dismissed and this one moves up)."""
        anim = QPropertyAnimation(self, b"pos", self)
        anim.setDuration(_ANIMATION_DURATION_MS)
        anim.setStartValue(self.pos())
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.start()
        self._slide_anim = anim

    def _start_dismiss(self, reason: str) -> None:
        """Slide the banner away; ``reason`` says what closed it, for the
        log ("its close mark", "its Done button", ...)."""
        if self._dismissing:
            return
        self._dismissing = True
        _log.info('Banner %d closed by %s: "%s"', self.number, reason, self._title)
        self._timeout_timer.stop()
        current = self.pos()
        off_screen = QPoint(current.x() + self.width() + 60, current.y())
        anim = QPropertyAnimation(self, b"pos", self)
        anim.setDuration(_ANIMATION_DURATION_MS)
        anim.setStartValue(current)
        anim.setEndValue(off_screen)
        anim.setEasingCurve(QEasingCurve.Type.InCubic)
        anim.finished.connect(self._finalize_dismiss)
        anim.start()
        self._slide_anim = anim

    def _finalize_dismiss(self) -> None:
        self.dismissed.emit()
        self.hide()
        self.deleteLater()


@dataclass(frozen=True)
class _Banner:
    """A banner to be shown, as NotificationManager.show was given it."""

    title: str
    body: str
    timeout_ms: int
    actions: tuple[tuple[str, str], ...]
    on_action: Callable[[str], None] | None
    on_click: Callable[[], None] | None
    on_close: Callable[[], None] | None
    tag: str | None


class NotificationManager:
    """Owns the vertical stack of visible `NotificationOverlay` windows.

    The top-right corner of the primary screen is the anchor. New
    banners slide in at the top of the stack; existing banners slide
    down to make room. When a banner is dismissed, those below it
    slide up. Beyond `max_visible`, additional notifications are
    queued and promoted as slots free up.
    """

    def __init__(self, max_visible: int = _MAX_VISIBLE_DEFAULT) -> None:
        self._max_visible = max(1, max_visible)
        self._visible: list[NotificationOverlay] = []
        self._queue: deque[_Banner] = deque()

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------

    def show(
        self,
        title: str,
        body: str,
        *,
        timeout_ms: int = _DEFAULT_TIMEOUT_MS,
        actions: Sequence[tuple[str, str]] = (),
        on_action: Callable[[str], None] | None = None,
        on_click: Callable[[], None] | None = None,
        on_close: Callable[[], None] | None = None,
        tag: str | None = None,
    ) -> NotificationOverlay | None:
        """Display a banner immediately if there is room; otherwise
        queue it for display once a slot frees up. Returns the
        overlay instance if shown immediately, None if queued.

        ``actions`` are (id, label) pairs shown as buttons; ``on_action``
        is called with the id of the one pressed, ``on_click`` when the
        text is clicked, ``on_close`` when its close mark is. ``tag`` names the banner for ``dismiss_tagged``.
        """
        banner = _Banner(
            title, body, timeout_ms, tuple(actions), on_action, on_click, on_close, tag
        )
        if len(self._visible) >= self._max_visible:
            self._queue.append(banner)
            _log.info('Banner queued behind the %d shown: "%s"', len(self._visible), title)
            return None
        return self._spawn(banner)

    def dismiss_tagged(self, tag: str) -> None:
        """Take away the banners shown or waiting under ``tag``."""
        self._queue = deque(b for b in self._queue if b.tag != tag)
        for overlay in list(self._visible):
            if overlay.property("tag") == tag and not overlay._dismissing:
                overlay._start_dismiss("being withdrawn")

    def dismiss_all(self) -> None:
        """Start dismissal on every visible banner. The queue is
        cleared so nothing new is promoted."""
        self._queue.clear()
        for banner in list(self._visible):
            banner._start_dismiss("all banners being cleared")

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _spawn(self, shown: _Banner) -> NotificationOverlay | None:
        app = QApplication.instance()
        if app is None:
            _log.warning("NotificationManager._spawn: no QApplication instance; skip")
            return None

        banner = NotificationOverlay(
            shown.title, shown.body, timeout_ms=shown.timeout_ms, actions=shown.actions
        )
        banner.setProperty("tag", shown.tag)
        if shown.on_action is not None:
            banner.action_pressed.connect(shown.on_action)
        if shown.on_click is not None:
            banner.body_clicked.connect(shown.on_click)
        if shown.on_close is not None:
            banner.closed.connect(shown.on_close)
        banner.dismissed.connect(lambda b=banner: self._on_dismissed(b))
        banner.adjustSize()

        # Survivor count, not total visible count — the new banner
        # belongs at the bottom of the non-dismissing stack so it
        # doesn't position itself over (or below) a sibling that's
        # currently sliding off-screen.
        survivor_count = sum(1 for b in self._visible if not b._dismissing)
        target = self._slot_position(survivor_count, banner.size())
        self._visible.append(banner)
        banner.slide_in(target)
        return banner

    def _on_dismissed(self, banner: NotificationOverlay) -> None:
        if banner in self._visible:
            self._visible.remove(banner)
        self._reflow()
        self._promote_queued()

    def _reflow(self) -> None:
        # Skip dismissing siblings: a banner mid-dismiss has its
        # ``_slide_anim`` set to its in-flight dismiss animation, with
        # ``finished`` connected to ``_finalize_dismiss``. Calling
        # ``slide_to`` here would overwrite that reference, drop the
        # dismiss animation's last Python ref, and (with the widget-
        # parented animation safety net in place to prevent GC) still
        # cancel the slide-out by replacing it with a slide-back-to-slot
        # animation. Either way the banner gets stranded with
        # ``_dismissing=True`` and no further close is possible.
        survivor_index = 0
        for banner in self._visible:
            if banner._dismissing:
                continue
            target = self._slot_position(survivor_index, banner.size())
            if banner.pos() != target:
                banner.slide_to(target)
            survivor_index += 1

    def _promote_queued(self) -> None:
        while self._queue and len(self._visible) < self._max_visible:
            self._spawn(self._queue.popleft())

    # ------------------------------------------------------------------
    # Geometry
    # ------------------------------------------------------------------

    @staticmethod
    def _primary_screen_geometry() -> QRect:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            # Fallback to a reasonable default if no screen is available
            # (headless test environments can hit this path).
            return QRect(0, 0, 1920, 1080)
        return screen.availableGeometry()

    def _slot_position(self, index: int, size: QSize) -> QPoint:
        """Top-right corner position for a banner at the given survivor
        index — the position counting only non-dismissing visible banners.

        Walks through the actual heights of preceding non-dismissing
        banners rather than assuming a uniform height: banners now size
        to content between ``_MIN_HEIGHT`` and ``_MAX_HEIGHT`` so a flat
        ``index * height`` calculation would mis-stack mixed-size rows.
        Dismissing siblings are skipped so a survivor below a banner
        that just started sliding away collapses into the freed slot
        immediately, instead of holding the gap until the dismissing
        sibling finishes its animation and is removed from ``_visible``.
        """
        screen = self._primary_screen_geometry()
        x = screen.right() - size.width() - _HORIZONTAL_MARGIN
        y = screen.top() + _TOP_MARGIN
        survivors = [b for b in self._visible if not b._dismissing]
        for i in range(min(index, len(survivors))):
            y += survivors[i].height() + _STACK_SPACING
        # Indices beyond the survivor count (only happens for a freshly-
        # arrived banner that hasn't been appended yet, when every
        # current sibling is mid-dismiss) get a conservative min-height
        # contribution per slot. _MAX_VISIBLE is small enough that the
        # cumulative drift of a few _MIN_HEIGHT placeholders stays bounded.
        for _ in range(max(0, index - len(survivors))):
            y += _MIN_HEIGHT + _STACK_SPACING
        return QPoint(x, y)

    # ------------------------------------------------------------------
    # Introspection (testing)
    # ------------------------------------------------------------------

    @property
    def visible_count(self) -> int:
        return len(self._visible)

    @property
    def queued_count(self) -> int:
        return len(self._queue)

    @property
    def visible(self) -> list[NotificationOverlay]:
        return list(self._visible)
