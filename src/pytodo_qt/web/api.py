"""REST API handlers for the embedded web server.

All handlers operate on the in-memory Database object directly (safe because
the aiohttp server runs on the same qasync event loop as Qt). After writes,
a UI refresh is scheduled via QTimer.singleShot(0, ...).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import time as _time
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from aiohttp import WSCloseCode, web

from ..core import settings
from ..core.calendar_layout import compute_bar_state, compute_bar_window
from ..core.models import (
    TodoItem,
    TodoList,
    create_todo_item,
    create_todo_list,
    format_recurrence,
    format_recurrence_short,
    is_overdue,
    recurrence_start,
)
from ..core.notification_policy import ADVANCE_DAYS_RANGE, AdvanceCadence

if TYPE_CHECKING:
    from collections.abc import Callable

    from PyQt6.QtGui import QUndoStack

    from ..core.config import ConfigManager
    from ..core.models import Database
    from ..core.nlp_parser import EntitySpan
    from ..gui.commands import CompletionState
    from .device_store import PairedDevice


@dataclass(frozen=True)
class TickOnRecord:
    """The latest tick of an item made from the page, as its Undo needs it."""

    change_id: str | None
    before: CompletionState
    # The item's time of change as the tick left it: with another one,
    # the item has been changed since.
    updated_at: int


# Typed app keys (shared with server.py, defined here to avoid circular imports)
database_key: web.AppKey[Database] = web.AppKey("database")
save_callback_key: web.AppKey[Callable[[], None]] = web.AppKey("save_callback")
config_manager_key: web.AppKey[ConfigManager] = web.AppKey("config_manager")
ws_clients_key: web.AppKey[set[web.WebSocketResponse]] = web.AppKey("ws_clients")
web_server_key: web.AppKey[Any] = web.AppKey("web_server")
device_store_key: web.AppKey[Any] = web.AppKey("device_store")
# The paired device that a request comes from, set by auth_middleware.
authenticated_device_key: web.RequestKey[PairedDevice] = web.RequestKey("authenticated_device")
# Where a WebSocket keeps the id of the paired device that opened it.
ws_device_id_key: web.ResponseKey[str] = web.ResponseKey("device_id")
main_window_key: web.AppKey[Any] = web.AppKey("main_window")
analytics_key: web.AppKey[Any] = web.AppKey("analytics")
ticks_key: web.AppKey[dict[UUID, TickOnRecord]] = web.AppKey("ticks")


_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline';"
        " img-src 'self' data:; connect-src 'self' wss:; font-src 'self'"
    ),
}


@web.middleware
async def security_headers_middleware(
    request: web.Request, handler: Callable[..., Any]
) -> web.StreamResponse:
    """Add security headers to all responses."""
    response = await handler(request)
    for key, value in _SECURITY_HEADERS.items():
        # Don't override per-response CSP (e.g., auto-login nonce)
        if key not in response.headers:
            response.headers[key] = value
    return response


# Debounced last_seen tracking: device_id → last_update_timestamp
_last_seen_cache: dict[str, float] = {}
_LAST_SEEN_DEBOUNCE_SECONDS = 60


@web.middleware
async def revalidation_middleware(
    request: web.Request, handler: Callable[..., Any]
) -> web.StreamResponse:
    """Have browsers check the page's files with the server before reuse.

    Without a caching instruction a browser decides for itself how long
    a file stays fresh, and can show a page from before the last change
    to it. "no-cache" permits storing the file but requires asking
    whether it has changed; an unchanged file is answered with 304 and
    no body.
    """
    response = await handler(request)
    path = request.path
    if path in ("/", "/sw.js") or path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


@web.middleware
async def auth_middleware(request: web.Request, handler: Callable[..., Any]) -> web.StreamResponse:
    """Require per-device Bearer token for API and WebSocket requests."""
    import time as _time

    from .device_store import WebDeviceStore

    device_store: WebDeviceStore | None = request.app.get(device_store_key)
    if device_store is None:
        return await handler(request)  # Test mode — no auth

    # Public paths: static assets, login page, pairing endpoint, CA cert
    path = request.path
    if path in ("/", "/sw.js", "/api/auth", "/ca.pem", "/reconnect") or path.startswith("/static/"):
        return await handler(request)

    # Extract token from Bearer header or query param
    token = None
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:]
    elif "token" in request.query:
        token = request.query["token"]

    if not token:
        return web.json_response({"error": "Authentication required", "status": 401}, status=401)

    device = device_store.get_device_by_token(token)
    if device is None:
        return web.json_response({"error": "Authentication required", "status": 401}, status=401)

    # Stash device on request for downstream handlers
    request[authenticated_device_key] = device

    # Debounced last_seen update
    now = _time.time()
    last_update = _last_seen_cache.get(device.id, 0)
    if now - last_update >= _LAST_SEEN_DEBOUNCE_SECONDS:
        device_store.update_last_seen(device.id)
        _last_seen_cache[device.id] = now

    return await handler(request)


def _bar_fields(item: TodoItem) -> dict[str, Any]:
    """Compute the calendar bar window and lifecycle state for an item.

    Returns a dict with four keys: bar_origin_ms, bar_end_ms, bar_kind,
    bar_state. All four are None when the item has no due date (and
    therefore no place on a calendar grid). The lifecycle state is
    computed against the current wall clock at serialization time;
    callers that need a fresh value should re-fetch the item.
    """
    window = compute_bar_window(item)
    if window is None:
        return {
            "bar_origin_ms": None,
            "bar_end_ms": None,
            "bar_kind": None,
            "bar_state": None,
        }
    state = compute_bar_state(item, window, datetime.now())
    return {
        "bar_origin_ms": int(window.origin.timestamp() * 1000),
        "bar_end_ms": int(window.end.timestamp() * 1000),
        "bar_kind": window.kind.value,
        "bar_state": state.value,
    }


def _effective_time_block(item: TodoItem) -> str | None:
    """Resolve the time block to display for an item.

    Returns the stored `due_time_block` when the task was parsed or
    edited with an explicit block (morning / afternoon / evening /
    night and their early/late variants). Falls back to deriving
    from `due_time`'s hour via the active TimeBlockConfig when only
    a numeric deadline is set. Returns None when neither anchor is
    present, meaning the task has no time-of-day position.
    """
    if item.due_time_block:
        return item.due_time_block
    if item.due_time is None:
        return None
    try:
        from ..core.config import get_config

        cfg = get_config()
        return cfg.time_blocks.block_for_hour(item.due_time.hour)
    except Exception:
        from ..core.config import TimeBlockConfig

        return TimeBlockConfig().block_for_hour(item.due_time.hour)


def _item_to_json(item: TodoItem) -> dict[str, Any]:
    """Serialize a TodoItem for the JSON API."""
    return {
        "id": str(item.id),
        "reminder": item.reminder,
        "priority": item.priority,
        "complete": item.complete,
        "due_date": item.due_date.isoformat() if item.due_date else None,
        "due_time": item.due_time.isoformat() if item.due_time else None,
        "tags": item.tags,
        "time_spent": item.time_spent,
        "parent_id": str(item.parent_id) if item.parent_id else None,
        "board_column": item.board_column,
        "pomodoro_count": item.pomodoro_count,
        "estimated_pomodoros": item.estimated_pomodoros,
        "estimated_minutes": item.estimated_minutes,
        "work_duration": item.work_duration,
        "break_duration": item.break_duration,
        "long_break_duration": item.long_break_duration,
        "is_recurring": item.is_recurring,
        "recurrence_type": item.recurrence_type,
        "recurrence_interval": item.recurrence_interval,
        "recurrence_end_date": (
            item.recurrence_end_date.isoformat() if item.recurrence_end_date else None
        ),
        "recurrence_end_count": item.recurrence_end_count,
        "recurrence_count": item.recurrence_count,
        "missed_recurrences": item.missed_recurrences,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "recurrence_display": format_recurrence_short(item),
        "recurrence_display_full": format_recurrence(item),
        "due_time_end": item.due_time_end.isoformat() if item.due_time_end else None,
        "due_time_block": item.due_time_block,
        "event_date": item.event_date.isoformat() if item.event_date else None,
        "remind_before_days": item.remind_before_days,
        "reminder_cadence": item.reminder_cadence,
        "conditions": item.conditions,
        "completed_at": item.completed_at,
        "effective_time_block": _effective_time_block(item),
        **_bar_fields(item),
    }


def _list_to_json(lst: TodoList) -> dict[str, Any]:
    """Serialize a TodoList for the JSON API."""
    return {
        "id": str(lst.id),
        "name": lst.name,
        "board_columns": lst.board_columns,
        "wip_limits": lst.wip_limits,
        "updated_at": lst.updated_at,
    }


def _error(status: int, message: str) -> web.Response:
    """Return a JSON error response."""
    return web.json_response({"error": message, "status": status}, status=status)


async def _required_body(request: web.Request) -> dict[str, Any] | None:
    """The JSON object a request has to carry; None where it carries none.

    None for a request without a body, and for a body that cannot be
    read, is no JSON, or is JSON of another kind than an object. The
    handler answers 400 and applies nothing.
    """
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


async def _optional_body(request: web.Request) -> dict[str, Any] | None:
    """The JSON object a request may carry: empty where it sent no body.

    A change carries the time of the item as its sender last saw it, and
    is refused where the item has changed since. A request that sent no
    body asks for no such check, and has an empty one. A body that was
    sent and cannot be read is another matter: the sender has gone
    before it was read, or it is cut off or malformed. Taken for empty,
    the change would be applied without the check its sender asked for;
    it is None here, and the handler answers 400 and applies nothing.
    """
    if not request.body_exists:
        return {}
    return await _required_body(request)


# How many of the changes last applied to an item are remembered by
# their ids.
_CHANGE_IDS_KEPT = 8


def _change_id(body: dict[str, Any]) -> str | None:
    """The id the page gave a change; None for a request that names none.

    The page gives every change it sends an id of its own, and may
    deliver the same change more than once: its answer was lost, or the
    request was given up while the server was silent. Applied once, the
    change is answered as done the second time. Without this the second
    delivery was refused as out of date, the item having changed since
    the page saw it, by that same change; and the page told of a
    conflict where there was none.
    """
    value = body.get("change_id")
    return value if isinstance(value, str) and 0 < len(value) <= 64 else None


def _change_was_applied(db: Database, item_id: UUID, change_id: str | None) -> bool:
    """Whether the change of that id is among those last applied to the item."""
    return change_id is not None and change_id in db.web_change_ids.get(item_id, ())


def _record_change(db: Database, item_id: UUID, change_id: str | None) -> None:
    """Remember a change that is being applied to an item, by its id.

    The ids of the last few changes are kept for each item. A change is
    delivered again before anything else the same page sends for the
    item, so its id is still among them unless as many changes from
    other devices came in between; the item has then changed elsewhere
    in fact, and the second delivery is refused as any stale change is.
    """
    if change_id is None:
        return
    kept = db.web_change_ids.setdefault(item_id, [])
    kept.append(change_id)
    del kept[:-_CHANGE_IDS_KEPT]


def _is_deleted_item(db: Database, item_id: UUID) -> bool:
    """Whether an item that was not found is a deleted one of a list the page may see.

    Asked where _find_item_and_list found no item of the id: one that is
    still on record in such a list is then a deleted one.
    """
    return any(
        item_id in lst.items for lst in db.lists.values() if not (lst.deleted or lst.private)
    )


def _conflict_response(current_data: dict[str, Any]) -> web.Response:
    """Return a 409 Conflict response with the entity's current state."""
    return web.json_response(
        {"error": "Conflict: item was modified", "status": 409, "current": current_data},
        status=409,
    )


