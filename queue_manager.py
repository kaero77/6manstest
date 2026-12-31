"""
SSA 6 Mans — Singleton Queue Panel Manager
SQLite-backed tracking ensuring exactly one queue panel per channel survives restarts.
"""

import asyncio
import json
import logging
import sqlite3
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import discord

from models.series_archive import SeriesArchive
from models.queue import QueuedPlayer
from models.ranks import Rank
from ping_panel import QueuePingView
from services.channel_policy import send_to_allowed_channel
from views.queue_panel import QueuePanelView, build_queue_embed

if TYPE_CHECKING:
    from cogs.scrim import ScrimCog

logger = logging.getLogger(__name__)

DB_PATH = Path("data/queue_manager.db")


class QueueManager:
    """Manages persistent queue panel messages via SQLite.

    Table: queue_config
        guild_id    INTEGER
        channel_id  INTEGER  (PK)
        message_id  INTEGER
    """

    def __init__(self, cog: "ScrimCog", db_path: Path = DB_PATH) -> None:
        self.cog = cog
        self._panel_locks = defaultdict(asyncio.Lock)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS queue_config ("
            "  guild_id INTEGER NOT NULL,"
            "  channel_id INTEGER PRIMARY KEY,"
            "  message_id INTEGER NOT NULL"
            ")"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS active_match_recovery ("
            " match_id TEXT PRIMARY KEY, guild_id INTEGER NOT NULL,"
            " lobby_channel_id INTEGER NOT NULL, player_ids TEXT NOT NULL,"
            " channel_ids TEXT NOT NULL, terminal INTEGER NOT NULL DEFAULT 0"
            ")"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS match_moderation_audit ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT NOT NULL,"
            " guild_id INTEGER NOT NULL, actor_id INTEGER NOT NULL, action TEXT NOT NULL,"
            " reason TEXT NOT NULL, created_at TEXT NOT NULL"
            ")"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS queue_roster ("
            " channel_id INTEGER PRIMARY KEY, players TEXT NOT NULL"
            ")"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS match_feedback ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT NOT NULL,"
            " guild_id INTEGER NOT NULL, player_id INTEGER NOT NULL, category TEXT NOT NULL,"
            " message TEXT NOT NULL, created_at TEXT NOT NULL, reviewed_by INTEGER, reviewed_at TEXT,"
            " UNIQUE(match_id, player_id, category)"
            ")"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS player_reliability_events ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT NOT NULL, guild_id INTEGER NOT NULL,"
            " player_id INTEGER NOT NULL, event_type TEXT NOT NULL, actor_id INTEGER,"
            " reason TEXT NOT NULL, created_at TEXT NOT NULL,"
            " UNIQUE(match_id, player_id, event_type)"
            ")"
        )
        self._conn.commit()

    def series_archive(self):
        return SeriesArchive(self._conn)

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

    def _get_panel(self, channel_id: int) -> tuple[int, int, int] | None:
        row = self._conn.execute(
            "SELECT guild_id, channel_id, message_id FROM queue_config WHERE channel_id = ?",
            (channel_id,),
        ).fetchone()
        return row  # (guild_id, channel_id, message_id) or None

    def _all_panels(self) -> list[tuple[int, int, int]]:
        return self._conn.execute("SELECT guild_id, channel_id, message_id FROM queue_config").fetchall()

    def save_queue_roster(self, channel_id: int, players: list[QueuedPlayer]) -> None:
        payload = self._queue_roster_payload(players)
        self._conn.execute(
            "INSERT INTO queue_roster (channel_id, players) VALUES (?, ?) "
            "ON CONFLICT(channel_id) DO UPDATE SET players = excluded.players",
            (channel_id, json.dumps(payload)),
        )
        self._conn.commit()

    @staticmethod
    def _queue_roster_payload(players: list[QueuedPlayer]) -> list[dict]:
        return [{
            "user_id": player.user_id,
            "display_name": player.display_name[:100],
            "rank": player.rank.value,
            "scrim_mmr": player.scrim_mmr,
            "joined_at": player.joined_at.isoformat(),
            "party_id": player.party_id,
        } for player in players]

    def save_staff_queue_change(
        self,
        channel_id: int,
        players: list[QueuedPlayer],
        *,
        guild_id: int,
        actor_id: int,
        action: str,
        reason: str,
    ) -> None:
        """Persist a staff queue edit and its audit row in one SQLite transaction."""
        reason = reason.strip()
        if not action or not reason or len(reason) > 500:
            raise ValueError("An action and reason of 1–500 characters are required")
        payload = self._queue_roster_payload(players)
        try:
            with self._conn:
                self._conn.execute(
                    "INSERT INTO queue_roster (channel_id, players) VALUES (?, ?) "
                    "ON CONFLICT(channel_id) DO UPDATE SET players = excluded.players",
                    (channel_id, json.dumps(payload)),
                )
                self._conn.execute(
                    "INSERT INTO match_moderation_audit "
                    "(match_id, guild_id, actor_id, action, reason, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (f"queue-{channel_id}", guild_id, actor_id, action, reason, datetime.now(UTC).isoformat()),
                )
        except sqlite3.Error:
            self._conn.rollback()
            raise

    def persisted_queue_rosters(self) -> dict[int, list[QueuedPlayer]]:
        result = {}
        for channel_id, raw in self._conn.execute("SELECT channel_id, players FROM queue_roster").fetchall():
            players = []
            for row in json.loads(raw):
                players.append(QueuedPlayer(
                    user_id=int(row["user_id"]),
                    display_name=str(row["display_name"]),
                    rank=Rank.D if row["rank"] == "E" else Rank(row["rank"]),
                    scrim_mmr=row.get("scrim_mmr"),
                    joined_at=datetime.fromisoformat(row["joined_at"]),
                    party_id=row.get("party_id"),
                ))
            result[int(channel_id)] = players
        return result

    def forget_deleted_queue(self, channel_id: int) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM queue_config WHERE channel_id = ?", (channel_id,))
            self._conn.execute("DELETE FROM queue_roster WHERE channel_id = ?", (channel_id,))

    def clear_queue_roster(self, channel_id: int) -> None:
        self._conn.execute("DELETE FROM queue_roster WHERE channel_id = ?", (channel_id,))
        self._conn.commit()

    def begin_active_match(self, guild_id: int, match_id: str, lobby_channel_id: int, player_ids: list[int]) -> None:
        """Journal a match before creating Discord channels so restart cleanup can find it."""
        self._conn.execute(
            "INSERT INTO active_match_recovery "
            "(match_id, guild_id, lobby_channel_id, player_ids, channel_ids, terminal) "
            "VALUES (?, ?, ?, ?, '[]', 0)",
            (match_id, guild_id, lobby_channel_id, json.dumps(player_ids)),
        )
        self._conn.commit()

    def track_match_channel(self, match_id: str, channel_id: int) -> None:
        row = self._conn.execute(
            "SELECT channel_ids FROM active_match_recovery WHERE match_id = ?", (match_id,)
        ).fetchone()
        if row is None:
            raise sqlite3.IntegrityError(f"Missing recovery journal for match {match_id}")
        ids = list(dict.fromkeys([*json.loads(row[0]), int(channel_id)]))
        self._conn.execute(
            "UPDATE active_match_recovery SET channel_ids = ? WHERE match_id = ?",
            (json.dumps(ids), match_id),
        )
        self._conn.commit()

    def finish_active_match(self, match_id: str) -> None:
        """Mark a result/cancellation durable before best-effort Discord channel cleanup."""
        self._conn.execute(
            "UPDATE active_match_recovery SET terminal = 1 WHERE match_id = ?", (match_id,)
        )
        self._conn.commit()

    def clear_active_match(self, match_id: str) -> None:
        self._conn.execute("DELETE FROM active_match_recovery WHERE match_id = ?", (match_id,))
        self._conn.commit()

    def interrupted_matches(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT match_id, guild_id, lobby_channel_id, player_ids, channel_ids, terminal "
            "FROM active_match_recovery ORDER BY rowid"
        ).fetchall()
        return [
            {"match_id": mid, "guild_id": gid, "lobby_channel_id": lobby, "player_ids": json.loads(players),
             "channel_ids": json.loads(channels), "terminal": bool(terminal)}
            for mid, gid, lobby, players, channels, terminal in rows
        ]

    def record_moderation_action(self, match_id: str, guild_id: int, actor_id: int, action: str, reason: str) -> None:
        reason = reason.strip()
        if not match_id or not action or not reason or len(reason) > 500:
            raise ValueError("A match ID, action, and reason of 1–500 characters are required")
        self._conn.execute(
            "INSERT INTO match_moderation_audit (match_id, guild_id, actor_id, action, reason, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (match_id, guild_id, actor_id, action, reason, datetime.now(UTC).isoformat()),
        )
        self._conn.commit()

    def moderation_actions(self, match_id: str, guild_id: int) -> list[dict]:
        rows = self._conn.execute(
            "SELECT actor_id, action, reason, created_at FROM match_moderation_audit "
            "WHERE match_id = ? AND guild_id = ? ORDER BY id DESC LIMIT 20",
            (match_id, guild_id),
        ).fetchall()
        return [
            {"actor_id": actor, "action": action, "reason": reason, "created_at": created_at}
            for actor, action, reason, created_at in reversed(rows)
        ]

    def submit_match_feedback(
        self, match_id: str, guild_id: int, player_id: int, category: str, message: str
    ) -> int | None:
        """Save one private report per player/category/match; return None for duplicates."""
        if category not in {"feedback", "issue"} or not 10 <= len(message.strip()) <= 1000:
            raise ValueError("Feedback category or message length is invalid")
        try:
            cursor = self._conn.execute(
                "INSERT INTO match_feedback "
                "(match_id, guild_id, player_id, category, message, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (match_id, guild_id, player_id, category, message.strip(), datetime.now(UTC).isoformat()),
            )
            self._conn.commit()
            return int(cursor.lastrowid)
        except sqlite3.IntegrityError:
            self._conn.rollback()
            return None

    def match_feedback_reports(
        self, guild_id: int, *, unreviewed_only: bool = True, limit: int = 10
    ) -> list[dict]:
        where = "guild_id = ?" + (" AND reviewed_at IS NULL" if unreviewed_only else "")
        rows = self._conn.execute(
            "SELECT id, match_id, player_id, category, message, created_at, reviewed_by, reviewed_at "
            f"FROM match_feedback WHERE {where} ORDER BY id DESC LIMIT ?",
            (guild_id, max(1, min(int(limit), 100))),
        ).fetchall()
        return [
            {"id": row[0], "match_id": row[1], "player_id": row[2], "category": row[3],
             "message": row[4], "created_at": row[5], "reviewed_by": row[6], "reviewed_at": row[7]}
            for row in rows
        ]

    def unreviewed_feedback_count(self, guild_id: int) -> int:
        return int(self._conn.execute(
            "SELECT COUNT(*) FROM match_feedback WHERE guild_id = ? AND reviewed_at IS NULL", (guild_id,)
        ).fetchone()[0])

    def review_match_feedback(self, report_id: int, guild_id: int, actor_id: int) -> bool:
        """Mark a report reviewed and record the action atomically in the audit table."""
        report = self._conn.execute(
            "SELECT match_id FROM match_feedback WHERE id = ? AND guild_id = ? AND reviewed_at IS NULL",
            (report_id, guild_id),
        ).fetchone()
        if report is None:
            return False
        now = datetime.now(UTC).isoformat()
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE match_feedback SET reviewed_by = ?, reviewed_at = ? "
                "WHERE id = ? AND guild_id = ? AND reviewed_at IS NULL",
                (actor_id, now, report_id, guild_id),
            )
            if cursor.rowcount != 1:
                return False
            self._conn.execute(
                "INSERT INTO match_moderation_audit "
                "(match_id, guild_id, actor_id, action, reason, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (report[0], guild_id, actor_id, "feedback_reviewed", f"Feedback report #{report_id} reviewed", now),
            )
            return True

    def record_reliability_event(
        self,
        match_id: str,
        guild_id: int,
        player_id: int,
        event_type: str,
        reason: str,
        *,
        actor_id: int | None = None,
    ) -> bool:
        if event_type not in {"missed_lobby", "declined_match"}:
            raise ValueError("Unsupported reliability event")
        try:
            self._conn.execute(
                "INSERT INTO player_reliability_events "
                "(match_id, guild_id, player_id, event_type, actor_id, reason, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (match_id, guild_id, player_id, event_type, actor_id, reason[:300], datetime.now(UTC).isoformat()),
            )
            self._conn.commit()
            return True
        except sqlite3.IntegrityError:
            self._conn.rollback()
            return False

    def reliability_summary(self, guild_id: int, player_id: int) -> dict:
        rows = self._conn.execute(
            "SELECT event_type, COUNT(*) FROM player_reliability_events "
            "WHERE guild_id = ? AND player_id = ? GROUP BY event_type",
            (guild_id, player_id),
        ).fetchall()
        events = self._conn.execute(
            "SELECT match_id, event_type, actor_id, reason, created_at FROM player_reliability_events "
            "WHERE guild_id = ? AND player_id = ? ORDER BY id DESC LIMIT 10",
            (guild_id, player_id),
        ).fetchall()
        counts = {"missed_lobby": 0, "declined_match": 0}
        counts.update({event_type: int(count) for event_type, count in rows})
        return {
            **counts,
            "events": [
                {"match_id": match_id, "event_type": event_type, "actor_id": actor_id,
                 "reason": reason, "created_at": created_at}
                for match_id, event_type, actor_id, reason, created_at in events
            ],
        }

    def reliability_event_counts(self, guild_id: int) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT event_type, COUNT(*) FROM player_reliability_events WHERE guild_id = ? GROUP BY event_type",
            (guild_id,),
        ).fetchall()
        counts = {"missed_lobby": 0, "declined_match": 0}
        counts.update({event_type: int(count) for event_type, count in rows})
        return counts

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

    async def refresh_panel(
        self, channel_id: int, *, repost: bool = False, after_message_id: int | None = None
    ) -> bool:
        channel = self.cog.bot.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel) or channel.guild is None:
            return False
        async with self._panel_locks[channel_id]:
            if not self.cog.guild_store.is_scrim_channel(channel.guild.id, channel_id):
                return False
            try:
                return await self._update_panel(channel, repost, after_message_id)
            except (discord.HTTPException, sqlite3.Error):
                logger.exception("Queue panel refresh failed in %s", channel_id)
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
                    logger.exception("Could not clean up previous panels in %s", channel.id)
        return True

    async def _update_panel(
        self, channel: discord.TextChannel, repost: bool, after_message_id: int | None = None
    ) -> bool:
        channel_id = channel.id
        row = self._get_panel(channel_id)
        if after_message_id is not None:
            # Check under the panel lock so our own send event and older events cannot repost it.
            if not row or row[2] >= after_message_id:
                return False
            repost = True
        elif row and channel.last_message_id and channel.last_message_id > row[2]:
            # Also catch up after a restart or a missed gateway event.
            repost = True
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
            channel, channel_id, embed=embed, view=view
        )
        if msg is None:
            return False
        try:
            self._save_panel(channel.guild.id, channel_id, msg.id)
        except sqlite3.Error:
            self._conn.rollback()
            logger.exception("Failed to save queue panel in %s", channel_id)
            await msg.delete()
            return False
        if old:
            try:
                await old.delete()
            except discord.NotFound:
                pass
            except discord.HTTPException:
                logger.exception("Could not remove old queue panel %s", old.id)
        return True

    def _build_embed(self, channel_id: int, queue_size: int, players: list, active_matches: int = 0) -> discord.Embed:
        return build_queue_embed(channel_id, queue_size, players, active_matches)
