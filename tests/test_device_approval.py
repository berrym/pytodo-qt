"""Nothing is synced with a device that no person approved.

The server, the clients, the database and the dialogs are the real ones.
"""

import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QMessageBox, QWidget

from pytodo_qt.core.database import SCHEMA_VERSION, DatabaseStorage
from pytodo_qt.core.list_sharing import MergeCounts
from pytodo_qt.core.models import (
    Database,
    Device,
    create_device,
    create_sync_group,
    create_todo_item,
    create_todo_list,
)
from pytodo_qt.crypto.key_exchange import IdentityKeyPair
from pytodo_qt.gui import device_approvals, messages
from pytodo_qt.gui.device_approvals import DeviceApprovals, plain_name
from pytodo_qt.gui.dialogs.device_manager import DeviceManagerDialog
from pytodo_qt.gui.dialogs.list_sync_settings import ListSyncSettingsDialog
from pytodo_qt.gui.dialogs.peer_manager import PeerManagerDialog
from pytodo_qt.gui.dialogs.sync import SyncDialog
from pytodo_qt.gui.main_window import MainWindow
from pytodo_qt.gui.messages import Reports, Severity
from pytodo_qt.net import client as client_module
from pytodo_qt.net import server as server_module
from pytodo_qt.net.client import AsyncClient
from pytodo_qt.net.protocol import Message, MessageType
from pytodo_qt.net.server import AsyncServer
from pytodo_qt.net.sync_queue import (
    SyncQueue,
    SyncResult,
    SyncStatus,
    create_pull_operation,
    create_push_operation,
)

HERE, THERE = IdentityKeyPair.generate(), IdentityKeyPair.generate()
THEIRS = THERE.fingerprint()

LEVELS = [
    # trust level, approved, whether it may sync
    (None, False, False),
    ("normal", False, False),
    ("normal", True, True),
    ("trusted", False, True),
    ("trusted", True, True),
    ("blocked", False, False),
    ("blocked", True, False),
]


@pytest.fixture
def storage(tmp_path):
    storage = DatabaseStorage(tmp_path / "test.db")
    storage.open()
    yield storage
    storage.close()


@pytest.fixture
def approvals(storage):
    return DeviceApprovals(storage)


@pytest.fixture
def announce(monkeypatch):
    """Let devices be found on the network."""
    peers = []
    service = SimpleNamespace(
        get_peers=lambda: peers,
        get_peer=lambda name: next((p for p in peers if p.name == name), None),
    )
    for module in (
        "pytodo_qt.gui.device_approvals",
        "pytodo_qt.gui.main_window",
        "pytodo_qt.gui.dialogs.device_manager",
        "pytodo_qt.gui.dialogs.peer_manager",
    ):
        monkeypatch.setattr(f"{module}.get_discovery_service", lambda: service)

    def add(name="Laptop", address="127.0.0.1", port=5364, fingerprint=THEIRS):
        peer = SimpleNamespace(
            name=name,
            hostname=name,
            display_name=name,
            address=address,
            port=port,
            fingerprint=fingerprint,
            is_local=False,
            protocol_version=2,
        )
        peers[:] = [p for p in peers if p.fingerprint != fingerprint] + [peer]
        return peer

    return add


def known(storage, trust_level, approved=False, name="Laptop", fingerprint=THEIRS) -> Device:
    device = create_device(fingerprint, name)
    device.trust_level, device.approved = trust_level, approved
    storage.save_device(device)
    return device


@asynccontextmanager
async def serving(may_sync, key=THERE, data=b'{"lists": {}}'):
    """A running server, and what reached it."""
    seen = SimpleNamespace(asked=0, received=[], refused=[], connected=[], port=0)

    def answer(_fingerprint):
        seen.asked += 1
        return data

    server = AsyncServer(host="127.0.0.1", port=0)
    with patch.object(
        server_module, "get_or_create_identity", return_value=SimpleNamespace(keypair=key)
    ):
        await server.start(
            get_sync_data=answer,
            on_sync_received=lambda payload, _fingerprint: seen.received.append(payload),
            on_client_connected=lambda _address, fingerprint: seen.connected.append(fingerprint),
            may_sync=may_sync,
            on_sync_refused=lambda host, fingerprint: seen.refused.append((host, fingerprint)),
        )
    assert server._server is not None
    seen.port = server._server.sockets[0].getsockname()[1]
    seen.server = server
    try:
        yield seen
    finally:
        await server.stop()


def yes(_fingerprint):
    return True


def client_with(may_sync, key=HERE) -> AsyncClient:
    with patch.object(
        client_module, "get_or_create_identity", return_value=SimpleNamespace(keypair=key)
    ):
        return AsyncClient(may_sync=may_sync)


class TestTheServer:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("trust_level", "approved", "allowed"), LEVELS)
    async def test_only_an_approved_device_gets_or_gives_anything(
        self, qapp, storage, approvals, trust_level, approved, allowed
    ):
        if trust_level is not None:
            known(storage, trust_level, approved, fingerprint=HERE.fingerprint())
        async with serving(approvals.may_sync) as there:
            client = client_with(yes)
            pulled = await client.sync_pull("127.0.0.1", there.port)
            assert client.was_refused() is not allowed
            pushed = await client.sync_push("127.0.0.1", there.port, b"data")
            assert client.was_refused() is not allowed
        assert pulled == ((True, b'{"lists": {}}') if allowed else (False, b""))
        assert pushed is allowed
        assert (there.asked, there.received) == ((1, [b"data"]) if allowed else (0, []))
        assert there.refused == ([] if allowed else [("127.0.0.1", HERE.fingerprint())] * 2)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("may_sync", [None, MagicMock(side_effect=sqlite3.Error("locked"))])
    async def test_in_doubt_it_refuses(self, qapp, may_sync):
        async with serving(may_sync) as there:
            client = client_with(yes)
            assert await client.sync_pull("127.0.0.1", there.port) == (False, b"")
            assert not await client.sync_push("127.0.0.1", there.port, b"data")
        assert (there.asked, there.received) == (0, [])

    @pytest.mark.asyncio
    async def test_a_long_push_gets_the_answer_and_is_not_decrypted(self, qapp):
        async with serving(lambda _fingerprint: False) as there:
            decrypted = []
            with patch.object(
                server_module.AESGCMCipher,
                "decrypt_bytes",
                lambda _self, data: decrypted.append(len(data)) or b"\x07",
            ):
                client = client_with(yes)
                pushed = await client.sync_push("127.0.0.1", there.port, b"x" * 20_000_000)
        assert not pushed
        # What is decrypted is the answer, which the client reads.
        assert len(decrypted) == 1
        assert decrypted[0] < 200
        assert len(there.refused) == 1

    @pytest.mark.asyncio
    async def test_it_closes_the_connection_after_a_refusal(self, qapp):
        async with serving(lambda _fingerprint: False) as there:
            client = client_with(yes)
            assert await client.connect("127.0.0.1", there.port)
            for _ in range(2):
                await client._send_message(Message.create(MessageType.SYNC_REQUEST, b"{}"))
            first = await client._recv_message()
            second = await client._recv_message()
            await client.close_connection()
        assert first is not None
        assert first.header.msg_type == MessageType.ERROR
        assert second is None
        assert len(there.refused) == 1

    @pytest.mark.asyncio
    async def test_blocked_while_it_was_sending(self, qapp):
        """Allowed when the message began, not when it had arrived."""
        answers = iter([True, False])
        async with serving(lambda _fingerprint: next(answers)) as there:
            client = client_with(yes)
            assert not await client.sync_push("127.0.0.1", there.port, b"data")
        assert there.received == []
        assert client.was_refused()

    @pytest.mark.asyncio
    async def test_a_ping_is_answered_and_tells_nobody(self, qapp):
        async with serving(lambda _fingerprint: False) as there:
            client = client_with(None)
            ok, _latency = await client.ping("127.0.0.1", there.port)
            assert ok
            assert await client.identify("127.0.0.1", there.port) == THEIRS
        assert there.refused == []

    @pytest.mark.asyncio
    async def test_a_ping_cannot_carry_much(self, qapp):
        async with serving(lambda _fingerprint: False) as there:
            client = client_with(None)
            assert await client.connect("127.0.0.1", there.port)
            await client._send_message(Message.create(MessageType.PING, b"x" * 5000))
            assert await client._recv_message() is None
            await client.close_connection()


