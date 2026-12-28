"""Tests for the Add Todo input line driving the Advanced fields.

With Advanced closed the discrete fields mirror the line. With it open
the task is built from the fields, which may have been set by hand, so
the line updates only the fields it has just changed.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from functools import partial
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QDate

from pytodo_qt.core.nlp_parser import parse
from pytodo_qt.gui.dialogs.add_todo import AddTodoDialog
from pytodo_qt.gui.dialogs.edit_recurrence import EditRecurrenceDialog

TOMORROW = date.today() + timedelta(days=1)
HAND_DATE = date.today() + timedelta(days=40)


@pytest.fixture(autouse=True)
def validation_warning_fails(monkeypatch):
    """A validation warning fails the test. Left alone it is shown and
    not waited for, and the test would go on without the task."""

    def fail(_parent, _title, text, *args, **kwargs):
        raise AssertionError(f"validation warning: {text}")

    monkeypatch.setattr("pytodo_qt.gui.dialogs.add_todo.messages.warning", fail)


def open_advanced(qtbot, text: str = "", **kwargs) -> AddTodoDialog:
    """A dialog with Advanced opened first, then ``text`` typed."""
    dialog = AddTodoDialog(**kwargs)
    qtbot.addWidget(dialog)
    dialog._advanced_toggle.setChecked(True)
    if text:
        type_line(dialog, text)
    return dialog


def type_line(dialog: AddTodoDialog, text: str) -> None:
    """Replace the line's text and let its parse reach the dialog."""
    dialog._smart_input.set_text(text)
    dialog._smart_input.get_parse_result()


def field_date(dialog: AddTodoDialog) -> date | None:
    if not dialog.due_date_checkbox.isChecked():
        return None
    qdate = dialog.due_date_edit.date()
    return date(qdate.year(), qdate.month(), qdate.day())


def set_date_by_hand(dialog: AddTodoDialog, day: date) -> None:
    dialog.due_date_checkbox.setChecked(True)
    dialog.due_date_edit.setDate(QDate(day.year, day.month, day.day))


def accepted(dialog: AddTodoDialog):
    dialog._on_accept()
    item = dialog.get_item()
    assert item is not None
    return item


@pytest.mark.parametrize("advanced", [False, True])
@pytest.mark.parametrize(
    "text, minutes, day, clock",
    [
        ("Water plants every 8 hours", 480, TOMORROW, time(4, 25)),
        ("Water plants every 30 minutes", 30, date.today(), time(20, 55)),
        ("Water plants every 8 hours at 9pm", 480, date.today(), time(21)),
    ],
)
def test_minute_recurrence_first_due(qtbot, advanced, text, minutes, day, clock):
    dialog = AddTodoDialog()
    qtbot.addWidget(dialog)
    dialog._advanced_toggle.setChecked(advanced)
    type_line(dialog, text)
    now = datetime.combine(date.today(), time(20, 25, 30))
    with patch("pytodo_qt.core.models.datetime", wraps=datetime) as dt:
        dt.now.return_value = now
        item = accepted(dialog)
    assert (item.recurrence_type, item.recurrence_interval) == ("minutely", minutes)
    assert (item.due_date, item.due_time) == (day, clock)


@pytest.mark.parametrize("advanced", [False, True])
@pytest.mark.parametrize(
    "text, cell_day, first, clock, end",
    [
        ("Gym weekly", 8, date(2030, 5, 8), time(14), None),
        ("Pills every 8 hours", 8, date(2030, 5, 8), time(14), None),
        ("Gym every monday", 8, date(2030, 5, 13), time(14), None),
        ("Gym every monday at 9am", 13, date(2030, 5, 13), time(9), None),
        ("Gym daily for 2 weeks", 8, date(2030, 5, 8), time(14), date(2030, 5, 21)),
        ("Gym weekly tomorrow at 9am", 8, TOMORROW, time(9), None),
        ("Gym weekly late afternoon", 8, date(2030, 5, 8), None, None),
    ],
)
def test_calendar_cell_recurrence(qtbot, advanced, text, cell_day, first, clock, end):
    # May 8 is a Wednesday, May 13 the following Monday.
    dialog = AddTodoDialog(default_due_date=date(2030, 5, cell_day), default_due_time=time(14))
    qtbot.addWidget(dialog)
    dialog._advanced_toggle.setChecked(advanced)
    type_line(dialog, text)
    item = accepted(dialog)
    assert (item.due_date, item.due_time, item.recurrence_end_date) == (first, clock, end)


