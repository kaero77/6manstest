import itertools
from dataclasses import dataclass

from models.queue import QueuedPlayer


@dataclass(frozen=True)
class BalancedMatch:
    team_a: list[QueuedPlayer]
    team_b: list[QueuedPlayer]

    @property
    def mmr_diff(self) -> int:
        a_total = sum(p.mmr for p in self.team_a)
        b_total = sum(p.mmr for p in self.team_b)
        return abs(a_total - b_total)


def balance_teams(players: list[QueuedPlayer]) -> BalancedMatch:
    """Pick the team split with the smallest total MMR difference."""
    if len(players) % 2 != 0:
        raise ValueError("Player count must be even")

    team_size = len(players) // 2
    best: BalancedMatch | None = None

    for combo in itertools.combinations(players, team_size):
        team_a = list(combo)
        team_a_ids = {p.user_id for p in team_a}
        team_b = [p for p in players if p.user_id not in team_a_ids]
        match = BalancedMatch(team_a=team_a, team_b=team_b)
        if best is None or match.mmr_diff < best.mmr_diff:
            best = match

    if best is None:
        raise ValueError("Could not balance teams")
    return best
