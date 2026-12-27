import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from cogs.scrim import ScrimCog
from models.match_history import MatchHistoryStore, MatchResult


class MatchHistoryInsightTests(unittest.TestCase):
    def test_pair_insights_use_recorded_lineups_thresholds_and_include_ties(self):
        with tempfile.TemporaryDirectory() as tempdir:
            history = MatchHistoryStore(Path(tempdir) / "matches.json")
            outcomes = ("orange", "orange", "blue")
            for index, winner in enumerate(outcomes):
                history.add_result(MatchResult(
                    match_id=f"m{index}",
                    guild_id=1,
                    channel_id=10,
                    winner_side=winner,
                    orange_score=3 if winner == "orange" else 1,
                    blue_score=1 if winner == "orange" else 3,
                    orange_team=[1, 2, 3],
                    blue_team=[4, 5, 6],
                    game_winners=[winner] * 3,
                ))
            history.add_result(MatchResult(
                match_id="legacy",
                guild_id=1,
                channel_id=10,
                winner_side="orange",
                orange_score=0,
                blue_score=0,
            ))

            insights = history.player_pair_insights(1, min_games=3)

        self.assertEqual([row["user_id"] for row in insights["wins_with"]], [2, 3])
        self.assertEqual(insights["wins_with"][0]["games"], 3)
        self.assertEqual(insights["wins_with"][0]["wins"], 2)
        self.assertAlmostEqual(insights["wins_with"][0]["win_rate"], 200 / 3)
        self.assertEqual([row["user_id"] for row in insights["losses_with"]], [2, 3])
        self.assertEqual([row["user_id"] for row in insights["wins_against"]], [4, 5, 6])
        self.assertEqual([row["user_id"] for row in insights["losses_against"]], [4, 5, 6])

    def test_small_samples_and_legacy_lineups_are_not_invented(self):
        with tempfile.TemporaryDirectory() as tempdir:
            history = MatchHistoryStore(Path(tempdir) / "matches.json")
            for index in range(2):
                history.add_result(MatchResult(
                    match_id=f"m{index}",
                    guild_id=1,
                    channel_id=10,
                    winner_side="orange",
                    orange_score=0,
                    blue_score=0,
                ))

            insights = history.player_pair_insights(1)

        self.assertTrue(all(not rows for rows in insights.values()))


class MatchHistoryCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_matchhistory_displays_recorded_recap_and_labels_legacy_gaps(self):
        with tempfile.TemporaryDirectory() as tempdir:
            cog = object.__new__(ScrimCog)
            cog.match_history = MatchHistoryStore(Path(tempdir) / "matches.json")
            cog.match_history.add_result(MatchResult(
                match_id="recent",
                guild_id=1,
                channel_id=2,
                winner_side="orange",
                orange_score=3,
                blue_score=1,
                game_winners=["orange", "blue", "orange", "orange"],
                played_at="2026-02-14T18:00:00+00:00",
                orange_team=[1, 2, 3],
                blue_team=[4, 5, 6],
                players=[{"user_id": 1, "pre_mmr": 1010, "post_mmr": 1020, "won": True, "delta": 10}],
            ))
            cog.match_history.add_result(MatchResult(
                match_id="legacy",
                guild_id=1,
                channel_id=2,
                winner_side="blue",
                orange_score=0,
                blue_score=0,
                players=[{"user_id": 1, "pre_mmr": 1020, "won": False, "delta": 8}],
            ))
            target = MagicMock(id=1, display_name="Player")
            interaction = MagicMock()
            interaction.response.send_message = AsyncMock()

            await ScrimCog.matchhistory.callback(cog, interaction, target)

        embed = interaction.response.send_message.await_args.kwargs["embed"]
        self.assertEqual(len(embed.fields), 2)
        self.assertIn("Date not recorded", embed.fields[0].name)
        self.assertIn("Not recorded", embed.fields[0].value)
        self.assertIn("Team lineups were not recorded", embed.fields[0].value)
        self.assertIn("3–1", embed.fields[1].value)
        self.assertIn("1,010 → 1,020** (+10)", embed.fields[1].value)
        self.assertIn("Orange:", embed.fields[1].value)

    async def test_matchups_command_keeps_small_sample_message_private(self):
        with tempfile.TemporaryDirectory() as tempdir:
            cog = object.__new__(ScrimCog)
            cog.match_history = MatchHistoryStore(Path(tempdir) / "matches.json")
            target = MagicMock(id=1, display_name="Player")
            interaction = MagicMock()
            interaction.response.send_message = AsyncMock()

            await ScrimCog.matchups.callback(cog, interaction, target)

        embed = interaction.response.send_message.await_args.kwargs["embed"]
        self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])
        self.assertEqual(len(embed.fields), 4)
        self.assertTrue(all("3 minimum" in field.value for field in embed.fields))


if __name__ == "__main__":
    unittest.main()
