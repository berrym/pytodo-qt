"""Private lists and the web page (#142).

No answer of the server holds anything of a private list, no request
changes one, and the page is told when a list becomes private.
"""

from __future__ import annotations

import contextlib
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from PyQt6.QtGui import QUndoCommand, QUndoStack

from pytodo_qt.core.analytics import AnalyticsService
from pytodo_qt.core.database import DatabaseStorage
from pytodo_qt.core.models import Database, FocusSession, create_todo_item, create_todo_list
from pytodo_qt.gui import commands
from pytodo_qt.gui.commands import (
    AddListCommand,
    EditReminderCommand,
    MoveToColumnCommand,
    RenameListCommand,
    TogglePrivateCommand,
    lists_changed_by,
)
from pytodo_qt.web.api import main_window_key
from pytodo_qt.web.server import WebServer

TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)


def _list(name: str, *tasks: str):
    """A list with an open task due yesterday, and its last one done late."""
    lst = create_todo_list(name)
    for text in tasks:
        item = create_todo_item(text, priority=1)
        item.due_date = YESTERDAY
        item.tags = [f"tag of {name}"]
        lst.add_item(item)
    item.mark_done(True)
    return lst


@pytest.fixture
def world(qapp, tmp_path):
    """A shared and a private list, stored, behind a window with an undo
    stack: ``db``, ``shared``, ``private``, ``window``, ``stack``."""
    db = Database()
    shared = _list("Home", "Water the plants", "Buy milk")
    private = _list("SECRET list", "SECRET visit", "SECRET call")
    private.private = True
    private.board_columns = ["SECRET column", "Done"]
    db.add_list(shared)
    db.add_list(private)
    start = datetime.now() - timedelta(minutes=30)
    for lst in (shared, private, private):
        db.focus_sessions.append(
            FocusSession(
                item_id=next(iter(lst.items)),
                list_id=lst.id,
                start_time=start.isoformat(),
                end_time=(start + timedelta(minutes=25)).isoformat(),
                duration_seconds=1500,
                date=TODAY.isoformat(),
            )
        )
    storage = DatabaseStorage(tmp_path / "todo.db")
    storage.open()
    storage.save_database(db)
    window = MagicMock()
    window._database = db
    window._undo_stack = QUndoStack()
    window._analytics = AnalyticsService(storage.connection)
    window._save_database.side_effect = lambda: storage.save_database(db)
    yield SimpleNamespace(
        db=db, shared=shared, private=private, window=window, stack=window._undo_stack
    )
    window._undo_stack.clear()
    storage.close()


@contextlib.asynccontextmanager
async def _client(world):
    app = WebServer(database=world.db).create_app()
    app[main_window_key] = world.window
    async with TestClient(TestServer(app)) as client:
        yield client


