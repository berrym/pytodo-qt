"""settings.py

Unified settings dialog with tabbed interface.
"""

from __future__ import annotations

from datetime import time
from typing import TYPE_CHECKING

from PyQt6.QtCore import QEvent, QSize, Qt, QTime, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTabWidget,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from ...core import interface_scale
from ...core.config import (
    LEAD_MINUTES_RANGE,
    SNOOZE_MINUTES_CHOICES,
    AppConfig,
    NotificationConfig,
    get_config,
    get_config_manager,
)
from ...core.logger import Logger
from ...core.models import _format_time
from ...core.notification_policy import (
    effective_preview_time,
    in_quiet_hours,
    settings_from_config,
)
from ...crypto import get_or_create_identity
from .. import messages
from ..styles.themes import (
    MONO_FONT_FAMILIES,
    apply_current_theme,
    apply_font_setting,
    font_px,
    get_colors,
    set_least_width,
)

if TYPE_CHECKING:
    pass


logger = Logger(__name__)


# The one style of an explanatory note on a tab: upright, in the dialog's
# own type size, in the muted text color. The notes had three styles:
# italic, upright, and upright in smaller type.
_NOTE_STYLE = "color: palette(placeholder-text);"


# The least width of the dialog where no page asks for more.
_LEAST_WIDTH = 620


class _FullHeightScrollArea(QScrollArea):
    """A scroll area that asks for the full size of what it holds.

    A plain scroll area asks for a small fixed size and scrolls from
    the start. This one lets the dialog open tall enough to show
    everything where the screen allows, and scrolls only where it does
    not, or when the content grows afterward.
    """

    def sizeHint(self) -> QSize:  # noqa: N802 — Qt override
        content = self.widget()
        if content is None:
            return super().sizeHint()
        frame = 2 * self.frameWidth()
        return content.sizeHint() + QSize(frame, frame)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 — Qt override
        # The area never scrolls sideways, so it is at least as wide as
        # what it holds, with room for the scroll bar; a plain area asks
        # for a small fixed width and lets the page be cut off.
        least = super().minimumSizeHint()
        content = self.widget()
        if content is None:
            return least
        bar = self.verticalScrollBar()
        bar_width = bar.sizeHint().width() if bar is not None else 0
        width = content.minimumSizeHint().width() + 2 * self.frameWidth() + bar_width
        return QSize(max(least.width(), width), least.height())

    def eventFilter(self, a0, a1) -> bool:  # noqa: N802 — Qt override
        # The scroll area watches what it holds already. When that is laid
        # out again, its full height is made its least height: a layout
        # shrinks its rows to the least each can have before the area
        # scrolls, and a field is then lower here than on a page that fits.
        if a1 is not None and a0 is self.widget() and a1.type() == QEvent.Type.LayoutRequest:
            self._keep_full_height()
        return super().eventFilter(a0, a1)

    def showEvent(self, a0) -> None:  # noqa: N802 — Qt override
        self._keep_full_height()
        super().showEvent(a0)

    def _keep_full_height(self) -> None:
        content = self.widget()
        if content is None:
            return
        height = content.sizeHint().height()
        if content.minimumHeight() != height:
            content.setMinimumHeight(height)


