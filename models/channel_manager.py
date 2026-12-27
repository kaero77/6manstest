from datetime import UTC, datetime, timedelta

from models.match import ActiveMatch, MatchState
from models.matchmaker import party_fits
from models.queue import QueuedPlayer, ScrimQueue

_ACTIVE_STATES = {
    MatchState.LOBBY_WAIT,
    MatchState.TEAM_SELECT,
    MatchState.DRAFTING,
    MatchState.CHOOSING,
    MatchState.ACTIVE,
    MatchState.VOTING,
    MatchState.DISPUTED,
    MatchState.SAVE_FAILED,
    MatchState.FINALIZING,
}


class ChannelQueueManager:
    """Manages independent queues per channel. A player can only be in one queue at a time."""

    def __init__(self, max_size: int = 6) -> None:
        self.max_size = max_size
        self.result_locks: set[int] = set()
        self._queues: dict[int, ScrimQueue] = {}
        self._user_channel: dict[int, int] = {}
        self._active_matches: dict[str, ActiveMatch] = {}
        self._channel_matches: dict[int, list[str]] = {}

    def get_queue(self, channel_id: int) -> ScrimQueue:
        if channel_id not in self._queues:
            self._queues[channel_id] = ScrimQueue(max_size=self.max_size)
        return self._queues[channel_id]

    def inactive_queue_players(
        self,
        *,
        now: datetime | None = None,
        inactive_for: timedelta = timedelta(hours=1),
    ) -> dict[int, list[QueuedPlayer]]:
        """Return players past the queue-wait limit, keeping queued parties together."""
        current = now or datetime.now(UTC)
        if current.tzinfo is None:
            current = current.replace(tzinfo=UTC)

        expired_by_channel: dict[int, list[QueuedPlayer]] = {}
        for channel_id, queue in self._queues.items():
            players = queue.list_players()
            expired_ids = set()
            expired_party_ids = set()
            for player in players:
                joined_at = player.joined_at
                if joined_at.tzinfo is None:
                    joined_at = joined_at.replace(tzinfo=UTC)
                if current - joined_at >= inactive_for:
                    expired_ids.add(player.user_id)
                    if player.party_id is not None:
                        expired_party_ids.add(player.party_id)

            expired = [
                player
                for player in players
                if player.user_id in expired_ids or player.party_id in expired_party_ids
            ]
            if expired:
                expired_by_channel[channel_id] = expired
        return expired_by_channel

    def user_queued_channel(self, user_id: int) -> int | None:
        return self._user_channel.get(user_id)

    def user_in_active_match(self, user_id: int) -> bool:
        if user_id in self.result_locks:
            return True
        for match in self._active_matches.values():
            if match.state in _ACTIVE_STATES and user_id in match.all_player_ids:
                return True
        return False

    def join(self, channel_id: int, player: QueuedPlayer) -> tuple[bool, str]:
        if player.user_id in self.result_locks:
            return False, "A previous result needs staff review. Ask an admin to use /recoverresult."
        if self.user_in_active_match(player.user_id):
            return False, "You are in an active match. Finish it before joining the queue again."

        existing = self._user_channel.get(player.user_id)
        if existing is not None and existing != channel_id:
            return False, f"You are already in the queue in <#{existing}>. Leave that queue first."

        queue = self.get_queue(channel_id)
        if queue.contains(player.user_id):
            return False, "You are already in this queue."

        if not queue.join(player):
            return False, "This queue is full."
        self._user_channel[player.user_id] = channel_id
        return True, ""

    def restore_queued_players(self, channel_id: int, players: list[QueuedPlayer]) -> bool:
        if len(players) > self.max_size or len({player.user_id for player in players}) != len(players):
            return False
        ids = {player.user_id for player in players}
        if any(uid in self._user_channel or self.user_in_active_match(uid) for uid in ids):
            return False
        queue = self.get_queue(channel_id)
        if len(queue) > 0:
            return False
        for player in players:
            if not queue.join(player):
                self.clear(channel_id)
                return False
            self._user_channel[player.user_id] = channel_id
        return True

    def join_party(self, channel_id: int, players: list[QueuedPlayer]) -> str | None:
        ids = {p.user_id for p in players}
        if len(ids) != len(players) or len(ids) not in (2, 3):
            return "Invite one or two different teammates."
        if any(uid in self._user_channel or self.user_in_active_match(uid) for uid in ids):
            return "A party member is already queued or playing."
        queue = self.get_queue(channel_id)
        for p in players:
            p.party_id = players[0].user_id
        if not party_fits(queue.list_players() + players, self.max_size // 2):
            for p in players:
                p.party_id = None
            return "This queue cannot fit the party on one team."
        for p in players:
            queue.join(p)
            self._user_channel[p.user_id] = channel_id
        return None

    def leave(self, channel_id: int, user_id: int) -> QueuedPlayer | None:
        queue = self.get_queue(channel_id)
        removed = queue.leave(user_id)
        if removed and self._user_channel.get(user_id) == channel_id:
            del self._user_channel[user_id]
        if removed and removed.party_id is not None:
            for p in queue.list_players():
                if p.party_id == removed.party_id:
                    queue.leave(p.user_id)
                    self._user_channel.pop(p.user_id, None)
        return removed

    def leave_any(self, user_id: int) -> tuple[int, QueuedPlayer] | None:
        channel_id = self._user_channel.get(user_id)
        if channel_id is None:
            return None
        removed = self.leave(channel_id, user_id)
        if removed is None:
            return None
        return channel_id, removed

    def clear(self, channel_id: int) -> int:
        queue = self.get_queue(channel_id)
        for player in queue.list_players():
            self._user_channel.pop(player.user_id, None)
        return len(queue.clear())

    def pop_match(self, channel_id: int) -> list[QueuedPlayer] | None:
        queue = self.get_queue(channel_id)
        players = queue.pop_match_players()
        if players is None:
            return None
        for player in players:
            self._user_channel.pop(player.user_id, None)
        return players

    def pop_all_players(self, channel_id: int) -> list[QueuedPlayer]:
        queue = self.get_queue(channel_id)
        players = queue.list_players()
        for player in players:
            self._user_channel.pop(player.user_id, None)
        queue.clear()
        return players

    def store_match(self, match: ActiveMatch) -> ActiveMatch:
        self._active_matches[match.match_id] = match
        self._channel_matches.setdefault(match.lobby_channel_id, []).append(match.match_id)
        return match

    def get_match(self, match_id: str) -> ActiveMatch | None:
        return self._active_matches.get(match_id)

    def get_matches_for_channel(self, channel_id: int) -> list[ActiveMatch]:
        ids = self._channel_matches.get(channel_id, [])
        return [m for mid in ids if (m := self._active_matches.get(mid)) and m.state in _ACTIVE_STATES]

    def get_match_by_channel(self, channel_id: int) -> ActiveMatch | None:
        matches = self.get_matches_for_channel(channel_id)
        return matches[-1] if matches else None

    def get_match_by_text_channel(self, text_channel_id: int) -> ActiveMatch | None:
        for match in self._active_matches.values():
            if match.text_channel_id == text_channel_id and match.state in _ACTIVE_STATES:
                return match
        return None

    def find_match_in_channel(self, channel_id: int) -> ActiveMatch | None:
        found: list[ActiveMatch] = []
        for match in self._active_matches.values():
            if match.state not in _ACTIVE_STATES:
                continue
            if channel_id == match.lobby_channel_id or channel_id in match.all_channel_ids():
                found.append(match)
        return found[-1] if found else None

    def clear_match(self, match_id: str) -> ActiveMatch | None:
        match = self._active_matches.pop(match_id, None)
        if match:
            ids = self._channel_matches.get(match.lobby_channel_id, [])
            if match_id in ids:
                ids.remove(match_id)
        return match

    def active_channel_count(self) -> int:
        return sum(1 for q in self._queues.values() if len(q) > 0)

    def all_active_matches(self) -> list[ActiveMatch]:
        return [m for m in self._active_matches.values() if m.state in _ACTIVE_STATES]
