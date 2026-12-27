"""Tests for what followed a lead reminder (#64).

settle() and the counts are pure; the rest runs a real database, the real
notifier and the repeat rules, with the clock under the test's control.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, time, timedelta

import pytest

from pytodo_qt.core import models
from pytodo_qt.core.analytics import AnalyticsService
from pytodo_qt.core.config import PomodoroConfig, TimeBlockConfig
from pytodo_qt.core.database import SCHEMA_VERSION, DatabaseStorage
from pytodo_qt.core.models import Database, TodoItem, TodoList
from pytodo_qt.core.notification_policy import PolicySettings
from pytodo_qt.core.reminder_outcomes import (
    ReminderOutcome,
    ReminderOutcomes,
    count_outcomes,
    due_ms,
    settle,
    to_ms,
)
from pytodo_qt.gui.task_notifier import TaskNotifier

DAY = date(2026, 11, 12)  # a Thursday
NOW = datetime(2026, 11, 20, 12)


def at(hour: int, minute: int = 0, day: date = DAY) -> datetime:
    return datetime.combine(day, time(hour, minute))


def task(**fields) -> TodoItem:
    values = {"due_date": DAY, "due_time": time(15), "updated_at": 0, "created_at": 0}
    return TodoItem(reminder="Task", **{**values, **fields})


def outcome(**fields) -> ReminderOutcome:
    values = {"item_id": "x", "due_at": to_ms(at(15)), "shown_at": to_ms(at(14, 45))}
    return ReminderOutcome(**{**values, **fields})


def done(item: TodoItem, when: datetime) -> TodoItem:
    item.complete = True
    item.completed_at = to_ms(when)
    return item


class TestSettle:
    def test_an_open_task_has_no_outcome_yet(self):
        assert settle(outcome(), task()) == outcome()

    def test_a_done_task_is_recorded(self):
        settled = settle(outcome(), done(task(), at(14, 50)))
        assert settled == outcome(done_at=to_ms(at(14, 50)), done_for=to_ms(at(15)))

    def test_a_task_moved_and_done_days_later_is_recorded(self):
        moved = task(due_date=DAY + timedelta(days=5))
        settled = settle(outcome(), done(moved, at(10, day=DAY + timedelta(days=4))))
        assert settled is not None
        assert settled.done_at == to_ms(at(10, day=DAY + timedelta(days=4)))

    def test_a_task_done_with_no_due_time_left_is_recorded(self):
        settled = settle(outcome(), done(task(due_time=None), at(16)))
        assert settled is not None and settled.done_at == to_ms(at(16))

    def test_a_reopened_task_is_open_again(self):
        row = outcome(done_at=to_ms(at(14, 50)), done_for=to_ms(at(15)))
        assert settle(row, task()) == outcome()

    def test_a_completion_before_the_reminder_leaves_no_outcome(self):
        """Another device had it done; the sync came after the reminder."""
        assert settle(outcome(), done(task(), at(14, 30))) is None

    def test_a_completion_at_an_unknown_time_changes_nothing(self):
        assert settle(outcome(), task(complete=True)) == outcome()


class TestSettleRepeating:
    DAILY = {"recurrence_type": "daily", "recurrence_interval": 1}
    NEXT = DAY + timedelta(days=1)
    DONE = {"done_at": to_ms(at(14, 50)), "done_for": to_ms(at(15))}

    def test_going_on_to_the_next_day_keeps_the_outcome(self):
        row = outcome(**self.DONE)
        assert settle(row, task(due_date=self.NEXT, **self.DAILY)) == row

    def test_reopened_on_the_same_day_it_is_open_again(self):
        assert settle(outcome(**self.DONE), task(**self.DAILY)) == outcome()

    def test_done_after_its_due_time_is_done_later(self):
        settled = settle(outcome(), done(task(**self.DAILY), at(17)))
        assert settled is not None and settled.done_at == to_ms(at(17))

    def test_the_next_days_completion_is_not_this_ones(self):
        """The next day's reminder was not shown: the application was off."""
        later = DAY + timedelta(days=2)
        item = done(task(due_date=later, **self.DAILY), at(16, day=self.NEXT))
        assert settle(outcome(), item) == outcome()

    def test_the_next_days_completion_does_not_replace_this_ones(self):
        row = outcome(**self.DONE)
        item = done(task(due_date=self.NEXT, **self.DAILY), at(9, day=self.NEXT))
        assert settle(row, item) == row

    def test_a_weekly_task_can_be_done_days_later(self):
        item = task(recurrence_type="weekly")
        settled = settle(outcome(), done(item, at(23, 59, day=DAY + timedelta(days=6))))
        assert settled is not None and settled.done_at is not None
        assert settle(outcome(), done(item, at(0, day=DAY + timedelta(days=7)))) == outcome()

    def test_a_monthly_task_after_a_short_month(self):
        """Due Nov 30 for the 31st: the next is Dec 31, not Dec 30."""
        due = date(2026, 11, 30)
        row = outcome(due_at=to_ms(at(15, day=due)), shown_at=to_ms(at(14, 45, day=due)))
        item = task(due_date=due, recurrence_type="monthly", recurrence_day=31)
        settled = settle(row, done(item, at(10, day=date(2026, 12, 30))))
        assert settled is not None and settled.done_at is not None

    def test_a_task_that_repeats_by_the_minute_since_then(self):
        item = task(recurrence_type="minutely", recurrence_interval=30)
        settled = settle(outcome(), done(item, at(17)))
        assert settled is not None and settled.done_at == to_ms(at(17))

    def test_the_mark_at_the_end_of_the_repeats_is_not_a_completion(self):
        """A last occurrence left open is marked complete the day after."""
        item = done(task(recurrence_end_date=DAY, **self.DAILY), at(0, day=self.NEXT))
        assert settle(outcome(), item) == outcome()


