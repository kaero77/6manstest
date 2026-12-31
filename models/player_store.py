import json
import logging
import sqlite3
import secrets
import time
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

from models.json_storage import write_json_atomic
from models.ranks import (
    PROMOTION_TRIAL_VOTES_REQUIRED,
    RANK_MMR,
    Rank,
    auto_demote_threshold,
    auto_promo_threshold,
    mmr_to_rank,
    next_rank,
    prev_rank,
)
from models.seasons import current_season_key
from services.tracker import tracker_key, tracker_url


@dataclass
class PlayerProfile:
    user_id: int
    rank: Rank | None = None
    rank_checked: bool = False
    checked_mmr: int | None = None
    scrim_mmr: int | None = None
    mmr_by_rank: dict[str, int] = field(default_factory=dict)
    retired_rank_mmr: dict[str, int] = field(default_factory=dict)
    rank_checked_at: str | None = None
    games_played: int = 0
    wins: int = 0
    losses: int = 0
    current_streak: int = 0
    best_win_streak: int = 0
    peak_mmr: int = 0
    career_games: int = 0
    career_wins: int = 0
    career_losses: int = 0
    season_key: str | None = None
    season_games: int = 0
    season_wins: int = 0
    season_losses: int = 0
    season_mmr_delta: int = 0
    season_peak_mmr: int = 0
    season_history: dict[str, dict] = field(default_factory=dict)
    trial_rank: Rank | None = None
    rl_name_confirmed_at: int = 0
    tracker_review_id: str | None = None
    tracker_approved_at: dict[str, int] = field(default_factory=dict)
    tracker_url: str | None = None
    pending_tracker_url: str | None = None
    rl_name: str | None = None
    tracker_verified_by: int | None = None
    tracker_2v2_mmr: int | None = None
    trial_votes: set[int] = field(default_factory=set)

    @property
    def net_games(self) -> int:
        return self.wins - self.losses

    @property
    def effective_mmr(self) -> int:
        if self.rank is not None and self.rank.value in self.mmr_by_rank:
            return int(self.mmr_by_rank[self.rank.value])
        if self.scrim_mmr is not None:
            return self.scrim_mmr
        if self.checked_mmr is not None:
            return self.checked_mmr
        if self.rank in {Rank.UNIVERSAL, Rank.D, Rank.C, Rank.B, Rank.A}:
            return RANK_MMR[self.rank]
        return 0

    def mmr_for_rank(self, rank: Rank) -> int:
        if rank.value in self.mmr_by_rank:
            return int(self.mmr_by_rank[rank.value])
        if rank == self.rank:
            return self.effective_mmr
        return RANK_MMR.get(rank, 0)

    def to_dict(self) -> dict:
        return {
            "rank": self.rank.value if self.rank else None,
            "rank_checked": self.rank_checked,
            "checked_mmr": self.checked_mmr,
            "scrim_mmr": self.scrim_mmr,
            "mmr_by_rank": self.mmr_by_rank,
            "retired_rank_mmr": self.retired_rank_mmr,
            "rank_checked_at": self.rank_checked_at,
            "games_played": self.games_played,
            "wins": self.wins,
            "losses": self.losses,
            "current_streak": self.current_streak,
            "best_win_streak": self.best_win_streak,
            "peak_mmr": self.peak_mmr,
            "career_games": self.career_games,
            "career_wins": self.career_wins,
            "career_losses": self.career_losses,
            "season_key": self.season_key,
            "season_games": self.season_games,
            "season_wins": self.season_wins,
            "season_losses": self.season_losses,
            "season_mmr_delta": self.season_mmr_delta,
            "season_peak_mmr": self.season_peak_mmr,
            "season_history": self.season_history,
            "trial_rank": self.trial_rank.value if self.trial_rank else None,
            "rl_name_confirmed_at": self.rl_name_confirmed_at,
            "tracker_review_id": self.tracker_review_id,
            "tracker_approved_at": self.tracker_approved_at,
            "tracker_url": self.tracker_url,
            "pending_tracker_url": self.pending_tracker_url,
            "rl_name": self.rl_name,
            "tracker_verified_by": self.tracker_verified_by,
            "tracker_2v2_mmr": self.tracker_2v2_mmr,
            "trial_votes": sorted(self.trial_votes),
        }

    @classmethod
    def from_dict(cls, user_id: int, data: dict) -> "PlayerProfile":
        rank_raw = data.get("rank")
        raw_mmr_by_rank = data.get("mmr_by_rank", {})
        retired_rank_mmr = {str(k): int(v) for k, v in data.get("retired_rank_mmr", {}).items()}
        if isinstance(raw_mmr_by_rank, dict) and "E" in raw_mmr_by_rank:
            retired_rank_mmr["E"] = int(raw_mmr_by_rank["E"])
        legacy_e_rank = rank_raw == "E"
        if legacy_e_rank:
            retired_rank_mmr.setdefault("E", int(data.get("scrim_mmr") or data.get("checked_mmr") or 1000))
            retired_rank_mmr.setdefault("E_peak_mmr", int(data.get("peak_mmr", 0)))
            retired_rank_mmr.setdefault("E_season_peak_mmr", int(data.get("season_peak_mmr", 0)))
            retired_rank_mmr.setdefault("E_season_delta", int(data.get("season_mmr_delta", 0)))
            rank_raw = Rank.D.value
        allowed_ranks = {rank.value for rank in Rank}
        profile = cls(
            user_id=user_id,
            rank=Rank(rank_raw) if rank_raw else None,
            rank_checked=data.get("rank_checked", False),
            checked_mmr=data.get("checked_mmr"),
            scrim_mmr=data.get("scrim_mmr"),
            mmr_by_rank={str(k): (int(v) if str(k) == Rank.UNIVERSAL.value else max(0, int(v)))
                         for k, v in raw_mmr_by_rank.items() if str(k) in allowed_ranks and str(k) != "E"},
            retired_rank_mmr=retired_rank_mmr,
            rank_checked_at=data.get("rank_checked_at"),
            games_played=data.get("games_played", 0),
            wins=data.get("wins", 0),
            losses=data.get("losses", 0),
            current_streak=data.get("current_streak", 0),
            best_win_streak=data.get("best_win_streak", max(0, data.get("current_streak", 0))),
            peak_mmr=data.get("peak_mmr", 0),
            career_games=data.get("career_games", data.get("games_played", 0)),
            career_wins=data.get("career_wins", data.get("wins", 0)),
            career_losses=data.get("career_losses", data.get("losses", 0)),
            season_key=data.get("season_key"),
            season_peak_mmr=data.get("season_peak_mmr", 0),
            season_games=data.get("season_games", 0),
            season_wins=data.get("season_wins", 0),
            season_losses=data.get("season_losses", 0),
            season_mmr_delta=data.get("season_mmr_delta", 0),
            season_history={str(key): value for key, value in data.get("season_history", {}).items()
                            if isinstance(value, dict)},
            trial_rank=Rank.D if data.get("trial_rank") == "E" else (Rank(data["trial_rank"]) if data.get("trial_rank") else None),
            rl_name_confirmed_at=data.get("rl_name_confirmed_at", max(data.get("tracker_approved_at", {}).values(), default=0)),
            tracker_review_id=data.get("tracker_review_id"),
            tracker_approved_at=data.get("tracker_approved_at", {}),
            tracker_url=data.get("tracker_url"),
            pending_tracker_url=data.get("pending_tracker_url"),
            rl_name=data.get("rl_name"),
            tracker_verified_by=data.get("tracker_verified_by"),
            tracker_2v2_mmr=data.get("tracker_2v2_mmr"),
            trial_votes={int(uid) for uid in data.get("trial_votes", [])},
        )
        if legacy_e_rank:
            # Keep the active E rating as D, including a legitimate zero.
            value = raw_mmr_by_rank.get("E", data.get("scrim_mmr"))
            profile.scrim_mmr = max(0, int(value if value is not None else retired_rank_mmr["E"]))
            profile.mmr_by_rank[Rank.D.value] = profile.scrim_mmr
        elif profile.rank == Rank.UNIVERSAL:
            profile.mmr_by_rank.setdefault(Rank.UNIVERSAL.value, 0)
        # Preserve the legacy S/X seed values once, then keep those classifications
        # independent from future MMR changes.
        if profile.rank in {Rank.S, Rank.X} and profile.scrim_mmr is None and profile.checked_mmr is None:
            profile.scrim_mmr = RANK_MMR[profile.rank]
        if profile.rank is not None and profile.rank.value not in profile.mmr_by_rank:
            profile.mmr_by_rank[profile.rank.value] = (profile.scrim_mmr if profile.scrim_mmr is not None
                                                        else profile.checked_mmr if profile.checked_mmr is not None
                                                        else RANK_MMR.get(profile.rank, 0))
        profile.peak_mmr = max(profile.peak_mmr, profile.effective_mmr)
        return profile


