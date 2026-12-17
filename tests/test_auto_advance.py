"""Tests for auto-advancing overdue recurring items."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest

from pytodo_qt.core import models
from pytodo_qt.core.models import (
    Database,
    TodoItem,
    advance_all_overdue_recurring,
    advance_overdue_recurring,
    create_todo_item,
    create_todo_list,
    cycle_completed_recurring,
    format_recurrence,
)


class _MockDate(date):
    """Date subclass that overrides today()."""

    _today: date

    @classmethod
    def today(cls) -> date:
        return cls._today


class TestAdvanceOverdueRecurring:
    """Pure model tests for advance_overdue_recurring()."""

    def test_not_recurring_unchanged(self):
        """Non-recurring items are not advanced."""
        item = create_todo_item("Task")
        item.due_date = date.today() - timedelta(days=1)
        assert not advance_overdue_recurring(item)
        assert item.missed_recurrences == 0

    def test_completed_unchanged(self):
        """Completed recurring items are not advanced."""
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.due_date = date.today() - timedelta(days=1)
        item.complete = True
        assert not advance_overdue_recurring(item)

    def test_no_due_date_unchanged(self):
        """Recurring items without due_date are not advanced."""
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        assert item.due_date is None
        assert not advance_overdue_recurring(item)

    def test_not_overdue_unchanged(self):
        """Recurring items due tomorrow are not advanced."""
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.due_date = date.today() + timedelta(days=1)
        assert not advance_overdue_recurring(item)
        assert item.missed_recurrences == 0

    def test_exhausted_by_count_unchanged(self):
        """Items at count limit are not advanced."""
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.due_date = date.today() - timedelta(days=1)
        item.recurrence_end_count = 5
        item.recurrence_count = 5
        assert not advance_overdue_recurring(item)

    def test_overdue_daily_advances(self):
        """Overdue daily item gets advanced to next valid date."""
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.recurrence_interval = 1
        item.due_date = date.today() - timedelta(days=3)
        old_date = item.due_date

        assert advance_overdue_recurring(item)
        assert item.due_date > old_date
        assert item.due_date == date.today()
        assert item.missed_recurrences == 3
        assert not item.complete

    def test_overdue_weekly_advances(self):
        """Overdue weekly item advances preserving weekday."""
        item = create_todo_item("Task")
        item.recurrence_type = "weekly"
        item.recurrence_interval = 1
        item.due_date = date.today() - timedelta(days=14)
        original_weekday = item.due_date.weekday()

        assert advance_overdue_recurring(item)
        assert item.due_date >= date.today()
        assert item.due_date.weekday() == original_weekday

    def test_overdue_monthly_advances(self):
        """Overdue monthly item advances to the latest date that has come."""
        item = create_todo_item("Task")
        item.recurrence_type = "monthly"
        item.recurrence_interval = 1
        item.due_date = date.today() - timedelta(days=45)

        assert advance_overdue_recurring(item)
        assert date.today() - timedelta(days=31) < item.due_date <= date.today()

    def test_missed_count_incremented(self):
        """missed_recurrences goes from 0 to 1."""
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.due_date = date.today() - timedelta(days=1)
        assert item.missed_recurrences == 0

        advance_overdue_recurring(item)
        assert item.missed_recurrences == 1

    def test_missed_count_cumulative(self):
        """missed_recurrences accumulates from existing count."""
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.due_date = date.today() - timedelta(days=1)
        item.missed_recurrences = 3

        advance_overdue_recurring(item)
        assert item.missed_recurrences == 4

    def test_recurrence_count_not_incremented(self):
        """recurrence_count (completions) must NOT change."""
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.due_date = date.today() - timedelta(days=1)
        item.recurrence_count = 5

        advance_overdue_recurring(item)
        assert item.recurrence_count == 5

    def test_mark_updated_called(self):
        """updated_at timestamp changes after advance."""
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.due_date = date.today() - timedelta(days=1)
        old_updated = item.updated_at

        # Ensure enough time difference
        import time as _time_mod

        _time_mod.sleep(0.002)
        advance_overdue_recurring(item)
        assert item.updated_at > old_updated

    def test_exhausted_by_end_date_marks_complete(self):
        """If next_due exceeds end_date, item becomes complete with a timestamp."""
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.due_date = date.today() - timedelta(days=1)
        # End date is yesterday — next_due (tomorrow) will exceed it
        item.recurrence_end_date = date.today() - timedelta(days=1)
        assert item.completed_at is None

        assert advance_overdue_recurring(item)
        assert item.complete
        assert item.missed_recurrences == 1
        # Auto-completion writes a real completion timestamp.
        assert item.completed_at is not None
        assert item.completed_at > 0

    def test_due_time_preserved_daily(self):
        """due_time is preserved after daily advance (only date changes)."""
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.due_date = date.today() - timedelta(days=1)
        item.due_time = time(14, 30)

        advance_overdue_recurring(item)
        assert item.due_time == time(14, 30)

    def test_idempotent_after_advance(self):
        """After advancing, calling again returns False (no longer overdue)."""
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.due_date = date.today() - timedelta(days=1)

        assert advance_overdue_recurring(item)
        assert not advance_overdue_recurring(item)

    def test_minutely_updates_due_time(self, monkeypatch):
        """Minutely advance must update both due_date and due_time."""
        from datetime import datetime as real_datetime

        now = real_datetime(2026, 3, 23, 14, 0, 0)
        monkeypatch.setattr(
            "pytodo_qt.core.models.datetime",
            type("DT", (real_datetime,), {"now": classmethod(lambda cls: now)}),
        )

        item = create_todo_item("Task")
        item.recurrence_type = "minutely"
        item.recurrence_interval = 25
        item.due_date = date(2026, 3, 23)
        item.due_time = time(13, 0)  # 1 hour ago

        assert advance_overdue_recurring(item)
        # Should jump to next future occurrence, not stay at 13:00
        assert item.due_time is not None
        assert item.due_time > time(14, 0)  # Must be after "now"
        assert item.due_date == date(2026, 3, 23)

    def test_minutely_missed_count_correct(self, monkeypatch):
        """Minutely advance counts all missed intervals, not just 1."""
        from datetime import datetime as real_datetime

        now = real_datetime(2026, 3, 23, 15, 0, 0)
        monkeypatch.setattr(
            "pytodo_qt.core.models.datetime",
            type("DT", (real_datetime,), {"now": classmethod(lambda cls: now)}),
        )

        item = create_todo_item("Task")
        item.recurrence_type = "minutely"
        item.recurrence_interval = 25
        item.due_date = date(2026, 3, 23)
        item.due_time = time(13, 0)  # 2 hours = 120 min ago → 4 missed (25, 50, 75, 100)
        item.missed_recurrences = 0

        assert advance_overdue_recurring(item)
        # 120 min / 25 min = 4.8 → 4 missed intervals
        assert item.missed_recurrences == 4

    def test_minutely_idempotent_after_advance(self, monkeypatch):
        """After minutely advance, calling again returns False."""
        from datetime import datetime as real_datetime

        fake_today = date(2026, 3, 23)
        now = real_datetime(2026, 3, 23, 14, 30, 0)
        monkeypatch.setattr(
            "pytodo_qt.core.models.datetime",
            type("DT", (real_datetime,), {"now": classmethod(lambda cls: now)}),
        )
        monkeypatch.setattr(
            "pytodo_qt.core.models.date",
            type("D", (date,), {"today": classmethod(lambda cls: fake_today)}),
        )

        item = create_todo_item("Task")
        item.recurrence_type = "minutely"
        item.recurrence_interval = 25
        item.due_date = date(2026, 3, 23)
        item.due_time = time(14, 0)

        assert advance_overdue_recurring(item)
        assert not advance_overdue_recurring(item)

    def test_minutely_hourly_missed_count(self, monkeypatch):
        """Hourly (60-min) recurring after 3 hours = 3 missed, not 57."""
        from datetime import datetime as real_datetime

        now = real_datetime(2026, 3, 23, 21, 42, 0)
        monkeypatch.setattr(
            "pytodo_qt.core.models.datetime",
            type("DT", (real_datetime,), {"now": classmethod(lambda cls: now)}),
        )

        item = create_todo_item("Task")
        item.recurrence_type = "minutely"
        item.recurrence_interval = 60
        item.due_date = date(2026, 3, 23)
        item.due_time = time(18, 42)  # 3 hours ago

        assert advance_overdue_recurring(item)
        assert item.missed_recurrences == 3
        # Next due should be in the future, same day
        assert item.due_date == date(2026, 3, 23)
        assert item.due_time is not None
        assert item.due_time > time(21, 42)


class TestMinutelyAdvanceGoesToTheNextOccurrence:
    """A task repeating every N minutes that is missed moves on to the
    first occurrence after the present time. A running application
    advances it within moments of its due time; it then goes one
    interval on, not two."""

    @staticmethod
    def _at(monkeypatch, now):
        from datetime import datetime as real_datetime

        monkeypatch.setattr(
            "pytodo_qt.core.models.datetime",
            type("DT", (real_datetime,), {"now": classmethod(lambda cls: now)}),
        )
        monkeypatch.setattr(
            "pytodo_qt.core.models.date",
            type("D", (date,), {"today": classmethod(lambda cls: now.date())}),
        )

    @staticmethod
    def _every(minutes, due_date, due_time):
        item = create_todo_item("Task")
        item.recurrence_type = "minutely"
        item.recurrence_interval = minutes
        item.due_date = due_date
        item.due_time = due_time
        return item

    def test_advanced_a_moment_after_its_due_time(self, monkeypatch):
        from datetime import datetime

        self._at(monkeypatch, datetime(2026, 3, 23, 14, 10, 2))
        item = self._every(25, date(2026, 3, 23), time(14, 10))

        assert advance_overdue_recurring(item)
        assert (item.due_date, item.due_time) == (date(2026, 3, 23), time(14, 35))
        assert item.missed_recurrences == 1

    def test_advanced_within_its_first_interval(self, monkeypatch):
        from datetime import datetime

        self._at(monkeypatch, datetime(2026, 3, 23, 14, 30, 0))
        item = self._every(25, date(2026, 3, 23), time(14, 10))

        assert advance_overdue_recurring(item)
        assert item.due_time == time(14, 35)
        assert item.missed_recurrences == 1

    def test_advanced_one_interval_late(self, monkeypatch):
        """14:25 has gone by as well; the next one is 14:50."""
        from datetime import datetime

        self._at(monkeypatch, datetime(2026, 3, 23, 14, 30, 0))
        item = self._every(25, date(2026, 3, 23), time(14, 0))

        assert advance_overdue_recurring(item)
        assert item.due_time == time(14, 50)
        assert item.missed_recurrences == 1

    def test_advanced_at_the_moment_of_a_later_occurrence(self, monkeypatch):
        """An occurrence at the present time is not after it."""
        from datetime import datetime

        self._at(monkeypatch, datetime(2026, 3, 23, 14, 35, 0))
        item = self._every(25, date(2026, 3, 23), time(14, 10))

        assert advance_overdue_recurring(item)
        assert item.due_time == time(15, 0)

    def test_left_alone_it_comes_due_at_every_interval(self, monkeypatch):
        """Advanced each time just after it comes due, as a running
        application does: no occurrence is passed over."""
        from datetime import datetime

        item = self._every(25, date(2026, 3, 23), time(14, 10))
        due_times = []
        for _ in range(4):
            assert item.due_date is not None and item.due_time is not None
            due = datetime.combine(item.due_date, item.due_time)
            self._at(monkeypatch, due + timedelta(seconds=1))
            assert advance_overdue_recurring(item)
            due_times.append(item.due_time)

        assert due_times == [time(14, 35), time(15, 0), time(15, 25), time(15, 50)]
        assert item.missed_recurrences == 4

    def test_goes_over_midnight(self, monkeypatch):
        from datetime import datetime

        self._at(monkeypatch, datetime(2026, 3, 23, 23, 50, 5))
        item = self._every(25, date(2026, 3, 23), time(23, 50))

        assert advance_overdue_recurring(item)
        assert (item.due_date, item.due_time) == (date(2026, 3, 24), time(0, 15))

    def test_every_minute(self, monkeypatch):
        from datetime import datetime

        self._at(monkeypatch, datetime(2026, 3, 23, 9, 0, 20))
        item = self._every(1, date(2026, 3, 23), time(9, 0))

        assert advance_overdue_recurring(item)
        assert item.due_time == time(9, 1)


class TestAdvanceAllOverdueRecurring:
    """Database-level scan tests."""

    def test_empty_db_returns_zero(self):
        """Empty database returns 0."""
        db = Database()
        assert advance_all_overdue_recurring(db) == 0

    def test_mixed_items_advances_only_overdue_recurring(self):
        """Only overdue recurring items are advanced."""
        db = Database()
        lst = create_todo_list("Test")

        # Normal item (not recurring) — should NOT advance
        normal = create_todo_item("Normal")
        normal.due_date = date.today() - timedelta(days=1)
        lst.add_item(normal)

        # Recurring but not overdue — should NOT advance
        future = create_todo_item("Future")
        future.recurrence_type = "daily"
        future.due_date = date.today() + timedelta(days=1)
        lst.add_item(future)

        # Overdue recurring — SHOULD advance
        overdue = create_todo_item("Overdue")
        overdue.recurrence_type = "daily"
        overdue.due_date = date.today() - timedelta(days=2)
        lst.add_item(overdue)

        db.add_list(lst)
        assert advance_all_overdue_recurring(db) == 1
        assert overdue.missed_recurrences == 2
        assert normal.missed_recurrences == 0
        assert future.missed_recurrences == 0

    def test_advances_across_multiple_lists(self):
        """Items in different lists all get advanced."""
        db = Database()

        lst1 = create_todo_list("List 1")
        item1 = create_todo_item("A")
        item1.recurrence_type = "daily"
        item1.due_date = date.today() - timedelta(days=1)
        lst1.add_item(item1)
        db.add_list(lst1)

        lst2 = create_todo_list("List 2")
        item2 = create_todo_item("B")
        item2.recurrence_type = "weekly"
        item2.due_date = date.today() - timedelta(days=10)
        lst2.add_item(item2)
        db.add_list(lst2)

        assert advance_all_overdue_recurring(db) == 2

    def test_deleted_items_skipped(self):
        """Deleted recurring overdue items are ignored."""
        db = Database()
        lst = create_todo_list("Test")
        item = create_todo_item("Deleted")
        item.recurrence_type = "daily"
        item.due_date = date.today() - timedelta(days=1)
        item.mark_deleted()
        lst.add_item(item)
        db.add_list(lst)

        assert advance_all_overdue_recurring(db) == 0

    def test_deleted_lists_skipped(self):
        """Items in deleted lists are ignored."""
        db = Database()
        lst = create_todo_list("Deleted List")
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.due_date = date.today() - timedelta(days=1)
        lst.add_item(item)
        lst.mark_deleted()
        db.add_list(lst)

        assert advance_all_overdue_recurring(db) == 0


class TestMissedRecurrencesSerialization:
    """Serialization and persistence tests."""

    def test_to_dict_includes_field(self):
        """missed_recurrences appears in dict."""
        item = create_todo_item("Task")
        item.missed_recurrences = 3
        d = item.to_dict()
        assert d["missed_recurrences"] == 3

    def test_from_dict_reads_field(self):
        """Field loaded correctly from dict."""
        item = create_todo_item("Task")
        item.missed_recurrences = 5
        d = item.to_dict()
        restored = TodoItem.from_dict(d)
        assert restored.missed_recurrences == 5

    def test_from_dict_defaults_to_zero(self):
        """Old data without field defaults to 0."""
        d = create_todo_item("Task").to_dict()
        del d["missed_recurrences"]
        restored = TodoItem.from_dict(d)
        assert restored.missed_recurrences == 0

    def test_schema_migration_v15(self, tmp_path: Path):
        """Database migration adds column with default 0."""
        from pytodo_qt.core.database import SCHEMA_VERSION, DatabaseStorage

        storage = DatabaseStorage(tmp_path / "test.db")
        storage.open()
        assert storage.get_schema_version() == SCHEMA_VERSION

        # Verify column exists
        cursor = storage.connection.execute("PRAGMA table_info(items)")
        columns = [row[1] for row in cursor.fetchall()]
        assert "missed_recurrences" in columns
        storage.close()

    def test_sqlite_save_load_roundtrip(self, tmp_path: Path):
        """SQLite save and load preserves missed_recurrences."""
        from pytodo_qt.core.database import DatabaseStorage

        storage = DatabaseStorage(tmp_path / "test.db")
        storage.open()

        lst = create_todo_list("Test")
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.missed_recurrences = 7
        lst.add_item(item)

        db = Database()
        db.add_list(lst)
        storage.save_database(db)

        loaded = storage.load_database()
        loaded_list = next(iter(loaded.lists.values()))
        loaded_item = next(iter(loaded_list.items.values()))
        assert loaded_item.missed_recurrences == 7
        storage.close()


class TestMissedRecurrencesDisplay:
    """Display formatting tests."""

    def test_format_recurrence_with_missed(self):
        """format_recurrence shows missed count."""
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.missed_recurrences = 2
        text = format_recurrence(item)
        assert "(2 missed)" in text

    def test_format_recurrence_without_missed(self):
        """format_recurrence doesn't show missed when 0."""
        item = create_todo_item("Task")
        item.recurrence_type = "daily"
        item.missed_recurrences = 0
        text = format_recurrence(item)
        assert "missed" not in text


