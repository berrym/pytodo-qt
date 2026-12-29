"""models.py

Sync-aware data models with UUIDs and Lamport timestamps.
"""

from __future__ import annotations

import calendar
import json
import time as _time_mod
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4

from .logger import Logger

logger = Logger(__name__)


def _now_timestamp() -> int:
    """Get current timestamp in milliseconds."""
    return int(_time_mod.time() * 1000)


def _uuid_factory() -> UUID:
    """Generate a new UUID."""
    return uuid4()


@dataclass
class TodoItem:
    """A single to-do item with sync support."""

    id: UUID = field(default_factory=_uuid_factory)
    reminder: str = ""
    priority: int = 2  # 1=High, 2=Normal, 3=Low
    complete: bool = False
    due_date: date | None = None
    due_time: time | None = None  # Optional time-of-day for due date
    tags: list[str] = field(default_factory=list)  # Free-form text tags
    recurrence_type: str | None = None  # "daily", "weekly", "monthly", "yearly"
    recurrence_interval: int = 1  # Every N units
    recurrence_end_date: date | None = None  # Optional end date
    recurrence_end_count: int | None = None  # Optional max occurrences
    recurrence_count: int = 0  # Completed occurrences so far
    missed_recurrences: int = 0  # Auto-advanced overdue occurrences
    recurrence_day: int | None = None  # Day of the month, while due_date is in one too short for it
    time_spent: int = 0  # Total seconds of completed focus sessions
    pomodoro_count: int = 0  # Completed focus sessions
    estimated_pomodoros: int = 0  # User estimate (0 = no estimate)
    estimated_minutes: int = 0  # Stopwatch time estimate in minutes (0 = no estimate)
    work_duration: int = 0  # Per-task work session minutes (0 = use config default)
    break_duration: int = 0  # Per-task short break minutes (0 = use config default)
    long_break_duration: int = 0  # Per-task long break minutes (0 = use config default)
    created_at: int = field(default_factory=_now_timestamp)
    updated_at: int = field(default_factory=_now_timestamp)
    deleted: bool = False  # Tombstone for sync
    parent_id: UUID | None = None  # None = top-level item
    board_column: str = ""  # Kanban column assignment
    due_time_end: time | None = None  # End of ad-hoc time range (schema v18)
    due_time_block: str | None = None  # Canonical named time block (schema v18)
    event_date: date | None = None  # Target period for scheduling tasks (schema v18)
    remind_before_days: int = 0  # Pre-deadline reminder days (0 = disabled)
    reminder_cadence: str = "none"  # none/once/daily_until_due
    conditions: list[dict[str, str]] | None = None  # Structured conditions (JSON)
    completed_at: int | None = None  # Completion timestamp in ms (schema v19, None = unknown)

    @property
    def is_subtask(self) -> bool:
        """Check if this item is a subtask (has a parent)."""
        return self.parent_id is not None

    @property
    def is_recurring(self) -> bool:
        """Check if this item has a recurrence rule."""
        return self.recurrence_type is not None

    def mark_updated(self) -> None:
        """Mark item as updated with current timestamp."""
        self.updated_at = _now_timestamp()

    def mark_deleted(self) -> None:
        """Mark item as deleted (tombstone)."""
        self.deleted = True
        self.mark_updated()

    def set_complete(self, value: bool) -> None:
        """Set completion status, atomically managing completed_at.

        Marking complete writes the current timestamp to completed_at.
        Un-completing clears completed_at to None — the previous completion
        no longer applies.

        For the application's own changes. A completion somebody makes or
        takes back goes through mark_done(), which keeps the count.

        No-op if the item is already in the desired state. Sync paths that
        need to copy a remote item's completed_at verbatim should set the
        fields directly rather than going through this method.
        """
        if value == self.complete:
            return
        self.complete = value
        self.completed_at = _now_timestamp() if value else None
        self.mark_updated()

    def mark_done(self, value: bool) -> None:
        """Complete or reopen the item as somebody does it, on any surface.

        A recurring item's completion is counted once, up to its end count,
        and taken off the count when it is reopened. No-op if the item is
        already in the desired state.
        """
        if value == self.complete:
            return
        if self.is_recurring:
            if not value:
                if not _was_closed_undone(self):
                    self.recurrence_count = max(0, self.recurrence_count - 1)
            elif (
                self.recurrence_end_count is None
                or self.recurrence_count < self.recurrence_end_count
            ):
                self.recurrence_count += 1
        self.set_complete(value)

    def toggle_complete(self) -> None:
        """Toggle completion status (delegates to mark_done)."""
        self.mark_done(not self.complete)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "id": str(self.id),
            "reminder": self.reminder,
            "priority": self.priority,
            "complete": self.complete,
            "due_date": self.due_date.isoformat() if self.due_date else None,
            "due_time": self.due_time.isoformat() if self.due_time else None,
            "tags": self.tags,
            "recurrence_type": self.recurrence_type,
            "recurrence_interval": self.recurrence_interval,
            "recurrence_end_date": (
                self.recurrence_end_date.isoformat() if self.recurrence_end_date else None
            ),
            "recurrence_end_count": self.recurrence_end_count,
            "recurrence_count": self.recurrence_count,
            "missed_recurrences": self.missed_recurrences,
            "recurrence_day": self.recurrence_day,
            "time_spent": self.time_spent,
            "pomodoro_count": self.pomodoro_count,
            "estimated_pomodoros": self.estimated_pomodoros,
            "estimated_minutes": self.estimated_minutes,
            "work_duration": self.work_duration,
            "break_duration": self.break_duration,
            "long_break_duration": self.long_break_duration,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "deleted": self.deleted,
            "parent_id": str(self.parent_id) if self.parent_id else None,
            "board_column": self.board_column,
            "due_time_end": self.due_time_end.isoformat() if self.due_time_end else None,
            "due_time_block": self.due_time_block,
            "event_date": self.event_date.isoformat() if self.event_date else None,
            "remind_before_days": self.remind_before_days,
            "reminder_cadence": self.reminder_cadence,
            "conditions": self.conditions,
            "completed_at": self.completed_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TodoItem:
        """Create from dictionary."""
        due_date_str = data.get("due_date")
        due_date = date.fromisoformat(due_date_str) if due_date_str else None
        due_time_str = data.get("due_time")
        due_time = time.fromisoformat(due_time_str) if due_time_str else None
        end_date_str = data.get("recurrence_end_date")
        recurrence_end_date = date.fromisoformat(end_date_str) if end_date_str else None
        parent_id_str = data.get("parent_id")
        parent_id = UUID(parent_id_str) if parent_id_str else None
        due_time_end_str = data.get("due_time_end")
        due_time_end = time.fromisoformat(due_time_end_str) if due_time_end_str else None
        event_date_str = data.get("event_date")
        event_date = date.fromisoformat(event_date_str) if event_date_str else None
        return cls(
            id=UUID(data["id"]) if isinstance(data["id"], str) else data["id"],
            reminder=data.get("reminder", ""),
            priority=data.get("priority", 2),
            complete=data.get("complete", False),
            due_date=due_date,
            due_time=due_time,
            tags=data.get("tags", []),
            recurrence_type=data.get("recurrence_type"),
            recurrence_interval=data.get("recurrence_interval", 1),
            recurrence_end_date=recurrence_end_date,
            recurrence_end_count=data.get("recurrence_end_count"),
            recurrence_count=data.get("recurrence_count", 0),
            missed_recurrences=data.get("missed_recurrences", 0),
            recurrence_day=data.get("recurrence_day"),
            time_spent=data.get("time_spent", 0),
            pomodoro_count=data.get("pomodoro_count", 0),
            estimated_pomodoros=data.get("estimated_pomodoros", 0),
            estimated_minutes=data.get("estimated_minutes", 0),
            work_duration=data.get("work_duration", 0),
            break_duration=data.get("break_duration", 0),
            long_break_duration=data.get("long_break_duration", 0),
            created_at=data.get("created_at", _now_timestamp()),
            updated_at=data.get("updated_at", _now_timestamp()),
            deleted=data.get("deleted", False),
            parent_id=parent_id,
            board_column=data.get("board_column", ""),
            due_time_end=due_time_end,
            due_time_block=data.get("due_time_block"),
            event_date=event_date,
            remind_before_days=data.get("remind_before_days", 0),
            reminder_cadence=data.get("reminder_cadence", "none"),
            conditions=data.get("conditions"),
            completed_at=data.get("completed_at"),
        )


