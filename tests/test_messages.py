"""Messages that do not stop the application (#168).

A dialog that is waited for inside a coroutine keeps every other task
from being stepped, and a task that falls due meanwhile is not stepped
later either. So a report is shown and not waited for, a question is
asked and its answer awaited, and no coroutine waits for a dialog.
"""

import ast
import asyncio
import json
import ssl
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox, QWidget

import pytodo_qt
from pytodo_qt.core.database import DatabaseStorage
from pytodo_qt.core.list_sharing import MergeCounts
from pytodo_qt.core.models import Database, create_device, create_sync_group
from pytodo_qt.crypto.key_exchange import IdentityKeyPair
from pytodo_qt.gui import main_window, messages
from pytodo_qt.gui.device_approvals import DeviceApprovals
from pytodo_qt.gui.dialogs import device_manager
from pytodo_qt.gui.dialogs.sync import SyncDialog
from pytodo_qt.gui.main_window import MainWindow
from pytodo_qt.gui.messages import Reports, Severity
from pytodo_qt.gui.widgets.status_bar import StatusBarWidget
from pytodo_qt.net import client as client_module
from pytodo_qt.net import server as server_module
from pytodo_qt.net.client import AsyncClient
from pytodo_qt.net.server import AsyncServer
from pytodo_qt.net.sync_queue import SyncQueue, SyncResult, SyncStatus, create_pull_operation
from pytodo_qt.web.shared_port import SharedPortListener

INFORMATION, WARNING, ERROR = Severity.INFORMATION, Severity.WARNING, Severity.ERROR
YES, NO = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No

NOTHING = json.dumps(Database().to_dict()).encode()


@pytest.fixture
def window(qtbot):
    window = QWidget()
    qtbot.addWidget(window)
    return window


def open_questions():
    return [
        widget
        for widget in QApplication.topLevelWidgets()
        if isinstance(widget, QMessageBox)
        and not isinstance(widget, Reports)
        and widget.isVisible()
    ]


async def until(condition):
    for _ in range(500):
        found = condition()
        if found:
            return found
        await asyncio.sleep(0.01)
    raise AssertionError("it did not happen in five seconds")


async def a_question():
    (box,) = await until(open_questions)
    return box


def called(slot):
    """The coroutine of a slot that starts a task of its own when called."""
    return slot.__wrapped__(slot.__self__)


@pytest.fixture(autouse=True)
def nothing_is_waited_for_without_end(qapp):
    """Where a dialog is waited for after all, the test fails and does
    not hang: a message box still open after ten seconds is closed."""

    def close():
        for widget in QApplication.topLevelWidgets():
            if isinstance(widget, QMessageBox) and widget.isVisible():
                widget.reject()

    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(close)
    timer.start(10_000)
    yield
    timer.stop()


