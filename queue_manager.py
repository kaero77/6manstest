"""
SSA 6 Mans — Singleton Queue Panel Manager
SQLite-backed tracking ensuring exactly one queue panel per channel survives restarts.
"""

import asyncio
import logging
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import discord

from services.embeds import FOOTER_TEXT
from services.channel_policy import send_to_allowed_channel
from ping_panel import QueuePingView
from views.queue_panel import QueuePanelView

if TYPE_CHECKING:
    from cogs.scrim import ScrimCog

DB_PATH = Path("data/queue_manager.db")


class QueueManager:
    """Manages persistent queue panel messages via SQLite.

    Table: queue_config
        guild_id    INTEGER
        channel_id  INTEGER  (PK)
        message_id  INTEGER
    """

    def __init__(self, cog: "ScrimCog") -> None:
        self.cog = cog
        self._panel_locks = defaultdict(asyncio.Lock)
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS queue_config ("
            "  guild_id INTEGER NOT NULL,"
            "  channel_id INTEGER PRIMARY KEY,"
            "  message_id INTEGER NOT NULL"
            ")"
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ── DB helpers ────────────────────────────────────────────────

    def _save_panel(self, guild_id: int, channel_id: int, message_id: int) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO queue_config (guild_id, channel_id, message_id) VALUES (?, ?, ?)",
            (guild_id, channel_id, message_id),
        )
        self._conn.commit()

    def _delete_panel(self, channel_id: int) -> None:
        self._conn.execute("DELETE FROM queue_config WHERE channel_id = ?", (channel_id,))
        self._conn.commit()

    def _get_panel(self, channel_id: int) -> Optional[tuple[int, int, int]]:
        row = self._conn.execute(
            "SELECT guild_id, channel_id, message_id FROM queue_config WHERE channel_id = ?",
            (channel_id,),
        ).fetchone()
        return row  # (guild_id, channel_id, message_id) or None

    def _all_panels(self) -> list[tuple[int, int, int]]:
        return self._conn.execute("SELECT guild_id, channel_id, message_id FROM queue_config").fetchall()

    # ── Panel lifecycle ───────────────────────────────────────────

    async def restore_all_panels(self) -> None:
        """Called from bot.on_ready. Restores every known panel."""
        for guild_id, channel_id, _ in self._all_panels():
            guild = self.cog.bot.get_guild(guild_id)
            if guild is None:
                continue
            channel = guild.get_channel(channel_id)
            if not isinstance(channel, discord.TextChannel):
                continue
            await self.refresh_panel(channel_id)

    async def refresh_panel(self, channel_id: int, *, repost: bool = False) -> bool:
        if channel_id != self.cog.config.bot_channel_id:
            logging.info("Skipped queue panel operation outside allowed channel %s", channel_id)
            return False
        channel = self.cog.bot.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel) or channel.guild is None:
            return False
        async with self._panel_locks[channel_id]:
            if not self.cog.guild_store.is_scrim_channel(channel.guild.id, channel_id):
                return False
            try:
                return await self._update_panel(channel, repost)
            except (discord.HTTPException, sqlite3.Error):
                logging.exception("Queue panel refresh failed in %s", channel_id)
                return False

    async def create_panel(self, channel: discord.TextChannel) -> bool:
        if not await self.refresh_panel(channel.id, repost=True):
            return False
        # Explicit setup also clears earlier bot panels left behind by failed deletes.
        async with self._panel_locks[channel.id]:
            row = self._get_panel(channel.id)
            if row:
                try:
                    async for message in channel.history(limit=50):
                        if message.id == row[2] or message.author.id != self.cog.bot.user.id:
                            continue
                        if message.embeds and "6-Man Queue" in (message.embeds[0].title or ""):
                            await message.delete()
                except discord.HTTPException:
                    logging.exception("Could not clean up previous panels in %s", channel.id)
        return True

    async def _update_panel(self, channel: discord.TextChannel, repost: bool) -> bool:
        channel_id = channel.id
        row = self._get_panel(channel_id)
        queue = self.cog.channels.get_queue(channel_id)
        active = len(self.cog.channels.get_matches_for_channel(channel_id))
        embed = self._build_embed(channel_id, queue.max_size, queue.list_players(), active)
        view = QueuePanelView(self.cog, channel_id)
        if self.cog.guild_store.get_ping_button(channel.guild.id, channel_id):
            ping = QueuePingView(self.cog, channel_id)
            for button in list(ping.children):
                ping.remove_item(button)
                view.add_item(button)

        old = channel.get_partial_message(row[2]) if row else None
        if old and not repost:
            try:
                await old.edit(embed=embed, view=view)
                return True
            except discord.NotFound:
                old = None

        # Keep the known panel usable until the replacement is posted and tracked.
        msg = await send_to_allowed_channel(
            channel, self.cog.config.bot_channel_id, embed=embed, view=view
        )
        if msg is None:
            return False
        try:
            self._save_panel(channel.guild.id, channel_id, msg.id)
        except sqlite3.Error:
            self._conn.rollback()
            logging.exception("Failed to save queue panel in %s", channel_id)
            await msg.delete()
            return False
        if old:
            try:
                await old.delete()
            except discord.NotFound:
                pass
            except discord.HTTPException:
                logging.exception("Could not remove old queue panel %s", old.id)
        return True

    def _build_embed(self, channel_id: int, queue_size: int, players: list, active_matches: int = 0) -> discord.Embed:
        filled = len(players)
        bar = "".join("\u25a0" if i < filled else "\u25a1" for i in range(queue_size))
        description = (
            f"Queue: **{filled}/{queue_size}**  `{bar}`\n"
            "Join with the button below. When the queue fills, a private lobby opens."
        )
        if active_matches:
            description += f"\n\nActive matches from this channel: **{active_matches}**"

        embed = discord.Embed(
            title="\U0001f3ae 6-Man Queue",
            description=description,
            color=discord.Color.blurple(),
        )
        if players:
            embed.add_field(
                name="\U0001f465 Players",
                value="\n".join(
                    f"`{i + 1:02}` <@{p.user_id}> \u2014 Rank {p.rank.value} \u2014 {p.mmr} MMR"
                    for i, p in enumerate(players)
                ),
                inline=False,
            )
        else:
            embed.add_field(name="\U0001f465 Players", value="No one is queued yet.", inline=False)
        embed.set_footer(text=FOOTER_TEXT)
        return embed