@dataclass
class TodoList:
    """A list of to-do items with sync support."""

    id: UUID = field(default_factory=_uuid_factory)
    name: str = ""
    items: dict[UUID, TodoItem] = field(default_factory=dict)
    created_at: int = field(default_factory=_now_timestamp)
    updated_at: int = field(default_factory=_now_timestamp)
    deleted: bool = False  # Tombstone for sync
    private: bool = False  # Private lists excluded from sync
    board_columns: list[str] = field(default_factory=lambda: ["To Do", "In Progress", "Done"])
    wip_limits: dict[str, int] = field(default_factory=dict)

    def get_wip_limit(self, column: str) -> int:
        """Get WIP limit for a column (0 = no limit)."""
        return self.wip_limits.get(column, 0)

    def set_wip_limit(self, column: str, limit: int) -> None:
        """Set WIP limit for a column (0 to remove)."""
        if limit <= 0:
            self.wip_limits.pop(column, None)
        else:
            self.wip_limits[column] = limit

    def mark_updated(self) -> None:
        """Mark list as updated with current timestamp."""
        self.updated_at = _now_timestamp()

    def mark_deleted(self) -> None:
        """Mark list as deleted (tombstone)."""
        self.deleted = True
        self.mark_updated()

    def toggle_private(self) -> None:
        """Toggle private status."""
        self.private = not self.private
        self.mark_updated()

    def add_item(self, item: TodoItem) -> None:
        """Add an item to the list."""
        self.items[item.id] = item
        self.mark_updated()

    def remove_item(self, item_id: UUID) -> bool:
        """Remove an item from the list (marks as deleted)."""
        if item_id in self.items:
            self.items[item_id].mark_deleted()
            self.mark_updated()
            return True
        return False

    def get_item(self, item_id: UUID) -> TodoItem | None:
        """Get an item by ID."""
        return self.items.get(item_id)

    def active_items(self) -> Iterator[TodoItem]:
        """Iterate over non-deleted items."""
        for item in self.items.values():
            if not item.deleted:
                yield item

    def active_item_count(self) -> int:
        """Count non-deleted items."""
        return sum(1 for _ in self.active_items())

    def completed_count(self) -> int:
        """Count completed non-deleted items."""
        return sum(1 for item in self.active_items() if item.complete)

    def get_children(self, parent_id: UUID) -> list[TodoItem]:
        """Get active children of a parent item, sorted by created_at."""
        return sorted(
            (i for i in self.active_items() if i.parent_id == parent_id),
            key=lambda i: i.created_at,
        )

    def child_count(self, parent_id: UUID) -> int:
        """Count active children of a parent item."""
        return sum(1 for i in self.active_items() if i.parent_id == parent_id)

    def child_completed_count(self, parent_id: UUID) -> int:
        """Count completed active children of a parent item."""
        return sum(1 for i in self.active_items() if i.parent_id == parent_id and i.complete)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "id": str(self.id),
            "name": self.name,
            "items": {str(k): v.to_dict() for k, v in self.items.items()},
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "deleted": self.deleted,
            "private": self.private,
            "board_columns": self.board_columns,
            "wip_limits": self.wip_limits,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TodoList:
        """Create from dictionary."""
        items = {}
        for _, v in data.get("items", {}).items():
            item = TodoItem.from_dict(v)
            items[item.id] = item

        return cls(
            id=UUID(data["id"]) if isinstance(data["id"], str) else data["id"],
            name=data.get("name", ""),
            items=items,
            created_at=data.get("created_at", _now_timestamp()),
            updated_at=data.get("updated_at", _now_timestamp()),
            deleted=data.get("deleted", False),
            private=data.get("private", False),
            board_columns=data.get("board_columns", ["To Do", "In Progress", "Done"]),
            wip_limits=data.get("wip_limits", {}),
        )


@dataclass
class Database:
    """Complete database with all lists."""

    lists: dict[UUID, TodoList] = field(default_factory=dict)
    focus_sessions: list[FocusSession] = field(default_factory=list)
    active_list_id: UUID | None = None
    schema_version: int = 2
    # The id of every item the web page has added, with the time, in
    # milliseconds. The page gives an item its id and may deliver the
    # same add twice; an id that is here is not created again, though
    # the item has since been deleted and its record collected. Kept on
    # this device only: it is no part of what is synced or exported.
    web_added_ids: dict[UUID, int] = field(default_factory=dict)
    # For each item, the ids of the changes the web page last made to
    # it, oldest first. The page gives a change its id and may deliver
    # it twice; one that is here is answered as done and not applied
    # again. Kept on this device only, as web_added_ids is.
    web_change_ids: dict[UUID, list[str]] = field(default_factory=dict)

    @property
    def active_list(self) -> TodoList | None:
        """Get the currently active list."""
        if self.active_list_id is None:
            return None
        return self.get_list(self.active_list_id)

    def set_active_list(self, list_id: UUID) -> bool:
        """Set the active list by ID."""
        if list_id in self.lists:
            self.active_list_id = list_id
            return True
        return False

    def set_active_list_by_name(self, name: str) -> bool:
        """Set the active list by name."""
        for lst in self.lists.values():
            if lst.name == name and not lst.deleted:
                self.active_list_id = lst.id
                return True
        return False

    def add_list(self, lst: TodoList) -> None:
        """Add a list to the database."""
        self.lists[lst.id] = lst

    def get_list(self, list_id: UUID) -> TodoList | None:
        """Get a list by ID."""
        return self.lists.get(list_id)

    def get_list_by_name(self, name: str) -> TodoList | None:
        """Get a list by name."""
        for lst in self.lists.values():
            if lst.name == name and not lst.deleted:
                return lst
        return None

    def active_lists(self) -> Iterator[TodoList]:
        """Iterate over non-deleted lists."""
        for lst in self.lists.values():
            if not lst.deleted:
                yield lst

    def list_names(self) -> list[str]:
        """Get names of all non-deleted lists."""
        return [lst.name for lst in self.active_lists()]

    def resolve_name_collision(self, name: str, peer_name: str = "") -> str:
        """Return a unique list name, renaming if it collides with an existing list.

        If no collision, returns the original name unchanged. Otherwise appends
        a suffix like "(from PeerName)" or "(synced)" to disambiguate.
        """
        existing = {lst.name for lst in self.lists.values() if not lst.deleted}
        if name not in existing:
            return name
        suffix = f"from {peer_name}" if peer_name else "synced"
        candidate = f"{name} ({suffix})"
        if candidate not in existing:
            return candidate
        counter = 2
        while f"{candidate} {counter}" in existing:
            counter += 1
        return f"{candidate} {counter}"

    def total_items(self) -> int:
        """Count total non-deleted items across all lists."""
        return sum(lst.active_item_count() for lst in self.active_lists())

    def total_completed(self) -> int:
        """Count total completed non-deleted items across all lists."""
        return sum(lst.completed_count() for lst in self.active_lists())

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "schema_version": self.schema_version,
            "active_list_id": str(self.active_list_id) if self.active_list_id else None,
            "lists": {str(k): v.to_dict() for k, v in self.lists.items()},
            "focus_sessions": [s.to_dict() for s in self.focus_sessions],
        }

    def to_dict_for_device(self, allowed_list_ids: set[UUID]) -> dict[str, Any]:
        """What another device is sent of these lists, the private ones
        among them left out.

        Nothing is sent of any other list, its focus sessions and its id
        included. A session of a list that is not on record is one of
        those: the list may have been a private one, here or on the
        device the session came from.

        Which lists a device may have is decided in list_sharing.
        """
        sent = {k: v for k, v in self.lists.items() if k in allowed_list_ids and not v.private}
        active = self.active_list_id
        return {
            "schema_version": self.schema_version,
            "active_list_id": str(active) if active in sent else None,
            "lists": {str(k): v.to_dict() for k, v in sent.items()},
            "focus_sessions": [s.to_dict() for s in self.focus_sessions if s.list_id in sent],
        }

    def to_json(self) -> str:
        """Serialize to JSON string."""
        return json.dumps(self.to_dict(), indent=2)

    def to_bytes(self) -> bytes:
        """Serialize to bytes for network transfer."""
        return self.to_json().encode("utf-8")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Database:
        """Create from dictionary."""
        lists = {}
        for _, v in data.get("lists", {}).items():
            lst = TodoList.from_dict(v)
            lists[lst.id] = lst

        sessions = [FocusSession.from_dict(s) for s in data.get("focus_sessions", [])]

        active_id = data.get("active_list_id")
        if active_id and isinstance(active_id, str):
            active_id = UUID(active_id)

        return cls(
            lists=lists,
            focus_sessions=sessions,
            active_list_id=active_id,
            schema_version=data.get("schema_version", 2),
        )

    @classmethod
    def from_json(cls, json_str: str) -> Database:
        """Create from JSON string."""
        data = json.loads(json_str)
        return cls.from_dict(data)

    @classmethod
    def from_bytes(cls, data: bytes) -> Database:
        """Create from bytes."""
        return cls.from_json(data.decode("utf-8"))


