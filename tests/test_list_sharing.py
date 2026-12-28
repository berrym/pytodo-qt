"""A device gets, and changes, only the lists that sync with it.

The server, the clients, the database and the dialogs are the real ones.
"""

import ast
import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pytodo_qt.core.database import DatabaseStorage
from pytodo_qt.core.list_sharing import (
    Exchanged,
    MergeCounts,
    data_for_device,
    merge_from_device,
)
from pytodo_qt.core.models import (
    Database,
    FocusSession,
    create_device,
    create_sync_group,
    create_todo_item,
    create_todo_list,
)
from pytodo_qt.crypto.key_exchange import IdentityKeyPair
from pytodo_qt.gui import messages
from pytodo_qt.gui.device_approvals import DeviceApprovals
from pytodo_qt.gui.dialogs.device_manager import DeviceManagerDialog
from pytodo_qt.gui.dialogs.peer_manager import PeerManagerDialog
from pytodo_qt.gui.dialogs.sync import SyncDialog
from pytodo_qt.gui.main_window import MainWindow
from pytodo_qt.net import client as client_module
from pytodo_qt.net import server as server_module
from pytodo_qt.net.client import AsyncClient
from pytodo_qt.net.server import AsyncServer
from pytodo_qt.net.sync_queue import SyncOperationType, SyncQueue, SyncResult, SyncStatus

SOURCE = Path(__file__).parent.parent / "src" / "pytodo_qt"
HERE, LAPTOP = IdentityKeyPair.generate(), IdentityKeyPair.generate()
LAPTOPS = LAPTOP.fingerprint()

# What the laptop has a part in, and what it has not.
GIVEN = {"Shared", "Laptop only", "Deleted"}
WITHHELD = {"Private", "Work only", "No device", "Private, deleted"}


def copy_of(database: Database) -> Database:
    return Database.from_dict(json.loads(json.dumps(database.to_dict())))


@pytest.fixture
def world(tmp_path):
    storage = DatabaseStorage(tmp_path / "test.db")
    storage.open()
    database = Database()
    lists = {}
    for name in sorted(GIVEN | WITHHELD):
        lists[name] = lst = create_todo_list(name)
        lst.add_item(create_todo_item(f"Task of {name}"))
        lst.private = name.startswith("Private")
        lst.deleted = "eleted" in name
        database.add_list(lst)
        database.focus_sessions.append(
            FocusSession(item_id=next(iter(lst.items)), list_id=lst.id, duration_seconds=60)
        )
    storage.save_database(database)
    laptop = create_device(LAPTOPS, "Laptop")
    laptop.trust_level = "trusted"
    storage.save_device(laptop)
    mine, work = create_sync_group("Mine"), create_sync_group("Work")
    storage.save_sync_group(mine)
    storage.save_sync_group(work)
    storage.add_device_to_group(laptop.id, mine.id)
    storage.set_groups_for_list(lists["Laptop only"].id, {mine.id})
    storage.set_groups_for_list(lists["Work only"].id, {work.id})
    storage.set_groups_for_list(lists["No device"].id, set())

    def item(name):
        return next(iter(lists[name].items.values()))

    yield SimpleNamespace(
        storage=storage, database=database, lists=lists, laptop=laptop, mine=mine, item=item
    )
    storage.close()


def names_in(data: bytes) -> set[str]:
    return {lst["name"] for lst in json.loads(data)["lists"].values()}


def changed_everywhere(world) -> tuple[bytes, Database]:
    """What a laptop sends that has every list, and changed each."""
    theirs = copy_of(world.database)
    for lst in theirs.lists.values():
        lst.private = False
        lst.name += " (changed)"
        lst.updated_at += 1000
        for item in lst.items.values():
            item.reminder += " (changed)"
            item.updated_at += 1000
        lst.add_item(create_todo_item("Added there"))
        theirs.focus_sessions.append(
            FocusSession(item_id=next(iter(lst.items)), list_id=lst.id, duration_seconds=1)
        )
    new = create_todo_list("New there")
    new.add_item(create_todo_item("First"))
    theirs.add_list(new)
    return json.dumps(theirs.to_dict()).encode(), theirs


def assert_only_its_lists_changed(world, before: dict, database: Database | None = None):
    after = (database or world.database).to_dict()
    changed = {
        before["lists"][list_id]["name"]
        for list_id, lst in before["lists"].items()
        if after["lists"][list_id] != lst
    }
    assert changed == GIVEN
    new = [lst["name"] for key, lst in after["lists"].items() if key not in before["lists"]]
    assert new == ["New there"]
    counted = {s["list_id"] for s in after["focus_sessions"] if s["duration_seconds"] == 1}
    assert counted == {str(world.lists[name].id) for name in GIVEN}


