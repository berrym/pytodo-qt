"""database.py

SQLite storage layer for pytodo-qt.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from .logger import Logger
from .models import (
    Database,
    Device,
    FocusSession,
    PendingSync,
    SyncGroup,
    TodoItem,
    TodoList,
)
from .reminder_outcomes import ReminderOutcome, settle

if TYPE_CHECKING:
    pass

logger = Logger(__name__)

# Schema version for SQLite database (continues from JSON schema_version=2)
SCHEMA_VERSION = 32

# SQL statements for schema creation
_CREATE_METADATA_TABLE = """
CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT
)
"""

_CREATE_LISTS_TABLE = """
CREATE TABLE IF NOT EXISTS lists (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0,
    private INTEGER NOT NULL DEFAULT 0,
    board_columns TEXT
)
"""

_CREATE_ITEMS_TABLE = """
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    list_id TEXT NOT NULL,
    reminder TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 2,
    complete INTEGER NOT NULL DEFAULT 0,
    due_date TEXT,
    due_time TEXT,
    tags TEXT,
    recurrence_type TEXT,
    recurrence_interval INTEGER NOT NULL DEFAULT 1,
    recurrence_end_date TEXT,
    recurrence_end_count INTEGER,
    recurrence_count INTEGER NOT NULL DEFAULT 0,
    missed_recurrences INTEGER NOT NULL DEFAULT 0,
    recurrence_day INTEGER,
    time_spent INTEGER NOT NULL DEFAULT 0,
    pomodoro_count INTEGER NOT NULL DEFAULT 0,
    estimated_pomodoros INTEGER NOT NULL DEFAULT 0,
    estimated_minutes INTEGER NOT NULL DEFAULT 0,
    work_duration INTEGER NOT NULL DEFAULT 0,
    break_duration INTEGER NOT NULL DEFAULT 0,
    long_break_duration INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0,
    parent_id TEXT,
    board_column TEXT NOT NULL DEFAULT '',
    due_time_end TEXT,
    due_time_block TEXT,
    event_date TEXT,
    remind_before_days INTEGER NOT NULL DEFAULT 0,
    reminder_cadence TEXT NOT NULL DEFAULT 'none',
    -- Unused. Builds through v0.3.11b8 still name this column when
    -- saving an item, so it stays until they are no longer in use.
    notified_at INTEGER NOT NULL DEFAULT 0,
    conditions TEXT,
    completed_at INTEGER,
    FOREIGN KEY (list_id) REFERENCES lists(id)
)
"""

_CREATE_DEVICES_TABLE = """
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    first_seen INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    last_address TEXT,
    trust_level TEXT NOT NULL DEFAULT 'normal',
    approved INTEGER NOT NULL DEFAULT 0
)
"""

_CREATE_SYNC_GROUPS_TABLE = """
CREATE TABLE IF NOT EXISTS sync_groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
)
"""

_CREATE_DEVICE_GROUPS_TABLE = """
CREATE TABLE IF NOT EXISTS device_groups (
    device_id TEXT NOT NULL,
    group_id TEXT NOT NULL,
    PRIMARY KEY (device_id, group_id),
    FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE,
    FOREIGN KEY (group_id) REFERENCES sync_groups(id) ON DELETE CASCADE
)
"""

_CREATE_LIST_SYNC_RULES_TABLE = """
CREATE TABLE IF NOT EXISTS list_sync_rules (
    list_id TEXT NOT NULL,
    group_id TEXT NOT NULL,
    PRIMARY KEY (list_id, group_id),
    FOREIGN KEY (list_id) REFERENCES lists(id) ON DELETE CASCADE,
    FOREIGN KEY (group_id) REFERENCES sync_groups(id) ON DELETE CASCADE
)
"""

# The lists that sync with selected groups only; every other list syncs
# with every device. The groups are in list_sync_rules, which can be empty
# for a list named here: it then syncs with no device.
#
# Not a column of lists, and no foreign key: versions through v0.3.11b8
# replace the row of every list they save. That would reset the column, or
# delete the row here, and the list would sync with every device again.
_CREATE_SELECTED_GROUP_LISTS_TABLE = """
CREATE TABLE IF NOT EXISTS selected_group_lists (
    list_id TEXT PRIMARY KEY
)
"""

_CREATE_PENDING_SYNCS_TABLE = """
CREATE TABLE IF NOT EXISTS pending_syncs (
    id TEXT PRIMARY KEY,
    device_id TEXT NOT NULL,
    list_ids TEXT,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_attempt INTEGER,
    FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
)
"""

_CREATE_FOCUS_SESSIONS_TABLE = """
CREATE TABLE IF NOT EXISTS focus_sessions (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL,
    list_id TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    duration_seconds INTEGER NOT NULL,
    completed INTEGER NOT NULL DEFAULT 1,
    session_type TEXT NOT NULL DEFAULT 'work',
    date TEXT NOT NULL
)
"""

# Which notifications have already fired, keyed by item, kind and
# occurrence. Local to this device: sync exchanges items and lists over
# the protocol, never database tables, so each device keeps its own
# record and notifying never touches synced data. item_id is the empty
# string for notifications that are not about a single item.
_CREATE_NOTIFICATION_LOG_TABLE = """
CREATE TABLE IF NOT EXISTS notification_log (
    item_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    occurrence TEXT NOT NULL,
    fired_at INTEGER NOT NULL,
    PRIMARY KEY (item_id, kind, occurrence)
)
"""

# Every item that has had a notification of its own, with the time of
# the first. The log above is pruned as it ages; this is not, so that an
# item counts as notified for as long as it exists. Local to this device
# for the same reason as the log.
_CREATE_NOTIFIED_ITEMS_TABLE = """
CREATE TABLE IF NOT EXISTS notified_items (
    item_id TEXT PRIMARY KEY,
    first_fired_at INTEGER NOT NULL
)
"""

# Reminders put off with Snooze on their notification (#60), keyed as
# the notification log is, by item, kind and occurrence. ``until`` is an
# absolute moment, seconds since the epoch: a change of clock or time
# zone does not move it. ``missed`` is how many occurrences the item had
# missed by then: one more once it leaves this one undone, which its
# reminder outlives (#194). NULL where an earlier version wrote the row.
# Local to this device, as the log is: a snooze is when this device
# reminds, not a change to the item.
_CREATE_SNOOZED_REMINDERS_TABLE = """
CREATE TABLE IF NOT EXISTS snoozed_reminders (
    item_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    occurrence TEXT NOT NULL,
    until REAL NOT NULL,
    missed INTEGER,
    PRIMARY KEY (item_id, kind, occurrence)
)
"""

# What followed each lead reminder that was shown (#64): when, if ever, the
# task was done. No text of the task is kept, and a row goes 30 days after
# its reminder. Times are ms since the epoch. Local to this device, as the
# log is.
_CREATE_REMINDER_OUTCOMES_TABLE = """
CREATE TABLE IF NOT EXISTS reminder_outcomes (
    item_id TEXT NOT NULL,
    due_at INTEGER NOT NULL,
    shown_at INTEGER NOT NULL,
    done_at INTEGER,
    done_for INTEGER,
    PRIMARY KEY (item_id, due_at)
)
"""

# The id of every item the web page has added (Database.web_added_ids).
# No row is ever removed: an id is created once, however late a second
# delivery of its add arrives.
_CREATE_WEB_ADDED_ITEMS_TABLE = """
CREATE TABLE IF NOT EXISTS web_added_items (
    item_id TEXT PRIMARY KEY,
    added_at INTEGER NOT NULL
)
"""

# For each item, the ids of the changes the web page last made to it
# (Database.web_change_ids), in the order they were applied.
_CREATE_WEB_APPLIED_CHANGES_TABLE = """
CREATE TABLE IF NOT EXISTS web_applied_changes (
    item_id TEXT NOT NULL,
    change_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    PRIMARY KEY (item_id, change_id)
)
"""

_CREATE_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_lists_deleted ON lists(deleted)",
    "CREATE INDEX IF NOT EXISTS idx_lists_name ON lists(name)",
    "CREATE INDEX IF NOT EXISTS idx_items_list_id ON items(list_id)",
    "CREATE INDEX IF NOT EXISTS idx_items_deleted ON items(deleted)",
    "CREATE INDEX IF NOT EXISTS idx_items_complete ON items(complete)",
    "CREATE INDEX IF NOT EXISTS idx_items_priority ON items(priority)",
    # Sync groups indexes
    "CREATE INDEX IF NOT EXISTS idx_devices_fingerprint ON devices(fingerprint)",
    "CREATE INDEX IF NOT EXISTS idx_devices_trust_level ON devices(trust_level)",
    "CREATE INDEX IF NOT EXISTS idx_device_groups_device_id ON device_groups(device_id)",
    "CREATE INDEX IF NOT EXISTS idx_device_groups_group_id ON device_groups(group_id)",
    "CREATE INDEX IF NOT EXISTS idx_list_sync_rules_list_id ON list_sync_rules(list_id)",
    "CREATE INDEX IF NOT EXISTS idx_list_sync_rules_group_id ON list_sync_rules(group_id)",
    "CREATE INDEX IF NOT EXISTS idx_pending_syncs_device_id ON pending_syncs(device_id)",
    "CREATE INDEX IF NOT EXISTS idx_pending_syncs_expires_at ON pending_syncs(expires_at)",
    # Focus sessions indexes
    "CREATE INDEX IF NOT EXISTS idx_focus_sessions_item_id ON focus_sessions(item_id)",
    "CREATE INDEX IF NOT EXISTS idx_focus_sessions_date ON focus_sessions(date)",
]

# Indexes that require schema v6 or later (due_date column)
_CREATE_INDEXES_V6 = [
    "CREATE INDEX IF NOT EXISTS idx_items_due_date ON items(due_date)",
]


class DatabaseError(Exception):
    """Base exception for database errors."""

    pass


class DatabaseStorage:
    """SQLite-backed storage for todo data."""

    def __init__(self, db_path: Path) -> None:
        """Initialize database storage.

        Args:
            db_path: Path to SQLite database file
        """
        self.db_path = db_path
        self._connection: sqlite3.Connection | None = None

    def open(self) -> None:
        """Open database connection and ensure schema exists."""
        if self._connection is not None:
            return

        # Ensure parent directory exists
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self._connection = sqlite3.connect(
            self.db_path,
            check_same_thread=False,
            isolation_level=None,  # Autocommit mode, we manage transactions manually
        )
        self._connection.row_factory = sqlite3.Row

        # Enable foreign keys and WAL mode
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA journal_mode = WAL")
        # What is deleted is overwritten with zeros, not left in free
        # pages, where a copy of the file would keep it.
        self._connection.execute("PRAGMA secure_delete = ON")

        self._create_schema()
        logger.log.info("Opened database: %s", self.db_path)

    def close(self) -> None:
        """Close database connection."""
        if self._connection is not None:
            self._connection.close()
            self._connection = None
            logger.log.info("Closed database: %s", self.db_path)

    @property
    def connection(self) -> sqlite3.Connection:
        """Get the database connection, opening if necessary."""
        if self._connection is None:
            self.open()
        return self._connection  # ty: ignore[invalid-explicit-return]

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection]:
        """Context manager for transactions.

        Usage:
            with storage.transaction() as conn:
                conn.execute(...)
                conn.execute(...)
            # Commits on success, rolls back on exception
        """
        conn = self.connection
        conn.execute("BEGIN")
        try:
            yield conn
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def _create_schema(self) -> None:
        """Create database schema if it doesn't exist."""
        conn = self.connection

        # Core tables
        conn.execute(_CREATE_METADATA_TABLE)
        conn.execute(_CREATE_LISTS_TABLE)
        conn.execute(_CREATE_ITEMS_TABLE)

        # Sync groups tables
        conn.execute(_CREATE_DEVICES_TABLE)
        conn.execute(_CREATE_SYNC_GROUPS_TABLE)
        conn.execute(_CREATE_DEVICE_GROUPS_TABLE)
        conn.execute(_CREATE_LIST_SYNC_RULES_TABLE)
        conn.execute(_CREATE_SELECTED_GROUP_LISTS_TABLE)
        conn.execute(_CREATE_PENDING_SYNCS_TABLE)
        conn.execute(_CREATE_FOCUS_SESSIONS_TABLE)
        conn.execute(_CREATE_NOTIFICATION_LOG_TABLE)
        conn.execute(_CREATE_NOTIFIED_ITEMS_TABLE)
        conn.execute(_CREATE_SNOOZED_REMINDERS_TABLE)
        conn.execute(_CREATE_REMINDER_OUTCOMES_TABLE)
        conn.execute(_CREATE_WEB_ADDED_ITEMS_TABLE)
        conn.execute(_CREATE_WEB_APPLIED_CHANGES_TABLE)

        for index_sql in _CREATE_INDEXES:
            conn.execute(index_sql)

        # Set schema version if not present
        cursor = conn.execute("SELECT value FROM metadata WHERE key = 'schema_version'")
        if cursor.fetchone() is None:
            conn.execute(
                "INSERT INTO metadata (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )

        # Run migrations if needed
        self._migrate_schema_3_to_4()
        self._migrate_schema_4_to_5()
        self._migrate_schema_5_to_6()
        self._migrate_schema_6_to_7()
        self._migrate_schema_7_to_8()
        self._migrate_schema_8_to_9()
        self._migrate_schema_9_to_10()
        self._migrate_schema_10_to_11()
        self._migrate_schema_11_to_12()
        self._migrate_schema_12_to_13()
        self._migrate_schema_13_to_14()
        self._migrate_schema_14_to_15()
        self._migrate_schema_15_to_16()
        self._migrate_schema_16_to_17()
        self._migrate_schema_17_to_18()
        self._migrate_schema_18_to_19()
        self._migrate_schema_to_21()
        self._migrate_schema_to_22()
        self._migrate_schema_to_23()
        self._migrate_schema_to_24()
        self._migrate_schema_to_25()
        self._migrate_schema_to_26()
        self._migrate_schema_to_27()
        self._migrate_schema_to_28()
        self._migrate_schema_to_29()
        self._migrate_schema_to_30()
        self._migrate_schema_to_31()
        self._migrate_schema_to_32()

        # Each time, not once: an earlier version that had the file open in
        # between adds rules without the mark.
        conn.execute(
            "INSERT OR IGNORE INTO selected_group_lists (list_id) "
            "SELECT DISTINCT list_id FROM list_sync_rules"
        )

        # Create v6+ indexes (after migration ensures due_date column exists)
        for index_sql in _CREATE_INDEXES_V6:
            conn.execute(index_sql)

        # Create v11+ indexes (after migration ensures parent_id column exists)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_parent_id ON items(parent_id)")

        logger.log.debug("Database schema initialized")

    def _migrate_schema_3_to_4(self) -> None:
        """Migrate schema from version 3 to 4 (add private column)."""
        current_version = self.get_schema_version()
        if current_version >= 4:
            return

        cursor = self.connection.execute("PRAGMA table_info(lists)")
        columns = [row[1] for row in cursor.fetchall()]

        if "private" not in columns:
            self.connection.execute(
                "ALTER TABLE lists ADD COLUMN private INTEGER NOT NULL DEFAULT 0"
            )
            logger.log.info("Migrated schema 3->4: added private column to lists")

        self.set_schema_version(4)

    def _migrate_schema_4_to_5(self) -> None:
        """Migrate schema from version 4 to 5 (add sync groups tables)."""
        current_version = self.get_schema_version()
        if current_version >= 5:
            return

        # Check if devices table exists (new in v5)
        cursor = self.connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='devices'"
        )
        if cursor.fetchone() is None:
            # Create all new tables
            self.connection.execute(_CREATE_DEVICES_TABLE)
            self.connection.execute(_CREATE_SYNC_GROUPS_TABLE)
            self.connection.execute(_CREATE_DEVICE_GROUPS_TABLE)
            self.connection.execute(_CREATE_LIST_SYNC_RULES_TABLE)
            self.connection.execute(_CREATE_PENDING_SYNCS_TABLE)

            # Create new indexes
            new_indexes = [
                "CREATE INDEX IF NOT EXISTS idx_devices_fingerprint ON devices(fingerprint)",
                "CREATE INDEX IF NOT EXISTS idx_devices_trust_level ON devices(trust_level)",
                "CREATE INDEX IF NOT EXISTS idx_device_groups_device_id ON device_groups(device_id)",
                "CREATE INDEX IF NOT EXISTS idx_device_groups_group_id ON device_groups(group_id)",
                "CREATE INDEX IF NOT EXISTS idx_list_sync_rules_list_id ON list_sync_rules(list_id)",
                "CREATE INDEX IF NOT EXISTS idx_list_sync_rules_group_id ON list_sync_rules(group_id)",
                "CREATE INDEX IF NOT EXISTS idx_pending_syncs_device_id ON pending_syncs(device_id)",
                "CREATE INDEX IF NOT EXISTS idx_pending_syncs_expires_at ON pending_syncs(expires_at)",
            ]
            for index_sql in new_indexes:
                self.connection.execute(index_sql)

            logger.log.info("Migrated schema 4->5: added sync groups tables")

        self.set_schema_version(5)

    def _migrate_schema_5_to_6(self) -> None:
        """Migrate schema from version 5 to 6 (add due_date column)."""
        current_version = self.get_schema_version()
        if current_version >= 6:
            return

        cursor = self.connection.execute("PRAGMA table_info(items)")
        columns = [row[1] for row in cursor.fetchall()]

        if "due_date" not in columns:
            self.connection.execute("ALTER TABLE items ADD COLUMN due_date TEXT")
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_items_due_date ON items(due_date)"
            )
            logger.log.info("Migrated schema 5->6: added due_date column")

        self.set_schema_version(6)

    def _migrate_schema_6_to_7(self) -> None:
        """Migrate schema from version 6 to 7 (add recurrence columns)."""
        current_version = self.get_schema_version()
        if current_version >= 7:
            return

        cursor = self.connection.execute("PRAGMA table_info(items)")
        columns = [row[1] for row in cursor.fetchall()]

        if "recurrence_type" not in columns:
            self.connection.execute("ALTER TABLE items ADD COLUMN recurrence_type TEXT")
            self.connection.execute(
                "ALTER TABLE items ADD COLUMN recurrence_interval INTEGER NOT NULL DEFAULT 1"
            )
            self.connection.execute("ALTER TABLE items ADD COLUMN recurrence_end_date TEXT")
            self.connection.execute("ALTER TABLE items ADD COLUMN recurrence_end_count INTEGER")
            self.connection.execute(
                "ALTER TABLE items ADD COLUMN recurrence_count INTEGER NOT NULL DEFAULT 0"
            )
            logger.log.info("Migrated schema 6->7: added recurrence columns")

        self.set_schema_version(7)

    def _migrate_schema_7_to_8(self) -> None:
        """Migrate schema from version 7 to 8 (add due_time column)."""
        current_version = self.get_schema_version()
        if current_version >= 8:
            return

        cursor = self.connection.execute("PRAGMA table_info(items)")
        columns = [row[1] for row in cursor.fetchall()]

        if "due_time" not in columns:
            self.connection.execute("ALTER TABLE items ADD COLUMN due_time TEXT")
            logger.log.info("Migrated schema 7->8: added due_time column")

        self.set_schema_version(8)

    def _migrate_schema_8_to_9(self) -> None:
        """Migrate schema from version 8 to 9 (add tags column)."""
        current_version = self.get_schema_version()
        if current_version >= 9:
            return

        cursor = self.connection.execute("PRAGMA table_info(items)")
        columns = [row[1] for row in cursor.fetchall()]

        if "tags" not in columns:
            self.connection.execute("ALTER TABLE items ADD COLUMN tags TEXT")
            logger.log.info("Migrated schema 8->9: added tags column")

        self.set_schema_version(9)

    def _migrate_schema_9_to_10(self) -> None:
        """Migrate schema from version 9 to 10 (add time_spent column)."""
        current_version = self.get_schema_version()
        if current_version >= 10:
            return

        cursor = self.connection.execute("PRAGMA table_info(items)")
        columns = [row[1] for row in cursor.fetchall()]

        if "time_spent" not in columns:
            self.connection.execute(
                "ALTER TABLE items ADD COLUMN time_spent INTEGER NOT NULL DEFAULT 0"
            )
            logger.log.info("Migrated schema 9->10: added time_spent column")

        self.set_schema_version(10)

    def _migrate_schema_10_to_11(self) -> None:
        """Migrate schema from version 10 to 11 (add parent_id column)."""
        current_version = self.get_schema_version()
        if current_version >= 11:
            return

        cursor = self.connection.execute("PRAGMA table_info(items)")
        columns = [row[1] for row in cursor.fetchall()]

        if "parent_id" not in columns:
            self.connection.execute("ALTER TABLE items ADD COLUMN parent_id TEXT")
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_items_parent_id ON items(parent_id)"
            )
            logger.log.info("Migrated schema 10->11: added parent_id column")

        self.set_schema_version(11)

    def _migrate_schema_11_to_12(self) -> None:
        """Migrate schema from version 11 to 12 (add pomodoro tracking columns)."""
        current_version = self.get_schema_version()
        if current_version >= 12:
            return

        cursor = self.connection.execute("PRAGMA table_info(items)")
        columns = [row[1] for row in cursor.fetchall()]

        if "pomodoro_count" not in columns:
            self.connection.execute(
                "ALTER TABLE items ADD COLUMN pomodoro_count INTEGER NOT NULL DEFAULT 0"
            )
        if "estimated_pomodoros" not in columns:
            self.connection.execute(
                "ALTER TABLE items ADD COLUMN estimated_pomodoros INTEGER NOT NULL DEFAULT 0"
            )
            logger.log.info("Migrated schema 11->12: added pomodoro tracking columns")

        self.set_schema_version(12)

    def _migrate_schema_12_to_13(self) -> None:
        """Migrate schema from version 12 to 13 (add focus_sessions table)."""
        current_version = self.get_schema_version()
        if current_version >= 13:
            return

        cursor = self.connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='focus_sessions'"
        )
        if cursor.fetchone() is None:
            self.connection.execute(_CREATE_FOCUS_SESSIONS_TABLE)
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_focus_sessions_item_id ON focus_sessions(item_id)"
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_focus_sessions_date ON focus_sessions(date)"
            )
            logger.log.info("Migrated schema 12->13: added focus_sessions table")

        self.set_schema_version(13)

    def _migrate_schema_13_to_14(self) -> None:
        """Migrate schema from version 13 to 14 (add kanban board columns)."""
        current_version = self.get_schema_version()
        if current_version >= 14:
            return

        # Add board_column to items table
        columns = [row[1] for row in self.connection.execute("PRAGMA table_info(items)")]
        if "board_column" not in columns:
            self.connection.execute(
                "ALTER TABLE items ADD COLUMN board_column TEXT NOT NULL DEFAULT ''"
            )
            logger.log.info("Migrated schema 13->14: added board_column to items")

        # Add board_columns to lists table
        columns = [row[1] for row in self.connection.execute("PRAGMA table_info(lists)")]
        if "board_columns" not in columns:
            self.connection.execute("ALTER TABLE lists ADD COLUMN board_columns TEXT")
            logger.log.info("Migrated schema 13->14: added board_columns to lists")

        self.set_schema_version(14)

    def _migrate_schema_14_to_15(self) -> None:
        """Migrate schema from version 14 to 15 (add missed_recurrences column)."""
        current_version = self.get_schema_version()
        if current_version >= 15:
            return

        columns = [row[1] for row in self.connection.execute("PRAGMA table_info(items)")]
        if "missed_recurrences" not in columns:
            self.connection.execute(
                "ALTER TABLE items ADD COLUMN missed_recurrences INTEGER NOT NULL DEFAULT 0"
            )
            logger.log.info("Migrated schema 14->15: added missed_recurrences to items")

        self.set_schema_version(15)

    def _migrate_schema_15_to_16(self) -> None:
        """Migrate schema from version 15 to 16 (add estimated_minutes column)."""
        current_version = self.get_schema_version()
        if current_version >= 16:
            return

        columns = [row[1] for row in self.connection.execute("PRAGMA table_info(items)")]
        if "estimated_minutes" not in columns:
            self.connection.execute(
                "ALTER TABLE items ADD COLUMN estimated_minutes INTEGER NOT NULL DEFAULT 0"
            )
            logger.log.info("Migrated schema 15->16: added estimated_minutes to items")

        self.set_schema_version(16)

    def _migrate_schema_16_to_17(self) -> None:
        """Migrate schema from version 16 to 17 (add per-task duration columns)."""
        current_version = self.get_schema_version()
        if current_version >= 17:
            return

        columns = [row[1] for row in self.connection.execute("PRAGMA table_info(items)")]
        for col in ("work_duration", "break_duration", "long_break_duration"):
            if col not in columns:
                self.connection.execute(
                    f"ALTER TABLE items ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0"
                )
        logger.log.info("Migrated schema 16->17: added per-task duration columns to items")

        self.set_schema_version(17)

    def _migrate_schema_17_to_18(self) -> None:
        """Migrate schema from version 17 to 18 (time blocks, event_date, notifications, conditions)."""
        current_version = self.get_schema_version()
        if current_version >= 18:
            return

        columns = [row[1] for row in self.connection.execute("PRAGMA table_info(items)")]
        new_columns = {
            "due_time_end": "TEXT",
            "due_time_block": "TEXT",
            "event_date": "TEXT",
            "remind_before_days": "INTEGER NOT NULL DEFAULT 0",
            "reminder_cadence": "TEXT NOT NULL DEFAULT 'none'",
            "notified_at": "INTEGER NOT NULL DEFAULT 0",
            "conditions": "TEXT",
        }
        for col, col_type in new_columns.items():
            if col not in columns:
                self.connection.execute(f"ALTER TABLE items ADD COLUMN {col} {col_type}")
        logger.log.info(
            "Migrated schema 17->18: added time blocks, event_date, notifications, conditions"
        )

        self.set_schema_version(18)

    def _migrate_schema_18_to_19(self) -> None:
        """Migrate schema from version 18 to 19 (add completed_at timestamp).

        Adds a nullable INTEGER column tracking when an item was marked complete
        (milliseconds since epoch). Existing completed rows are NOT backfilled —
        NULL is the honest value when we don't know when completion happened.
        """
        current_version = self.get_schema_version()
        if current_version >= 19:
            return

        columns = [row[1] for row in self.connection.execute("PRAGMA table_info(items)")]
        if "completed_at" not in columns:
            self.connection.execute("ALTER TABLE items ADD COLUMN completed_at INTEGER")
            logger.log.info("Migrated schema 18->19: added completed_at column to items")

        self.set_schema_version(19)

    def _migrate_schema_to_21(self) -> None:
        """Migrate schema to version 21.

        v21 is the canonical schema with no location column. Users at v19
        (the highest released schema) reach v21 with no on-disk change.
        Dev databases at v20 carried a location column that is dropped
        here.
        """
        current_version = self.get_schema_version()
        if current_version >= 21:
            return

        columns = [row[1] for row in self.connection.execute("PRAGMA table_info(items)")]
        if "location" in columns:
            self.connection.execute("ALTER TABLE items DROP COLUMN location")
            logger.log.info("Migrated schema -> 21: dropped location column from items")

        self.set_schema_version(21)

    def _migrate_schema_to_22(self) -> None:
        """Migrate schema to version 22 (local notification log).

        The notification_log table is created with the rest of the schema,
        so there is no on-disk change to make here beyond the version.
        items.notified_at is deliberately left in place: builds through
        v0.3.11b8 share this database file and name the column when
        saving an item, so dropping it would break every save they make.
        """
        current_version = self.get_schema_version()
        if current_version >= 22:
            return

        self.set_schema_version(22)
        logger.log.info("Migrated schema -> 22: added notification_log table")

    # A part of the day named in a task ("this afternoon") used to be
    # stored as the time block plus a stand-in clock time. These are the
    # (block, time) pairs that produced.
    _STAND_IN_TIMES = (
        ("morning", "09:00:00"),
        ("early_morning", "09:00:00"),
        ("afternoon", "14:00:00"),
        ("evening", "18:00:00"),
        ("evening", "20:00:00"),
    )

    def _migrate_schema_to_23(self) -> None:
        """Migrate schema to version 23 (time blocks carry no stand-in time).

        Removes the stand-in clock time from open items that have a time
        block, so they are placed and reminded by the block rather than
        as a deadline at an hour nobody chose. Completed and deleted
        items keep what they had. An item with an end time is an event
        with a real start and is left alone.

        updated_at is set so the change wins on the next sync instead of
        being overwritten by a peer's copy that still has the time.
        """
        current_version = self.get_schema_version()
        if current_version >= 23:
            return

        now_ms = int(datetime.now().timestamp() * 1000)
        changed = 0
        for block, stand_in in self._STAND_IN_TIMES:
            cursor = self.connection.execute(
                "UPDATE items SET due_time = NULL, updated_at = ? "
                "WHERE due_time_block = ? AND due_time = ? AND due_time_end IS NULL "
                "AND complete = 0 AND deleted = 0",
                (now_ms, block, stand_in),
            )
            changed += cursor.rowcount

        self.set_schema_version(23)
        logger.log.info(
            "Migrated schema -> 23: removed the stand-in time from %d time-block items", changed
        )

    def _migrate_schema_to_24(self) -> None:
        """Migrate schema to version 24 (items that have been notified).

        The notified_items table is created with the rest of the schema.
        It is filled here from what is already known: items.notified_at,
        where a build through v0.3.11b8 recorded a notification, and the
        notification log. The earlier of the two times is kept. Nothing
        here depends on items.notified_at once it has run, so the column
        can be dropped later without losing the record.
        """
        current_version = self.get_schema_version()
        if current_version >= 24:
            return

        # Repeating either statement changes nothing, so a run that was
        # interrupted is simply run again.
        conn = self.connection
        conn.execute(
            "INSERT OR IGNORE INTO notified_items (item_id, first_fired_at) "
            "SELECT item_id, MIN(fired_at) FROM notification_log "
            "WHERE item_id <> '' GROUP BY item_id"
        )
        columns = [row[1] for row in conn.execute("PRAGMA table_info(items)")]
        if "notified_at" in columns:
            conn.execute(
                "INSERT INTO notified_items (item_id, first_fired_at) "
                "SELECT id, notified_at FROM items WHERE notified_at > 0 "
                "ON CONFLICT(item_id) DO UPDATE SET "
                "first_fired_at = MIN(first_fired_at, excluded.first_fired_at)"
            )
        seeded = conn.execute("SELECT COUNT(*) FROM notified_items").fetchone()[0]

        self.set_schema_version(24)
        logger.log.info("Migrated schema -> 24: recorded %d items as notified", seeded)

    def _migrate_schema_to_25(self) -> None:
        """Migrate schema to version 25 (ids of the items the web page added).

        The web_added_items table is created with the rest of the schema
        and starts empty: no item added before this version carries an id
        of the page's making.
        """
        if self.get_schema_version() >= 25:
            return
        self.set_schema_version(25)
        logger.log.info("Migrated schema -> 25: web_added_items")

    def _migrate_schema_to_26(self) -> None:
        """Migrate schema to version 26 (ids of the changes the web page made).

        The web_applied_changes table is created with the rest of the
        schema and starts empty: no change made before this version
        carries an id.
        """
        if self.get_schema_version() >= 26:
            return
        self.set_schema_version(26)
        logger.log.info("Migrated schema -> 26: web_applied_changes")

    def _migrate_schema_to_27(self) -> None:
        """Migrate schema to version 27 (reminders put off with Snooze).

        The snoozed_reminders table is created with the rest of the
        schema and starts empty: nothing was snoozed before this version.
        An earlier build opening the file leaves the table alone.
        """
        if self.get_schema_version() >= 27:
            return
        self.set_schema_version(27)
        logger.log.info("Migrated schema -> 27: snoozed_reminders")

    def _migrate_schema_to_28(self) -> None:
        """Migrate schema to version 28 (what followed each lead reminder).

        The reminder_outcomes table is created with the rest of the schema
        and starts empty. The notification log cannot fill it: it also
        holds reminders that were consumed without being shown, and not
        when a repeating task was done.
        """
        if self.get_schema_version() >= 28:
            return
        self.set_schema_version(28)
        logger.log.info("Migrated schema -> 28: reminder_outcomes")

    def _migrate_schema_to_29(self) -> None:
        """Migrate schema to version 29 (the day of the month a repeat keeps to).

        Empty for every item there is: that a due date on the 30th was
        once on the 31st cannot be told from the date.
        """
        if self.get_schema_version() >= 29:
            return
        columns = [row[1] for row in self.connection.execute("PRAGMA table_info(items)")]
        if "recurrence_day" not in columns:
            self.connection.execute("ALTER TABLE items ADD COLUMN recurrence_day INTEGER")
        self.set_schema_version(29)
        logger.log.info("Migrated schema -> 29: items.recurrence_day")

    def _migrate_schema_to_30(self) -> None:
        """Migrate schema to version 30 (lists that sync with selected groups only).

        _create_schema fills selected_group_lists from the sync rules there
        are. A list whose rules an earlier version lost cannot be told from
        one that syncs with every device.
        """
        if self.get_schema_version() >= 30:
            return
        self.set_schema_version(30)
        logger.log.info("Migrated schema -> 30: selected_group_lists")

    def _migrate_schema_to_31(self) -> None:
        """Migrate schema to version 31 (devices a person approved).

        No "normal" device there is becomes an approved one: every device
        that connected was recorded as that, so the person is asked once.
        An earlier version opening this file leaves the default too.
        """
        if self.get_schema_version() >= 31:
            return
        columns = [row[1] for row in self.connection.execute("PRAGMA table_info(devices)")]
        if "approved" not in columns:
            self.connection.execute(
                "ALTER TABLE devices ADD COLUMN approved INTEGER NOT NULL DEFAULT 0"
            )
        self.set_schema_version(31)
        logger.log.info("Migrated schema -> 31: devices.approved")

    def _migrate_schema_to_32(self) -> None:
        """Migrate schema to version 32 (snoozes know the missed count).

        A reminder snoozed before this version has none, and is dropped
        once its item moves on, as it was then.
        """
        if self.get_schema_version() >= 32:
            return
        columns = [
            row[1] for row in self.connection.execute("PRAGMA table_info(snoozed_reminders)")
        ]
        if "missed" not in columns:
            self.connection.execute("ALTER TABLE snoozed_reminders ADD COLUMN missed INTEGER")
        self.set_schema_version(32)
        logger.log.info("Migrated schema -> 32: snoozed_reminders.missed")

    def get_schema_version(self) -> int:
        """Get current schema version."""
        cursor = self.connection.execute("SELECT value FROM metadata WHERE key = 'schema_version'")
        row = cursor.fetchone()
        return int(row["value"]) if row else 0

    def set_schema_version(self, version: int) -> None:
        """Set schema version."""
        self.connection.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', ?)",
            (str(version),),
        )

    # Active list management

    def get_active_list_id(self) -> UUID | None:
        """Get the active list ID."""
        cursor = self.connection.execute("SELECT value FROM metadata WHERE key = 'active_list_id'")
        row = cursor.fetchone()
        if row and row["value"]:
            return UUID(row["value"])
        return None

    def set_active_list_id(self, list_id: UUID | None) -> None:
        """Set the active list ID."""
        value = str(list_id) if list_id else None
        self.connection.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('active_list_id', ?)",
            (value,),
        )

    # List operations

    def get_all_lists(self, include_deleted: bool = False) -> list[TodoList]:
        """Get all lists from the database.

        Args:
            include_deleted: Whether to include deleted (tombstoned) lists

        Returns:
            List of TodoList objects
        """
        if include_deleted:
            cursor = self.connection.execute("SELECT * FROM lists")
        else:
            cursor = self.connection.execute("SELECT * FROM lists WHERE deleted = 0")

        lists = []
        for row in cursor:
            lst = self._row_to_list(row)
            lst.items = {item.id: item for item in self.get_items_for_list(lst.id, include_deleted)}
            lists.append(lst)

        return lists

    def get_list(self, list_id: UUID) -> TodoList | None:
        """Get a list by ID.

        Args:
            list_id: UUID of the list

        Returns:
            TodoList or None if not found
        """
        cursor = self.connection.execute("SELECT * FROM lists WHERE id = ?", (str(list_id),))
        row = cursor.fetchone()
        if row is None:
            return None

        lst = self._row_to_list(row)
        lst.items = {
            item.id: item for item in self.get_items_for_list(list_id, include_deleted=True)
        }
        return lst

    def save_list(self, lst: TodoList) -> None:
        """Save a list to the database (insert or update).

        Updated in place: a replaced row takes the list's sync rules with
        it (ON DELETE CASCADE).

        Args:
            lst: TodoList to save
        """
        import json as _json

        # Encode board_columns with optional wip_limits
        if lst.wip_limits:
            board_cols_data = _json.dumps(
                {"columns": lst.board_columns, "wip_limits": lst.wip_limits}
            )
        else:
            board_cols_data = _json.dumps(lst.board_columns)

        self.connection.execute(
            """
            INSERT INTO lists
            (id, name, created_at, updated_at, deleted, private, board_columns)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                created_at = excluded.created_at,
                updated_at = excluded.updated_at,
                deleted = excluded.deleted,
                private = excluded.private,
                board_columns = excluded.board_columns
            """,
            (
                str(lst.id),
                lst.name,
                lst.created_at,
                lst.updated_at,
                1 if lst.deleted else 0,
                1 if lst.private else 0,
                board_cols_data,
            ),
        )

    def delete_list(self, list_id: UUID) -> bool:
        """Mark a list as deleted (tombstone).

        Args:
            list_id: UUID of the list to delete

        Returns:
            True if list was found and marked deleted
        """
        cursor = self.connection.execute(
            "UPDATE lists SET deleted = 1, updated_at = ? WHERE id = ?",
            (int(__import__("time").time() * 1000), str(list_id)),
        )
        return cursor.rowcount > 0

    def _row_to_list(self, row: sqlite3.Row) -> TodoList:
        """Convert a database row to a TodoList."""
        import json as _json

        # Check if private column exists (for backward compatibility during migration)
        try:
            private = bool(row["private"])
        except KeyError, IndexError:
            private = False

        # Parse board_columns (v14+)
        board_columns = ["To Do", "In Progress", "Done"]
        wip_limits: dict[str, int] = {}
        try:
            board_cols_str = row["board_columns"]
            if board_cols_str:
                parsed = _json.loads(board_cols_str)
                if isinstance(parsed, list):
                    board_columns = parsed
                elif isinstance(parsed, dict):
                    board_columns = parsed.get("columns", board_columns)
                    wip_limits = parsed.get("wip_limits", {})
        except KeyError, IndexError:
            pass

        return TodoList(
            id=UUID(row["id"]),
            name=row["name"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            deleted=bool(row["deleted"]),
            private=private,
            board_columns=board_columns,
            wip_limits=wip_limits,
            items={},  # Items loaded separately
        )

    # Item operations

    def get_items_for_list(self, list_id: UUID, include_deleted: bool = False) -> list[TodoItem]:
        """Get all items for a list.

        Args:
            list_id: UUID of the list
            include_deleted: Whether to include deleted items

        Returns:
            List of TodoItem objects
        """
        if include_deleted:
            cursor = self.connection.execute(
                "SELECT * FROM items WHERE list_id = ?", (str(list_id),)
            )
        else:
            cursor = self.connection.execute(
                "SELECT * FROM items WHERE list_id = ? AND deleted = 0",
                (str(list_id),),
            )

        return [self._row_to_item(row) for row in cursor]

    def get_item(self, item_id: UUID) -> TodoItem | None:
        """Get an item by ID.

        Args:
            item_id: UUID of the item

        Returns:
            TodoItem or None if not found
        """
        cursor = self.connection.execute("SELECT * FROM items WHERE id = ?", (str(item_id),))
        row = cursor.fetchone()
        return self._row_to_item(row) if row else None

    def save_item(self, list_id: UUID, item: TodoItem) -> None:
        """Save an item to the database (insert or update).

        Uses named parameters for clarity and safe extensibility.

        Args:
            list_id: UUID of the list this item belongs to
            item: TodoItem to save
        """
        import json

        params = {
            "id": str(item.id),
            "list_id": str(list_id),
            "reminder": item.reminder,
            "priority": item.priority,
            "complete": 1 if item.complete else 0,
            "due_date": item.due_date.isoformat() if item.due_date else None,
            "due_time": item.due_time.isoformat() if item.due_time else None,
            "tags": json.dumps(item.tags) if item.tags else None,
            "recurrence_type": item.recurrence_type,
            "recurrence_interval": item.recurrence_interval,
            "recurrence_end_date": (
                item.recurrence_end_date.isoformat() if item.recurrence_end_date else None
            ),
            "recurrence_end_count": item.recurrence_end_count,
            "recurrence_count": item.recurrence_count,
            "missed_recurrences": item.missed_recurrences,
            "recurrence_day": item.recurrence_day,
            "time_spent": item.time_spent,
            "pomodoro_count": item.pomodoro_count,
            "estimated_pomodoros": item.estimated_pomodoros,
            "estimated_minutes": item.estimated_minutes,
            "work_duration": item.work_duration,
            "break_duration": item.break_duration,
            "long_break_duration": item.long_break_duration,
            "created_at": item.created_at,
            "updated_at": item.updated_at,
            "deleted": 1 if item.deleted else 0,
            "parent_id": str(item.parent_id) if item.parent_id else None,
            "board_column": item.board_column,
            "due_time_end": item.due_time_end.isoformat() if item.due_time_end else None,
            "due_time_block": item.due_time_block,
            "event_date": item.event_date.isoformat() if item.event_date else None,
            "remind_before_days": item.remind_before_days,
            "reminder_cadence": item.reminder_cadence,
            "conditions": json.dumps(item.conditions) if item.conditions else None,
            "completed_at": item.completed_at,
        }
        columns = ", ".join(params.keys())
        placeholders = ", ".join(f":{k}" for k in params)
        self.connection.execute(
            f"INSERT OR REPLACE INTO items ({columns}) VALUES ({placeholders})",
            params,
        )

    def delete_item(self, item_id: UUID) -> bool:
        """Mark an item as deleted (tombstone).

        Args:
            item_id: UUID of the item to delete

        Returns:
            True if item was found and marked deleted
        """
        cursor = self.connection.execute(
            "UPDATE items SET deleted = 1, updated_at = ? WHERE id = ?",
            (int(__import__("time").time() * 1000), str(item_id)),
        )
        return cursor.rowcount > 0

    def _row_to_item(self, row: sqlite3.Row) -> TodoItem:
        """Convert a database row to a TodoItem."""
        import json
        from datetime import date, time

        # Handle due_date column (may not exist in older databases during migration)
        try:
            due_date_str = row["due_date"]
            due_date = date.fromisoformat(due_date_str) if due_date_str else None
        except KeyError, IndexError:
            due_date = None

        # Handle due_time column (v8+)
        try:
            due_time_str = row["due_time"]
            due_time = time.fromisoformat(due_time_str) if due_time_str else None
        except KeyError, IndexError:
            due_time = None

        # Handle tags column (v9+)
        try:
            tags_str = row["tags"]
            tags = json.loads(tags_str) if tags_str else []
        except KeyError, IndexError:
            tags = []

        # Handle recurrence columns (v7+)
        try:
            recurrence_type = row["recurrence_type"]
            recurrence_interval = row["recurrence_interval"] or 1
            end_date_str = row["recurrence_end_date"]
            recurrence_end_date = date.fromisoformat(end_date_str) if end_date_str else None
            recurrence_end_count = row["recurrence_end_count"]
            recurrence_count = row["recurrence_count"] or 0
        except KeyError, IndexError:
            recurrence_type = None
            recurrence_interval = 1
            recurrence_end_date = None
            recurrence_end_count = None
            recurrence_count = 0

        # Handle missed_recurrences column (v15+)
        try:
            missed_recurrences = row["missed_recurrences"] or 0
        except KeyError, IndexError:
            missed_recurrences = 0

        # Handle time_spent column (v10+)
        try:
            time_spent = row["time_spent"] or 0
        except KeyError, IndexError:
            time_spent = 0

        # Handle pomodoro tracking columns (v12+)
        try:
            pomodoro_count = row["pomodoro_count"] or 0
        except KeyError, IndexError:
            pomodoro_count = 0
        try:
            estimated_pomodoros = row["estimated_pomodoros"] or 0
        except KeyError, IndexError:
            estimated_pomodoros = 0

        # Handle estimated_minutes column (v16+)
        try:
            estimated_minutes = row["estimated_minutes"] or 0
        except KeyError, IndexError:
            estimated_minutes = 0

        # Handle per-task duration columns (v17+)
        try:
            work_duration = row["work_duration"] or 0
        except KeyError, IndexError:
            work_duration = 0
        try:
            item_break_duration = row["break_duration"] or 0
        except KeyError, IndexError:
            item_break_duration = 0
        try:
            item_long_break_duration = row["long_break_duration"] or 0
        except KeyError, IndexError:
            item_long_break_duration = 0

        # Handle parent_id column (v11+)
        try:
            parent_id_str = row["parent_id"]
            parent_id = UUID(parent_id_str) if parent_id_str else None
        except KeyError, IndexError:
            parent_id = None

        # Handle board_column (v14+)
        try:
            board_column = row["board_column"] or ""
        except KeyError, IndexError:
            board_column = ""

        # Handle v18+ columns (time blocks, event_date, notifications, conditions)
        try:
            due_time_end_str = row["due_time_end"]
            due_time_end = time.fromisoformat(due_time_end_str) if due_time_end_str else None
        except KeyError, IndexError:
            due_time_end = None
        try:
            due_time_block = row["due_time_block"]
        except KeyError, IndexError:
            due_time_block = None
        try:
            event_date_str = row["event_date"]
            event_date = date.fromisoformat(event_date_str) if event_date_str else None
        except KeyError, IndexError:
            event_date = None
        try:
            remind_before_days = row["remind_before_days"] or 0
        except KeyError, IndexError:
            remind_before_days = 0
        try:
            reminder_cadence = row["reminder_cadence"] or "none"
        except KeyError, IndexError:
            reminder_cadence = "none"
        try:
            conditions_str = row["conditions"]
            conditions = json.loads(conditions_str) if conditions_str else None
        except KeyError, IndexError:
            conditions = None

        # Handle completed_at column (v19+)
        try:
            completed_at = row["completed_at"]
        except KeyError, IndexError:
            completed_at = None

        return TodoItem(
            id=UUID(row["id"]),
            reminder=row["reminder"],
            priority=row["priority"],
            complete=bool(row["complete"]),
            due_date=due_date,
            due_time=due_time,
            tags=tags,
            recurrence_type=recurrence_type,
            recurrence_interval=recurrence_interval,
            recurrence_end_date=recurrence_end_date,
            recurrence_end_count=recurrence_end_count,
            recurrence_count=recurrence_count,
            missed_recurrences=missed_recurrences,
            recurrence_day=row["recurrence_day"],
            time_spent=time_spent,
            pomodoro_count=pomodoro_count,
            estimated_pomodoros=estimated_pomodoros,
            estimated_minutes=estimated_minutes,
            work_duration=work_duration,
            break_duration=item_break_duration,
            long_break_duration=item_long_break_duration,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            deleted=bool(row["deleted"]),
            parent_id=parent_id,
            board_column=board_column,
            due_time_end=due_time_end,
            due_time_block=due_time_block,
            event_date=event_date,
            remind_before_days=remind_before_days,
            reminder_cadence=reminder_cadence,
            conditions=conditions,
            completed_at=completed_at,
        )

    # Bulk operations (for sync and migration)

    def load_database(self) -> Database:
        """Load complete database into memory.

        Returns:
            Database object with all lists and items
        """
        db = Database(schema_version=self.get_schema_version())
        db.active_list_id = self.get_active_list_id()

        # Load all lists with items (including deleted for sync)
        for lst in self.get_all_lists(include_deleted=True):
            db.lists[lst.id] = lst

        # Load focus sessions
        try:
            db.focus_sessions = self.get_all_focus_sessions()
        except Exception:
            db.focus_sessions = []

        db.web_added_ids = self.get_web_added_ids()
        db.web_change_ids = self.get_web_change_ids()

        logger.log.info(
            "Loaded database: %d lists, %d total items, %d focus sessions",
            len(db.lists),
            sum(len(lst.items) for lst in db.lists.values()),
            len(db.focus_sessions),
        )
        return db

    def save_database(self, db: Database) -> None:
        """Save complete database from memory.

        Args:
            db: Database object to save
        """
        with self.transaction():
            # Save active list ID
            self.set_active_list_id(db.active_list_id)

            # Save all lists and items
            for lst in db.lists.values():
                self.save_list(lst)
                for item in lst.items.values():
                    self.save_item(lst.id, item)

            # Save focus sessions
            for session in db.focus_sessions:
                self.save_focus_session(session)

            # In the transaction that saves the items themselves: an id
            # is on record exactly when its item has been saved.
            self.connection.executemany(
                "INSERT OR IGNORE INTO web_added_items (item_id, added_at) VALUES (?, ?)",
                [(str(item_id), added_at) for item_id, added_at in db.web_added_ids.items()],
            )

            # The ids of the changes applied to the items that are still
            # there, in the same transaction for the same reason. Those
            # of an item that has been collected go with it.
            stored = {item_id for lst in db.lists.values() for item_id in lst.items}
            self.connection.execute("DELETE FROM web_applied_changes")
            self.connection.executemany(
                "INSERT INTO web_applied_changes (item_id, change_id, position) VALUES (?, ?, ?)",
                [
                    (str(item_id), change_id, position)
                    for item_id, change_ids in db.web_change_ids.items()
                    if item_id in stored
                    for position, change_id in enumerate(dict.fromkeys(change_ids))
                ],
            )

            self._settle_reminder_outcomes(db)

        logger.log.info(
            "Saved database: %d lists, %d total items, %d focus sessions",
            len(db.lists),
            sum(len(lst.items) for lst in db.lists.values()),
            len(db.focus_sessions),
        )

    def get_web_added_ids(self) -> dict[UUID, int]:
        """The id of every item the web page has added, with the time it was added."""
        cursor = self.connection.execute("SELECT item_id, added_at FROM web_added_items")
        return {UUID(row["item_id"]): row["added_at"] for row in cursor}

    def get_web_change_ids(self) -> dict[UUID, list[str]]:
        """For each item, the ids of the changes the web page last made to it, oldest first."""
        cursor = self.connection.execute(
            "SELECT item_id, change_id FROM web_applied_changes ORDER BY item_id, position"
        )
        change_ids: dict[UUID, list[str]] = {}
        for row in cursor:
            change_ids.setdefault(UUID(row["item_id"]), []).append(row["change_id"])
        return change_ids

    # Device operations

    def get_all_devices(self, include_blocked: bool = False) -> list[Device]:
        """Get all known devices.

        Args:
            include_blocked: Whether to include blocked devices

        Returns:
            List of Device objects
        """
        if include_blocked:
            cursor = self.connection.execute("SELECT * FROM devices")
        else:
            cursor = self.connection.execute("SELECT * FROM devices WHERE trust_level != 'blocked'")
        return [self._row_to_device(row) for row in cursor]

    def get_device(self, device_id: UUID) -> Device | None:
        """Get a device by ID."""
        cursor = self.connection.execute("SELECT * FROM devices WHERE id = ?", (str(device_id),))
        row = cursor.fetchone()
        return self._row_to_device(row) if row else None

    def get_device_by_fingerprint(self, fingerprint: str) -> Device | None:
        """Get a device by its fingerprint."""
        cursor = self.connection.execute(
            "SELECT * FROM devices WHERE fingerprint = ?", (fingerprint,)
        )
        row = cursor.fetchone()
        return self._row_to_device(row) if row else None

    def save_device(self, device: Device) -> None:
        """Save a device (insert or update).

        Updated in place: a replaced row takes the device's groups and
        pending syncs with it (ON DELETE CASCADE). A new record of a
        fingerprint that is already known, by another id, only says when
        and where the device was seen: its name, trust and groups stay.

        For a device that is known, use the methods below: they change one
        thing each, and leave what was decided since the Device was read.
        """
        self.connection.execute(
            """
            INSERT INTO devices
            (id, fingerprint, name, first_seen, last_seen, last_address, trust_level, approved)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                fingerprint = excluded.fingerprint,
                name = excluded.name,
                first_seen = excluded.first_seen,
                last_seen = excluded.last_seen,
                last_address = excluded.last_address,
                trust_level = excluded.trust_level,
                approved = excluded.approved
            ON CONFLICT(fingerprint) DO UPDATE SET
                last_seen = excluded.last_seen,
                last_address = excluded.last_address
            """,
            (
                str(device.id),
                device.fingerprint,
                device.name,
                device.first_seen,
                device.last_seen,
                device.last_address,
                device.trust_level,
                1 if device.approved else 0,
            ),
        )

    def record_device_seen(self, fingerprint: str, address: str | None = None) -> bool:
        """Note when, and where, a known device was seen. False if it is not known."""
        cursor = self.connection.execute(
            "UPDATE devices SET last_seen = ?, last_address = COALESCE(?, last_address) "
            "WHERE fingerprint = ?",
            (int(time.time() * 1000), address, fingerprint),
        )
        return cursor.rowcount > 0

    def set_device_name(self, device_id: UUID, name: str) -> bool:
        """Name a device."""
        cursor = self.connection.execute(
            "UPDATE devices SET name = ? WHERE id = ?", (name, str(device_id))
        )
        return cursor.rowcount > 0

    def set_device_trust(self, device_id: UUID, trust_level: str) -> bool:
        """Keep what a person decided about a device.

        "normal" and "trusted" approve it, "blocked" takes that back.
        """
        cursor = self.connection.execute(
            "UPDATE devices SET trust_level = ?, approved = ? WHERE id = ?",
            (trust_level, 0 if trust_level == "blocked" else 1, str(device_id)),
        )
        return cursor.rowcount > 0

    def delete_device(self, device_id: UUID) -> bool:
        """Delete a device and its group memberships."""
        cursor = self.connection.execute("DELETE FROM devices WHERE id = ?", (str(device_id),))
        return cursor.rowcount > 0

    def update_device_fingerprint(self, device_id: UUID, new_fingerprint: str) -> bool:
        """Update a device's fingerprint (security-sensitive operation).

        The approval was for the old key: the new one is not approved. A
        blocked device stays blocked.
        """
        cursor = self.connection.execute(
            "UPDATE devices SET fingerprint = ?, last_seen = ?, approved = 0, "
            "trust_level = CASE trust_level WHEN 'blocked' THEN 'blocked' ELSE 'normal' END "
            "WHERE id = ?",
            (new_fingerprint, int(time.time() * 1000), str(device_id)),
        )
        if cursor.rowcount > 0:
            logger.log.warning(
                "Device fingerprint updated: device_id=%s, new_fingerprint=%s",
                device_id,
                new_fingerprint[:16] + "...",
            )
        return cursor.rowcount > 0

    def _row_to_device(self, row: sqlite3.Row) -> Device:
        """Convert a database row to a Device."""
        return Device(
            id=UUID(row["id"]),
            fingerprint=row["fingerprint"],
            name=row["name"],
            first_seen=row["first_seen"],
            last_seen=row["last_seen"],
            last_address=row["last_address"],
            trust_level=row["trust_level"],
            approved=bool(row["approved"]),
        )

    # Sync group operations

    def get_all_sync_groups(self) -> list[SyncGroup]:
        """Get all sync groups."""
        cursor = self.connection.execute("SELECT * FROM sync_groups ORDER BY name")
        return [self._row_to_sync_group(row) for row in cursor]

    def get_sync_group(self, group_id: UUID) -> SyncGroup | None:
        """Get a sync group by ID."""
        cursor = self.connection.execute("SELECT * FROM sync_groups WHERE id = ?", (str(group_id),))
        row = cursor.fetchone()
        return self._row_to_sync_group(row) if row else None

    def get_sync_group_by_name(self, name: str) -> SyncGroup | None:
        """Get a sync group by name."""
        cursor = self.connection.execute("SELECT * FROM sync_groups WHERE name = ?", (name,))
        row = cursor.fetchone()
        return self._row_to_sync_group(row) if row else None

    def save_sync_group(self, group: SyncGroup) -> None:
        """Save a sync group (insert or update).

        Updated in place: a replaced row takes the group's devices and
        lists with it (ON DELETE CASCADE).
        """
        self.connection.execute(
            """
            INSERT INTO sync_groups (id, name, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                created_at = excluded.created_at,
                updated_at = excluded.updated_at
            """,
            (str(group.id), group.name, group.created_at, group.updated_at),
        )

    def delete_sync_group(self, group_id: UUID) -> bool:
        """Delete a sync group (cascades to device_groups and list_sync_rules).

        A list that synced with this group only stays in
        selected_group_lists, so it then syncs with no device.
        """
        cursor = self.connection.execute("DELETE FROM sync_groups WHERE id = ?", (str(group_id),))
        return cursor.rowcount > 0

    def _row_to_sync_group(self, row: sqlite3.Row) -> SyncGroup:
        """Convert a database row to a SyncGroup."""
        return SyncGroup(
            id=UUID(row["id"]),
            name=row["name"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    # Device-group membership operations

    def get_devices_in_group(self, group_id: UUID) -> list[Device]:
        """Get all devices in a sync group."""
        cursor = self.connection.execute(
            """
            SELECT d.* FROM devices d
            JOIN device_groups dg ON d.id = dg.device_id
            WHERE dg.group_id = ?
            """,
            (str(group_id),),
        )
        return [self._row_to_device(row) for row in cursor]

    def get_groups_for_device(self, device_id: UUID) -> list[SyncGroup]:
        """Get all sync groups a device belongs to."""
        cursor = self.connection.execute(
            """
            SELECT g.* FROM sync_groups g
            JOIN device_groups dg ON g.id = dg.group_id
            WHERE dg.device_id = ?
            """,
            (str(device_id),),
        )
        return [self._row_to_sync_group(row) for row in cursor]

    def add_device_to_group(self, device_id: UUID, group_id: UUID) -> None:
        """Add a device to a sync group."""
        self.connection.execute(
            "INSERT OR IGNORE INTO device_groups (device_id, group_id) VALUES (?, ?)",
            (str(device_id), str(group_id)),
        )

    def remove_device_from_group(self, device_id: UUID, group_id: UUID) -> bool:
        """Remove a device from a sync group."""
        cursor = self.connection.execute(
            "DELETE FROM device_groups WHERE device_id = ? AND group_id = ?",
            (str(device_id), str(group_id)),
        )
        return cursor.rowcount > 0

    # List sync rule operations

    def get_groups_for_list(self, list_id: UUID) -> set[UUID] | None:
        """The groups a list syncs with, or None when it syncs with every device.

        An empty set is "selected groups only" with no group selected: the
        list syncs with no device.
        """
        marked = self.connection.execute(
            "SELECT 1 FROM selected_group_lists WHERE list_id = ?", (str(list_id),)
        ).fetchone()
        if marked is None:
            return None
        cursor = self.connection.execute(
            "SELECT group_id FROM list_sync_rules WHERE list_id = ?", (str(list_id),)
        )
        return {UUID(row["group_id"]) for row in cursor}

    def set_groups_for_list(self, list_id: UUID, group_ids: Iterable[UUID] | None) -> None:
        """Sync a list with these groups only, or with every device (None)."""
        with self.transaction() as conn:
            conn.execute("DELETE FROM list_sync_rules WHERE list_id = ?", (str(list_id),))
            if group_ids is None:
                conn.execute("DELETE FROM selected_group_lists WHERE list_id = ?", (str(list_id),))
                return
            conn.execute(
                "INSERT OR IGNORE INTO selected_group_lists (list_id) VALUES (?)", (str(list_id),)
            )
            conn.executemany(
                "INSERT INTO list_sync_rules (list_id, group_id) VALUES (?, ?)",
                [(str(list_id), str(group_id)) for group_id in set(group_ids)],
            )

    def get_lists_for_group(self, group_id: UUID) -> list[UUID]:
        """Get all list IDs that sync to a group."""
        cursor = self.connection.execute(
            "SELECT list_id FROM list_sync_rules WHERE group_id = ?", (str(group_id),)
        )
        return [UUID(row["list_id"]) for row in cursor]

    def get_withheld_list_ids(self, device_id: UUID) -> set[UUID]:
        """Get the IDs of the lists that do not sync with a device.

        A list does not if it is private, or if it syncs with groups only
        and the device is in none of them. Deleted lists follow the same
        rule: a device that has the list has to learn that it was deleted.
        """
        cursor = self.connection.execute(
            """
            SELECT id FROM lists WHERE private != 0
            UNION
            SELECT list_id FROM selected_group_lists
            WHERE list_id NOT IN (
                SELECT lr.list_id FROM list_sync_rules lr
                JOIN device_groups dg ON dg.group_id = lr.group_id
                WHERE dg.device_id = ?
            )
            """,
            (str(device_id),),
        )
        return {UUID(row["id"]) for row in cursor}

    # Pending sync operations

    def get_pending_syncs_for_device(self, device_id: UUID) -> list[PendingSync]:
        """Get all pending syncs for a device."""
        cursor = self.connection.execute(
            "SELECT * FROM pending_syncs WHERE device_id = ? ORDER BY created_at",
            (str(device_id),),
        )
        return [self._row_to_pending_sync(row) for row in cursor]

    def get_all_pending_syncs(self) -> list[PendingSync]:
        """Get all pending syncs."""
        cursor = self.connection.execute("SELECT * FROM pending_syncs ORDER BY created_at")
        return [self._row_to_pending_sync(row) for row in cursor]

    def save_pending_sync(self, pending: PendingSync) -> None:
        """Save a pending sync."""
        import json

        list_ids_json = json.dumps([str(lid) for lid in pending.list_ids])
        self.connection.execute(
            """
            INSERT OR REPLACE INTO pending_syncs
            (id, device_id, list_ids, created_at, expires_at, attempts, last_attempt)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(pending.id),
                str(pending.device_id),
                list_ids_json,
                pending.created_at,
                pending.expires_at,
                pending.attempts,
                pending.last_attempt,
            ),
        )

    def delete_pending_sync(self, pending_id: UUID) -> bool:
        """Delete a pending sync."""
        cursor = self.connection.execute(
            "DELETE FROM pending_syncs WHERE id = ?", (str(pending_id),)
        )
        return cursor.rowcount > 0

    def delete_expired_pending_syncs(self) -> int:
        """Delete all expired pending syncs."""
        now = int(__import__("time").time() * 1000)
        cursor = self.connection.execute("DELETE FROM pending_syncs WHERE expires_at < ?", (now,))
        if cursor.rowcount > 0:
            logger.log.info("Deleted %d expired pending syncs", cursor.rowcount)
        return cursor.rowcount

    def _row_to_pending_sync(self, row: sqlite3.Row) -> PendingSync:
        """Convert a database row to a PendingSync."""
        import json

        list_ids_json = row["list_ids"]
        list_ids = [UUID(lid) for lid in json.loads(list_ids_json)] if list_ids_json else []

        return PendingSync(
            id=UUID(row["id"]),
            device_id=UUID(row["device_id"]),
            list_ids=list_ids,
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            attempts=row["attempts"],
            last_attempt=row["last_attempt"],
        )

    # Focus session operations

    def save_focus_session(self, session: FocusSession) -> None:
        """Save a focus session (insert or update)."""
        self.connection.execute(
            """
            INSERT OR REPLACE INTO focus_sessions
            (id, item_id, list_id, start_time, end_time, duration_seconds,
             completed, session_type, date)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(session.id),
                str(session.item_id),
                str(session.list_id),
                session.start_time,
                session.end_time,
                session.duration_seconds,
                1 if session.completed else 0,
                session.session_type,
                session.date,
            ),
        )

    def get_sessions_for_date(self, date_str: str) -> list[FocusSession]:
        """Get all focus sessions for a specific date."""
        cursor = self.connection.execute(
            "SELECT * FROM focus_sessions WHERE date = ? ORDER BY start_time",
            (date_str,),
        )
        return [self._row_to_focus_session(row) for row in cursor]

    def get_sessions_for_item(self, item_id: UUID) -> list[FocusSession]:
        """Get all focus sessions for a specific item."""
        cursor = self.connection.execute(
            "SELECT * FROM focus_sessions WHERE item_id = ? ORDER BY start_time",
            (str(item_id),),
        )
        return [self._row_to_focus_session(row) for row in cursor]

    def get_sessions_for_date_range(self, start_date: str, end_date: str) -> list[FocusSession]:
        """Get all focus sessions in a date range, ordered by start_time."""
        cursor = self.connection.execute(
            "SELECT * FROM focus_sessions WHERE date >= ? AND date <= ? ORDER BY start_time",
            (start_date, end_date),
        )
        return [self._row_to_focus_session(row) for row in cursor]

    def get_work_session_count_for_date(self, date_str: str) -> int:
        """Count completed work sessions for a specific date."""
        cursor = self.connection.execute(
            "SELECT COUNT(*) FROM focus_sessions WHERE date = ? AND session_type = 'work' AND completed = 1",
            (date_str,),
        )
        row = cursor.fetchone()
        return row[0] if row else 0

    def get_work_duration_for_date(self, date_str: str) -> int:
        """Sum duration_seconds of completed work sessions for a specific date."""
        cursor = self.connection.execute(
            "SELECT COALESCE(SUM(duration_seconds), 0) FROM focus_sessions WHERE date = ? AND session_type = 'work' AND completed = 1",
            (date_str,),
        )
        row = cursor.fetchone()
        return row[0] if row else 0

    def get_lifetime_work_session_count(self) -> int:
        """Count all completed work sessions ever recorded."""
        row = self.connection.execute(
            "SELECT COUNT(*) FROM focus_sessions WHERE session_type='work' AND completed=1"
        ).fetchone()
        return row[0] if row else 0

    def get_interrupted_session_count_for_date(self, date_str: str) -> int:
        """Count interrupted (incomplete) work sessions on a specific date."""
        row = self.connection.execute(
            "SELECT COUNT(*) FROM focus_sessions WHERE date=? AND session_type='work' AND completed=0",
            (date_str,),
        ).fetchone()
        return row[0] if row else 0

    def compute_current_streak(self, daily_goal: int = 0) -> int:
        """Compute consecutive days with completed work sessions >= threshold.

        If daily_goal > 0, a day counts only if sessions >= daily_goal.
        Otherwise, any day with >= 1 completed work session counts.
        """
        from datetime import date, timedelta

        streak = 0
        current = date.today()
        threshold = daily_goal if daily_goal > 0 else 1

        while True:
            count = self.get_work_session_count_for_date(current.isoformat())
            if count >= threshold:
                streak += 1
                current -= timedelta(days=1)
            else:
                break
        return streak

    def get_all_focus_sessions(self) -> list[FocusSession]:
        """Get all focus sessions (for sync)."""
        cursor = self.connection.execute("SELECT * FROM focus_sessions ORDER BY start_time")
        return [self._row_to_focus_session(row) for row in cursor]

    def _row_to_focus_session(self, row: sqlite3.Row) -> FocusSession:
        """Convert a database row to a FocusSession."""
        return FocusSession(
            id=UUID(row["id"]),
            item_id=UUID(row["item_id"]),
            list_id=UUID(row["list_id"]),
            start_time=row["start_time"],
            end_time=row["end_time"],
            duration_seconds=row["duration_seconds"],
            completed=bool(row["completed"]),
            session_type=row["session_type"],
            date=row["date"],
        )

    # Notification log operations

    def record_notification(
        self, item_id: UUID | None, kind: str, occurrence: str, fired_at: int | None = None
    ) -> None:
        """Record that a notification fired.

        ``occurrence`` identifies the moment the notification was for —
        an ISO datetime for a timed reminder, an ISO date for a per-day
        notification — so rescheduling an item yields a new key and
        re-arms it. ``item_id`` is None for notifications that are not
        about a single item. Recording the same key twice keeps the
        first ``fired_at``.
        """
        self.record_notifications([(str(item_id) if item_id else "", kind, occurrence)], fired_at)

    def record_notifications(
        self, keys: Iterable[tuple[str, str, str]], fired_at: int | None = None
    ) -> None:
        """Record several fired notifications in one transaction.

        Each key is (item_id, kind, occurrence), with the empty string as
        item_id for a notification that is not about a single item — the
        form ``get_fired_notifications`` returns.

        Each item named is also recorded as notified, which outlasts the
        pruning of the log.
        """
        if fired_at is None:
            fired_at = int(__import__("time").time() * 1000)
        rows = [(item_id, kind, occurrence, fired_at) for item_id, kind, occurrence in keys]
        item_ids = {item_id for item_id, _, _, _ in rows if item_id}
        with self.transaction() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO notification_log (item_id, kind, occurrence, fired_at) "
                "VALUES (?, ?, ?, ?)",
                rows,
            )
            conn.executemany(
                "INSERT OR IGNORE INTO notified_items (item_id, first_fired_at) VALUES (?, ?)",
                [(item_id, fired_at) for item_id in sorted(item_ids)],
            )

    def get_fired_notifications(self) -> set[tuple[str, str, str]]:
        """Return every recorded (item_id, kind, occurrence) key."""
        cursor = self.connection.execute("SELECT item_id, kind, occurrence FROM notification_log")
        return {(row["item_id"], row["kind"], row["occurrence"]) for row in cursor}

    def snooze_reminder(self, key: tuple[str, str, str], until: float, missed: int) -> None:
        """Put off the reminder ``key`` (item_id, kind, occurrence) until
        the moment ``until``, seconds since the epoch. ``missed`` is how
        many occurrences the item had missed while it was at this one. A
        second snooze of the same reminder replaces the first."""
        item_id, kind, occurrence = key
        with self.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO snoozed_reminders "
                "(item_id, kind, occurrence, until, missed) VALUES (?, ?, ?, ?, ?)",
                (item_id, kind, occurrence, until, missed),
            )

    def get_snoozed_reminders(self) -> dict[tuple[str, str, str], tuple[float, int | None]]:
        """Every snoozed reminder, by key, with the moment it comes back
        and the occurrences missed by then, None where not known."""
        cursor = self.connection.execute(
            "SELECT item_id, kind, occurrence, until, missed FROM snoozed_reminders"
        )
        return {
            (row["item_id"], row["kind"], row["occurrence"]): (row["until"], row["missed"])
            for row in cursor
        }

    def forget_snoozed_reminders(self, keys: Iterable[tuple[str, str, str]]) -> None:
        """Remove the given snoozes: delivered, or no longer about the
        item as it is."""
        rows = list(keys)
        if not rows:
            return
        with self.transaction() as conn:
            conn.executemany(
                "DELETE FROM snoozed_reminders WHERE item_id = ? AND kind = ? AND occurrence = ?",
                rows,
            )

    def record_reminders_shown(self, reminders: Iterable[tuple[str, int]], shown_at: int) -> None:
        """Record lead reminders that were shown, each as (item_id, due
        time), so that what follows them can be counted."""
        with self.transaction() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO reminder_outcomes (item_id, due_at, shown_at) "
                "VALUES (?, ?, ?)",
                [(item_id, due_at, shown_at) for item_id, due_at in reminders],
            )

    def _settle_reminder_outcomes(self, db: Database) -> None:
        """Bring each task's latest reminder up to date with the task.

        Part of saving the items, the one step every way of completing a
        task goes through: the desktop, the web page and sync.
        """
        rows = self.connection.execute(
            "SELECT item_id, due_at, shown_at, done_at, done_for FROM reminder_outcomes r "
            "WHERE shown_at = (SELECT MAX(shown_at) FROM reminder_outcomes "
            "WHERE item_id = r.item_id)"
        ).fetchall()
        for row in rows:
            outcome = ReminderOutcome(*row)
            item_id = UUID(outcome.item_id)
            item = next(
                (lst.items[item_id] for lst in db.lists.values() if item_id in lst.items), None
            )
            if item is None:
                continue
            settled = settle(outcome, item)
            key = (outcome.item_id, outcome.due_at)
            if settled is None:
                self.connection.execute(
                    "DELETE FROM reminder_outcomes WHERE item_id = ? AND due_at = ?", key
                )
            elif settled != outcome:
                self.connection.execute(
                    "UPDATE reminder_outcomes SET done_at = ?, done_for = ? "
                    "WHERE item_id = ? AND due_at = ?",
                    (settled.done_at, settled.done_for, *key),
                )

    def prune_reminder_outcomes(self, before: int) -> int:
        """Delete the outcomes of reminders shown before ``before``, in ms
        since the epoch."""
        cursor = self.connection.execute(
            "DELETE FROM reminder_outcomes WHERE shown_at < ?", (before,)
        )
        return cursor.rowcount

    def prune_notification_log(self, before: str) -> int:
        """Delete entries whose occurrence sorts before ``before``.

        ISO dates and datetimes order lexicographically, so an ISO date
        works as the cutoff for both forms of occurrence. The record of
        which items have been notified is kept.
        """
        cursor = self.connection.execute(
            "DELETE FROM notification_log WHERE occurrence < ?", (before,)
        )
        return cursor.rowcount

    def clear(self) -> None:
        """Clear all data from the database (for testing)."""
        with self.transaction() as conn:
            conn.execute("DELETE FROM notification_log")
            conn.execute("DELETE FROM notified_items")
            conn.execute("DELETE FROM snoozed_reminders")
            conn.execute("DELETE FROM reminder_outcomes")
            conn.execute("DELETE FROM focus_sessions")
            conn.execute("DELETE FROM pending_syncs")
            conn.execute("DELETE FROM list_sync_rules")
            conn.execute("DELETE FROM selected_group_lists")
            conn.execute("DELETE FROM device_groups")
            conn.execute("DELETE FROM sync_groups")
            conn.execute("DELETE FROM devices")
            conn.execute("DELETE FROM items")
            conn.execute("DELETE FROM lists")
            conn.execute("DELETE FROM metadata WHERE key != 'schema_version'")