class TestAReport:
    def test_is_shown_and_not_waited_for(self, window):
        messages.information(window, "Sync Complete", "Merged 1 item.")
        box = Reports.of(window)
        assert box.isVisible()
        assert not box.isModal()
        assert box.windowModality() == Qt.WindowModality.NonModal
        assert box.text() == "Merged 1 item."
        assert box.reports() == [(INFORMATION, "Sync Complete", "Merged 1 item.", 1)]

    @pytest.mark.parametrize(
        ("report", "severity", "icon"),
        [
            (messages.information, INFORMATION, QMessageBox.Icon.Information),
            (messages.warning, WARNING, QMessageBox.Icon.Warning),
            (messages.critical, ERROR, QMessageBox.Icon.Critical),
        ],
    )
    def test_has_the_icon_of_its_kind(self, window, report, severity, icon):
        report(window, "Title", "Text")
        assert Reports.of(window).icon() == icon
        assert Reports.of(window).reports() == [(severity, "Title", "Text", 1)]

    def test_stays_until_the_person_closes_it(self, window, qtbot):
        messages.warning(window, "Sync Partial", "Sync with Laptop partially failed.")
        box = Reports.of(window)
        qtbot.wait(50)
        assert box.isVisible()
        box.button(QMessageBox.StandardButton.Ok).click()
        assert not box.isVisible()
        assert box.reports() == []

    def test_made_after_the_window_was_closed_is_alone(self, window):
        messages.critical(window, "Error", "Sync failed: no route")
        Reports.of(window).accept()
        messages.information(window, "Sync Complete", "Merged 1 item.")
        box = Reports.of(window)
        assert box.reports() == [(INFORMATION, "Sync Complete", "Merged 1 item.", 1)]
        assert box.icon() == QMessageBox.Icon.Information
        assert box.text() == "Merged 1 item."

    def test_made_again_is_counted(self, window):
        for _ in range(3):
            messages.warning(window, "Connection Failed", "Could not connect to Laptop")
        box = Reports.of(window)
        assert box.reports() == [(WARNING, "Connection Failed", "Could not connect to Laptop", 3)]
        assert box.text() == "Could not connect to Laptop\n\nReported 3 times."

    @pytest.mark.parametrize("first", [messages.warning, messages.critical])
    @pytest.mark.parametrize("later", [messages.information, messages.warning, messages.critical])
    def test_is_not_taken_away_by_a_later_one(self, window, first, later):
        first(window, "Sync Failed", "Could not sync with Laptop")
        later(window, "Later", "Something else")
        box = Reports.of(window)
        assert {(title, text) for _, title, text, _ in box.reports()} == {
            ("Sync Failed", "Could not sync with Laptop"),
            ("Later", "Something else"),
        }
        assert "Sync Failed\nCould not sync with Laptop" in box.text()
        assert "Later\nSomething else" in box.text()

    def test_the_worst_is_first_and_gives_the_icon(self, window):
        messages.information(window, "Sync Complete", "Merged 1 item.")
        messages.warning(window, "Sync Partial", "Partly failed.")
        messages.critical(window, "Error", "Sync failed: no route")
        messages.warning(window, "Connection Failed", "Could not connect.")
        messages.information(window, "Push Complete", "Pushed 20 bytes.")
        box = Reports.of(window)
        assert [(severity, title) for severity, title, _, _ in box.reports()] == [
            (ERROR, "Error"),
            (WARNING, "Sync Partial"),
            (WARNING, "Connection Failed"),
            (INFORMATION, "Sync Complete"),
            (INFORMATION, "Push Complete"),
        ]
        assert box.icon() == QMessageBox.Icon.Critical
        assert box.text() == (
            "Error\nSync failed: no route\n\n"
            "Sync Partial\nPartly failed.\n\n"
            "Connection Failed\nCould not connect.\n\n"
            "Sync Complete\nMerged 1 item.\n\n"
            "Push Complete\nPushed 20 bytes."
        )

    def test_among_others_says_how_often_it_was_made(self, window):
        messages.information(window, "Sync Complete", "Merged 1 item.")
        messages.critical(window, "Error", "Sync failed: no route")
        messages.information(window, "Sync Complete", "Merged 1 item.")
        assert Reports.of(window).text() == (
            "Error\nSync failed: no route\n\nSync Complete (reported 2 times)\nMerged 1 item."
        )

    def test_the_same_text_of_another_kind_is_another_report(self, window):
        messages.information(window, "Sync", "Done.")
        messages.warning(window, "Sync", "Done.")
        assert len(Reports.of(window).reports()) == 2

    def test_each_window_has_its_own_message_window(self, window, qtbot):
        other = QWidget()
        qtbot.addWidget(other)
        messages.information(window, "Here", "One.")
        messages.information(other, "There", "Two.")
        assert Reports.of(window) is not Reports.of(other)
        assert Reports.of(window).parent() is window
        assert Reports.of(window).reports() == [(INFORMATION, "Here", "One.", 1)]
        assert Reports.of(other).reports() == [(INFORMATION, "There", "Two.", 1)]
        messages.information(window, "Here", "Three.")
        assert len([child for child in window.children() if isinstance(child, Reports)]) == 1

    def test_without_a_window_is_shown_too(self):
        messages.warning(None, "Title", "Text")
        box = Reports.of(None)
        try:
            assert box.isVisible()
            assert box.parent() is None
            assert box.reports() == [(WARNING, "Title", "Text", 1)]
            messages.warning(None, "Title", "Text")
            assert Reports.of(None) is box
            assert box.reports() == [(WARNING, "Title", "Text", 2)]
        finally:
            box.close()
        sip.delete(box)
        assert Reports.of(None) is not box
        Reports.of(None).close()

    def test_whether_it_is_still_shown(self, window):
        assert not messages.shows(window, "Save Error", "Failed.")
        messages.warning(window, "Save Error", "Failed.")
        assert messages.shows(window, "Save Error", "Failed.")
        assert not messages.shows(window, "Save Error", "Failed otherwise.")
        assert not messages.shows(None, "Save Error", "Failed.")
        messages.information(window, "Sync Complete", "Merged 1 item.")
        assert messages.shows(window, "Save Error", "Failed.")
        Reports.of(window).accept()
        assert not messages.shows(window, "Save Error", "Failed.")

    PUT_RIGHT = ("Not Yet", "Refused.", "Done", "Synced.")

    def test_one_that_no_longer_holds_is_put_right(self, window):
        messages.warning(window, "Elsewhere", "Refused.")
        for text in ("Refused.", "Refused.", "Refused otherwise."):
            messages.warning(window, "Not Yet", text)
        assert messages.put_right(window, *self.PUT_RIGHT)
        box = Reports.of(window)
        assert box.reports() == [
            (WARNING, "Elsewhere", "Refused.", 1),
            (WARNING, "Not Yet", "Refused otherwise.", 1),
            (INFORMATION, "Done", "Synced.", 1),
        ]
        assert box.text() == "Elsewhere\nRefused.\n\nNot Yet\nRefused otherwise.\n\nDone\nSynced."
        assert box.icon() == QMessageBox.Icon.Warning
        # It is not there to be put right a second time.
        assert not messages.put_right(window, *self.PUT_RIGHT)
        assert len(box.reports()) == 3

    def test_one_that_was_closed_is_not_brought_back(self, window):
        assert not messages.put_right(window, *self.PUT_RIGHT)
        # No message window is made for it.
        assert not any(isinstance(child, Reports) for child in window.children())
        messages.warning(window, "Not Yet", "Refused.")
        Reports.of(window).accept()
        assert not messages.put_right(window, *self.PUT_RIGHT)
        assert Reports.of(window).reports() == []
        assert not Reports.of(window).isVisible()

    def test_one_without_a_window_is_put_right_too(self):
        sip.delete(Reports.of(None))
        assert not messages.put_right(None, *self.PUT_RIGHT)
        assert all(sip.isdeleted(box) for box in messages._parentless)
        messages.warning(None, "Not Yet", "Refused.")
        try:
            assert messages.put_right(None, *self.PUT_RIGHT)
            assert Reports.of(None).reports() == [(INFORMATION, "Done", "Synced.", 1)]
            assert Reports.of(None).text() == "Synced."
        finally:
            Reports.of(None).close()

    def test_one_whose_message_window_is_gone_is_left_alone(self):
        messages.warning(None, "Not Yet", "Refused.")
        sip.delete(Reports.of(None))
        assert not messages.put_right(None, *self.PUT_RIGHT)


