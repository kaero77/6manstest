import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock
import discord
from cogs.scrim import ScrimCog
from models.channel_manager import ChannelQueueManager
from models.match import ActiveMatch, MatchState, TeamSide
from models.queue import QueuedPlayer
from models.ranks import Rank
from views.match_views import WinnerVoteView


class Results(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = object.__new__(ScrimCog)
        self.cog.channels = ChannelQueueManager()
        self.m = ActiveMatch("game", 10, [QueuedPlayer(i, str(i), Rank.A) for i in range(6)])
        self.m.state = MatchState.VOTING
        self.cog.channels.store_match(self.m)
        self.cog._finalize_match_winner = AsyncMock()
        self.i = MagicMock()
        self.i.channel = MagicMock(spec=discord.TextChannel)
        self.i.response.edit_message = AsyncMock()
        self.i.response.send_message = AsyncMock()
        self.i.guild.get_channel.return_value.send = AsyncMock()

    async def test_dispute(self):
        self.i.user.id = 7
        await self.cog.handle_dispute(self.i, "game")
        self.assertEqual(self.m.state, MatchState.VOTING)
        self.i.user.id = 1
        await self.cog.handle_dispute(self.i, "game")
        await self.cog.handle_winner_vote(self.i, "game", TeamSide.BLUE)
        self.assertEqual(self.m.state, MatchState.DISPUTED)
        self.assertTrue(self.cog.channels.user_in_active_match(1))
        self.assertFalse(self.m.winner_votes)
        self.cog._finalize_match_winner.assert_not_awaited()

    async def test_duplicate_result(self):
        self.m.winner_votes = dict.fromkeys(range(3), TeamSide.BLUE)
        self.i.user.id = 3
        async def delay(**kwargs):
            await asyncio.sleep(0)
        self.i.response.edit_message.side_effect = delay
        await asyncio.gather(*(self.cog.handle_winner_vote(self.i, "game", TeamSide.BLUE) for _ in range(2)))
        self.cog._finalize_match_winner.assert_awaited_once()

    async def test_controls_and_threshold(self):
        self.assertTrue(WinnerVoteView(self.cog, "game").is_persistent())
        self.assertEqual(self.cog._votes_required(self.m), 4)
        self.m.players = self.m.players[:2]
        self.assertEqual(self.cog._votes_required(self.m), 2)

    async def test_role_failure_keeps_record_and_releases_players(self):
        from unittest.mock import Mock, patch
        del self.cog._finalize_match_winner
        self.cog._timeout_tasks = {}
        self.cog.queue_manager = None
        self.cog.store = Mock()
        self.cog.store.get.return_value.effective_mmr = 1200
        self.cog.store.try_auto_promote.return_value = None
        self.cog.store.try_auto_demote.return_value = None
        self.cog.match_history = Mock()
        self.cog.update_player_discord_roles = AsyncMock(
            side_effect=discord.HTTPException(Mock(status=403, reason="Forbidden"), "roles"))
        self.m.team_orange = self.m.players[:3]
        self.m.team_blue = self.m.players[3:]
        with patch("cogs.scrim.build_match_results_embeds", return_value=[]), self.assertLogs(level="ERROR"):
            await self.cog._finalize_match_winner(self.i.guild, self.m, TeamSide.BLUE)
        self.assertEqual(self.cog.store.record_game.call_count, 6)
        self.cog.match_history.add_result.assert_called_once()
        records = self.cog.match_history.add_result.call_args.args[0].players
        self.assertEqual({row["user_id"] for row in records if row["won"]}, {3, 4, 5})
        self.assertFalse(self.cog.channels.all_active_matches())

    async def test_staff_target_is_scoped_and_unambiguous(self):
        self.m.text_channel_id = 20
        other = ActiveMatch("other", 10, [], text_channel_id=21)
        self.cog.channels.store_match(other)
        self.assertIsNone(self.cog._staff_target(10, None)[0])
        self.assertIs(self.cog._staff_target(10, "GAME")[0], self.m)
        self.assertIs(self.cog._staff_target(21, None)[0], other)
        self.assertIsNone(self.cog._staff_target(21, "game")[0])
        self.assertIsNone(self.cog._staff_target(999, "game")[0])

    async def test_force_end_does_not_retarget_during_defer(self):
        from unittest.mock import Mock
        self.i.channel_id = 10
        self.i.followup.send = AsyncMock()

        async def replace_match(**kwargs):
            self.cog.channels.clear_match("game")
            self.cog.channels.store_match(ActiveMatch("new", 10, [], state=MatchState.VOTING))

        self.i.response.defer = AsyncMock(side_effect=replace_match)
        await self.cog.force_end.callback(self.cog, self.i, Mock(value="blue"))
        self.cog._finalize_match_winner.assert_not_awaited()
        self.i.followup.send.assert_awaited_once()