@pytest.mark.parametrize("advanced", [False, True])
def test_calendar_cell_recurrence_without_an_hour(qtbot, advanced):
    cell = date.today() + timedelta(days=5)
    dialog = AddTodoDialog(default_due_date=cell)
    qtbot.addWidget(dialog)
    dialog._advanced_toggle.setChecked(advanced)
    type_line(dialog, "Pills every 8 hours")
    with patch("pytodo_qt.core.models.datetime", wraps=datetime) as dt:
        dt.now.return_value = datetime.combine(date.today(), time(20, 25))
        item = accepted(dialog)
    assert (item.due_date, item.due_time) == (cell, time(4, 25))


def test_calendar_cell_recurrence_defaults_later_written_in_the_line(qtbot):
    dialog = open_advanced(
        qtbot, "Gym weekly", default_due_date=TOMORROW, default_due_time=time(14)
    )
    set_date_by_hand(dialog, HAND_DATE)
    dialog.due_time_edit.set_time(time(16))
    type_line(dialog, "Gym weekly p1")
    assert (field_date(dialog), dialog.due_time_edit.get_time()) == (HAND_DATE, time(16))
    type_line(dialog, "Gym weekly tomorrow at 2pm p1")
    item = accepted(dialog)
    assert (item.due_date, item.due_time) == (TOMORROW, time(14))


@pytest.mark.parametrize("hand_date", [None, HAND_DATE])
def test_minute_recurrence_at_midnight(qtbot, hand_date):
    dialog = open_advanced(qtbot, "Water plants every 15 minutes")
    if hand_date is not None:
        set_date_by_hand(dialog, hand_date)
    with patch("pytodo_qt.core.models.datetime", wraps=datetime) as dt:
        dt.now.return_value = datetime.combine(date.today(), time(23, 45))
        item = accepted(dialog)
    assert (item.due_date, item.due_time) == (hand_date or TOMORROW, time(0))


@pytest.mark.parametrize("advanced", [False, True])
@pytest.mark.parametrize(
    "limit, end",
    [
        ("for 1 day", TOMORROW),
        ("for 2 days", TOMORROW + timedelta(days=1)),
        ("until tomorrow", TOMORROW),
    ],
)
def test_minute_recurrence_length_starts_on_first_day(qtbot, advanced, limit, end):
    dialog = AddTodoDialog()
    qtbot.addWidget(dialog)
    dialog._advanced_toggle.setChecked(advanced)
    type_line(dialog, f"Water plants every 8 hours {limit}")
    with patch("pytodo_qt.core.models.datetime", wraps=datetime) as dt:
        dt.now.return_value = datetime.combine(date.today(), time(20, 25))
        item = accepted(dialog)
    assert (item.due_date, item.recurrence_end_date) == (TOMORROW, end)


def test_minute_recurrence_keeps_end_date_set_by_hand(qtbot):
    dialog = open_advanced(qtbot, "Water plants every 8 hours for 1 day")
    dialog.end_date_edit.setDate(QDate(HAND_DATE.year, HAND_DATE.month, HAND_DATE.day))
    with patch("pytodo_qt.core.models.datetime", wraps=datetime) as dt:
        dt.now.return_value = datetime.combine(date.today(), time(20, 25))
        item = accepted(dialog)
    assert (item.due_date, item.recurrence_end_date) == (TOMORROW, HAND_DATE)


def test_edit_keeps_hourly_interval(qtbot):
    dialog = AddTodoDialog()
    qtbot.addWidget(dialog)
    type_line(dialog, "Water plants every 8 hours")
    edit = EditRecurrenceDialog(accepted(dialog))
    qtbot.addWidget(edit)
    edit._on_accept()
    assert edit.get_recurrence()[:2] == ("minutely", 480)


