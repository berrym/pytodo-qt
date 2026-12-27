"""The stopwatch's "Auto-pause after idle" listens to windows only (#187).

The input goes to a window, as the system sends it, and Qt hands it on.
"""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent, QWindow
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QLineEdit,
    QMenu,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

import pytodo_qt
from pytodo_qt.gui.dropdowns import ComboBox
from pytodo_qt.gui.idle_watch import IdleWatch
from pytodo_qt.gui.main_window import MainWindow
from pytodo_qt.gui.widgets.pomodoro import TimerState
from pytodo_qt.gui.widgets.stopwatch import StopwatchState


class CountingWatch(IdleWatch):
    """Counts how often it is called, and how often it starts to wait."""

    def __init__(self, minutes):
        super().__init__(minutes)
        self.calls = 0
        self.waits = 0

    def eventFilter(self, a0, a1):
        self.calls += 1
        return super().eventFilter(a0, a1)

    def _wait(self):
        self.waits += 1
        super()._wait()


class Setting:
    minutes: float = 5

    def __call__(self) -> float:
        return self.minutes


@pytest.fixture
def setting():
    return Setting()


@pytest.fixture
def watch(qapp, setting):
    watch = CountingWatch(setting)
    yield watch
    watch.stop()


def window_of(widget: QWidget) -> QWindow:
    window = widget.window().windowHandle()
    assert window is not None
    return window


def move(window: QWindow, at: QPoint) -> None:
    QTest.mouseMove(window, at)
    QTest.mouseMove(window, at + QPoint(1, 0))


def press(window: QWindow, at: QPoint) -> None:
    QTest.mousePress(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at)


def key(window: QWindow, _at: QPoint) -> None:
    QTest.keyClick(window, Qt.Key.Key_Shift)


