"""Pytest configuration and fixtures."""

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest


def _isolate_the_session() -> str:
    """Point the session at a scratch directory, and return it.

    The application finds its configuration, its data and its state
    through `XDG_CONFIG_HOME`, `XDG_DATA_HOME` and `XDG_STATE_HOME`,
    with the real `~/.config`, `~/.local/share` and `~/.local/state` as
    defaults, and keeps its identity key in the system keyring. A test
    that saves the configuration, such as one that chooses a view of
    the calendar, wrote the real `config.toml` of the machine it ran
    on; one that opens the settings dialog read the real identity key,
    and made one where there was none.

    The variables are set here, when this file is loaded, which is
    before any test module is: the logger takes its file's place from
    them when the package is first imported. They are set whatever
    they were, so that a run started from a shell that points them at
    the real directories is safe as well.
    """
    if "pytodo_qt" in sys.modules:
        raise RuntimeError(
            "pytodo_qt was imported before tests/conftest.py could point it at a scratch directory"
        )
    root = tempfile.mkdtemp(prefix="pytodo-qt-tests-")
    os.environ["XDG_CONFIG_HOME"] = os.path.join(root, "config")
    os.environ["XDG_DATA_HOME"] = os.path.join(root, "data")
    os.environ["XDG_STATE_HOME"] = os.path.join(root, "state")
    # Nothing is read from or written to the real system keyring; the
    # identity falls back to a file in the configuration directory.
    os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    return root


SESSION_ROOT = _isolate_the_session()

_EXIT_PROBE = Path(__file__).parent / "exit_probe.py"
_EXIT_PROBE_TIMEOUT_SECONDS = 180


def _install_pyqtgraph_axisitem_teardown_guard() -> None:
    """Wrap pyqtgraph.AxisItem.boundingRect so a deleted linkedView ViewBox
    no longer escalates into a TEARDOWN ERROR.

    pyqtgraph's AxisItem.boundingRect calls linkedView().boundingRect();
    if the linked ViewBox has been C++-deleted but its Python wrapper
    still resolves (sip/PyQt6 quirk), the inner call raises
    RuntimeError("wrapped C/C++ object of type ViewBox has been
    deleted"). pytest-qt's event-loop exception filter escalates that
    into a teardown failure. The race surfaces on Windows 3.11 CI after
    subtle construction-timing changes; it is a pyqtgraph internal
    bug — the library should guard the linkedView access — but it has
    not been fixed upstream.

    The guard returns an empty QRectF when the ViewBox is dead. The
    AxisItem is moments away from destruction at this point, so the
    return value is never painted. Test-only — the production binary
    does not import this module.
    """
    import pyqtgraph as pg
    from PyQt6.QtCore import QRectF

    original_boundingRect = pg.AxisItem.boundingRect

    def _safe_boundingRect(self):  # type: ignore[no-untyped-def]
        try:
            return original_boundingRect(self)
        except RuntimeError:
            return QRectF()

    pg.AxisItem.boundingRect = _safe_boundingRect  # type: ignore[method-assign]


_install_pyqtgraph_axisitem_teardown_guard()


@pytest.fixture(autouse=True)
def _flush_qt_events_before_teardown(qtbot):
    """Drain Qt's deferred-event queue before pytest-qt destroys widgets.

    pyqtgraph's AxisItem queues internal layout/boundingRect events that
    fire asynchronously. If pytest-qt's qtbot deletes widgets before
    those events run, AxisItem.boundingRect ends up calling
    boundingRect on an already-deleted linked ViewBox and pytest-qt
    escalates the resulting RuntimeError into a TEARDOWN ERROR. The
    failure surfaced on Windows 3.11 specifically after subtle
    construction-timing changes; the same shape was previously
    addressed in 5ab2caf via lazy PlotWidget construction.

    Depending on qtbot forces ordering: this fixture is instantiated
    AFTER qtbot, so it tears down BEFORE qtbot. processEvents() runs
    after the test body completes but before qtbot's widget cleanup,
    so pending events fire on still-live widgets.
    """
    yield
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is not None:
        app.processEvents()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item):
    """Destroy the widgets a test registered, once the test is torn down.

    pytest-qt closes each widget given to ``qtbot.addWidget`` and calls
    ``deleteLater`` on it. A deferred delete posted outside a running
    event loop is not carried out by ``processEvents``, which is all
    pytest-qt calls, so the widgets stay alive until Python's garbage
    collector frees their wrappers. That happens at an arbitrary later
    moment and piece by piece, and a pyqtgraph plot destroyed that way
    can be left with a layout request pending on items that are gone:
    the next ``processEvents`` then crashes the test run.

    Carrying out the deferred deletes here destroys each widget whole,
    parent first, at a known point between tests. Until then the widgets
    are kept, see ``qtbot``.
    """
    result = yield
    from PyQt6.QtCore import QCoreApplication, QEvent

    if QCoreApplication.instance() is not None:
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    item.stash.get(_KEPT_WIDGETS, []).clear()
    return result


