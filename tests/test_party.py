import unittest
from models.channel_manager import ChannelQueueManager
from models.queue import QueuedPlayer
from models.match import ActiveMatch, MatchState
from models.ranks import Rank
from services.team_formation import apply_balanced_teams, randomize_teams, fill_remaining_slots
from views.match_views import TeamVoteView
from unittest.mock import Mock


class Parties(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.q = ChannelQueueManager()
        self.ps = [QueuedPlayer(i, str(i), Rank.A) for i in range(6)]

    def test_atomic_join_and_leave(self):
        q, ps = self.q, self.ps
        q.join(2, ps[1])
        self.assertTrue(q.join_party(1, ps[:2]))
        self.assertFalse(q.get_queue(1))
        q.leave_any(1)
        self.assertIsNone(q.join_party(1, ps[:2]))
        q.leave_any(0)
        self.assertIsNone(q.user_queued_channel(1))
        self.assertFalse(q.get_queue(1))

    async def test_splits(self):
        q, ps = self.q, self.ps
        for i in (0, 2):
            self.assertIsNone(q.join_party(1, ps[i:i+2]))
        self.assertTrue(q.join_party(1, ps[4:]))
        for i in (4, 5):
            q.join(1, QueuedPlayer(i, str(i), Rank.A))
        m = ActiveMatch("id", 1, q.pop_match(1), state=MatchState.TEAM_SELECT)
        cog = Mock()
        cog.channels.get_match.return_value = m
        self.assertEqual(len(TeamVoteView(cog, "id").children), 2)
        for method in (apply_balanced_teams, randomize_teams, fill_remaining_slots):
            method(m)
            self.assertEqual(len(m.team_orange), 3)
            for i in (0, 2):
                self.assertEqual(ps[i] in m.team_orange, ps[i+1] in m.team_orange)

    async def test_only_invited_players_can_accept(self):
        from views.party import PartyInvite
        from unittest.mock import AsyncMock
        cog = Mock()
        invite = PartyInvite(cog, [Mock(id=i) for i in (1, 2, 3)])
        interaction = Mock()
        interaction.response = AsyncMock()
        interaction.user.id = 4
        self.assertFalse(await invite.interaction_check(interaction))
        interaction.user.id = 2
        self.assertTrue(await invite.interaction_check(interaction))
        await invite.accept.callback(interaction)
        cog.channels.join_party.assert_not_called()
        self.assertEqual(invite.accepted, {1, 2})
