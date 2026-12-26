"""log_file.py

The application's log on disk, held within a fixed size.

The log is `pytodo-qt.log`, with up to four older files beside it,
`pytodo-qt.log.1` (the newest) to `pytodo-qt.log.4`. A file that is full
is moved on by one place, and the oldest is dropped.

Nothing of this package is imported here: the logger is made while
`paths` is still being loaded.
"""

from __future__ import annotations

import logging
import os
import time
from collections import deque
from pathlib import Path

# One file, and the number of older ones: 10 MB at most.
MAX_BYTES = 2 * 1024 * 1024
OLDER_FILES = 4

# The lines of detail held in memory for the next error.
DETAIL_LINES = 500

# How long to go on with a full file that could not be moved, because
# another program has it open (Windows).
RETRY_SECONDS = 60.0

# A file over the limit, set aside while it is being divided.
_OVERSIZED = ".oversized"
_UNFINISHED = ".unfinished"


class LogFileHandler(logging.Handler):
    """Writes the log, and moves a full file on.

    Two copies of the application can write the log: the second one does
    until it finds the first. Only the copy that was told to
    (`start_moving`) moves files; it is the one that holds the instance
    lock. The log is opened for each line and not held open, so that
    either copy writes to the file that has the name, neither is in the
    way of a move, and nothing is left to close at exit, when no code of
    the application may run (tests/test_clean_exit.py).

    Lines below INFO are detail. They are held in memory, and written
    when an error comes, ahead of it. `write_everything` writes them as
    they come.
    """

    def __init__(
        self,
        path: Path,
        *,
        max_bytes: int = MAX_BYTES,
        older_files: int = OLDER_FILES,
        detail_lines: int = DETAIL_LINES,
    ) -> None:
        super().__init__(logging.DEBUG)
        self._path = path
        self._max_bytes = max_bytes
        self._older_files = older_files
        self._detail: deque[str] = deque(maxlen=detail_lines)
        self._everything = False
        self._moving = False
        self._try_again_at = 0.0
        self._refusal_told = False

    # -- What the application asks for --------------------------------

    def write_everything(self) -> None:
        """Write the detail as it comes, and what is held of it now."""
        with self._guarded():
            self._everything = True
            self._write_detail()

    def start_moving(self) -> None:
        """Move full files from now on; the caller has the instance lock.

        A log that is over the limit, as those written without one are,
        is brought within it at once.
        """
        with self._guarded():
            self._moving = True
            self._try_again_at = 0.0
            if self._aside(_OVERSIZED).exists() or self._size() > self._max_bytes:
                self._move_on()

    def stop_moving(self) -> None:
        """Leave the files to the next holder of the instance lock."""
        with self._guarded():
            self._moving = False

    # -- logging.Handler ----------------------------------------------

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
            if record.levelno < logging.INFO and not self._everything:
                self._detail.append(line)
                return
            if record.levelno >= logging.ERROR and self._detail:
                self._write_own(
                    logging.DEBUG,
                    f"The last {len(self._detail)} lines of detail before the error below:",
                )
                self._write_detail()
            self._write(line)
        except Exception:
            self.handleError(record)

    # -- Writing ------------------------------------------------------

    def _guarded(self):
        """The handler's lock, which `emit` is called under."""
        assert self.lock is not None
        return self.lock

    def _write_detail(self) -> None:
        while self._detail:
            self._write(self._detail.popleft())

    def _write_own(self, level: int, message: str) -> None:
        """A line about the log itself."""
        self._write(
            self.format(logging.LogRecord(__name__, level, __file__, 0, message, None, None))
        )

    def _write(self, line: str) -> None:
        data = (line + "\n").encode("utf-8", "backslashreplace")
        size = self._size()
        if (
            self._moving
            and size > 0
            and size + len(data) > self._max_bytes
            and time.monotonic() >= self._try_again_at
        ):
            self._move_on()
        with open(self._path, "ab") as stream:
            stream.write(data)

    def _size(self) -> int:
        try:
            return self._path.stat().st_size
        except OSError:
            return 0

    # -- Moving files -------------------------------------------------

    def _aside(self, suffix: str) -> Path:
        return self._path.with_name(self._path.name + suffix)

    def _older(self, place: int) -> Path:
        return self._aside(f".{place}")

    def _move_on(self) -> None:
        """Make room for a new log.

        Windows refuses to rename a file that is open elsewhere. The log
        then goes on in the file it has, and this is tried again later.
        """
        oversized = self._aside(_OVERSIZED)
        told = ""
        try:
            if oversized.exists():
                # Left by a run that ended, or was refused, half way.
                self._divide(oversized)
            size = self._size()
            if size > self._max_bytes:
                os.replace(self._path, oversized)
                kept = self._divide(oversized)
                if kept < size:
                    told = f"The log had grown to {size:,} bytes; the newest {kept:,} are kept"
            elif size > 0:
                self._make_room(1)
                os.replace(self._path, self._older(1))
        except OSError as e:
            self._try_again_at = time.monotonic() + RETRY_SECONDS
            if not self._refusal_told:
                self._refusal_told = True
                self._write_own(logging.WARNING, f"The full log could not be moved yet: {e}")
            return
        self._refusal_told = False
        if told:
            self._write_own(logging.INFO, told)

    def _make_room(self, places: int) -> None:
        """Free the first `places` places, by moving older files on.

        No file is moved further than it takes: a place left free by an
        attempt that was refused is used by the next one, so that trying
        again drops no file.
        """
        moves: list[tuple[int, int]] = []
        taken = places
        for place in range(1, self._older_files + 1):
            if self._older(place).exists():
                taken = max(place, taken + 1)
                moves.append((place, taken))
        for place, to in reversed(moves):
            if to > self._older_files:
                self._older(place).unlink()
            elif to != place:
                os.replace(self._older(place), self._older(to))

    def _divide(self, oversized: Path) -> int:
        """Keep the end of `oversized` as older files; how many bytes."""
        parts = self._newest_parts(oversized)
        self._make_room(len(parts))
        for place, part in enumerate(parts, start=1):
            unfinished = self._aside(_UNFINISHED)
            unfinished.write_bytes(part)
            os.replace(unfinished, self._older(place))
        oversized.unlink()
        return sum(len(part) for part in parts)

    def _newest_parts(self, file: Path) -> list[bytes]:
        """The end of `file` in parts of whole lines, the newest first."""
        with open(file, "rb") as stream:
            length = stream.seek(0, os.SEEK_END)
            # One byte more, to see whether the first line kept is whole.
            stream.seek(max(0, length - self._older_files * self._max_bytes - 1))
            data = stream.read()
        parts: list[bytes] = []
        end = len(data)
        while end > 0 and len(parts) < self._older_files:
            start = max(0, end - self._max_bytes)
            if start > 0:
                # From the start of a line, unless one line fills the part.
                start = data.find(b"\n", start - 1, end - 1) + 1 or start
            parts.append(data[start:end])
            end = start
        return parts