class TestCycleCompletedRecurring:
    """Tests for cycle_completed_recurring() — cycling completed items at next due date."""

    def test_completed_daily_stays_complete_same_day(self, monkeypatch):
        """A daily item completed today should NOT cycle until tomorrow."""
        today = date(2026, 3, 18)
        monkeypatch.setattr(
            "pytodo_qt.core.models.date",
            type("D", (date,), {"today": classmethod(lambda cls: today)}),
        )

        lst = create_todo_list("Tasks")
        item = create_todo_item("Take meds", due_date=today)
        item.recurrence_type = "daily"
        item.complete = True
        item.recurrence_count = 1
        lst.add_item(item)

        result = cycle_completed_recurring(item, lst)
        assert result is False
        assert item.complete is True  # Still complete

    def test_completed_daily_cycles_next_day(self, monkeypatch):
        """A daily item completed yesterday should cycle when tomorrow arrives."""
        yesterday = date(2026, 3, 17)
        today = date(2026, 3, 18)
        monkeypatch.setattr(
            "pytodo_qt.core.models.date",
            type("D", (date,), {"today": classmethod(lambda cls: today)}),
        )

        lst = create_todo_list("Tasks")
        item = create_todo_item("Take meds", due_date=yesterday)
        item.recurrence_type = "daily"
        item.complete = True
        item.recurrence_count = 1
        lst.add_item(item)

        result = cycle_completed_recurring(item, lst)
        assert result is True
        assert item.complete is False
        assert item.due_date >= today

    def test_cycle_clears_completed_at(self, monkeypatch):
        """A cycled recurring item starts a fresh cycle: completed_at must be None."""
        yesterday = date(2026, 3, 17)
        today = date(2026, 3, 18)
        monkeypatch.setattr(
            "pytodo_qt.core.models.date",
            type("D", (date,), {"today": classmethod(lambda cls: today)}),
        )

        lst = create_todo_list("Tasks")
        item = create_todo_item("Take meds", due_date=yesterday)
        item.recurrence_type = "daily"
        item.complete = True
        item.completed_at = 1_700_000_000_000  # Previous cycle's timestamp
        item.recurrence_count = 1
        lst.add_item(item)

        cycle_completed_recurring(item, lst)
        # New cycle is a fresh instance — no completion timestamp.
        assert item.complete is False
        assert item.completed_at is None

    def test_cycle_clears_subtask_completed_at(self, monkeypatch):
        """Cycling resets each non-recurring subtask's completed_at to None."""
        yesterday = date(2026, 3, 17)
        today = date(2026, 3, 18)
        monkeypatch.setattr(
            "pytodo_qt.core.models.date",
            type("D", (date,), {"today": classmethod(lambda cls: today)}),
        )

        lst = create_todo_list("Tasks")
        parent = create_todo_item("Take meds", due_date=yesterday)
        parent.recurrence_type = "daily"
        parent.complete = True
        parent.completed_at = 1_700_000_000_000
        parent.recurrence_count = 1
        lst.add_item(parent)

        sub = create_todo_item("Morning dose")
        sub.parent_id = parent.id
        sub.complete = True
        sub.completed_at = 1_700_000_000_500
        lst.add_item(sub)

        cycle_completed_recurring(parent, lst)
        assert sub.complete is False
        assert sub.completed_at is None

    def test_cycle_resets_subtask_completions(self, monkeypatch):
        """Cycling a parent resets all non-recurring subtask completions."""
        yesterday = date(2026, 3, 17)
        today = date(2026, 3, 18)
        monkeypatch.setattr(
            "pytodo_qt.core.models.date",
            type("D", (date,), {"today": classmethod(lambda cls: today)}),
        )

        lst = create_todo_list("Tasks")
        parent = create_todo_item("Take meds", due_date=yesterday)
        parent.recurrence_type = "daily"
        parent.complete = True
        parent.recurrence_count = 1
        lst.add_item(parent)

        sub1 = create_todo_item("Morning dose")
        sub1.parent_id = parent.id
        sub1.complete = True
        lst.add_item(sub1)

        sub2 = create_todo_item("Evening dose")
        sub2.parent_id = parent.id
        sub2.complete = True
        lst.add_item(sub2)

        result = cycle_completed_recurring(parent, lst)
        assert result is True
        assert sub1.complete is False
        assert sub2.complete is False

    def test_cycle_preserves_independently_recurring_subtasks(self, monkeypatch):
        """Subtasks with their own recurrence are NOT reset by parent cycling."""
        yesterday = date(2026, 3, 17)
        today = date(2026, 3, 18)
        monkeypatch.setattr(
            "pytodo_qt.core.models.date",
            type("D", (date,), {"today": classmethod(lambda cls: today)}),
        )

        lst = create_todo_list("Tasks")
        parent = create_todo_item("Take meds", due_date=yesterday)
        parent.recurrence_type = "daily"
        parent.complete = True
        parent.recurrence_count = 1
        lst.add_item(parent)

        sub = create_todo_item("Morning dose", due_date=yesterday)
        sub.parent_id = parent.id
        sub.recurrence_type = "daily"  # Has its own recurrence
        sub.complete = True
        lst.add_item(sub)

        cycle_completed_recurring(parent, lst)
        # Independently recurring subtask keeps its state
        assert sub.complete is True

    def test_cycle_resets_board_column_to_inbox(self, monkeypatch):
        """Cycled item moves from Done back to first column."""
        yesterday = date(2026, 3, 17)
        today = date(2026, 3, 18)
        monkeypatch.setattr(
            "pytodo_qt.core.models.date",
            type("D", (date,), {"today": classmethod(lambda cls: today)}),
        )

        lst = create_todo_list("Tasks")
        item = create_todo_item("Daily standup", due_date=yesterday)
        item.recurrence_type = "daily"
        item.complete = True
        item.board_column = "Done"  # In completion column
        lst.add_item(item)

        cycle_completed_recurring(item, lst)
        assert item.board_column == "To Do"

    def test_cycle_resets_to_in_progress_with_work_history(self, monkeypatch):
        """Cycled item with pomodoro time goes to In Progress, not To Do."""
        yesterday = date(2026, 3, 17)
        today = date(2026, 3, 18)
        monkeypatch.setattr(
            "pytodo_qt.core.models.date",
            type("D", (date,), {"today": classmethod(lambda cls: today)}),
        )

        lst = create_todo_list("Tasks")
        item = create_todo_item("Focus work", due_date=yesterday)
        item.recurrence_type = "daily"
        item.complete = True
        item.time_spent = 1500  # Has pomodoro history
        item.board_column = "Done"
        lst.add_item(item)

        cycle_completed_recurring(item, lst)
        assert item.board_column == "In Progress"

    def test_exhausted_recurrence_does_not_cycle(self, monkeypatch):
        """Exhausted recurring items stay complete permanently."""
        yesterday = date(2026, 3, 17)
        today = date(2026, 3, 18)
        monkeypatch.setattr(
            "pytodo_qt.core.models.date",
            type("D", (date,), {"today": classmethod(lambda cls: today)}),
        )

        lst = create_todo_list("Tasks")
        item = create_todo_item("Limited task", due_date=yesterday)
        item.recurrence_type = "daily"
        item.complete = True
        item.recurrence_count = 5
        item.recurrence_end_count = 5  # Exhausted
        lst.add_item(item)

        result = cycle_completed_recurring(item, lst)
        assert result is False
        assert item.complete is True

    def test_advance_all_includes_cycle(self, monkeypatch):
        """advance_all_overdue_recurring also cycles completed recurring items."""
        yesterday = date(2026, 3, 17)
        today = date(2026, 3, 18)
        monkeypatch.setattr(
            "pytodo_qt.core.models.date",
            type("D", (date,), {"today": classmethod(lambda cls: today)}),
        )

        db = Database()
        lst = create_todo_list("Tasks")
        item = create_todo_item("Daily task", due_date=yesterday)
        item.recurrence_type = "daily"
        item.complete = True
        item.recurrence_count = 1
        lst.add_item(item)
        db.add_list(lst)

        count = advance_all_overdue_recurring(db)
        assert count == 1
        assert item.complete is False