class TestCounts:
    def test_on_time_later_and_not_done(self):
        rows = [
            outcome(done_at=to_ms(at(14, 50))),
            outcome(done_at=to_ms(at(15)) + 59_999),
            outcome(done_at=to_ms(at(15, 1))),
            outcome(),
        ]
        counted = count_outcomes(rows, NOW)
        assert (counted.total, counted.on_time, counted.later, counted.not_done) == (4, 2, 1, 1)

    def test_a_due_time_still_ahead_is_not_counted_even_if_done(self):
        rows = [outcome(done_at=to_ms(at(14, 50))), outcome()]
        assert count_outcomes(rows, at(14, 55)).total == 0
        assert count_outcomes(rows, at(15)).total == 0
        assert count_outcomes(rows, at(15, 1)).total == 2

    def test_only_the_last_30_days(self):
        shown = at(14, 45)
        assert count_outcomes([outcome()], shown + timedelta(days=30)).total == 1
        assert count_outcomes([outcome()], shown + timedelta(days=30, seconds=1)).total == 0

    @staticmethod
    def _typical(minutes: list[float]) -> float | None:
        shown = to_ms(at(14, 45))
        rows = [outcome(done_at=shown + int(m * 60_000)) for m in minutes]
        return count_outcomes(rows, NOW).typical_minutes

    def test_the_typical_time_is_the_median(self):
        assert self._typical([10, 11, 12, 13, 14, 16, 17, 18, 19, 900]) == 15

    def test_no_typical_time_for_few_done(self):
        assert self._typical([15] * 9) is None
        assert self._typical([15] * 10) == 15

    @pytest.mark.parametrize("minutes", [[1, 1, 1, 1, 10, 10, 10, 12, 12, 12]])
    def test_no_typical_time_where_many_are_far_below_it(self, minutes):
        assert self._typical(minutes) is None

    def test_no_typical_time_where_many_are_far_above_it(self):
        assert self._typical([10, 10, 10, 10, 10, 12, 300, 300, 300, 300]) is None

    def test_the_lead_is_that_of_the_latest_reminder(self):
        older = outcome(shown_at=to_ms(at(13)))
        assert count_outcomes([outcome(), older], NOW).lead_minutes == 15
        assert count_outcomes([older, outcome()], NOW).lead_minutes == 15


