"""Pages chosen from a list of their names at the left.

A row of tabs that is wider than its window hides the last of them
behind two small arrows. The names here stand below each other, where
there is room for all of them at every text size.
"""

from __future__ import annotations

import sys

from PyQt6.QtCore import QEvent, QSize, Qt
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QListWidget,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QWidget,
)

from .full_height_scroll_area import FullHeightScrollArea

# How thick the line is where a page goes on past its edge.
_EDGE = 2

# The key held with Tab: Qt calls the Control key of a Mac "Meta".
_WITH_TAB = "Meta" if sys.platform == "darwin" else "Ctrl"
NEXT_SECTION_KEYS = (f"{_WITH_TAB}+Tab",)
# Shift turns Tab into Backtab on some systems and not on others.
PREVIOUS_SECTION_KEYS = (f"{_WITH_TAB}+Shift+Tab", f"{_WITH_TAB}+Shift+Backtab")


class PageArea(FullHeightScrollArea):
    """A page that shows where it goes on.

    Where the page is longer than its room, a line stands at the edge
    it goes on past, at the bottom, at the top or at both. The room for
    the lines is always kept, so that nothing moves when one shows.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setViewportMargins(0, _EDGE, 0, _EDGE)
        self.more_above = self._line()
        self.more_below = self._line()
        bar = self.verticalScrollBar()
        assert bar is not None
        bar.valueChanged.connect(self._show_where_it_goes_on)
        bar.rangeChanged.connect(self._show_where_it_goes_on)

    def _line(self) -> QFrame:
        line = QFrame(self)
        line.setObjectName("pageGoesOn")
        line.hide()
        return line

    def sizeHint(self) -> QSize:  # noqa: N802 — Qt override
        return super().sizeHint() + QSize(0, 2 * _EDGE)

    def resizeEvent(self, a0) -> None:  # noqa: N802 — Qt override
        super().resizeEvent(a0)
        viewport = self.viewport()
        if viewport is not None:
            room = viewport.geometry()
            self.more_above.setGeometry(room.x(), room.y() - _EDGE, room.width(), _EDGE)
            self.more_below.setGeometry(room.x(), room.bottom() + 1, room.width(), _EDGE)

    def _show_where_it_goes_on(self) -> None:
        bar = self.verticalScrollBar()
        if bar is not None:
            self.more_above.setVisible(bar.value() > bar.minimum())
            self.more_below.setVisible(bar.value() < bar.maximum())


class _SectionList(QListWidget):
    """The names, as wide and as high as all of them need."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sectionList")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        # The theme colors the row under the pointer, which Qt tells a
        # list about only where the pointer is followed.
        self.setMouseTracking(True)

    def _all_rows(self) -> QSize:
        frame = 2 * self.frameWidth()
        height = sum(self.sizeHintForRow(row) for row in range(self.count()))
        return QSize(self.sizeHintForColumn(0) + frame, height + frame)

    def sizeHint(self) -> QSize:  # noqa: N802 — Qt override
        return self._all_rows()

    def minimumSizeHint(self) -> QSize:  # noqa: N802 — Qt override
        return self._all_rows()

    def changeEvent(self, e) -> None:  # noqa: N802 — Qt override
        super().changeEvent(e)
        if e is not None and e.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self.updateGeometry()


class SectionPages(QWidget):
    """A list of names at the left, and the page of the chosen one."""

    def __init__(self, name: str, parent: QWidget | None = None) -> None:
        """``name`` is what a screen reader calls the list."""
        super().__init__(parent)
        self.names = _SectionList()
        self.names.setAccessibleName(name)
        self._pages = QStackedWidget()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.names)
        layout.addWidget(self._pages, 1)
        self.names.currentRowChanged.connect(self._pages.setCurrentIndex)
        for keys, step in ((NEXT_SECTION_KEYS, 1), (PREVIOUS_SECTION_KEYS, -1)):
            for key in keys:
                shortcut = QShortcut(QKeySequence(key), self)
                shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
                shortcut.activated.connect(lambda step=step: self._go(step))

    def add_page(self, page: QScrollArea, name: str) -> None:
        self._pages.addWidget(page)
        self.names.addItem(name)
        self.names.updateGeometry()
        if self.names.currentRow() < 0:
            self.names.setCurrentRow(0)

    def _go(self, step: int) -> None:
        """To the next or the previous page, around at either end."""
        if self.count():
            self.set_current((self.current() + step) % self.count())

    def count(self) -> int:
        return self._pages.count()

    def current(self) -> int:
        return self.names.currentRow()

    def set_current(self, index: int) -> None:
        self.names.setCurrentRow(index)

    def name(self, index: int) -> str:
        item = self.names.item(index)
        return "" if item is None else item.text()

    def page(self, index: int) -> QScrollArea:
        page = self._pages.widget(index)
        assert isinstance(page, QScrollArea)
        return page
