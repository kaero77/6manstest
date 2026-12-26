from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from services.process_lock import ProcessAlreadyRunningError, ProcessLock


class ProcessLockTests(unittest.TestCase):
    def test_rejects_second_lock_and_allows_acquire_after_release(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            lock_path = Path(temp_dir) / "data" / "bot.lock"
            first = ProcessLock(lock_path)
            second = ProcessLock(lock_path)

            first.acquire()
            try:
                with self.assertRaises(ProcessAlreadyRunningError):
                    second.acquire()
            finally:
                first.release()

            second.acquire()
            second.release()

    def test_release_is_safe_when_lock_is_not_held(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            ProcessLock(Path(temp_dir) / "bot.lock").release()


if __name__ == "__main__":
    unittest.main()