class TestTheClient:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("trust_level", "approved", "allowed"), LEVELS)
    async def test_it_sends_and_takes_nothing_without_approval(
        self, qapp, storage, approvals, trust_level, approved, allowed
    ):
        if trust_level is not None:
            known(storage, trust_level, approved)
        async with serving(yes) as there:
            client = client_with(approvals.may_sync)
            ok, _data = await client.sync_pull("127.0.0.1", there.port, fingerprint=THEIRS)
            pushed = await client.sync_push("127.0.0.1", there.port, b"data", fingerprint=THEIRS)
        assert (ok, pushed) == (allowed, allowed)
        assert (there.asked, len(there.received)) == ((1, 1) if allowed else (0, 0))
        # It is this side that said no: the other one is not to be blamed.
        assert not client.was_refused()

    @pytest.mark.asyncio
    async def test_without_anyone_to_ask_it_syncs_with_nobody(self, qapp):
        async with serving(yes) as there:
            client = client_with(None)
            assert await client.sync_pull("127.0.0.1", there.port) == (False, b"")
            assert not await client.sync_push("127.0.0.1", there.port, b"data")
        assert (there.asked, there.received) == (0, [])

    @pytest.mark.asyncio
    async def test_blocked_while_the_answer_came(self, qapp):
        answers = iter([True, False])
        async with serving(yes) as there:
            client = client_with(lambda _fingerprint: next(answers))
            assert await client.sync_pull("127.0.0.1", there.port) == (False, b"")
        assert there.asked == 1

    @pytest.mark.asyncio
    async def test_a_refusal_is_not_tried_again_and_is_told_apart(self, qapp):
        async with serving(lambda _fingerprint: False) as there:
            queue = SyncQueue(client_with(yes))
            await queue.start()
            pull = await queue.execute(create_pull_operation("127.0.0.1", there.port))
            push = await queue.execute(create_push_operation("127.0.0.1", there.port, b"data"))
            await queue.stop()
        assert (pull.status, push.status) == (SyncStatus.REFUSED, SyncStatus.REFUSED)
        assert len(there.refused) == 2

    @pytest.mark.asyncio
    async def test_a_refusal_is_forgotten_by_the_next_sync(self, qapp):
        answers = iter([False, True, True])
        async with serving(lambda _fingerprint: next(answers)) as there:
            client = client_with(yes)
            assert not await client.sync_push("127.0.0.1", there.port, b"data")
            assert client.was_refused()
            assert await client.sync_push("127.0.0.1", there.port, b"data")
            assert not client.was_refused()


class TestTheDatabase:
    def test_an_earlier_version_is_asked_about_once_more(self, tmp_path):
        """Every device that connected was "normal" there."""
        path = tmp_path / "old.db"
        storage = DatabaseStorage(path)
        storage.open()
        storage.close()
        connection = sqlite3.connect(path)
        connection.execute("ALTER TABLE devices DROP COLUMN approved")
        connection.execute("UPDATE metadata SET value = '30' WHERE key = 'schema_version'")
        for level in ("normal", "trusted", "blocked"):
            connection.execute(
                "INSERT INTO devices VALUES (?, ?, ?, 1, 2, '10.0.0.2:5364', ?)",
                (str(create_device("x").id), f"{level}-key", level.title(), level),
            )
        connection.commit()
        connection.close()
        for _ in range(2):
            storage = DatabaseStorage(path)
            storage.open()
            assert storage.get_schema_version() == SCHEMA_VERSION
            devices = {
                d.name: (d.trust_level, d.may_sync)
                for d in storage.get_all_devices(include_blocked=True)
            }
            storage.close()
            assert devices == {
                "Normal": ("normal", False),
                "Trusted": ("trusted", True),
                "Blocked": ("blocked", False),
            }

    def test_what_an_earlier_version_saves_is_not_approved(self, storage):
        device = known(storage, "normal", approved=True)
        storage.connection.execute(
            "INSERT OR REPLACE INTO devices (id, fingerprint, name, first_seen, last_seen,"
            " last_address, trust_level) VALUES (?, ?, 'Laptop', 1, 2, '', 'normal')",
            (str(device.id), THEIRS),
        )
        assert not storage.get_device(device.id).may_sync

    @pytest.mark.parametrize(
        ("level", "may_sync"), [("normal", True), ("trusted", True), ("blocked", False)]
    )
    def test_a_decision(self, storage, level, may_sync):
        for before in ("normal", "trusted", "blocked"):
            device = known(storage, before, name=before, fingerprint=f"{before}-key")
            assert storage.set_device_trust(device.id, level)
            saved = storage.get_device(device.id)
            assert (saved.trust_level, saved.may_sync, saved.name) == (level, may_sync, before)

    def test_blocked_then_allowed_by_an_earlier_version_is_asked_about(self, storage):
        device = known(storage, "normal", approved=True)
        storage.set_device_trust(device.id, "blocked")
        storage.connection.execute("UPDATE devices SET trust_level = 'normal'")
        assert not storage.get_device(device.id).may_sync

    def test_being_seen_changes_nothing_else(self, storage):
        device = known(storage, "blocked")
        assert storage.record_device_seen(THEIRS, "10.0.0.9:5364")
        assert storage.record_device_seen(THEIRS)
        saved = storage.get_device(device.id)
        assert (saved.trust_level, saved.name) == ("blocked", "Laptop")
        assert saved.last_address == "10.0.0.9:5364"
        assert saved.last_seen >= device.last_seen
        assert not storage.record_device_seen("somebody")
        assert len(storage.get_all_devices(include_blocked=True)) == 1

    @pytest.mark.parametrize(
        ("level", "then"), [("normal", "normal"), ("trusted", "normal"), ("blocked", "blocked")]
    )
    def test_another_key_is_not_approved(self, storage, level, then):
        device = known(storage, level, approved=True)
        assert storage.update_device_fingerprint(device.id, "new-key")
        saved = storage.get_device(device.id)
        assert (saved.fingerprint, saved.trust_level, saved.may_sync) == ("new-key", then, False)

    def test_a_dictionary_keeps_it(self):
        device = create_device(THEIRS, "Laptop")
        device.approved = True
        assert Device.from_dict(device.to_dict()) == device


class TestNames:
    @pytest.mark.parametrize(
        ("name", "shown"),
        [
            ("Anna's laptop", "Anna's laptop"),
            ("<b>Bank</b> & Co", "bBank/b & Co"),
            ("one\ntwo\t three\x00", "onetwo three"),
            ("\u202egnp.exe", "gnp.exe"),
            ("Łódź 電脑", "Łódź 電脑"),
            ("", ""),
            ("x" * 41, "x" * 39 + "…"),
            ("x" * 40, "x" * 40),
        ],
    )
    def test_a_name_another_device_gave_itself(self, name, shown):
        assert plain_name(name) == shown


class TestDevicesThatAsk:
    def test_the_person_is_told_once(self, approvals, storage, announce):
        announce("Laptop", "10.0.0.2", 5364)
        changes = []
        approvals.changed.connect(lambda: changes.append(len(approvals.waiting())))
        request = approvals.request(THEIRS, "10.0.0.2")
        assert (request.name, request.address) == ("Laptop", "10.0.0.2:5364")
        assert approvals.request(THEIRS, "10.0.0.2") is None
        assert approvals.waiting() == [request]
        assert changes == [1]
        assert storage.get_all_devices(include_blocked=True) == []

    def test_the_address_is_where_it_asked_from(self, approvals, announce):
        """Anyone can announce the fingerprint of another."""
        announce("Laptop", "10.0.0.2", 5364)
        assert approvals.request(THEIRS, "10.0.0.66").address == "10.0.0.66"

    def test_nothing_is_announced(self, approvals, announce):
        request = approvals.request(THEIRS, "10.0.0.2")
        assert (request.name, request.address) == ("", "10.0.0.2")
        assert "(none given)" in approvals.describe(THEIRS, request.name, request.address)

    def test_the_name_given_here_counts(self, approvals, storage, announce):
        announce("Somebody", "10.0.0.2")
        known(storage, "normal", name="Laptop")
        assert approvals.request(THEIRS, "10.0.0.2").name == "Laptop"

    def test_a_blocked_one_is_not_heard_of_again(self, approvals, storage, announce):
        known(storage, "blocked")
        assert approvals.request(THEIRS, "10.0.0.2") is None
        assert approvals.waiting() == []

    def test_not_more_than_a_few(self, approvals, announce):
        told = [approvals.request(f"key-{n}", "10.0.0.2") for n in range(20)]
        assert sum(r is not None for r in told) == DeviceApprovals.MOST_WAITING
        approvals.block("key-0")
        assert approvals.request("key-9", "10.0.0.2") is not None

    @pytest.mark.parametrize("answer", ["approve", "block"])
    @pytest.mark.parametrize("was_known", [False, True])
    def test_an_answer(self, approvals, storage, announce, answer, was_known):
        if was_known:
            group = create_sync_group("Work")
            device = known(storage, "normal", name="My laptop")
            storage.save_sync_group(group)
            storage.add_device_to_group(device.id, group.id)
        answered = []
        approvals.answered.connect(answered.append)
        approvals.request(THEIRS, "10.0.0.2")
        getattr(approvals, answer)(THEIRS, "Laptop", "10.0.0.2:5364")
        assert approvals.waiting() == []
        assert answered == [THEIRS]
        (saved,) = storage.get_all_devices(include_blocked=True)
        assert saved.name == ("My laptop" if was_known else "Laptop")
        assert approvals.may_sync(THEIRS) is (answer == "approve")
        assert saved.trust_level == ("normal" if answer == "approve" else "blocked")
        if was_known:
            assert [g.name for g in storage.get_groups_for_device(saved.id)] == ["Work"]
        else:
            assert saved.last_address == "10.0.0.2:5364"

    def test_seen(self, approvals, storage, announce):
        announce("Laptop", "10.0.0.2")
        approvals.seen(THEIRS, "10.0.0.2:5364")
        assert storage.get_all_devices(include_blocked=True) == []
        known(storage, "blocked", name="")
        approvals.seen(THEIRS, "10.0.0.2:5364")
        (saved,) = storage.get_all_devices(include_blocked=True)
        assert (saved.name, saved.trust_level) == ("Laptop", "blocked")
        assert saved.last_address == "10.0.0.2:5364"

    def test_whoever_shows_them_is_told_of_each_once(self, approvals, announce):
        requests = []
        approvals.requested.connect(requests.append)
        first = approvals.request(THEIRS, "10.0.0.2")
        approvals.request(THEIRS, "10.0.0.2")
        assert requests == [first]

    @pytest.mark.parametrize(
        ("asked", "decide", "wanted"),
        [
            (True, lambda a, _d: a.approve(THEIRS, "Laptop"), True),
            (True, lambda a, _d: a.block(THEIRS, "Laptop"), False),
            # The one who approves is about to sync with it.
            (True, lambda a, _d: a.approve(THEIRS, "Laptop", sync_follows=True), False),
            # It did not ask: nothing waits for its lists.
            (False, lambda a, _d: a.approve(THEIRS, "Laptop"), False),
            (True, lambda a, d: a.set_trust(d, "trusted"), True),
            (True, lambda a, d: a.set_trust(d, "blocked"), False),
        ],
    )
    def test_one_that_is_approved_is_to_be_synced_with(
        self, approvals, storage, announce, asked, decide, wanted
    ):
        device = known(storage, "normal")
        syncs = []
        approvals.sync_wanted.connect(syncs.append)
        if asked:
            approvals.request(THEIRS, "10.0.0.2")
        decide(approvals, device)
        assert syncs == ([THEIRS] if wanted else [])