class TestAQuestion:
    @pytest.mark.parametrize(
        ("press", "answer"),
        [(YES, True), (NO, False), (None, False)],
        ids=["yes", "no", "closed"],
    )
    def test_gives_whether_yes_was_chosen(self, run, window, press, answer):
        async def ask():
            asking = asyncio.ensure_future(messages.question(window, "Sync All", "Sync?"))
            box = await a_question()
            assert box.windowModality() == Qt.WindowModality.WindowModal
            assert box.parent() is window
            assert box.text() == "Sync?"
            assert box.standardButtons() == YES | NO
            if press is None:
                box.reject()
            else:
                box.button(press).click()
            return await asking

        assert run(ask()) is answer
        assert open_questions() == []

    def test_lets_every_other_task_go_on(self, run, window):
        ticks = []

        async def tick():
            while True:
                ticks.append(len(ticks))
                await asyncio.sleep(0.01)

        async def ask():
            ticking = asyncio.ensure_future(tick())
            asking = asyncio.ensure_future(messages.question(window, "Sync All", "Sync?"))
            box = await a_question()
            before = len(ticks)
            started = asyncio.ensure_future(asyncio.sleep(0, "ran"))
            await asyncio.sleep(0.3)
            during = len(ticks) - before
            box.button(YES).click()
            await asking
            after = len(ticks)
            await asyncio.sleep(0.2)
            ticking.cancel()
            return during, len(ticks) - after, started.done() and started.result()

        during, afterwards, started = run(ask())
        assert during >= 5
        assert afterwards >= 5
        assert started == "ran"

    def test_is_answered_no_when_its_window_goes(self, run, qtbot):
        async def ask():
            parent = QWidget()
            asking = asyncio.ensure_future(messages.question(parent, "Sync All", "Sync?"))
            await a_question()
            sip.delete(parent)
            return await asking

        assert run(ask()) is False


# --------------------------------------------------------------------------
# The application's own parts, while a question is open and afterwards
# --------------------------------------------------------------------------


def peer_of(device, port=1):
    return SimpleNamespace(
        name=device.name,
        hostname=device.name,
        display_name=device.name,
        address="127.0.0.1",
        port=port,
        fingerprint=device.fingerprint,
        is_local=False,
    )


class World:
    """A store with a group "Work" and two trusted devices in it, both
    of them online."""

    def __init__(self, tmp_path):
        self.storage = DatabaseStorage(tmp_path / "test.db")
        self.storage.open()
        self.group = create_sync_group("Work")
        self.storage.save_sync_group(self.group)
        self.laptop = create_device("laptop-key", "Laptop")
        self.desktop = create_device("desktop-key", "Desktop")
        for device in (self.laptop, self.desktop):
            device.trust_level = "trusted"
            self.storage.save_device(device)
            self.storage.add_device_to_group(device.id, self.group.id)
        self.online = [peer_of(self.laptop), peer_of(self.desktop)]
        self.discovery = SimpleNamespace(
            get_peers=lambda: list(self.online), get_peer=lambda _name: None
        )

    def block(self, device):
        device.trust_level = "blocked"
        self.storage.save_device(device)

    def goes_offline(self, device):
        self.online[:] = [peer for peer in self.online if peer.fingerprint != device.fingerprint]

    def another_comes(self):
        """A third device: trusted, in the group and online."""
        tablet = create_device("tablet-key", "Tablet")
        tablet.trust_level = "trusted"
        self.storage.save_device(tablet)
        self.storage.add_device_to_group(tablet.id, self.group.id)
        self.online.append(peer_of(tablet))

    def another_group(self):
        """A second group, with a device of its own that is online."""
        group = create_sync_group("Home")
        self.storage.save_sync_group(group)
        phone = create_device("phone-key", "Phone")
        self.storage.save_device(phone)
        self.storage.add_device_to_group(phone.id, group.id)
        self.online.append(peer_of(phone))
        return group


@pytest.fixture
def world(tmp_path):
    world = World(tmp_path)
    yield world
    world.storage.close()


@pytest.fixture
def manager(qtbot, world):
    """The Device Manager, whose syncs succeed and bring nothing."""
    with patch.object(device_manager, "get_discovery_service", return_value=world.discovery):
        dialog = device_manager.DeviceManagerDialog(None, Database(), world.storage)
    qtbot.addWidget(dialog)
    dialog._client.sync_pull = AsyncMock(return_value=(True, NOTHING))
    dialog._client.sync_push = AsyncMock(return_value=True)
    dialog._selected_group_id = world.group.id
    return dialog


def with_identity(module):
    stored = SimpleNamespace(keypair=IdentityKeyPair.generate())
    return patch.object(module, "get_or_create_identity", return_value=stored)


def outcome(text):
    """What a bulk sync says came of it, without the line that names the group."""
    return text.removeprefix("Group 'Work':\n")


async def plain_request(port):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
    await writer.drain()
    answer = await asyncio.wait_for(reader.read(), 3)
    writer.close()
    return answer


def test_the_application_answers_while_a_question_is_open_and_after_it(run, manager):
    """What #168 was: a sync request, the web page's port and the sync
    queue, each run by a task of its own."""
    theirs = b"b" * 3000

    async def all_three(port, web, queue, client):
        pulled = await client.sync_pull("127.0.0.1", port)
        redirected = await plain_request(web.port)
        queued = await queue.execute(create_pull_operation("127.0.0.1", port))
        return pulled, redirected[:12], (queued.success, queued.data)

    async def scenario():
        server = AsyncServer(host="127.0.0.1", port=0)
        with with_identity(server_module):
            await server.start(
                get_sync_data=lambda _fingerprint: theirs,
                on_sync_received=lambda *_: None,
                may_sync=lambda _fingerprint: True,
            )
        assert server._server is not None
        port = server._server.sockets[0].getsockname()[1]
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        web = SharedPortListener(asyncio.Protocol, context, "127.0.0.1", 0)
        await web.start()
        with with_identity(client_module):
            client = AsyncClient(may_sync=lambda _fingerprint: True)
        client._timeout = 3
        queue = SyncQueue(client)
        await queue.start()
        try:
            asking = asyncio.ensure_future(called(manager._on_sync_all))
            box = await a_question()
            during = await all_three(port, web, queue, client)
            box.button(NO).click()
            await asking
            after = await all_three(port, web, queue, client)
        finally:
            await queue.stop()
            await web.close()
            await server.stop()
        return during, after

    answered = ((True, theirs), b"HTTP/1.1 307", (True, theirs))
    assert run(scenario()) == (answered, answered)


