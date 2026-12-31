"""Durable match history and ordered delivery on QueueManager's SQLite connection."""
import json
import os
from uuid import uuid4


def public_source(guild_id, channel_id):
    # Only explicitly reviewed guild/channel pairs can produce live records.
    allowed = os.getenv("RLESPORT_LIVE_SOURCES", "").split(",")
    return bool(guild_id and channel_id and
                f"{guild_id}:{channel_id}" in {pair.strip() for pair in allowed})


def result_event(row, *, legacy=False):
    guild, channel = row["guild_id"], row["channel_id"]
    return {
        "type": "series", "match_id": str(row["match_id"]), "reverted": False,
        "guild_id": str(guild), "channel_id": str(channel),
        "test": legacy or not public_source(guild, channel),
        "season": row.get("season"), "played_at": row.get("played_at"),
        "winner_side": row["winner_side"].lower(), "forced": bool(row.get("forced")),
        "score": None, "game_winners": None,
        "orange_team": list(map(str, row.get("orange_team", []))),
        "blue_team": list(map(str, row.get("blue_team", []))),
        "players": [
            {"discord_id": str(p["user_id"]), "rank": p.get("queue_rank"),
             "discord_name": p.get("discord_name") or None,
             **({"rl_name": p["rl_name"]} if p.get("rl_name") else {}),
             **({"tracker_url": p["tracker_url"]} if p.get("tracker_url") else {}),
             "pre_mmr": p.get("pre_mmr"), "post_mmr": p.get("post_mmr"), "won": p.get("won")}
            for p in row.get("players", [])
        ],
    }


class SeriesArchive:
    def __init__(self, db):
        self.db = db
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS series_archive (
                seq INTEGER PRIMARY KEY, match_id TEXT UNIQUE NOT NULL, record TEXT NOT NULL,
                test INTEGER NOT NULL, reverted INTEGER NOT NULL DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS rlesport_outbox (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT NOT NULL,
                staged TEXT, event_id TEXT NOT NULL UNIQUE)""")
            db.execute("""CREATE TABLE IF NOT EXISTS series_revert_pending (
                match_id TEXT PRIMARY KEY, snapshots TEXT NOT NULL)""")

    def _queue(self, event, staged=None):
        event["event_id"] = uuid4().hex
        self.db.execute("INSERT INTO rlesport_outbox(payload,staged,event_id) VALUES(?,?,?)",
                        (json.dumps(event), staged, event["event_id"]))
        return event["event_id"]

    def _insert(self, row, legacy):
        event = result_event(row, legacy=legacy)
        self.db.execute("INSERT INTO series_archive(match_id,record,test) VALUES(?,?,?)",
                        (row["match_id"], json.dumps(row), event["test"]))
        self._queue(event)

    def migrate(self, rows):
        with self.db:
            for row in rows:
                if not self.contains(row["match_id"]):
                    self._insert(row, True)

    def contains(self, mid):
        return self.db.execute("SELECT 1 FROM series_archive WHERE match_id=?", (mid,)).fetchone() is not None

    def add(self, row):
        with self.db:
            self._insert(row, False)

    def get(self, mid):
        row = self.db.execute("SELECT record FROM series_archive WHERE match_id=? AND reverted=0",
                              (mid,)).fetchone()
        return json.loads(row[0]) if row else None

    def replay_test_flag(self, mid, guild, uploader):
        row = self.db.execute(
            "SELECT record,test FROM series_archive WHERE match_id=? AND reverted=0 "
            "AND NOT EXISTS (SELECT 1 FROM series_revert_pending WHERE match_id=?)",
            (mid, mid)).fetchone()
        if row:
            record = json.loads(row[0])
            if str(record["guild_id"]) == guild and any(
                    str(p["user_id"]) == uploader for p in record.get("players", [])):
                return bool(row[1])
        return None

    def rows(self, *, newest=False, limit=-1):
        order = "DESC" if newest else "ASC"
        cursor = self.db.execute(
            f"SELECT record FROM series_archive WHERE reverted=0 ORDER BY seq {order} LIMIT ?", (limit,))
        return (json.loads(row[0]) for row in cursor)

    def stage_revert(self, mid, snapshots):
        with self.db:
            self.db.execute("INSERT INTO series_revert_pending VALUES(?,?)", (mid, json.dumps(snapshots)))

    def revert(self, mid):
        with self.db:
            row = self.db.execute("SELECT record,test FROM series_archive WHERE match_id=? AND reverted=0",
                                  (mid,)).fetchone()
            if not row:
                raise ValueError("No active series for correction")
            record = json.loads(row[0])
            self.db.execute("UPDATE series_archive SET reverted=1 WHERE match_id=?", (mid,))
            self._queue({"type": "series", "match_id": mid, "reverted": True,
                         "guild_id": str(record["guild_id"]), "test": bool(row[1])})
            self.db.execute("DELETE FROM series_revert_pending WHERE match_id=?", (mid,))

    def stage_link(self, profile, gid, cid):
        with self.db:
            return self._queue({
                "type": "player_link", "guild_id": str(gid), "discord_id": str(profile.user_id),
                "tracker_url": profile.tracker_url, "rl_name": profile.rl_name,
                "test": not public_source(gid, cid),
            }, staged="link")

    def resolve_link(self, event_id, saved):
        with self.db:
            if saved:
                self.db.execute("UPDATE rlesport_outbox SET staged=NULL WHERE event_id=?", (event_id,))
            else:
                self.db.execute("DELETE FROM rlesport_outbox WHERE event_id=? AND staged='link'", (event_id,))

    def recover(self, store):
        # Called before Discord accepts commands. Reapplying snapshots is idempotent.
        for mid, raw in self.db.execute("SELECT match_id,snapshots FROM series_revert_pending").fetchall():
            for uid, snapshot in json.loads(raw).items():
                store.restore_snapshot(int(uid), snapshot)
            self.revert(mid)
        for raw, in self.db.execute("SELECT payload FROM rlesport_outbox WHERE staged='link'").fetchall():
            event = json.loads(raw)
            p = store.get(int(event["discord_id"]))
            saved = (not p.pending_tracker_url and p.tracker_url == event["tracker_url"]
                     and p.rl_name == event["rl_name"])
            self.resolve_link(event["event_id"], saved)

    def oldest(self):
        row = self.db.execute(
            "SELECT payload,staged FROM rlesport_outbox WHERE staged IS NULL OR staged='link' "
            "ORDER BY seq LIMIT 1").fetchone()
        return json.loads(row[0]) if row and not row[1] else None

    def reject(self, event_id, reason):
        # Keep the original payload and ID, but remove it from the sendable set.
        with self.db:
            self.db.execute("UPDATE rlesport_outbox SET staged=? WHERE event_id=? AND staged IS NULL",
                            ("alert:" + reason, event_id))

    def pending_alerts(self):
        for payload, status in self.db.execute(
                "SELECT payload,staged FROM rlesport_outbox WHERE staged LIKE 'alert:%' ORDER BY seq"):
            yield json.loads(payload), status.removeprefix("alert:")

    def alerted(self, event_id):
        with self.db:
            self.db.execute("UPDATE rlesport_outbox SET staged='rejected:' || substr(staged,7) "
                            "WHERE event_id=? AND staged LIKE 'alert:%'", (event_id,))

    def acknowledge(self, event_id):
        with self.db:
            self.db.execute("DELETE FROM rlesport_outbox WHERE event_id=? AND staged IS NULL", (event_id,))