class TestAnswers:
    @pytest.mark.asyncio
    async def test_no_answer_to_a_read_holds_anything_of_a_private_list(self, world):
        """Every address of the API that is read without naming one thing."""
        world.stack.push(
            RenameListCommand(world.window, world.private.id, "SECRET list", "SECRET garden")
        )
        hidden = ["SECRET", str(world.private.id), *map(str, world.private.items)]
        async with _client(world) as client:
            assert client.app is not None
            paths = sorted(
                {
                    route.resource.canonical
                    for route in client.app.router.routes()
                    if route.method == "GET"
                    and route.resource is not None
                    and route.resource.canonical.startswith("/api/")
                    and "{" not in route.resource.canonical
                }
            )
            assert {"/api/lists", "/api/undo-state", "/api/analytics/upcoming"} <= set(paths)
            for path in paths:
                # The calendar's own days start today: the tasks are due yesterday.
                query = f"?start={YESTERDAY}" if path == "/api/calendar/segments" else ""
                response = await client.get(path + query)
                text = await response.text()
                # These two have nothing to answer from in a test.
                if path not in ("/api/sort", "/api/devices"):
                    assert response.status == 200, path
                for word in hidden:
                    assert word not in text, path

    @pytest.mark.asyncio
    async def test_the_counts_are_those_of_the_shared_lists(self, world):
        async with _client(world) as client:
            status = await (await client.get("/api/status")).json()
            assert (status["list_count"], status["total_items"], status["total_completed"]) == (
                1,
                2,
                1,
            )
            timing = await (await client.get("/api/analytics/completion_timing")).json()
            assert timing["total"] == 1
            slip = await (await client.get("/api/analytics/slip_rate")).json()
            assert slip["total"] == 1
            cycle = await (await client.get("/api/analytics/cycle_time")).json()
            assert cycle["count"] == 1

    @pytest.mark.asyncio
    async def test_a_private_list_asked_for_by_its_id_has_no_statistics(self, world):
        async with _client(world) as client:
            for name, count in (
                ("completion_timing", "total"),
                ("slip_rate", "total"),
                ("cycle_time", "count"),
            ):
                path = f"/api/analytics/{name}?list_id={world.private.id}"
                assert (await (await client.get(path)).json())[count] == 0, name

    @pytest.mark.asyncio
    async def test_a_list_made_private_leaves_the_statistics_at_once(self, world):
        """What was counted before is not kept."""
        async with _client(world) as client:
            path = "/api/analytics/upcoming"
            assert len((await (await client.get(path)).json())["items"]) == 1
            world.stack.push(TogglePrivateCommand(world.window, world.shared.id, False))
            assert (await (await client.get(path)).json())["items"] == []


class TestStatistics:
    def test_every_count_leaves_private_lists_out(self, world):
        every = world.window._analytics
        shared = every.of_shared_lists()
        assert len(every.sessions()) == 3
        assert len(shared.sessions()) == 1
        assert shared.sessions(list_id=str(world.private.id)).empty
        assert len(every.upcoming_digest()) == 2
        assert len(shared.upcoming_digest()) == 1
        assert every.completion_timing().total == 2
        assert shared.completion_timing().total == 1
        items = {str(item_id) for item_id in world.private.items}
        for frame in (shared.upcoming_digest(), shared.estimate_accuracy()):
            ids = frame["id"] if "id" in frame else frame["item_id"]
            assert not items & set(ids)

    def test_the_rest_of_them(self, world):
        world.shared.private = True
        for lst in (world.shared, world.private):
            for item in lst.items.values():
                item.due_time_block = "morning"
                item.event_date = TODAY
                item.estimated_minutes = 10
                item.time_spent = 600
        world.window._save_database()
        every = world.window._analytics
        every.invalidate()
        shared = every.of_shared_lists()
        for counted in (
            "time_block_distribution",
            "scheduling_accuracy",
            "estimate_accuracy",
            "item_summary",
            "daily_summary",
        ):
            assert not getattr(every, counted)().empty, counted
            assert getattr(shared, counted)().empty, counted
        assert every.overdue_rate() == 1.0
        assert shared.overdue_rate() == 0.0

    def test_a_reminder_of_a_private_task_is_not_counted(self, world):
        shown = int((datetime.now() - timedelta(days=2)).timestamp() * 1000)
        connection = world.window._analytics._conn
        for lst in (world.shared, world.private):
            connection.execute(
                "INSERT INTO reminder_outcomes (item_id, due_at, shown_at) VALUES (?, ?, ?)",
                (str(next(iter(lst.items))), shown, shown),
            )
        assert world.window._analytics.reminder_outcomes().total == 2
        assert world.window._analytics.of_shared_lists().reminder_outcomes().total == 1


NOTHING = {"can_undo": False, "can_redo": False, "undo_text": "", "redo_text": ""}