class TestSentences:
    def test_the_summary(self):
        assert ReminderOutcomes(20, 12, 4, 15.2).summary() == (
            "Reminders, last 30 days: 12 of 20 done by the due time, 4 done later, "
            "4 not done. Typically done 15 minutes after the reminder."
        )

    def test_nothing_is_said_of_what_did_not_happen(self):
        assert ReminderOutcomes(10, 10, 0, None).summary() == (
            "Reminders, last 30 days: 10 of 10 done by the due time."
        )

    def test_too_few_reminders_say_nothing(self):
        assert ReminderOutcomes(9, 9, 0, None).summary() is None
        assert ReminderOutcomes(9, 0, 9, None).suggestion() is None

    @pytest.mark.parametrize(
        ("minutes", "spoken"),
        [
            (0.4, "less than a minute"),
            (1, "1 minute"),
            (59.4, "59 minutes"),
            (59.6, "1 hour"),
            (125, "2 hours"),
            (1439.6, "1 day"),
            (2900, "2 days"),
        ],
    )
    def test_how_a_time_is_said(self, minutes, spoken):
        text = ReminderOutcomes(10, 10, 0, minutes).summary()
        assert text is not None and f"Typically done {spoken} after the reminder." in text

    def test_earlier_is_suggested_where_most_get_done_but_late(self):
        text = ReminderOutcomes(20, 3, 8, None, 15).suggestion()
        assert text is not None
        assert text.startswith("8 of the 11 tasks done after a reminder were done past their due")

    @pytest.mark.parametrize(
        "counts",
        [
            (20, 2, 8),  # half done: not most
            (20, 6, 6),  # half of the done late: not most
            (20, 15, 2),
            (20, 0, 0),
        ],
    )
    def test_earlier_is_not_suggested_otherwise(self, counts):
        assert ReminderOutcomes(*counts, None, 15).suggestion() is None

    def test_earlier_is_not_suggested_at_the_earliest_setting(self):
        assert ReminderOutcomes(20, 3, 8, None, 119).suggestion() is not None
        assert ReminderOutcomes(20, 3, 8, None, 119.99).suggestion() is None


class World:
    """The application's minute: remind, move repeating tasks on, save."""

    def __init__(self, storage: DatabaseStorage, monkeypatch) -> None:
        self.storage = storage
        self.database = Database()
        self.list = TodoList(name="List")
        self.database.lists[self.list.id] = self.list
        self.now = at(9)
        self.delivered: list[str] = []
        self.notifier = TaskNotifier(
            storage=storage,
            lists=lambda: [self.list],
            settings=lambda: PolicySettings(summary_enabled=False),
            time_blocks=TimeBlockConfig,
            time_format=lambda: "24h",
            deliver=self.deliver,
            clock=lambda: self.now,
        )
        world = self

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return world.now

        class Today(date):
            @classmethod
            def today(cls):
                return world.now.date()

        monkeypatch.setattr(models, "datetime", Clock)
        monkeypatch.setattr(models, "date", Today)
        monkeypatch.setattr(models, "_now_timestamp", lambda: to_ms(world.now))

    def deliver(self, title, body, target) -> None:
        self.delivered.append(title)

    def add(self, item: TodoItem) -> TodoItem:
        self.list.items[item.id] = item
        self.save()
        return item

    def save(self) -> None:
        self.storage.save_database(self.database)

    def tick(self, now: datetime) -> None:
        self.now = now
        self.notifier.evaluate()
        if models.advance_all_overdue_recurring(self.database):
            self.save()

    def complete(self, item: TodoItem, now: datetime, value: bool = True) -> None:
        self.now = now
        item.set_complete(value)
        self.save()

    def rows(self) -> list[tuple]:
        return [
            tuple(row)
            for row in self.storage.connection.execute(
                "SELECT due_at, shown_at, done_at FROM reminder_outcomes ORDER BY shown_at"
            )
        ]