class _Days:
    """Repeating tasks through simulated days, as the application runs
    them: a look once an hour, and one a second after midnight."""

    START = date(2026, 11, 12)  # a Thursday

    def __init__(self, monkeypatch) -> None:
        self.now = datetime.combine(self.START, time(0, 0, 1))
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
        monkeypatch.setattr(models, "_now_timestamp", lambda: int(world.now.timestamp() * 1000))
        self.database = Database()
        self.list = create_todo_list("Tasks")
        self.database.add_list(self.list)

    def task(self, kind: str, **fields) -> TodoItem:
        fields.setdefault("due_date", self.START)
        fields.setdefault("updated_at", int(self.now.timestamp() * 1000))
        item = TodoItem(reminder="Task", recurrence_type=kind, **fields)
        self.list.add_item(item)
        return item

    def at(self, day: int, hour: int, minute: int = 0) -> None:
        """Let the hours go by with the application running."""
        target = datetime.combine(self.START + timedelta(days=day), time(hour, minute, 1))
        while self.now < target:
            self.now = min(target, (self.now + timedelta(hours=1)).replace(minute=0, second=1))
            advance_all_overdue_recurring(self.database)

    def off_until(self, day: int, hour: int) -> None:
        self.now = datetime.combine(self.START + timedelta(days=day), time(hour, 0, 1))
        advance_all_overdue_recurring(self.database)

    def day(self, item: TodoItem) -> int:
        assert item.due_date is not None
        return (item.due_date - self.START).days


