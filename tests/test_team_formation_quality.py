import unittest

from models.matchmaker import balance_teams, valid_splits
from models.queue import QueuedPlayer
from models.ranks import Rank


class TeamFormationQualityTests(unittest.TestCase):
    def test_balanced_mode_chooses_smallest_party_valid_mmr_gap(self):
        players = [
            QueuedPlayer(1, "p1", Rank.C, 900, party_id=10),
            QueuedPlayer(2, "p2", Rank.C, 1100, party_id=10),
            QueuedPlayer(3, "p3", Rank.C, 1000),
            QueuedPlayer(4, "p4", Rank.C, 1200),
            QueuedPlayer(5, "p5", Rank.C, 1400),
            QueuedPlayer(6, "p6", Rank.C, 1600),
        ]
        splits = list(valid_splits(players))
        result = balance_teams(players)
        expected_gap = min(split.mmr_diff for split in splits)
        self.assertEqual(result.mmr_diff, expected_gap)
        self.assertEqual(len(result.team_a), 3)
        self.assertEqual(len(result.team_b), 3)
        self.assertEqual(1 in {p.user_id for p in result.team_a}, 2 in {p.user_id for p in result.team_a})


if __name__ == "__main__":
    unittest.main()
