"""device_approvals.py

Which other devices this one syncs with: a person approves each once, or
blocks it, and nothing goes to or comes from any other.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from PyQt6 import sip
from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import QMessageBox, QWidget

from ..core.database import DatabaseStorage
from ..core.logger import Logger
from ..core.models import Device
from ..crypto import get_or_create_identity
from ..net.discovery import DiscoveredPeer, get_discovery_service
from . import messages

logger = Logger(__name__)

_NAME_LENGTH = 40


def plain_name(name: str) -> str:
    """A name that another device gave itself, as text to show.

    Anyone on the network can announce any name: no line breaks, no marks
    that turn the direction of the text, no markup, and not longer than a
    notice has room for.
    """
    kept = "".join(c for c in name if c.isprintable() and c not in "<>")
    kept = " ".join(kept.split())
    return kept if len(kept) <= _NAME_LENGTH else kept[: _NAME_LENGTH - 1] + "…"


def announcing(fingerprint: str) -> DiscoveredPeer | None:
    """What a device announces of itself, or nothing while it does not."""
    for peer in get_discovery_service().get_peers():
        if peer.fingerprint == fingerprint and not peer.is_local:
            return peer
    return None


def announced(fingerprint: str) -> tuple[str, str]:
    """The name and the address (host:port) a device announces, or two
    empty strings while it announces nothing."""
    peer = announcing(fingerprint)
    if peer is None:
        return "", ""
    return peer.name or peer.hostname or "", f"{peer.address}:{peer.port}"


@dataclass(frozen=True)
class SyncRequest:
    """A device that asked to sync and waits for an answer."""

    fingerprint: str
    name: str
    address: str


class DeviceApprovals(QObject):
    """Asks about devices, and keeps the answers in the database.

    The devices that wait for one are kept in memory only: anyone on the
    network can ask, and must not be able to fill the database.
    """

    # A device was approved or blocked, or another one waits.
    changed = pyqtSignal()
    # A person decided about the device with this fingerprint.
    answered = pyqtSignal(str)
    # A device asked to sync and waits for an answer (a SyncRequest).
    requested = pyqtSignal(object)
    # The device with this fingerprint asked to sync and was approved: it
    # still waits for its lists, and nobody is about to send them.
    sync_wanted = pyqtSignal(str)

    # At most this many wait at a time. The rest is refused without a
    # notice, so that keys made for the purpose cannot fill the screen.
    MOST_WAITING = 5

    def __init__(self, storage: DatabaseStorage, parent: QObject | None = None):
        super().__init__(parent)
        self._storage = storage
        self._waiting: dict[str, SyncRequest] = {}
        # The questions that are open, by the fingerprint they ask about.
        self._open: dict[str, asyncio.Future[bool]] = {}
        # The messages that say a device has not approved this computer,
        # by its fingerprint: the window that shows one, its title and
        # text, and the name it gives the device.
        self._refusals: dict[str, tuple[QWidget | None, str, str, str]] = {}

    def may_sync(self, fingerprint: str) -> bool:
        """Whether a person approved this device. The server and the
        clients ask this for every message."""
        device = self._storage.get_device_by_fingerprint(fingerprint)
        return device is not None and device.may_sync

    def seen(self, fingerprint: str, address: str | None = None) -> None:
        """Note that a known device was here. An unknown one is not recorded."""
        device = self._storage.get_device_by_fingerprint(fingerprint)
        if device is None:
            return
        self._storage.record_device_seen(fingerprint, address)
        if not device.name:
            name = plain_name(announced(fingerprint)[0])
            if name:
                self._storage.set_device_name(device.id, name)

    # ---- What a person decides -------------------------------------------

    def approve(
        self,
        fingerprint: str,
        name: str = "",
        address: str | None = None,
        *,
        sync_follows: bool = False,
    ) -> None:
        """Let this device sync from now on.

        Args:
            sync_follows: The caller syncs with it next, so that no sync
                has to be asked for.
        """
        self._decide(fingerprint, "normal", name, address, sync_follows)
        logger.log.info("Device approved: %s", fingerprint)

    def block(self, fingerprint: str, name: str = "", address: str | None = None) -> None:
        """Refuse this device from now on, without asking again."""
        self._decide(fingerprint, "blocked", name, address)
        logger.log.info("Device blocked: %s", fingerprint)

    def set_trust(self, device: Device, trust_level: str) -> None:
        """Keep the trust level chosen for a known device."""
        self._storage.set_device_trust(device.id, trust_level)
        self._settled(device.fingerprint)

    def _decide(
        self,
        fingerprint: str,
        trust_level: str,
        name: str,
        address: str | None,
        sync_follows: bool = False,
    ) -> None:
        name = plain_name(name)
        device = self._storage.get_device_by_fingerprint(fingerprint)
        if device is None:
            self._storage.save_device(
                Device(
                    fingerprint=fingerprint,
                    name=name,
                    last_address=address or None,
                    trust_level=trust_level,
                    approved=trust_level != "blocked",
                )
            )
        else:
            self._storage.set_device_trust(device.id, trust_level)
            if name and not device.name:
                self._storage.set_device_name(device.id, name)
        self._settled(fingerprint, sync_follows)

    def _settled(self, fingerprint: str, sync_follows: bool = False) -> None:
        asked = self._waiting.pop(fingerprint, None) is not None
        self.answered.emit(fingerprint)
        self.changed.emit()
        if asked and not sync_follows and self.may_sync(fingerprint):
            self.sync_wanted.emit(fingerprint)

    # ---- Devices that asked ----------------------------------------------

    def waiting(self) -> list[SyncRequest]:
        """The devices that wait for an answer, the first first."""
        return list(self._waiting.values())

    def request(self, fingerprint: str, host: str) -> SyncRequest | None:
        """Note that a device asked to sync and was refused.

        Returns:
            The request, if the person has to be told of it: the first
            time it asks, unless it is blocked or too many wait already.
        """
        device = self._storage.get_device_by_fingerprint(fingerprint)
        if device is not None and (device.trust_level == "blocked" or device.may_sync):
            return None
        if fingerprint in self._waiting:
            return None
        if len(self._waiting) >= self.MOST_WAITING:
            logger.log.warning("Too many devices wait for an answer: no notice of %s", fingerprint)
            return None
        name, address = announced(fingerprint)
        if device is not None and device.name:
            name = device.name
        # What is announced is at another address than the request came
        # from: the request is the one that is certain.
        if address.rsplit(":", 1)[0] != host:
            address = host
        request = SyncRequest(fingerprint, plain_name(name), address)
        self._waiting[fingerprint] = request
        self.changed.emit()
        self.requested.emit(request)
        return request

    # ---- Asking ----------------------------------------------------------

    def describe(self, fingerprint: str, name: str, address: str) -> str:
        """What there is to tell a device by, one thing on each line."""
        return "\n".join(
            (
                self.tr("Name: {name}").format(name=name or self.tr("(none given)")),
                self.tr("Address: {address}").format(address=address),
                self.tr("Fingerprint: {fingerprint}").format(fingerprint=fingerprint),
            )
        )

    async def confirm(
        self, parent: QWidget | None, fingerprint: str, name: str = "", address: str = ""
    ) -> bool:
        """Whether to sync with this device now: asks, unless it was decided.

        To be called before a sync that a person started, so that nothing
        is sent to a device nobody has looked at.
        """
        device = self._storage.get_device_by_fingerprint(fingerprint)
        if device is not None and device.may_sync:
            return True
        if device is not None and device.name:
            name = device.name
        if device is not None and device.trust_level == "blocked":
            self._tell(
                parent,
                self.tr("Device Is Blocked"),
                self.tr(
                    "“{name}” is blocked. To sync with it, change its trust level "
                    "in the Device Manager."
                ).format(name=plain_name(name) or fingerprint),
            )
            return False
        return await self.ask(parent, fingerprint, name, address, sync_follows=True)

    async def ask(
        self,
        parent: QWidget | None,
        fingerprint: str,
        name: str = "",
        address: str = "",
        *,
        sync_follows: bool = False,
    ) -> bool:
        """Ask whether to approve a device, and keep the answer.

        The answer is awaited, so that every other task goes on while the
        question is open. A device is asked about once at a time: a
        second question about it gives the answer of the one that is
        open.

        Args:
            sync_follows: See approve(). Of two questions about a device,
                the one that is open decides it.
        """
        answer = self._open.get(fingerprint)
        if answer is None:
            answer = asyncio.ensure_future(
                self._ask(parent, fingerprint, name, address, sync_follows)
            )
            self._open[fingerprint] = answer
            answer.add_done_callback(lambda _done: self._open.pop(fingerprint, None))
        # Shielded: the question stays open for the others that wait for
        # its answer when one of them is cancelled.
        return await asyncio.shield(answer)

    async def _ask(
        self,
        parent: QWidget | None,
        fingerprint: str,
        name: str,
        address: str,
        sync_follows: bool,
    ) -> bool:
        name = plain_name(name)
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(self.tr("Approve Device"))
        # The name is the other device's own: never as markup.
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(
            self.tr("Sync with “{name}”?").format(name=name)
            if name
            else self.tr("Sync with this device?")
        )
        box.setInformativeText(
            self.describe(fingerprint, name, address)
            + "\n\n"
            + self.tr("Fingerprint of this computer: {fingerprint}").format(
                fingerprint=get_or_create_identity().fingerprint
            )
            + "\n\n"
            + self.tr(
                "Anyone on the network can give a device any name. Approve it only if "
                "it shows the same fingerprint itself, under Settings, Security. Your "
                "lists then sync with it, except those set not to."
            )
        )
        approve = box.addButton(self.tr("Approve"), QMessageBox.ButtonRole.AcceptRole)
        block = box.addButton(self.tr("Block"), QMessageBox.ButtonRole.DestructiveRole)
        later = box.addButton(self.tr("Not Now"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(later)
        box.setEscapeButton(later)
        clicked = await messages.chosen(box)
        if clicked is approve:
            self.approve(fingerprint, name, address, sync_follows=sync_follows)
            return True
        if clicked is block:
            self.block(fingerprint, name, address)
        return False

    def show_refused(self, parent: QWidget | None, name: str, fingerprint: str) -> None:
        """Say that the other device refused: this one is to be approved there.

        The message says the opposite once that device syncs, see
        synced_from().
        """
        name = plain_name(name)
        title = self.tr("Not Approved Yet")
        text = self.tr(
            "“{name}” has not approved this computer yet, so nothing was synced.\n\n"
            "Approve this computer there, in the notice it shows or in its "
            "Device Manager. It then syncs by itself. If it does not, sync again."
        ).format(name=name)
        self._tell(parent, title, text)
        self._refusals[fingerprint] = (parent, title, text, name)

    def synced_from(self, fingerprint: str) -> None:
        """Note that a device sent its lists, which it does only to a
        device it approved: a message that still says it has not approved
        this computer is put right. One that was closed stays closed."""
        parent, title, text, name = self._refusals.pop(fingerprint, (None, "", "", ""))
        if not title or (parent is not None and sip.isdeleted(parent)):
            return
        if any(
            other[0] is parent and other[1:3] == (title, text) for other in self._refusals.values()
        ):
            # Another device that gave itself the same name has not
            # approved: the message still holds for that one.
            return
        messages.put_right(
            parent,
            title,
            text,
            self.tr("Approved"),
            self.tr("“{name}” has approved this computer, and the two have synced.").format(
                name=name
            ),
        )

    def _tell(self, parent: QWidget | None, title: str, text: str) -> None:
        """Say why nothing was synced. Not waited for: see gui/messages.py."""
        messages.warning(parent, title, text)
