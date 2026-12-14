"""Persistent match result history for MMR revert."""

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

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
    # players: [{"user_id": int, "pre_mmr": int, "delta": int, "won": bool}]


class MatchHistoryStore:
    def __init__(self) -> None:
        self._results: list[dict] = []
        self._load()

    def _load(self) -> None:
        if DATA_PATH.exists():
            try:
                self._results = json.loads(DATA_PATH.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                self._results = []

    def _save(self) -> None:
        DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
        DATA_PATH.write_text(json.dumps(self._results[-MAX_HISTORY:], indent=2), encoding="utf-8")

    def add_result(self, result: MatchResult) -> None:
        self._results.append(asdict(result))
        self._save()

    def get_result(self, match_id: str) -> Optional[dict]:
        for r in reversed(self._results):
            if r["match_id"] == match_id:
                return r
        return None

    def recent_results(self, limit: int = 5) -> list[dict]:
        return list(reversed(self._results[-limit:]))

    def remove_result(self, match_id: str) -> Optional[dict]:
        for i, r in enumerate(self._results):
            if r["match_id"] == match_id:
                return self._results.pop(i)
        return None
