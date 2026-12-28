from enum import Enum


class Rank(str, Enum):
    UNIVERSAL = "UNIVERSAL"
    D = "D"
    C = "C"
    B = "B"
    A = "A"
    S = "S"  # legacy — no longer assigned via rank check
    X = "X"  # legacy — no longer assigned via rank check


RANK_MMR: dict[Rank, int] = {
    Rank.UNIVERSAL: 0,
    Rank.D: 1100,
    Rank.C: 1300,
    Rank.B: 1550,
    Rank.A: 1750,
    Rank.X: 1850,
    Rank.S: 2000,
}

PROMOTION_ORDER: list[Rank] = [Rank.D, Rank.C, Rank.B, Rank.A]

AUTO_PROMO_MMR = 150
AUTO_DEMOTE_MMR = 150
PROMOTION_TRIAL_VOTES_REQUIRED = 3

RANK_RULES_TEXT = """**6 MANS RANKS**

**2000+** - @Rank S
**1850-1999** - @Rank X
**1750-1849** - @Rank A
**1550-1749** - @Rank B
**1300-1549** - @Rank C
**1100-1299** - @Rank D
**Universal queue** - open to players of every rank; queue MMR starts at **0** and can go negative.

**RLCS CLASSIFICATIONS**

* **S** — Consistent Top 8 or one Top 4 (assigned by staff)
* **X** — Consistent Top 12 or one Top 8 (assigned by staff)
* **A** — Consistent Top 17 or one Top 12 (assigned by staff)
* **B** — Consistent Top 32 or one Top 17 (assigned by staff)
* Consistent means meeting the placement in **3 of 6 events in the season**. Subs, managers, and coaches do not count.

Rank checks use the MMR ranges above. Staff can assign an RLCS placement classification after verifying the player's event results.

**AUTO PROMOTION & DEMOTION**

* Reach **+150 MMR** above your current rank floor to auto-promote.
* Drop **-150 MMR** below your current rank floor to auto-demote.
* On promotion you are placed at the **starting MMR** of the next rank.
* On demotion your MMR is unchanged (you keep the MMR you earned).
* MMR thresholds trigger automatic promotion and demotion after match results. Admins can use `/autopromo` to apply a manual promotion.

**MMR CHANGES**

* Wins and losses adjust MMR by **7–13** based on team strength.
* Beating a higher-average team earns more; losing to one costs less.

**RULES**

* Boosting or throw attempts will result in an immediate ban.
* Staff reserve the right to request replays for suspicious MMR gains.
* Respect your teammates and opponents."""


def mmr_to_rank(mmr: int) -> Rank:
    if mmr >= RANK_MMR[Rank.S]:
        return Rank.S
    if mmr >= RANK_MMR[Rank.X]:
        return Rank.X
    if mmr >= RANK_MMR[Rank.A]:
        return Rank.A
    if mmr >= RANK_MMR[Rank.B]:
        return Rank.B
    if mmr >= RANK_MMR[Rank.C]:
        return Rank.C
    if mmr >= RANK_MMR[Rank.D]:
        return Rank.D
    return Rank.UNIVERSAL


def next_rank(rank: Rank) -> Rank | None:
    try:
        idx = PROMOTION_ORDER.index(rank)
    except ValueError:
        return None
    if idx + 1 >= len(PROMOTION_ORDER):
        return None
    return PROMOTION_ORDER[idx + 1]


def prev_rank(rank: Rank) -> Rank | None:
    try:
        idx = PROMOTION_ORDER.index(rank)
    except ValueError:
        return None
    if idx - 1 < 0:
        return None
    return PROMOTION_ORDER[idx - 1]


def auto_promo_threshold(rank: Rank) -> int:
    return RANK_MMR[rank] + AUTO_PROMO_MMR


def auto_demote_threshold(rank: Rank) -> int:
    return RANK_MMR[rank] - AUTO_DEMOTE_MMR


def rank_choices() -> list[tuple[str, str]]:
    return [(rank.value.title(), rank.value) for rank in
            (Rank.UNIVERSAL, Rank.D, Rank.C, Rank.B, Rank.A)]


def queue_rank_choices() -> list[tuple[str, str]]:
    """Ranks that can have a dedicated queue and MMR leaderboard."""
    return [(rank.value.title(), rank.value) for rank in
            (Rank.UNIVERSAL, Rank.D, Rank.C, Rank.B, Rank.A, Rank.X, Rank.S)]