class TestWhatADeviceIsSent:
    def test_the_lists_that_sync_with_it(self, world):
        data = data_for_device(world.database, world.storage, LAPTOPS)
        assert names_in(data) == GIVEN
        sessions = {s["list_id"] for s in json.loads(data)["focus_sessions"]}
        assert sessions == {str(world.lists[name].id) for name in GIVEN}

    @pytest.mark.parametrize("name", sorted(WITHHELD))
    def test_no_trace_of_the_others(self, world, name):
        world.database.set_active_list(world.lists[name].id)
        text = data_for_device(world.database, world.storage, LAPTOPS).decode()
        assert name + '"' not in text
        assert str(world.lists[name].id) not in text
        assert str(world.item(name).id) not in text

    def test_a_list_made_private_and_not_saved_yet(self, world):
        world.lists["Shared"].private = True
        data = data_for_device(world.database, world.storage, LAPTOPS)
        assert names_in(data) == GIVEN - {"Shared"}

    def test_a_device_that_is_not_known(self, world):
        data = data_for_device(world.database, world.storage, "someone")
        assert json.loads(data)["lists"] == {}
        assert json.loads(data)["focus_sessions"] == []


class TestWhatADeviceMayChange:
    def test_the_lists_that_sync_with_it(self, world):
        before = world.database.to_dict()
        data, _theirs = changed_everywhere(world)
        counts = merge_from_device(world.database, world.storage, data, LAPTOPS, "Laptop")
        assert_only_its_lists_changed(world, before)
        # The item and the new item of the two lists that are shown, and
        # the new list's item.
        assert counts.merged == 2 * 2 + 1
        # Those two renamed, and the new one: the deleted one shows nothing.
        assert counts.lists == 2 + 1
        assert counts.sessions == len(GIVEN)
        assert len(counts.changed_lists) == len(GIVEN) + 1
        world.storage.save_database(world.database)
        assert_only_its_lists_changed(world, before, world.storage.load_database())

    def test_a_list_made_private_and_not_saved_yet(self, world):
        world.lists["Shared"].private = True
        data, _theirs = changed_everywhere(world)
        merge_from_device(world.database, world.storage, data, LAPTOPS)
        assert world.lists["Shared"].name == "Shared"
        assert len(world.lists["Shared"].items) == 1

    def test_a_device_that_is_not_known(self, world):
        before = world.database.to_dict()
        data, _theirs = changed_everywhere(world)
        counts = merge_from_device(world.database, world.storage, data, "someone")
        assert counts == MergeCounts()
        assert world.database.to_dict() == before

    @pytest.mark.parametrize("into", ["Shared", "New there"])
    def test_an_item_stays_in_the_list_it_is_in(self, world, into):
        """Items are stored under their id alone: the item would be taken
        out of the private list, and sent around with the other one."""
        private = world.item("Private")
        theirs = Database()
        target = create_todo_list(into)
        if into == "Shared":
            target.id = world.lists["Shared"].id
        taken = create_todo_item("Taken")
        taken.id, taken.updated_at = private.id, private.updated_at + 1000
        target.add_item(taken)
        theirs.add_list(target)
        data = json.dumps(theirs.to_dict()).encode()

        merge_from_device(world.database, world.storage, data, LAPTOPS)
        world.storage.save_database(world.database)

        loaded = world.storage.load_database()
        assert loaded.lists[world.lists["Private"].id].items[private.id].reminder == (
            "Task of Private"
        )
        assert private.id not in loaded.lists[target.id].items
        assert private.id not in world.database.lists[target.id].items

    def test_a_session_of_another_lists_item(self, world):
        """It would count for the item of the private list."""
        theirs = Database()
        theirs.focus_sessions = [
            FocusSession(item_id=world.item("Private").id, list_id=world.lists["Shared"].id)
        ]
        data = json.dumps(theirs.to_dict()).encode()
        count = len(world.database.focus_sessions)
        assert merge_from_device(world.database, world.storage, data, LAPTOPS) == MergeCounts()
        assert len(world.database.focus_sessions) == count
        assert len(world.storage.get_all_focus_sessions()) == count

    def test_a_session_sent_twice_counts_once(self, world):
        shared = world.lists["Shared"]
        session = FocusSession(item_id=world.item("Shared").id, list_id=shared.id)
        theirs = Database(focus_sessions=[session, session])
        data = json.dumps(theirs.to_dict()).encode()
        counts = merge_from_device(world.database, world.storage, data, LAPTOPS)
        assert (counts.merged, counts.lists, counts.sessions) == (0, 0, 1)

    def test_a_list_deleted_there_is_deleted_here(self, world):
        theirs = copy_of(world.database)
        for lst in theirs.lists.values():
            lst.deleted = True
            lst.updated_at += 1000
        data = json.dumps(theirs.to_dict()).encode()
        merge_from_device(world.database, world.storage, data, LAPTOPS)
        deleted = {name for name, lst in world.lists.items() if lst.deleted}
        assert deleted == GIVEN | {"Private, deleted"}


