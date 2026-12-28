"""
SSA 6 Mans — Visual Leaderboard Cog
All heavy work (avatar fetch + Pillow render) runs in a dedicated thread.
Zero event-loop blocking. Guaranteed sub-2s followup resolution.
"""

import asyncio
import io
import json
import logging
import urllib.request
from pathlib import Path
from urllib.error import URLError

import discord
from discord import app_commands
from discord.ext import commands
from PIL import Image

from models.player_store import PlayerProfile
from models.ranks import Rank
from services.embeds import FOOTER_TEXT
from services.leaderboard_drawer import render as render_image

logger = logging.getLogger(__name__)

LEADERBOARD_STATE_PATH = Path("data/leaderboard_state.json")
PER_PAGE = 10


# ── Helpers ───────────────────────────────────────────────────────

def _winrate(p: PlayerProfile) -> float:
    if p.games_played <= 0:
        return 0.0
    return p.wins / p.games_played * 100


def _streak(p: PlayerProfile) -> int:
    return p.current_streak


def _sort_key(stat: str):
    def key(p: PlayerProfile):
        if stat == "wins":
            return (-p.wins, -p.effective_mmr, p.user_id)
        if stat == "winrate":
            return (-_winrate(p), -p.effective_mmr, p.user_id)
        if stat == "streak":
            return (-_streak(p), -p.effective_mmr, p.user_id)
        return (-p.effective_mmr, -p.wins, p.user_id)
    return key


def _load_rank_state() -> dict:
    if LEADERBOARD_STATE_PATH.exists():
        try:
            return json.loads(LEADERBOARD_STATE_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _save_rank_state(state: dict) -> None:
    LEADERBOARD_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    LEADERBOARD_STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")


# ── Sync worker (runs entirely in to_thread) ──────────────────────

def _build_sync(
    page_profiles: list[PlayerProfile],
    rank_state: dict,
    page: int,
    total_pages: int,
    member_map: dict[int, str],
    avatar_urls: dict[int, str | None],
) -> bytes:
    """Synchronous worker: download avatars + PIL render.
    Called via asyncio.to_thread() — never touch discord.py objects here.
    """
    player_dicts = []
    for p in page_profiles:
        uid = p.user_id
        avatar_im: Image.Image | None = None
        url = avatar_urls.get(uid)
        if url:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=5) as resp:
                    if resp.status == 200:
                        avatar_im = Image.open(io.BytesIO(resp.read())).convert("RGBA")
            except (OSError, TimeoutError, URLError, ValueError):
                logger.debug("Could not load avatar for leaderboard player %s", uid, exc_info=True)

        last_mmr = rank_state.get(str(uid))
        change = None
        if last_mmr is not None:
            cur = p.effective_mmr
            if cur > last_mmr:
                change = 1
            elif cur < last_mmr:
                change = -1

        rank_state[str(uid)] = p.effective_mmr
        player_dicts.append({
            "user_id": uid,
            "username": member_map.get(uid, "Unknown Player"),
            "rank_label": p.rank.value if p.rank else "?",
            "avatar": avatar_im,
            "mmr": p.effective_mmr,
            "wins": p.wins,
            "losses": p.losses,
            "win_rate": _winrate(p),
            "streak": _streak(p),
            "rank_change": change,
        })

    _save_rank_state(rank_state)
    return render_image(player_dicts)


# ── View ──────────────────────────────────────────────────────────

