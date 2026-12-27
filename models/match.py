import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from uuid import uuid4

from models.queue import QueuedPlayer


class MatchState(str, Enum):
    LOBBY_WAIT = "lobby_wait"
    TEAM_SELECT = "team_select"
    DRAFTING = "drafting"
    CHOOSING = "choosing"
    ACTIVE = "active"
    VOTING = "voting"
    SAVE_FAILED = "save_failed"
    DISPUTED = "disputed"
    FINALIZING = "finalizing"
    DONE = "done"


class TeamSide(str, Enum):
    ORANGE = "orange"
    BLUE = "blue"


SERIES_WINS_TO_TAKE = 3


@dataclass
class ActiveMatch:
    match_id: str
    lobby_channel_id: int
    players: list[QueuedPlayer]
    channel_prefix: str = "scrim"
    match_number: int = 1
    team_orange: list[QueuedPlayer] = field(default_factory=list)
    team_blue: list[QueuedPlayer] = field(default_factory=list)
    state: MatchState = MatchState.LOBBY_WAIT
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    selection_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)
    ready_players: list[int] = field(default_factory=list)

    # Draft state
    captain_orange_id: int | None = None
    captain_blue_id: int | None = None
    draft_pool: list[QueuedPlayer] = field(default_factory=list)
    draft_turn: TeamSide | None = None
    draft_picks_remaining: int = 0

    # Choose-teams state
    team_picks: dict[int, TeamSide] = field(default_factory=dict)

    # Created channels
    lobby_voice_id: int | None = None
    text_channel_id: int | None = None
    lobby_message_id: int | None = None
    voice_check_deadline_at: datetime | None = None
    voice_orange_id: int | None = None
    voice_blue_id: int | None = None
    private_match_name: str | None = None
    private_match_password: str | None = None

    # Team selection voting (balance / captains / randomize)
    team_votes: dict[int, str] = field(default_factory=dict)

    # Scores
    orange_score: int = 0
    blue_score: int = 0

    # Winner voting
    disputed_by: int | None = None
    winner_votes: dict[int, TeamSide] = field(default_factory=dict)
    game_winners: list[TeamSide] = field(default_factory=list)

    @staticmethod
    def new(
        lobby_channel_id: int,
        players: list[QueuedPlayer],
        *,
        channel_prefix: str,
        match_number: int,
    ) -> "ActiveMatch":
        return ActiveMatch(
            match_id=uuid4().hex[:12],
            lobby_channel_id=lobby_channel_id,
            players=players,
            channel_prefix=channel_prefix,
            match_number=match_number,
            draft_pool=list(players),
        )

    @property
    def all_player_ids(self) -> set[int]:
        return {p.user_id for p in self.players}

    @property
    def all_ready(self) -> bool:
        return len(self.ready_players) >= len(self.players)

    def player_by_id(self, user_id: int) -> QueuedPlayer | None:
        for p in self.players:
            if p.user_id == user_id:
                return p
        return None

    def team_vote_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {"balance": 0, "captains": 0, "randomize": 0, "choose": 0}
        for v in self.team_votes.values():
            if v in counts:
                counts[v] += 1
        return counts

    def get_winning_team_vote(self) -> str | None:
        counts = self.team_vote_counts()
        total = len(self.players)
        for option, count in counts.items():
            if count > total / 2:
                return option
        return None

    def orange_vote_count(self) -> int:
        return sum(1 for v in self.winner_votes.values() if v == TeamSide.ORANGE)

    def blue_vote_count(self) -> int:
        return sum(1 for v in self.winner_votes.values() if v == TeamSide.BLUE)

    @property
    def current_game_number(self) -> int:
        return len(self.game_winners) + 1

    def record_game_winner(self, side: TeamSide) -> TeamSide | None:
        """Record a confirmed game and return the series winner when decided."""
        self.game_winners.append(side)
        if side == TeamSide.ORANGE:
            self.orange_score += 1
            winner = side if self.orange_score >= SERIES_WINS_TO_TAKE else None
        else:
            self.blue_score += 1
            winner = side if self.blue_score >= SERIES_WINS_TO_TAKE else None
        self.winner_votes.clear()
        return winner

    def all_channel_ids(self) -> list[int]:
        ids: list[int] = []
        for cid in (self.lobby_voice_id, self.text_channel_id, self.voice_orange_id, self.voice_blue_id):
            if cid is not None:
                ids.append(cid)
        return ids
