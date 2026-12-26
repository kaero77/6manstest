import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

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

    async def test_command_tree_rejects_other_channels_ephemerally(self):
        client = discord.Client(intents=discord.Intents.none())
        client.config = SimpleNamespace(bot_channel_id=1513937364106477650)
        tree = ChannelRestrictedCommandTree(client)
        interaction = MagicMock(spec=discord.Interaction)
        interaction.channel_id = 99
        interaction.response.is_done.return_value = False
        interaction.response.send_message = AsyncMock()

        self.assertFalse(await tree.interaction_check(interaction))
        interaction.response.send_message.assert_awaited_once_with(
            "This bot is restricted to <#1513937364106477650>.", ephemeral=True
        )
        await client.close()

    async def test_persistent_view_rejects_other_channels(self):
        view = ChannelRestrictedViewMixin()
        view.allowed_channel_id = 1513937364106477650
        interaction = MagicMock(spec=discord.Interaction)
        interaction.channel_id = 99
        interaction.response.is_done.return_value = False
        interaction.response.send_message = AsyncMock()

        self.assertFalse(await view.interaction_check(interaction))
        interaction.response.send_message.assert_awaited_once_with(
            "This bot is restricted to <#1513937364106477650>.", ephemeral=True
        )


if __name__ == "__main__":
    unittest.main()