def setup_routes(app: web.Application) -> None:
    """Register all API routes on the aiohttp application."""
    app[ticks_key] = {}
    # List endpoints
    app.router.add_get("/api/lists", handle_get_lists)
    app.router.add_get("/api/lists/{list_id}", handle_get_list)
    app.router.add_post("/api/lists", handle_create_list)
    app.router.add_put("/api/lists/{list_id}", handle_rename_list)
    app.router.add_delete("/api/lists/{list_id}", handle_delete_list)
    # Board / column endpoints
    app.router.add_get("/api/lists/{list_id}/board", handle_get_board)
    app.router.add_patch("/api/lists/{list_id}/columns", handle_update_columns)
    # Item endpoints
    app.router.add_post("/api/lists/{list_id}/items", handle_create_item)
    app.router.add_put("/api/items/{item_id}", handle_update_item)
    app.router.add_delete("/api/items/{item_id}", handle_delete_item)
    app.router.add_patch("/api/items/{item_id}/toggle", handle_toggle_item)
    app.router.add_patch("/api/items/{item_id}/undo-tick", handle_undo_tick)
    app.router.add_patch("/api/items/{item_id}/move", handle_move_item)
    app.router.add_patch("/api/items/{item_id}/parent", handle_set_parent)
    app.router.add_patch("/api/items/{item_id}/restore", handle_restore_item)
    # Trash endpoint (recently deleted)
    app.router.add_get("/api/trash", handle_get_trash)
    # Utility endpoints
    app.router.add_post("/api/parse", handle_parse)
    app.router.add_get("/api/tags", handle_get_tags)
    app.router.add_get("/api/status", handle_status)
    # Sort configuration
    app.router.add_get("/api/sort", handle_get_sort)
    app.router.add_put("/api/sort", handle_update_sort)
    # Analytics
    app.router.add_get("/api/analytics/upcoming", handle_analytics_upcoming)
    app.router.add_get("/api/analytics/streak", handle_analytics_streak)
    app.router.add_get("/api/analytics/insights", handle_analytics_insights)
    app.router.add_get("/api/analytics/completion_timing", handle_analytics_completion_timing)
    app.router.add_get("/api/analytics/slip_rate", handle_analytics_slip_rate)
    app.router.add_get("/api/analytics/cycle_time", handle_analytics_cycle_time)
    app.router.add_get("/api/analytics/reminders", handle_analytics_reminders)
    # Calendar hour-grid segments
    app.router.add_get("/api/calendar/segments", handle_calendar_segments)
    # Board layout presets
    app.router.add_get("/api/presets", handle_get_presets)
    app.router.add_post("/api/lists/{list_id}/apply-preset", handle_apply_preset)
    # WebSocket
    app.router.add_get("/ws", handle_websocket)
    app.router.add_get("/reconnect", handle_reconnect)
    # Undo/redo
    app.router.add_post("/api/undo", handle_undo)
    app.router.add_post("/api/redo", handle_redo)
    app.router.add_get("/api/undo-state", handle_undo_state)
    # Authentication & device management
    app.router.add_post("/api/auth", handle_pair)
    app.router.add_get("/api/devices", handle_get_devices)
    app.router.add_patch("/api/devices/{device_id}", handle_rename_device)
    app.router.add_delete("/api/devices/{device_id}", handle_remove_device)
    app.router.add_get("/ca.pem", handle_ca_cert_download)


# ---------------------------------------------------------------------------
# List handlers
# ---------------------------------------------------------------------------


def _list_stamp(lst: TodoList) -> str:
    """A short digest of what ``GET /api/lists/{id}`` answers for a list.

    The page keeps a copy of every list for use without the server. It
    stores this stamp with each copy and reads a list again only where
    the stamp in ``GET /api/lists`` differs from the one it stored: the
    list's own time of change does not move when one of its tasks does.
    """
    content = [
        lst.name,
        lst.board_columns,
        lst.wip_limits,
        lst.updated_at,
        [_item_to_json(item) for item in lst.active_items()],
    ]
    text = json.dumps(content, sort_keys=True, separators=(",", ":"))
    return hashlib.blake2b(text.encode(), digest_size=8).hexdigest()


async def handle_get_lists(request: web.Request) -> web.Response:
    """GET /api/lists — Return all non-private lists with item counts."""
    db: Database = request.app[database_key]
    result = []
    for lst in db.lists.values():
        if lst.deleted or lst.private:
            continue
        overdue_count = sum(
            1 for i in lst.active_items() if not i.complete and is_overdue(i.due_date, i.due_time)
        )
        result.append(
            {
                "id": str(lst.id),
                "name": lst.name,
                "item_count": lst.active_item_count(),
                "completed_count": sum(1 for i in lst.active_items() if i.complete),
                "overdue_count": overdue_count,
                "board_columns": lst.board_columns,
                "is_private": False,
                "updated_at": lst.updated_at,
                "stamp": _list_stamp(lst),
            }
        )
    return web.json_response({"lists": result})


async def handle_get_list(request: web.Request) -> web.Response:
    """GET /api/lists/{list_id} — Return a single list with all items.

    Supports query-string filtering:
      ?q=text         — substring match on reminder
      ?tags=@a,@b     — items matching ANY of the given tags
      ?priority=1,2   — items matching any of the given priorities
      ?status=active  — "active", "completed", or "all" (default: "all")
      ?due=overdue    — "overdue", "today", "week", "none" (items with no date)
    """
    db: Database = request.app[database_key]
    try:
        list_id = UUID(request.match_info["list_id"])
    except ValueError:
        return _error(400, "Invalid list ID")

    lst = db.get_list(list_id)
    if lst is None or lst.deleted or lst.private:
        return _error(404, "List not found")

    items_iter = lst.active_items()
    items = _apply_filters(list(items_iter), request.query)

    return web.json_response(
        {
            "id": str(lst.id),
            "name": lst.name,
            "board_columns": lst.board_columns,
            "wip_limits": lst.wip_limits,
            "updated_at": lst.updated_at,
            # Of the whole list, whatever the query left of it.
            "stamp": _list_stamp(lst),
            "items": [_item_to_json(i) for i in items],
        }
    )


async def handle_create_list(request: web.Request) -> web.Response:
    """POST /api/lists — Create a new list."""
    db: Database = request.app[database_key]
    body = await _required_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")

    name = body.get("name", "").strip()
    if not name:
        return _error(400, "List name is required")

    lst = create_todo_list(name)
    window = request.app.get(main_window_key)
    if window:
        from ..gui.commands import AddListCommand

        cmd = AddListCommand(window, lst, window._database.active_list_id, activate=False)
        window._undo_stack.push(cmd)
    else:
        db.add_list(lst)
        _schedule_save_and_refresh(request)
    return web.json_response({"id": str(lst.id), "name": lst.name}, status=201)


async def handle_rename_list(request: web.Request) -> web.Response:
    """PUT /api/lists/{list_id} — Rename a list."""
    db: Database = request.app[database_key]
    try:
        list_id = UUID(request.match_info["list_id"])
    except ValueError:
        return _error(400, "Invalid list ID")

    lst = db.get_list(list_id)
    if lst is None or lst.deleted or lst.private:
        return _error(404, "List not found")

    body = await _required_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")

    name = body.get("name", "").strip()
    if not name:
        return _error(400, "List name is required")

    client_updated_at = body.get("updated_at")
    if (
        client_updated_at is not None
        and not body.get("force")
        and client_updated_at < lst.updated_at
    ):
        return _conflict_response(_list_to_json(lst))

    window = request.app.get(main_window_key)
    old_name = lst.name
    if window:
        from ..gui.commands import RenameListCommand

        cmd = RenameListCommand(window, list_id, old_name, name)
        window._undo_stack.push(cmd)
    else:
        lst.name = name
        lst.mark_updated()
        _schedule_save_and_refresh(request)
    return web.json_response({"id": str(lst.id), "name": lst.name, "updated_at": lst.updated_at})


async def handle_delete_list(request: web.Request) -> web.Response:
    """DELETE /api/lists/{list_id} — Soft-delete a list."""
    db: Database = request.app[database_key]
    try:
        list_id = UUID(request.match_info["list_id"])
    except ValueError:
        return _error(400, "Invalid list ID")

    lst = db.get_list(list_id)
    if lst is None or lst.deleted or lst.private:
        return _error(404, "List not found")

    body = await _optional_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")
    client_updated_at = body.get("updated_at")
    if (
        client_updated_at is not None
        and not body.get("force")
        and client_updated_at < lst.updated_at
    ):
        return _conflict_response(_list_to_json(lst))

    window = request.app.get(main_window_key)
    if window:
        from ..gui.commands import DeleteListCommand

        # Find next active list if deleting the current one
        new_active_id = None
        if db.active_list_id == list_id:
            for other in db.lists.values():
                if other.id != list_id and not other.deleted:
                    new_active_id = other.id
                    break
        cmd = DeleteListCommand(window, list_id, lst.name, new_active_id)
        window._undo_stack.push(cmd)
    else:
        lst.mark_deleted()
        _schedule_save_and_refresh(request)
    return web.json_response({"ok": True})


# ---------------------------------------------------------------------------
# Board / column handlers
# ---------------------------------------------------------------------------


