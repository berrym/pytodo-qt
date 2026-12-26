"""The log on disk is held within a fixed size (#127).

The handler is tried on files of its own with small limits. A second
copy of the application is a second handler on the same file.
"""

from __future__ import annotations

import ast
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from pytodo_qt.core import log_file as log_file_module
from pytodo_qt.core import logger as logger_module
from pytodo_qt.core import paths
from pytodo_qt.core.log_file import LogFileHandler

SOURCE_DIR = Path(log_file_module.__file__).parent.parent
LIMIT = 200


@pytest.fixture
def log(tmp_path: Path) -> Path:
    return tmp_path / "pytodo-qt.log"


@pytest.fixture
def make(log: Path):
    """Handlers on `log`."""

    def _make(**limits: int) -> LogFileHandler:
        handler = LogFileHandler(log, **{"max_bytes": LIMIT, "older_files": 4, **limits})
        handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        return handler

    return _make


def say(handler: LogFileHandler, message: str, level: int = logging.INFO) -> None:
    handler.handle(logging.LogRecord("test", level, __file__, 1, message, None, None))


def older(log: Path, place: int) -> Path:
    return log.with_name(f"{log.name}.{place}")


def files(log: Path) -> list[str]:
    return sorted(file.name for file in log.parent.iterdir())


def lines(log: Path) -> list[str]:
    """Every line kept, the oldest first."""
    kept: list[str] = []
    for file in [*(older(log, n) for n in range(9, 0, -1)), log]:
        if file.exists():
            kept += file.read_text(encoding="utf-8").splitlines()
    return kept


def numbered(first: int, last: int) -> list[str]:
    return [f"INFO: line {n:04}" for n in range(first, last + 1)]