class TestUndo:
    @pytest.mark.asyncio
    async def test_the_page_cannot_take_back_that_a_list_is_private(self, world):
        world.stack.push(TogglePrivateCommand(world.window, world.shared.id, False))
        async with _client(world) as client:
            assert await (await client.get("/api/undo-state")).json() == NOTHING
            assert (await client.post("/api/undo")).status == 400
        assert world.shared.private

    @pytest.mark.asyncio
    async def test_nor_make_it_shared_again_by_a_redo(self, world):
        world.stack.push(TogglePrivateCommand(world.window, world.private.id, True))
        world.stack.undo()
        assert world.private.private
        async with _client(world) as client:
            assert await (await client.get("/api/undo-state")).json() == NOTHING
            assert (await client.post("/api/redo")).status == 400
        assert world.private.private

    @pytest.mark.asyncio
    async def test_a_change_to_a_private_list_is_not_undone_or_redone(self, world):
        item_id = next(iter(world.private.items))
        world.stack.push(
            EditReminderCommand(world.window, world.private.id, item_id, "SECRET visit", "x")
        )
        async with _client(world) as client:
            assert (await client.post("/api/undo")).status == 400
            assert world.private.items[item_id].reminder == "x"
            world.stack.undo()
            assert (await client.post("/api/redo")).status == 400
        assert world.private.items[item_id].reminder == "SECRET visit"

    @pytest.mark.asyncio
    async def test_a_change_to_a_shared_list_is(self, world):
        world.stack.push(RenameListCommand(world.window, world.shared.id, "Home", "House"))
        async with _client(world) as client:
            state = await (await client.get("/api/undo-state")).json()
            assert state == NOTHING | {"can_undo": True, "undo_text": 'Rename list to "House"'}
            undone = await (await client.post("/api/undo")).json()
            assert undone == {
                "ok": True,
                "undone": 'Rename list to "House"',
                "can_undo": False,
                "can_redo": True,
            }
            assert world.shared.name == "Home"
            redone = await (await client.post("/api/redo")).json()
            assert redone == {
                "ok": True,
                "redone": 'Rename list to "House"',
                "can_undo": True,
                "can_redo": False,
            }
        assert world.shared.name == "House"

    @pytest.mark.asyncio
    async def test_after_an_undo_the_page_is_not_offered_a_private_one(self, world):
        item_id = next(iter(world.private.items))
        world.stack.push(
            MoveToColumnCommand(world.window, world.private.id, item_id, "SECRET column", "Done")
        )
        world.stack.push(RenameListCommand(world.window, world.shared.id, "Home", "House"))
        async with _client(world) as client:
            undone = await (await client.post("/api/undo")).json()
        assert (undone["can_undo"], undone["can_redo"]) == (False, True)

    @pytest.mark.asyncio
    async def test_after_a_redo_too(self, world):
        item_id = next(iter(world.private.items))
        world.stack.push(RenameListCommand(world.window, world.shared.id, "Home", "House"))
        world.stack.push(
            EditReminderCommand(world.window, world.private.id, item_id, "SECRET visit", "x")
        )
        world.stack.undo()
        world.stack.undo()
        async with _client(world) as client:
            redone = await (await client.post("/api/redo")).json()
        assert (redone["can_undo"], redone["can_redo"]) == (True, False)


