"""Row D41: the stock card's "re-value": one company's fair value with the owner's typed change.

The change lives in this one answer. It is not stored, and no target, stop, score or
trade reads it.
"""
from __future__ import annotations

import logging
import math

log = logging.getLogger(__name__)
LIMITS = {"sales_pct": (-90.0, 300.0), "margin_pp": (-50.0, 50.0)}
#: how the company is valued, when its sales do not enter
NO_SALES = {"book": "its book value", "nav": "its net asset value", "embedded_value": "its embedded value", "sotp": "the sum of its parts"}


def parse(values) -> tuple:
    """({sales_pct, margin_pp}, None), or (None, what is wrong)."""
    out = {}
    for key, name in (("sales_pct", "sales"), ("margin_pp", "margin")):
        raw = str(values.get(key) or "").strip().rstrip("%")
        try:
            n = float(raw) if raw else 0.0
        except ValueError:
            return None, f"The {name} change is not a number."
        low, high = LIMITS[key]
        if not math.isfinite(n) or not low <= n <= high:
            return None, f"The {name} change must be between {low:g} and {high:g}."
        out[key] = n
    if not any(out.values()):
        return None, "Type a change in sales or in margin."
    return out, None


def run(ticker: str, change: dict) -> dict:
    """{before, after, change_pct, price} or {why}. Two valuations of the same company, the second with the change."""
    from . import state
    from . import valuation_chain_view as chain
    busy = chain.busy_reason()
    if busy:
        return {"why": busy}
    cfg, p = state.cfg(), state.portfolio()
    try:
        before = chain.row_for(ticker, cfg, p)
        family = (before.get("range") or {}).get("family")
        if family in NO_SALES:
            return {"why": f"This company is valued on {NO_SALES[family]}, so a change in sales does not move it."}
        if (before.get("range") or {}).get("base") is None:
            return {"why": f"No fair value to change: {(before.get('range') or {}).get('why') or 'not enough data'}."}
        after = chain.row_for(ticker, cfg, p, typed_change=change)
        # a company valued at its average margin ignores a margin change: said, not hidden behind the sales
        alone = chain.row_for(ticker, cfg, p, typed_change={**change, "margin_pp": 0.0}) if change["sales_pct"] and change["margin_pp"] else before
    except Exception as e:                                  # noqa: BLE001
        log.exception("re-value %s", ticker)
        return {"why": f"The valuation did not finish ({type(e).__name__})."}
    a, b = before["range"], after.get("range") or {}
    if b.get("base") is None:
        return {"why": f"With this change there is no fair value: {b.get('why') or 'the numbers do not work out'}."}
    return {"before": a["base"], "after": b["base"], "low": b.get("low"), "high": b.get("high"), "price": before.get("price"),
            "price_date": before.get("price_date"), "change_pct": (b["base"] / a["base"] - 1) * 100 if a["base"] else None, "change": change,
            "margin_ignored": bool(change["margin_pp"]) and (alone.get("range") or {}).get("base") == b["base"]}
