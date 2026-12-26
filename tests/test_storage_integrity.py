import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from models.guild_store import GuildStore
from models.json_storage import write_json_atomic
from models.match_history import MatchHistoryStore
from models.player_store import PlayerStore
from models.ranks import Rank


class AtomicJsonStorageTests(unittest.TestCase):
    def test_concurrent_writes_never_leave_partial_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"

            def writer(value):
                for _ in range(25):
                    write_json_atomic(path, {"writer": value, "payload": [value] * 100})

            threads = [threading.Thread(target=writer, args=(index,)) for index in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            document = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(len(document["payload"]), 100)
            self.assertEqual(document["payload"], [document["writer"]] * 100)
            self.assertEqual(list(Path(directory).glob(".*.tmp")), [])

    def test_failed_serialization_keeps_previous_file_intact(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text('{"stable": true}', encoding="utf-8")
            with (
                patch("models.json_storage.json.dump", side_effect=TypeError("bad value")),
                self.assertRaises(TypeError),
            ):
                write_json_atomic(path, object())
            self.assertEqual(path.read_text(encoding="utf-8"), '{"stable": true}')

    def test_corrupt_store_files_fail_without_overwriting_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cases = [
                (root / "players.json", lambda path: PlayerStore(path)),
                (root / "guilds.json", lambda path: GuildStore(path)),
                (root / "history.json", lambda path: MatchHistoryStore(path)),
            ]
            for path, build_store in cases:
                with self.subTest(path=path.name):
                    path.write_text('{ invalid json', encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "preserve it and restore a backup"):
                        build_store(path)
                    self.assertEqual(path.read_text(encoding="utf-8"), "{ invalid json")

    def test_legacy_guild_config_migrates_to_multi_guild_shape(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "guild.json"
            legacy.write_text(json.dumps({"rank_roles": {"A": 555}, "scrim_channels": [77]}), encoding="utf-8")
            with patch.dict(os.environ, {"GUILD_ID": "123"}):
                store = GuildStore(root / "guilds.json")
            self.assertEqual(store.get_rank_role(123, Rank.A), 555)
            self.assertTrue((root / "guilds.json").exists())


if __name__ == "__main__":
    unittest.main()