def wheel(window: QWindow, at: QPoint) -> None:
    event = QWheelEvent(
        QPointF(at),
        QPointF(window.mapToGlobal(at)),
        QPoint(),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(window, event)


@pytest.fixture
def main(qtbot):
    main = QWidget()
    qtbot.addWidget(main)
    layout = QVBoxLayout(main)
    main.table = QTableWidget(50, 3)
    main.box = ComboBox()
    main.box.addItems([str(number) for number in range(20)])
    layout.addWidget(main.box)
    layout.addWidget(main.table)
    main.resize(400, 300)
    main.show()
    qtbot.waitExposed(main)
    return main


@pytest.fixture(params=["main window", "dialog", "menu", "drop-down list"])
def used(request, main, qtbot):
    """A widget in each kind of window, open."""
    if request.param == "main window":
        yield main.table.viewport()
    elif request.param == "dialog":
        dialog = QDialog(main)
        edit = QLineEdit()
        QVBoxLayout(dialog).addWidget(edit)
        dialog.open()
        yield edit
        dialog.close()
    elif request.param == "menu":
        menu = QMenu(main)
        for number in range(5):
            menu.addAction(str(number))
        menu.popup(main.mapToGlobal(QPoint(30, 30)))
        yield menu
        menu.close()
    else:
        main.box.showPopup()
        yield main.box.view().viewport()
        main.box.hidePopup()


class TestInputIsNoticed:
    @pytest.mark.parametrize("act", [move, press, key, wheel])
    def test_in_each_kind_of_window(self, used, watch, act):
        watch.start()
        at = used.mapTo(used.window(), used.rect().center())
        # The pointer is there already: a click elsewhere is a move too.
        move(window_of(used), at - QPoint(1, 0))
        QApplication.processEvents()
        before = watch.waits
        act(window_of(used), at)
        QApplication.processEvents()
        assert watch.waits > before

    def test_in_a_window_opened_later(self, main, watch, qtbot):
        watch.start()
        later = QDialog(main)
        qtbot.addWidget(later)
        later.open()
        watch.include_new_windows()
        before = watch.waits
        move(window_of(later), QPoint(5, 5))
        QApplication.processEvents()
        assert watch.waits > before

    def test_once_for_each_input(self, main, watch):
        """However often the windows were looked for."""
        watch.start()
        for _ in range(5):
            watch.include_new_windows()
        before = watch.waits
        wheel(window_of(main), QPoint(100, 100))
        assert watch.waits == before + 1

    def test_what_is_no_input_does_not_count(self, main, watch):
        watch.start()
        before = watch.waits
        main.resize(500, 350)
        main.table.setStyleSheet("color: red")
        QApplication.processEvents()
        assert watch.waits == before


class TestIdle:
    def test_it_is_said_once_and_the_watch_ends(self, main, watch, setting, qtbot):
        setting.minutes = 0.002  # 120 ms
        said = []
        watch.idle.connect(lambda: said.append(True))
        watch.start()
        qtbot.waitUntil(lambda: bool(said), timeout=3000)
        assert not watch.is_running()
        QTest.qWait(300)
        assert said == [True]

    def test_input_puts_it_off(self, main, watch, setting):
        watch.start()
        watch._timer.start(1000)
        move(window_of(main), QPoint(50, 50))
        QApplication.processEvents()
        assert watch._timer.remainingTime() > 4 * 60 * 1000

    def test_a_change_of_the_setting_counts_from_the_next_input_on(self, main, watch, setting):
        watch.start()
        setting.minutes = 20
        wheel(window_of(main), QPoint(50, 50))
        assert watch._timer.remainingTime() > 19 * 60 * 1000

    def test_never_when_the_setting_is_off(self, main, watch, setting):
        setting.minutes = 0
        watch.start()
        watch.include_new_windows()
        wheel(window_of(main), QPoint(50, 50))
        assert not watch.is_running()
        assert watch.calls == 0

    def test_nor_when_it_was_turned_off_meanwhile(self, main, watch, setting, qtbot):
        said = []
        watch.idle.connect(lambda: said.append(True))
        watch.start()
        setting.minutes = 0
        watch._timer.start(1)
        qtbot.waitUntil(lambda: not watch.is_running(), timeout=3000)
        assert said == []


class TestNothingIsListenedToAfterward:
    @pytest.mark.parametrize("again", [False, True])
    def test_once_stopped(self, used, watch, again):
        watch.start()
        watch.include_new_windows()
        watch.stop()
        if again:
            # The display goes on each second while the stopwatch pauses.
            watch.include_new_windows()
        watch.calls = 0
        at = used.mapTo(used.window(), used.rect().center())
        for act in (move, key, wheel):
            act(window_of(used), at)
        QApplication.processEvents()
        assert watch.calls == 0

    def test_a_window_destroyed_meanwhile_does_no_harm(self, main, watch, qtbot):
        gone = QDialog()
        gone.show()
        qtbot.waitExposed(gone)
        watch.start()
        with qtbot.waitSignal(gone.destroyed):
            gone.deleteLater()
        watch.include_new_windows()
        watch.stop()


class TestTheMainWindow:
    @pytest.mark.parametrize(
        ("state", "called"),
        [("stopwatch_running", "start"), ("stopwatch_paused", "stop"), ("idle", "stop")],
    )
    def test_the_watch_goes_with_the_stopwatch(self, state, called):
        window = MagicMock()
        MainWindow._on_stopwatch_state_changed(window, state)
        assert [call[0] for call in window._idle_watch.method_calls] == [called]

    def test_new_windows_are_looked_for_each_time_the_display_is_updated(self):
        window = MagicMock()
        window._stopwatch.state = StopwatchState.IDLE
        window._pomodoro.state = TimerState.IDLE
        MainWindow._update_pomodoro_display(window)
        window._idle_watch.include_new_windows.assert_called_once_with()

    def test_the_stopwatch_is_paused(self):
        window = MagicMock()
        window._stopwatch.state = StopwatchState.RUNNING
        with patch("pytodo_qt.gui.main_window.asyncio.create_task"):
            MainWindow._on_idle_timeout(window)
        window._stopwatch.pause.assert_called_once_with()

    @pytest.mark.parametrize("quits", [True, False])
    def test_it_ends_with_the_application_and_not_when_hidden_in_the_tray(self, quits):
        window = MagicMock()
        window._force_quit = quits
        with patch("pytodo_qt.gui.main_window.asyncio.ensure_future"):
            MainWindow.closeEvent(window, MagicMock())
        assert window._idle_watch.stop.called is quits


def filters_on_the_application(source: str) -> list[int]:
    """The lines that install an event filter on the application."""
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "installEventFilter"
        and (
            "instance()" in ast.unparse(node.func.value)
            or ast.unparse(node.func.value).split(".")[-1] in {"app", "_app", "qApp"}
        )
    ]


class TestNoFilterOnTheApplication:
    def test_in_the_application(self):
        root = Path(pytodo_qt.__file__).parent
        found = {
            path.name: lines
            for path in root.rglob("*.py")
            if (lines := filters_on_the_application(path.read_text(encoding="utf-8")))
        }
        assert found == {}

    @pytest.mark.parametrize(
        ("source", "lines"),
        [
            ("app.installEventFilter(self)\n", [1]),
            ("self._app.installEventFilter(self)\n", [1]),
            ("QApplication.instance().installEventFilter(self)\n", [1]),
            ("self.label.installEventFilter(self)\nwindow.installEventFilter(self)\n", []),
        ],
    )
    def test_the_check_finds_one(self, source, lines):
        assert filters_on_the_application(source) == lines