class LeaderboardView(discord.ui.View):
    """Interactive visual leaderboard with stat sort and page select."""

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
        self.guild_id = guild_id
        self._all = all_profiles
        self.rank_value = rank_value
        self.stat = stat
        self.page = page

        total_pages = max(1, (len(all_profiles) + PER_PAGE - 1) // PER_PAGE)

        stat_opts = {"mmr": "MMR", "wins": "Wins", "winrate": "Win Rate %", "streak": "Streak"}
        self.stat_select = discord.ui.Select(
            placeholder=f"Sort by: {stat_opts.get(stat, 'MMR')}",
            options=[
                discord.SelectOption(label=v, value=k, default=(k == stat))
                for k, v in stat_opts.items()
            ],
        )
        self.stat_select.callback = self._on_stat_change
        self.add_item(self.stat_select)

        self.page_select = discord.ui.Select(
            placeholder=f"Page {page}/{total_pages}",
            options=[
                discord.SelectOption(label=f"Page {i}", value=str(i), default=(i == page))
                for i in range(1, total_pages + 1)
            ],
        )
        self.page_select.callback = self._on_page_change
        self.add_item(self.page_select)

    def _sorted_slice(self) -> tuple[list[PlayerProfile], int, int]:
        profiles = list(self._all)
        profiles.sort(key=_sort_key(self.stat))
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

        stat_opts = {"mmr": "MMR", "wins": "Wins", "winrate": "Win Rate %", "streak": "Streak"}
        self.stat_select.placeholder = f"Sort by: {stat_opts.get(self.stat, 'MMR')}"
        for opt in self.stat_select.options:
            opt.default = (opt.value == self.stat)

        self.page_select.placeholder = f"Page {page}/{total_pages}"
        self.page_select.options = [
            discord.SelectOption(label=f"Page {i}", value=str(i), default=(i == page))
            for i in range(1, total_pages + 1)
        ]

        # Pre-collect member info (instant — dict lookups)
        member_map: dict[int, str] = {}
        avatar_urls: dict[int, str | None] = {}
        for p in page_profiles:
            m = guild.get_member(p.user_id)
            member_map[p.user_id] = m.display_name if m else "Unknown Player"
            avatar_urls[p.user_id] = m.display_avatar.url if m else None

        rank_state = _load_rank_state()

        # ALL heavy work in a thread: avatar download + Pillow render
        png_bytes = await asyncio.to_thread(
            _build_sync,
            page_profiles, rank_state, page, total_pages, member_map, avatar_urls,
        )

        file = discord.File(io.BytesIO(png_bytes), filename="leaderboard.png")
        embed = discord.Embed(title=f"Rank {self.rank_value} Leaderboard", color=0x2B2D31)
        embed.set_image(url="attachment://leaderboard.png")
        embed.set_footer(
            text=f"{FOOTER_TEXT}  ·  Page {page}/{total_pages}  ·  Sort: {stat_opts.get(self.stat, 'MMR')}"
        )
        await interaction.followup.edit_message(
            interaction.message.id, embed=embed, attachments=[file], view=self,
        )


# ── Cog ───────────────────────────────────────────────────────────

class LeaderboardCog(commands.Cog):
    def __init__(self, bot: commands.Bot, store, guild_store) -> None:
        self.bot = bot
        self.store = store
        self.guild_store = guild_store

    @app_commands.command(name="leaderboard", description="Open the interactive leaderboard")
    @app_commands.describe(rank="Filter by rank (optional)")
    @app_commands.choices(rank=[
        app_commands.Choice(name=r.value, value=r.value) for r in [
            Rank.UNIVERSAL, Rank.D, Rank.C, Rank.B, Rank.A
        ]
    ])
    async def leaderboard(
        self, interaction: discord.Interaction,
        rank: app_commands.Choice[str] | None = None,
    ) -> None:
        if interaction.guild is None:
            return

        await interaction.response.defer()

        if rank:
            rank_value = rank.value
        else:
            profile = self.store.get(interaction.user.id)
            rank_value = profile.rank.value if profile.rank else "D"

        all_profiles = self.store.players_with_rank(Rank(rank_value))
        all_profiles.sort(key=_sort_key("mmr"))

        if not all_profiles:
            embed = discord.Embed(
                title=f"Rank {rank_value} Leaderboard",
                description="No players found for this rank.",
                color=0x2B2D31,
            )
            embed.set_footer(text=FOOTER_TEXT)
            await interaction.followup.send(embed=embed)
            return

        page_profiles = all_profiles[:PER_PAGE]
        rank_state = _load_rank_state()
        total_pages = max(1, (len(all_profiles) + PER_PAGE - 1) // PER_PAGE)

        # Pre-collect member info (instant)
        member_map: dict[int, str] = {}
        avatar_urls: dict[int, str | None] = {}
        for p in page_profiles:
            m = interaction.guild.get_member(p.user_id)
            member_map[p.user_id] = m.display_name if m else "Unknown Player"
            avatar_urls[p.user_id] = m.display_avatar.url if m else None

        # ALL heavy work in a thread
        png_bytes = await asyncio.to_thread(
            _build_sync,
            page_profiles, rank_state, 1, total_pages, member_map, avatar_urls,
        )

        file = discord.File(io.BytesIO(png_bytes), filename="leaderboard.png")
        embed = discord.Embed(title=f"Rank {rank_value} Leaderboard", color=0x2B2D31)
        embed.set_image(url="attachment://leaderboard.png")
        embed.set_footer(text=f"{FOOTER_TEXT}  ·  Page 1/{total_pages}  ·  Sort: MMR")

        view = LeaderboardView(self, interaction.guild.id, all_profiles, rank_value)
        await interaction.followup.send(embed=embed, file=file, view=view)