async def handle_get_board(request: web.Request) -> web.Response:
    """GET /api/lists/{list_id}/board — Items grouped by kanban column."""
    db: Database = request.app[database_key]
    try:
        list_id = UUID(request.match_info["list_id"])
    except ValueError:
        return _error(400, "Invalid list ID")

    lst = db.get_list(list_id)
    if lst is None or lst.deleted or lst.private:
        return _error(404, "List not found")

    columns: dict[str, list[dict[str, Any]]] = {col: [] for col in lst.board_columns}
    children_by_parent: dict[str, list[dict[str, Any]]] = {}
    active = list(lst.active_items())
    for item in active:
        if item.parent_id is not None:
            pid = str(item.parent_id)
            children_by_parent.setdefault(pid, []).append(_item_to_json(item))
            continue  # subtasks don't appear as top-level board cards
        col = item.board_column if item.board_column in columns else lst.board_columns[0]
        item_json = _item_to_json(item)
        item_json["subtasks"] = []  # populated below
        columns[col].append(item_json)

    # Attach subtasks to their parent cards
    for col_items in columns.values():
        for card in col_items:
            card["subtasks"] = children_by_parent.get(card["id"], [])

    return web.json_response(
        {
            "id": str(lst.id),
            "name": lst.name,
            "board_columns": lst.board_columns,
            "wip_limits": lst.wip_limits,
            "updated_at": lst.updated_at,
            "columns": columns,
        }
    )


async def handle_update_columns(request: web.Request) -> web.Response:
    """PATCH /api/lists/{list_id}/columns — Manage board columns.

    Body actions:
      {"action": "add", "name": "Review"}
      {"action": "remove", "name": "Review"}
      {"action": "rename", "old_name": "Review", "new_name": "QA"}
      {"action": "reorder", "columns": ["To Do", "Review", "Done"]}
      {"action": "set_wip_limit", "name": "In Progress", "limit": 3}
    """
    db: Database = request.app[database_key]
    try:
        list_id = UUID(request.match_info["list_id"])
    except ValueError:
        return _error(400, "Invalid list ID")

    lst = db.get_list(list_id)
    if lst is None or lst.deleted or lst.private:
        return _error(404, "List not found")

    body = await _required_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")

    client_updated_at = body.get("updated_at")
    if (
        client_updated_at is not None
        and not body.get("force")
        and client_updated_at < lst.updated_at
    ):
        return _conflict_response(_list_to_json(lst))

    action = body.get("action", "")
    window = request.app.get(main_window_key)

    if action == "add":
        name = body.get("name", "").strip()
        if not name:
            return _error(400, "Column name is required")
        if name in lst.board_columns:
            return _error(400, "Column already exists")
        if window:
            from ..gui.commands import AddColumnCommand

            window._undo_stack.push(AddColumnCommand(window, list_id, name))
        else:
            lst.board_columns.append(name)

    elif action == "remove":
        name = body.get("name", "").strip()
        if name not in lst.board_columns:
            return _error(404, "Column not found")
        if len(lst.board_columns) <= 3:
            return _error(400, "Cannot have fewer than 3 columns")
        if name == lst.board_columns[0]:
            return _error(400, "Cannot delete the first column (inbox)")
        if name == lst.board_columns[-1]:
            return _error(400, "Cannot delete the last column (completion)")
        if window:
            from ..gui.commands import RemoveColumnCommand

            idx = lst.board_columns.index(name)
            window._undo_stack.push(RemoveColumnCommand(window, list_id, name, idx))
        else:
            fallback = lst.board_columns[0]
            for item in lst.active_items():
                if item.board_column == name:
                    item.board_column = fallback
                    item.mark_updated()
            lst.board_columns.remove(name)
            lst.wip_limits.pop(name, None)

    elif action == "rename":
        old_name = body.get("old_name", "").strip()
        new_name = body.get("new_name", "").strip()
        if not new_name:
            return _error(400, "New column name is required")
        if old_name not in lst.board_columns:
            return _error(404, "Column not found")
        if new_name in lst.board_columns:
            return _error(400, "Column name already exists")
        if window:
            from ..gui.commands import RenameColumnCommand

            window._undo_stack.push(RenameColumnCommand(window, list_id, old_name, new_name))
        else:
            idx = lst.board_columns.index(old_name)
            lst.board_columns[idx] = new_name
            if old_name in lst.wip_limits:
                lst.wip_limits[new_name] = lst.wip_limits.pop(old_name)
            for item in lst.active_items():
                if item.board_column == old_name:
                    item.board_column = new_name
                    item.mark_updated()

    elif action == "reorder":
        columns = body.get("columns")
        if not isinstance(columns, list) or set(columns) != set(lst.board_columns):
            return _error(400, "Must provide all existing columns in new order")
        if window:
            from ..gui.commands import ReorderColumnsCommand

            window._undo_stack.push(ReorderColumnsCommand(window, list_id, columns))
        else:
            lst.board_columns = columns

    elif action == "set_wip_limit":
        name = body.get("name", "").strip()
        limit = int(body.get("limit", 0))
        if name not in lst.board_columns:
            return _error(404, "Column not found")
        if name == lst.board_columns[0] or name == lst.board_columns[-1]:
            return _error(400, "Cannot set WIP limit on first or last column")
        if window:
            from ..gui.commands import SetWipLimitCommand

            old_limit = lst.wip_limits.get(name, 0)
            window._undo_stack.push(SetWipLimitCommand(window, list_id, name, old_limit, limit))
        else:
            lst.set_wip_limit(name, limit)

    else:
        return _error(400, f"Unknown action: {action}")

    if not window:
        lst.mark_updated()
        _schedule_save_and_refresh(request)
    return web.json_response(
        {
            "board_columns": lst.board_columns,
            "wip_limits": lst.wip_limits,
            "updated_at": lst.updated_at,
        }
    )


# ---------------------------------------------------------------------------
# Item handlers
# ---------------------------------------------------------------------------


def _apply_item_fields(item: TodoItem, body: dict[str, Any], lst: TodoList | None = None) -> None:
    """Apply mutable fields from a request body to a TodoItem."""
    if "reminder" in body:
        item.reminder = str(body["reminder"]).strip()
    if "priority" in body:
        p = int(body["priority"])
        if p in (1, 2, 3):
            item.priority = p
    if "complete" in body:
        new_complete = bool(body["complete"])
        if "completed_at" in body:
            # Sync path — preserve the remote's actual completion timestamp
            # verbatim instead of stamping with NOW.
            item.mark_done(new_complete)
            ca = body["completed_at"]
            item.completed_at = int(ca) if ca is not None else None
            item.mark_updated()
        else:
            # User-action path — mark_done() generates a fresh timestamp
            # on the True transition and clears it on the False transition.
            item.mark_done(new_complete)
    elif "completed_at" in body:
        # Edit-only path — the client is correcting just the timestamp
        # (e.g. fixing an inaccurate completion time on an already-complete
        # item). Direct assignment preserves the value.
        ca = body["completed_at"]
        item.completed_at = int(ca) if ca is not None else None
        item.mark_updated()
    if "tags" in body and isinstance(body["tags"], list):
        item.tags = [str(t) for t in body["tags"]]
    if "due_date" in body:
        val = body["due_date"]
        item.due_date = date.fromisoformat(val) if val else None
    if "due_time" in body:
        val = body["due_time"]
        item.due_time = time.fromisoformat(val) if val else None
    if "board_column" in body:
        col = str(body["board_column"])
        if lst is None or col in lst.board_columns:
            item.board_column = col
    if "parent_id" in body:
        val = body["parent_id"]
        item.parent_id = UUID(val) if val else None
    if "estimated_pomodoros" in body:
        item.estimated_pomodoros = max(0, int(body["estimated_pomodoros"]))
    if "estimated_minutes" in body:
        item.estimated_minutes = max(0, int(body["estimated_minutes"]))
    if "work_duration" in body:
        item.work_duration = max(0, min(120, int(body["work_duration"])))
    if "break_duration" in body:
        item.break_duration = max(0, min(60, int(body["break_duration"])))
    if "long_break_duration" in body:
        item.long_break_duration = max(0, min(60, int(body["long_break_duration"])))
    if "recurrence_type" in body:
        val = body["recurrence_type"]
        if val in ("minutely", "daily", "weekly", "monthly", "yearly", None):
            item.recurrence_type = val
    if "recurrence_interval" in body:
        item.recurrence_interval = max(1, int(body["recurrence_interval"]))
    if "recurrence_end_date" in body:
        val = body["recurrence_end_date"]
        item.recurrence_end_date = date.fromisoformat(val) if val else None
    if "recurrence_end_count" in body:
        val = body["recurrence_end_count"]
        item.recurrence_end_count = int(val) if val is not None else None
    if "due_time_end" in body:
        val = body["due_time_end"]
        item.due_time_end = time.fromisoformat(val) if val else None
    if "due_time_block" in body:
        val = body["due_time_block"]
        item.due_time_block = str(val) if val else None
    if "event_date" in body:
        val = body["event_date"]
        item.event_date = date.fromisoformat(val) if val else None
    if "remind_before_days" in body:
        item.remind_before_days = max(0, int(body["remind_before_days"]))
    if "reminder_cadence" in body:
        val = str(body["reminder_cadence"])
        if val in ("none", "once", "daily_until_due"):
            item.reminder_cadence = val
    if "remind_before_days" in body or "reminder_cadence" in body:
        # The two fields mean something only as a pair. The cadence
        # decides: none stores no day count, and any other stores a
        # count inside the range the reminder supports.
        if item.reminder_cadence == AdvanceCadence.NONE.value:
            item.remind_before_days = 0
        else:
            low, high = ADVANCE_DAYS_RANGE
            item.remind_before_days = min(max(item.remind_before_days, low), high)
    if "conditions" in body:
        item.conditions = body["conditions"] if body["conditions"] else None


