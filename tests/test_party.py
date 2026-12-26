import unittest
from unittest.mock import Mock

from models.channel_manager import ChannelQueueManager
from models.match import ActiveMatch, MatchState
from models.queue import QueuedPlayer
from models.ranks import Rank
from services.team_formation import (
    apply_balanced_teams,
    fill_remaining_slots,
    randomize_teams,
)
from views.match_views import TeamVoteView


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
        from unittest.mock import AsyncMock

        from views.party import PartyInvite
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

    async def test_deadline_is_fixed_and_removes_controls(self):
        from unittest.mock import AsyncMock, patch

        from views.party import PartyInvite
        with patch("views.party.time") as clock:
            clock.monotonic.return_value = 10
            invite = PartyInvite(Mock(), [Mock(id=1), Mock(id=2)])
            invite.origin = AsyncMock()
            interaction = Mock()
            interaction.user.id = 2
            interaction.response = AsyncMock()
            clock.monotonic.return_value = 97
            self.assertTrue(await invite.interaction_check(interaction))
            self.assertEqual(invite.timeout, 3)
            clock.monotonic.return_value = 100
            self.assertFalse(await invite.interaction_check(interaction))
            await invite.on_timeout()
            invite.origin.edit_original_response.assert_awaited_once_with(
                content="Party invitation expired.", view=None)

    async def test_last_accept_rechecks_queue_and_closes_invite(self):
        from unittest.mock import AsyncMock

        from views.party import PartyInvite
        cog = Mock()
        cog._opening = set()
        cog.channels = self.q
        cog._make_queued_player.side_effect = self.ps[:2]
        members = [Mock(id=i) for i in range(2)]
        invite = PartyInvite(cog, members)
        interaction = Mock()
        interaction.guild.get_member.side_effect = members
        interaction.channel_id = 10
        interaction.user.id = 1
        interaction.response = AsyncMock()
        self.q.join(11, self.ps[0])
        await invite.accept.callback(interaction)
        self.assertFalse(await invite.interaction_check(interaction))
        self.assertFalse(self.q.get_queue(10))
        self.assertEqual(self.q.user_queued_channel(0), 11)