@pytest.fixture
def answer(monkeypatch):
    """Answer each question with a button, and keep what was asked and told."""
    asked = []
    choices: list[str] = []

    async def chosen(box):
        asked.append(
            SimpleNamespace(
                text=box.text() + "\n" + box.informativeText(),
                format=box.textFormat(),
                default=box.defaultButton().text() if box.defaultButton() else "",
                escape=box.escapeButton().text() if box.escapeButton() else "",
                buttons=[button.text() for button in box.buttons()],
            )
        )
        wanted = choices.pop(0) if choices else "OK"
        return next((b for b in box.buttons() if b.text().replace("&", "") == wanted), None)

    async def yes(*_args):
        return True

    # A question is answered at once. That one is awaited with the
    # application going on is tested with a real one, below and in
    # test_messages.py.
    monkeypatch.setattr(messages, "chosen", chosen)
    monkeypatch.setattr(messages, "question", yes)
    for name in ("information", "warning", "critical"):
        monkeypatch.setattr(
            messages,
            name,
            lambda *args, severity=name: asked.append(
                SimpleNamespace(text=args[2], buttons=[], severity=severity)
            ),
        )
    return SimpleNamespace(asked=asked, choose=lambda *names: choices.extend(names))


class TestTheQuestion:
    @pytest.mark.asyncio
    async def test_what_it_shows(self, approvals, answer, monkeypatch):
        own = "own:own:own"
        monkeypatch.setattr(
            device_approvals, "get_or_create_identity", lambda: SimpleNamespace(fingerprint=own)
        )
        answer.choose("Not Now")
        assert not await approvals.ask(None, THEIRS, "<i>Laptop</i>", "10.0.0.2:5364")
        (box,) = answer.asked
        for part in (THEIRS, own, "10.0.0.2:5364", "iLaptop/i"):
            assert part in box.text
        assert box.format == Qt.TextFormat.PlainText
        assert sorted(box.buttons) == ["Approve", "Block", "Not Now"]
        assert (box.default, box.escape) == ("Not Now", "Not Now")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("choice", "level"), [("Approve", "normal"), ("Block", "blocked"), ("Not Now", None)]
    )
    async def test_each_answer(self, approvals, storage, answer, choice, level):
        answer.choose(choice)
        approved = await approvals.confirm(None, THEIRS, "Laptop", "10.0.0.2:5364")
        assert approved is (choice == "Approve")
        saved = storage.get_device_by_fingerprint(THEIRS)
        assert (saved.trust_level if saved else None) == level
        assert approvals.may_sync(THEIRS) is (choice == "Approve")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("level", "approved"), [("normal", True), ("trusted", False)])
    async def test_it_is_asked_once(self, approvals, storage, answer, level, approved):
        known(storage, level, approved)
        assert await approvals.confirm(None, THEIRS)
        assert answer.asked == []

    @pytest.mark.asyncio
    async def test_a_blocked_device_is_not_offered(self, approvals, storage, answer):
        known(storage, "blocked")
        assert not await approvals.confirm(None, THEIRS)
        assert "“Laptop” is blocked" in answer.asked[0].text
        assert "Approve" not in answer.asked[0].buttons
        assert not approvals.may_sync(THEIRS)

    def test_a_blocked_device_is_said_in_a_warning_that_is_not_waited_for(
        self, qtbot, run, approvals, storage
    ):
        known(storage, "blocked", name="<b>Laptop</b>")
        parent = QWidget()
        qtbot.addWidget(parent)
        assert not run(approvals.confirm(parent, THEIRS))
        ((severity, title, text, _times),) = Reports.of(parent).reports()
        assert (severity, title) == (Severity.WARNING, "Device Is Blocked")
        assert text.startswith("“bLaptop/b” is blocked.")
        assert Reports.of(parent).textFormat() == Qt.TextFormat.PlainText

    @pytest.mark.parametrize(
        ("choice", "level"), [("Approve", "normal"), ("Block", "blocked"), ("Not Now", None)]
    )
    def test_it_is_awaited_and_the_application_goes_on(
        self, qtbot, run, approvals, storage, choice, level
    ):
        parent = QWidget()
        qtbot.addWidget(parent)
        # The questions that were open at each turn of the other task.
        turns = []

        async def answer():
            """The other task. It answers once it has gone on for a while
            with the question open, however long that took to come up."""
            await until(lambda: questions(parent))
            for _ in range(5):
                await asyncio.sleep(0.01)
                turns.append(len(questions(parent)))
            (box,) = questions(parent)
            next(b for b in box.buttons() if b.text().replace("&", "") == choice).click()

        async def asked():
            answering = asyncio.ensure_future(answer())
            try:
                return await approvals.ask(parent, THEIRS, "Laptop", "10.0.0.2:5364")
            finally:
                answering.cancel()

        # A question that stops the other tasks is never answered. It is
        # closed, so that it ends the test and not the run.
        closing = QTimer(parent)
        closing.setSingleShot(True)
        closing.timeout.connect(lambda: [box.reject() for box in questions(parent)])
        closing.start(10_000)
        approved = run(asked())
        closing.stop()

        assert turns == [1] * 5, "no other task went on while the question was open"
        assert approved is (choice == "Approve")
        saved = storage.get_device_by_fingerprint(THEIRS)
        assert (saved.trust_level if saved else None) == level

    def test_a_device_is_asked_about_once_at_a_time(self, qtbot, run, approvals, storage):
        """A second question about it gives the answer of the open one."""
        first, second = QWidget(), QWidget()
        qtbot.addWidget(first)
        qtbot.addWidget(second)

        async def asked():
            def answer():
                assert len(questions(first)) == 1
                assert questions(second) == []
                next(b for b in questions(first)[0].buttons() if b.text() == "Approve").click()

            QTimer.singleShot(150, answer)
            return await asyncio.gather(
                approvals.ask(first, THEIRS, "Laptop", "10.0.0.2:5364"),
                approvals.ask(second, THEIRS, "Laptop", "10.0.0.2:5364"),
            )

        assert run(asked()) == [True, True]
        # Answered, it can be asked about again.
        assert approvals._open == {}

    def test_closed_with_its_window_it_approves_nothing(self, qtbot, run, approvals, storage):
        parent = QWidget()

        async def asked():
            QTimer.singleShot(150, lambda: sip.delete(parent))
            return await approvals.ask(parent, THEIRS, "Laptop", "10.0.0.2:5364")

        assert run(asked()) is False
        assert storage.get_device_by_fingerprint(THEIRS) is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("ask", "choice", "wanted"),
        [("ask", "Approve", True), ("ask", "Not Now", False), ("confirm", "Approve", False)],
    )
    async def test_a_device_that_asked_is_synced_with_unless_a_sync_follows(
        self, approvals, answer, ask, choice, wanted
    ):
        syncs = []
        approvals.sync_wanted.connect(syncs.append)
        approvals.request(THEIRS, "10.0.0.2")
        answer.choose(choice)
        await getattr(approvals, ask)(None, THEIRS, "Laptop", "10.0.0.2:5364")
        assert syncs == ([THEIRS] if wanted else [])