class TestABulkSyncInTheDeviceManager:
    @pytest.mark.parametrize("slot", ["_on_sync_all", "_on_sync_group"])
    def test_says_what_was_done(self, run, manager, slot):
        async def sync():
            syncing = asyncio.ensure_future(called(getattr(manager, slot)))
            (await a_question()).button(YES).click()
            await syncing

        run(sync())
        assert manager._client.sync_pull.await_count == 2
        ((severity, _title, text, _times),) = Reports.of(manager).reports()
        assert severity == INFORMATION
        assert text.startswith("Group 'Work':\n") is (slot == "_on_sync_group")
        assert outcome(text) == "Synced with 2 device(s)."

    @pytest.mark.parametrize("slot", ["_on_sync_all", "_on_sync_group"])
    def test_a_failure_is_a_warning(self, run, manager, slot):
        manager._client.sync_push = AsyncMock(side_effect=[True, False])

        async def sync():
            syncing = asyncio.ensure_future(called(getattr(manager, slot)))
            (await a_question()).button(YES).click()
            await syncing

        run(sync())
        ((severity, _title, text, _times),) = Reports.of(manager).reports()
        assert severity == WARNING
        assert outcome(text) == "Synced with 1 device(s).\n1 failed."

    @pytest.mark.parametrize("slot", ["_on_sync_all", "_on_sync_group"])
    def test_no_is_no_sync(self, run, manager, slot):
        async def sync():
            syncing = asyncio.ensure_future(called(getattr(manager, slot)))
            (await a_question()).button(NO).click()
            await syncing

        run(sync())
        manager._client.sync_pull.assert_not_awaited()
        assert Reports.of(manager).reports() == []
        assert manager._bulk_sync_in_flight is False

    @pytest.mark.parametrize(
        ("slot", "change", "left_out"),
        [
            ("_on_sync_all", "blocked", "1 left out: no longer online or trusted."),
            ("_on_sync_all", "offline", "1 left out: no longer online or trusted."),
            ("_on_sync_all", "removed", "1 left out: no longer online or trusted."),
            ("_on_sync_group", "offline", "1 left out: no longer online or in the group."),
            ("_on_sync_group", "removed", "1 left out: no longer online or in the group."),
            ("_on_sync_group", "out of the group", "1 left out: no longer online or in the group."),
            ("_on_sync_group", "no group", "2 left out: no longer online or in the group."),
        ],
    )
    def test_a_device_that_changed_while_the_question_was_open_is_left_out(
        self, run, manager, world, slot, change, left_out
    ):
        async def sync():
            syncing = asyncio.ensure_future(called(getattr(manager, slot)))
            box = await a_question()
            assert "Laptop" in box.text() and "Desktop" in box.text()
            if change == "blocked":
                world.block(world.laptop)
            elif change == "offline":
                world.goes_offline(world.laptop)
            elif change == "removed":
                world.storage.delete_device(world.laptop.id)
            elif change == "out of the group":
                world.storage.remove_device_from_group(world.laptop.id, world.group.id)
            else:
                world.storage.delete_sync_group(world.group.id)
            box.button(YES).click()
            await syncing

        run(sync())
        ((severity, _title, text, _times),) = Reports.of(manager).reports()
        synced = 0 if change == "no group" else 1
        assert manager._client.sync_pull.await_count == synced
        assert severity == WARNING
        assert outcome(text) == f"Synced with {synced} device(s).\n{left_out}"

    @pytest.mark.parametrize("first", ["_on_sync_all", "_on_sync_group"])
    @pytest.mark.parametrize("second", ["_on_sync_all", "_on_sync_group"])
    def test_a_second_one_is_not_started_before_the_first_is_over(
        self, run, manager, first, second
    ):
        async def sync():
            syncing = asyncio.ensure_future(called(getattr(manager, first)))
            box = await a_question()
            assert manager._bulk_sync_in_flight is True
            second_one = asyncio.ensure_future(called(getattr(manager, second)))
            await asyncio.sleep(0.05)
            assert second_one.done()
            assert open_questions() == [box]
            box.button(NO).click()
            await syncing
            # The first is over: the next one is asked about again.
            again = asyncio.ensure_future(called(getattr(manager, second)))
            (await a_question()).button(NO).click()
            await again

        run(sync())
        manager._client.sync_pull.assert_not_awaited()

    def test_one_that_fails_is_over_too(self, run, manager):
        manager._refresh_devices = MagicMock(side_effect=RuntimeError("no table"))

        async def sync():
            syncing = asyncio.ensure_future(called(manager._on_sync_all))
            (await a_question()).button(YES).click()
            with pytest.raises(RuntimeError):
                await syncing

        run(sync())
        assert manager._bulk_sync_in_flight is False

    @pytest.mark.parametrize("slot", ["_on_sync_all", "_on_sync_group"])
    def test_a_device_that_came_while_the_question_was_open_is_not_synced_with(
        self, run, manager, world, slot
    ):
        """Yes was said to the devices that the question named."""

        async def sync():
            syncing = asyncio.ensure_future(called(getattr(manager, slot)))
            box = await a_question()
            assert "Tablet" not in box.text()
            world.another_comes()
            box.button(YES).click()
            await syncing

        run(sync())
        assert manager._client.sync_pull.await_count == 2
        ((severity, _title, text, _times),) = Reports.of(manager).reports()
        assert severity == INFORMATION
        assert outcome(text) == "Synced with 2 device(s)."

    def test_the_group_of_the_question_is_synced_with_whatever_is_selected_then(
        self, run, manager, world
    ):
        async def sync():
            syncing = asyncio.ensure_future(called(manager._on_sync_group))
            box = await a_question()
            manager._selected_group_id = world.another_group().id
            box.button(YES).click()
            await syncing

        run(sync())
        assert manager._client.sync_pull.await_count == 2
        ((_severity, _title, text, _times),) = Reports.of(manager).reports()
        assert text == "Group 'Work':\nSynced with 2 device(s)."


