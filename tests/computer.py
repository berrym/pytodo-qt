"""One computer's application, as far as repeating tasks and their
notifications go, run a minute at a time.

The models, the policy, the notifier, the storage and the window's own
methods are the real ones; the clock and the screen are the test's. The
fixtures ``clock`` and ``computer`` are in conftest.py.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

from PyQt6.QtGui import QUndoStack

from pytodo_qt.core import models
from pytodo_qt.core.config import NotificationConfig, TimeBlockConfig
from pytodo_qt.core.database import DatabaseStorage
from pytodo_qt.core.models import Database, TodoItem, create_todo_list
from pytodo_qt.core.notification_policy import PolicySettings
from pytodo_qt.gui import main_window as main_window_module
from pytodo_qt.gui.completion_report import CompletionBefore
from pytodo_qt.gui.main_window import MainWindow
from pytodo_qt.gui.task_notifier import ReminderTarget, TaskNotifier

DAY = date(2026, 11, 12)


def at(hour: int, minute: int = 0, second: int = 0, day: int = 0) -> datetime:
    return datetime.combine(DAY + timedelta(days=day), time(hour, minute, second))


def set_clock(monkeypatch):
    """Have the models and the window read ``now`` of what is returned."""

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
    """A stand-in window with the window's own methods."""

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
            _undo_native="Ctrl+Z",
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
            "_report_past_completion",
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
        values = {
            "reminder": title,
            "due_date": due.date(),
            "due_time": due.time(),
            "recurrence_type": "minutely",
            "recurrence_interval": minutes,
            "created_at": long_ago,
            "updated_at": long_ago,
        }
        item = TodoItem(**{**values, **fields})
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
        minute = self.clock.now.replace(second=0, microsecond=0)
        while minute <= end:
            self.clock.now = minute + timedelta(milliseconds=50)
            targets = self.tick()
            self.clock.now = minute + timedelta(seconds=after)
            for target in targets if pressed else []:
                self.window._on_notification_action(pressed, target)
            minute += timedelta(minutes=1)

    def press(self, action: str, moment: datetime) -> None:
        """Press a button of the latest notification, left on the screen."""
        self.clock.now = moment
        target = self.given[-1][3]
        assert target is not None
        self.window._on_notification_action(action, target)

    @property
    def alerts(self) -> list[str]:
        return [when for when, *_ in self.given]

    @property
    def said(self) -> list[str]:
        """The lines shown in the status bar."""
        calls = self.window.status_bar_widget.show_message.call_args_list
        return [call.args[0] for call in calls]