async def handle_create_item(request: web.Request) -> web.Response:
    """POST /api/lists/{list_id}/items — Add an item to a list.

    Accepts all item fields. When ``parse_nlp`` is true, the ``reminder``
    text is run through the NLP parser first and extracted fields are applied
    (explicit fields in the body override parsed values). Everything the
    parser reads is kept, as when the same text is typed into the desktop's
    Add Todo: subtasks written inline ("pack: socks, charger") are created
    as child items. The response is the parent item.

    ``priority_words`` carries what was decided in the add sheet for
    words that may be a priority (see :func:`_priority_words`).

    The page gives the item its id (``id``, a UUID) and may deliver the
    same add more than once: its answer was lost, or it gave the request
    up while the server was silent. An id is created once. A later
    delivery creates nothing and is answered 200 with the id and
    ``already_added``, whatever has become of the item since: the answer
    says nothing of an item the page may no longer see. Without an id
    the server makes one, as for a page of an earlier version.

    The item and its inline subtasks are added in one step and saved
    together, with the record of the id.
    """
    db: Database = request.app[database_key]
    try:
        list_id = UUID(request.match_info["list_id"])
    except ValueError:
        return _error(400, "Invalid list ID")

    lst = db.get_list(list_id)
    if lst is None or lst.deleted or lst.private:
        return _error(404, "List not found")

    body = await _required_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")

    reminder = body.get("reminder", "").strip()
    if not reminder:
        return _error(400, "Item reminder text is required")

    given_id: UUID | None = None
    if body.get("id") is not None:
        try:
            given_id = UUID(str(body["id"]))
        except ValueError:
            return _error(400, "Invalid item ID")
        if _item_was_added(db, given_id):
            return web.json_response({"id": str(given_id), "already_added": True})

    # NLP parsing: extract fields from natural language, then let explicit
    # body fields override.
    priority_words = _priority_words(body)
    if priority_words is None:
        return _error(400, "Invalid priority_words")
    advance_reminder_parsed = False
    subtask_reminders: list[str] = []
    result = None
    if body.get("parse_nlp"):
        from ..core.nlp_parser import parse as nlp_parse

        result = nlp_parse(reminder, priority_words=priority_words)
        if not result.reminder.strip():
            return _error(400, "Item reminder text is required")
        item = create_todo_item(result.reminder)
        if result.due_date is not None:
            item.due_date = result.due_date
        if result.due_time is not None:
            item.due_time = result.due_time
        if result.due_time_end is not None:
            item.due_time_end = result.due_time_end
        if result.due_time_block:
            item.due_time_block = result.due_time_block
        if result.event_date is not None:
            item.event_date = result.event_date
        if result.priority is not None:
            item.priority = result.priority
        if result.tags:
            item.tags = result.tags
        if result.recurrence_type is not None:
            item.recurrence_type = result.recurrence_type
            item.recurrence_interval = result.recurrence_interval
            item.recurrence_day = result.recurrence_day
            if "due_time" not in body:
                item.due_date, item.due_time = recurrence_start(
                    item.due_date, item.due_time, result.recurrence_type, result.recurrence_interval
                )
        if result.recurrence_end_count is not None:
            item.recurrence_end_count = result.recurrence_end_count
        if result.pomodoro_estimate is not None:
            item.estimated_pomodoros = result.pomodoro_estimate
        if result.estimated_minutes:
            item.estimated_minutes = result.estimated_minutes
        if result.work_duration:
            item.work_duration = result.work_duration
        if result.conditions:
            item.conditions = result.conditions
        subtask_reminders = result.subtask_reminders
        if result.remind_before_days:
            item.remind_before_days = result.remind_before_days
            item.reminder_cadence = result.reminder_cadence
            advance_reminder_parsed = True
    else:
        item = create_todo_item(reminder)

    if given_id is not None:
        item.id = given_id

    # Explicit body fields override NLP results
    _apply_item_fields(item, {k: v for k, v in body.items() if k != "reminder"}, lst)
    if result is not None and "recurrence_end_date" not in body:
        item.recurrence_end_date = result.recurrence_end_for(item.due_date)

    # A subtask belongs to an item of this list that is still there. Where
    # the item it was added to has been deleted meanwhile, or is not
    # known, it is added at the top level: that is where the subtasks of
    # a deleted item go (DeleteItemsCommand).
    if item.parent_id is not None:
        parent = lst.get_item(item.parent_id)
        if parent is None or parent.deleted:
            item.parent_id = None

    # An advance reminder counts back from the due date, so one taken
    # from the text is dropped when the item ends up without a date.
    if (
        advance_reminder_parsed
        and item.due_date is None
        and "remind_before_days" not in body
        and "reminder_cadence" not in body
    ):
        item.remind_before_days = 0
        item.reminder_cadence = "none"

    # Assign default board column if not explicitly set
    if not item.board_column and lst.board_columns:
        item.board_column = lst.board_columns[0]

    # Subtasks written inline become child items, each taking the
    # parent's priority, due date, due time and board column. An item
    # that is itself a subtask gets none.
    children = []
    if item.parent_id is None:
        for sub_text in subtask_reminders:
            child = create_todo_item(
                sub_text, priority=item.priority, due_date=item.due_date, due_time=item.due_time
            )
            child.parent_id = item.id
            child.board_column = item.board_column
            children.append(child)

    # On record before the save, which stores it with the items.
    if given_id is not None:
        db.web_added_ids[given_id] = int(_time.time() * 1000)

    window = request.app.get(main_window_key)
    if window:
        from ..gui.commands import AddItemCommand

        window._undo_stack.push(AddItemCommand(window, list_id, item, children))
    else:
        for added in (item, *children):
            lst.add_item(added)
        _schedule_save_and_refresh(request)
    return web.json_response(_item_to_json(item), status=201)


def _item_was_added(db: Database, item_id: UUID) -> bool:
    """Whether an item of this id has been added, whatever became of it.

    The record of the ids the page gave is asked first, since it holds
    an id after its item is gone; then the items themselves, deleted
    ones and those of private and deleted lists included, so that no id
    is ever given to two items.
    """
    if item_id in db.web_added_ids:
        return True
    return any(item_id in lst.items for lst in db.lists.values())


async def handle_update_item(request: web.Request) -> web.Response:
    """PUT /api/items/{item_id} — Update item fields."""
    db: Database = request.app[database_key]
    try:
        item_id = UUID(request.match_info["item_id"])
    except ValueError:
        return _error(400, "Invalid item ID")

    item, lst = _find_item_and_list(db, item_id)
    if item is None:
        return _error(404, "Item not found")

    body = await _required_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")

    change_id = _change_id(body)
    if _change_was_applied(db, item_id, change_id):
        return web.json_response({**_item_to_json(item), "already_applied": True})
    client_updated_at = body.get("updated_at")
    if (
        client_updated_at is not None
        and not body.get("force")
        and client_updated_at < item.updated_at
    ):
        return _conflict_response(_item_to_json(item))

    # On record before the save, which stores it with the item.
    _record_change(db, item_id, change_id)
    window = request.app.get(main_window_key)
    if window:
        from ..gui.commands import WebUpdateItemCommand

        assert lst is not None
        cmd = WebUpdateItemCommand(window, lst.id, item_id, body)
        window._undo_stack.push(cmd)
    else:
        _apply_item_fields(item, body, lst)
        item.mark_updated()
        _schedule_save_and_refresh(request)
    return web.json_response(_item_to_json(item))


async def handle_delete_item(request: web.Request) -> web.Response:
    """DELETE /api/items/{item_id} — Soft-delete an item."""
    db: Database = request.app[database_key]
    try:
        item_id = UUID(request.match_info["item_id"])
    except ValueError:
        return _error(400, "Invalid item ID")

    item, lst = _find_item_and_list(db, item_id)
    if item is None:
        # Deleted already: that is what this request asks for, whether it
        # is its own second delivery or the item was deleted elsewhere.
        if _is_deleted_item(db, item_id):
            return web.json_response({"ok": True, "already_applied": True})
        return _error(404, "Item not found")

    body = await _optional_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")
    change_id = _change_id(body)
    if _change_was_applied(db, item_id, change_id):
        return web.json_response({"ok": True, "already_applied": True})
    client_updated_at = body.get("updated_at")
    if (
        client_updated_at is not None
        and not body.get("force")
        and client_updated_at < item.updated_at
    ):
        return _conflict_response(_item_to_json(item))

    # On record before the save, which stores it with the item.
    _record_change(db, item_id, change_id)
    window = request.app.get(main_window_key)
    if window and lst:
        from ..gui.commands import DeleteItemsCommand

        cmd = DeleteItemsCommand(window, lst.id, [item_id])
        window._undo_stack.push(cmd)
    else:
        # As DeleteItemsCommand does: the subtasks of a deleted item go
        # to the top level, and are not left under an item that is gone.
        if lst:
            first_column = lst.board_columns[0] if lst.board_columns else ""
            for child in lst.items.values():
                if child.parent_id == item_id and not child.deleted:
                    child.parent_id = None
                    if not child.board_column and first_column:
                        child.board_column = first_column
                    child.mark_updated()
        item.mark_deleted()
        _schedule_save_and_refresh(request)
    return web.json_response({"ok": True})


async def handle_toggle_item(request: web.Request) -> web.Response:
    """PATCH /api/items/{item_id}/toggle — Toggle item completion."""
    db: Database = request.app[database_key]
    try:
        item_id = UUID(request.match_info["item_id"])
    except ValueError:
        return _error(400, "Invalid item ID")

    item, lst = _find_item_and_list(db, item_id)
    if item is None:
        return _error(404, "Item not found")

    body = await _optional_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")
    change_id = _change_id(body)
    if _change_was_applied(db, item_id, change_id):
        return web.json_response({**_item_to_json(item), "already_applied": True})
    client_updated_at = body.get("updated_at")
    if (
        client_updated_at is not None
        and not body.get("force")
        and client_updated_at < item.updated_at
    ):
        return _conflict_response(_item_to_json(item))

    from ..gui.commands import CompletionState

    before = CompletionState.of(item)
    # On record before the save, which stores it with the item.
    _record_change(db, item_id, change_id)
    window = request.app.get(main_window_key)
    if window and lst:
        already_exhausted = (
            item.recurrence_end_count is not None
            and item.recurrence_count >= item.recurrence_end_count
        )
        if item.is_recurring and not item.complete and not already_exhausted:
            from ..core.models import is_recurrence_ended
            from ..gui.commands import ToggleCompleteRecurringCommand

            ended = is_recurrence_ended(item)
            cmd = ToggleCompleteRecurringCommand(
                window,
                lst.id,
                item.id,
                old_due_date=item.due_date,
                new_due_date=item.due_date,
                old_count=item.recurrence_count,
                recurrence_ended=ended,
            )
        else:
            from ..gui.commands import ToggleCompleteCommand

            cmd = ToggleCompleteCommand(window, lst.id, [(item.id, item.complete)])
        from ..gui.commands import CompletionCommand

        completion = CompletionCommand(window, lst.id, [item.id], [cmd])
        completion.web_change_id = change_id
        window._undo_stack.push(completion)
    else:
        item.toggle_complete()
        if lst and lst.board_columns:
            last_col = lst.board_columns[-1]
            if item.complete and item.board_column != last_col:
                item.board_column = last_col
            elif not item.complete and item.board_column == last_col:
                from ..gui.commands import _best_incomplete_column

                item.board_column = _best_incomplete_column(item, lst)
        _schedule_save_and_refresh(request)
    _keep_tick(request, item, change_id, before)
    return web.json_response(_item_to_json(item))


