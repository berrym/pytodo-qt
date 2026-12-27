"""list_sharing.py

What another device is sent, and what it may change here.

Both follow the same rule: a private list, and one set to sync with groups
the device is not in, is neither sent to it nor changed by it. Every sync
goes through the two functions of this module, whichever side began it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from typing import NamedTuple
from uuid import UUID

from .database import DatabaseStorage
from .logger import Logger
from .models import Database, TodoList, keep_recurrence_day

logger = Logger(__name__)


class MergeCounts(NamedTuple):
    """What merging the data of another device did.

    `merged`, `lists` and `sessions` count what a person can see: a task
    added, changed or removed here, a list added, renamed, deleted or
    brought back, a focus session added. A list whose time of change alone
    moved, as it does with every task added to it, is in `changed_lists`
    and in none of the counts.
    """

    merged: int = 0
    local_newer: int = 0
    identical: int = 0
    changed_lists: frozenset[UUID] = frozenset()
    lists: int = 0
    sessions: int = 0

    @property
    def visible(self) -> int:
        """How many things a person can see were taken."""
        return self.merged + self.lists + self.sessions

    @property
    def anything(self) -> bool:
        """Whether anything was taken that has to be saved."""
        return bool(self.visible or self.changed_lists)


def _withheld(database: Database, storage: DatabaseStorage, fingerprint: str) -> set[UUID] | None:
    """The lists this device has no part in, or None if it is not known."""
    device = storage.get_device_by_fingerprint(fingerprint)
    if device is None:
        return None
    private = {list_id for list_id, lst in database.lists.items() if lst.private}
    return private | storage.get_withheld_list_ids(device.id)


def data_for_device(database: Database, storage: DatabaseStorage, fingerprint: str) -> bytes:
    """What the device with this fingerprint is sent in a sync.

    Deleted lists are among it, so that they are deleted there too. A
    device that is not known is sent no list.
    """
    withheld = _withheld(database, storage, fingerprint)
    allowed = set() if withheld is None else set(database.lists) - withheld
    return json.dumps(database.to_dict_for_device(allowed)).encode("utf-8")


def _digest(data: bytes) -> str:
    """A short form of what a sync message says, equal for two messages
    that say the same.

    Which list was open is left out: it changes nothing on the device that
    is sent it. So is the order, except that of a list's own values.
    """
    try:
        content = json.loads(data)
        content.pop("active_list_id", None)
        content["focus_sessions"] = sorted(content["focus_sessions"], key=lambda s: s["id"])
        data = json.dumps(content, sort_keys=True).encode("utf-8")
    except ValueError, KeyError, TypeError, AttributeError:
        # Not a message of ours. It is compared as it is.
        pass
    return hashlib.sha256(data).hexdigest()


class Exchanged:
    """What each device was last sent, and what it last sent itself.

    A device has both: what it is sent it merges, and the newer change wins
    there as it does here. So a message equal to one of the two tells it
    nothing. Kept for as long as the application runs, as digests: the
    first message after a start is always sent.
    """

    def __init__(self) -> None:
        self._sent: dict[str, str] = {}
        self._received: dict[str, str] = {}

    def sent(self, fingerprint: str, data: bytes) -> None:
        """The device with this fingerprint has taken this message."""
        self._sent[fingerprint] = _digest(data)

    def received(self, fingerprint: str, data: bytes) -> None:
        """This message came from the device with this fingerprint."""
        self._received[fingerprint] = _digest(data)

    def has(self, fingerprint: str, data: bytes) -> bool:
        """Whether the device is known to have all that this message says."""
        digest = _digest(data)
        return digest in (self._sent.get(fingerprint), self._received.get(fingerprint))


def merge_from_device(
    database: Database,
    storage: DatabaseStorage,
    data: bytes,
    fingerprint: str,
    peer_name: str = "",
) -> MergeCounts:
    """Merge what the device with this fingerprint sent: the newer change wins.

    What it sent of a list it has no part in is left out. The other device
    is not told, because that would tell it that the list is here.

    Args:
        peer_name: Added to the name of a list whose name is taken here
    """
    withheld = _withheld(database, storage, fingerprint)
    if withheld is None:
        logger.log.warning("Nothing merged: %s is not a known device", fingerprint)
        return MergeCounts()

    remote = Database.from_dict(json.loads(data.decode("utf-8")))
    # An item is stored under its id alone: one that is sent as part of
    # another list would be taken out of the list it is in.
    list_of = {item_id: lst.id for lst in database.lists.values() for item_id in lst.items}
    merged = local_newer = identical = left_out = lists = sessions = 0
    changed: set[UUID] = set()

    for list_id, remote_list in remote.lists.items():
        if list_id in withheld:
            left_out += 1
            continue
        strangers = [i for i in remote_list.items if list_of.get(i, list_id) != list_id]
        for item_id in strangers:
            del remote_list.items[item_id]
        left_out += len(strangers)
        list_of.update(dict.fromkeys(remote_list.items, list_id))

        local_list = database.get_list(list_id)
        if local_list is None:
            remote_list.name = database.resolve_name_collision(remote_list.name, peer_name)
            database.lists[list_id] = remote_list
            # A list that was deleted before it was ever here shows nothing.
            if not remote_list.deleted:
                lists += 1
                merged += sum(not item.deleted for item in remote_list.items.values())
            changed.add(list_id)
            continue
        counts = _merge_list(database, local_list, remote_list, peer_name)
        merged += counts.merged
        local_newer += counts.local_newer
        identical += counts.identical
        lists += counts.lists
        changed |= counts.changed_lists

    # Focus sessions are only ever added.
    known = {session.id for session in database.focus_sessions}
    for session in remote.focus_sessions:
        if session.id in known:
            continue
        if (
            session.list_id in withheld
            or list_of.get(session.item_id, session.list_id) != session.list_id
        ):
            left_out += 1
            continue
        known.add(session.id)
        database.focus_sessions.append(session)
        with contextlib.suppress(Exception):
            storage.save_focus_session(session)
        sessions += 1

    if left_out:
        logger.log.info("Left out of the sync with %s: %d", fingerprint, left_out)
    return MergeCounts(merged, local_newer, identical, frozenset(changed), lists, sessions)


def _merge_list(
    database: Database, local_list: TodoList, remote_list: TodoList, peer_name: str
) -> MergeCounts:
    """Merge a list that is on both devices."""
    merged = local_newer = identical = lists = 0
    took = False
    if remote_list.updated_at > local_list.updated_at:
        shown = (local_list.name, local_list.deleted)
        if remote_list.name != local_list.name:
            local_list.name = database.resolve_name_collision(remote_list.name, peer_name)
        local_list.deleted = remote_list.deleted
        local_list.updated_at = remote_list.updated_at
        # A deleted list that stays deleted shows nothing, whatever its name.
        lists += (local_list.name, local_list.deleted) != shown and not (
            shown[1] and local_list.deleted
        )
        took = True

    for item_id, remote_item in remote_list.items.items():
        local_item = local_list.get_item(item_id)
        if local_item is None:
            local_list.items[item_id] = remote_item
            took = True
            # One that was deleted before it was ever here shows nothing.
            merged += not remote_item.deleted
            continue
        keep_recurrence_day(local_item, remote_item)
        if remote_item.updated_at < local_item.updated_at:
            local_newer += 1
        elif (
            remote_item.updated_at > local_item.updated_at
            # Changed at the same time, but not the same: a field that one
            # of the two versions does not have yet.
            or remote_item.to_dict() != local_item.to_dict()
        ):
            local_list.items[item_id] = remote_item
            took = True
            merged += not (local_item.deleted and remote_item.deleted)
        else:
            identical += 1

    if local_list.deleted:
        # Its tasks are not shown any more, or were not before.
        merged = 0
    changed = frozenset({local_list.id}) if took else frozenset()
    return MergeCounts(merged, local_newer, identical, changed, lists)
