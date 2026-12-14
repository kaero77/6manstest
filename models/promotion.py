from dataclasses import dataclass

from models.player_store import PlayerProfile, PlayerStore
from models.ranks import Rank, auto_promo_threshold, next_rank


@dataclass(frozen=True)
class PromotionStatus:
    eligible: bool
    reason: str


def leaderboard_position(store: PlayerStore, profile: PlayerProfile) -> int | None:
    if profile.rank is None:
        return None
    peers = store.players_with_rank(profile.rank)
    if not peers:
        return 1
    peers.sort(key=lambda p: (p.effective_mmr, p.wins, p.net_games, -p.losses), reverse=True)
    for i, peer in enumerate(peers, start=1):
        if peer.user_id == profile.user_id:
            return i
    return None


def check_promotion_status(store: PlayerStore, profile: PlayerProfile) -> PromotionStatus:
    if profile.rank is None:
        return PromotionStatus(False, "No rank assigned.")

    nxt = next_rank(profile.rank)
    if nxt is None:
        return PromotionStatus(False, "Already at the highest rank (A).")

    threshold = auto_promo_threshold(profile.rank)
    remaining = threshold - profile.effective_mmr
    if remaining <= 0:
        reason = f"Eligible for auto-promotion to **Rank {nxt.value}**! Use `/autopromo`."
        return PromotionStatus(True, reason)

    reason = f"Auto-promotion at **{threshold} MMR** ({remaining} to go) -> Rank {nxt.value}."
    return PromotionStatus(False, reason)
