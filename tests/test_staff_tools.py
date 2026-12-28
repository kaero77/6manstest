import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from cogs.scrim import ScrimCog
from models.channel_manager import ChannelQueueManager
from models.match_history import MatchHistoryStore
from models.queue import QueuedPlayer
from models.ranks import Rank
from views.staff_views import StaffActionConfirmView, StaffOverviewView


class StaffToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.cog = object.__new__(ScrimCog)
        self.cog.config = SimpleNamespace(bot_channel_id=10)
        self.cog.channels = ChannelQueueManager()
        self.cog._opening = set()
        self.cog.match_history = MatchHistoryStore(Path(self.tempdir.name) / "matches.json")
        self.cog.queue_manager = None
        self.guild = MagicMock(spec=discord.Guild, id=1, owner_id=99)
        self.member = MagicMock(spec=discord.Member, id=7)
        self.member.guild_permissions.administrator = True
        self.interaction = MagicMock()
        self.interaction.guild = self.guild
        self.interaction.user = self.member
        self.interaction.response.send_message = AsyncMock()
        self.interaction.response.edit_message = AsyncMock()

    def tearDown(self):
        self.tempdir.cleanup()

    async def test_staff_overview_is_private_and_has_refresh_control(self):
        await ScrimCog.staff_overview.callback(self.cog, self.interaction)

        kwargs = self.interaction.response.send_message.await_args.kwargs
        self.assertTrue(kwargs["ephemeral"])
        self.assertIn("0/6", kwargs["embed"].fields[0].name)
        self.assertIn("No active matches", kwargs["embed"].fields[1].value)
        self.assertIsInstance(kwargs["view"], StaffOverviewView)

    async def test_staff_overview_rejects_non_admin_server_side(self):
        self.member.guild_permissions.administrator = False
        self.member.id = 7

        await ScrimCog.staff_overview.callback(self.cog, self.interaction)

        self.assertIn("Only server admins", self.interaction.response.send_message.await_args.args[0])
        self.assertTrue(self.interaction.response.send_message.await_args.kwargs["ephemeral"])

    async def test_refresh_checks_permission_then_rebuilds_dashboard(self):
        view = StaffOverviewView(self.cog)
        await view.refresh.callback(self.interaction)

        self.interaction.response.edit_message.assert_awaited_once()
        self.assertEqual(self.interaction.response.edit_message.await_args.kwargs["embed"].title, "Staff Overview")
        self.member.guild_permissions.administrator = False
        await view.refresh.callback(self.interaction)
        self.assertIn("Only server admins", self.interaction.response.send_message.await_args.args[0])

    async def test_queue_analytics_is_private_and_staff_only(self):
        await ScrimCog.queue_analytics.callback(self.cog, self.interaction)

        kwargs = self.interaction.response.send_message.await_args.kwargs
        self.assertTrue(kwargs["ephemeral"])
        self.assertIn("latest **0** retained", kwargs["embed"].description)
        self.assertIn("No recorded wait", kwargs["embed"].fields[0].value)

        self.member.guild_permissions.administrator = False
        await ScrimCog.queue_analytics.callback(self.cog, self.interaction)
        self.assertIn("Only server admins", self.interaction.response.send_message.await_args.args[0])

    async def test_clear_queue_requires_confirmation_and_rechecks_roster(self):
        self.cog.channels.join(10, QueuedPlayer(1, "One", Rank.A))
        self.interaction.channel_id = 10
        await ScrimCog.clear_queue.callback(self.cog, self.interaction)
        confirmation = self.interaction.response.send_message.await_args.kwargs["view"]
        self.cog.channels.join(10, QueuedPlayer(2, "Two", Rank.A))
        await confirmation.confirm.callback(self.interaction)
        self.assertIn("queue changed", self.interaction.response.edit_message.await_args.kwargs["content"].lower())
        self.assertEqual(len(self.cog.channels.get_queue(10)), 2)

        await ScrimCog.clear_queue.callback(self.cog, self.interaction)
        confirmation = self.interaction.response.send_message.await_args.kwargs["view"]
        await confirmation.confirm.callback(self.interaction)
        self.assertEqual(len(self.cog.channels.get_queue(10)), 0)

    async def test_manage_server_permission_is_enforced_and_preserved(self):
        self.member.guild_permissions.administrator = False
        self.member.guild_permissions.manage_guild = True
        self.cog.channels.join(10, QueuedPlayer(1, "One", Rank.A))
        self.interaction.channel_id = 10

        await ScrimCog.clear_queue.callback(self.cog, self.interaction)

        self.assertIn("Clear all", self.interaction.response.send_message.await_args.args[0])
        self.assertEqual(len(self.cog.channels.get_queue(10)), 1)

    async def test_confirmation_is_limited_to_the_admin_who_started_it(self):
        view = StaffActionConfirmView(self.cog, "clear_queue", {"channel_id": 10}, requester_id=7)
        intruder = MagicMock()
        intruder.user.id = 8
        intruder.response.send_message = AsyncMock()

        allowed = await view.interaction_check(intruder)

        self.assertFalse(allowed)
        self.assertIn("Only the admin", intruder.response.send_message.await_args.args[0])

    async def test_remove_rank_targets_only_the_selected_rank_role(self):
        role = MagicMock(spec=discord.Role, id=10)
        self.member.roles = [role]
        self.member.remove_roles = AsyncMock()
        self.guild.get_role.return_value = role
        self.cog.guild_store = MagicMock()
        self.cog.guild_store.get_rank_role.return_value = 10
        self.cog.store = MagicMock()
        self.cog.store.get_rank.return_value = Rank.A
        await ScrimCog.remove_rank.callback(self.cog, self.interaction, self.member, MagicMock(value="D"))
        self.member.remove_roles.assert_awaited_once_with(role, reason="Rank D removed by staff")
        self.cog.store.set_rank.assert_not_called()
        self.assertIn("Other rank roles", self.interaction.response.send_message.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
