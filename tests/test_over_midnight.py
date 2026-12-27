"""The buttons of a notification act on the time it is about, also once the
task has moved on: a daily task does at midnight (#194, #198)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pytest

from pytodo_qt.core.models import TodoItem, occurrences_since, went_by_undone
from pytodo_qt.core.notification_policy import PolicySettings

from .computer import DAY, at

NEXT_DAY = DAY + timedelta(days=1)
AT_2355 = at(23, 55)
ONLY_DUE = PolicySettings(summary_enabled=False, lead_enabled=False)


@pytest.fixture
def evening(computer, clock):
    clock.now = at(23, 50)
    computer.settings = ONLY_DUE
    return computer


def daily(computer, due: datetime = AT_2355, **fields) -> TodoItem:
    return computer.every(1, due, "Lock up", **{"recurrence_type": "daily", **fields})


def counts(item: TodoItem) -> tuple[int, int]:
    return item.recurrence_count, item.missed_recurrences


class TestSnooze:
    def test_it_comes_back_after_midnight(self, evening):
        item = daily(evening)
        evening.run_until(at(23, 55))
        evening.press("snooze", at(23, 55))
        evening.run_until(at(12, day=1))
        assert evening.alerts == ["23:55", "00:05"]
        assert evening.given[-1][2] == "Snoozed · was due at 23:55"
        assert (item.due_date, item.complete, counts(item)) == (NEXT_DAY, False, (0, 1))
        assert evening.window._storage.get_snoozed_reminders() == {}

    def test_pressed_after_midnight(self, evening):
        daily(evening)
        evening.run_until(at(0, 3, day=1))
        evening.press("snooze", at(0, 3, day=1))
        evening.run_until(at(12, day=1))
        assert evening.alerts == ["23:55", "00:13"]

    def test_again_and_again_and_then_done(self, evening):
        item = daily(evening)
        evening.run_until(at(23, 55))
        for moment in (at(23, 55), at(0, 5, day=1), at(0, 15, day=1)):
            evening.press("snooze", moment)
            evening.run_until(moment + timedelta(minutes=10))
        assert evening.alerts == ["23:55", "00:05", "00:15", "00:25"]
        evening.press("done", at(0, 26, day=1))
        assert (item.due_date, item.complete, counts(item)) == (NEXT_DAY, False, (1, 0))

    def test_that_of_an_early_reminder_too(self, evening):
        evening.settings = PolicySettings(summary_enabled=False)
        daily(evening, at(23, 59))
        evening.run_until(at(23, 50), pressed="snooze", after=0)
        evening.window._config.notifications.snooze_minutes = 30
        evening.press("snooze", at(23, 50))
        evening.run_until(at(1, day=1))
        assert evening.alerts == ["23:50", "23:59", "00:20"]

    def test_until_quiet_hours_end(self, computer, clock):
        clock.now = at(21, 50)
        computer.settings = PolicySettings(
            summary_enabled=False, lead_enabled=False, quiet_allow_timed=False
        )
        daily(computer, at(21, 55))
        computer.run_until(at(21, 55))
        computer.press("snooze", at(21, 55))
        computer.run_until(at(7, 30, day=1))
        assert computer.alerts == ["21:55", "07:00"]

    def test_with_the_application_started_again_in_between(self, evening, clock):
        daily(evening)
        evening.run_until(at(23, 55))
        evening.press("snooze", at(23, 55))
        clock.now = at(8, day=1)
        evening.run_until(at(8, 5, day=1))
        assert evening.alerts == ["23:55", "08:00"]

    def test_the_last_day_too(self, evening):
        """Its end date closes the task at midnight, and nobody did it."""
        item = daily(evening, recurrence_end_date=DAY)
        evening.run_until(at(23, 55))
        evening.press("snooze", at(23, 55))
        evening.run_until(at(1, day=1))
        assert item.complete
        assert evening.alerts == ["23:55", "00:05"]

    @pytest.mark.parametrize("when", [at(23, 57), at(23, 59, 59)])
    @pytest.mark.parametrize("how", ["mark_done", "button", "delete", "retime", "by hand"])
    def test_not_once_the_task_was_done_or_changed(self, evening, clock, when, how):
        """Also in the last moment, where the task moves on at the next look."""
        item = daily(evening)
        evening.run_until(at(23, 55))
        evening.press("snooze", at(23, 55))
        evening.run_until(when)
        clock.now = when
        if how == "mark_done":
            item.mark_done(True)
        elif how == "button":
            evening.press("done", when)
        elif how == "delete":
            item.mark_deleted()
        elif how == "retime":
            item.due_time = time(23, 0)
            item.mark_updated()
        else:
            item.due_date = NEXT_DAY
            item.mark_updated()
        evening.run_until(at(1, day=1))
        assert evening.alerts == ["23:55"]
        assert evening.window._storage.get_snoozed_reminders() == {}

    def test_not_once_the_new_days_reminder_comes(self, computer, clock):
        """Left for an hour at 23:30, and due again at 0:20."""
        clock.now = at(0, 19)
        computer.settings = ONLY_DUE
        computer.window._config.notifications.snooze_minutes = 60
        daily(computer, at(0, 20))
        computer.run_until(at(0, 20))
        clock.now = at(23, 30)
        computer.press("snooze", at(23, 30))
        computer.run_until(at(2, day=1))
        assert computer.alerts == ["00:20", "00:20"]
        assert computer.given[-1][2] == "Due now · 00:20"

    def test_not_two_days_later(self, evening, clock):
        daily(evening)
        evening.run_until(at(23, 55))
        evening.press("snooze", at(23, 55))
        clock.now = at(8, day=2)
        evening.run_until(at(8, 5, day=2))
        assert evening.alerts == ["23:55"]

    def test_one_from_an_earlier_version_goes_when_the_task_moves_on(self, evening):
        """It did not say how many times were missed."""
        daily(evening)
        evening.run_until(at(23, 55))
        evening.press("snooze", at(23, 55))
        with evening.window._storage.transaction() as conn:
            conn.execute("UPDATE snoozed_reminders SET missed = NULL")
        evening.run_until(at(1, day=1))
        assert evening.alerts == ["23:55"]


class TestDone:
    def test_after_midnight_it_is_the_evening_before_that_is_done(self, evening):
        item = daily(evening)
        evening.run_until(at(0, 2, day=1))
        assert counts(item) == (0, 1)
        evening.press("done", at(0, 3, day=1))
        assert (item.due_date, item.complete, counts(item)) == (NEXT_DAY, False, (1, 0))
        assert evening.said == ['Done: "Lock up" — for yesterday, 23:55 · Ctrl+Z to undo']
        evening.run_until(at(23, 56, day=1))
        assert evening.alerts == ["23:55", "23:55"]

    def test_undo_takes_exactly_that_back(self, evening):
        item = daily(evening, recurrence_count=4, missed_recurrences=2)
        evening.run_until(at(0, 2, day=1))
        before = item.to_dict()
        evening.press("done", at(0, 3, day=1))
        stack = evening.window._undo_stack
        assert counts(item) == (5, 2)
        stack.undo()
        after = item.to_dict()
        assert after.pop("updated_at") > before.pop("updated_at")
        assert after == before
        assert evening.said[-1] == 'Not done: "Lock up" — for yesterday, 23:55'
        stack.redo()
        assert counts(item) == (5, 2)

    def test_undone_after_another_midnight_the_later_miss_stays(self, evening):
        item = daily(evening)
        evening.run_until(at(0, 2, day=1))
        evening.press("done", at(0, 3, day=1))
        evening.run_until(at(0, 1, day=2))
        assert counts(item) == (1, 1)
        evening.window._undo_stack.undo()
        assert counts(item) == (0, 2)

    def test_before_midnight_it_is_the_task_as_ever(self, evening):
        item = daily(evening)
        evening.run_until(at(23, 55))
        evening.press("done", at(23, 59, 59))
        assert (item.due_date, item.complete, counts(item)) == (DAY, True, (1, 0))

    def test_between_midnight_and_the_next_look(self, evening):
        """The task has not moved yet: it is done where it is, and the new
        day is still to come."""
        item = daily(evening)
        evening.run_until(at(23, 59))
        evening.press("done", at(0, 0, day=1))
        evening.run_until(at(23, 56, day=1))
        assert counts(item) == (1, 0)
        assert evening.alerts == ["23:55", "23:55"]

    @pytest.mark.parametrize("action", ["done", "snooze"])
    def test_on_one_that_was_done_in_the_list_the_new_day_is_left_alone(self, evening, action):
        item = daily(evening)
        evening.run_until(at(23, 57))
        item.mark_done(True)
        evening.run_until(at(0, 2, day=1))
        assert not item.complete
        evening.press(action, at(0, 3, day=1))
        assert (item.complete, counts(item)) == (False, (1, 0))
        assert evening.said == ["That task is already done"]
        assert evening.window._storage.get_snoozed_reminders() == {}

    def test_the_task_moved_by_hand_is_done_as_it_is(self, evening):
        item = daily(evening, recurrence_count=4)
        evening.run_until(at(23, 57))
        item.due_date = NEXT_DAY
        item.mark_updated()
        evening.run_until(at(0, 2, day=1))
        evening.press("done", at(0, 3, day=1))
        assert (item.complete, counts(item)) == (True, (5, 0))

    def test_the_last_of_a_number_of_times_finishes_the_task(self, evening):
        """As it does before midnight: nothing more comes the next evening."""
        item = daily(evening, recurrence_end_count=3, recurrence_count=2)
        evening.list.board_columns = ["To Do", "Done"]
        item.board_column = "To Do"
        evening.run_until(at(0, 2, day=1))
        before = item.to_dict()
        evening.press("done", at(0, 3, day=1))
        assert (item.complete, item.due_date, counts(item)) == (True, DAY, (3, 0))
        assert item.board_column == "Done"
        evening.window._undo_stack.undo()
        after = item.to_dict()
        assert {**after, "updated_at": 0} == {**before, "updated_at": 0}
        evening.window._undo_stack.redo()
        evening.run_until(at(23, 58, day=1))
        assert evening.alerts == ["23:55"]

    def test_the_one_before_the_end_date(self, evening):
        """The task was closed at midnight, undone; now somebody did it, and
        can say otherwise in the list."""
        item = daily(evening, recurrence_end_date=DAY)
        evening.run_until(at(0, 2, day=1))
        assert (item.complete, counts(item)) == (True, (0, 1))
        evening.press("done", at(0, 3, day=1))
        assert (item.complete, item.due_date, counts(item)) == (True, DAY, (1, 0))
        evening.press("done", at(0, 4, day=1))
        assert evening.said[-1] == "That task is already done"
        item.mark_done(False)
        assert counts(item) == (0, 0)

    def test_undone_before_the_end_date_it_is_missed_again(self, evening):
        item = daily(evening, recurrence_end_date=DAY)
        evening.run_until(at(0, 2, day=1))
        before = item.to_dict()
        evening.press("done", at(0, 3, day=1))
        evening.window._undo_stack.undo()
        assert {**item.to_dict(), "updated_at": 0} == {**before, "updated_at": 0}

    def test_a_task_by_the_minute(self, computer):
        """Its next time has come, and the notification of the one before
        is answered."""
        item = computer.every(5, at(9, 10))
        computer.run_until(at(9, 10))
        target = computer.given[-1][3]
        computer.run_until(at(9, 17))
        computer.window._on_notification_action("done", target)
        assert (item.complete, item.due_time, counts(item)) == (False, time(9, 15), (1, 0))
        assert computer.said == ['Done: "Stretch" — for 09:10 · Ctrl+Z to undo']

    def test_the_last_of_a_task_by_the_minute(self, computer):
        """It is finished at the time that was done; undone, it is at the
        later one again."""
        item = computer.every(5, at(9, 10), recurrence_end_count=1)
        computer.run_until(at(9, 10))
        target = computer.given[-1][3]
        computer.run_until(at(9, 17))
        computer.window._on_notification_action("done", target)
        assert (item.complete, item.due_time, counts(item)) == (True, time(9, 10), (1, 0))
        computer.window._undo_stack.undo()
        assert (item.complete, item.due_time, counts(item)) == (False, time(9, 15), (0, 1))

    def test_a_week_later(self, computer, clock):
        item = daily(computer, at(9, 10), recurrence_type="weekly")
        computer.settings = ONLY_DUE
        computer.run_until(at(9, 10))
        clock.now = at(8, day=7)
        computer.tick()
        computer.press("done", at(8, 1, day=7))
        assert (item.due_date, item.complete, counts(item)) == (
            DAY + timedelta(days=7),
            False,
            (1, 0),
        )
        assert computer.said == ['Done: "Lock up" — for Nov 12, 09:10 · Ctrl+Z to undo']


@pytest.mark.parametrize("done_first", [True, False])
def test_which_of_two_times_went_by_undone(computer, clock, done_first):
    """The task ends with the second, which nobody did: that alone does not
    make the first one undone."""
    item = daily(computer, recurrence_end_date=NEXT_DAY)
    clock.now = at(23, 57)
    if done_first:
        item.mark_done(True)
    for day in (1, 2):
        clock.now = at(0, 1, day=day)
        computer.tick()
    second = at(23, 55, day=1)
    assert item.complete and item.due_date == NEXT_DAY
    assert went_by_undone(item, AT_2355, second, 0) is not done_first
    assert went_by_undone(item, second, second, 0 if done_first else 1)


@pytest.mark.parametrize(
    ("kind", "interval", "earlier", "now", "day", "steps"),
    [
        ("daily", 1, date(2026, 11, 12), date(2026, 11, 13), None, 1),
        ("daily", 3, date(2026, 11, 12), date(2026, 11, 18), None, 2),
        ("daily", 3, date(2026, 11, 12), date(2026, 11, 17), None, 0),
        ("weekly", 1, date(2026, 11, 12), date(2026, 11, 26), None, 2),
        ("monthly", 1, date(2027, 1, 31), date(2027, 2, 28), 31, 1),
        ("monthly", 1, date(2027, 2, 28), date(2027, 3, 31), None, 1),
        ("monthly", 1, date(2027, 1, 30), date(2027, 4, 30), None, 3),
        ("yearly", 1, date(2028, 2, 29), date(2029, 2, 28), 29, 1),
        ("yearly", 4, date(2028, 2, 29), date(2032, 2, 29), None, 1),
        ("daily", 1, date(2026, 11, 13), date(2026, 11, 12), None, 0),
        ("daily", 1, date(2026, 11, 12), date(2026, 11, 12), None, 0),
    ],
)
def test_how_many_times_lie_between(kind, interval, earlier, now, day, steps):
    item = TodoItem(
        reminder="Pay",
        due_date=now,
        due_time=time(9),
        recurrence_type=kind,
        recurrence_interval=interval,
        recurrence_day=day,
    )
    nine = time(9)
    assert (
        occurrences_since(item, datetime.combine(earlier, nine), datetime.combine(now, nine))
        == steps
    )
    if steps:
        other = datetime.combine(earlier, time(8))
        assert occurrences_since(item, other, datetime.combine(now, nine)) == 0
