import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from models.guild_store import GuildStore
from models.ranks import Rank
from unittest.mock import AsyncMock, MagicMock, Mock

import discord

from cogs.scrim import ScrimCog


class SetupChannelScopeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = object.__new__(ScrimCog)
        self.cog.guild_store = Mock()
        self.cog.queue_manager = Mock(create_panel=AsyncMock(return_value=True))
        self.cog.channels = Mock()
        self.cog._opening = set()
        self.action = Mock(channel_id=11, channel=MagicMock(spec=discord.TextChannel, id=11),
                           response=AsyncMock(), followup=AsyncMock())
        self.action.guild.id = 20

    async def test_manual_mapping_without_activation_or_channel_edits(self):
        store = self.cog.guild_store = GuildStore(Path(self.enterContext(TemporaryDirectory())) / "guilds.json")
        self.cog.channels.get_matches_for_channel.return_value = []
        self.cog.channels.get_queue.return_value = []
        self.action.permissions.manage_guild = True
        role = Mock(id=89)
        role.name = "Rank S"
        self.action.guild.roles = [role]
        self.action.guild.get_role.return_value = role
        command = ScrimCog.setup_queuerank.callback
        await command(self.cog, self.action)
        self.assertIn("Unmapped", self.action.response.send_message.await_args.args[0])
        await command(self.cog, self.action, Mock(value="S"))
        self.assertEqual(GuildStore(store.path).get_channel_rank_link(20, 11), 89)
        self.assertIsNone(store.get_channel_rank_link(20, 12))
        self.assertFalse(store.is_scrim_channel(20, 11))
        self.assertEqual(self.cog._queue_rank_for_channel(self.action.guild, 11, self.action.user), Rank.S)
        self.action.channel.edit.assert_not_called()
        self.cog.queue_manager.create_panel.assert_not_awaited()
        self.cog.channels.get_queue.return_value = [Mock()]
        await command(self.cog, self.action, Mock(value="clear"))
        self.assertEqual(store.get_channel_rank_link(20, 11), 89)
        self.cog.channels.get_queue.return_value = []
        with patch.object(store, "_save", side_effect=OSError):
            await command(self.cog, self.action, Mock(value="clear"))
        self.assertEqual(store.get_channel_rank_link(20, 11), 89)
        await command(self.cog, self.action, Mock(value="clear"))
        self.assertIsNone(GuildStore(store.path).get_channel_rank_link(20, 11))

    async def test_enable_only_here(self):
        await ScrimCog.setup_scrim_channel.callback(self.cog, self.action)
        self.cog.guild_store.add_scrim_channel.assert_called_once_with(20, 11)
        self.cog.queue_manager.create_panel.assert_not_awaited()

    async def test_one_step_queue_setup(self):
        await ScrimCog.setup_queue_panel.callback(self.cog, self.action)
        self.cog.guild_store.add_scrim_channel.assert_called_once_with(20, 11)
        self.cog.queue_manager.create_panel.assert_awaited_once_with(self.action.channel)

    async def test_disable_waits_for_live_match_then_clears_only_this_queue(self):
        self.cog.channels.get_matches_for_channel.return_value = [Mock()]
        await ScrimCog.remove_scrim_channel.callback(self.cog, self.action)
        self.cog.guild_store.remove_scrim_channel.assert_not_called()
        self.cog.channels.get_matches_for_channel.return_value = []
        await ScrimCog.remove_scrim_channel.callback(self.cog, self.action)
        self.cog.guild_store.remove_scrim_channel.assert_called_once_with(20, 11)
        self.cog.queue_manager.clear_queue_roster.assert_called_once_with(11)
        self.cog.channels.clear.assert_called_once_with(11)
