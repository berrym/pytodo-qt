"""The list of every combo box follows the application's style sheet (#187)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QInputDialog,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

import pytodo_qt
from pytodo_qt.gui import dropdowns
from pytodo_qt.gui.dropdowns import ComboBox
from pytodo_qt.gui.styles.themes import Theme, get_stylesheet
from pytodo_qt.gui.widgets.smart_input import SmartInputWidget
from pytodo_qt.gui.widgets.time_combo import TimeComboBox


def follows_the_style_sheet(combo: QComboBox) -> bool:
    view = combo.view()
    assert view is not None
    return isinstance(view.itemDelegate(), QStyledItemDelegate)


@pytest.fixture
def while_open(qapp):
    """Call something with the dialog that is waited for, once it is open.

    The dialog is closed afterward, whatever happened, so that a test
    that fails does not wait for ever.
    """
    failed = []

    def arrange(act):
        def look():
            dialog = QApplication.activeModalWidget()
            try:
                act(dialog)
            except BaseException as error:
                failed.append(error)
            finally:
                if isinstance(dialog, QDialog) and dialog.isVisible():
                    dialog.reject()

        QTimer.singleShot(0, look)

    yield arrange
    if failed:
        raise failed[0]


class TestAComboBox:
    @pytest.mark.parametrize("make", [ComboBox, lambda: TimeComboBox("24h")])
    def test_its_list_follows_the_style_sheet(self, qtbot, make):
        combo = make()
        qtbot.addWidget(combo)
        assert follows_the_style_sheet(combo)

    def test_it_still_does_after_a_change_of_theme_and_of_kind(self, qtbot):
        parent = QWidget()
        qtbot.addWidget(parent)
        combo = ComboBox(parent)
        combo.addItems(["a", "b"])
        parent.setStyleSheet(get_stylesheet(Theme.DARK))
        combo.setEditable(True)
        combo.setEditable(False)
        parent.setStyleSheet(get_stylesheet(Theme.LIGHT))
        parent.show()
        assert follows_the_style_sheet(combo)

    def test_a_box_is_set_up_once(self, qtbot):
        combo = ComboBox()
        qtbot.addWidget(combo)
        view = combo.view()
        assert view is not None
        before = view.itemDelegate()
        dropdowns.set_up(combo)
        parent = QWidget()
        qtbot.addWidget(parent)
        combo.setParent(parent)
        dropdowns.set_up(parent)
        assert view.itemDelegate() is before


class TestADialogWhoseBoxesQtMakes:
    def test_they_are_set_up_before_it_opens(self, qtbot, while_open):
        dialog = QDialog()
        qtbot.addWidget(dialog)
        combo = QComboBox()
        QVBoxLayout(dialog).addWidget(combo)
        seen = []
        while_open(lambda _dialog: seen.append(follows_the_style_sheet(combo)))
        assert dropdowns.run(dialog) == QDialog.DialogCode.Rejected
        assert seen == [True]

    def test_so_are_those_of_a_dialog_it_opens(self, qtbot, while_open):
        """As the printer's properties, which Qt makes when asked for."""
        first = QDialog()
        qtbot.addWidget(first)
        seen = []

        def open_another(_dialog):
            second = QDialog(first)
            combo = QComboBox()
            QVBoxLayout(second).addWidget(combo)
            second.open()
            qtbot.waitUntil(lambda: follows_the_style_sheet(combo), timeout=2000)
            seen.append(True)
            second.reject()

        while_open(open_another)
        dropdowns.run(first)
        assert seen == [True]

    def test_nothing_is_listened_to_once_it_is_closed(self, qtbot, qapp, while_open):
        before = qapp.receivers(qapp.focusWindowChanged)
        during = []
        dialog = QDialog()
        qtbot.addWidget(dialog)
        while_open(lambda _dialog: during.append(qapp.receivers(qapp.focusWindowChanged)))
        dropdowns.run(dialog)
        assert during == [before + 1]
        assert qapp.receivers(qapp.focusWindowChanged) == before


