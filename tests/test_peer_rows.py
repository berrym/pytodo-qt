"""The table of the devices found on the network keeps what is selected
in it, in the Discovery tab of the Device Manager and in the Peer
Manager (#165)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QTableWidget, QTableWidgetItem

from pytodo_qt.core.database import DatabaseStorage
from pytodo_qt.core.models import create_device
from pytodo_qt.gui import peer_rows
from pytodo_qt.gui.dialogs.device_manager import DeviceManagerDialog
from pytodo_qt.gui.dialogs.peer_manager import PeerManagerDialog

HERE = "aa:" * 8


def fingerprint_of(number: int) -> str:
    return f"{number:02x}:" * 8


class Network:
    """The devices on the network, kept by name as the discovery service
    keeps them."""

    def __init__(self) -> None:
        self.peers: dict[str, SimpleNamespace] = {}

    def add(self, name, fingerprint, *, local=False, address="192.168.1.5"):
        peer = SimpleNamespace(
            name=name,
            hostname=name,
            display_name=f"{name} (this device)" if local else name,
            address=address,
            port=5364,
            fingerprint=fingerprint,
            is_local=local,
            protocol_version=2,
        )
        self.peers[name] = peer
        return peer

    def leave(self, name) -> None:
        del self.peers[name]

    def get_peers(self):
        return list(self.peers.values())

    def get_peer(self, name):
        return self.peers.get(name)


@pytest.fixture
def storage(tmp_path):
    storage = DatabaseStorage(tmp_path / "test.db")
    storage.open()
    yield storage
    storage.close()


@pytest.fixture
def network(monkeypatch):
    """This computer and thirty other devices."""
    network = Network()
    network.add("Mac", HERE, local=True)
    for number in range(1, 31):
        network.add(f"Device {number:02}", fingerprint_of(number))
    for module in ("device_manager", "peer_manager"):
        monkeypatch.setattr(
            f"pytodo_qt.gui.dialogs.{module}.get_discovery_service", lambda: network
        )
    return network


@pytest.fixture(params=["the Discovery tab", "the Peer Manager"])
def shown(request, qtbot, network, storage):
    """One of the two dialogs on screen, and its table of devices."""
    if request.param == "the Discovery tab":
        dialog = DeviceManagerDialog(None, None, storage)
        dialog._tabs.setCurrentIndex(2)
        buttons = [dialog.add_to_devices_btn, dialog.peer_ping_btn, dialog.peer_sync_btn]
        ping, sync = dialog._on_ping, dialog._on_peer_sync
    else:
        dialog = PeerManagerDialog(None, None, storage)
        buttons = [dialog.ping_btn, dialog.sync_btn]
        ping, sync = dialog._on_ping, dialog._on_sync
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitExposed(dialog)

    pinged = []

    async def reached(address, port, fingerprint=None):
        pinged.append((address, fingerprint))
        return True, 1.0

    dialog._client.ping = reached
    return SimpleNamespace(
        dialog=dialog,
        table=dialog.peer_table,
        buttons=buttons,
        # What the timer does every five seconds.
        refresh=dialog._refresh_timer.timeout.emit,
        ping=ping,
        sync=sync,
        pinged=pinged,
        is_device_manager=request.param == "the Discovery tab",
    )


def row_of(table: QTableWidget, name: str) -> int:
    return next(row for row in range(table.rowCount()) if table.item(row, 0).text() == name)


def select(table: QTableWidget, name: str) -> None:
    table.selectRow(row_of(table, name))


def selected_names(table: QTableWidget) -> list[str]:
    return [table.item(index.row(), 0).text() for index in table.selectionModel().selectedRows()]


def enabled(shown) -> list[bool]:
    return [button.isEnabled() for button in shown.buttons]


async def finished(slot):
    """Run a coroutine slot to its end: called by itself, it only starts."""
    await slot.__wrapped__(slot.__self__)


class TestARefresh:
    """The table is filled again every five seconds."""

    def test_the_timer_fills_the_table_again_every_five_seconds(self, shown, network):
        timer = shown.dialog._refresh_timer
        assert timer.isActive() and timer.interval() == 5000
        network.add("Newcomer", fingerprint_of(99))
        shown.refresh()
        assert row_of(shown.table, "Newcomer") == 31

    def test_the_selected_device_stays_selected(self, shown):
        select(shown.table, "Device 25")
        shown.refresh()
        assert selected_names(shown.table) == ["Device 25"]

    def test_through_many_refreshes(self, shown):
        select(shown.table, "Device 25")
        for _ in range(5):
            shown.refresh()
        assert selected_names(shown.table) == ["Device 25"]

    def test_the_buttons_stay_as_they_are(self, shown):
        select(shown.table, "Device 25")
        assert all(enabled(shown))
        shown.refresh()
        assert all(enabled(shown))

    def test_the_arrow_keys_go_on_from_the_same_row(self, shown):
        select(shown.table, "Device 25")
        shown.refresh()
        assert shown.table.currentRow() == row_of(shown.table, "Device 25")

    def test_the_table_does_not_say_that_the_selection_changed(self, shown):
        told = []
        shown.table.itemSelectionChanged.connect(lambda: told.append(1))
        select(shown.table, "Device 25")
        told.clear()
        shown.refresh()
        assert told == []

    def test_with_nothing_selected_nothing_is_selected(self, shown):
        shown.refresh()
        assert selected_names(shown.table) == []
        assert not any(enabled(shown))

    def test_the_table_stays_scrolled_to_where_it_was(self, shown):
        """Selecting a row scrolls to it: the refresh must not bring the
        selected row back into view against the person."""
        bar = shown.table.verticalScrollBar()
        assert bar.maximum() > 0
        select(shown.table, "Device 25")
        bar.setValue(0)
        shown.refresh()
        assert bar.value() == 0
        assert selected_names(shown.table) == ["Device 25"]

    def test_scrolled_down_it_stays_scrolled_down(self, shown):
        bar = shown.table.verticalScrollBar()
        select(shown.table, "Device 02")
        bar.setValue(bar.maximum())
        at = bar.value()
        shown.refresh()
        assert bar.value() == at > 0

    def test_this_computer_is_shown_as_this_device_and_stays_selected(self, shown, network):
        select(shown.table, "Mac (this device)")
        shown.refresh()
        assert selected_names(shown.table) == ["Mac (this device)"]
        assert shown.dialog._get_selected_peer() is network.peers["Mac"]

    def test_no_cell_can_be_edited(self, shown):
        for column in range(shown.table.columnCount()):
            assert not shown.table.item(3, column).flags() & Qt.ItemFlag.ItemIsEditable


class TestTheNetworkChanges:
    """Devices come and go between two refreshes."""

    def test_the_selection_follows_the_device_to_another_row(self, shown, network):
        select(shown.table, "Device 25")
        before = row_of(shown.table, "Device 25")
        network.leave("Device 03")
        network.leave("Device 10")
        shown.refresh()
        assert row_of(shown.table, "Device 25") == before - 2
        assert selected_names(shown.table) == ["Device 25"]
        assert shown.dialog._get_selected_peer() is network.peers["Device 25"]

    def test_a_device_that_left_and_came_back_is_still_selected(self, shown, network):
        select(shown.table, "Device 03")
        network.leave("Device 03")
        network.add("Device 03", fingerprint_of(3))
        shown.refresh()
        assert row_of(shown.table, "Device 03") == shown.table.rowCount() - 1
        assert selected_names(shown.table) == ["Device 03"]

    def test_a_device_that_is_gone_leaves_nothing_selected(self, shown, network):
        select(shown.table, "Device 25")
        network.leave("Device 25")
        shown.refresh()
        assert selected_names(shown.table) == []
        assert shown.table.currentRow() == -1
        assert not any(enabled(shown))

    def test_the_last_device_gone_leaves_an_empty_table(self, shown, network):
        select(shown.table, "Device 25")
        network.peers.clear()
        shown.refresh()
        assert shown.table.rowCount() == 0
        assert not any(enabled(shown))

    def test_another_device_under_the_same_name_is_not_selected(self, shown, network):
        select(shown.table, "Device 25")
        network.add("Device 25", fingerprint_of(99), address="192.168.1.99")
        shown.refresh()
        assert selected_names(shown.table) == []
        assert not any(enabled(shown))
        row = row_of(shown.table, "Device 25")
        assert shown.table.item(row, 1).text() == "192.168.1.99"

    def test_a_device_with_a_new_key_is_selected_once_it_is_clicked(self, shown, network):
        select(shown.table, "Device 25")
        new = network.add("Device 25", fingerprint_of(99))
        shown.refresh()
        select(shown.table, "Device 25")
        shown.refresh()
        assert selected_names(shown.table) == ["Device 25"]
        assert shown.dialog._get_selected_peer() is new

    def test_one_device_under_two_names_keeps_the_row_that_was_selected(self, shown, network):
        network.add("Device 25 (2)", fingerprint_of(25))
        shown.refresh()
        select(shown.table, "Device 25 (2)")
        shown.refresh()
        assert selected_names(shown.table) == ["Device 25 (2)"]

    def test_devices_without_a_key_are_told_apart_by_name(self, shown, network):
        network.add("Nameless one", "")
        network.add("Nameless two", "")
        shown.refresh()
        select(shown.table, "Nameless two")
        shown.refresh()
        assert selected_names(shown.table) == ["Nameless two"]
        network.leave("Nameless two")
        shown.refresh()
        assert selected_names(shown.table) == []

    def test_a_device_named_like_the_mark_of_this_computer_is_itself(self, shown, network):
        """The name was once read back from the cell and the mark cut off."""
        other = network.add("Den (this device)", fingerprint_of(77))
        shown.refresh()
        select(shown.table, "Den (this device)")
        assert shown.dialog._get_selected_peer() is other


class TestARowWhoseDeviceIsGone:
    """Up to five seconds pass before the table shows that a device left,
    or that another one took its name."""

    def test_it_stands_for_no_device(self, shown, network):
        select(shown.table, "Device 03")
        network.add("Device 03", fingerprint_of(99), address="192.168.1.99")
        assert shown.dialog._get_selected_peer() is None

    def test_one_that_left_stands_for_no_device(self, shown, network):
        select(shown.table, "Device 03")
        network.leave("Device 03")
        assert shown.dialog._get_selected_peer() is None

    @pytest.mark.asyncio
    async def test_ping_reaches_no_other_device_and_the_table_is_filled_again(self, shown, network):
        select(shown.table, "Device 03")
        network.add("Device 03", fingerprint_of(99), address="192.168.1.99")
        await finished(shown.ping)
        assert shown.pinged == []
        row = row_of(shown.table, "Device 03")
        assert shown.table.item(row, 1).text() == "192.168.1.99"
        assert selected_names(shown.table) == []
        assert not any(enabled(shown))

    @pytest.mark.asyncio
    async def test_sync_reaches_no_other_device_and_the_table_is_filled_again(self, shown, network):
        asked = []

        async def confirm(*args):
            asked.append(args)
            return False

        assert shown.dialog._approvals is not None
        shown.dialog._approvals.confirm = confirm
        select(shown.table, "Device 03")
        network.add("Device 03", fingerprint_of(99), address="192.168.1.99")
        await finished(shown.sync)
        assert asked == []
        assert selected_names(shown.table) == []
        assert shown.table.item(row_of(shown.table, "Device 03"), 1).text() == "192.168.1.99"

    @pytest.mark.asyncio
    async def test_ping_goes_to_the_device_of_the_row(self, shown):
        select(shown.table, "Device 03")
        await finished(shown.ping)
        assert shown.pinged == [("192.168.1.5", fingerprint_of(3))]

    def test_clicking_such_a_row_enables_nothing(self, shown, network):
        network.add("Device 03", fingerprint_of(99))
        select(shown.table, "Device 03")
        assert not any(enabled(shown))


class TestTheDiscoveryTab:
    """What only the Device Manager has: "Add to Devices" and "Known"."""

    @pytest.fixture
    def dialog(self, qtbot, network, storage):
        dialog = DeviceManagerDialog(None, None, storage)
        qtbot.addWidget(dialog)
        return dialog

    def test_a_device_that_became_known_can_no_longer_be_added(self, dialog, storage):
        select(dialog.peer_table, "Device 03")
        assert dialog.add_to_devices_btn.isEnabled()
        device = create_device(fingerprint_of(3), "Device 03")
        device.trust_level, device.approved = "normal", True
        storage.save_device(device)
        dialog._refresh_timer.timeout.emit()
        row = row_of(dialog.peer_table, "Device 03")
        assert dialog.peer_table.item(row, 4).text() == "Yes"
        assert selected_names(dialog.peer_table) == ["Device 03"]
        assert not dialog.add_to_devices_btn.isEnabled()
        assert dialog.peer_ping_btn.isEnabled() and dialog.peer_sync_btn.isEnabled()

    def test_this_computer_can_be_selected_and_nothing_done_with_it(self, dialog):
        select(dialog.peer_table, "Mac (this device)")
        dialog._refresh_timer.timeout.emit()
        assert selected_names(dialog.peer_table) == ["Mac (this device)"]
        buttons = [dialog.add_to_devices_btn, dialog.peer_ping_btn, dialog.peer_sync_btn]
        assert not any(button.isEnabled() for button in buttons)

    def test_adding_from_a_row_whose_device_is_gone_fills_the_table_again(
        self, dialog, network, monkeypatch
    ):
        offered = []

        def picked(_parent, _title, _label, names, **_):
            offered.append(list(names))
            return "", False

        monkeypatch.setattr("pytodo_qt.gui.dialogs.device_manager.QInputDialog.getItem", picked)
        approved = []
        monkeypatch.setattr(dialog, "_approve_peer", approved.append)
        select(dialog.peer_table, "Device 03")
        network.leave("Device 03")
        dialog._on_add_to_devices()
        assert approved == []
        assert selected_names(dialog.peer_table) == []
        assert dialog.peer_table.rowCount() == 30
        # The devices that are there are offered instead.
        assert len(offered) == 1 and len(offered[0]) == 29

    def test_the_refresh_button_keeps_the_selection_too(self, dialog):
        select(dialog.peer_table, "Device 03")
        dialog._refresh_peers()
        assert selected_names(dialog.peer_table) == ["Device 03"]

    def test_the_other_tabs_keep_their_selection_as_before(self, dialog, storage):
        device = create_device(fingerprint_of(3), "Device 03")
        device.trust_level, device.approved = "normal", True
        storage.save_device(device)
        dialog._refresh_all()
        dialog.device_table.selectRow(0)
        dialog.group_table.selectRow(0)
        select(dialog.peer_table, "Device 03")
        dialog._refresh_all()
        assert len(dialog.device_table.selectionModel().selectedRows()) == 1
        assert len(dialog.group_table.selectionModel().selectedRows()) == 1
        assert selected_names(dialog.peer_table) == ["Device 03"]


class TestTheRows:
    """The helper by itself."""

    @pytest.fixture
    def table(self, qtbot):
        table = QTableWidget()
        table.setColumnCount(2)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        qtbot.addWidget(table)
        return table

    @staticmethod
    def cells(peer):
        return [QTableWidgetItem(peer.display_name), QTableWidgetItem(peer.address)]

    def test_a_row_is_kept_by_name_and_key(self):
        peer = SimpleNamespace(name="Laptop", fingerprint="ab:cd")
        assert peer_rows.key_of(peer) == ("Laptop", "ab:cd")

    def test_an_empty_table_has_no_selected_key(self, table):
        assert peer_rows.selected_key(table) is None

    def test_each_device_gets_a_row_of_its_cells(self, table):
        network = Network()
        network.add("Laptop", "ab:cd", address="10.0.0.2")
        network.add("Desk", "ef:01", address="10.0.0.3")
        peer_rows.fill(table, network.get_peers(), self.cells)
        shown = [(table.item(row, 0).text(), table.item(row, 1).text()) for row in range(2)]
        assert shown == [("Laptop", "10.0.0.2"), ("Desk", "10.0.0.3")]
        assert peer_rows.selected_key(table) is None

    def test_the_selected_row_gives_its_key_and_its_device(self, table):
        network = Network()
        network.add("Laptop", "ab:cd")
        desk = network.add("Desk", "ef:01")
        peer_rows.fill(table, network.get_peers(), self.cells)
        table.selectRow(1)
        assert peer_rows.selected_key(table) == ("Desk", "ef:01")
        assert peer_rows.selected(table, network) is desk

    def test_a_table_filled_with_fewer_devices_has_no_rows_left_over(self, table):
        network = Network()
        network.add("Laptop", "ab:cd")
        network.add("Desk", "ef:01")
        peer_rows.fill(table, network.get_peers(), self.cells)
        network.leave("Laptop")
        peer_rows.fill(table, network.get_peers(), self.cells)
        assert table.rowCount() == 1 and table.item(0, 0).text() == "Desk"
