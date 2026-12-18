"""sync.py

Dialog for synchronization operations.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QProgressBar,
    QSpinBox,
    QVBoxLayout,
)
from qasync import asyncSlot

from ...core.config import get_config
from ...core.database import DatabaseStorage
from ...core.list_sharing import data_for_device
from ...core.logger import Logger
from ...core.models import Database
from ...net.client import AsyncClient
from .. import messages
from ..device_approvals import DeviceApprovals, announced

if TYPE_CHECKING:
    pass


logger = Logger(__name__)


class SyncDialog(QDialog):
    """Dialog for synchronization operations."""

    def __init__(
        self,
        parent=None,
        operation: str = "pull",
        database: Database | None = None,
        approvals: DeviceApprovals | None = None,
        storage: DatabaseStorage | None = None,
    ):
        """Initialize sync dialog.

        Args:
            parent: Parent widget
            operation: "pull" or "push"
            database: Database instance for sync operations
            approvals: Which devices may sync. Without it, none may.
            storage: Where it is kept which lists a device may have.
                Without it, nothing can be pushed.
        """
        super().__init__(parent)
        self._operation = operation
        self._database = database
        self._storage = storage
        self._approvals = approvals
        self._client = AsyncClient(self, may_sync=approvals.may_sync if approvals else None)
        self._sync_result: bytes | None = None
        self._last_host: str = ""
        self._last_port: int = 0

        title = self.tr("Sync Pull") if operation == "pull" else self.tr("Sync Push")
        self.setWindowTitle(title)
        self.setMinimumWidth(400)

        self._setup_ui()
        self._load_defaults()

    def _setup_ui(self) -> None:
        """Set up the dialog UI."""
        layout = QVBoxLayout(self)

        # Operation description
        if self._operation == "pull":
            desc = self.tr("Pull todo lists from a remote host.")
        else:
            desc = self.tr("Push your todo lists to a remote host.")
        desc_label = QLabel(desc)
        desc_label.setWordWrap(True)
        layout.addWidget(desc_label)

        # Connection group
        conn_group = QGroupBox(self.tr("Remote Host"))
        conn_layout = QFormLayout(conn_group)

        self.host_edit = QLineEdit()
        self.host_edit.setPlaceholderText(self.tr("hostname or IP address"))
        conn_layout.addRow(self.tr("Host:"), self.host_edit)

        self.port_spin = QSpinBox()
        self.port_spin.setRange(1024, 65535)
        self.port_spin.setValue(5364)
        conn_layout.addRow(self.tr("Port:"), self.port_spin)

        layout.addWidget(conn_group)

        # Progress bar (hidden initially)
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        # Status label
        self.status_label = QLabel()
        layout.addWidget(self.status_label)

        # Button box
        self.button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok_btn = self.button_box.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn:
            ok_btn.setText(self.tr("Pull") if self._operation == "pull" else self.tr("Push"))
        self.button_box.accepted.connect(self._on_sync)
        self.button_box.rejected.connect(self.reject)
        layout.addWidget(self.button_box)

    def _load_defaults(self) -> None:
        """Load default values from config."""
        config = get_config()
        self.port_spin.setValue(config.server.port)

    @asyncSlot()
    async def _on_sync(self) -> None:
        """Handle sync button click."""
        host = self.host_edit.text().strip()
        if not host:
            messages.warning(
                self, self.tr("Validation Error"), self.tr("Please enter a hostname or IP address.")
            )
            self.host_edit.setFocus()
            return

        port = self.port_spin.value()

        # Show progress
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 0)  # Indeterminate
        self.status_label.setText(self.tr(f"Connecting to {host}:{port}..."))
        self.button_box.setEnabled(False)

        self._last_host = host
        self._last_port = port

        try:
            # The address was typed in: first find out which device is
            # there, and whether a person wants to sync with it.
            fingerprint = await self._client.identify(host, port)
            if fingerprint is None:
                self.status_label.setText(self.tr("No device answered"))
                messages.warning(
                    self, self.tr("Sync Failed"), self.tr(f"Could not connect to {host}:{port}")
                )
            elif self._approvals is None or not await self._approvals.confirm(
                self, fingerprint, announced(fingerprint)[0], f"{host}:{port}"
            ):
                self.status_label.setText(self.tr("Not approved: nothing was synced"))
            elif self._operation == "pull":
                await self._do_pull(host, port, fingerprint)
            else:
                await self._do_push(host, port, fingerprint)
        except Exception as e:
            logger.log.exception("Sync failed: %s", e)
            self.status_label.setText(self.tr(f"Error: {e}"))
            messages.critical(self, self.tr("Sync Error"), self.tr(f"Sync failed: {e}"))
        finally:
            self.progress_bar.setRange(0, 1)
            self.progress_bar.setValue(1)
            self.button_box.setEnabled(True)

    def _report_failure(self, text: str, fingerprint: str) -> None:
        """Say that nothing was synced, and why if the other device said it."""
        if self._client.was_refused() and self._approvals is not None:
            self._approvals.show_refused(
                self, announced(fingerprint)[0] or self._last_host, fingerprint
            )
        else:
            messages.warning(self, self.tr("Sync Failed"), text)

    async def _do_pull(self, host: str, port: int, fingerprint: str) -> None:
        """Perform sync pull operation."""
        self.status_label.setText(self.tr(f"Pulling from {host}:{port}..."))

        success, data = await self._client.sync_pull(host, port, fingerprint=fingerprint)
        if success:
            self._sync_result = data
            self.status_label.setText(self.tr(f"Pulled {len(data)} bytes"))
            # This dialog closes now: the report is its parent's to show.
            messages.information(
                self.parentWidget(),
                self.tr("Sync Complete"),
                self.tr(f"Successfully pulled {len(data)} bytes from {host}:{port}"),
            )
            logger.log.info("Sync pull successful: %d bytes from %s:%d", len(data), host, port)
            self.accept()
        else:
            self.status_label.setText(self.tr("Pull failed"))
            self._report_failure(self.tr(f"Could not pull from {host}:{port}"), fingerprint)

    async def _do_push(self, host: str, port: int, fingerprint: str) -> None:
        """Perform sync push operation."""
        if self._database is None or self._storage is None:
            messages.warning(self, self.tr("Error"), self.tr("No database available for push"))
            return

        self.status_label.setText(self.tr(f"Pushing to {host}:{port}..."))

        data = data_for_device(self._database, self._storage, fingerprint)
        success = await self._client.sync_push(host, port, data, fingerprint=fingerprint)

        if success:
            self.status_label.setText(self.tr(f"Pushed {len(data)} bytes"))
            # This dialog closes now: the report is its parent's to show.
            messages.information(
                self.parentWidget(),
                self.tr("Sync Complete"),
                self.tr(f"Successfully pushed {len(data)} bytes to {host}:{port}"),
            )
            logger.log.info("Sync push successful: %d bytes to %s:%d", len(data), host, port)
            self.accept()
        else:
            self.status_label.setText(self.tr("Push failed"))
            self._report_failure(self.tr(f"Could not push to {host}:{port}"), fingerprint)

    def get_host(self) -> str:
        """Get the entered host."""
        return self.host_edit.text().strip()

    def get_port(self) -> int:
        """Get the entered port."""
        return self.port_spin.value()

    def get_sync_result(self) -> bytes | None:
        """Get the pulled sync data (for pull operations)."""
        return self._sync_result

    def get_peer_fingerprint(self) -> str | None:
        """Get the fingerprint of the last synced peer."""
        return self._client.get_last_peer_fingerprint()

    def get_last_address(self) -> str | None:
        """Get the address of the last synced peer (host:port)."""
        if self._last_host:
            return f"{self._last_host}:{self._last_port}"
        return None
