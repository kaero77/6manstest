"""Persistent match result history for MMR revert."""

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from models.json_storage import write_json_atomic

DATA_PATH = Path("data/match_history.json")
MAX_HISTORY = 50


@dataclass
class MatchResult:
    match_id: str
    guild_id: int
    channel_id: int
    winner_side: str  # "ORANGE" or "BLUE"
    orange_score: int
    blue_score: int
    players: list[dict] = field(default_factory=list)
    game_winners: list[str] = field(default_factory=list)
    forced: bool = False
    # players: [{"user_id": int, "pre_mmr": int, "delta": int, "won": bool}]


class MatchHistoryStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DATA_PATH
        self._results: list[dict] = []
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as exc:
                raise ValueError(f"Match history at {self.path} is unreadable; preserve it and restore a backup") from exc
            if not isinstance(data, list):
                raise ValueError(f"Match history at {self.path} must be a JSON list; preserve it and restore a backup")
            self._results = data

    def _save(self) -> None:
        write_json_atomic(self.path, self._results[-MAX_HISTORY:])

    def add_result(self, result: MatchResult) -> None:
        self._results.append(asdict(result))
        self._save()

    def get_result(self, match_id: str) -> dict | None:
        for r in reversed(self._results):
            if r["match_id"] == match_id:
                return r
        return None

    def recent_results(self, limit: int = 5) -> list[dict]:
        if limit <= 0:
            return []
        return list(reversed(self._results[-limit:]))

    def player_results(self, user_id: int, limit: int = 5) -> list[dict]:
        if limit <= 0:
            return []
        matches = [
            result for result in reversed(self._results)
            if any(int(player.get("user_id", -1)) == user_id for player in result.get("players", []))
        ]
        return matches[:limit]

    def has_later_player_results(self, match_id: str) -> bool:
        index = next((i for i, result in enumerate(self._results) if result.get("match_id") == match_id), None)
        if index is None:
            return False
        affected = {
            int(player.get("user_id", -1))
            for player in self._results[index].get("players", [])
        }
        for later in self._results[index + 1:]:
            later_ids = {int(player.get("user_id", -1)) for player in later.get("players", [])}
            if affected & later_ids:
                return True
        return False

    def remove_result(self, match_id: str) -> dict | None:
        for i, r in enumerate(self._results):
            if r["match_id"] == match_id:
                result = self._results.pop(i)
                self._save()
                return result
        return None