class PlayerStore:
    MMR_WIN = 10
    MMR_LOSS = 10

    def __init__(self, path: Path) -> None:
        self.path = path
        self.series_archive = None
        self._players: dict[int, PlayerProfile] = {}
        self._active_season_key: str | None = None
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise ValueError(f"Player data at {self.path} is unreadable; preserve it and restore a backup") from exc
        if not isinstance(data, dict):
            raise TypeError(f"Player data at {self.path} must be a JSON object; preserve it and restore a backup")
        metadata = data.get("_meta", {})
        self._active_season_key = metadata.get("active_season_key") if isinstance(metadata, dict) else None
        legacy_e_data = any(
            isinstance(profile, dict)
            and (profile.get("rank") == "E" or "E" in profile.get("mmr_by_rank", {}))
            for uid, profile in data.items() if uid != "_meta"
        )
        self._players = {
            int(uid): PlayerProfile.from_dict(int(uid), profile)
            for uid, profile in data.items()
            if uid != "_meta" and isinstance(profile, dict)
        }
        if not self._active_season_key:
            # Backward-compatible bootstrap for existing data. After this is
            # saved, calendar changes no longer select or reset the season.
            existing_keys = [p.season_key for p in self._players.values() if p.season_key]
            self._active_season_key = max(existing_keys, default=current_season_key())
            migrated = legacy_e_data
            for profile in self._players.values():
                if profile.season_key is None or profile.season_key == self._active_season_key:
                    continue
                profile.season_history.setdefault(profile.season_key, self._season_snapshot(profile))
                profile.season_key = self._active_season_key
                profile.season_games = 0
                profile.season_wins = 0
                profile.season_losses = 0
                profile.season_mmr_delta = 0
                profile.season_peak_mmr = profile.effective_mmr
                migrated = True
            if migrated:
                self._save()
        elif legacy_e_data:
            # Persist the one-time E -> D conversion even when season
            # metadata already exists.
            self._save()

    def _save(self) -> None:
        payload = {str(uid): p.to_dict() for uid, p in self._players.items()}
        payload["_meta"] = {"active_season_key": self.active_season_key}
        write_json_atomic(self.path, payload)

    @property
    def active_season_key(self) -> str:
        if self._active_season_key is None:
            self._active_season_key = current_season_key()
        return self._active_season_key

    def get(self, user_id: int) -> PlayerProfile:
        if user_id not in self._players:
            self._players[user_id] = PlayerProfile(user_id=user_id)
        return self._players[user_id]

    def _available_tracker(self, uid: int, raw: str) -> str:
        link = tracker_url(raw)
        key = tracker_key(link)
        for p in self._players.values():
            if p.user_id == uid or not p.tracker_url:
                continue
            try:
                existing = tracker_key(p.tracker_url)
            except ValueError:
                # Legacy Steam vanity links cannot match a valid canonical link.
                continue
            if existing == key:
                raise ValueError("That Tracker is already verified for another player.")
        return link

    def submit_tracker(self, uid: int, raw: str, *, guild_id: int = 0, source_id: int = 0) -> None:
        link = self._available_tracker(uid, raw)
        profile = self.get(uid)
        previous = profile.pending_tracker_url, profile.tracker_review_id
        profile.tracker_review_id = f"{guild_id}:{source_id}:{secrets.token_hex(8)}"
        profile.pending_tracker_url = link
        try:
            self._save()
        except Exception:
            profile.pending_tracker_url, profile.tracker_review_id = previous
            raise

    def confirm_rl_name(self, uid: int) -> None:
        profile = self.get(uid)
        previous = profile.rl_name_confirmed_at
        profile.rl_name_confirmed_at = int(time.time())
        try:
            self._save()
        except OSError:
            profile.rl_name_confirmed_at = previous
            raise

    def verify_tracker(self, uid: int, raw: str, name: str, mmr: int, staff: int, *, guild_id: int = 0) -> PlayerProfile:
        link = self._available_tracker(uid, raw)
        profile = self.get(uid)
        if profile.tracker_review_id and not profile.tracker_review_id.startswith(f"{guild_id}:"):
            raise ValueError("Review this submission in its original server.")
        if profile.pending_tracker_url != link:
            raise ValueError("That link does not match the pending submission. Check /profile.")
        name = name.strip()
        if staff == uid or not 1 <= len(name) <= 64 or not name.isprintable() or not 0 <= mmr <= 3000:
            raise ValueError("Another staff member must verify a valid name and current 2v2 MMR.")
        place = (not profile.tracker_url and not profile.rank_checked
                 and profile.rank in (None, Rank.UNIVERSAL) and not profile.career_games and not profile.games_played)
        previous = deepcopy(profile.__dict__)
        review = (profile.tracker_review_id or "").split(":")
        source_id = int(review[1]) if len(review) == 3 and review[1].isdigit() else 0
        profile.tracker_url = link
        profile.pending_tracker_url = None
        profile.tracker_review_id = None
        profile.rl_name_confirmed_at = int(time.time())
        profile.tracker_approved_at[str(guild_id)] = profile.rl_name_confirmed_at
        profile.rl_name = name
        profile.tracker_verified_by = staff
        profile.tracker_2v2_mmr = mmr
        event_id = None
        try:
            if self.series_archive:
                event_id = self.series_archive.stage_link(profile, guild_id, source_id)
            if place:
                self.rank_check(uid, mmr, mmr_to_rank(mmr))
            else:
                self._save()
        except Exception:
            profile.__dict__.update(previous)
            if event_id:
                self.series_archive.resolve_link(event_id, False)
            raise
        if event_id:
            try:
                self.series_archive.resolve_link(event_id, True)
            except sqlite3.Error:
                logging.exception("Tracker link staged. Restart after repairing storage to resume uploads.")
        return profile

    def get_rank(self, user_id: int) -> Rank | None:
        return self.get(user_id).rank

    def rank_check(self, user_id: int, mmr: int, rank: Rank) -> PlayerProfile:
        profile = self.get(user_id)
        self._ensure_season(profile)
        profile.rank_checked = rank != Rank.UNIVERSAL
        profile.checked_mmr = mmr if rank != Rank.UNIVERSAL else None
        profile.scrim_mmr = mmr if rank != Rank.UNIVERSAL else 0
        profile.mmr_by_rank[rank.value] = max(0, int(mmr)) if rank != Rank.UNIVERSAL else 0
        profile.rank_checked_at = datetime.now(UTC).isoformat() if rank != Rank.UNIVERSAL else None
        profile.rank = rank
        if rank == Rank.UNIVERSAL:
            profile.mmr_by_rank.setdefault(Rank.UNIVERSAL.value, 0)
            profile.scrim_mmr = profile.mmr_by_rank[Rank.UNIVERSAL.value]
        if rank != Rank.UNIVERSAL:
            profile.mmr_by_rank[rank.value] = max(0, int(mmr))
        self._track_peaks(profile)
        profile.games_played = 0
        profile.wins = 0
        profile.losses = 0
        profile.current_streak = 0
        profile.trial_rank = None
        profile.trial_votes.clear()
        self._save()
        return profile

    def set_rank(self, user_id: int, rank: Rank | None) -> PlayerProfile:
        profile = self.get(user_id)
        self._ensure_season(profile)
        current_mmr = profile.effective_mmr
        if profile.rank != rank:
            profile.games_played = 0
            profile.wins = 0
            profile.losses = 0
            profile.current_streak = 0
            profile.trial_rank = None
            profile.trial_votes.clear()
        if rank in {Rank.S, Rank.X} and profile.scrim_mmr is None:
            profile.scrim_mmr = current_mmr
        profile.rank = rank
        if rank == Rank.UNIVERSAL:
            profile.mmr_by_rank.setdefault(Rank.UNIVERSAL.value, 0)
            profile.scrim_mmr = profile.mmr_by_rank[Rank.UNIVERSAL.value]
        if rank is None:
            profile.rank_checked = False
            profile.checked_mmr = None
            profile.scrim_mmr = None
            profile.rank_checked_at = None
        else:
            self._track_peaks(profile)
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
        self._ensure_season(profile)
        before_mmr = profile.effective_mmr
        profile.scrim_mmr = before_mmr + delta if profile.rank == Rank.UNIVERSAL else max(0, before_mmr + delta)
        if profile.rank is not None:
            profile.mmr_by_rank[profile.rank.value] = profile.scrim_mmr
        self._track_peaks(profile)
        profile.season_mmr_delta += profile.scrim_mmr - before_mmr
        self._save()
        return profile

    def _ensure_season(self, profile: PlayerProfile) -> str:
        key = self.active_season_key
        if profile.season_key != key:
            if profile.season_key is not None:
                profile.season_history.setdefault(profile.season_key, self._season_snapshot(profile))
            profile.season_key = key
            profile.season_games = 0
            profile.season_wins = 0
            profile.season_losses = 0
            profile.season_mmr_delta = 0
            profile.season_peak_mmr = 0
        profile.season_peak_mmr = max(profile.season_peak_mmr, profile.effective_mmr)
        return key

    def start_new_season(self, season_key: str) -> int:
        """Manually archive the active season and start a new named season."""
        from models.seasons import is_season_key

        if not is_season_key(season_key):
            raise ValueError("Use a season key like 2026-Q4 or Season-2 (letters, numbers, _ and - only).")
        if season_key == self.active_season_key:
            raise ValueError("That season is already active.")
        if any(season_key in profile.season_history for profile in self._players.values()):
            raise ValueError("That season key already has archived data; choose a new key to preserve it.")
        for profile in self._players.values():
            if profile.season_key is not None:
                profile.season_history.setdefault(profile.season_key, self._season_snapshot(profile))
            profile.season_key = season_key
            profile.season_games = 0
            profile.season_wins = 0
            profile.season_losses = 0
            profile.season_mmr_delta = 0
            profile.season_peak_mmr = profile.effective_mmr
        self._active_season_key = season_key
        self._save()
        return len(self._players)

    @staticmethod
    def _season_snapshot(profile: PlayerProfile) -> dict:
        return {
            "games": profile.season_games,
            "wins": profile.season_wins,
            "losses": profile.season_losses,
            "mmr_delta": profile.season_mmr_delta,
            "peak_mmr": profile.season_peak_mmr,
            "final_mmr": profile.effective_mmr,
            "rank": profile.rank.value if profile.rank else None,
        }

    @staticmethod
    def season_record(profile: PlayerProfile, season_key: str) -> dict | None:
        if profile.season_key == season_key:
            return {
                "games": profile.season_games,
                "wins": profile.season_wins,
                "losses": profile.season_losses,
                "mmr_delta": profile.season_mmr_delta,
                "peak_mmr": profile.season_peak_mmr,
                "final_mmr": profile.effective_mmr,
                "rank": profile.rank.value if profile.rank else None,
            }
        return profile.season_history.get(season_key)

    def _track_peaks(self, profile: PlayerProfile) -> None:
        self._ensure_season(profile)
        profile.peak_mmr = max(profile.peak_mmr, profile.effective_mmr)

    def record_game(self, user_id: int, won: bool, *, mmr_delta: int | None = None,
                    queue_rank: Rank | None = None) -> PlayerProfile:
        profile = self.get(user_id)
        self._ensure_season(profile)
        profile.games_played += 1
        profile.career_games += 1
        profile.season_games += 1
        delta = mmr_delta if mmr_delta is not None else (self.MMR_WIN if won else self.MMR_LOSS)
        delta = max(0, int(delta))
        active_rank = queue_rank or profile.rank
        before_mmr = profile.mmr_for_rank(active_rank) if active_rank is not None else profile.effective_mmr
        if won:
            profile.wins += 1
            profile.career_wins += 1
            profile.season_wins += 1
            profile.current_streak = profile.current_streak + 1 if profile.current_streak > 0 else 1
            after_mmr = before_mmr + delta
        else:
            profile.losses += 1
            profile.career_losses += 1
            profile.season_losses += 1
            profile.current_streak = profile.current_streak - 1 if profile.current_streak < 0 else -1
            after_mmr = before_mmr - delta if active_rank == Rank.UNIVERSAL else max(0, before_mmr - delta)
        profile.best_win_streak = max(profile.best_win_streak, profile.current_streak)
        if active_rank is not None:
            profile.mmr_by_rank[active_rank.value] = after_mmr
            if active_rank == profile.rank:
                profile.scrim_mmr = after_mmr
        actual_delta = after_mmr - before_mmr
        if active_rank == profile.rank:
            self._track_peaks(profile)
        profile.season_mmr_delta += actual_delta
        self._save()
        return profile

    def set_mmr(self, user_id: int, mmr: int) -> PlayerProfile:
        profile = self.get(user_id)
        self._ensure_season(profile)
        before_mmr = profile.effective_mmr
        profile.scrim_mmr = int(mmr) if profile.rank == Rank.UNIVERSAL else max(0, int(mmr))
        if profile.rank is not None:
            profile.mmr_by_rank[profile.rank.value] = profile.scrim_mmr
        self._track_peaks(profile)
        profile.season_mmr_delta += profile.scrim_mmr - before_mmr
        self._save()
        return profile

    def can_earn_trial(self, user_id: int, leaderboard_position: int | None) -> bool:
        profile = self.get(user_id)
        if profile.rank is None or next_rank(profile.rank) is None or profile.trial_rank is not None:
            return False
        return (profile.games_played >= 7 and leaderboard_position is not None and leaderboard_position <= 3) or profile.net_games >= 10

    def grant_trial(self, user_id: int) -> Rank | None:
        profile = self.get(user_id)
        nxt = next_rank(profile.rank) if profile.rank else None
        if nxt is None:
            return None
        profile.trial_rank = nxt
        profile.trial_votes.clear()
        self._save()
        return nxt

    def cast_trial_vote(self, target_id: int, voter_id: int, *, required_votes: int | None = None) -> tuple[bool, str]:
        required_votes = required_votes or PROMOTION_TRIAL_VOTES_REQUIRED
        target = self.get(target_id)
        voter = self.get(voter_id)
        if target_id == voter_id:
            return False, "You cannot vote for your own promotion trial."
        if target.rank is None or target.trial_rank != next_rank(target.rank):
            return False, "That player does not have an active promotion trial."
        if voter.rank != target.rank:
            return False, "Only players in the same rank can vote on this trial."
        if voter_id in target.trial_votes:
            return False, "You have already voted on this trial."
        target.trial_votes.add(voter_id)
        if len(target.trial_votes) >= required_votes:
            self.promote(target_id, target.trial_rank)
            target.trial_rank = None
            target.trial_votes.clear()
            self._save()
            return True, "Promotion trial passed."
        self._save()
        return True, f"Vote recorded ({len(target.trial_votes)}/{required_votes})."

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
        before_mmr = profile.effective_mmr
        self._ensure_season(profile)
        profile.rank = nxt
        profile.scrim_mmr = RANK_MMR[nxt]
        profile.mmr_by_rank[nxt.value] = profile.scrim_mmr
        profile.season_mmr_delta += profile.scrim_mmr - before_mmr
        self._track_peaks(profile)
        profile.games_played = 0
        profile.wins = 0
        profile.losses = 0
        profile.current_streak = 0
        profile.trial_rank = None
        profile.trial_votes.clear()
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
        profile.trial_rank = None
        profile.trial_votes.clear()
        self._save()
        return prv

    def demote(self, user_id: int, new_rank: Rank) -> PlayerProfile:
        profile = self.get(user_id)
        profile.rank = new_rank
        profile.games_played = 0
        profile.wins = 0
        profile.losses = 0
        profile.current_streak = 0
        profile.trial_rank = None
        profile.trial_votes.clear()
        self._save()
        return profile

    def promote(self, user_id: int, new_rank: Rank) -> PlayerProfile:
        profile = self.get(user_id)
        before_mmr = profile.effective_mmr
        self._ensure_season(profile)
        profile.rank = new_rank
        profile.scrim_mmr = RANK_MMR.get(new_rank, profile.effective_mmr)
        profile.mmr_by_rank[new_rank.value] = profile.scrim_mmr
        profile.season_mmr_delta += profile.scrim_mmr - before_mmr
        self._track_peaks(profile)
        profile.games_played = 0
        profile.wins = 0
        profile.losses = 0
        profile.current_streak = 0
        profile.trial_rank = None
        profile.trial_votes.clear()
        self._save()
        return profile

    def players_with_rank(self, rank: Rank) -> list[PlayerProfile]:
        return [replace(p, rank=rank, scrim_mmr=p.mmr_for_rank(rank))
                for p in self._players.values()
                if p.rank == rank or rank.value in p.mmr_by_rank]

    def all_profiles(self) -> list[PlayerProfile]:
        return list(self._players.values())

    def snapshot(self, user_id: int) -> dict:
        profile = self.get(user_id)
        return {
            "rank": profile.rank.value if profile.rank else None,
            "scrim_mmr": profile.effective_mmr,
            "mmr_by_rank": dict(profile.mmr_by_rank),
            "retired_rank_mmr": dict(profile.retired_rank_mmr),
            "games_played": profile.games_played,
            "wins": profile.wins,
            "losses": profile.losses,
            "current_streak": profile.current_streak,
            "best_win_streak": profile.best_win_streak,
            "peak_mmr": profile.peak_mmr,
            "career_games": profile.career_games,
            "career_wins": profile.career_wins,
            "career_losses": profile.career_losses,
            "season_key": profile.season_key,
            "season_games": profile.season_games,
            "season_wins": profile.season_wins,
            "season_losses": profile.season_losses,
            "season_mmr_delta": profile.season_mmr_delta,
            "season_peak_mmr": profile.season_peak_mmr,
            "season_history": profile.season_history.copy(),
            "trial_rank": profile.trial_rank.value if profile.trial_rank else None,
            "trial_votes": sorted(profile.trial_votes),
        }

    def restore_snapshot(self, user_id: int, snapshot: dict) -> PlayerProfile:
        profile = self.get(user_id)
        if snapshot.get("rank") == "E":
            snapshot = PlayerProfile.from_dict(user_id, snapshot).to_dict()
        profile.rank = Rank(snapshot["rank"]) if snapshot.get("rank") else None
        profile.scrim_mmr = int(snapshot["scrim_mmr"]) if snapshot.get("rank") == Rank.UNIVERSAL.value else max(0, int(snapshot["scrim_mmr"]))
        profile.mmr_by_rank = {str(k): (int(v) if str(k) == Rank.UNIVERSAL.value else max(0, int(v)))
                               for k, v in snapshot.get("mmr_by_rank", {}).items()}
        profile.retired_rank_mmr = {str(k): int(v) for k, v in snapshot.get("retired_rank_mmr", {}).items()}
        if profile.rank is not None and profile.rank.value not in profile.mmr_by_rank:
            profile.mmr_by_rank[profile.rank.value] = profile.scrim_mmr
        profile.games_played = int(snapshot.get("games_played", profile.games_played))
        profile.wins = int(snapshot.get("wins", profile.wins))
        profile.losses = int(snapshot.get("losses", profile.losses))
        profile.current_streak = int(snapshot.get("current_streak", profile.current_streak))
        profile.best_win_streak = int(snapshot.get("best_win_streak", profile.best_win_streak))
        profile.peak_mmr = int(snapshot.get("peak_mmr", profile.peak_mmr))
        profile.career_games = int(snapshot.get("career_games", profile.career_games))
        profile.career_wins = int(snapshot.get("career_wins", profile.career_wins))
        profile.career_losses = int(snapshot.get("career_losses", profile.career_losses))
        profile.season_peak_mmr = int(snapshot.get("season_peak_mmr", profile.effective_mmr))
        profile.season_key = snapshot.get("season_key", profile.season_key)
        profile.season_games = int(snapshot.get("season_games", profile.season_games))
        profile.season_wins = int(snapshot.get("season_wins", profile.season_wins))
        profile.season_losses = int(snapshot.get("season_losses", profile.season_losses))
        profile.season_mmr_delta = int(snapshot.get("season_mmr_delta", profile.season_mmr_delta))
        profile.season_history = {
            str(key): value for key, value in snapshot.get("season_history", profile.season_history).items()
            if isinstance(value, dict)
        }
        profile.trial_rank = Rank(snapshot["trial_rank"]) if snapshot.get("trial_rank") else None
        profile.trial_votes = {int(uid) for uid in snapshot.get("trial_votes", [])}
        self._save()
        return profile

