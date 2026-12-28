"""Tests for SmartInputWidget, highlighter, chips, and tag completion."""

from __future__ import annotations

from unittest.mock import patch

from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QWidget

from pytodo_qt.core.nlp_parser import EntityKind, EntitySpan
from pytodo_qt.gui.widgets import smart_input
from pytodo_qt.gui.widgets.smart_input import (
    EntityChip,
    SmartInputWidget,
)

# ---------------------------------------------------------------------------
# TestSmartInputHighlighter
# ---------------------------------------------------------------------------


class TestSmartInputHighlighter:
    """Test syntax highlighting of entity spans."""

    def test_highlighter_created(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        assert widget._highlighter is not None

    def test_set_spans_triggers_rehighlight(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        spans = [EntitySpan(0, 5, EntityKind.DATE, "today")]
        widget._highlighter.set_spans(spans)
        assert widget._highlighter._spans == spans

    def test_refresh_colors(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        # Should not raise
        widget._highlighter.refresh_colors()


# ---------------------------------------------------------------------------
# TestEntityChip
# ---------------------------------------------------------------------------


class TestEntityChip:
    """Test entity chip display and removal."""

    def test_chip_created(self, qtbot) -> None:
        span = EntitySpan(0, 8, EntityKind.DATE, "tomorrow")
        chip = EntityChip(span)
        qtbot.addWidget(chip)
        assert chip._span is span

    def test_chip_removed_signal(self, qtbot) -> None:
        span = EntitySpan(5, 13, EntityKind.TAG, "@errands")
        chip = EntityChip(span)
        qtbot.addWidget(chip)

        received = []
        chip.removed.connect(lambda s, e: received.append((s, e)))

        # Emit directly since mousePressEvent needs geometry
        chip.removed.emit(span.start, span.end)
        assert received == [(5, 13)]


# ---------------------------------------------------------------------------
# TestSmartInputWidget
# ---------------------------------------------------------------------------


class TestSmartInputWidget:
    """Test the main smart input widget."""

    def test_get_text_empty(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        assert widget.get_text() == ""

    def test_set_text(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        widget.set_text("hello world")
        assert widget.get_text() == "hello world"

    def test_parse_result_empty(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        result = widget.get_parse_result()
        assert result.reminder == ""

    def test_parse_result_after_text(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        widget.set_text("Buy groceries tomorrow")
        result = widget.get_parse_result()
        assert "groceries" in result.reminder
        assert result.due_date is not None

    def test_parse_changed_signal(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)

        received = []
        widget.parse_changed.connect(received.append)

        widget.set_text("test @tag")
        # Force parse (debounce timer)
        widget.get_parse_result()  # force parse
        assert len(received) >= 1

    def test_input_deleted_during_parse(self, qtbot, monkeypatch) -> None:
        widget = SmartInputWidget()
        widget._text_edit.setPlainText("milk")
        parse = smart_input.parse

        def read_and_delete(*args, **kwargs):
            result = parse(*args, **kwargs)
            sip.delete(widget)
            return result

        monkeypatch.setattr(smart_input, "parse", read_and_delete)
        widget._do_parse()
        assert sip.isdeleted(widget)

    def test_highlighting_does_not_parse_the_text_again(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        received = []
        widget.parse_changed.connect(received.append)
        with patch.object(smart_input, "parse", wraps=smart_input.parse) as read:
            for count, keys in enumerate(("milk", " @shop"), start=1):
                with qtbot.waitSignal(widget.parse_changed):
                    qtbot.keyClicks(widget._text_edit, keys)
                widget._highlighter.rehighlight()
                qtbot.wait(250)
                assert read.call_count == len(received) == count
                assert widget.get_parse_result() is received[-1]
        assert received[-1].tags == ["@shop"]

    def test_setting_the_same_text_clears_confirmed_fuzzy_matches(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        widget.set_text("Do task weeky")
        span = widget.get_parse_result().spans[0]
        assert span.confidence < 1
        widget._on_chip_confirmed(span.start, span.end)
        assert widget.get_parse_result().spans[0].confidence == 1
        widget.set_text("Do task weeky")
        assert widget.get_parse_result().spans[0].confidence < 1

    def test_set_known_tags(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        widget.set_known_tags(["@work", "@home"])
        assert widget.known_tags() == ["@home", "@work"]

    def test_set_focus(self, qtbot) -> None:
        parent = QWidget()
        qtbot.addWidget(parent)
        widget = SmartInputWidget(parent)
        parent.show()
        widget.set_focus()
        # In offscreen mode, focus may not transfer, but should not raise

    def test_refresh_theme(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        # Should not raise
        widget.refresh_theme()

    def test_chip_removal_updates_text(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        widget.set_text("Buy groceries @errands")
        result = widget.get_parse_result()

        # Find the tag span
        tag_spans = [s for s in result.spans if s.kind == EntityKind.TAG]
        assert len(tag_spans) == 1

        # Simulate chip removal
        widget._on_chip_removed(tag_spans[0].start, tag_spans[0].end)
        assert "@errands" not in widget.get_text()

    def test_enter_key_blocked(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        widget.set_text("test")

        from PyQt6.QtTest import QTest

        QTest.keyClick(widget._text_edit, Qt.Key.Key_Return)
        # Should not have a newline
        assert "\n" not in widget.get_text()

    def test_enter_emits_accepted(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        widget.set_text("test")

        from PyQt6.QtTest import QTest

        received = []
        widget.accepted.connect(lambda: received.append(True))
        QTest.keyClick(widget._text_edit, Qt.Key.Key_Return)
        assert len(received) == 1

    def test_multiple_entities_parsed(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        widget.set_text("Meeting tomorrow at 3pm p1 @work")
        result = widget.get_parse_result()
        assert result.due_date is not None
        assert result.due_time is not None
        assert result.priority == 1
        assert "@work" in result.tags

    def test_chips_created_for_entities(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        widget.set_text("Task tomorrow @work p1")
        widget.get_parse_result()  # force parse
        # Count chips (chip_layout has chips + stretch)
        chip_count = widget._chip_layout.count() - 1  # subtract stretch
        assert chip_count >= 1

    def test_placeholder_text(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        text = widget._text_edit.placeholderText()
        # Hints surface entity-bearing tokens (date / tag / priority) plus
        # the subtask-syntax delimiter so a user discovers each from the
        # placeholder alone.
        assert "tomorrow" in text
        assert "@" in text
        assert ":" in text


# ---------------------------------------------------------------------------
# TestPriorityChips
# ---------------------------------------------------------------------------


class TestPriorityChips:
    """The × keeps a priority word in the name; a suggestion sets it."""

    def _widget(self, qtbot, text: str) -> SmartInputWidget:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        widget.set_text(text)
        widget.get_parse_result()
        return widget

    def _state(self, widget: SmartInputWidget) -> tuple[str, int | None, list[str]]:
        result = widget.get_parse_result()
        return result.reminder, result.priority, [c.text() for c in widget._chips()]

    def _click(self, chip: EntityChip, *, on_remove: bool = False) -> None:
        from PyQt6.QtCore import QPoint
        from PyQt6.QtTest import QTest

        chip.resize(chip.sizeHint())
        x = chip.width() - 5 if on_remove else 5
        QTest.mouseClick(chip, Qt.MouseButton.LeftButton, pos=QPoint(x, chip.height() // 2))

    def test_remove_keeps_the_word_and_can_be_undone(self, qtbot) -> None:
        widget = self._widget(qtbot, "mark message urgent")
        assert self._state(widget) == ("mark message", 1, ["High  \u00d7"])
        self._click(widget._chips()[0], on_remove=True)
        assert widget.get_text() == "mark message urgent"
        assert self._state(widget) == ("mark message urgent", None, ["High?"])
        self._click(widget._chips()[0])
        assert self._state(widget) == ("mark message", 1, ["High  \u00d7"])

    def test_a_suggestion_is_set_with_a_click_anywhere(self, qtbot) -> None:
        widget = self._widget(qtbot, "fix crash high")
        assert self._state(widget) == ("fix crash high", None, ["High?"])
        self._click(widget._chips()[0], on_remove=True)
        assert self._state(widget) == ("fix crash", 1, ["High  \u00d7"])
        assert widget.get_text() == "fix crash high"

    def test_the_decision_holds_while_the_text_grows(self, qtbot) -> None:
        widget = self._widget(qtbot, "mark message urgent")
        self._click(widget._chips()[0], on_remove=True)
        widget.set_text("mark the message urgent @work")
        assert self._state(widget)[:2] == ("mark the message urgent", None)

    def test_the_decision_goes_with_the_word(self, qtbot) -> None:
        widget = self._widget(qtbot, "mark message urgent")
        self._click(widget._chips()[0], on_remove=True)
        widget.set_text("mark message")
        widget.get_parse_result()
        widget.set_text("deploy fix urgent")
        assert self._state(widget)[:2] == ("deploy fix", 1)

    def test_preset_changes_a_decision_even_if_the_text_stays_the_same(self, qtbot) -> None:
        widget = self._widget(qtbot, "fix bug high priority")
        self._click(widget._chips()[0], on_remove=True)
        assert self._state(widget)[:2] == ("fix bug high priority", None)
        widget.set_preset_priority("high priority")
        widget.set_text("fix bug high priority")
        assert self._state(widget)[:2] == ("fix bug", 1)

    def test_a_preset_is_taken_out_of_the_text(self, qtbot) -> None:
        widget = self._widget(qtbot, "fix bug")
        widget.set_preset_priority("high priority")
        widget.set_text("fix bug high priority")
        widget.get_parse_result()
        self._click(widget._chips()[0], on_remove=True)
        assert widget.get_text() == "fix bug"

    def test_a_preset_holds_over_the_same_words_kept(self, qtbot) -> None:
        widget = self._widget(qtbot, "buy high priority stamps")
        self._click(widget._chips()[0], on_remove=True)
        assert widget.get_parse_result().priority is None
        widget.set_preset_priority("high priority")
        widget.set_text("buy high priority stamps high priority")
        assert self._state(widget)[:2] == ("buy high priority stamps", 1)

    def test_from_the_keyboard(self, qtbot) -> None:
        from PyQt6.QtTest import QTest

        widget = self._widget(qtbot, "mark message urgent")
        with qtbot.waitActive(widget):
            widget.show()
            widget.activateWindow()
        widget._text_edit.setFocus()
        accepted: list[bool] = []
        widget.accepted.connect(lambda: accepted.append(True))

        QTest.keyClick(widget._text_edit, Qt.Key.Key_Tab)
        assert widget.get_text() == "mark message urgent"
        assert widget._chips()[0].hasFocus()
        QTest.keyClick(widget._chips()[0], Qt.Key.Key_Delete)
        assert self._state(widget) == ("mark message urgent", None, ["High?"])
        assert widget._chips()[0].hasFocus()
        QTest.keyClick(widget._chips()[0], Qt.Key.Key_Return)
        assert self._state(widget) == ("mark message", 1, ["High  \u00d7"])
        assert not accepted

    def test_a_chip_says_what_it_does(self, qtbot) -> None:
        widget = self._widget(qtbot, "fix crash high")
        chip = widget._chips()[0]
        assert chip.accessibleName() == "High?"
        assert chip.accessibleDescription() == 'Click to read "high" as the priority: High'
        self._click(chip)
        chip = widget._chips()[0]
        assert chip.accessibleName() == "High"
        assert (
            chip.accessibleDescription() == '\u00d7 keeps "high" in the name and sets no priority'
        )

    def test_chip_contrast(self, qtbot, monkeypatch) -> None:
        """Every kind's text on its tints of 15/255 and 30/255."""
        from pytodo_qt.gui.styles.themes import DARK_COLORS, LIGHT_COLORS, Theme
        from pytodo_qt.gui.widgets import smart_input

        def luminance(rgb: list[float]) -> float:
            c = [v / 255 for v in rgb]
            c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
            return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

        for theme, palette in ((Theme.LIGHT, LIGHT_COLORS), (Theme.DARK, DARK_COLORS)):
            monkeypatch.setattr(smart_input, "get_current_theme", lambda theme=theme: theme)
            for key in smart_input._ENTITY_KEY_BY_KIND.values():
                color = smart_input._hex_to_rgb(palette[key])
                ink = smart_input._hex_to_rgb(smart_input._chip_text_color(palette[key]))
                for ground in ("window", "base"):
                    under = smart_input._hex_to_rgb(palette[ground])
                    for tint in (15 / 255, 30 / 255):
                        fill = [
                            c * tint + u * (1 - tint) for c, u in zip(color, under, strict=True)
                        ]
                        high, low = sorted((luminance([*ink]), luminance(fill)), reverse=True)
                        ratio = (high + 0.05) / (low + 0.05)
                        assert ratio >= 4.5, (theme, key, ground, round(ratio, 2))


# ---------------------------------------------------------------------------
# TestAdvanceReminderChip
# ---------------------------------------------------------------------------


class TestAdvanceReminderChip:
    """The chip and highlight for "remind me 3 days before"."""

    @staticmethod
    def _chips(widget: SmartInputWidget) -> list[EntityChip]:
        widget.get_parse_result()
        return [
            chip
            for chip in widget._chip_container.findChildren(EntityChip)
            if chip._span.kind is EntityKind.ADVANCE_REMINDER
        ]

    def test_chip_text(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        widget.set_text("pay rent tomorrow remind me 3 days before")
        (chip,) = self._chips(widget)
        assert chip.text().startswith("Remind 3 days before")

    def test_chip_says_a_due_date_is_needed(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        widget.set_text("pay rent remind me 3 days before")
        (chip,) = self._chips(widget)
        assert "needs a due date" in chip.text()

    def test_chip_when_the_due_date_comes_from_elsewhere(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        widget.set_due_date_supplied(True)
        widget.set_text("pay rent remind me 3 days before")
        (chip,) = self._chips(widget)
        assert "needs a due date" not in chip.text()
        assert chip.text().startswith("Remind 3 days before")

    def test_removing_the_chip_removes_the_phrase(self, qtbot) -> None:
        widget = SmartInputWidget()
        qtbot.addWidget(widget)
        widget.set_text("pay rent tomorrow remind me 3 days before")
        (chip,) = self._chips(widget)
        widget._on_chip_removed(chip._span.start, chip._span.end)
        assert widget.get_text() == "pay rent tomorrow"
        assert widget.get_parse_result().remind_before_days == 0

    def test_kind_has_a_color_in_both_themes(self) -> None:
        from pytodo_qt.gui.styles.themes import DARK_COLORS, LIGHT_COLORS
        from pytodo_qt.gui.widgets.smart_input import _ENTITY_KEY_BY_KIND

        key = _ENTITY_KEY_BY_KIND[EntityKind.ADVANCE_REMINDER]
        assert LIGHT_COLORS[key] == LIGHT_COLORS["entity_date"]
        assert DARK_COLORS[key] == DARK_COLORS["entity_date"]

    def test_every_kind_has_a_color(self) -> None:
        from pytodo_qt.gui.widgets.smart_input import _ENTITY_KEY_BY_KIND

        assert set(_ENTITY_KEY_BY_KIND) == set(EntityKind)
