"""
SSA 6 Mans — Text-based fancy leaderboard with interactive controls.
"""

import json
from pathlib import Path
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from models.player_store import PlayerProfile
from models.ranks import Rank
from models.seasons import season_values
from services.embeds import FOOTER_TEXT
from services.channel_policy import ChannelRestrictedViewMixin

STATE_PATH = Path("data/leaderboard_state.json")
PER_PAGE = 10

MEDAL = {1: "\U0001f947", 2: "\U0001f948", 3: "\U0001f949"}


def _load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _sort_key(stat: str):
    def key(p: PlayerProfile):
        wr = p.wins / p.games_played * 100 if p.games_played > 0 else 0.0
        if stat == "wins":
            return (-p.wins, -p.effective_mmr, p.user_id)
        if stat == "winrate":
            return (-wr, -p.effective_mmr, p.user_id)
        if stat == "streak":
            return (-p.current_streak, -p.effective_mmr, p.user_id)
        if stat == "season_mmr":
            _, wins, _, delta = season_values(p)
            return (-delta, -wins, p.user_id)
        if stat == "season_winrate":
            games, wins, _, delta = season_values(p)
            rate = wins / games * 100 if games else 0.0
            return (-rate, -delta, p.user_id)
        return (-p.effective_mmr, -p.wins, p.user_id)
    return key


def _build_leaderboard_text(
    profiles: list[PlayerProfile],
    state: dict,
    member_map: dict[int, str],
    stat: str = "mmr",
) -> str:
    """Build a fancy monospace leaderboard string."""
    lines = []
    for i, p in enumerate(profiles):
        rank = i + 1
        uid = p.user_id
        name = member_map.get(uid, "Unknown Player")
        if len(name) > 18:
            name = name[:16] + "\u2026"

        medal = MEDAL.get(rank, "  ")
        rank_str = f"#{rank}"
        rank_change = state.get(str(uid))
        arrow = ""
        if rank_change is not None:
            cur = p.effective_mmr
            if cur > rank_change:
                arrow = "\u25b2"
            elif cur < rank_change:
                arrow = "\u25bc"
        else:
            arrow = " "
        state[str(uid)] = p.effective_mmr

        mmr = f"{p.effective_mmr:>4}"
        record = f"{p.wins}-{p.losses}"

        streak_str = ""
        if p.current_streak > 0:
            streak_str = f"\U0001f525{p.current_streak}"
        elif p.current_streak < 0:
            streak_str = f"\U0001f480{abs(p.current_streak)}"

        season_games, season_wins, season_losses, season_delta = season_values(p)
        seasonal = f" `{season_wins}-{season_losses} {season_delta:+d}`" if stat in {"season_mmr", "season_winrate"} else ""
        lines.append(
            f"{medal} `{rank_str:<3}` {arrow} `{name:<18}` `{mmr} MMR` `{record:<5}`{seasonal} {streak_str}"
        )

    _save_state(state)
    return "\n".join(lines)