class TestWhatASyncCounts:
    """The message says what a person can see: tasks, lists, focus sessions."""

    @staticmethod
    def sent(world, change) -> MergeCounts:
        theirs = copy_of(world.database)
        change(theirs.lists[world.lists["Shared"].id], theirs)
        data = json.dumps(theirs.to_dict()).encode()
        return merge_from_device(world.database, world.storage, data, LAPTOPS, "Laptop")

    @staticmethod
    def shown(counts: MergeCounts) -> tuple[int, int, int]:
        return counts.merged, counts.lists, counts.sessions

    def test_a_task_added_to_a_list_is_one_item(self, world):
        """The list's time of change moves with it, and is not a second one."""
        shared = world.lists["Shared"]

        def add(lst, _theirs):
            lst.updated_at += 1000
            lst.add_item(create_todo_item("from laptop"))
            assert lst.updated_at > shared.updated_at

        counts = self.sent(world, add)
        assert self.shown(counts) == (1, 0, 0)
        assert counts.changed_lists == {shared.id}
        assert counts.anything

    def test_a_list_whose_time_alone_moved_shows_nothing_and_is_kept(self, world):
        shared = world.lists["Shared"]
        counts = self.sent(world, lambda lst, _theirs: setattr(lst, "updated_at", 2**60))
        assert self.shown(counts) == (0, 0, 0)
        assert counts.visible == 0
        assert counts.anything
        assert shared.updated_at == 2**60

    def test_a_task_changed_and_one_removed(self, world):
        extra = create_todo_item("Second")
        world.lists["Shared"].add_item(extra)

        def change(lst, _theirs):
            first, second = lst.items.values()
            first.reminder, first.updated_at = "Changed", first.updated_at + 1000
            second.mark_deleted()
            second.updated_at += 1000

        assert self.shown(self.sent(world, change)) == (2, 0, 0)

    def test_a_task_deleted_before_it_was_here_is_not_one(self, world):
        def add(lst, _theirs):
            gone = create_todo_item("Never seen here")
            gone.mark_deleted()
            lst.items[gone.id] = gone

        counts = self.sent(world, add)
        assert self.shown(counts) == (0, 0, 0)
        assert counts.anything
        assert len(world.lists["Shared"].items) == 2

    def test_a_deleted_task_that_changes_again_is_not_one(self, world):
        item = world.item("Shared")
        item.mark_deleted()

        def touch(lst, _theirs):
            lst.items[item.id].updated_at += 1000

        assert self.shown(self.sent(world, touch)) == (0, 0, 0)

    @pytest.mark.parametrize("what", ["renamed", "deleted"])
    def test_a_list_renamed_or_deleted_is_a_list(self, world, what):
        def change(lst, _theirs):
            lst.updated_at += 1000
            if what == "renamed":
                lst.name = "Renamed there"
            else:
                lst.deleted = True

        assert self.shown(self.sent(world, change)) == (0, 1, 0)

    def test_the_tasks_of_a_list_deleted_with_them_are_not_counted(self, world):
        def change(lst, _theirs):
            lst.deleted = True
            lst.updated_at += 1000
            lst.add_item(create_todo_item("Added, then the list was deleted"))

        assert self.shown(self.sent(world, change)) == (0, 1, 0)

    def test_a_list_brought_back_is_a_list(self, world):
        world.lists["Shared"].deleted = True

        def change(lst, _theirs):
            lst.deleted = False
            lst.updated_at += 1000

        assert self.shown(self.sent(world, change)) == (0, 1, 0)

    def test_a_deleted_list_that_is_renamed_shows_nothing(self, world):
        def change(lst, _theirs):
            lst.name = "Renamed, though deleted"
            lst.updated_at += 1000

        deleted = world.lists["Deleted"]
        theirs = copy_of(world.database)
        change(theirs.lists[deleted.id], theirs)
        data = json.dumps(theirs.to_dict()).encode()
        counts = merge_from_device(world.database, world.storage, data, LAPTOPS, "Laptop")
        assert self.shown(counts) == (0, 0, 0)
        assert deleted.name == "Renamed, though deleted"

    def test_a_new_list_is_a_list_and_its_tasks(self, world):
        def add(_lst, theirs):
            new = create_todo_list("New there")
            new.add_item(create_todo_item("First"))
            new.add_item(create_todo_item("Second"))
            gone = create_todo_item("Deleted there")
            gone.mark_deleted()
            new.items[gone.id] = gone
            theirs.add_list(new)

        assert self.shown(self.sent(world, add)) == (2, 1, 0)

    def test_a_new_list_that_is_deleted_already_shows_nothing(self, world):
        def add(_lst, theirs):
            new = create_todo_list("Gone before it came")
            new.add_item(create_todo_item("First"))
            new.deleted = True
            theirs.add_list(new)

        counts = self.sent(world, add)
        assert self.shown(counts) == (0, 0, 0)
        assert counts.anything

    def test_a_focus_session_is_not_an_item(self, world):
        def add(lst, theirs):
            theirs.focus_sessions.append(
                FocusSession(item_id=next(iter(lst.items)), list_id=lst.id, duration_seconds=5)
            )

        counts = self.sent(world, add)
        assert self.shown(counts) == (0, 0, 1)
        assert counts.anything and not counts.changed_lists

    def test_nothing_new(self, world):
        counts = self.sent(world, lambda _lst, _theirs: None)
        assert self.shown(counts) == (0, 0, 0)
        assert not counts.anything


