import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock

import discord

from cogs.scrim import ScrimCog
from models.channel_manager import ChannelQueueManager
from models.queue import QueuedPlayer
from models.ranks import Rank


class LobbyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = object.__new__(ScrimCog)
        self.cog.store = Mock()
        self.cog.store.get.return_value = Mock(tracker_url="https://rocketleague.tracker.network/rocket-league/profile/epic/Test",
                                               tracker_verified_by=99, user_id=6, rl_name="Test",
                                               pending_tracker_url=None, rl_name_confirmed_at=4102444800)
        self.cog.channels = ChannelQueueManager()
        self.cog.config = Mock(bot_channel_id=10)
        self.cog._opening = set()
        self.cog._timeout_tasks = {}
        self.cog.queue_manager = None
        self.cog.guild_store = Mock()
        self.cog.guild_store.next_match_number.return_value = 1
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.id = 10
        self.channel.name = "queue"
        self.guild = self.channel.guild = MagicMock(spec=discord.Guild)
        self.guild.get_channel.return_value = None
        self.guild.get_member.return_value = None
        self.text = MagicMock(spec=discord.TextChannel, id=11)
        self.guild.create_text_channel.return_value = self.text
        self.voice = self.guild.create_voice_channel.return_value
        self.text.send = AsyncMock()
        self.text.delete = AsyncMock()
        self.voice.delete = AsyncMock()
        self.cog.bot = Mock()
        self.cog.bot.get_channel.return_value = self.channel
        self.cog.bot.get_user.return_value = None
        self.interaction = MagicMock()
        self.interaction.channel = self.channel
        self.interaction.channel_id = 10
        self.interaction.response.defer = AsyncMock()
        self.interaction.response.send_message = AsyncMock()
        self.interaction.followup.send = AsyncMock()
        self.players = [QueuedPlayer(i, str(i), Rank.A) for i in range(1, 7)]
        self.cog._make_queued_player = Mock(return_value=self.players[-1])
        self.manager = self.cog.channels
        for player in self.players[:-1]:
            self.manager.join(10, player)
        self.error = discord.HTTPException(Mock(status=403, reason="Forbidden"), "denied")

    async def asyncTearDown(self):
        for task in self.cog._timeout_tasks.values():
            task.cancel()

    async def join(self):
        await self.cog.handle_queue_join(self.interaction, 10)

    def check_preserved(self):
        self.assertEqual(self.manager.get_queue(10).list_players(), self.players)
        self.assertTrue(all(self.manager.user_queued_channel(p.user_id) == 10 for p in self.players))
        self.assertFalse(self.manager.get_matches_for_channel(10))
        self.assertFalse(self.cog._opening)
        self.assertFalse(self.cog._timeout_tasks)

    async def test_private_room_failure_never_posts_credentials_in_queue(self):
        self.guild.create_text_channel.side_effect = self.error
        with self.assertLogs(level="ERROR"):
            await self.join()
        self.check_preserved()
        self.guild.create_voice_channel.assert_not_awaited()
        self.assertFalse(any("embed" in call.kwargs for call in self.channel.send.await_args_list))

    async def test_voice_failure_then_retry(self):
        self.guild.create_voice_channel.side_effect = self.error
        with self.assertLogs(level="ERROR"):
            await self.join()
        self.check_preserved()
        self.text.delete.assert_awaited_once()
        self.channel.delete.assert_not_awaited()
        self.assertFalse(self.manager.join(10, QueuedPlayer(7, "7", Rank.A))[0])
        self.assertIsNone(self.manager.user_queued_channel(7))
        self.guild.create_voice_channel.side_effect = None
        await self.join()
        match, = self.manager.get_matches_for_channel(10)
        self.assertEqual(match.players, self.players)
        self.assertEqual(len(self.manager.get_queue(10)), 0)
        self.assertIn(match.match_id, self.cog._timeout_tasks)
        self.assertFalse(self.manager.join(11, self.players[0])[0])

    async def test_ready_message_failure(self):
        self.text.send.side_effect = self.error
        with self.assertLogs(level="ERROR"):
            await self.join()
        self.check_preserved()
        self.voice.delete.assert_awaited_once()

    async def test_invalid_force_start(self):
        await self.cog.force_start.callback(self.cog, self.interaction)
        self.assertEqual(self.manager.get_queue(10).list_players(), self.players[:-1])
        self.guild.create_text_channel.assert_not_awaited()

    async def test_concurrent_start_and_cancellation(self):
        started = asyncio.Event()

        async def wait_for_voice(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.guild.create_voice_channel.side_effect = wait_for_voice
        task = asyncio.create_task(self.join())
        await asyncio.wait_for(started.wait(), 2)
        await self.join()
        await self.cog.force_start.callback(self.cog, self.interaction)
        self.guild.create_text_channel.assert_awaited_once()
        self.assertFalse(self.manager.join(11, self.players[0])[0])
        self.assertTrue(self.manager.join(11, QueuedPlayer(7, "7", Rank.A))[0])
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.check_preserved()

    async def test_forced_start_failure_preserves_partial_queue(self):
        self.manager.leave(10, 5)
        self.guild.create_voice_channel.side_effect = self.error
        with self.assertLogs(level="ERROR"):
            await self.cog.force_start.callback(self.cog, self.interaction)
        self.assertEqual(self.manager.get_queue(10).list_players(), self.players[:4])
        self.assertFalse(self.cog._opening)
        self.guild.create_voice_channel.assert_awaited_once()

    async def test_failed_announcement_does_not_block_match(self):
        self.channel.send.side_effect = [self.error, MagicMock()]
        with self.assertLogs(level="ERROR"):
            await self.join()
        self.assertEqual(len(self.manager.get_matches_for_channel(10)), 1)

    async def test_missing_voice_warning_and_expiry(self):
        from unittest.mock import patch
        await self.join()
        match, = self.manager.get_matches_for_channel(10)
        self.cog._cancel_timeout(match.match_id)
        match.text_channel_id = 11
        match.lobby_voice_id = 16
        voice = MagicMock(spec=discord.VoiceChannel)
        voice.members = [Mock(id=1)]
        self.guild.get_channel.side_effect = {10: self.channel, 11: self.text, 16: voice}.get
        with patch("cogs.scrim.asyncio.sleep", new_callable=AsyncMock):
            task = asyncio.create_task(self.cog._lobby_timeout(self.guild, match.match_id))
            self.cog._timeout_tasks[match.match_id] = task
            await task
        sent = [call.kwargs.get("content", "") for call in self.text.send.await_args_list[1:]]
        warning = next((content for content in sent if "<@2>" in content), "\n".join(sent))
        self.assertNotIn("<@1>", warning)
        self.assertIn("<@2>", warning)
        self.assertFalse(self.manager.all_active_matches())
        self.assertFalse(self.cog._timeout_tasks)
        voice.delete.assert_awaited_once()

    async def test_decline_requires_membership(self):
        await self.join()
        match, = self.manager.get_matches_for_channel(10)
        self.interaction.user.id = 88
        await self.cog.handle_decline(self.interaction, match.match_id)
        self.assertTrue(self.manager.all_active_matches())
        self.interaction.user.id = 1
        self.interaction.guild = self.guild
        await self.cog.handle_decline(self.interaction, match.match_id)
        self.assertFalse(self.manager.all_active_matches())

    async def test_second_team_channel_failure(self):
        await self.join()
        match, = self.manager.get_matches_for_channel(10)
        match.team_orange, match.team_blue = self.players[:3], self.players[3:]
        match.text_channel_id, match.lobby_voice_id = 11, 16
        self.guild.get_channel.side_effect = {10: self.channel, 11: self.text, 16: self.voice}.get
        orange = MagicMock(spec=discord.VoiceChannel)
        self.guild.create_voice_channel.side_effect = [orange, self.error]
        with self.assertLogs(level="ERROR"):
            await self.cog._finalize_teams_and_create_channels(self.guild, match)
        orange.delete.assert_awaited_once()
        self.text.delete.assert_awaited_once()
        self.channel.delete.assert_not_awaited()
        self.assertFalse(self.manager.all_active_matches())

    async def ready_lobby(self):
        await self.join()
        match, = self.manager.get_matches_for_channel(10)
        match.text_channel_id, match.lobby_voice_id = 11, 16
        voice = MagicMock(spec=discord.VoiceChannel)
        voice.members = [Mock(id=p.user_id) for p in match.players]
        self.guild.get_channel.side_effect = {10: self.channel, 11: self.text, 16: voice}.get
        self.text.send.reset_mock()
        return match, voice

    async def test_simultaneous_voice_checks_open_one_vote(self):
        match, _ = await self.ready_lobby()
        async def delayed(**kwargs):
            await asyncio.sleep(0)
            return MagicMock()
        self.text.send.side_effect = delayed
        opened = await asyncio.gather(*(self.cog._maybe_start_team_selection(self.guild, match) for _ in range(3)))
        self.assertEqual(sum(opened), 1)
        self.text.send.assert_awaited_once()
        self.assertIn(match.match_id, self.cog._timeout_tasks)

    async def test_departure_while_sending_vote_keeps_lobby_timer(self):
        match, voice = await self.ready_lobby()
        timer = self.cog._timeout_tasks[match.match_id]
        message = AsyncMock()
        async def departure(**kwargs):
            voice.members.pop()
            return message
        self.text.send.side_effect = departure
        self.assertFalse(await self.cog._maybe_start_team_selection(self.guild, match))
        self.assertIs(self.cog._timeout_tasks[match.match_id], timer)
        message.delete.assert_awaited_once()

    async def test_failed_vote_after_cancel_cannot_resurrect_match(self):
        from models.match import MatchState
        match, _ = await self.ready_lobby()
        async def cancel(**kwargs):
            await self.cog._cancel_match(self.guild, match)
            raise self.error
        self.text.send.side_effect = cancel
        with self.assertLogs(level="ERROR"):
            self.assertFalse(await self.cog._maybe_start_team_selection(self.guild, match))
        self.assertEqual(match.state, MatchState.DONE)
        self.assertFalse(self.cog._timeout_tasks)

    async def test_deadline_retries_inflight_vote_failure(self):
        from unittest.mock import patch
        match, _ = await self.ready_lobby()
        self.cog._cancel_timeout(match.match_id)
        started, release = asyncio.Event(), asyncio.Event()
        async def interrupted(**kwargs):
            started.set()
            await release.wait()
            raise self.error
        self.text.send.side_effect = interrupted
        with self.assertLogs(level="ERROR"), patch("cogs.scrim.asyncio.sleep", new_callable=AsyncMock):
            first = asyncio.create_task(self.cog._maybe_start_team_selection(self.guild, match))
            await asyncio.wait_for(started.wait(), 2)
            deadline = asyncio.create_task(self.cog._lobby_timeout(self.guild, match.match_id))
            release.set()
            await asyncio.wait_for(asyncio.gather(first, deadline), 2)
        self.assertEqual(self.text.send.await_count, 2)
        self.assertIn("Could not post the team vote", self.channel.send.await_args.kwargs["content"])
        self.text.delete.assert_awaited_once()
        self.channel.delete.assert_not_awaited()
        self.assertFalse(self.manager.all_active_matches())
