import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from cogs.scrim import ScrimCog
from models.channel_manager import ChannelQueueManager
from models.player_store import PlayerStore
from models.queue import QueuedPlayer
from models.ranks import Rank
from queue_manager import QueueManager


class StaffQueueCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        root = Path(self.tempdir.name)
        self.cog = object.__new__(ScrimCog)
        self.cog.config = SimpleNamespace(bot_channel_id=10)
        self.cog.channels = ChannelQueueManager()
        self.cog._opening = set()
        self.cog.store = PlayerStore(root / "players.json")
        self.cog.guild_store = MagicMock()
        self.cog.guild_store.is_scrim_channel.return_value = True
        self.cog.queue_manager = QueueManager(self.cog, root / "queue.db")
        self.guild = MagicMock(spec=discord.Guild)
        self.guild.id = 1
        self.guild.owner_id = 99
        self.interaction = MagicMock()
        self.interaction.guild = self.guild
        self.interaction.user = MagicMock(spec=discord.Member)
        self.interaction.user.id = 7
        self.interaction.user.guild_permissions.administrator = True
        self.interaction.channel_id = 10
        self.interaction.channel = MagicMock(spec=discord.TextChannel)
        self.interaction.channel.id = 10
        self.interaction.channel.guild = self.guild
        self.interaction.response.send_message = AsyncMock()
        self.interaction.response.defer = AsyncMock()
        self.interaction.followup.send = AsyncMock()
        self.cog._refresh_panel = AsyncMock()

    def tearDown(self):
        self.cog.queue_manager.close()
        self.tempdir.cleanup()

    def player(self, user_id: int, name: str, party_id: int | None = None) -> QueuedPlayer:
        return QueuedPlayer(user_id, name, Rank.A, party_id=party_id)

    def target(self, user_id: int, name: str = "Target"):
        member = MagicMock(spec=discord.Member)
        member.id = user_id
        member.display_name = name
        member.mention = f"<@{user_id}>"
        self.cog.store.set_rank(user_id, Rank.A)
        link = f"https://rocketleague.tracker.network/rocket-league/profile/epic/Test{user_id}"
        self.cog.store.submit_tracker(user_id, link)
        self.cog.store.verify_tracker(user_id, link, name, 1500, 99)
        return member

    async def test_staff_cannot_bypass_tracker_review(self):
        target = self.target(21)
        self.cog.store.get(21).pending_tracker_url = "pending"
        await ScrimCog.force_queue_add.callback(self.cog, self.interaction, target)
        self.assertIn("/linktracker", self.interaction.response.send_message.await_args.args[0])
        self.assertEqual(len(self.cog.channels.get_queue(10)), 0)

    async def test_force_add_persists_and_audits(self):
        target = self.target(21, "Player 21")

        await ScrimCog.force_queue_add.callback(self.cog, self.interaction, target)

        roster = self.cog.queue_manager.persisted_queue_rosters()[10]
        self.assertEqual([player.user_id for player in roster], [21])
        audit = self.cog.queue_manager.moderation_actions("queue-10", 1)
        self.assertEqual(audit[0]["action"], "force_queue_add")
        self.assertEqual(audit[0]["actor_id"], 7)
        self.assertIn("Added <@21>", self.interaction.response.send_message.await_args.args[0])
        self.assertTrue(self.interaction.response.send_message.await_args.kwargs["ephemeral"])
        self.cog._refresh_panel.assert_awaited_once_with(10)

    async def test_force_add_full_queue_uses_normal_match_start_path(self):
        for user_id in range(1, 6):
            self.cog.channels.join(10, self.player(user_id, f"Player {user_id}"))
        target = self.target(21)
        self.cog._open_queue = AsyncMock()

        await ScrimCog.force_queue_add.callback(self.cog, self.interaction, target)

        self.cog._open_queue.assert_awaited_once()
        self.assertEqual(len(self.cog.channels.get_queue(10)), 6)
        self.assertEqual(len(self.cog.queue_manager.persisted_queue_rosters()[10]), 6)

    async def test_force_add_keeps_rank_capacity_duplicate_and_active_match_guards(self):
        unranked = MagicMock(spec=discord.Member)
        unranked.id = 44
        unranked.display_name = "Unranked"
        await ScrimCog.force_queue_add.callback(self.cog, self.interaction, unranked)
        self.assertIn("needs a rank", self.interaction.response.send_message.await_args.args[0])
        self.assertEqual(len(self.cog.channels.get_queue(10)), 0)

        target = self.target(21)
        self.cog.channels.join(10, self.player(21, "Existing"))
        await ScrimCog.force_queue_add.callback(self.cog, self.interaction, target)
        self.assertIn("already in this queue", self.interaction.response.send_message.await_args.args[0])
        self.assertEqual(len(self.cog.channels.get_queue(10)), 1)

    async def test_force_remove_removes_party_and_records_audit(self):
        self.cog.channels.join(10, self.player(21, "Player 21", party_id=21))
        self.cog.channels.join(10, self.player(22, "Player 22", party_id=21))
        self.cog.channels.join(10, self.player(23, "Player 23"))
        self.cog.queue_manager.save_queue_roster(10, self.cog.channels.get_queue(10).list_players())
        target = MagicMock(spec=discord.Member)
        target.id = 21
        target.mention = "<@21>"

        await ScrimCog.force_queue_remove.callback(self.cog, self.interaction, target)

        remaining = self.cog.queue_manager.persisted_queue_rosters()[10]
        self.assertEqual([player.user_id for player in remaining], [23])
        self.assertEqual([player.user_id for player in self.cog.channels.get_queue(10).list_players()], [23])
        self.assertIn("party was removed", self.interaction.response.send_message.await_args.args[0])
        self.assertEqual(self.cog.queue_manager.moderation_actions("queue-10", 1)[0]["action"], "force_queue_remove")

    async def test_force_queue_commands_reject_non_staff(self):
        self.interaction.user.guild_permissions.administrator = False
        self.interaction.user.guild_permissions.manage_guild = False
        await ScrimCog.force_queue_add.callback(self.cog, self.interaction, self.target(21))
        self.assertIn("Manage Server", self.interaction.response.send_message.await_args.args[0])
        self.assertEqual(len(self.cog.channels.get_queue(10)), 0)

    async def test_storage_failure_leaves_queue_unchanged(self):
        target = self.target(21)
        with patch.object(self.cog.queue_manager, "save_staff_queue_change", side_effect=sqlite3.OperationalError("busy")):
            await ScrimCog.force_queue_add.callback(self.cog, self.interaction, target)
        self.assertEqual(len(self.cog.channels.get_queue(10)), 0)
        self.assertEqual(self.cog.queue_manager.persisted_queue_rosters(), {})
        self.assertIn("No change was made", self.interaction.response.send_message.await_args.args[0])

    async def test_queue_and_audit_write_roll_back_together_on_audit_failure(self):
        self.cog.queue_manager.save_queue_roster(10, [self.player(1, "One")])
        self.cog.queue_manager._conn.execute(
            "CREATE TRIGGER fail_staff_queue_audit BEFORE INSERT ON match_moderation_audit "
            "BEGIN SELECT RAISE(ABORT, 'test failure'); END"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.cog.queue_manager.save_staff_queue_change(
                10, [self.player(2, "Two")], guild_id=1, actor_id=7,
                action="force_queue_add", reason="test",
            )
        self.assertEqual([p.user_id for p in self.cog.queue_manager.persisted_queue_rosters()[10]], [1])
        self.assertEqual(self.cog.queue_manager.moderation_actions("queue-10", 1), [])


if __name__ == "__main__":
    unittest.main()
