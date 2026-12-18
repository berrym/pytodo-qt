"""Messages to the person that do not stop the application (#168).

``QMessageBox.information(...)`` and ``exec()`` wait in an event loop of
their own. Inside a coroutine that loop cannot step any other task, and a
task that falls due meanwhile is not stepped later either: the sync
server, the web page and the sync queue stay without an answer, some of
them until the application is started again.

A report made here is shown and not waited for. A question is shown, and
its answer is awaited, which lets every other task go on.

The reports of one window are shown in one message window:

- it stays until the person closes it;
- the same report made again is counted, not shown a second time;
- a different report is added, and none is taken away: an error is still
  there after a later success;
- the worst is first, and the icon is that of the worst.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import IntEnum

from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, Qt
from PyQt6.QtWidgets import QAbstractButton, QMessageBox, QWidget

_tr = QCoreApplication.translate
_CONTEXT = "Messages"


class Severity(IntEnum):
    INFORMATION = 0
    WARNING = 1
    ERROR = 2


_ICONS = {
    Severity.INFORMATION: QMessageBox.Icon.Information,
    Severity.WARNING: QMessageBox.Icon.Warning,
    Severity.ERROR: QMessageBox.Icon.Critical,
}


@dataclass
class _Report:
    severity: Severity
    title: str
    text: str
    times: int = 1

    def is_the_same(self, severity: Severity, title: str, text: str) -> bool:
        return (self.severity, self.title, self.text) == (severity, title, text)

    def alone(self) -> str:
        """The text when it is the only report; its title is the window's."""
        if self.times == 1:
            return self.text
        counted = _tr(_CONTEXT, "Reported {count} times.").format(count=self.times)
        return f"{self.text}\n\n{counted}"

    def among_others(self) -> str:
        """The text under its title, which says how often it was made."""
        title = self.title
        if self.times > 1:
            title = _tr(_CONTEXT, "{title} (reported {count} times)").format(
                title=self.title, count=self.times
            )
        return f"{title}\n{self.text}"


class Reports(QMessageBox):
    """The message window of one window: its reports not yet closed."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowModality(Qt.WindowModality.NonModal)
        # A report can name another device by the name it gave itself:
        # never as markup.
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setStandardButtons(QMessageBox.StandardButton.Ok)
        self._reports: list[_Report] = []
        self.finished.connect(self._forget)

    @classmethod
    def of(cls, parent: QWidget | None) -> Reports:
        """The message window of `parent`, made at its first report."""
        if parent is None:
            # Nothing owns it, so it is kept here.
            if not _parentless or sip.isdeleted(_parentless[0]):
                _parentless[:] = [cls()]
            return _parentless[0]
        for child in parent.children():
            if isinstance(child, Reports):
                return child
        return cls(parent)

    def reports(self) -> list[tuple[Severity, str, str, int]]:
        """What is shown, in the order shown: severity, title, text, times."""
        return [(r.severity, r.title, r.text, r.times) for r in self._in_order()]

    def add(self, severity: Severity, title: str, text: str) -> None:
        for report in self._reports:
            if report.is_the_same(severity, title, text):
                report.times += 1
                break
        else:
            self._reports.append(_Report(severity, title, text))
        self._write()
        self.show()
        self.raise_()
        self.activateWindow()

    def put_right(self, title: str, text: str, new_title: str, new_text: str) -> bool:
        """Put what holds now, as an information, in the place of a report
        that no longer holds. Gives whether that report was shown."""
        for report in self._reports:
            if (report.title, report.text) == (title, text):
                report.severity, report.times = Severity.INFORMATION, 1
                report.title, report.text = new_title, new_text
                self._write()
                return True
        return False

    def _in_order(self) -> list[_Report]:
        # The worst first; reports of one severity in the order they came.
        return sorted(self._reports, key=lambda report: -report.severity)

    def _write(self) -> None:
        shown = self._in_order()
        self.setIcon(_ICONS[shown[0].severity])
        if len(shown) == 1:
            self.setWindowTitle(shown[0].title)
            self.setText(shown[0].alone())
            return
        self.setWindowTitle(_tr(_CONTEXT, "{count} messages").format(count=len(shown)))
        self.setText("\n\n".join(report.among_others() for report in shown))

    def _forget(self, _result: int = 0) -> None:
        self._reports.clear()


# The message window of reports made without a parent.
_parentless: list[Reports] = []


def information(parent: QWidget | None, title: str, text: str) -> None:
    """Reports what was done. Returns at once."""
    Reports.of(parent).add(Severity.INFORMATION, title, text)


def warning(parent: QWidget | None, title: str, text: str) -> None:
    """Reports what was not done, or done in part. Returns at once."""
    Reports.of(parent).add(Severity.WARNING, title, text)


def critical(parent: QWidget | None, title: str, text: str) -> None:
    """Reports an error. Returns at once."""
    Reports.of(parent).add(Severity.ERROR, title, text)


def shows(parent: QWidget | None, title: str, text: str) -> bool:
    """Whether the report is still shown: made, and not closed since.

    Also while the message window is hidden with its window, in the
    tray: it comes back with it.
    """
    if parent is None:
        return False
    return any(
        isinstance(child, Reports)
        and any((shown[1], shown[2]) == (title, text) for shown in child.reports())
        for child in parent.children()
    )


def put_right(parent: QWidget | None, title: str, text: str, new_title: str, new_text: str) -> bool:
    """Puts what holds now, as an information, in the place of a report
    that no longer holds, where that one is still shown.

    This is the one way a report is taken away other than by the person:
    for a report that what happened since has made untrue. One that was
    closed is not brought back; the result says whether it was shown.
    """
    if parent is None:
        shown = [reports for reports in _parentless if not sip.isdeleted(reports)]
    else:
        shown = [child for child in parent.children() if isinstance(child, Reports)]
    return any(reports.put_right(title, text, new_title, new_text) for reports in shown)


async def question(parent: QWidget | None, title: str, text: str) -> bool:
    """Asks a question with "Yes" and "No", and gives whether "Yes" was chosen.

    The question stops the person from using the window that asked, and
    nothing else: every other task goes on until it is answered. Whatever
    was read before the question may have changed by the time of the
    answer, so the caller reads it again.
    """
    box = QMessageBox(
        QMessageBox.Icon.Question,
        title,
        text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        parent,
    )
    yes = box.button(QMessageBox.StandardButton.Yes)
    return await chosen(box) is yes


async def chosen(box: QMessageBox) -> QAbstractButton | None:
    """Shows a question that has buttons of its own, and gives the button
    that was chosen.

    None when the window that asked was closed with the question open.
    As with question(), only that window is stopped meanwhile.
    """
    answer: asyncio.Future[QAbstractButton | None] = asyncio.get_running_loop().create_future()

    def answered(_result: int = 0) -> None:
        if not answer.done():
            answer.set_result(box.clickedButton())

    def gone() -> None:
        # The window that asked was closed with the question open.
        if not answer.done():
            answer.set_result(None)

    box.finished.connect(answered)
    box.destroyed.connect(gone)
    box.open()
    try:
        return await answer
    finally:
        if not sip.isdeleted(box):
            box.close()
            box.deleteLater()