@dataclass
class Device:
    """A known sync device identified by fingerprint."""

    id: UUID = field(default_factory=_uuid_factory)
    fingerprint: str = ""
    name: str = ""
    first_seen: int = field(default_factory=_now_timestamp)
    last_seen: int = field(default_factory=_now_timestamp)
    last_address: str | None = None
    trust_level: str = "normal"  # normal, trusted, blocked
    approved: bool = False  # a person said that this device may sync

    @property
    def may_sync(self) -> bool:
        """Whether data may go to this device and come from it.

        "normal" alone does not say so: versions before schema 31 gave it
        to every device that connected. "trusted" was always chosen.
        """
        return self.trust_level == "trusted" or (self.trust_level == "normal" and self.approved)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "id": str(self.id),
            "fingerprint": self.fingerprint,
            "name": self.name,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "last_address": self.last_address,
            "trust_level": self.trust_level,
            "approved": self.approved,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Device:
        """Create from dictionary."""
        return cls(
            id=UUID(data["id"]) if isinstance(data["id"], str) else data["id"],
            fingerprint=data.get("fingerprint", ""),
            name=data.get("name", ""),
            first_seen=data.get("first_seen", _now_timestamp()),
            last_seen=data.get("last_seen", _now_timestamp()),
            last_address=data.get("last_address"),
            trust_level=data.get("trust_level", "normal"),
            approved=data.get("approved", False),
        )


@dataclass
class SyncGroup:
    """A group of devices for organized sync operations."""

    id: UUID = field(default_factory=_uuid_factory)
    name: str = ""
    created_at: int = field(default_factory=_now_timestamp)
    updated_at: int = field(default_factory=_now_timestamp)

    def mark_updated(self) -> None:
        """Mark group as updated with current timestamp."""
        self.updated_at = _now_timestamp()

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "id": str(self.id),
            "name": self.name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SyncGroup:
        """Create from dictionary."""
        return cls(
            id=UUID(data["id"]) if isinstance(data["id"], str) else data["id"],
            name=data.get("name", ""),
            created_at=data.get("created_at", _now_timestamp()),
            updated_at=data.get("updated_at", _now_timestamp()),
        )


@dataclass
class PendingSync:
    """A queued sync operation for an offline device."""

    id: UUID = field(default_factory=_uuid_factory)
    device_id: UUID = field(default_factory=_uuid_factory)
    list_ids: list[UUID] = field(default_factory=list)  # Empty = all applicable lists
    created_at: int = field(default_factory=_now_timestamp)
    expires_at: int = field(
        default_factory=lambda: _now_timestamp() + 7 * 24 * 60 * 60 * 1000
    )  # 7 days
    attempts: int = 0
    last_attempt: int | None = None

    def is_expired(self) -> bool:
        """Check if this pending sync has expired."""
        return _now_timestamp() > self.expires_at

    def record_attempt(self) -> None:
        """Record a sync attempt."""
        self.attempts += 1
        self.last_attempt = _now_timestamp()

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "id": str(self.id),
            "device_id": str(self.device_id),
            "list_ids": [str(lid) for lid in self.list_ids],
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "attempts": self.attempts,
            "last_attempt": self.last_attempt,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PendingSync:
        """Create from dictionary."""
        list_ids = [UUID(lid) if isinstance(lid, str) else lid for lid in data.get("list_ids", [])]
        return cls(
            id=UUID(data["id"]) if isinstance(data["id"], str) else data["id"],
            device_id=UUID(data["device_id"])
            if isinstance(data["device_id"], str)
            else data["device_id"],
            list_ids=list_ids,
            created_at=data.get("created_at", _now_timestamp()),
            expires_at=data.get("expires_at", _now_timestamp() + 7 * 24 * 60 * 60 * 1000),
            attempts=data.get("attempts", 0),
            last_attempt=data.get("last_attempt"),
        )


def create_todo_item(
    reminder: str,
    priority: int = 2,
    due_date: date | None = None,
    due_time: time | None = None,
    tags: list[str] | None = None,
    recurrence_type: str | None = None,
    recurrence_interval: int = 1,
    recurrence_end_date: date | None = None,
    recurrence_end_count: int | None = None,
    parent_id: UUID | None = None,
    estimated_pomodoros: int = 0,
    board_column: str = "",
) -> TodoItem:
    """Create a new todo item."""
    return TodoItem(
        reminder=reminder,
        priority=priority,
        due_date=due_date,
        due_time=due_time,
        tags=tags or [],
        recurrence_type=recurrence_type,
        recurrence_interval=recurrence_interval,
        recurrence_end_date=recurrence_end_date,
        recurrence_end_count=recurrence_end_count,
        parent_id=parent_id,
        estimated_pomodoros=estimated_pomodoros,
        board_column=board_column,
    )


def create_todo_list(name: str) -> TodoList:
    """Create a new todo list."""
    return TodoList(name=name)


