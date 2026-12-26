import sqlite3
import tempfile
import unittest
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scripts.data_backup import create_backup, prune_backups, restore_backup


class DataBackupTests(unittest.TestCase):
    def test_backup_restores_json_and_live_sqlite_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "players.json").write_text('{"12": {"mmr": 1550}}', encoding="utf-8")
            db_path = source / "queue_manager.db"
            connection = sqlite3.connect(db_path)
            connection.execute("CREATE TABLE queue_config (channel_id INTEGER PRIMARY KEY)")
            connection.execute("INSERT INTO queue_config VALUES (77)")
            connection.commit()
            connection.close()

            archive = create_backup(source, root / "backup.zip")
            (source / "players.json").write_text("{}", encoding="utf-8")
            connection = sqlite3.connect(db_path)
            connection.execute("DELETE FROM queue_config")
            connection.commit()
            connection.close()
            restore_backup(archive, source)

            self.assertIn('"12"', (source / "players.json").read_text(encoding="utf-8"))
            connection = sqlite3.connect(db_path)
            self.assertEqual(connection.execute("SELECT channel_id FROM queue_config").fetchone(), (77,))
            connection.close()

    def test_restore_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "bad.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("../outside.json", "{}")
            with self.assertRaisesRegex(ValueError, "Unsafe backup path"):
                restore_backup(archive, root / "data")
            self.assertFalse((root / "outside.json").exists())

    def test_prune_removes_only_expired_tool_archives(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            expired = root / "6mans-data-old.zip"
            fresh = root / "6mans-data-fresh.zip"
            unrelated = root / "manual-backup.zip"
            for path in (expired, fresh, unrelated):
                path.write_bytes(b"backup")
            now = datetime.now(UTC)
            old_stamp = (now - timedelta(days=31)).timestamp()
            fresh_stamp = (now - timedelta(days=2)).timestamp()
            expired.touch()
            fresh.touch()
            unrelated.touch()
            import os

            os.utime(expired, (old_stamp, old_stamp))
            os.utime(fresh, (fresh_stamp, fresh_stamp))
            os.utime(unrelated, (old_stamp, old_stamp))

            removed = prune_backups(root, keep_days=30, now=now)

            self.assertEqual(removed, [expired])
            self.assertFalse(expired.exists())
            self.assertTrue(fresh.exists())
            self.assertTrue(unrelated.exists())

    def test_prune_rejects_zero_day_retention(self):
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, "at least one day"):
            prune_backups(Path(directory), keep_days=0)


if __name__ == "__main__":
    unittest.main()