@pytest.fixture
def world(qapp, tmp_path, monkeypatch):
    storage = DatabaseStorage(tmp_path / "test.db")
    yield World(storage, monkeypatch)
    storage.close()


class TestRecording:
    ROW = (to_ms(at(15)), to_ms(at(14, 45)), None)

    def test_a_reminder_shown_is_recorded_once(self, world):
        world.add(task())
        world.tick(at(14, 44))
        assert world.rows() == []
        world.tick(at(14, 45))
        world.tick(at(14, 46))
        world.tick(at(15))
        assert len(world.delivered) == 2  # the reminder, and the due-now alert
        assert world.rows() == [self.ROW]

    @pytest.mark.parametrize(
        "fields",
        [
            {"due_time_end": time(16)},
            {"due_time": None, "due_time_block": "afternoon"},
        ],
    )
    def test_meetings_and_time_blocks_are_left_out(self, world, fields):
        world.add(task(**fields))
        for minute in range(0, 24 * 60, 5):
            world.tick(at(0) + timedelta(minutes=minute))
        assert world.delivered
        assert world.rows() == []

    def test_a_task_edited_inside_its_lead_window_is_not_recorded(self, world):
        """Consumed by the log without being shown."""
        world.add(task(updated_at=to_ms(at(14, 50))))
        world.tick(at(14, 51))
        assert world.storage.get_fired_notifications()
        assert world.rows() == []

    def test_a_due_now_alert_alone_is_not_recorded(self, world):
        world.add(task())
        world.tick(at(15))
        assert len(world.delivered) == 1
        assert world.rows() == []

    def test_a_reminder_back_from_snooze_is_not_a_second_one(self, world):
        item = world.add(task())
        world.tick(at(14, 45))
        world.storage.snooze_reminder(
            (str(item.id), "lead", "2026-11-12T15:00"), at(14, 50).timestamp(), 0
        )
        world.tick(at(14, 50))
        assert len(world.delivered) == 2
        assert world.rows() == [self.ROW]

    def test_only_a_snoozed_reminder_is_not_recorded(self, world):
        """First shown before this version, so with no row of its own."""
        item = world.add(task())
        key = (str(item.id), "lead", "2026-11-12T15:00")
        world.storage.record_notifications([key])
        world.storage.snooze_reminder(key, at(14, 50).timestamp(), 0)
        world.tick(at(14, 50))
        assert len(world.delivered) == 1
        assert world.rows() == []

    def test_recording_a_reminder_again_keeps_its_outcome(self, world):
        item = world.add(task())
        world.tick(at(14, 45))
        world.complete(item, at(14, 50))
        world.storage.record_reminders_shown([(str(item.id), to_ms(at(15)))], to_ms(at(14, 55)))
        assert world.rows() == [(*self.ROW[:2], to_ms(at(14, 50)))]

    def test_a_reminder_that_could_not_be_shown_is_not_recorded(self, world, monkeypatch):
        def fail(*_args):
            raise RuntimeError("no display")

        monkeypatch.setattr(world.notifier, "_deliver", fail)
        world.add(task())
        with pytest.raises(RuntimeError):
            world.tick(at(14, 45))
        assert world.rows() == []

    def test_a_failure_to_record_does_not_stop_the_evaluation(self, world, monkeypatch):
        def fail(*_args):
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(world.storage, "record_reminders_shown", fail)
        world.add(task())
        world.tick(at(14, 45))
        assert world.delivered == ["Task"]