def test_add_can_increase_a_parsed_interval(qtbot):
    dialog = open_advanced(qtbot, "Water plants every 3 days")
    dialog.interval_spin.setValue(200)
    assert accepted(dialog).recurrence_interval == 200
    assert dialog.interval_spin.maximum() == 99999


def test_edit_can_increase_an_hourly_interval(qtbot):
    dialog = open_advanced(qtbot, "Water plants every 8 hours")
    edit = EditRecurrenceDialog(accepted(dialog))
    qtbot.addWidget(edit)
    edit.interval_spin.setValue(600)
    edit._on_accept()
    assert edit.get_recurrence()[:2] == ("minutely", 600)
    assert edit.interval_spin.maximum() == 99999


# ---------------------------------------------------------------------------
# Typing with Advanced open reaches the fields
# ---------------------------------------------------------------------------


class TestTypingReachesTheFields:
    def test_task_typed_after_opening_advanced_is_created(self, qtbot):
        dialog = open_advanced(qtbot, "Tax return tomorrow remind me 3 days before")
        item = accepted(dialog)
        assert item.reminder == "Tax return"
        assert item.due_date == TOMORROW
        assert (item.remind_before_days, item.reminder_cadence) == (3, "once")

    def test_title(self, qtbot):
        dialog = open_advanced(qtbot, "Buy milk")
        assert dialog.reminder_edit.text() == "Buy milk"

    def test_due_date(self, qtbot):
        dialog = open_advanced(qtbot, "Buy milk tomorrow")
        assert field_date(dialog) == TOMORROW

    def test_due_time_and_end(self, qtbot):
        dialog = open_advanced(qtbot, "Standup tomorrow from 9 to 10 am")
        assert dialog.due_time_checkbox.isChecked()
        assert dialog.due_time_edit.get_time() == time(9, 0)
        assert dialog.due_time_end_checkbox.isChecked()
        assert dialog.due_time_end_edit.get_time() == time(10, 0)

    def test_priority(self, qtbot):
        dialog = open_advanced(qtbot, "Buy milk p1")
        assert dialog.priority_combo.currentData() == 1

    def test_tags(self, qtbot):
        dialog = open_advanced(qtbot, "Buy milk @errands")
        assert dialog.tags_edit.text() == "@errands"

    def test_subtasks(self, qtbot):
        dialog = open_advanced(qtbot, "Pack: socks, charger")
        assert dialog.subtasks_edit.toPlainText() == "socks\ncharger"

    def test_recurrence(self, qtbot):
        dialog = open_advanced(qtbot, "Water plants every 2 days")
        assert dialog.recurrence_checkbox.isChecked()
        assert dialog.type_combo.currentData() == "daily"
        assert dialog.interval_spin.value() == 2

    def test_pomodoros_and_estimate(self, qtbot):
        dialog = open_advanced(qtbot, "Write essay ~2h ~3 pom")
        assert dialog.estimated_pomodoros_spin.value() == 3
        assert dialog._get_duration_minutes() == 120

    def test_advance_reminder_row(self, qtbot):
        dialog = open_advanced(qtbot, "Tax return tomorrow remind me daily from a week before")
        assert dialog.advance_reminder_editor.isEnabled()
        assert dialog.advance_reminder_editor.value() == (7, "daily_until_due")

    def test_fields_follow_each_keystroke(self, qtbot):
        dialog = open_advanced(qtbot)
        for text in ("Buy", "Buy milk", "Buy milk tom", "Buy milk tomorrow"):
            type_line(dialog, text)
        assert dialog.reminder_edit.text() == "Buy milk"
        assert field_date(dialog) == TOMORROW

    def test_removed_phrase_clears_its_field(self, qtbot):
        dialog = open_advanced(qtbot, "Buy milk tomorrow p1 @errands")
        type_line(dialog, "Buy milk")
        assert field_date(dialog) is None
        assert dialog.priority_combo.currentData() == 2
        assert dialog.tags_edit.text() == ""

    def test_text_typed_just_before_ok_is_taken_in(self, qtbot):
        dialog = open_advanced(qtbot)
        # Still inside the line's parse delay when OK is pressed.
        dialog._smart_input.set_text("Buy milk tomorrow")
        item = accepted(dialog)
        assert item.reminder == "Buy milk"
        assert item.due_date == TOMORROW


