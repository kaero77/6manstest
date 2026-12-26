"""Prevent two bot processes from writing the same local data directory."""

from __future__ import annotations

import os
from pathlib import Path
from typing import BinaryIO, Self


class ProcessAlreadyRunningError(RuntimeError):
    """Raised when another process already holds the data-directory lock."""


class ProcessLock:
    """Small cross-platform advisory lock held for the bot process lifetime."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._file: BinaryIO | None = None

    def acquire(self) -> None:
        if self._file is not None:
            return

        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_file = self.path.open("a+b")
        lock_file.seek(0, os.SEEK_END)
        if lock_file.tell() == 0:
            lock_file.write(b"\0")
            lock_file.flush()
        lock_file.seek(0)

        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            lock_file.close()
            raise ProcessAlreadyRunningError(
                f"Another bot process already holds {self.path}"
            ) from exc

        self._file = lock_file

    def release(self) -> None:
        lock_file, self._file = self._file, None
        if lock_file is None:
            return

        try:
            lock_file.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            lock_file.close()

    def __enter__(self) -> Self:
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.release()
