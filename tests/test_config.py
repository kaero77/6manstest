import os
import unittest
from unittest.mock import patch

from config import load_config


class ConfigTests(unittest.TestCase):
    def load(self, **values):
        environment = {"DISCORD_TOKEN": "test-token", **values}
        with patch.dict(os.environ, environment, clear=True):
            return load_config()

    def test_defaults_and_optional_guild_id(self):
        config = self.load()
        self.assertEqual(config.queue_size, 6)
        self.assertEqual(config.bot_channel_id, 1513937364106477650)
        self.assertIsNone(config.dev_guild_id)

    def test_accepts_valid_values_and_blank_optional_guild_id(self):
        config = self.load(QUEUE_SIZE="8", BOT_CHANNEL_ID="123", GUILD_ID=" ")
        self.assertEqual((config.queue_size, config.bot_channel_id, config.dev_guild_id), (8, 123, None))

    def test_reports_non_numeric_values_by_variable_name(self):
        for name in ("QUEUE_SIZE", "BOT_CHANNEL_ID", "GUILD_ID"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                self.load(**{name: "not-a-number"})

    def test_rejects_invalid_queue_sizes_and_ids(self):
        for name, value in (("QUEUE_SIZE", "1"), ("QUEUE_SIZE", "5"),
                            ("BOT_CHANNEL_ID", "0"), ("GUILD_ID", "-1")):
            with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                self.load(**{name: value})

    def test_requires_a_token(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, "DISCORD_TOKEN"):
            load_config()


if __name__ == "__main__":
    unittest.main()