def questions(parent) -> list[QMessageBox]:
    """The questions that are open in a window."""
    return [
        child
        for child in parent.children()
        if isinstance(child, QMessageBox) and not isinstance(child, Reports)
    ]


class TestTheOtherSideRefused:
    """The message is one of the reports of its window (gui/messages.py)."""

    APPROVED = (
        Severity.INFORMATION,
        "Approved",
        "“Laptop” has approved this computer, and the two have synced.",
        1,
    )

    @pytest.fixture
    def parent(self, qtbot):
        parent = QWidget()
        qtbot.addWidget(parent)
        return parent

    def test_the_message_is_not_waited_for(self, approvals, parent):
        """While one is waited for inside a sync, no other device is answered."""
        approvals.show_refused(parent, "<b>Laptop</b>", THEIRS)
        ((severity, title, text, _times),) = Reports.of(parent).reports()
        assert (severity, title) == (Severity.WARNING, "Not Approved Yet")
        assert "“bLaptop/b” has not approved this computer yet" in text
        assert Reports.of(parent).isVisible()
        assert Reports.of(parent).textFormat() == Qt.TextFormat.PlainText
        assert Reports.of(parent).windowModality() == Qt.WindowModality.NonModal

    def test_it_says_so_once_that_device_syncs(self, approvals, parent):
        approvals.show_refused(parent, "Laptop", THEIRS)
        approvals.synced_from("another-key")
        ((severity, title, _text, _times),) = Reports.of(parent).reports()
        assert (severity, title) == (Severity.WARNING, "Not Approved Yet")
        approvals.synced_from(THEIRS)
        assert Reports.of(parent).reports() == [self.APPROVED]
        assert Reports.of(parent).text() == self.APPROVED[2]
        assert Reports.of(parent).icon() == QMessageBox.Icon.Information

    def test_said_twice_it_is_one_message_and_that_one_changes(self, approvals, parent):
        for _ in range(2):
            approvals.show_refused(parent, "Laptop", THEIRS)
        assert [times for *_report, times in Reports.of(parent).reports()] == [2]
        approvals.synced_from(THEIRS)
        assert Reports.of(parent).reports() == [self.APPROVED]

    def test_the_other_reports_of_the_window_stay(self, approvals, parent):
        messages.critical(parent, "Sync Error", "Sync failed: no route")
        approvals.show_refused(parent, "Desktop", "another-key")
        approvals.show_refused(parent, "Laptop", THEIRS)
        approvals.synced_from(THEIRS)
        error, desktop, laptop = Reports.of(parent).reports()
        assert error == (Severity.ERROR, "Sync Error", "Sync failed: no route", 1)
        assert (desktop[0], "“Desktop” has not approved" in desktop[2]) == (Severity.WARNING, True)
        assert laptop == self.APPROVED

    def test_it_stays_while_another_device_of_that_name_has_not_approved(self, approvals, parent):
        approvals.show_refused(parent, "Laptop", THEIRS)
        approvals.show_refused(parent, "Laptop", "another-key")
        approvals.synced_from(THEIRS)
        ((severity, title, _text, _times),) = Reports.of(parent).reports()
        assert (severity, title) == (Severity.WARNING, "Not Approved Yet")
        approvals.synced_from("another-key")
        assert Reports.of(parent).reports() == [self.APPROVED]

    def test_one_of_that_name_in_another_window_does_not_keep_it(self, qtbot, approvals, parent):
        other = QWidget()
        qtbot.addWidget(other)
        approvals.show_refused(parent, "Laptop", THEIRS)
        approvals.show_refused(other, "Laptop", "another-key")
        approvals.synced_from(THEIRS)
        assert Reports.of(parent).reports() == [self.APPROVED]
        ((severity, title, _text, _times),) = Reports.of(other).reports()
        assert (severity, title) == (Severity.WARNING, "Not Approved Yet")

    def test_a_closed_message_is_left_alone(self, approvals, parent):
        approvals.show_refused(parent, "Laptop", THEIRS)
        Reports.of(parent).done(0)
        approvals.synced_from(THEIRS)
        assert Reports.of(parent).reports() == []
        assert not Reports.of(parent).isVisible()

    def test_it_changes_once(self, approvals, parent):
        approvals.show_refused(parent, "Laptop", THEIRS)
        approvals.synced_from(THEIRS)
        Reports.of(parent).done(0)
        approvals.synced_from(THEIRS)
        assert Reports.of(parent).reports() == []

    def test_a_window_that_is_gone_is_left_alone(self, approvals):
        parent = QWidget()
        approvals.show_refused(parent, "Laptop", THEIRS)
        sip.delete(parent)
        approvals.synced_from(THEIRS)

    def test_without_a_window_it_changes_too(self, approvals):
        approvals.show_refused(None, "Laptop", THEIRS)
        try:
            approvals.synced_from(THEIRS)
            assert self.APPROVED in Reports.of(None).reports()
        finally:
            Reports.of(None).done(0)


def window_with(approvals, storage=None, **more) -> SimpleNamespace:
    """A stand-in for the window as far as syncing and notices go."""
    window = SimpleNamespace(
        _approvals=approvals,
        _storage=storage,
        _notifier=None,
        _notification_manager=MagicMock(),
        _actionable=[],
        _requests_shown=set(),
        _showing_request=False,
        _bulk_sync_in_flight=False,
        _device_manager=None,
        _ACTIONABLE_KEPT=MainWindow._ACTIONABLE_KEPT,
        _OS_BUTTONS=MainWindow._OS_BUTTONS,
        _shutting_down=False,
        _push_if_due=MagicMock(),
        _settle_reminders=MagicMock(return_value=False),
        status_bar_widget=MagicMock(),
        tr=lambda text: text,
        isMinimized=lambda: False,
        show=MagicMock(),
        raise_=MagicMock(),
        activateWindow=MagicMock(),
        **more,
    )
    for name in (
        "_show_actionable",
        "_reminder_tags",
        "_notify_actionable",
        "_notify_sync_request",
        "_on_sync_request_action",
        "_after_sync_request_notice",
        "_group_devices_online",
        "_on_sync_refused",
        "_on_device_answered",
        "_on_device_manager",
        "_on_sync_wanted",
        "_sync_after_approval",
        "_withdraw_actionable",
        "_forget_actionable",
    ):
        setattr(window, name, getattr(MainWindow, name).__get__(window))
    approvals.answered.connect(lambda fingerprint: window._on_device_answered(fingerprint))
    return window


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


