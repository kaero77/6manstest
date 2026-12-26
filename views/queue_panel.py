from typing import TYPE_CHECKING

import discord

from services.embeds import FOOTER_TEXT
from services.channel_policy import ChannelRestrictedViewMixin

if TYPE_CHECKING:
    from cogs.scrim import ScrimCog


def build_queue_embed(channel_id: int, queue_size: int, players: list, active_matches: int = 0) -> discord.Embed:
    filled = len(players)
    bar = "".join("■" if i < filled else "□" for i in range(queue_size))
    description = (
        f"Queue: **{filled}/{queue_size}**  `{bar}`\n"
        "Join with the button below. When the queue fills, a private lobby opens."
    )
    if active_matches:
        description += f"\n\nActive matches from this channel: **{active_matches}**"

    embed = discord.Embed(
        title="🎮 6-Man Queue",
        description=description,
        color=discord.Color.blurple(),
    )
    if players:
        embed.add_field(
            name="👥 Players",
            value="\n".join(
                f"`{i + 1:02}` <@{p.user_id}> — Rank {p.rank.value} — {p.mmr} MMR"
                for i, p in enumerate(players)
            ),
            inline=False,
        )
    else:
        embed.add_field(name="👥 Players", value="No one is queued yet.", inline=False)
    embed.set_footer(text=FOOTER_TEXT)
    return embed


class QueuePanelView(ChannelRestrictedViewMixin, discord.ui.View):
    def __init__(self, cog: "ScrimCog", channel_id: int) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        self.channel_id = channel_id
        self.allowed_channel_id = cog.config.bot_channel_id

        join_btn = discord.ui.Button(
            label="Join Queue",
            style=discord.ButtonStyle.success,
            custom_id=f"scrim:queue:join:{channel_id}",
        )
        leave_btn = discord.ui.Button(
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