@pytest.fixture
def days(monkeypatch):
    return _Days(monkeypatch)


class TestThroughTheDays:
    """No occurrence is skipped (#135)."""

    @pytest.mark.parametrize("due_time", [None, time(15)])
    @pytest.mark.parametrize("done_at", [14, 17, None])
    def test_a_daily_task_is_due_every_day(self, days, due_time, done_at):
        item = days.task("daily", due_time=due_time)
        for day in range(5):
            days.at(day, 10)
            assert (days.day(item), item.complete) == (day, False)
            if done_at is not None:
                days.at(day, done_at)
                assert days.day(item) == day
                item.set_complete(True)
                days.at(day, 23, 59)
                assert item.complete
        assert item.missed_recurrences == (4 if done_at is None else 0)

    def test_every_other_day_stays_every_other_day(self, days):
        item = days.task("daily", recurrence_interval=2, due_time=time(15))
        for day in (0, 2, 4, 6):
            days.at(day, 14)
            assert (days.day(item), item.complete) == (day, False)
            item.set_complete(True)

    @pytest.mark.parametrize(("off_until", "due", "missed"), [(3, 2, 1), (4, 4, 2), (9, 8, 4)])
    def test_the_application_being_off_changes_nothing(self, days, off_until, due, missed):
        """At the occurrence it would be at had the application run."""
        ran = days.task("daily", recurrence_interval=2, due_time=time(15))
        days.at(off_until, 10)
        assert (days.day(ran), ran.missed_recurrences) == (due, missed)

        ran.mark_deleted()
        days.now = datetime.combine(days.START, time(10))
        was_off = days.task("daily", recurrence_interval=2, due_time=time(15))
        days.off_until(off_until, 10)
        assert (days.day(was_off), was_off.missed_recurrences) == (due, missed)

    def test_done_then_off_it_comes_back_where_it_should_be(self, days):
        item = days.task("daily", due_time=time(15))
        days.at(0, 14)
        item.set_complete(True)
        days.off_until(4, 10)
        assert (days.day(item), item.complete, item.missed_recurrences) == (4, False, 3)

    def test_a_weekly_task_left_open_is_overdue_until_the_next(self, days):
        item = days.task("weekly", due_time=time(15))
        days.at(6, 23)
        assert (days.day(item), item.missed_recurrences) == (0, 0)
        assert models.is_overdue(item.due_date, item.due_time)
        days.at(7, 1)
        assert (days.day(item), item.missed_recurrences) == (7, 1)

    def test_a_weekly_task_done_late_leaves_the_next_open(self, days):
        item = days.task("weekly", due_time=time(15))
        days.at(2, 11)
        item.set_complete(True)
        days.at(2, 23)
        assert item.complete and days.day(item) == 0
        days.at(3, 1)
        assert (days.day(item), item.complete, item.missed_recurrences) == (7, False, 0)

    def test_done_late_on_the_day_of_the_next_it_does_not_hold_it_up(self, days):
        """Completed in the moment before the application moved it on."""
        item = days.task("daily", due_time=time(15))
        days.at(0, 23)
        days.now = datetime.combine(days.START + timedelta(days=1), time(0, 0, 0))
        item.set_complete(True)
        days.at(1, 1)
        assert (days.day(item), item.complete) == (1, False)

    def test_the_last_day_is_open_until_it_is_over(self, days):
        item = days.task(
            "daily", due_time=time(15), recurrence_end_date=days.START + timedelta(days=1)
        )
        days.at(1, 23)
        assert (days.day(item), item.complete) == (1, False)
        days.at(2, 1)
        assert item.complete
        assert item.missed_recurrences == 2

    def test_an_end_passed_with_the_application_off(self, days):
        item = days.task("daily", recurrence_end_date=days.START + timedelta(days=2))
        days.off_until(9, 10)
        assert item.complete
        assert item.missed_recurrences == 3

    @pytest.mark.parametrize(
        ("kind", "start", "following"),
        [
            ("monthly", date(2026, 11, 12), date(2026, 12, 12)),
            ("monthly", date(2026, 10, 31), date(2026, 11, 30)),
            ("monthly", date(2026, 12, 31), date(2027, 1, 31)),
            ("yearly", date(2026, 12, 31), date(2027, 12, 31)),
            ("yearly", date(2028, 2, 29), date(2029, 2, 28)),
        ],
    )
    def test_done_on_time_at_the_end_of_a_month(self, days, kind, start, following):
        item = days.task(kind, due_date=start)
        days.now = datetime.combine(start, time(14))
        item.set_complete(True)
        days.now = datetime.combine(start + timedelta(days=1), time(0, 0, 1))
        advance_all_overdue_recurring(days.database)
        assert (item.due_date, item.complete) == (following, False)

    def test_a_task_years_behind(self, days):
        item = days.task("monthly", due_date=date(2015, 1, 31))
        days.off_until(0, 10)
        assert item.due_date == date(2026, 10, 31)


