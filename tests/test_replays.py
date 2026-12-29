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
