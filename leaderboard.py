"""Interactive leaderboard command and compact avatar-backed standings UI."""

import asyncio
import io
import json
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from models.player_store import PlayerProfile
from models.ranks import Rank, queue_rank_choices
from models.seasons import current_season_key
from services.channel_policy import ChannelRestrictedViewMixin
from services.embeds import COLOR_BLURPLE, FOOTER_TEXT, apply_branding
from services.leaderboard_drawer import render as render_leaderboard

STATE_PATH = Path("data/leaderboard_state.json")
PER_PAGE = 10

MEDAL = {1: "\U0001f947", 2: "\U0001f948", 3: "\U0001f949"}
STAT_LABELS = {
    "mmr": "MMR", "wins": "Wins", "winrate": "Win Rate %", "streak": "Streak",
    "peak_mmr": "Peak MMR",
}


async def _leaderboard_file(
    guild: discord.Guild, profiles: list[PlayerProfile], stat: str = "mmr", page: int = 1,
    season_key: str | None = None,
) -> discord.File | None:
    """Build the leaderboard image, using Discord avatars when available."""
    from PIL import Image

    async def avatar_for(profile: PlayerProfile):
        member = guild.get_member(profile.user_id)
        if member is None:
            return None
        try:
            return await member.display_avatar.with_size(64).read()
        except (discord.HTTPException, OSError):
            return None

    avatar_data = await asyncio.gather(*(avatar_for(profile) for profile in profiles))
    rows = []
    for profile, raw_avatar in zip(profiles, avatar_data):
        avatar = None
        if raw_avatar:
            try:
                avatar = Image.open(io.BytesIO(raw_avatar)).convert("RGBA")
            except (OSError, ValueError):
                avatar = None
        member = guild.get_member(profile.user_id)
        rows.append({
            "user_id": profile.user_id,
            "position": (page - 1) * PER_PAGE + len(rows) + 1,
            "display_value": _metric_value(profile, stat, season_key),
            "metric_label": STAT_LABELS.get(stat, "MMR"),
            "username": member.display_name if member else f"Player {profile.user_id}",
            "rank_label": profile.rank.value if profile.rank else "?",
            "avatar": avatar,
            "mmr": profile.effective_mmr,
            "wins": profile.wins,
            "losses": profile.losses,
            "streak": 0 if stat == "streak" else profile.current_streak,
            "rank_change": None,
        })
    image_data = await asyncio.to_thread(render_leaderboard, rows)
    return discord.File(io.BytesIO(image_data), filename="leaderboard.png")


def _win_rate(profile: PlayerProfile) -> float:
    games = profile.wins + profile.losses
    return 100 * profile.wins / games if games else 0.0


def _season_peak(profile: PlayerProfile, season_key: str | None = None) -> int:
    season_key = season_key or current_season_key()
    if profile.season_key != season_key:
        return profile.effective_mmr
    return max(profile.season_peak_mmr, profile.effective_mmr)


def _metric_value(profile: PlayerProfile, stat: str, season_key: str | None = None) -> str:
    if stat == "wins":
        return str(profile.wins)
    if stat == "winrate":
        return f"{_win_rate(profile):.1f}".removesuffix(".0") + "%"
    if stat == "streak":
        streak = profile.current_streak
        return f"W{streak}" if streak > 0 else f"L{-streak}" if streak < 0 else "0"
    if stat == "peak_mmr":
        return str(_season_peak(profile, season_key))
    return str(profile.effective_mmr)


def _leaderboard_embed(rank_value: str, profiles: list[PlayerProfile], page: int, total_pages: int, stat: str,
                       season_key: str | None = None) -> discord.Embed:
    metric = STAT_LABELS.get(stat, "MMR")
    embed = discord.Embed(
        title=f"Rank {rank_value}  ·  Competitive Ladder",
        description=f"**Sorted by {metric}**  ·  Page {page} of {total_pages}\nTop {len(profiles)} players in this view",
        color=COLOR_BLURPLE,
    )
    if stat == "peak_mmr":
        active_key = season_key or next((profile.season_key for profile in profiles if profile.season_key), current_season_key())
        embed.description += f" · Season {active_key}"
    embed.set_image(url="attachment://leaderboard.png")
    apply_branding(embed, "LEADERBOARD", footer_text=f"{FOOTER_TEXT}  ·  Use the menus to change sort or page")
    return embed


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


