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

Review of 7 Dec (three readers, each finding upheld by three skeptics): the
advice now follows check_exit's own order - stop, trailing stop
(exits.trail_level, pinned against check_exit), score below its floor, a time
limit already reached - and names the 15:25 square-off for intraday holdings;
a yfinance daily close is labelled as such and never called "reached" as if it
were tradable; holdings with no price are named even when nothing else is at
risk.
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


def _gap_pct(ltp: float, level) -> Optional[float]:
    """How far the price sits ABOVE a sale level, in % of the price."""
    if level is None:
        return None
    try:
        level = float(level)
    except (TypeError, ValueError):
        return None
    return _gap_to_stop_pct(ltp, level)


_PRICE_NOTE = {"live": "", "delayed": " (1-minute delayed)",
               "daily_close": " (last daily close, not a live price)",
               "unknown": " (not a live price)"}


def assess(row: dict, near_stop_pct: float = NEAR_STOP_PCT) -> Optional[dict]:
    """One Positions row -> an At-risk entry, or None when it is neither below
    its buy price nor near its stop (or has no live price to judge by).

    The advice follows check_exit's own order (stop, trailing stop, score,
    time limit) and the 15:25 square-off for intraday holdings, so the card
    never says "no sale rule is close" while one is already due (review of
    7 Dec: the trailing stop and a passed time limit were missed)."""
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

    trail = row.get("trail_level")
    trail = float(trail) if isinstance(trail, (int, float)) and trail > 0 else None
    trail_gap = _gap_pct(ltp, trail)
    kind = row.get("price_kind") or ("live" if row.get("ltp_live") else "unknown")
    tradable = kind in ("live", "delayed")
    price_note = _PRICE_NOTE.get(kind, _PRICE_NOTE["unknown"])
    pnl_pct = (ltp / entry - 1) * 100.0
    days, max_days = row.get("days_held"), row.get("max_hold_days")
    days_left = (max_days - days) if isinstance(days, int) and isinstance(max_days, int) else None
    score, floor = row.get("current_score"), row.get("decay_floor")
    score_exempt = bool(row.get("decay_exempt"))
    intraday = row.get("mode") == "intraday"
    close = row.get("intraday_close") or {}
    peak = row.get("peak_price")

    facts = []
    if below_buy:
        facts.append(f"{abs(pnl_pct):.1f}% below its buy price ({_money(entry)})")
    if gap is not None:
        facts.append(f"{gap:.1f}% above its stop ({_money(stop)})" if gap > 0
                     else f"at or under its stop ({_money(stop)})")
    if trail is not None:
        facts.append((f"{trail_gap:.1f}% above its trailing stop ({_money(trail)})" if trail_gap > 0
                      else f"at or under its trailing stop ({_money(trail)})")
                     + (f", peak {_money(float(peak))}" if isinstance(peak, (int, float)) else ""))
    if days_left is not None:
        facts.append(f"held {days} of {max_days} days")
    if score is not None and floor is not None:
        facts.append(f"score {score:.0f} vs floor {floor:.0f}"
                     + (" (no score sale for this holding)" if score_exempt else ""))
    if intraday and close.get("label"):
        facts.append(close["label"])

    # The next sale level above the price: the higher of the stop and the
    # trailing stop (check_exit sells on whichever the price reaches first).
    levels = [(lvl, name) for lvl, name in ((stop if stop > 0 else None, "stop"),
                                             (trail, "trailing stop")) if lvl]
    level, level_name = max(levels) if levels else (None, None)
    level_gap = _gap_pct(ltp, level)

    def due(what: str, price: float) -> str:
        if tradable:
            return (f"Its {what} ({_money(price)}) is already reached. The {what} sells it on "
                    f"the next in-session check that has a live price; you can also sell it now.")
        return (f"Its last price{price_note} is at or under its {what} ({_money(price)}). The "
                f"{what} sells it on the next in-session check if a live price is also at or "
                f"under it.")

    # What the existing rules will do next, in check_exit's order.
    if gap is not None and gap <= 0:
        key, advice = "stop_due", due("stop", stop)
    elif trail_gap is not None and trail_gap <= 0:
        key, advice = "trail_due", due("trailing stop", trail)
    elif (score is not None and floor is not None and not score_exempt and score < floor):
        key = "score_decay_due"
        advice = (f"Its score ({score:.0f}) is below its floor ({floor:.0f}): a score sale is "
                  f"due on the next in-session check.")
    elif days_left is not None and days_left <= 0:
        key = "time_exit_due"
        advice = (f"Its time limit ({max_days} days) is reached: it is sold on the next "
                  f"in-session check if no other rule sells it first.")
    elif intraday and close:
        key = "intraday_square_off"
        advice = (("Its 15:25 IST square-off is overdue; it is retried on the next check "
                   "that has a live price.") if close.get("overdue") else
                  ("It is squared off by 15:25 IST today if its "
                   + (f"{level_name} ({_money(level)}, {level_gap:.1f}% away)" if level else "stop")
                   + " does not sell it first."))
    elif level_gap is not None and level_gap <= near_stop_pct:
        key = "near_stop" if level_name == "stop" else "near_trail"
        advice = (f"Only {level_gap:.1f}% above its {level_name}. If the price falls that far, "
                  f"the {level_name} sells it automatically at about {_money(level)}; you can "
                  f"also sell it sooner.")
    elif (score is not None and floor is not None and not score_exempt
          and score <= floor + 5):
        key = "score_decay_soon"
        advice = (f"Losing, and its score ({score:.0f}) is within 5 points of its floor "
                  f"({floor:.0f}); a score sale is likely on a coming check.")
    elif days_left is not None and 0 < days_left <= TIME_EXIT_SOON_DAYS:
        key = "time_exit_soon"
        advice = (f"Losing, and its time limit ends in {days_left} day(s); it is sold then "
                  f"if no other rule fires first.")
    else:
        key = "protected"
        advice = (f"Losing, but {level_gap:.1f}% above its {level_name} ({_money(level)}): "
                  f"the {level_name} and the danger checks protect it, and no other sale "
                  f"rule is close yet."
                  if level_gap is not None else
                  "Losing; no stop level is recorded for it - check it by hand.")
    return {
        "ticker": row.get("ticker"), "category": row.get("category"),
        "sector": row.get("sector"), "qty": row.get("qty"),
        "entry_price": entry, "entry_date": row.get("entry_date"), "ltp": ltp,
        "ltp_live": bool(row.get("ltp_live")), "price_kind": kind, "price_note": price_note,
        "pnl": row.get("pnl"), "pnl_pct": pnl_pct,
        "stop_price": stop, "gap_to_stop_pct": gap,
        "trail_level": trail, "gap_to_trail_pct": trail_gap,
        "sale_level": level, "sale_level_name": level_name, "gap_to_sale_pct": level_gap,
        "target_price": row.get("target_price"), "to_target_pct": row.get("to_target_pct"),
        "days_held": days, "max_hold_days": max_days, "days_left": days_left,
        "current_score": score, "decay_floor": floor,
        "markers": [m.get("label") for m in (row.get("markers") or [])],
        "below_buy": below_buy, "near_stop": near_stop,
        "due": key.endswith("_due"),
        "facts": facts, "advice": advice, "advice_key": key,
    }


def at_risk(rows: list, near_stop_pct: float = NEAR_STOP_PCT) -> dict:
    """{rows: worst first (closest to the next sale level: the stop or the
    trailing stop), not_judged: tickers with no live price, near_stop_pct}."""
    out = [a for a in (assess(r, near_stop_pct) for r in rows) if a]
    out.sort(key=lambda a: (a["gap_to_sale_pct"] if a["gap_to_sale_pct"] is not None else 1e9,
                            a["pnl_pct"]))
    not_judged = sorted(r.get("ticker") for r in rows if not r.get("ltp_available"))
    return {"rows": out, "not_judged": not_judged, "near_stop_pct": near_stop_pct,
            "time_exit_soon_days": TIME_EXIT_SOON_DAYS}
