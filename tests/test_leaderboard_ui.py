import unittest

from leaderboard import _leaderboard_embed, _metric_value
from models.player_store import PlayerProfile
from models.ranks import Rank
from models.seasons import current_season_key


class LeaderboardUiTests(unittest.TestCase):
    def setUp(self):
        self.profile = PlayerProfile(
            user_id=42,
            rank=Rank.D,
            scrim_mmr=1234,
            wins=6,
            losses=4,
            games_played=10,
            current_streak=2,
            season_games=5,
            season_wins=3,
            season_mmr_delta=24,
            season_key=current_season_key(),
        )

    def test_metric_values_show_the_value_that_selected_the_sort(self):
        self.assertEqual(_metric_value(self.profile, "mmr"), "1234 MMR")
        self.assertEqual(_metric_value(self.profile, "wins"), "6 wins")
        self.assertEqual(_metric_value(self.profile, "winrate"), "60.0% win rate")
        self.assertEqual(_metric_value(self.profile, "season_mmr"), "+24 season MMR")
        self.assertEqual(_metric_value(self.profile, "season_winrate"), "60.0% season win rate")

    def test_embed_shows_sort_and_page_context_without_duplicate_rows(self):
        embed = _leaderboard_embed("D", [self.profile], 2, 3, "season_mmr")
        self.assertIn("**Sorted by Season MMR**", embed.description)
        self.assertIn("Page 2 of 3", embed.description)
        self.assertNotIn("<@42>", embed.description)
        self.assertIn("menus to change sort or page", embed.footer.text)
        self.assertEqual(embed.image.url, "attachment://leaderboard.png")


if __name__ == "__main__":
    unittest.main()

