"""Restart tests run the real write path in a disposable child process."""
import asyncio
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from cogs.scrim import ScrimCog
from models.match import ActiveMatch, MatchState, TeamSide
from models.match_history import MatchHistoryStore, MatchResult, PendingResult
from models.player_store import PlayerStore
from models.queue import QueuedPlayer
from models.ranks import Rank


def build(root):
    history = MatchHistoryStore(root / "history.json")
    with patch("cogs.scrim.MatchHistoryStore", return_value=history):
        return ScrimCog(Mock(), Mock(queue_size=6), PlayerStore(root / "players.json"), Mock(), Mock())


def crash(root, phase):
    cog = build(root)
    for uid in range(1, 7):
        cog.store.rank_check(uid, 1800, Rank.A)
    roster = [QueuedPlayer(i, str(i), Rank.A) for i in range(1, 7)]
    match = ActiveMatch("abc123", 10, roster, team_orange=roster[:3], team_blue=roster[3:],
                        state=MatchState.VOTING, text_channel_id=11)
    cog.channels.store_match(match)
    if phase == "players":
        record = cog.store.record_game

        def stop_after_one(*args, **kwargs):
            record(*args, **kwargs)
            os._exit(72)

        cog.store.record_game = stop_after_one
    else:
        cog.match_history.release_result = lambda mid: os._exit(72)
    asyncio.run(cog._finalize_match_winner(Mock(id=100), match, TeamSide.BLUE))


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.i = Mock(guild=Mock(id=100, owner_id=7), user=Mock(id=7), response=AsyncMock(), followup=AsyncMock())
        self.i.guild.get_channel.return_value = None

    async def restart(self, phase):
        proc = await asyncio.to_thread(subprocess.run, [sys.executable, "-c", ("import sys; sys.path.insert(0, 'tests'); "
                               "from test_recovery import crash, Path; crash(Path(sys.argv[1]), sys.argv[2])"), str(self.root), phase],
                              cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 72, proc.stderr.decode(errors="replace"))
        with self.assertLogs(level="WARNING"):
            self.cog = build(self.root)
        self.assertFalse(self.cog.channels.join(10, QueuedPlayer(2, "two", Rank.A))[0])
        self.assertIsNotNone(self.cog.channels.join_party(10, [
            QueuedPlayer(1, "one", Rank.A), QueuedPlayer(8, "eight", Rank.A)]))
        self.assertTrue(self.cog.channels.join(10, QueuedPlayer(8, "eight", Rank.A))[0])

    async def resolve(self, decision=None, mid="abc123"):
        action = Mock(value=decision) if decision else None
        await self.cog.recover_result.callback(self.cog, self.i, mid, action)

    async def test_partial_write_void_and_retry(self):
        await self.restart("players")
        self.assertEqual(self.cog.store.get(4).career_games, 1)
        await self.resolve("keep")
        self.assertTrue(self.cog.channels.result_locks)
        with patch.object(self.cog.store, "restore_snapshot", side_effect=OSError("busy")), self.assertLogs(level="ERROR"):
            await self.resolve("void")
        with self.assertLogs(level="WARNING"):
            self.cog = build(self.root)
        await self.resolve("void")
        await self.resolve("void")
        clean = build(self.root)
        self.assertFalse(clean.channels.result_locks)
        self.assertFalse(clean.match_history.recent_results())
        for uid in range(1, 7):
            self.assertEqual(clean.store.get(uid).career_games, 0)
            self.assertEqual(clean.store.get(uid).effective_mmr, 1800)

    async def test_committed_write_kept_once(self):
        await self.restart("history")
        await self.resolve("void")
        self.assertTrue(self.cog.channels.result_locks)
        await self.resolve(mid=None)
        self.assertIn("abc123", self.i.followup.send.await_args.args[0])
        await asyncio.gather(self.resolve("keep"), self.resolve("keep"))
        clean = build(self.root)
        self.assertFalse(clean.channels.result_locks)
        self.assertEqual(len(clean.match_history.recent_results()), 1)
        for uid in range(1, 7):
            self.assertEqual(clean.store.get(uid).career_games, 1)
            self.assertEqual(clean.store.get(uid).effective_mmr, 1790 if uid <= 3 else 1810)

    async def test_foreign_server_and_non_admin_cannot_release(self):
        await self.restart("players")
        self.i.guild.id = 200
        await self.resolve("void")
        self.i.guild.id = 100
        self.i.user.id = 55
        await self.resolve("void")
        self.assertTrue(self.cog.channels.result_locks)
        self.assertEqual(self.cog.store.get(4).career_games, 1)

    def test_invalid_journal_does_not_silently_unlock(self):
        history = MatchHistoryStore(self.root / "history.json")
        history.journal_path.write_text("{", encoding="utf-8")
        with self.assertRaises(ValueError):
            build(self.root)

    def test_other_results_cannot_age_out_pending_history(self):
        history = MatchHistoryStore(self.root / "history.json")
        snapshots = {uid: {"scrim_mmr": 1000} for uid in (1, 2)}
        entry = PendingResult("a", 100, 10, "blue", snapshots, [])
        history.begin_result(entry)
        with self.assertRaises(ValueError):
            history.begin_result(entry)
        with patch("models.match_history.MAX_HISTORY", 2):
            for mid in ("a", "b", "c", "d"):
                history.add_result(MatchResult(mid, 100, 10, "blue", 0, 0))
        self.assertIsNotNone(MatchHistoryStore(history.path).get_result("a"))
