import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from models.match import ActiveMatch, TeamSide
from models.player_store import PlayerProfile, PlayerStore
from models.promotion import PromotionStatus
from models.queue import QueuedPlayer
from models.ranks import Rank
from services.embeds import build_match_results_embeds, rank_card_embed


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

    def test_result_card_shows_the_queue_rating_that_changed(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PlayerStore(Path(directory) / "players.json")
            store.rank_check(7, 1760, Rank.A)
            store.record_game(7, False, mmr_delta=10, queue_rank=Rank.UNIVERSAL)
            player = QueuedPlayer(7, "Player", Rank.UNIVERSAL, scrim_mmr=0)
            match = ActiveMatch("match", 1, [player], team_orange=[player], team_blue=[])
            embed = build_match_results_embeds(
                SimpleNamespace(), match, TeamSide.BLUE, store, {7: 0}
            )[0]
        self.assertIn("-10 Universal MMR", embed.fields[1].value)
        self.assertIn("1760", str(store.get(7).mmr_for_rank(Rank.A)))
