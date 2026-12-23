"""dropdowns.py

Combo boxes whose list follows the application's style sheet.

The rows of a list are styled by the ``::item`` rules in
``styles/themes.py``. Under many styles, macOS and Fusion among them, a
``QComboBox`` paints the rows of its list with a delegate of Qt's own
that takes no notice of those rules: nothing shows which row the pointer
is on. A ``QStyledItemDelegate`` follows them, and has to be set for each
box.

``ComboBox`` sets it for itself, and is used wherever the application
makes a box. ``run`` sets it in a dialog whose boxes Qt makes, for as
long as the dialog is open; ``choose_item`` and ``choose_save_path`` are
such dialogs, and take the place of ``QInputDialog.getItem`` and
``QFileDialog.getSaveFileName``.

An event filter on the application once did this for every box, and was
called for every event of every object (#187).
"""

from __future__ import annotations

from collections.abc import Sequence

from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QInputDialog,
    QStyledItemDelegate,
    QWidget,
)

_STYLED = "rows_follow_the_style_sheet"


def _style_rows(combo: QComboBox) -> None:
    view = combo.view()
    if view is not None and not combo.property(_STYLED):
        view.setItemDelegate(QStyledItemDelegate(view))
        combo.setProperty(_STYLED, True)


class ComboBox(QComboBox):
    """A combo box whose list follows the application's style sheet."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        _style_rows(self)


def set_up(dialog: QWidget) -> None:
    """Have the lists of the boxes in ``dialog`` follow the style sheet."""
    for combo in dialog.findChildren(QComboBox):
        _style_rows(combo)


def _set_up_the_open_dialog() -> None:
    dialog = QApplication.activeModalWidget()
    if dialog is not None:
        set_up(dialog)


def run(dialog: QDialog) -> int:
    """Open a dialog whose boxes Qt makes, and wait for its end.

    A dialog that it opens in turn, such as the printer's properties, is
    made only then. It is set up when its window gets the focus.
    """
    set_up(dialog)
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    app.focusWindowChanged.connect(_set_up_the_open_dialog)
    try:
        return dialog.exec()
    finally:
        app.focusWindowChanged.disconnect(_set_up_the_open_dialog)


def choose_item(
    parent: QWidget | None,
    title: str,
    label: str,
    items: Sequence[str],
    current: int = 0,
    editable: bool = True,
) -> tuple[str, bool]:
    """``QInputDialog.getItem``: the text chosen, and whether one was."""
    dialog = QInputDialog(parent)
    try:
        dialog.setWindowTitle(title)
        dialog.setLabelText(label)
        dialog.setComboBoxItems(items)
        dialog.setComboBoxEditable(editable)
        text = items[current] if 0 <= current < len(items) else ""
        dialog.setTextValue(text)
        if run(dialog) == QDialog.DialogCode.Accepted:
            return dialog.textValue(), True
        return text, False
    finally:
        dialog.deleteLater()


def choose_save_path(parent: QWidget | None, title: str, name: str, name_filter: str) -> str:
    """``QFileDialog.getSaveFileName``: the path chosen, or no text.

    The system's own dialog where it has one, and Qt's elsewhere.
    """
    dialog = QFileDialog(parent, title, name, name_filter)
    try:
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        if run(dialog) == QDialog.DialogCode.Accepted:
            return next(iter(dialog.selectedFiles()), "")
        return ""
    finally:
        dialog.deleteLater()