def create_device(fingerprint: str, name: str = "") -> Device:
    """Create a new device."""
    return Device(fingerprint=fingerprint, name=name)


def create_sync_group(name: str) -> SyncGroup:
    """Create a new sync group."""
    return SyncGroup(name=name)


@dataclass
class FocusSession:
    """A recorded focus timer session."""

    id: UUID = field(default_factory=_uuid_factory)
    item_id: UUID = field(default_factory=_uuid_factory)
    list_id: UUID = field(default_factory=_uuid_factory)
    start_time: str = ""  # ISO 8601 datetime
    end_time: str = ""  # ISO 8601 datetime
    duration_seconds: int = 0
    completed: bool = True  # False if interrupted
    session_type: str = "work"  # "work" or "break"
    date: str = ""  # YYYY-MM-DD for easy grouping

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "id": str(self.id),
            "item_id": str(self.item_id),
            "list_id": str(self.list_id),
            "start_time": self.start_time,
            "end_time": self.end_time,
            "duration_seconds": self.duration_seconds,
            "completed": self.completed,
            "session_type": self.session_type,
            "date": self.date,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FocusSession:
        """Create from dictionary."""
        return cls(
            id=UUID(data["id"]) if isinstance(data["id"], str) else data["id"],
            item_id=UUID(data["item_id"]) if isinstance(data["item_id"], str) else data["item_id"],
            list_id=UUID(data["list_id"]) if isinstance(data["list_id"], str) else data["list_id"],
            start_time=data.get("start_time", ""),
            end_time=data.get("end_time", ""),
            duration_seconds=data.get("duration_seconds", 0),
            completed=data.get("completed", True),
            session_type=data.get("session_type", "work"),
            date=data.get("date", ""),
        )


def create_focus_session(
    item_id: UUID,
    list_id: UUID,
    start_time: str,
    end_time: str,
    duration_seconds: int,
    completed: bool = True,
    session_type: str = "work",
    date: str = "",
) -> FocusSession:
    """Create a new focus session record."""
    return FocusSession(
        item_id=item_id,
        list_id=list_id,
        start_time=start_time,
        end_time=end_time,
        duration_seconds=duration_seconds,
        completed=completed,
        session_type=session_type,
        date=date,
    )


def create_pending_sync(device_id: UUID, list_ids: list[UUID] | None = None) -> PendingSync:
    """Create a new pending sync for an offline device."""
    return PendingSync(device_id=device_id, list_ids=list_ids or [])


def _format_time(t: time, time_format: str = "system") -> str:
    """Format a time value respecting the configured format."""
    if time_format == "24h":
        return t.strftime("%H:%M")
    elif time_format == "12h":
        h = t.hour % 12 or 12
        return f"{h}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"
    else:  # "system" — detect from locale
        try:
            formatted = t.strftime("%X")  # Locale time, e.g. "14:30:00"
            # Strip seconds — find last colon-separated group of exactly 2 digits
            parts = formatted.rsplit(":", 1)
            if len(parts) == 2 and len(parts[1]) <= 2:
                return parts[0]
            # Handle "2:30:00 PM" → "2:30 PM"
            return parts[0] + parts[1][2:]
        except Exception:
            return t.strftime("%H:%M")


