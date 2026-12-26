from dataclasses import dataclass, field
from datetime import datetime, timezone

from models.ranks import Rank, RANK_MMR


@dataclass
class QueuedPlayer:
    user_id: int
    display_name: str
    rank: Rank
    scrim_mmr: int | None = None
    joined_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    party_id: int | None = None

    @property
    def mmr(self) -> int:
        if self.scrim_mmr is not None:
            return self.scrim_mmr
        return RANK_MMR[self.rank]


class ScrimQueue:
    def __init__(self, max_size: int = 6) -> None:
        self.max_size = max_size
        self._players: dict[int, QueuedPlayer] = {}

    def __len__(self) -> int:
        return len(self._players)

    def is_full(self) -> bool:
        return len(self._players) >= self.max_size

    def contains(self, user_id: int) -> bool:
        return user_id in self._players

    def join(self, player: QueuedPlayer) -> bool:
        if self.is_full() or self.contains(player.user_id):
            return False
        self._players[player.user_id] = player
        return True

    def leave(self, user_id: int) -> QueuedPlayer | None:
        return self._players.pop(user_id, None)

    def clear(self) -> list[QueuedPlayer]:
        players = list(self._players.values())
        self._players.clear()
        return players

    def list_players(self) -> list[QueuedPlayer]:
        return sorted(self._players.values(), key=lambda p: p.joined_at)

    def pop_match_players(self) -> list[QueuedPlayer] | None:
        if not self.is_full():
            return None
        players = self.list_players()[: self.max_size]
        for player in players:
            del self._players[player.user_id]
        return players