# ---------------------------------------------------------------------------
# Fields set by hand
# ---------------------------------------------------------------------------


class TestHandEditsSurvive:
    def test_priority_survives_more_typing(self, qtbot):
        dialog = open_advanced(qtbot, "Buy milk")
        dialog.priority_combo.setCurrentIndex(dialog.priority_combo.findData(1))
        type_line(dialog, "Buy milk and eggs tomorrow")
        assert dialog.priority_combo.currentData() == 1
        assert dialog.reminder_edit.text() == "Buy milk and eggs"

    def test_title_survives_typing_about_something_else(self, qtbot):
        dialog = open_advanced(qtbot, "Buy milk")
        dialog.reminder_edit.setText("Buy oat milk")
        type_line(dialog, "Buy milk p1")
        assert dialog.reminder_edit.text() == "Buy oat milk"
        assert dialog.priority_combo.currentData() == 1

    def test_tags_survive_more_typing(self, qtbot):
        dialog = open_advanced(qtbot, "Buy milk")
        dialog.tags_edit.setText("@home")
        type_line(dialog, "Buy milk tomorrow")
        assert dialog.tags_edit.text() == "@home"

    def test_recurrence_survives_more_typing(self, qtbot):
        dialog = open_advanced(qtbot, "Buy milk tomorrow")
        dialog.recurrence_checkbox.setChecked(True)
        type_line(dialog, "Buy milk tomorrow p1")
        assert dialog.recurrence_checkbox.isChecked()

    def test_advance_reminder_survives_more_typing(self, qtbot):
        dialog = open_advanced(qtbot, "Tax return tomorrow")
        editor = dialog.advance_reminder_editor
        editor.cadence_combo.setCurrentIndex(editor.cadence_combo.findData("once"))
        editor.days_spin.setValue(5)
        type_line(dialog, "Tax return tomorrow p1")
        assert editor.value() == (5, "once")

    def test_stored_task_has_the_hand_edits(self, qtbot):
        dialog = open_advanced(qtbot, "Buy milk tomorrow")
        dialog.priority_combo.setCurrentIndex(dialog.priority_combo.findData(3))
        type_line(dialog, "Buy milk tomorrow @errands")
        item = accepted(dialog)
        assert item.priority == 3
        assert item.tags == ["@errands"]


class TestTheLineTakesAFieldBack:
    def test_typed_priority_replaces_one_set_by_hand(self, qtbot):
        dialog = open_advanced(qtbot, "Buy milk")
        dialog.priority_combo.setCurrentIndex(dialog.priority_combo.findData(1))
        type_line(dialog, "Buy milk p3")
        assert dialog.priority_combo.currentData() == 3

    def test_typed_title_replaces_one_set_by_hand(self, qtbot):
        dialog = open_advanced(qtbot, "Buy milk")
        dialog.reminder_edit.setText("Buy oat milk")
        type_line(dialog, "Buy bread")
        assert dialog.reminder_edit.text() == "Buy bread"

    def test_typed_reminder_replaces_one_set_by_hand(self, qtbot):
        dialog = open_advanced(qtbot, "Tax return tomorrow")
        editor = dialog.advance_reminder_editor
        editor.cadence_combo.setCurrentIndex(editor.cadence_combo.findData("once"))
        type_line(dialog, "Tax return tomorrow remind me daily 4 days before")
        assert editor.value() == (4, "daily_until_due")


# ---------------------------------------------------------------------------
# The due date set by hand
# ---------------------------------------------------------------------------


