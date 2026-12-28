"""Compact, selectable help topics for new and returning players."""

import discord

from services.channel_policy import ChannelRestrictedViewMixin
from services.embeds import COLOR_BLURPLE, apply_branding

HELP_CONTENT = {
    "start": (
        "🚀 Quick Start",
        "Use `/register` if needed, join the queue, then follow the prompts in your match room.",
    ),
    "queue": (
        "👥 Queue",
        (
            "Join when you’re ready. The panel shows the roster and wait times. Queue entries expire after an hour; "
            "you can only be in one queue or match at a time."
        ),
    ),
    "match": (
        "🎮 Match Flow",
        (
            "At six players, join lobby voice and vote for a team setup. If no option gets a majority, teams are randomized. "
            "After each game, players confirm its winner. First to three wins the best-of-five series; MMR updates once at the end."
        ),
    ),
    "rank": (
        "📈 Ranks & Player Stats",
        (
            "Universal is open to all ranks and has its own MMR from 0 (it can go negative). D–A follow their MMR; staff assign S and X. Use `/profile`, `/leaderboard`, `/season`, `/matchhistory`, `/matchups`, `/compare`, or `/achievements` for stats. "
            "After a match, `/matchfeedback` privately sends feedback or an issue report to staff. "
            "MMR changes only after a confirmed result. See `/rules` for rank details."
        ),
    ),
    "staff": (
        "🛠️ Staff Setup & Match Help",
        (
            "Set up a panel with `/setup queuepanel`, then run `/setup validate` for permissions and role checks. "
            "Use `/staffoverview`, `/queueanalytics`, `/feedbackreview`, and `/reliability` for oversight, plus `/forceend`, `/fixscrimaccess`, and `/matchaudit` to manage matches."
        ),
    ),
}


def help_embed(topic: str, *, is_staff: bool = False) -> discord.Embed:
    if topic == "staff" and not is_staff:
        topic = "start"
    title, description = HELP_CONTENT.get(topic, HELP_CONTENT["start"])
    embed = discord.Embed(title=title, description=description, color=COLOR_BLURPLE)
    apply_branding(embed, "PLAYER GUIDE")
    return embed


class HelpTopicSelect(discord.ui.Select):
    def __init__(self, *, is_staff: bool) -> None:
        options = [
            discord.SelectOption(label="Quick Start", value="start", emoji="🚀", default=True),
            discord.SelectOption(label="Queue", value="queue", emoji="👥"),
            discord.SelectOption(label="Match Flow", value="match", emoji="🎮"),
            discord.SelectOption(label="Ranks & Stats", value="rank", emoji="📈"),
        ]
        if is_staff:
            options.append(discord.SelectOption(label="Staff Setup", value="staff", emoji="🛠️"))
        super().__init__(placeholder="Choose a help topic", min_values=1, max_values=1, options=options)
        self.is_staff = is_staff

    async def callback(self, interaction: discord.Interaction) -> None:
        selected = self.values[0]
        for option in self.options:
            option.default = option.value == selected
        await interaction.response.edit_message(embed=help_embed(selected, is_staff=self.is_staff), view=self.view)


class HelpView(ChannelRestrictedViewMixin, discord.ui.View):
    def __init__(self, *, is_staff: bool, channel_id: int | None = None) -> None:
        self.allowed_channel_id = channel_id
        super().__init__(timeout=300)
        self.add_item(HelpTopicSelect(is_staff=is_staff))

    async def on_timeout(self) -> None:
        interaction = getattr(self, "command_interaction", None)
        if interaction is None:
            return
        try:
            await interaction.edit_original_response(
                content="This help menu expired. Run `/help` to open it again.", embed=None, view=None
            )
        except discord.HTTPException:
            pass
