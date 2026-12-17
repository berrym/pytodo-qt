"""The network code in the event loop the application runs in.

The other tests run in asyncio's own loop. The application runs in the one
of qasync, which takes the place of the part of asyncio that waits for
sockets, and has to keep up with it at each version of Python.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import aiohttp
import pytest
from aiohttp import web
from PyQt6.QtWidgets import QMessageBox, QPushButton
from qasync import QEventLoop

from pytodo_qt.core.database import DatabaseStorage
from pytodo_qt.core.models import Database, create_device, create_sync_group
from pytodo_qt.crypto.key_exchange import IdentityKeyPair
from pytodo_qt.gui.dialogs import device_manager
from pytodo_qt.net import client as client_module
from pytodo_qt.net import server as server_module
from pytodo_qt.net.client import AsyncClient
from pytodo_qt.net.server import AsyncServer


@pytest.fixture
def run(qapp):
    """Run a coroutine in the application's event loop."""
    loop = QEventLoop(qapp)

    def run(coroutine):
        return loop.run_until_complete(asyncio.wait_for(coroutine, 20))

    with loop:
        yield run
    asyncio.set_event_loop(None)


def with_identity(module):
    stored = SimpleNamespace(keypair=IdentityKeyPair.generate())
    return patch.object(module, "get_or_create_identity", return_value=stored)


def test_a_sync(run):
    """More than one read's worth, both ways."""
    ours, theirs = b"a" * 300_000, b"b" * 300_000
    received = []

    async def sync():
        server = AsyncServer(host="127.0.0.1", port=0)
        with with_identity(server_module):
            await server.start(
                get_sync_data=lambda: theirs,
                on_sync_received=lambda data, _fingerprint: received.append(data),
            )
        assert server._server is not None
        port = server._server.sockets[0].getsockname()[1]
        try:
            with with_identity(client_module):
                client = AsyncClient()
            client._timeout = 5
            pulled = await client.sync_pull("127.0.0.1", port)
            pushed = await client.sync_push("127.0.0.1", port, ours)
        finally:
            await server.stop()
        return pulled, pushed

    assert run(sync()) == ((True, theirs), True)
    assert received == [ours]


def test_a_group_chosen_in_the_menu(run, qtbot, tmp_path):
    """A slot that is a coroutine starts by itself and returns nothing."""
    storage = DatabaseStorage(tmp_path / "test.db")
    storage.open()
    group, laptop = create_sync_group("Work"), create_device("laptop-key", "Laptop")
    storage.save_sync_group(group)
    storage.save_device(laptop)
    storage.add_device_to_group(laptop.id, group.id)
    peer = SimpleNamespace(
        name="Laptop",
        hostname="Laptop",
        display_name="Laptop",
        address="127.0.0.1",
        port=1,
        fingerprint="laptop-key",
        is_local=False,
    )
    discovery = SimpleNamespace(get_peers=lambda: [peer])
    asked = []

    def question(_parent, _title, text, *_buttons):
        asked.append(text)
        return QMessageBox.StandardButton.No

    async def choose(dialog):
        menus = [button.menu() for button in dialog.findChildren(QPushButton) if button.menu()]
        (menu,) = menus
        menu.aboutToShow.emit()
        (action,) = menu.actions()
        assert action.isEnabled()
        action.trigger()
        while not asked:
            await asyncio.sleep(0.01)

    with (
        patch.object(device_manager, "get_discovery_service", return_value=discovery),
        patch.object(QMessageBox, "question", question),
    ):
        dialog = device_manager.DeviceManagerDialog(None, Database(), storage)
        qtbot.addWidget(dialog)
        run(choose(dialog))
    storage.close()
    (text,) = asked
    assert "'Work'" in text


def test_a_web_request(run):
    async def answer(request):
        return web.Response(body=await request.read())

    async def ask():
        application = web.Application()
        application.router.add_post("/", answer)
        runner = web.AppRunner(application)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            port = runner.addresses[0][1]
            timeout = aiohttp.ClientTimeout(total=5)
            async with (
                aiohttp.ClientSession(timeout=timeout) as session,
                session.post(f"http://127.0.0.1:{port}/", data=b"c" * 300_000) as response,
            ):
                return await response.read()
        finally:
            await runner.cleanup()

    assert run(ask()) == b"c" * 300_000