class Window(QWidget):
    """What the main window's sync and save routines use, and no more."""

    _async_sync_group = MainWindow._async_sync_group
    _async_sync_all_trusted = MainWindow._async_sync_all_trusted
    _group_devices_online = MainWindow._group_devices_online
    _trusted_devices_online = MainWindow._trusted_devices_online
    _do_bulk_sync = MainWindow._do_bulk_sync
    _save_database = MainWindow._save_database
    _saved_again = MainWindow._saved_again

    def __init__(self, storage):
        super().__init__()
        self._storage = storage
        self._approvals = DeviceApprovals(storage)
        self._database = Database()
        self._config_manager = SimpleNamespace(db_file="test.db")
        self._bulk_sync_in_flight = False
        self._not_saved = None
        self.status_bar_widget = StatusBarWidget()
        self._refresh_ui = MagicMock()


@pytest.fixture
def main(qtbot, world):
    window = Window(world.storage)
    qtbot.addWidget(window)
    qtbot.addWidget(window.status_bar_widget)
    with patch.object(main_window, "get_discovery_service", return_value=world.discovery):
        yield window


def started(window, world, way):
    if way == "group":
        return asyncio.ensure_future(window._async_sync_group(world.group.id))
    return asyncio.ensure_future(window._async_sync_all_trusted())


class TestABulkSyncFromTheMenu:
    @pytest.mark.parametrize("way", ["group", "all trusted"])
    def test_syncs_with_the_devices_of_the_question(self, run, main, world, way):
        main._do_bulk_sync = AsyncMock()

        async def sync():
            syncing = started(main, world, way)
            box = await a_question()
            assert box.parent() is main
            assert "Laptop" in box.text() and "Desktop" in box.text()
            box.button(YES).click()
            await syncing

        run(sync())
        (devices, _name), options = main._do_bulk_sync.await_args
        assert {device.name for device in devices} == {"Laptop", "Desktop"}
        assert options == {"left_out": ""}

    @pytest.mark.parametrize("way", ["group", "all trusted"])
    def test_no_is_no_sync(self, run, main, world, way):
        main._do_bulk_sync = AsyncMock()

        async def sync():
            syncing = started(main, world, way)
            (await a_question()).button(NO).click()
            await syncing

        run(sync())
        main._do_bulk_sync.assert_not_awaited()
        assert main._bulk_sync_in_flight is False

    @pytest.mark.parametrize(
        ("way", "change", "left_out"),
        [
            ("all trusted", "blocked", "1 left out: no longer online or trusted."),
            ("all trusted", "offline", "1 left out: no longer online or trusted."),
            ("all trusted", "removed", "1 left out: no longer online or trusted."),
            ("group", "offline", "1 left out: no longer online or in the group."),
            ("group", "out of the group", "1 left out: no longer online or in the group."),
            ("group", "no group", "2 left out: no longer online or in the group."),
        ],
    )
    def test_a_device_that_changed_while_the_question_was_open_is_left_out(
        self, run, main, world, way, change, left_out
    ):
        main._do_bulk_sync = AsyncMock()

        async def sync():
            syncing = started(main, world, way)
            box = await a_question()
            if change == "blocked":
                world.block(world.laptop)
            elif change == "offline":
                world.goes_offline(world.laptop)
            elif change == "removed":
                world.storage.delete_device(world.laptop.id)
            elif change == "out of the group":
                world.storage.remove_device_from_group(world.laptop.id, world.group.id)
            else:
                world.storage.delete_sync_group(world.group.id)
            box.button(YES).click()
            await syncing

        run(sync())
        (devices, _name), options = main._do_bulk_sync.await_args
        assert [device.name for device in devices] == ([] if change == "no group" else ["Desktop"])
        assert options == {"left_out": left_out}

    @pytest.mark.parametrize("first", ["group", "all trusted"])
    @pytest.mark.parametrize("second", ["group", "all trusted"])
    def test_a_second_one_is_not_started_before_the_first_is_over(
        self, run, main, world, first, second
    ):
        main._do_bulk_sync = AsyncMock()

        async def sync():
            syncing = started(main, world, first)
            box = await a_question()
            second_one = started(main, world, second)
            await asyncio.sleep(0.05)
            assert second_one.done()
            assert open_questions() == [box]
            box.button(NO).click()
            await syncing
            again = started(main, world, second)
            (await a_question()).button(NO).click()
            await again

        run(sync())
        main._do_bulk_sync.assert_not_awaited()

    @pytest.mark.parametrize("way", ["group", "all trusted"])
    def test_a_device_that_came_while_the_question_was_open_is_not_synced_with(
        self, run, main, world, way
    ):
        """Yes was said to the devices that the question named."""
        main._do_bulk_sync = AsyncMock()

        async def sync():
            syncing = started(main, world, way)
            box = await a_question()
            assert "Tablet" not in box.text()
            world.another_comes()
            box.button(YES).click()
            await syncing

        run(sync())
        (devices, _name), options = main._do_bulk_sync.await_args
        assert {device.name for device in devices} == {"Laptop", "Desktop"}
        assert options == {"left_out": ""}

    @pytest.mark.parametrize("way", ["group", "all trusted"])
    def test_one_that_fails_is_over_too(self, run, main, world, way):
        main._do_bulk_sync = AsyncMock(side_effect=RuntimeError("no queue"))

        async def sync():
            syncing = started(main, world, way)
            (await a_question()).button(YES).click()
            with pytest.raises(RuntimeError):
                await syncing

        run(sync())
        assert main._bulk_sync_in_flight is False

    @pytest.mark.parametrize(
        ("left_out", "severity", "text"),
        [
            ("", INFORMATION, "Successfully synced with 0 device(s)."),
            (
                "1 left out: no longer online or trusted.",
                WARNING,
                "Successfully synced with 0 device(s).\n1 left out: no longer online or trusted.",
            ),
        ],
    )
    def test_the_result_names_what_was_left_out(self, run, main, left_out, severity, text):
        main._save_database = MagicMock()
        run(main._do_bulk_sync([], "Syncing", left_out=left_out))
        assert Reports.of(main).reports() == [(severity, "Sync Complete", text, 1)]

    @pytest.mark.parametrize(
        ("left_out", "titles"),
        [
            ("", ["Not Approved Yet"]),
            ("1 left out: no longer online or trusted.", ["Not Approved Yet", "Sync Partial"]),
        ],
    )
    def test_a_device_that_refuses_has_a_message_of_its_own(
        self, run, main, world, left_out, titles
    ):
        """So that the message can say so once that device has approved."""
        main._save_database = MagicMock()
        refused = SyncResult(success=False, status=SyncStatus.REFUSED)
        main._sync_queue = SimpleNamespace(execute=AsyncMock(return_value=refused))
        run(main._do_bulk_sync([world.laptop], "Syncing", left_out=left_out))
        reports = Reports.of(main).reports()
        assert [(severity, title) for severity, title, _text, _times in reports] == [
            (WARNING, title) for title in titles
        ]
        assert "“Laptop” has not approved this computer yet" in reports[0][2]
        # Nothing is said to have been synced.
        assert not any("ynced with" in text for _severity, _title, text, _times in reports)
        main._approvals.synced_from(world.laptop.fingerprint)
        assert Reports.of(main).reports()[-1] == (
            INFORMATION,
            "Approved",
            "“Laptop” has approved this computer, and the two have synced.",
            1,
        )