def _keep_tick(
    request: web.Request, item: TodoItem, change_id: str | None, before: CompletionState
) -> None:
    """Keep what a tick replaced, for the Undo on the page's notice of it."""
    request.app[ticks_key][item.id] = TickOnRecord(change_id, before, item.updated_at)


async def handle_undo_tick(request: web.Request) -> web.Response:
    """PATCH /api/items/{item_id}/undo-tick — Take back one tick of an item.

    The request names the tick by the change_id it was made with, so it
    takes back that tick and no other, whatever has been done to other
    items since; POST /api/undo takes back the latest command, which may
    be another client's. An item that has itself changed since, another
    tick or a delete included, is left as it is, and the answer is 409.

    When the latest command is the tick, that command is undone.
    Otherwise the item is put back as it was by a command of its own,
    which leaves the commands made since in place.
    """
    db: Database = request.app[database_key]
    try:
        item_id = UUID(request.match_info["item_id"])
    except ValueError:
        return _error(400, "Invalid item ID")

    body = await _required_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")
    change_id = _change_id(body)
    if change_id is None:
        return _error(400, "change_id is required")

    item, lst = _find_item_and_list(db, item_id)
    if item is None or lst is None:
        if _is_deleted_item(db, item_id):
            return _error(409, "Item was deleted")
        return _error(404, "Item not found")

    ticks = request.app[ticks_key]
    tick = ticks.get(item_id)
    if tick is None:
        return _error(404, "Nothing to undo")
    if tick.change_id != change_id or tick.updated_at != item.updated_at:
        return _conflict_response(_item_to_json(item))
    del ticks[item_id]

    window = request.app.get(main_window_key)
    if window:
        from ..gui.commands import CompletionCommand, TakeBackTickCommand

        stack = window._undo_stack
        latest = stack.command(stack.index() - 1) if stack.canUndo() else None
        if isinstance(latest, CompletionCommand) and latest.web_change_id == change_id:
            stack.undo()
        else:
            take_back = TakeBackTickCommand(window, lst.id, item_id, tick.before)
            stack.push(CompletionCommand(window, lst.id, [item_id], [take_back]))
    else:
        tick.before.put_back(item)
        _schedule_save_and_refresh(request)
    return web.json_response(_item_to_json(item))


async def handle_move_item(request: web.Request) -> web.Response:
    """PATCH /api/items/{item_id}/move — Move item to a kanban column."""
    db: Database = request.app[database_key]
    try:
        item_id = UUID(request.match_info["item_id"])
    except ValueError:
        return _error(400, "Invalid item ID")

    item, lst = _find_item_and_list(db, item_id)
    if item is None:
        return _error(404, "Item not found")

    body = await _required_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")

    change_id = _change_id(body)
    if _change_was_applied(db, item_id, change_id):
        return web.json_response({**_item_to_json(item), "already_applied": True})
    client_updated_at = body.get("updated_at")
    if (
        client_updated_at is not None
        and not body.get("force")
        and client_updated_at < item.updated_at
    ):
        return _conflict_response(_item_to_json(item))

    column = body.get("column", "").strip()
    if not lst or column not in lst.board_columns:
        return _error(400, "Invalid column name")

    # On record before the save, which stores it with the item.
    _record_change(db, item_id, change_id)
    window = request.app.get(main_window_key)
    if window:
        from ..gui.commands import MoveToColumnCommand

        old_column = item.board_column
        auto_complete: bool | None = None
        if column == lst.board_columns[-1]:
            auto_complete = True
        elif old_column == lst.board_columns[-1]:
            auto_complete = False
        cmd = MoveToColumnCommand(window, lst.id, item.id, old_column, column, auto_complete)
        if auto_complete is not None and auto_complete != item.complete:
            from ..gui.commands import CompletionCommand, CompletionState

            before = CompletionState.of(item)
            completion = CompletionCommand(window, lst.id, [item.id], [cmd])
            completion.web_change_id = change_id
            window._undo_stack.push(completion)
            _keep_tick(request, item, change_id, before)
        else:
            window._undo_stack.push(cmd)
    else:
        item.board_column = column
        item.mark_updated()
        _schedule_save_and_refresh(request)
    return web.json_response(_item_to_json(item))


async def handle_set_parent(request: web.Request) -> web.Response:
    """PATCH /api/items/{item_id}/parent — Set or clear parent_id (subtask management)."""
    db: Database = request.app[database_key]
    try:
        item_id = UUID(request.match_info["item_id"])
    except ValueError:
        return _error(400, "Invalid item ID")

    item = _find_item(db, item_id)
    if item is None:
        return _error(404, "Item not found")

    body = await _required_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")

    client_updated_at = body.get("updated_at")
    if (
        client_updated_at is not None
        and not body.get("force")
        and client_updated_at < item.updated_at
    ):
        return _conflict_response(_item_to_json(item))

    parent_id_str = body.get("parent_id")
    new_parent_id: UUID | None = None
    if parent_id_str:
        try:
            new_parent_id = UUID(parent_id_str)
        except ValueError:
            return _error(400, "Invalid parent ID")
        parent = _find_item(db, new_parent_id)
        if parent is None:
            return _error(404, "Parent item not found")
        if parent.parent_id is not None:
            return _error(400, "Cannot nest subtasks more than one level")
        if new_parent_id == item_id:
            return _error(400, "Item cannot be its own parent")

    window = request.app.get(main_window_key)
    _, lst = _find_item_and_list(db, item_id)
    if window and lst:
        from ..gui.commands import ReparentCommand

        cmd = ReparentCommand(window, lst.id, item_id, item.parent_id, new_parent_id)
        window._undo_stack.push(cmd)
    else:
        item.parent_id = new_parent_id
        item.mark_updated()
        _schedule_save_and_refresh(request)
    return web.json_response(_item_to_json(item))


async def handle_restore_item(request: web.Request) -> web.Response:
    """PATCH /api/items/{item_id}/restore — Un-delete a soft-deleted item.

    The request names the item, so it brings back that item whatever has
    been done since it was deleted; POST /api/undo takes back the latest
    command, which may be another client's.

    A delete moves the item's subtasks to the top level, and a restore
    puts them back under it. When the latest command is the delete of
    this one item, that command is undone. Otherwise the item is
    restored as a command of its own, which takes the subtasks from the
    delete's record on the undo stack and leaves the commands made since
    in place. Without that record, after the application has been
    started again, the item comes back alone.
    """
    db: Database = request.app[database_key]
    try:
        item_id = UUID(request.match_info["item_id"])
    except ValueError:
        return _error(400, "Invalid item ID")

    body = await _optional_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")

    # Search across all lists for the deleted item
    for lst in db.lists.values():
        if lst.deleted or lst.private:
            continue
        item = lst.get_item(item_id)
        if item and item.deleted:
            client_updated_at = body.get("updated_at")
            if (
                client_updated_at is not None
                and not body.get("force")
                and client_updated_at < item.updated_at
            ):
                return _conflict_response(_item_to_json(item))
            window = request.app.get(main_window_key)
            if window:
                from ..gui.commands import DeleteItemsCommand, RestoreItemCommand

                stack = window._undo_stack
                latest = stack.command(stack.index() - 1) if stack.canUndo() else None
                if isinstance(latest, DeleteItemsCommand) and latest.deletes_only(lst.id, item_id):
                    stack.undo()
                else:
                    subtasks = _subtasks_moved_by_delete(stack, lst.id, item_id)
                    stack.push(RestoreItemCommand(window, lst.id, item_id, subtasks))
            else:
                item.deleted = False
                item.mark_updated()
                lst.mark_updated()
                _schedule_save_and_refresh(request)
            return web.json_response(_item_to_json(item))

    return _error(404, "Deleted item not found")


def _subtasks_moved_by_delete(stack: Any, list_id: UUID, item_id: UUID) -> list[UUID]:
    """The subtasks an item's delete moved to the top level.

    From the latest command on the undo stack that deleted the item and
    has not been undone; none when the stack holds no such command.
    """
    from ..gui.commands import DeleteItemsCommand

    for position in range(stack.index() - 1, -1, -1):
        command = stack.command(position)
        if isinstance(command, DeleteItemsCommand):
            moved = command.subtasks_moved_from(list_id, item_id)
            if moved is not None:
                return moved
    return []


# ---------------------------------------------------------------------------
# Trash handlers
# ---------------------------------------------------------------------------


async def handle_get_trash(request: web.Request) -> web.Response:
    """GET /api/trash — Return recently deleted items across all lists.

    Items remain as tombstones for 7 days before the sync engine
    garbage-collects them.  This endpoint lets the web UI offer a
    recovery path during that window.
    """
    db: Database = request.app[database_key]
    import time as _time

    now = int(_time.time() * 1000)
    ttl_ms = 7 * 24 * 60 * 60 * 1000  # 7 days

    result: list[dict[str, Any]] = []
    for lst in db.lists.values():
        if lst.deleted or lst.private:
            continue
        for item in lst.items.values():
            if item.deleted and (now - item.updated_at) < ttl_ms:
                entry = _item_to_json(item)
                entry["list_id"] = str(lst.id)
                entry["list_name"] = lst.name
                entry["deleted_ago_ms"] = now - item.updated_at
                result.append(entry)

    # Sort by most recently deleted first
    result.sort(key=lambda x: x["deleted_ago_ms"])
    return web.json_response({"items": result})


# ---------------------------------------------------------------------------
# Utility handlers
# ---------------------------------------------------------------------------


def _priority_words(body: dict[str, Any]) -> dict[str, bool] | None:
    """Read ``priority_words`` from a request: the words as typed, with
    true to read them as the priority and false to keep them in the
    name. None if it is not such a mapping."""
    words = body.get("priority_words")
    if words is None:
        return {}
    if not isinstance(words, dict) or not all(isinstance(yes, bool) for yes in words.values()):
        return None
    return words


def _span_json(span: EntitySpan) -> dict[str, Any]:
    return {
        "start": span.start,
        "end": span.end,
        "text": span.text,
        "kind": span.kind.value,
        "display": span.display,
        "confidence": span.confidence,
        "matched": span.matched,
    }


