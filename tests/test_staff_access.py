import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

import discord

from cogs.scrim import ScrimCog
from models.guild_store import GuildStore
from services.staff_access import StaffAccess
from services.scrim_channels import build_team_voice_overwrites


class StaffAccessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.store = GuildStore(Path(root) / "guilds.json")
        self.store.add_scrim_channel(1, 10)
        self.store.set_tracker_channels(1, 12, 11)
        self.guild = Mock(id=1, owner_id=5)
        self.roles = {i: Mock(id=i, guild=self.guild, managed=False) for i in (6, 7)}
        for role in self.roles.values():
            role.is_default.return_value = False
        self.guild.get_role.side_effect = self.roles.get
        self.channels = {}
        for i in range(10, 17):
            channel = Mock(spec=discord.TextChannel if i < 13 else discord.VoiceChannel, id=i)
            channel.overwrites_for.return_value = discord.PermissionOverwrite(send_messages=False, manage_messages=True)
            channel.set_permissions = AsyncMock()
            self.channels[i] = channel
        self.guild.get_channel.side_effect = self.channels.get
        self.guild.fetch_channel = AsyncMock(side_effect=self.channels.get)
        self.manager = Mock()
        self.manager.get_matches_for_channel.return_value = [
            Mock(lobby_voice_id=13, voice_orange_id=14, voice_blue_id=15)]
        self.access = StaffAccess(self.store, self.manager)

    def test_opponents_need_an_explicit_role_grant_to_connect(self):
        self.guild.roles = []
        perms = build_team_voice_overwrites(self.guild, {8}, {9})
        self.assertFalse(perms[self.guild.default_role].connect)
        self.assertTrue(perms[discord.Object(id=8)].connect)
        self.assertIsNone(perms[discord.Object(id=9)].connect)
        self.assertFalse(perms[discord.Object(id=9)].speak)

    async def test_scope_and_restore_after_restart(self):
        await self.access.sync(self.guild, change=True, role=self.roles[6])
        for i in (10, 11, 13, 14, 15):
            perms = self.channels[i].set_permissions.await_args.kwargs["overwrite"]
            self.assertTrue(perms.view_channel)
            self.assertTrue(perms.manage_messages)
            self.assertIsNone(perms.move_members)
            if i >= 13:
                self.assertTrue(perms.connect)
                self.assertIsNone(perms.speak)
            else:
                self.assertTrue(perms.send_messages)
                self.assertTrue(perms.read_message_history)
        for i in (12, 16):
            self.channels[i].set_permissions.assert_not_awaited()
        restarted = GuildStore(self.store.path)
        self.assertEqual(restarted.staff_role(1), 6)
        self.assertIsNone(restarted.staff_role(2))
        self.channels[10].overwrites_for.return_value.manage_messages = False
        await StaffAccess(restarted, self.manager).sync(self.guild, change=True)
        restored = self.channels[10].set_permissions.await_args.kwargs["overwrite"]
        self.assertIsNone(restored.view_channel)
        self.assertFalse(restored.send_messages)
        self.assertFalse(restored.manage_messages)
        self.assertEqual(restarted.staff_overwrites(1), {})

    async def test_change_and_retry_failed_cleanup(self):
        await self.access.sync(self.guild, change=True, role=self.roles[6])
        self.channels[10].set_permissions.side_effect = discord.Forbidden(Mock(status=403, reason="Forbidden"), "no")
        with self.assertLogs(level="WARNING"):
            failed = await self.access.sync(self.guild, change=True, role=self.roles[7])
        self.assertIn(10, failed)
        self.assertIn("6:10", self.store.staff_overwrites(1))
        self.assertEqual(self.store.staff_role(1), 7)
        self.channels[10].set_permissions.side_effect = None
        await self.access.sync(self.guild)
        self.assertNotIn("6:10", self.store.staff_overwrites(1))
        await self.access.forget_deleted(1, 13)
        self.assertNotIn("7:13", self.store.staff_overwrites(1))

    async def test_cannot_delegate_without_admin_or_to_a_rank(self):
        cog = object.__new__(ScrimCog)
        cog.guild_store = self.store
        cog.rank_roles_store = Mock()
        cog.rank_roles_store.all_tier_role_ids.return_value = {6}
        cog.staff_access = self.access
        action = Mock(guild=self.guild, user=Mock(id=3), response=AsyncMock(), followup=AsyncMock())
        setup = ScrimCog.setup_staffrole.callback
        await setup(cog, action, self.roles[7])
        self.assertIsNone(self.store.staff_role(1))
        action.user.id = 5
        await setup(cog, action, self.roles[6])
        self.assertIsNone(self.store.staff_role(1))
        await setup(cog, action, self.roles[7])
        self.assertEqual(self.store.staff_role(1), 7)

    async def test_save_failure_does_not_grant(self):
        with patch.object(self.store, "_save", side_effect=OSError), self.assertRaises(OSError):
            await self.access.sync(self.guild, change=True, role=self.roles[6])
        self.assertIsNone(self.store.staff_role(1))
        self.channels[10].set_permissions.assert_not_awaited()