def _sort_key(stat: str, season_key: str | None = None):
    def key(p: PlayerProfile):
        if stat == "wins":
            return (-p.wins, -p.effective_mmr, p.user_id)
        if stat == "winrate":
            return (-_win_rate(p), -p.effective_mmr, p.user_id)
        if stat == "streak":
            return (-p.current_streak, -p.effective_mmr, p.user_id)
        if stat == "peak_mmr":
            return (-_season_peak(p, season_key), -p.effective_mmr, p.user_id)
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

        lines.append(
            f"{medal} `{rank_str:<3}` {arrow} `{name:<18}` `{mmr} MMR` `{record:<5}` {streak_str}"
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
        channel_id: int | None = None,
        stat: str = "mmr",
        page: int = 1,
    ) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.allowed_channel_id = channel_id if channel_id is not None else cog.bot.config.bot_channel_id
        self.guild_id = guild_id
        self._all = all_profiles
        self.rank_value = rank_value
        self.stat = stat
        self.page = page

        total_pages = max(1, (len(all_profiles) + PER_PAGE - 1) // PER_PAGE)
        stat_opts = STAT_LABELS

        self.stat_select = discord.ui.Select(
            placeholder=f"Sort by: {stat_opts.get(stat, 'MMR')}",
            options=[discord.SelectOption(label=v, value=k, default=(k == stat)) for k, v in stat_opts.items()],
        )
        self.stat_select.callback = self._on_stat_change
        self.add_item(self.stat_select)

        page_start = max(1, min(page - 12, total_pages - 24))
        page_end = min(total_pages, page_start + 24)
        self.page_select = discord.ui.Select(
            placeholder=f"Page {page}/{total_pages}",
            options=[discord.SelectOption(label=f"Page {i}", value=str(i), default=(i == page)) for i in range(page_start, page_end + 1)],
        )
        self.page_select.callback = self._on_page_change
        self.add_item(self.page_select)

    @discord.ui.button(label="Refresh", style=discord.ButtonStyle.secondary, emoji="🔄")
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self._all = self.cog.store.players_with_rank(Rank(self.rank_value))
        if not self._all:
            embed = discord.Embed(
                title=f"Rank {self.rank_value} · Competitive Ladder",
                description="No ranked players in this tier right now.",
                color=COLOR_BLURPLE,
            )
            apply_branding(embed, "LEADERBOARD")
            await interaction.response.edit_message(embed=embed, attachments=[], view=None)
            self.stop()
            return
        self.page = min(self.page, max(1, (len(self._all) + PER_PAGE - 1) // PER_PAGE))
        await self._rebuild(interaction)

    async def on_timeout(self) -> None:
        message = getattr(self, "message", None)
        if message is None:
            return
        try:
            embeds = message.embeds
            if embeds:
                embed = discord.Embed.from_dict(embeds[0].to_dict())
                apply_branding(embed, "LEADERBOARD", footer_text=f"{FOOTER_TEXT} · View expired; run /leaderboard to refresh")
                await message.edit(embed=embed, view=None)
            else:
                await message.edit(content="Leaderboard controls expired. Run `/leaderboard` to reopen them.", view=None)
        except discord.HTTPException:
            pass

    def _sorted_slice(self) -> tuple[list[PlayerProfile], int, int]:
        season_key = self.cog.store.active_season_key
        profiles = sorted(self._all, key=_sort_key(self.stat, season_key))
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
        season_key = self.cog.store.active_season_key
        stat_opts = STAT_LABELS

        self.stat_select.placeholder = f"Sort by: {stat_opts.get(self.stat, 'MMR')}"
        for o in self.stat_select.options:
            o.default = (o.value == self.stat)

        self.page_select.placeholder = f"Page {page}/{total_pages}"
        page_start = max(1, min(page - 12, total_pages - 24))
        page_end = min(total_pages, page_start + 24)
        self.page_select.options = [
            discord.SelectOption(label=f"Page {i}", value=str(i), default=(i == page))
            for i in range(page_start, page_end + 1)
        ]

        member_map = {
            p.user_id: (guild.get_member(p.user_id).display_name if guild.get_member(p.user_id) else "Unknown Player")
            for p in page_profiles
        }
        _build_leaderboard_text(page_profiles, _load_state(), member_map, self.stat)
        embed = _leaderboard_embed(self.rank_value, page_profiles, page, total_pages, self.stat, season_key)
        attachment = await _leaderboard_file(guild, page_profiles, self.stat, page, season_key)
        await interaction.followup.edit_message(interaction.message.id, attachments=[attachment], embed=embed, view=self)


class LeaderboardCog(commands.Cog):
    def __init__(self, bot: commands.Bot, store, guild_store) -> None:
        self.bot = bot
        self.store = store
        self.guild_store = guild_store

    @app_commands.command(name="leaderboard", description="Open the interactive leaderboard")
    @app_commands.describe(rank="Filter by rank (optional)")
    @app_commands.choices(rank=[
        app_commands.Choice(name=label, value=value) for label, value in queue_rank_choices()
    ])
    async def leaderboard(
        self, interaction: discord.Interaction,
        rank: app_commands.Choice[str] | None = None,
    ) -> None:
        if interaction.guild is None:
            return

        await interaction.response.defer()

        rank_value = rank.value if rank else (self.store.get(interaction.user.id).rank.value or Rank.UNIVERSAL.value)
        all_profiles = self.store.players_with_rank(Rank(rank_value))
        season_key = self.store.active_season_key
        all_profiles.sort(key=_sort_key("mmr", season_key))

        if not all_profiles:
            embed = discord.Embed(
                title=f"Rank {rank_value}  ·  Competitive Ladder",
                description="No ranked players yet. Complete a match to appear here.",
                color=COLOR_BLURPLE,
            )
            apply_branding(embed, "LEADERBOARD")
            await interaction.followup.send(embed=embed)
            return

        page_profiles = all_profiles[:PER_PAGE]
        state = _load_state()
        total_pages = max(1, (len(all_profiles) + PER_PAGE - 1) // PER_PAGE)

        member_map = {
            p.user_id: (interaction.guild.get_member(p.user_id).display_name if interaction.guild.get_member(p.user_id) else "Unknown Player")
            for p in page_profiles
        }
        _build_leaderboard_text(page_profiles, state, member_map)
        embed = _leaderboard_embed(rank_value, page_profiles, 1, total_pages, "mmr", season_key)
        attachment = await _leaderboard_file(interaction.guild, page_profiles, season_key=season_key)

        view = LeaderboardView(self, interaction.guild.id, all_profiles, rank_value, interaction.channel_id)
        view.message = await interaction.followup.send(embed=embed, file=attachment, view=view)

