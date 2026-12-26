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

    if profile.rank in {Rank.S, Rank.X}:
        return PromotionStatus(False, f"Rank {profile.rank.value} is an RLCS classification assigned by staff and does not use A–E progression.")

    nxt = next_rank(profile.rank)
    if nxt is None:
        return PromotionStatus(False, "Already at the highest rank (A).")

    threshold = auto_promo_threshold(profile.rank)
    remaining = threshold - profile.effective_mmr
    if remaining <= 0:
        reason = f"Promotion threshold reached for **Rank {nxt.value}**. An admin can apply it with `/autopromo`."
        return PromotionStatus(True, reason)

    if profile.trial_rank == nxt:
        from models.ranks import PROMOTION_TRIAL_VOTES_REQUIRED

        votes_left = max(0, PROMOTION_TRIAL_VOTES_REQUIRED - len(profile.trial_votes))
        return PromotionStatus(
            False,
            f"Promotion trial to **Rank {nxt.value}** is active — **{len(profile.trial_votes)}/{PROMOTION_TRIAL_VOTES_REQUIRED}** votes recorded ({votes_left} needed).",
        )

    position = leaderboard_position(store, profile)
    if store.can_earn_trial(profile.user_id, position):
        return PromotionStatus(
            False,
            f"Eligible for a promotion trial to **Rank {nxt.value}**; an admin can start peer voting with `/granttrial`.",
        )

    reason = f"Auto-promotion at **{threshold} MMR** ({remaining} to go) -> Rank {nxt.value}."
    return PromotionStatus(False, reason)

