import unittest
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
