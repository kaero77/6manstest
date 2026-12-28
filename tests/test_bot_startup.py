import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from discord.ext import commands

from bot import ScrimBot


class BotStartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_close_closes_queue_database_before_discord_client(self):
        bot = object.__new__(ScrimBot)
        queue_manager = Mock()
        bot.queue_manager = queue_manager

        with patch.object(commands.Bot, "close", new_callable=AsyncMock) as discord_close:
            await ScrimBot.close(bot)

        queue_manager.close.assert_called_once_with()
        discord_close.assert_awaited_once_with()
        self.assertIsNone(bot.queue_manager)

    async def test_shutdown_cancels_upload_before_closing_sqlite(self):
        bot = object.__new__(ScrimBot)
        worker = bot._upload_task = asyncio.create_task(asyncio.sleep(60))
        queue = bot.queue_manager = Mock()
        queue.close.side_effect = lambda: self.assertTrue(worker.cancelled())
        with patch.object(commands.Bot, "close", new_callable=AsyncMock):
            await ScrimBot.close(bot)
        queue.close.assert_called_once()
        self.assertTrue(worker.cancelled())

    async def test_failed_guild_sync_is_retried_on_next_ready_event(self):
        tree = SimpleNamespace(
            sync=AsyncMock(side_effect=[None, RuntimeError("temporary API failure"), None, []]),
            add_command=Mock(),
        )
        bot = SimpleNamespace(
            user=SimpleNamespace(id=7),
            guilds=[SimpleNamespace(id=10, name="Test Guild")],
            change_presence=AsyncMock(),
            tree=tree,
            cogs={},
            guild_store=SimpleNamespace(all_guild_ids=list),
            queue_manager=None,
            config=SimpleNamespace(bot_channel_id=99),
            get_channel=Mock(return_value=None),
            _guilds_synced=False,
            _sync_failure_reported=False,
        )

        await ScrimBot.on_ready(bot)
        self.assertFalse(bot._guilds_synced)

        await ScrimBot.on_ready(bot)
        self.assertTrue(bot._guilds_synced)
        self.assertEqual(tree.sync.await_count, 4)


if __name__ == "__main__":
    unittest.main()
