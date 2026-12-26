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


def party_fits(players: list[QueuedPlayer], capacity: int) -> bool:
    """Can intact parties fit in two teams, allowing future solo players?"""
    sizes = {}
    for p in players:
        key = ("party", p.party_id) if p.party_id is not None else ("solo", p.user_id)
        sizes[key] = sizes.get(key, 0) + 1
    totals = {0}
    for size in sizes.values():
        totals |= {n + size for n in totals if n + size <= capacity}
    return any(len(players) - n <= capacity for n in totals)


def valid_splits(players: list[QueuedPlayer]):
    for combo in itertools.combinations(players, len(players) // 2):
        ids = {p.user_id for p in combo}
        others = [p for p in players if p.user_id not in ids]
        parties = {p.party_id for p in combo if p.party_id is not None}
        if not any(p.party_id in parties for p in others):
            yield BalancedMatch(list(combo), others)


def balance_teams(players: list[QueuedPlayer]) -> BalancedMatch:
    """Pick the team split with the smallest total MMR difference."""
    if len(players) % 2 != 0:
        raise ValueError("Player count must be even")

    best: BalancedMatch | None = None
    for match in valid_splits(players):
        if best is None or match.mmr_diff < best.mmr_diff:
            best = match

    if best is None:
        raise ValueError("Could not balance teams")
    return best