class TestDoneANumberOfTimes:
    """A task to be done N times is done N times (#136)."""

    @staticmethod
    def _done_on(days, item: TodoItem, when) -> list[int]:
        """Complete the task at 10:00 on each of the days it is due."""
        done = []
        for day in when:
            days.at(day, 10)
            if not item.complete and days.day(item) <= day:
                item.set_complete(True)
                item.recurrence_count += 1
                done.append(day)
        return done

    @pytest.mark.parametrize("times", [1, 2, 5])
    def test_it_comes_up_that_many_times(self, days, times):
        item = days.task("daily", recurrence_end_count=times)
        assert self._done_on(days, item, range(10)) == list(range(times))
        assert (item.complete, item.recurrence_count) == (True, times)
        assert item.missed_recurrences == 0

    @pytest.mark.parametrize(("kind", "due"), [("weekly", [0, 7, 14]), ("monthly", [0, 30, 61])])
    def test_other_repeats_too(self, days, kind, due):
        item = days.task(kind, recurrence_end_count=3)
        assert self._done_on(days, item, range(100)) == due
        assert item.complete

    def test_by_the_minute(self, days):
        item = days.task(
            "minutely", recurrence_interval=60, due_time=time(0), recurrence_end_count=3
        )
        done = 0
        for hour in range(1, 12):
            days.at(0, hour)
            if not item.complete:
                item.set_complete(True)
                item.recurrence_count += 1
                done += 1
        assert done == 3

    @pytest.mark.parametrize("done", [0, 2])
    def test_missing_the_last_one_does_not_end_it(self, days, done):
        item = days.task("daily", recurrence_end_count=done + 1)
        self._done_on(days, item, range(done))
        for day in range(done, done + 4):
            days.at(day, 12)
            assert (days.day(item), item.complete) == (day, False)
        assert self._done_on(days, item, range(done + 4, done + 8)) == [done + 4]
        assert item.missed_recurrences == 4

    def test_missing_the_last_one_by_the_minute_does_not_end_it(self, days):
        item = days.task(
            "minutely", recurrence_interval=60, due_time=time(0), recurrence_end_count=1
        )
        days.now += timedelta(hours=5, minutes=30)
        assert advance_overdue_recurring(item)
        assert (item.complete, item.due_time, item.missed_recurrences) == (False, time(6), 5)

    def test_the_end_date_still_ends_one_by_the_minute(self, days):
        item = days.task(
            "minutely",
            recurrence_interval=60,
            due_time=time(22),
            recurrence_end_count=9,
            recurrence_end_date=days.START,
        )
        days.now += timedelta(hours=22, minutes=30)
        assert advance_overdue_recurring(item)
        assert (item.complete, item.due_time) == (False, time(23))
        days.now += timedelta(hours=1)
        assert advance_overdue_recurring(item)
        assert item.complete

    def test_the_end_date_still_ends_it(self, days):
        end = days.START + timedelta(days=2)
        done = days.task("daily", recurrence_end_count=9, recurrence_end_date=end)
        missed = days.task("daily", recurrence_end_count=9, recurrence_end_date=end)
        assert self._done_on(days, done, range(8)) == [0, 1, 2]
        assert (missed.complete, missed.missed_recurrences, days.day(missed)) == (True, 3, 2)