class TestLimits:
    def test_the_limits_of_the_application(self):
        assert log_file_module.MAX_BYTES * (1 + log_file_module.OLDER_FILES) == 10 * 1024 * 1024
        assert log_file_module.DETAIL_LINES == 500

    def test_the_log_never_takes_more_than_its_files_may_hold(self, log, make):
        handler = make()
        handler.start_moving()
        for n in range(1, 501):
            say(handler, f"line {n:04}")
            assert sum(file.stat().st_size for file in log.parent.iterdir()) <= 5 * LIMIT
        assert files(log) == [log.name, *(older(log, n).name for n in range(1, 5))]
        assert all(file.stat().st_size <= LIMIT for file in log.parent.iterdir())

    def test_the_newest_lines_are_the_ones_kept_in_order(self, log, make):
        handler = make()
        handler.start_moving()
        for n in range(1, 501):
            say(handler, f"line {n:04}")
        kept = lines(log)
        assert len(kept) > 4 * (LIMIT // len("INFO: line 0001\n") - 1)
        assert kept == numbered(501 - len(kept), 500)

    def test_a_log_within_the_limit_is_left_as_it_is(self, log, make):
        log.write_text("INFO: line 0001\n", encoding="utf-8")
        handler = make()
        handler.start_moving()
        say(handler, "line 0002")
        assert files(log) == [log.name]
        assert lines(log) == numbered(1, 2)

    def test_a_line_longer_than_a_file_is_written_whole(self, log, make):
        handler = make()
        handler.start_moving()
        say(handler, "x" * (3 * LIMIT))
        say(handler, "after it")
        assert log.read_text(encoding="utf-8").endswith("INFO: after it\n")
        assert "INFO: " + "x" * LIMIT not in log.read_text(encoding="utf-8")

    def test_any_text_can_be_written(self, log, make):
        handler = make()
        say(handler, "café — \udcff")
        assert log.read_text(encoding="utf-8") == "INFO: café — \\udcff\n"


class TestDetail:
    def test_detail_is_not_written(self, log, make):
        handler = make()
        say(handler, "routine", logging.DEBUG)
        say(handler, "news")
        say(handler, "careful", logging.WARNING)
        assert lines(log) == ["INFO: news", "WARNING: careful"]

    @pytest.mark.parametrize("level", [logging.ERROR, logging.CRITICAL])
    def test_an_error_brings_the_detail_that_led_to_it(self, log, make, level):
        handler = make(max_bytes=5000)
        say(handler, "one", logging.DEBUG)
        say(handler, "two", logging.DEBUG)
        say(handler, "broken", level)
        assert lines(log) == [
            "DEBUG: The last 2 lines of detail before the error below:",
            "DEBUG: one",
            "DEBUG: two",
            f"{logging.getLevelName(level)}: broken",
        ]

    def test_each_line_of_detail_is_written_once(self, log, make):
        handler = make(max_bytes=5000)
        say(handler, "one", logging.DEBUG)
        say(handler, "broken", logging.ERROR)
        say(handler, "broken again", logging.ERROR)
        assert lines(log).count("DEBUG: one") == 1
        assert lines(log)[-2:] == ["ERROR: broken", "ERROR: broken again"]

    def test_only_the_last_lines_are_held(self, log, make):
        handler = make(max_bytes=5000, detail_lines=3)
        for n in range(10):
            say(handler, f"detail {n}", logging.DEBUG)
        say(handler, "broken", logging.ERROR)
        assert lines(log)[1:-1] == ["DEBUG: detail 7", "DEBUG: detail 8", "DEBUG: detail 9"]

    def test_everything_is_written_when_that_was_asked_for(self, log, make):
        """With what came before the option was read."""
        handler = make(max_bytes=5000)
        say(handler, "at the start", logging.DEBUG)
        handler.write_everything()
        say(handler, "routine", logging.DEBUG)
        assert lines(log) == ["DEBUG: at the start", "DEBUG: routine"]

    def test_everything_is_held_within_the_same_limit(self, log, make):
        handler = make()
        handler.start_moving()
        handler.write_everything()
        for n in range(300):
            say(handler, f"detail {n:04}", logging.DEBUG)
        assert sum(file.stat().st_size for file in log.parent.iterdir()) <= 5 * LIMIT


class TestALogFromBefore:
    """A log written without a limit, 133 MB on one machine."""

    def _old(self, log: Path, last: int) -> None:
        log.write_text("\n".join(numbered(1, last)) + "\n", encoding="utf-8", newline="\n")

    def test_its_newest_part_is_kept_in_whole_lines(self, log, make):
        self._old(log, 1000)
        make().start_moving()
        kept = lines(log)
        assert kept[-1] == "INFO: The log had grown to 16,000 bytes; the newest 768 are kept"
        assert kept[:-1] == numbered(953, 1000)
        assert files(log) == [log.name, *(older(log, n).name for n in range(1, 5))]
        assert all(file.stat().st_size <= LIMIT for file in log.parent.iterdir())

    def test_older_files_stay_where_there_is_room_for_them(self, log, make):
        older(log, 1).write_text("INFO: before\n", encoding="utf-8")
        self._old(log, 20)
        make().start_moving()
        assert lines(log) == ["INFO: before", *numbered(1, 20)]

    def test_one_line_without_an_end(self, log, make):
        log.write_bytes(b"x" * 10 * LIMIT)
        make().start_moving()
        assert [older(log, n).stat().st_size for n in range(1, 5)] == [LIMIT] * 4

    def test_a_division_that_was_cut_short_is_finished(self, log, make):
        """The run ended with the old log set aside."""
        self._old(log, 1000)
        os.replace(log, log.with_name(log.name + ".oversized"))
        make().start_moving()
        assert lines(log) == numbered(953, 1000)
        assert files(log) == [older(log, n).name for n in range(1, 5)]

    def test_the_size_it_had_on_the_mac(self, log):
        """With the real limits: 130 MB."""
        line = b"2026-04-14 10:00:00 [pytodo_qt.net.client] DEBUG: " + b"x" * 49 + b"\n"
        with open(log, "wb") as stream:
            for _ in range(130):
                stream.write(line * (1024 * 1024 // len(line)))
        handler = LogFileHandler(log)
        handler.start_moving()
        sizes = [file.stat().st_size for file in log.parent.iterdir()]
        assert len(sizes) == 5
        assert max(sizes) <= log_file_module.MAX_BYTES
        assert sum(sizes) > 0.99 * 4 * log_file_module.MAX_BYTES


class TestTwoCopies:
    def test_a_copy_without_the_lock_moves_nothing(self, log, make):
        handler = make()
        for n in range(1, 101):
            say(handler, f"line {n:04}")
        assert files(log) == [log.name]
        assert lines(log) == numbered(1, 100)

    def test_no_longer_once_the_lock_is_let_go(self, log, make):
        handler = make()
        handler.start_moving()
        handler.stop_moving()
        for n in range(1, 101):
            say(handler, f"line {n:04}")
        assert files(log) == [log.name]

    def test_no_line_of_either_is_lost(self, log, make):
        holder, other = make(older_files=9), make(older_files=9)
        holder.start_moving()
        say(other, "line 0001")
        for n in range(2, 42, 2):
            say(holder, f"line {n:04}")
            say(other, f"line {n + 1:04}")
        assert lines(log) == numbered(1, 41)
        assert older(log, 1).exists()
        # The other has followed: its last line is in the new log.
        assert log.read_text(encoding="utf-8").endswith("INFO: line 0041\n")

    def test_the_log_is_not_held_open(self, log, make):
        """Or Windows would refuse to move it, and exit would close it."""
        handler = make()
        say(handler, "line 0001")
        assert not [value for value in vars(handler).values() if hasattr(value, "fileno")]
        assert "close" not in vars(LogFileHandler)
        assert "flush" not in vars(LogFileHandler)

    def test_a_program_that_reads_the_log_costs_no_line(self, log, make):
        """On Windows the log cannot be moved until that is over."""
        handler = make(older_files=9)
        handler.start_moving()
        say(handler, "line 0001")
        with open(log, "rb"):
            for n in range(2, 42):
                say(handler, f"line {n:04}")
            kept = [line for line in lines(log) if not line.startswith("WARNING")]
            assert kept == numbered(1, 41)

    def test_a_log_that_was_deleted_is_begun_again(self, log, make):
        handler = make()
        say(handler, "line 0001")
        log.unlink()
        say(handler, "line 0002")
        assert lines(log) == numbered(2, 2)


class TestAMoveThatIsRefused:
    """Windows does not rename a file that another program has open."""

    @pytest.fixture
    def refusing(self, monkeypatch, log):
        """The names that cannot be renamed, and the clock."""
        state = {"names": {log.name}, "now": 1000.0, "tries": 0}
        replace = os.replace

        def _replace(source, target):
            if Path(source).name in state["names"]:
                state["tries"] += 1
                raise PermissionError(13, "in use", str(source))
            replace(source, target)

        monkeypatch.setattr(log_file_module.os, "replace", _replace)
        monkeypatch.setattr(log_file_module.time, "monotonic", lambda: state["now"])
        return state

    def _news(self, log: Path) -> list[str]:
        return [line for line in lines(log) if line.startswith("INFO: line")]

    def test_the_log_goes_on_in_the_file_it_has(self, log, make, refusing):
        handler = make()
        handler.start_moving()
        for n in range(1, 101):
            say(handler, f"line {n:04}")
        assert self._news(log) == numbered(1, 100)
        assert refusing["tries"] == 1, "not at every line"
        told = [line for line in lines(log) if line.startswith("WARNING")]
        assert len(told) == 1
        assert "could not be moved yet" in told[0]

    def test_it_is_tried_again_later_and_the_limit_holds_again(self, log, make, refusing):
        handler = make()
        handler.start_moving()
        for n in range(1, 101):
            say(handler, f"line {n:04}")
        refusing["now"] += log_file_module.RETRY_SECONDS
        say(handler, "line 0101")
        assert refusing["tries"] == 2
        assert sum(line.startswith("WARNING") for line in lines(log)) == 1, "told once"
        refusing["names"].clear()
        refusing["now"] += log_file_module.RETRY_SECONDS
        say(handler, "line 0102")
        kept = self._news(log)
        assert kept == numbered(103 - len(kept), 102)
        assert sum(file.stat().st_size for file in log.parent.iterdir()) <= 5 * LIMIT

    def test_no_older_file_is_dropped_by_trying_again(self, log, make, refusing):
        for n in range(1, 5):
            older(log, n).write_text(f"INFO: older {n}\n", encoding="utf-8")
        log.write_text("\n".join(numbered(1, 62)) + "\n", encoding="utf-8", newline="\n")
        handler = make(max_bytes=1000)
        handler.start_moving()
        for n in range(63, 70):
            refusing["now"] += log_file_module.RETRY_SECONDS
            say(handler, f"line {n:04}")
        assert refusing["tries"] > 3
        assert [line for line in lines(log) if line.startswith("INFO: older")] == [
            "INFO: older 3",
            "INFO: older 2",
            "INFO: older 1",
        ]
        # The log fills two places by now, and two are left for them.
        refusing["names"].clear()
        refusing["now"] += log_file_module.RETRY_SECONDS
        say(handler, "line 0070")
        assert [line for line in lines(log) if not line.startswith("WARNING")] == [
            "INFO: older 2",
            "INFO: older 1",
            *numbered(1, 70),
        ]
        assert files(log) == [log.name, *(older(log, n).name for n in range(1, 5))]

    def test_an_older_file_that_is_open_elsewhere(self, log, make, refusing):
        refusing["names"] = {older(log, 1).name}
        handler = make(max_bytes=1000)
        handler.start_moving()
        for n in range(1, 141):
            say(handler, f"line {n:04}")
        assert refusing["tries"] == 1
        assert self._news(log) == numbered(1, 140)
        refusing["names"] = set()
        refusing["now"] += log_file_module.RETRY_SECONDS
        say(handler, "line 0141")
        assert self._news(log) == numbered(1, 141)
        assert all(file.stat().st_size <= 1000 for file in log.parent.iterdir())


class TestThreads:
    def test_lines_of_several_threads_stay_whole(self, log, make):
        handler = make(max_bytes=2000, older_files=9)
        handler.start_moving()

        def write(name: str) -> None:
            for n in range(100):
                say(handler, f"{name} {n:03} {name * 5}")

        threads = [threading.Thread(target=write, args=(name,)) for name in "abcd"]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert sorted(lines(log)) == sorted(
            f"INFO: {name} {n:03} {name * 5}" for name in "abcd" for n in range(100)
        )


class TestTheApplication:
    def test_the_logger_writes_with_this_handler(self):
        handler = logger_module.log_file()
        assert handler in logging.getLogger().handlers
        assert handler._path == paths.get_log_file()
        plain = [h for h in logging.getLogger().handlers if type(h) is logging.FileHandler]
        assert not plain

    def test_the_terminal_still_shows_every_line(self):
        from rich.logging import RichHandler

        shown = [h for h in logging.getLogger().handlers if isinstance(h, RichHandler)]
        assert [h.level for h in shown] == [logging.DEBUG]

    def test_files_are_moved_only_between_taking_and_leaving_the_lock(self):
        """`__main__.main` is read, not run: it starts the application."""
        text = (SOURCE_DIR / "__main__.py").read_text(encoding="utf-8")
        taken = text.index("if not instance_lock.acquire():")
        start = text.index("log_file().start_moving()")
        stop = text.index("app.aboutToQuit.connect(log_file().stop_moving)")
        left = text.index("app.aboutToQuit.connect(instance_lock.release)")
        assert taken < start < stop < left
        assert text.count("start_moving") == 1

    def test_the_option_is_read_before_anything_is_started(self):
        text = (SOURCE_DIR / "__main__.py").read_text(encoding="utf-8")
        main = next(
            node
            for node in ast.parse(text).body
            if isinstance(node, ast.FunctionDef) and node.name == "main"
        )
        asked = next(
            node
            for node in main.body
            if isinstance(node, ast.If) and ast.unparse(node.test) == "args.debug_log"
        )
        assert ast.unparse(asked.body[0]) == "log_file().write_everything()"
        assert text.index("if args.debug_log:") < text.index("app = QApplication(")

    def test_the_option_is_in_the_help(self, tmp_path):
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "XDG_STATE_HOME": str(tmp_path)}
        shown = subprocess.run(
            [sys.executable, "-m", "pytodo_qt", "--help"],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert shown.returncode == 0, shown.stderr
        assert "--debug-log" in shown.stdout
        written = (tmp_path / "pytodo-qt" / "pytodo-qt.log").read_text(encoding="utf-8")
        assert "] DEBUG: " not in written
