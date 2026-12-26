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


@dataclass(frozen=True)
class PendingResult:
    match_id: str
    guild_id: int
    channel_id: int
    winner: str
    snapshots: dict[int, dict]
    channels: list[int]

    def __post_init__(self):
        if (not self.match_id or not isinstance(self.match_id, str)
                or self.winner not in ("orange", "blue")
                or not isinstance(self.guild_id, int) or not isinstance(self.channel_id, int)
                or not self.snapshots or len(self.snapshots) % 2
                or not isinstance(self.channels, list)
                or any(type(cid) is not int or cid == self.channel_id for cid in self.channels)
                or any(not isinstance(v, dict) or not isinstance(v.get("scrim_mmr"), int)
                       for v in self.snapshots.values())):
            raise ValueError("Invalid pending match result. Restore the journal before starting.")


class MatchHistoryStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DATA_PATH
        self._results: list[dict] = []
        self.journal_path = self.path.with_suffix(".pending.json")
        self._pending: dict[str, PendingResult] = {}
        self._load()

    def _load(self) -> None:
        # An unreadable journal must never look like an empty set of locks.
        if self.journal_path.exists():
            try:
                rows = json.loads(self.journal_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as exc:
                raise ValueError(
                    f"Pending result journal at {self.journal_path} is unreadable; preserve it and restore a backup"
                ) from exc
            if not isinstance(rows, list):
                raise ValueError(f"Pending result journal at {self.journal_path} must be a JSON list")
            for row in rows:
                row["snapshots"] = {int(uid): v for uid, v in row["snapshots"].items()}
                entry = PendingResult(**row)
                self._check_available(entry)
                self._pending[entry.match_id] = entry
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as exc:
                raise ValueError(f"Match history at {self.path} is unreadable; preserve it and restore a backup") from exc
            if not isinstance(data, list):
                raise ValueError(f"Match history at {self.path} must be a JSON list; preserve it and restore a backup")
            self._results = data

    def _save(self) -> None:
        # Never age out evidence for a result still waiting for staff.
        pinned = [r for r in self._results[:-MAX_HISTORY] if r["match_id"] in self._pending]
        write_json_atomic(self.path, pinned + self._results[-MAX_HISTORY:])

    def pending_results(self) -> tuple[PendingResult, ...]:
        return tuple(self._pending.values())

    def _check_available(self, entry: PendingResult) -> None:
        if entry.match_id in self._pending or any(
                entry.snapshots.keys() & other.snapshots.keys() for other in self._pending.values()):
            raise ValueError("Match or player already locked")

    def begin_result(self, entry: PendingResult) -> None:
        self._check_available(entry)
        if self.get_result(entry.match_id) is not None:
            raise ValueError("Match already recorded")
        updated = {**self._pending, entry.match_id: entry}
        write_json_atomic(self.journal_path, [asdict(item) for item in updated.values()])
        self._pending = updated

    def release_result(self, match_id: str) -> None:
        updated = self._pending.copy()
        del updated[match_id]
        write_json_atomic(self.journal_path, [asdict(item) for item in updated.values()])
        self._pending = updated

    def add_result(self, result: MatchResult) -> None:
        if self.get_result(result.match_id) is not None:
            raise ValueError("Duplicate match result")
        self._results.append(asdict(result))
        try:
            self._save()
        except OSError:
            # A failed write must not leave a phantom commit visible to staff.
            self._results.pop()
            raise

    def rollback_result(self, match_id: str) -> None:
        # Re-publish the previous history even if a write failed after replace.
        if match_id not in self._pending:
            raise ValueError("Result has no recovery journal")
        if self.get_result(match_id) is None:
            self._save()
        else:
            self.remove_result(match_id)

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
                try:
                    self._save()
                except OSError:
                    self._results.insert(i, result)
                    raise
                return result
        return None
