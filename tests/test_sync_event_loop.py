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
from qasync import QEventLoop

from pytodo_qt.crypto.key_exchange import IdentityKeyPair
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
