"""Derived player achievements; these never require separate persistence."""

from dataclasses import dataclass

from models.player_store import PlayerProfile
from models.ranks import Rank


@dataclass(frozen=True)
class Achievement:
    name: str
    description: str


def unlocked_achievements(
    profile: PlayerProfile,
    pair_stats: dict[str, list[dict]] | None = None,
) -> list[Achievement]:
    wins = profile.career_wins
    games = profile.career_games
    unlocked: list[Achievement] = []
    milestones = (
        (wins >= 1, "First Win", "Win your first recorded match."),
        (wins >= 10, "Double Digits", "Win 10 recorded matches."),
        (wins >= 50, "Veteran Winner", "Win 50 recorded matches."),
        (games >= 100, "Centurion", "Play 100 recorded matches."),
        (profile.best_win_streak >= 5, "On a Roll", "Reach a five match win streak."),
        (profile.peak_mmr >= 1800, "Grand Champion", "Reach a peak of 1800 MMR."),
        (profile.rank == Rank.S, "RLCS S", "Receive the S competitive classification."),
        (profile.rank == Rank.X, "RLCS X", "Receive the X competitive classification."),
        (any(row["games"] >= 5 and row["win_rate"] >= 80 for row in (pair_stats or {}).get("teammates", [])),
         "Duo Chemistry", "Win at least 80% of five or more recorded matches with a teammate."),
        (any(row["games"] >= 5 and row["win_rate"] >= 80 for row in (pair_stats or {}).get("opponents", [])),
         "Rivalry Winner", "Win at least 80% of five or more recorded matches against an opponent."),
    )
    for achieved, name, description in milestones:
        if achieved:
            unlocked.append(Achievement(name, description))
    return unlocked

