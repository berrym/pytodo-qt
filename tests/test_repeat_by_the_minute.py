"""A task that repeats by the minute gives every alert it should (#193).

The models, the policy, the notifier, the storage and the window's own
methods are the real ones; the clock and the screen are the test's.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import textwrap
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PyQt6.QtGui import QUndoStack

from pytodo_qt.core import models
from pytodo_qt.core.config import NotificationConfig, TimeBlockConfig
from pytodo_qt.core.database import DatabaseStorage
from pytodo_qt.core.models import (
    Database,
    TodoItem,
    advance_all_overdue_recurring,
    create_todo_list,
    format_next_occurrence,
)
from pytodo_qt.core.notification_policy import FiredKey, PolicySettings
from pytodo_qt.gui import main_window as main_window_module
from pytodo_qt.gui.completion_report import CompletionBefore
from pytodo_qt.gui.main_window import MainWindow
from pytodo_qt.gui.task_notifier import ReminderTarget, TaskNotifier

DAY = date(2026, 11, 12)


def at(hour: int, minute: int = 0, second: int = 0, day: int = 0) -> datetime:
    return datetime.combine(DAY + timedelta(days=day), time(hour, minute, second))


@pytest.fixture
def clock(monkeypatch):
    class World:
        now = at(9)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return World.now

    class Today(date):
        @classmethod
        def today(cls):
            return World.now.date()

    monkeypatch.setattr(models, "datetime", Clock)
    monkeypatch.setattr(models, "date", Today)
    monkeypatch.setattr(models, "_now_timestamp", lambda: int(World.now.timestamp() * 1000))
    monkeypatch.setattr(
        main_window_module, "time", SimpleNamespace(time=lambda: World.now.timestamp())
    )
    return World


class Computer:
    """One computer's application, as far as repeating tasks and their
    notifications go: a stand-in window with the window's own methods."""

    def __init__(self, clock, path) -> None:
        self.clock = clock
        self.list = create_todo_list("Home")
        database = Database()
        database.add_list(self.list)
        database.set_active_list(self.list.id)
        storage = DatabaseStorage(path)
        storage.open()
        self.given: list[tuple[str, str, str, ReminderTarget | None]] = []
        self.settings = PolicySettings(summary_enabled=False)
        self.window = SimpleNamespace(
            _database=database,
            _storage=storage,
            _undo_stack=QUndoStack(),
            _save_database=MagicMock(),
            _refresh_ui=MagicMock(),
            _config=SimpleNamespace(notifications=NotificationConfig(snooze_minutes=10)),
            _shutting_down=False,
            _kept_for_start=None,
            status_bar_widget=MagicMock(),
            _completion_snapshot=MagicMock(return_value=CompletionBefore(rows={}, columns={})),
            _report_completion=MagicMock(),
            tr=lambda text: text,
        )
        for name in (
            "_find_item_anywhere",
            "_completion_command",
            "_on_notification_action",
            "_move_repeating_on",
            "_evaluate_task_notifications",
            "_look_after_start",
        ):
            setattr(self.window, name, getattr(MainWindow, name).__get__(self.window))
        self.window._task_notifier = TaskNotifier(
            storage=storage,
            lists=lambda: database.lists.values(),
            settings=lambda: self.settings,
            time_blocks=TimeBlockConfig,
            time_format=lambda: "24h",
            deliver=self._give,
            clock=lambda: clock.now,
        )

    def _give(self, title: str, body: str, target: ReminderTarget | None) -> None:
        self.given.append((f"{self.clock.now:%H:%M}", title, body, target))

    def every(self, minutes: int, due: datetime, title: str = "Stretch", **fields) -> TodoItem:
        long_ago = int(at(0, day=-1).timestamp() * 1000)
        item = TodoItem(
            reminder=title,
            due_date=due.date(),
            due_time=due.time(),
            recurrence_type="minutely",
            recurrence_interval=minutes,
            created_at=long_ago,
            updated_at=long_ago,
            **fields,
        )
        self.list.add_item(item)
        item.updated_at = long_ago
        return item

    def tick(self) -> list[ReminderTarget]:
        """What the minute tick does with tasks; the new alerts' targets."""
        before = len(self.given)
        self.window._move_repeating_on()
        self.window._evaluate_task_notifications()
        return [target for *_, target in self.given[before:] if target is not None]

    def run_until(self, end: datetime, pressed: str = "", after: int = 33) -> None:
        """Run a minute at a time, and press a button ``after`` seconds
        after each new alert."""
        minute = self.clock.now.replace(second=0)
        while minute <= end:
            self.clock.now = minute + timedelta(milliseconds=50)
            targets = self.tick()
            self.clock.now = minute + timedelta(seconds=after)
            for target in targets if pressed else []:
                self.window._on_notification_action(pressed, target)
            minute += timedelta(minutes=1)

    @property
    def alerts(self) -> list[str]:
        return [when for when, *_ in self.given]