class TestThroughTheDays:
    def test_done_then_undone_then_done_late(self, world):
        item = world.add(task())
        world.tick(at(14, 45))
        world.complete(item, at(14, 50))
        assert world.rows()[0][2] == to_ms(at(14, 50))
        world.complete(item, at(14, 55), value=False)
        assert world.rows()[0][2] is None
        world.complete(item, at(18))
        assert world.rows()[0][2] == to_ms(at(18))

    @pytest.mark.parametrize(("kind", "step"), [("daily", 1), ("weekly", 7)])
    def test_a_repeating_task_keeps_each_outcome(self, world, kind, step):
        """On time, late, not done, on time, as the application runs it."""
        item = world.add(task(recurrence_type=kind))
        done_at = {0: time(14, 50), step: time(17), 3 * step: time(14, 50)}
        for offset in range(4 * step):
            day = DAY + timedelta(days=offset)
            for moment in (time(0, 1), time(14, 45), time(14, 50), time(15, 1), time(17)):
                if done_at.get(offset) == moment:
                    world.complete(item, datetime.combine(day, moment))
                world.tick(datetime.combine(day, moment))
        counted = AnalyticsService(world.storage.connection).reminder_outcomes(
            at(23, day=DAY + timedelta(days=4 * step - 1))
        )
        assert (counted.total, counted.on_time, counted.later) == (4, 2, 1)

    def test_the_repeats_running_out_is_not_a_completion(self, world):
        item = world.add(task(recurrence_type="daily", recurrence_end_date=DAY))
        for moment in (at(14, 45), at(15, 1), at(0, 1, day=DAY + timedelta(days=1))):
            world.tick(moment)
        assert item.complete
        assert world.rows() == [(to_ms(at(15)), to_ms(at(14, 45)), None)]

    def test_a_moved_task_is_judged_by_its_latest_reminder(self, world):
        item = world.add(task())
        world.tick(at(14, 45))
        item.due_time = time(18)
        item.updated_at = to_ms(at(14, 50))
        world.save()
        world.tick(at(17, 45))
        world.complete(item, at(17, 50))
        assert [row[2] for row in world.rows()] == [None, to_ms(at(17, 50))]

    def test_a_completion_before_the_reminder_removes_the_row(self, world):
        item = world.add(task())
        world.tick(at(14, 45))
        done(item, at(14, 30))
        world.save()
        assert world.rows() == []

    def test_a_task_that_is_gone_leaves_the_others_settled(self, world):
        gone, kept = world.add(task()), world.add(task())
        world.tick(at(14, 45))
        del world.list.items[gone.id]
        world.complete(kept, at(14, 50))
        assert sorted(row[2] is None for row in world.rows()) == [False, True]


class TestStorage:
    def test_old_outcomes_are_deleted(self, world):
        world.add(task())
        world.tick(at(14, 45))
        world.tick(at(14, 44, day=DAY + timedelta(days=30)))
        assert len(world.rows()) == 1
        world.tick(at(14, 46, day=DAY + timedelta(days=31)))
        assert world.rows() == []

    def test_clear_deletes_them(self, world):
        world.add(task())
        world.tick(at(14, 45))
        world.storage.clear()
        assert world.rows() == []

    def test_what_is_deleted_is_overwritten(self, world):
        assert world.storage.connection.execute("PRAGMA secure_delete").fetchone()[0] == 1

    def test_the_table_holds_no_text(self, world):
        columns = world.storage.connection.execute("PRAGMA table_info(reminder_outcomes)")
        assert [row["name"] for row in columns] == [
            "item_id",
            "due_at",
            "shown_at",
            "done_at",
            "done_for",
        ]

    def test_a_database_of_the_version_before_gains_the_table(self, tmp_path):
        storage = DatabaseStorage(tmp_path / "old.db")
        storage.open()
        storage.close()
        raw = sqlite3.connect(tmp_path / "old.db")
        raw.execute("DROP TABLE reminder_outcomes")
        raw.execute("UPDATE metadata SET value = '27' WHERE key = 'schema_version'")
        raw.commit()
        raw.close()
        storage.open()
        try:
            assert storage.get_schema_version() == SCHEMA_VERSION
            assert storage.connection.execute("SELECT * FROM reminder_outcomes").fetchall() == []
            storage._migrate_schema_to_28()
            assert storage.get_schema_version() == SCHEMA_VERSION
        finally:
            storage.close()


