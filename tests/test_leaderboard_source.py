import unittest

import bot


class LeaderboardSourceTests(unittest.TestCase):
    def test_bot_uses_top_level_leaderboard_implementation(self):
        self.assertEqual(bot.LeaderboardCog.__module__, "leaderboard")


if __name__ == "__main__":
    unittest.main()
