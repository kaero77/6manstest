import sqlite3
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

from cogs.scrim import ScrimCog
from models.channel_manager import ChannelQueueManager
from models.queue import QueuedPlayer
from models.ranks import Rank


class QueueInactivityTests(unittest.IsolatedAsyncioTestCase):
    def test_expired_players_are_found_at_one_hour_and_party_is_kept_together(self):
        now = datetime(2026, 12, 26, 22, 0, tzinfo=UTC)
        queue = ChannelQueueManager()
        players = [
            QueuedPlayer(1, "Expired", Rank.C, joined_at=now - timedelta(hours=1), party_id=1),
            QueuedPlayer(2, "Party member", Rank.C, joined_at=now - timedelta(minutes=30), party_id=1),
            QueuedPlayer(3, "Still active", Rank.C, joined_at=now - timedelta(minutes=59)),
        ]
        for player in players:
            self.assertTrue(queue.join(10, player)[0])

        expired = queue.inactive_queue_players(now=now)

        self.assertEqual([player.user_id for player in expired[10]], [1, 2])
        self.assertEqual({player.user_id for player in queue.get_queue(10).list_players()}, {1, 2, 3})

    async def test_cleanup_persists_removal_refreshes_panel_and_notifies_players(self):
        now = datetime(2026, 12, 26, 22, 0, tzinfo=UTC)
        cog = object.__new__(ScrimCog)
        cog.channels = ChannelQueueManager()
        expired = QueuedPlayer(1, "Expired", Rank.C, joined_at=now - timedelta(hours=1))
        active = QueuedPlayer(2, "Active", Rank.B, joined_at=now - timedelta(minutes=30))
        cog.channels.join(10, expired)
        cog.channels.join(10, active)

        member = Mock()
        member.send = AsyncMock()
        guild = Mock()
        guild.get_member.side_effect = lambda user_id: member if user_id == 1 else None
        channel = Mock(guild=guild)
        cog.bot = Mock()
        cog.bot.get_channel.return_value = channel
        cog.queue_manager = Mock()
        cog._refresh_panel = AsyncMock()

        removed = await cog.expire_inactive_queued_players(now=now)

        self.assertEqual(removed, 1)
        self.assertIsNone(cog.channels.user_queued_channel(1))
        self.assertEqual(cog.channels.user_queued_channel(2), 10)
        cog.queue_manager.save_queue_roster.assert_called_once_with(10, [active])
        cog._refresh_panel.assert_awaited_once_with(10)
        member.send.assert_awaited_once()
        self.assertIn("hour", member.send.await_args.args[0])

    async def test_storage_failure_keeps_expired_player_queued_for_safe_retry(self):
        now = datetime(2026, 12, 26, 22, 0, tzinfo=UTC)
        cog = object.__new__(ScrimCog)
        cog.channels = ChannelQueueManager()
        player = QueuedPlayer(1, "Expired", Rank.C, joined_at=now - timedelta(hours=2))
        cog.channels.join(10, player)
        cog.queue_manager = Mock()
        cog.queue_manager.save_queue_roster.side_effect = sqlite3.OperationalError("busy")
        cog.bot = Mock()
        cog._refresh_panel = AsyncMock()

        with self.assertLogs("cogs.scrim", level="ERROR"):
            removed = await cog.expire_inactive_queued_players(now=now)

        self.assertEqual(removed, 0)
        self.assertEqual(cog.channels.user_queued_channel(1), 10)
        cog._refresh_panel.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
