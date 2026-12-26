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
    state = "Full · opening match room" if filled >= queue_size else "Open"
    description = (
        f"**{filled:02} / {queue_size:02}**  ·  {state}\n"
        f"`{bar}`  ·  entries expire after 1 hour"
    )
    if active_matches:
        description += f"  ·  {active_matches} live"

    embed = discord.Embed(
        title="6 Mans Queue",
        description=description,
        color=COLOR_BLURPLE,
    )
    if players:
        embed.add_field(
            name="ROSTER",
            value="\n".join(
                f"`{i + 1:02}` <@{p.user_id}>  ·  {p.rank.value}  ·  {p.mmr:,} MMR  ·  <t:{_joined_timestamp(p.joined_at)}:R>"
                for i, p in enumerate(players)
            ),
            inline=False,
        )
    else:
        embed.add_field(
            name="ROSTER",
            value="Waiting for players",
            inline=False,
        )
    apply_branding(embed, "MATCHMAKING")
    return embed


def _joined_timestamp(joined_at: datetime) -> int:
    if joined_at.tzinfo is None:
        joined_at = joined_at.replace(tzinfo=UTC)
    return int(joined_at.timestamp())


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

    async def _join_callback(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_queue_join(interaction, self.channel_id)

    async def _leave_callback(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_queue_leave(interaction, self.channel_id)
