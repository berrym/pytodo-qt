"""shortcuts_help.py

Dialog displaying all available keyboard shortcuts.
"""

from __future__ import annotations

from typing import NamedTuple

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)


class Shortcut(NamedTuple):
    """A row of the help.

    A key is written as the main window writes it when setting it, or is
    one of Qt's standard keys where the system decides which it is.
    """

    category: str
    keys: tuple[str | QKeySequence.StandardKey, ...]
    description: str


_SHORTCUTS: list[Shortcut] = [
    # Items
    Shortcut("Items", ("+",), "Add new todo"),
    Shortcut("Items", ("-",), "Delete selected todo(s)"),
    Shortcut("Items", ("%",), "Toggle completion"),
    Shortcut("Items", ("Ctrl+Shift+N",), "Add subtask"),
    Shortcut("Items", ("Ctrl+Shift+T",), "Edit tags"),
    Shortcut("Items", ("Ctrl+D",), "Edit due date"),
    Shortcut("Items", ("Ctrl+Shift+R",), "Edit recurrence"),
    Shortcut("Items", ("Ctrl+T",), "Start focus session"),
    Shortcut("Items", ("Ctrl+Shift+F",), "Pause/resume focus session"),
    Shortcut("Items", ("Ctrl+.",), "Stop focus session"),
    Shortcut("Items", ("Ctrl+Shift+W",), "Start stopwatch"),
    # Lists
    Shortcut("Lists", ("Ctrl++",), "Add new list"),
    Shortcut("Lists", ("Ctrl+-",), "Delete current list"),
    Shortcut("Lists", ("Ctrl+R",), "Rename current list"),
    Shortcut("Lists", ("Ctrl+Shift+P",), "Toggle list private/shared"),
    Shortcut("Lists", tuple(f"Ctrl+{i}" for i in range(1, 10)), "Switch to list by position"),
    Shortcut("Lists", ("Ctrl+Left", "Ctrl+Right"), "Cycle through lists"),
    # Views
    Shortcut("Views", ("Ctrl+Shift+B",), "Cycle views (list/board/calendar)"),
    Shortcut("Views", ("Ctrl+Shift+D",), "Toggle task detail panel"),
    # Board
    Shortcut("Board", ("Ctrl+Shift+Left", "Ctrl+Shift+Right"), "Move card one column over"),
    # Navigation
    Shortcut("Navigation", ("Ctrl+F",), "Focus search bar"),
    Shortcut("Navigation", ("Escape",), "Clear search / unfocus"),
    # Edit
    Shortcut("Edit", (QKeySequence.StandardKey.Undo,), "Undo"),
    Shortcut("Edit", (QKeySequence.StandardKey.Redo,), "Redo"),
    # Sync
    Shortcut("Sync", ("F6",), "Pull from remote"),
    Shortcut("Sync", ("F7",), "Push to remote"),
    Shortcut("Sync", ("Ctrl+Shift+S",), "Sync all trusted devices"),
    # Application
    Shortcut("Application", ("Ctrl+P",), "Print"),
    Shortcut("Application", ("Ctrl+Q",), "Quit"),
    Shortcut("Application", ("F1",), "Show this help"),
]


class ShortcutsHelpDialog(QDialog):
    """Dialog listing all keyboard shortcuts."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(self.tr("Keyboard Shortcuts"))
        self.setAccessibleName(self.tr("Keyboard Shortcuts"))
        self.setMinimumSize(450, 400)
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)

        table = QTableWidget()
        table.setColumnCount(3)
        table.setHorizontalHeaderLabels(
            [self.tr("Category"), self.tr("Shortcut"), self.tr("Action")]
        )
        table.setRowCount(len(_SHORTCUTS))
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        table.setAlternatingRowColors(True)

        for row, shortcut in enumerate(_SHORTCUTS):
            cat_item = QTableWidgetItem(self.tr(shortcut.category))
            cat_item.setFlags(cat_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(row, 0, cat_item)

            key_item = QTableWidgetItem(self._key_text(shortcut))
            key_item.setFlags(key_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(row, 1, key_item)

            desc_item = QTableWidgetItem(self.tr(shortcut.description))
            desc_item.setFlags(desc_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(row, 2, desc_item)

        header = table.horizontalHeader()
        if header:
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

        layout.addWidget(table)

        button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

    def _key_text(self, shortcut: Shortcut) -> str:
        """The keys as this system writes them, as in the tooltips."""
        native = [
            QKeySequence(key).toString(QKeySequence.SequenceFormat.NativeText)
            for key in shortcut.keys
        ]
        if len(native) > 2:
            return self.tr("{} to {}").format(native[0], native[-1])
        return self.tr("{} or {}").format(*native) if len(native) == 2 else native[0]
