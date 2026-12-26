import unittest

from models.match import ActiveMatch, TeamSide
from models.queue import QueuedPlayer
from models.ranks import Rank
from services.embeds import team_vote_embed
from services.team_formation import (
    choose_team_side,
    fill_remaining_slots,
    start_choose_teams,
)


class SideTests(unittest.TestCase):
    def setUp(self):
        self.m = ActiveMatch("match", 1, [QueuedPlayer(i, str(i), Rank.A) for i in range(6)])

    def test_majority(self):
        self.m.team_votes = dict.fromkeys(range(3), "choose")
        self.assertIsNone(self.m.get_winning_team_vote())
        self.m.team_votes[3] = "choose"
        self.assertEqual(self.m.get_winning_team_vote(), "choose")
        vote_embed = team_vote_embed(self.m)
        self.assertIn("CHOOSE SIDES", next(field.value for field in vote_embed.fields if field.name == "TEAM FORMATS"))
        self.assertIsNone(vote_embed.author.name)
        self.assertIn("SSA 6 Mans", vote_embed.footer.text)

    def test_capacity_membership_and_timeout(self):
        m = self.m
        start_choose_teams(m)
        self.assertTrue(choose_team_side(m, 7, TeamSide.BLUE))
        for i in range(3):
            self.assertIsNone(choose_team_side(m, i, TeamSide.BLUE))
        self.assertTrue(choose_team_side(m, 0, TeamSide.ORANGE))
        self.assertTrue(choose_team_side(m, 3, TeamSide.BLUE))
        fill_remaining_slots(m)
        self.assertEqual(m.team_blue, m.players[:3])
        self.assertCountEqual(m.team_orange, m.players[3:])
