import unittest
from datetime import UTC, datetime, timedelta

from models.queue import QueuedPlayer
from models.ranks import Rank
from views.queue_panel import build_my_queue_embed, build_queue_embed


class QueueUiTests(unittest.TestCase):
    def test_panel_shows_capacity_rank_mmr_position_and_relative_wait(self):
        joined_at = datetime.now(UTC) - timedelta(minutes=7)
        player = QueuedPlayer(7, "Seven", Rank.C, 1444, joined_at)

        embed = build_queue_embed(10, 6, [player])

        self.assertIn("01/06 PLAYERS QUEUED", embed.description)
        self.assertIn("01", embed.fields[0].value)
        self.assertIn("Rank **C**", embed.fields[0].value)
        self.assertIn("1,444 MMR", embed.fields[0].value)
        self.assertIn(f"<t:{int(joined_at.timestamp())}:R>", embed.fields[0].value)
        self.assertEqual(embed.author.name, "SSA 6 MANS  •  MATCHMAKING")
        self.assertIn("▰", embed.description)

    def test_personal_status_is_private_ready_and_handles_naive_legacy_timestamp(self):
        joined_at = datetime(2026, 12, 26, 20, 0, 0)
        player = QueuedPlayer(7, "Seven", Rank.C, 1444, joined_at)

        embed = build_my_queue_embed(10, 6, [player], 7)

        self.assertIn("#1 of 6", embed.description)
        self.assertIn("Rank **C**", embed.description)
        self.assertIn("1444 MMR", embed.description)
        self.assertIn(f"<t:{int(joined_at.replace(tzinfo=UTC).timestamp())}:R>", embed.description)

    def test_personal_status_explains_when_player_is_not_queued(self):
        embed = build_my_queue_embed(10, 6, [], 7)

        self.assertIn("not in this queue", embed.description)
        self.assertIn("Join Queue", embed.description)
