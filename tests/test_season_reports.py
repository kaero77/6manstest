import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from cogs.scrim import ScrimCog
from models.player_store import PlayerProfile, PlayerStore
from models.seasons import is_season_key, season_awards, season_standings


class SeasonReportTests(unittest.TestCase):
    def test_season_key_validation(self):
        self.assertTrue(is_season_key("2026-Q4"))
        self.assertFalse(is_season_key("2026-Q5"))
        self.assertFalse(is_season_key("26-Q4"))
        self.assertFalse(is_season_key("1999-Q1"))

    def test_standings_and_awards_use_minimum_sample_and_keep_ties(self):
        first = PlayerProfile(
            user_id=1,
            season_key="2026-Q4",
            season_games=10,
            season_wins=8,
            season_losses=2,
            season_mmr_delta=100,
            season_peak_mmr=1600,
            scrim_mmr=1550,
            rank=None,
        )
        tied = PlayerProfile(
            user_id=2,
            season_history={"2026-Q4": {
                "games": 10, "wins": 8, "losses": 2, "mmr_delta": 100,
                "peak_mmr": 1590, "final_mmr": 1550, "rank": "B",
            }},
        )
        low_sample = PlayerProfile(
            user_id=3,
            season_history={"2026-Q4": {
                "games": 2, "wins": 2, "losses": 0, "mmr_delta": 500,
                "peak_mmr": 2000, "final_mmr": 2000, "rank": "A",
            }},
        )

        rows = season_standings([first, tied, low_sample], "2026-Q4")
        awards = season_awards(rows)

        self.assertEqual([row["user_id"] for row in rows], [1, 2])
        self.assertEqual([row["user_id"] for row in awards["top_mmr"]], [1, 2])
        self.assertEqual([row["user_id"] for row in awards["most_wins"]], [1, 2])
        self.assertEqual([row["user_id"] for row in awards["most_improved"]], [1, 2])
        self.assertEqual([row["user_id"] for row in awards["best_win_rate"]], [1, 2])

    def test_existing_profile_season_key_bootstraps_manual_active_season(self):
        with tempfile.TemporaryDirectory() as tempdir:
            path = Path(tempdir) / "players.json"
            path.write_text(
                '{"7":{"rank":"B","scrim_mmr":1600,"season_key":"2026-Q3",'
                '"season_games":8,"season_wins":5,"season_losses":3,"season_mmr_delta":24}}',
                encoding="utf-8",
            )
            store = PlayerStore(path)
            loaded = PlayerStore(path).get(7)

        self.assertEqual(store.active_season_key, "2026-Q3")
        self.assertEqual(loaded.season_key, "2026-Q3")
        self.assertEqual(loaded.season_wins, 5)
        self.assertEqual(loaded.season_games, 8)

    def test_legacy_profiles_from_different_quarters_keep_history_during_upgrade(self):
        with tempfile.TemporaryDirectory() as tempdir:
            path = Path(tempdir) / "players.json"
            path.write_text(
                '{"7":{"rank":"B","season_key":"2026-Q3","season_games":8,"season_wins":5},'
                '"8":{"rank":"A","season_key":"2026-Q4","season_games":6,"season_wins":4}}',
                encoding="utf-8",
            )
            store = PlayerStore(path)

        old_profile = store.get(7)
        self.assertEqual(store.active_season_key, "2026-Q4")
        self.assertEqual(old_profile.season_key, "2026-Q4")
        self.assertEqual(old_profile.season_games, 0)
        self.assertEqual(old_profile.season_history["2026-Q3"]["wins"], 5)


class SeasonCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_season_command_reports_saved_standings_ephemerally(self):
        with tempfile.TemporaryDirectory() as tempdir:
            cog = object.__new__(ScrimCog)
            cog.store = PlayerStore(Path(tempdir) / "players.json")
            profile = cog.store.get(1)
            profile.season_key = "2026-Q4"
            profile.season_games = 5
            profile.season_wins = 4
            profile.season_losses = 1
            profile.season_mmr_delta = 30
            profile.season_peak_mmr = 1530
            profile.scrim_mmr = 1530
            interaction = MagicMock()
            interaction.response.send_message = AsyncMock()

            await ScrimCog.season.callback(cog, interaction, "2026-Q4")

        kwargs = interaction.response.send_message.await_args.kwargs
        embed = kwargs["embed"]
        self.assertTrue(kwargs["ephemeral"])
        self.assertEqual("season standings", embed.fields[0].name.lower())
        self.assertIn("<@1>", embed.fields[0].value)
        self.assertIn("30 MMR", embed.fields[-1].value)

    async def test_season_command_rejects_invalid_key_without_store_access(self):
        cog = object.__new__(ScrimCog)
        interaction = MagicMock()
        interaction.response.send_message = AsyncMock()

        await ScrimCog.season.callback(cog, interaction, "2026-Q5")

        interaction.response.send_message.assert_awaited_once()
        self.assertIn("Use a season key", interaction.response.send_message.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
