"""A scroll area that scrolls only where there is no room."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QSize
from PyQt6.QtWidgets import QScrollArea


class FullHeightScrollArea(QScrollArea):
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
