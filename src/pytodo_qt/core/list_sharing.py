"""list_sharing.py

What another device is sent, and what it may change here.

Both follow the same rule: a private list, and one set to sync with groups
the device is not in, is neither sent to it nor changed by it. Every sync
goes through the two functions of this module, whichever side began it.
"""

from __future__ import annotations

import contextlib
import json
from typing import NamedTuple
from uuid import UUID

from .database import DatabaseStorage
from .logger import Logger
from .models import Database, TodoList, keep_recurrence_day

logger = Logger(__name__)


class MergeCounts(NamedTuple):
    """What merging the data of another device did."""

    merged: int = 0
    local_newer: int = 0
    identical: int = 0
    changed_lists: frozenset[UUID] = frozenset()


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
    merged = local_newer = identical = left_out = 0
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

        local_list = database.lists.get(list_id)
        if local_list is None:
            remote_list.name = database.resolve_name_collision(remote_list.name, peer_name)
            database.lists[list_id] = remote_list
            merged += len(remote_list.items)
            changed.add(list_id)
            continue
        counts = _merge_list(database, local_list, remote_list, peer_name)
        merged += counts.merged
        local_newer += counts.local_newer
        identical += counts.identical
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
        merged += 1

    if left_out:
        logger.log.info("Left out of the sync with %s: %d", fingerprint, left_out)
    return MergeCounts(merged, local_newer, identical, frozenset(changed))


def _merge_list(
    database: Database, local_list: TodoList, remote_list: TodoList, peer_name: str
) -> MergeCounts:
    """Merge a list that is on both devices."""
    merged = local_newer = identical = 0
    if remote_list.updated_at > local_list.updated_at:
        if remote_list.name != local_list.name:
            local_list.name = database.resolve_name_collision(remote_list.name, peer_name)
        local_list.deleted = remote_list.deleted
        local_list.updated_at = remote_list.updated_at
        merged += 1

    for item_id, remote_item in remote_list.items.items():
        local_item = local_list.items.get(item_id)
        if local_item is None:
            local_list.items[item_id] = remote_item
            merged += 1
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
            merged += 1
        else:
            identical += 1

    changed = frozenset({local_list.id}) if merged else frozenset()
    return MergeCounts(merged, local_newer, identical, changed)
