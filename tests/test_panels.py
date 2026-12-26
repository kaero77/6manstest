import asyncio
import sqlite3
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import discord

from models.channel_manager import ChannelQueueManager
from queue_manager import QueueManager


class Panels(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        cog = Mock()
        cog.channels = ChannelQueueManager()
        cog.config.bot_channel_id = 10
        cog.guild_store.get_ping_button.return_value = {"role_id": 42}
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.id = 10
        self.channel.last_message_id = None
        self.channel.guild.id = 20
        cog.bot.get_channel.return_value = self.channel
        self.old = self.channel.get_partial_message.return_value
        self.old.edit = AsyncMock()
        self.old.delete = AsyncMock()
        self.channel.send.return_value.id = 31
        with patch("queue_manager.sqlite3.connect", return_value=Mock()), patch("queue_manager.DB_PATH"):
            self.manager = QueueManager(cog)
        self.rows = {}
        self.manager._get_panel = self.rows.get
        self.manager._save_panel = lambda g, c, m: self.rows.update({c: (g, c, m)})

    async def test_simultaneous_refresh_and_integrated_ping(self):
        async def slow_send(**kwargs):
            await asyncio.sleep(0)
            return Mock(id=31)
        self.channel.send.side_effect = slow_send
        await asyncio.gather(*(self.manager.refresh_panel(10) for _ in range(3)))
        self.channel.send.assert_awaited_once()
        self.assertEqual(self.old.edit.await_count, 2)
        view = self.old.edit.await_args.kwargs["view"]
        self.assertTrue(view.is_persistent())
        self.assertEqual(len(view.children), 4)
        self.assertIn("scrim:ping:10", [b.custom_id for b in view.children])

    async def test_result_and_chat_burst_moves_panel_once_without_loop(self):
        from cogs.scrim import ScrimCog
        cog = self.manager.cog
        cog.queue_manager = self.manager
        cog.bot.user.id = 100
        self.rows[10] = (20, 10, 25)
        messages = [Mock(channel=self.channel, id=i, author=Mock(id=100 if i != 28 else 200),
                         components=[]) for i in (27, 28, 30)]
        with patch("cogs.scrim.asyncio.sleep", new_callable=AsyncMock):
            await asyncio.gather(*(ScrimCog.on_message(cog, msg) for msg in messages))
            await ScrimCog.on_message(cog, Mock(channel=self.channel, id=31))
            panel = Mock(channel=self.channel, id=32, author=cog.bot.user,
                         components=[Mock(children=[Mock(custom_id="scrim:queue:join:10")])])
            await ScrimCog.on_message(cog, panel)
        self.channel.send.assert_awaited_once()
        self.old.delete.assert_awaited_once()
        self.assertEqual(self.rows[10][2], 31)

    async def test_message_does_not_create_unconfigured_panel(self):
        self.assertFalse(await self.manager.refresh_panel(10, after_message_id=30))
        self.channel.send.assert_not_awaited()

    async def test_refresh_moves_buried_panel_but_edits_latest_in_place(self):
        self.rows[10] = (20, 10, 25)
        self.channel.last_message_id = 30
        await self.manager.refresh_panel(10)
        self.channel.last_message_id = 31
        await self.manager.refresh_panel(10)
        self.channel.send.assert_awaited_once()
        self.old.edit.assert_awaited_once()

    async def test_transient_edit_failure_preserves_message(self):
        self.rows[10] = (20, 10, 30)
        self.old.edit.side_effect = discord.HTTPException(Mock(status=503, reason="busy"), "retry")
        with self.assertLogs(level="ERROR"):
            self.assertFalse(await self.manager.refresh_panel(10))
        self.channel.send.assert_not_awaited()
        self.old.delete.assert_not_awaited()
        self.assertEqual(self.rows[10][2], 30)

    async def test_deleted_panel_recreated(self):
        self.rows[10] = (20, 10, 30)
        self.old.edit.side_effect = discord.NotFound(Mock(status=404, reason="missing"), "deleted")
        self.assertTrue(await self.manager.refresh_panel(10))
        self.assertEqual(self.rows[10][2], 31)
        self.old.delete.assert_not_awaited()

    async def test_repost_storage_failure_preserves_original(self):
        self.rows[10] = (20, 10, 30)
        self.manager._save_panel = Mock(side_effect=sqlite3.Error("busy"))
        self.channel.send.return_value.delete = AsyncMock()
        with self.assertLogs(level="ERROR"):
            self.assertFalse(await self.manager.refresh_panel(10, repost=True))
        self.old.delete.assert_not_awaited()
        self.channel.send.return_value.delete.assert_awaited_once()
        self.manager._conn.rollback.assert_called_once()

    async def test_repost_send_failure_keeps_old_panel(self):
        self.rows[10] = (20, 10, 30)
        self.channel.send.side_effect = discord.Forbidden(Mock(status=403, reason="denied"), "send")
        with self.assertLogs(level="ERROR"):
            self.assertFalse(await self.manager.refresh_panel(10, repost=True))
        self.old.delete.assert_not_awaited()
        self.assertEqual(self.rows[10][2], 30)

    async def test_disabled_channel_not_restored(self):
        self.manager.cog.guild_store.is_scrim_channel.return_value = False
        self.assertFalse(await self.manager.refresh_panel(10))
        self.channel.send.assert_not_awaited()

    async def test_panel_refresh_is_blocked_outside_bot_channel(self):
        self.manager.cog.config.bot_channel_id = 1513937364106477650
        self.assertFalse(await self.manager.refresh_panel(10))
        self.old.edit.assert_not_awaited()
        self.channel.send.assert_not_awaited()