class TestDueDateSetByHand:
    def test_survives_typing_about_something_else(self, qtbot):
        dialog = open_advanced(qtbot, "Dentist")
        set_date_by_hand(dialog, HAND_DATE)
        type_line(dialog, "Dentist p1")
        assert field_date(dialog) == HAND_DATE

    def test_is_not_replaced_by_a_date_inferred_from_a_time(self, qtbot):
        dialog = open_advanced(qtbot, "Dentist")
        set_date_by_hand(dialog, HAND_DATE)
        type_line(dialog, "Dentist at 3pm")
        assert field_date(dialog) == HAND_DATE
        assert dialog.due_time_edit.get_time() == time(15, 0)
        item = accepted(dialog)
        assert (item.due_date, item.due_time) == (HAND_DATE, time(15, 0))

    def test_survives_the_time_being_removed_again(self, qtbot):
        dialog = open_advanced(qtbot, "Dentist")
        set_date_by_hand(dialog, HAND_DATE)
        type_line(dialog, "Dentist at 3pm")
        type_line(dialog, "Dentist")
        assert field_date(dialog) == HAND_DATE
        assert not dialog.due_time_checkbox.isChecked()

    def test_date_changed_by_hand_after_the_line_set_it(self, qtbot):
        # The line ticked the date (inferred from the time); only the
        # date itself is then changed by hand.
        dialog = open_advanced(qtbot, "Dentist at 3pm")
        dialog.due_date_edit.setDate(QDate(HAND_DATE.year, HAND_DATE.month, HAND_DATE.day))
        type_line(dialog, "Dentist")
        assert field_date(dialog) == HAND_DATE

    def test_is_replaced_by_a_date_written_in_the_line(self, qtbot):
        dialog = open_advanced(qtbot, "Dentist")
        set_date_by_hand(dialog, HAND_DATE)
        type_line(dialog, "Dentist tomorrow")
        assert field_date(dialog) == TOMORROW

    def test_date_from_the_line_goes_when_its_words_go(self, qtbot):
        dialog = open_advanced(qtbot, "Dentist")
        set_date_by_hand(dialog, HAND_DATE)
        type_line(dialog, "Dentist tomorrow")
        type_line(dialog, "Dentist")
        assert field_date(dialog) is None

    def test_unticked_by_hand_stays_unticked_while_a_time_is_typed(self, qtbot):
        dialog = open_advanced(qtbot, "Dentist tomorrow")
        dialog.due_date_checkbox.setChecked(False)
        type_line(dialog, "Dentist tomorrow p1")
        assert field_date(dialog) is None

    def test_inferred_date_applies_when_none_was_set_by_hand(self, qtbot):
        dialog = open_advanced(qtbot, "Dentist at 3pm")
        assert field_date(dialog) is not None
        assert dialog.due_time_edit.get_time() == time(15, 0)

    def test_calendar_cell_date_is_not_a_hand_edit(self, qtbot):
        cell = date.today() + timedelta(days=9)
        dialog = open_advanced(qtbot, "Dentist", default_due_date=cell)
        assert field_date(dialog) == cell
        type_line(dialog, "Dentist tomorrow")
        assert field_date(dialog) == TOMORROW


# ---------------------------------------------------------------------------
# Opening and closing Advanced
# ---------------------------------------------------------------------------


class TestOpeningAndClosing:
    def test_opening_shows_what_was_typed(self, qtbot):
        dialog = AddTodoDialog()
        qtbot.addWidget(dialog)
        type_line(dialog, "Buy milk tomorrow p1 @errands")
        dialog._advanced_toggle.setChecked(True)
        assert dialog.reminder_edit.text() == "Buy milk"
        assert field_date(dialog) == TOMORROW
        assert dialog.priority_combo.currentData() == 1
        assert dialog.tags_edit.text() == "@errands"

    def test_closed_fields_mirror_the_line(self, qtbot):
        dialog = AddTodoDialog()
        qtbot.addWidget(dialog)
        type_line(dialog, "Buy milk p1")
        type_line(dialog, "Buy milk")
        assert dialog.priority_combo.currentData() == 2

    def test_reopening_shows_the_line_again(self, qtbot):
        # Closed, the task is built from the line, so a hand edit made
        # while open is not carried through a close and reopen.
        dialog = open_advanced(qtbot, "Buy milk")
        dialog.priority_combo.setCurrentIndex(dialog.priority_combo.findData(1))
        dialog._advanced_toggle.setChecked(False)
        dialog._advanced_toggle.setChecked(True)
        assert dialog.priority_combo.currentData() == 2

    def test_typing_after_reopening_changes_only_what_it_changes(self, qtbot):
        dialog = open_advanced(qtbot, "Buy milk")
        dialog._advanced_toggle.setChecked(False)
        dialog._advanced_toggle.setChecked(True)
        dialog.tags_edit.setText("@home")
        type_line(dialog, "Buy milk p1")
        assert dialog.tags_edit.text() == "@home"
        assert dialog.priority_combo.currentData() == 1