@pytest.fixture
def computer(clock, qtbot, tmp_path):
    made = Computer(clock, tmp_path / "one.db")
    yield made
    made.window._storage.close()


EVERY_25 = ["09:10", "09:35", "10:00", "10:25", "10:50"]


class TestDone:
    def test_left_alone_it_alerts_every_time(self, computer):
        item = computer.every(25, at(9, 10))
        computer.run_until(at(11))
        assert computer.alerts == EVERY_25
        assert (item.missed_recurrences, item.recurrence_count) == (4, 0)

    @pytest.mark.parametrize("after", [1, 33, 59])
    def test_done_skips_no_alert_and_is_not_missed(self, computer, after):
        item = computer.every(25, at(9, 10))
        computer.run_until(at(11), pressed="done", after=after)
        assert computer.alerts == EVERY_25
        assert (item.missed_recurrences, item.recurrence_count) == (0, 5)

    def test_every_minute_too(self, computer):
        item = computer.every(1, at(9, 1))
        computer.run_until(at(9, 6), pressed="done")
        assert computer.alerts == ["09:01", "09:02", "09:03", "09:04", "09:05", "09:06"]
        assert (item.missed_recurrences, item.recurrence_count) == (0, 6)

    def test_it_shows_as_done_until_the_next_time(self, computer, clock):
        item = computer.every(25, at(9, 10))
        computer.run_until(at(9, 10), pressed="done")
        states = []
        for moment in (at(9, 11), at(9, 34, 59), at(9, 35)):
            clock.now = moment
            advance_all_overdue_recurring(computer.window._database)
            states.append((item.complete, item.due_time))
        assert states == [(True, time(9, 10)), (True, time(9, 10)), (False, time(9, 35))]

    @pytest.mark.parametrize("how", ["mark_done", "set_complete", "toggle", "list"])
    def test_wherever_it_is_ticked(self, computer, clock, how):
        """The board and the web page complete it by these, too."""
        item = computer.every(25, at(9, 10))
        computer.run_until(at(9, 20))
        clock.now = at(9, 20, 30)
        if how == "toggle":
            item.toggle_complete()
        elif how == "list":
            command = computer.window._completion_command(computer.list, [item.id])
            computer.window._undo_stack.push(command)
        else:
            getattr(item, how)(True)
        clock.now = at(9, 21)
        computer.run_until(at(9, 40))
        assert computer.alerts == ["09:10", "09:35"]
        assert (item.complete, item.missed_recurrences) == (False, 0)

    def test_ticked_and_unticked_it_goes_on_as_before(self, computer, clock):
        item = computer.every(25, at(9, 10))
        computer.run_until(at(9, 20))
        item.mark_done(True)
        item.mark_done(False)
        computer.run_until(at(9, 40))
        assert computer.alerts == ["09:10", "09:35"]
        assert (item.missed_recurrences, item.recurrence_count) == (1, 0)

    def test_done_ahead_of_its_time_is_done_for_that_time(self, computer, clock):
        item = computer.every(25, at(9, 10))
        item.mark_done(True)
        computer.run_until(at(9, 40))
        assert computer.alerts == ["09:35"]
        assert item.missed_recurrences == 0

    def test_done_after_a_later_time_covers_that_one(self, computer, clock):
        """The computer slept over 9:35; what is ticked at 9:40, before
        the application looked, does not open again at once."""
        item = computer.every(25, at(9, 10))
        computer.run_until(at(9, 10))
        clock.now = at(9, 40)
        item.mark_done(True)
        computer.run_until(at(10, 1))
        assert computer.alerts == ["09:10", "10:00"]
        assert item.missed_recurrences == 0

    def test_what_went_by_while_it_was_off_is_missed(self, computer, clock):
        item = computer.every(25, at(9, 10))
        computer.run_until(at(9, 10), pressed="done")
        clock.now = at(10, 51)
        computer.tick()
        # Done at 9:10; 9:35, 10:00 and 10:25 went by; 10:50 is open.
        assert (item.complete, item.due_time, item.missed_recurrences) == (False, time(10, 50), 3)

    def test_what_the_task_says_comes_next(self, computer, clock):
        item = computer.every(25, at(9, 10))
        computer.run_until(at(9, 12))
        assert "09:35" in format_next_occurrence(item, "24h")
        item.mark_done(True)
        said = format_next_occurrence(item, "24h")
        assert said.startswith("Resets") and "09:35" in said


