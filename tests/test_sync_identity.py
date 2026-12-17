"""A device is the one whose key it has: the real server and client."""

import ast
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from pytodo_qt.core.models import Database, Device, create_todo_item, create_todo_list
from pytodo_qt.crypto.key_exchange import IdentityKeyPair
from pytodo_qt.gui.main_window import MainWindow
from pytodo_qt.net import client as client_module
from pytodo_qt.net import server as server_module
from pytodo_qt.net.client import AsyncClient
from pytodo_qt.net.protocol import (
    MAX_HANDSHAKE_LENGTH,
    MAX_MESSAGE_LENGTH,
    Message,
    MessageHeader,
    MessageType,
    create_hello,
    create_hello_ack,
)
from pytodo_qt.net.server import AsyncServer
from pytodo_qt.net.sync_queue import (
    SyncQueue,
    SyncStatus,
    create_pull_operation,
    create_push_operation,
)

SOURCE = Path(client_module.__file__).parents[1]

ANNA, BEN, EVE = (IdentityKeyPair.generate() for _ in range(3))


class Peer:
    """A running server, and what reached it."""

    def __init__(self, server: AsyncServer):
        assert server._server is not None
        self.port = server._server.sockets[0].getsockname()[1]
        self.connected: list[str] = []
        self.asked = 0
        self.received: list[bytes] = []

    def answer(self, _fingerprint: str) -> bytes:
        self.asked += 1
        return b'{"lists": {}}'


@asynccontextmanager
async def serving(key: IdentityKeyPair):
    server = AsyncServer(host="127.0.0.1", port=0)
    with patch.object(
        server_module, "get_or_create_identity", return_value=SimpleNamespace(keypair=key)
    ):
        await server.start(may_sync=lambda _fingerprint: True)
    peer = Peer(server)
    server._get_sync_data = peer.answer
    server._on_sync_received = lambda data, _fingerprint: peer.received.append(data)
    server._on_client_connected = lambda _address, fingerprint: peer.connected.append(fingerprint)
    try:
        yield peer
    finally:
        await server.stop()


def client_with(key: IdentityKeyPair) -> AsyncClient:
    with patch.object(
        client_module, "get_or_create_identity", return_value=SimpleNamespace(keypair=key)
    ):
        return AsyncClient(may_sync=lambda _fingerprint: True)


class TestTheKeyOfTheHandshake:
    @pytest.mark.asyncio
    async def test_a_device_with_its_own_key_is_known_by_it(self, qapp):
        async with serving(ANNA) as anna:
            client = client_with(BEN)
            ok, _data = await client.sync_pull("127.0.0.1", anna.port)
        assert ok
        assert anna.connected == [BEN.fingerprint()]
        assert client.get_last_peer_fingerprint() == ANNA.fingerprint()

    @pytest.mark.asyncio
    async def test_a_client_with_the_public_key_of_another_is_refused(self, qapp):
        """Public keys are sent to anyone who connects."""
        async with serving(ANNA) as anna:
            with patch.object(
                client_module, "create_hello", lambda _own: create_hello(BEN.public_bytes())
            ):
                ok, data = await client_with(EVE).sync_pull("127.0.0.1", anna.port)
                pushed = await client_with(EVE).sync_push("127.0.0.1", anna.port, b"{}")
        assert (ok, data, pushed) == (False, b"", False)
        assert (anna.connected, anna.asked, anna.received) == ([], 0, [])

    @pytest.mark.asyncio
    async def test_a_server_with_the_public_key_of_another_is_refused(self, qapp):
        async with serving(EVE) as eve:
            with patch.object(
                server_module,
                "create_hello_ack",
                lambda _own: create_hello_ack(ANNA.public_bytes()),
            ):
                client = client_with(BEN)
                pushed = await client.sync_push(
                    "127.0.0.1", eve.port, b"{}", fingerprint=ANNA.fingerprint()
                )
        assert not pushed
        assert eve.received == []
        assert client.get_last_peer_fingerprint() is None