def fill(storage: DatabaseStorage, *, on_time: int, later: int, open_: int) -> list[TodoItem]:
    """Tasks reminded of yesterday, with their outcomes."""
    database, todo_list = Database(), TodoList(name="List")
    database.lists[todo_list.id] = todo_list
    yesterday = date.today() - timedelta(days=1)
    items = []
    for index in range(on_time + later + open_):
        item = task(due_date=yesterday)
        todo_list.items[item.id] = item
        items.append(item)
        if index < on_time + later:
            done(item, at(14, 50, day=yesterday) if index < on_time else at(15, 5, day=yesterday))
    due = due_ms(items[0])
    assert due is not None
    storage.record_reminders_shown([(str(item.id), due) for item in items], due - 15 * 60_000)
    storage.save_database(database)
    return items


class TestWhereItIsShown:
    @pytest.fixture
    def storage(self, tmp_path):
        storage = DatabaseStorage(tmp_path / "test.db")
        storage.open()
        yield storage
        storage.close()

    def test_a_deleted_task_is_not_counted(self, storage):
        items = fill(storage, on_time=2, later=1, open_=1)
        storage.delete_item(items[0].id)
        counted = AnalyticsService(storage.connection).reminder_outcomes()
        assert (counted.total, counted.on_time, counted.later) == (3, 1, 1)

    def test_the_suggestions_hold_the_advice_and_no_comparison(self, storage):
        fill(storage, on_time=1, later=9, open_=2)
        suggestions = AnalyticsService(storage.connection).improvement_suggestions()
        assert [s for s in suggestions if "An earlier reminder" in s]
        assert not [s for s in suggestions if "otified" in s or "helping" in s]

    @staticmethod
    def _texts(qtbot, storage) -> list[str]:
        from PyQt6.QtWidgets import QGroupBox, QLabel

        from pytodo_qt.gui.dialogs.focus_stats import FocusStatsDialog

        dialog = FocusStatsDialog(
            AnalyticsService(storage.connection), Database(), PomodoroConfig()
        )
        qtbot.addWidget(dialog)
        return [
            label.text()
            for group in dialog.findChildren(QGroupBox)
            if group.title() == "Insights"
            for label in group.findChildren(QLabel)
        ]

    def test_the_dialog_shows_it_without_a_focus_session(self, qtbot, storage):
        fill(storage, on_time=1, later=9, open_=2)
        texts = self._texts(qtbot, storage)
        assert texts[0].startswith("Reminders, last 30 days: 1 of 12 done by the due time")
        assert "An earlier reminder" in texts[-1]

    def test_the_dialog_shows_it_once_beside_focus_sessions(self, qtbot, storage):
        from uuid import uuid4

        from pytodo_qt.core.models import FocusSession

        fill(storage, on_time=1, later=9, open_=2)
        today = date.today().isoformat()
        storage.save_focus_session(
            FocusSession(
                item_id=uuid4(),
                list_id=uuid4(),
                start_time=f"{today}T10:00:00",
                end_time=f"{today}T10:25:00",
                duration_seconds=1500,
                date=today,
            )
        )
        texts = self._texts(qtbot, storage)
        assert len([t for t in texts if t.startswith("Reminders, last")]) == 1
        assert len([t for t in texts if "An earlier reminder" in t]) == 1

    def test_the_dialog_says_nothing_of_few_reminders(self, qtbot, storage):
        fill(storage, on_time=9, later=0, open_=0)
        assert self._texts(qtbot, storage) == []
