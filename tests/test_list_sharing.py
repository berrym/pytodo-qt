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
from pytodo_qt.core.list_sharing import MergeCounts, data_for_device, merge_from_device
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
from pytodo_qt.net.sync_queue import SyncQueue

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
        # For each: the list, its item, the new item and the session; and
        # the new list's item.
        assert counts.merged == 4 * len(GIVEN) + 1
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
        assert merge_from_device(world.database, world.storage, data, LAPTOPS).merged == 0
        assert len(world.database.focus_sessions) == count
        assert len(world.storage.get_all_focus_sessions()) == count

    def test_a_session_sent_twice_counts_once(self, world):
        shared = world.lists["Shared"]
        session = FocusSession(item_id=world.item("Shared").id, list_id=shared.id)
        theirs = Database(focus_sessions=[session, session])
        data = json.dumps(theirs.to_dict()).encode()
        assert merge_from_device(world.database, world.storage, data, LAPTOPS).merged == 1

    def test_a_list_deleted_there_is_deleted_here(self, world):
        theirs = copy_of(world.database)
        for lst in theirs.lists.values():
            lst.deleted = True
            lst.updated_at += 1000
        data = json.dumps(theirs.to_dict()).encode()
        merge_from_device(world.database, world.storage, data, LAPTOPS)
        deleted = {name for name, lst in world.lists.items() if lst.deleted}
        assert deleted == GIVEN | {"Private, deleted"}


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
    for method in ("_merge_sync_data_internal", "_merge_sync_data", "_get_sync_data"):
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
            dialog.peer_table.selectRow(0)
            if kind is DeviceManagerDialog:
                dialog.device_table.selectRow(0)
                dialog.group_table.selectRow(0)
            await run_slot(dialog, slot)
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

    def test_a_new_list_without_items_is_saved(self, world, window):
        theirs = Database()
        theirs.add_list(create_todo_list("Empty"))
        data = json.dumps(theirs.to_dict()).encode()
        MainWindow._on_sync_received(window, data, LAPTOPS)
        window._save_database.assert_called_once()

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
