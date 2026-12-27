import asyncio
import time
from typing import TYPE_CHECKING

import discord

from models.match import MatchState, TeamSide
from services.embeds import COLOR_BLURPLE, apply_branding, draft_embed, team_vote_embed

if TYPE_CHECKING:
    from cogs.scrim import ScrimCog


# ── Lobby Views ────────────────────────────────────────────────────

class MatchView(discord.ui.View):
    """Only accept components in the live match room that owns them."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        match = self.cog.channels.get_match(self.match_id)
        if (match and interaction.guild and self.cog.guild_store.is_scrim_channel(interaction.guild.id, match.lobby_channel_id)
                and match.text_channel_id and interaction.channel_id == match.text_channel_id):
            return True
        await interaction.response.send_message("This match control is no longer available here.", ephemeral=True)
        return False


class LobbyReadyView(MatchView):
    def __init__(self, cog: "ScrimCog", match_id: str, missing_players: list | None = None) -> None:
        super().__init__(timeout=900)
        self.cog = cog
        self.match_id = match_id
        for player in (missing_players or [])[:22]:
            self.add_item(PingOneMissingPlayerButton(cog, match_id, player.user_id, player.display_name))

    @discord.ui.button(label="🔄 Refresh Voice Status", style=discord.ButtonStyle.primary)
    async def ready_up(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.handle_lobby_ready(interaction, self.match_id)

    @discord.ui.button(label="🔔 Ping Missing Players", style=discord.ButtonStyle.danger)
    async def ping_missing(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.handle_ping_missing_players(interaction, self.match_id)


    @discord.ui.button(label="Decline and cancel lobby", style=discord.ButtonStyle.secondary)
    async def decline(self, interaction, button):
        await self.cog.handle_decline(interaction, self.match_id)


class PingOneMissingPlayerButton(discord.ui.Button):
    def __init__(self, cog: "ScrimCog", match_id: str, user_id: int, display_name: str) -> None:
        super().__init__(
            label=f"🔔 Ping {display_name[:18]}",
            style=discord.ButtonStyle.secondary,
            custom_id=f"scrim:missing:{match_id}:{user_id}",
        )
        self.cog = cog
        self.match_id = match_id
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_ping_one_missing_player(interaction, self.match_id, self.user_id)


# ── Team Selection Voting ────────────────────────────────────────────

TEAM_VOTE_OPTIONS: dict[str, tuple[str, str, discord.ButtonStyle]] = {
    "balance": ("⚖️", "Balance Teams", discord.ButtonStyle.success),
    "captains": ("👑", "Captains Draft", discord.ButtonStyle.primary),
    "choose": ("", "Choose sides", discord.ButtonStyle.primary),
    "randomize": ("🎲", "Randomize", discord.ButtonStyle.secondary),
}


class TeamVoteView(MatchView):
    """Live voting view for team selection method.

    Each match player clicks one button to cast their vote.
    The embed updates dynamically showing who voted for what.
    When majority is reached (or timeout fires), the winning method is executed.
    """

    def __init__(self, cog: "ScrimCog", match_id: str, *, match=None) -> None:
        super().__init__(timeout=65)  # Safety cleanup only. The match task owns the deadline.
        self.deadline = round(time.time() + 60)
        self.vote_lock = asyncio.Lock()
        self.cog = cog
        self.match_id = match_id
        self._finalized = False
        match = match or self._match()
        if match and any(p.party_id is not None for p in match.players):
            self.remove_item(self.vote_captains)
            self.remove_item(self.vote_choose)

    def _check_player(self, interaction: discord.Interaction) -> bool:
        match = self._match()
        return match is not None and interaction.user.id in match.all_player_ids

    def _match(self):
        return self.cog.channels.get_match(self.match_id)

    async def _process_vote(self, interaction: discord.Interaction, option: str) -> None:
        async with self.vote_lock:
            await self._record_vote(interaction, option)

    async def _record_vote(self, interaction: discord.Interaction, option: str) -> None:
        if self._finalized or time.time() >= self.deadline:
            await interaction.response.send_message("Voting has already concluded.", ephemeral=True)
            return

        match = self._match()
        if match is None or match.state != MatchState.TEAM_SELECT:
            await interaction.response.send_message("Team selection is not active.", ephemeral=True)
            return

        if option in ("choose", "captains") and any(p.party_id is not None for p in match.players):
            await interaction.response.send_message("Parties must stay together.", ephemeral=True)
            return
        match.team_votes[interaction.user.id] = option

        winner = match.get_winning_team_vote()
        if winner:
            await self._finalize_vote(interaction, match, winner)
            return

        await interaction.response.edit_message(
            embed=team_vote_embed(match, deadline=self.deadline),
            view=self,
        )
        await interaction.followup.send(
            f"Vote recorded for **{TEAM_VOTE_OPTIONS[option][1]}**. You can change your vote until a majority is reached.",
            ephemeral=True,
        )

    async def _finalize_vote(self, interaction: discord.Interaction, match, winner: str) -> None:
        self._finalized = True
        self.stop()
        for child in self.children:
            child.disabled = True

        from services.team_formation import (
            apply_balanced_teams,
            randomize_teams,
            start_captain_draft,
            start_choose_teams,
        )

        if winner == "choose":
            start_choose_teams(match)
            view = SideView(self.cog, self.match_id)
            await interaction.response.edit_message(content=None, embed=view.roster(match), view=view)
            return
        if winner == "captains":
            start_captain_draft(match)
            if match.draft_pool:
                view = DraftPickView(self.cog, self.match_id, match.draft_pool)
                await interaction.response.edit_message(content=None, embed=draft_embed(match), view=view)
                return
        elif winner == "balance":
            apply_balanced_teams(match)
        else:
            randomize_teams(match)
        await self.cog.finish_selection(
            interaction, match, team_vote_embed(match, outcome=TEAM_VOTE_OPTIONS[winner][1])
        )

    @discord.ui.button(label="Choose sides", style=discord.ButtonStyle.primary)
    async def vote_choose(self, interaction, button):
        if not self._check_player(interaction):
            await interaction.response.send_message("Only match players can vote.", ephemeral=True)
            return
        await self._process_vote(interaction, "choose")

    @discord.ui.button(label="⚖️ Balance Teams", style=discord.ButtonStyle.success)
    async def vote_balance(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not self._check_player(interaction):
            await interaction.response.send_message("Only match players can vote.", ephemeral=True)
            return
        await self._process_vote(interaction, "balance")

    @discord.ui.button(label="👑 Captains Draft", style=discord.ButtonStyle.primary)
    async def vote_captains(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not self._check_player(interaction):
            await interaction.response.send_message("Only match players can vote.", ephemeral=True)
            return
        await self._process_vote(interaction, "captains")

    @discord.ui.button(label="🎲 Randomize", style=discord.ButtonStyle.secondary)
    async def vote_randomize(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not self._check_player(interaction):
            await interaction.response.send_message("Only match players can vote.", ephemeral=True)
            return
        await self._process_vote(interaction, "randomize")


# ── Draft Pick View ─────────────────────────────────────────────────

class SideView(MatchView):
    def __init__(self, cog, match_id):
        super().__init__(timeout=300)
        self.cog = cog
        self.match_id = match_id

    @staticmethod
    def roster(match):
        embed = discord.Embed(
            title="Choose Your Team",
            description="Pick a side below. Picks are final; open slots fill automatically when the timer ends.",
            color=COLOR_BLURPLE,
        )
        for label, team in (("Orange", match.team_orange), ("Blue", match.team_blue)):
            embed.add_field(
                name=f"{label.upper()}  ·  {len(team)} / 3",
                value="\n".join(f"<@{p.user_id}>  ·  {p.mmr:,} MMR" for p in team) or "Waiting for picks",
                inline=True,
            )
        apply_branding(embed, "TEAM SELECTION")
        return embed

    async def pick(self, interaction, side):
        from services.team_formation import choose_team_side, choose_teams_complete

        match = self.cog.channels.get_match(self.match_id)
        error = choose_team_side(match, interaction.user.id, side) if match else "Match ended."
        if error:
            await interaction.response.send_message(error, ephemeral=True)
        elif choose_teams_complete(match):
            await self.cog.finish_selection(interaction, match, self.roster(match))
        else:
            await interaction.response.edit_message(embed=self.roster(match), view=self)

    @discord.ui.button(label="Join Orange", emoji="🟠", style=discord.ButtonStyle.danger)
    async def orange(self, interaction, button):
        await self.pick(interaction, TeamSide.ORANGE)

    @discord.ui.button(label="Join Blue", emoji="🔵", style=discord.ButtonStyle.primary)
    async def blue(self, interaction, button):
        await self.pick(interaction, TeamSide.BLUE)


class DraftPickView(MatchView):
    def __init__(self, cog: "ScrimCog", match_id: str, pool) -> None:
        super().__init__(timeout=600)
        self.cog = cog
        self.match_id = match_id
        for player in pool[:25]:
            self.add_item(DraftPlayerButton(cog, match_id, player.user_id, player.display_name))


class DraftPlayerButton(discord.ui.Button):
    def __init__(self, cog: "ScrimCog", match_id: str, player_id: int, label: str) -> None:
        super().__init__(label=label[:80], style=discord.ButtonStyle.secondary, custom_id=f"draft:{match_id}:{player_id}")
        self.cog = cog
        self.match_id = match_id
        self.player_id = player_id

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_draft_pick(interaction, self.match_id, self.player_id)


# ── Winner Vote View ────────────────────────────────────────────────

class WinnerVoteView(MatchView):
    def __init__(self, cog: "ScrimCog", match_id: str, game_number: int = 1) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        self.match_id = match_id
        self.game_number = game_number
        for button, action in zip(self.children, ("dispute", "orange", "blue"), strict=True):
            button.custom_id = (
                f"match:{match_id}:dispute"
                if action == "dispute"
                else f"match:{match_id}:game:{game_number}:{action}"
            )

    @discord.ui.button(label="Dispute result", style=discord.ButtonStyle.secondary)
    async def dispute(self, interaction, button):
        await self.cog.handle_dispute(interaction, self.match_id)

    @discord.ui.button(label="🟧 Vote Orange", style=discord.ButtonStyle.success)
    async def orange_won(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.handle_winner_vote(interaction, self.match_id, TeamSide.ORANGE, self.game_number)

    @discord.ui.button(label="🟦 Vote Blue", style=discord.ButtonStyle.danger)
    async def blue_won(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.handle_winner_vote(interaction, self.match_id, TeamSide.BLUE, self.game_number)


# ── Persistent View Registration ─────────────────────────────────────

def register_persistent_views(bot, cog) -> None:
    from ping_panel import QueuePingView

    # Queue panels are restored by QueueManager.restore_all_panels() in on_ready
    for gid in cog.guild_store.all_guild_ids():
        for ch_id in cog.guild_store.get_ping_buttons(gid):
            if cog.guild_store.is_scrim_channel(gid, ch_id):
                bot.add_view(QueuePingView(cog, ch_id))
    for match in cog.channels.all_active_matches():
        if match.state == MatchState.VOTING:
            bot.add_view(WinnerVoteView(cog, match.match_id))
