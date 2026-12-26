import unittest
from types import SimpleNamespace

from models.player_store import PlayerProfile
from models.promotion import PromotionStatus
from models.ranks import Rank
from services.embeds import rank_card_embed


class ProfileEmbedTests(unittest.TestCase):
    def test_profile_shows_next_rank_progress_and_existing_best_streak(self):
        user = SimpleNamespace(display_name="Player", display_avatar=SimpleNamespace(url="https://example.com/avatar.png"))
        profile = PlayerProfile(
            user_id=7,
            rank=Rank.C,
            scrim_mmr=1510,
            peak_mmr=1600,
            best_win_streak=6,
        )

        embed = rank_card_embed(
            user,
            profile,
            3,
            PromotionStatus(False, "Auto-promotion at 1550 MMR (40 to go) -> Rank B."),
        )

        self.assertIn("40 to go", embed.description)
        self.assertIn("#3", next(field.value for field in embed.fields if field.name == "LEADERBOARD"))
        self.assertIn("Best W6", next(field.value for field in embed.fields if field.name == "STREAK"))
        self.assertIsNone(embed.author.name)
        self.assertIn("Made by Kayvee", embed.footer.text)