def _format_overdue_delta(due_date: date, due_time: time | None = None) -> str:
    """Format overdue duration. Two-unit for timed items, single-unit for date-only."""
    now = datetime.now()
    if due_time is not None:
        due_dt = datetime.combine(due_date, due_time)
    else:
        due_dt = datetime.combine(due_date + timedelta(days=1), time(0, 0))
    if now <= due_dt:
        return ""
    delta = now - due_dt
    total_minutes = int(delta.total_seconds() // 60)
    days = delta.days
    hours = (total_minutes % (24 * 60)) // 60
    minutes = total_minutes % 60
    if due_time is None:
        return f"Overdue ({(date.today() - due_date).days}d)"
    if days > 0:
        return f"Overdue ({days}d {hours}h)" if hours else f"Overdue ({days}d)"
    elif hours > 0:
        return f"Overdue ({hours}h {minutes}m)" if minutes else f"Overdue ({hours}h)"
    else:
        return f"Overdue ({max(minutes, 1)}m)"


def format_duration(minutes: int) -> str:
    """Format a duration in minutes at natural scale.

    <60 → "~Xm", <1440 → "~Xh Ym", <10080 → "~Xd",
    <43200 → "~Xw", <525600 → "~Xmo", else "~Xy".
    """
    if minutes < 60:
        return f"~{minutes}m"
    if minutes < 1440:
        h, m = divmod(minutes, 60)
        return f"~{h}h {m}m" if m else f"~{h}h"
    if minutes < 10080:
        d, rem = divmod(minutes, 1440)
        h = rem // 60
        return f"~{d}d {h}h" if h else f"~{d}d"
    if minutes < 43200:
        w, rem = divmod(minutes, 10080)
        d = rem // 1440
        return f"~{w}w {d}d" if d else f"~{w}w"
    if minutes < 525600:
        mo = minutes // 43200
        return f"~{mo}mo"
    y = minutes // 525600
    return f"~{y}y"


def _format_time_window(
    due_time: time | None,
    due_time_end: time | None,
    due_time_block: str | None,
    time_format: str,
) -> str:
    """Format a time window for display: specific time, range, or named block.

    A clock time takes precedence over a named block, as it does for
    reminders and on the calendar: the block is shown only for an item
    with no time of its own.
    """
    if due_time and due_time_end:
        return f" {_format_time(due_time, time_format)}-{_format_time(due_time_end, time_format)}"
    if due_time:
        return f" {_format_time(due_time, time_format)}"
    if due_time_block:
        # Named block with resolved range from config
        from .config import get_config

        block_label = due_time_block.replace("_", " ").title()
        try:
            block_range = get_config().time_blocks.block_range(due_time_block)
        except Exception:
            block_range = None
        if block_range is None:
            return f" ({block_label})"
        # Offsets are minutes from the midnight starting the block's day
        # and run past 1440 for a block that crosses midnight.
        start, end = block_range
        start_t = _format_time(time(start // 60 % 24, start % 60), time_format)
        end_t = _format_time(time(end // 60 % 24, end % 60), time_format)
        return f" ({block_label}, {start_t}-{end_t})"
    return ""


def format_due_date(
    due_date: date | None,
    complete: bool = False,
    due_time: time | None = None,
    time_format: str = "system",
    due_time_end: time | None = None,
    due_time_block: str | None = None,
) -> str:
    """Format due date for display: 'Today', 'Tomorrow', 'Overdue (2d)', 'Jan 15'.

    Args:
        due_date: The due date to format, or None.
        complete: Whether the item is completed. Completed items always show
            the absolute date instead of urgency text like "Today" or "Overdue".
        due_time: Optional time-of-day. When set, appended to date strings and
            enables sub-day overdue granularity.
        time_format: Time display format — "system", "12h", or "24h".
        due_time_end: Optional end of time range.
        due_time_block: Optional canonical time block name.
    """
    if due_date is None:
        return ""
    today = date.today()
    time_suffix = _format_time_window(due_time, due_time_end, due_time_block, time_format)
    if complete:
        if due_date.year == today.year:
            return due_date.strftime("%b %d") + time_suffix
        return due_date.strftime("%b %d, %Y") + time_suffix
    delta = (due_date - today).days
    if delta < 0:
        return _format_overdue_delta(due_date, due_time)
    elif delta == 0:
        # Check if timed item is past its time today
        if due_time is not None and datetime.now().time() > due_time:
            return _format_overdue_delta(due_date, due_time)
        return "Today" + time_suffix
    elif delta == 1:
        return "Tomorrow" + time_suffix
    elif delta < 7:
        return due_date.strftime("%A") + time_suffix
    elif due_date.year == today.year:
        return due_date.strftime("%b %d") + time_suffix
    else:
        return due_date.strftime("%b %d, %Y") + time_suffix


def is_overdue(due_date: date | None, due_time: time | None = None) -> bool:
    """Check if the due date (and optional time) is in the past."""
    if due_date is None:
        return False
    today = date.today()
    if due_date < today:
        return True
    if due_date == today and due_time is not None:
        return datetime.now().time() > due_time
    return False


def is_due_today(due_date: date | None) -> bool:
    """Check if the due date is today."""
    return due_date is not None and due_date == date.today()


def is_due_this_week(due_date: date | None) -> bool:
    """Check if the due date is within the next 7 days."""
    if due_date is None:
        return False
    today = date.today()
    return today <= due_date <= today + timedelta(days=7)


def logical_today(day_start_hour: int = 0) -> date:
    """Return the logical current date respecting the user's day boundary.

    If the current hour is before day_start_hour, the logical day is
    still yesterday. A night owl with day_start_hour=4 sees 2am as
    part of the previous day.

    Uses the module-level ``date.today()`` so tests can monkeypatch it,
    and ``datetime.now().hour`` for the hour check.
    """
    today = date.today()
    if day_start_hour > 0 and datetime.now().hour < day_start_hour:
        return today - timedelta(days=1)
    return today


# The longest one step of each kind of repeat can be, in days.
_LONGEST_STEP = {"daily": 1, "weekly": 7, "monthly": 31, "yearly": 366}


def recurrence_start(
    due_date: date | None, due_time: time | None, kind: str, interval: int
) -> tuple[date, time | None]:
    """Choose the first occurrence for a new recurring task."""
    if kind != "minutely" or due_time is not None:
        return due_date or date.today(), due_time

    now = datetime.now()
    first = now + timedelta(minutes=interval)
    # The parser defaults a recurrence to today. Carry the time across
    # midnight with its date, but keep a different day chosen by the user.
    if due_date is None or due_date == now.date():
        due_date = first.date()
    return due_date, first.time().replace(second=0, microsecond=0)


def recurrence_day_of(item: TodoItem) -> int | None:
    """The day of the month a monthly or yearly item is meant for: the 31st
    for one that is due on Nov 30 because November has no 31st.

    None where that is simply the day of its due date. ``recurrence_day``
    counts only while the due date is the last day of a month too short for
    it: a due date set to another day since then is meant as it is.
    """
    day, due = item.recurrence_day, item.due_date
    if day is None or due is None or item.recurrence_type not in ("monthly", "yearly"):
        return None
    last = calendar.monthrange(due.year, due.month)[1]
    return day if due.day == last < day else None


def keep_recurrence_day(local: TodoItem, remote: TodoItem) -> None:
    """Give an item received by sync the day of the month known here, where
    it came without one for the same due date: a device on a version
    before the field sends none, and would erase it."""
    if (
        remote.recurrence_day is None
        and remote.due_date == local.due_date
        and remote.recurrence_type == local.recurrence_type
    ):
        remote.recurrence_day = local.recurrence_day


def occurrence_date(
    start: date, recurrence_type: str, interval: int, steps: int, day: int | None = None
) -> date:
    """The date ``steps`` repeats after ``start``.

    ``day`` is the day of the month to keep to, where it is not that of
    ``start`` (``recurrence_day_of``). A month too short for it uses its
    last day, and the next month has the day itself again.
    """
    count = max(1, interval) * steps
    if recurrence_type == "daily":
        return start + timedelta(days=count)
    if recurrence_type == "weekly":
        return start + timedelta(weeks=count)
    if recurrence_type in ("monthly", "yearly"):
        months = start.month - 1 + (count if recurrence_type == "monthly" else 12 * count)
        year, month = start.year + months // 12, months % 12 + 1
        return date(year, month, min(day or start.day, calendar.monthrange(year, month)[1]))
    msg = f"Unknown recurrence type: {recurrence_type}"
    raise ValueError(msg)


def _steps_to(
    start: date, recurrence_type: str, interval: int, target: date, day: int | None = None
) -> int:
    """The fewest repeats after ``start``, at least one, that reach
    ``target`` or go past it."""
    longest = _LONGEST_STEP.get(recurrence_type, 1) * max(1, interval)
    steps = max(1, (target - start).days // longest)
    while occurrence_date(start, recurrence_type, interval, steps, day) < target:
        steps += 1
    return steps


def compute_next_due_date(
    current_due: date,
    recurrence_type: str,
    interval: int = 1,
    day: int | None = None,
) -> date:
    """Compute the next due date for a recurring item.

    Counted from the item's own due date, so that the pattern holds
    whenever this is worked out: the first occurrence after it that is
    today or later. ``day`` is as for ``occurrence_date``. For minutely
    recurrence, returns the date component of the next occurrence.
    """
    if recurrence_type == "minutely":
        return (datetime.now() + timedelta(minutes=interval)).date()
    steps = _steps_to(current_due, recurrence_type, interval, date.today(), day)
    return occurrence_date(current_due, recurrence_type, interval, steps, day)


def compute_next_due_datetime(
    current_due_date: date,
    current_due_time: time | None,
    recurrence_type: str,
    interval: int = 1,
    day: int | None = None,
) -> tuple[date, time | None]:
    """Compute next due date AND time for any recurrence type.

    For minutely: the first occurrence after the current one that is still
    ahead, counted from the current one. Without a due time to count from,
    interval minutes from now.
    For daily/weekly/monthly/yearly: delegates to compute_next_due_date
    and preserves the existing due_time.
    """
    if recurrence_type == "minutely":
        now, step = datetime.now(), timedelta(minutes=max(1, interval))
        if current_due_time is None:
            following = now + step
        else:
            due = datetime.combine(current_due_date, current_due_time)
            following = due + step * max(1, (now - due) // step + 1)
        return following.date(), following.time().replace(second=0, microsecond=0)
    next_date = compute_next_due_date(current_due_date, recurrence_type, interval, day)
    return next_date, current_due_time


def _minutely_rule(item: TodoItem) -> tuple[datetime, timedelta]:
    """When an item repeating by the minute is due, and how far apart its
    occurrences are."""
    assert item.due_date is not None  # narrowed by the callers
    due = datetime.combine(item.due_date, item.due_time or time(0, 0))
    step = timedelta(minutes=max(1, item.recurrence_interval))
    return due.replace(second=0, microsecond=0), step


def is_recurrence_ended(item: TodoItem, next_due: date | None = None) -> bool:
    """Whether completing an open recurring item now would be its last time.

    Asked before the completion is counted. An item that has been counted,
    or that moves on without being completed, is not asked this: its count
    is compared with the end count as it is.
    """
    if not item.is_recurring:
        return True
    if (
        item.recurrence_end_count is not None
        and item.recurrence_count + 1 >= item.recurrence_end_count
    ):
        return True
    return _is_past_end_date(item, next_due)


def _is_past_end_date(item: TodoItem, next_due: date | None) -> bool:
    """Whether an occurrence would come after the item's end date."""
    return (
        item.recurrence_end_date is not None
        and next_due is not None
        and next_due > item.recurrence_end_date
    )


def _was_closed_undone(item: TodoItem) -> bool:
    """Whether a completed recurring item was closed by its end date, its
    last occurrence missed, and not by somebody.

    ``advance_overdue_recurring`` closes one once its next occurrence would
    be due. Nobody completes that occurrence so late: the item has moved on
    or been closed by then.
    """
    if item.due_date is None or item.completed_at is None or item.recurrence_type is None:
        return False
    closed = datetime.fromtimestamp(item.completed_at / 1000)
    if item.recurrence_type == "minutely":
        due, step = _minutely_rule(item)
        return closed >= due + step and _is_past_end_date(item, (due + step).date())
    following = occurrence_date(
        item.due_date, item.recurrence_type, item.recurrence_interval, 1, recurrence_day_of(item)
    )
    return closed.date() >= following and _is_past_end_date(item, following)


def _move_to(item: TodoItem, due: date) -> None:
    """Give a recurring item its next due date, and keep the day of the
    month it is meant for where the date could not have it."""
    assert item.due_date is not None  # narrowed by the callers
    day = recurrence_day_of(item) or item.due_date.day
    monthly = item.recurrence_type in ("monthly", "yearly")
    item.due_date = due
    item.recurrence_day = day if monthly and due.day < day else None


def _mark_moved_on(item: TodoItem, when: datetime, last_change: int) -> None:
    """Date an item's move to another occurrence at ``when`` it was due to
    move, and not at the moment this device did it: the start of the day,
    or the occurrence itself for one repeating by the minute.

    Sync keeps the later of two changes: a device started in the evening
    must not undo what was done to the item on another one that day. The
    reminders tell the move from an edit by it (``has_just_moved_on``).
    """
    item.updated_at = max(int(when.timestamp() * 1000), last_change + 1)


def _start_of(day: date) -> datetime:
    return datetime.combine(day, time(0, 0))


def has_just_moved_on(item: TodoItem) -> bool:
    """Whether the last change to a recurring item was its move to the
    occurrence it is at, on the day of that occurrence."""
    if not item.is_recurring or item.due_date is None:
        return False
    return item.updated_at == int(datetime.combine(item.due_date, time(0, 0)).timestamp() * 1000)


def was_moved_by_hand(item: TodoItem, occurrence: datetime, at: datetime, missed: int) -> bool:
    """Whether somebody gave an item another time than ``occurrence``.

    ``at`` and ``missed`` are as for ``went_by_undone``. A recurring item
    that left the occurrence by itself was not moved by hand, also where
    another device's count of the missed ones came with a sync and does
    not fit the one given.
    """
    if at == occurrence:
        return False
    if not occurrences_since(item, occurrence, at):
        return True
    by_itself = has_just_moved_on(item) or item.updated_at == int(at.timestamp() * 1000)
    return not by_itself and item.missed_recurrences <= missed


def occurrences_since(item: TodoItem, earlier: datetime, at: datetime) -> int:
    """How many occurrences a recurring item, now at the one of ``at``, is
    past the one of ``earlier``; 0 where that is not an earlier one of its.

    ``at`` is the item's due time, or the start of its time block.
    """
    if item.due_date is None or item.recurrence_type is None or earlier >= at:
        return 0
    if item.recurrence_type == "minutely":
        steps, rest = divmod(at - earlier, timedelta(minutes=max(1, item.recurrence_interval)))
        return 0 if rest else steps
    if earlier.time() != at.time():
        return 0
    rule = (earlier.date(), item.recurrence_type, item.recurrence_interval)
    day = recurrence_day_of(item) or item.due_date.day
    steps = _steps_to(*rule, item.due_date, day)
    return steps if occurrence_date(*rule, steps, day) == item.due_date else 0


def went_by_undone(item: TodoItem, occurrence: datetime, at: datetime, missed: int) -> bool:
    """Whether a recurring item has left ``occurrence`` without anybody
    completing it or moving the item by hand.

    ``missed`` is the item's count of missed occurrences while it was at
    that one, and ``at`` as for ``occurrences_since``. Leaving an
    occurrence undone adds it to the count, and nothing else does.
    """
    left = occurrences_since(item, occurrence, at)
    since = item.missed_recurrences - missed
    if not item.complete:
        return 0 < left == since
    # Closed by its end date, which leaves it at its last occurrence
    return (left > 0 or occurrence == at) and since > left and _was_closed_undone(item)


def complete_past_occurrence(item: TodoItem, occurrence: datetime) -> None:
    """Count an occurrence that went by undone as completed, not missed.

    The item stays as it is for the occurrence it is at. Where the
    completed one was the last, of a number of times or before the end
    date, the item is complete at that one.
    """
    assert item.due_date is not None and item.recurrence_type is not None
    item.recurrence_count += 1
    item.missed_recurrences = max(0, item.missed_recurrences - 1)
    times = item.recurrence_end_count
    closed_at_it = item.complete and occurrence.date() == item.due_date
    if item.recurrence_type == "minutely":
        closed_at_it = closed_at_it and occurrence == _minutely_rule(item)[0]
    if closed_at_it or (times is not None and item.recurrence_count >= times):
        interval = max(1, item.recurrence_interval)
        if item.recurrence_type == "minutely":
            item.due_time = occurrence.time()
            until = occurrence + timedelta(minutes=interval)
        else:
            day = recurrence_day_of(item) or item.due_date.day
            monthly = item.recurrence_type in ("monthly", "yearly")
            item.recurrence_day = day if monthly and occurrence.day < day else None
            until = _start_of(
                occurrence_date(occurrence.date(), item.recurrence_type, interval, 1, day)
            )
        item.due_date = occurrence.date()
        item.complete = True
        # Within the occurrence's own time: later is how an item closed
        # undone is told (_was_closed_undone).
        item.completed_at = min(_now_timestamp(), int(until.timestamp() * 1000) - 1)
    item.mark_updated()


def advance_overdue_recurring(item: TodoItem) -> bool:
    """Move a recurring item left open to the occurrence it should be at.

    Returns True if the item was modified, False otherwise.
    Does NOT increment recurrence_count (that tracks completions only).
    Increments missed_recurrences by the occurrences gone by. An item to be
    done a number of times is not ended by missing one, the last included.

    The item stays open and overdue until the day of its next occurrence,
    so that completing it late completes the occurrence it was due for.
    It then moves to the latest occurrence that is not after today: the
    same one whether or not the application was running meanwhile.

    One repeating by the minute does the same by the minute: it stays at
    an occurrence until the next one comes, and moves to the latest that
    has come.
    """
    if not item.is_recurring or item.complete:
        return False
    if item.due_date is None or item.recurrence_type is None:
        return False
    if not is_overdue(item.due_date, item.due_time):
        return False
    # Don't advance if recurrence already exhausted by count
    if item.recurrence_end_count is not None and item.recurrence_count >= item.recurrence_end_count:
        return False

    last_change = item.updated_at
    if item.recurrence_type == "minutely":
        due, step = _minutely_rule(item)
        gone_by = (datetime.now() - due) // step
        if gone_by < 1:
            return False  # The next occurrence is still ahead
        moved_on_to = due + step * gone_by
        if _is_past_end_date(item, moved_on_to.date()):
            # Closed when the first one after the end date was due
            assert item.recurrence_end_date is not None
            missed = -((due - _start_of(item.recurrence_end_date + timedelta(days=1))) // step)
            item.set_complete(True)
            item.missed_recurrences += missed
            _mark_moved_on(item, due + step * missed, last_change)
            return True
        item.due_date, item.due_time = moved_on_to.date(), moved_on_to.time()
        item.missed_recurrences += gone_by
        _mark_moved_on(item, moved_on_to, last_change)
        return True

    rule = (item.due_date, item.recurrence_type, item.recurrence_interval)
    day = recurrence_day_of(item)
    gone_by = _steps_to(*rule, date.today() + timedelta(days=1), day) - 1
    if gone_by == 0:
        return False  # The next occurrence is still ahead

    moved_to = occurrence_date(*rule, gone_by, day)
    if item.recurrence_end_date is not None and moved_to > item.recurrence_end_date:
        # Recurrence expired while missed — mark as complete, the day
        # after which it would have gone on
        missed = _steps_to(*rule, item.recurrence_end_date + timedelta(days=1), day)
        item.set_complete(True)
        item.missed_recurrences += missed
        _mark_moved_on(item, _start_of(occurrence_date(*rule, missed, day)), last_change)
        return True

    _move_to(item, moved_to)
    item.missed_recurrences += gone_by
    _mark_moved_on(item, _start_of(moved_to), last_change)
    return True


def cycle_completed_recurring(item: TodoItem, todo_list: TodoList, day_start_hour: int = 0) -> bool:
    """Cycle a completed recurring item to its next occurrence when due.

    After the user completes a recurring item, it stays complete for the
    rest of the day it was due, or of the day it was completed if that is
    later. It is then reset for its next occurrence: complete→False,
    due_date advanced, board_column reset, and all subtask completions
    cleared. An item completed late does not hold up an occurrence that is
    due today.

    One repeating by the minute stays complete until the next occurrence
    after the one it was completed for, or after the moment it was
    completed if that is later, and is then open for that occurrence.

    Returns True if the item was cycled, False otherwise.
    """
    if not item.is_recurring or not item.complete:
        return False
    if item.due_date is None or item.recurrence_type is None:
        return False
    # Don't cycle if recurrence is exhausted
    if item.recurrence_end_count is not None and item.recurrence_count >= item.recurrence_end_count:
        return False

    today = logical_today(day_start_hour)

    last_change = item.updated_at
    reset_at: datetime  # When the item was due to be reset
    next_time: time | None
    if item.recurrence_type == "minutely":
        now = datetime.now()
        due, step = _minutely_rule(item)
        covered = due
        if item.completed_at is not None:
            covered = max(due, min(now, datetime.fromtimestamp(item.completed_at / 1000)))
        reset_at = due + step * ((covered - due) // step + 1)
        if reset_at > now:
            return False  # The next occurrence is still ahead — stay complete
        next_date, next_time = reset_at.date(), reset_at.time()
    else:
        # For daily+ recurrence, only cycle when the due date has passed
        if item.due_date >= today:
            return False  # Still the same logical day — stay complete
        next_date, next_time = (
            occurrence_date(
                item.due_date,
                item.recurrence_type,
                item.recurrence_interval,
                1,
                recurrence_day_of(item),
            ),
            item.due_time,
        )
        last_day = item.due_date
        if item.completed_at is not None:
            last_day = max(last_day, datetime.fromtimestamp(item.completed_at / 1000).date())
        if last_day >= today and next_date > today:
            return False  # Completed late, today — stay complete
        reset_at = _start_of(min(next_date, last_day + timedelta(days=1)))

    if _is_past_end_date(item, next_date):
        return False  # Recurrence ended — stay complete permanently

    # Cycle to next occurrence — clear completed_at since this is a fresh cycle
    item.set_complete(False)
    _move_to(item, next_date)
    if next_time is not None:
        item.due_time = next_time

    # Reset board column — items with work history go to progress, else inbox
    cols = todo_list.board_columns
    if cols and item.board_column == cols[-1]:
        first_col = cols[0]
        if len(cols) >= 3:
            # Check for work indicators (pomodoro time or completed subtasks)
            has_work = item.time_spent > 0
            if not has_work:
                has_work = any(
                    c.parent_id == item.id and not c.deleted and c.complete
                    for c in todo_list.items.values()
                )
            progress_col = next((c for c in cols[1:-1] if c == "In Progress"), cols[1])
            item.board_column = progress_col if has_work else first_col
        else:
            item.board_column = first_col

    # Reset subtask completions (only non-recurring subtasks — independently
    # recurring subtasks cycle on their own schedule)
    for child in todo_list.items.values():
        if (
            child.parent_id == item.id
            and not child.deleted
            and child.complete
            and not child.is_recurring
        ):
            child.set_complete(False)

    _mark_moved_on(item, reset_at, last_change)
    # Occurrences after that one may have gone by with the application
    # not running.
    advance_overdue_recurring(item)
    return True


def advance_all_overdue_recurring(database: Database) -> int:
    """Scan all lists and auto-advance overdue recurring items.

    Handles two cases:
    1. Incomplete overdue items → advance due date (existing behavior)
    2. Completed recurring items whose next occurrence is due → cycle them

    Returns the number of items that were advanced or cycled.
    """
    advanced_count = 0
    for todo_list in database.active_lists():
        list_changed = False
        for item in list(todo_list.active_items()):
            if advance_overdue_recurring(item) or cycle_completed_recurring(item, todo_list):
                advanced_count += 1
                list_changed = True
        if list_changed:
            todo_list.mark_updated()
    return advanced_count


def _format_minutes_interval(minutes: int) -> str:
    """Format a minute interval smartly: 60→'hour', 240→'4 hours', 30→'30 min'."""
    if minutes >= 60 and minutes % 60 == 0:
        hours = minutes // 60
        return f"{hours} hour{'s' if hours != 1 else ''}"
    if minutes > 60:
        hours = minutes // 60
        mins = minutes % 60
        return f"{hours}h {mins}m"
    return f"{minutes} min"


def format_recurrence(item: TodoItem) -> str:
    """Format recurrence rule for display (e.g., 'Every day', 'Every 30 min')."""
    if not item.is_recurring or item.recurrence_type is None:
        return ""
    if item.recurrence_type == "minutely":
        text = f"Every {_format_minutes_interval(item.recurrence_interval)}"
    else:
        type_singular = {
            "daily": "day",
            "weekly": "week",
            "monthly": "month",
            "yearly": "year",
        }
        type_plural = {
            "daily": "days",
            "weekly": "weeks",
            "monthly": "months",
            "yearly": "years",
        }
        if item.recurrence_interval == 1:
            text = f"Every {type_singular.get(item.recurrence_type, item.recurrence_type)}"
        else:
            text = (
                f"Every {item.recurrence_interval} "
                f"{type_plural.get(item.recurrence_type, item.recurrence_type)}"
            )
    if item.recurrence_end_count is not None:
        text += f" ({item.recurrence_count}/{item.recurrence_end_count} completed)"
    elif item.recurrence_end_date is not None:
        text += f" (until {item.recurrence_end_date.strftime('%b %d, %Y')})"
    if item.missed_recurrences > 0:
        text += f" ({item.missed_recurrences} missed)"
    return text


def recurrence_label(recurrence_type: str, interval: int) -> str:
    """How often a repeat comes: "Daily", "Every 2 days", "Every 2 hours"."""
    if recurrence_type == "minutely":
        return f"Every {_format_minutes_interval(interval)}"
    labels = {"daily": "Daily", "weekly": "Weekly", "monthly": "Monthly", "yearly": "Yearly"}
    if interval == 1:
        return labels.get(recurrence_type, recurrence_type)
    units = {"daily": "days", "weekly": "weeks", "monthly": "months", "yearly": "years"}
    return f"Every {interval} {units.get(recurrence_type, '')}"


def format_recurrence_short(item: TodoItem) -> str:
    """Compact recurrence display for cards and badges."""
    if not item.is_recurring or item.recurrence_type is None:
        return ""
    return recurrence_label(item.recurrence_type, item.recurrence_interval)


def build_rich_tooltip(
    item: TodoItem,
    time_format: str = "system",
    status_label: str | None = None,
    theme_colors: dict[str, str] | None = None,
) -> str:
    """Build a comprehensive HTML tooltip showing all task metadata.

    Designed to give the user full visibility into a task's configuration
    from any view (list, kanban, calendar) without needing a database tool.
    Includes every field that affects the task's visual representation:
    priority, status, due date/time, estimates, recurrence, tags, timing,
    creation date, and board column.

    ``status_label`` is the calendar-legend lifecycle name (Future / In
    progress / Due soon / Overdue / Completed) as a pre-rendered string.
    Passed in by the calendar bar tooltip builder so low-vision users get
    the legend's color-coded state in words — WCAG 1.4.1 requires the
    color distinction to be reinforced by a non-color channel somewhere,
    and the tooltip is the natural home. Callers that don't compute a
    BarState (list view, kanban) pass None and the line is omitted.

    Fields that are unset or at default values are omitted to keep the
    tooltip clean. The result is HTML suitable for Qt's rich-text tooltip
    rendering.

    ``theme_colors`` is the active palette dict (typically passed in from
    ``themes.get_colors()``); when supplied, semantic spans inside the
    tooltip pull their foreground from the palette so the rendered colors
    track the active theme. ``None`` is accepted for backward compatibility
    with non-Qt callers (tests) and falls back to plain ``<b>`` emphasis
    without color.
    """
    from datetime import datetime as _dt

    overdue_color = (theme_colors or {}).get("due_overdue")

    lines: list[str] = []

    # Title
    lines.append(f"<b>{_html_escape(item.reminder)}</b>")

    # Calendar lifecycle state, rendered just under the title so it's the
    # first thing the eye hits.
    if status_label is not None:
        lines.append(f"Status: <b>{_html_escape(status_label)}</b>")

    # Priority + status line
    prio_names = {1: "High", 2: "Normal", 3: "Low"}
    prio = prio_names.get(item.priority, "Normal")
    if item.complete:
        status = "Complete"
        if item.completed_at is not None:
            completed_dt = _dt.fromtimestamp(item.completed_at / 1000)
            status += f" ({completed_dt.strftime('%b %d at %I:%M %p')})"
    else:
        status = "Active"
    lines.append(f"Priority: <b>{prio}</b> · {status}")

    # Due date/time
    if item.due_date is not None:
        due_str = item.due_date.strftime("%a, %b %d %Y")
        if item.due_time is not None:
            due_str += f" at {item.due_time.strftime('%I:%M %p').lstrip('0')}"
            if item.due_time_end is not None:
                due_str += f" \u2013 {item.due_time_end.strftime('%I:%M %p').lstrip('0')}"
        else:
            due_str += " (all day)"
        if item.due_time_block:
            block_label = item.due_time_block.replace("_", " ").title()
            due_str += f" [{block_label}]"
        lines.append(f"Due: {due_str}")

        # Overdue indicator for active items
        if not item.complete and item.due_date < date.today():
            overdue = _format_overdue_delta(item.due_date, item.due_time)
            if overdue:
                if overdue_color:
                    lines.append(
                        f"<span style='color:{overdue_color}'>{_html_escape(overdue)}</span>"
                    )
                else:
                    lines.append(f"<b>{_html_escape(overdue)}</b>")

    # Estimates
    est_parts: list[str] = []
    if item.estimated_minutes > 0:
        est_parts.append(f"{item.estimated_minutes} min direct")
    if item.estimated_pomodoros > 0:
        per_work = item.work_duration if item.work_duration > 0 else 25
        total = item.estimated_pomodoros * per_work
        pom_str = f"{item.estimated_pomodoros} pom \u00d7 {per_work} min = {total} min"
        if item.work_duration > 0:
            pom_str += " (custom)"
        est_parts.append(pom_str)
    if est_parts:
        lines.append(f"Estimate: {' · '.join(est_parts)}")
    elif item.due_time is not None and item.due_date is not None:
        lines.append("Estimate: <i>none (1h deadline clamp)</i>")

    # Recurrence
    if item.recurrence_type:
        rec_str = recurrence_label(item.recurrence_type, item.recurrence_interval)
        if item.recurrence_end_date:
            rec_str += f" until {item.recurrence_end_date.strftime('%b %d, %Y')}"
        if item.recurrence_end_count is not None:
            rec_str += f" ({item.recurrence_count}/{item.recurrence_end_count} done)"
        if item.missed_recurrences > 0:
            rec_str += f" · {item.missed_recurrences} missed"
        lines.append(f"Recurrence: {rec_str}")

    # Tags
    if item.tags:
        lines.append(f"Tags: {', '.join(item.tags)}")

    # Time spent
    if item.time_spent > 0 or item.pomodoro_count > 0:
        spent_min = item.time_spent // 60
        spent_str = format_duration(spent_min) if spent_min > 0 else "0m"
        sessions = f"{item.pomodoro_count} session{'s' if item.pomodoro_count != 1 else ''}"
        lines.append(f"Time spent: {spent_str} ({sessions})")

    # Event date
    if item.event_date:
        lines.append(f"Event: {item.event_date.strftime('%a, %b %d %Y')}")

    # Board column
    if item.board_column:
        lines.append(f"Board: {item.board_column}")

    # Subtask indicator
    if item.parent_id is not None:
        lines.append("<i>Subtask</i>")

    # Conditions
    if item.conditions:
        cond_strs = [f"{c.get('type', '')}: {c.get('expression', '')}" for c in item.conditions]
        lines.append(f"Conditions: {'; '.join(cond_strs)}")

    # Created date
    created_dt = _dt.fromtimestamp(item.created_at / 1000)
    # The muted color comes from the theme, as the overdue color does;
    # a caller without a theme gets the line in the ordinary color.
    created = f"Created {created_dt.strftime('%b %d, %Y')} · ID: {str(item.id)[:8]}"
    muted_color = (theme_colors or {}).get("completed_text")
    if muted_color:
        lines.append(f"<span style='color:{muted_color}'>{created}</span>")
    else:
        lines.append(created)

    return "<br>".join(lines)


def _html_escape(text: str) -> str:
    """Minimal HTML escaping for tooltip content."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def format_next_occurrence(item: TodoItem, time_format: str = "system") -> str:
    """Format when the next occurrence is due for display."""
    if not item.is_recurring or item.recurrence_type is None or item.due_date is None:
        return ""
    if item.recurrence_end_count is not None and item.recurrence_count >= item.recurrence_end_count:
        return ""
    next_date, next_time = compute_next_due_datetime(
        item.due_date,
        item.due_time,
        item.recurrence_type,
        item.recurrence_interval,
        recurrence_day_of(item),
    )
    prefix = "Resets" if item.complete else "Next"
    date_str = format_due_date(next_date, due_time=next_time, time_format=time_format)
    return f"{prefix}: {date_str}"
