"""The "At risk" list under Event watch on /positions (row X2 part 2).

OWNER ORDER 2026-12-02 (MARS Upgrade Table row X2): "when a stock is in
negative already or near to stop hit, it should put that on open trades below
Event watch, with full details and recommendations as well" - then "Ship it".

Display only. It reads the rows the Positions page already built (live price,
stop, target, score, days held) and the position's own exit settings; it never
sells, never moves a stop, and no rule reads it. Each recommendation states
what the app's existing rules will do next and when; it is not a new rule.

"Near the stop" is a display threshold the owner did not set: NEAR_STOP_PCT
(2%, ASSUMED) and printed on the card so the owner can name another number.
"""
from __future__ import annotations

from typing import Optional

NEAR_STOP_PCT = 2.0        # ASSUMED display threshold: within 2% above the stop
TIME_EXIT_SOON_DAYS = 5    # ASSUMED display threshold: time limit within 5 days


def _gap_to_stop_pct(ltp: float, stop: float) -> Optional[float]:
    """How far the price sits ABOVE the stop, in % of the price (0 or less =
    at or under the stop)."""
    if not ltp or ltp <= 0 or not stop or stop <= 0:
        return None
    return (ltp - stop) / ltp * 100.0


def _money(x: float) -> str:
    return f"₹{x:,.2f}"


def assess(row: dict, near_stop_pct: float = NEAR_STOP_PCT) -> Optional[dict]:
    """One Positions row -> an At-risk entry, or None when it is neither below
    its buy price nor near its stop (or has no live price to judge by)."""
    if not row.get("ltp_available"):
        return None
    ltp = float(row.get("ltp") or 0.0)
    entry = float(row.get("entry_price") or 0.0)
    stop = float(row.get("stop_price") or 0.0)
    if ltp <= 0 or entry <= 0:
        return None
    gap = _gap_to_stop_pct(ltp, stop)
    below_buy = ltp < entry
    near_stop = gap is not None and gap <= near_stop_pct
    if not (below_buy or near_stop):
        return None

    pnl_pct = (ltp / entry - 1) * 100.0
    days, max_days = row.get("days_held"), row.get("max_hold_days")
    days_left = (max_days - days) if isinstance(days, int) and isinstance(max_days, int) else None
    score, floor = row.get("current_score"), row.get("decay_floor")
    score_exempt = bool(row.get("decay_exempt"))
    facts = []
    if below_buy:
        facts.append(f"{abs(pnl_pct):.1f}% below its buy price ({_money(entry)})")
    if gap is not None:
        facts.append(f"{gap:.1f}% above its stop ({_money(stop)})" if gap > 0
                     else f"at or under its stop ({_money(stop)})")
    if days_left is not None:
        facts.append(f"held {days} of {max_days} days")
    if score is not None and floor is not None:
        facts.append(f"score {score:.0f} vs floor {floor:.0f}"
                     + (" (no score sale for this holding)" if score_exempt else ""))

    # What the existing rules will do next, most urgent first.
    if gap is not None and gap <= 0:
        key = "stop_due"
        advice = (f"Its stop ({_money(stop)}) is already reached. The stop sells it on the "
                  f"next in-session check that has a live price; you can also sell it now.")
    elif near_stop:
        key = "near_stop"
        advice = (f"Only {gap:.1f}% above its stop. If the price falls that far, the stop sells "
                  f"it automatically at about {_money(stop)}; nothing to do unless you want "
                  f"out sooner.")
    elif (score is not None and floor is not None and not score_exempt
          and score <= floor + 5):
        key = "score_decay_soon"
        advice = (f"Losing, and its score ({score:.0f}) is within 5 points of its floor "
                  f"({floor:.0f}); a score sale is likely on a coming check.")
    elif days_left is not None and 0 <= days_left <= TIME_EXIT_SOON_DAYS:
        key = "time_exit_soon"
        advice = (f"Losing, and its time limit ends in {days_left} day(s); it is sold then "
                  f"if no other rule fires first.")
    else:
        key = "protected"
        advice = (f"Losing, but {gap:.1f}% above its stop: the stop and the danger checks "
                  f"protect it, and no sale rule is close yet."
                  if gap is not None else
                  "Losing; no stop level is recorded for it - check it by hand.")
    return {
        "ticker": row.get("ticker"), "category": row.get("category"),
        "sector": row.get("sector"), "qty": row.get("qty"),
        "entry_price": entry, "entry_date": row.get("entry_date"), "ltp": ltp,
        "ltp_live": bool(row.get("ltp_live")), "pnl": row.get("pnl"), "pnl_pct": pnl_pct,
        "stop_price": stop, "gap_to_stop_pct": gap,
        "target_price": row.get("target_price"), "to_target_pct": row.get("to_target_pct"),
        "days_held": days, "max_hold_days": max_days, "days_left": days_left,
        "current_score": score, "decay_floor": floor,
        "markers": [m.get("label") for m in (row.get("markers") or [])],
        "below_buy": below_buy, "near_stop": near_stop,
        "facts": facts, "advice": advice, "advice_key": key,
    }


def at_risk(rows: list, near_stop_pct: float = NEAR_STOP_PCT) -> dict:
    """{rows: worst first (closest to the stop), not_judged: tickers with no
    live price, near_stop_pct}."""
    out = [a for a in (assess(r, near_stop_pct) for r in rows) if a]
    out.sort(key=lambda a: (a["gap_to_stop_pct"] if a["gap_to_stop_pct"] is not None else 1e9,
                            a["pnl_pct"]))
    not_judged = sorted(r.get("ticker") for r in rows if not r.get("ltp_available"))
    return {"rows": out, "not_judged": not_judged, "near_stop_pct": near_stop_pct,
            "time_exit_soon_days": TIME_EXIT_SOON_DAYS}