_KEPT_WIDGETS = pytest.StashKey[list]()


@pytest.fixture
def qtbot(qtbot, request):
    """pytest-qt's ``qtbot``, keeping the widgets it is given.

    pytest-qt has a weak reference to each widget only. Once the test
    function returns, nothing else may refer to one, and the garbage
    collector can free it before it is closed, again piece by piece. A
    plot's scene then has a timer pending that visits an item which is
    gone, and the next ``processEvents`` crashes the test run.
    """
    kept = request.node.stash.setdefault(_KEPT_WIDGETS, [])
    add_widget = qtbot.addWidget

    def keep(widget, **options):
        add_widget(widget, **options)
        kept.append(widget)

    qtbot.addWidget = qtbot.add_widget = keep
    return qtbot


@pytest.fixture
def run(qapp):
    """Run a coroutine in the event loop the application runs in.

    The other tests run in asyncio's own loop. The application runs in
    the one of qasync, where a dialog that is waited for inside a
    coroutine keeps every other task from being stepped (#168).
    """
    import asyncio

    from qasync import QEventLoop

    loop = QEventLoop(qapp)

    def run(coroutine):
        # A task that fell due while a dialog was waited for is never
        # stepped again, so it cannot be cancelled either, and a test
        # that waits for it would hang: the loop is stopped instead.
        deadline = loop.call_later(25, loop.stop)
        try:
            return loop.run_until_complete(asyncio.wait_for(coroutine, 20))
        finally:
            deadline.cancel()

    with loop:
        yield run
    asyncio.set_event_loop(None)


@pytest.fixture
def clock(monkeypatch):
    """The time of day ``computer`` lives in: set its ``now``."""
    from .computer import set_clock

    return set_clock(monkeypatch)


@pytest.fixture
def computer(clock, qtbot, tmp_path):
    """One computer's repeating tasks and notifications."""
    from .computer import Computer

    made = Computer(clock, tmp_path / "one.db")
    yield made
    made.window._storage.close()


@pytest.fixture(scope="session")
def exit_report(tmp_path_factory: pytest.TempPathFactory) -> tuple[int, dict, str]:
    """Launch and quit the real application once per test session.

    Returns (exit code, the probe's report, the tail of stderr). The
    launch is offscreen, which has no system tray, and reads and writes
    nothing outside a scratch directory. See ``exit_probe.py`` for the
    report's fields.
    """
    root = tmp_path_factory.mktemp("app_launch")
    report_path = root / "report.json"
    env = dict(os.environ)
    env.update(
        XDG_CONFIG_HOME=str(root / "config"),
        XDG_DATA_HOME=str(root / "data"),
        XDG_STATE_HOME=str(root / "state"),
        QT_QPA_PLATFORM="offscreen",
        # No secrets are read from or written to the real system keyring.
        PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring",
    )
    result = subprocess.run(
        [sys.executable, str(_EXIT_PROBE), str(report_path)],
        env=env,
        capture_output=True,
        text=True,
        timeout=_EXIT_PROBE_TIMEOUT_SECONDS,
        check=False,
    )
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}
    return result.returncode, report, result.stderr[-4000:]


@pytest.fixture
def temp_app_dir():
    """Provide a temporary application directory."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def sample_legacy_database():
    """Provide sample legacy database format."""
    return {
        "Shopping": [
            {"reminder": "Buy milk", "priority": 2, "complete": False},
            {"reminder": "Buy bread", "priority": 3, "complete": True},
        ],
        "Work": [
            {"reminder": "Email report", "priority": 1, "complete": False},
        ],
    }