class TestASaveThatFails:
    @pytest.fixture
    def failing(self, main):
        main._storage = MagicMock()
        main._storage.save_database.side_effect = OSError("disk full")
        return main

    def test_is_marked_in_the_status_bar_and_said_once(self, failing):
        bar = failing.status_bar_widget
        assert bar.not_saved_label.isHidden()

        assert failing._save_database() is False
        assert not bar.not_saved_label.isHidden()
        assert not bar._not_saved_separator.isHidden()
        assert bar.not_saved_label.text() == "Not saved"
        assert bar.not_saved_label.toolTip() == "Failed to save database: disk full"
        said = [(WARNING, "Save Error", "Failed to save database: disk full", 1)]
        assert Reports.of(failing).reports() == said

        # A run of failures: one message, and the mark says the last.
        failing._storage.save_database.side_effect = OSError("read-only")
        assert failing._save_database() is False
        assert Reports.of(failing).reports() == said
        assert bar.not_saved_label.toolTip() == "Failed to save database: read-only"

    def test_the_mark_stays_when_the_message_is_closed(self, failing):
        failing._save_database()
        Reports.of(failing).accept()
        assert not failing.status_bar_widget.not_saved_label.isHidden()
        failing._save_database()
        assert not Reports.of(failing).isVisible()

    def test_a_later_save_takes_the_mark_away_and_adds_to_the_message(self, failing):
        failing._save_database()
        failing._storage.save_database.side_effect = None
        assert failing._save_database() is True
        bar = failing.status_bar_widget
        assert bar.not_saved_label.isHidden()
        assert bar._not_saved_separator.isHidden()
        assert bar.not_saved_label.toolTip() == ""
        box = Reports.of(failing)
        assert box.isVisible()
        assert box.reports() == [
            (WARNING, "Save Error", "Failed to save database: disk full", 1),
            (INFORMATION, "Saved Again", "The database is saved again.", 1),
        ]

    def test_a_later_save_does_not_open_a_message_that_was_closed(self, failing):
        failing._save_database()
        Reports.of(failing).accept()
        failing._storage.save_database.side_effect = None
        failing._save_database()
        assert not Reports.of(failing).isVisible()
        assert failing.status_bar_widget.not_saved_label.isHidden()
        assert failing.status_bar_widget._message_label.text() == "The database is saved again."

    def test_the_next_run_of_failures_is_said_again(self, failing):
        failing._save_database()
        Reports.of(failing).accept()
        failing._storage.save_database.side_effect = None
        failing._save_database()
        failing._storage.save_database.side_effect = OSError("disk full")
        failing._save_database()
        assert Reports.of(failing).reports() == [
            (WARNING, "Save Error", "Failed to save database: disk full", 1)
        ]

    def test_a_save_that_succeeds_says_nothing(self, main):
        main._storage = MagicMock()
        assert main._save_database() is True
        assert Reports.of(main).reports() == []
        assert main.status_bar_widget._message_label.text() == ""

    def test_the_caller_may_say_it_instead(self, failing):
        assert failing._save_database(report=False) is False
        assert Reports.of(failing).reports() == []
        assert not failing.status_bar_widget.not_saved_label.isHidden()
        assert failing._not_saved == "Failed to save database: disk full"

    @pytest.mark.parametrize("saved", [True, False])
    def test_on_quitting_it_is_said_and_waited_for(self, saved):
        """A message that is not waited for would go with the application."""
        window = MagicMock()
        window._force_quit = True
        window._not_saved = None if saved else "Failed to save database: disk full"
        window._save_database.return_value = saved
        with (
            patch.object(main_window.asyncio, "ensure_future"),
            patch.object(main_window.QMessageBox, "warning") as waited_for,
        ):
            MainWindow.closeEvent(window, MagicMock())
        window._save_database.assert_called_once_with(report=False)
        if saved:
            waited_for.assert_not_called()
        else:
            waited_for.assert_called_once_with(
                window, window.tr("Save Error"), "Failed to save database: disk full"
            )


