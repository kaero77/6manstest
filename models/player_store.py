import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from models.ranks import Rank, RANK_MMR, auto_demote_threshold, auto_promo_threshold, next_rank, prev_rank


@dataclass
class PlayerProfile:
    user_id: int
    rank: Rank | None = None
    rank_checked: bool = False
    checked_mmr: int | None = None
    scrim_mmr: int | None = None
    rank_checked_at: str | None = None
    games_played: int = 0
    wins: int = 0
    losses: int = 0
    current_streak: int = 0

    @property
    def net_games(self) -> int:
        return self.wins - self.losses

    @property
    def effective_mmr(self) -> int:
        if self.scrim_mmr is not None:
            return self.scrim_mmr
        if self.checked_mmr is not None:
            return self.checked_mmr
        if self.rank is not None:
            return RANK_MMR[self.rank]
        return 0

    def to_dict(self) -> dict:
        return {
            "rank": self.rank.value if self.rank else None,
            "rank_checked": self.rank_checked,
            "checked_mmr": self.checked_mmr,
            "scrim_mmr": self.scrim_mmr,
            "rank_checked_at": self.rank_checked_at,
            "games_played": self.games_played,
            "wins": self.wins,
            "losses": self.losses,
            "current_streak": self.current_streak,
        }

    @classmethod
    def from_dict(cls, user_id: int, data: dict) -> "PlayerProfile":
        rank_raw = data.get("rank")
        return cls(
            user_id=user_id,
            rank=Rank(rank_raw) if rank_raw else None,
            rank_checked=data.get("rank_checked", False),
            checked_mmr=data.get("checked_mmr"),
            scrim_mmr=data.get("scrim_mmr"),
            rank_checked_at=data.get("rank_checked_at"),
            games_played=data.get("games_played", 0),
            wins=data.get("wins", 0),
            losses=data.get("losses", 0),
            current_streak=data.get("current_streak", 0),
        )


class PlayerStore:
    MMR_WIN = 10
    MMR_LOSS = 10

    def __init__(self, path: Path) -> None:
        self.path = path
        self._players: dict[int, PlayerProfile] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self._players = {
            int(uid): PlayerProfile.from_dict(int(uid), profile)
            for uid, profile in data.items()
        }

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {str(uid): p.to_dict() for uid, p in self._players.items()}
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def get(self, user_id: int) -> PlayerProfile:
        if user_id not in self._players:
            self._players[user_id] = PlayerProfile(user_id=user_id)
        return self._players[user_id]

    def get_rank(self, user_id: int) -> Rank | None:
        return self.get(user_id).rank

    def rank_check(self, user_id: int, mmr: int, rank: Rank) -> PlayerProfile:
        profile = self.get(user_id)
        profile.rank_checked = True
        profile.checked_mmr = mmr
        profile.scrim_mmr = mmr
        profile.rank_checked_at = datetime.now(timezone.utc).isoformat()
        profile.rank = rank
        profile.games_played = 0
        profile.wins = 0
        profile.losses = 0
        profile.current_streak = 0
        self._save()
        return profile

    def set_rank(self, user_id: int, rank: Rank | None) -> PlayerProfile:
        profile = self.get(user_id)
        if profile.rank != rank:
            profile.games_played = 0
            profile.wins = 0
            profile.losses = 0
            profile.current_streak = 0
        profile.rank = rank
        if rank is None:
            profile.rank_checked = False
            profile.checked_mmr = None
            profile.scrim_mmr = None
            profile.rank_checked_at = None
        self._save()
        return profile

    def reset_rank_check(self, user_id: int) -> PlayerProfile:
        profile = self.get(user_id)
        profile.rank_checked = False
        profile.checked_mmr = None
        profile.rank_checked_at = None
        self._save()
        return profile

    def adjust_mmr(self, user_id: int, delta: int) -> PlayerProfile:
        profile = self.get(user_id)
        profile.scrim_mmr = max(0, profile.effective_mmr + delta)
        self._save()
        return profile

    def record_game(self, user_id: int, won: bool, *, mmr_delta: int | None = None) -> PlayerProfile:
        profile = self.get(user_id)
        profile.games_played += 1
        delta = mmr_delta if mmr_delta is not None else (self.MMR_WIN if won else self.MMR_LOSS)
        if won:
            profile.wins += 1
            profile.current_streak = profile.current_streak + 1 if profile.current_streak > 0 else 1
            self.adjust_mmr(user_id, delta)
        else:
            profile.losses += 1
            profile.current_streak = profile.current_streak - 1 if profile.current_streak < 0 else -1
            self.adjust_mmr(user_id, -delta)
        return self.get(user_id)

    def is_auto_promo_eligible(self, user_id: int) -> bool:
        profile = self.get(user_id)
        if profile.rank is None or profile.rank not in RANK_MMR:
            return False
        if next_rank(profile.rank) is None:
            return False
        return profile.effective_mmr >= auto_promo_threshold(profile.rank)

    def try_auto_promote(self, user_id: int) -> Rank | None:
        profile = self.get(user_id)
        if profile.rank is None:
            return None
        nxt = next_rank(profile.rank)
        if nxt is None or not self.is_auto_promo_eligible(user_id):
            return None
        profile.rank = nxt
        profile.scrim_mmr = RANK_MMR[nxt]
        profile.games_played = 0
        profile.wins = 0
        profile.losses = 0
        profile.current_streak = 0
        self._save()
        return nxt

    def is_auto_demote_eligible(self, user_id: int) -> bool:
        profile = self.get(user_id)
        if profile.rank is None or profile.rank not in RANK_MMR:
            return False
        prv = prev_rank(profile.rank)
        if prv is None:
            return False
        return profile.effective_mmr <= auto_demote_threshold(profile.rank)

    def try_auto_demote(self, user_id: int) -> Rank | None:
        profile = self.get(user_id)
        if profile.rank is None:
            return None
        prv = prev_rank(profile.rank)
        if prv is None or not self.is_auto_demote_eligible(user_id):
            return None
        profile.rank = prv
        profile.games_played = 0
        profile.wins = 0
        profile.losses = 0
        profile.current_streak = 0
        self._save()
        return prv

    def demote(self, user_id: int, new_rank: Rank) -> PlayerProfile:
        profile = self.get(user_id)
        profile.rank = new_rank
        profile.games_played = 0
        profile.wins = 0
        profile.losses = 0
        profile.current_streak = 0
        self._save()
        return profile

    def promote(self, user_id: int, new_rank: Rank) -> PlayerProfile:
        profile = self.get(user_id)
        profile.rank = new_rank
        profile.scrim_mmr = RANK_MMR.get(new_rank, profile.effective_mmr)
        profile.games_played = 0
        profile.wins = 0
        profile.losses = 0
        profile.current_streak = 0
        self._save()
        return profile

    def players_with_rank(self, rank: Rank) -> list[PlayerProfile]:
        return [p for p in self._players.values() if p.rank == rank]

    def all_profiles(self) -> list[PlayerProfile]:
        return list(self._players.values())
