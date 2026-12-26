"""Calendar-quarter season helpers for player statistics."""

from datetime import UTC, datetime


def current_season_key(now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    now = now.astimezone(UTC)
    quarter = ((now.month - 1) // 3) + 1
    return f"{now.year}-Q{quarter}"


def season_values(profile) -> tuple[int, int, int, int]:
    """Return (games, wins, losses, MMR delta), zeroing stale seasons."""
    if profile.season_key != current_season_key():
        return (0, 0, 0, 0)
    return (
        profile.season_games,
        profile.season_wins,
        profile.season_losses,
        profile.season_mmr_delta,
    )
