"""Balanced MMR gain/loss based on team strength difference."""

BASE_MMR = 10
MIN_MMR = 7
MAX_MMR = 13
DIFF_CAP = 200


def calculate_mmr_delta(won: bool, team_avg: float, opponent_avg: float) -> int:
    """Return MMR change magnitude (7–13).

    Beating a higher-average team yields up to +13; beating a lower team yields +7.
    Losing to a higher-average team costs as little as -7; losing to a lower team costs -13.
    """
    diff = opponent_avg - team_avg
    factor = max(-1.0, min(1.0, diff / DIFF_CAP))
    if won:
        delta = round(BASE_MMR + factor * 3)
    else:
        delta = round(BASE_MMR - factor * 3)
    return max(MIN_MMR, min(MAX_MMR, delta))


def team_average_mmr(player_ids: list[int], mmr_by_id: dict[int, int]) -> float:
    if not player_ids:
        return 0.0
    return sum(mmr_by_id[pid] for pid in player_ids) / len(player_ids)
