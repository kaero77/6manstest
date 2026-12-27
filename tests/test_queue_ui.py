import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from models.queue import QueuedPlayer
from models.ranks import Rank
from views.queue_panel import QueuePanelView, build_queue_embed


class QueueUiTests(unittest.TestCase):
    def test_panel_shows_capacity_rank_mmr_position_and_relative_wait(self):
        joined_at = datetime.now(UTC) - timedelta(minutes=7)
        player = QueuedPlayer(7, "Seven", Rank.C, 1444, joined_at)

        embed = build_queue_embed(10, 6, [player])

        self.assertIn("01 / 06", embed.description)
        self.assertIn("01", embed.fields[0].value)
        self.assertIn("·  C  ·", embed.fields[0].value)
        self.assertIn("1,444 MMR", embed.fields[0].value)
        self.assertIn(f"<t:{int(joined_at.timestamp())}:R>", embed.fields[0].value)
        self.assertIn("▰", embed.description)
        self.assertIsNone(embed.author.name)
        self.assertIn("SSA 6 Mans", embed.footer.text)

    def test_queue_panel_has_only_join_and_leave_actions(self):
        view = QueuePanelView(SimpleNamespace(config=SimpleNamespace(bot_channel_id=10)), 10)

        self.assertEqual([button.label for button in view.children], ["Join Queue", "Leave Queue"])
        self.assertEqual(
            [button.custom_id for button in view.children],
            ["scrim:queue:join:10", "scrim:queue:leave:10"],
        )