class TestTheNotice:
    def shown(self, window):
        return [call.kwargs["tag"] for call in window._notification_manager.show.call_args_list]

    @pytest.mark.asyncio
    async def test_it_names_the_device_and_has_two_buttons(self, approvals, announce):
        announce("Laptop", "10.0.0.2", 5364)
        window = window_with(approvals)
        for _ in range(3):
            window._on_sync_refused("10.0.0.2", THEIRS)
            await settle()
        window._notification_manager.show.assert_called_once()
        (_title, body), options = window._notification_manager.show.call_args
        for part in ("Laptop", "10.0.0.2:5364", THEIRS):
            assert part in body
        assert [action for action, _label in options["actions"]] == ["approve", "block"]
        assert options["timeout_ms"] == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("action", "level"), [("approve", "normal"), ("block", "blocked")])
    async def test_its_buttons(self, approvals, storage, announce, action, level):
        window = window_with(approvals)
        window._on_sync_refused("10.0.0.2", THEIRS)
        await settle()
        window._notification_manager.show.call_args.kwargs["on_action"](action)
        await settle()
        assert storage.get_device_by_fingerprint(THEIRS).trust_level == level
        assert approvals.may_sync(THEIRS) is (action == "approve")
        assert window._actionable == []

    @pytest.mark.asyncio
    async def test_closed_it_waits_in_the_device_manager(self, approvals, announce):
        window = window_with(approvals)
        window._on_sync_refused("10.0.0.2", THEIRS)
        await settle()
        window._notification_manager.show.call_args.kwargs["on_close"]()
        window._on_sync_refused("10.0.0.2", THEIRS)
        await settle()
        assert len(approvals.waiting()) == 1
        assert len(self.shown(window)) == 1
        assert not approvals.may_sync(THEIRS)

    @pytest.mark.asyncio
    async def test_a_click_on_its_text_asks(self, approvals, announce, answer):
        window = window_with(approvals)
        window._on_sync_refused("10.0.0.2", THEIRS)
        await settle()
        answer.choose("Approve")
        with patch.object(
            approvals, "ask", lambda _w, *what: DeviceApprovals.ask(approvals, None, *what)
        ):
            window._notification_manager.show.call_args.kwargs["on_click"]()
            await settle()
        window.show.assert_called_once()
        assert approvals.may_sync(THEIRS)

    @pytest.mark.asyncio
    async def test_one_at_a_time(self, approvals, announce):
        window = window_with(approvals)
        for n in range(3):
            window._on_sync_refused("10.0.0.2", f"key-{n}")
        await settle()
        assert self.shown(window) == ["sync-request:key-0"]
        window._notification_manager.show.call_args.kwargs["on_close"]()
        await settle()
        assert self.shown(window)[1:] == ["sync-request:key-1"]
        # Answered elsewhere: its notice goes, and the next one comes.
        approvals.block("key-1")
        await settle()
        window._notification_manager.dismiss_tagged.assert_called_once_with("sync-request:key-1")
        assert self.shown(window)[2:] == ["sync-request:key-2"]

    @pytest.mark.asyncio
    async def test_one_at_a_time_on_linux_and_windows_too(self, approvals, announce, monkeypatch):
        """There a notice takes a moment to show, and others can ask in it."""
        monkeypatch.setattr(
            "pytodo_qt.gui.main_window._prefer_os_notification", lambda **_kwargs: True
        )
        sent = []

        async def send(**options):
            await asyncio.sleep(0)
            sent.append(options)
            return f"id-{len(sent)}"

        window = window_with(approvals)
        window._notifier = SimpleNamespace(send=send, clear=AsyncMock())
        for n in range(3):
            window._on_sync_refused("10.0.0.2", f"key-{n}")
        await settle()
        assert ["key-0" in options["message"] for options in sent] == [True]
        assert [button.title for button in sent[0]["buttons"]] == ["Approve", "Block"]
        approvals.block("key-0")
        await settle()
        window._notifier.clear.assert_awaited_once_with("id-1")
        assert len(sent) == 2

    @pytest.mark.asyncio
    async def test_it_takes_no_reminder_away(self, approvals, announce):
        window = window_with(approvals)
        window._actionable = [(f"task-{n}", None) for n in range(window._ACTIONABLE_KEPT)]
        window._on_sync_refused("10.0.0.2", THEIRS)
        await settle()
        assert window._reminder_tags() == ["task-0", "task-1", "task-2"]
        assert len(window._actionable) == 4

    @pytest.mark.asyncio
    async def test_a_late_button_undoes_nothing(self, approvals, storage, announce):
        window = window_with(approvals)
        window._on_sync_refused("10.0.0.2", THEIRS)
        await settle()
        press = window._notification_manager.show.call_args.kwargs["on_action"]
        approvals.block(THEIRS)
        press("approve")
        await settle()
        assert not approvals.may_sync(THEIRS)

    @pytest.mark.asyncio
    async def test_none_while_the_device_manager_is_open(self, approvals, announce):
        """A notice of this application cannot be clicked under a dialog."""
        window = window_with(approvals)
        window._device_manager = object()
        window._on_sync_refused("10.0.0.2", THEIRS)
        await settle()
        assert self.shown(window) == []
        assert len(approvals.waiting()) == 1
        # Put off in the dialog, it waits there.
        window._device_manager = None
        await window._notify_sync_request()
        assert self.shown(window) == []

    @pytest.mark.asyncio
    async def test_the_next_one_waits_until_the_device_manager_is_closed(self, approvals, announce):
        window = window_with(approvals)
        for n in range(2):
            window._on_sync_refused("10.0.0.2", f"key-{n}")
        await settle()
        window._device_manager = object()
        approvals.block("key-0")
        await settle()
        assert self.shown(window) == ["sync-request:key-0"]
        window._device_manager = None
        await window._notify_sync_request()
        assert self.shown(window)[1:] == ["sync-request:key-1"]

    @pytest.mark.asyncio
    async def test_opening_the_device_manager_takes_it_away(self, approvals, announce):
        window = window_with(approvals, _database=None, _on_device_sync_received=None)
        for n in range(2):
            window._on_sync_refused("10.0.0.2", f"key-{n}")
        await settle()
        assert self.shown(window) == ["sync-request:key-0"]
        dialog = MagicMock()
        inside = []

        def stay_open():
            inside.append(window._device_manager)
            window._on_sync_refused("10.0.0.2", "key-2")

        dialog.exec.side_effect = stay_open
        with patch("pytodo_qt.gui.main_window.DeviceManagerDialog", return_value=dialog):
            window._on_device_manager()
        await settle()
        assert inside == [dialog]
        assert window._device_manager is None
        window._notification_manager.dismiss_tagged.assert_called_once_with("sync-request:key-0")
        # The one that came before the dialog and had no notice yet gets
        # it now. The others were shown: in a notice, or in the dialog.
        assert self.shown(window)[1:] == ["sync-request:key-1"]
        assert len(approvals.waiting()) == 3