class TestWhenTheMoveIsDated:
    """A move to another occurrence is dated when it was due, not when
    this device made it: sync keeps the later change."""

    @staticmethod
    def _ms(day: int, hour: int = 0) -> int:
        when = datetime.combine(_Days.START + timedelta(days=day), time(hour))
        return int(when.timestamp() * 1000)

    def test_a_task_left_open(self, days):
        item = days.task("daily")
        days.off_until(3, 18)
        assert item.updated_at == self._ms(3)

    def test_a_task_done(self, days):
        item = days.task("weekly")
        days.at(0, 14)
        item.set_complete(True)
        days.off_until(2, 18)
        assert days.day(item) == 7
        assert item.updated_at == self._ms(1)

    def test_the_repeats_running_out(self, days):
        item = days.task("daily", recurrence_end_date=days.START + timedelta(days=1))
        days.off_until(5, 18)
        assert item.complete
        assert item.updated_at == self._ms(2)

    def test_a_task_done_on_the_day_of_its_next_occurrence(self, days):
        item = days.task("daily")
        days.at(0, 23)
        days.now = datetime.combine(days.START + timedelta(days=1), time(0, 0, 0))
        item.complete, item.completed_at, item.updated_at = True, self._ms(1), self._ms(0, 23)
        days.off_until(1, 0)
        assert (days.day(item), item.complete, item.updated_at) == (1, False, self._ms(1))

    def test_a_task_overdue_but_not_yet_due_again_is_not_changed(self, days):
        item = days.task("weekly")
        before = item.updated_at
        days.off_until(3, 18)
        assert not advance_overdue_recurring(item)
        assert item.updated_at == before

    def test_never_before_the_change_it_follows(self, days):
        item = days.task("daily")
        item.updated_at = self._ms(3, 9)
        days.off_until(3, 18)
        assert item.updated_at == self._ms(3, 9) + 1

    def test_it_is_told_from_an_edit(self, days):
        item = days.task("daily")
        days.off_until(1, 18)
        assert models.has_just_moved_on(item)
        item.mark_updated()
        assert not models.has_just_moved_on(item)
        item.recurrence_type, item.updated_at = None, self._ms(1)
        assert not models.has_just_moved_on(item)


