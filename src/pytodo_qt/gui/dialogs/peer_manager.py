"""peer_manager.py

Dialog for managing discovered peers and connections.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)
from qasync import asyncSlot

from ...core.database import DatabaseStorage
from ...core.list_sharing import MergeCounts, data_for_device, merge_from_device
from ...core.logger import Logger
from ...core.models import Database
from ...net.client import AsyncClient
from ...net.discovery import DiscoveredPeer, get_discovery_service
from .. import counted, messages
from ..device_approvals import DeviceApprovals

if TYPE_CHECKING:
    pass


logger = Logger(__name__)


class PeerManagerDialog(QDialog):
    """Dialog for managing discovered peers and connections."""

    # Signal emitted when sync data is received (data bytes)
    sync_data_received = pyqtSignal(bytes)

    def __init__(
        self,
        parent=None,
        database: Database | None = None,
        storage: DatabaseStorage | None = None,
        approvals: DeviceApprovals | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(self.tr("Peer Manager"))
        self.setAccessibleName(self.tr("Peer Manager"))
        self.setMinimumWidth(600)
        self.setMinimumHeight(400)

        self._discovery = get_discovery_service()
        if approvals is None and storage is not None:
            approvals = DeviceApprovals(storage, self)
        self._approvals = approvals
        self._client = AsyncClient(self, may_sync=approvals.may_sync if approvals else None)
        self._database = database
        self._storage = storage
        self._setup_ui()
        self._refresh_peers()

        # Auto-refresh timer
        self._refresh_timer = QTimer(self)
        self._refresh_timer.timeout.connect(self._refresh_peers)
        self._refresh_timer.start(5000)  # Refresh every 5 seconds

    def _setup_ui(self) -> None:
        """Set up the dialog UI."""
        layout = QVBoxLayout(self)

        # Discovered peers section
        peers_group = QGroupBox(self.tr("Discovered Peers"))
        peers_layout = QVBoxLayout(peers_group)

        # Peer table
        self.peer_table = QTableWidget()
        self.peer_table.setColumnCount(5)
        self.peer_table.setHorizontalHeaderLabels(
            [
                self.tr("Name"),
                self.tr("Address"),
                self.tr("Port"),
                self.tr("Version"),
                self.tr("Fingerprint"),
            ]
        )
        peer_header = self.peer_table.horizontalHeader()
        assert peer_header is not None
        peer_header.setStretchLastSection(True)
        peer_header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.peer_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.peer_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        peers_layout.addWidget(self.peer_table)

        # Peer action buttons
        peer_btns = QHBoxLayout()

        self.ping_btn = QPushButton(self.tr("Ping"))
        self.ping_btn.clicked.connect(self._on_ping)
        self.ping_btn.setEnabled(False)
        peer_btns.addWidget(self.ping_btn)

        self.sync_btn = QPushButton(self.tr("Sync"))
        self.sync_btn.clicked.connect(self._on_sync)
        self.sync_btn.setEnabled(False)
        peer_btns.addWidget(self.sync_btn)

        refresh_btn = QPushButton(self.tr("Refresh"))
        refresh_btn.clicked.connect(self._refresh_peers)
        peer_btns.addWidget(refresh_btn)

        peer_btns.addStretch()
        peers_layout.addLayout(peer_btns)

        layout.addWidget(peers_group)

        # Manual connection section
        manual_group = QGroupBox(self.tr("Manual Connection"))
        manual_layout = QFormLayout(manual_group)

        self.manual_host_edit = QLineEdit()
        self.manual_host_edit.setPlaceholderText(self.tr("hostname or IP address"))
        manual_layout.addRow(self.tr("Host:"), self.manual_host_edit)

        self.manual_port_spin = QSpinBox()
        self.manual_port_spin.setRange(1024, 65535)
        self.manual_port_spin.setValue(5364)
        manual_layout.addRow(self.tr("Port:"), self.manual_port_spin)

        manual_btns = QHBoxLayout()
        manual_connect_btn = QPushButton(self.tr("Connect"))
        manual_connect_btn.clicked.connect(self._on_manual_connect)
        manual_btns.addWidget(manual_connect_btn)
        manual_btns.addStretch()
        manual_layout.addRow("", manual_btns)

        layout.addWidget(manual_group)

        # Status label
        self.status_label = QLabel()
        layout.addWidget(self.status_label)

        # Close button
        close_btn = QPushButton(self.tr("Close"))
        close_btn.clicked.connect(self.accept)
        layout.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)

        # Connect selection changed
        self.peer_table.itemSelectionChanged.connect(self._on_selection_changed)

    def _refresh_peers(self) -> None:
        """Refresh the peer list."""
        peers = self._discovery.get_peers()

        self.peer_table.setRowCount(0)

        for peer in peers:
            row = self.peer_table.rowCount()
            self.peer_table.insertRow(row)

            # Name
            name_item = QTableWidgetItem(peer.display_name)
            if peer.is_local:
                name_item.setForeground(QColor("gray"))
            self.peer_table.setItem(row, 0, name_item)

            # Address
            self.peer_table.setItem(row, 1, QTableWidgetItem(peer.address))

            # Port
            self.peer_table.setItem(row, 2, QTableWidgetItem(str(peer.port)))

            # Version
            self.peer_table.setItem(row, 3, QTableWidgetItem(f"v{peer.protocol_version}"))

            # Fingerprint (truncated)
            fp = peer.fingerprint[:20] + "..." if len(peer.fingerprint) > 20 else peer.fingerprint
            fp_item = QTableWidgetItem(fp)
            fp_item.setToolTip(peer.fingerprint)
            self.peer_table.setItem(row, 4, fp_item)

        self.status_label.setText(self.tr(f"Found {len(peers)} peer(s)"))

    def _get_selected_peer(self) -> DiscoveredPeer | None:
        """Get the currently selected peer."""
        sel = self.peer_table.selectionModel()
        assert sel is not None
        rows = sel.selectedRows()
        if not rows:
            return None

        row = rows[0].row()
        name_item = self.peer_table.item(row, 0)
        if name_item is None:
            return None

        # Find peer by name (strip "(this device)" suffix if present)
        name = name_item.text()
        if name.endswith(" (this device)"):
            name = name[:-14]

        return self._discovery.get_peer(name)

    def _on_selection_changed(self) -> None:
        """Handle selection change."""
        peer = self._get_selected_peer()
        enabled = peer is not None and not peer.is_local
        self.ping_btn.setEnabled(enabled)
        self.sync_btn.setEnabled(enabled)

    @asyncSlot()
    async def _on_ping(self) -> None:
        """Handle ping button click - test connectivity to peer."""
        logger.log.debug("Ping button clicked")
        peer = self._get_selected_peer()
        if peer is None:
            logger.log.debug("No peer selected")
            return

        logger.log.debug("Pinging peer: %s", peer.name)
        self._set_busy(True, f"Pinging {peer.name}...")

        try:
            logger.log.debug("Calling client.ping(%s, %d)", peer.address, peer.port)
            success, latency = await self._client.ping(
                peer.address, peer.port, fingerprint=peer.fingerprint
            )
            logger.log.debug("Ping returned: success=%s, latency=%s", success, latency)
            if success:
                messages.information(
                    self,
                    self.tr("Connection Successful"),
                    self.tr(
                        f"Connected to {peer.name}\n\n"
                        f"Address: {peer.address}:{peer.port}\n"
                        f"Latency: {latency:.1f}ms\n"
                        f"Fingerprint: {peer.fingerprint}"
                    ),
                )
            else:
                messages.warning(
                    self,
                    self.tr("Connection Failed"),
                    self.tr(f"Could not connect to {peer.name} at {peer.address}:{peer.port}"),
                )
        except Exception as e:
            logger.log.exception("Ping failed: %s", e)
            messages.critical(self, self.tr("Error"), self.tr(f"Connection failed: {e}"))
        finally:
            self._set_busy(False)

    @asyncSlot()
    async def _on_sync(self) -> None:
        """Handle sync button click - bidirectional sync with peer."""
        logger.log.debug("Sync button clicked")
        peer = self._get_selected_peer()
        if peer is None:
            logger.log.debug("No peer selected")
            return

        if self._approvals is None or not await self._approvals.confirm(
            self, peer.fingerprint, peer.name, f"{peer.address}:{peer.port}"
        ):
            return

        logger.log.debug("Syncing with peer: %s", peer.name)
        self._set_busy(True, f"Pulling from {peer.name}...")

        pull_success = False
        push_success = False
        counts = MergeCounts()
        push_data = b""

        try:
            # First, pull from peer
            logger.log.debug("Calling client.sync_pull(%s, %d)", peer.address, peer.port)
            pull_success, data = await self._client.sync_pull(
                peer.address, peer.port, fingerprint=peer.fingerprint
            )
            logger.log.debug(
                "Sync pull returned: success=%s, data_len=%d",
                pull_success,
                len(data) if data else 0,
            )

            if self._client.was_refused():
                self._approvals.show_refused(self, peer.name, peer.fingerprint)
                return
            if pull_success:
                counts = self._merge_sync_data(data, peer.fingerprint, peer.name)
                self.sync_data_received.emit(data)
            took = counted.taken(counts.merged, counts.lists, counts.sessions)

            # Then, push to peer
            if self._database is not None and self._storage is not None:
                self._set_busy(True, f"Pushing to {peer.name}...")
                push_data = data_for_device(self._database, self._storage, peer.fingerprint)
                logger.log.debug("Calling client.sync_push(%s, %d)", peer.address, peer.port)
                push_success = await self._client.sync_push(
                    peer.address, peer.port, push_data, fingerprint=peer.fingerprint
                )
                logger.log.debug("Sync push returned: success=%s", push_success)

            if pull_success or push_success:
                self._approvals.seen(peer.fingerprint, f"{peer.address}:{peer.port}")

            # Report results
            if pull_success and push_success:
                if counts.visible:
                    messages.information(
                        self,
                        self.tr("Sync Complete"),
                        self.tr(
                            f"Synced with {peer.name}\n"
                            f"Merged {took}.\n"
                            f"Pushed {len(push_data)} bytes."
                        ),
                    )
                elif counts.local_newer > 0:
                    messages.information(
                        self,
                        self.tr("Sync Complete"),
                        self.tr(
                            f"Synced with {peer.name}\n"
                            f"{counted.newer_here(counts.local_newer)}\n"
                            f"Pushed {len(push_data)} bytes."
                        ),
                    )
                else:
                    messages.information(
                        self,
                        self.tr("Already In Sync"),
                        self.tr(
                            f"Synced with {peer.name}\n"
                            f"Databases are identical.\n"
                            f"Pushed {len(push_data)} bytes."
                        ),
                    )
            elif pull_success:
                messages.warning(
                    self,
                    self.tr("Partial Sync"),
                    self.tr(f"Pulled {took} from {peer.name}\nbut push failed."),
                )
            elif push_success:
                messages.warning(
                    self,
                    self.tr("Partial Sync"),
                    self.tr(f"Pushed to {peer.name}\nbut pull failed."),
                )
            else:
                messages.warning(
                    self,
                    self.tr("Sync Failed"),
                    self.tr(f"Could not sync with {peer.name}"),
                )
        except Exception as e:
            logger.log.exception("Sync failed: %s", e)
            messages.critical(self, self.tr("Error"), self.tr(f"Sync failed: {e}"))
        finally:
            self._set_busy(False)

    def _merge_sync_data(self, data: bytes, fingerprint: str, peer_name: str) -> MergeCounts:
        """Merge received sync data into local database.

        Returns:
            What was merged
        """
        if self._database is None or self._storage is None:
            logger.log.warning("No database available for merge")
            return MergeCounts()

        try:
            counts = merge_from_device(self._database, self._storage, data, fingerprint, peer_name)
            logger.log.info(
                "Merge result: %d items, %d lists, %d focus sessions; %d local newer, %d identical",
                counts.merged,
                counts.lists,
                counts.sessions,
                counts.local_newer,
                counts.identical,
            )
            return counts
        except Exception as e:
            logger.log.exception("Error merging sync data: %s", e)
            return MergeCounts()

    @asyncSlot()
    async def _on_manual_connect(self) -> None:
        """Handle manual connect button click."""
        host = self.manual_host_edit.text().strip()
        port = self.manual_port_spin.value()

        if not host:
            messages.warning(
                self, self.tr("Error"), self.tr("Please enter a hostname or IP address.")
            )
            return

        self._set_busy(True, f"Pinging {host}:{port}...")

        try:
            success, latency = await self._client.ping(host, port, fingerprint=None)
            if success:
                messages.information(
                    self,
                    self.tr("Connection Successful"),
                    self.tr(f"Connected to {host}:{port}\nLatency: {latency:.1f}ms"),
                )
            else:
                messages.warning(
                    self,
                    self.tr("Connection Failed"),
                    self.tr(f"Could not connect to {host}:{port}"),
                )
        except Exception as e:
            logger.log.exception("Manual connect failed: %s", e)
            messages.critical(self, self.tr("Error"), self.tr(f"Connection failed: {e}"))
        finally:
            self._set_busy(False)

    def _set_busy(self, busy: bool, message: str = "") -> None:
        """Set UI busy state."""
        self.ping_btn.setEnabled(not busy)
        self.sync_btn.setEnabled(not busy)
        self.status_label.setText(
            message if busy else self.tr(f"Found {len(self._discovery.get_peers())} peer(s)")
        )

    def closeEvent(self, a0) -> None:  # noqa: N802
        """Handle dialog close."""
        self._refresh_timer.stop()
        super().closeEvent(a0)
