"""main_window.py

Refactored main window using modular components.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from PyQt6.QtCore import QDate, QPoint, Qt, QTimer, QUrl, pyqtSlot
from PyQt6.QtGui import (
    QAction,
    QActionGroup,
    QDesktopServices,
    QIcon,
    QKeySequence,
    QPixmap,
    QShortcut,
    QTextDocument,
    QUndoCommand,
    QUndoStack,
)
from PyQt6.QtPrintSupport import QPrintDialog, QPrinter
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QMainWindow,
    QMenu,
    QMessageBox,
    QStackedWidget,
    QSystemTrayIcon,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core import settings
from ..core.config import get_config, get_config_manager
from ..core.database import DatabaseStorage
from ..core.list_sharing import MergeCounts, data_for_device, merge_from_device
from ..core.logger import Logger
from ..core.meeting_link import detect_meeting_link
from ..core.models import Database, Device, PendingSync, TodoItem, TodoList
from ..core.notification_policy import PolicySettings, Standing, settings_from_config
from ..core.offline_queue import OfflineQueue
from ..crypto.keyring_storage import get_or_create_identity
from ..net.client import AsyncClient
from ..net.discovery import get_discovery_service
from ..net.server import AsyncServer
from ..net.sync_queue import SyncQueue, SyncStatus, create_pull_operation, create_push_operation
from ..web.server import WebServer
from . import counted, dropdowns, messages
from .auto_sync import AutoSyncScheduler
from .completion_report import MESSAGE_MS as COMPLETION_MESSAGE_MS
from .completion_report import (
    CompletionBefore,
    Ticked,
    fitted_line,
    hidden_by_active_filter,
    hidden_by_completed_filter,
    in_column,
    in_list,
    to_finished_tasks,
    to_open_tasks,
    undo_hint,
)
from .device_approvals import DeviceApprovals, SyncRequest, announced, announcing
from .dialogs import (
    AddListDialog,
    AddTodoDialog,
    DeviceManagerDialog,
    ListSyncSettingsDialog,
    PeerManagerDialog,
    SettingsDialog,
    ShortcutsHelpDialog,
    SyncDialog,
)
from .idle_watch import IdleWatch
from .styles import apply_current_theme
from .styles.themes import Theme, get_current_theme
from .task_notifier import ReminderTarget, TaskNotifier
from .widgets import (
    KanbanBoardWidget,
    ListSelectorWidget,
    PomodoroWidget,
    SearchFilterWidget,
    StatusBarWidget,
    StopwatchWidget,
    TodoTableWidget,
)

if TYPE_CHECKING:
    from datetime import datetime
    from socket import socket

    from desktop_notifier import DesktopNotifier
    from PyQt6.QtCore import QSocketNotifier


logger = Logger(__name__)

# What the tag of a notice about a device that asked to sync begins with.
# That of a reminder is its task's id.
_SYNC_REQUEST_TAG = "sync-request:"


def _prefer_os_notification(*, notifier_available: bool, platform: str) -> bool:
    """Decide whether the OS-native notification path is preferred over
    the in-app overlay for the given runtime configuration.

    Returns True when the desktop-notifier instance is available **and**
    the platform's OS notification surface produces a useful result. The
    only platform where it does not is macOS — on an ad-hoc-signed app
    bundle (no paid Apple Developer ID) the system fires the notification
    successfully but substitutes a generic placeholder banner that omits
    the title and body, which is worse UX than the in-app overlay.
    Linux (libnotify), Windows (WinRT toast), and any other platform
    desktop-notifier supports get the OS path.

    Pure function — extracted so the platform-decision logic is unit-
    testable without constructing a MainWindow.
    """
    if not notifier_available:
        return False
    return platform != "darwin"


def show_view(stack: QStackedWidget, index: int, list_view: QWidget) -> None:
    """Show page ``index`` of the view stack.

    With the keyboard focus in the page being left, the stack hands it
    to the first widget of the new page that takes it: in the list view,
    the first row's priority box, which would select the first task. The
    list view takes that focus itself, with no row chosen.
    """
    leaving = stack.currentWidget()
    window = stack.window()
    focused = window.focusWidget() if window is not None else None
    to_list_view = (
        stack.widget(index) is list_view
        and leaving is not None
        and leaving is not list_view
        and focused is not None
        and leaving.isAncestorOf(focused)
    )
    if to_list_view and focused is not None:
        focused.clearFocus()
    stack.setCurrentIndex(index)
    if to_list_view:
        list_view.setFocus(Qt.FocusReason.OtherFocusReason)


class MainWindow(QMainWindow):
    """Main application window."""

    # Set once the window closes for good: a notification's button
    # pressed after that does nothing.
    _shutting_down = False
    # Set while a push of what changed waits for a sync or a push to end.
    _push_due = False
    _pushing = False
    # At most this many notifications with buttons stay on screen; the
    # oldest goes when another comes (#60).
    _ACTIONABLE_KEPT = 3
    # At most this many buttons on an operating system's notification.
    _OS_BUTTONS = 3
    # What the first look at the tasks found due while the window was still
    # being made, until it can be shown; None once it has been.
    _kept_for_start: list[tuple[str, str, ReminderTarget | None]] | None = None
    # What brings the window to the front when the application is started
    # a second time, held here for as long as the window is there.
    _activation_notifier: QSocketNotifier | None = None
    _activation_sockets: tuple[socket, socket] | None = None

    def __init__(self):
        super().__init__()
        logger.log.info("Creating main window")

        self._database = Database()
        self._config = get_config()
        self._config_manager = get_config_manager()
        self._storage = DatabaseStorage(self._config_manager.db_file)
        self._offline_queue = OfflineQueue(self._storage)
        self._approvals = DeviceApprovals(self._storage, self)
        self._approvals.answered.connect(self._on_device_answered)
        self._approvals.sync_wanted.connect(self._on_sync_wanted)
        # The devices whose request had its notice.
        self._requests_shown: set[str] = set()
        # While the system is being asked to show one.
        self._showing_request = False
        # The Device Manager while it is open. It asks about the devices
        # itself: a notice of this application cannot be clicked under it.
        self._device_manager: DeviceManagerDialog | None = None
        self._sync_client = AsyncClient(self, may_sync=self._approvals.may_sync)
        self._sync_queue = SyncQueue(self._sync_client, self)
        self._printer = QPrinter()
        self._server: AsyncServer | None = None
        self._auto_syncing_devices: set[UUID] = set()
        # A bulk sync from the menu that was asked for and is not over.
        self._bulk_sync_in_flight = False
        # The message of the save that failed, until a save succeeds.
        self._not_saved: str | None = None
        self._unseen_changes: set[UUID] = set()  # Lists with unviewed sync changes
        self._force_quit = False
        # Set when a new interface size was accepted in the settings
        # dialog: the application starts again once the dialog is closed.
        self._restart_pending = False
        self._event_loop = asyncio.get_event_loop()  # Store for thread-safe scheduling

        # Undo/redo
        self._undo_stack = QUndoStack(self)
        self._undo_stack.setUndoLimit(50)
        self._refreshing = False

        # Auto-sync scheduler (debounced push + periodic full sync)
        self._auto_scheduler = AutoSyncScheduler(
            delay_seconds=self._config.discovery.auto_sync_delay,
            interval_minutes=self._config.discovery.auto_sync_interval,
            parent=self,
        )
        self._undo_stack.indexChanged.connect(self._on_undo_index_changed)
        self._auto_scheduler.push_requested.connect(self._on_auto_push)
        self._auto_scheduler.sync_requested.connect(self._on_auto_sync)

        # Focus timer
        self._pomodoro = PomodoroWidget(self._config.pomodoro, self)
        self._pomodoro.session_completed.connect(self._on_pomodoro_session_completed)
        self._pomodoro.break_completed.connect(self._on_pomodoro_break_completed)
        self._pomodoro.stopped.connect(self._on_pomodoro_stopped)
        self._pomodoro.state_changed.connect(self._on_pomodoro_state_changed)

        # Stopwatch timer
        self._stopwatch = StopwatchWidget(self._config.stopwatch, self)
        self._stopwatch.session_completed.connect(self._on_stopwatch_completed)
        self._stopwatch.stopped.connect(self._on_stopwatch_stopped)
        self._stopwatch.state_changed.connect(self._on_stopwatch_state_changed)

        # Idle timeout for stopwatch auto-pause
        self._idle_watch = IdleWatch(lambda: self._config.stopwatch.idle_timeout, self)
        self._idle_watch.idle.connect(self._on_idle_timeout)

        # Sound notifications
        from .widgets.sound_player import SoundPlayer

        self._sound_player = SoundPlayer(self._config.pomodoro, self)
        self._pomodoro_display_timer = QTimer(self)
        self._pomodoro_display_timer.setInterval(1000)
        self._pomodoro_display_timer.timeout.connect(self._update_pomodoro_display)
        self._best_streak = 0  # Updated after analytics service is created

        # Floating focus timer dialog (lazy-created)
        self._focus_timer_dialog = None

        # Web server
        self._web_server: WebServer | None = None

        self._setup_window()
        self._setup_actions()
        self._setup_menus()
        self._setup_toolbar()
        self._setup_central_widget()
        self._setup_status_bar()
        self._setup_os_notifier()
        self._setup_tray_icon()
        self._setup_notification_overlay()

        # Apply theme and watch for system theme changes
        apply_current_theme()
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance()
        if isinstance(app, QApplication):
            style_hints = app.styleHints()
            if style_hints is not None and hasattr(style_hints, "colorSchemeChanged"):
                style_hints.colorSchemeChanged.connect(self._on_system_theme_changed)

        # Before the data: loading it moves repeating tasks on, and what is
        # due of those is looked for first. It is shown a little later, by
        # _look_after_start.
        self._kept_for_start = []
        self._task_notifier = TaskNotifier(
            storage=self._storage,
            lists=lambda: self._database.lists.values(),
            settings=self._notification_policy_settings,
            time_blocks=lambda: self._config_manager.config.time_blocks,
            time_format=lambda: self._config_manager.config.appearance.time_format,
            deliver=self._deliver_task_notification,
            focus_active=self._focus_session_running,
            parent=self,
        )

        # Load data
        self._load_database()

        # Start discovery service
        self._start_discovery()

        # Start sync queue
        asyncio.ensure_future(self._sync_queue.start())

        # Start server
        self._start_server()

        # Track LAN IP for change detection
        from ..core.network import get_lan_ip

        self._last_known_ip = get_lan_ip()

        # Start web server
        self._start_web_server()

        # Start auto-sync scheduler
        self._auto_scheduler.start()

        from datetime import date as _date_init

        self._last_known_today = _date_init.today()

        # Once-a-minute housekeeping: task notifications, overdue refresh,
        # recurring-item advance. Single-shot and re-armed on every tick
        # so each one lands just after the wall-clock minute — a reminder
        # for 14:45 is then evaluated at 14:45:00, not up to a minute late.
        self._minute_timer = QTimer(self)
        self._minute_timer.setSingleShot(True)
        self._minute_timer.timeout.connect(self._on_minute_tick)
        self._arm_minute_timer()

        # Show window (or start hidden in the tray / minimized per preference)
        self._apply_startup_visibility()
        logger.log.info("Main window created")

        # Request OS notification permission once (macOS shows a system prompt
        # on first launch; subsequent launches are no-ops).
        asyncio.ensure_future(self._request_notification_permission())

        # First notification evaluation shortly after launch rather than at
        # the next minute boundary: it delivers the daily summary and any
        # reminders that came due while the app was not running.
        QTimer.singleShot(2000, self._look_after_start)

    def _setup_window(self) -> None:
        """Configure the main window."""
        self.setWindowTitle(self.tr("PyTodo-Qt"))
        self.setWindowIcon(self._get_icon("pytodo-qt.svg"))
        self.resize(1100, 700)
        self._center_window()

    def _get_icon(self, name: str) -> QIcon:
        """Get an icon from the icons directory.

        For SVG icons, explicitly sets pixmaps for all icon modes to prevent
        Qt from auto-generating mode variants which can cause rendering issues.
        """
        icon_dir = Path(__file__).parent / "icons"
        icon_path = icon_dir / name
        if not icon_path.exists():
            return QIcon()

        if name.endswith(".svg"):
            # Load SVG as pixmap and set for all modes to prevent hover issues
            pixmap = QPixmap(str(icon_path))
            icon = QIcon()
            for mode in (
                QIcon.Mode.Normal,
                QIcon.Mode.Active,
                QIcon.Mode.Selected,
            ):
                icon.addPixmap(pixmap, mode)
            # Disabled mode: 30% opacity for clear visual feedback
            from PyQt6.QtGui import QColor, QPainter

            disabled = QPixmap(pixmap.size())
            disabled.fill(QColor(0, 0, 0, 0))
            painter = QPainter(disabled)
            painter.setOpacity(0.3)
            painter.drawPixmap(0, 0, pixmap)
            painter.end()
            icon.addPixmap(disabled, QIcon.Mode.Disabled)
            return icon
        return QIcon(str(icon_path))

    def _center_window(self) -> None:
        """Center the window on screen."""
        screen = self.screen()
        if screen:
            center = screen.availableGeometry().center()
            frame = self.frameGeometry()
            frame.moveCenter(center)
            self.move(frame.topLeft())

    @staticmethod
    def _tip(description: str, shortcut: str = "") -> str:
        """Build a tooltip with platform-native shortcut text.

        Uses QKeySequence.NativeText so macOS shows ⌘/⇧/⌥ symbols
        instead of Ctrl/Shift/Alt.
        """
        if not shortcut:
            return description
        native = QKeySequence(shortcut).toString(QKeySequence.SequenceFormat.NativeText)
        return f"{description} ({native})"

    def _on_undo_text_changed(self, text: str) -> None:
        """Update undo tooltip when the undo stack description changes."""
        label = self.tr(f"Undo {text}") if text else self.tr("Undo")
        self.undo_action.setToolTip(f"{label} ({self._undo_native})")

    def _on_redo_text_changed(self, text: str) -> None:
        """Update redo tooltip when the redo stack description changes."""
        label = self.tr(f"Redo {text}") if text else self.tr("Redo")
        self.redo_action.setToolTip(f"{label} ({self._redo_native})")

    def _setup_actions(self) -> None:
        """Create all actions."""
        # File actions
        self.export_charts_action = QAction(self.tr("Export &Charts..."), self)
        self.export_charts_action.setToolTip(
            self.tr("Export analytics charts as PNG or multi-page PDF report")
        )
        self.export_charts_action.triggered.connect(self._on_export_charts)

        self.print_action = QAction(self.tr("&Print"), self)
        self.print_action.setShortcut("Ctrl+P")
        self.print_action.setToolTip(self._tip(self.tr("Print current list"), "Ctrl+P"))
        self.print_action.triggered.connect(self._on_print)

        self.settings_action = QAction(self.tr("&Settings..."), self)
        self.settings_action.triggered.connect(self._on_settings)

        self.exit_action = QAction(self._get_icon("exit.svg"), self.tr("&Quit"), self)
        # Not StandardKey.Quit: Qt has no key for it on Windows.
        self.exit_action.setShortcut("Ctrl+Q")
        self.exit_action.setToolTip(self._tip(self.tr("Quit application"), "Ctrl+Q"))
        self.exit_action.triggered.connect(self._quit_application)

        # Todo actions
        self.add_todo_action = QAction(self._get_icon("plus.svg"), self.tr("&Add Todo"), self)
        self.add_todo_action.setShortcut("+")
        self.add_todo_action.setToolTip(self._tip(self.tr("Add new todo"), "+"))
        self.add_todo_action.triggered.connect(self._on_add_todo)

        self.delete_todo_action = QAction(
            self._get_icon("minus.svg"), self.tr("&Delete Todo"), self
        )
        self.delete_todo_action.setShortcut("-")
        self.delete_todo_action.setToolTip(self._tip(self.tr("Delete selected todo"), "-"))
        self.delete_todo_action.triggered.connect(self._on_delete_todo)

        self.toggle_todo_action = QAction(
            self._get_icon("toggle.svg"), self.tr("&Toggle Complete"), self
        )
        self.toggle_todo_action.setShortcut("%")
        self.toggle_todo_action.setToolTip(self._tip(self.tr("Toggle completion status"), "%"))
        self.toggle_todo_action.triggered.connect(self._on_toggle_todo)

        self.edit_tags_action = QAction(self._get_icon("tag.svg"), self.tr("Edit &Tags..."), self)
        self.edit_tags_action.setShortcut("Ctrl+Shift+T")
        self.edit_tags_action.setToolTip(self._tip(self.tr("Edit tags"), "Ctrl+Shift+T"))
        self.edit_tags_action.triggered.connect(self._on_edit_tags)

        self.edit_recurrence_action = QAction(
            self._get_icon("clock.svg"), self.tr("Edit &Recurrence..."), self
        )
        self.edit_recurrence_action.setShortcut("Ctrl+Shift+R")
        self.edit_recurrence_action.setToolTip(
            self._tip(self.tr("Edit recurrence"), "Ctrl+Shift+R")
        )
        self.edit_recurrence_action.triggered.connect(self._on_edit_recurrence)

        self.add_subtask_action = QAction(self.tr("Add &Subtask..."), self)
        self.add_subtask_action.setShortcut(QKeySequence("Ctrl+Shift+N"))
        self.add_subtask_action.setToolTip(
            self._tip(self.tr("Add subtask to selected item"), "Ctrl+Shift+N")
        )
        self.add_subtask_action.triggered.connect(lambda: self._on_add_subtask())
        self.addAction(self.add_subtask_action)

        self.edit_due_date_action = QAction(
            self._get_icon("calendar.svg"), self.tr("Edit Due &Date..."), self
        )
        self.edit_due_date_action.setShortcut("Ctrl+D")
        self.edit_due_date_action.setToolTip(self._tip(self.tr("Edit due date"), "Ctrl+D"))
        self.edit_due_date_action.triggered.connect(self._on_edit_due_date)

        # List actions
        self.add_list_action = QAction(self.tr("Add &List"), self)
        self.add_list_action.setShortcut("Ctrl++")
        self.add_list_action.setToolTip(self._tip(self.tr("Add new list"), "Ctrl++"))
        self.add_list_action.triggered.connect(self._on_add_list)

        self.delete_list_action = QAction(self.tr("&Delete List"), self)
        self.delete_list_action.setShortcut("Ctrl+-")
        self.delete_list_action.setToolTip(self._tip(self.tr("Delete current list"), "Ctrl+-"))
        self.delete_list_action.triggered.connect(self._on_delete_list)

        self.rename_list_action = QAction(self.tr("&Rename List"), self)
        self.rename_list_action.setShortcut("Ctrl+R")
        self.rename_list_action.setToolTip(self._tip(self.tr("Rename current list"), "Ctrl+R"))
        self.rename_list_action.triggered.connect(self._on_rename_list)

        self.toggle_private_action = QAction(self.tr("Toggle &Private"), self)
        self.toggle_private_action.setShortcut("Ctrl+Shift+P")
        self.toggle_private_action.setToolTip(
            self._tip(self.tr("Toggle list private/shared"), "Ctrl+Shift+P")
        )
        self.toggle_private_action.triggered.connect(self._on_toggle_private)

        # Sync actions
        self.sync_pull_action = QAction(self.tr("&Pull from Remote..."), self)
        self.sync_pull_action.setShortcut("F6")
        self.sync_pull_action.setToolTip(self._tip(self.tr("Pull from remote"), "F6"))
        self.sync_pull_action.triggered.connect(self._on_sync_pull)

        self.sync_push_action = QAction(self.tr("Pu&sh to Remote..."), self)
        self.sync_push_action.setShortcut("F7")
        self.sync_push_action.setToolTip(self._tip(self.tr("Push to remote"), "F7"))
        self.sync_push_action.triggered.connect(self._on_sync_push)

        self.peer_manager_action = QAction(self.tr("&Peer Manager..."), self)
        self.peer_manager_action.triggered.connect(self._on_peer_manager)

        self.device_manager_action = QAction(self.tr("&Device Manager..."), self)
        self.device_manager_action.triggered.connect(self._on_device_manager)

        # Peer submenus (populated dynamically)
        self.pull_peers_menu: QMenu | None = None
        self.push_peers_menu: QMenu | None = None

        # Help actions
        self.about_action = QAction(self.tr("&About"), self)
        self.about_action.triggered.connect(self._on_about)

        self.about_qt_action = QAction(self.tr("About &Qt"), self)
        self.about_qt_action.triggered.connect(self._on_about_qt)

        # Undo/redo actions (auto-enable/disable and update text from QUndoStack)
        undo_action = self._undo_stack.createUndoAction(self, self.tr("&Undo"))
        assert undo_action is not None
        self.undo_action = undo_action
        self.undo_action.setShortcut(QKeySequence.StandardKey.Undo)
        self.undo_action.setIcon(self._get_icon("undo.svg"))
        self._undo_native = QKeySequence(QKeySequence.StandardKey.Undo).toString(
            QKeySequence.SequenceFormat.NativeText
        )

        redo_action = self._undo_stack.createRedoAction(self, self.tr("&Redo"))
        assert redo_action is not None
        self.redo_action = redo_action
        self.redo_action.setShortcut(QKeySequence.StandardKey.Redo)
        self.redo_action.setIcon(self._get_icon("redo.svg"))
        self._redo_native = QKeySequence(QKeySequence.StandardKey.Redo).toString(
            QKeySequence.SequenceFormat.NativeText
        )
        self._undo_stack.undoTextChanged.connect(self._on_undo_text_changed)
        self._undo_stack.redoTextChanged.connect(self._on_redo_text_changed)
        self._on_undo_text_changed(self._undo_stack.undoText())
        self._on_redo_text_changed(self._undo_stack.redoText())

        # Focus timer actions
        self.start_focus_action = QAction(
            self._get_icon("play.svg"), self.tr("Start &Focus Session"), self
        )
        self.start_focus_action.setShortcut("Ctrl+T")
        self.start_focus_action.setToolTip(
            self._tip(self.tr("Start focus timer on selected item"), "Ctrl+T")
        )
        self.start_focus_action.triggered.connect(self._on_start_focus)

        self.pause_focus_action = QAction(
            self._get_icon("pause.svg"), self.tr("&Pause/Resume Focus"), self
        )
        # Not Ctrl+Space: that is Spotlight's key on a Mac, and switches the
        # input method on other systems.
        self.pause_focus_action.setShortcut("Ctrl+Shift+F")
        self.pause_focus_action.setToolTip(
            self._tip(self.tr("Pause or resume focus timer"), "Ctrl+Shift+F")
        )
        self.pause_focus_action.triggered.connect(self._on_pause_focus)

        self.stop_focus_action = QAction(
            self._get_icon("stop.svg"), self.tr("S&top Focus Session"), self
        )
        self.stop_focus_action.setShortcut("Ctrl+.")
        self.stop_focus_action.setToolTip(self._tip(self.tr("Stop focus timer"), "Ctrl+."))
        self.stop_focus_action.triggered.connect(self._on_stop_focus)

        self.start_stopwatch_action = QAction(
            self._get_icon("stopwatch.svg"), self.tr("Start &Stopwatch"), self
        )
        self.start_stopwatch_action.setShortcut("Ctrl+Shift+W")
        self.start_stopwatch_action.setToolTip(
            self._tip(self.tr("Start stopwatch on selected item"), "Ctrl+Shift+W")
        )
        self.start_stopwatch_action.triggered.connect(self._on_start_stopwatch)

        # View toggle actions
        self.list_view_action = QAction(
            self._get_icon("view-list.svg"), self.tr("&List View"), self
        )
        self.list_view_action.setCheckable(True)
        self.list_view_action.setToolTip(self._tip(self.tr("Switch to list view"), "Ctrl+Shift+B"))
        self.list_view_action.triggered.connect(lambda: self._set_view_mode(0))

        self.board_view_action = QAction(
            self._get_icon("view-board.svg"), self.tr("&Board View"), self
        )
        self.board_view_action.setCheckable(True)
        self.board_view_action.setToolTip(
            self._tip(self.tr("Switch to board view"), "Ctrl+Shift+B")
        )
        self.board_view_action.triggered.connect(lambda: self._set_view_mode(1))

        self.calendar_view_action = QAction(
            self._get_icon("view-calendar.svg"), self.tr("&Calendar View"), self
        )
        self.calendar_view_action.setCheckable(True)
        self.calendar_view_action.setToolTip(
            self._tip(self.tr("Switch to calendar view"), "Ctrl+Shift+B")
        )
        self.calendar_view_action.triggered.connect(lambda: self._set_view_mode(2))

        self._view_action_group = QActionGroup(self)
        self._view_action_group.addAction(self.list_view_action)
        self._view_action_group.addAction(self.board_view_action)
        self._view_action_group.addAction(self.calendar_view_action)
        self._view_action_group.setExclusive(True)

        # Tools actions
        self.focus_stats_action = QAction(self.tr("Focus &Stats..."), self)
        self.focus_stats_action.triggered.connect(self._on_focus_stats)

        self.web_connect_action = QAction(
            self._get_icon("mobile.svg"), self.tr("Mobile &Setup..."), self
        )
        self.web_connect_action.triggered.connect(self._on_web_connect)

        # Help actions
        self.shortcuts_help_action = QAction(self.tr("&Keyboard Shortcuts"), self)
        self.shortcuts_help_action.setShortcut("F1")
        self.shortcuts_help_action.triggered.connect(self._on_shortcuts_help)

        # Search shortcuts
        self.search_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        self.search_shortcut.activated.connect(self._on_search_focus)

        self.escape_shortcut = QShortcut(QKeySequence("Escape"), self)
        self.escape_shortcut.activated.connect(self._on_search_escape)

        # List switching shortcuts: Ctrl+1..9
        for i in range(1, 10):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{i}"), self)
            shortcut.activated.connect(lambda idx=i - 1: self._on_switch_list_by_index(idx))
            setattr(self, f"_list_shortcut_{i}", shortcut)  # prevent GC

        # Ctrl+Left/Right to cycle lists
        self._list_prev_shortcut = QShortcut(QKeySequence("Ctrl+Left"), self)
        self._list_prev_shortcut.activated.connect(lambda: self.list_selector.cycle_list(-1))

        self._list_next_shortcut = QShortcut(QKeySequence("Ctrl+Right"), self)
        self._list_next_shortcut.activated.connect(lambda: self.list_selector.cycle_list(1))

    def _setup_menus(self) -> None:
        """Create the menu bar."""
        menu_bar = self.menuBar()
        if menu_bar is None:
            return

        # File menu
        file_menu = menu_bar.addMenu(self.tr("&File"))
        if file_menu:
            file_menu.addAction(self.export_charts_action)
            file_menu.addSeparator()
            file_menu.addAction(self.print_action)
            file_menu.addSeparator()
            file_menu.addAction(self.settings_action)
            file_menu.addSeparator()
            file_menu.addAction(self.exit_action)

        # Edit menu
        edit_menu = menu_bar.addMenu(self.tr("&Edit"))
        if edit_menu:
            edit_menu.addAction(self.undo_action)
            edit_menu.addAction(self.redo_action)

        # View menu
        view_menu = menu_bar.addMenu(self.tr("&View"))
        if view_menu:
            view_menu.addAction(self.list_view_action)
            view_menu.addAction(self.board_view_action)
            view_menu.addAction(self.calendar_view_action)
            view_menu.addSeparator()
            self._detail_panel_action = QAction(self.tr("Task &Details"), self)
            self._detail_panel_action.setShortcut("Ctrl+Shift+D")
            self._detail_panel_action.setCheckable(True)
            self._detail_panel_action.setChecked(False)
            self._detail_panel_action.triggered.connect(self._toggle_detail_panel)
            view_menu.addAction(self._detail_panel_action)

        # Todo menu
        todo_menu = menu_bar.addMenu(self.tr("&Todo"))
        if todo_menu:
            todo_menu.addAction(self.add_todo_action)
            todo_menu.addAction(self.add_subtask_action)
            todo_menu.addAction(self.delete_todo_action)
            todo_menu.addAction(self.toggle_todo_action)
            todo_menu.addSeparator()
            todo_menu.addAction(self.edit_tags_action)
            todo_menu.addAction(self.edit_due_date_action)
            todo_menu.addAction(self.edit_recurrence_action)
            todo_menu.addSeparator()
            todo_menu.addAction(self.start_focus_action)
            todo_menu.addAction(self.start_stopwatch_action)
            todo_menu.addAction(self.pause_focus_action)
            todo_menu.addAction(self.stop_focus_action)

        # List menu
        list_menu = menu_bar.addMenu(self.tr("&List"))
        if list_menu:
            list_menu.addAction(self.add_list_action)
            list_menu.addAction(self.delete_list_action)
            list_menu.addAction(self.rename_list_action)
            list_menu.addSeparator()
            list_menu.addAction(self.toggle_private_action)

        # Sync menu
        sync_menu = menu_bar.addMenu(self.tr("&Sync"))
        if sync_menu:
            # Sync Group submenu
            self.sync_group_menu = sync_menu.addMenu(self.tr("Sync &Group"))
            if self.sync_group_menu:
                self.sync_group_menu.aboutToShow.connect(self._populate_sync_group_menu)

            # Sync All Trusted action
            self.sync_all_action = QAction(self.tr("Sync &All Trusted"), self)
            self.sync_all_action.setShortcut("Ctrl+Shift+S")
            self.sync_all_action.setToolTip(
                self._tip(self.tr("Sync with all online trusted devices"), "Ctrl+Shift+S")
            )
            self.sync_all_action.triggered.connect(self._on_sync_all_trusted)
            sync_menu.addAction(self.sync_all_action)

            sync_menu.addSeparator()

            # Pull submenu with discovered peers
            self.pull_peers_menu = sync_menu.addMenu(self.tr("Pull from &Peer"))
            if self.pull_peers_menu:
                self.pull_peers_menu.aboutToShow.connect(self._populate_pull_peers_menu)

            # Push submenu with discovered peers
            self.push_peers_menu = sync_menu.addMenu(self.tr("Push to P&eer"))
            if self.push_peers_menu:
                self.push_peers_menu.aboutToShow.connect(self._populate_push_peers_menu)

            sync_menu.addSeparator()
            sync_menu.addAction(self.sync_pull_action)
            sync_menu.addAction(self.sync_push_action)
            sync_menu.addSeparator()
            sync_menu.addAction(self.device_manager_action)
            sync_menu.addAction(self.peer_manager_action)

        # Tools menu
        tools_menu = menu_bar.addMenu(self.tr("&Tools"))
        if tools_menu:
            tools_menu.addAction(self.focus_stats_action)
            tools_menu.addAction(self.web_connect_action)

        # Help menu
        help_menu = menu_bar.addMenu(self.tr("&Help"))
        if help_menu:
            help_menu.addAction(self.shortcuts_help_action)
            help_menu.addSeparator()
            help_menu.addAction(self.about_action)
            help_menu.addAction(self.about_qt_action)

    def _setup_toolbar(self) -> None:
        """Create the toolbar."""
        toolbar = self.addToolBar(self.tr("Actions"))
        if toolbar:
            toolbar.addAction(self.undo_action)
            toolbar.addAction(self.redo_action)
            toolbar.addSeparator()
            toolbar.addAction(self.add_todo_action)
            toolbar.addAction(self.delete_todo_action)
            toolbar.addAction(self.toggle_todo_action)
            toolbar.addSeparator()
            toolbar.addAction(self.edit_tags_action)
            toolbar.addAction(self.edit_recurrence_action)
            toolbar.addAction(self.edit_due_date_action)
            toolbar.addSeparator()
            toolbar.addAction(self.start_focus_action)
            toolbar.addAction(self.start_stopwatch_action)
            toolbar.addAction(self.pause_focus_action)
            toolbar.addAction(self.stop_focus_action)
            toolbar.addSeparator()
            toolbar.addAction(self.list_view_action)
            toolbar.addAction(self.board_view_action)
            toolbar.addAction(self.calendar_view_action)
            toolbar.addSeparator()
            toolbar.addAction(self.web_connect_action)
            toolbar.addSeparator()
            toolbar.addAction(self.exit_action)

    def _setup_central_widget(self) -> None:
        """Set up the central widget."""
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(8, 8, 8, 8)

        # List selector + view toggle row
        top_row = QHBoxLayout()
        self.list_selector = ListSelectorWidget()
        self.list_selector.list_changed.connect(self._on_list_changed)
        self.list_selector.add_list_requested.connect(self._on_add_list)
        self.list_selector.delete_list_requested.connect(self._on_delete_list)
        self.list_selector.rename_list_requested.connect(self._on_rename_list)
        self.list_selector.toggle_private_requested.connect(self._on_toggle_private)
        self.list_selector.sync_settings_requested.connect(self._on_list_sync_settings)
        top_row.addWidget(self.list_selector, 1)

        # View toggle buttons
        from pathlib import Path as _Path

        _icon_dir = _Path(__file__).parent / "icons"

        self._list_view_btn = QToolButton()
        self._list_view_btn.setText(self.tr("List"))
        self._list_view_btn.setCheckable(True)
        self._list_view_btn.setToolTip(self.tr("List view"))
        _list_icon_path = _icon_dir / "view-list.svg"
        if _list_icon_path.exists():
            self._list_view_btn.setIcon(QIcon(str(_list_icon_path)))

        self._board_view_btn = QToolButton()
        self._board_view_btn.setText(self.tr("Board"))
        self._board_view_btn.setCheckable(True)
        self._board_view_btn.setToolTip(self.tr("Board view (Ctrl+Shift+B)"))
        _board_icon_path = _icon_dir / "view-board.svg"
        if _board_icon_path.exists():
            self._board_view_btn.setIcon(QIcon(str(_board_icon_path)))

        self._calendar_view_btn = QToolButton()
        self._calendar_view_btn.setText(self.tr("Calendar"))
        self._calendar_view_btn.setCheckable(True)
        self._calendar_view_btn.setToolTip(self.tr("Calendar view (Ctrl+Shift+B)"))
        _cal_icon_path = _icon_dir / "view-calendar.svg"
        if _cal_icon_path.exists():
            self._calendar_view_btn.setIcon(QIcon(str(_cal_icon_path)))

        self._view_btn_group = QButtonGroup(self)
        self._view_btn_group.addButton(self._list_view_btn, 0)
        self._view_btn_group.addButton(self._board_view_btn, 1)
        self._view_btn_group.addButton(self._calendar_view_btn, 2)
        self._view_btn_group.idClicked.connect(self._on_view_toggle)

        top_row.addWidget(self._list_view_btn)
        top_row.addWidget(self._board_view_btn)
        top_row.addWidget(self._calendar_view_btn)

        # Detail panel toggle — small info button after the view buttons
        self._detail_btn = QToolButton()
        self._detail_btn.setText(self.tr("\u2139"))  # ℹ info symbol
        self._detail_btn.setCheckable(True)
        self._detail_btn.setToolTip(self.tr("Task details (Ctrl+Shift+D)"))
        self._detail_btn.setStyleSheet(
            "QToolButton { font-size: 14px; padding: 2px 6px; color: palette(link); }"
            "QToolButton:checked { font-weight: bold; }"
        )
        self._detail_btn.toggled.connect(self._on_detail_btn_toggled)
        top_row.addWidget(self._detail_btn)

        layout.addLayout(top_row)

        # Search/filter bar
        self.search_filter = SearchFilterWidget()
        self.search_filter.filter_changed.connect(self._on_filter_changed)
        layout.addWidget(self.search_filter)

        # View stack: index 0 = list, index 1 = board
        self._view_stack = QStackedWidget()

        # Todo table (list view)
        self.todo_table = TodoTableWidget()
        self._connect_table_signals()
        self._view_stack.addWidget(self.todo_table)

        # Kanban board
        self.kanban_board = KanbanBoardWidget()
        self._connect_kanban_signals()
        self._view_stack.addWidget(self.kanban_board)

        # Calendar view
        from .widgets.calendar_view import CalendarViewWidget

        self.calendar_view = CalendarViewWidget()
        self._connect_calendar_signals()
        self._view_stack.addWidget(self.calendar_view)

        layout.addWidget(self._view_stack)

        # Set initial view mode from config
        view_mode = self._config.database.view_mode
        if view_mode == "board":
            self._view_stack.setCurrentIndex(1)
            self._board_view_btn.setChecked(True)
            self.board_view_action.setChecked(True)
        elif view_mode == "calendar":
            self._view_stack.setCurrentIndex(2)
            self._calendar_view_btn.setChecked(True)
            self.calendar_view_action.setChecked(True)
        else:
            self._view_stack.setCurrentIndex(0)
            self._list_view_btn.setChecked(True)
            self.list_view_action.setChecked(True)

        # Keyboard shortcut for view toggle
        view_toggle_shortcut = QShortcut(QKeySequence("Ctrl+Shift+B"), self)
        view_toggle_shortcut.activated.connect(self._toggle_view_mode)

        self.setCentralWidget(central)

        # Task detail panel — docked to the right, hidden by default.
        # Shows full metadata for the selected task. Its key is set on
        # the View menu's Task Details.
        from .widgets.detail_panel import TaskDetailPanel

        self._detail_panel = TaskDetailPanel(self)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self._detail_panel)
        self._detail_panel.hide()
        # No-panel-width baseline for #55. Tracks the window width Qt
        # would have if the detail panel were hidden, kept current via
        # resizeEvent: when the dock is hidden, equal to the full
        # window width; when the dock is shown, derived as window
        # width minus dock width. The dock's visibilityChanged signal
        # restores the window to this baseline on hide. Maintained
        # only for normal (non-maximized, non-fullscreen) windows
        # since explicit resize would un-maximize.
        self._no_panel_width: int | None = None
        # Suppression flag for resizeEvent baseline updates during the
        # show transition. Qt fires resizeEvent for the auto-grow with
        # dock.isVisible() still returning False (the visibility flag
        # flips AFTER the layout pass), which would otherwise corrupt
        # the baseline to the grown width. Set True by the explicit
        # snapshot helper called before each show; cleared by
        # visibilityChanged(True) when the transition is complete.
        self._show_in_progress = False
        # The width the show grows the window to, and the baseline to
        # keep through it. Qt grows the window only to its new least
        # width when the dock is shown, which squeezes the central views
        # by most of the dock's width; the window is grown by the whole
        # width instead, as far as the screen has room. The resize comes
        # back as a resizeEvent, told apart from a user's by its width.
        self._grow_target: int | None = None
        self._grow_baseline: int | None = None
        # visibilityChanged covers every path that toggles the dock
        # — toolbar action, keyboard shortcut, the dock's own close-X
        # button, programmatic show() in _update_detail_panel.
        self._detail_panel.visibilityChanged.connect(self._on_detail_panel_visibility_changed)
        self._connect_detail_panel_signals()

    def _connect_table_signals(self) -> None:
        """Connect TodoTableWidget signals to handlers."""
        self.todo_table.item_priority_changed.connect(self._on_item_priority_changed)
        self.todo_table.item_reminder_changed.connect(self._on_item_reminder_changed)
        self.todo_table.item_due_date_changed.connect(self._on_item_due_date_changed)
        self.todo_table.item_due_time_changed.connect(self._on_item_due_time_changed)
        self.todo_table.edit_tags_requested.connect(self._on_edit_tags_for_item)
        self.todo_table.toggle_requested.connect(self._on_toggle_todo)
        self.todo_table.delete_requested.connect(self._on_delete_todo)
        self.todo_table.edit_recurrence_requested.connect(self._on_edit_recurrence)
        self.todo_table.focus_requested.connect(self._on_context_menu_focus)
        self.todo_table.add_subtask_requested.connect(self._on_add_subtask)
        self.todo_table.set_time_block_requested.connect(self._on_set_time_block)
        self.todo_table.set_event_date_requested.connect(self._on_set_event_date)
        self.todo_table.item_selected.connect(lambda _: self._update_detail_panel())
        # Empty-state overlay actions — same handlers the kanban view
        # uses, so the two surfaces share exit paths from a zero-rows
        # state.
        self.todo_table.add_task_requested.connect(self._on_add_todo)
        self.todo_table.clear_filters_requested.connect(self.search_filter.clear_filters)
        self.todo_table.show_completed_requested.connect(self._on_show_completed_requested)
        self.todo_table.create_list_requested.connect(self._on_add_list)

    def _connect_kanban_signals(self) -> None:
        """Connect KanbanBoardWidget signals to handlers (same as table)."""
        self.kanban_board.item_priority_changed.connect(self._on_item_priority_changed)
        self.kanban_board.item_reminder_changed.connect(self._on_item_reminder_changed)
        self.kanban_board.item_due_date_changed.connect(self._on_item_due_date_changed)
        self.kanban_board.item_due_time_changed.connect(self._on_item_due_time_changed)
        self.kanban_board.edit_tags_requested.connect(self._on_edit_tags_for_item)
        self.kanban_board.toggle_requested.connect(self._on_toggle_todo)
        self.kanban_board.delete_requested.connect(self._on_delete_todo)
        self.kanban_board.edit_recurrence_requested.connect(self._on_edit_recurrence)
        self.kanban_board.focus_requested.connect(self._on_context_menu_focus)
        self.kanban_board.add_subtask_requested.connect(self._on_add_subtask)
        # Kanban-only signals
        self.kanban_board.item_column_changed.connect(self._on_item_column_changed)
        self.kanban_board.layout_preset_requested.connect(self._on_layout_preset)
        self.kanban_board.remove_column_requested.connect(self._on_remove_column)
        self.kanban_board.rename_column_requested.connect(self._on_rename_column)
        self.kanban_board.add_item_in_column_requested.connect(self._on_add_item_in_column)
        self.kanban_board.wip_limit_changed.connect(self._on_wip_limit_changed)
        self.kanban_board.item_selected.connect(lambda _: self._update_detail_panel())
        # Empty-state overlay actions
        self.kanban_board.add_task_requested.connect(self._on_add_todo)
        self.kanban_board.clear_filters_requested.connect(self.search_filter.clear_filters)
        self.kanban_board.show_completed_requested.connect(self._on_show_completed_requested)
        self.kanban_board.create_list_requested.connect(self._on_add_list)

    def _connect_calendar_signals(self) -> None:
        """Connect CalendarViewWidget signals to handlers (same as table/board)."""
        self.calendar_view.item_priority_changed.connect(self._on_item_priority_changed)
        self.calendar_view.item_reminder_changed.connect(self._on_item_reminder_changed)
        self.calendar_view.item_due_date_changed.connect(self._on_item_due_date_changed)
        self.calendar_view.item_due_time_changed.connect(self._on_item_due_time_changed)
        self.calendar_view.item_due_time_end_changed.connect(self._on_item_due_time_end_changed)
        self.calendar_view.item_estimated_minutes_changed.connect(
            self._on_item_estimated_minutes_changed
        )
        self.calendar_view.date_and_time_dropped.connect(self._on_date_and_time_dropped)
        self.calendar_view.edit_tags_requested.connect(self._on_edit_tags_for_item)
        self.calendar_view.toggle_requested.connect(self._on_toggle_todo)
        self.calendar_view.delete_requested.connect(self._on_delete_todo)
        self.calendar_view.edit_recurrence_requested.connect(self._on_edit_recurrence)
        self.calendar_view.focus_requested.connect(self._on_context_menu_focus)
        self.calendar_view.add_subtask_requested.connect(self._on_add_subtask)
        self.calendar_view.add_task_at_requested.connect(self._on_add_todo_at_cell)
        self.calendar_view.item_selected.connect(lambda _: self._update_detail_panel())
        self.calendar_view.item_edit_requested.connect(self._on_calendar_edit_requested)

    def _on_calendar_edit_requested(self, item_id: UUID) -> None:
        """Open the detail panel for an item and switch to edit mode.

        The calendar view fires this when the user picks a task from
        the all-day overflow popover. The popover's whole purpose is
        the "I picked one, now let me change it" path, so the panel
        opens already in edit mode rather than the default read-only
        view.
        """
        active_list = self._database.active_list
        if active_list is None:
            return
        item = active_list.get_item(item_id)
        if item is None:
            return
        if not self._detail_panel.isVisible():
            self._snapshot_no_panel_width_for_show()
            self._detail_panel.show()
        self._detail_panel.set_item(item, active_list)
        self._detail_panel.set_edit_mode(True)

    def _connect_detail_panel_signals(self) -> None:
        """Connect TaskDetailPanel edit signals to the same handlers
        the list/kanban/calendar views use. Edits from the panel go
        through the same undo-command infrastructure."""
        self._detail_panel.item_reminder_changed.connect(self._on_item_reminder_changed)
        self._detail_panel.item_priority_changed.connect(self._on_item_priority_changed)
        self._detail_panel.item_due_date_changed.connect(self._on_item_due_date_changed)
        self._detail_panel.item_due_time_changed.connect(self._on_item_due_time_changed)
        self._detail_panel.item_due_time_end_changed.connect(self._on_item_due_time_end_changed)
        self._detail_panel.item_advance_reminder_changed.connect(
            self._on_item_advance_reminder_changed
        )
        self._detail_panel.toggle_requested.connect(self._on_toggle_todo)
        self._detail_panel.edit_tags_requested.connect(self._on_edit_tags_for_item)
        self._detail_panel.edit_requested.connect(self._on_detail_panel_edit)
        # Subtasks: route through existing undo-command paths so
        # panel-driven subtask edits round-trip the undo stack
        # identically to the ones made from list/kanban/calendar.
        self._detail_panel.subtask_add_requested.connect(self._on_add_subtask)
        self._detail_panel.subtask_delete_requested.connect(self._on_detail_panel_subtask_delete)
        self._detail_panel.subtask_complete_toggled.connect(self._on_detail_panel_subtask_toggle)
        self._detail_panel.subtask_selected.connect(self._on_detail_panel_subtask_selected)
        self._detail_panel.parent_navigation_requested.connect(
            self._on_detail_panel_subtask_selected
        )

    def _on_detail_panel_subtask_delete(self, subtask_id: UUID) -> None:
        """Delete a single subtask via DeleteItemsCommand so the
        standard undo path applies."""
        active_list = self._database.active_list
        if active_list is None:
            return
        from .commands import DeleteItemsCommand

        cmd = DeleteItemsCommand(self, active_list.id, [subtask_id])
        self._undo_stack.push(cmd)

    def _on_detail_panel_subtask_toggle(self, subtask_id: UUID, checked: bool) -> None:
        """Toggle a subtask's complete state via ToggleCompleteCommand.
        Subtasks cannot themselves be recurring (single-layer nesting),
        so the recurring-advance branch is not needed here."""
        active_list = self._database.active_list
        if active_list is None:
            return
        item = active_list.get_item(subtask_id)
        if item is None:
            return
        if item.complete == checked:
            return
        from .commands import CompletionCommand, ToggleCompleteCommand

        toggle = ToggleCompleteCommand(self, active_list.id, [(subtask_id, item.complete)])
        self._undo_stack.push(CompletionCommand(self, active_list.id, [subtask_id], [toggle]))

    def _on_detail_panel_subtask_selected(self, item_id: UUID) -> None:
        """Re-focus the detail panel on the clicked subtask (or parent
        via breadcrumb). Cross-view selection sync is a separate
        planned change — each view needs its own public
        select_item_by_id method before this can route there too."""
        active_list = self._database.active_list
        if active_list is None:
            return
        item = active_list.get_item(item_id)
        if item is None:
            return
        self._detail_panel.set_item(item, active_list)

    def _on_item_advance_reminder_changed(self, item_id: object, days: int, cadence: str) -> None:
        """Store a task's advance reminder as one undoable step.

        The reminder is two fields, a day count and a cadence, that only
        mean something together.
        """
        from uuid import UUID as _UUID

        from .commands import SetFieldCommand

        if not isinstance(item_id, _UUID):
            return
        active_list = self._database.active_list
        if active_list is None:
            return
        item = active_list.get_item(item_id)
        if item is None:
            return
        changes = [
            (name, value)
            for name, value in (("remind_before_days", days), ("reminder_cadence", cadence))
            if getattr(item, name) != value
        ]
        if not changes:
            return
        self._undo_stack.beginMacro(self.tr("Set advance reminder"))
        for name, value in changes:
            self._undo_stack.push(SetFieldCommand(self, active_list.id, item_id, name, value))
        self._undo_stack.endMacro()

    def _on_detail_panel_edit(self, item_id: object, field_name: str, value: object) -> None:
        """Handle generic field edits from the detail panel (estimated_minutes, etc.)."""
        from uuid import UUID as _UUID

        if not isinstance(item_id, _UUID):
            return
        active_list = self._database.active_list
        if active_list is None:
            return
        item = active_list.get_item(item_id)
        if item is None:
            return
        old_value = getattr(item, field_name, None)
        if old_value == value:
            return
        setattr(item, field_name, value)
        item.mark_updated()
        active_list.mark_updated()
        self._refresh_ui()

    def _on_view_toggle(self, view_id: int) -> None:
        """Handle view toggle button click."""
        self._set_view_mode(view_id)

    def _toggle_detail_panel(self) -> None:
        """Toggle the task detail panel visibility (Ctrl+Shift+D).

        ``visibilityChanged`` handles the toolbar / button checkbox sync
        and the no-panel-width geometry restore on hide.
        """
        going_visible = not self._detail_panel.isVisible()
        if going_visible:
            self._snapshot_no_panel_width_for_show()
        self._detail_panel.setVisible(going_visible)
        if going_visible:
            self._update_detail_panel()

    def _on_detail_btn_toggled(self, checked: bool) -> None:
        """Handle the inline detail button toggle."""
        if checked and not self._detail_panel.isVisible():
            self._snapshot_no_panel_width_for_show()
        self._detail_panel.setVisible(checked)
        if checked:
            self._update_detail_panel()

    def _snapshot_no_panel_width_for_show(self) -> None:
        """Capture the current window width as the no-panel baseline,
        immediately before triggering ``dock.show()`` or
        ``setVisible(True)``. Called from every path that opens the
        detail panel.

        Why explicit-snapshot rather than Qt event-driven: Qt fires
        ``resizeEvent`` for the auto-grow with the dock's visibility
        flag still False (the flag flips AFTER the layout pass). A
        ``resizeEvent``-based baseline tracker would see ``dock.isVisible()
        == False`` during the grow and overwrite the baseline with
        the grown width — corruption that prevents the hide path from
        restoring to the correct pre-show size. Snapshotting here, in
        the user-driven code path that triggers the show, captures
        the correct pre-grow width and sets ``_show_in_progress`` so
        the corrupting ``resizeEvent`` updates are suppressed until
        ``visibilityChanged(True)`` clears the flag.
        """
        if self._detail_panel.isVisible():
            return  # Already shown — preserve existing baseline.
        if self.isMaximized() or self.isFullScreen():
            return  # Outer geometry stays under OS / WM control.
        self._no_panel_width = self.width()
        self._show_in_progress = True

    def _schedule_no_panel_width_restore(self) -> None:
        """Defer the outer-window shrink one event-loop tick.

        Two Qt mechanisms work against an in-handler resize and both
        need addressing:

        1. ``QMainWindow``'s internal layout queues a ``LayoutRequest``
           event when the dock hides; the layout cache and effective
           ``minimumSizeHint`` don't update synchronously inside
           ``visibilityChanged(False)``. Deferring via
           ``QTimer.singleShot(0, ...)`` lets that event process first.

        2. When QMainWindow grows to accommodate a docked widget, it
           sets an explicit ``minimumSize`` that locks the grown
           width as a hard floor — Qt does NOT relax this when the
           dock hides. ``QWidget.resize`` is documented to silently
           clamp to ``minimumSize``, so even after the LayoutRequest
           processes, the resize is clipped to the stuck minimum.
           Resetting via ``setMinimumSize(0, 0)`` reverts to layout-
           driven minimum tracking: the effective minimum comes from
           ``minimumSizeHint()`` which (a) is smaller now that the
           dock is hidden so the resize below succeeds, and (b)
           dynamically grows again when the dock is re-shown so
           QMainWindow's auto-grow re-engages. Snapshotting the
           current ``minimumSizeHint()`` as the explicit floor (a
           prior iteration of this fix) shrank the window correctly
           but stuck the explicit floor at the no-dock hint —
           re-showing the dock then found ``current_width >=
           explicit_min`` and squeezed the dock into the existing
           window instead of growing.

        Reference: https://forum.qt.io/topic/8512 (deferral pattern);
        Qt 6 QWidget docs on minimumSize / resize-clamping
        (https://doc.qt.io/qt-6/qwidget.html#size-prop).
        """
        from PyQt6.QtCore import QTimer

        if self._no_panel_width is None:
            return
        target_w = self._no_panel_width
        target_h = self.height()

        def _do_resize():
            # Reset the explicit minimumSize Qt stuck on the window
            # when the dock grew it. (0, 0) reverts to layout-driven
            # tracking so the effective minimum follows the dock's
            # current visibility — small now (allowing this resize),
            # large again on re-show (allowing auto-grow).
            self.setMinimumSize(0, 0)
            self.resize(target_w, target_h)

        QTimer.singleShot(0, _do_resize)

    def _schedule_grow_for_panel(self) -> None:
        """Grow the window for the shown dock one event-loop tick later.

        Qt's own growth to the new least width, and the dock's width,
        are settled by then.
        """
        from PyQt6.QtCore import QTimer

        QTimer.singleShot(0, self._grow_window_for_panel)

    def _grow_window_for_panel(self) -> None:
        """Grow the window by the dock's width, as far as the screen has room.

        Qt grows the window only to its new least width when the dock
        is shown: from the 1100 px default to 1234, with the dock at
        320, so that the central views lose most of the dock's width
        and the board scrolls sideways. The window is grown to the
        width it had before the dock was shown plus the dock's width,
        capped at the screen's available width, and left alone where
        it is already that wide. Maximized and fullscreen windows stay
        under the window manager's control.
        """
        baseline = self._no_panel_width
        if baseline is None or self.isMaximized() or self.isFullScreen():
            return
        if not self._detail_panel.isVisible():
            return
        wanted = baseline + self._detail_panel.width()
        screen = self.screen()
        available = screen.availableGeometry().width() if screen is not None else wanted
        target = min(wanted, available)
        if target <= self.width():
            return
        self._grow_target = target
        self._grow_baseline = baseline
        self.resize(target, self.height())

    def resizeEvent(self, a0) -> None:  # noqa: N802
        """Forward to QMainWindow + update no-panel-width baseline."""
        super().resizeEvent(a0)
        self._track_no_panel_width(a0)

    def _track_no_panel_width(self, a0) -> None:
        """Update ``_no_panel_width`` to reflect the current window state.

        Skipped while ``_show_in_progress`` is True — Qt fires the
        auto-grow ``resizeEvent`` with the dock's visibility flag
        still False, which would overwrite the baseline snapshotted
        by ``_snapshot_no_panel_width_for_show`` with the grown
        width. The flag is cleared in
        ``_on_detail_panel_visibility_changed`` once the show
        transition completes.

        Outside of the show transition, the math is:

          - Dock hidden: baseline = full window width (direct measure).
          - Dock shown:  baseline = window width − dock width
                         (derived; honors user resizes of the window
                         while the panel is open).

        Extracted from ``resizeEvent`` so tests can exercise the math
        against a mock window without invoking the QMainWindow
        superclass call.
        """
        if a0 is None or not self.isVisible():
            return
        if self.isMaximized() or self.isFullScreen():
            return
        if not hasattr(self, "_detail_panel"):
            # resizeEvent can fire during construction before the dock
            # is built; ignore until __init__ finishes wiring it up.
            return
        if getattr(self, "_show_in_progress", False):
            # Don't overwrite the snapshot taken before show() during
            # the auto-grow transition.
            return
        grow_target = getattr(self, "_grow_target", None)
        if isinstance(grow_target, int) and a0.size().width() == grow_target:
            # The resize the grow asked for. Derived from a width the
            # screen capped, the baseline would fall short of the width
            # the window had before the dock was shown.
            self._no_panel_width = self._grow_baseline
            self._grow_target = None
            return
        if self._detail_panel.isVisible():
            derived = a0.size().width() - self._detail_panel.width()
            if derived > 0:
                self._no_panel_width = derived
        else:
            self._no_panel_width = a0.size().width()

    def _on_detail_panel_visibility_changed(self, visible: bool) -> None:
        """React to any visibility change of the detail panel.

        Closes #55. Hooks ``QDockWidget.visibilityChanged`` so every
        path that toggles the dock — toolbar, keyboard shortcut, the
        dock's own close-X button, programmatic ``show()`` from
        ``_update_detail_panel``, anything else — runs through a
        single handler. Restores the outer window width to the
        no-panel baseline on hide so the window returns to its
        no-panel size; syncs the toolbar action and inline button
        checked state on both transitions.

        Maximized / fullscreen windows skip the resize so the OS /
        window manager retains control of outer geometry; explicit
        ``resize`` would un-maximize.
        """
        if visible:
            # Show transition complete; allow resizeEvent to track
            # user-driven resizes from this point on.
            self._show_in_progress = False
            is_max_or_full = self.isMaximized() or self.isFullScreen()
            if not is_max_or_full and self._no_panel_width is not None:
                self._schedule_grow_for_panel()
        else:
            is_max_or_full = self.isMaximized() or self.isFullScreen()
            if not is_max_or_full and self._no_panel_width is not None:
                self._schedule_no_panel_width_restore()
        # Sync toolbar checkbox state with the dock's actual
        # visibility. Idempotent — setChecked only emits toggled
        # when the state actually changes, so this won't recurse
        # through _on_detail_btn_toggled.
        if hasattr(self, "_detail_panel_action"):
            self._detail_panel_action.setChecked(visible)
        if hasattr(self, "_detail_btn"):
            self._detail_btn.setChecked(visible)

    def _update_detail_panel(self) -> None:
        """Update the detail panel with the currently selected task.

        Called when the panel opens and whenever the selection changes
        in any view. Looks up the full TodoItem from the database so
        the panel always shows current data.
        """
        if not self._detail_panel.isVisible():
            return
        item_ids = self._active_view_widget().get_selected_item_ids()
        if not item_ids:
            self._detail_panel.set_item(None)
            return
        active_list = self._database.active_list
        if active_list is None:
            self._detail_panel.set_item(None)
            return
        item = active_list.get_item(item_ids[0])
        self._detail_panel.set_item(item, active_list)

    def _toggle_view_mode(self) -> None:
        """Cycle through list → board → calendar (Ctrl+Shift+B)."""
        current = self._view_stack.currentIndex()
        new_index = (current + 1) % 3
        self._set_view_mode(new_index)

    def _set_view_mode(self, view_id: int) -> None:
        """Set the view mode (0=list, 1=board, 2=calendar), syncing all UI controls."""
        show_view(self._view_stack, view_id, self.todo_table)
        # Sync inline toggle buttons
        self._list_view_btn.setChecked(view_id == 0)
        self._board_view_btn.setChecked(view_id == 1)
        self._calendar_view_btn.setChecked(view_id == 2)
        # Sync toolbar actions
        self.list_view_action.setChecked(view_id == 0)
        self.board_view_action.setChecked(view_id == 1)
        self.calendar_view_action.setChecked(view_id == 2)
        if view_id == 1:
            self._reconcile_board_columns()
        # Persist the active view only when the user opted in to
        # "remember last view" (the default). When the user has an
        # explicit default-view setting in Settings, view switches
        # must NOT overwrite it — otherwise the dropdown is
        # cosmetic and does nothing (the original bug).
        if self._config.database.remember_last_view:
            mode = {0: "list", 1: "board", 2: "calendar"}.get(view_id, "list")
            self._config.database.view_mode = mode
            self._config_manager.save()
        self._refresh_ui()

    def _reconcile_board_columns(self) -> None:
        """Normalize board_column values for all top-level items in the active list.

        Catches edge cases from sync, migration, web API, or any missed code path.
        Items with work indicators (pomodoro time or completed subtasks) are
        placed in the second column (In Progress) rather than inbox.
        """
        from .commands import _best_incomplete_column

        active_list = self._database.active_list
        if not active_list:
            return
        cols = active_list.board_columns
        if not cols:
            return
        col_set = set(cols)
        last_col = cols[-1]
        changed = False
        for item in active_list.active_items():
            if item.parent_id is not None:
                continue  # Subtasks don't appear on the board
            old = item.board_column
            if not old or old not in col_set:
                item.board_column = _best_incomplete_column(item, active_list)
                item.mark_updated()
                changed = True
            elif item.complete and old != last_col:
                item.board_column = last_col
                item.mark_updated()
                changed = True
            elif not item.complete and old == last_col:
                item.board_column = _best_incomplete_column(item, active_list)
                item.mark_updated()
                changed = True
        if changed:
            active_list.mark_updated()
            self._save_database()

    def _advance_overdue_recurring(self) -> None:
        """Auto-advance overdue recurring items across all lists."""
        count = self._move_repeating_on()
        if count > 0:
            logger.log.info("Auto-advanced %d overdue recurring item(s)", count)
            self._reconcile_board_columns()
            self._save_database()

    def _on_item_column_changed(self, item_id: object, new_column: str) -> None:
        """Handle item moved to a different kanban column."""
        from uuid import UUID as _UUID

        if not isinstance(item_id, _UUID):
            return
        active_list = self._database.active_list
        if active_list is None:
            return
        item = active_list.get_item(item_id)
        if not item:
            return

        old_column = item.board_column
        if old_column == new_column:
            return

        from .commands import MoveToColumnCommand

        # Determine auto-complete behavior
        cols = active_list.board_columns
        last_col = cols[-1] if cols else None
        auto_complete: bool | None = None
        if last_col:
            if new_column == last_col and not item.complete:
                auto_complete = True
            elif old_column == last_col and item.complete:
                auto_complete = False

        cmd = MoveToColumnCommand(
            self, active_list.id, item_id, old_column, new_column, auto_complete
        )
        if auto_complete is not None:
            from .commands import CompletionCommand

            cmd = CompletionCommand(self, active_list.id, [item_id], [cmd])
        self._undo_stack.push(cmd)

    def _on_layout_preset(self, columns: object) -> None:
        """Handle board layout preset selection."""
        if not isinstance(columns, list):
            return
        active_list = self._database.active_list
        if active_list is None:
            return
        if active_list.board_columns == columns:
            return  # Already this layout

        from .commands import ApplyLayoutPresetCommand

        cmd = ApplyLayoutPresetCommand(self, active_list.id, columns)
        self._undo_stack.push(cmd)

    def _on_add_item_in_column(self, column_name: str) -> None:
        """Handle '+ Add item' click in a kanban column."""
        active_list = self._database.active_list
        if active_list is None:
            return

        known_tags = self._collect_known_tags()
        # Pass the column list + user's implicit choice. The dialog's
        # column dropdown pre-selects `column_name` and writes whatever
        # the user confirms onto item.board_column — no post-hoc
        # override needed here.
        item = AddTodoDialog.create_item(
            self,
            title=self.tr(f"Add Item \u2014 {column_name}"),
            known_tags=known_tags,
            columns=list(active_list.board_columns),
            selected_column=column_name,
        )
        if item is None:
            return

        from .commands import AddItemCommand

        cmd = AddItemCommand(self, active_list.id, item)
        self._undo_stack.push(cmd)

    def _on_remove_column(self, column_name: str) -> None:
        """Handle remove column request from kanban board."""
        active_list = self._database.active_list
        if active_list is None:
            return
        if len(active_list.board_columns) <= 3:
            messages.warning(
                self,
                self.tr("Cannot Remove"),
                self.tr(
                    "Board must have at least 3 columns. Use the Layout button to change board layout."
                ),
            )
            return
        # Protect the inbox column (first column)
        if column_name == active_list.board_columns[0]:
            messages.warning(
                self,
                self.tr("Cannot Remove"),
                self.tr("Cannot remove the inbox column. New items land here."),
            )
            return
        # Protect the completion column (last column)
        if column_name == active_list.board_columns[-1]:
            messages.warning(
                self,
                self.tr("Cannot Remove"),
                self.tr(
                    "Cannot remove the completion column. Items moved to this column are automatically marked complete."
                ),
            )
            return
        try:
            index = active_list.board_columns.index(column_name)
        except ValueError:
            return

        from .commands import RemoveColumnCommand

        cmd = RemoveColumnCommand(self, active_list.id, column_name, index)
        self._undo_stack.push(cmd)

    def _on_rename_column(self, old_name: str, new_name: str) -> None:
        """Handle rename column request from kanban board."""
        active_list = self._database.active_list
        if active_list is None:
            return
        if not new_name.strip() or new_name == old_name:
            return
        if new_name in active_list.board_columns:
            return  # Duplicate

        from .commands import RenameColumnCommand

        cmd = RenameColumnCommand(self, active_list.id, old_name, new_name)
        self._undo_stack.push(cmd)

    def _on_wip_limit_changed(self, column_name: str, limit: int) -> None:
        """Handle WIP limit change from kanban board."""
        active_list = self._database.active_list
        if active_list is None:
            return

        old_limit = active_list.get_wip_limit(column_name)
        if old_limit == limit:
            return

        from .commands import SetWipLimitCommand

        cmd = SetWipLimitCommand(self, active_list.id, column_name, old_limit, limit)
        self._undo_stack.push(cmd)

    def _setup_status_bar(self) -> None:
        """Set up the status bar."""
        self.status_bar_widget = StatusBarWidget()
        self.status_bar_widget.pomodoro_clicked.connect(self._show_focus_timer_dialog)
        self.status_bar_widget.web_connect_clicked.connect(self._on_web_connect)
        self.setStatusBar(self.status_bar_widget)

    def _setup_os_notifier(self) -> None:
        """Create the notifier for the desktop's native notifications.

        Independent of the system tray: a desktop without a tray still
        has a notification service, and every notification path reads
        ``self._notifier`` whether or not a tray icon exists.
        """
        # Cross-platform system notifications via desktop-notifier. On macOS this
        # uses UNUserNotificationCenter with an explicit authorization request,
        # which Qt's QSystemTrayIcon.showMessage fails to do — that omission is
        # why the DMG build was rendering anonymous "PyTodo-Qt Notification"
        # banners with empty bodies. The import is deferred here (not at module
        # top) so the app still launches on machines where the dep hasn't been
        # installed yet — notifications degrade to no-ops via the helper's
        # `self._notifier is None` branch.
        self._notifier: DesktopNotifier | None = None
        try:
            from desktop_notifier import DesktopNotifier as _DesktopNotifier
            from desktop_notifier import Icon as _Icon

            notifier_icon_path = Path(__file__).parent / "icons" / "pytodo-qt-256.png"
            app_icon = _Icon(path=notifier_icon_path) if notifier_icon_path.exists() else None
            self._notifier = _DesktopNotifier(app_name="PyTodo-Qt", app_icon=app_icon)
        except ImportError as exc:
            logger.log.warning(
                "desktop-notifier not installed; system notifications disabled. "
                "Run `uv sync` (or pip install desktop-notifier) to enable. (%s)",
                exc,
            )
        except Exception as exc:
            logger.log.warning("Failed to initialize DesktopNotifier: %s", exc)

    def _setup_tray_icon(self) -> None:
        """Set up the system tray icon."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            logger.log.warning("System tray is not available on this platform")
            self.tray_icon = None
            return

        self.tray_icon = QSystemTrayIcon(self)

        # Use simple monochrome tray icon
        self._update_tray_icon_for_theme()

        self._tray_menu = QMenu()
        self._tray_menu.addAction(self.tr("Show"), self.show)
        self._tray_menu.addAction(self.tr("Hide"), self.hide)
        self._tray_menu.addSeparator()
        self._start_in_tray_action = QAction(self.tr("Start minimized to tray"), self)
        self._start_in_tray_action.setCheckable(True)
        self._start_in_tray_action.setChecked(self._config.appearance.start_minimized_to_tray)
        self._start_in_tray_action.toggled.connect(self._on_start_in_tray_toggled)
        self._tray_menu.addAction(self._start_in_tray_action)
        self._tray_menu.addSeparator()
        self._tray_menu.addAction(self.tr("Quit"), self._quit_application)

        # On macOS, don't auto-attach context menu (it shows on every click)
        # Instead, we manually show it on right-click in _on_tray_activated
        if sys.platform != "darwin":
            self.tray_icon.setContextMenu(self._tray_menu)

        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.show()

        if not self.tray_icon.isVisible():
            logger.log.warning("System tray icon failed to show")

    def _update_tray_icon_for_theme(self) -> None:
        """Pick the tray icon variant that matches the active theme.

        The variant must be re-evaluated whenever the theme changes — at
        startup it was correct but stayed frozen, so a dark/light switch
        (OS day/night auto-switch or a manual switch in Settings) left a
        dark-on-dark or light-on-light tray icon. Keyed off the app's
        effective theme via ``get_current_theme()`` so it tracks both the
        ``system`` (follow-OS) case and an explicit Light/Dark override.

        macOS uses a template image (``setIsMask``) that the menu bar
        recolors itself, so the variant choice only matters off-darwin.
        """
        if self.tray_icon is None:
            return

        if sys.platform == "darwin":
            # Mark as template image for macOS menu bar (adapts to dark/light mode)
            icon = self._get_icon("tray.svg")
            icon.setIsMask(True)
        else:
            # Pick icon color based on the active theme so it's visible on
            # the panel, and so it flips when the theme flips.
            theme = get_current_theme()
            icon_name = "tray-light.svg" if theme == Theme.DARK else "tray.svg"
            icon = self._get_icon(icon_name)
        self.tray_icon.setIcon(icon)

    def _setup_notification_overlay(self) -> None:
        """Instantiate the in-app notification overlay manager.

        Independent of the system tray and of `desktop-notifier`. The
        overlay renders banners in the top-right of the primary screen
        using frameless top-level tool windows, so it works on every
        platform identically and remains visible when the main window
        is hidden or minimized to the tray.
        """
        from .widgets.notification_overlay import NotificationManager

        self._notification_manager = NotificationManager()
        # The notifications with buttons on screen, oldest first: the
        # task's id, and the OS notification's identifier (None for a
        # banner of the overlay).
        self._actionable: list[tuple[str, str | None]] = []
        # Those being sent at this moment, by the task's id.
        self._arriving: list[str] = []

    def _start_discovery(self) -> None:
        """Start the mDNS discovery service for peer discovery."""
        config = get_config()

        if not config.server.enabled or not config.discovery.enabled:
            logger.log.info(
                "Discovery disabled (server.enabled=%s, discovery.enabled=%s)",
                config.server.enabled,
                config.discovery.enabled,
            )
            return

        try:
            identity = get_or_create_identity()
            discovery = get_discovery_service()
            discovery.start(
                port=config.server.port,
                fingerprint=identity.fingerprint,
                protocol_version=config.security.protocol_version,
                on_peer_added=self._on_peer_discovered,
            )
            logger.log.info("Discovery service started")

            # Clean up expired pending syncs on startup
            expired = self._offline_queue.cleanup_expired()
            if expired > 0:
                logger.log.info("Cleaned up %d expired pending syncs", expired)
        except Exception as e:
            logger.log.exception("Failed to start discovery service: %s", e)

    def _stop_discovery(self) -> None:
        """Stop the mDNS discovery service."""
        try:
            discovery = get_discovery_service()
            discovery.stop()
        except Exception as e:
            logger.log.warning("Error stopping discovery: %s", e)

    def _start_server(self) -> None:
        """Start the TCP server for sync connections."""
        config = get_config()

        if not config.server.enabled:
            logger.log.info("Server disabled")
            return

        try:
            self._server = AsyncServer(
                host=config.server.address,
                port=config.server.port,
            )
            # Schedule server start in the async event loop
            asyncio.ensure_future(self._async_start_server())
        except Exception as e:
            logger.log.exception("Failed to create server: %s", e)

    async def _async_start_server(self) -> None:
        """Async helper to start the server."""
        if self._server is None:
            return

        try:
            await self._server.start(
                get_sync_data=self._get_sync_data,
                on_sync_received=self._on_sync_received,
                on_client_connected=self._on_client_connected,
                on_client_disconnected=self._on_client_disconnected,
                may_sync=self._approvals.may_sync,
                on_sync_refused=self._on_sync_refused,
            )
            logger.log.info("Server started")
        except Exception as e:
            logger.log.exception("Failed to start server: %s", e)

    def _on_client_connected(self, address: str, fingerprint: str) -> None:
        """Note that a known device was here. Any device can connect: an
        unknown one leaves no trace."""
        self._approvals.seen(fingerprint, address)

    def _on_sync_refused(self, host: str, fingerprint: str) -> None:
        """Tell the person of a device that asked to sync and was refused."""
        if not self._approvals.request(fingerprint, host) or self._shutting_down:
            return
        if self._device_manager is not None:
            # It asks about this one, and keeps it if the answer is put off.
            self._requests_shown.add(fingerprint)
        else:
            asyncio.create_task(self._notify_sync_request())

    def _on_client_disconnected(self, address: str) -> None:
        """Handle client disconnection."""
        logger.log.debug("Client disconnected: %s", address)

    def _on_peer_discovered(self, peer) -> None:
        """Handle peer discovery - check for pending syncs and auto-sync.

        Args:
            peer: DiscoveredPeer from discovery service
        """
        if peer.is_local:
            return

        fingerprint = peer.fingerprint
        if not fingerprint:
            return

        # Look up device by fingerprint
        device = self._storage.get_device_by_fingerprint(fingerprint)
        if device is None or not device.may_sync:
            return

        # Check for pending syncs for this device
        pending = self._offline_queue.get_pending_for_device(device.id)
        if pending:
            logger.log.info(
                "Device %s came online with %d pending sync(s)",
                device.name or fingerprint[:19],
                len(pending),
            )
            # Use thread-safe scheduling (callback comes from zeroconf thread)
            asyncio.run_coroutine_threadsafe(
                self._process_pending_syncs(device, peer, pending), self._event_loop
            )
            return  # Pending syncs take priority

        # Check for auto-sync on trusted devices
        config = get_config()
        if config.discovery.auto_sync_trusted and device.trust_level == "trusted":
            if device.id in self._auto_syncing_devices:
                logger.log.debug(
                    "Skipping auto-sync, already syncing with: %s",
                    device.name or fingerprint[:19],
                )
                return
            logger.log.info(
                "Auto-syncing with trusted device: %s",
                device.name or fingerprint[:19],
            )
            # Use thread-safe scheduling (callback comes from zeroconf thread)
            asyncio.run_coroutine_threadsafe(
                self._auto_sync_with_device(device, peer), self._event_loop
            )

    async def _auto_sync_with_device(self, device: Device, peer) -> bool:
        """Sync with a device without being asked to: pull, then push.

        Args:
            device: The device, trusted or just approved
            peer: DiscoveredPeer with connection info

        Returns:
            Whether both went through.
        """
        import random as _random

        if device.id in self._auto_syncing_devices:
            return False
        self._auto_syncing_devices.add(device.id)
        try:
            # Random initial delay (1-3s) to avoid mutual discovery race
            delay = 1.0 + _random.random() * 2.0  # noqa: S311
            logger.log.debug(
                "Auto-sync with %s: waiting %.1fs before connecting",
                device.name or device.fingerprint[:19],
                delay,
            )
            await asyncio.sleep(delay)

            self.status_bar_widget.set_sync_status("syncing")

            # Pull first
            pull_op = create_pull_operation(
                peer.address, peer.port, device_id=device.id, fingerprint=device.fingerprint
            )
            pull_result = await self._sync_queue.execute(pull_op)
            pull_ok = pull_result.success
            if pull_ok:
                self._take_from_device(
                    pull_result.data, device.fingerprint, device.name or peer.hostname
                )

            # Skip push if pull had a connection error (peer not ready), or
            # nobody approved this device there
            if pull_result.status in (SyncStatus.CONNECTION_RETRY, SyncStatus.REFUSED):
                logger.log.warning(
                    "Auto-sync pull from %s: %s, skipping push",
                    device.name or device.fingerprint[:19],
                    pull_result.error,
                )
                self.status_bar_widget.set_sync_status("error")
                return False

            push_data = data_for_device(self._database, self._storage, device.fingerprint)
            push_op = create_push_operation(
                peer.address,
                peer.port,
                push_data,
                device_id=device.id,
                fingerprint=device.fingerprint,
            )
            push_result = await self._sync_queue.execute(push_op)
            push_ok = push_result.success

            if pull_ok and push_ok:
                self._approvals.seen(device.fingerprint, f"{peer.address}:{peer.port}")
                self.status_bar_widget.set_sync_status("success", auto=True)
                logger.log.info(
                    "Auto-sync completed with %s",
                    device.name or device.fingerprint[:19],
                )
            else:
                self.status_bar_widget.set_sync_status("error")
                logger.log.warning(
                    "Auto-sync failed with %s (pull=%s, push=%s)",
                    device.name,
                    pull_ok,
                    push_ok,
                )
            return pull_ok and push_ok

        except Exception as e:
            self.status_bar_widget.set_sync_status("error")
            logger.log.exception("Auto-sync error with %s: %s", device.name, e)
            return False
        finally:
            self._auto_syncing_devices.discard(device.id)
            self._push_if_due()

    def _on_sync_wanted(self, fingerprint: str) -> None:
        """A device that asked to sync was approved: sync with it now, so
        that nobody has to start a sync a second time."""
        if not self._shutting_down:
            self.status_bar_widget.show_message(self.tr("Device approved"))
            asyncio.create_task(self._sync_after_approval(fingerprint))

    async def _sync_after_approval(self, fingerprint: str) -> None:
        device = self._storage.get_device_by_fingerprint(fingerprint)
        peer = announcing(fingerprint)
        # Without an announcement there is no port to reach it at.
        synced = (
            device is not None
            and peer is not None
            and await self._auto_sync_with_device(device, peer)
        )
        self.status_bar_widget.show_message(
            self.tr("Device approved and synced")
            if synced
            else self.tr("Device approved. Sync again on either device.")
        )

    def _on_undo_index_changed(self) -> None:
        """Notify auto-sync scheduler and web clients of changes.

        The web clients are told with a private list open too: the change
        may be the one that made it private, and the page has then to let
        go of it. They are told that something changed, not what.

        The scheduler is told of every change as well. The change need not
        be in the list that is open, and whether there is anything to send
        is seen when it is due: see _async_auto_push().
        """
        if self._web_server is not None:
            self._web_server.notify_clients()
        self._auto_scheduler.notify_change()
        self._after_change_here()

    def _on_auto_push(self) -> None:
        """Push local data to online trusted peers: some time after a
        change, or at once after one that answers a reminder.

        During a sync or another push it waits for the end of it, and
        however often it comes due meanwhile, one push follows.
        """
        if self._auto_syncing_devices or self._pushing:
            logger.log.info("Auto-push waits for the sync in progress")
            self._push_due = True
            return
        self._push_due = False
        self._pushing = True
        logger.log.info("Auto-push triggered")
        asyncio.ensure_future(self._push_and_follow())

    async def _push_and_follow(self) -> None:
        """Push, and once more if that came due meanwhile."""
        try:
            await self._async_auto_push()
        finally:
            self._pushing = False
            self._push_if_due()

    def _push_if_due(self) -> None:
        """Make the push that came due during a sync, once none is running."""
        if self._push_due and not (
            self._auto_syncing_devices or self._pushing or self._shutting_down
        ):
            self._on_auto_push()

    async def _async_auto_push(self) -> None:
        """Push local data to all online trusted peers (change-triggered).

        A device that has it all already is sent nothing. So a change in a
        private list causes no traffic that would tell of it.
        """
        discovery = get_discovery_service()
        online_peers = {p.fingerprint: p for p in discovery.get_peers() if not p.is_local}
        if not online_peers:
            logger.log.info("Auto-push: no online peers found")
            return

        devices = [
            d
            for d in self._storage.get_all_devices()
            if d.trust_level == "trusted" and d.fingerprint in online_peers
        ]
        if not devices:
            logger.log.info("Auto-push: no trusted devices among online peers")
            return

        logger.log.info("Auto-push to %d trusted peer(s)", len(devices))
        any_success = False
        any_failure = False
        for device in devices:
            peer = online_peers[device.fingerprint]
            peer_label = device.name or device.fingerprint[:19]
            try:
                push_data = data_for_device(self._database, self._storage, device.fingerprint)
                if self._sync_queue.exchanged.has(device.fingerprint, push_data):
                    logger.log.info("Auto-push: nothing new for %s", peer_label)
                    continue
                self.status_bar_widget.set_sync_status("syncing")
                push_op = create_push_operation(
                    peer.address,
                    peer.port,
                    push_data,
                    device_id=device.id,
                    fingerprint=device.fingerprint,
                )
                result = await self._sync_queue.execute(push_op)
                if result.success:
                    self._approvals.seen(device.fingerprint, f"{peer.address}:{peer.port}")
                    any_success = True
                    logger.log.info("Auto-push to %s succeeded", peer_label)
                else:
                    any_failure = True
                    logger.log.warning("Auto-push to %s failed: %s", peer_label, result.status.name)
            except Exception as e:
                any_failure = True
                logger.log.warning("Auto-push to %s error: %s", peer_label, e)

        if any_failure:
            self.status_bar_widget.set_sync_status("error")
        elif any_success:
            self.status_bar_widget.set_sync_status("success", auto=True)

    def _on_auto_sync(self) -> None:
        """Handle periodic auto-sync: full pull+push with online trusted peers."""
        if self._auto_syncing_devices:
            logger.log.info("Auto-sync periodic skipped: sync already in progress")
            return
        logger.log.info("Auto-sync periodic triggered")
        asyncio.ensure_future(self._async_auto_periodic_sync())

    async def _async_auto_periodic_sync(self) -> None:
        """Periodic full pull+push with all online trusted peers."""
        discovery = get_discovery_service()
        online_peers = {p.fingerprint: p for p in discovery.get_peers() if not p.is_local}
        if not online_peers:
            logger.log.info("Periodic auto-sync: no online peers found")
            return

        devices = [
            d
            for d in self._storage.get_all_devices()
            if d.trust_level == "trusted" and d.fingerprint in online_peers
        ]
        if not devices:
            logger.log.info("Periodic auto-sync: no trusted devices among online peers")
            return

        logger.log.info("Periodic auto-sync with %d trusted peer(s)", len(devices))
        for device in devices:
            if device.id in self._auto_syncing_devices:
                continue
            peer = online_peers[device.fingerprint]
            await self._auto_sync_with_device(device, peer)

    async def _process_pending_syncs(
        self, device: Device, peer, pending: list[PendingSync]
    ) -> None:
        """Process pending syncs for a device that came online.

        Args:
            device: The device that came online
            peer: DiscoveredPeer with connection info
            pending: List of pending syncs to process
        """
        for sync in pending:
            self._offline_queue.record_attempt(sync)

            try:
                self.status_bar_widget.set_sync_status("syncing")

                # Pull first
                pull_op = create_pull_operation(
                    peer.address, peer.port, device_id=device.id, fingerprint=device.fingerprint
                )
                pull_result = await self._sync_queue.execute(pull_op)
                pull_ok = pull_result.success
                if pull_ok:
                    self._take_from_device(
                        pull_result.data, device.fingerprint, device.name or peer.hostname
                    )

                # Skip push if pull had a connection error (peer not ready), or
                # nobody approved this device there
                if pull_result.status in (SyncStatus.CONNECTION_RETRY, SyncStatus.REFUSED):
                    logger.log.warning(
                        "Pending sync pull from %s: %s, skipping push",
                        device.name or device.fingerprint[:19],
                        pull_result.error,
                    )
                    self.status_bar_widget.set_sync_status("error")
                    continue

                push_data = data_for_device(self._database, self._storage, device.fingerprint)
                push_op = create_push_operation(
                    peer.address,
                    peer.port,
                    push_data,
                    device_id=device.id,
                    fingerprint=device.fingerprint,
                )
                push_result = await self._sync_queue.execute(push_op)
                push_ok = push_result.success

                if pull_ok and push_ok:
                    # Success - remove from queue
                    self._offline_queue.remove(sync.id)
                    self._approvals.seen(device.fingerprint, f"{peer.address}:{peer.port}")
                    self.status_bar_widget.set_sync_status("success", auto=True)
                    logger.log.info(
                        "Processed queued sync for %s",
                        device.name or device.fingerprint[:19],
                    )
                else:
                    self.status_bar_widget.set_sync_status("error")
                    logger.log.warning(
                        "Queued sync failed for %s (pull=%s, push=%s)",
                        device.name,
                        pull_ok,
                        push_ok,
                    )

            except Exception as e:
                self.status_bar_widget.set_sync_status("error")
                logger.log.exception("Error processing queued sync: %s", e)

    def _stop_server(self) -> None:
        """Stop the TCP server."""
        if self._server is None:
            return

        try:
            asyncio.ensure_future(self._server.stop())
        except Exception as e:
            logger.log.warning("Error stopping server: %s", e)

    def _start_web_server(self) -> None:
        """Start the embedded web server if enabled."""
        if not self._config.web.enabled:
            return
        try:
            self._web_server = WebServer(
                database=self._database,
                save_callback=self._web_save_and_refresh,
                config=self._config.web,
                config_manager=self._config_manager,
                main_window=self,
            )
            # Create app synchronously so PIN is available immediately
            self._web_server.create_app()
            asyncio.ensure_future(
                self._web_server.start(
                    host=self._config.web.bind_address,
                    port=self._config.web.port,
                )
            )
            self.status_bar_widget.set_web_status(
                True, port=self._config.web.port, pin=self._web_server.pairing_pin
            )
            logger.log.info("Web server started on port %d", self._config.web.port)
        except Exception as e:
            logger.log.warning("Failed to start web server: %s", e)

    def _stop_web_server(self) -> None:
        """Stop the embedded web server."""
        if self._web_server is None:
            return
        try:
            asyncio.ensure_future(self._web_server.stop())
            self._web_server = None
            self.status_bar_widget.set_web_status(False)
        except Exception as e:
            logger.log.warning("Error stopping web server: %s", e)

    def _web_save_and_refresh(self) -> None:
        """Save database and refresh UI after a web API write."""
        self._storage.save_database(self._database)
        self._refresh_ui(background=True)
        self._auto_scheduler.notify_change()
        self._after_change_here()

    def _get_sync_data(self, peer_fingerprint: str) -> bytes:
        """What a device that pulls is sent."""
        return data_for_device(self._database, self._storage, peer_fingerprint)

    def _on_sync_received(self, data: bytes, peer_fingerprint: str = "") -> None:
        """Handle received sync data from incoming push."""
        self.status_bar_widget.set_sync_status("syncing")
        try:
            peer_name = ""
            if peer_fingerprint:
                device = self._storage.get_device_by_fingerprint(peer_fingerprint)
                if device:
                    peer_name = device.name
            counts = self._take_from_device(data, peer_fingerprint, peer_name)
            self._sync_queue.exchanged.received(peer_fingerprint, data)
            if counts.anything:
                logger.log.info(
                    "Received and merged from remote push: %d items, %d lists, %d focus sessions",
                    counts.merged,
                    counts.lists,
                    counts.sessions,
                )
            else:
                logger.log.info(
                    "Received sync data: %d local newer, %d identical",
                    counts.local_newer,
                    counts.identical,
                )
            self.status_bar_widget.set_sync_status("success")
            self._approvals.synced_from(peer_fingerprint)
        except Exception as e:
            self.status_bar_widget.set_sync_status("error")
            logger.log.exception("Error processing sync data: %s", e)

    def _take_from_device(self, data: bytes, fingerprint: str, peer_name: str) -> MergeCounts:
        """Merge what a device sent in a sync nobody asked for here, save it
        and show it.

        At once, and not when the sync has ended: the push that follows a
        pull may fail, and what was pulled is here all the same (#201).
        """
        counts = self._merge_sync_data_internal(data, fingerprint, peer_name)
        self._record_unseen_changes(counts.changed_lists)
        # A new list without items is a change, though no item was merged.
        if counts.anything:
            self._move_repeating_on()
            self._save_database()
            self._refresh_ui(background=True)
            if self._web_server is not None:
                self._web_server.notify_clients()
        return counts

    def _record_unseen_changes(self, changed_list_ids: frozenset[UUID]) -> None:
        """Record lists with unviewed sync changes, excluding the active list."""
        self._unseen_changes |= changed_list_ids
        if self._database.active_list_id:
            self._unseen_changes.discard(self._database.active_list_id)

    def _merge_sync_data_internal(
        self, data: bytes, fingerprint: str, peer_name: str = ""
    ) -> MergeCounts:
        """Merge what the device with this fingerprint sent."""
        counts = merge_from_device(self._database, self._storage, data, fingerprint, peer_name)
        self._settle_reminders(came_from=peer_name)
        return counts

    def _load_database(self) -> None:
        """Load the database from SQLite."""
        sqlite_path = self._config_manager.db_file

        # Open SQLite storage and load database
        try:
            self._storage.open()
            self._database = self._storage.load_database()
            logger.log.info("Loaded database from %s", sqlite_path)
        except Exception as e:
            logger.log.exception("Error loading database: %s", e)
            QMessageBox.warning(
                self, self.tr("Load Error"), self.tr(f"Failed to load database: {e}")
            )
            self._database = Database()

        # Analytics service (pandas data pipeline)
        from ..core.analytics import AnalyticsService

        self._analytics = AnalyticsService(
            self._storage.connection, self._config.pomodoro.work_duration
        )
        if hasattr(self, "calendar_view"):
            self.calendar_view.set_analytics(self._analytics)
        goal = self._config.pomodoro.daily_goal
        self._best_streak = self._analytics.streak(goal if goal > 0 else 1)

        # Resolve the active list. Called again from _refresh_ui so that
        # lists arriving later (e.g. first-run sync populating an empty
        # local database) still get an active selection even if the name
        # stored in config could not be matched at load time.
        self._resolve_active_list_if_unset()

        # Auto-advance overdue recurring items, then reconcile board columns
        self._advance_overdue_recurring()
        if self._config.database.view_mode == "board":
            self._reconcile_board_columns()

        self._refresh_ui()

    def _save_database(self, report: bool = True) -> bool:
        """Save the database to SQLite.

        Hardly a caller reads the result, and a save is made from
        coroutines too, where a message cannot be waited for (#168). So a
        failure is marked in the status bar until a later save succeeds,
        and said in one message for a run of failures (not with `report`
        False: the caller says it).
        """
        try:
            self._storage.save_database(self._database)
        except Exception as e:
            logger.log.exception("Error saving database: %s", e)
            text = self.tr(f"Failed to save database: {e}")
            self.status_bar_widget.set_not_saved(text)
            first = self._not_saved is None
            self._not_saved = text
            if first and report:
                messages.warning(self, self.tr("Save Error"), text)
            return False
        logger.log.info("Saved database to %s", self._config_manager.db_file)
        if self._not_saved is not None:
            self._saved_again(self._not_saved)
        return True

    def _saved_again(self, failure: str) -> None:
        """A save succeeded after one that failed: it wrote everything."""
        self._not_saved = None
        self.status_bar_widget.set_not_saved(None)
        text = self.tr("The database is saved again.")
        if messages.shows(self, self.tr("Save Error"), failure):
            # Added to the message, which stays: someone who was away
            # still reads that a save failed.
            messages.information(self, self.tr("Saved Again"), text)
        else:
            self.status_bar_widget.show_message(text)

    def _move_repeating_on(self) -> int:
        """Move every repeating task to the occurrence it should be at, and
        return how many moved.

        The one way to do it here: what is due of a task that leaves its
        day is given first. Moved without a look, a task due at 23:58 in
        an application started at 00:03 would never say so.
        """
        from ..core.models import advance_all_overdue_recurring

        self._evaluate_task_notifications(leaving=True)
        return advance_all_overdue_recurring(self._database)

    def _check_timed_overdue(self) -> None:
        """Auto-advance overdue recurring items and refresh UI for timed items."""
        from datetime import date

        # Auto-advance overdue recurring items (handles midnight rollover)
        count = self._move_repeating_on()
        if count > 0:
            self._reconcile_board_columns()
            self._save_database()
            if self._web_server is not None:
                self._web_server.notify_clients()

        today = date.today()
        day_changed = today != self._last_known_today
        if day_changed:
            self.calendar_view.notify_day_changed(self._last_known_today, today)
            self._last_known_today = today

        active_list = self._database.active_list
        if active_list is None:
            if count > 0 or day_changed:
                self._refresh_ui(background=True)
            return
        needs_refresh = count > 0 or day_changed
        if not needs_refresh:
            for item in active_list.active_items():
                if item.due_date == today and item.due_time is not None and not item.complete:
                    needs_refresh = True
                    break
        if needs_refresh:
            self._refresh_ui(background=True)

    def _arm_minute_timer(self) -> None:
        """Schedule the next tick for just after the coming minute boundary."""
        from datetime import datetime as _datetime

        now = _datetime.now()
        to_boundary_ms = (60 - now.second) * 1000 - now.microsecond // 1000
        # A small margin keeps the tick on the far side of the boundary
        # when the timer fires marginally early.
        self._minute_timer.start(to_boundary_ms + 50)

    def _on_minute_tick(self) -> None:
        """Run the once-a-minute housekeeping."""
        self._arm_minute_timer()

        # After repeating tasks are moved on: one repeating by the minute
        # moves to an occurrence when it comes, and is due from then on.
        self._check_timed_overdue()
        self._evaluate_task_notifications()

        # Refresh status bar PIN (auto-regenerates when expired)
        if self._web_server is not None:
            self.status_bar_widget.set_web_status(
                True, port=self._config.web.port, pin=self._web_server.pairing_pin
            )

        self._check_lan_address()

    def _look_after_start(self) -> None:
        """Show what was found due while loading, then look at all tasks."""
        kept, self._kept_for_start = self._kept_for_start or [], None
        for notification in kept:
            self._deliver_task_notification(*notification)
        self._evaluate_task_notifications()

    def _evaluate_task_notifications(self, *, leaving: bool = False) -> None:
        """Deliver any task notifications that are due now; with
        ``leaving``, only of repeating tasks about to leave their day."""
        try:
            self._task_notifier.evaluate(leaving=leaving)
        except Exception:
            logger.log.exception("Task notification evaluation failed")

    def _notification_policy_settings(self) -> PolicySettings:
        """Build the notification policy's settings from the live config.

        Read on every evaluation, so a change made in Preferences
        applies from the next one.
        """
        return settings_from_config(self._config_manager.config)

    def _focus_session_running(self) -> bool:
        """Whether a focus timer is in its work phase or the stopwatch is
        running. A paused session and a break do not count: the summary
        and the report of missed items are held only while work is
        actually under way."""
        from .widgets.pomodoro import TimerState
        from .widgets.stopwatch import StopwatchState

        return (
            self._pomodoro.state is TimerState.WORKING
            or self._stopwatch.state is StopwatchState.RUNNING
        )

    def _deliver_task_notification(
        self, title: str, body: str, target: ReminderTarget | None = None
    ) -> None:
        if self._kept_for_start is not None:
            self._kept_for_start.append((title, body, target))
        elif target is None:
            asyncio.create_task(self._notify(title, body, timeout=10))
        else:
            asyncio.create_task(self._notify_actionable(title, body, target))

    # ------------------------------------------------------------------
    # Notification actions (#60)
    # ------------------------------------------------------------------

    def _actions_for(self, target: ReminderTarget) -> list[tuple[str, str]]:
        """The buttons of a notification about one task, as (action,
        label). Open is a click on the text, not a button. Dismiss
        comes last: it lets the reminder go and leaves the task as it
        is, as closing the notification does."""
        actions = [("done", self.tr("Done")), ("snooze", self.tr("Snooze"))]
        if target.join:
            actions.append(("join", self.tr("Join")))
        actions.append(("dismiss", self.tr("Dismiss")))
        return actions

    async def _notify_actionable(self, title: str, body: str, target: ReminderTarget) -> None:
        """Deliver a notification about one task, with its buttons.

        The notification about the same task given before is taken away,
        and beyond _ACTIONABLE_KEPT the oldest is. Those on their way to the
        screen count: several due in one minute are sent at the same time.
        """
        if not self._task_notifier.is_unanswered(target.item_id):
            # Kept until the window was there, and dealt with meanwhile.
            return
        tag = str(target.item_id)
        self._arriving.append(tag)
        try:
            await self._withdraw_actionable(tag)
            while (tags := self._reminder_tags()) and (
                len(tags) + len(self._arriving) > self._ACTIONABLE_KEPT
            ):
                await self._withdraw_actionable(tags[0])
            await self._show_actionable(
                tag,
                title,
                body,
                self._actions_for(target),
                lambda action: self._on_notification_action(action, target),
            )
            if not self._task_notifier.is_unanswered(target.item_id):
                # The task was dealt with while this was on its way.
                await self._withdraw_actionable(tag)
        finally:
            self._arriving.remove(tag)

    def _after_change_here(self) -> None:
        """Take away the notification of a task just dealt with here, and
        let the other devices know at once: they show one about it too.

        Whether it is still on the screen here does not matter for that. It
        may have been closed before the task was ticked in the list.
        """
        if self._settle_reminders() and get_config().discovery.auto_sync_trusted:
            self._on_auto_push()

    def _settle_reminders(self, came_from: str | None = None) -> bool:
        """Take away the notifications of the tasks that were done, deleted
        or given another time, and return whether there was such a task,
        with a notification on the screen or not (#199).

        ``came_from`` is the name of the device whose data was just merged,
        which may be empty; None after a change made here. Where that data
        took a notification away, a brief notice says what became of the
        task. It names the device the change came from, which need not be
        the one it was made on.
        """
        settled = self._task_notifier.settle()
        shown = {*self._arriving, *self._reminder_tags()}
        for task in settled:
            tag = str(task.item_id)
            if tag not in shown:
                continue
            logger.log.info("Notification for item %s is settled and taken away", tag)
            asyncio.create_task(self._withdraw_actionable(tag))
            if came_from is not None and self._task_notifier.may_interrupt():
                source = self.tr("This came from {device}").format(
                    device=came_from or self.tr("another device")
                )
                asyncio.create_task(self._notify(task.title, "\n".join((*task.details, source))))
        return bool(settled)

    def _reminder_tags(self) -> list[str]:
        """The tasks with a notification on screen, oldest first. A device
        that asks to sync does not count: it must not push a reminder away."""
        return [tag for tag, _ in self._actionable if not tag.startswith(_SYNC_REQUEST_TAG)]

    async def _show_actionable(
        self,
        tag: str,
        title: str,
        body: str,
        actions: list[tuple[str, str]],
        on_action: Callable[[str], None],
    ) -> None:
        """Show a notification with buttons.

        It stays on screen until a button is pressed, its text is
        clicked ("open") or it is closed ("dismiss"): on a desktop without
        a notification history, a banner that leaves by itself takes its
        buttons with it.
        """

        def act(action: str) -> None:
            self._forget_actionable(tag)
            on_action(action)

        use_os_notification = _prefer_os_notification(
            notifier_available=self._notifier is not None,
            platform=sys.platform,
        )
        if use_os_notification:
            # A meeting has one too many for a notification server. Dismiss
            # gives way: the desktop's own close does the same.
            os_actions = actions[: self._OS_BUTTONS]
            try:
                from desktop_notifier import Button

                assert self._notifier is not None  # narrowed by use_os_notification guard
                identifier = await self._notifier.send(
                    title=title,
                    message=body,
                    buttons=[
                        Button(title=label, on_pressed=lambda a=action: act(a))
                        for action, label in os_actions
                    ],
                    on_clicked=lambda: act("open"),
                    on_dismissed=lambda: act("dismiss"),
                    # Not to leave by itself (the D-Bus "never expires").
                    timeout=0,
                )
                self._actionable.append((tag, identifier))
                return
            except Exception as exc:
                logger.log.debug("OS notification send failed; falling back to overlay: %s", exc)

        self._notification_manager.show(
            title,
            body,
            timeout_ms=0,
            actions=actions,
            on_action=act,
            on_click=lambda: act("open"),
            on_close=lambda: act("dismiss"),
            tag=tag,
        )
        self._actionable.append((tag, None))

    async def _withdraw_actionable(self, tag: str) -> None:
        """Take away the notification with buttons shown for ``tag``."""
        for kept_tag, identifier in list(self._actionable):
            if kept_tag != tag:
                continue
            self._forget_actionable(tag)
            if identifier is None:
                self._notification_manager.dismiss_tagged(tag)
            elif self._notifier is not None:
                try:
                    await self._notifier.clear(identifier)
                except Exception as exc:
                    logger.log.debug("Could not take a notification away: %s", exc)

    def _forget_actionable(self, tag: str) -> None:
        self._actionable = [(t, i) for t, i in self._actionable if t != tag]

    async def _notify_sync_request(self) -> None:
        """Show the first device that asked to sync and was not shown yet.

        One at a time: the next comes once this one is answered or closed.
        One that was closed waits in the Device Manager. None while the
        Device Manager is open, which shows them itself.
        """
        if self._device_manager is not None:
            return
        if self._showing_request or any(
            tag.startswith(_SYNC_REQUEST_TAG) for tag, _ in self._actionable
        ):
            return
        request = next(
            (r for r in self._approvals.waiting() if r.fingerprint not in self._requests_shown),
            None,
        )
        if request is None:
            return
        self._requests_shown.add(request.fingerprint)
        self._showing_request = True
        try:
            await self._show_actionable(
                _SYNC_REQUEST_TAG + request.fingerprint,
                self.tr("A device wants to sync"),
                self._approvals.describe(request.fingerprint, request.name, request.address),
                [("approve", self.tr("Approve")), ("block", self.tr("Block"))],
                lambda action: self._on_sync_request_action(action, request),
            )
        finally:
            self._showing_request = False

    def _on_sync_request_action(self, action: str, request: SyncRequest) -> None:
        """What the notice of a device that wants to sync does: "approve",
        "block", "open" or "dismiss"."""
        if self._shutting_down:
            return
        logger.log.info("Sync request action %s for %s", action, request.fingerprint)
        if all(r.fingerprint != request.fingerprint for r in self._approvals.waiting()):
            # Answered in the Device Manager while the notice was leaving.
            return
        if action == "approve":
            # The sync that follows says how it went, see _on_sync_wanted.
            self._approvals.approve(request.fingerprint, request.name, request.address)
        elif action == "block":
            self._approvals.block(request.fingerprint, request.name, request.address)
            self.status_bar_widget.show_message(self.tr("Device blocked"))
        else:
            asyncio.create_task(self._after_sync_request_notice(action == "open", request))

    async def _after_sync_request_notice(self, ask: bool, request: SyncRequest) -> None:
        """Ask in a window about the device of a notice that was clicked,
        then show the notice of the next device that waits."""
        if ask:
            self.showNormal() if self.isMinimized() else self.show()
            self.raise_()
            self.activateWindow()
            await self._approvals.ask(self, request.fingerprint, request.name, request.address)
        await self._notify_sync_request()

    def _on_device_answered(self, fingerprint: str) -> None:
        """A person decided about a device, here or in a dialog: its notice
        has nothing to ask any more."""
        self._requests_shown.discard(fingerprint)

        async def next_request() -> None:
            await self._withdraw_actionable(_SYNC_REQUEST_TAG + fingerprint)
            await self._notify_sync_request()

        if not self._shutting_down:
            asyncio.create_task(next_request())

    def _on_notification_action(self, action: str, target: ReminderTarget) -> None:
        """What a notification's button, a click on its text, or its
        closing does: every platform's notification comes here.

        ``action`` is "done", "snooze", "join", "open" or "dismiss". A
        task that is gone, done, or no longer the one the notification
        was about is left alone, with a line in the status bar.

        Done and Snooze act on the occurrence the notification is about:
        a daily task moves on at midnight, with that of the evening before
        still on the screen (#194, #198).
        """
        if self._shutting_down:
            return
        logger.log.info("Notification action %s for item %s", action, target.item_id)
        if action == "dismiss":
            return
        found = self._find_item_anywhere(target.item_id)
        if found is None:
            self.status_bar_widget.show_message(self.tr("That task no longer exists"))
            return
        todo_list, item = found
        if action == "open":
            self._open_item(todo_list, item)
        elif action == "join":
            link = detect_meeting_link(item.reminder)
            if link is None:
                self.status_bar_widget.show_message(self.tr("That task has no meeting link now"))
                return
            QDesktopServices.openUrl(QUrl(link.url))
        elif (standing := self._task_notifier.standing_of(target, item)) is Standing.DONE:
            self.status_bar_widget.show_message(self.tr("That task is already done"))
        elif action == "done":
            command: QUndoCommand | None
            if standing is Standing.UNDONE:
                from .commands import CompletePastOccurrenceCommand

                command = CompletePastOccurrenceCommand(
                    self, todo_list.id, item.id, target.occurrence
                )
            else:
                command = self._completion_command(todo_list, [item.id])
            if command is not None:
                self._undo_stack.push(command)
        elif action == "snooze":
            minutes = self._config.notifications.snooze_minutes
            self.status_bar_widget.show_message(
                self._task_notifier.snooze(target, todo_list, item, minutes)
            )

    def _find_item_anywhere(self, item_id: UUID) -> tuple[TodoList, TodoItem] | None:
        """The task and its list, in any list that is not deleted."""
        for todo_list in self._database.lists.values():
            if todo_list.deleted:
                continue
            item = todo_list.get_item(item_id)
            if item is not None and not item.deleted:
                return todo_list, item
        return None

    def _open_item(self, todo_list: TodoList, item: TodoItem) -> None:
        """Bring the window forward on the task: its list, the task
        selected in the list view, and the detail panel open on it."""
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()
        if self._database.active_list_id != todo_list.id:
            self.list_selector.set_current_list(todo_list.id)
        if self._view_stack.currentIndex() == 0:
            self.todo_table.select_item(item.id)
        if not self._detail_panel.isVisible():
            self._on_detail_btn_toggled(True)
            if hasattr(self, "_detail_btn"):
                self._detail_btn.setChecked(True)
        self._detail_panel.set_item(item, todo_list)

    def _check_lan_address(self) -> None:
        """Report a change of the machine's LAN address in the status bar."""
        from ..core.network import get_lan_ip as _get_current_ip

        current_ip = _get_current_ip()
        if current_ip and current_ip != self._last_known_ip:
            old_ip = self._last_known_ip
            self._last_known_ip = current_ip
            logger.log.info("Network address changed: %s → %s", old_ip, current_ip)
            self.status_bar_widget.show_message(self.tr(f"Network address changed to {current_ip}"))

    def _active_view_widget(self) -> TodoTableWidget | KanbanBoardWidget:
        """Return the currently visible view widget.

        Returns the table or board widget for action dispatching.
        Calendar view also supports the shared API but returns
        through the board/table interface for type compatibility.
        """
        from .widgets.calendar_view import CalendarViewWidget

        w = self._view_stack.currentWidget()
        if isinstance(w, KanbanBoardWidget):
            return w
        if isinstance(w, CalendarViewWidget):
            return w  # ty: ignore[invalid-explicit-return]
        return self.todo_table

    def _resolve_active_list_if_unset(self) -> None:
        """If no active list is set but non-deleted lists exist, resolve one.

        Preference order: the list named in config; failing that, the
        first non-deleted list in insertion order. Called from the
        initial database load and again from _refresh_ui so that lists
        arriving later via sync still get an active selection —
        without this, a fresh install whose saved preference references
        a list that only exists on a peer would render empty views
        until the user manually clicked a list.
        """
        if self._database.active_list_id is not None:
            return
        active_list_name = self._config.database.active_list
        if active_list_name:
            self._database.set_active_list_by_name(active_list_name)
        if self._database.active_list_id is None:
            first_active = next(self._database.active_lists(), None)
            if first_active is not None:
                self._database.active_list_id = first_active.id

    def _refresh_ui(self, *, background: bool = False) -> None:
        """Refresh all UI components.

        ``background`` marks a refresh that nothing done in the window
        asked for: the minute tick, a sync, a change from the web page.
        The list view puts such a refresh off while a name is being
        typed in it.
        """
        self._refreshing = True
        try:
            # Cover the case where sync populated the database after the
            # initial load failed to pick an active list.
            self._resolve_active_list_if_unset()

            # If active list was deleted (e.g. via sync), switch to another
            active = self._database.active_list
            if active and active.deleted:
                remaining = list(self._database.active_lists())
                if remaining:
                    self._database.set_active_list(remaining[0].id)
                    self._config.database.active_list = remaining[0].name
                else:
                    self._database.active_list_id = None
                    self._config.database.active_list = ""
                self._config_manager.save()

            self.list_selector.set_database(self._database)
            self.list_selector.set_unseen(self._unseen_changes)
            idx = self._view_stack.currentIndex()
            if idx == 0:
                self.todo_table.set_list(self._database.active_list, background=background)
            elif idx == 1:
                self.kanban_board.set_list(self._database.active_list)
            else:
                self.calendar_view.set_list(self._database.active_list)
            self._update_tags()
            self._update_status()
            self._update_detail_panel()
        finally:
            self._refreshing = False

    def _update_tags(self) -> None:
        """Update the tag filter combo with tags from the active list."""
        active_list = self._database.active_list
        tags: set[str] = set()
        if active_list:
            for item in active_list.active_items():
                tags.update(item.tags)
        self.search_filter.update_tags(sorted(tags))

    def _update_status(self) -> None:
        """Update the status bar."""
        active_list = self._database.active_list
        list_count = len(list(self._database.active_lists()))
        item_count = active_list.active_item_count() if active_list else 0
        completed = active_list.completed_count() if active_list else 0
        total_items = self._database.total_items()
        total_completed = self._database.total_completed()

        self.status_bar_widget.update_stats(
            list_count=list_count,
            item_count=item_count,
            completed_count=completed,
            total_items=total_items,
            total_completed=total_completed,
        )
        self._update_daily_goal()

        # Server status
        config = get_config()
        self.status_bar_widget.set_server_status(
            running=config.server.enabled,
            address=config.server.address,
            port=config.server.port,
        )

        # Pending sync count
        pending_count = self._offline_queue.get_pending_count()
        self.status_bar_widget.set_pending_sync_count(pending_count)

    # Action handlers

    def _collect_known_tags(self) -> list[str]:
        """Collect all unique tags from the active list for auto-completion."""
        tags: set[str] = set()
        if self._database.active_list:
            for item in self._database.active_list.active_items():
                tags.update(item.tags)
        return sorted(tags)

    def _on_add_todo(self) -> None:
        """Handle add to-do action."""
        if self._database.active_list is None:
            if not list(self._database.active_lists()):
                # Waited for: the dialog it announces opens once it is closed.
                QMessageBox.information(
                    self, self.tr("No List"), self.tr("You need to create a list first.")
                )
                self._on_add_list()
                return
            else:
                # Pick a list
                list_name, ok = dropdowns.choose_item(
                    self,
                    self.tr("Select List"),
                    self.tr("Select a list:"),
                    self._database.list_names(),
                )
                if not ok or not list_name:
                    return
                self._database.set_active_list_by_name(list_name)

        known_tags = self._collect_known_tags()
        # Pass the board-column list so the dialog's Column dropdown
        # is populated and the item's board_column is written directly
        # by the dialog (defaults to the first column when no explicit
        # selected_column is passed).
        active_list = self._database.active_list
        assert active_list is not None
        cols = list(active_list.board_columns)
        dialog = AddTodoDialog(
            self,
            known_tags=known_tags,
            columns=cols,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        item = dialog.get_item()
        if item is None or self._database.active_list is None:
            return

        # Fallback for the edge case where the dialog was constructed
        # without columns (shouldn't happen from this entry point, but
        # defensive) — first column wins.
        if not item.board_column and cols:
            item.board_column = cols[0]

        from .commands import AddItemCommand

        list_id = self._database.active_list.id
        # Child items from inline subtask syntax ("task: a, b, c"), added
        # with the item in one step.
        children = [
            TodoItem(
                reminder=sub_text,
                priority=item.priority,
                due_date=item.due_date,
                due_time=item.due_time,
                parent_id=item.id,
                board_column=item.board_column,
            )
            for sub_text in dialog.get_subtask_reminders()
        ]
        self._undo_stack.push(AddItemCommand(self, list_id, item, children))

    def _on_add_todo_at_cell(self, cell_date, hour: int) -> None:
        """Open AddTodoDialog with the calendar cell's date + hour pre-filled.

        Triggered by the calendar view's empty-cell click affordance:
        clicking an empty hour-grid cell launches the same Add-Todo flow
        as the toolbar action, but with the cell's date set as the default
        due date and the cell's hour set as the default due time. The
        smart input still wins if the user types a date/time in the
        reminder text — the cell context is a fallback for bare reminders.
        """
        from datetime import time as _time

        if self._database.active_list is None:
            # Same no-list guard as _on_add_todo. Defer to that handler
            # which prompts the user to create or pick a list before
            # falling through to the dialog.
            self._on_add_todo()
            return
        known_tags = self._collect_known_tags()
        active_list = self._database.active_list
        cols = list(active_list.board_columns)
        dialog = AddTodoDialog(
            self,
            known_tags=known_tags,
            columns=cols,
            default_due_date=cell_date,
            default_due_time=_time(hour, 0),
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        item = dialog.get_item()
        if item is None or self._database.active_list is None:
            return
        if not item.board_column and cols:
            item.board_column = cols[0]
        from .commands import AddItemCommand

        list_id = self._database.active_list.id
        children = [
            TodoItem(
                reminder=sub_text,
                priority=item.priority,
                due_date=item.due_date,
                due_time=item.due_time,
                parent_id=item.id,
                board_column=item.board_column,
            )
            for sub_text in dialog.get_subtask_reminders()
        ]
        self._undo_stack.push(AddItemCommand(self, list_id, item, children))

    def _on_add_subtask(self, parent_id: UUID | None = None) -> None:
        """Handle add subtask action."""
        active_list = self._database.active_list
        if active_list is None:
            return

        # If no parent_id given, use selected item
        if parent_id is None:
            selected = self._active_view_widget().get_selected_item_ids()
            if len(selected) != 1:
                return
            parent_id = selected[0]

        # Validate parent exists and is not itself a subtask
        parent = active_list.get_item(parent_id)
        if not parent or parent.parent_id is not None:
            return

        known_tags = self._collect_known_tags()
        item = AddTodoDialog.create_item(self, title=self.tr("Add Subtask"), known_tags=known_tags)
        if item is not None:
            item.parent_id = parent_id
            # Assign default board column (may get promoted to top-level later)
            if not item.board_column:
                cols = active_list.board_columns
                if cols:
                    item.board_column = cols[0]
            from .commands import AddItemCommand

            cmd = AddItemCommand(self, active_list.id, item)
            self._undo_stack.push(cmd)

    def _on_delete_todo(self) -> None:
        """Handle delete to-do action."""
        item_ids = self._active_view_widget().get_selected_item_ids()
        if not item_ids:
            messages.information(self, self.tr("Delete"), self.tr("No items selected."))
            return

        active_list = self._database.active_list
        if active_list is None:
            return

        # Stop focus timer if running on a deleted item
        if self._pomodoro.item_id in item_ids:
            self._on_stop_focus()

        from .commands import DeleteItemsCommand

        cmd = DeleteItemsCommand(self, active_list.id, item_ids)
        self._undo_stack.push(cmd)

    def _on_toggle_todo(self) -> None:
        """Handle toggle to-do action."""
        item_ids = self._active_view_widget().get_selected_item_ids()
        if not item_ids:
            return

        active_list = self._database.active_list
        if active_list is None:
            return

        command = self._completion_command(active_list, item_ids)
        if command is not None:
            self._undo_stack.push(command)

    def _completion_command(self, todo_list: TodoList, item_ids: list[UUID]) -> QUndoCommand | None:
        """The one undo step that ticks or unticks these tasks of
        ``todo_list``: a recurring task that is not done moves to its
        next occurrence. The task list's toggle and a notification's
        Done both go through here. None when none of the tasks is
        in the list."""
        active_list = todo_list
        commands = []

        # Split items into recurring (completing) and normal groups
        normal_states: list[tuple[UUID, bool]] = []
        recurring_commands = []

        for item_id in item_ids:
            item = active_list.get_item(item_id)
            if not item:
                continue
            # Use recurring path only for incomplete recurring items whose
            # recurrence hasn't already been exhausted.
            already_exhausted = (
                item.recurrence_end_count is not None
                and item.recurrence_count >= item.recurrence_end_count
            )
            if (
                item.is_recurring
                and not item.complete
                and not already_exhausted
                and item.due_date
                and item.recurrence_type
            ):
                from ..core.models import (
                    compute_next_due_date,
                    is_recurrence_ended,
                    recurrence_day_of,
                )
                from .commands import ToggleCompleteRecurringCommand

                next_due = compute_next_due_date(
                    item.due_date,
                    item.recurrence_type,
                    item.recurrence_interval,
                    recurrence_day_of(item),
                )
                ended = is_recurrence_ended(item, next_due)
                cmd = ToggleCompleteRecurringCommand(
                    self,
                    active_list.id,
                    item_id,
                    old_due_date=item.due_date,
                    new_due_date=None if ended else next_due,
                    old_count=item.recurrence_count,
                    recurrence_ended=ended,
                )
                recurring_commands.append(cmd)
            else:
                normal_states.append((item_id, item.complete))

        if normal_states:
            from .commands import ToggleCompleteCommand

            commands.append(ToggleCompleteCommand(self, active_list.id, normal_states))

        commands.extend(recurring_commands)
        if not commands:
            return None
        from .commands import CompletionCommand

        return CompletionCommand(self, todo_list.id, list(item_ids), commands)

    def _completion_snapshot(self, list_id: UUID, item_ids: list[UUID]) -> CompletionBefore:
        """Where the tasks are before a tick changes them: their rows in
        the list view and their columns on the board."""
        columns: dict[UUID, str] = {}
        todo_list = self._database.get_list(list_id)
        if todo_list is not None:
            for item_id in item_ids:
                item = todo_list.get_item(item_id)
                if item is not None:
                    columns[item_id] = item.board_column
        return CompletionBefore(rows=self.todo_table.rows_of(item_ids), columns=columns)

    def _report_completion(
        self,
        list_id: UUID,
        item_ids: list[UUID],
        before: CompletionBefore,
        *,
        undone: bool,
    ) -> None:
        """Say in the status bar which tasks a tick changed and where
        they went; after a tick or a redo, also how to undo it."""
        todo_list = self._database.get_list(list_id)
        if todo_list is None:
            return
        items = [todo_list.get_item(item_id) for item_id in item_ids]
        changed = [item for item in items if item is not None]
        if not changed:
            return
        line = fitted_line(
            [Ticked(item.reminder, item.complete) for item in changed],
            self._completion_place(todo_list, changed, before),
            "" if undone else undo_hint(self._undo_native),
            self.status_bar_widget.message_fits,
        )
        self.status_bar_widget.show_message(line, COMPLETION_MESSAGE_MS)

    def _report_past_completion(
        self, list_id: UUID, item_id: UUID, occurrence: datetime, *, undone: bool
    ) -> None:
        """Say in the status bar that an earlier time of a repeating task
        was completed, and which; when that is undone, that it is not."""
        todo_list = self._database.get_list(list_id)
        item = None if todo_list is None else todo_list.get_item(item_id)
        if item is None:
            return
        line = fitted_line(
            [Ticked(item.reminder, not undone)],
            self._task_notifier.time_phrase(occurrence),
            "" if undone else undo_hint(self._undo_native),
            self.status_bar_widget.message_fits,
        )
        self.status_bar_widget.show_message(line, COMPLETION_MESSAGE_MS)

    def _completion_place(
        self, todo_list: TodoList, items: list[TodoItem], before: CompletionBefore
    ) -> str:
        """Where ticked tasks went, as the window now shows them.

        The first that applies: a list other than the one shown; a
        status filter that hides every one of them; on the board, the
        column they all moved to; in the list view, the finished or the
        open tasks, when a row moved. Otherwise nothing is said.
        """
        active = self._database.active_list
        if active is None or active.id != todo_list.id:
            return in_list(todo_list.name)
        states = {item.complete for item in items}
        if len(states) != 1:
            return ""
        complete = states.pop()
        status = self.search_filter.get_filter().status
        if status == 1 and complete:
            return hidden_by_active_filter()
        if status == 2 and not complete:
            return hidden_by_completed_filter()
        shown = self._view_stack.currentWidget()
        if shown is self.kanban_board:
            columns = {item.board_column for item in items}
            moved = any(before.columns.get(item.id) != item.board_column for item in items)
            if moved and len(columns) == 1:
                return in_column(columns.pop())
            return ""
        if shown is self.todo_table:
            after = self.todo_table.rows_of([item.id for item in items])
            if any(
                item.id in before.rows
                and item.id in after
                and before.rows[item.id] != after[item.id]
                for item in items
            ):
                return to_finished_tasks() if complete else to_open_tasks()
        return ""

    def _on_add_list(self) -> None:
        """Handle add list action."""
        new_list = AddListDialog.create_list(self, self._database)
        if new_list is None:
            return

        from .commands import AddListCommand

        prev_active = self._database.active_list_id
        cmd = AddListCommand(self, new_list, prev_active)
        self._undo_stack.push(cmd)

    def _on_delete_list(self) -> None:
        """Handle delete list action."""
        active_list = self._database.active_list
        if active_list is None:
            return

        reply = QMessageBox.question(
            self,
            self.tr("Confirm Delete"),
            self.tr(f'Delete list "{active_list.name}" and all its items?'),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.Yes:
            from .commands import DeleteListCommand

            # Find another list to make active after deletion
            new_active_id: UUID | None = None
            for lst in self._database.active_lists():
                if lst.id != active_list.id:
                    new_active_id = lst.id
                    break

            cmd = DeleteListCommand(self, active_list.id, active_list.name, new_active_id)
            self._undo_stack.push(cmd)

    def _on_rename_list(self) -> None:
        """Handle rename list action."""
        active_list = self._database.active_list
        if active_list is None:
            return

        name, ok = QInputDialog.getText(
            self,
            self.tr("Rename List"),
            self.tr("Enter new name:"),
            text=active_list.name,
        )
        if not ok or not name.strip():
            return

        from .commands import RenameListCommand

        cmd = RenameListCommand(self, active_list.id, active_list.name, name.strip())
        self._undo_stack.push(cmd)

    def _on_toggle_private(self) -> None:
        """Handle toggle private action."""
        active_list = self._database.active_list
        if active_list is None:
            return

        from .commands import TogglePrivateCommand

        cmd = TogglePrivateCommand(self, active_list.id, active_list.private)
        self._undo_stack.push(cmd)

    def _on_list_sync_settings(self) -> None:
        """Handle list sync settings request."""
        active_list = self._database.active_list
        if active_list is None:
            return

        dialog = ListSyncSettingsDialog(
            self,
            todo_list=active_list,
            storage=self._storage,
        )

        if dialog.exec() == ListSyncSettingsDialog.DialogCode.Accepted:
            # Get potentially updated list (for private flag changes)
            updated_list = dialog.get_updated_list()
            if updated_list:
                # Update in database
                self._database.lists[updated_list.id] = updated_list
                self._save_database()
                self._refresh_ui()
                # Not a step of the undo stack, which tells them of the
                # others: the list may just have become private.
                if self._web_server is not None:
                    self._web_server.notify_clients()
                # Or it is shared now, or with more devices than before.
                self._auto_scheduler.notify_change()

                # Show status message
                if updated_list.private:
                    msg = self.tr(f'List "{updated_list.name}" is now private')
                else:
                    groups = self._storage.get_groups_for_list(updated_list.id)
                    if groups is None:
                        msg = self.tr(f'List "{updated_list.name}" syncs to all devices')
                    elif groups:
                        msg = self.tr(f'List "{updated_list.name}" syncs to selected groups')
                    else:
                        msg = self.tr(
                            f'List "{updated_list.name}" syncs to no device: no group is selected'
                        )
                self.status_bar_widget.show_message(msg, 3000)

    @pyqtSlot(object)
    def _on_list_changed(self, todo_list: TodoList | None) -> None:
        """Handle list selection change."""
        self._analytics.invalidate()
        # Keep every view in sync with the new list — updating only the
        # currently-visible view leaves the others rendering stale items
        # the next time the user flips to them, and the calendar view
        # never gets told at all under that pattern.
        self.todo_table.set_list(todo_list)
        self.kanban_board.set_list(todo_list)
        self.calendar_view.set_list(todo_list)

        # Clear unseen indicator for the list being viewed
        if todo_list:
            self._unseen_changes.discard(todo_list.id)
            self.list_selector.set_unseen(self._unseen_changes)

        # Update config
        if todo_list:
            self._config.database.active_list = todo_list.name
            self._config_manager.save()

        self._update_status()

    def _on_item_priority_changed(self, item_id: UUID, priority: int) -> None:
        """Handle item priority change."""
        if self._refreshing:
            return
        active_list = self._database.active_list
        if active_list:
            item = active_list.get_item(item_id)
            if item:
                from .commands import EditPriorityCommand

                cmd = EditPriorityCommand(self, active_list.id, item_id, item.priority, priority)
                self._undo_stack.push(cmd)

    def _on_item_reminder_changed(self, item_id: UUID, text: str) -> None:
        """Handle item reminder text change."""
        if self._refreshing:
            return
        active_list = self._database.active_list
        if active_list:
            item = active_list.get_item(item_id)
            if item:
                from .commands import EditReminderCommand

                cmd = EditReminderCommand(self, active_list.id, item_id, item.reminder, text)
                self._undo_stack.push(cmd)

    def _on_item_due_date_changed(self, item_id: UUID, due_date) -> None:
        """Handle item due date change."""
        if self._refreshing:
            return
        active_list = self._database.active_list
        if active_list:
            item = active_list.get_item(item_id)
            if item:
                from .commands import EditDueDateCommand

                cmd = EditDueDateCommand(
                    self,
                    active_list.id,
                    item_id,
                    item.due_date,
                    due_date,
                    old_due_time=item.due_time,
                )
                self._undo_stack.push(cmd)

    def _on_item_due_time_changed(self, item_id: UUID, due_time) -> None:
        """Handle item due time change."""
        if self._refreshing:
            return
        active_list = self._database.active_list
        if active_list:
            item = active_list.get_item(item_id)
            if item:
                from .commands import EditDueTimeCommand

                cmd = EditDueTimeCommand(self, active_list.id, item_id, item.due_time, due_time)
                self._undo_stack.push(cmd)

    def _on_item_due_time_end_changed(self, item_id: UUID, due_time_end) -> None:
        """Handle item due time end change."""
        if self._refreshing:
            return
        active_list = self._database.active_list
        if active_list:
            item = active_list.get_item(item_id)
            if item:
                from .commands import EditDueTimeEndCommand

                cmd = EditDueTimeEndCommand(
                    self, active_list.id, item_id, item.due_time_end, due_time_end
                )
                self._undo_stack.push(cmd)

    def _on_item_estimated_minutes_changed(self, item_id: UUID, estimated_minutes: int) -> None:
        """Handle item estimated_minutes change (calendar edge-drag-to-resize)."""
        if self._refreshing:
            return
        active_list = self._database.active_list
        if active_list:
            item = active_list.get_item(item_id)
            if item:
                from .commands import EditEstimatedMinutesCommand

                cmd = EditEstimatedMinutesCommand(
                    self,
                    active_list.id,
                    item_id,
                    item.estimated_minutes,
                    estimated_minutes,
                )
                self._undo_stack.push(cmd)

    def _on_date_and_time_dropped(self, item_id: UUID, due_date, due_time) -> None:
        """Handle task dropped with both date and time — single undo macro.

        The raw due_time from the calendar widget is the end of the
        dropped-into hour cell. A task carrying a pomodoro or stopwatch
        estimate would otherwise have its window origin computed at
        `due_time - estimate`, which can land before "now" on drops into
        the current or a past hour cell. The clamp below pushes due_time
        forward so the computed origin is never earlier than now, which
        matches the "no time travel" rule: a freshly scheduled task
        cannot appear as already-in-progress or already-overdue purely
        from a drop action.
        """
        if self._refreshing:
            return
        active_list = self._database.active_list
        if not active_list:
            return
        item = active_list.get_item(item_id)
        if not item:
            return

        due_time = self._clamp_drop_due_time_forward(item, due_date, due_time)

        from .commands import EditDueDateCommand, EditDueTimeCommand, SetFieldCommand

        self._undo_stack.beginMacro("Set due date and time")
        cmd_date = EditDueDateCommand(
            self, active_list.id, item_id, item.due_date, due_date, old_due_time=item.due_time
        )
        self._undo_stack.push(cmd_date)
        cmd_time = EditDueTimeCommand(self, active_list.id, item_id, item.due_time, due_time)
        self._undo_stack.push(cmd_time)
        if due_time is not None and item.due_time_block:
            # Dropped onto an hour: the task now has a chosen time, which
            # replaces its time block. A drop onto the All Day row passes
            # no time and moves the task to that day's block instead.
            self._undo_stack.push(
                SetFieldCommand(self, active_list.id, item_id, "due_time_block", None)
            )
        self._undo_stack.endMacro()

    def _clamp_drop_due_time_forward(self, item, due_date, due_time):
        """Thin wrapper delegating to the pure clamp_drop_due_time_forward
        in calendar_layout. The wall-clock read lives here so the layout
        layer can stay pure and the clamp logic can be tested with an
        injected ``now`` value for deterministic, tolerance-free
        assertions."""
        from datetime import datetime as _datetime

        from ..core.calendar_layout import clamp_drop_due_time_forward

        return clamp_drop_due_time_forward(
            item,
            due_date,
            due_time,
            now=_datetime.now(),
            default_work_minutes=self._config.pomodoro.work_duration,
        )

    def _on_edit_recurrence(self) -> None:
        """Handle edit recurrence action."""
        item_ids = self._active_view_widget().get_selected_item_ids()
        if len(item_ids) != 1:
            return
        active_list = self._database.active_list
        if active_list is None:
            return
        item = active_list.get_item(item_ids[0])
        if not item:
            return

        from .dialogs.edit_recurrence import EditRecurrenceDialog

        dialog = EditRecurrenceDialog(item, self)
        if dialog.exec() == dialog.DialogCode.Accepted:
            new_rec = dialog.get_recurrence()
            old_rec = (
                item.recurrence_type,
                item.recurrence_interval,
                item.recurrence_end_date,
                item.recurrence_end_count,
            )
            if new_rec != old_rec:
                from .commands import EditRecurrenceCommand

                cmd = EditRecurrenceCommand(self, active_list.id, item.id, old_rec, new_rec)
                self._undo_stack.push(cmd)

    def _on_edit_tags(self) -> None:
        """Handle edit tags action (from menu/shortcut)."""
        item_ids = self._active_view_widget().get_selected_item_ids()
        if len(item_ids) != 1:
            return
        self._on_edit_tags_for_item(item_ids[0])

    def _on_edit_tags_for_item(self, item_id: UUID) -> None:
        """Show tag editor for a specific item."""
        active_list = self._database.active_list
        if active_list is None:
            return
        item = active_list.get_item(item_id)
        if not item:
            return

        current_text = ", ".join(item.tags) if item.tags else ""
        text, ok = QInputDialog.getText(
            self,
            self.tr("Edit Tags"),
            self.tr("Tags (comma-separated, e.g. @work, @errands):"),
            text=current_text,
        )
        if not ok:
            return

        # Parse tags: split by comma, strip, deduplicate, prefix @ if missing
        new_tags: list[str] = []
        seen: set[str] = set()
        for raw in text.split(","):
            tag = raw.strip()
            if not tag:
                continue
            if not tag.startswith("@"):
                tag = f"@{tag}"
            if tag not in seen:
                new_tags.append(tag)
                seen.add(tag)

        if new_tags != item.tags:
            from .commands import EditTagsCommand

            cmd = EditTagsCommand(self, active_list.id, item.id, item.tags, new_tags)
            self._undo_stack.push(cmd)

    def _on_edit_due_date(self) -> None:
        """Handle edit due date action — single or multi-select."""
        item_ids = self._active_view_widget().get_selected_item_ids()
        if not item_ids:
            return
        active_list = self._database.active_list
        if active_list is None:
            return

        if len(item_ids) == 1:
            # Single item — use existing DueDatePickerDialog
            item = active_list.get_item(item_ids[0])
            if not item:
                return
            from .widgets.todo_table import DueDatePickerDialog

            dialog = DueDatePickerDialog(item.due_date, item.due_time, self)
            if dialog.exec() == dialog.DialogCode.Accepted:
                new_date = dialog.get_date()
                new_time = dialog.get_time()
                if new_date != item.due_date:
                    from .commands import EditDueDateCommand

                    cmd = EditDueDateCommand(
                        self, active_list.id, item.id, item.due_date, new_date, item.due_time
                    )
                    self._undo_stack.push(cmd)
                if new_time != item.due_time:
                    from .commands import EditDueTimeCommand

                    cmd = EditDueTimeCommand(self, active_list.id, item.id, item.due_time, new_time)
                    self._undo_stack.push(cmd)
        else:
            # Multiple items — use BatchDueDateDialog
            items = [active_list.get_item(iid) for iid in item_ids]
            valid_items = [i for i in items if i is not None]
            if not valid_items:
                return

            from .dialogs.batch_due_date import BatchDueDateDialog

            dialog = BatchDueDateDialog(valid_items, self)
            if dialog.exec() == dialog.DialogCode.Accepted:
                changes = dialog.get_changes()
                if not changes:
                    return
                from .commands import EditDueDateCommand, EditDueTimeCommand

                self._undo_stack.beginMacro("Edit due dates")
                for item_id, new_date, new_time in changes:
                    item = active_list.get_item(item_id)
                    if not item:
                        continue
                    if new_date != item.due_date:
                        cmd = EditDueDateCommand(
                            self, active_list.id, item.id, item.due_date, new_date, item.due_time
                        )
                        self._undo_stack.push(cmd)
                    if new_time != item.due_time:
                        cmd_t = EditDueTimeCommand(
                            self, active_list.id, item.id, item.due_time, new_time
                        )
                        self._undo_stack.push(cmd_t)
                self._undo_stack.endMacro()

    def _on_filter_changed(self, filter_state) -> None:
        """Handle filter state change."""
        self.todo_table.set_filter(filter_state)
        self.kanban_board.set_filter(filter_state)
        self.calendar_view.set_filter(filter_state)

    def _on_show_completed_requested(self) -> None:
        """Kanban 'All done!' empty state — flip the status filter
        to 'Completed' so the user's just-finished tasks come back
        into view."""
        self.search_filter.status_combo.setCurrentIndex(2)

    def _on_search_focus(self) -> None:
        """Handle Ctrl+F shortcut."""
        self.search_filter.focus_search()

    def _on_search_escape(self) -> None:
        """Handle Escape shortcut."""
        self.search_filter.handle_escape()

    def _on_switch_list_by_index(self, index: int) -> None:
        """Handle Ctrl+1..9 shortcut to switch list by position."""
        self.list_selector.set_current_by_index(index)

    def _on_shortcuts_help(self) -> None:
        """Handle F1 shortcut to show keyboard shortcuts help."""
        dialog = ShortcutsHelpDialog(self)
        dialog.exec()

    def _on_start_focus(self) -> None:
        """Start a focus timer on the selected item."""
        item_ids = self._active_view_widget().get_selected_item_ids()
        if not item_ids:
            self.status_bar_widget.show_message(self.tr("Select an item to start focus timer"))
            return
        self._start_focus_on_item(item_ids[0])

    def _on_context_menu_focus(self, item_id: object) -> None:
        """Handle 'Start Focus Session' from context menu."""
        from uuid import UUID as _UUID

        if isinstance(item_id, _UUID):
            self._start_focus_on_item(item_id)

    def _on_set_time_block(self, item_id: object) -> None:
        """Handle 'Set Time Block...' from context menu."""
        from uuid import UUID as _UUID

        if not isinstance(item_id, _UUID):
            return
        active_list = self._database.active_list
        if active_list is None:
            return
        item = active_list.get_item(item_id)
        if item is None:
            return

        blocks = [
            "None",
            "Early Morning",
            "Morning",
            "Late Morning",
            "Noon",
            "Early Afternoon",
            "Afternoon",
            "Late Afternoon",
            "Early Evening",
            "Evening",
            "Late Evening",
            "Night",
            "Late Night",
            "Midnight",
        ]
        block_ids = [
            "",
            "early_morning",
            "morning",
            "late_morning",
            "noon",
            "early_afternoon",
            "afternoon",
            "late_afternoon",
            "early_evening",
            "evening",
            "late_evening",
            "night",
            "late_night",
            "midnight",
        ]
        current_idx = 0
        if item.due_time_block and item.due_time_block in block_ids:
            current_idx = block_ids.index(item.due_time_block)

        choice, ok = dropdowns.choose_item(
            self,
            self.tr("Set Time Block"),
            self.tr("Time block:"),
            blocks,
            current_idx,
            False,
        )
        if ok:
            idx = blocks.index(choice)
            new_block = block_ids[idx] if block_ids[idx] else None
            if new_block != item.due_time_block:
                from .commands import SetFieldCommand

                block_cmd = SetFieldCommand(
                    self, active_list.id, item_id, "due_time_block", new_block
                )
                if new_block is not None and item.due_date is None:
                    # A block on an item with no date means the block's
                    # next occurrence; without a date the item would
                    # appear in no date-based view and get no reminder.
                    from datetime import date as _date
                    from datetime import datetime as _datetime

                    block_date = (
                        self._config_manager.config.time_blocks.next_occurrence(
                            new_block, _datetime.now()
                        )
                        or _date.today()
                    )
                    self._undo_stack.beginMacro("Set time block")
                    self._undo_stack.push(block_cmd)
                    self._undo_stack.push(
                        SetFieldCommand(self, active_list.id, item_id, "due_date", block_date)
                    )
                    self._undo_stack.endMacro()
                else:
                    self._undo_stack.push(block_cmd)

    def _on_set_event_date(self, item_id: object) -> None:
        """Handle 'Set Event Date...' from context menu."""
        from uuid import UUID as _UUID

        if not isinstance(item_id, _UUID):
            return
        active_list = self._database.active_list
        if active_list is None:
            return
        item = active_list.get_item(item_id)
        if item is None:
            return

        from datetime import date as _date

        from PyQt6.QtWidgets import QDateEdit as _QDateEdit

        dlg = QDialog(self)
        dlg.setWindowTitle(self.tr("Set Event Date"))
        lay = QVBoxLayout(dlg)
        date_edit = _QDateEdit()
        date_edit.setCalendarPopup(True)
        if item.event_date:
            date_edit.setDate(
                QDate(item.event_date.year, item.event_date.month, item.event_date.day)
            )
        else:
            date_edit.setDate(QDate.currentDate())
        lay.addWidget(date_edit)

        from PyQt6.QtWidgets import QDialogButtonBox as _QBB

        btn_box = _QBB(
            _QBB.StandardButton.Ok | _QBB.StandardButton.Cancel | _QBB.StandardButton.Reset
        )
        btn_box.accepted.connect(dlg.accept)
        btn_box.rejected.connect(dlg.reject)
        reset_btn = btn_box.button(_QBB.StandardButton.Reset)
        assert reset_btn is not None
        reset_btn.clicked.connect(lambda: dlg.done(2))
        lay.addWidget(btn_box)

        result = dlg.exec()
        if result == QDialog.DialogCode.Accepted:
            qd = date_edit.date()
            new_date = _date(qd.year(), qd.month(), qd.day())
            if new_date != item.event_date:
                from .commands import SetFieldCommand

                cmd = SetFieldCommand(self, active_list.id, item_id, "event_date", new_date)
                self._undo_stack.push(cmd)
        elif result == 2 and item.event_date is not None:
            from .commands import SetFieldCommand

            cmd = SetFieldCommand(self, active_list.id, item_id, "event_date", None)
            self._undo_stack.push(cmd)

    def _is_any_timer_active(self) -> bool:
        """Check if either pomodoro or stopwatch is active."""
        from .widgets.pomodoro import TimerState
        from .widgets.stopwatch import StopwatchState

        return (
            self._pomodoro.state != TimerState.IDLE or self._stopwatch.state != StopwatchState.IDLE
        )

    def _get_active_timer_name(self) -> str:
        """Get human-readable name of the active timer, or empty string."""
        from .widgets.pomodoro import TimerState
        from .widgets.stopwatch import StopwatchState

        if self._pomodoro.state != TimerState.IDLE:
            return self._pomodoro.item_name or self.tr("another item")
        if self._stopwatch.state != StopwatchState.IDLE:
            return self._stopwatch.item_name or self.tr("another item")
        return ""

    def _stop_all_timers(self) -> None:
        """Stop both pomodoro and stopwatch timers."""
        from .widgets.pomodoro import TimerState
        from .widgets.stopwatch import StopwatchState

        if self._pomodoro.state != TimerState.IDLE:
            self._pomodoro.stop()
        if self._stopwatch.state != StopwatchState.IDLE:
            self._stopwatch.stop()

    def _prompt_stop_active_timer(self, new_mode: str) -> bool:
        """Prompt user to stop active timer. Returns True if OK to proceed."""
        active_name = self._get_active_timer_name()
        if not active_name:
            return True
        result = QMessageBox.question(
            self,
            self.tr("Timer Active"),
            self.tr(f'A session is active on "{active_name}".\nStop it and start {new_mode}?'),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if result != QMessageBox.StandardButton.Yes:
            return False
        self._stop_all_timers()
        self._pomodoro_display_timer.stop()
        self.status_bar_widget.update_pomodoro_display("idle")
        self.kanban_board.set_focus_session_item(None)
        if self._focus_timer_dialog is not None:
            self._focus_timer_dialog.hide()
        return True

    def _start_focus_on_item(self, item_id: UUID) -> None:
        """Start a focus timer on the given item, prompting if one is already active."""
        from .widgets.pomodoro import TimerState

        active_list = self._database.active_list
        if active_list is None:
            return
        item = active_list.get_item(item_id)
        if item is None:
            return

        # If any timer is running on a different item, prompt
        if (
            self._is_any_timer_active()
            and (self._pomodoro.item_id != item_id or self._pomodoro.state == TimerState.IDLE)
            and not self._prompt_stop_active_timer(self.tr("a focus session"))
        ):
            return

        self._pomodoro.start(
            item.id,
            item.reminder,
            work_duration=item.work_duration,
            break_duration=item.break_duration,
            long_break_duration=item.long_break_duration,
            pomodoro_count=item.pomodoro_count,
        )
        self._pomodoro_display_timer.start()
        self.kanban_board.set_focus_session_item(item.id)

    def _on_pause_focus(self) -> None:
        """Toggle pause/resume on whichever timer is active."""
        from .widgets.pomodoro import TimerState
        from .widgets.stopwatch import StopwatchState

        # Check pomodoro first
        pom_state = self._pomodoro.state
        if pom_state in (TimerState.WORKING, TimerState.BREAK):
            self._pomodoro.pause()
            return
        if pom_state == TimerState.PAUSED:
            self._pomodoro.resume()
            return

        # Check stopwatch
        sw_state = self._stopwatch.state
        if sw_state == StopwatchState.RUNNING:
            self._stopwatch.pause()
        elif sw_state == StopwatchState.PAUSED:
            self._stopwatch.resume()

    def _on_stop_focus(self) -> None:
        """Stop whichever timer is active."""
        from .widgets.pomodoro import TimerState
        from .widgets.stopwatch import StopwatchState

        if self._pomodoro.state != TimerState.IDLE:
            self._pomodoro.stop()
        if self._stopwatch.state != StopwatchState.IDLE:
            self._stopwatch.stop()
        self._pomodoro_display_timer.stop()
        self.status_bar_widget.update_pomodoro_display("idle")
        self.kanban_board.set_focus_session_item(None)
        if hasattr(self, "calendar_view"):
            self.calendar_view.set_active_session(None)
        if self._focus_timer_dialog is not None:
            self._focus_timer_dialog.hide()

    def _on_pomodoro_session_completed(
        self, item_id: object, seconds: int, start_iso: str = ""
    ) -> None:
        """Handle completed focus session — add time to item and record session."""
        from uuid import UUID as _UUID

        if not isinstance(item_id, _UUID):
            return
        active_list = self._database.active_list
        if active_list is None:
            return
        item = active_list.get_item(item_id)
        if item is None:
            return
        from .commands import EditTimeSpentCommand

        # Record focus session FIRST (invalidates analytics cache before UI refresh)
        self._record_focus_session(
            item_id, active_list.id, start_iso, seconds, completed=True, session_type="work"
        )

        cmd = EditTimeSpentCommand(
            self, active_list.id, item_id, item.time_spent, seconds, item.pomodoro_count
        )
        self._undo_stack.push(cmd)

        self._update_daily_goal()
        self._update_focus_item_progress()
        self._update_pomodoro_display()  # Refresh session counter immediately
        self._check_milestones()

        from .widgets.pomodoro import PomodoroWidget

        spent_str = PomodoroWidget.format_time_spent(item.time_spent)
        sessions = item.pomodoro_count
        self.status_bar_widget.show_message(
            self.tr(f"Focus session complete! Total: {spent_str} ({sessions} sessions)")
        )

        # Auto-complete recurring tasks when pomodoro estimate is met
        if (
            item.estimated_pomodoros > 0
            and item.pomodoro_count >= item.estimated_pomodoros
            and not item.complete
        ):
            if item.is_recurring and item.due_date and item.recurrence_type:
                already_exhausted = (
                    item.recurrence_end_count is not None
                    and item.recurrence_count >= item.recurrence_end_count
                )
                if not already_exhausted:
                    from ..core.models import (
                        compute_next_due_date,
                        is_recurrence_ended,
                        recurrence_day_of,
                    )
                    from .commands import ToggleCompleteRecurringCommand

                    next_due = compute_next_due_date(
                        item.due_date,
                        item.recurrence_type,
                        item.recurrence_interval,
                        recurrence_day_of(item),
                    )
                    ended = is_recurrence_ended(item, next_due)
                    cmd = ToggleCompleteRecurringCommand(
                        self,
                        active_list.id,
                        item_id,
                        old_due_date=item.due_date,
                        new_due_date=None if ended else next_due,
                        old_count=item.recurrence_count,
                        recurrence_ended=ended,
                    )
                    self._undo_stack.push(cmd)
                    self.status_bar_widget.show_message(
                        self.tr("Recurring task completed \u2014 next occurrence scheduled"), 3000
                    )
            else:
                self.status_bar_widget.show_message(
                    self.tr(
                        "This task has reached its estimate \u2014 consider breaking it into subtasks"
                    ),
                    5000,
                )

    def _on_pomodoro_state_changed(self, state: str) -> None:
        """Handle focus timer state transition."""
        if state == "idle":
            self._pomodoro_display_timer.stop()
            self.status_bar_widget.update_pomodoro_display("idle")
            if self._focus_timer_dialog is not None:
                self._focus_timer_dialog.hide()
        else:
            if not self._pomodoro_display_timer.isActive():
                self._pomodoro_display_timer.start()
            self._update_pomodoro_display()

        # System notifications and sound for state transitions
        if state == "break":
            self._sound_player.play("work-complete")
            asyncio.create_task(
                self._notify(self.tr("Focus Session Complete"), self.tr("Time for a break!"))
            )
        elif state == "working" and self._pomodoro.session_count > 0:
            self._sound_player.play("break-complete")
            asyncio.create_task(
                self._notify(self.tr("Break Over"), self.tr("Ready for the next session?"))
            )

    def _on_pomodoro_break_completed(
        self, item_id: object, seconds: int, start_iso: str = ""
    ) -> None:
        """Handle completed break session — record it."""
        from uuid import UUID as _UUID

        if not isinstance(item_id, _UUID):
            return
        active_list = self._database.active_list
        if active_list is None:
            return
        self._record_focus_session(
            item_id, active_list.id, start_iso, seconds, completed=True, session_type="break"
        )

    def _on_pomodoro_stopped(
        self, item_id: object, elapsed: int, start_iso: str, session_type: str
    ) -> None:
        """Handle interrupted session — record if elapsed > 60s."""
        from uuid import UUID as _UUID

        if not isinstance(item_id, _UUID):
            return
        if elapsed < 60:
            return  # Skip accidental starts
        active_list = self._database.active_list
        if active_list is None:
            return
        self._record_focus_session(
            item_id, active_list.id, start_iso, elapsed, completed=False, session_type=session_type
        )

    # --- Stopwatch handlers ---

    def _on_start_stopwatch(self) -> None:
        """Start a stopwatch on the selected item."""
        item_ids = self._active_view_widget().get_selected_item_ids()
        if not item_ids:
            self.status_bar_widget.show_message(self.tr("Select an item to start stopwatch"))
            return
        self._start_stopwatch_on_item(item_ids[0])

    def _start_stopwatch_on_item(self, item_id: UUID) -> None:
        """Start stopwatch on the given item, prompting if another timer is active."""
        active_list = self._database.active_list
        if active_list is None:
            return
        item = active_list.get_item(item_id)
        if item is None:
            return

        if self._is_any_timer_active() and not self._prompt_stop_active_timer(
            self.tr("stopwatch tracking")
        ):
            return

        self._stopwatch.start(item.id, item.reminder)
        self._pomodoro_display_timer.start()
        self.kanban_board.set_focus_session_item(item.id)

    def _on_stopwatch_completed(self, item_id: object, seconds: int, start_iso: str = "") -> None:
        """Handle completed stopwatch session — add time without incrementing pomodoro count."""
        from uuid import UUID as _UUID

        if not isinstance(item_id, _UUID):
            return
        active_list = self._database.active_list
        if active_list is None:
            return
        item = active_list.get_item(item_id)
        if item is None:
            return
        from .commands import EditTimeSpentCommand

        # Record focus session FIRST (invalidates analytics cache before UI refresh)
        self._record_focus_session(
            item_id, active_list.id, start_iso, seconds, completed=True, session_type="stopwatch"
        )

        cmd = EditTimeSpentCommand(
            self,
            active_list.id,
            item_id,
            item.time_spent,
            seconds,
            item.pomodoro_count,
            increment_pomodoro=False,
        )
        self._undo_stack.push(cmd)

        from .widgets.stopwatch import StopwatchWidget

        spent_str = StopwatchWidget.format_time_spent(item.time_spent)
        elapsed_str = StopwatchWidget.format_elapsed(seconds)
        self.status_bar_widget.show_message(
            self.tr(f"Tracked {elapsed_str} \u2014 Total: {spent_str}")
        )

        # Refresh the floating dialog's stopwatch stats so the new
        # session lands in the "Today's Tracking" dropdown and the
        # daily total / streak / item-total labels stay current.
        self._update_focus_timer_stopwatch_data()

    def _on_stopwatch_stopped(
        self, item_id: object, elapsed: int, start_iso: str, session_type: str
    ) -> None:
        """Handle stopwatch stopped below minimum_session threshold."""
        from uuid import UUID as _UUID

        if not isinstance(item_id, _UUID):
            return
        min_s = self._config.stopwatch.minimum_session
        if elapsed < min_s:
            if elapsed > 0:
                self.status_bar_widget.show_message(
                    self.tr(
                        f"Session too short ({elapsed}s < {min_s}s minimum) \u2014 not recorded"
                    )
                )
            return
        active_list = self._database.active_list
        if active_list is None:
            return
        self._record_focus_session(
            item_id, active_list.id, start_iso, elapsed, completed=False, session_type="stopwatch"
        )

    def _on_stopwatch_state_changed(self, state: str) -> None:
        """Handle stopwatch state transition."""
        if state == "idle":
            self._pomodoro_display_timer.stop()
            self.status_bar_widget.update_pomodoro_display("idle")
            self.kanban_board.set_focus_session_item(None)
            if self._focus_timer_dialog is not None:
                self._focus_timer_dialog.hide()
            self._idle_watch.stop()
        elif state == "stopwatch_running":
            if not self._pomodoro_display_timer.isActive():
                self._pomodoro_display_timer.start()
            self._update_pomodoro_display()
            self._idle_watch.start()
        elif state == "stopwatch_paused":
            if not self._pomodoro_display_timer.isActive():
                self._pomodoro_display_timer.start()
            self._update_pomodoro_display()
            self._idle_watch.stop()

    def _on_idle_timeout(self) -> None:
        """Auto-pause stopwatch after idle timeout."""
        from .widgets.stopwatch import StopwatchState

        if self._stopwatch.state == StopwatchState.RUNNING:
            self._stopwatch.pause()
            timeout_mins = self._config.stopwatch.idle_timeout
            self.status_bar_widget.show_message(
                self.tr(f"Stopwatch paused \u2014 no activity for {timeout_mins}m")
            )
            asyncio.create_task(
                self._notify(
                    self.tr("Stopwatch Paused"),
                    self.tr(f"No activity detected for {timeout_mins} minutes"),
                )
            )

    def _record_focus_session(
        self,
        item_id: UUID,
        list_id: UUID,
        start_iso: str,
        duration_seconds: int,
        completed: bool,
        session_type: str,
    ) -> None:
        """Create and persist a focus session record."""
        from datetime import date, datetime

        from ..core.models import FocusSession

        session = FocusSession(
            item_id=item_id,
            list_id=list_id,
            start_time=start_iso,
            end_time=datetime.now().isoformat(),
            duration_seconds=duration_seconds,
            completed=completed,
            session_type=session_type,
            date=date.today().isoformat(),
        )
        self._database.focus_sessions.append(session)
        import contextlib

        with contextlib.suppress(Exception):
            self._storage.save_focus_session(session)
        # A sync takes the sessions along, and this is no undo step.
        self._auto_scheduler.notify_change()

        # Invalidate analytics cache
        self._analytics.invalidate()

        # Update floating dialog if visible
        self._update_focus_timer_sessions()

    def _update_focus_timer_sessions(self) -> None:
        """Push today's sessions to the floating timer dialog."""
        if self._focus_timer_dialog is None or not self._focus_timer_dialog.isVisible():
            return
        from datetime import date

        today = date.today().isoformat()
        sessions = [
            {
                "start_time": s.start_time,
                "end_time": s.end_time,
                "duration_seconds": s.duration_seconds,
                "completed": s.completed,
                "session_type": s.session_type,
            }
            for s in self._database.focus_sessions
            if s.date == today and s.session_type == "work"
        ]
        self._focus_timer_dialog.update_sessions(sessions)

    def _lookup_item_name(self, item_id: UUID) -> str:
        """Find an item's reminder text across every list in the database.

        Stopwatch sessions reference an item by id only; the dialog
        wants the item name on each row. The item may live on any
        list, so iterate all of them rather than just the active list.
        Returns empty string if the item no longer exists (deleted).
        """
        for lst in self._database.lists.values():
            item = lst.get_item(item_id)
            if item is not None:
                return item.reminder
        return ""

    def _get_stopwatch_today_sessions(self) -> list[dict[str, Any]]:
        """Return today's stopwatch sessions in chronological order,
        each enriched with the item name for display in the dialog."""
        from datetime import date as _date

        today = _date.today().isoformat()
        sessions: list[dict[str, Any]] = []
        for s in self._database.focus_sessions:
            if s.date != today or s.session_type != "stopwatch":
                continue
            sessions.append(
                {
                    "start_time": s.start_time,
                    "end_time": s.end_time,
                    "duration_seconds": s.duration_seconds,
                    "completed": s.completed,
                    "session_type": s.session_type,
                    "item_name": self._lookup_item_name(s.item_id),
                }
            )
        sessions.sort(key=lambda x: x["start_time"])
        return sessions

    def _get_stopwatch_item_total(self, item_id: UUID) -> int:
        """Sum stopwatch duration across all sessions for one item."""
        return sum(
            s.duration_seconds
            for s in self._database.focus_sessions
            if s.item_id == item_id and s.session_type == "stopwatch"
        )

    def _get_stopwatch_daily_total(self) -> int:
        """Sum stopwatch duration across every session recorded today."""
        from datetime import date as _date

        today = _date.today().isoformat()
        return sum(
            s.duration_seconds
            for s in self._database.focus_sessions
            if s.date == today and s.session_type == "stopwatch"
        )

    def _get_stopwatch_streak(self) -> int:
        """Consecutive days, counting back from today, with at least
        one stopwatch session. Today counts toward the streak even if
        the user hasn't tracked yet — the streak is "I tracked on day
        N and day N-1 …", not gated on "I tracked since the streak
        was last extended."""
        from datetime import date as _date
        from datetime import timedelta as _timedelta

        days_with_stopwatch: set[str] = {
            s.date for s in self._database.focus_sessions if s.session_type == "stopwatch"
        }
        if not days_with_stopwatch:
            return 0
        streak = 0
        d = _date.today()
        while d.isoformat() in days_with_stopwatch:
            streak += 1
            d -= _timedelta(days=1)
        return streak

    def _update_focus_timer_stopwatch_data(self) -> None:
        """Push stopwatch-specific stats and session history to the
        floating timer dialog. Called when the dialog is shown in
        stopwatch mode and after each completed stopwatch session."""
        if self._focus_timer_dialog is None or not self._focus_timer_dialog.isVisible():
            return
        item_id = self._stopwatch.item_id
        item_total = self._get_stopwatch_item_total(item_id) if item_id is not None else 0
        self._focus_timer_dialog.update_stopwatch_item_total(item_total)
        self._focus_timer_dialog.update_stopwatch_daily_total(self._get_stopwatch_daily_total())
        self._focus_timer_dialog.update_stopwatch_streak(self._get_stopwatch_streak())
        self._focus_timer_dialog.update_stopwatch_sessions(self._get_stopwatch_today_sessions())

    def _get_today_session_count(self) -> int:
        """Count today's completed work/stopwatch sessions via analytics."""
        from datetime import date
        from typing import cast

        today = date.today().isoformat()
        df = self._analytics.sessions(start_date=today, end_date=today)
        work_sw = df[df["session_type"] != "break"]
        return int(cast(float, work_sw["completed"].sum())) if not work_sw.empty else 0

    def _update_daily_goal(self) -> None:
        """Update daily goal display in status bar and floating dialog."""
        goal = self._config.pomodoro.daily_goal
        completed = self._get_today_session_count() if goal > 0 else 0
        self.status_bar_widget.update_daily_goal(completed, goal)
        if self._focus_timer_dialog is not None:
            self._focus_timer_dialog.update_daily_goal(completed, goal)
            streak = self._analytics.streak(goal if goal > 0 else 1)
            self._focus_timer_dialog.update_streak(streak)
            score = self._analytics.focus_score(goal)
            self._focus_timer_dialog.update_focus_score(score)

    def _check_milestones(self) -> None:
        """Check for and celebrate focus session milestones."""
        if not self._config.pomodoro.milestone_notifications:
            return

        today_count = self._get_today_session_count()
        goal = self._config.pomodoro.daily_goal

        # First session of the day
        if today_count == 1:
            self._notify_milestone(
                self.tr("Good start!"), self.tr("First focus session of the day")
            )
            return

        # Daily goal reached
        if goal > 0 and today_count == goal:
            self._notify_milestone(
                self.tr("Goal achieved!"), self.tr(f"Completed {goal} sessions today")
            )
            return

        # Lifetime milestones
        from typing import cast

        lifetime_df = self._analytics.sessions(session_type="work")
        lifetime = int(cast(float, lifetime_df["completed"].sum())) if not lifetime_df.empty else 0
        milestones = {10, 25, 50, 100, 250, 500, 1000}
        if lifetime in milestones:
            self._notify_milestone(
                self.tr(f"Milestone: {lifetime}!"), self.tr(f"{lifetime} lifetime focus sessions")
            )
            return

        # Streak record
        streak = self._analytics.streak(goal if goal > 0 else 1)
        if streak > self._best_streak:
            self._best_streak = streak
            if streak >= 3:
                self._notify_milestone(
                    self.tr(f"{streak}-day streak!"), self.tr("New personal best")
                )

    async def _notify(self, title: str, body: str, *, timeout: int = 5) -> None:
        """Deliver a notification through exactly one channel per platform.

        Linux and Windows route through ``desktop-notifier`` to the OS
        native notification system (libnotify, WinRT toast). Native paths
        handle long text gracefully (KDE scrolls overflow, Windows toasts
        truncate readably), match platform conventions, and respect the
        user's notification preferences and Do Not Disturb state.

        macOS routes through the in-app overlay. The OS path on an
        ad-hoc-signed app bundle (no paid Apple Developer ID) fires
        notifications successfully but the system substitutes a generic
        placeholder banner that omits the title and body — the overlay
        is the better UX in that configuration. See
        ``project-macos-notifications-text.md`` for the bundle-identity
        wall this works around.

        If the OS path fails at runtime (desktop-notifier missing, daemon
        not reachable, dispatch raises), fall back to the overlay so the
        user still sees the notification.

        Fire-and-forget from sync Qt slots via ``asyncio.create_task(...)``.
        """
        use_os_notification = _prefer_os_notification(
            notifier_available=self._notifier is not None,
            platform=sys.platform,
        )

        if use_os_notification:
            try:
                assert self._notifier is not None  # narrowed by use_os_notification guard
                await self._notifier.send(title=title, message=body, timeout=timeout)
                return
            except Exception as exc:
                logger.log.debug("OS notification send failed; falling back to overlay: %s", exc)

        self._notification_manager.show(title, body, timeout_ms=timeout * 1000)

    async def _request_notification_permission(self) -> None:
        """Request OS permission to deliver notifications.

        Idempotent on macOS — the system caches grant/deny and won't re-prompt.
        On Linux and Windows this is a no-op or always-granted.

        A False return covers several distinct situations: the user declined
        the prompt, the user revoked permission in System Settings, OR (most
        commonly on macOS from source runs) the bundle identity at the call
        site is the unsigned Python framework rather than the app bundle,
        and the OS refuses to prompt at all. The log line phrasing avoids
        implying user action since the user may have done nothing.
        """
        if self._notifier is None:
            return
        try:
            granted = await self._notifier.request_authorisation()
            if not granted:
                logger.log.info(
                    "OS notification permission not granted (declined, revoked, "
                    "or unavailable for the current bundle identity)"
                )
        except Exception as exc:
            logger.log.debug("Notification authorization request failed: %s", exc)

    def _notify_milestone(self, title: str, message: str) -> None:
        """Show a milestone notification via system tray and status bar toast."""
        asyncio.create_task(self._notify(title, message))
        self.status_bar_widget.show_message(f"{title} {message}")

    def _get_focused_item_stats(self) -> tuple[int, int]:
        """Get the focused item's (pomodoro_count, estimated_pomodoros)."""
        item_id = self._pomodoro.item_id
        if item_id is None:
            return 0, 0
        for todo_list in self._database.lists.values():
            item = todo_list.get_item(item_id)
            if item is not None:
                return item.pomodoro_count, item.estimated_pomodoros
        return 0, 0

    def _get_focused_item_estimated_minutes(self) -> int:
        """Get the focused item's estimated_minutes for stopwatch display."""
        item_id = self._stopwatch.item_id
        if item_id is None:
            return 0
        for todo_list in self._database.lists.values():
            item = todo_list.get_item(item_id)
            if item is not None:
                return item.estimated_minutes
        return 0

    def _update_focus_item_progress(self) -> None:
        """Push the focused item's pomodoro stats to the floating dialog."""
        if self._focus_timer_dialog is None:
            return
        count, estimated = self._get_focused_item_stats()
        self._focus_timer_dialog.update_item_progress(count, estimated)

    def _update_pomodoro_display(self) -> None:
        """Update status bar and floating dialog with current timer state."""
        from .widgets.pomodoro import TimerState
        from .widgets.stopwatch import StopwatchState, StopwatchWidget

        # Called each second while the stopwatch runs.
        self._idle_watch.include_new_windows()

        # Pseudo-real-time timeline update
        if hasattr(self, "calendar_view"):
            if self._stopwatch.state != StopwatchState.IDLE and self._stopwatch.item_id:
                self.calendar_view.set_active_session(
                    self._stopwatch.item_id, self._stopwatch.elapsed_seconds, "stopwatch"
                )
            elif self._pomodoro.state != TimerState.IDLE and self._pomodoro.item_id:
                elapsed = self._pomodoro_total_duration() - self._pomodoro.remaining_seconds
                self.calendar_view.set_active_session(
                    self._pomodoro.item_id, max(0, elapsed), "work"
                )
            else:
                self.calendar_view.set_active_session(None)

        # Check if stopwatch is active
        if self._stopwatch.state != StopwatchState.IDLE:
            sw_state = self._stopwatch.state.value
            time_str = StopwatchWidget.format_elapsed(self._stopwatch.elapsed_seconds)
            self.status_bar_widget.update_pomodoro_display(sw_state, time_str)

            if self._focus_timer_dialog is not None and self._focus_timer_dialog.isVisible():
                estimated_min = self._get_focused_item_estimated_minutes()
                self._focus_timer_dialog.update_stopwatch_display(
                    sw_state,
                    self._stopwatch.elapsed_seconds,
                    self._stopwatch.item_name,
                    estimated_minutes=estimated_min,
                )
            return

        # Pomodoro display
        if self._pomodoro.state == TimerState.IDLE:
            return
        from .widgets.pomodoro import PomodoroWidget

        state = self._pomodoro.state.value
        time_str = PomodoroWidget.format_time(self._pomodoro.remaining_seconds)
        self.status_bar_widget.update_pomodoro_display(state, time_str)

        if self._focus_timer_dialog is not None and self._focus_timer_dialog.isVisible():
            count, estimated = self._get_focused_item_stats()
            self._focus_timer_dialog.update_display(
                state,
                self._pomodoro.remaining_seconds,
                self._pomodoro.item_name,
                self._pomodoro.session_count,
                self._pomodoro.sessions_before_long_break,
                self._pomodoro_total_duration(),
                item_pomodoro_count=count,
                item_estimated=estimated,
            )

    def _pomodoro_total_duration(self) -> int:
        """Get the total duration in seconds for the current pomodoro phase."""
        from .widgets.pomodoro import TimerState

        state = self._pomodoro.state
        if state in (TimerState.WORKING, TimerState.PAUSED):
            return self._pomodoro.effective_work_duration * 60
        if state == TimerState.BREAK:
            sc = self._pomodoro.session_count
            if sc > 0 and sc % self._pomodoro.sessions_before_long_break == 0:
                return self._pomodoro.effective_long_break_duration * 60
            return self._pomodoro.effective_break_duration * 60
        return 0

    def _show_focus_timer_dialog(self) -> None:
        """Show the floating focus timer window."""
        from .dialogs.focus_timer import FocusTimerDialog
        from .widgets.stopwatch import StopwatchState

        if not self._is_any_timer_active():
            self.status_bar_widget.show_message(self.tr("No focus session active"))
            return

        if self._focus_timer_dialog is None:
            self._focus_timer_dialog = FocusTimerDialog(self)
            self._focus_timer_dialog.pause_requested.connect(self._on_pause_focus)
            self._focus_timer_dialog.stop_requested.connect(self._on_stop_focus)
            self._focus_timer_dialog.skip_break_requested.connect(self._on_skip_break)

        # Set mode and populate based on active timer
        if self._stopwatch.state != StopwatchState.IDLE:
            self._focus_timer_dialog.set_mode("stopwatch")
            estimated_min = self._get_focused_item_estimated_minutes()
            self._focus_timer_dialog.update_stopwatch_display(
                self._stopwatch.state.value,
                self._stopwatch.elapsed_seconds,
                self._stopwatch.item_name,
                estimated_minutes=estimated_min,
            )
            # Populate the stopwatch-only stats / today-tracking dropdown
            # so the dialog shows real data the moment it opens, not on
            # the next tick.
            self._update_focus_timer_stopwatch_data()
        else:
            self._focus_timer_dialog.set_mode("pomodoro")
            count, estimated = self._get_focused_item_stats()
            self._focus_timer_dialog.update_display(
                self._pomodoro.state.value,
                self._pomodoro.remaining_seconds,
                self._pomodoro.item_name,
                self._pomodoro.session_count,
                self._pomodoro.sessions_before_long_break,
                self._pomodoro_total_duration(),
                item_pomodoro_count=count,
                item_estimated=estimated,
            )
        self._focus_timer_dialog.show()
        self._focus_timer_dialog.raise_()
        self._focus_timer_dialog.activateWindow()
        # Must be called after show() — the visibility guard skips updates on hidden dialogs
        self._update_focus_timer_sessions()
        self._update_focus_item_progress()
        self._update_daily_goal()

    def _on_skip_break(self) -> None:
        """Skip the current break and start the next work session."""
        from .widgets.pomodoro import TimerState

        if self._pomodoro.state == TimerState.BREAK:
            self._pomodoro._start_work_session()

    def _populate_sync_group_menu(self) -> None:
        """Populate the sync group submenu with available groups."""
        if self.sync_group_menu is None:
            return

        self.sync_group_menu.clear()

        groups = self._storage.get_all_sync_groups()
        if not groups:
            no_groups = self.sync_group_menu.addAction(self.tr("No sync groups created"))
            if no_groups:
                no_groups.setEnabled(False)
            return

        discovery = get_discovery_service()
        online_fps = {p.fingerprint for p in discovery.get_peers() if not p.is_local}

        for group in groups:
            devices = [
                d
                for d in self._storage.get_devices_in_group(group.id)
                if d.trust_level != "blocked"
            ]
            online_count = sum(1 for d in devices if d.fingerprint in online_fps)

            action = self.sync_group_menu.addAction(
                f"{group.name} ({online_count}/{len(devices)} online)"
            )
            if action:
                action.setData(group.id)
                action.setEnabled(online_count > 0)
                action.triggered.connect(lambda checked, gid=group.id: self._on_sync_group(gid))

    def _on_sync_group(self, group_id) -> None:
        """Handle sync group from menu."""
        asyncio.ensure_future(self._async_sync_group(group_id))

    def _group_devices_online(self, group_id) -> list[Device]:
        """The devices of a group that are online now.

        None for a group that was deleted: its devices went with it.
        """
        discovery = get_discovery_service()
        online_fps = {p.fingerprint for p in discovery.get_peers() if not p.is_local}
        return [
            d
            for d in self._storage.get_devices_in_group(group_id)
            if d.fingerprint in online_fps and d.trust_level != "blocked"
        ]

    def _trusted_devices_online(self) -> list[Device]:
        """The trusted devices that are online now."""
        discovery = get_discovery_service()
        online_fps = {p.fingerprint for p in discovery.get_peers() if not p.is_local}
        return [
            d
            for d in self._storage.get_all_devices()
            if d.trust_level == "trusted" and d.fingerprint in online_fps
        ]

    async def _async_sync_group(self, group_id) -> None:
        """Async handler for syncing a group."""
        group = self._storage.get_sync_group(group_id)
        if group is None or self._bulk_sync_in_flight:
            return

        # From before the question: its answer is awaited, and until it
        # is given a second bulk sync could be started.
        self._bulk_sync_in_flight = True
        try:
            online_devices = self._group_devices_online(group_id)

            if not online_devices:
                messages.information(
                    self,
                    self.tr("No Online Devices"),
                    self.tr(f"No devices in '{group.name}' are currently online."),
                )
                return

            if not await messages.question(
                self,
                self.tr("Sync Group"),
                self.tr(f"Sync with {len(online_devices)} online device(s) in '{group.name}'?")
                + "\n\n"
                + "\n".join(f"  - {d.name or self.tr('Unnamed')}" for d in online_devices),
            ):
                return

            # Read again: while the question was open a device may have
            # gone offline, or have been blocked or taken out of the
            # group, and the group may have been deleted.
            asked = {d.id for d in online_devices}
            online_devices = [d for d in self._group_devices_online(group_id) if d.id in asked]
            left_out = len(asked) - len(online_devices)
            note = self.tr(f"{left_out} left out: no longer online or in the group.")

            # Each device that nobody approved yet is asked about first.
            approved = [
                d
                for d in online_devices
                if await self._approvals.confirm(
                    self, d.fingerprint, d.name, announced(d.fingerprint)[1]
                )
            ]
            if approved or left_out:
                await self._do_bulk_sync(
                    approved, f"Syncing '{group.name}'", left_out=note if left_out else ""
                )
        finally:
            self._bulk_sync_in_flight = False

    def _on_sync_all_trusted(self) -> None:
        """Handle sync all trusted devices."""
        asyncio.ensure_future(self._async_sync_all_trusted())

    async def _async_sync_all_trusted(self) -> None:
        """Async handler for syncing all trusted devices."""
        if self._bulk_sync_in_flight:
            return

        # From before the question: its answer is awaited, and until it
        # is given a second bulk sync could be started.
        self._bulk_sync_in_flight = True
        try:
            devices = self._trusted_devices_online()

            if not devices:
                messages.information(
                    self,
                    self.tr("No Trusted Devices"),
                    self.tr("No trusted devices are currently online."),
                )
                return

            if not await messages.question(
                self,
                self.tr("Sync All Trusted"),
                self.tr(f"Sync with {len(devices)} trusted online device(s)?")
                + "\n\n"
                + "\n".join(f"  - {d.name or self.tr('Unnamed')}" for d in devices),
            ):
                return

            # Read again: while the question was open a device may have
            # gone offline, or have been blocked or removed.
            asked = {d.id for d in devices}
            devices = [d for d in self._trusted_devices_online() if d.id in asked]
            left_out = len(asked) - len(devices)
            note = self.tr(f"{left_out} left out: no longer online or trusted.")

            await self._do_bulk_sync(
                devices, "Syncing trusted devices", left_out=note if left_out else ""
            )
        finally:
            self._bulk_sync_in_flight = False

    async def _do_bulk_sync(
        self,
        devices: list,
        operation_name: str,
        queue_offline: bool = False,
        left_out: str = "",
    ) -> None:
        """Perform bulk sync with multiple devices with progress reporting.

        Args:
            devices: List of Device objects to sync with
            operation_name: Name of the operation for status display
            queue_offline: If True, queue syncs for offline devices
            left_out: A line on the devices that were asked about and are
                not synced with, for the result message
        """
        discovery = get_discovery_service()
        success_count = 0
        fail_count = 0
        queued_count = 0
        # The name and the fingerprint of each device that refused.
        refused_by: list[tuple[str, str]] = []

        for device in devices:
            # Update status bar with progress
            self.status_bar_widget.set_sync_status("syncing")

            # Find peer for device
            peer = None
            for p in discovery.get_peers():
                if p.fingerprint == device.fingerprint and not p.is_local:
                    peer = p
                    break

            if peer is None:
                if queue_offline:
                    self._offline_queue.enqueue(device.id)
                    queued_count += 1
                    logger.log.info(
                        "Queued sync for offline device: %s",
                        device.name or device.fingerprint[:19],
                    )
                else:
                    fail_count += 1
                continue

            try:
                # Pull
                pull_op = create_pull_operation(
                    peer.address, peer.port, device_id=device.id, fingerprint=device.fingerprint
                )
                pull_result = await self._sync_queue.execute(pull_op)
                if pull_result.status == SyncStatus.REFUSED:
                    refused_by.append((device.name or peer.name, device.fingerprint))
                    continue
                if pull_result.success:
                    counts = self._merge_sync_data_internal(
                        pull_result.data, device.fingerprint, device.name or peer.hostname
                    )
                    self._record_unseen_changes(counts.changed_lists)

                push_data = data_for_device(self._database, self._storage, device.fingerprint)
                push_op = create_push_operation(
                    peer.address,
                    peer.port,
                    push_data,
                    device_id=device.id,
                    fingerprint=device.fingerprint,
                )
                push_result = await self._sync_queue.execute(push_op)

                if pull_result.success and push_result.success:
                    success_count += 1
                    self._approvals.seen(device.fingerprint, f"{peer.address}:{peer.port}")
                    # Clear any pending syncs for this device
                    self._offline_queue.clear_for_device(device.id)
                else:
                    fail_count += 1

            except Exception as e:
                logger.log.exception("Bulk sync with %s failed: %s", device.name, e)
                fail_count += 1

        # Save and refresh
        self._save_database()
        self._refresh_ui(background=True)

        # Show result
        also = f"\n{left_out}" if left_out else ""
        for name, fingerprint in refused_by:
            self._approvals.show_refused(self, name, fingerprint)
        if refused_by and not success_count and not fail_count and not queued_count:
            self.status_bar_widget.set_sync_status("error")
            if left_out:
                messages.warning(self, self.tr("Sync Partial"), left_out)
        elif fail_count == 0 and queued_count == 0:
            self.status_bar_widget.set_sync_status("success")
            report = messages.warning if left_out else messages.information
            report(
                self,
                self.tr("Sync Complete"),
                self.tr(f"Successfully synced with {success_count} device(s).") + also,
            )
        elif queued_count > 0:
            self.status_bar_widget.set_sync_status("success")
            msg = self.tr(f"Synced with {success_count} device(s).")
            if queued_count > 0:
                msg += self.tr(f"\n{queued_count} device(s) offline - syncs queued.")
            if fail_count > 0:
                msg += self.tr(f"\n{fail_count} failed.")
            messages.information(self, self.tr("Sync Complete"), msg + also)
        else:
            self.status_bar_widget.set_sync_status("error")
            messages.warning(
                self,
                self.tr("Sync Partial"),
                self.tr(f"Synced with {success_count} device(s).\n{fail_count} failed.") + also,
            )

    def queue_sync_for_device(self, device_id: UUID) -> bool:
        """Queue a sync for a device.

        Args:
            device_id: UUID of the device to queue sync for

        Returns:
            True if sync was queued, False if already queued
        """
        if self._offline_queue.has_pending(device_id):
            return False
        self._offline_queue.enqueue(device_id)
        return True

    def _populate_pull_peers_menu(self) -> None:
        """Populate the pull peers submenu with discovered peers."""
        if self.pull_peers_menu is None:
            return

        self.pull_peers_menu.clear()
        discovery = get_discovery_service()
        peers = [p for p in discovery.get_peers() if not p.is_local]

        if not peers:
            no_peers = self.pull_peers_menu.addAction(self.tr("No peers discovered"))
            if no_peers:
                no_peers.setEnabled(False)
        else:
            for peer in peers:
                action = self.pull_peers_menu.addAction(f"{peer.display_name} ({peer.address})")
                if action:
                    action.setData((peer.address, peer.port, peer.fingerprint))
                    action.triggered.connect(lambda checked, a=action: self._on_pull_from_peer(a))

    def _populate_push_peers_menu(self) -> None:
        """Populate the push peers submenu with discovered peers."""
        if self.push_peers_menu is None:
            return

        self.push_peers_menu.clear()
        discovery = get_discovery_service()
        peers = [p for p in discovery.get_peers() if not p.is_local]

        if not peers:
            no_peers = self.push_peers_menu.addAction(self.tr("No peers discovered"))
            if no_peers:
                no_peers.setEnabled(False)
        else:
            for peer in peers:
                action = self.push_peers_menu.addAction(f"{peer.display_name} ({peer.address})")
                if action:
                    action.setData((peer.address, peer.port, peer.fingerprint))
                    action.triggered.connect(lambda checked, a=action: self._on_push_to_peer(a))

    def _on_pull_from_peer(self, action: QAction) -> None:
        """Handle pull from a specific discovered peer."""
        data = action.data()
        if data:
            host, port, fingerprint = data
            self._do_sync_pull(host, port, fingerprint)

    def _on_push_to_peer(self, action: QAction) -> None:
        """Handle push to a specific discovered peer."""
        data = action.data()
        if data:
            host, port, fingerprint = data
            self._do_sync_push(host, port, fingerprint)

    def _do_sync_pull(self, host: str, port: int, fingerprint: str) -> None:
        """Perform sync pull from the device found at the specified host."""
        name = announced(fingerprint)[0] or host

        async def do_pull():
            if not await self._approvals.confirm(self, fingerprint, name, f"{host}:{port}"):
                return
            self.status_bar_widget.set_sync_status("syncing")
            try:
                logger.log.debug("Menu pull: connecting to %s:%d", host, port)
                pull_op = create_pull_operation(host, port, fingerprint=fingerprint)
                result = await self._sync_queue.execute(pull_op)
                if result.success:
                    self._approvals.seen(fingerprint, f"{host}:{port}")
                    dev = self._storage.get_device_by_fingerprint(fingerprint)
                    counts = self._merge_sync_data_internal(
                        result.data, fingerprint, (dev.name if dev else "") or host
                    )
                    self._record_unseen_changes(counts.changed_lists)
                    self._save_database()
                    self._refresh_ui(background=True)
                    self.status_bar_widget.set_sync_status("success")
                    if counts.visible:
                        took = counted.taken(counts.merged, counts.lists, counts.sessions)
                        messages.information(
                            self,
                            self.tr("Pull Complete"),
                            self.tr(f"Pulled and merged {took} from {host}:{port}"),
                        )
                    elif counts.local_newer > 0:
                        messages.information(
                            self,
                            self.tr("Local Is Newer"),
                            self.tr(
                                f"{counted.newer_here(counts.local_newer)}\n"
                                "Push to update remote with your changes."
                            ),
                        )
                    else:
                        messages.information(
                            self,
                            self.tr("Already In Sync"),
                            self.tr(f"Databases are identical with {host}:{port}"),
                        )
                elif result.status == SyncStatus.REFUSED:
                    self.status_bar_widget.set_sync_status("error")
                    self._approvals.show_refused(self, name, fingerprint)
                else:
                    self.status_bar_widget.set_sync_status("error")
                    messages.warning(
                        self, self.tr("Pull Failed"), self.tr(f"Could not pull from {host}:{port}")
                    )
            except Exception as e:
                self.status_bar_widget.set_sync_status("error")
                logger.log.exception("Menu pull failed: %s", e)
                messages.critical(self, self.tr("Pull Error"), self.tr(f"Pull failed: {e}"))

        asyncio.ensure_future(do_pull())

    def _do_sync_push(self, host: str, port: int, fingerprint: str) -> None:
        """Perform sync push to the device found at the specified host."""
        name = announced(fingerprint)[0] or host

        async def do_push():
            if not await self._approvals.confirm(self, fingerprint, name, f"{host}:{port}"):
                return
            self.status_bar_widget.set_sync_status("syncing")
            try:
                logger.log.debug("Menu push: connecting to %s:%d", host, port)
                data = data_for_device(self._database, self._storage, fingerprint)
                push_op = create_push_operation(host, port, data, fingerprint=fingerprint)
                result = await self._sync_queue.execute(push_op)
                if result.success:
                    self._approvals.seen(fingerprint, f"{host}:{port}")
                    self.status_bar_widget.set_sync_status("success")
                    messages.information(
                        self,
                        self.tr("Push Complete"),
                        self.tr(
                            f"Pushed {len(data)} bytes to {host}:{port}\nRemote will merge any new items."
                        ),
                    )
                elif result.status == SyncStatus.REFUSED:
                    self.status_bar_widget.set_sync_status("error")
                    self._approvals.show_refused(self, name, fingerprint)
                else:
                    self.status_bar_widget.set_sync_status("error")
                    messages.warning(
                        self, self.tr("Push Failed"), self.tr(f"Could not push to {host}:{port}")
                    )
            except Exception as e:
                self.status_bar_widget.set_sync_status("error")
                logger.log.exception("Menu push failed: %s", e)
                messages.critical(self, self.tr("Push Error"), self.tr(f"Push failed: {e}"))

        asyncio.ensure_future(do_push())

    def _on_sync_pull(self) -> None:
        """Handle sync pull action."""
        dialog = SyncDialog(
            self,
            operation="pull",
            database=self._database,
            approvals=self._approvals,
            storage=self._storage,
        )
        if dialog.exec() == SyncDialog.DialogCode.Accepted:
            fingerprint = dialog.get_peer_fingerprint()
            if fingerprint:
                self._approvals.seen(fingerprint, dialog.get_last_address())

            result = dialog.get_sync_result()
            if result and fingerprint:
                dev = self._storage.get_device_by_fingerprint(fingerprint)
                self._merge_sync_data(result, fingerprint, dev.name if dev else "")

    def _on_sync_push(self) -> None:
        """Handle sync push action."""
        dialog = SyncDialog(
            self,
            operation="push",
            database=self._database,
            approvals=self._approvals,
            storage=self._storage,
        )
        if dialog.exec() == SyncDialog.DialogCode.Accepted:
            fingerprint = dialog.get_peer_fingerprint()
            if fingerprint:
                self._approvals.seen(fingerprint, dialog.get_last_address())

            self.status_bar_widget.set_sync_status("success")

    def _merge_sync_data(self, data: bytes, fingerprint: str, peer_name: str = "") -> None:
        """Merge received sync data into local database."""
        try:
            counts = self._merge_sync_data_internal(data, fingerprint, peer_name)
            self._record_unseen_changes(counts.changed_lists)
            self._reconcile_board_columns()
            self._move_repeating_on()
            self._save_database()
            self._refresh_ui(background=True)
            self.status_bar_widget.set_sync_status("success")
            logger.log.info(
                "Merged %d items, %d lists, %d focus sessions; local newer %d, identical %d",
                counts.merged,
                counts.lists,
                counts.sessions,
                counts.local_newer,
                counts.identical,
            )
            if counts.visible:
                took = counted.taken(counts.merged, counts.lists, counts.sessions)
                messages.information(
                    self,
                    self.tr("Sync Complete"),
                    self.tr(f"Merged {took} from remote."),
                )
            elif counts.local_newer > 0:
                messages.information(
                    self,
                    self.tr("Local Is Newer"),
                    self.tr(
                        f"{counted.newer_here(counts.local_newer)}\n"
                        "Push to update remote with your changes."
                    ),
                )
            else:
                messages.information(
                    self, self.tr("Already In Sync"), self.tr("Databases are identical.")
                )
        except Exception as e:
            self.status_bar_widget.set_sync_status("error")
            logger.log.exception("Error merging sync data: %s", e)
            messages.warning(
                self, self.tr("Merge Error"), self.tr(f"Failed to merge sync data: {e}")
            )

    def _on_peer_manager(self) -> None:
        """Handle peer manager action."""
        dialog = PeerManagerDialog(
            self, database=self._database, storage=self._storage, approvals=self._approvals
        )
        dialog.sync_data_received.connect(self._on_peer_sync_received)
        dialog.exec()

    def _on_device_manager(self) -> None:
        """Handle device manager action."""
        dialog = DeviceManagerDialog(
            self, database=self._database, storage=self._storage, approvals=self._approvals
        )
        dialog.sync_data_received.connect(self._on_device_sync_received)
        # While it is open it shows the devices that want to sync, and asks
        # about each new one: the notice of one has no use under it.
        self._device_manager = dialog
        for request in self._approvals.waiting():
            asyncio.create_task(self._withdraw_actionable(_SYNC_REQUEST_TAG + request.fingerprint))
        try:
            dialog.exec()
        finally:
            self._device_manager = None
            # Those that came before it was opened and had no notice yet.
            if not self._shutting_down:
                asyncio.create_task(self._notify_sync_request())

    def _on_peer_sync_received(self, _data: bytes, peer_name: str) -> None:
        """Handle sync data received, and merged, by the peer manager."""
        self._settle_reminders(came_from=peer_name)
        self._save_database()
        self._refresh_ui(background=True)
        self.status_bar_widget.set_sync_status("success")

    def _on_device_sync_received(self, _data: bytes, peer_name: str) -> None:
        """Handle sync data received, and merged, by the device manager."""
        self._settle_reminders(came_from=peer_name)
        self._save_database()
        self._refresh_ui(background=True)
        self.status_bar_widget.set_sync_status("success")

    def _on_settings(self) -> None:
        """Handle settings action."""
        dialog = SettingsDialog(self)
        # Keep the tray icon in step with live theme preview, Apply, OK, and
        # cancel-revert while the modal dialog runs its own event loop.
        dialog.theme_applied.connect(self._update_tray_icon_for_theme)
        dialog.interface_scale_changed.connect(
            lambda _scale: self._on_interface_scale_changed(dialog)
        )
        accepted = dialog.exec() == SettingsDialog.DialogCode.Accepted
        if self._restart_pending:
            # After the dialog's own event loop has ended.
            QTimer.singleShot(0, self._restart_application)
            return
        if accepted:
            # Re-fetch config — reload() in SettingsDialog creates a new object
            self._config = get_config()
            # Keep the tray-menu toggle in step with the dialog's checkbox.
            if self.tray_icon is not None:
                self._start_in_tray_action.blockSignals(True)
                self._start_in_tray_action.setChecked(
                    self._config.appearance.start_minimized_to_tray
                )
                self._start_in_tray_action.blockSignals(False)
            self._auto_scheduler.update_config(
                delay_seconds=self._config.discovery.auto_sync_delay,
                interval_minutes=self._config.discovery.auto_sync_interval,
            )
            self._pomodoro.update_config(self._config.pomodoro)
            self._stopwatch.update_config(self._config.stopwatch)
            self._analytics.set_work_duration(self._config.pomodoro.work_duration)
            self._sound_player.update_config(self._config.pomodoro)
            self._update_daily_goal()
            # Restart web server if config changed
            if self._config.web.enabled and self._web_server is None:
                self._start_web_server()
            elif not self._config.web.enabled and self._web_server is not None:
                self._stop_web_server()
            # A time block may begin at another time now. A notification is
            # not to be laid to the next device that syncs because of it.
            self._settle_reminders()
            self._refresh_ui()

    # ------------------------------------------------------------------
    # Starting again at a new interface size
    # ------------------------------------------------------------------

    def _session_under_way(self) -> bool:
        """Whether a focus timer or the stopwatch holds anything.

        Neither is kept over a restart: a session at work, on a break
        or paused would be lost.
        """
        from .widgets.pomodoro import TimerState
        from .widgets.stopwatch import StopwatchState

        return (
            self._pomodoro.state is not TimerState.IDLE
            or self._stopwatch.state is not StopwatchState.IDLE
        )

    def _on_interface_scale_changed(self, dialog: QDialog) -> None:
        """A new interface size was saved: start again to draw at it.

        Qt takes the size only when the application starts. With a
        focus session or the stopwatch under way the restart is asked
        about first; left for later, the size applies at the next start.
        """
        under_way = self._session_under_way()
        logger.log.info(
            "Interface size saved; a focus session or the stopwatch is %s",
            "under way: asking before the restart" if under_way else "not under way: restarting",
        )
        if under_way:
            box = QMessageBox(dialog)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle(self.tr("Interface Size"))
            box.setText(self.tr("Start PyTodo-Qt again now to apply the new size?"))
            box.setInformativeText(
                self.tr(
                    "A focus session or the stopwatch is running and would end. "
                    "Later keeps it; the new size then applies the next time "
                    "PyTodo-Qt starts."
                )
            )
            restart = box.addButton(self.tr("Restart now"), QMessageBox.ButtonRole.AcceptRole)
            later = box.addButton(self.tr("Later"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(later)
            box.exec()
            if box.clickedButton() is not restart:
                logger.log.info("Restart for the interface size left for later")
                return
        self._restart_pending = True
        dialog.accept()

    def _restart_application(self) -> None:
        """Quit in the ordinary way, to be started again once that is done."""
        from ..core import interface_scale

        self._restart_pending = False
        place = self.normalGeometry() if self.isMaximized() else self.geometry()
        interface_scale.request_restart(
            interface_scale.encode_window(
                place.x(), place.y(), place.width(), place.height(), self.isMaximized()
            )
        )
        self._quit_application()

    def restore_after_restart(self, window: tuple[int, int, int, int, bool]) -> None:
        """Put the window where it was before the application started again.

        The size is the one the window had on the screen, so at a larger
        interface size it holds less; it is never less than the window's
        least size, and it stays on the screen it is on. The window is
        shown whatever the start-in-tray setting says: it was open.
        """
        x, y, width, height, maximized = window
        least = self.minimumSizeHint().expandedTo(self.minimumSize())
        width, height = max(width, least.width()), max(height, least.height())
        screen = QApplication.screenAt(QPoint(x + width // 2, y + height // 2))
        screen = screen or self.screen() or QApplication.primaryScreen()
        if screen is not None:
            room = screen.availableGeometry()
            width, height = min(width, room.width()), min(height, room.height())
            x = min(max(x, room.left()), room.right() - width + 1)
            y = min(max(y, room.top()), room.bottom() - height + 1)
        self.setGeometry(x, y, width, height)
        logger.log.info("Window put back at %d,%d, %d x %d", x, y, width, height)
        if maximized:
            self.showMaximized()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def _on_system_theme_changed(self) -> None:
        """Handle OS dark/light mode change while following the system theme."""
        if self._config.appearance.theme == "system":
            apply_current_theme()
            self._update_tray_icon_for_theme()
            self._refresh_ui(background=True)

    def _on_focus_stats(self) -> None:
        """Show the Focus Statistics dialog."""
        from .dialogs.focus_stats import FocusStatsDialog

        dialog = FocusStatsDialog(self._analytics, self._database, self._config.pomodoro, self)
        dialog.exec()

    def _on_web_connect(self) -> None:
        """Show the mobile access wizard for connecting phones and tablets."""
        from .dialogs.web_connect import MobileAccessWizard

        dialog = MobileAccessWizard(parent=self)
        dialog.exec()

    def _on_export_charts(self) -> None:
        """Open the Export Charts dialog with date range, selection, and live preview."""
        active_list = self._database.active_list
        if active_list is None:
            messages.warning(self, self.tr("Export Charts"), self.tr("No list selected."))
            return

        try:
            from .dialogs.export_charts import ExportChartsDialog
        except ImportError as e:
            messages.critical(
                self,
                self.tr("Export Error"),
                self.tr(f"Chart export module unavailable:\n{e}"),
            )
            return

        dialog = ExportChartsDialog(self, active_list, self._analytics)
        dialog.exec()

    def _on_print(self) -> None:
        """Handle print action."""
        active_list = self._database.active_list
        if active_list is None or active_list.active_item_count() == 0:
            messages.information(self, self.tr("Print"), self.tr("No items to print."))
            return

        dialog = QPrintDialog(self._printer, self)
        if dropdowns.run(dialog) == QPrintDialog.DialogCode.Accepted:
            # Build document
            lines = [f"{'=' * 20} {active_list.name} {'=' * 20}", ""]
            for item in active_list.active_items():
                status = "✓" if item.complete else "○"
                priority = [self.tr("High"), self.tr("Normal"), self.tr("Low")][item.priority - 1]
                lines.append(f"{status} [{priority}] {item.reminder}")

            doc = QTextDocument("\n".join(lines))
            doc.print(self._printer)
            messages.information(self, self.tr("Print"), self.tr("Print job sent."))

    def _on_about(self) -> None:
        """Handle about action."""
        QMessageBox.about(
            self,
            self.tr("About PyTodo-Qt"),
            self.tr(
                f"<b>PyTodo-Qt v{settings.__version__}</b><br><br>"
                "A modern cross-platform todo application with "
                "encrypted peer-to-peer synchronization.<br><br>"
                "License: <a href='http://www.fsf.org/licenses/gpl.html'>GPLv3</a><br><br>"
                "<b>Copyright (C) 2024-2026 Michael Berry</b>"
            ),
        )

    def _on_about_qt(self) -> None:
        """Handle about Qt action."""
        QMessageBox.aboutQt(self, self.tr("About Qt"))

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        """Handle tray icon activation."""
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            # Left-click: toggle window visibility
            if self.isVisible():
                self.hide()
            else:
                self.show()
                self.activateWindow()
        elif (
            reason == QSystemTrayIcon.ActivationReason.Context
            and sys.platform == "darwin"
            and self.tray_icon is not None
        ):
            # Right-click: show context menu (macOS needs manual handling)
            from PyQt6.QtGui import QCursor

            self._tray_menu.popup(QCursor.pos())

    def _apply_startup_visibility(self) -> None:
        """Show the window on launch, or start hidden per preference.

        When ``start_minimized_to_tray`` is set we keep the window hidden so
        the app lives in the system tray from launch. If the platform has no
        usable tray (``_setup_tray_icon`` left ``tray_icon`` None, or it failed
        to show), we fall back to a minimized window so the user can still get
        to it from the taskbar rather than launching to nothing.
        """
        if self._config.appearance.start_minimized_to_tray:
            if self.tray_icon is not None and self.tray_icon.isVisible():
                logger.log.info("Starting minimized to system tray")
                return
            logger.log.info("No system tray available; starting minimized")
            self.showMinimized()
            return

        self.show()

    def _on_start_in_tray_toggled(self, checked: bool) -> None:
        """Persist the 'start minimized to tray' toggle from the tray menu."""
        # Operate on the live config-manager object: self._config can drift
        # from it after the settings dialog reloads the manager from disk, so
        # writing through self._config alone risks saving a stale snapshot.
        config = get_config()
        if config.appearance.start_minimized_to_tray == checked:
            return
        config.appearance.start_minimized_to_tray = checked
        self._config = config
        self._config_manager.save()

    def _quit_application(self) -> None:
        """Fully quit the application (bypasses close-to-tray)."""
        self._force_quit = True
        # Ensure window is visible before close — on macOS, close() on a
        # hidden window may not trigger closeEvent at all.
        if not self.isVisible():
            self.show()
        self.close()

    def closeEvent(self, a0) -> None:  # noqa: N802
        """Handle window close."""
        # Minimize to tray instead of quitting (if enabled and tray available)
        if (
            not self._force_quit
            and self._config.appearance.close_to_tray
            and self.tray_icon is not None
            and self.tray_icon.isVisible()
        ):
            if a0:
                a0.ignore()
            self.hide()
            return

        self._shutting_down = True
        self._idle_watch.stop()

        # Stop auto-sync scheduler
        self._auto_scheduler.stop()

        # Stop sync queue
        asyncio.ensure_future(self._sync_queue.stop())

        # Stop server
        self._stop_server()

        # Stop web server
        self._stop_web_server()

        # Stop discovery service
        self._stop_discovery()

        # Save database. A message shown and not waited for would go
        # with the application, so a failure is said here and waited for.
        if not self._save_database(report=False):
            QMessageBox.warning(self, self.tr("Save Error"), self._not_saved or "")

        # Close database connection
        self._storage.close()

        # Save config
        self._config_manager.save()

        # Hide tray icon
        if self.tray_icon is not None:
            self.tray_icon.hide()

        logger.log.info("Application closing")
        if a0:
            a0.accept()
