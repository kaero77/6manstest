import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.data_backup import create_backup, restore_backup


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


if __name__ == "__main__":
    unittest.main()