# ---------------------------------------------------------------------------
# "every year on feb 29" (#137)
# ---------------------------------------------------------------------------


class TestYearlyOnFeb29:
    """The task is due on Feb 28 of a short year and meant for the 29th."""

    LINE = "Party every year on feb 29"

    @pytest.fixture(autouse=True)
    def in_a_short_year(self, monkeypatch):
        monkeypatch.setattr(
            "pytodo_qt.gui.widgets.smart_input.parse", partial(parse, today=date(2097, 1, 10))
        )

    def test_from_the_line(self, qtbot):
        dialog = AddTodoDialog()
        qtbot.addWidget(dialog)
        type_line(dialog, self.LINE)
        item = accepted(dialog)
        assert (item.due_date, item.recurrence_day) == (date(2097, 2, 28), 29)

    def test_from_the_fields_as_the_line_set_them(self, qtbot):
        item = accepted(open_advanced(qtbot, self.LINE))
        assert (item.due_date, item.recurrence_day) == (date(2097, 2, 28), 29)

    def test_a_date_set_by_hand_is_meant_as_it_is(self, qtbot):
        dialog = open_advanced(qtbot, self.LINE)
        set_date_by_hand(dialog, date(2097, 3, 28))
        item = accepted(dialog)
        assert (item.due_date, item.recurrence_day) == (date(2097, 3, 28), None)

    def test_a_repeat_set_by_hand_is_meant_as_it_is(self, qtbot):
        dialog = open_advanced(qtbot, self.LINE)
        dialog.type_combo.setCurrentIndex(dialog.type_combo.findData("monthly"))
        item = accepted(dialog)
        assert (item.recurrence_type, item.recurrence_day) == ("monthly", None)


def test_a_length_in_hours_gives_many_times(qtbot):
    """ "for 20 hours" of a task that repeats every minute (#203)."""
    item = accepted(open_advanced(qtbot, "stretch every minute for 20 hours"))
    assert (item.recurrence_type, item.recurrence_end_count) == ("minutely", 1200)


@pytest.fixture
def input_clock(clock, monkeypatch):
    """Let the input and the parser read the same clock as the models."""
    from pytodo_qt.core import models

    # Relative phrases import datetime when read. The parser also
    # keeps its own reference for finding the date.
    monkeypatch.setattr("datetime.datetime", models.datetime)
    monkeypatch.setattr("pytodo_qt.core.nlp_parser._datetime", models.datetime)
    return clock


@pytest.mark.parametrize("advanced", [False, True])
def test_relative_time_counts_from_ok_even_before_the_next_tick(qtbot, input_clock, advanced):
    dialog = AddTodoDialog()
    qtbot.addWidget(dialog)
    dialog._advanced_toggle.setChecked(advanced)
    widget = dialog._smart_input
    with qtbot.waitSignal(widget.parse_changed):
        qtbot.keyClicks(widget._text_edit, "call Bob today in 10 minutes")
    qtbot.wait(150)
    assert dialog.due_time_edit.get_time() == time(9, 10)
    input_clock.now += timedelta(minutes=5)
    item = accepted(dialog)
    assert item.due_time == time(9, 15)


def test_time_set_by_hand_survives_clock_refresh_and_ok(qtbot, input_clock):
    dialog = open_advanced(qtbot, "call Bob in 10 minutes")
    # The clock catches up to the hand edit, then moves past it.
    dialog.due_time_edit.set_time(time(9, 11))
    input_clock.now += timedelta(minutes=1)
    dialog._smart_input.get_parse_result()
    input_clock.now += timedelta(minutes=1)
    assert accepted(dialog).due_time == time(9, 11)


