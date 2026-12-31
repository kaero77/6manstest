import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import discord

from cogs.scrim import ScrimCog
from models.channel_manager import ChannelQueueManager
from models.queue import QueuedPlayer
from models.ranks import Rank
from queue_manager import QueueManager


class ActiveMatchRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.db_path = Path(self.tempdir.name) / "queue_manager.db"
        self.manager = QueueManager(Mock(), self.db_path)
        self.addCleanup(self.manager.close)

    def test_recovery_journal_survives_restart_and_tracks_terminal_state(self):
        self.manager.begin_active_match(1, "match-a", 10, [1, 2, 3, 4, 5, 6])
        self.manager.track_match_channel("match-a", 20)
        self.manager.finish_active_match("match-a")
        self.manager.close()

        restored = QueueManager(Mock(), self.db_path)
        self.addCleanup(restored.close)
        self.assertEqual(restored.interrupted_matches(), [{
            "match_id": "match-a",
            "guild_id": 1,
            "lobby_channel_id": 10,
            "player_ids": [1, 2, 3, 4, 5, 6],
            "channel_ids": [20],
            "terminal": True,
        }])

    def test_track_rejects_unknown_match(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.manager.track_match_channel("missing", 20)

    def test_queue_roster_and_moderation_audit_persist_in_shared_sqlite(self):
        player = QueuedPlayer(3, "Player Three", Rank.C, scrim_mmr=1440, party_id=3)
        self.manager.save_queue_roster(10, [player])
        self.manager.record_moderation_action("match-a", 1, 99, "force_blue", "Verified screenshots")
        self.manager.close()

        restored = QueueManager(Mock(), self.db_path)
        self.addCleanup(restored.close)
        queue = restored.persisted_queue_rosters()[10]
        self.assertEqual((queue[0].user_id, queue[0].rank, queue[0].mmr, queue[0].party_id),
                         (3, Rank.C, 1440, 3))
        self.assertEqual(restored.moderation_actions("match-a", 1)[0]["reason"], "Verified screenshots")
        restored.clear_queue_roster(10)
        self.assertNotIn(10, restored.persisted_queue_rosters())

    def test_channel_manager_restores_queue_roster_without_duplicate_members(self):
        queue = ChannelQueueManager(max_size=6)
        players = [QueuedPlayer(1, "one", Rank.D), QueuedPlayer(2, "two", Rank.C)]
        self.assertTrue(queue.restore_queued_players(10, players))
        self.assertEqual([player.user_id for player in queue.get_queue(10).list_players()], [1, 2])
        self.assertFalse(queue.restore_queued_players(11, [QueuedPlayer(1, "one", Rank.D)]))

    def test_restore_only_explicitly_enabled_queues(self):
        cog = object.__new__(ScrimCog)
        cog.queue_manager = self.manager
        cog.channels = ChannelQueueManager()
        cog.store = Mock()
        cog.store.get.return_value = Mock(tracker_url="https://rocketleague.tracker.network/rocket-league/profile/epic/Test",
                                               tracker_verified_by=99, user_id=6, rl_name="Test",
                                               pending_tracker_url=None, rl_name_confirmed_at=4102444800)
        cog.guild_store = Mock()
        cog.guild_store.is_scrim_channel.side_effect = lambda gid, cid: gid == 1 and cid in (10, 11)
        cog.bot = Mock()
        cog.bot.get_channel.side_effect = lambda cid: MagicMock(
            spec=discord.TextChannel, guild=Mock(id=1), id=cid)
        for cid in (10, 11, 12):
            self.manager.save_queue_roster(cid, [QueuedPlayer(cid, str(cid), Rank.A)])
        cog.restore_persisted_queues()
        for cid in (10, 11):
            self.assertEqual(cog.channels.user_queued_channel(cid), cid)
        self.assertIsNone(cog.channels.user_queued_channel(12))
        self.assertNotIn(12, self.manager.persisted_queue_rosters())

    async def test_restart_cancels_match_cleans_channels_and_releases_journal(self):
        self.manager.begin_active_match(1, "match-a", 10, [1, 2, 3, 4, 5, 6])
        self.manager.track_match_channel("match-a", 20)
        self.manager.track_match_channel("match-a", 21)
        self.manager.track_match_channel("match-a", 10)
        room = MagicMock(spec=discord.TextChannel, id=21)
        queue_channel = MagicMock(spec=discord.TextChannel)
        queue_channel.id = 10
        temp_channel = MagicMock(spec=discord.VoiceChannel)
        temp_channel.id = 20
        temp_channel.delete = AsyncMock()
        guild = Mock()
        guild.get_channel.side_effect = lambda cid: {10: queue_channel, 20: temp_channel, 21: room}.get(cid)
        cog = object.__new__(ScrimCog)
        cog.bot = Mock()
        cog.bot.get_guild.return_value = guild
        cog.guild_store = Mock()
        cog.guild_store.is_scrim_channel.side_effect = lambda gid, cid: cid == 10
        cog.queue_manager = self.manager
        cog.match_history = Mock()
        cog.match_history.get_result.return_value = None
        cog._startup_recovery_ids = {"match-a"}

        with patch("cogs.scrim.send_to_allowed_channel", new_callable=AsyncMock) as send:
            await cog.recover_interrupted_matches()

        temp_channel.delete.assert_awaited_once()
        room.delete.assert_awaited_once()
        queue_channel.delete.assert_not_awaited()
        send.assert_awaited_once()
        self.assertIn("cancelled by a bot restart", send.await_args.args[2])
        self.assertEqual(self.manager.interrupted_matches(), [])

    async def test_restart_retains_journal_when_discord_cleanup_fails(self):
        self.manager.begin_active_match(1, "match-a", 10, [1, 2])
        self.manager.track_match_channel("match-a", 20)
        temp_channel = MagicMock(spec=discord.VoiceChannel)
        temp_channel.delete = AsyncMock(side_effect=discord.Forbidden(Mock(), "missing permissions"))
        guild = Mock()
        guild.get_channel.side_effect = lambda cid: temp_channel if cid == 20 else None
        cog = object.__new__(ScrimCog)
        cog.bot = Mock()
        cog.bot.get_guild.return_value = guild
        cog.guild_store = Mock()
        cog.guild_store.is_scrim_channel.side_effect = lambda gid, cid: cid == 10
        cog.queue_manager = self.manager
        cog.match_history = Mock()
        cog.match_history.get_result.return_value = None
        cog._startup_recovery_ids = {"match-a"}

        with self.assertLogs(level="ERROR"):
            await cog.recover_interrupted_matches()

        self.assertEqual(len(self.manager.interrupted_matches()), 1)


if __name__ == "__main__":
    unittest.main()
