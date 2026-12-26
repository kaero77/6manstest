import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from cogs.scrim import ScrimCog


class SetupChannelScopeTests(unittest.IsolatedAsyncioTestCase):
    def make_cog(self):
        cog = object.__new__(ScrimCog)
        cog.config = SimpleNamespace(bot_channel_id=10)
        cog.guild_store = Mock()
        return cog

    async def test_setup_channel_rejects_channel_outside_runtime_policy(self):
        cog = self.make_cog()
        interaction = Mock()
        interaction.channel_id = 11
        interaction.response.send_message = AsyncMock()

        await ScrimCog.setup_scrim_channel.callback(cog, interaction)

        cog.guild_store.add_scrim_channel.assert_not_called()
        message = interaction.response.send_message.await_args.args[0]
        self.assertIn("<#10>", message)
        self.assertIn("BOT_CHANNEL_ID", message)

    async def test_setup_channel_enables_only_the_configured_channel(self):
        cog = self.make_cog()
        interaction = Mock()
        interaction.channel_id = 10
        interaction.guild.id = 20
        interaction.response.send_message = AsyncMock()

        await ScrimCog.setup_scrim_channel.callback(cog, interaction)

        cog.guild_store.add_scrim_channel.assert_called_once_with(20, 10)
        self.assertIn("configured bot channel", interaction.response.send_message.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
