"""
SSA 6 Mans — Channel-specific ping button panel with cooldown.
"""

import time
from typing import TYPE_CHECKING, Optional

import discord
from discord import app_commands
from discord.ext import commands

from services.embeds import FOOTER_TEXT
from services.channel_policy import ChannelRestrictedViewMixin, send_to_allowed_channel

if TYPE_CHECKING:
    from cogs.scrim import ScrimCog

# In-memory cooldown tracker: {channel_id: last_ping_timestamp}
_cooldowns: dict[int, float] = {}


def _cooldown_remaining(channel_id: int, cooldown_sec: int) -> Optional[int]:
    now = time.time()
    last = _cooldowns.get(channel_id, 0.0)
    remaining = int(cooldown_sec - (now - last))
    if remaining > 0:
        return remaining
    _cooldowns[channel_id] = now
    return None


# ── Persistent View ────────────────────────────────────────────────

class QueuePingView(ChannelRestrictedViewMixin, discord.ui.View):
    """Persistent single-button view: pings the configured rank role on click."""

    def __init__(self, cog: "ScrimCog", channel_id: int) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        self.channel_id = channel_id
        self.allowed_channel_id = cog.config.bot_channel_id

        btn = discord.ui.Button(
            label="\U0001f514 Ping Queue",
            style=discord.ButtonStyle.primary,
            custom_id=f"scrim:ping:{channel_id}",
        )
        btn.callback = self._callback
        self.add_item(btn)

    async def _callback(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            return

        cfg = self.cog.guild_store.get_ping_button(interaction.guild.id, self.channel_id)
        if cfg is None:
            await interaction.response.send_message("No ping button configured for this channel.", ephemeral=True)
            return

        remaining = _cooldown_remaining(self.channel_id, cfg["cooldown"])
        if remaining is not None:
            await interaction.response.send_message(
                f"\u23f1\ufe0f Cooldown active. Please wait **{remaining}s** before pinging again.",
                ephemeral=True,
            )
            return

        role = interaction.guild.get_role(cfg["role_id"])
        mention = role.mention if role else f"<@&{cfg['role_id']}>"
        await interaction.response.send_message(f"\U0001f514 {mention}, a queue is active! Join here!")


# ── Setup Command ──────────────────────────────────────────────────

class PingPanelCog(commands.Cog):
    """Admin commands for configuring ping buttons per channel."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="setup_ping_button", description="Attach a ping button to this channel")
    @app_commands.describe(
        role_to_ping="Discord role to ping when button is pressed",
        cooldown_seconds="Cooldown in seconds between pings (default 600, min 10, max 3600)",
    )
    @app_commands.default_permissions(manage_guild=True)
    async def setup_ping_button(
        self,
        interaction: discord.Interaction,
        role_to_ping: discord.Role,
        cooldown_seconds: app_commands.Range[int, 10, 3600] = 600,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            return
        if not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message("This command must be used in a text channel.", ephemeral=True)
            return

        scrim_cog: Optional[ScrimCog] = self.bot.get_cog("ScrimCog")
        if scrim_cog is None:
            await interaction.response.send_message("ScrimCog not loaded.", ephemeral=True)
            return

        scrim_cog.guild_store.set_ping_button(guild.id, interaction.channel_id, role_to_ping.id, cooldown_seconds)
        view = QueuePingView(scrim_cog, interaction.channel_id)
        await send_to_allowed_channel(interaction.channel, scrim_cog.config.bot_channel_id, view=view)
        self.bot.add_view(view)

        await interaction.response.send_message(
            f"\U0001f514 Ping button attached to {interaction.channel.mention} "
            f"for {role_to_ping.mention} (cooldown: {cooldown_seconds}s).",
            ephemeral=True,
        )