class TestTheSyncDialog:
    @pytest.fixture
    def dialog(self, window, world):
        dialog = SyncDialog(
            window, "pull", Database(), DeviceApprovals(world.storage), world.storage
        )
        dialog.host_edit.setText("192.0.2.7")
        dialog.port_spin.setValue(5364)
        # At the address is a device that was approved.
        dialog._client.identify = AsyncMock(return_value=world.laptop.fingerprint)
        return dialog

    @pytest.mark.parametrize("operation", ["pull", "push"])
    def test_a_sync_that_worked_is_reported_by_the_window_that_stays(
        self, run, window, dialog, operation
    ):
        dialog._operation = operation
        dialog._client.sync_pull = AsyncMock(return_value=(True, b"12345"))
        dialog._client.sync_push = AsyncMock(return_value=True)
        run(called(dialog._on_sync))
        assert dialog.result() == QDialog.DialogCode.Accepted
        ((severity, title, text, _times),) = Reports.of(window).reports()
        assert (severity, title) == (INFORMATION, "Sync Complete")
        assert text.startswith(f"Successfully {operation}ed ")
        assert Reports.of(window).isVisible()
        assert not [child for child in dialog.children() if isinstance(child, Reports)]

    @pytest.mark.parametrize("operation", ["pull", "push"])
    def test_a_sync_that_did_not_work_is_reported_by_the_dialog(
        self, run, window, dialog, operation
    ):
        dialog._operation = operation
        dialog._client.sync_pull = AsyncMock(return_value=(False, b""))
        dialog._client.sync_push = AsyncMock(return_value=False)
        run(called(dialog._on_sync))
        assert dialog.result() != QDialog.DialogCode.Accepted
        ((severity, title, _text, _times),) = Reports.of(dialog).reports()
        assert (severity, title) == (WARNING, "Sync Failed")
        assert Reports.of(window).reports() == []


# --------------------------------------------------------------------------
# No coroutine waits for a dialog
# --------------------------------------------------------------------------

STATIC = {
    "about",
    "aboutQt",
    "critical",
    "getColor",
    "getDouble",
    "getExistingDirectory",
    "getFont",
    "getInt",
    "getItem",
    "getMultiLineText",
    "getOpenFileName",
    "getOpenFileNames",
    "getSaveFileName",
    "getText",
    "information",
    "question",
    "warning",
}
DIALOGS = {"QMessageBox", "QInputDialog", "QFileDialog", "QColorDialog", "QFontDialog"}
# The functions of gui/dropdowns.py that wait for a dialog.
DROPDOWNS = {"choose_item", "choose_save_path", "run"}


