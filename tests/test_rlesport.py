import asyncio
import json
import os
import sqlite3
import unittest
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock, patch

from models.match_history import MatchHistoryStore, MatchResult
from models.player_store import PlayerStore
from models.series_archive import SeriesArchive
from services.rlesport import deliver_one, start_uploader, upload_loop, notify_staff, URL
from scripts.export_verified_links import verified_links

LINK = "https://rocketleague.tracker.network/rocket-league/profile/epic/Test/overview"
UID = 987654321987654321


def series(mid):
    return MatchResult(str(mid), 100, 11, "orange", 0, 0,
                       players=[{"user_id": UID, "discord_name": "Display Name", "pre_profile": {"private": True}, "won": True}],
                       orange_team=[UID], blue_team=[2], season="Season-1")


class ArchiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"RLESPORT_LIVE_SOURCES": "100:11", "RLESPORT_ENABLED": "0"}))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "history.json"
        self.players = PlayerStore(self.root / "players.json")
        self.open_archive()

    def open_archive(self):
        self.db = sqlite3.connect(self.root / "queue_manager.db")
        self.addCleanup(self.db.close)
        self.archive = SeriesArchive(self.db)
        self.players.series_archive = self.archive
        self.history = MatchHistoryStore(self.path)
        self.history.attach_archive(self.archive)

    def test_migration_buffer_queries_and_restart(self):
        self.path.write_text(json.dumps([asdict(series(i)) for i in range(14)]))
        self.open_archive()
        self.assertTrue(self.archive.oldest()["test"])
        for i in range(14, 55):
            self.history.add_result(series(i))
        self.db.close()
        self.open_archive()
        self.assertEqual(len(json.loads(self.path.read_text())), 10)
        self.assertEqual(len(self.history.recent_results(100)), 55)
        self.assertTrue(self.history.has_later_player_results("0"))
        self.assertIsNotNone(self.history.get_result("0"))
        self.assertEqual(len(self.history.player_results(UID, 100)), 55)
        self.assertEqual(self.db.execute("SELECT count(*) FROM rlesport_outbox").fetchone()[0], 55)

    def test_transaction_rolls_back_and_cache_failure_does_not(self):
        with patch.object(self.archive, "_queue", side_effect=sqlite3.OperationalError), self.assertRaises(OSError):
            self.history.add_result(series("failed"))
        self.assertFalse(self.archive.contains("failed"))
        with patch.object(self.history, "_save", side_effect=OSError), self.assertLogs(level="ERROR"):
            self.history.add_result(series("saved"))
        self.open_archive()
        self.assertEqual(self.archive.oldest()["match_id"], "saved")
        self.assertEqual(self.history.recent_results()[0]["match_id"], "saved")

    def test_safe_payload_and_test_sources(self):
        self.history.add_result(series(1))
        event = self.archive.oldest()
        self.assertFalse(event["test"])
        self.assertEqual(event["players"][0]["discord_id"], str(UID))
        self.assertEqual(event["orange_team"], [str(UID)])
        self.assertEqual(event["guild_id"], "100")
        self.assertEqual(event["channel_id"], "11")
        self.assertNotIn("pre_profile", json.dumps(event))
        self.assertIsNone(event["score"])
        self.assertIsNone(event["game_winners"])
        for gid, cid in [(101, 11), (100, 12)]:
            self.archive.acknowledge(self.archive.oldest()["event_id"])
            row = series(f"{gid}-{cid}")
            row.guild_id, row.channel_id = gid, cid
            self.history.add_result(row)
            self.assertTrue(self.archive.oldest()["test"])

    async def test_ack_fifo_replay_and_correction(self):
        self.history.add_result(series(1))
        first = self.archive.oldest()
        with patch.dict(os.environ, {"RLESPORT_LIVE_SOURCES": ""}):
            self.history.remove_result("1")
        session = MagicMock()
        response = session.post.return_value.__aenter__.return_value
        response.read = AsyncMock(return_value=b"OK")
        for status, body in [(500, b"OK"), (302, b"OK"), (200, b"error")]:
            response.status, response.read.return_value = status, body
            self.assertFalse(await deliver_one(self.archive, session, "dummy"))
            self.assertEqual(self.archive.oldest(), first)
        self.db.close()
        self.open_archive()
        self.assertEqual(first, self.archive.oldest())
        response.read.return_value = b"OK"
        self.assertTrue(await deliver_one(self.archive, session, "dummy"))
        session.post.assert_called_with(URL, json=first, allow_redirects=False,
                                        headers={"Authorization": "Bearer dummy"})
        correction = self.archive.oldest()
        self.assertTrue(correction["reverted"])
        self.assertFalse(correction["test"])
        self.assertEqual(first["match_id"], correction["match_id"])
        self.assertNotEqual(first["event_id"], correction["event_id"])
        self.assertTrue(await deliver_one(self.archive, session, "dummy"))
        self.assertIsNone(self.archive.oldest())
        self.assertIsNone(self.history.get_result("1"))
        self.assertTrue(self.archive.contains("1"))
        self.assertIsNone(start_uploader(self.archive))

    async def test_bad_request_retained_with_durable_staff_alert(self):
        self.history.add_result(series(1))
        self.history.add_result(series(2))
        session = MagicMock()
        response = session.post.return_value.__aenter__.return_value
        response.status = 400
        response.read = AsyncMock(return_value=b"bad field @everyone private-key")
        await deliver_one(self.archive, session, "private-key")
        self.open_archive()
        self.assertEqual(self.archive.oldest()["match_id"], "2")
        response.status = 200
        response.read.return_value = b"OK"
        await deliver_one(self.archive, session, "private-key")
        self.assertIsNone(self.archive.oldest())
        self.assertIsNotNone(self.history.get_result("1"))
        cog = MagicMock()
        cog.guild_store.tracker_channels.return_value = (9, 10)
        channel = cog.bot.get_guild.return_value.get_channel.return_value
        channel.id = 10
        channel.send = AsyncMock()
        cog._review_channel_ready.return_value = False
        await notify_staff(self.archive, cog)
        channel.send.assert_not_awaited()
        cog._review_channel_ready.return_value = True
        await notify_staff(self.archive, cog)
        await notify_staff(self.archive, cog)
        channel.send.assert_awaited_once()
        alert = channel.send.await_args.kwargs["content"]
        self.assertIn("bad field", alert)
        self.assertNotIn("private-key", alert)
        self.assertNotIn("@everyone", alert)
        self.assertEqual(self.db.execute("SELECT count(*) FROM rlesport_outbox WHERE staged LIKE 'rejected:%'").fetchone()[0], 1)

    async def test_legacy_names_and_no_fabricated_live_player(self):
        old = series(1)
        del old.players[0]["discord_name"]
        self.history.add_result(old)
        session = MagicMock()
        await deliver_one(self.archive, session, "key")
        session.post.assert_not_called()
        self.assertEqual(len(list(self.archive.pending_alerts())), 1)
        self.history.add_result(series(2))
        response = session.post.return_value.__aenter__.return_value
        response.status = 201
        response.read = AsyncMock(return_value=b"OK")
        self.assertFalse(await deliver_one(self.archive, session, "key"))
        self.assertEqual(self.archive.oldest()["match_id"], "2")

    def test_offline_export_only_current_verified_in_guild(self):
        profile = {"tracker_verified_by": 4, "tracker_url": LINK, "rl_name": "Example",
                   "tracker_approved_at": {"100": 55}, "private": 123}
        data = {"1": profile, "2": dict(profile, pending_tracker_url=LINK),
                "3": dict(profile, tracker_approved_at={"100": 55, "200": 60}), "_meta": {}}
        links = list(verified_links(data, 100))
        self.assertEqual([p["discord_id"] for p in links], ["1"])
        self.assertTrue(links[0]["test"])
        self.assertNotIn("private", links[0])
        self.assertEqual(links, list(verified_links(data, 100)))

    async def test_network_outage_retries_the_same_event(self):
        self.history.add_result(series(1))
        self.history.add_result(series(2))
        session = MagicMock()
        ok = MagicMock()
        ok.__aenter__.return_value.status = 200
        ok.__aenter__.return_value.read = AsyncMock(return_value=b"OK")
        session.post.side_effect = [asyncio.TimeoutError(), OSError(), ok]
        with patch("services.rlesport.aiohttp.ClientSession") as client, patch(
                "services.rlesport.asyncio.sleep", new_callable=AsyncMock) as sleep:
            client.return_value.__aenter__.return_value = session
            sleep.side_effect = [None, None, asyncio.CancelledError()]
            with self.assertRaises(asyncio.CancelledError), self.assertLogs(level="WARNING"):
                await upload_loop(self.archive, "dummy")
        self.assertEqual([c.args[0] for c in sleep.await_args_list], [2, 4, 0])
        self.assertEqual(len({c.kwargs["json"]["event_id"] for c in session.post.call_args_list}), 1)
        self.assertEqual(self.archive.oldest()["match_id"], "2")

    def test_link_recovery_on_both_sides_of_player_save(self):
        self.players.submit_tracker(UID, LINK, guild_id=100, source_id=11)
        with patch.object(self.players, "_save", side_effect=OSError), self.assertRaises(OSError):
            self.players.verify_tracker(UID, LINK, "Test", 1600, 7, guild_id=100)
        self.assertIsNone(self.archive.oldest())
        with patch.object(self.archive, "resolve_link", side_effect=sqlite3.Error), self.assertLogs(level="ERROR"):
            self.players.verify_tracker(UID, LINK, "Test", 1600, 7, guild_id=100)
        self.assertIsNone(self.archive.oldest())
        self.open_archive()
        self.archive.recover(PlayerStore(self.players.path))
        link = self.archive.oldest()
        self.assertEqual(link["discord_id"], str(UID))
        self.assertEqual(link["tracker_url"], LINK)
        self.assertEqual(link["rl_name"], "Test")
        self.assertFalse(link["test"])
        self.assertNotIn("mmr", json.dumps(link))

    def test_pending_revert_is_completed_once(self):
        self.history.add_result(series("abc"))
        self.archive.acknowledge(self.archive.oldest()["event_id"])
        self.archive.stage_revert("abc", {UID: self.players.snapshot(UID)})
        self.open_archive()
        self.archive.recover(self.players)
        self.archive.recover(self.players)
        self.assertIsNone(self.history.get_result("abc"))
        self.assertTrue(self.archive.oldest()["reverted"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM rlesport_outbox").fetchone()[0], 1)