class SettingsDialog(QDialog):
    """Unified settings dialog with tabbed interface."""

    # Emitted whenever the active theme is (re)applied from this dialog —
    # live combo preview, Apply/OK save, or cancel-revert. The main window
    # connects this to refresh theme-dependent chrome it owns (the system
    # tray icon, which the dialog has no handle on).
    theme_applied = pyqtSignal()

    # Emitted at every save that leaves the stored interface size
    # another than the one the run is drawn at, a size left for later
    # included. Qt takes a size only when the application starts, so
    # the main window starts the application again.
    interface_scale_changed = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(self.tr("Settings"))
        self.setAccessibleName(self.tr("Settings"))
        self.setMinimumWidth(_LEAST_WIDTH)
        self.setMinimumHeight(460)

        self._apply_dialog_stylesheet()
        # The stylesheet names theme colors, so it follows the theme.
        self.theme_applied.connect(self._apply_dialog_stylesheet)

        self._config_manager = get_config_manager()
        self._config_manager.reload()  # Reload from disk to get saved values
        self._config = get_config()
        self._original_theme = self._config.appearance.theme  # Store for cancel

        self._setup_ui()
        self._load_settings()

    def _apply_dialog_stylesheet(self) -> None:
        """Style rules that apply to every tab of the dialog."""
        colors = get_colors()
        muted = colors["completed_text"]
        self.setStyleSheet(
            # Consistent input-widget sizing across all tabs. Qt's default
            # QSpinBox height clips suffix text on Linux and Windows when
            # a stylesheet doesn't set an explicit min-height, and
            # QLineEdit/QComboBox similarly render slightly too short on
            # some platforms. One rule at dialog scope fixes every tab at
            # once regardless of platform font metrics.
            "QLineEdit, QSpinBox, QDoubleSpinBox, QTimeEdit, QComboBox { min-height: 26px; }"
            # The application theme styles spin boxes but not time
            # fields; here they sit side by side and have to match.
            "QTimeEdit {"
            f"  background-color: {colors['base']}; color: {colors['text']};"
            f"  border: 1px solid {colors['border']}; border-radius: 8px; padding: 4px;"
            "}"
            # The theme gives a switched-off control the same colors as a
            # live one, which hides that an option above it governs it.
            "QLabel:disabled, QCheckBox:disabled, QGroupBox:disabled, QSpinBox:disabled,"
            " QDoubleSpinBox:disabled, QTimeEdit:disabled, QComboBox:disabled,"
            f" QLineEdit:disabled {{ color: {muted}; }}"
            "QCheckBox::indicator:checked:disabled {"
            f"  background-color: {muted}; border-color: {muted};"
            "}"
        )

    def _setup_ui(self) -> None:
        """Set up the dialog UI."""
        layout = QVBoxLayout(self)

        # Tab widget
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        # Create tabs
        # Every page sits in a scroll area. A page that sits in the tab as
        # it is has its rows squeezed into each other where the dialog is
        # shorter than the page: the dialog's minimum height is set by
        # hand, below what the taller pages ask for.
        for page, title, described in (
            (self._create_general_tab(), self.tr("General"), self.tr("General settings")),
            (self._create_network_tab(), self.tr("Network"), self.tr("Network settings")),
            (self._create_security_tab(), self.tr("Security"), self.tr("Security settings")),
            (self._create_sync_tab(), self.tr("Sync"), self.tr("Sync settings")),
            (self._create_appearance_tab(), self.tr("Appearance"), self.tr("Appearance settings")),
            (self._create_pomodoro_tab(), self.tr("Focus Timer"), self.tr("Focus timer settings")),
            (
                self._create_time_blocks_tab(),
                self.tr("Time Blocks"),
                self.tr("Time block settings"),
            ),
            (
                self._create_notifications_tab(),
                self.tr("Notifications"),
                self.tr("Notification settings"),
            ),
            (self._create_web_tab(), self.tr("Web UI"), self.tr("Web UI settings")),
        ):
            self.tabs.addTab(self._scrollable(page, described), title)

        # Button box
        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.Apply
        )
        button_box.accepted.connect(self._on_accept)
        button_box.rejected.connect(self.reject)
        apply_btn = button_box.button(QDialogButtonBox.StandardButton.Apply)
        if apply_btn:
            apply_btn.clicked.connect(self._on_apply)
        layout.addWidget(button_box)

        # Apply AllNonFixedFieldsGrow to every QFormLayout in the
        # dialog so field widgets expand with the dialog width on
        # resize. Without this, each form's default policy (FieldsStayAtSizeHint)
        # leaves QLineEdits short regardless of the surrounding layout
        # — producing inconsistent widths across tabs on different
        # platforms. Applying it here in one place is easier to
        # maintain than editing every _create_*_tab method.
        for form in self.findChildren(QFormLayout):
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

    def _create_general_tab(self) -> QWidget:
        """Create the General settings tab."""
        widget = QWidget()
        layout = QVBoxLayout(widget)

        # Sort order group
        sort_group = QGroupBox(self.tr("Sort Order"))
        sort_layout = QFormLayout(sort_group)

        dimensions = [
            (self.tr("Completion"), "completion"),
            (self.tr("Due Date"), "due_date"),
            (self.tr("Priority"), "priority"),
        ]

        self._sort_combos: list[QComboBox] = []
        self._sort_reverses: list[QCheckBox] = []

        for label_text in [self.tr("Primary:"), self.tr("Secondary:"), self.tr("Tertiary:")]:
            combo = QComboBox()
            for display, value in dimensions:
                combo.addItem(display, value)
            reverse = QCheckBox(self.tr("Reverse"))
            row_layout = QHBoxLayout()
            row_layout.addWidget(combo, 1)
            row_layout.addWidget(reverse)
            sort_layout.addRow(label_text, row_layout)
            self._sort_combos.append(combo)
            self._sort_reverses.append(reverse)
            combo.currentIndexChanged.connect(lambda _idx, c=combo: self._on_sort_tier_changed(c))

        layout.addWidget(sort_group)

        # View mode group
        view_group = QGroupBox(self.tr("View"))
        view_layout = QFormLayout(view_group)

        # "Remember last view" — when checked, view switches at
        # runtime overwrite config.database.view_mode and the
        # dropdown below is ignored (it reflects whichever view
        # was last active). When unchecked, the dropdown is the
        # authoritative default view and view switches do NOT
        # persist. This disambiguates what was a vestigial setting
        # before — the dropdown had no effect because every view
        # switch clobbered it.
        self._remember_view_check = QCheckBox(self.tr("Remember last view between sessions"))
        self._remember_view_check.stateChanged.connect(self._on_remember_view_toggled)
        view_layout.addRow("", self._remember_view_check)

        self._view_mode_combo = QComboBox()
        self._view_mode_combo.addItem(self.tr("List"), "list")
        self._view_mode_combo.addItem(self.tr("Board (Kanban)"), "board")
        self._view_mode_combo.addItem(self.tr("Calendar"), "calendar")
        set_least_width(self._view_mode_combo, 220)
        view_layout.addRow(self.tr("Default view:"), self._view_mode_combo)
        layout.addWidget(view_group)

        layout.addStretch()

        return widget

    def _on_remember_view_toggled(self, state: int) -> None:
        """Gray out the Default View dropdown when 'Remember last
        view' is checked, since the dropdown has no effect in that
        mode — the runtime's last-selected view always wins."""
        checked = state == Qt.CheckState.Checked.value
        self._set_view_mode_enabled(not checked)

    def _set_view_mode_enabled(self, enabled: bool) -> None:
        """Enable the Default View dropdown, or disable it and say why.

        A disabled dropdown does not open, and the check box that
        disables it does not look like its cause.
        """
        self._view_mode_combo.setEnabled(enabled)
        self._view_mode_combo.setToolTip(
            ""
            if enabled
            else self.tr("Uncheck 'Remember last view between sessions' to choose a default view.")
        )

    def _on_sort_tier_changed(self, changed_combo: QComboBox) -> None:
        """Enforce no-duplicate constraint by swapping dimensions."""
        new_value = changed_combo.currentData()
        for combo in self._sort_combos:
            if combo is not changed_combo and combo.currentData() == new_value:
                all_values = {"completion", "due_date", "priority"}
                used = {c.currentData() for c in self._sort_combos if c is not combo}
                missing = all_values - used
                if missing:
                    old_value = missing.pop()
                    combo.blockSignals(True)
                    for i in range(combo.count()):
                        if combo.itemData(i) == old_value:
                            combo.setCurrentIndex(i)
                            break
                    combo.blockSignals(False)
                break

    def _create_network_tab(self) -> QWidget:
        """Create the Network settings tab."""
        widget = QWidget()
        layout = QVBoxLayout(widget)

        # Server settings group
        server_group = QGroupBox(self.tr("Server"))
        server_layout = QFormLayout(server_group)

        self.server_enabled_check = QCheckBox(self.tr("Enable network server"))
        server_layout.addRow("", self.server_enabled_check)

        self.server_address_edit = QLineEdit()
        self.server_address_edit.setPlaceholderText("0.0.0.0")
        server_layout.addRow(self.tr("Bind address:"), self.server_address_edit)

        self.server_port_spin = QSpinBox()
        self.server_port_spin.setRange(1024, 65535)
        self.server_port_spin.setValue(5364)
        server_layout.addRow(self.tr("Port:"), self.server_port_spin)

        layout.addWidget(server_group)

        # Permissions group
        perms_group = QGroupBox(self.tr("Permissions"))
        perms_layout = QVBoxLayout(perms_group)

        self.allow_pull_check = QCheckBox(self.tr("Allow remote hosts to pull data"))
        perms_layout.addWidget(self.allow_pull_check)

        self.allow_push_check = QCheckBox(self.tr("Allow remote hosts to push data"))
        perms_layout.addWidget(self.allow_push_check)

        layout.addWidget(perms_group)

        # Discovery settings group
        discovery_group = QGroupBox(self.tr("Discovery"))
        discovery_layout = QFormLayout(discovery_group)

        self.discovery_enabled_check = QCheckBox(self.tr("Enable automatic discovery (mDNS)"))
        discovery_layout.addRow("", self.discovery_enabled_check)

        self.service_name_edit = QLineEdit()
        self.service_name_edit.setPlaceholderText("pytodo-{hostname}")
        self.service_name_edit.setMinimumWidth(320)
        discovery_layout.addRow(self.tr("Service name:"), self.service_name_edit)

        self.auto_sync_check = QCheckBox(self.tr("Auto-sync when trusted devices come online"))
        discovery_layout.addRow("", self.auto_sync_check)

        layout.addWidget(discovery_group)
        layout.addStretch()

        return widget

    def _create_security_tab(self) -> QWidget:
        """Create the Security settings tab."""
        widget = QWidget()
        layout = QVBoxLayout(widget)

        # Identity group
        identity_group = QGroupBox(self.tr("Identity"))
        identity_layout = QFormLayout(identity_group)

        # Get current identity
        try:
            identity = get_or_create_identity()
            fingerprint = identity.fingerprint
        except Exception as e:
            fingerprint = f"Error: {e}"

        self.fingerprint_edit = QLineEdit(fingerprint)
        self.fingerprint_edit.setReadOnly(True)
        # The field takes the width the row gives it. A least width of
        # its own was the one thing wider than the dialog at its least
        # width, and cut the page off at the right.
        mono_css = ", ".join(f'"{f}"' for f in MONO_FONT_FAMILIES)
        self.fingerprint_edit.setStyleSheet(f"font-family: {mono_css};")
        identity_layout.addRow(self.tr("Your fingerprint:"), self.fingerprint_edit)

        copy_btn = QPushButton(self.tr("Copy"))
        copy_btn.clicked.connect(self._copy_fingerprint)
        identity_layout.addRow("", copy_btn)

        layout.addWidget(identity_group)

        # Protocol group
        protocol_group = QGroupBox(self.tr("Protocol"))
        protocol_layout = QFormLayout(protocol_group)

        self.protocol_version_label = QLabel("2")
        protocol_layout.addRow(self.tr("Protocol version:"), self.protocol_version_label)

        layout.addWidget(protocol_group)

        # Trusted peers note
        note = QLabel(
            self.tr(
                "Note: Peer trust is established on first connection (TOFU).\n"
                "Use the Peer Manager to view and manage trusted peers."
            )
        )
        note.setWordWrap(True)
        note.setStyleSheet(_NOTE_STYLE)
        layout.addWidget(note)

        layout.addStretch()

        return widget

    def _create_sync_tab(self) -> QWidget:
        """Create the Sync settings tab."""
        widget = QWidget()
        layout = QVBoxLayout(widget)

        # Sync options group
        sync_group = QGroupBox(self.tr("Synchronization Options"))
        sync_layout = QVBoxLayout(sync_group)

        info = QLabel(
            self.tr(
                "Synchronization uses Last-Write-Wins (LWW) merge strategy.\n"
                "Items are identified by UUID, allowing conflict-free adds.\n"
                "Deleted items are marked as tombstones and cleaned up after 7 days."
            )
        )
        info.setWordWrap(True)
        sync_layout.addWidget(info)

        layout.addWidget(sync_group)

        # Auto-sync group
        auto_group = QGroupBox(self.tr("Automatic Sync"))
        auto_layout = QFormLayout(auto_group)

        push_label = QLabel(
            self.tr(
                "Automatically push local changes to online trusted peers\n"
                "after a quiet period with no further edits."
            )
        )
        push_label.setWordWrap(True)
        push_label.setStyleSheet(_NOTE_STYLE)
        auto_layout.addRow(push_label)

        self.auto_sync_delay_spin = QSpinBox()
        self.auto_sync_delay_spin.setRange(0, 60)
        self.auto_sync_delay_spin.setSuffix(self.tr(" seconds"))
        self.auto_sync_delay_spin.setSpecialValueText(self.tr("Disabled"))
        auto_layout.addRow(self.tr("Auto-push delay:"), self.auto_sync_delay_spin)

        interval_label = QLabel(
            self.tr(
                "Periodically perform a full bidirectional sync (pull + push)\n"
                "with all online trusted peers."
            )
        )
        interval_label.setWordWrap(True)
        interval_label.setStyleSheet(_NOTE_STYLE)
        auto_layout.addRow(interval_label)

        self.auto_sync_interval_spin = QSpinBox()
        self.auto_sync_interval_spin.setRange(0, 120)
        self.auto_sync_interval_spin.setSuffix(self.tr(" minutes"))
        self.auto_sync_interval_spin.setSpecialValueText(self.tr("Disabled"))
        auto_layout.addRow(self.tr("Periodic sync interval:"), self.auto_sync_interval_spin)

        layout.addWidget(auto_group)
        layout.addStretch()

        return widget

    def _create_appearance_tab(self) -> QWidget:
        """Create the Appearance settings tab."""
        widget = QWidget()
        layout = QVBoxLayout(widget)

        # Theme group
        theme_group = QGroupBox(self.tr("Theme"))
        theme_layout = QFormLayout(theme_group)

        self.theme_combo = QComboBox()
        self.theme_combo.addItem(self.tr("System (follow OS)"), "system")
        self.theme_combo.addItem(self.tr("Light"), "light")
        self.theme_combo.addItem(self.tr("Dark"), "dark")
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        theme_layout.addRow(self.tr("Theme:"), self.theme_combo)

        layout.addWidget(theme_group)

        # Font group
        font_group = QGroupBox(self.tr("Font"))
        font_layout = QFormLayout(font_group)

        self.font_combo = QComboBox()
        self.font_combo.addItem(self.tr("System default"), "system")
        self.font_combo.addItem(self.tr("Noto Sans (bundled)"), "bundled")
        # Separator-style empty item, disabled. Index 2 is non-selectable
        # so it visually divides the canonical choices from the system
        # font list while keeping itemData stable for save/load.
        self.font_combo.insertSeparator(2)
        # Populate with system-available text fonts. QFontDatabase
        # returns families alphabetically; filter out monospace-only
        # families (the body-text combo isn't where monospace selection
        # happens — that's hardcoded for fingerprint / PIN / timer).
        from PyQt6.QtGui import QFontDatabase

        for family in QFontDatabase.families():
            if QFontDatabase.isFixedPitch(family):
                continue
            self.font_combo.addItem(family, family)
        font_layout.addRow(self.tr("Font:"), self.font_combo)

        font_hint = QLabel(
            self.tr("Some surfaces (timer digits, table rows) refresh on next app restart.")
        )
        font_hint.setStyleSheet(_NOTE_STYLE)
        font_hint.setWordWrap(True)
        font_layout.addRow("", font_hint)

        layout.addWidget(font_group)

        # Interface size group
        scale_group = QGroupBox(self.tr("Interface Size"))
        scale_layout = QFormLayout(scale_group)

        self.interface_scale_combo = QComboBox()
        self.interface_scale_combo.setAccessibleName(self.tr("Interface size"))
        for scale in interface_scale.SCALES:
            self.interface_scale_combo.addItem(f"{scale}%", scale)
        self.interface_scale_combo.currentIndexChanged.connect(self._update_interface_scale_note)
        scale_layout.addRow(self.tr("Size:"), self.interface_scale_combo)

        self.interface_scale_note = QLabel()
        self.interface_scale_note.setStyleSheet(_NOTE_STYLE)
        self.interface_scale_note.setWordWrap(True)
        scale_layout.addRow("", self.interface_scale_note)

        layout.addWidget(scale_group)

        # Time display group
        time_group = QGroupBox(self.tr("Time Display"))
        time_layout = QFormLayout(time_group)

        self.time_format_combo = QComboBox()
        self.time_format_combo.addItem(self.tr("System default"), "system")
        self.time_format_combo.addItem(self.tr("12-hour (2:30 PM)"), "12h")
        self.time_format_combo.addItem(self.tr("24-hour (14:30)"), "24h")
        time_layout.addRow(self.tr("Time format:"), self.time_format_combo)

        layout.addWidget(time_group)

        # Behavior group
        behavior_group = QGroupBox(self.tr("Behavior"))
        behavior_layout = QFormLayout(behavior_group)
        self.close_to_tray_check = QCheckBox(self.tr("Minimize to system tray when closed"))
        behavior_layout.addRow(self.close_to_tray_check)
        self.start_minimized_to_tray_check = QCheckBox(self.tr("Start minimized to system tray"))
        self.start_minimized_to_tray_check.setToolTip(
            self.tr(
                "Launch hidden in the system tray. If no tray is available, "
                "the window starts minimized instead."
            )
        )
        behavior_layout.addRow(self.start_minimized_to_tray_check)
        layout.addWidget(behavior_group)

        # Preview note
        note = QLabel(self.tr("Theme changes are applied immediately."))
        note.setStyleSheet(_NOTE_STYLE)
        layout.addWidget(note)

        layout.addStretch()

        return widget

    def _create_pomodoro_tab(self) -> QWidget:
        """Create the Focus Timer settings tab."""
        widget = QWidget()
        layout = QVBoxLayout(widget)

        group = QGroupBox(self.tr("Focus Timer"))
        form = QFormLayout(group)

        self.work_duration_spin = QSpinBox()
        self.work_duration_spin.setRange(1, 120)
        self.work_duration_spin.setSuffix(self.tr(" minutes"))
        form.addRow(self.tr("Work duration:"), self.work_duration_spin)

        self.break_duration_spin = QSpinBox()
        self.break_duration_spin.setRange(1, 30)
        self.break_duration_spin.setSuffix(self.tr(" minutes"))
        form.addRow(self.tr("Break duration:"), self.break_duration_spin)

        self.long_break_spin = QSpinBox()
        self.long_break_spin.setRange(5, 60)
        self.long_break_spin.setSuffix(self.tr(" minutes"))
        form.addRow(self.tr("Long break:"), self.long_break_spin)

        self.sessions_spin = QSpinBox()
        self.sessions_spin.setRange(2, 10)
        form.addRow(self.tr("Sessions before long break:"), self.sessions_spin)

        self.auto_break_check = QCheckBox(self.tr("Auto-start break after work session"))
        form.addRow("", self.auto_break_check)

        layout.addWidget(group)

        # Sound notifications group
        sound_group = QGroupBox(self.tr("Sound Notifications"))
        sound_form = QFormLayout(sound_group)

        self.sound_enabled_check = QCheckBox(self.tr("Enable sound notifications"))
        sound_form.addRow("", self.sound_enabled_check)

        volume_layout = QHBoxLayout()
        self.sound_volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.sound_volume_slider.setRange(0, 100)
        self.sound_volume_label = QLabel("50%")
        self.sound_volume_label.setFixedWidth(40)
        volume_layout.addWidget(self.sound_volume_slider)
        volume_layout.addWidget(self.sound_volume_label)
        sound_form.addRow(self.tr("Volume:"), volume_layout)

        self.sound_enabled_check.stateChanged.connect(
            lambda state: self.sound_volume_slider.setEnabled(bool(state))
        )
        self.sound_volume_slider.valueChanged.connect(
            lambda val: self.sound_volume_label.setText(f"{val}%")
        )

        layout.addWidget(sound_group)

        # Daily goal group
        goal_group = QGroupBox(self.tr("Daily Goal"))
        goal_form = QFormLayout(goal_group)

        self.daily_goal_spin = QSpinBox()
        self.daily_goal_spin.setRange(0, 24)
        self.daily_goal_spin.setSuffix(self.tr(" sessions"))
        self.daily_goal_spin.setSpecialValueText(self.tr("Disabled"))
        goal_form.addRow(self.tr("Daily target:"), self.daily_goal_spin)

        self.milestone_check = QCheckBox(self.tr("Show milestone celebrations"))
        goal_form.addRow("", self.milestone_check)

        layout.addWidget(goal_group)

        # Stopwatch group
        sw_group = QGroupBox(self.tr("Stopwatch"))
        sw_form = QFormLayout(sw_group)

        self.sw_min_session_spin = QSpinBox()
        self.sw_min_session_spin.setRange(0, 300)
        self.sw_min_session_spin.setSingleStep(10)
        self.sw_min_session_spin.setSuffix(self.tr(" seconds"))
        self.sw_min_session_spin.setSpecialValueText(self.tr("Record all"))
        self.sw_min_session_spin.setToolTip(
            self.tr("Sessions shorter than this are discarded (0 = record everything)")
        )
        sw_form.addRow(self.tr("Minimum session:"), self.sw_min_session_spin)

        self.sw_idle_timeout_spin = QSpinBox()
        self.sw_idle_timeout_spin.setRange(0, 120)
        self.sw_idle_timeout_spin.setSingleStep(5)
        self.sw_idle_timeout_spin.setSuffix(self.tr(" minutes"))
        self.sw_idle_timeout_spin.setSpecialValueText(self.tr("Disabled"))
        self.sw_idle_timeout_spin.setToolTip(
            self.tr("Auto-pause stopwatch after no keyboard/mouse activity (0 = disabled)")
        )
        sw_form.addRow(self.tr("Auto-pause after idle:"), self.sw_idle_timeout_spin)

        self.sw_status_bar_check = QCheckBox(self.tr("Show elapsed time in status bar"))
        sw_form.addRow("", self.sw_status_bar_check)

        self.sw_sound_check = QCheckBox(self.tr("Play sound when session is recorded"))
        sw_form.addRow("", self.sw_sound_check)

        layout.addWidget(sw_group)
        layout.addStretch()

        return widget

    def _create_time_blocks_tab(self) -> QWidget:
        """Create the Time Blocks settings tab."""
        widget = QWidget()
        layout = QVBoxLayout(widget)

        group = QGroupBox(self.tr("Canonical Time Block Ranges"))
        form = QFormLayout(group)

        self._tb_morning_start = QSpinBox()
        self._tb_morning_start.setRange(0, 23)
        self._tb_morning_start.setSuffix(":00")
        form.addRow(self.tr("Morning starts:"), self._tb_morning_start)

        self._tb_morning_end = QSpinBox()
        self._tb_morning_end.setRange(0, 23)
        self._tb_morning_end.setSuffix(":00")
        form.addRow(self.tr("Morning ends:"), self._tb_morning_end)

        self._tb_afternoon_start = QSpinBox()
        self._tb_afternoon_start.setRange(0, 23)
        self._tb_afternoon_start.setSuffix(":00")
        form.addRow(self.tr("Afternoon starts:"), self._tb_afternoon_start)

        self._tb_afternoon_end = QSpinBox()
        self._tb_afternoon_end.setRange(0, 23)
        self._tb_afternoon_end.setSuffix(":00")
        form.addRow(self.tr("Afternoon ends:"), self._tb_afternoon_end)

        self._tb_evening_start = QSpinBox()
        self._tb_evening_start.setRange(0, 23)
        self._tb_evening_start.setSuffix(":00")
        form.addRow(self.tr("Evening starts:"), self._tb_evening_start)

        self._tb_evening_end = QSpinBox()
        self._tb_evening_end.setRange(0, 23)
        self._tb_evening_end.setSuffix(":00")
        form.addRow(self.tr("Evening ends:"), self._tb_evening_end)

        self._tb_night_start = QSpinBox()
        self._tb_night_start.setRange(0, 23)
        self._tb_night_start.setSuffix(":00")
        form.addRow(self.tr("Night starts:"), self._tb_night_start)

        self._tb_night_end = QSpinBox()
        self._tb_night_end.setRange(0, 23)
        self._tb_night_end.setSuffix(":00")
        form.addRow(self.tr("Night ends:"), self._tb_night_end)

        layout.addWidget(group)

        note = QLabel(
            self.tr(
                "Early/late subdivisions are derived automatically as halves.\n"
                "Noon (11:30-12:30) and midnight (23:30-00:30) are fixed."
            )
        )
        note.setStyleSheet(_NOTE_STYLE)
        layout.addWidget(note)

        layout.addStretch()
        return widget

    def _create_notifications_tab(self) -> QWidget:
        """Create the Notifications settings tab."""
        widget = QWidget()
        layout = QVBoxLayout(widget)

        general_group = QGroupBox(self.tr("General"))
        general_form = QFormLayout(general_group)
        self._notif_enabled = QCheckBox(self.tr("Enable task notifications"))
        general_form.addRow(self._notif_enabled)
        layout.addWidget(general_group)

        # Daily summary
        self._notif_summary_group = QGroupBox(self.tr("Daily summary"))
        self._notif_summary_form = QFormLayout(self._notif_summary_group)
        self._notif_summary_enabled = QCheckBox(self.tr("Show a daily summary"))
        self._notif_summary_form.addRow(self._notif_summary_enabled)
        self._notif_summary_time = QTimeEdit()
        self._notif_summary_time.setAccessibleName(self.tr("Daily summary time"))
        self._notif_summary_time_label = QLabel(self.tr("Time:"))
        self._notif_summary_form.addRow(self._notif_summary_time_label, self._notif_summary_time)
        self._notif_summary_hint = self._make_notification_hint()
        self._notif_summary_form.addRow("", self._notif_summary_hint)
        layout.addWidget(self._notif_summary_group)

        # Evening preview
        self._notif_preview_group = QGroupBox(self.tr("Evening preview"))
        self._notif_preview_form = QFormLayout(self._notif_preview_group)
        self._notif_preview_enabled = QCheckBox(self.tr("Show an evening preview of tomorrow"))
        self._notif_preview_enabled.setToolTip(
            self.tr(
                "How many tasks are due the next day, and the first with a time. "
                "Nothing is shown when nothing is due."
            )
        )
        self._notif_preview_form.addRow(self._notif_preview_enabled)
        self._notif_preview_time = QTimeEdit()
        self._notif_preview_time.setAccessibleName(self.tr("Evening preview time"))
        self._notif_preview_time_label = QLabel(self.tr("Time:"))
        self._notif_preview_form.addRow(self._notif_preview_time_label, self._notif_preview_time)
        self._notif_preview_hint = self._make_notification_hint()
        self._notif_preview_form.addRow("", self._notif_preview_hint)
        layout.addWidget(self._notif_preview_group)

        # Timed reminders
        self._notif_timed_group = QGroupBox(self.tr("Timed reminders"))
        timed_form = QFormLayout(self._notif_timed_group)
        self._notif_lead_enabled = QCheckBox(self.tr("Remind ahead of a timed task"))
        timed_form.addRow(self._notif_lead_enabled)
        self._notif_lead_minutes = QSpinBox()
        self._notif_lead_minutes.setRange(*LEAD_MINUTES_RANGE)
        self._notif_lead_minutes.setSuffix(self.tr(" min"))
        self._notif_lead_minutes.setAccessibleName(self.tr("Reminder lead time in minutes"))
        self._notif_lead_minutes_label = QLabel(self.tr("How far ahead:"))
        timed_form.addRow(self._notif_lead_minutes_label, self._notif_lead_minutes)
        self._notif_due_now = QComboBox()
        self._notif_due_now.addItem(self.tr("Alert for deadlines only"), "deadlines")
        self._notif_due_now.addItem(self.tr("Alert for every timed task"), "all")
        self._notif_due_now.addItem(self.tr("No alert"), "off")
        self._notif_due_now.setToolTip(
            self.tr(
                "A deadline is a task with a single due time. A task with an end "
                "time or a meeting link is an event, which is already under way "
                "when its start time arrives."
            )
        )
        timed_form.addRow(self.tr("At the due time:"), self._notif_due_now)
        # Snooze on a reminder's notification puts it off this long (#60).
        self._notif_snooze_minutes = QComboBox()
        for minutes in SNOOZE_MINUTES_CHOICES:
            self._notif_snooze_minutes.addItem(
                self.tr("{minutes} min").format(minutes=minutes), minutes
            )
        self._notif_snooze_minutes.setAccessibleName(self.tr("Snooze length in minutes"))
        self._notif_snooze_minutes.setToolTip(
            self.tr("How long Snooze on a reminder's notification puts it off")
        )
        timed_form.addRow(self.tr("Snooze for:"), self._notif_snooze_minutes)
        layout.addWidget(self._notif_timed_group)

        # Quiet time
        self._notif_quiet_group = QGroupBox(self.tr("Quiet time"))
        self._notif_quiet_form = QFormLayout(self._notif_quiet_group)
        self._notif_quiet_enabled = QCheckBox(self.tr("Quiet hours"))
        self._notif_quiet_enabled.setToolTip(
            self.tr(
                "The daily summary and reports of missed tasks wait until quiet hours end. "
                "The evening preview is not shown during them."
            )
        )
        self._notif_quiet_form.addRow(self._notif_quiet_enabled)
        self._notif_quiet_start = QTimeEdit()
        self._notif_quiet_start.setAccessibleName(self.tr("Quiet hours start"))
        self._notif_quiet_end = QTimeEdit()
        self._notif_quiet_end.setAccessibleName(self.tr("Quiet hours end"))
        self._notif_quiet_until_label = QLabel(self.tr("until"))
        quiet_times = QHBoxLayout()
        quiet_times.addWidget(self._notif_quiet_start)
        quiet_times.addWidget(self._notif_quiet_until_label)
        quiet_times.addWidget(self._notif_quiet_end)
        quiet_times.addStretch(1)
        self._notif_quiet_from_label = QLabel(self.tr("From:"))
        self._notif_quiet_form.addRow(self._notif_quiet_from_label, quiet_times)
        self._notif_quiet_hint = self._make_notification_hint()
        self._notif_quiet_form.addRow("", self._notif_quiet_hint)
        self._notif_quiet_allow_timed = QCheckBox(
            self.tr("Still deliver timed reminders during quiet hours")
        )
        self._notif_quiet_form.addRow("", self._notif_quiet_allow_timed)
        self._notif_hold_during_focus = QCheckBox(
            self.tr("Hold the summary and preview while a focus session runs")
        )
        self._notif_hold_during_focus.setToolTip(
            self.tr(
                "Applies while a focus timer is in its work phase or the stopwatch "
                "is running. Timed reminders are delivered regardless."
            )
        )
        self._notif_quiet_form.addRow(self._notif_hold_during_focus)
        layout.addWidget(self._notif_quiet_group)

        note = QLabel(
            self.tr("Focus-session and milestone notifications are set on the Focus Timer tab.")
        )
        note.setWordWrap(True)
        note.setStyleSheet(_NOTE_STYLE)
        layout.addWidget(note)
        layout.addStretch()

        for toggle in (
            self._notif_enabled,
            self._notif_summary_enabled,
            self._notif_preview_enabled,
            self._notif_lead_enabled,
            self._notif_quiet_enabled,
        ):
            toggle.toggled.connect(self._update_notification_controls)
        for time_edit in (
            self._notif_summary_time,
            self._notif_preview_time,
            self._notif_quiet_start,
            self._notif_quiet_end,
        ):
            time_edit.timeChanged.connect(self._update_notification_controls)
        self.time_format_combo.currentIndexChanged.connect(self._update_notification_time_format)

        return widget

    def showEvent(self, a0) -> None:  # noqa: N802 — Qt override
        # A least width set on the dialog is also the most its layout
        # may ask for. The widest page sets the least width instead
        # where it needs more than the dialog's own.
        layout = self.layout()
        if layout is not None:
            self.setMinimumWidth(max(_LEAST_WIDTH, layout.minimumSize().width()))
        super().showEvent(a0)

    def _scrollable(self, page: QWidget, described: str) -> QScrollArea:
        """A tab's page in a scroll area.

        The area asks for the page's full height where the screen has
        it, and scrolls where it has not, or when the page grows
        afterward, as the Notifications page does when its hints show.
        """
        scroll = _FullHeightScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setAccessibleName(described)
        scroll.setWidget(page)
        return scroll

    def _make_notification_hint(self) -> QLabel:
        hint = QLabel()
        hint.setWordWrap(True)
        hint.setStyleSheet(_NOTE_STYLE)
        return hint

    def _notification_time_format(self) -> str:
        """The time-format setting as currently chosen in this dialog."""
        return self.time_format_combo.currentData() or "system"

    def _update_notification_time_format(self) -> None:
        """Show the time fields in the chosen 12- or 24-hour form."""
        # 14:30 is written with a "14" only on a 24-hour clock.
        twenty_four_hour = "14" in _format_time(time(14, 30), self._notification_time_format())
        display_format = "HH:mm" if twenty_four_hour else "h:mm AP"
        for time_edit in (
            self._notif_summary_time,
            self._notif_preview_time,
            self._notif_quiet_start,
            self._notif_quiet_end,
        ):
            time_edit.setDisplayFormat(display_format)
        self._update_notification_controls()

    def _update_notification_controls(self) -> None:
        """Gray out what a switched-off option governs, and refresh the hints."""
        enabled = self._notif_enabled.isChecked()
        for group in (
            self._notif_summary_group,
            self._notif_preview_group,
            self._notif_timed_group,
            self._notif_quiet_group,
        ):
            group.setEnabled(enabled)
        summary_enabled = self._notif_summary_enabled.isChecked()
        self._notif_summary_time.setEnabled(summary_enabled)
        self._notif_summary_time_label.setEnabled(summary_enabled)
        preview_enabled = self._notif_preview_enabled.isChecked()
        self._notif_preview_time.setEnabled(preview_enabled)
        self._notif_preview_time_label.setEnabled(preview_enabled)
        lead_enabled = self._notif_lead_enabled.isChecked()
        self._notif_lead_minutes.setEnabled(lead_enabled)
        self._notif_lead_minutes_label.setEnabled(lead_enabled)
        quiet_enabled = self._notif_quiet_enabled.isChecked()
        for control in (
            self._notif_quiet_from_label,
            self._notif_quiet_start,
            self._notif_quiet_until_label,
            self._notif_quiet_end,
            self._notif_quiet_allow_timed,
        ):
            control.setEnabled(quiet_enabled)

        settings = self._notification_settings_shown()
        quiet_start, quiet_end = settings.quiet_start, settings.quiet_end
        quiet_is_empty = settings.quiet_hours_enabled and quiet_start == quiet_end
        self._notif_quiet_hint.setText(
            self.tr("The start and end are the same, so there are no quiet hours.")
            if quiet_is_empty
            else ""
        )
        self._notif_quiet_form.setRowVisible(self._notif_quiet_hint, quiet_is_empty)

        policy = settings_from_config(self._config_with(settings))
        summary_is_quiet = settings.summary_enabled and in_quiet_hours(
            settings.summary_time, policy
        )
        self._notif_summary_hint.setText(
            self.tr("Inside quiet hours: delivered at {time}.").format(
                time=_format_time(quiet_end, self._notification_time_format())
            )
            if summary_is_quiet
            else ""
        )
        self._notif_summary_form.setRowVisible(self._notif_summary_hint, summary_is_quiet)

        preview_is_quiet = settings.preview_enabled and in_quiet_hours(
            settings.preview_time, policy
        )
        self._notif_preview_hint.setText(
            self.tr("Inside quiet hours: shown at {time}, before they start.").format(
                time=_format_time(effective_preview_time(policy), self._notification_time_format())
            )
            if preview_is_quiet
            else ""
        )
        self._notif_preview_form.setRowVisible(self._notif_preview_hint, preview_is_quiet)

    @staticmethod
    def _config_with(notifications: NotificationConfig) -> AppConfig:
        config = AppConfig()
        config.notifications = notifications
        return config

    def _notification_settings_shown(self) -> NotificationConfig:
        """The notification settings as the tab currently shows them."""

        def clock(time_edit: QTimeEdit) -> time:
            shown = time_edit.time()
            return time(shown.hour(), shown.minute())

        return NotificationConfig(
            enabled=self._notif_enabled.isChecked(),
            summary_enabled=self._notif_summary_enabled.isChecked(),
            summary_time=clock(self._notif_summary_time),
            preview_enabled=self._notif_preview_enabled.isChecked(),
            preview_time=clock(self._notif_preview_time),
            lead_enabled=self._notif_lead_enabled.isChecked(),
            lead_minutes=self._notif_lead_minutes.value(),
            due_now=self._notif_due_now.currentData() or "deadlines",
            quiet_hours_enabled=self._notif_quiet_enabled.isChecked(),
            quiet_start=clock(self._notif_quiet_start),
            quiet_end=clock(self._notif_quiet_end),
            quiet_allow_timed=self._notif_quiet_allow_timed.isChecked(),
            hold_during_focus=self._notif_hold_during_focus.isChecked(),
            snooze_minutes=self._notif_snooze_minutes.currentData() or 10,
        )

    def _show_notification_settings(self, notifications: NotificationConfig) -> None:
        """Fill the Notifications tab from the given settings."""

        def qtime(value: time) -> QTime:
            return QTime(value.hour, value.minute)

        self._notif_enabled.setChecked(notifications.enabled)
        self._notif_summary_enabled.setChecked(notifications.summary_enabled)
        self._notif_summary_time.setTime(qtime(notifications.summary_time))
        self._notif_preview_enabled.setChecked(notifications.preview_enabled)
        self._notif_preview_time.setTime(qtime(notifications.preview_time))
        self._notif_lead_enabled.setChecked(notifications.lead_enabled)
        self._notif_lead_minutes.setValue(notifications.lead_minutes)
        due_now_index = self._notif_due_now.findData(notifications.due_now)
        self._notif_due_now.setCurrentIndex(max(due_now_index, 0))
        self._notif_quiet_enabled.setChecked(notifications.quiet_hours_enabled)
        self._notif_quiet_start.setTime(qtime(notifications.quiet_start))
        self._notif_quiet_end.setTime(qtime(notifications.quiet_end))
        self._notif_quiet_allow_timed.setChecked(notifications.quiet_allow_timed)
        self._notif_hold_during_focus.setChecked(notifications.hold_during_focus)
        snooze_index = self._notif_snooze_minutes.findData(notifications.snooze_minutes)
        self._notif_snooze_minutes.setCurrentIndex(max(snooze_index, 0))
        self._update_notification_time_format()

    def _create_web_tab(self) -> QWidget:
        """Create the Web UI settings tab."""
        widget = QWidget()
        layout = QVBoxLayout(widget)

        group = QGroupBox(self.tr("Web Server"))
        form = QFormLayout(group)

        self.web_enabled_check = QCheckBox(self.tr("Enable Web UI"))
        form.addRow("", self.web_enabled_check)

        self.web_port_spin = QSpinBox()
        self.web_port_spin.setRange(1024, 65535)
        form.addRow(self.tr("Port:"), self.web_port_spin)

        self.web_bind_combo = QComboBox()
        self.web_bind_combo.addItem(self.tr("All interfaces (0.0.0.0)"), "0.0.0.0")
        self.web_bind_combo.addItem(self.tr("Localhost only (127.0.0.1)"), "127.0.0.1")
        form.addRow(self.tr("Bind:"), self.web_bind_combo)

        # TLS is always on — no user toggle (security requirement)
        tls_label = QLabel(self.tr("\U0001f512 All connections are encrypted (TLS)"))
        tls_label.setStyleSheet(f"color: palette(link); font-size: {font_px(11)}px;")
        form.addRow("", tls_label)

        # Pairing PIN display — 28 px font + 8 px padding needs an
        # explicit min-height because Qt's default sizeHint on a
        # styled QLabel with large font + padding undershoots and
        # clips the glyph descenders, especially on Linux. Uses the
        # MONO_FONT_FAMILIES stack rather than the CSS generic
        # "monospace" to avoid Qt's font-alias resolution cost and
        # the associated "Replace uses of missing font family"
        # warning on systems where "monospace" doesn't resolve to
        # an installed family.
        mono_css_pin = ", ".join(f'"{f}"' for f in MONO_FONT_FAMILIES)
        self.web_pin_label = QLabel("------")
        self.web_pin_label.setStyleSheet(
            f"font-size: 28px; font-weight: bold; font-family: {mono_css_pin};"
            " letter-spacing: 6px; padding: 8px; color: palette(link);"
        )
        self.web_pin_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.web_pin_label.setMinimumHeight(56)
        form.addRow(self.tr("Pairing PIN:"), self.web_pin_label)

        self.web_pin_hint = QLabel(self.tr("Enter this PIN on your phone to connect"))
        self.web_pin_hint.setStyleSheet(_NOTE_STYLE)
        form.addRow("", self.web_pin_hint)

        # Device count indicator
        self.web_device_count_label = QLabel(self.tr("0 devices paired"))
        self.web_device_count_label.setStyleSheet(f"font-size: {font_px(12)}px;")
        form.addRow(self.tr("Devices:"), self.web_device_count_label)

        self.web_revoke_btn = QPushButton(self.tr("Disconnect All Devices"))
        self.web_revoke_btn.setStyleSheet(f"color: {get_colors()['due_overdue']};")
        self.web_revoke_btn.clicked.connect(self._revoke_web_token)
        form.addRow("", self.web_revoke_btn)

        layout.addWidget(group)
        layout.addStretch()

        return widget

    def _load_settings(self) -> None:
        """Load current settings into the UI."""
        config = self._config

        # Sort order
        tier_values = [
            config.database.sort_tier1,
            config.database.sort_tier2,
            config.database.sort_tier3,
        ]
        tier_reverses = [
            config.database.sort_tier1_reverse,
            config.database.sort_tier2_reverse,
            config.database.sort_tier3_reverse,
        ]
        for combo, value in zip(self._sort_combos, tier_values, strict=True):
            combo.blockSignals(True)
            for i in range(combo.count()):
                if combo.itemData(i) == value:
                    combo.setCurrentIndex(i)
                    break
            combo.blockSignals(False)
        for check, rev in zip(self._sort_reverses, tier_reverses, strict=True):
            check.setChecked(rev)

        # View mode
        view_mode = config.database.view_mode
        for i in range(self._view_mode_combo.count()):
            if self._view_mode_combo.itemData(i) == view_mode:
                self._view_mode_combo.setCurrentIndex(i)
                break
        # Remember-last-view: syncing the checkbox also triggers
        # _on_remember_view_toggled which enables/disables the combo
        # to match the current behavior mode.
        self._remember_view_check.setChecked(config.database.remember_last_view)
        self._set_view_mode_enabled(not config.database.remember_last_view)

        # Network
        self.server_enabled_check.setChecked(config.server.enabled)
        self.server_address_edit.setText(config.server.address)
        self.server_port_spin.setValue(config.server.port)
        self.allow_pull_check.setChecked(config.server.allow_pull)
        self.allow_push_check.setChecked(config.server.allow_push)

        # Discovery
        self.discovery_enabled_check.setChecked(config.discovery.enabled)
        self.service_name_edit.setText(config.discovery.service_name)
        self.auto_sync_check.setChecked(config.discovery.auto_sync_trusted)

        # Sync
        self.auto_sync_delay_spin.setValue(config.discovery.auto_sync_delay)
        self.auto_sync_interval_spin.setValue(config.discovery.auto_sync_interval)

        # Appearance - block signals to prevent triggering theme change during load
        self.theme_combo.blockSignals(True)
        theme = config.appearance.theme
        for i in range(self.theme_combo.count()):
            if self.theme_combo.itemData(i) == theme:
                self.theme_combo.setCurrentIndex(i)
                break
        self.theme_combo.blockSignals(False)

        # Time format
        time_format = config.appearance.time_format
        for i in range(self.time_format_combo.count()):
            if self.time_format_combo.itemData(i) == time_format:
                self.time_format_combo.setCurrentIndex(i)
                break

        # Font
        self._show_interface_scale(config.appearance.interface_scale)

        font_setting = config.appearance.font
        self.font_combo.blockSignals(True)
        idx = self.font_combo.findData(font_setting)
        if idx >= 0:
            self.font_combo.setCurrentIndex(idx)
        else:
            # Saved custom family that's no longer installed — fall back
            # to "System default" and let the user re-pick on next save.
            self.font_combo.setCurrentIndex(0)
        self.font_combo.blockSignals(False)

        # Behavior
        self.close_to_tray_check.setChecked(config.appearance.close_to_tray)
        self.start_minimized_to_tray_check.setChecked(config.appearance.start_minimized_to_tray)

        # Pomodoro
        self.work_duration_spin.setValue(config.pomodoro.work_duration)
        self.break_duration_spin.setValue(config.pomodoro.break_duration)
        self.long_break_spin.setValue(config.pomodoro.long_break_duration)
        self.sessions_spin.setValue(config.pomodoro.sessions_before_long_break)
        self.auto_break_check.setChecked(config.pomodoro.auto_start_break)
        self.sound_enabled_check.setChecked(config.pomodoro.sound_enabled)
        self.sound_volume_slider.setValue(config.pomodoro.sound_volume)
        self.sound_volume_slider.setEnabled(config.pomodoro.sound_enabled)
        self.daily_goal_spin.setValue(config.pomodoro.daily_goal)
        self.milestone_check.setChecked(config.pomodoro.milestone_notifications)

        # Stopwatch
        self.sw_min_session_spin.setValue(config.stopwatch.minimum_session)
        self.sw_idle_timeout_spin.setValue(config.stopwatch.idle_timeout)
        self.sw_status_bar_check.setChecked(config.stopwatch.show_in_status_bar)
        self.sw_sound_check.setChecked(config.stopwatch.sound_on_stop)

        # Time blocks
        self._tb_morning_start.setValue(config.time_blocks.morning_start)
        self._tb_morning_end.setValue(config.time_blocks.morning_end)
        self._tb_afternoon_start.setValue(config.time_blocks.afternoon_start)
        self._tb_afternoon_end.setValue(config.time_blocks.afternoon_end)
        self._tb_evening_start.setValue(config.time_blocks.evening_start)
        self._tb_evening_end.setValue(config.time_blocks.evening_end)
        self._tb_night_start.setValue(config.time_blocks.night_start)
        self._tb_night_end.setValue(config.time_blocks.night_end)

        # Notifications
        self._show_notification_settings(config.notifications)

        # Web
        self.web_enabled_check.setChecked(config.web.enabled)
        self.web_port_spin.setValue(config.web.port)
        # TLS always on — no toggle to load
        bind_idx = self.web_bind_combo.findData(config.web.bind_address)
        if bind_idx >= 0:
            self.web_bind_combo.setCurrentIndex(bind_idx)
        # Show device count and pairing PIN from running web server
        parent = self.parent()
        web_server = getattr(parent, "_web_server", None) if parent else None
        if web_server is not None:
            devices = web_server.get_paired_devices()
            count = len(devices)
            self.web_device_count_label.setText(f"{count} device{'s' if count != 1 else ''} paired")
            self.web_pin_label.setText(web_server.pairing_pin)
        else:
            self.web_device_count_label.setText(self.tr("Server not running"))
            self.web_pin_label.setText(self.tr("Start web server to generate"))
            self.web_pin_label.setStyleSheet(
                f"font-size: {font_px(12)}px; color: palette(placeholder-text); padding: 8px;"
            )

    # ------------------------------------------------------------------
    # Interface size
    # ------------------------------------------------------------------

    def _screen_room_at_full_size(self) -> tuple[float, float] | None:
        """The room the screen has for a window, in pixels at 100%.

        The screen reports its room in the pixels of the size this run
        is drawn at; at 150% a screen of 1500 pixels reports 1000.
        """
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return None
        room = screen.availableGeometry()
        factor = interface_scale.active_factor()
        return room.width() * factor, room.height() * factor

    def _least_window_size(self) -> tuple[int, int] | None:
        """The least size of the main window, which has to fit the screen."""
        window = self.parentWidget()
        if window is None:
            return None
        least = window.minimumSizeHint().expandedTo(window.minimumSize())
        return least.width(), least.height()

    def _show_interface_scale(self, scale: int) -> None:
        """Show the stored size, and mark the sizes the screen has no room for."""
        room = self._screen_room_at_full_size()
        least = self._least_window_size()
        combo = self.interface_scale_combo
        combo.blockSignals(True)
        for index in range(combo.count()):
            offered = combo.itemData(index)
            text = f"{offered}%"
            if (
                room is not None
                and least is not None
                and not interface_scale.fits(offered, room, least)
            ):
                text = self.tr("{size}% (needs a larger screen)").format(size=offered)
            combo.setItemText(index, text)
        combo.setCurrentIndex(max(combo.findData(interface_scale.normalized(scale)), 0))
        combo.blockSignals(False)
        self._update_interface_scale_note()

    def _update_interface_scale_note(self) -> None:
        if interface_scale.source() == interface_scale.FROM_ENVIRONMENT:
            self.interface_scale_note.setText(
                self.tr(
                    "The environment variable QT_SCALE_FACTOR is set and decides the size. "
                    "This setting has no effect while it is."
                )
            )
            return
        now = round(interface_scale.active_factor() * 100)
        chosen = self.interface_scale_combo.currentData()
        if chosen == now:
            text = self.tr("Text, spacing and controls are drawn at this size.")
        elif chosen == self._config.appearance.interface_scale and interface_scale.overridden():
            # The run was started with --scale in place of this stored
            # size: accepting the dialog does not start it again.
            text = self.tr("Applies the next time PyTodo-Qt starts. Now at {now}%.").format(now=now)
        else:
            text = self.tr("PyTodo-Qt starts again to apply this size. Now at {now}%.").format(
                now=now
            )
        self.interface_scale_note.setText(text)

    def _save_settings(self) -> bool:
        """Save settings from UI to config."""
        config = self._config

        # Sort order
        config.database.sort_tier1 = self._sort_combos[0].currentData()
        config.database.sort_tier1_reverse = self._sort_reverses[0].isChecked()
        config.database.sort_tier2 = self._sort_combos[1].currentData()
        config.database.sort_tier2_reverse = self._sort_reverses[1].isChecked()
        config.database.sort_tier3 = self._sort_combos[2].currentData()
        config.database.sort_tier3_reverse = self._sort_reverses[2].isChecked()
        # Only write view_mode from the dropdown when the user has
        # opted out of remember-last-view. In remember mode the
        # dropdown is disabled and its value is whatever was last
        # persisted by a runtime view switch — overwriting it here
        # would clobber that on every Settings dialog save.
        config.database.remember_last_view = self._remember_view_check.isChecked()
        if not config.database.remember_last_view:
            config.database.view_mode = self._view_mode_combo.currentData()

        # Network
        config.server.enabled = self.server_enabled_check.isChecked()
        config.server.address = self.server_address_edit.text() or "0.0.0.0"
        config.server.port = self.server_port_spin.value()
        config.server.allow_pull = self.allow_pull_check.isChecked()
        config.server.allow_push = self.allow_push_check.isChecked()

        # Discovery
        config.discovery.enabled = self.discovery_enabled_check.isChecked()
        config.discovery.service_name = self.service_name_edit.text()
        config.discovery.auto_sync_trusted = self.auto_sync_check.isChecked()

        # Sync
        config.discovery.auto_sync_delay = self.auto_sync_delay_spin.value()
        config.discovery.auto_sync_interval = self.auto_sync_interval_spin.value()

        # Appearance
        old_theme = config.appearance.theme
        new_theme = self.theme_combo.currentData()
        config.appearance.theme = new_theme
        config.appearance.time_format = self.time_format_combo.currentData()
        old_scale = config.appearance.interface_scale
        new_scale = self.interface_scale_combo.currentData()
        config.appearance.interface_scale = new_scale

        old_font = config.appearance.font
        new_font = self.font_combo.currentData()
        config.appearance.font = new_font
        config.appearance.close_to_tray = self.close_to_tray_check.isChecked()
        config.appearance.start_minimized_to_tray = self.start_minimized_to_tray_check.isChecked()

        # Pomodoro
        config.pomodoro.work_duration = self.work_duration_spin.value()
        config.pomodoro.break_duration = self.break_duration_spin.value()
        config.pomodoro.long_break_duration = self.long_break_spin.value()
        config.pomodoro.sessions_before_long_break = self.sessions_spin.value()
        config.pomodoro.auto_start_break = self.auto_break_check.isChecked()
        config.pomodoro.sound_enabled = self.sound_enabled_check.isChecked()
        config.pomodoro.sound_volume = self.sound_volume_slider.value()
        config.pomodoro.daily_goal = self.daily_goal_spin.value()
        config.pomodoro.milestone_notifications = self.milestone_check.isChecked()

        # Stopwatch
        config.stopwatch.minimum_session = self.sw_min_session_spin.value()
        config.stopwatch.idle_timeout = self.sw_idle_timeout_spin.value()
        config.stopwatch.show_in_status_bar = self.sw_status_bar_check.isChecked()
        config.stopwatch.sound_on_stop = self.sw_sound_check.isChecked()

        # Time blocks
        config.time_blocks.morning_start = self._tb_morning_start.value()
        config.time_blocks.morning_end = self._tb_morning_end.value()
        config.time_blocks.afternoon_start = self._tb_afternoon_start.value()
        config.time_blocks.afternoon_end = self._tb_afternoon_end.value()
        config.time_blocks.evening_start = self._tb_evening_start.value()
        config.time_blocks.evening_end = self._tb_evening_end.value()
        config.time_blocks.night_start = self._tb_night_start.value()
        config.time_blocks.night_end = self._tb_night_end.value()

        # Notifications
        config.notifications = self._notification_settings_shown()

        # Web
        config.web.enabled = self.web_enabled_check.isChecked()
        config.web.port = self.web_port_spin.value()
        # TLS always on — no toggle to save
        config.web.bind_address = self.web_bind_combo.currentData() or "0.0.0.0"

        # Save to file
        if not self._config_manager.save():
            messages.warning(self, self.tr("Error"), self.tr("Failed to save settings."))
            return False

        # Apply theme if changed
        if old_theme != new_theme:
            apply_current_theme()
            self.theme_applied.emit()

        # Apply font if changed. QApplication.setFont() propagates to
        # every widget using QFont()-no-args inheritance; cached-QFont
        # holdouts (todo_table rows, status-bar timer) refresh on next
        # restart, which is what the hint label in the Font group says.
        if old_font != new_font:
            qapp = QApplication.instance()
            if isinstance(qapp, QApplication):
                apply_font_setting(qapp, new_font)

        logger.log.info("Settings saved")

        # Last, when everything is stored: the application may start
        # again in answer to this. A size that was left for later is
        # offered again; one that --scale stood in for is not, unless
        # it was changed here.
        if (
            new_scale != round(interface_scale.active_factor() * 100)
            and interface_scale.source() != interface_scale.FROM_ENVIRONMENT
            and (new_scale != old_scale or not interface_scale.overridden())
        ):
            self.interface_scale_changed.emit(new_scale)
        # The size chosen is the stored one now.
        self._update_interface_scale_note()
        return True

    def _copy_fingerprint(self) -> None:
        """Copy fingerprint to clipboard."""
        from PyQt6.QtWidgets import QApplication

        clipboard = QApplication.clipboard()
        if clipboard:
            clipboard.setText(self.fingerprint_edit.text())
            messages.information(
                self, self.tr("Copied"), self.tr("Fingerprint copied to clipboard.")
            )

    def _on_accept(self) -> None:
        """Handle OK button."""
        if self._save_settings():
            self.accept()

    def _on_apply(self) -> None:
        """Handle Apply button."""
        self._save_settings()

    def _revoke_web_token(self) -> None:
        """Revoke the web access token, disconnecting all devices."""
        parent = self.parent()
        web_server = getattr(parent, "_web_server", None) if parent else None
        if web_server is None:
            messages.information(self, self.tr("Info"), self.tr("Web server is not running."))
            return
        if (
            QMessageBox.question(
                self,
                self.tr("Disconnect All Devices"),
                self.tr(
                    "This will immediately disconnect all phones and tablets.\n"
                    "They will need to re-pair using a new PIN.\n\nContinue?"
                ),
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        count = web_server.revoke_all_devices()
        self.web_device_count_label.setText(self.tr("0 devices paired"))
        self.web_pin_label.setText(web_server.pairing_pin)
        # Update status bar PIN
        status_bar_widget = getattr(parent, "status_bar_widget", None)
        if status_bar_widget is not None:
            status_bar_widget.set_web_status(
                True, port=self._config.web.port, pin=web_server.pairing_pin
            )
        logger.log.info("Revoked %d device(s) from settings", count)

    def _on_theme_changed(self, index: int) -> None:
        """Handle theme combo box change - apply immediately."""
        new_theme = self.theme_combo.currentData()
        self._config.appearance.theme = new_theme
        apply_current_theme()
        self.theme_applied.emit()

    def reject(self) -> None:
        """Handle cancel - revert theme if changed."""
        current_theme = self._config.appearance.theme
        if current_theme != self._original_theme:
            self._config.appearance.theme = self._original_theme
            apply_current_theme()
            self.theme_applied.emit()
        super().reject()