def own_nodes(function):
    """The nodes of a function, without those of the functions in it: a
    function made inside a coroutine is called later, from outside it."""
    stack = list(function.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def waited_for(node):
    """The dialog a call waits for in an event loop of its own, if any."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return None
    of = node.func.value
    name = of.id if isinstance(of, ast.Name) else of.attr if isinstance(of, ast.Attribute) else "?"
    if node.func.attr in STATIC and name in DIALOGS:
        return f"{name}.{node.func.attr}"
    if node.func.attr in DROPDOWNS and name == "dropdowns":
        return f"{name}.{node.func.attr}"
    if node.func.attr == "exec":
        return f"{name}.exec"
    return None


def dialogs_waited_for_in_coroutines(sources):
    """Each dialog a coroutine waits for, with the way to it.

    Looked at: the coroutine itself, the plain functions of its file
    that it calls, by name, and those they call; and, in any file, the
    plain functions connected to a signal that one of these emits.
    """
    functions = {}
    handlers = {}
    for file, source in sources.items():
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions.setdefault(node.name, []).append((file, node))
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "connect"
                and isinstance(node.func.value, ast.Attribute)
                and node.args
                and isinstance(node.args[0], ast.Attribute)
            ):
                handlers.setdefault(node.func.value.attr, set()).add(node.args[0].attr)

    def called_by(file, function):
        for node in own_nodes(function):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name):
                names, anywhere = {node.func.id}, False
            elif not isinstance(node.func, ast.Attribute):
                continue
            elif node.func.attr == "emit" and isinstance(node.func.value, ast.Attribute):
                names, anywhere = handlers.get(node.func.value.attr, set()), True
            else:
                names, anywhere = {node.func.attr}, False
            for name in names:
                for other_file, other in functions.get(name, []):
                    plain = isinstance(other, ast.FunctionDef)
                    if plain and (anywhere or other_file == file):
                        yield other_file, other

    found = set()
    for candidates in functions.values():
        for file, coroutine in candidates:
            if not isinstance(coroutine, ast.AsyncFunctionDef):
                continue
            seen = set()
            stack = [(file, coroutine, f"{file}: {coroutine.name}")]
            while stack:
                at_file, function, way = stack.pop()
                for node in own_nodes(function):
                    dialog = waited_for(node)
                    if dialog:
                        found.add(f"{way}: {dialog}")
                for other_file, other in called_by(at_file, function):
                    if (other_file, other.name) not in seen:
                        seen.add((other_file, other.name))
                        stack.append((other_file, other, f"{way} -> {other.name}"))
    return sorted(found)


class TestNoCoroutineWaitsForADialog:
    def test_in_the_application(self):
        root = Path(pytodo_qt.__file__).parent
        sources = {
            str(path.relative_to(root)): path.read_text(encoding="utf-8")
            for path in sorted(root.rglob("*.py"))
        }
        assert len(sources) > 50
        assert dialogs_waited_for_in_coroutines(sources) == []

    @pytest.mark.parametrize(
        ("source", "found"),
        [
            (
                "async def sync(self):\n    QMessageBox.information(self, 'a', 'b')\n",
                ["a.py: sync: QMessageBox.information"],
            ),
            (
                "async def sync(self):\n    if QMessageBox.question(self, 'a', 'b'):\n        pass\n",
                ["a.py: sync: QMessageBox.question"],
            ),
            (
                "async def sync(self):\n    name, ok = QInputDialog.getText(self, 'a', 'b')\n",
                ["a.py: sync: QInputDialog.getText"],
            ),
            (
                "async def sync(self):\n    name, ok = dropdowns.choose_item(self, 'a', 'b', [])\n",
                ["a.py: sync: dropdowns.choose_item"],
            ),
            (
                "async def sync(self):\n    path = dropdowns.choose_save_path(self, 'a', 'b', 'c')\n",
                ["a.py: sync: dropdowns.choose_save_path"],
            ),
            (
                "async def sync(self):\n    dropdowns.run(dialog)\n",
                ["a.py: sync: dropdowns.run"],
            ),
            (
                "async def sync(self):\n    box = QMessageBox(self)\n    box.exec()\n",
                ["a.py: sync: box.exec"],
            ),
            (
                "async def sync(self):\n    self.menu.exec(position)\n",
                ["a.py: sync: menu.exec"],
            ),
            (
                "async def sync(self):\n    self.save()\n"
                "def save(self):\n    self.tell()\n"
                "def tell(self):\n    QMessageBox.warning(self, 'a', 'b')\n",
                ["a.py: sync -> save -> tell: QMessageBox.warning"],
            ),
            (
                "async def sync(self):\n    self.finished.emit(1)\n"
                "def setup(self):\n    queue.finished.connect(self.on_finished)\n"
                "def on_finished(self, n):\n    QMessageBox.critical(self, 'a', 'b')\n",
                ["a.py: sync -> on_finished: QMessageBox.critical"],
            ),
            # Called later, from outside the coroutine.
            (
                "async def sync(self):\n"
                "    def tell():\n        QMessageBox.information(self, 'a', 'b')\n"
                "    QTimer.singleShot(0, tell)\n"
                "    QTimer.singleShot(0, lambda: self.box.exec())\n",
                [],
            ),
            # Not waited for, and not reached from a coroutine.
            (
                "async def sync(self):\n    messages.information(self, 'a', 'b')\n"
                "    await messages.question(self, 'a', 'b')\n    cursor.execute('x')\n"
                "def on_click(self):\n    QMessageBox.information(self, 'a', 'b')\n",
                [],
            ),
        ],
    )
    def test_the_check_finds_one(self, source, found):
        assert dialogs_waited_for_in_coroutines({"a.py": source}) == found

    def test_the_check_follows_a_signal_into_another_file(self):
        sources = {
            "queue.py": "async def process(self):\n    self.operation_completed.emit(1)\n",
            "window.py": (
                "def setup(self):\n"
                "    self._queue.operation_completed.connect(self._on_completed)\n"
                "def _on_completed(self, n):\n    QMessageBox.warning(self, 'a', 'b')\n"
            ),
        }
        assert dialogs_waited_for_in_coroutines(sources) == [
            "queue.py: process -> _on_completed: QMessageBox.warning"
        ]


# --------------------------------------------------------------------------
# Every report is made the same way
# --------------------------------------------------------------------------

# The messages that are waited for all the same, each with its reason.
WAITED_FOR = {
    ("__main__.py", "_handle_instance_conflict"): "before the application runs",
    ("__main__.py", "main"): "before the application runs",
    ("gui/main_window.py", "_load_database"): "while the application starts",
    ("gui/main_window.py", "closeEvent"): "it would go with the application",
    ("gui/main_window.py", "_on_add_todo"): "the dialog it announces opens once it is closed",
    ("gui/dialogs/device_manager.py", "_on_update_fingerprint"): "it asks, with two buttons",
}


def reports_waited_for(sources):
    """The functions that call `QMessageBox.information`, `warning` or
    `critical`, by file."""
    found = set()
    for file, source in sources.items():
        for function in ast.walk(ast.parse(source)):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in own_nodes(function):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"information", "warning", "critical"}
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "QMessageBox"
                ):
                    found.add((file, function.name))
    return found


class TestEveryReportIsMadeTheSameWay:
    def test_in_the_application(self):
        root = Path(pytodo_qt.__file__).parent
        sources = {
            path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted(root.rglob("*.py"))
        }
        assert reports_waited_for(sources) == set(WAITED_FOR)

    def test_the_check_finds_one(self):
        source = (
            "def on_click(self):\n    QMessageBox.warning(self, 'a', 'b')\n"
            "async def sync(self):\n"
            "    def later():\n        QMessageBox.critical(self, 'a', 'b')\n"
            "    messages.information(self, 'a', 'b')\n"
            "def ask(self):\n    return QMessageBox.question(self, 'a', 'b')\n"
        )
        assert reports_waited_for({"a.py": source}) == {("a.py", "on_click"), ("a.py", "later")}

    @pytest.mark.parametrize(
        ("merged", "report"),
        [
            ((2, 0, 0, set()), (INFORMATION, "Sync Complete", "Merged 2 items from remote.", 1)),
            (
                (0, 3, 0, set()),
                (
                    INFORMATION,
                    "Local Is Newer",
                    "No items merged - 3 local items are newer.\n"
                    "Push to update remote with your changes.",
                    1,
                ),
            ),
            ((0, 0, 5, set()), (INFORMATION, "Already In Sync", "Databases are identical.", 1)),
            (
                ValueError("not a database"),
                (WARNING, "Merge Error", "Failed to merge sync data: not a database", 1),
            ),
        ],
    )
    def test_what_a_pull_from_an_address_brought(self, main, merged, report):
        """After the sync dialog has closed, next to what that reported."""
        main._merge_sync_data_internal = MagicMock(
            side_effect=merged if isinstance(merged, Exception) else None,
            return_value=None if isinstance(merged, Exception) else MergeCounts(*merged),
        )
        main._record_unseen_changes = MagicMock()
        main._reconcile_board_columns = MagicMock()
        main._move_repeating_on = MagicMock()
        main._save_database = MagicMock()
        messages.information(main, "Sync Complete", "Successfully pulled 20 bytes from host:5364")
        MainWindow._merge_sync_data(main, b"{}", "Laptop")
        reports = Reports.of(main).reports()
        assert len(reports) == 2
        assert report in reports
