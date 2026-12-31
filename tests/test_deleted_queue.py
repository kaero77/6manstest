import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

import discord

from cogs.scrim import ScrimCog
from models.channel_manager import ChannelQueueManager
from models.guild_store import GuildStore
from models.queue import QueuedPlayer
from models.ranks import Rank
from queue_manager import QueueManager
from services.staff_access import StaffAccess


class DeletedQueueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.cog = cog = object.__new__(ScrimCog)
        self.store = cog.guild_store = GuildStore(root / "guilds.json")
        self.manager = cog.queue_manager = QueueManager(cog, root / "queue.db")
        self.addCleanup(self.manager.close)
        cog.channels = ChannelQueueManager()
        cog.staff_access = StaffAccess(self.store, cog.channels)
        self.guild = Mock(id=1)
        self.guild.get_channel.side_effect = lambda cid: None if cid == 10 else Mock()
        self.guild.fetch_channel = AsyncMock()
        cog.bot = Mock(guilds=[self.guild])
        for cid in (10, 110):
            self.store.add_scrim_channel(1, cid)
            self.store.set_queue_panel(1, cid, 50)
            self.store.set_channel_rank_link(1, cid, 9)
            self.store.set_ping_button(1, cid, 8, 60)
            self.manager._save_panel(1, cid, 50)
            player = QueuedPlayer(cid, "Player", Rank.A)
            cog.channels.join(cid, player)
            self.manager.save_queue_roster(cid, [player])
        self.store.set_tracker_channels(1, 20, 21)
        self.store.save_staff_access(1, 7, {"7:10": {}, "7:110": {}})
        self.manager.begin_active_match(1, "match", 10, [5])

    def check_cleanup(self):
        saved = GuildStore(self.store.path)
        self.assertEqual(saved.list_scrim_channels(1), [110])
        self.assertEqual(saved.staff_role(1), 7)
        self.assertEqual(saved.tracker_channels(1), (20, 21))
        self.assertEqual(saved.staff_overwrites(1), {"7:110": {}})
        self.assertIsNone(saved.get_queue_panel(1, 10))
        self.assertIsNone(saved.get_channel_rank_link(1, 10))
        self.assertIsNone(saved.get_ping_button(1, 10))
        self.assertEqual(saved.get_queue_panel(1, 110), 50)
        self.assertIsNone(self.manager._get_panel(10))
        self.assertIsNotNone(self.manager._get_panel(110))
        self.assertEqual(list(self.manager.persisted_queue_rosters()), [110])
        self.assertIsNone(self.cog.channels.user_queued_channel(10))
        self.assertEqual(self.cog.channels.user_queued_channel(110), 110)
        self.assertEqual(len(self.manager.interrupted_matches()), 1)

    async def test_ready_removes_only_unknown_channel_before_staff_sync(self):
        self.guild.fetch_channel.side_effect = discord.NotFound(Mock(status=404), {"code": 10003})
        self.cog._sync_staff = AsyncMock()
        await self.cog.on_ready()
        await self.cog.on_ready()
        self.guild.fetch_channel.assert_awaited_once_with(10)
        self.check_cleanup()

    async def test_gateway_deletion(self):
        await self.cog.on_guild_channel_delete(Mock(spec=discord.TextChannel, guild=self.guild, id=10))
        self.guild.fetch_channel.assert_not_awaited()
        self.check_cleanup()

    async def test_missing_cache_forbidden_and_unrelated_errors_preserve_queue(self):
        for error in (None, discord.Forbidden(Mock(status=403), "denied"),
                      discord.NotFound(Mock(status=404), {"code": 10004}),
                      discord.HTTPException(Mock(status=503), "busy"), TimeoutError()):
            self.guild.fetch_channel.side_effect = error
            await self.cog._check_missing_queues(self.guild)
            self.assertTrue(self.store.is_scrim_channel(1, 10))
            self.assertIn(10, self.manager.persisted_queue_rosters())

    async def test_retry_after_storage_error(self):
        with self.assertLogs(level="ERROR"):
            with patch.object(self.manager, "forget_deleted_queue", side_effect=sqlite3.Error):
                await self.cog._forget_deleted_queue(1, 10)
            self.assertTrue(self.store.is_scrim_channel(1, 10))
            with patch.object(self.store, "_save", side_effect=OSError):
                await self.cog._forget_deleted_queue(1, 10)
            self.assertTrue(self.store.is_scrim_channel(1, 10))
        await self.cog._forget_deleted_queue(1, 10)
        self.check_cleanup()