class TestTheDayOfTheMonth:
    """A short month does not change the day a task is meant for (#135)."""

    @staticmethod
    def _run(days, item, until: date, *, done: bool) -> list[str]:
        """The due dates it comes to, the application running each day."""
        seen = [str(item.due_date)]
        day = item.due_date
        while day < until:
            days.now = datetime.combine(day, time(0, 0, 1))
            advance_all_overdue_recurring(days.database)
            if str(item.due_date) != seen[-1]:
                seen.append(str(item.due_date))
            if done and item.due_date == day:
                days.now = datetime.combine(day, time(14))
                item.set_complete(True)
            day += timedelta(days=1)
        return seen

    @pytest.mark.parametrize("done", [True, False])
    def test_the_31st(self, days, done):
        item = days.task("monthly", due_date=date(2026, 10, 31), updated_at=0)
        assert self._run(days, item, date(2027, 4, 2), done=done)[:6] == [
            "2026-10-31",
            "2026-11-30",
            "2026-12-31",
            "2027-01-31",
            "2027-02-28",
            "2027-03-31",
        ]

    @pytest.mark.parametrize("done", [True, False])
    def test_the_29th_of_february(self, days, done):
        item = days.task("yearly", due_date=date(2028, 2, 29), updated_at=0)
        assert self._run(days, item, date(2032, 2, 29) + timedelta(days=1), done=done)[:5] == [
            "2028-02-29",
            "2029-02-28",
            "2030-02-28",
            "2031-02-28",
            "2032-02-29",
        ]

    def test_it_is_kept_only_while_it_is_needed(self, days):
        item = days.task("monthly", due_date=date(2026, 10, 31), updated_at=0)
        assert item.recurrence_day is None
        self._run(days, item, date(2026, 12, 1), done=False)
        assert item.recurrence_day == 31
        self._run(days, item, date(2027, 1, 1), done=False)
        assert (item.due_date, item.recurrence_day) == (date(2026, 12, 31), None)

    @pytest.mark.parametrize(
        ("kind", "due", "kept", "meant"),
        [
            ("monthly", date(2026, 11, 30), 31, 31),
            ("monthly", date(2026, 11, 15), 31, None),  # set to another day since
            ("monthly", date(2026, 12, 30), 31, None),
            ("monthly", date(2026, 12, 31), 31, None),
            ("monthly", date(2026, 11, 30), None, None),
            ("yearly", date(2027, 2, 28), 29, 29),
            ("weekly", date(2026, 11, 30), 31, None),
            ("monthly", None, 31, None),
        ],
    )
    def test_when_the_day_kept_counts(self, kind, due, kept, meant):
        item = TodoItem(recurrence_type=kind, due_date=due, recurrence_day=kept)
        assert models.recurrence_day_of(item) == meant

    def test_other_repeats_keep_none(self, days):
        item = days.task("daily", due_date=date(2026, 10, 31), updated_at=0)
        days.now = datetime(2026, 11, 1, 9)
        advance_overdue_recurring(item)
        assert (item.due_date, item.recurrence_day) == (date(2026, 11, 1), None)

    def test_a_date_set_by_hand_is_the_new_day(self, days):
        item = days.task("monthly", due_date=date(2026, 11, 15), recurrence_day=31, updated_at=0)
        days.now = datetime(2026, 12, 20, 9)
        advance_overdue_recurring(item)
        assert (item.due_date, item.recurrence_day) == (date(2026, 12, 15), None)

    def test_the_application_being_off_over_short_months(self, days):
        item = days.task("monthly", due_date=date(2026, 10, 31), updated_at=0)
        days.now = datetime(2027, 3, 5, 9)
        advance_overdue_recurring(item)
        assert (item.due_date, item.recurrence_day) == (date(2027, 2, 28), 31)
        assert item.missed_recurrences == 4

    def test_an_end_date_on_the_31st_has_its_occurrence(self, days):
        item = days.task(
            "monthly",
            due_date=date(2026, 11, 30),
            recurrence_day=31,
            recurrence_end_date=date(2026, 12, 30),
            updated_at=0,
        )
        days.now = datetime(2026, 12, 30, 9)
        assert not advance_overdue_recurring(item)
        days.now = datetime(2026, 12, 31, 9)
        assert advance_overdue_recurring(item)
        assert item.complete and item.missed_recurrences == 1

    def test_the_next_date_shown(self, days):
        item = days.task("monthly", due_date=date(2026, 11, 30), recurrence_day=31)
        assert "Dec 31" in models.format_next_occurrence(item)

    def test_it_goes_through_the_file_and_sync(self, tmp_path):
        from pytodo_qt.core.database import DatabaseStorage

        database, todo_list = Database(), create_todo_list("Tasks")
        database.add_list(todo_list)
        item = TodoItem(
            reminder="Rent",
            recurrence_type="monthly",
            due_date=date(2026, 11, 30),
            recurrence_day=31,
        )
        todo_list.add_item(item)
        assert TodoItem.from_dict(item.to_dict()).recurrence_day == 31
        storage = DatabaseStorage(tmp_path / "test.db")
        try:
            storage.save_database(database)
            loaded = storage.get_item(item.id)
            assert loaded is not None and loaded.recurrence_day == 31
        finally:
            storage.close()

    def test_a_file_of_the_version_before(self, tmp_path):
        from pytodo_qt.core.database import SCHEMA_VERSION, DatabaseStorage

        storage = DatabaseStorage(tmp_path / "test.db")
        storage.open()
        todo_list = create_todo_list("Tasks")
        item = TodoItem(reminder="Rent", due_date=date(2026, 11, 30), recurrence_type="monthly")
        storage.save_list(todo_list)
        storage.save_item(todo_list.id, item)
        storage.connection.execute("ALTER TABLE items DROP COLUMN recurrence_day")
        storage.set_schema_version(28)
        storage.close()
        storage.open()
        try:
            assert storage.get_schema_version() == SCHEMA_VERSION
            loaded = storage.get_item(item.id)
            assert loaded is not None
            assert (loaded.reminder, loaded.recurrence_day) == ("Rent", None)
            storage.set_schema_version(28)
            storage._migrate_schema_to_29()  # run again after an interruption
            assert storage.get_schema_version() == 29
        finally:
            storage.close()


