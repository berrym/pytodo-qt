"""idle_watch.py

Notices that nobody has used the application for some minutes.

Input from the mouse and the keyboard comes to a window first, and Qt
hands it on from there to the widgets. So the windows are listened to,
and only while the watch runs. An event filter on the application would
be called for every event of every object (#187).
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import QEvent, QObject, QTimer, pyqtSignal
from PyQt6.QtGui import QGuiApplication

_INPUT = (
    QEvent.Type.MouseMove,
    QEvent.Type.MouseButtonPress,
    QEvent.Type.KeyPress,
    QEvent.Type.Wheel,
)


class IdleWatch(QObject):
    """Emits ``idle`` once there was no input for ``minutes()`` minutes.

    ``minutes`` is asked at the start and at each input, so that a change
    of the setting counts from the next input on. Zero is never.
    """

    idle = pyqtSignal()

    def __init__(self, minutes: Callable[[], float], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._minutes = minutes
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)

    def is_running(self) -> bool:
        return self._timer.isActive()

    def start(self) -> None:
        """Watch from now on, if there is a time to wait for."""
        self.stop()
        if self._minutes() > 0:
            self._wait()
            self.include_new_windows()

    def stop(self) -> None:
        """Listen to nothing any more."""
        self._timer.stop()
        # Asked for anew and not remembered: Qt destroys a window
        # without a word to Python.
        for window in QGuiApplication.allWindows():
            window.removeEventFilter(self)

    def include_new_windows(self) -> None:
        """Listen to the windows opened since, too.

        To be called now and then while the watch runs. A window that is
        listened to already is not listened to twice.
        """
        if self.is_running():
            for window in QGuiApplication.allWindows():
                window.installEventFilter(self)

    def eventFilter(self, a0: QObject | None, a1: QEvent | None) -> bool:  # noqa: N802
        if a1 is not None and a1.type() in _INPUT and self.is_running() and self._minutes() > 0:
            self._wait()
        return super().eventFilter(a0, a1)

    def _wait(self) -> None:
        self._timer.start(int(self._minutes() * 60 * 1000))

    def _on_timeout(self) -> None:
        self.stop()
        # The setting may have been turned off since the last input.
        if self._minutes() > 0:
            self.idle.emit()