async def handle_parse(request: web.Request) -> web.Response:
    """POST /api/parse — Parse natural language text into structured fields."""
    body = await _required_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")

    text = body.get("text", "").strip()
    if not text:
        return _error(400, "Text is required")
    priority_words = _priority_words(body)
    if priority_words is None:
        return _error(400, "Invalid priority_words")

    from ..core.nlp_parser import parse as nlp_parse

    result = nlp_parse(text, priority_words=priority_words)

    return web.json_response(
        {
            "reminder": result.reminder,
            "due_date": result.due_date.isoformat() if result.due_date else None,
            "due_time": result.due_time.isoformat() if result.due_time else None,
            "priority": result.priority,
            "tags": result.tags,
            "recurrence_type": result.recurrence_type,
            "recurrence_interval": result.recurrence_interval,
            "recurrence_end_date": (
                result.recurrence_end_date.isoformat() if result.recurrence_end_date else None
            ),
            "recurrence_end_count": result.recurrence_end_count,
            "pomodoro_estimate": result.pomodoro_estimate,
            "estimated_minutes": result.estimated_minutes,
            "work_duration": result.work_duration,
            "due_time_end": result.due_time_end.isoformat() if result.due_time_end else None,
            "due_time_block": result.due_time_block,
            "event_date": result.event_date.isoformat() if result.event_date else None,
            "conditions": result.conditions if result.conditions else [],
            "remind_before_days": result.remind_before_days,
            "reminder_cadence": result.reminder_cadence,
            "spans": [_span_json(s) for s in result.spans],
            "priority_suggestions": [_span_json(s) for s in result.priority_suggestions],
        }
    )


async def handle_get_tags(request: web.Request) -> web.Response:
    """GET /api/tags — Return all known tags across non-private lists."""
    db: Database = request.app[database_key]
    tags: set[str] = set()
    for lst in db.lists.values():
        if lst.deleted or lst.private:
            continue
        for item in lst.active_items():
            tags.update(item.tags)
    return web.json_response({"tags": sorted(tags)})


async def handle_status(request: web.Request) -> web.Response:
    """GET /api/status — Return app status info."""
    db: Database = request.app[database_key]
    lists = [lst for lst in db.active_lists() if not lst.private]
    result: dict[str, Any] = {
        "version": settings.__version__,
        "list_count": len(lists),
        "total_items": sum(lst.active_item_count() for lst in lists),
        "total_completed": sum(lst.completed_count() for lst in lists),
    }
    # Include sort tiers if config manager is available
    cm = request.app.get(config_manager_key)
    if cm is not None:
        result["sort_tiers"] = [
            {"dimension": dim, "reverse": rev} for dim, rev in cm.config.database.sort_tiers()
        ]
        result["sort_updated_at"] = cm.config.database.sort_updated_at
    return web.json_response(result)


# ---------------------------------------------------------------------------
# Sort configuration handlers
# ---------------------------------------------------------------------------

_VALID_SORT_DIMENSIONS = {"completion", "due_date", "priority"}


async def handle_get_sort(request: web.Request) -> web.Response:
    """GET /api/sort — Return current three-tier sort configuration."""
    cm = request.app.get(config_manager_key)
    if cm is None:
        return _error(503, "Sort configuration not available")
    db_config = cm.config.database
    tiers = db_config.sort_tiers()
    return web.json_response(
        {
            "sort_tiers": [{"dimension": dim, "reverse": rev} for dim, rev in tiers],
            "updated_at": db_config.sort_updated_at,
        }
    )


async def handle_update_sort(request: web.Request) -> web.Response:
    """PUT /api/sort — Update three-tier sort configuration.

    Body: {"tiers": [{"dimension": "completion", "reverse": false}, ...]}

    Validates:
      - Exactly 3 tiers
      - Each dimension is one of: completion, due_date, priority
      - All 3 dimensions are unique (no duplicates)
    """
    cm = request.app.get(config_manager_key)
    if cm is None:
        return _error(503, "Sort configuration not available")

    body = await _required_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")

    tiers = body.get("tiers")
    if not isinstance(tiers, list) or len(tiers) != 3:
        return _error(400, "Exactly 3 sort tiers are required")

    dimensions: list[str] = []
    reverses: list[bool] = []
    for tier in tiers:
        if not isinstance(tier, dict):
            return _error(400, "Each tier must be an object with dimension and reverse")
        dim = tier.get("dimension", "")
        if dim not in _VALID_SORT_DIMENSIONS:
            return _error(400, f"Invalid sort dimension: {dim!r}")
        dimensions.append(dim)
        reverses.append(bool(tier.get("reverse", False)))

    if len(set(dimensions)) != 3:
        return _error(400, "All 3 sort dimensions must be unique")

    # Conflict guard — same pattern as item/list endpoints
    db_config = cm.config.database
    client_updated_at = body.get("updated_at")
    if (
        client_updated_at is not None
        and not body.get("force")
        and client_updated_at < db_config.sort_updated_at
    ):
        tiers = db_config.sort_tiers()
        return _conflict_response(
            {
                "sort_tiers": [{"dimension": d, "reverse": r} for d, r in tiers],
                "updated_at": db_config.sort_updated_at,
            }
        )

    # Apply to config
    db_config.sort_tier1 = dimensions[0]
    db_config.sort_tier1_reverse = reverses[0]
    db_config.sort_tier2 = dimensions[1]
    db_config.sort_tier2_reverse = reverses[1]
    db_config.sort_tier3 = dimensions[2]
    db_config.sort_tier3_reverse = reverses[2]
    db_config.sort_updated_at = _time.time()
    cm.save()

    _schedule_save_and_refresh(request)
    return web.json_response(
        {
            "sort_tiers": [
                {"dimension": dim, "reverse": rev}
                for dim, rev in zip(dimensions, reverses, strict=True)
            ],
            "updated_at": db_config.sort_updated_at,
        }
    )


# ---------------------------------------------------------------------------
# Board layout presets
# ---------------------------------------------------------------------------

_BOARD_PRESETS: dict[str, list[str]] = {
    "Simple": ["To Do", "In Progress", "Done"],
    "With Review": ["To Do", "In Progress", "Review", "Done"],
    "With Testing": ["To Do", "In Progress", "Review", "Testing", "Done"],
    "Backlog": ["Backlog", "To Do", "In Progress", "Done"],
}


async def handle_get_presets(request: web.Request) -> web.Response:
    """GET /api/presets — Return available board layout presets."""
    _ = request  # unused but required by aiohttp handler signature
    return web.json_response(
        {"presets": [{"name": name, "columns": cols} for name, cols in _BOARD_PRESETS.items()]}
    )


async def handle_apply_preset(request: web.Request) -> web.Response:
    """POST /api/lists/{list_id}/apply-preset — Apply a board layout preset.

    Body: {"columns": ["To Do", "In Progress", "Done"]}

    Smart item remapping:
      1. Exact column name match -> keep
      2. Last column -> new last column (completion mapping)
      3. Positional remapping for remaining items
      4. Unknown -> first column (inbox)
    """
    db: Database = request.app[database_key]
    try:
        list_id = UUID(request.match_info["list_id"])
    except ValueError:
        return _error(400, "Invalid list ID")

    lst = db.get_list(list_id)
    if lst is None or lst.deleted or lst.private:
        return _error(404, "List not found")

    body = await _required_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")

    client_updated_at = body.get("updated_at")
    if (
        client_updated_at is not None
        and not body.get("force")
        and client_updated_at < lst.updated_at
    ):
        return _conflict_response(_list_to_json(lst))

    new_columns = body.get("columns")
    if not isinstance(new_columns, list) or len(new_columns) < 2:
        return _error(400, "At least 2 columns are required")
    if len(new_columns) != len(set(new_columns)):
        return _error(400, "Column names must be unique")

    window = request.app.get(main_window_key)
    if window:
        from ..gui.commands import ApplyLayoutPresetCommand

        cmd = ApplyLayoutPresetCommand(window, list_id, list(new_columns))
        window._undo_stack.push(cmd)
        return web.json_response(
            {
                "board_columns": lst.board_columns,
                "wip_limits": lst.wip_limits,
                "updated_at": lst.updated_at,
            }
        )

    # Fallback: direct mutation (test mode)
    old_columns = list(lst.board_columns)
    new_set = set(new_columns)
    last_old = old_columns[-1] if old_columns else ""
    last_new = new_columns[-1]
    first_new = new_columns[0]
    old_index = {col: i for i, col in enumerate(old_columns)}
    old_len = max(len(old_columns) - 1, 1)
    new_len = max(len(new_columns) - 1, 1)

    remapped = 0
    for item in lst.active_items():
        if item.parent_id is not None:
            continue
        if item.board_column in new_set:
            continue
        if item.board_column == last_old and last_new:
            item.board_column = last_new
            item.mark_updated()
            remapped += 1
        elif item.board_column in old_index:
            rel_pos = old_index[item.board_column] / old_len
            new_idx = round(rel_pos * new_len)
            new_idx = max(0, min(new_idx, len(new_columns) - 1))
            item.board_column = new_columns[new_idx]
            item.mark_updated()
            remapped += 1
        else:
            item.board_column = first_new
            item.mark_updated()
            remapped += 1

    for col in old_columns:
        if col not in new_set:
            lst.set_wip_limit(col, 0)

    lst.board_columns = list(new_columns)
    lst.mark_updated()

    _schedule_save_and_refresh(request)
    return web.json_response(
        {
            "board_columns": lst.board_columns,
            "wip_limits": lst.wip_limits,
            "updated_at": lst.updated_at,
            "remapped": remapped,
        }
    )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _apply_filters(items: list[TodoItem], query: Any) -> list[TodoItem]:
    """Filter items based on query-string parameters."""
    # Text search
    q = query.get("q", "").strip().lower()
    if q:
        items = [i for i in items if q in i.reminder.lower()]

    # Tag filter (comma-separated, match ANY)
    tags_param = query.get("tags", "").strip()
    if tags_param:
        filter_tags = {t.strip() for t in tags_param.split(",") if t.strip()}
        items = [i for i in items if filter_tags & set(i.tags)]

    # Priority filter (comma-separated)
    priority_param = query.get("priority", "").strip()
    if priority_param:
        try:
            priorities = {int(p.strip()) for p in priority_param.split(",")}
            items = [i for i in items if i.priority in priorities]
        except ValueError:
            pass

    # Status filter
    status = query.get("status", "all").strip().lower()
    if status == "active":
        items = [i for i in items if not i.complete]
    elif status == "completed":
        items = [i for i in items if i.complete]

    # Due filter
    due = query.get("due", "").strip().lower()
    if due == "overdue":
        items = [i for i in items if not i.complete and is_overdue(i.due_date, i.due_time)]
    elif due == "today":
        from ..core.models import is_due_today

        items = [i for i in items if is_due_today(i.due_date)]
    elif due == "week":
        from ..core.models import is_due_this_week

        items = [i for i in items if is_due_this_week(i.due_date)]
    elif due == "none":
        items = [i for i in items if i.due_date is None]

    return items


