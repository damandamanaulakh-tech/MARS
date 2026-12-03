"""Per-category cash budgets — owner orders 2026-10-04 and 2026-11-21.

"fix it so all 5 categories get cash", with the split the owner picked:
The original split is superseded by Momentum 30%, Intraday 10%, Short 24%,
Swing 24%, Positional 10%, Ocean 2% (100% of deployable equity).

WHY: the 09:20 rotation scans momentum first. A replay of the live machine on
a strong week (2024-01, real engine code over the committed panel) opened 46
momentum trades and none in the other four categories — momentum had spent
the cash before they were scanned. A share per category is the only way the
later passes ever see money on a day momentum finds plenty to buy.

THE RULES, each stated to the owner before it was built:
  * A share is a fraction of the DEPLOYABLE capital — equity times
    (1 - regime reserve), the same cap `risk.can_open` already enforces. In a
    correction the 20% reserve shrinks all six shares alike; none starves.
  * Positions count at ENTRY cost (qty x entry price), the convention the
    deploy cap uses, so the two limits can never disagree about what is spent.
  * A share a category does not use stays as cash. It is never lent to
    another category: a quiet intraday day does not hand momentum more.
  * Ocean spends its 2% share; its own slot ceiling and ticket also apply.
    OWNER ORDER 2026-12-02: when an Ocean reserve is set
    (cfg.ocean_reserve_pct), that pool of the book replaces the 2% share and
    no other segment may spend it - see ocean_pool below.
  * A position's category is the trade category it was opened under
    (`PaperPosition.mode`). A blank mode is momentum, the same reading the
    boot retag uses; an unknown mode belongs to no budget.
  * OWNER ORDER 2026-11-03 supersedes the separate owner bucket: positions
    opened by the owner spend the share of their stored strategy mode, just
    like automatic entries. Owner tags identify the entry source only.
    Existing positions are counted without moving cash or forcing a sale;
    an overfull segment has no room for further entries until room returns.

Pure arithmetic, no I/O. Risk, entry validation and every allocation page
read the same six segment totals.
"""
from __future__ import annotations

from typing import Iterable, Optional

MOMENTUM = "nifty200_momentum"
OCEAN = "ocean"
# Historical token only; new positions are never classified into this bucket.
OWNER = "owner"
OWNER_TAGS = ("owner_pick", "buy_desk")

# Category -> the Config field holding its share. Order = the 09:20 rotation.
SHARE_FIELDS: dict[str, str] = {
    MOMENTUM: "budget_share_momentum",
    "intraday": "budget_share_intraday",
    "short": "budget_share_short",
    "swing": "budget_share_swing",
    "positional": "budget_share_positional",
    OCEAN: "budget_share_ocean",
}

LABELS: dict[str, str] = {
    MOMENTUM: "Momentum",
    "intraday": "Intraday",
    "short": "Short",
    "swing": "Swing",
    "positional": "Positional",
    OCEAN: "Ocean",
}

# Persisted with all six settings in a single Mongo document update. A later
# deliberate owner edit is retained; this order is not forced on every boot.
OWNER_ALLOCATION_MARKER = "allocation_order_2026_11_21"
OWNER_SHARES = {
    MOMENTUM: 0.30, "intraday": 0.10, "short": 0.24,
    "swing": 0.24, "positional": 0.10, OCEAN: 0.02,
}
# Ocean is a separate automatic engine, not an extra manual strategy option.
OWNER_SEGMENTS = tuple(c for c in SHARE_FIELDS if c != OCEAN)


def enabled(cfg) -> bool:
    return bool(getattr(cfg, "category_budgets_enabled", False))


def category_of(pos) -> str:
    """Strategy allocation, independent of who opened the position.

    Ocean tags identify its share even on older momentum-mode positions.
    Legacy blank modes retain the
    existing Momentum fallback; unknown modes remain visible as unclassified
    budget rows rather than silently claiming another strategy's money.
    """
    tags = getattr(pos, "tags", None) or []
    if OCEAN in tags:
        return OCEAN
    mode = (getattr(pos, "mode", "") or "").strip()
    return mode or MOMENTUM


def is_owner(pos) -> bool:
    """Entry provenance only: an owner BUY, limit fill or (before 3 Dec 2026) Buy Desk entry."""
    return any(t in (getattr(pos, "tags", None) or []) for t in OWNER_TAGS)


def capped_segments(cfg) -> tuple:
    """Segments that still carry a total-capital ceiling.

    OWNER DECISION 2026-11-30: "apart from the Intrday & Ocean there will be
    no bar for fixed capital use in total". A segment outside this tuple has
    NO ceiling - share()/limit()/room() all read None for it, which every
    caller already treats as "no budget applies". A config with the field
    absent keeps the pre-2026-11-30 behaviour, every segment barred, so an
    older stored config cannot silently lose its bars.
    """
    raw = getattr(cfg, "budget_capped_segments", None)
    if raw is None:
        return tuple(SHARE_FIELDS)
    return tuple(str(c).strip() for c in raw if str(c).strip())


def is_capped(cfg, category: Optional[str]) -> bool:
    """Does a total-capital ceiling apply to this segment at all?"""
    return bool(category) and category in capped_segments(cfg)


def configured_share(cfg, category: Optional[str]) -> Optional[float]:
    """The fraction STORED for this segment, whether or not a bar applies.

    Two questions were one until 2026-11-30: "what share is configured?" and
    "does a ceiling apply?". share() answers the second (None = no bar);
    this answers the first, so the allocation the owner typed - and the boot
    migration that stores it - can still be read and pinned for a segment
    whose bar is switched off, and a screen can show "30%, inactive".
    """
    if category is None:
        return None
    field = SHARE_FIELDS.get(category)
    if field is None:
        return None
    try:
        v = float(getattr(cfg, field, 0.0) or 0.0)
    except (TypeError, ValueError):
        v = 0.0
    return max(0.0, v)


