"""Season keys and report helpers for manually managed competition seasons."""

import re
from datetime import UTC, datetime


def current_season_key(now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    now = now.astimezone(UTC)
    quarter = ((now.month - 1) // 3) + 1
    return f"{now.year}-Q{quarter}"


def season_values(profile) -> tuple[int, int, int, int]:
    """Return (games, wins, losses, MMR delta) for the active saved season."""
    return (
        profile.season_games,
        profile.season_wins,
        profile.season_losses,
        profile.season_mmr_delta,
    )


def is_season_key(value: str) -> bool:
    """Accept quarter labels or concise manual names such as Season-2."""
    if not isinstance(value, str) or not re.fullmatch(r"(?:\d{4}-Q[1-4]|[A-Za-z][A-Za-z0-9_-]{0,31})", value):
        return False
    return not value[:4].isdigit() or 2000 <= int(value[:4]) <= 9999


def season_standings(profiles, season_key: str, *, min_games: int = 5) -> list[dict]:
    """Build season rows from stored profile data, excluding tiny samples."""
    rows = []
    for profile in profiles:
        record = profile.season_history.get(season_key)
        if profile.season_key == season_key:
            record = {
                "games": profile.season_games,
                "wins": profile.season_wins,
                "losses": profile.season_losses,
                "mmr_delta": profile.season_mmr_delta,
                "peak_mmr": profile.season_peak_mmr,
                "final_mmr": profile.effective_mmr,
                "rank": profile.rank.value if profile.rank else None,
            }
        if not record or int(record.get("games", 0)) < min_games:
            continue
        games = int(record["games"])
        wins = int(record.get("wins", 0))
        losses = int(record.get("losses", 0))
        rows.append({
            "user_id": profile.user_id,
            "rank": record.get("rank"),
            "games": games,
            "wins": wins,
            "losses": losses,
            "win_rate": wins / games * 100,
            "mmr_delta": int(record.get("mmr_delta", 0)),
            "peak_mmr": int(record.get("peak_mmr", 0)),
            "final_mmr": int(record.get("final_mmr", profile.effective_mmr)),
        })
    return sorted(rows, key=lambda row: (-row["final_mmr"], -row["wins"], row["user_id"]))


def season_awards(rows: list[dict], *, min_games: int = 5) -> dict[str, list[dict]]:
    """Return tied provisional/current or final season award leaders."""
    eligible = [row for row in rows if row["games"] >= min_games]

    def tied(key: str, *, positive: bool = False) -> list[dict]:
        if not eligible:
            return []
        best = max(row[key] for row in eligible)
        if positive and best <= 0:
            return []
        return [row for row in eligible if row[key] == best]

    return {
        "top_mmr": tied("final_mmr"),
        "most_wins": tied("wins"),
        "best_win_rate": tied("win_rate"),
        "most_improved": tied("mmr_delta", positive=True),
    }
