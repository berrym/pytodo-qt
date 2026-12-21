"""peer_rows.py

The rows of a table of the devices found on the network.

Two dialogs show such a table and fill it again every few seconds: the
Discovery tab of the Device Manager and the Peer Manager. A row stands
for one device: the one that had this name and this key when the table
was filled. The name alone is not enough, since another device, or the
same one with a new key, can take a name over; the key alone is not
either, since one device can be announced under two names.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import QTableWidget, QTableWidgetItem

from ..net.discovery import DiscoveredPeer, DiscoveryService

# The name a device is announced under, and the fingerprint of its key.
Key = tuple[str, str]


def key_of(peer: DiscoveredPeer) -> Key:
    """What a row is kept by."""
    return (peer.name, peer.fingerprint)


def selected_key(table: QTableWidget) -> Key | None:
    """The key of the selected row, if a row is selected."""
    selection = table.selectionModel()
    rows = selection.selectedRows() if selection is not None else []
    if not rows:
        return None
    item = table.item(rows[0].row(), 0)
    key = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
    return (key[0], key[1]) if key else None


def selected(table: QTableWidget, discovery: DiscoveryService) -> DiscoveredPeer | None:
    """The device of the selected row, while it is still on the network.

    None as well when the name is now that of another device: the row
    shows the one that was there when the table was filled, and what is
    done with a row must not reach a device the row does not show.
    """
    key = selected_key(table)
    if key is None:
        return None
    peer = discovery.get_peer(key[0])
    return peer if peer is not None and key_of(peer) == key else None


def fill(
    table: QTableWidget,
    peers: Iterable[DiscoveredPeer],
    cells: Callable[[DiscoveredPeer], Sequence[QTableWidgetItem]],
) -> None:
    """Empty the table and give each device a row of the cells made for it.

    The device that was selected stays selected, in whichever row it is
    now, and the table stays scrolled to where it was. A device that is
    gone leaves nothing selected: no other row takes its place.

    The table does not say that its selection changed. The caller looks
    at the selection afterward, once.
    """
    keep = selected_key(table)
    bars = (table.horizontalScrollBar(), table.verticalScrollBar())
    scrolled = [bar.value() if bar is not None else 0 for bar in bars]

    blocker = QSignalBlocker(table)
    table.setRowCount(0)
    kept = None
    for peer in peers:
        row = table.rowCount()
        table.insertRow(row)
        for column, item in enumerate(cells(peer)):
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if column == 0:
                item.setData(Qt.ItemDataRole.UserRole, key_of(peer))
            table.setItem(row, column, item)
        if key_of(peer) == keep:
            kept = row
    if kept is not None:
        # Only once every row is there. Selecting a row scrolls to it, and
        # how far the table can be scrolled is worked out from the rows it
        # has at that moment: with a few of them, the place to scroll back
        # to would be out of reach.
        table.selectRow(kept)
    blocker.unblock()

    # The person did not ask to be brought back to the selected row.
    for bar, value in zip(bars, scrolled, strict=True):
        if bar is not None:
            bar.setValue(value)
