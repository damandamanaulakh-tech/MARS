"""Position sizing — fixed rupees or ½-Kelly (owner order 2026-07-30).

The owner ran the numbers in docs/ALGO_V1_V2.md and chose **½-Kelly**:

    growth rate     P(book ever halves)
    ¼-Kelly   43.8%          0.78%
    ½-Kelly   75.0%         12.5%      <-- chosen
    1x Kelly 100.0%         50.0%
    2x Kelly    0.0%        100.0%

½-Kelly buys three-quarters of the maximum compound growth rate for a 12.5%
chance of ever halving the book, instead of full Kelly's 50%. Never go above
1x: 1.5x earns the same 75% as ½ while carrying 6x the ruin risk.

WHY THIS LIVES HERE AND NOT IN lens_v2.py: the engine is forbidden by test
from importing trading/lens_v2.py (the read-only research lens). The maths is
identical, so it lives in this module and BOTH import it — the engine to size
real paper trades, lens_v2 to display the v2 view.

THE HONEST CAVEAT, unchanged from the doc: Kelly needs an expected return, and
the expected return is built from an ASSUMED information coefficient
(cfg.kelly_ic, default 0.05). Kelly is famously fragile to that estimate —
which is exactly why the owner is at ½ and not 1x, and why every size is
clamped by cfg.kelly_max_pct and cfg.min_position_value before it can trade.
"""

from __future__ import annotations

import math
from typing import Optional

import pandas as pd

TRADING_DAYS = 252

# VIX size multiplier — the owner's ladder (formula decisions, 2026-11-26).
# (upper edge, multiplier): India VIX below the edge takes that multiplier;
# 25 and above takes the last. These are the owner's numbers, not measured
# ones; the test of them is research/vix_sizing_study/. Nothing reads this
# unless `cfg.vix_sizing_enabled` is switched on.
VIX_SIZE_BANDS = ((12.0, 1.15), (16.0, 1.00), (20.0, 0.80), (25.0, 0.65))
VIX_SIZE_TOP = 0.50


def vix_size_multiplier(vix) -> Optional[float]:
    """The size multiplier for an India VIX reading. None when the reading is
    missing or not a positive number: unknown, never assumed calm."""
    try:
        value = float(vix)
    except (TypeError, ValueError):
        return None
    if not (value > 0) or value != value or value == float("inf"):
        return None
    for edge, multiplier in VIX_SIZE_BANDS:
        if value < edge:
            return multiplier
    return VIX_SIZE_TOP


def apply_vix_multiplier(wanted: float, vix, *, slab: float = 0.0,
                         cap: Optional[float] = None) -> tuple[float, dict]:
    """Scale the size a buy wants by the VIX band (owner defaults, 26 Nov
    2026): never below the minimum ticket `slab` — or below `wanted` itself
    when that is already smaller, and a size of zero stays zero — and never
    above `cap`. An unknown VIX leaves the size alone and says so.

    Returns (size, record). The record is what the BUY journal stores."""
    wanted = float(wanted or 0.0)
    multiplier = vix_size_multiplier(vix)
    record = {"vix": (round(float(vix), 2) if multiplier is not None else None),
              "band": vix_band_label(vix), "multiplier": multiplier,
              "wanted": round(wanted, 0), "applied": False}
    if multiplier is None:
        return wanted, {**record, "size": round(wanted, 0),
                        "note": "India VIX unavailable: size left unchanged"}
    if wanted <= 0 or multiplier == 1.0:
        return wanted, {**record, "size": round(wanted, 0)}
    size = wanted * multiplier
    floor = min(wanted, float(slab or 0.0))
    limited = ""
    if size < floor:
        size, limited = floor, "minimum ticket"
    if cap is not None and float(cap) > 0 and size > float(cap):
        size, limited = max(min(float(cap), size), 0.0), "size cap"
    return size, {**record, "size": round(size, 0), "applied": size != wanted,
                  **({"limited_by": limited} if limited else {})}


def vix_band_label(vix) -> str:
    """The band a reading falls in, as the screens and the study name it."""
    try:
        value = float(vix)
    except (TypeError, ValueError):
        return "unknown"
    if not (value > 0) or value != value or value == float("inf"):
        return "unknown"
    lower = 0.0
    for edge, _ in VIX_SIZE_BANDS:
        if value < edge:
            return f"under {edge:g}" if lower == 0.0 else f"{lower:g} to under {edge:g}"
        lower = edge
    return f"{lower:g} and above"


def annual_vol(close: pd.Series, days: int = 63) -> float:
    """Realised annualised volatility from daily returns. 0 when too short."""
    if close is None:
        return 0.0
    r = close.pct_change().dropna().tail(days)
    if len(r) < 20:
        return 0.0
    return float(r.std() * math.sqrt(TRADING_DAYS))


def edge_estimate(score: float, close: pd.Series, ic: float = 0.05,
                  floor: float = 62.0) -> tuple[float, float]:
    """(mu, sigma): expected annual excess return and annual vol.

    Grinold: alpha = IC * sigma * z. The engine's 0-100 score becomes a
    z-score anchored on the LIVE entry floor, so a stock sitting exactly at
    the floor carries zero estimated edge — and therefore zero bet."""
    sig = annual_vol(close)
    if sig <= 0:
        return 0.0, 0.0
    z = (float(score) - float(floor)) / 30.0
    return float(ic * sig * z), sig


