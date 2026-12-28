import unittest

from models.match import ActiveMatch, TeamSide
from models.queue import QueuedPlayer
from models.ranks import Rank
from services.embeds import team_vote_embed, winner_vote_embed
from services.scrim_channels import format_team_list
from services.team_formation import (
    choose_team_side,
    fill_remaining_slots,
    start_choose_teams,
)


class SideTests(unittest.TestCase):
    def setUp(self):
        self.m = ActiveMatch("match", 1, [QueuedPlayer(i, str(i), Rank.A) for i in range(6)])

    def test_vote_totals_and_progress_follow_changed_votes(self):
        self.m.team_votes = {0: "balance", 1: "balance", 2: "choose"}
        card = team_vote_embed(self.m)
        self.assertIn("3/6 voted", card.title)
        self.assertIn("**2 / 4**  `■■□□`", card.fields[0].value)
        self.m.winner_votes = {0: TeamSide.BLUE, 1: TeamSide.ORANGE}
        self.m.winner_votes[1] = TeamSide.BLUE
        result = winner_vote_embed(self.m, 4)
        self.assertIn("2/6 voted", result.title)
        self.assertIn("**Orange**  **0 / 4**", result.description)
        self.assertIn("**Blue**  **2 / 4**", result.description)
        self.assertNotIn("Series score", result.description)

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

    def test_team_locked_summary_displays_average_mmr(self):
        team = [QueuedPlayer(1, "a", Rank.A, scrim_mmr=1000),
                QueuedPlayer(2, "b", Rank.B, scrim_mmr=1200)]
        summary = format_team_list(team, "Orange")
        self.assertIn("Average: 1,100 MMR", summary)
        self.assertNotIn("Total:", summary)