class TestTheLastDay:
    @pytest.fixture
    def last(self, computer, clock):
        clock.now = at(23, 20)
        return computer.every(60, at(23, 30), recurrence_end_date=DAY, recurrence_count=3)

    def test_done_late_on_it_is_somebodys(self, computer, clock, last):
        """Twenty minutes after its time, and still taken off the count."""
        clock.now = at(23, 50)
        last.mark_done(True)
        last.mark_done(False)
        assert last.recurrence_count == 3

    def test_done_it_stays_done(self, computer, clock, last):
        clock.now = at(23, 50)
        last.mark_done(True)
        clock.now = at(1, day=1)
        computer.tick()
        assert (last.complete, last.missed_recurrences) == (True, 0)

    def test_left_open_it_is_closed_when_the_next_would_come(self, computer, clock, last):
        clock.now = at(0, 29, 59, day=1)
        computer.tick()
        assert not last.complete
        clock.now = at(3, day=1)
        computer.tick()
        assert (last.complete, last.missed_recurrences) == (True, 1)
        assert last.updated_at == int(at(0, 30, day=1).timestamp() * 1000)


class TestSnooze:
    def test_the_reminder_comes_back(self, computer):
        computer.every(25, at(9, 10))
        computer.run_until(at(9, 10), pressed="snooze")
        computer.run_until(at(9, 34))
        assert computer.alerts == ["09:10", "09:21"]
        assert computer.given[-1][2] == "Snoozed · was due at 09:10"

    def test_not_once_it_is_done(self, computer, clock):
        item = computer.every(25, at(9, 10))
        computer.run_until(at(9, 10), pressed="snooze")
        item.mark_done(True)
        computer.run_until(at(9, 34))
        assert computer.alerts == ["09:10"]

    def test_not_when_the_next_alert_comes_first(self, computer):
        computer.every(5, at(9, 10))
        computer.run_until(at(9, 10), pressed="snooze")
        computer.run_until(at(9, 24))
        assert computer.alerts == ["09:10", "09:15", "09:20"]
        assert computer.window._storage.get_snoozed_reminders() == {}