def _find_item(db: Database, item_id: UUID) -> TodoItem | None:
    """Find an item by ID across all non-private lists."""
    for lst in db.lists.values():
        if lst.deleted or lst.private:
            continue
        item = lst.get_item(item_id)
        if item and not item.deleted:
            return item
    return None


def _find_item_and_list(db: Database, item_id: UUID) -> tuple[TodoItem | None, TodoList | None]:
    """Find an item and its containing list by ID across all non-private lists."""
    for lst in db.lists.values():
        if lst.deleted or lst.private:
            continue
        item = lst.get_item(item_id)
        if item and not item.deleted:
            return item, lst
    return None, None


def _next_undo_text(db: Database, stack: QUndoStack, *, redo: bool = False) -> str | None:
    """The text of the change an undo, or a redo, from the page takes
    back or makes again; None where there is none for it.

    The stack is the desktop's own. A change to a private list, the one
    that made it private included, is not the page's to see or to take
    back, and neither is one whose lists cannot be told. Changes are
    taken back in order, so those before it wait for the desktop.
    """
    from ..gui.commands import lists_changed_by

    if not (stack.canRedo() if redo else stack.canUndo()):
        return None
    command = stack.command(stack.index() if redo else stack.index() - 1)
    lists = None if command is None else lists_changed_by(command, db)
    if lists is None or any(lst.private for lst in lists):
        return None
    return stack.redoText() if redo else stack.undoText()


async def handle_undo(request: web.Request) -> web.Response:
    """POST /api/undo — Undo the last action."""
    db: Database = request.app[database_key]
    window = request.app.get(main_window_key)
    if not window:
        return _error(503, "Undo not available")
    stack = window._undo_stack
    text = _next_undo_text(db, stack)
    if text is None:
        return _error(400, "Nothing to undo")
    stack.undo()
    return web.json_response(
        {
            "ok": True,
            "undone": text,
            "can_undo": _next_undo_text(db, stack) is not None,
            "can_redo": _next_undo_text(db, stack, redo=True) is not None,
        }
    )


async def handle_redo(request: web.Request) -> web.Response:
    """POST /api/redo — Redo the last undone action."""
    db: Database = request.app[database_key]
    window = request.app.get(main_window_key)
    if not window:
        return _error(503, "Redo not available")
    stack = window._undo_stack
    text = _next_undo_text(db, stack, redo=True)
    if text is None:
        return _error(400, "Nothing to redo")
    stack.redo()
    return web.json_response(
        {
            "ok": True,
            "redone": text,
            "can_undo": _next_undo_text(db, stack) is not None,
            "can_redo": _next_undo_text(db, stack, redo=True) is not None,
        }
    )


async def handle_undo_state(request: web.Request) -> web.Response:
    """GET /api/undo-state — Return current undo/redo availability."""
    window = request.app.get(main_window_key)
    if not window:
        return web.json_response(
            {
                "can_undo": False,
                "can_redo": False,
                "undo_text": "",
                "redo_text": "",
            }
        )
    db: Database = request.app[database_key]
    stack = window._undo_stack
    undo_text = _next_undo_text(db, stack)
    redo_text = _next_undo_text(db, stack, redo=True)
    return web.json_response(
        {
            "can_undo": undo_text is not None,
            "can_redo": redo_text is not None,
            "undo_text": undo_text or "",
            "redo_text": redo_text or "",
        }
    )


def _get_analytics(request: web.Request):
    """The statistics without private lists, from direct injection or the
    main window, or None."""
    analytics = request.app.get(analytics_key)
    if analytics is None:
        window = request.app.get(main_window_key)
        analytics = getattr(window, "_analytics", None)
    return None if analytics is None else analytics.of_shared_lists()


def _parse_analytics_filters(request: web.Request) -> dict[str, str | None]:
    """Extract list_id/start_date/end_date query params for analytics endpoints."""
    return {
        "list_id": request.query.get("list_id") or None,
        "start_date": request.query.get("start_date") or None,
        "end_date": request.query.get("end_date") or None,
    }


async def handle_analytics_upcoming(request: web.Request) -> web.Response:
    """GET /api/analytics/upcoming?days=N — Items due within N days."""
    analytics = _get_analytics(request)
    if analytics is None:
        return _error(503, "Analytics not available")
    days = int(request.query.get("days", "3"))
    df = analytics.upcoming_digest(days=days)
    items = df.to_dict(orient="records") if not df.empty else []
    return web.json_response({"items": items, "days": days})


async def handle_analytics_streak(request: web.Request) -> web.Response:
    """GET /api/analytics/streak — Current streak and focus score."""
    analytics = _get_analytics(request)
    if analytics is None:
        return _error(503, "Analytics not available")
    daily_goal = int(request.query.get("goal", "0"))
    goal = daily_goal if daily_goal > 0 else 1
    return web.json_response(
        {
            "streak": analytics.streak(goal),
            "longest_streak": analytics.longest_streak(goal),
            "focus_score": analytics.focus_score(daily_goal),
            "overdue_rate": round(analytics.overdue_rate(), 3),
        }
    )


async def handle_analytics_insights(request: web.Request) -> web.Response:
    """GET /api/analytics/insights — Improvement suggestions."""
    analytics = _get_analytics(request)
    if analytics is None:
        return _error(503, "Analytics not available")
    daily_goal = int(request.query.get("goal", "0"))
    suggestions = analytics.improvement_suggestions(daily_goal)
    return web.json_response({"suggestions": suggestions})


async def handle_analytics_completion_timing(request: web.Request) -> web.Response:
    """GET /api/analytics/completion_timing — Per-item early/ontime/late classifications.

    Query params: list_id, start_date (YYYY-MM-DD), end_date (YYYY-MM-DD).
    """
    analytics = _get_analytics(request)
    if analytics is None:
        return _error(503, "Analytics not available")
    result = analytics.completion_timing(**_parse_analytics_filters(request))
    return web.json_response(
        {
            "total": result.total,
            "early_count": result.early_count,
            "ontime_count": result.ontime_count,
            "late_count": result.late_count,
            "unknown_count": result.unknown_count,
            "items": [
                {
                    "item_id": it.item_id,
                    "classification": it.classification,
                    "deviation_minutes": it.deviation_minutes,
                }
                for it in result.items
            ],
        }
    )


async def handle_analytics_slip_rate(request: web.Request) -> web.Response:
    """GET /api/analytics/slip_rate — Late completion percentage over a date range.

    Query params: list_id, start_date (YYYY-MM-DD), end_date (YYYY-MM-DD).
    """
    analytics = _get_analytics(request)
    if analytics is None:
        return _error(503, "Analytics not available")
    result = analytics.slip_rate(**_parse_analytics_filters(request))
    return web.json_response(
        {
            "total": result.total,
            "early_count": result.early_count,
            "ontime_count": result.ontime_count,
            "late_count": result.late_count,
            "unknown_count": result.unknown_count,
            "rate": result.rate,
        }
    )


async def handle_analytics_cycle_time(request: web.Request) -> web.Response:
    """GET /api/analytics/cycle_time — Created→completed duration distribution.

    Query params: list_id, start_date (YYYY-MM-DD), end_date (YYYY-MM-DD).
    All time fields are in minutes; statistics are None when no qualifying items.
    """
    analytics = _get_analytics(request)
    if analytics is None:
        return _error(503, "Analytics not available")
    result = analytics.cycle_time(**_parse_analytics_filters(request))
    return web.json_response(
        {
            "count": result.sample_count,
            "unknown_count": result.unknown_count,
            "mean_minutes": result.mean_minutes,
            "median_minutes": result.median_minutes,
            "p90_minutes": result.p90_minutes,
        }
    )


async def handle_analytics_reminders(request: web.Request) -> web.Response:
    """GET /api/analytics/reminders — What followed the lead reminders of
    the last 30 days.

    ``summary`` and ``suggestion`` are sentences to show, each null where
    there is nothing to say.
    """
    analytics = _get_analytics(request)
    if analytics is None:
        return _error(503, "Analytics not available")
    result = analytics.reminder_outcomes()
    return web.json_response(
        {
            "total": result.total,
            "on_time": result.on_time,
            "later": result.later,
            "not_done": result.not_done,
            "typical_minutes": result.typical_minutes,
            "summary": result.summary(),
            "suggestion": result.suggestion(),
        }
    )