class TestTheMainWindow:
    @pytest.mark.parametrize("sync", ["_do_sync_pull", "_do_sync_push"])
    @pytest.mark.parametrize("level", [None, "normal", "blocked"])
    @pytest.mark.asyncio
    async def test_a_menu_sync_asks_first(self, approvals, storage, announce, answer, sync, level):
        announce("Laptop", "10.0.0.2")
        if level:
            known(storage, level)
        answer.choose("Not Now")
        queue = SimpleNamespace(execute=AsyncMock())
        window = window_with(approvals, storage, _sync_queue=queue, _database=Database())
        with patch.object(approvals, "confirm", self.without_parent(approvals)):
            getattr(MainWindow, sync)(window, "10.0.0.2", 5364, THEIRS)
            await settle()
        queue.execute.assert_not_awaited()
        assert len(answer.asked) == 1

    def without_parent(self, approvals):
        """The stand-in for the window is no parent for a dialog."""
        return lambda _parent, *what: DeviceApprovals.confirm(approvals, None, *what)

    @pytest.mark.parametrize("sync", ["_do_sync_pull", "_do_sync_push"])
    @pytest.mark.asyncio
    async def test_a_refusal_says_what_to_do(self, approvals, storage, announce, answer, sync):
        announce("Laptop", "10.0.0.2")
        known(storage, "trusted")
        refused = SyncResult(success=False, status=SyncStatus.REFUSED)
        window = window_with(
            approvals,
            storage,
            _sync_queue=SimpleNamespace(execute=AsyncMock(return_value=refused)),
            _database=Database(),
        )
        with patch.object(
            approvals,
            "show_refused",
            lambda _w, *what: DeviceApprovals.show_refused(approvals, None, *what),
        ):
            getattr(MainWindow, sync)(window, "10.0.0.2", 5364, THEIRS)
            await settle()
        (box,) = answer.asked
        assert "“Laptop” has not approved this computer yet" in box.text

    @pytest.mark.asyncio
    async def test_a_group_leaves_out_the_blocked_and_asks_about_the_rest(
        self, approvals, storage, announce, answer
    ):
        group = create_sync_group("Work")
        storage.save_sync_group(group)
        for name, level, approved in (
            ("Trusted", "trusted", False),
            ("Approved", "normal", True),
            ("Old", "normal", False),
            ("Stranger", "normal", False),
            ("Blocked", "blocked", False),
        ):
            announce(name, "10.0.0.2", fingerprint=f"{name}-key")
            device = known(storage, level, approved, name, f"{name}-key")
            storage.add_device_to_group(device.id, group.id)
        answer.choose("Approve", "Not Now")
        synced = AsyncMock()
        window = window_with(approvals, storage, _do_bulk_sync=synced)
        with patch.object(approvals, "confirm", self.without_parent(approvals)):
            await MainWindow._async_sync_group(window, group.id)
        assert [d.name for d in synced.await_args.args[0]] == ["Trusted", "Approved", "Old"]
        assert len(answer.asked) == 2

    def test_a_device_that_comes_online_gets_its_waiting_sync_only_if_approved(
        self, approvals, storage, announce, monkeypatch
    ):
        scheduled = []
        monkeypatch.setattr(
            "pytodo_qt.gui.main_window.asyncio.run_coroutine_threadsafe",
            lambda coroutine, _loop: scheduled.append(coroutine),
        )
        peer = announce("Laptop")
        device = known(storage, "normal")
        window = window_with(
            approvals,
            storage,
            _offline_queue=SimpleNamespace(get_pending_for_device=lambda _id: ["a sync"]),
            _process_pending_syncs=lambda *_args: "pending",
            _event_loop=None,
        )
        for level, count in (("normal", 1), ("blocked", 1), ("trusted", 2)):
            storage.set_device_trust(device.id, level)
            MainWindow._on_peer_discovered(window, peer)
            assert len(scheduled) == count
        storage.connection.execute("UPDATE devices SET trust_level = 'normal', approved = 0")
        MainWindow._on_peer_discovered(window, peer)
        assert len(scheduled) == 2

    @pytest.mark.asyncio
    async def test_the_server_is_started_with_the_rule(self, approvals):
        server = SimpleNamespace(start=AsyncMock())
        window = window_with(
            approvals,
            _server=server,
            _get_sync_data=None,
            _on_sync_received=None,
            _on_client_connected=None,
            _on_client_disconnected=None,
        )
        await MainWindow._async_start_server(window)
        options = server.start.await_args.kwargs
        assert options["may_sync"] == approvals.may_sync
        assert options["on_sync_refused"] == window._on_sync_refused

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("found", "went", "said"),
        [
            (True, True, "Device approved and synced"),
            (True, False, "Device approved. Sync again on either device."),
            # Nothing says at which port it listens.
            (False, True, "Device approved. Sync again on either device."),
        ],
    )
    async def test_an_approved_device_is_synced_with_at_once(
        self, approvals, storage, announce, found, went, said
    ):
        peer = announce("Laptop", "10.0.0.2") if found else None
        sync = AsyncMock(return_value=went)
        window = window_with(approvals, storage, _auto_sync_with_device=sync)
        approvals.sync_wanted.connect(lambda fingerprint: window._on_sync_wanted(fingerprint))
        window._on_sync_refused("10.0.0.2", THEIRS)
        await settle()
        window._notification_manager.show.call_args.kwargs["on_action"]("approve")
        await settle()
        if found:
            device, where = sync.await_args.args
            assert (device.fingerprint, where) == (THEIRS, peer)
        else:
            sync.assert_not_awaited()
        assert [call.args[0] for call in window.status_bar_widget.show_message.call_args_list] == [
            "Device approved",
            said,
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("approved_there", [True, False])
    async def test_a_sync_nobody_asked_for_says_whether_it_went_through(
        self, approvals, storage, announce, approved_there
    ):
        device = known(storage, "trusted")
        queue = SyncQueue(client_with(yes))
        window = window_with(
            approvals,
            storage,
            _sync_queue=queue,
            _database=Database(),
            _auto_syncing_devices=set(),
            _unseen_changes=set(),
            _save_database=MagicMock(),
            _refresh_ui=MagicMock(),
            _move_repeating_on=MagicMock(),
        )
        for name in ("_take_from_device", "_merge_sync_data_internal", "_record_unseen_changes"):
            setattr(window, name, getattr(MainWindow, name).__get__(window))
        await queue.start()
        async with serving(lambda _fingerprint: approved_there) as there:
            peer = announce("Laptop", port=there.port)
            with patch("pytodo_qt.gui.main_window.asyncio.sleep", AsyncMock()):
                went = await MainWindow._auto_sync_with_device(window, device, peer)
        await queue.stop()
        assert went is approved_there
        assert len(there.received) == (1 if approved_there else 0)

    @pytest.mark.asyncio
    async def test_a_sync_that_only_pulled_did_not_go_through(self, approvals, storage, announce):
        device = known(storage, "trusted")
        results = [
            SyncResult(success=True, data=b'{"lists": {}}'),
            SyncResult(success=False, status=SyncStatus.FAILED),
        ]
        window = window_with(
            approvals,
            storage,
            _sync_queue=SimpleNamespace(execute=AsyncMock(side_effect=results)),
            _database=Database(),
            _auto_syncing_devices=set(),
            _unseen_changes=set(),
        )
        for name in ("_take_from_device", "_merge_sync_data_internal", "_record_unseen_changes"):
            setattr(window, name, getattr(MainWindow, name).__get__(window))
        with patch("pytodo_qt.gui.main_window.asyncio.sleep", AsyncMock()):
            went = await MainWindow._auto_sync_with_device(window, device, announce("Laptop"))
        assert went is False

    @pytest.mark.asyncio
    async def test_the_device_that_was_refused_is_told_by_the_sync_that_follows(
        self, qtbot, approvals, storage, announce, tmp_path
    ):
        """Both devices: this one approves, the other one waits."""
        ours = HERE.fingerprint()
        theirs = DatabaseStorage(tmp_path / "theirs.db")
        theirs.open()
        waiting = DeviceApprovals(theirs)
        their_window = QWidget()
        qtbot.addWidget(their_window)
        waiting.show_refused(their_window, "Desktop", ours)
        queue = SyncQueue(client_with(approvals.may_sync))
        window = window_with(
            approvals,
            storage,
            _sync_queue=queue,
            _database=Database(),
            _auto_syncing_devices=set(),
            _unseen_changes=set(),
            _save_database=MagicMock(),
            _refresh_ui=MagicMock(),
            _move_repeating_on=MagicMock(),
        )
        for name in (
            "_auto_sync_with_device",
            "_take_from_device",
            "_merge_sync_data_internal",
            "_record_unseen_changes",
        ):
            setattr(window, name, getattr(MainWindow, name).__get__(window))
        approvals.sync_wanted.connect(lambda fingerprint: window._on_sync_wanted(fingerprint))
        await queue.start()
        server = AsyncServer(host="127.0.0.1", port=0)
        with patch.object(
            server_module, "get_or_create_identity", return_value=SimpleNamespace(keypair=THERE)
        ):
            await server.start(
                get_sync_data=lambda _fingerprint: b'{"lists": {}}',
                on_sync_received=lambda _data, fingerprint: waiting.synced_from(fingerprint),
                may_sync=lambda fingerprint: fingerprint == ours,
            )
        assert server._server is not None
        announce("Laptop", port=server._server.sockets[0].getsockname()[1])
        pause = asyncio.sleep
        try:
            with patch("pytodo_qt.gui.main_window.asyncio.sleep", lambda _delay: pause(0)):
                window._on_sync_refused("127.0.0.1", THEIRS)
                await settle()
                window._notification_manager.show.call_args.kwargs["on_action"]("approve")
                for _ in range(500):
                    if window.status_bar_widget.show_message.call_count == 2:
                        break
                    await pause(0.01)
        finally:
            await server.stop()
            await queue.stop()
            theirs.close()
        assert window.status_bar_widget.show_message.call_args.args == (
            "Device approved and synced",
        )
        assert (
            Reports.of(their_window).text()
            == "“Desktop” has approved this computer, and the two have synced."
        )

    def test_a_sync_that_comes_in_puts_the_message_right(self, qtbot, approvals, storage):
        known(storage, "trusted")
        window = window_with(
            approvals,
            storage,
            _take_from_device=lambda *_what: MergeCounts(0, 0, 0, frozenset()),
            _sync_queue=MagicMock(),
        )
        parent = QWidget()
        qtbot.addWidget(parent)
        approvals.show_refused(parent, "Laptop", THEIRS)
        MainWindow._on_sync_received(window, b"{}", THEIRS)
        assert "has approved this computer" in Reports.of(parent).text()


@pytest.fixture
def database():
    database = Database()
    plans = create_todo_list("Plans")
    plans.add_item(create_todo_item("Budget"))
    database.add_list(plans)
    return database


async def finished(slot):
    """Run a coroutine slot to its end: called by itself, it only starts."""
    await slot.__wrapped__(slot.__self__)


async def until(condition):
    """Let the other tasks run until something has come about."""
    for _ in range(300):
        await asyncio.sleep(0.01)
        if condition():
            return
    raise AssertionError("it did not come about")


class TestAnAddressThatIsTypedIn:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("operation", ["pull", "push"])
    @pytest.mark.parametrize("choice", ["Approve", "Not Now", "Block"])
    async def test_it_asks_who_is_there_first(
        self, qtbot, approvals, storage, database, announce, answer, operation, choice
    ):
        dialog = SyncDialog(None, operation, database, approvals, storage)
        qtbot.addWidget(dialog)
        answer.choose(choice)
        async with serving(yes) as there:
            dialog.host_edit.setText("127.0.0.1")
            dialog.port_spin.setValue(there.port)
            await finished(dialog._on_sync)
        assert THEIRS in answer.asked[0].text
        synced = there.asked + len(there.received)
        assert synced == (1 if choice == "Approve" else 0)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("operation", ["pull", "push"])
    async def test_the_other_side_has_not_approved(
        self, qtbot, approvals, storage, database, announce, answer, operation
    ):
        known(storage, "normal", approved=True)
        dialog = SyncDialog(None, operation, database, approvals, storage)
        qtbot.addWidget(dialog)
        async with serving(lambda _fingerprint: False) as there:
            dialog.host_edit.setText("127.0.0.1")
            dialog.port_spin.setValue(there.port)
            await finished(dialog._on_sync)
        (box,) = answer.asked
        assert "has not approved this computer yet" in box.text
        assert len(there.refused) == 1

    @pytest.mark.asyncio
    async def test_nobody_is_there(self, qtbot, approvals, database, answer):
        dialog = SyncDialog(None, "pull", database, approvals)
        qtbot.addWidget(dialog)
        async with serving(yes) as there:
            port = there.port
        dialog.host_edit.setText("127.0.0.1")
        dialog.port_spin.setValue(port)
        await finished(dialog._on_sync)
        (box,) = answer.asked
        assert "Could not connect" in box.text


class TestThePeerManager:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("choice", ["Approve", "Not Now"])
    async def test_it_asks_first(
        self, qtbot, approvals, storage, database, announce, answer, choice
    ):
        async with serving(yes) as there:
            announce("Laptop", port=there.port)
            dialog = PeerManagerDialog(None, database, storage, approvals)
            qtbot.addWidget(dialog)
            dialog.peer_table.selectRow(0)
            answer.choose(choice)
            await finished(dialog._on_sync)
        done = choice == "Approve"
        assert (there.asked, len(there.received)) == ((1, 1) if done else (0, 0))
        assert (storage.get_device_by_fingerprint(THEIRS) is not None) is done

    @pytest.mark.asyncio
    async def test_after_a_refusal_it_sends_nothing(
        self, qtbot, approvals, storage, database, announce, answer
    ):
        known(storage, "trusted")
        async with serving(lambda _fingerprint: False) as there:
            announce("Laptop", port=there.port)
            dialog = PeerManagerDialog(None, database, storage, approvals)
            qtbot.addWidget(dialog)
            dialog.peer_table.selectRow(0)
            await finished(dialog._on_sync)
        assert len(there.refused) == 1
        (box,) = answer.asked
        assert "“Laptop” has not approved this computer yet" in box.text


class TestTheDeviceManager:
    @pytest.fixture
    def open_dialog(self, qtbot, approvals, storage, database, announce):
        def open_it():
            dialog = DeviceManagerDialog(None, database, storage, approvals)
            qtbot.addWidget(dialog)
            return dialog

        return open_it

    def levels(self, dialog):
        combo = dialog.trust_combo
        return [combo.itemText(i) for i in range(combo.count())], combo.currentText()

    @pytest.mark.parametrize(
        ("level", "approved", "shown"),
        [
            ("normal", False, "Not approved"),
            ("normal", True, "Normal"),
            ("trusted", False, "Trusted"),
            ("blocked", False, "Blocked"),
        ],
    )
    def test_what_it_shows(self, open_dialog, storage, level, approved, shown):
        known(storage, level, approved)
        dialog = open_dialog()
        assert dialog.device_table.item(0, 2).text() == shown
        dialog.device_table.selectRow(0)
        offered, current = self.levels(dialog)
        assert current == shown
        assert ("Not approved" in offered) is (shown == "Not approved")
        # To show a level is not to choose it.
        saved = storage.get_device_by_fingerprint(THEIRS)
        assert (saved.trust_level, saved.approved) == (level, approved)

    @pytest.mark.parametrize("choice", ["Normal", "Trusted", "Blocked"])
    def test_choosing_a_level_decides(self, open_dialog, storage, approvals, choice):
        known(storage, "normal")
        dialog = open_dialog()
        dialog.device_table.selectRow(0)
        dialog.trust_combo.setCurrentText(choice)
        saved = storage.get_device_by_fingerprint(THEIRS)
        assert saved.trust_level == choice.lower()
        assert approvals.may_sync(THEIRS) is (choice != "Blocked")
        assert dialog._selected_device == saved
        assert self.levels(dialog) == (["Normal", "Trusted", "Blocked"], choice)
        assert dialog.device_table.item(0, 2).text() == choice

    def test_renaming_keeps_the_device_selected_and_the_rest_as_it_is(self, open_dialog, storage):
        known(storage, "trusted")
        dialog = open_dialog()
        dialog.device_table.selectRow(0)
        storage.connection.execute("UPDATE devices SET trust_level = 'blocked'")
        dialog.device_name_edit.setText("Work laptop")
        dialog._on_rename()
        saved = storage.get_device_by_fingerprint(THEIRS)
        assert (saved.name, saved.trust_level) == ("Work laptop", "blocked")
        assert dialog._selected_device == saved
        assert not dialog.device_group.isHidden()

    @pytest.mark.asyncio
    async def test_the_devices_that_wait(self, open_dialog, approvals, answer):
        dialog = open_dialog()
        assert dialog.requests_bar.isHidden()
        approvals.request(THEIRS, "10.0.0.2")
        assert not dialog.requests_bar.isHidden()
        assert "10.0.0.2" in dialog.requests_label.text()
        approvals.request("another-key", "10.0.0.3")
        assert "2 devices" in dialog.requests_label.text()
        answer.choose("Approve", "Not Now")
        await finished(dialog._on_review_requests)
        assert [r.fingerprint for r in approvals.waiting()] == ["another-key"]
        assert dialog.device_table.rowCount() == 1
        approvals.block("another-key")
        assert dialog.requests_bar.isHidden()

    @pytest.mark.parametrize("height", [500, 600, 760])
    def test_the_fields_of_a_device_are_not_cut_off(self, qtbot, open_dialog, storage, height):
        """The dialog was too low for them, and their text was cut off."""
        known(storage, "normal")
        dialog = open_dialog()
        dialog.requests_bar.setVisible(True)
        dialog.show()
        dialog.device_table.selectRow(0)
        dialog.resize(dialog.width(), height)
        for field in (dialog.device_name_edit, dialog.trust_combo, dialog.update_fp_btn):
            qtbot.waitUntil(lambda field=field: field.height() >= field.sizeHint().height())

    def test_a_closed_dialog_is_left_alone(self, qtbot, open_dialog, approvals, answer):
        dialog = open_dialog()
        dialog.accept()
        approvals.request(THEIRS, "10.0.0.2")
        qtbot.wait(50)
        assert dialog.requests_bar.isHidden()
        assert answer.asked == []

    @pytest.mark.parametrize(
        ("choice", "approved", "still_waits"),
        [("Approve", True, False), ("Block", False, False), ("Not Now", False, True)],
    )
    @pytest.mark.asyncio
    async def test_a_device_that_asks_while_it_is_open_is_asked_about(
        self, open_dialog, approvals, announce, answer, choice, approved, still_waits
    ):
        """A notice of this application cannot be clicked under the dialog."""
        announce("Laptop", "10.0.0.2")
        dialog = open_dialog()
        syncs = []
        approvals.sync_wanted.connect(syncs.append)
        answer.choose(choice)
        approvals.request(THEIRS, "10.0.0.2")
        # Not while the device is being answered.
        assert answer.asked == []
        await until(lambda: not dialog._asking and len(answer.asked) == 1)
        assert "Sync with “Laptop”?" in answer.asked[0].text
        assert approvals.may_sync(THEIRS) is approved
        assert syncs == ([THEIRS] if approved else [])
        assert dialog.requests_bar.isHidden() is not still_waits

    @pytest.mark.asyncio
    async def test_several_are_asked_about_one_after_the_other(
        self, open_dialog, approvals, answer
    ):
        dialog = open_dialog()
        answer.choose("Not Now", "Block")
        for n in range(2):
            approvals.request(f"key-{n}", "10.0.0.2")
        await until(lambda: not dialog._asking and len(answer.asked) == 2)
        await settle()
        assert ["key-0" in asked.text for asked in answer.asked] == [True, False]
        assert [request.fingerprint for request in approvals.waiting()] == ["key-0"]

    @pytest.mark.asyncio
    async def test_the_second_is_asked_about_once_the_first_is_answered(
        self, open_dialog, approvals, monkeypatch
    ):
        """Not two questions over each other."""
        dialog = open_dialog()
        asked: list[str] = []
        answers: asyncio.Queue[None] = asyncio.Queue()

        async def chosen(box):
            asked.append(box.informativeText())
            return await answers.get()

        monkeypatch.setattr(messages, "chosen", chosen)
        for n in range(2):
            approvals.request(f"key-{n}", "10.0.0.2")
        await until(lambda: asked)
        await settle()
        assert ["key-0" in text for text in asked] == [True]
        answers.put_nowait(None)
        await until(lambda: len(asked) == 2)
        assert "key-1" in asked[1]
        answers.put_nowait(None)
        await until(lambda: not dialog._asking)

    @pytest.mark.asyncio
    async def test_closed_it_asks_about_no_further_one(self, open_dialog, approvals, monkeypatch):
        """The others wait in the main window's notice."""
        dialog = open_dialog()
        asked: list[str] = []
        answers: asyncio.Queue[None] = asyncio.Queue()

        async def chosen(box):
            asked.append(box.informativeText())
            return await answers.get()

        monkeypatch.setattr(messages, "chosen", chosen)
        for n in range(2):
            approvals.request(f"key-{n}", "10.0.0.2")
        await until(lambda: asked)
        dialog.accept()
        answers.put_nowait(None)
        await until(lambda: not dialog._asking)
        await settle()
        assert len(asked) == 1
        assert [request.fingerprint for request in approvals.waiting()] == ["key-0", "key-1"]

    @pytest.mark.asyncio
    async def test_one_that_was_answered_meanwhile_is_not_asked_about(
        self, open_dialog, approvals, answer
    ):
        dialog = open_dialog()
        approvals.request(THEIRS, "10.0.0.2")
        approvals.block(THEIRS)
        await until(lambda: not dialog._to_ask and not dialog._asking)
        assert answer.asked == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("sync", ["_on_sync", "_on_peer_sync"])
    @pytest.mark.parametrize(
        ("tasks", "list_is_here", "said"),
        [
            (1, False, "Merged 1 item and 1 list,"),
            (2, False, "Merged 2 items and 1 list,"),
            # The list's time of change moves with a task added to it: that
            # is not one more item.
            (1, True, "Merged 1 item,"),
            (2, True, "Merged 2 items,"),
            (0, True, "Merged 0 items,"),
        ],
    )
    async def test_a_sync_counts_in_words(
        self, open_dialog, storage, database, announce, answer, sync, tasks, list_is_here, said
    ):
        known(storage, "trusted")
        theirs = Database()
        new = create_todo_list("Theirs")
        if list_is_here:
            database.lists[new.id] = create_todo_list("Theirs")
            database.lists[new.id].id = new.id
        for n in range(tasks):
            new.add_item(create_todo_item(f"Task {n}"))
        new.updated_at += 1000
        theirs.add_list(new)
        async with serving(yes, data=json.dumps(theirs.to_dict()).encode()) as there:
            announce("Laptop", port=there.port)
            dialog = open_dialog()
            dialog.device_table.selectRow(0)
            dialog.peer_table.selectRow(0)
            await finished(getattr(dialog, sync))
        assert said in answer.asked[-1].text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("choice", ["Approve", "Not Now"])
    async def test_adding_a_device_asks(self, open_dialog, storage, announce, answer, choice):
        announce("Laptop", "10.0.0.2")
        dialog = open_dialog()
        dialog.peer_table.selectRow(0)
        assert dialog.add_to_devices_btn.isEnabled()
        answer.choose(choice)
        dialog._on_add_to_devices()
        await settle()
        assert THEIRS in answer.asked[0].text
        saved = storage.get_device_by_fingerprint(THEIRS)
        assert (saved is not None and saved.may_sync) is (choice == "Approve")

    def test_a_device_nobody_decided_about_can_be_added(self, open_dialog, storage, announce):
        announce("Laptop", "10.0.0.2")
        device = known(storage, "normal")
        dialog = open_dialog()
        for level, can in ((None, True), ("normal", False), ("blocked", False)):
            if level:
                storage.set_device_trust(device.id, level)
            dialog.peer_table.clearSelection()
            dialog.peer_table.selectRow(0)
            assert dialog.add_to_devices_btn.isEnabled() is can

    @pytest.mark.asyncio
    @pytest.mark.parametrize("sync", ["_on_sync", "_on_peer_sync", "_on_sync_group"])
    @pytest.mark.parametrize("choice", ["Approve", "Not Now"])
    async def test_every_sync_asks_first(
        self, open_dialog, storage, announce, answer, sync, choice
    ):
        known(storage, "normal")
        async with serving(yes) as there:
            announce("Laptop", port=there.port)
            dialog = open_dialog()
            dialog.device_table.selectRow(0)
            dialog.peer_table.selectRow(0)
            dialog.group_table.selectRow(0)
            answer.choose(choice)
            await finished(getattr(dialog, sync))
        done = choice == "Approve"
        assert (there.asked, len(there.received)) == ((1, 1) if done else (0, 0))

    @pytest.mark.asyncio
    async def test_a_sync_for_later_asks_too(self, open_dialog, storage, answer):
        device = known(storage, "normal")
        dialog = open_dialog()
        dialog.device_table.selectRow(0)
        answer.choose("Not Now", "Approve")
        await finished(dialog._on_queue_sync)
        assert storage.get_pending_syncs_for_device(device.id) == []
        await finished(dialog._on_queue_sync)
        assert len(storage.get_pending_syncs_for_device(device.id)) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("sync", ["_on_sync", "_on_sync_all", "_on_sync_group"])
    async def test_blocking_a_device_during_a_sync_holds(
        self, open_dialog, storage, approvals, announce, answer, sync
    ):
        device = known(storage, "trusted")

        def block_meanwhile(_fingerprint):
            storage.set_device_trust(device.id, "blocked")
            return True

        async with serving(block_meanwhile) as there:
            announce("Laptop", port=there.port)
            dialog = open_dialog()
            dialog.device_table.selectRow(0)
            dialog.group_table.selectRow(0)
            await finished(getattr(dialog, sync))
        assert storage.get_device(device.id).trust_level == "blocked"
        assert there.received == []
        assert not approvals.may_sync(THEIRS)

    @pytest.mark.asyncio
    async def test_a_device_that_is_removed_is_refused_from_then_on(
        self, open_dialog, storage, approvals, monkeypatch
    ):
        """Its server is this one's own, and the removed device the client."""
        device = known(storage, "trusted")
        group = create_sync_group("Work")
        storage.save_sync_group(group)
        storage.add_device_to_group(device.id, group.id)
        monkeypatch.setattr(QMessageBox, "question", lambda *_a: QMessageBox.StandardButton.Yes)
        dialog = open_dialog()
        dialog.device_table.selectRow(0)
        async with serving(approvals.may_sync, key=HERE) as here:
            removed = client_with(yes, key=THERE)
            assert (await removed.sync_pull("127.0.0.1", here.port))[0]
            dialog._on_remove()
            assert storage.get_device_by_fingerprint(THEIRS) is None
            assert not (await removed.sync_pull("127.0.0.1", here.port))[0]
            assert removed.was_refused()
            assert not await removed.sync_push("127.0.0.1", here.port, b"{}")
        assert here.asked == 1
        assert here.received == []
        assert len(here.refused) == 2
        # Nothing brought it back.
        assert storage.get_device_by_fingerprint(THEIRS) is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "sync", ["_on_sync", "_on_sync_all", "_on_sync_group", "_on_peer_sync"]
    )
    async def test_a_refusal_is_told_and_nothing_is_sent_after_it(
        self, open_dialog, storage, announce, answer, sync
    ):
        known(storage, "trusted")
        async with serving(lambda _fingerprint: False) as there:
            announce("Laptop", port=there.port)
            dialog = open_dialog()
            dialog.device_table.selectRow(0)
            dialog.peer_table.selectRow(0)
            dialog.group_table.selectRow(0)
            await finished(getattr(dialog, sync))
        assert len(there.refused) == 1
        (box,) = answer.asked
        assert "approved" in box.text
        assert "Laptop" in box.text
        # Nothing was synced: not said as a thing done.
        assert box.severity == "warning"

    @pytest.mark.asyncio
    async def test_syncing_with_all_says_how_it_went(self, open_dialog, storage, announce, answer):
        known(storage, "trusted")
        async with serving(yes) as there:
            announce("Laptop", port=there.port)
            await finished(open_dialog()._on_sync_all)
        assert answer.asked[-1].text == "Synced with 1 device(s)."
        assert answer.asked[-1].severity == "information"

    @pytest.mark.asyncio
    async def test_the_data_goes_to_the_device_the_sync_began_with(
        self, open_dialog, storage, database, announce, answer
    ):
        """Another device is selected while the sync runs."""
        (plans,) = database.lists.values()
        storage.save_database(database)
        known(storage, "trusted")
        other = known(storage, "trusted", name="Other", fingerprint="other-key")
        group = create_sync_group("Other only")
        storage.save_sync_group(group)
        storage.add_device_to_group(other.id, group.id)
        storage.set_groups_for_list(plans.id, {group.id})
        dialogs = []

        def select_other(_fingerprint):
            dialogs[0].device_table.selectRow(1)
            return True

        async with serving(select_other) as there:
            announce("Laptop", port=there.port)
            dialogs.append(open_dialog := open_dialog())
            open_dialog.device_table.selectRow(0)
            await finished(open_dialog._on_sync)
        assert json.loads(there.received[0])["lists"] == {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("level", ["trusted", "blocked"])
    async def test_a_new_key_is_asked_about(
        self, open_dialog, storage, announce, answer, monkeypatch, level
    ):
        device = known(storage, level, fingerprint="old-key")
        announce("Laptop", "10.0.0.2")
        dialog = open_dialog()
        dialog.device_table.selectRow(0)
        monkeypatch.setattr(
            "pytodo_qt.gui.dropdowns.choose_item",
            lambda _parent, _title, _text, items, editable: (items[0], True),
        )
        monkeypatch.setattr(QMessageBox, "warning", lambda *_args: QMessageBox.StandardButton.Yes)
        answer.choose("Not Now")
        dialog._on_update_fingerprint()
        await settle()
        saved = storage.get_device(device.id)
        assert (saved.fingerprint, saved.may_sync) == (THEIRS, False)
        assert len(answer.asked) == (1 if level == "trusted" else 0)


class TestHowManyDevicesAListSyncsWith:
    def test_only_the_approved_ones_count(self, qtbot, storage, database):
        (plans,) = database.lists.values()
        storage.save_database(database)
        group = create_sync_group("Work")
        storage.save_sync_group(group)
        for n, (level, approved, _allowed) in enumerate(LEVELS[1:]):
            device = known(storage, level, approved, f"Device {n}", f"key-{n}")
            storage.add_device_to_group(device.id, group.id)
        dialog = ListSyncSettingsDialog(None, plans, storage)
        qtbot.addWidget(dialog)
        assert "all 3 approved devices" in dialog._preview_label.text()
        dialog._selected_groups_radio.setChecked(True)
        dialog._group_checkboxes[0].setChecked(True)
        assert "to 3 approved devices in: Work" in dialog._preview_label.text()