class TestStartedLate:
    @pytest.mark.parametrize("late", [1, 6, 75, 599])
    def test_an_alert_from_just_before_is_given(self, computer, clock, late):
        computer.every(25, at(9, 10))
        clock.now = at(9, 10) + timedelta(seconds=late)
        computer.tick()
        assert [body for _, _, body, _ in computer.given] == ["Due now · 09:10"]

    def test_an_older_one_is_listed_as_earlier(self, computer, clock):
        computer.every(25, at(9, 10))
        clock.now = at(9, 30)
        computer.tick()
        assert computer.given == [("09:30", "Earlier today", "09:10  Stretch", None)]

    def test_only_the_latest_of_several_is_told(self, computer, clock):
        computer.every(25, at(9, 10))
        clock.now = at(10, 27)
        computer.tick()
        assert [body for _, _, body, _ in computer.given] == ["Due now · 10:25"]

    def test_also_over_midnight(self, computer, clock):
        """23:58 is not ten minutes old, but 0:03 has come since."""
        computer.every(5, at(23, 58))
        clock.now = at(0, 3, 5, day=1)
        computer.tick()
        assert [body for _, _, body, _ in computer.given] == ["Due now · 00:03"]

    def _daily(self, computer, due: time) -> TodoItem:
        item = computer.every(1, datetime.combine(DAY, due), "Lock up")
        item.recurrence_type = "daily"
        return item

    def test_a_daily_one_from_before_midnight_is_given(self, computer, clock):
        """It leaves for the new day in the same step."""
        item = self._daily(computer, time(23, 58))
        clock.now = at(0, 3, day=1)
        computer.tick()
        assert [body for _, _, body, _ in computer.given] == ["Due now · 23:58"]
        assert item.due_date == DAY + timedelta(days=1)
        computer.tick()
        assert len(computer.given) == 1

    def test_a_look_at_what_leaves_takes_nothing_else(self, computer, clock):
        """The summary, other tasks' alerts and the snoozes are left to
        the look after it."""
        computer.settings = PolicySettings(summary_enabled=True, summary_time=time(0))
        self._daily(computer, time(20))
        other = computer.every(60, at(0, 2, day=1), "Other")
        clock.now = at(0, 3, day=1)
        storage = computer.window._storage
        key = FiredKey(str(other.id), "due_now", at(0, 2, day=1).isoformat(timespec="minutes"))
        storage.snooze_reminder(key, at(0, 30, day=1).timestamp())
        computer.window._evaluate_task_notifications(leaving=True)
        assert computer.given == []
        assert storage.get_fired_notifications() == set()
        assert len(storage.get_snoozed_reminders()) == 1

    def test_it_is_kept_until_the_window_can_show_it(self, computer, clock):
        window, shown = computer.window, []
        window._kept_for_start = []
        window._notify = MagicMock()
        window._notify_actionable = MagicMock(side_effect=lambda *what: shown.append(what))
        MainWindow._deliver_task_notification(window, "Lock up", "Due now · 23:58", None)
        assert window._kept_for_start == [("Lock up", "Due now · 23:58", None)]
        window._notify.assert_not_called()

        window._deliver_task_notification = lambda *what: shown.append(what)
        window._look_after_start()
        assert shown == [("Lock up", "Due now · 23:58", None)]
        assert window._kept_for_start is None

    def test_the_window_looks_before_the_data_is_loaded(self):
        """Loading moves tasks on, so what looks is there by then."""
        source = textwrap.dedent(inspect.getsource(MainWindow.__init__))
        lines = {
            ast.unparse(node.targets[0] if isinstance(node, ast.Assign) else node.value.func): (
                node.lineno
            )
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Assign)
            or (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call))
        }
        loaded = lines["self._load_database"]
        assert lines["self._kept_for_start"] < lines["self._task_notifier"] < loaded