def kelly_fraction(mu: float, sigma: float, fraction: float = 0.5,
                   cap: float = 0.05) -> float:
    """Fraction of equity to bet: `fraction * mu / sigma^2`, capped.

    `cap` is a hard per-position ceiling as a share of equity — the backstop
    against a bad mu estimate turning into a concentrated bet."""
    if sigma <= 0 or mu <= 0:
        return 0.0
    return float(min(cap, fraction * mu / (sigma * sigma)))


def kelly_notional(cfg, equity: float, score: float,
                   close: pd.Series) -> tuple[float, dict]:
    """Rupee size for one candidate under ½-Kelly, plus a diagnostics dict
    for the journal so every sizing decision stays auditable."""
    ic = float(getattr(cfg, "kelly_ic", 0.05))
    frac = float(getattr(cfg, "kelly_fraction", 0.5))
    cap = float(getattr(cfg, "kelly_max_pct", 0.05))
    floor = float(getattr(cfg, "min_score_to_enter", 62.0))

    mu, sigma = edge_estimate(score, close, ic=ic, floor=floor)
    f = kelly_fraction(mu, sigma, fraction=frac, cap=cap)
    notional = f * float(equity)
    return notional, {
        "mode": "half_kelly" if abs(frac - 0.5) < 1e-9 else f"kelly_{frac:g}",
        "mu_pct": round(mu * 100, 3),
        "sigma_pct": round(sigma * 100, 2),
        "kelly_pct": round(f * 100, 3),
        "notional": round(notional, 0),
        "capped_at_max": bool(f >= cap - 1e-12 and mu > 0),
        "ic_assumed": ic,
        "floor": floor,
    }


def position_notional_for(cfg, equity: float, score: Optional[float] = None,
                          close: Optional[pd.Series] = None) -> tuple[float, dict]:
    """THE one sizing entry point. Returns (rupees, diagnostics).

    Kelly when the mode says so AND we have the inputs it needs; otherwise the
    fixed rupee size. Degrading to fixed is deliberate: a path that cannot
    estimate an edge must not guess one."""
    mode = str(getattr(cfg, "sizing_mode", "fixed")).lower()

    # Rows A20 / A21: a lower floor put to use in 'New strategy' lets in stocks at or
    # below the segment's own floor, the point the size is counted from. They get the
    # size of a buy without a score (the smallest), as its test counted them; every
    # other buy keeps the size it had.
    if score is not None and mode != "fixed":
        from .entry_rules import new_floor
        low = new_floor(cfg, getattr(cfg, "mode", ""))
        if low is not None and low <= float(score) <= float(getattr(cfg, "min_score_to_enter", 62.0)):
            notional, diag = position_notional_for(cfg, equity)
            return notional, {**diag, "reason": "let_in_by_new_strategy_floor"}

    # ---- SLAB MODEL (owner order 2026-09-10) -------------------------------
    # "no flat size to follow / so we can put 150000 slab as minimum and rest
    # on the score basis and your arithmetic".
    #
    # Size = Kelly on the live entry floor at the owner's m, floored at the
    # slab. Two deliberate behaviours, both stated to them:
    #   * a score AT the entry floor carries zero estimated edge, so it is
    #     SKIPPED (0.0) rather than opened at the slab — the slab is a floor
    #     under a real bet, never a reason to take a bet with no edge;
    #   * the slab only bites just above the floor (at 20% vol, scores 63-64);
    #     above that the score drives everything.
    if mode == "slab" and score is not None and close is not None:
        notional, diag = kelly_notional(cfg, equity, score, close)
        slab = float(getattr(cfg, "position_slab_value", 0.0) or 0.0)
        if notional <= 0:
            return 0.0, {**diag, "mode": "slab",
                         "reason": "no_estimated_edge_at_or_below_floor"}
        raw = notional
        if slab > 0 and notional < slab:
            notional = slab
        return notional, {**diag, "mode": "slab", "slab": slab,
                          "kelly_notional": round(raw, 0),
                          "slab_applied": bool(slab > 0 and raw < slab),
                          "notional": round(notional, 0)}
    if mode == "slab":
        # AUDIT F-12 (2026-10-02): "a score at the floor is skipped" held only
        # when price history came with it — without history a score of exactly
        # 62 got the full slab (rotation sizing, any caller with a score but
        # no frame). The floor rule does not need history, so it applies here
        # too. A call with NO score (the owner's own manual ticket) is
        # untouched: that is the owner's number, not a scored bet.
        floor = float(getattr(cfg, "min_score_to_enter", 62.0))
        if score is not None and float(score) <= floor:
            return 0.0, {"mode": "slab", "floor": floor,
                         "reason": "no_estimated_edge_at_or_below_floor"}
        # No score or no price history: cannot estimate an edge, so do not
        # guess one. The slab alone is the honest fallback, and the diagnostic
        # says which input was missing.
        slab = float(getattr(cfg, "position_slab_value", 0.0) or 0.0)
        if slab > 0:
            return slab, {"mode": "slab", "notional": slab, "slab": slab,
                          "reason": ("no_score" if score is None
                                     else "no_price_history")}
        return cfg.position_notional(equity), {
            "mode": "fixed", "notional": cfg.position_notional(equity),
            "reason": "slab_unset"}

    if mode in ("kelly", "half_kelly") and score is not None and close is not None:
        notional, diag = kelly_notional(cfg, equity, score, close)
        if notional > 0:
            return notional, diag
        return 0.0, {**diag, "reason": "no_estimated_edge"}
    return cfg.position_notional(equity), {"mode": "fixed",
                                           "notional": cfg.position_notional(equity)}
