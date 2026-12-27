import unittest
from unittest.mock import AsyncMock, Mock, patch

from leaderboard import (
    STAT_LABELS,
    LeaderboardView,
    _leaderboard_embed,
    _leaderboard_file,
    _metric_value,
    _sort_key,
)
from models.player_store import PlayerProfile
from models.ranks import Rank
from models.seasons import current_season_key


class LeaderboardUiTests(unittest.IsolatedAsyncioTestCase):
    async def test_percentage_image_uses_the_sorted_metric_and_page_offset(self):
        guild = Mock()
        guild.get_member.return_value = None
        new = PlayerProfile(user_id=17, rank=Rank.D, scrim_mmr=1400)
        players = sorted([new, self.profile], key=_sort_key("winrate"))
        with patch("leaderboard.render_leaderboard", return_value=b"image") as draw:
            image = await _leaderboard_file(guild, players, "winrate", 2)
            image.close()
        rows = draw.call_args.args[0]
        self.assertEqual([row["display_value"] for row in rows], ["60%", "0%"])
        self.assertEqual([row["position"] for row in rows], [11, 12])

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
        self.assertEqual(_metric_value(self.profile, "mmr"), "1234")
        self.assertEqual(_metric_value(self.profile, "wins"), "6")
        self.assertEqual(_metric_value(self.profile, "winrate"), "60%")
        self.assertEqual(_metric_value(self.profile, "peak_mmr"), "1234")
        self.assertEqual(list(STAT_LABELS.values()), ["MMR", "Wins", "Win Rate %", "Streak", "Peak MMR"])
        self.assertNotIn("season_winrate", STAT_LABELS)

    def test_perfect_record_and_streak_directions(self):
        player = PlayerProfile(user_id=1, wins=4, losses=0, current_streak=4)
        self.assertEqual(_metric_value(player, "wins"), "4")
        self.assertEqual(_metric_value(player, "winrate"), "100%")
        self.assertEqual(_metric_value(player, "streak"), "W4")
        player.losses = 2
        player.current_streak = -2
        self.assertEqual(_metric_value(player, "winrate"), "66.7%")
        self.assertEqual(_metric_value(player, "streak"), "L2")

    def test_peak_order_ignores_lifetime_high_and_old_season(self):
        self.profile.season_peak_mmr = 1350
        other = PlayerProfile(user_id=7, rank=Rank.D, scrim_mmr=1300, peak_mmr=1900,
                              season_key="2020-Q1", season_peak_mmr=1800)
        players = sorted([other, self.profile], key=_sort_key("peak_mmr"))
        self.assertEqual([_metric_value(p, "peak_mmr") for p in players], ["1350", "1300"])

    def test_embed_shows_sort_and_page_context_without_duplicate_rows(self):
        embed = _leaderboard_embed("D", [self.profile], 2, 3, "peak_mmr")
        self.assertIn("**Sorted by Peak MMR**", embed.description)
        self.assertIn(current_season_key(), embed.description)
        self.assertIn("Page 2 of 3", embed.description)
        self.assertNotIn("<@42>", embed.description)
        self.assertIn("menus to change sort or page", embed.footer.text)
        self.assertEqual(embed.image.url, "attachment://leaderboard.png")

    async def test_refresh_reloads_profiles_and_empty_state_explains_next_step(self):
        cog = Mock()
        cog.bot.config.bot_channel_id = 10
        cog.store.players_with_rank.return_value = []
        view = LeaderboardView(cog, 1, [self.profile], "D")
        interaction = Mock()
        interaction.response.edit_message = AsyncMock()

        await view.refresh.callback(interaction)

        cog.store.players_with_rank.assert_called_once_with(Rank.D)
        kwargs = interaction.response.edit_message.await_args.kwargs
        self.assertIn("No ranked players", kwargs["embed"].description)
        self.assertIsNone(kwargs["view"])

    async def test_expired_leaderboard_view_removes_controls_with_guidance(self):
        cog = Mock()
        cog.bot.config.bot_channel_id = 10
        view = LeaderboardView(cog, 1, [self.profile], "D")
        view.message = Mock(embeds=[])
        view.message.edit = AsyncMock()

        await view.on_timeout()

        self.assertIn("run `/leaderboard`", view.message.edit.await_args.kwargs["content"].lower())
        self.assertIsNone(view.message.edit.await_args.kwargs["view"])


if __name__ == "__main__":
    unittest.main()