# ---- Every way to sync ------------------------------------------------------


@asynccontextmanager
async def serving(data: bytes = b'{"lists": {}}', key=LAPTOP, **callbacks):
    """A running server, and what reached it."""
    received = []
    options = {
        "get_sync_data": lambda _fingerprint: data,
        "on_sync_received": lambda payload, _fingerprint: received.append(payload),
    }
    server = AsyncServer(host="127.0.0.1", port=0)
    with patch.object(
        server_module, "get_or_create_identity", return_value=SimpleNamespace(keypair=key)
    ):
        await server.start(may_sync=lambda _fingerprint: True, **(options | callbacks))
    assert server._server is not None
    try:
        yield SimpleNamespace(
            received=received, port=server._server.sockets[0].getsockname()[1], server=server
        )
    finally:
        await server.stop()


@pytest.fixture
def here(monkeypatch):
    monkeypatch.setattr(
        client_module, "get_or_create_identity", lambda: SimpleNamespace(keypair=HERE)
    )


@pytest.fixture
def announced(monkeypatch):
    """The laptop, found on the network."""
    peer = SimpleNamespace(
        name="Laptop",
        hostname="Laptop",
        display_name="Laptop",
        address="127.0.0.1",
        port=0,
        fingerprint=LAPTOPS,
        is_local=False,
        protocol_version=2,
    )
    service = SimpleNamespace(get_peers=lambda: [peer], get_peer=lambda _name: peer)
    for module in (
        "device_approvals",
        "main_window",
        "dialogs.device_manager",
        "dialogs.peer_manager",
    ):
        monkeypatch.setattr(f"pytodo_qt.gui.{module}.get_discovery_service", lambda: service)
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(messages, kind, MagicMock())
    monkeypatch.setattr(messages, "question", AsyncMock(return_value=True))
    return peer


@pytest.fixture
def window(world):
    window = MagicMock()
    window._database, window._storage = world.database, world.storage
    window._approvals = DeviceApprovals(world.storage)
    window._auto_syncing_devices = set()
    for method in (
        "_take_from_device",
        "_merge_sync_data_internal",
        "_merge_sync_data",
        "_get_sync_data",
    ):
        bound = getattr(MainWindow, method).__get__(window)
        setattr(window, method, bound)
    return window


async def run_slot(dialog, slot):
    """A coroutine slot only starts when it is called."""
    await getattr(dialog, slot).__wrapped__(dialog)


DIALOGS = {
    "Device Manager, a device": (DeviceManagerDialog, "_on_sync"),
    "Device Manager, all devices": (DeviceManagerDialog, "_on_sync_all"),
    "Device Manager, a group": (DeviceManagerDialog, "_on_sync_group"),
    "Device Manager, discovery": (DeviceManagerDialog, "_on_peer_sync"),
    "Peer Manager": (PeerManagerDialog, "_on_sync"),
}