class TestTheDeviceThatWasMeant:
    @pytest.mark.asyncio
    async def test_the_right_one_gets_the_data(self, qapp):
        async with serving(ANNA) as anna:
            client = client_with(BEN)
            assert await client.sync_push(
                "127.0.0.1", anna.port, b"data", fingerprint=ANNA.fingerprint()
            )
        assert anna.received == [b"data"]

    @pytest.mark.asyncio
    async def test_another_one_gets_nothing_and_is_not_read(self, qapp):
        async with serving(EVE) as eve:
            client = client_with(BEN)
            said: list[str] = []
            client.sync_failed.connect(said.append)
            meant = ANNA.fingerprint()
            pulled = await client.sync_pull("127.0.0.1", eve.port, fingerprint=meant)
            pushed = await client.sync_push("127.0.0.1", eve.port, b"data", fingerprint=meant)
            pinged = await client.ping("127.0.0.1", eve.port, fingerprint=meant)
        assert (pulled, pushed, pinged) == ((False, b""), False, (False, 0.0))
        assert (eve.asked, eve.received) == (0, [])
        assert said == [f"Another device answered at 127.0.0.1:{eve.port}"] * 3
        assert client.get_last_peer_fingerprint() is None

    @pytest.mark.asyncio
    async def test_the_queue_passes_it_on_and_does_not_try_again(self, qapp):
        async with serving(EVE) as eve:
            queue = SyncQueue(client_with(BEN))
            await queue.start()
            meant = ANNA.fingerprint()
            pull = await queue.execute(
                create_pull_operation("127.0.0.1", eve.port, fingerprint=meant)
            )
            push = await queue.execute(
                create_push_operation("127.0.0.1", eve.port, b"data", fingerprint=meant)
            )
            await queue.stop()
        assert (pull.status, push.status) == (SyncStatus.FAILED, SyncStatus.FAILED)
        assert (eve.asked, eve.received, len(eve.connected)) == (0, [], 2)

    @pytest.mark.asyncio
    async def test_auto_push_sends_nothing_to_who_announces_a_trusted_device(self, qapp):
        """Anyone on the network can announce any fingerprint over mDNS."""
        database = Database()
        lst = create_todo_list("Home")
        lst.add_item(create_todo_item("A task"))
        database.add_list(lst)
        anna = Device(fingerprint=ANNA.fingerprint(), name="Anna", trust_level="trusted")
        storage = MagicMock()
        storage.get_all_devices.return_value = [anna]
        storage.get_device_by_fingerprint.return_value = anna
        storage.get_withheld_list_ids.return_value = set()
        queue = SyncQueue(client_with(BEN))
        await queue.start()
        window = SimpleNamespace(
            _database=database,
            _storage=storage,
            _sync_queue=queue,
            _approvals=MagicMock(),
            status_bar_widget=MagicMock(),
        )
        results = []
        for key in (EVE, ANNA):
            async with serving(key) as peer:
                announced = SimpleNamespace(
                    fingerprint=ANNA.fingerprint(),
                    is_local=False,
                    address="127.0.0.1",
                    port=peer.port,
                )
                with patch(
                    "pytodo_qt.gui.main_window.get_discovery_service",
                    return_value=SimpleNamespace(get_peers=lambda found=announced: [found]),
                ):
                    await MainWindow._async_auto_push(window)  # type: ignore[arg-type]
                results.append(len(peer.received))
        await queue.stop()
        assert results == [0, 1]
        assert window._approvals.seen.call_count == 1

    def test_every_sync_of_the_application_says_which_device_it_means(self):
        """None is a fingerprint too: that of a device not known yet."""
        calls, without = 0, []
        for path in SOURCE.rglob("*.py"):
            if path.parent.name == "net":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, "attr", getattr(node.func, "id", ""))
                if name in ("create_pull_operation", "create_push_operation") or (
                    name in ("sync_pull", "sync_push", "ping")
                    and "_client" in ast.unparse(node.func)
                ):
                    calls += 1
                    if not any(keyword.arg == "fingerprint" for keyword in node.keywords):
                        without.append(f"{path.name}:{node.lineno}")
        assert without == []
        assert calls >= 20

    def test_the_menus_keep_the_fingerprint_of_each_device(self, qapp):
        from PyQt6.QtWidgets import QMenu

        peer = SimpleNamespace(
            fingerprint=ANNA.fingerprint(),
            is_local=False,
            address="10.0.0.2",
            port=5364,
            display_name="Anna",
        )
        window = MagicMock()
        window.pull_peers_menu, window.push_peers_menu = QMenu(), QMenu()
        with patch(
            "pytodo_qt.gui.main_window.get_discovery_service",
            return_value=SimpleNamespace(get_peers=lambda: [peer]),
        ):
            MainWindow._populate_pull_peers_menu(window)
            MainWindow._populate_push_peers_menu(window)
        MainWindow._on_pull_from_peer(window, window.pull_peers_menu.actions()[0])
        MainWindow._on_push_to_peer(window, window.push_peers_menu.actions()[0])
        meant = ("10.0.0.2", 5364, ANNA.fingerprint())
        window._do_sync_pull.assert_called_once_with(*meant)
        window._do_sync_push.assert_called_once_with(*meant)


