from enum import Enum


class Rank(str, Enum):
    E = "E"
    D = "D"
    C = "C"
    B = "B"
    A = "A"
    S = "S"  # legacy — no longer assigned via rank check
    X = "X"  # legacy — no longer assigned via rank check


RANK_MMR: dict[Rank, int] = {
    Rank.E: 1000,
    Rank.D: 1200,
    Rank.C: 1400,
    Rank.B: 1600,
    Rank.A: 1800,
    Rank.S: 1950,
    Rank.X: 2100,
}

PROMOTION_ORDER: list[Rank] = [Rank.E, Rank.D, Rank.C, Rank.B, Rank.A]

AUTO_PROMO_MMR = 150
AUTO_DEMOTE_MMR = 150
PROMOTION_TRIAL_VOTES_REQUIRED = 3

RANK_RULES_TEXT = """**6 MANS RANKS**

**1800+** - @Rank A
**1600-1799** - @Rank B
**1400-1599** - @Rank C
**1200-1399** - @Rank D
**Below 1200** - @Rank E

**RLCS CLASSIFICATIONS**

* **S** — Consistent Top 8 or one Top 4 (assigned by staff)
* **X** — Consistent Top 12 or one Top 8 (assigned by staff)

Rank checks are only allowed **once**.
Playing 6-mans changes your MMR and advances or demotes your A–E rank. Promotion trials use peer votes; S/X are assigned by staff.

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
    if mmr >= 1800:
        return Rank.A
    if mmr >= 1600:
        return Rank.B
    if mmr >= 1400:
        return Rank.C
    if mmr >= 1200:
        return Rank.D
    return Rank.E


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
    return [(r.value, r.value) for r in PROMOTION_ORDER]