class TestTwoComputers:
    @pytest.fixture
    def other(self, clock, tmp_path):
        made = Computer(clock, tmp_path / "two.db")
        yield made
        made.window._storage.close()

    @staticmethod
    def _copy(item: TodoItem, to: Computer) -> TodoItem:
        copy = TodoItem.from_dict(item.to_dict())
        to.list.items[copy.id] = copy
        return copy

    def test_both_move_it_on_alike(self, computer, other, clock):
        """Dated at the time it came up, whenever each of them looked, so
        that neither has a later change than the other."""
        item = computer.every(25, at(9, 10))
        copy = self._copy(item, other)
        clock.now = at(9, 35, 1)
        computer.tick()
        clock.now = at(9, 41, 17)
        other.tick()
        assert item.to_dict() == copy.to_dict()
        assert item.updated_at == int(at(9, 35).timestamp() * 1000)

    def test_one_that_slept_does_not_undo_what_was_done(self, computer, other, clock):
        item = computer.every(25, at(9, 10))
        copy = self._copy(item, other)
        clock.now = at(9, 36)
        computer.tick()
        item.mark_done(True)
        clock.now = at(9, 50)
        other.tick()
        assert item.complete and item.updated_at > copy.updated_at

    def test_done_on_one_the_other_alerts_at_the_next_time(self, computer, other, clock):
        item = computer.every(25, at(9, 10))
        computer.run_until(at(9, 10), pressed="done")
        self._copy(item, other)
        other.run_until(at(9, 40))
        assert other.alerts == ["09:35"]


class TestSeveralAtOnce:
    def test_each_has_its_own_with_its_buttons(self, computer):
        first = computer.every(25, at(9, 10), "Stretch")
        second = computer.every(1, at(9, 10), "Look up")
        computer.run_until(at(9, 10))
        assert {(title, target.item_id) for _, title, _, target in computer.given if target} == {
            ("Stretch", first.id),
            ("Look up", second.id),
        }

    @pytest.mark.parametrize("on_screen", [0, 2, 3])
    def test_at_most_three_are_on_screen(self, monkeypatch, on_screen):
        """Sent at the same time, each while the others are on their way."""
        monkeypatch.setattr(main_window_module, "sys", SimpleNamespace(platform="linux"))
        shown: list[str] = []
        most = 0

        class Notifier:
            async def send(self, *, title: str, **_rest) -> str:
                nonlocal most
                await asyncio.sleep(0)
                shown.append(title)
                most = max(most, len(shown))
                return title

            async def clear(self, identifier: str) -> None:
                await asyncio.sleep(0)
                shown.remove(identifier)

        window = SimpleNamespace(
            _notifier=Notifier(),
            _notification_manager=MagicMock(),
            _actionable=[],
            _arriving=[],
            _ACTIONABLE_KEPT=MainWindow._ACTIONABLE_KEPT,
            _OS_BUTTONS=MainWindow._OS_BUTTONS,
            _on_notification_action=MagicMock(),
            tr=lambda text: text,
        )
        for name in (
            "_actions_for",
            "_notify_actionable",
            "_show_actionable",
            "_reminder_tags",
            "_withdraw_actionable",
            "_forget_actionable",
        ):
            setattr(window, name, getattr(MainWindow, name).__get__(window))

        def send(title: str):
            item = TodoItem(reminder=title)
            target = ReminderTarget(item.id, FiredKey(str(item.id), "due_now", "x"), False)
            return window._notify_actionable(title, "Due now", target)

        async def scenario() -> None:
            for n in range(on_screen):
                await send(f"old {n}")
            await asyncio.gather(*(send(f"new {n}") for n in range(3)))

        asyncio.run(scenario())
        assert sorted(shown) == ["new 0", "new 1", "new 2"]
        assert most == 3
        assert window._arriving == []


def test_the_summary_names_the_next_time(computer, clock):
    """Still open from 9:10, it comes up again at 9:35."""
    computer.settings = PolicySettings(summary_enabled=True, summary_time=time(9, 20))
    computer.every(25, at(9, 10))
    computer.run_until(at(9, 20))
    assert "Next: Stretch at 09:35" in computer.given[-1][2]
