"""add_todo.py

Dialog for adding a new to-do item.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ...core.config import get_config
from ...core.logger import Logger
from ...core.models import TodoItem, recurrence_start
from ...core.nlp_parser import EntityKind, ParseResult, parse, replace_or_append_category
from .. import messages
from ..dropdowns import ComboBox
from ..styles.themes import border_color, font_px
from ..widgets.advance_reminder import AdvanceReminderEditor
from ..widgets.smart_input import SmartInputWidget
from ..widgets.time_combo import TimeComboBox

if TYPE_CHECKING:
    pass


logger = Logger(__name__)

# The day lengths are counted from to compare them: "for 2 weeks" is the
# same whatever day it starts on.
_ANY_FIRST_DAY = date(2000, 1, 1)

# The fields that keep what was set by hand until the line says something
# else about them, in the order they are written: the time needs a date,
# and the end of a repeat needs the repeat.
_KEPT_FIELDS = (
    "due_date",
    "due_time",
    "due_time_end",
    "event_date",
    "recurrence",
    "recurrence_end",
)


class AddTodoDialog(QDialog):
    """Dialog for adding a new to-do item."""

    def __init__(
        self,
        parent=None,
        *,
        known_tags: list[str] | None = None,
        columns: list[str] | None = None,
        selected_column: str | None = None,
        default_due_date: date | None = None,
        default_due_time: time | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(self.tr("Add Todo"))
        self.setAccessibleName(self.tr("Add Todo"))
        self.setMinimumWidth(720)

        self._item: TodoItem | None = None
        self._subtask_reminders: list[str] = []
        self._advanced_shown = False
        self._syncing = False
        # What the discrete fields were last set to from the input line,
        # by field. While Advanced is open a field follows the line only
        # when its entry here changes, so one set by hand is left alone
        # until the line says something new about it.
        self._parsed_values: dict[str, Any] = {}
        self._parsed_result: ParseResult | None = None
        # Those of _KEPT_FIELDS changed in the Advanced section itself,
        # each with the line at that moment and what was set. The line
        # is compared with that one, so a value replaced by a half-typed
        # word ("mon" of "monthly") comes back with the whole word. Read
        # only while Advanced is open: opening it sets every field from
        # the line, which empties this.
        self._set_by_hand: dict[str, tuple[str, tuple[Any, ...]]] = {}
        # Those of them that show what was set, and not what the line says.
        self._held: set[str] = set()
        self._columns: list[str] = list(columns) if columns else []
        self._selected_column: str | None = selected_column
        # When the dialog is launched by clicking an empty calendar cell,
        # the cell's date and (for hour-grid cells) hour are passed here as
        # defaults. The smart-input parse-result still wins if the user
        # types a date/time in the reminder text — these are fallbacks for
        # the case where the user types a bare reminder.
        self._default_due_date: date | None = default_due_date
        self._default_due_time: time | None = default_due_time
        self._setup_ui()
        self._apply_cell_launch_defaults()
        self._clamp_to_screen()

        self._update_due_date_supplied()
        if known_tags:
            self._smart_input.set_known_tags(known_tags)

    def _apply_cell_launch_defaults(self) -> None:
        """Push ``default_due_date`` / ``default_due_time`` into the discrete
        Advanced fields so the Advanced section reflects the empty-cell
        launch context if the user opens it. Idempotent and safe to call
        before any user interaction."""
        if self._default_due_date is not None:
            self.due_date_checkbox.setChecked(True)
            self.due_date_edit.setDate(
                QDate(
                    self._default_due_date.year,
                    self._default_due_date.month,
                    self._default_due_date.day,
                )
            )
        # The due-time checkbox is gated on the due-date checkbox via
        # _on_due_date_toggled — only enable Time when Date is set.
        if self._default_due_time is not None and self._default_due_date is not None:
            self.due_time_checkbox.setChecked(True)
            self.due_time_edit.set_time(self._default_due_time)

    def _setup_ui(self) -> None:
        """Set up the dialog UI."""
        layout = QVBoxLayout(self)

        # Smart input widget (always visible)
        self._smart_input = SmartInputWidget(default_recurrence_date=self._default_due_date)
        self._smart_input.parse_changed.connect(self._on_smart_parse_changed)
        self._smart_input.accepted.connect(self._on_accept)
        layout.addWidget(self._smart_input)

        # Quick-action trigger buttons (Priority / Date / Tag / Recurrence).
        # Each button pops a small preset menu; selecting a preset
        # inserts the corresponding NLP token into the smart input
        # (via replace_or_append_category), so the user sees what the
        # parser would have parsed from typing it manually. Keeps the
        # NLP-first flow intact while giving click-driven users a
        # discoverable entry point for the common categories.
        layout.addWidget(self._build_quick_actions_row())

        # Advanced toggle. QToolButton with checkable=True + autoRaise gives
        # a visually flat surface that still participates in the tab chain
        # and reports its expanded/collapsed state via accessible state. The
        # earlier QLabel-with-linkActivated implementation was visually
        # identical but unreachable for keyboard-only users (#47): QLabel
        # does not accept focus and HTML links inside it are not in the tab
        # chain, so every Advanced field below sat behind an invisible
        # mouse-only gate.
        self._advanced_toggle = QToolButton()
        self._advanced_toggle.setCheckable(True)
        self._advanced_toggle.setAutoRaise(True)
        self._advanced_toggle.setText(self.tr("Advanced ▶"))
        self._advanced_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._advanced_toggle.setAccessibleName(self.tr("Advanced fields"))
        self._advanced_toggle.setAccessibleDescription(
            self.tr("Show or hide additional task fields")
        )
        self._advanced_toggle.toggled.connect(self._on_toggle_advanced)
        toggle_row = QHBoxLayout()
        toggle_row.setContentsMargins(0, 0, 0, 0)
        toggle_row.addWidget(self._advanced_toggle)
        toggle_row.addStretch()
        layout.addLayout(toggle_row)

        # Advanced container (hidden by default, scrollable)
        self._advanced_scroll = QScrollArea()
        self._advanced_scroll.setWidgetResizable(True)
        self._advanced_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._advanced_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._advanced_scroll.setVisible(False)
        self._advanced_scroll.setAccessibleName(self.tr("Advanced fields"))

        self._advanced_container = QWidget()
        self._advanced_scroll.setWidget(self._advanced_container)

        # Main vertical layout inside advanced container
        adv_layout = QVBoxLayout(self._advanced_container)

        # --- Top-level fields (no group) ---
        top_form = QFormLayout()
        top_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        self.reminder_edit = QLineEdit()
        self.reminder_edit.setPlaceholderText(self.tr("Enter reminder text..."))
        top_form.addRow(self.tr("Re&minder:"), self.reminder_edit)

        self.priority_combo = ComboBox()
        self.priority_combo.addItem(self.tr("High"), 1)
        self.priority_combo.addItem(self.tr("Normal"), 2)
        self.priority_combo.addItem(self.tr("Low"), 3)
        self.priority_combo.setCurrentIndex(1)
        top_form.addRow(self.tr("&Priority:"), self.priority_combo)

        # Kanban board column. Populated from the caller's list of
        # columns; pre-selected to `selected_column` when provided (the
        # "+" button in a specific kanban column passes this so the
        # user sees their implicit choice). When no columns list is
        # provided (e.g. unit tests without kanban state), the combo
        # is hidden entirely and _on_accept skips writing board_column.
        self.board_column_combo = ComboBox()
        if self._columns:
            for col_name in self._columns:
                self.board_column_combo.addItem(col_name, col_name)
            if self._selected_column and self._selected_column in self._columns:
                self.board_column_combo.setCurrentIndex(self._columns.index(self._selected_column))
            else:
                self.board_column_combo.setCurrentIndex(0)
            top_form.addRow(self.tr("Co&lumn:"), self.board_column_combo)

        adv_layout.addLayout(top_form)

        # --- Scheduling group ---
        sched_group = QGroupBox(self.tr("Schedulin&g"))
        sched_form = QFormLayout(sched_group)

        due_date_layout = QHBoxLayout()
        self.due_date_checkbox = QCheckBox(self.tr("Set due date"))
        self.due_date_checkbox.stateChanged.connect(self._on_due_date_toggled)
        self.due_date_edit = QDateEdit()
        self.due_date_edit.setCalendarPopup(True)
        self.due_date_edit.setDate(QDate.currentDate())
        self.due_date_edit.setEnabled(False)
        self.due_date_edit.setAccessibleName(self.tr("Due date"))
        self.due_date_edit.dateChanged.connect(self._on_due_date_edited)
        due_date_layout.addWidget(self.due_date_checkbox)
        due_date_layout.addWidget(self.due_date_edit, 1)
        sched_form.addRow(self.tr("Due Date:"), due_date_layout)

        due_time_layout = QHBoxLayout()
        self.due_time_checkbox = QCheckBox(self.tr("Set due time"))
        self.due_time_checkbox.setEnabled(False)
        self.due_time_checkbox.stateChanged.connect(self._on_due_time_toggled)
        self.due_time_edit = TimeComboBox()
        self.due_time_edit.setEnabled(False)
        self.due_time_edit.default_to_next_hour()
        self.due_time_edit.setAccessibleName(self.tr("Due time start"))
        self.due_time_edit.currentTextChanged.connect(self._on_due_time_edited)
        due_time_layout.addWidget(self.due_time_checkbox)
        due_time_layout.addWidget(self.due_time_edit, 1)
        sched_form.addRow(self.tr("Due Time:"), due_time_layout)

        # Due Time End — pairs with Due Time to form a window. Only
        # interactive when Due Time is set, since a window without a
        # start has no meaning. The parser already extracts this field
        # from "from X to Y" / "between X and Y" phrases; this UI gives
        # users an explicit non-NLP path.
        due_time_end_layout = QHBoxLayout()
        self.due_time_end_checkbox = QCheckBox(self.tr("Set end time"))
        self.due_time_end_checkbox.setEnabled(False)
        self.due_time_end_checkbox.stateChanged.connect(self._on_due_time_end_toggled)
        self.due_time_end_edit = TimeComboBox()
        self.due_time_end_edit.setEnabled(False)
        self.due_time_end_edit.default_to_next_hour()
        self.due_time_end_edit.setAccessibleName(self.tr("Due time end"))
        self.due_time_end_edit.currentTextChanged.connect(self._on_due_time_end_edited)
        due_time_end_layout.addWidget(self.due_time_end_checkbox)
        due_time_end_layout.addWidget(self.due_time_end_edit, 1)
        sched_form.addRow(self.tr("End Time:"), due_time_end_layout)

        self.time_block_combo = ComboBox()
        self.time_block_combo.setAccessibleName(self.tr("Time block"))
        self.time_block_combo.addItem(self.tr("None"), "")
        for block_id, label in [
            ("early_morning", "Early Morning"),
            ("morning", "Morning"),
            ("late_morning", "Late Morning"),
            ("noon", "Noon"),
            ("early_afternoon", "Early Afternoon"),
            ("afternoon", "Afternoon"),
            ("late_afternoon", "Late Afternoon"),
            ("early_evening", "Early Evening"),
            ("evening", "Evening"),
            ("late_evening", "Late Evening"),
            ("night", "Night"),
            ("late_night", "Late Night"),
            ("midnight", "Midnight"),
        ]:
            self.time_block_combo.addItem(self.tr(label), block_id)
        sched_form.addRow(self.tr("&Time Block:"), self.time_block_combo)

        event_date_layout = QHBoxLayout()
        self.event_date_checkbox = QCheckBox(self.tr("Set event date"))
        self.event_date_checkbox.stateChanged.connect(self._on_event_date_toggled)
        self.event_date_edit = QDateEdit()
        self.event_date_edit.setCalendarPopup(True)
        self.event_date_edit.setDate(QDate.currentDate())
        self.event_date_edit.setEnabled(False)
        self.event_date_edit.setAccessibleName(self.tr("Event date"))
        self.event_date_edit.dateChanged.connect(self._on_event_date_edited)
        event_date_layout.addWidget(self.event_date_checkbox)
        event_date_layout.addWidget(self.event_date_edit, 1)
        sched_form.addRow(self.tr("Event Date:"), event_date_layout)

        # Advance reminder — a line in the daily summary on the days
        # before the due date. Meaningless without a due date, so the
        # row follows the due-date checkbox.
        self.advance_reminder_editor = AdvanceReminderEditor()
        self.advance_reminder_editor.setEnabled(False)
        self.advance_reminder_editor.setToolTip(
            self.tr("Mentions the task in the daily summary on the days before it is due.")
        )
        self._advance_reminder_label = QLabel(self.tr("Rem&ind ahead:"))
        self._advance_reminder_label.setBuddy(self.advance_reminder_editor.cadence_combo)
        self._advance_reminder_label.setEnabled(False)
        sched_form.addRow(self._advance_reminder_label, self.advance_reminder_editor)
        # Advance reminders have no notification of their own.
        self._advance_reminder_note = QLabel(
            self.tr("The daily summary is off in Preferences, so this will not be shown.")
        )
        self._advance_reminder_note.setWordWrap(True)
        self._advance_reminder_note.setStyleSheet(
            "color: palette(placeholder-text); font-style: italic;"
        )
        sched_form.addRow("", self._advance_reminder_note)
        notifications = get_config().notifications
        sched_form.setRowVisible(
            self._advance_reminder_note,
            not (notifications.enabled and notifications.summary_enabled),
        )

        adv_layout.addWidget(sched_group)

        # --- Estimated Duration group ---
        dur_group = QGroupBox(self.tr("Estimated &Duration"))
        dur_form = QFormLayout(dur_group)

        dur_layout = QHBoxLayout()
        self.duration_value_spin = QSpinBox()
        self.duration_value_spin.setRange(0, 9999)
        self.duration_value_spin.setValue(0)
        self.duration_value_spin.setSpecialValueText(self.tr("None"))
        self.duration_value_spin.setAccessibleName(self.tr("Duration value"))
        self.duration_value_spin.setAccessibleDescription(
            self.tr("Duration value — paired with the unit selector to its right")
        )
        dur_layout.addWidget(self.duration_value_spin, 1)

        self.duration_unit_combo = ComboBox()
        self.duration_unit_combo.setAccessibleName(self.tr("Duration unit"))
        self.duration_unit_combo.setAccessibleDescription(
            self.tr("Duration unit — paired with the value selector to its left")
        )
        self.duration_unit_combo.addItem(self.tr("Minutes"), 1)
        self.duration_unit_combo.addItem(self.tr("Hours"), 60)
        self.duration_unit_combo.addItem(self.tr("Days"), 1440)
        self.duration_unit_combo.addItem(self.tr("Weeks"), 10080)
        self.duration_unit_combo.addItem(self.tr("Months"), 43200)
        self.duration_unit_combo.addItem(self.tr("Years"), 525600)
        dur_layout.addWidget(self.duration_unit_combo)

        dur_form.addRow(self.tr("Duration:"), dur_layout)

        # Keep the raw spinbox for backward compat (hidden, used by sync logic)
        self.estimated_minutes_spin = QSpinBox()
        self.estimated_minutes_spin.setRange(0, 9999999)
        self.estimated_minutes_spin.setValue(0)
        self.estimated_minutes_spin.setVisible(False)

        adv_layout.addWidget(dur_group)

        # --- Focus Session group ---
        focus_group = QGroupBox(self.tr("&Focus Session"))
        focus_form = QFormLayout(focus_group)

        self.estimated_pomodoros_spin = QSpinBox()
        self.estimated_pomodoros_spin.setRange(0, 99)
        self.estimated_pomodoros_spin.setValue(0)
        self.estimated_pomodoros_spin.setSpecialValueText(self.tr("None"))
        focus_form.addRow(self.tr("&Sessions:"), self.estimated_pomodoros_spin)

        self.task_work_duration_spin = QSpinBox()
        self.task_work_duration_spin.setRange(0, 120)
        self.task_work_duration_spin.setValue(0)
        self.task_work_duration_spin.setSuffix(self.tr(" min"))
        self.task_work_duration_spin.setSpecialValueText(self.tr("Default"))
        focus_form.addRow(self.tr("Session Lengt&h:"), self.task_work_duration_spin)

        self.task_break_duration_spin = QSpinBox()
        self.task_break_duration_spin.setRange(0, 30)
        self.task_break_duration_spin.setValue(0)
        self.task_break_duration_spin.setSuffix(self.tr(" min"))
        self.task_break_duration_spin.setSpecialValueText(self.tr("Default"))
        focus_form.addRow(self.tr("&Break:"), self.task_break_duration_spin)

        self.task_long_break_spin = QSpinBox()
        self.task_long_break_spin.setRange(0, 60)
        self.task_long_break_spin.setValue(0)
        self.task_long_break_spin.setSuffix(self.tr(" min"))
        self.task_long_break_spin.setSpecialValueText(self.tr("Default"))
        focus_form.addRow(self.tr("Long Brea&k:"), self.task_long_break_spin)

        adv_layout.addWidget(focus_group)

        # --- Recurrence group ---
        rec_group = QGroupBox(self.tr("Recurre&nce"))
        rec_form = QFormLayout(rec_group)

        self.recurrence_checkbox = QCheckBox(self.tr("Repeat"))
        self.recurrence_checkbox.setAccessibleName(self.tr("Recurrence enabled"))
        self.recurrence_checkbox.stateChanged.connect(self._on_recurrence_toggled)

        recurrence_layout = QHBoxLayout()
        recurrence_layout.addWidget(QLabel(self.tr("Every")))

        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(1, 99999)
        self.interval_spin.setValue(1)
        self.interval_spin.setEnabled(False)
        self.interval_spin.setAccessibleName(self.tr("Recurrence interval"))
        self.interval_spin.setAccessibleDescription(
            self.tr("Recurrence interval — paired with the unit selector to its right")
        )
        recurrence_layout.addWidget(self.interval_spin)

        self.type_combo = ComboBox()
        self.type_combo.setAccessibleName(self.tr("Recurrence unit"))
        self.type_combo.setAccessibleDescription(
            self.tr("Recurrence unit — paired with the interval value to its left")
        )
        self.type_combo.addItem(self.tr("Minute(s)"), "minutely")
        self.type_combo.addItem(self.tr("Day(s)"), "daily")
        self.type_combo.addItem(self.tr("Week(s)"), "weekly")
        self.type_combo.addItem(self.tr("Month(s)"), "monthly")
        self.type_combo.addItem(self.tr("Year(s)"), "yearly")
        self.type_combo.setCurrentIndex(1)
        self.type_combo.setEnabled(False)
        recurrence_layout.addWidget(self.type_combo)

        recurrence_row = QWidget()
        recurrence_row_layout = QHBoxLayout(recurrence_row)
        recurrence_row_layout.setContentsMargins(0, 0, 0, 0)
        recurrence_row_layout.addWidget(self.recurrence_checkbox)
        recurrence_row_layout.addLayout(recurrence_layout)
        recurrence_row_layout.addStretch()
        rec_form.addRow(self.tr("&Repeat:"), recurrence_row)

        self.end_never_radio = QRadioButton(self.tr("Never"))
        self.end_never_radio.setChecked(True)
        self.end_never_radio.setAccessibleName(self.tr("Ends never"))
        self.end_date_radio = QRadioButton(self.tr("On date"))
        self.end_date_radio.setAccessibleName(self.tr("Ends on date"))
        self.end_count_radio = QRadioButton(self.tr("After"))
        self.end_count_radio.setAccessibleName(self.tr("Ends after count"))

        end_group = QButtonGroup(self)
        end_group.addButton(self.end_never_radio)
        end_group.addButton(self.end_date_radio)
        end_group.addButton(self.end_count_radio)
        end_group.buttonClicked.connect(self._on_end_condition_changed)

        self.end_date_edit = QDateEdit()
        self.end_date_edit.setCalendarPopup(True)
        self.end_date_edit.setDate(QDate.currentDate().addMonths(3))
        self.end_date_edit.setEnabled(False)
        self.end_date_edit.setAccessibleName(self.tr("End date"))

        self.end_count_spin = QSpinBox()
        # "every minute for 20 hours" is 1200 times
        self.end_count_spin.setRange(1, 99999)
        self.end_count_spin.setValue(10)
        self.end_count_spin.setEnabled(False)
        self.end_count_spin.setAccessibleName(self.tr("End count"))

        # Last, as the values above are not set by hand.
        for radio in (self.end_never_radio, self.end_date_radio, self.end_count_radio):
            radio.toggled.connect(self._on_recurrence_end_edited)
        self.end_date_edit.dateChanged.connect(self._on_recurrence_end_edited)
        self.end_count_spin.valueChanged.connect(self._on_recurrence_end_edited)
        self.interval_spin.valueChanged.connect(self._on_recurrence_edited)
        self.type_combo.currentIndexChanged.connect(self._on_recurrence_edited)

        end_layout = QHBoxLayout()
        end_layout.addWidget(self.end_never_radio)
        end_layout.addWidget(self.end_date_radio)
        end_layout.addWidget(self.end_date_edit)
        end_layout.addWidget(self.end_count_radio)
        end_layout.addWidget(self.end_count_spin)
        end_layout.addWidget(QLabel(self.tr("times")))
        end_layout.addStretch()

        self.end_widget = QWidget()
        self.end_widget.setLayout(end_layout)
        self.end_widget.setEnabled(False)
        rec_form.addRow(self.tr("&Ends:"), self.end_widget)

        adv_layout.addWidget(rec_group)

        # --- Tags (standalone) ---
        tags_form = QFormLayout()
        self.tags_edit = QLineEdit()
        self.tags_edit.setPlaceholderText(self.tr("e.g. @work, @errands, @quick"))
        self.tags_edit.setToolTip(self.tr("Comma-separated tags (@ prefix added automatically)"))
        tags_form.addRow(self.tr("T&ags:"), self.tags_edit)
        adv_layout.addLayout(tags_form)

        # --- Subtasks (standalone) ---
        subtasks_form = QFormLayout()
        self.subtasks_edit = QPlainTextEdit()
        self.subtasks_edit.setPlaceholderText(
            self.tr("One subtask per line\ne.g.\nbook flight\npack")
        )
        self.subtasks_edit.setToolTip(
            self.tr(
                "One subtask per line. Each line becomes a child task of the "
                "item being created. Inline syntax (parent: a, b, c) in the "
                "smart input populates this field automatically."
            )
        )
        # Cap visible height so the field doesn't dominate the dialog;
        # users can still enter many lines and scroll.
        fm = self.subtasks_edit.fontMetrics()
        self.subtasks_edit.setFixedHeight(int(fm.lineSpacing() * 4 + 12))
        subtasks_form.addRow(self.tr("S&ubtasks:"), self.subtasks_edit)
        adv_layout.addLayout(subtasks_form)

        adv_layout.addStretch()

        layout.addWidget(self._advanced_scroll, 1)  # stretch factor for scroll area

        # Button box
        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        button_box.accepted.connect(self._on_accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

        # Focus smart input
        self._smart_input.set_focus()

    def _on_toggle_advanced(self, checked: bool) -> None:
        """Slot for the advanced toggle button's `toggled` signal.

        Receives the new checked state directly from the button so the
        button is the single source of truth for the open/closed state;
        ``_advanced_shown`` mirrors it for the parse sync below.
        """
        self._advanced_shown = checked
        self._advanced_scroll.setVisible(checked)
        arrow = "\u25bc" if checked else "\u25b6"
        self._advanced_toggle.setText(self.tr("Advanced") + f" {arrow}")
        # Opening shows every field as the input line has it. From then
        # on only what the line changes is updated.
        if checked:
            self._sync_parsed_fields(self._smart_input.get_parse_result(), everything=True)
        self._update_due_date_supplied()
        self.adjustSize()
        self._clamp_to_screen()

    def _clamp_to_screen(self) -> None:
        """Resize dialog to fit screen, then center on parent window."""
        screen = self.screen()
        if not screen:
            return
        avail = screen.availableGeometry()
        # Fit within screen bounds
        max_h = int(avail.height() * 0.85)
        max_w = int(avail.width() * 0.6)
        w = max(self.minimumWidth(), min(self.sizeHint().width(), max_w))
        h = min(self.sizeHint().height(), max_h)
        self.resize(w, h)
        # Center on parent window
        parent = self.parentWidget()
        if parent:
            parent_geo = parent.geometry()
            cx = parent_geo.center().x() - w // 2
            cy = parent_geo.center().y() - h // 2
        else:
            cx = avail.center().x() - w // 2
            cy = avail.center().y() - h // 2
        # Clamp to screen edges
        cx = max(avail.left(), min(cx, avail.right() - w))
        cy = max(avail.top(), min(cy, avail.bottom() - h))
        self.move(cx, cy)

    def _date_for(self, result: ParseResult) -> date | None:
        """The due date for a parse result: the date written in the text,
        else the date of the calendar cell the dialog was launched from,
        else the date the parser inferred for a time or time block."""
        if result.due_date is not None and not result.due_date_inferred:
            return result.due_date
        if self._default_due_date is not None:
            return self._default_due_date
        return result.due_date

    def _time_for(self, result: ParseResult) -> time | None:
        """Inherit the cell's hour unless the text gives a time or time block."""
        if result.due_time is not None or result.due_time_block:
            return result.due_time
        return self._default_due_time

    def _on_smart_parse_changed(self, result: ParseResult) -> None:
        """Sync the input line's parse result to the discrete fields.

        With Advanced closed the fields mirror the line. With it open,
        the fields are what the task is built from and may have been
        set by hand, so only the fields the line has just changed are
        updated.
        """
        self._sync_parsed_fields(result, everything=not self._advanced_shown)

    def _parsed_field_values(self, result: ParseResult) -> dict[str, Any]:
        """What each discrete field is set to for a parse result.

        One entry per field, each complete in itself, so that two parse
        results can be compared field by field.
        """
        recurrence = None
        recurrence_end: tuple[date | None, int | None] = (None, None)
        if result.recurrence_type is not None:
            recurrence = (result.recurrence_type, result.recurrence_interval)
            recurrence_end = (
                result.recurrence_end_for(_ANY_FIRST_DAY),
                result.recurrence_end_count,
            )
        advance_reminder = (0, "none")
        if result.remind_before_days:
            advance_reminder = (result.remind_before_days, result.reminder_cadence)
        return {
            "reminder": result.reminder,
            "priority": result.priority,
            # Typing the cell's own date or hour after a hand edit
            # still counts as a change from the inherited value.
            "due_date": (
                self._date_for(result),
                any(s.kind == EntityKind.DATE for s in result.spans),
            ),
            "advance_reminder": advance_reminder,
            "due_time": (self._time_for(result), result.due_time is not None),
            # Only meaningful alongside a due time.
            "due_time_end": result.due_time_end if result.due_time is not None else None,
            "tags": tuple(result.tags),
            "subtasks": tuple(result.subtask_reminders),
            "pomodoros": result.pomodoro_estimate or 0,
            "estimate": result.estimated_minutes or 0,
            "work_duration": result.work_duration or 0,
            "time_block": result.due_time_block,
            "event_date": result.event_date,
            "recurrence": recurrence,
            "recurrence_end": recurrence_end,
        }

    def _said_anew(self, before: str, text: str) -> set[str]:
        """The fields about which ``text`` says something else than the
        line ``before``.

        Both are read at the same moment. "in 10 minutes" gives another
        time a minute later, and says the same.
        """
        if text == before:
            return set()
        now = datetime.now()
        old, new = (
            self._parsed_field_values(
                parse(line, now=now, default_recurrence_date=self._default_due_date)
            )
            for line in (before, text)
        )
        return {name for name, value in new.items() if old[name] != value}

    @staticmethod
    def _names_a_day(result: ParseResult, text: str) -> bool:
        """Whether the due date is written in ``text``: not inferred from
        a time, and not the day a repeat without one ("monthly") gets."""
        if result.due_date is None or result.due_date_inferred:
            return False
        if result.recurrence_type is None:
            return True
        # Such a repeat starts on any day it is given. "every monday"
        # starts on one of two days in a row at most.
        days = (_ANY_FIRST_DAY, _ANY_FIRST_DAY + timedelta(days=1))
        return any(parse(text, default_recurrence_date=day).due_date != day for day in days)

    def _fields_held(self, result: ParseResult, text: str) -> set[str]:
        """The fields set by hand about which the line says nothing else
        than it did at that moment."""
        said = {before: self._said_anew(before, text) for before, _ in self._set_by_hand.values()}
        held = {name for name, (before, _) in self._set_by_hand.items() if name not in said[before]}
        if "due_date" in self._set_by_hand and not self._names_a_day(result, text):
            held.add("due_date")
        if "recurrence" in held:
            before, (ticked, *_) = self._set_by_hand["recurrence"]
            ends = result.recurrence_end_date is not None or result.recurrence_end_count is not None
            if not ticked and ends and "recurrence_end" in said[before]:
                # "for 2 weeks" typed now asks for the repeat again.
                held.discard("recurrence")
        return held

    def _sync_parsed_fields(self, result: ParseResult, *, everything: bool) -> None:
        """Set the discrete fields from a parse result.

        ``everything`` sets them all. Otherwise only the fields whose
        value differs from the previous parse result are set, which
        leaves a field edited by hand as it is while the line is typed
        into, and lets the line take it back by saying something new.
        One of _KEPT_FIELDS shows what was set by hand again when the
        line no longer does.
        """
        if self._syncing:
            return
        text = self._smart_input.get_text()
        values = self._parsed_field_values(result)
        if everything:
            self._set_by_hand.clear()
            changed = set(values)
        else:
            changed = {
                name
                for name, value in values.items()
                if name not in self._parsed_values or self._parsed_values[name] != value
            }
        self._held = self._fields_held(result, text)
        # All that are not held, as one can have been unticked together
        # with the due date.
        changed = changed.union(_KEPT_FIELDS) - self._held
        self._parsed_values = values
        self._parsed_result = result

        self._syncing = True
        try:
            # First, as unticking the date unticks the time and the repeat.
            self._show_what_was_set("due_date")
            self._apply_parsed_fields(values, changed)
            for name in _KEPT_FIELDS[1:]:
                self._show_what_was_set(name)
        finally:
            self._syncing = False
        self._show_end_from_first_day()
        self._update_due_date_supplied()

    def _apply_parsed_fields(self, values: dict[str, Any], changed: set[str]) -> None:
        """Write the named fields of ``values`` into their widgets."""
        if "reminder" in changed:
            self.reminder_edit.setText(values["reminder"])

        if "priority" in changed:
            idx = self.priority_combo.findData(values["priority"])
            # No priority in the text, or one the combo lacks: Normal.
            self.priority_combo.setCurrentIndex(idx if idx >= 0 else 1)

        if "due_date" in changed:
            due_date, _ = values["due_date"]
            if due_date is not None:
                self.due_date_checkbox.setChecked(True)
                self.due_date_edit.setDate(QDate(due_date.year, due_date.month, due_date.day))
            else:
                self.due_date_checkbox.setChecked(False)

        # Shown whether or not there is a due date: the row is grayed
        # without one, and the reminder is kept only alongside one.
        if "advance_reminder" in changed:
            self.advance_reminder_editor.set_value(*values["advance_reminder"])

        if "due_time" in changed:
            due_time, _ = values["due_time"]
            if due_time is not None:
                self.due_time_checkbox.setChecked(True)
                self.due_time_edit.set_time(due_time)
            else:
                self.due_time_checkbox.setChecked(False)

        if "due_time_end" in changed:
            due_time_end: time | None = values["due_time_end"]
            if due_time_end is not None:
                self.due_time_end_checkbox.setChecked(True)
                self.due_time_end_edit.set_time(due_time_end)
            else:
                self.due_time_end_checkbox.setChecked(False)

        if "tags" in changed:
            self.tags_edit.setText(", ".join(values["tags"]))

        # Subtasks, one per line.
        if "subtasks" in changed:
            self.subtasks_edit.setPlainText("\n".join(values["subtasks"]))

        if "pomodoros" in changed:
            self.estimated_pomodoros_spin.setValue(values["pomodoros"])

        # Estimated duration — converted from minutes to a natural scale.
        if "estimate" in changed:
            minutes: int = values["estimate"]
            self.estimated_minutes_spin.setValue(minutes)
            if minutes > 0:
                self._set_duration_from_minutes(minutes)
            else:
                self.duration_value_spin.setValue(0)
                self.duration_unit_combo.setCurrentIndex(0)

        # Per-task session length.
        if "work_duration" in changed:
            self.task_work_duration_spin.setValue(values["work_duration"])

        if "time_block" in changed:
            idx = (
                self.time_block_combo.findData(values["time_block"]) if values["time_block"] else 0
            )
            if idx >= 0:
                self.time_block_combo.setCurrentIndex(idx)

        if "event_date" in changed:
            event_date: date | None = values["event_date"]
            if event_date is not None:
                self.event_date_checkbox.setChecked(True)
                self.event_date_edit.setDate(
                    QDate(event_date.year, event_date.month, event_date.day)
                )
            else:
                self.event_date_checkbox.setChecked(False)

        if "recurrence" in changed:
            if values["recurrence"] is not None:
                rec_type, interval = values["recurrence"]
                self.recurrence_checkbox.setChecked(True)
                self.interval_spin.setValue(interval)
                type_idx = self.type_combo.findData(rec_type)
                if type_idx >= 0:
                    self.type_combo.setCurrentIndex(type_idx)
            else:
                self.recurrence_checkbox.setChecked(False)

        # Apart from the repeat, so that "every 2 days" typed for "daily"
        # leaves an end set by hand. The date itself depends on the first
        # day: _show_end_from_first_day.
        if "recurrence_end" in changed:
            end_date, end_count = values["recurrence_end"]
            if end_date is not None:
                self.end_date_radio.setChecked(True)
            elif end_count is not None:
                self.end_count_radio.setChecked(True)
                self.end_count_spin.setValue(end_count)
            else:
                self.end_never_radio.setChecked(True)
            self._on_end_condition_changed()

    def _value_set(self, field: str) -> tuple[Any, ...]:
        """What one of _KEPT_FIELDS shows now, for _show_what_was_set."""
        if field == "due_date":
            return self.due_date_checkbox.isChecked(), self.due_date_edit.date()
        if field == "due_time":
            return self.due_time_checkbox.isChecked(), self.due_time_edit.currentText()
        if field == "due_time_end":
            return self.due_time_end_checkbox.isChecked(), self.due_time_end_edit.currentText()
        if field == "event_date":
            return self.event_date_checkbox.isChecked(), self.event_date_edit.date()
        if field == "recurrence":
            return (
                self.recurrence_checkbox.isChecked(),
                self.interval_spin.value(),
                self.type_combo.currentIndex(),
            )
        return (
            self.end_date_radio.isChecked(),
            self.end_count_radio.isChecked(),
            self.end_date_edit.date(),
            self.end_count_spin.value(),
        )

    def _show_what_was_set(self, field: str) -> None:
        """Show again what was set by hand in a field that is held."""
        if field not in self._held or self._value_set(field) == self._set_by_hand[field][1]:
            return
        _, value = self._set_by_hand[field]
        if field == "due_date":
            self.due_date_checkbox.setChecked(value[0])
            self.due_date_edit.setDate(value[1])
        elif field == "due_time" and self.due_date_checkbox.isChecked():
            self.due_time_checkbox.setChecked(value[0])
            self.due_time_edit.setCurrentText(value[1])
        elif field == "due_time_end" and self.due_time_checkbox.isChecked():
            self.due_time_end_checkbox.setChecked(value[0])
            self.due_time_end_edit.setCurrentText(value[1])
        elif field == "event_date":
            self.event_date_checkbox.setChecked(value[0])
            self.event_date_edit.setDate(value[1])
        elif field == "recurrence":
            self.recurrence_checkbox.setChecked(value[0])
            self.interval_spin.setValue(value[1])
            self.type_combo.setCurrentIndex(value[2])
        elif field == "recurrence_end" and self.recurrence_checkbox.isChecked():
            on_date, after_count, end_date, end_count = value
            self.end_date_edit.setDate(end_date)
            self.end_count_spin.setValue(end_count)
            if on_date:
                self.end_date_radio.setChecked(True)
            elif after_count:
                self.end_count_radio.setChecked(True)
            else:
                self.end_never_radio.setChecked(True)
            self._on_end_condition_changed()

    def _end_date_is_from_the_line(self) -> bool:
        """Whether the repeat ends on the date the line gives, or on the
        last day of the length it gives."""
        return (
            self._parsed_result is not None
            and self._parsed_result.recurrence_end_date is not None
            and "recurrence_end" not in self._held
            and self.recurrence_checkbox.isChecked()
            and self.end_date_radio.isChecked()
        )

    def _show_end_from_first_day(self) -> None:
        """Show the last day of "for 2 weeks", counted from the first day
        in the fields. A date written in the line stays as it is."""
        if self._syncing or not self._end_date_is_from_the_line():
            return
        assert self._parsed_result is not None
        first, _ = recurrence_start(
            *self._due_from_fields(), self.type_combo.currentData(), self.interval_spin.value()
        )
        end = self._parsed_result.recurrence_end_for(first)
        if end is None:
            return
        self._syncing = True
        try:
            self.end_date_edit.setDate(QDate(end.year, end.month, end.day))
        finally:
            self._syncing = False

    def _due_from_fields(self) -> tuple[date | None, time | None]:
        """The due date and time as the discrete fields have them."""
        if not self.due_date_checkbox.isChecked():
            return None, None
        qdate = self.due_date_edit.date()
        due_time = self.due_time_edit.get_time() if self.due_time_checkbox.isChecked() else None
        return date(qdate.year(), qdate.month(), qdate.day()), due_time

    def _update_due_date_supplied(self) -> None:
        """Tell the input line whether a task with no date in its text
        gets one anyway: from the calendar cell the dialog was opened
        on, or from the due date ticked in the open Advanced section."""
        self._smart_input.set_due_date_supplied(
            self._default_due_date is not None
            or (self._advanced_shown and self.due_date_checkbox.isChecked())
        )

    def _note_set_by_hand(self, field: str) -> None:
        """Note a field changed in the Advanced section itself."""
        if not self._syncing:
            self._set_by_hand[field] = (self._smart_input.get_text(), self._value_set(field))
            self._held.add(field)
            self._show_end_from_first_day()

    def _on_due_date_edited(self) -> None:
        """Handle a change of the due date."""
        self._note_set_by_hand("due_date")

    def _on_due_time_edited(self) -> None:
        """Handle a change of the due time."""
        self._note_set_by_hand("due_time")

    def _on_due_time_end_edited(self) -> None:
        """Handle a change of the end time."""
        self._note_set_by_hand("due_time_end")

    def _on_event_date_edited(self) -> None:
        """Handle a change of the event date."""
        self._note_set_by_hand("event_date")

    def _on_recurrence_edited(self) -> None:
        """Handle a change of the repeat."""
        self._note_set_by_hand("recurrence")

    def _on_recurrence_end_edited(self) -> None:
        """Handle a change of when the repeat ends."""
        self._note_set_by_hand("recurrence_end")

    def _on_due_date_toggled(self, state: int) -> None:
        """Handle due date checkbox toggle."""
        enabled = state == Qt.CheckState.Checked.value
        self.due_date_edit.setEnabled(enabled)
        self.due_time_checkbox.setEnabled(enabled)
        self.advance_reminder_editor.setEnabled(enabled)
        self._advance_reminder_label.setEnabled(enabled)
        self._on_due_date_edited()
        if not self._syncing:
            self._update_due_date_supplied()
        # Recurrence is always available — auto-sets today if no date
        if not enabled:
            self.due_time_checkbox.setChecked(False)
            self.due_time_end_checkbox.setChecked(False)
            self.recurrence_checkbox.setChecked(False)

    def _on_due_time_toggled(self, state: int) -> None:
        """Handle due time checkbox toggle."""
        enabled = state == Qt.CheckState.Checked.value
        self.due_time_edit.setEnabled(enabled)
        # End time pairs with due time — without a start, end has no meaning.
        self.due_time_end_checkbox.setEnabled(enabled)
        if not enabled:
            self.due_time_end_checkbox.setChecked(False)
        self._on_due_time_edited()

    def _on_due_time_end_toggled(self, state: int) -> None:
        """Handle due time end checkbox toggle."""
        self.due_time_end_edit.setEnabled(state == Qt.CheckState.Checked.value)
        self._on_due_time_end_edited()

    def _on_event_date_toggled(self, state: int) -> None:
        """Handle event date checkbox toggle."""
        self.event_date_edit.setEnabled(state == Qt.CheckState.Checked.value)
        self._on_event_date_edited()

    def _set_duration_from_minutes(self, minutes: int) -> None:
        """Set duration value/unit widgets from a raw minutes count."""
        # Pick the largest unit that divides evenly, or the natural scale
        for unit_idx, (_, mult) in reversed(
            list(
                enumerate(
                    (
                        ("min", 1),
                        ("hr", 60),
                        ("d", 1440),
                        ("w", 10080),
                        ("mo", 43200),
                        ("y", 525600),
                    )
                )
            )
        ):
            if minutes >= mult and minutes % mult == 0:
                self.duration_value_spin.setValue(minutes // mult)
                self.duration_unit_combo.setCurrentIndex(unit_idx)
                return
        # Fallback: raw minutes
        self.duration_value_spin.setValue(minutes)
        self.duration_unit_combo.setCurrentIndex(0)

    def _get_duration_minutes(self) -> int:
        """Read estimated duration as minutes from value + unit widgets."""
        value = self.duration_value_spin.value()
        multiplier = self.duration_unit_combo.currentData()
        return value * (multiplier or 1)

    def _on_recurrence_toggled(self, state: int) -> None:
        """Handle recurrence checkbox toggle."""
        enabled = state == Qt.CheckState.Checked.value
        self.interval_spin.setEnabled(enabled)
        self.type_combo.setEnabled(enabled)
        self.end_widget.setEnabled(enabled)
        if not enabled:
            self.end_never_radio.setChecked(True)
            self.end_date_edit.setEnabled(False)
            self.end_count_spin.setEnabled(False)
        self._on_recurrence_edited()

    def _on_end_condition_changed(self) -> None:
        """Handle end condition radio button change."""
        self.end_date_edit.setEnabled(self.end_date_radio.isChecked())
        self.end_count_spin.setEnabled(self.end_count_radio.isChecked())

    # --- Quick action trigger buttons ---

    def _build_quick_actions_row(self) -> QWidget:
        """Construct the row of category trigger buttons shown under
        the smart input. Each button carries a dropdown menu of
        presets for that category; selecting one mutates the text
        input via replace_or_append_category."""
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 2, 0, 2)
        row_layout.setSpacing(6)

        self._priority_btn = self._make_trigger_button(
            self.tr("Priority"), self._build_priority_menu()
        )
        self._date_btn = self._make_trigger_button(self.tr("Date"), self._build_date_menu())
        self._tag_btn = self._make_trigger_button(self.tr("Tag"), self._build_tag_menu())
        self._recur_btn = self._make_trigger_button(
            self.tr("Recurrence"), self._build_recurrence_menu()
        )

        row_layout.addWidget(self._priority_btn)
        row_layout.addWidget(self._date_btn)
        row_layout.addWidget(self._tag_btn)
        row_layout.addWidget(self._recur_btn)
        row_layout.addStretch()
        return row

    def _make_trigger_button(self, label: str, menu: QMenu) -> QToolButton:
        btn = QToolButton()
        btn.setText(f"{label} \u25be")  # trailing small down arrow
        # accessibleName carries the bare label so screen readers don't
        # literally announce the U+25BE BLACK DOWN-POINTING SMALL TRIANGLE
        # glyph that decorates the visible text for sighted users (#50).
        btn.setAccessibleName(label)
        btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        btn.setMenu(menu)
        btn.setStyleSheet(
            f"QToolButton {{ padding: 4px 10px; border: 1px solid {border_color()};"
            f" border-radius: 4px; background: palette(base); font-size: {font_px(11)}px; }}"
            " QToolButton:hover { background: palette(button); }"
            " QToolButton::menu-indicator { image: none; width: 0; }"
        )
        return btn

    def _build_priority_menu(self) -> QMenu:
        menu = QMenu(self)
        for label, token in (
            (self.tr("High"), "high priority"),
            (self.tr("Normal"), "normal priority"),
            (self.tr("Low"), "low priority"),
        ):
            action = QAction(label, self)
            action.triggered.connect(
                lambda _checked=False, t=token: self._apply_quick_action(EntityKind.PRIORITY, t)
            )
            menu.addAction(action)
        return menu

    def _build_date_menu(self) -> QMenu:
        menu = QMenu(self)
        for label, token in (
            (self.tr("Today"), "today"),
            (self.tr("Tomorrow"), "tomorrow"),
            (self.tr("This Friday"), "friday"),
            (self.tr("Next Monday"), "next monday"),
            (self.tr("Next Week"), "next week"),
        ):
            action = QAction(label, self)
            action.triggered.connect(
                lambda _checked=False, t=token: self._apply_quick_action(EntityKind.DATE, t)
            )
            menu.addAction(action)
        return menu

    def _build_tag_menu(self) -> QMenu:
        menu = QMenu(self)
        known = self._smart_input.known_tags()
        if not known:
            placeholder = QAction(self.tr("(no tags yet — type @name to add)"), self)
            placeholder.setEnabled(False)
            menu.addAction(placeholder)
            return menu
        # Cap at 12 to keep the menu readable
        for tag in known[:12]:
            action = QAction(tag, self)
            action.triggered.connect(
                lambda _checked=False, t=tag: self._apply_quick_action(
                    EntityKind.TAG, t, append_only=True
                )
            )
            menu.addAction(action)
        return menu

    def _build_recurrence_menu(self) -> QMenu:
        menu = QMenu(self)
        for label, token in (
            (self.tr("Daily"), "daily"),
            (self.tr("Weekly"), "weekly"),
            (self.tr("Monthly"), "monthly"),
            (self.tr("Yearly"), "yearly"),
        ):
            action = QAction(label, self)
            action.triggered.connect(
                lambda _checked=False, t=token: self._apply_quick_action(EntityKind.RECURRENCE, t)
            )
            menu.addAction(action)
        return menu

    def _apply_quick_action(
        self, kind: EntityKind, token: str, *, append_only: bool = False
    ) -> None:
        """Apply a quick-action preset to the smart input text.

        Reads the current text + parse result, uses
        replace_or_append_category to produce a mutated string, and
        writes it back to the input. The input's debounced parser
        re-runs naturally on text change so the chips update.
        """
        text = self._smart_input.get_text()
        result = self._smart_input.get_parse_result()
        new_text = replace_or_append_category(
            text, result.spans, kind, token, append_only=append_only
        )
        if new_text == text:
            return
        if kind is EntityKind.PRIORITY:
            self._smart_input.set_preset_priority(token)
        self._smart_input.set_text(new_text)
        self._smart_input.set_focus()

    def _on_accept(self) -> None:
        """Handle OK button."""
        # Take in anything typed within the input line's parse delay, so
        # the fields below are as the line has them.
        result = self._smart_input.get_parse_result()
        if not self._advanced_shown:
            # Build item from smart input parse result
            reminder = result.reminder.strip()
            if not reminder:
                messages.warning(
                    self, self.tr("Validation Error"), self.tr("Please enter a reminder.")
                )
                self._smart_input.set_focus()
                return

            due_date = self._date_for(result)
            due_time = self._time_for(result)
            if result.recurrence_type is not None:
                due_date, due_time = recurrence_start(
                    due_date, due_time, result.recurrence_type, result.recurrence_interval
                )

            # An advance reminder counts back from the due date, so one
            # asked for in the text is kept only when there is a date.
            remind_before_days, reminder_cadence = 0, "none"
            if due_date is not None and result.remind_before_days:
                remind_before_days = result.remind_before_days
                reminder_cadence = result.reminder_cadence

            self._item = TodoItem(
                reminder=reminder,
                priority=result.priority or 2,
                due_date=due_date,
                due_time=due_time,
                due_time_end=result.due_time_end,
                due_time_block=result.due_time_block,
                remind_before_days=remind_before_days,
                reminder_cadence=reminder_cadence,
                tags=result.tags,
                recurrence_type=result.recurrence_type,
                recurrence_interval=result.recurrence_interval,
                recurrence_end_date=result.recurrence_end_for(due_date),
                recurrence_end_count=result.recurrence_end_count,
                recurrence_day=result.recurrence_day,
                estimated_pomodoros=result.pomodoro_estimate or 0,
                estimated_minutes=result.estimated_minutes or 0,
                work_duration=result.work_duration or 0,
                event_date=result.event_date,
                conditions=result.conditions or None,
            )
            self._subtask_reminders = result.subtask_reminders
        else:
            # Build item from discrete fields
            reminder = self.reminder_edit.text().strip()
            if not reminder:
                messages.warning(
                    self, self.tr("Validation Error"), self.tr("Please enter a reminder.")
                )
                self.reminder_edit.setFocus()
                return

            priority = self.priority_combo.currentData()

            due_date, due_time = self._due_from_fields()
            due_time_end = None
            if (
                due_date is not None
                and self.due_time_checkbox.isChecked()
                and self.due_time_end_checkbox.isChecked()
            ):
                due_time_end = self.due_time_end_edit.get_time()

            recurrence_type = None
            recurrence_interval = 1
            recurrence_end_date = None
            recurrence_end_count = None

            if self.recurrence_checkbox.isChecked():
                recurrence_type = self.type_combo.currentData()
                recurrence_interval = self.interval_spin.value()
                due_date, due_time = recurrence_start(
                    due_date, due_time, recurrence_type, recurrence_interval
                )
                if self._end_date_is_from_the_line():
                    recurrence_end_date = result.recurrence_end_for(due_date)
                elif self.end_date_radio.isChecked():
                    qd = self.end_date_edit.date()
                    recurrence_end_date = date(qd.year(), qd.month(), qd.day())
                elif self.end_count_radio.isChecked():
                    recurrence_end_count = self.end_count_spin.value()

            # Parse tags
            tags_text = self.tags_edit.text().strip()
            tags: list[str] = []
            if tags_text:
                for tag in tags_text.replace(",", " ").split():
                    tag = tag.strip()
                    if tag:
                        if not tag.startswith("@"):
                            tag = f"@{tag}"
                        if tag not in tags:
                            tags.append(tag)

            estimated_pomodoros = self.estimated_pomodoros_spin.value()
            estimated_minutes = self._get_duration_minutes()

            # Time block
            time_block = self.time_block_combo.currentData() or None
            # A block chosen without a date means the block's next
            # occurrence; without a date the item would appear in no
            # date-based view and get no reminder.
            if time_block and due_date is None:
                due_date = (
                    get_config().time_blocks.next_occurrence(time_block, datetime.now())
                    or date.today()
                )

            # Event date
            event_date = None
            if self.event_date_checkbox.isChecked():
                qd = self.event_date_edit.date()
                event_date = date(qd.year(), qd.month(), qd.day())

            # An advance reminder counts back from the due date, so it
            # is kept only when the due date was set here.
            remind_before_days, reminder_cadence = 0, "none"
            if self.due_date_checkbox.isChecked():
                remind_before_days, reminder_cadence = self.advance_reminder_editor.value()

            # "every year on feb 29" in the line: the fields show the
            # Feb 28 it starts on, and it stays meant for the 29th
            # unless its date or its repeat was changed here.
            recurrence_day = None
            if (due_date, recurrence_type) == (result.due_date, result.recurrence_type):
                recurrence_day = result.recurrence_day

            self._item = TodoItem(
                reminder=reminder,
                priority=priority,
                due_date=due_date,
                due_time=due_time,
                due_time_end=due_time_end,
                due_time_block=time_block,
                event_date=event_date,
                remind_before_days=remind_before_days,
                reminder_cadence=reminder_cadence,
                tags=tags,
                recurrence_type=recurrence_type,
                recurrence_interval=recurrence_interval,
                recurrence_end_date=recurrence_end_date,
                recurrence_end_count=recurrence_end_count,
                recurrence_day=recurrence_day,
                estimated_pomodoros=estimated_pomodoros,
                estimated_minutes=estimated_minutes,
                work_duration=self.task_work_duration_spin.value(),
                break_duration=self.task_break_duration_spin.value(),
                long_break_duration=self.task_long_break_spin.value(),
            )
            # Subtasks: one per non-empty line in the multiline field.
            self._subtask_reminders = [
                line.strip()
                for line in self.subtasks_edit.toPlainText().splitlines()
                if line.strip()
            ]

        # Apply the board column dropdown selection to the item
        # regardless of which build path (smart input or advanced
        # fields) ran above. Only touches items when the dialog was
        # actually constructed with a columns list.
        if self._item is not None and self._columns:
            selected = self.board_column_combo.currentData()
            if selected:
                self._item.board_column = selected

        logger.log.info("Created new todo item: %s", reminder[:50])
        self.accept()

    def get_item(self) -> TodoItem | None:
        """Get the created to-do item, or None if canceled."""
        return self._item

    def get_subtask_reminders(self) -> list[str]:
        """Get subtask reminder texts parsed from inline syntax (e.g. 'task: a, b, c')."""
        return self._subtask_reminders

    @classmethod
    def create_item(
        cls,
        parent=None,
        title: str = "Add Todo",
        known_tags: list[str] | None = None,
        columns: list[str] | None = None,
        selected_column: str | None = None,
    ) -> TodoItem | None:
        """Convenience method to show dialog and get result."""
        dialog = cls(
            parent,
            known_tags=known_tags,
            columns=columns,
            selected_column=selected_column,
        )
        dialog.setWindowTitle(title)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return dialog.get_item()
        return None
