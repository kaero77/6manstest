"""
SSA 6 Mans — Singleton Queue Panel Manager
SQLite-backed tracking ensuring exactly one queue panel per channel survives restarts.
"""

import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import discord

from services.embeds import FOOTER_TEXT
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
        for guild_id, channel_id, message_id in self._all_panels():
            guild = self.cog.bot.get_guild(guild_id)
            if guild is None:
                continue
            channel = guild.get_channel(channel_id)
            if not isinstance(channel, discord.TextChannel):
                continue
            await self._restore_single(channel, message_id)

    async def _restore_single(self, channel: discord.TextChannel, expected_msg_id: int) -> None:
        """Try to fetch the existing message. If gone, purge old and send fresh."""
        try:
            msg = await channel.fetch_message(expected_msg_id)
            # Message exists — edit it to show empty queue state
            queue = self.cog.channels.get_queue(channel.id)
            embed = self._build_embed(channel.id, queue.max_size, queue.list_players())
            view = QueuePanelView(self.cog, channel.id)
            await msg.edit(embed=embed, view=view)
            self.cog.bot.add_view(view)
            return
        except discord.HTTPException:
            pass

        # Message gone — clean up old panels and send one fresh
        await self._purge_old_panels(channel)
        await self._send_fresh_panel(channel)

    async def refresh_panel(self, channel_id: int) -> None:
        """Delete old message, send new one, update DB."""
        channel = self.cog.bot.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel) or channel.guild is None:
            return

        row = self._get_panel(channel_id)
        if row:
            _, _, old_msg_id = row
            try:
                old = await channel.fetch_message(old_msg_id)
                await old.delete()
            except discord.HTTPException:
                pass
            self._delete_panel(channel_id)

        queue = self.cog.channels.get_queue(channel_id)
        active = len(self.cog.channels.get_matches_for_channel(channel_id))
        embed = self._build_embed(channel_id, queue.max_size, queue.list_players(), active)
        view = QueuePanelView(self.cog, channel_id)
        msg = await channel.send(embed=embed, view=view)
        self._save_panel(channel.guild.id, channel_id, msg.id)
        self.cog.bot.add_view(view)

        # Also attach ping button if configured
        cfg = self.cog.guild_store.get_ping_button(channel.guild.id, channel_id)
        if cfg:
            ping_view = QueuePingView(self.cog, channel_id)
            await channel.send(view=ping_view)
            self.cog.bot.add_view(ping_view)

    async def create_panel(self, channel: discord.TextChannel) -> None:
        """Create a fresh panel in a channel (used by /setup queuepanel)."""
        await self._purge_old_panels(channel)
        await self._send_fresh_panel(channel)

    async def _send_fresh_panel(self, channel: discord.TextChannel) -> None:
        queue = self.cog.channels.get_queue(channel.id)
        embed = self._build_embed(channel.id, queue.max_size, queue.list_players())
        view = QueuePanelView(self.cog, channel.id)
        msg = await channel.send(embed=embed, view=view)
        self._save_panel(channel.guild.id, channel.id, msg.id)
        self.cog.bot.add_view(view)

        # Ping button
        cfg = self.cog.guild_store.get_ping_button(channel.guild.id, channel.id)
        if cfg:
            ping_view = QueuePingView(self.cog, channel.id)
            await channel.send(view=ping_view)
            self.cog.bot.add_view(ping_view)

    async def _purge_old_panels(self, channel: discord.TextChannel) -> None:
        """Delete any bot messages in this channel that look like queue panels."""
        async for message in channel.history(limit=50):
            if message.author.id != self.cog.bot.user.id:
                continue
            if not message.embeds:
                continue
            if message.embeds[0].title and "6-Man Queue" in message.embeds[0].title:
                try:
                    await message.delete()
                except discord.HTTPException:
                    pass

    # ── Embed builder ──────────────────────────────────────────────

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