def test_time_unticked_by_hand_stays_off_at_ok(qtbot, input_clock):
    dialog = open_advanced(qtbot, "call Bob in 10 minutes")
    dialog.due_time_checkbox.setChecked(False)
    input_clock.now += timedelta(minutes=1)
    assert accepted(dialog).due_time is None


@pytest.mark.parametrize("text", ["call Bob tomorrow", "gym weekly", "call Bob in 10 minutes"])
def test_date_set_by_hand_survives_midnight(qtbot, input_clock, text):
    input_clock.now = input_clock.now.replace(hour=23, minute=45)
    dialog = open_advanced(qtbot, text)
    set_date_by_hand(dialog, HAND_DATE)
    input_clock.now += timedelta(minutes=20)
    item = accepted(dialog)
    assert item.due_date == HAND_DATE
    if "minutes" in text:
        assert item.due_time == time(0, 15)


def test_new_date_and_time_take_back_hand_edits_after_a_tick(qtbot, input_clock):
    dialog = open_advanced(qtbot, "call Bob tomorrow in 10 minutes")
    set_date_by_hand(dialog, HAND_DATE)
    dialog.due_time_edit.set_time(time(15))
    input_clock.now += timedelta(minutes=1)
    type_line(dialog, "call Bob tomorrow in 10 minutes @work")
    assert dialog.due_time_edit.get_time() == time(15)
    type_line(dialog, "call Bob today in 20 minutes @work")
    input_clock.now += timedelta(minutes=1)
    item = accepted(dialog)
    assert (item.due_date, item.due_time) == (input_clock.now.date(), time(9, 22))


def test_changing_only_the_length_keeps_the_first_day(qtbot):
    dialog = open_advanced(qtbot, "gym weekly for 2 weeks")
    set_date_by_hand(dialog, HAND_DATE)
    type_line(dialog, "gym weekly for 3 weeks")
    assert field_date(dialog) == HAND_DATE


def test_reopening_advanced_resumes_clock_updates(qtbot, input_clock):
    dialog = open_advanced(qtbot, "call Bob in 10 minutes")
    dialog.due_time_edit.set_time(time(15))
    dialog._advanced_toggle.setChecked(False)
    dialog._advanced_toggle.setChecked(True)
    input_clock.now += timedelta(minutes=1)
    assert accepted(dialog).due_time == time(9, 11)


def test_relative_time_in_the_dialog_moves_with_the_minute(qtbot, input_clock):
    dialog = open_advanced(qtbot)
    widget = dialog._smart_input
    input_clock.now = input_clock.now.replace(second=59, microsecond=700_000)
    with qtbot.waitSignal(widget.parse_changed):
        qtbot.keyClicks(widget._text_edit, "call Bob today in 10 minutes")
    assert dialog.due_time_edit.get_time() == time(9, 10)

    with qtbot.waitSignal(widget.parse_changed, timeout=2000):
        input_clock.now += timedelta(seconds=1)
    assert dialog.due_time_edit.get_time() == time(9, 11)
    assert accepted(dialog).due_time == time(9, 11)


def test_date_only_waits_for_midnight_and_no_date_needs_no_timer(qtbot, input_clock):
    dialog = open_advanced(qtbot)
    widget = dialog._smart_input
    input_clock.now = input_clock.now.replace(hour=23, minute=59, second=59, microsecond=700_000)
    with qtbot.waitSignal(widget.parse_changed):
        qtbot.keyClicks(widget._text_edit, "call Bob tomorrow")
    assert field_date(dialog) == input_clock.now.date() + timedelta(days=1)
    with qtbot.waitSignal(widget.parse_changed, timeout=2000):
        input_clock.now += timedelta(seconds=1)
    assert field_date(dialog) == input_clock.now.date() + timedelta(days=1)
    assert widget._clock_timer.remainingTime() > 23 * 60 * 60 * 1000

    type_line(dialog, "")
    assert not widget._clock_timer.isActive()
