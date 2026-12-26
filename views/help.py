"""Compact, selectable help topics for new and returning players."""

import discord

from services.channel_policy import ChannelRestrictedViewMixin
from services.embeds import COLOR_BLURPLE, apply_branding

HELP_CONTENT = {
    "start": (
        "🚀 Quick Start",
        ("1. Run `/register` if staff has not assigned your rank yet.\n"
        "2. Press **Join Queue** in the 6-mans channel.\n"
        "3. When six players join, open the private match room and join lobby voice.\n"
        "4. Vote for a team method, play the series, then vote for each game winner."),
    ),
    "queue": (
        "👥 Queue",
        ("Use the queue panel buttons to **Join Queue** or **Leave Queue**. "
        "Use **My Queue Status** for your position and wait time.\n"
        "If the queue says you are already queued or playing, leave the other queue or finish that match first."),
    ),
    "match": (
        "🎮 Match Flow",
        ("The bot opens a private match room when the queue fills. Join the lobby voice channel so the ready check can see you.\n"
        "Vote for balanced teams, captains, random teams, or choose sides. If no team method gets a majority before the timer ends, teams are randomized.\n"
        "After each game, players vote for Orange or Blue. The series ends when a team reaches three wins; MMR is applied once after the series."),
    ),
    "rank": (
        "📈 Ranks & Player Stats",
        ("Ranks E through A follow MMR. S and X are staff-assigned competitive classifications. A match result changes MMR only after a valid series result is confirmed.\n"
        "Use `/rank` or `/profile` for your stats, `/leaderboard` for standings, `/matchhistory` for recent results, "
        "`/compare` to compare players, and `/achievements` for milestones.\n"
        "Use `/rules` for the rank thresholds and promotion requirements."),
    ),
    "staff": (
        "🛠️ Staff Setup & Match Help",
        ("In the allowed bot channel, start with `/setup queuepanel`, link rank roles if used, then run `/setup validate`.\n"
        "`/setup validate` is read-only and reports missing channel permissions, server permissions, intents, and role hierarchy.\n"
        "Use `/forceend` to cancel or resolve an active match, `/fixscrimaccess` to repair access, and `/matchaudit` to review staff actions. "
        "Staff actions are permission-checked and recorded where the existing audit flow applies."),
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