class TestTheDayOfTheMonthInSync:
    """A device on a version before the field sends none."""

    @staticmethod
    def _merge(local: TodoItem, **changes) -> TodoItem:
        import json
        from unittest.mock import MagicMock

        from pytodo_qt.gui.main_window import MainWindow

        here, todo_list = Database(), create_todo_list("Tasks")
        here.add_list(todo_list)
        todo_list.add_item(local)
        data = here.to_dict()
        sent = data["lists"][str(todo_list.id)]["items"][str(local.id)]
        del sent["recurrence_day"]
        sent.update(changes)
        window = MagicMock()
        window._database = here
        window._storage.get_withheld_list_ids.return_value = set()
        MainWindow._merge_sync_data_internal(window, json.dumps(data).encode(), "old-key", "Old")
        merged = todo_list.items[local.id]
        assert merged.reminder == changes.get("reminder", local.reminder)
        return merged

    @staticmethod
    def _rent() -> TodoItem:
        return TodoItem(
            reminder="Rent",
            recurrence_type="monthly",
            due_date=date(2026, 11, 30),
            recurrence_day=31,
            updated_at=1000,
        )

    def test_an_edit_there_does_not_erase_it(self):
        merged = self._merge(self._rent(), reminder="Rent, flat", updated_at=2000)
        assert merged.recurrence_day == 31

    def test_the_day_a_device_does_send_is_taken(self):
        here = self._rent()
        here.recurrence_day = None
        assert self._merge(here, recurrence_day=31, updated_at=2000).recurrence_day == 31

    def test_the_item_unchanged_is_the_same(self):
        assert self._merge(self._rent()).recurrence_day == 31

    def test_a_date_set_there_is_the_new_day(self):
        merged = self._merge(self._rent(), due_date="2026-12-30", updated_at=2000)
        assert merged.recurrence_day is None

    def test_another_kind_of_repeat_set_there(self):
        merged = self._merge(self._rent(), recurrence_type="yearly", updated_at=2000)
        assert merged.recurrence_day is None
