"""Guard messages and components with their intended channels."""

import logging

import discord

logger = logging.getLogger("scrim-bot.channel-policy")


async def send_to_allowed_channel(
    channel: discord.abc.Messageable,
    allowed_channel_id: int,
    *args,
    **kwargs,
) -> discord.Message | None:
    """Send only when the destination is the intended channel."""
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
    """Recheck saved channel access on every click, including after removal."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (interaction.guild and interaction.channel_id == self.allowed_channel_id
                and interaction.client.guild_store.is_scrim_channel(interaction.guild.id, interaction.channel_id)):
            return True
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "This control is unavailable in this channel.", ephemeral=True
            )
        return False
