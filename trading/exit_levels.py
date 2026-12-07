"""Read-only views of two check_exit rules (row X2, owner 2 Dec 2026).

`stop_hit` is check_exit's stop-loss rule alone (the early stop check sells on
it before re-scoring); `trail_level` is the price at which check_exit's
trailing stop sells (the At-risk list shows it).

They live here, not in trading/exits.py, because exits.py is a SEALED input of
three frozen research studies (sizing, re-entry and profit-protection,
2026-11-16): their CI replays hash its bytes and refuse a changed file ("no
retuning an opened holdout"). So check_exit stays byte-identical, and these two
copy its arithmetic; tests compare each with check_exit itself on a grid, so
the copies cannot drift from the rule they read.
"""
from __future__ import annotations

from .config import Config


def stop_hit(position, current_price: float, cfg: Config) -> bool:
    """Is this position's stop loss hit at this price? Exactly check_exit's
    stop rule: at or below the position's own stop price, or (no stop price
    stored) at or below cfg.stop_loss_pct from entry. False under buy-and-hold
    (check_exit turns the stop off there). Reads nothing else and changes
    nothing (check_exit also moves the peak; this does not)."""
    if getattr(cfg, "disable_exits", False):
        return False
    try:
        price = float(current_price)
    except (TypeError, ValueError):
        return False
    if not price > 0:
        return False
    entry = position.entry_price
    stop = (getattr(position, "stop_price", 0.0) or 0.0)
    ret = (price - entry) / entry if entry else 0.0
    return price <= stop if stop > 0 else ret <= cfg.stop_loss_pct


def trail_level(position, current_price: float, current_score, cfg: Config, *,
                score_available: bool = True, entry_score_comparable: bool = True):
    """The price at which check_exit's trailing stop sells this position, or
    None when the trail is not armed (peak not above the buy price) or exits
    are off. Same peak, same 0.6 tighten when the score fell 15+ points below
    the entry score, Ocean never tightened. Reads only; never moves the peak."""
    if getattr(cfg, "disable_exits", False):
        return None
    entry = position.entry_price
    try:
        peak = max(float(position.peak_price or 0.0), float(current_price))
    except (TypeError, ValueError):
        return None
    if not entry or peak <= entry:
        return None
    ocean = "ocean" in (getattr(position, "tags", None) or [])
    trail_pct = cfg.trailing_stop_pct
    if (score_available and entry_score_comparable and not ocean
            and current_score is not None
            and current_score < (position.entry_score - 15.0)):
        trail_pct *= 0.6
    return peak * (1 + trail_pct)