class LeaderboardView(ChannelRestrictedViewMixin, discord.ui.View):
    def __init__(
        self,
        cog: "LeaderboardCog",
        guild_id: int,
        all_profiles: list[PlayerProfile],
        rank_value: str,
        stat: str = "mmr",
        page: int = 1,
    ) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.allowed_channel_id = cog.bot.config.bot_channel_id
        self.guild_id = guild_id
        self._all = all_profiles
        self.rank_value = rank_value
        self.stat = stat
        self.page = page

        total_pages = max(1, (len(all_profiles) + PER_PAGE - 1) // PER_PAGE)
        stat_opts = {"mmr": "MMR", "wins": "Wins", "winrate": "Win Rate %", "streak": "Streak", "season_mmr": "Season MMR", "season_winrate": "Season Win Rate"}

        self.stat_select = discord.ui.Select(
            placeholder=f"Sort by: {stat_opts.get(stat, 'MMR')}",
            options=[discord.SelectOption(label=v, value=k, default=(k == stat)) for k, v in stat_opts.items()],
        )
        self.stat_select.callback = self._on_stat_change
        self.add_item(self.stat_select)

        self.page_select = discord.ui.Select(
            placeholder=f"Page {page}/{total_pages}",
            options=[discord.SelectOption(label=f"Page {i}", value=str(i), default=(i == page)) for i in range(1, total_pages + 1)],
        )
        self.page_select.callback = self._on_page_change
        self.add_item(self.page_select)

    def _sorted_slice(self) -> tuple[list[PlayerProfile], int, int]:
        profiles = sorted(self._all, key=_sort_key(self.stat))
        total = len(profiles)
        total_pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
        page = max(1, min(self.page, total_pages))
        start = (page - 1) * PER_PAGE
        return profiles[start:start + PER_PAGE], page, total_pages

    async def _on_stat_change(self, interaction: discord.Interaction) -> None:
        self.stat = self.stat_select.values[0]
        self.page = 1
        await self._rebuild(interaction)

    async def _on_page_change(self, interaction: discord.Interaction) -> None:
        self.page = int(self.page_select.values[0])
        await self._rebuild(interaction)

    async def _rebuild(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        guild = interaction.guild
        if guild is None:
            return

        page_profiles, page, total_pages = self._sorted_slice()
        stat_opts = {"mmr": "MMR", "wins": "Wins", "winrate": "Win Rate %", "streak": "Streak", "season_mmr": "Season MMR", "season_winrate": "Season Win Rate"}

        self.stat_select.placeholder = f"Sort by: {stat_opts.get(self.stat, 'MMR')}"
        for o in self.stat_select.options:
            o.default = (o.value == self.stat)

        self.page_select.placeholder = f"Page {page}/{total_pages}"
        self.page_select.options = [
            discord.SelectOption(label=f"Page {i}", value=str(i), default=(i == page))
            for i in range(1, total_pages + 1)
        ]

        member_map = {
            p.user_id: (guild.get_member(p.user_id).display_name if guild.get_member(p.user_id) else "Unknown Player")
            for p in page_profiles
        }
        state = _load_state()
        text = _build_leaderboard_text(page_profiles, state, member_map, self.stat)

        embed = discord.Embed(
            title=f"\U0001f3c6 Rank {self.rank_value} Leaderboard",
            description=text,
            color=0x2B2D31,
        )
        embed.set_footer(text=f"{FOOTER_TEXT}  \u00b7  Page {page}/{total_pages}  \u00b7  Sort: {stat_opts.get(self.stat, 'MMR')}")
        await interaction.followup.edit_message(interaction.message.id, embed=embed, view=self)


class LeaderboardCog(commands.Cog):
    def __init__(self, bot: commands.Bot, store, guild_store) -> None:
        self.bot = bot
        self.store = store
        self.guild_store = guild_store

    @app_commands.command(name="leaderboard", description="Open the interactive leaderboard")
    @app_commands.describe(rank="Filter by rank (optional)")
    @app_commands.choices(rank=[
        app_commands.Choice(name=r.value, value=r.value) for r in [Rank.E, Rank.D, Rank.C, Rank.B, Rank.A, Rank.S, Rank.X]
    ])
    async def leaderboard(
        self, interaction: discord.Interaction,
        rank: Optional[app_commands.Choice[str]] = None,
    ) -> None:
        if interaction.guild is None:
            return

        await interaction.response.defer()

        rank_value = rank.value if rank else (self.store.get(interaction.user.id).rank.value or "D")
        all_profiles = self.store.players_with_rank(Rank(rank_value))
        all_profiles.sort(key=_sort_key("mmr"))

        if not all_profiles:
            embed = discord.Embed(title=f"Rank {rank_value} Leaderboard", description="No players found for this rank.", color=0x2B2D31)
            embed.set_footer(text=FOOTER_TEXT)
            await interaction.followup.send(embed=embed)
            return

        page_profiles = all_profiles[:PER_PAGE]
        state = _load_state()
        total_pages = max(1, (len(all_profiles) + PER_PAGE - 1) // PER_PAGE)

        member_map = {
            p.user_id: (interaction.guild.get_member(p.user_id).display_name if interaction.guild.get_member(p.user_id) else "Unknown Player")
            for p in page_profiles
        }
        text = _build_leaderboard_text(page_profiles, state, member_map)

        embed = discord.Embed(
            title=f"\U0001f3c6 Rank {rank_value} Leaderboard",
            description=text,
            color=0x2B2D31,
        )
        embed.set_footer(text=f"{FOOTER_TEXT}  \u00b7  Page 1/{total_pages}  \u00b7  Sort: MMR")

        view = LeaderboardView(self, interaction.guild.id, all_profiles, rank_value)
        await interaction.followup.send(embed=embed, view=view)
