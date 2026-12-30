import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

from views.replays import MAX_BYTES, ReplayButton, ReplayModal, collect, replay_view


class ReplayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("views.replays.ROOT", self.root))
        self.i = Mock(guild_id=1, channel_id=2, user=Mock(id=3), response=AsyncMock())
        self.cog = self.i.client.scrim_cog
        self.row = {"guild_id": 1, "channel_id": 2, "winner_side": "orange",
                    "players": [{"user_id": 3, "won": True}, {"user_id": 4, "won": False}]}
        self.cog.match_history.get_result.return_value = self.row
        self.cog.guild_store.is_scrim_channel.return_value = True

    def file(self, data=b"x"):
        raw = b"TAGame.Replay_Soccar_TA" + data
        return Mock(filename="../../game.REPLAY", size=len(raw), read=AsyncMock(return_value=raw))

    async def test_modal_and_persistent_button(self):
        view = replay_view("abc123")
        self.assertTrue(view.is_persistent())
        button = await ReplayButton.from_custom_id(self.i, None, {"mid": "abc123"})
        await button.callback(self.i)
        modal = self.i.response.send_modal.await_args.args[0]
        self.assertIsInstance(modal, ReplayModal)
        self.assertEqual(modal.mid, "abc123")
        self.assertEqual(modal.files.max_values, 5)
        self.assertTrue(modal.to_components())

    async def test_participants_and_duplicate_files(self):
        msg = await collect(self.i, "abc", [self.file(), self.file()])
        self.assertIn("Saved 1", msg)
        self.i.user.id = 4
        self.assertIn("already saved", await collect(self.i, "abc", [self.file()]))
        self.assertIn("Saved 1", await collect(self.i, "abc", [self.file(b"2")]))
        paths = list((self.root / "1/abc").glob("*.replay"))
        self.assertEqual(len(paths), 2)
        self.assertEqual({p.name.split("-")[0] for p in paths}, {"3", "4"})
        self.assertEqual({p.read_bytes() for p in paths}, {b"TAGame.Replay_Soccar_TAx", b"TAGame.Replay_Soccar_TA2"})

    async def test_wrong_user_channel_guild_or_reverted(self):
        file = self.file()
        for uid, cid, gid in [(99, 2, 1), (3, 99, 1), (3, 2, 99)]:
            self.i.user.id, self.i.channel_id, self.i.guild_id = uid, cid, gid
            await collect(self.i, "abc", [file])
        self.i.guild_id = 1
        self.cog.match_history.get_result.return_value = None
        await collect(self.i, "abc", [file])
        file.read.assert_not_awaited()

    async def test_reverted_during_download(self):
        self.cog.match_history.get_result.side_effect = [self.row, None]
        self.assertIn("cancelled", await collect(self.i, "abc", [self.file()]))
        self.assertFalse(list(self.root.rglob("*.replay")))

    async def test_limits_invalid_and_concurrent(self):
        big = self.file()
        big.size = MAX_BYTES + 1
        await collect(self.i, "abc", [big])
        big.read.assert_not_awaited()
        bad = self.file()
        bad.read.return_value = b"not a replay"
        await collect(self.i, "abc", [self.file(), bad])
        self.assertFalse(list(self.root.rglob("*.replay")))
        files = [self.file(bytes([n])) for n in range(5)]
        messages = await asyncio.gather(collect(self.i, "abc", files), collect(self.i, "abc", files))
        self.assertTrue(any("already" in m or "Someone" in m for m in messages))
        self.assertIn("filled", await collect(self.i, "abc", [self.file()]))
        self.assertEqual(len(list(self.root.rglob("*.replay"))), 5)

class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import hashlib
        import sqlite3
        from models.series_archive import SeriesArchive
        from services.replay_delivery import deliver_replay
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.folder = self.root / "1" / "abc"
        self.folder.mkdir(parents=True)
        self.data = b"TAGame.Replay_Soccar_TA"
        self.digest = hashlib.sha256(self.data).hexdigest()
        self.path = self.folder / f"3-{self.digest}.replay"
        self.path.write_bytes(self.data)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.archive = SeriesArchive(self.db)
        self.archive.migrate([dict(match_id="abc", guild_id=1, channel_id=2,
                                   winner_side="orange", players=[dict(user_id=3)])])
        self.session = Mock()
        self.response = AsyncMock(status=200)
        self.response.read.return_value = b"OK"
        self.session.post.return_value = AsyncMock()
        self.session.post.return_value.__aenter__.return_value = self.response
        self.cog = Mock()
        self.send = lambda: deliver_replay(self.path, self.archive, self.session, "dummy", self.cog)

    async def test_exact_request_and_receipt(self):
        from services.replay_delivery import URL
        self.assertTrue(await self.send())
        self.session.post.assert_called_once_with(URL, data=self.data, allow_redirects=False, headers={
            "Authorization": "Bearer dummy", "Content-Type": "application/octet-stream",
            "Content-Length": str(len(self.data)), "X-Match-Id": "abc", "X-Guild-Id": "1",
            "X-Uploader-Id": "3", "X-Sha256": self.digest, "X-Test": "true"})
        self.assertFalse(self.path.exists())
        self.assertTrue(self.path.with_suffix(".sent").exists())

    async def test_unconfirmed_and_live_flag(self):
        self.db.execute("UPDATE series_archive SET test=0")
        for status in (409, 500, 302, 200):
            self.response.status = status
            self.response.read.return_value = b"not OK"
            await self.send()
            self.assertEqual(self.path.read_bytes(), self.data)
            self.assertEqual(self.session.post.call_args.kwargs["headers"]["X-Test"], "false")

    async def test_rejected_then_alert_after_restart(self):
        from services.replay_delivery import deliver_replay
        self.response.status = 400
        self.cog.bot.get_guild.return_value = None
        await self.send()
        pending = self.path.with_suffix(".alert")
        self.assertEqual(pending.read_bytes(), self.data)
        channel = Mock(id=99, send=AsyncMock())
        self.cog.bot.get_guild.return_value = Mock(get_channel=Mock(return_value=channel))
        self.cog.guild_store.tracker_channels.return_value = (0, 99)
        await deliver_replay(pending, self.archive, self.session, "dummy", self.cog)
        channel.send.assert_awaited_once()
        self.session.post.assert_called_once()
        self.assertEqual(self.path.with_suffix(".held").read_bytes(), self.data)

    async def test_revert_blocks_delivery(self):
        self.archive.stage_revert("abc", {})
        await self.send()
        self.archive.revert("abc")
        await self.send()
        self.session.post.assert_not_called()
        self.assertTrue(self.path.exists())
