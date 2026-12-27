"""The settings: every section's name in sight, and a page that is longer
than its room says so (#195).

The nine sections were tabs in a row, 822 pixels wide in a dialog that
gave them 598. The last three were reached by two small arrows, and the
page of the last but one was cut off just above "Snooze for:".
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QSize, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from pytodo_qt.gui.dialogs.settings import SettingsDialog
from pytodo_qt.gui.styles.themes import Theme, get_stylesheet
from pytodo_qt.gui.widgets.section_pages import PageArea, SectionPages

CONTROL = (
    Qt.KeyboardModifier.MetaModifier
    if sys.platform == "darwin"
    else Qt.KeyboardModifier.ControlModifier
)
SHIFT = Qt.KeyboardModifier.ShiftModifier


def _settle() -> None:
    for _ in range(8):
        QApplication.processEvents()


def _page(lines: int) -> PageArea:
    content = QWidget()
    layout = QVBoxLayout(content)
    for n in range(lines):
        layout.addWidget(QLabel(f"Line {n}"))
    area = PageArea()
    area.setWidget(content)
    return area


@pytest.fixture
def pages(qtbot):
    """Three pages: a short one, a long one and a short one."""
    sections = SectionPages("Sections")
    qtbot.addWidget(sections)
    for name, lines in (("One", 2), ("Two", 60), ("Three", 2)):
        sections.add_page(_page(lines), name)
    sections.resize(400, 300)
    sections.show()
    qtbot.waitExposed(sections)
    sections.activateWindow()
    sections.names.setFocus()
    _settle()
    return sections


@pytest.fixture
def dialog(qtbot, monkeypatch):
    monkeypatch.setattr("pytodo_qt.core.config.ConfigManager.save", lambda self: None)
    settings = SettingsDialog()
    qtbot.addWidget(settings)
    return settings


class TestTheNames:
    def test_the_first_is_chosen_at_the_start(self, qtbot):
        sections = SectionPages("Sections")
        qtbot.addWidget(sections)
        for name in ("One", "Two"):
            sections.add_page(_page(2), name)
        assert sections.current() == 0
        assert sections.names.item(0).isSelected()

    def test_a_window_cannot_be_made_too_low_for_them(self, pages):
        for n in range(4, 16):
            pages.add_page(_page(2), f"Number {n}")
        pages.resize(1, 1)
        _settle()
        room = pages.names.viewport().rect()
        for row in range(pages.count()):
            assert room.contains(pages.names.visualItemRect(pages.names.item(row)))

    def test_choosing_a_name_shows_its_page(self, pages):
        pages.names.setCurrentRow(2)
        assert [pages.page(i).isVisible() for i in range(3)] == [False, False, True]

    def test_a_click_on_a_name_shows_its_page(self, pages):
        where = pages.names.visualItemRect(pages.names.item(1)).center()
        QTest.mouseClick(pages.names.viewport(), Qt.MouseButton.LeftButton, pos=where)
        assert pages.page(1).isVisible()

    def test_the_arrow_keys_go_through_them(self, pages):
        QTest.keyClick(pages.names, Qt.Key.Key_Down)
        assert pages.current() == 1
        QTest.keyClick(pages.names, Qt.Key.Key_Up)
        assert pages.current() == 0

    @pytest.mark.parametrize(
        ("key", "held", "reached"),
        [
            (Qt.Key.Key_Tab, CONTROL, [1, 2, 0]),
            (Qt.Key.Key_Tab, CONTROL | SHIFT, [2, 1, 0]),
            (Qt.Key.Key_Backtab, CONTROL | SHIFT, [2, 1, 0]),
        ],
    )
    def test_control_and_tab_go_around(self, pages, key, held, reached):
        found = []
        for _ in reached:
            QTest.keyClick(pages.names, key, held)
            found.append(pages.current())
        assert found == reached

    def test_a_screen_reader_is_told_the_names(self, pages):
        """Qt gives it the name of the list and the text of each row,
        unless a row carries another text for it."""
        assert pages.names.accessibleName() == "Sections"
        rows = [pages.names.item(row) for row in range(3)]
        assert [row.text() for row in rows] == ["One", "Two", "Three"]
        assert not any(row.data(Qt.ItemDataRole.AccessibleTextRole) for row in rows)


class TestEveryNameOfTheSettingsIsInSight:
    """At the least size the dialog can have, which is what a small
    screen or a large interface leaves it."""

    @pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
    @pytest.mark.parametrize("size", [9, 10, 13, 16, 20])
    def test_in_full(self, dialog, qtbot, theme, size):
        font = dialog.font()
        font.setPointSize(size)
        dialog.setFont(font)
        dialog.setStyleSheet(get_stylesheet(theme))
        dialog.resize(dialog.minimumSize())
        dialog.show()
        qtbot.waitExposed(dialog)
        _settle()
        names = dialog.sections.names
        assert names.count() == 9
        room = names.viewport().rect()
        for row in range(names.count()):
            item = names.item(row)
            assert room.contains(names.visualItemRect(item)), item.text()
            assert names.sizeHintForIndex(names.indexFromItem(item)).width() <= room.width()


class TestAPageThatGoesOn:
    def _shown(self, pages):
        area = pages.page(pages.current())
        return area.more_above.isVisible(), area.more_below.isVisible()

    def test_a_page_with_room_has_neither_line_nor_scroll_bar(self, pages):
        assert self._shown(pages) == (False, False)
        assert not pages.page(0).verticalScrollBar().isVisible()

    def test_the_line_stands_where_it_goes_on(self, pages):
        pages.set_current(1)
        _settle()
        bar = pages.page(1).verticalScrollBar()
        assert bar.isVisible()
        assert self._shown(pages) == (False, True)
        bar.setValue(bar.maximum() // 2)
        assert self._shown(pages) == (True, True)
        bar.setValue(bar.maximum())
        assert self._shown(pages) == (True, False)

    def test_the_line_is_at_the_edge_and_covers_nothing(self, pages):
        pages.set_current(1)
        _settle()
        area = pages.page(1)
        room = area.viewport().geometry()
        assert area.more_below.geometry().top() == room.bottom() + 1
        assert area.more_above.geometry().bottom() == room.top() - 1
        assert area.more_below.width() == room.width()
        assert area.rect().contains(area.more_above.geometry())
        assert area.rect().contains(area.more_below.geometry())

    def test_the_line_goes_when_the_window_gets_room(self, pages):
        pages.set_current(1)
        pages.resize(400, pages.page(1).sizeHint().height())
        _settle()
        assert self._shown(pages) == (False, False)


class TestTheSizeTheSettingsOpenAt:
    @staticmethod
    def _open(dialog, qtbot, monkeypatch, room: QSize):
        monkeypatch.setattr(dialog, "screen", lambda: SimpleNamespace(availableSize=lambda: room))
        dialog.show()
        qtbot.waitExposed(dialog)
        _settle()

    def test_nothing_is_cut_off_where_the_screen_has_room(self, dialog, qtbot, monkeypatch):
        self._open(dialog, qtbot, monkeypatch, QSize(3000, 3000))
        sections = dialog.sections
        for index in range(sections.count()):
            sections.set_current(index)
            _settle()
            assert sections.page(index).verticalScrollBar().maximum() == 0, sections.name(index)

    def test_it_stays_within_a_smaller_screen(self, dialog, qtbot, monkeypatch):
        self._open(dialog, qtbot, monkeypatch, QSize(1280, 640))
        assert dialog.height() < 640
        assert dialog.height() > 640 * 2 / 3

    def test_a_size_it_was_given_is_kept(self, dialog, qtbot, monkeypatch):
        dialog.resize(900, 500)
        self._open(dialog, qtbot, monkeypatch, QSize(3000, 3000))
        assert dialog.size() == QSize(900, 500)

    def test_a_size_chosen_by_hand_is_kept_when_it_shows_again(self, dialog, qtbot, monkeypatch):
        self._open(dialog, qtbot, monkeypatch, QSize(3000, 3000))
        dialog.resize(800, 480)
        dialog.hide()
        dialog.show()
        assert dialog.size() == QSize(800, 480)