async def handle_calendar_segments(request: web.Request) -> web.Response:
    """GET /api/calendar/segments — Bar segments per viewing day.

    Query params:
        start:   ISO date (YYYY-MM-DD). Defaults to today.
        days:    int, 1..31. Number of consecutive days starting at
                 start. Defaults to 7 (week view). Use 1 for day view.
        list_id: a list's id. The bars of that list only; without it,
                 of every list that is neither private nor deleted.
                 The web page asks for the list chosen in its header,
                 as its other calendar views show that list, and a bar
                 of another list could not be opened there.

    Returns:
        start_date: first day in range (ISO)
        end_date:   last day in range (ISO, inclusive)
        items:      { uuid: item_json } for every item referenced by
                    any segment in the range. Deduplicated so
                    multi-day bars don't repeat metadata.
        days:       [{ date, segments: [...] }, ...] in chronological
                    order, one entry per viewing day. Segments are
                    the raw output of compute_bar_segments and carry
                    start_minute/end_minute/state/clipping/marker
                    metadata ready for Canvas 2D rendering, with the
                    minutes of a completed bar's deviation zone
                    (zone_start_minute/zone_end_minute, null without
                    one). A bar with a time has its place among the
                    bars it shares hours with: lane, counted from 0
                    at the left, and lanes, the number its group is
                    divided into (both null for a marker or an
                    all-day chip).
    """
    from .. import core  # noqa: F401 — ensure core is importable
    from ..core.calendar_layout import (
        assign_lanes,
        compute_bar_segments,
        compute_bar_window,
    )

    database: Database | None = request.app.get(database_key)
    if database is None:
        return _error(503, "Database not available")

    start_param = request.query.get("start")
    days_param = request.query.get("days", "7")
    try:
        start_date = date.fromisoformat(start_param) if start_param else date.today()
    except ValueError:
        return _error(400, "Invalid start date")
    try:
        days_count = int(days_param)
    except ValueError:
        return _error(400, "Invalid days parameter")
    days_count = max(1, min(days_count, 31))

    only_list: TodoList | None = None
    list_param = request.query.get("list_id")
    if list_param:
        try:
            only_list = database.get_list(UUID(list_param))
        except ValueError:
            return _error(400, "Invalid list ID")
        if only_list is None or only_list.deleted or only_list.private:
            return _error(404, "List not found")

    current_time = datetime.now()
    items_out: dict[str, dict[str, Any]] = {}
    days_out: list[dict[str, Any]] = []

    viewing_days = [start_date + timedelta(days=d) for d in range(days_count)]

    # Gather every non-private, non-deleted top-level item once. Bars
    # for subtasks render via their parent in the desktop pipeline,
    # so the web mirrors that by skipping items with a parent_id.
    all_items: list[TodoItem] = []
    for lst in [only_list] if only_list is not None else database.lists.values():
        if lst.deleted or lst.private:
            continue
        for item in lst.active_items():
            if item.parent_id is not None:
                continue
            all_items.append(item)

    # Pre-compute each item's bar window once, then reuse for every
    # viewing day in the range.
    windows: list[tuple[TodoItem, Any]] = []
    for item in all_items:
        window = compute_bar_window(item)
        if window is None:
            continue
        windows.append((item, window))

    for day in viewing_days:
        day_segments: list[dict[str, Any]] = []
        for item, window in windows:
            segments = compute_bar_segments(item, window, day, current_time)
            for seg in segments:
                item_id_str = str(seg.item_id)
                if item_id_str not in items_out:
                    items_out[item_id_str] = _item_to_json(item)
                day_segments.append(
                    {
                        "item_id": item_id_str,
                        "start_minute": seg.start_minute,
                        "end_minute": seg.end_minute,
                        "state": seg.state.value,
                        "clipped_top": seg.clipped_top,
                        "clipped_bottom": seg.clipped_bottom,
                        "is_marker": seg.is_marker,
                        "marker_label": seg.marker_label,
                        "is_all_day": seg.is_all_day,
                        "zone_start_minute": seg.zone_start_minute,
                        "zone_end_minute": seg.zone_end_minute,
                        "lane": None,
                        "lanes": None,
                    }
                )
        # Bars with a time that share hours stand side by side.
        timed = [s for s in day_segments if not s["is_marker"] and not s["is_all_day"]]
        lanes = assign_lanes([(s["start_minute"], s["end_minute"]) for s in timed])
        for timed_segment, (lane, lane_count) in zip(timed, lanes, strict=True):
            timed_segment["lane"] = lane
            timed_segment["lanes"] = lane_count
        days_out.append({"date": day.isoformat(), "segments": day_segments})

    return web.json_response(
        {
            "start_date": start_date.isoformat(),
            "end_date": viewing_days[-1].isoformat(),
            "items": items_out,
            "days": days_out,
        }
    )


async def handle_websocket(request: web.Request) -> web.WebSocketResponse:
    """GET /ws — WebSocket endpoint for real-time push updates.

    The first message tells the page which version of the page's files
    the server serves. A page connects again whenever the server has
    been restarted, which is when that version may have changed; a page
    left open would otherwise go on running the version it was loaded
    with, against a server that has moved on.

    A page sends "ping" to ask whether the server is there and is sent
    a "pong" event. The heartbeat below is of no use to it for that: a
    browser answers those pings itself and tells the page nothing, so a
    page whose server went away without closing the connection, a
    computer put to sleep for one, would go on taking it for open.
    """
    # The server module imports this one.
    from .server import static_asset_version

    ws = web.WebSocketResponse(heartbeat=30.0)
    device = request.get(authenticated_device_key)
    if device is not None:
        ws[ws_device_id_key] = device.id
    await ws.prepare(request)
    await ws.send_json({"event": "hello", "page_version": static_asset_version()})

    clients = request.app.get(ws_clients_key)
    if clients is not None:
        clients.add(ws)

    try:
        async for msg in ws:
            if msg.type == web.WSMsgType.ERROR:
                break
            if msg.type == web.WSMsgType.TEXT and msg.data == "ping":
                try:
                    await ws.send_json({"event": "pong"})
                except ConnectionError:
                    # The page went away between its ping and this.
                    break
    finally:
        if clients is not None:
            clients.discard(ws)

    return ws


# A host name or an address, with or without a port: letters, digits,
# dots and hyphens, or an IPv6 address in brackets.
_ADDRESS = re.compile(r"^(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?$")


def _address_named(request: web.Request) -> str:
    """The address the browser named the server by, from the Host header.

    Kept with a paired device and shown on the desktop, so nothing is
    taken that is not the plain form of an address: the header is the
    device's to write.
    """
    host = request.headers.get("Host", "")
    return host if len(host) <= 255 and _ADDRESS.match(host) else ""


async def handle_reconnect(request: web.Request) -> web.Response:
    """GET /reconnect — Send a browser on to the page.

    The address a paired device is given to come back by. The service
    worker leaves it to the network, so the browser asks the server
    itself, and where it has not accepted the server's certificate it
    shows its warning for that, in place. The page's own address would
    be answered from the service worker's store, and nothing would
    show. Once the server is reached there is nothing more to do than
    open the page, where the device's token is.
    """
    raise web.HTTPFound("/", headers={"Cache-Control": "no-store"})


async def handle_pair(request: web.Request) -> web.Response:
    """POST /api/auth — Validate a 6-digit pairing PIN and return a per-device token."""
    body = await _required_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")

    pin = str(body.get("pin", "")).strip()
    if not pin:
        return _error(400, "PIN is required")

    server = request.app.get(web_server_key)
    if server is None:
        return _error(503, "Pairing not available")

    client_ip = request.remote or ""
    if server.check_pin_rate_limit(client_ip):
        return _error(429, "Too many attempts — try again in 60 seconds")

    user_agent = request.headers.get("User-Agent", "")
    pairing_method = str(body.get("method", "quick")).strip()
    if pairing_method not in ("quick", "trusted"):
        pairing_method = "quick"

    device = server.validate_pin(
        pin,
        client_ip,
        user_agent=user_agent,
        pairing_method=pairing_method,
        address=_address_named(request),
    )
    if device is None:
        return _error(401, "Invalid or expired PIN")

    return web.json_response(
        {
            "token": device.token,
            "device_name": device.device_name,
        }
    )


async def handle_get_devices(request: web.Request) -> web.Response:
    """GET /api/devices — List all paired devices."""
    server = request.app.get(web_server_key)
    if server is None:
        return _error(503, "Not available")
    devices = server.get_paired_devices()
    return web.json_response(
        {
            "devices": [
                {
                    "id": d.id,
                    "device_name": d.device_name,
                    "pairing_method": d.pairing_method,
                    "paired_at": d.paired_at,
                    "last_seen": d.last_seen,
                    "ca_generation": d.ca_generation,
                }
                for d in devices
            ]
        }
    )


async def handle_rename_device(request: web.Request) -> web.Response:
    """PATCH /api/devices/{device_id} — Rename a paired device."""
    store = request.app.get(device_store_key)
    if store is None:
        return _error(503, "Not available")
    body = await _required_body(request)
    if body is None:
        return _error(400, "Invalid JSON body")
    name = body.get("device_name", "").strip()
    if not name:
        return _error(400, "Device name is required")
    device_id = request.match_info["device_id"]
    if store.rename_device(device_id, name):
        return web.json_response({"ok": True, "device_name": name})
    return _error(404, "Device not found")


async def handle_remove_device(request: web.Request) -> web.Response:
    """DELETE /api/devices/{device_id} — Remove a paired device."""
    server = request.app.get(web_server_key)
    if server is None:
        return _error(503, "Not available")
    device_id = request.match_info["device_id"]
    if server.remove_device(device_id):
        return web.json_response({"ok": True})
    return _error(404, "Device not found")


async def handle_ca_cert_download(request: web.Request) -> web.Response:
    """GET /ca.pem — Download the local CA certificate for device installation."""
    server = request.app.get(web_server_key)
    if server is None:
        return _error(404, "CA certificate not available")
    ca_path = server.ca_cert_path
    if ca_path is None or not ca_path.exists():
        return _error(404, "CA certificate not available")
    return web.Response(
        body=ca_path.read_bytes(),
        content_type="application/x-pem-file",
        headers={
            "Content-Disposition": 'attachment; filename="PyTodo-Qt-CA.pem"',
        },
    )


async def close_device_sockets(clients: set[web.WebSocketResponse], device_id: str | None) -> None:
    """Close the WebSockets of a device that was removed; of every device for None.

    A page open on the device asks the server again when its WebSocket
    closes, is refused, and empties what it has stored. Left open, the
    WebSocket would go on being told of every change, and the page would
    show its tasks until it next read something.
    """
    removed = [ws for ws in clients if device_id is None or ws.get(ws_device_id_key) == device_id]
    for ws in removed:
        clients.discard(ws)

    async def close(ws: web.WebSocketResponse) -> None:
        with contextlib.suppress(Exception):
            await ws.close(code=WSCloseCode.POLICY_VIOLATION, message=b"Device removed")

    # Together: a device that does not answer the close takes its time.
    await asyncio.gather(*(close(ws) for ws in removed))


async def _broadcast_refresh(clients: set[web.WebSocketResponse]) -> None:
    """Send a refresh event to all connected WebSocket clients."""
    msg = '{"event":"refresh"}'
    closed = []
    for ws in clients:
        try:
            await ws.send_str(msg)
        except Exception:
            closed.append(ws)
    for ws in closed:
        clients.discard(ws)


def _schedule_save_and_refresh(request: web.Request) -> None:
    """Schedule database save and UI refresh on the Qt event loop."""
    save_callback = request.app.get(save_callback_key)
    if save_callback:
        from PyQt6.QtCore import QTimer

        QTimer.singleShot(0, save_callback)

    # Broadcast refresh to WebSocket clients
    clients = request.app.get(ws_clients_key)
    if clients:
        import asyncio

        asyncio.ensure_future(_broadcast_refresh(clients))
