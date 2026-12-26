"""Restrict public bot output and interactions to the configured test channel."""

import logging

import discord

logger = logging.getLogger("scrim-bot.channel-policy")


async def send_to_allowed_channel(
    channel: discord.abc.Messageable,
    allowed_channel_id: int,
    *args,
    **kwargs,
) -> discord.Message | None:
    """Send only when the destination is the configured bot channel."""
    channel_id = getattr(channel, "id", None)
    if channel_id != allowed_channel_id:
        logger.info("Suppressed bot message to disallowed channel %s", channel_id)
        return None
    if args:
        if len(args) > 1 or "content" in kwargs:
            raise TypeError("send_to_allowed_channel accepts at most one positional content value")
        kwargs["content"] = args[0]
    return await channel.send(**kwargs)


class ChannelRestrictedViewMixin:
    """Reject interactions with views outside the one allowed channel."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.channel_id == getattr(self, "allowed_channel_id", None):
            return True
        if not interaction.response.is_done():
            allowed_channel_id = getattr(self, "allowed_channel_id", None)
            await interaction.response.send_message(
                f"This bot is restricted to <#{allowed_channel_id}>.", ephemeral=True
            )
        return False