def configured_total(cfg) -> float:
    """Sum of all six STORED shares - the owner's allocation as typed."""
    return float(sum((configured_share(cfg, c) or 0.0) for c in SHARE_FIELDS))


def share(cfg, category: Optional[str]) -> Optional[float]:
    """This category's fraction of deployable capital, or None when no
    budget applies (switched off, an unknown category, or a segment the
    owner has freed from the total-capital bar - see capped_segments)."""
    if not enabled(cfg) or category is None:
        return None
    field = SHARE_FIELDS.get(category)
    if field is None:
        return None
    if category not in capped_segments(cfg):
        return None
    try:
        v = float(getattr(cfg, field, 0.0) or 0.0)
    except (TypeError, ValueError):
        v = 0.0
    return max(0.0, v)


def used(positions: Iterable, category: str) -> float:
    """Rupees this category has deployed, at entry cost."""
    return float(sum(float(p.qty) * float(p.entry_price)
                     for p in positions if category_of(p) == category))


def deployable(cfg, base_capital: float) -> float:
    reserve = float(getattr(cfg, "cash_reserve_pct", 0.0) or 0.0)
    return max(0.0, float(base_capital)) * (1.0 - reserve)


# OWNER ORDER 2026-12-02: the Ocean reserve. "consider 5% of capital for
# this ... infact do in the app too", then "Kept for Ocean dips" and "25 lac
# yes ... at one time only one thing will happen and it can use full that
# time". One pool, a fraction of the book, held back from every other
# segment; Ocean spends it in whatever market state is current. While it is
# set it REPLACES Ocean's 2% share (it is Ocean's ceiling, of the book, not
# of the deployable capital, so a panic's 40% reserve does not shrink it).
OCEAN_RESERVE_MAX = 0.50        # a typo can never hold back most of the book


def ocean_reserve_fraction(cfg) -> float:
    """The Ocean reserve as a fraction of the book; 0 = none (the default)."""
    try:
        v = float(getattr(cfg, "ocean_reserve_pct", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if v != v or v <= 0:            # NaN or not set
        return 0.0
    return min(v, OCEAN_RESERVE_MAX)


def ocean_pool(cfg, base_capital: float) -> float:
    """Rupees held for Ocean: the reserve fraction of the book."""
    return ocean_reserve_fraction(cfg) * max(0.0, float(base_capital or 0.0))


def ocean_unspent(cfg, positions: dict, base_capital: float) -> float:
    """The part of the pool Ocean has not spent: cash no other segment may use."""
    pool = ocean_pool(cfg, base_capital)
    if pool <= 0:
        return 0.0
    return max(0.0, pool - used(positions.values(), OCEAN))


def limit(cfg, category: str, base_capital: float) -> Optional[float]:
    if category == OCEAN and ocean_reserve_fraction(cfg) > 0:
        return ocean_pool(cfg, base_capital)
    s = share(cfg, category)
    if s is None:
        return None
    return s * deployable(cfg, base_capital)


def room(cfg, positions: dict, category: Optional[str],
         base_capital: float) -> Optional[float]:
    """Rupees this category may still deploy. None = no budget applies.
    Never negative: an over-full category reads 0."""
    lim = limit(cfg, category, base_capital) if category else None
    if lim is None:
        return None
    return max(0.0, lim - used(positions.values(), category))


def min_open(cfg) -> float:
    """Smallest new trade a budget remainder may fund. Under slab sizing the
    slab is the floor of every scan trade (owner order 2026-09-10), so a
    remainder under it is a full budget, never a dust position."""
    if str(getattr(cfg, "sizing_mode", "")).lower() == "slab":
        return float(getattr(cfg, "position_slab_value", 0.0) or 0.0)
    return 0.0


def usage(cfg, positions: dict, base_capital: float) -> list[dict]:
    """One row per category for the Risk page, in rotation order."""
    vals = list(positions.values())
    rows = []
    for cat in SHARE_FIELDS:
        pool_row = cat == OCEAN and ocean_reserve_fraction(cfg) > 0
        s = ocean_reserve_fraction(cfg) if pool_row else share(cfg, cat)
        lim = limit(cfg, cat, base_capital)
        u = used(vals, cat)
        rows.append({
            "category": cat,
            "label": LABELS[cat],
            "share": s,
            # True: `share` is the Ocean reserve, a fraction of the BOOK
            # (owner order 2026-12-02), not of the deployable capital
            "reserve": pool_row,
            "limit": lim,
            "used": u,
            "left": None if lim is None else max(0.0, lim - u),
            "open": sum(1 for p in vals if category_of(p) == cat),
            "over_limit": None if lim is None else max(0.0, u - lim),
            "full": (lim is not None and lim - u < max(min_open(cfg), 1.0)),
        })
    return rows


def share_total(cfg) -> float:
    """Sum of the shares that still BAR a segment. Since 2026-11-30 the freed
    segments read None, so this is no longer "the whole book allocated" - it
    is the ring-fenced part, and the screens must say so rather than imply
    the remainder is unspendable."""
    return float(sum((share(cfg, c) or 0.0) for c in SHARE_FIELDS))


def uncapped_labels(cfg) -> list:
    """Labels of the segments with no total-capital ceiling, rotation order."""
    return [LABELS[c] for c in SHARE_FIELDS if c not in capped_segments(cfg)]
