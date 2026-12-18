"""A repeating task's completion is counted once, wherever it is made, and
taken off the count when it is taken back (#136)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from PyQt6.QtGui import QUndoStack

from pytodo_qt.core import models
from pytodo_qt.core.models import (
    Database,
    TodoItem,
    advance_overdue_recurring,
    create_todo_list,
    cycle_completed_recurring,
)
from pytodo_qt.gui.main_window import MainWindow
from pytodo_qt.web.api import main_window_key
from pytodo_qt.web.server import WebServer


class _Place:
    """One repeating task, ticked and unticked by one of the routes."""

    def __init__(self, route: str) -> None:
        self.route = route
        self.database = Database()
        self.list = create_todo_list("Tasks")
        self.database.add_list(self.list)
        self.database.set_active_list(self.list.id)
        self.item = TodoItem(
            reminder="Task",
            due_date=date.today(),
            recurrence_type="daily",
            recurrence_end_count=5,
            recurrence_count=2,
            board_column=self.list.board_columns[0],
        )
        self.list.add_item(self.item)
        self.window = MagicMock()
        self.window._database = self.database
        self.window._undo_stack = self.stack = QUndoStack()

    async def set(self, done: bool) -> None:
        columns = self.list.board_columns
        column = columns[-1] if done else columns[0]
        if self.route == "list":
            command = MainWindow._completion_command(self.window, self.list, [self.item.id])
            assert command is not None
            self.stack.push(command)
        elif self.route == "board":
            MainWindow._on_item_column_changed(self.window, self.item.id, column)
        elif self.route == "subtask":
            MainWindow._on_detail_panel_subtask_toggle(self.window, self.item.id, done)
        else:
            await self._ask(done, column)
        assert self.item.complete is done

    async def _ask(self, done: bool, column: str) -> None:
        server, _, request = self.route.partition(": ")
        app = WebServer(database=self.database).create_app()
        if server == "web":
            app[main_window_key] = self.window
        url = f"/api/items/{self.item.id}"
        async with TestClient(TestServer(app)) as client:
            if request == "toggle":
                answer = await client.patch(f"{url}/toggle")
            elif request == "move":
                answer = await client.patch(f"{url}/move", json={"column": column})
            elif request == "update":
                answer = await client.put(url, json={"complete": done})
            else:
                body = {"complete": done, "completed_at": 1_780_000_000_000 if done else None}
                answer = await client.put(url, json=body)
                assert self.item.completed_at == body["completed_at"]
            assert answer.status == 200


ROUTES = ["list", "board", "subtask"]
ROUTES += [f"web: {request}" for request in ("toggle", "move", "update", "update with its time")]
ALONE = [f"web alone: {request}" for request in ("toggle", "update", "update with its time")]


class TestEveryRoute:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", ROUTES + ALONE)
    async def test_tick_untick_tick_is_one(self, qapp, route):
        place = _Place(route)
        counts = []
        for done in (True, False, True):
            await place.set(done)
            counts.append(place.item.recurrence_count)
        assert counts == [3, 2, 3]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", ROUTES)
    async def test_undo_and_redo_put_the_count_back(self, qapp, route):
        place = _Place(route)
        for done in (True, False):
            await place.set(done)
        seen = []
        for step in (place.stack.undo, place.stack.undo, place.stack.redo, place.stack.redo):
            step()
            seen.append((place.item.complete, place.item.recurrence_count))
        assert seen == [(True, 3), (False, 2), (True, 3), (False, 2)]

    @pytest.mark.asyncio
    async def test_a_tick_on_one_route_taken_back_on_another(self, qapp):
        place = _Place("board")
        await place.set(True)
        place.route = "list"
        await place.set(False)
        assert place.item.recurrence_count == 2

    def test_a_move_between_other_columns_counts_nothing(self, qapp):
        place = _Place("board")
        for column in place.list.board_columns[1:-1]:
            MainWindow._on_item_column_changed(place.window, place.item.id, column)
            assert (place.item.complete, place.item.recurrence_count) == (False, 2)
            place.stack.undo()
            assert (place.item.complete, place.item.recurrence_count) == (False, 2)


class TestTheCount:
    def test_a_task_that_does_not_repeat_has_none(self):
        item = TodoItem(reminder="Task")
        for _ in range(3):
            item.toggle_complete()
        assert item.recurrence_count == 0

    def test_the_same_state_again_changes_nothing(self):
        item = TodoItem(reminder="Task", recurrence_type="daily", due_date=date.today())
        item.mark_done(False)
        assert item.recurrence_count == 0
        item.mark_done(True)
        item.mark_done(True)
        assert item.recurrence_count == 1

    def test_it_does_not_go_below_none(self):
        """Completed when it did not repeat yet, then reopened."""
        item = TodoItem(reminder="Task", due_date=date.today())
        item.mark_done(True)
        item.recurrence_type = "daily"
        item.mark_done(False)
        assert item.recurrence_count == 0

    def test_it_does_not_go_above_the_number_set(self):
        """A task reopened after its last time by an older version, which
        left the count as it was."""
        item = TodoItem(
            reminder="Task",
            due_date=date.today(),
            recurrence_type="daily",
            recurrence_end_count=5,
            recurrence_count=5,
        )
        item.mark_done(True)
        assert item.recurrence_count == 5
        item.mark_done(False)
        item.mark_done(True)
        assert item.recurrence_count == 5

    def test_the_last_time_taken_back_is_to_do_again(self, clock):
        item = TodoItem(
            reminder="Task",
            due_date=clock.now.date(),
            recurrence_type="daily",
            recurrence_end_count=1,
        )
        item.mark_done(True)
        item.mark_done(False)
        assert (item.complete, item.recurrence_count) == (False, 0)
        clock.now += timedelta(days=1)
        assert advance_overdue_recurring(item)
        item.mark_done(True)
        clock.now += timedelta(days=1)
        assert not cycle_completed_recurring(item, create_todo_list("Tasks"))
        assert (item.complete, item.recurrence_count) == (True, 1)

    def test_going_on_to_the_next_time_keeps_it(self, clock):
        item = TodoItem(reminder="Task", due_date=clock.now.date(), recurrence_type="daily")
        item.mark_done(True)
        clock.now += timedelta(days=1)
        assert cycle_completed_recurring(item, create_todo_list("Tasks"))
        assert (item.complete, item.recurrence_count) == (False, 1)


@pytest.fixture()
def clock(monkeypatch):
    class World:
        now = datetime(2026, 11, 12, 10, 0)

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
    return World


class TestClosedByItsEndDate:
    """Nobody completed the last one: reopening takes nothing off."""

    @pytest.mark.parametrize("kind", ["daily", "weekly", "minutely"])
    def test_missed(self, clock, kind):
        item = TodoItem(
            reminder="Task",
            due_date=clock.now.date(),
            due_time=time(23, 30),
            recurrence_type=kind,
            recurrence_interval=60 if kind == "minutely" else 1,
            recurrence_end_date=clock.now.date(),
            recurrence_count=3,
        )
        wait = {"daily": 1, "weekly": 7, "minutely": 0}[kind]
        clock.now = datetime.combine(clock.now.date() + timedelta(days=wait), time(23, 31))
        assert advance_overdue_recurring(item)
        assert (item.complete, item.recurrence_count) == (True, 3)
        item.mark_done(False)
        assert item.recurrence_count == 3

    @pytest.mark.parametrize("kind", ["daily", "weekly", "minutely"])
    def test_completed(self, clock, kind):
        """Done on the last day, for a task by the day after its time."""
        clock.now = datetime.combine(clock.now.date(), time(23, 20))
        item = TodoItem(
            reminder="Task",
            due_date=clock.now.date(),
            due_time=time(23, 30) if kind == "minutely" else time(9),
            recurrence_type=kind,
            recurrence_interval=60 if kind == "minutely" else 1,
            recurrence_end_date=clock.now.date(),
            recurrence_count=3,
        )
        item.mark_done(True)
        assert item.recurrence_count == 4
        item.mark_done(False)
        assert item.recurrence_count == 3

    @pytest.mark.parametrize("kind", ["daily", "minutely"])
    def test_completed_late_with_the_end_date_still_ahead(self, clock, kind):
        """A completion after the next time was due, the application off."""
        item = TodoItem(
            reminder="Task",
            due_date=clock.now.date() - timedelta(days=3),
            recurrence_type=kind,
            recurrence_end_date=clock.now.date() + timedelta(days=9),
        )
        item.mark_done(True)
        item.mark_done(False)
        assert item.recurrence_count == 0