class TestChoosingFromAList:
    ITEMS = ("Morning", "Evening", "Night")

    def test_the_dialog_is_the_one_qt_makes(self, qapp, while_open):
        seen = {}

        def look(dialog):
            assert isinstance(dialog, QInputDialog)
            (combo,) = dialog.findChildren(QComboBox)
            seen["title"] = dialog.windowTitle()
            seen["label"] = dialog.labelText()
            seen["items"] = [combo.itemText(row) for row in range(combo.count())]
            seen["current"] = combo.currentText()
            seen["editable"] = combo.isEditable()
            seen["styled"] = follows_the_style_sheet(combo)

        while_open(look)
        dropdowns.choose_item(None, "Set Time Block", "Time block:", self.ITEMS, 1, False)
        assert seen == {
            "title": "Set Time Block",
            "label": "Time block:",
            "items": list(self.ITEMS),
            "current": "Evening",
            "editable": False,
            "styled": True,
        }

    def test_the_item_chosen_is_given(self, qapp, while_open):
        def choose(dialog):
            dialog.findChildren(QComboBox)[0].setCurrentIndex(2)
            dialog.accept()

        while_open(choose)
        assert dropdowns.choose_item(None, "a", "b", self.ITEMS, 1, False) == ("Night", True)

    def test_a_text_typed_in_is_given(self, qapp, while_open):
        def type_in(dialog):
            dialog.findChildren(QComboBox)[0].setEditText("Noon")
            dialog.accept()

        while_open(type_in)
        assert dropdowns.choose_item(None, "a", "b", self.ITEMS) == ("Noon", True)

    def test_when_canceled_it_is_the_item_there_was(self, qapp, while_open):
        while_open(lambda dialog: dialog.findChildren(QComboBox)[0].setCurrentIndex(2))
        assert dropdowns.choose_item(None, "a", "b", self.ITEMS, 1, False) == ("Evening", False)

    def test_with_nothing_to_choose_from(self, qapp, while_open):
        while_open(lambda _dialog: None)
        assert dropdowns.choose_item(None, "a", "b", [], 0, False) == ("", False)


class TestChoosingWhereToSave:
    @pytest.fixture
    def qts_own(self, monkeypatch):
        """Qt's own dialog, also where the system has one."""
        made = QFileDialog.__init__

        def init(self, *args):
            made(self, *args)
            self.setOption(QFileDialog.Option.DontUseNativeDialog)

        monkeypatch.setattr(QFileDialog, "__init__", init)

    def test_the_path_is_given_and_the_boxes_are_set_up(self, qapp, tmp_path, while_open, qts_own):
        seen = []
        path = tmp_path / "charts.pdf"

        def look(dialog):
            assert isinstance(dialog, QFileDialog)
            assert dialog.acceptMode() == QFileDialog.AcceptMode.AcceptSave
            boxes = dialog.findChildren(QComboBox)
            seen.append(bool(boxes) and all(follows_the_style_sheet(box) for box in boxes))
            dialog.accept()

        while_open(look)
        chosen = dropdowns.choose_save_path(None, "Export", str(path), "PDF (*.pdf)")
        assert Path(chosen) == path
        assert seen == [True]

    def test_when_canceled_there_is_no_path(self, qapp, tmp_path, while_open, qts_own):
        while_open(lambda _dialog: None)
        assert dropdowns.choose_save_path(None, "a", str(tmp_path / "b"), "PDF (*.pdf)") == ""


class TestTheTagSuggestions:
    def test_they_belong_to_the_input_and_are_a_window(self, qtbot):
        smart_input = SmartInputWidget()
        qtbot.addWidget(smart_input)
        popup = smart_input._tag_popup
        assert popup.parent() is smart_input
        assert popup.isWindow()
        assert not popup.isVisible()


def plain_boxes(sources: dict[str, str]) -> list[str]:
    """Each place that makes, or derives from, a box of Qt's own, or
    opens a dialog of Qt's that makes one."""
    ready_made = {("QInputDialog", "getItem"), ("QFileDialog", "getSaveFileName")}
    found = []
    for file, source in sources.items():
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call):
                name = ast.unparse(node.func)
                parts = tuple(name.split("."))
                if parts[-1] == "QComboBox" or parts[-2:] in ready_made:
                    found.append(f"{file}:{node.lineno}: {name}")
            elif isinstance(node, ast.ClassDef):
                found += [
                    f"{file}:{node.lineno}: class {node.name}"
                    for base in node.bases
                    if ast.unparse(base).split(".")[-1] == "QComboBox"
                ]
    return found


class TestNoPlainBoxIsMade:
    def test_in_the_application(self):
        root = Path(pytodo_qt.__file__).parent
        sources = {
            path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted(root.rglob("*.py"))
        }
        assert len(sources) > 50
        own = sources.pop("gui/dropdowns.py")
        assert plain_boxes(sources) == []
        assert [place.split(": ")[1] for place in plain_boxes({"dropdowns.py": own})] == [
            "class ComboBox"
        ]

    @pytest.mark.parametrize(
        ("source", "found"),
        [
            ("box = QComboBox()\n", ["a.py:1: QComboBox"]),
            ("box = QtWidgets.QComboBox(self)\n", ["a.py:1: QtWidgets.QComboBox"]),
            ("class Box(QComboBox):\n    pass\n", ["a.py:1: class Box"]),
            ("QInputDialog.getItem(self, 'a', 'b', [])\n", ["a.py:1: QInputDialog.getItem"]),
            ("QFileDialog.getSaveFileName(self)\n", ["a.py:1: QFileDialog.getSaveFileName"]),
            ("box = ComboBox()\nisinstance(box, QComboBox)\n", []),
        ],
    )
    def test_the_check_finds_one(self, source, found):
        assert plain_boxes({"a.py": source}) == found
