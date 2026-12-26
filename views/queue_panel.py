from datetime import UTC, datetime
from typing import TYPE_CHECKING

import discord

from services.channel_policy import ChannelRestrictedViewMixin
from services.embeds import COLOR_BLURPLE, apply_branding

if TYPE_CHECKING:
    from cogs.scrim import ScrimCog


def build_queue_embed(channel_id: int, queue_size: int, players: list, active_matches: int = 0) -> discord.Embed:
    filled = len(players)
    bar = "".join("▰" if i < filled else "▱" for i in range(queue_size))
    state = "FULL · MATCH ROOM OPENING" if filled >= queue_size else "OPEN · JOIN TO PLAY"
    description = (
        f"**{filled:02}/{queue_size:02} PLAYERS QUEUED**  ·  {state}\n"
        f"`{bar}`\n\n"
        "Join to reserve your place. At full capacity, the bot opens a private match room automatically."
    )
    if active_matches:
        description += f"\n\n**LIVE MATCHES**  ·  {active_matches}"

    embed = discord.Embed(
        title="Matchmaking Queue",
        description=description,
        color=COLOR_BLURPLE,
    )
    if players:
        embed.add_field(
            name="PLAYERS  ·  OLDEST FIRST",
            value="\n".join(
                f"`{i + 1:02}`  <@{p.user_id}>\n"
                f"↳ Rank **{p.rank.value}**  ·  **{p.mmr:,} MMR**  ·  <t:{_joined_timestamp(p.joined_at)}:R>"
                for i, p in enumerate(players)
            ),
            inline=False,
        )
    else:
        embed.add_field(
            name="PLAYERS",
            value="The queue is clear. Join when you’re ready to play.",
            inline=False,
        )
    apply_branding(embed, "MATCHMAKING")
    return embed


def _joined_timestamp(joined_at: datetime) -> int:
    if joined_at.tzinfo is None:
        joined_at = joined_at.replace(tzinfo=UTC)
    return int(joined_at.timestamp())


def build_my_queue_embed(channel_id: int, queue_size: int, players: list, user_id: int) -> discord.Embed:
    position = next((index for index, player in enumerate(players, start=1) if player.user_id == user_id), None)
    player = next((item for item in players if item.user_id == user_id), None)
    if player is None or position is None:
        description = "You are not in this queue. Use **Join Queue** on the panel to take a slot."
        color = discord.Color.light_grey()
    else:
        description = (
            f"You are **#{position} of {queue_size}** in <#{channel_id}>.\n"
            f"Rank **{player.rank.value}** · **{player.mmr} MMR**\n"
            f"Joined <t:{_joined_timestamp(player.joined_at)}:R>."
        )
        color = discord.Color.blurple()
    embed = discord.Embed(title="Your Queue Status", description=description, color=color)
    apply_branding(embed, "MATCHMAKING")
    return embed


class QueuePanelView(ChannelRestrictedViewMixin, discord.ui.View):
    def __init__(self, cog: "ScrimCog", channel_id: int) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        self.channel_id = channel_id
        self.allowed_channel_id = cog.config.bot_channel_id

        join_btn = discord.ui.Button(
            emoji="➕",
            label="Join Queue",
            style=discord.ButtonStyle.success,
            custom_id=f"scrim:queue:join:{channel_id}",
        )
        leave_btn = discord.ui.Button(
            emoji="↩️",
            label="Leave Queue",
            style=discord.ButtonStyle.danger,
            custom_id=f"scrim:queue:leave:{channel_id}",
        )
        join_btn.callback = self._join_callback
        leave_btn.callback = self._leave_callback
        self.add_item(join_btn)
        self.add_item(leave_btn)

        status_btn = discord.ui.Button(
            emoji="🪪",
            label="My Queue Status",
            style=discord.ButtonStyle.secondary,
            custom_id=f"scrim:queue:status:{channel_id}",
        )
        status_btn.callback = self._status_callback
        self.add_item(status_btn)

    async def _join_callback(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_queue_join(interaction, self.channel_id)

    async def _leave_callback(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_queue_leave(interaction, self.channel_id)

    async def _status_callback(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_my_queue_status(interaction, self.channel_id)
