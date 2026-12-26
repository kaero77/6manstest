"""Small atomic JSON writer shared by the existing file-backed stores."""

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

_lock_guard = threading.Lock()
_path_locks: dict[str, threading.RLock] = {}


def write_json_atomic(path: Path, value: Any) -> None:
    """Replace a JSON file atomically so a crash cannot leave a partial document."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = str(path.resolve())
    with _lock_guard:
        lock = _path_locks.setdefault(key, threading.RLock())

    with lock:
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(value, stream, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_name, path)
        finally:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
