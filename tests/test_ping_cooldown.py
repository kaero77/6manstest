import unittest
from unittest.mock import patch

from ping_panel import _cooldown_remaining, _cooldowns


class PingCooldownTests(unittest.TestCase):
    def tearDown(self):
        _cooldowns.clear()

    def test_cooldown_is_per_process_and_expires(self):
        _cooldowns.clear()
        with patch("ping_panel.time.time", return_value=1000):
            self.assertIsNone(_cooldown_remaining(17, 60))
        with patch("ping_panel.time.time", return_value=1030):
            self.assertEqual(_cooldown_remaining(17, 60), 30)
        _cooldowns.clear()  # This is what a process restart does to the in-memory state.
        with patch("ping_panel.time.time", return_value=1030):
            self.assertIsNone(_cooldown_remaining(17, 60))


if __name__ == "__main__":
    unittest.main()
