import unittest
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
from models.guild_store import GuildStore
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from bot import ChannelRestrictedCommandTree
from services.channel_policy import ChannelRestrictedViewMixin, send_to_allowed_channel


class ChannelPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_message_send_is_suppressed_outside_allowed_channel(self):
        blocked = MagicMock(spec=discord.TextChannel)
        blocked.id = 99
        blocked.send = AsyncMock()
        allowed = MagicMock(spec=discord.TextChannel)
        allowed.id = 1513937364106477650
        allowed.send = AsyncMock(return_value=MagicMock(spec=discord.Message))

        self.assertIsNone(await send_to_allowed_channel(blocked, 1513937364106477650, "blocked"))
        blocked.send.assert_not_awaited()

        await send_to_allowed_channel(allowed, 1513937364106477650, "allowed")
        allowed.send.assert_awaited_once_with(content="allowed")

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.store = GuildStore(root / "guilds.json")
        self.client = discord.Client(intents=discord.Intents.none())
        self.addAsyncCleanup(self.client.close)
        self.client.guild_store = self.store
        self.client.scrim_cog = None
        self.tree = ChannelRestrictedCommandTree(self.client)

    def action(self, cid, command="join", sub=None, staff=False):
        interaction = MagicMock(spec=discord.Interaction)
        interaction.channel_id = cid
        interaction.channel = MagicMock(spec=discord.TextChannel, id=cid)
        interaction.guild = SimpleNamespace(id=1)
        interaction.type = discord.InteractionType.application_command
        interaction.client = self.client
        interaction.permissions = discord.Permissions(manage_guild=staff)
        interaction.data = {"name": command, "options": [{"name": sub, "type": 1}] if sub else []}
        interaction.response.is_done.return_value = False
        interaction.response.send_message = AsyncMock()
        return interaction

    async def test_only_staff_can_bootstrap_an_unconfigured_channel(self):
        for sub in ("scrimchannel", "queuepanel"):
            self.assertTrue(await self.tree.interaction_check(self.action(10, "setup", sub, True)))
            self.assertFalse(await self.tree.interaction_check(self.action(10, "setup", sub)))
        self.assertFalse(await self.tree.interaction_check(self.action(10, "setup", "rankrole", True)))
        self.assertFalse(await self.tree.interaction_check(self.action(10, "join", staff=True)))
        self.store.add_scrim_channel(1, 10)
        self.assertFalse(await self.tree.interaction_check(self.action(10, "setup", "removescrimchannel")))

    async def test_channel_list_survives_restart_and_fails_closed(self):
        for cid in (10, 11):
            self.store.add_scrim_channel(1, cid)
        self.client.guild_store = GuildStore(self.store.path)
        self.assertTrue(await self.tree.interaction_check(self.action(10)))
        self.assertTrue(await self.tree.interaction_check(self.action(11)))
        blocked = self.action(12)
        self.assertFalse(await self.tree.interaction_check(blocked))
        self.assertTrue(blocked.response.send_message.await_args.kwargs["ephemeral"])
        self.assertFalse(self.client.guild_store.is_scrim_channel(2, 10))
        view = ChannelRestrictedViewMixin()
        view.allowed_channel_id = 10
        self.assertTrue(await view.interaction_check(self.action(10)))
        self.assertFalse(await view.interaction_check(self.action(11)))
        self.client.guild_store.remove_scrim_channel(1, 10)
        self.assertFalse(await view.interaction_check(self.action(10)))
        self.assertTrue(await self.tree.interaction_check(self.action(11)))
        self.client.guild_store.remove_scrim_channel(1, 11)
        self.assertFalse(await self.tree.interaction_check(self.action(11)))

    def test_failed_settings_save_preserves_channel_scope(self):
        self.store.add_scrim_channel(1, 10)
        with patch.object(self.store, "_save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.add_scrim_channel(1, 11)
            with self.assertRaises(OSError):
                self.store.remove_scrim_channel(1, 10)
        self.assertEqual(self.store.list_scrim_channels(1), [10])

    async def test_only_match_staff_commands_in_live_room(self):
        self.store.add_scrim_channel(1, 10)
        self.client.scrim_cog = MagicMock()
        find = self.client.scrim_cog.channels.find_match_in_channel
        find.return_value = SimpleNamespace(lobby_channel_id=10, text_channel_id=11)
        for name in ("forceend", "fixscrimaccess", "join", "setup"):
            action = self.action(11, name, "queuepanel", True)
            self.assertEqual(await self.tree.interaction_check(action), name in ("forceend", "fixscrimaccess"))
        self.assertFalse(await self.tree.interaction_check(self.action(12, "forceend")))
        find.return_value = None
        self.assertFalse(await self.tree.interaction_check(self.action(11, "forceend")))