class TestTheLengthOfAMessage:
    def test_a_longer_one_is_not_read(self):
        def header(length: int) -> bytes:
            return MessageHeader(length=length, msg_type=MessageType.HELLO).pack()

        assert MessageHeader.unpack(header(MAX_MESSAGE_LENGTH)).length == MAX_MESSAGE_LENGTH
        with pytest.raises(ValueError, match="too long"):
            MessageHeader.unpack(header(MAX_MESSAGE_LENGTH + 1))
        with pytest.raises(ValueError, match="too long"):
            MessageHeader.unpack(header(MAX_HANDSHAKE_LENGTH + 1), MAX_HANDSHAKE_LENGTH)

    def test_one_that_would_not_be_read_is_not_sent(self):
        with (
            patch("pytodo_qt.net.protocol.MAX_MESSAGE_LENGTH", 10),
            pytest.raises(ValueError, match="too long"),
        ):
            Message.create(MessageType.DELTA_PUSH, b"x" * 11).pack()

    @pytest.mark.asyncio
    async def test_the_server_hangs_up_before_it_reads_one_of_a_stranger(self, qapp):
        async with serving(ANNA) as anna:
            reader, writer = await asyncio.open_connection("127.0.0.1", anna.port)
            length = MAX_HANDSHAKE_LENGTH + 1
            writer.write(MessageHeader(length=length, msg_type=MessageType.HELLO).pack())
            await writer.drain()
            # It would wait for the rest, up to the 30 seconds of a handshake.
            answer = await asyncio.wait_for(reader.read(), timeout=5)
            writer.close()
        assert MessageHeader.unpack(answer).msg_type == MessageType.ERROR

    @pytest.mark.asyncio
    async def test_the_client_hangs_up_before_it_reads_one_of_a_stranger(self, qapp):
        over = asyncio.Event()

        async def answer(_reader, writer):
            length = MAX_HANDSHAKE_LENGTH + 1
            writer.write(MessageHeader(length=length, msg_type=MessageType.HELLO_ACK).pack())
            await writer.drain()
            # The stranger stays connected: the client is the one to end it.
            await over.wait()
            writer.close()

        server = await asyncio.start_server(answer, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            # It would wait for the rest, up to the 30 seconds of a handshake.
            ok = await asyncio.wait_for(
                client_with(BEN).sync_push("127.0.0.1", port, b"x"), timeout=5
            )
        finally:
            over.set()
            server.close()
        assert not ok