class TestEveryWayToSync:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("way", DIALOGS)
    async def test_the_dialogs(self, qtbot, world, here, announced, way):
        kind, slot = DIALOGS[way]
        before = world.database.to_dict()
        data, _theirs = changed_everywhere(world)
        async with serving(data) as there:
            announced.port = there.port
            dialog = kind(None, world.database, world.storage, DeviceApprovals(world.storage))
            qtbot.addWidget(dialog)
            came_from = []
            dialog.sync_data_received.connect(lambda _data, name: came_from.append(name))
            dialog.peer_table.selectRow(0)
            if kind is DeviceManagerDialog:
                dialog.device_table.selectRow(0)
                dialog.group_table.selectRow(0)
            await run_slot(dialog, slot)
        assert came_from == ["Laptop"]
        assert_only_its_lists_changed(world, before)
        (sent,) = there.received
        assert names_in(sent) == {f"{name} (changed)" for name in GIVEN} | {"New there"}

    @pytest.mark.asyncio
    async def test_a_push_to_an_address(self, qtbot, world, here, announced):
        async with serving() as there:
            dialog = SyncDialog(
                None, "push", world.database, DeviceApprovals(world.storage), world.storage
            )
            qtbot.addWidget(dialog)
            dialog.host_edit.setText("127.0.0.1")
            dialog.port_spin.setValue(there.port)
            await run_slot(dialog, "_on_sync")
        (sent,) = there.received
        assert names_in(sent) == GIVEN

    def test_a_pull_from_an_address(self, world, window):
        before = world.database.to_dict()
        data, _theirs = changed_everywhere(world)
        dialog = MagicMock()
        dialog.exec.return_value = SyncDialog.DialogCode.Accepted
        dialog.get_peer_fingerprint.return_value = LAPTOPS
        dialog.get_last_address.return_value = "127.0.0.1:5364"
        dialog.get_sync_result.return_value = data
        with patch("pytodo_qt.gui.main_window.SyncDialog") as made:
            made.DialogCode = SyncDialog.DialogCode
            made.return_value = dialog
            with (
                patch.object(messages, "information"),
                patch.object(messages, "warning") as warning,
                patch("pytodo_qt.core.models.advance_all_overdue_recurring"),
            ):
                MainWindow._on_sync_pull(window)
        warning.assert_not_called()
        assert made.call_args.kwargs["storage"] is world.storage
        assert_only_its_lists_changed(world, before)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("way", "pulls"),
        [
            ("menu pull", True),
            ("menu push", False),
            ("change", False),
            ("timer", True),
            ("queued", True),
            ("group", True),
        ],
    )
    async def test_the_main_window(self, world, window, here, announced, way, pulls):
        before = world.database.to_dict()
        data, _theirs = changed_everywhere(world)
        client = AsyncClient(may_sync=lambda _fingerprint: True)
        window._sync_queue = SyncQueue(client)
        await window._sync_queue.start()
        tasks = set()
        async with serving(data) as there:
            announced.port = there.port
            with (
                patch(
                    "pytodo_qt.gui.main_window.asyncio.ensure_future",
                    lambda coroutine: tasks.add(asyncio.create_task(coroutine)),
                ),
                patch("pytodo_qt.gui.main_window.asyncio.sleep", AsyncMock()),
            ):
                if way == "menu pull":
                    MainWindow._do_sync_pull(window, "127.0.0.1", there.port, LAPTOPS)
                elif way == "menu push":
                    MainWindow._do_sync_push(window, "127.0.0.1", there.port, LAPTOPS)
                elif way == "change":
                    await MainWindow._async_auto_push(window)
                elif way == "timer":
                    await MainWindow._auto_sync_with_device(window, world.laptop, announced)
                elif way == "queued":
                    await MainWindow._process_pending_syncs(
                        window, world.laptop, announced, [MagicMock()]
                    )
                else:
                    await MainWindow._do_bulk_sync(window, [world.laptop], "Mine")
                await asyncio.gather(*tasks)
        await window._sync_queue.stop()
        if pulls:
            assert_only_its_lists_changed(world, before)
        else:
            assert world.database.to_dict() == before
        if way != "menu pull":
            (sent,) = there.received
            expected = {f"{name} (changed)" for name in GIVEN} | {"New there"}
            assert names_in(sent) == (expected if pulls else GIVEN)

    @pytest.mark.asyncio
    async def test_the_server(self, world, window):
        before = world.database.to_dict()
        data, _theirs = changed_everywhere(world)
        with patch.object(
            client_module, "get_or_create_identity", return_value=SimpleNamespace(keypair=LAPTOP)
        ):
            client = AsyncClient(may_sync=lambda _fingerprint: True)
            async with serving(
                key=HERE,
                get_sync_data=window._get_sync_data,
                on_sync_received=lambda payload, fingerprint: MainWindow._on_sync_received(
                    window, payload, fingerprint
                ),
            ) as there:
                ok, pulled = await client.sync_pull(
                    "127.0.0.1", there.port, fingerprint=HERE.fingerprint()
                )
                assert ok and names_in(pulled) == GIVEN
                assert await client.sync_push(
                    "127.0.0.1", there.port, data, fingerprint=HERE.fingerprint()
                )
        assert_only_its_lists_changed(world, before)
        window._save_database.assert_called_once()

    @pytest.fixture
    def pushing(self, world, window, here, announced):
        """The window with its own push, and changes made as a person does."""
        window._sync_queue = SyncQueue(AsyncClient(may_sync=lambda _fingerprint: True))
        window._push_due = window._pushing = window._shutting_down = False
        for method in (
            "_on_auto_push",
            "_push_and_follow",
            "_push_if_due",
            "_async_auto_push",
            "_auto_sync_with_device",
        ):
            setattr(window, method, getattr(MainWindow, method).__get__(window))

        def change(name: str, text: str = "Changed") -> None:
            item = world.item(name)
            item.reminder = text
            item.updated_at += 1000

        @asynccontextmanager
        async def laptop(**callbacks):
            async with serving(**callbacks) as there:
                announced.port = there.port
                await window._sync_queue.start()
                yield there
                await window._sync_queue.stop()

        return SimpleNamespace(
            window=window, change=change, laptop=laptop, push=window._async_auto_push
        )

    @pytest.mark.asyncio
    async def test_a_push_goes_out_only_with_something_new(self, world, pushing):
        status = pushing.window.status_bar_widget.set_sync_status
        async with pushing.laptop() as there:
            await pushing.push()
            assert len(there.received) == 1
            status.reset_mock()
            await pushing.push()
            pushing.change("Private")
            world.database.set_active_list(world.lists["Private"].id)
            await pushing.push()
            pushing.change("Work only")
            world.database.set_active_list(world.lists["Laptop only"].id)
            await pushing.push()
            assert len(there.received) == 1
            status.assert_not_called()
            pushing.change("Shared", "Bread")
            await pushing.push()
        assert len(there.received) == 2
        assert b"Bread" in there.received[1]

    @pytest.mark.asyncio
    async def test_a_list_that_syncs_with_more_devices_is_something_new(self, world, pushing):
        async with pushing.laptop() as there:
            await pushing.push()
            world.storage.set_groups_for_list(world.lists["No device"].id, None)
            await pushing.push()
            world.lists["Private"].private = False
            world.storage.save_database(world.database)
            await pushing.push()
        assert [names_in(sent) - GIVEN for sent in there.received] == [
            set(),
            {"No device"},
            {"No device", "Private"},
        ]

    @pytest.mark.asyncio
    async def test_what_a_device_sent_itself_is_not_sent_back(self, world, pushing):
        """Though it has the lists and the sessions in another order."""
        async with pushing.laptop() as there:
            await pushing.push()
            theirs = copy_of(world.database)
            gone = {world.lists[name].id for name in WITHHELD}
            theirs.lists = {k: v for k, v in reversed(theirs.lists.items()) if k not in gone}
            theirs.focus_sessions = [
                s for s in reversed(theirs.focus_sessions) if s.list_id not in gone
            ]
            item = theirs.lists[world.lists["Shared"].id].items[world.item("Shared").id]
            item.reminder, item.updated_at = "From there", item.updated_at + 1000
            data = json.dumps(theirs.to_dict()).encode()
            MainWindow._on_sync_received(pushing.window, data, LAPTOPS)
            assert world.item("Shared").reminder == "From there"
            pushing.change("Private")
            await pushing.push()
            assert len(there.received) == 1
            pushing.change("Shared", "From here")
            await pushing.push()
        assert len(there.received) == 2

    @pytest.mark.asyncio
    async def test_a_push_that_failed_is_made_again(self, pushing, announced):
        async with pushing.laptop() as there:
            port, announced.port = announced.port, 1
            with patch("pytodo_qt.net.sync_queue.asyncio.sleep", AsyncMock()):
                await pushing.push()
            assert there.received == []
            announced.port = port
            await pushing.push()
        assert len(there.received) == 1

    @pytest.mark.asyncio
    async def test_a_push_due_during_a_push_follows_it_once(self, pushing):
        """Each task ticked off after its reminder is pushed at once (#199)."""
        received = []

        def taken(payload: bytes, _fingerprint: str) -> None:
            received.append(payload)
            if len(received) == 1:
                for text in ("Two", "Three"):
                    pushing.change("Shared", text)
                    pushing.window._on_auto_push()

        async with pushing.laptop(on_sync_received=taken):
            pushing.change("Shared", "One")
            for _ in range(3):
                pushing.window._on_auto_push()
            for _ in range(30):
                await asyncio.sleep(0.02)
        assert len(received) == 2
        assert b"One" in received[0]
        assert b"Three" in received[1]
        assert (pushing.window._pushing, pushing.window._push_due) == (False, False)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("quitting", [False, True])
    async def test_a_push_due_during_a_sync_follows_it_once(
        self, world, pushing, announced, quitting
    ):
        received = []

        def taken(payload: bytes, _fingerprint: str) -> None:
            """The sync has sent its data; three changes come after that."""
            received.append(payload)
            if len(received) == 1:
                for text in ("One", "Two", "Three"):
                    pushing.change("Shared", text)
                    pushing.window._on_auto_push()
                pushing.window._shutting_down = quitting

        wait = asyncio.sleep
        async with pushing.laptop(on_sync_received=taken):
            with patch("pytodo_qt.gui.main_window.asyncio.sleep", AsyncMock()):
                assert await pushing.window._auto_sync_with_device(world.laptop, announced)
            assert len(received) == 1
            for _ in range(20):
                await wait(0.02)
        assert len(received) == (1 if quitting else 2)
        if not quitting:
            assert b"Three" in received[1]
            assert pushing.window._push_due is False

    def test_a_focus_session_is_something_to_push(self, world, window):
        window._focus_timer_dialog = None
        item, lst = world.item("Shared"), world.lists["Shared"]
        MainWindow._record_focus_session(
            window, item.id, lst.id, "2026-12-27T10:00:00", 1500, True, "work"
        )
        window._auto_scheduler.notify_change.assert_called_once_with()

    @pytest.mark.parametrize("data", [b"", b"no JSON", b"[]", b'{"lists": {}}', b"\xff"])
    def test_a_message_that_is_not_ours_is_compared_as_it_is(self, data):
        exchanged = Exchanged()
        assert not exchanged.has(LAPTOPS, data)
        exchanged.received(LAPTOPS, data)
        assert exchanged.has(LAPTOPS, data)
        assert not exchanged.has(LAPTOPS, data + b" ")
        assert not exchanged.has("another", data)

    def test_a_new_list_without_items_is_saved(self, world, window):
        theirs = Database()
        theirs.add_list(create_todo_list("Empty"))
        data = json.dumps(theirs.to_dict()).encode()
        MainWindow._on_sync_received(window, data, LAPTOPS)
        window._save_database.assert_called_once()

    @staticmethod
    def sent(world, what: str) -> bytes:
        theirs = copy_of(world.database)
        shared = theirs.lists[world.lists["Shared"].id]
        if what == "a task":
            shared.add_item(create_todo_item("from laptop"))
            shared.updated_at += 1000
        elif what == "a list renamed":
            shared.name = "Renamed there"
            shared.updated_at += 1000
        elif what == "a focus session":
            theirs.focus_sessions.append(
                FocusSession(
                    item_id=next(iter(shared.items)), list_id=shared.id, duration_seconds=5
                )
            )
        elif what == "a list's time of change":
            shared.updated_at += 1000
        return json.dumps(theirs.to_dict()).encode()

    @pytest.mark.parametrize(
        ("what", "saved"),
        [
            ("a task", True),
            ("a list renamed", True),
            ("a focus session", True),
            ("a list's time of change", True),
            ("nothing", False),
        ],
    )
    def test_what_a_sync_that_comes_in_brought_is_saved(self, world, window, what, saved):
        MainWindow._on_sync_received(window, self.sent(world, what), LAPTOPS)
        assert window._save_database.called is saved
        assert window._refresh_ui.called is saved

    @pytest.mark.asyncio
    @pytest.mark.parametrize("way", ["timer", "queued"])
    @pytest.mark.parametrize("push", ["works", "fails", "raises"])
    @pytest.mark.parametrize(("what", "taken"), [("a task", 1), ("nothing", 0)])
    async def test_what_was_pulled_is_saved_and_shown_before_the_push(
        self, world, window, announced, way, push, what, taken
    ):
        """And stays so, whatever becomes of the push (#201)."""
        window._save_database.side_effect = lambda: world.storage.save_database(world.database)
        list_id = world.lists["Shared"].id
        at_the_push = []

        async def execute(operation):
            if operation.operation_type is SyncOperationType.PULL:
                return SyncResult(success=True, data=self.sent(world, what))
            stored = world.storage.load_database().lists[list_id]
            at_the_push.append(
                (
                    "from laptop" in {item.reminder for item in stored.items.values()},
                    window._refresh_ui.call_count,
                    window._web_server.notify_clients.call_count,
                )
            )
            if push == "raises":
                raise OSError("gone")
            return SyncResult(success=push == "works", status=SyncStatus.FAILED)

        window._sync_queue.execute = execute
        pending = MagicMock()
        with patch("pytodo_qt.gui.main_window.asyncio.sleep", AsyncMock()):
            if way == "timer":
                went = await MainWindow._auto_sync_with_device(window, world.laptop, announced)
                assert went is (push == "works")
            else:
                await MainWindow._process_pending_syncs(window, world.laptop, announced, [pending])
                assert window._offline_queue.remove.called is (push == "works")
        assert at_the_push == [(bool(taken), taken, taken)]
        assert window._save_database.call_count == taken
        said = "success" if push == "works" else "error"
        assert window.status_bar_widget.set_sync_status.call_args.args[0] == said

    @pytest.mark.parametrize(
        ("what", "said"),
        [
            ("a task", "Merged 1 item from remote."),
            ("a list renamed", "Merged 1 list from remote."),
            ("a focus session", "Merged 1 focus session from remote."),
            ("a list's time of change", "Databases are identical."),
            ("nothing", "Databases are identical."),
        ],
    )
    def test_the_message_says_what_a_person_can_see(self, world, window, monkeypatch, what, said):
        shown = MagicMock()
        monkeypatch.setattr(messages, "information", shown)
        window.tr = lambda text: text
        window._merge_sync_data(self.sent(world, what), LAPTOPS, "Laptop")
        assert shown.call_args.args[2] == said

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("what", "said"),
        [
            ("a task", "Pulled and merged 1 item from"),
            ("a list renamed", "Pulled and merged 1 list from"),
            ("a list's time of change", "Databases are identical with"),
        ],
    )
    async def test_a_pull_from_the_menu_says_it_too(
        self, world, window, here, announced, what, said
    ):
        window.tr = lambda text: text
        window._sync_queue = SyncQueue(AsyncClient(may_sync=lambda _fingerprint: True))
        await window._sync_queue.start()
        tasks = set()
        async with serving(self.sent(world, what)) as there:
            with patch(
                "pytodo_qt.gui.main_window.asyncio.ensure_future",
                lambda coroutine: tasks.add(asyncio.create_task(coroutine)),
            ):
                MainWindow._do_sync_pull(window, "127.0.0.1", there.port, LAPTOPS)
                await asyncio.gather(*tasks)
        await window._sync_queue.stop()
        assert messages.information.call_args.args[2].startswith(said)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("what", "said"),
        [
            ("a task", "Merged 1 item."),
            ("a list renamed", "Merged 1 list."),
            ("a focus session", "Merged 1 focus session."),
            ("a list's time of change", "Databases are identical."),
        ],
    )
    async def test_the_peer_manager_says_it_too(self, qtbot, world, here, announced, what, said):
        async with serving(self.sent(world, what)) as there:
            announced.port = there.port
            dialog = PeerManagerDialog(
                None, world.database, world.storage, DeviceApprovals(world.storage)
            )
            qtbot.addWidget(dialog)
            dialog.peer_table.selectRow(0)
            await run_slot(dialog, "_on_sync")
        assert said in messages.information.call_args.args[2]

    def test_no_other_way_to_make_or_to_merge_the_data(self):
        """Each of the two is done in list_sharing only."""
        makers = {}
        for path in SOURCE.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                name = getattr(node, "attr", None)
                if isinstance(node, ast.Attribute) and name in (
                    "to_dict_for_device",
                    "resolve_name_collision",
                ):
                    makers.setdefault(name, set()).add(path.name)
        assert makers == {
            "to_dict_for_device": {"list_sharing.py"},
            "resolve_name_collision": {"list_sharing.py"},
        }
