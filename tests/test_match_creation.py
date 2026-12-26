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
        self.cog.channels = ChannelQueueManager()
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
        self.text = self.guild.create_text_channel.return_value = MagicMock(spec=discord.TextChannel)
        self.voice = self.guild.create_voice_channel.return_value
        self.text.send = AsyncMock()
        self.text.delete = AsyncMock()
        self.voice.delete = AsyncMock()
        self.cog.bot = Mock()
        self.cog.bot.get_channel.return_value = self.channel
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

    async def test_voice_failure_then_retry(self):
        self.guild.create_voice_channel.side_effect = self.error
        with self.assertLogs(level="ERROR"):
            await self.join()
        self.check_preserved()
        self.text.delete.assert_awaited_once()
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
        self.text.delete.assert_awaited_once()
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
        self.text.delete.assert_awaited_once()

    async def test_forced_start_failure_preserves_partial_queue(self):
        self.manager.leave(10, 5)
        self.guild.create_text_channel.side_effect = self.error
        with self.assertLogs(level="ERROR"):
            await self.cog.force_start.callback(self.cog, self.interaction)
        self.assertEqual(self.manager.get_queue(10).list_players(), self.players[:4])
        self.assertFalse(self.cog._opening)
        self.guild.create_voice_channel.assert_not_awaited()

    async def test_failed_announcement_does_not_block_match(self):
        self.channel.send.side_effect = self.error
        with self.assertLogs(level="ERROR"):
            await self.join()
        self.assertEqual(len(self.manager.get_matches_for_channel(10)), 1)

    async def test_missing_voice_warning_and_expiry(self):
        from unittest.mock import patch
        await self.join()
        match, = self.manager.get_matches_for_channel(10)
        self.cog._cancel_timeout(match.match_id)
        match.text_channel_id = 15
        match.lobby_voice_id = 16
        voice = MagicMock(spec=discord.VoiceChannel)
        voice.members = [Mock(id=1)]
        self.guild.get_channel.side_effect = {10: self.channel, 15: self.text, 16: voice}.get
        with patch("cogs.scrim.asyncio.sleep", new_callable=AsyncMock):
            task = asyncio.create_task(self.cog._lobby_timeout(self.guild, match.match_id))
            self.cog._timeout_tasks[match.match_id] = task
            await task
        warning = self.text.send.await_args.args[0]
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
        match.text_channel_id, match.lobby_voice_id = 15, 16
        self.guild.get_channel.side_effect = {10: self.channel, 15: self.text, 16: self.voice}.get
        orange = MagicMock(spec=discord.VoiceChannel)
        self.guild.create_voice_channel.side_effect = [orange, self.error]
        with self.assertLogs(level="ERROR"):
            await self.cog._finalize_teams_and_create_channels(self.guild, match)
        orange.delete.assert_awaited_once()
        self.text.delete.assert_awaited_once()
        self.assertFalse(self.manager.all_active_matches())