class TestListsChangedBy:
    def test_every_command_says_which_lists_it_changes(self, world):
        """A command of a new kind that does not is refused to the page."""
        kinds = [
            kind
            for kind in vars(commands).values()
            if isinstance(kind, type) and issubclass(kind, QUndoCommand) and kind != QUndoCommand
        ]
        assert len(kinds) > 25
        for kind in kinds:
            if kind is AddListCommand:
                continue
            assert "list_id" in kind.__init__.__annotations__, kind.__name__
            command = kind.__new__(kind)
            QUndoCommand.__init__(command)
            command._list_id = world.private.id  # pyright: ignore[reportAttributeAccessIssue]
            assert lists_changed_by(command, world.db) == [world.private]

    def test_a_list_being_added(self, world):
        new = create_todo_list("New")
        command = AddListCommand(world.window, new, None, activate=False)
        # Not on record yet, and the one on record once it is.
        assert lists_changed_by(command, world.db) == [new]
        merged = create_todo_list("New")
        merged.id = new.id
        world.db.lists[new.id] = merged
        changed = lists_changed_by(command, world.db)
        assert changed is not None
        assert changed[0] is merged

    def test_a_macro_changes_the_lists_of_its_parts(self, world):
        world.stack.beginMacro("Set due date and time")
        world.stack.push(RenameListCommand(world.window, world.shared.id, "Home", "House"))
        world.stack.push(RenameListCommand(world.window, world.private.id, "SECRET list", "x"))
        world.stack.endMacro()
        command = world.stack.command(0)
        assert command is not None
        assert lists_changed_by(command, world.db) == [world.shared, world.private]

    @pytest.mark.asyncio
    async def test_a_macro_with_a_private_list_in_it_is_not_the_pages(self, world):
        world.stack.beginMacro("Two lists")
        world.stack.push(RenameListCommand(world.window, world.shared.id, "Home", "House"))
        world.stack.push(RenameListCommand(world.window, world.private.id, "SECRET list", "x"))
        world.stack.endMacro()
        async with _client(world) as client:
            assert await (await client.get("/api/undo-state")).json() == NOTHING

    def test_what_cannot_be_told(self, world):
        assert lists_changed_by(QUndoCommand("?"), world.db) is None
        command = RenameListCommand(world.window, world.private.id, "SECRET list", "x")
        world.stack.beginMacro("?")
        world.stack.push(RenameListCommand(world.window, world.shared.id, "Home", "House"))
        world.stack.push(QUndoCommand("?"))
        world.stack.endMacro()
        macro = world.stack.command(0)
        assert macro is not None
        assert lists_changed_by(macro, world.db) is None
        # Removed a week after it was deleted: whether it was private is
        # no longer known.
        del world.db.lists[world.private.id]
        assert lists_changed_by(command, world.db) is None

    @pytest.mark.asyncio
    async def test_a_change_that_cannot_be_told_is_not_the_pages(self, world):
        world.stack.push(QUndoCommand("SECRET"))
        async with _client(world) as client:
            assert await (await client.get("/api/undo-state")).json() == NOTHING


class TestThePageIsTold:
    @staticmethod
    def _window(world, active):
        world.db.set_active_list(active.id)
        return SimpleNamespace(
            _database=world.db,
            _auto_scheduler=MagicMock(),
            _web_server=MagicMock(),
            _after_change_here=MagicMock(),
        )

    def test_with_a_private_list_open(self, world):
        """The list just made private is the one that is open."""
        from pytodo_qt.gui.main_window import MainWindow

        window = self._window(world, world.private)
        MainWindow._on_undo_index_changed(window)  # pyright: ignore[reportArgumentType]
        window._web_server.notify_clients.assert_called_once_with()
        # The change may be in another list. Whether there is anything to
        # send is seen when the push is due (#200).
        window._auto_scheduler.notify_change.assert_called_once_with()

    def test_with_a_shared_list_open(self, world):
        from pytodo_qt.gui.main_window import MainWindow

        window = self._window(world, world.shared)
        MainWindow._on_undo_index_changed(window)  # pyright: ignore[reportArgumentType]
        window._web_server.notify_clients.assert_called_once_with()
        window._auto_scheduler.notify_change.assert_called_once_with()

    @pytest.mark.parametrize("accepted", [True, False])
    @pytest.mark.parametrize("server", [True, False])
    def test_by_the_sync_settings(self, world, monkeypatch, accepted, server):
        """The other way to make a list private is no step of the undo stack."""
        from pytodo_qt.gui import main_window

        class Dialog:
            class DialogCode:
                Accepted = 1

            def __init__(self, *args, **kwargs) -> None:
                pass

            def exec(self) -> int:
                return int(accepted)

            def get_updated_list(self):
                return world.private

        monkeypatch.setattr(main_window, "ListSyncSettingsDialog", Dialog)
        world.db.set_active_list(world.private.id)
        window = world.window
        window._web_server = MagicMock() if server else None
        main_window.MainWindow._on_list_sync_settings(window)
        if server:
            assert window._web_server.notify_clients.call_count == int(accepted)
        assert window._save_database.called is accepted
        assert window._auto_scheduler.notify_change.call_count == int(accepted)
