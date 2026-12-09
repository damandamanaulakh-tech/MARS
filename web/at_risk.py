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

Reviews of 7 Dec (each finding upheld by independent skeptics): which sale
rule is met now comes from check_exit itself (run by the Positions page on a
copy of the position at the shown price) plus the valuation target; the list
also takes a holding near its trailing stop or with any rule met, winner or
not; an overdue 15:25 square-off comes first; the wording says when markets
are closed or the price is one the engine would not trade on; a score
journaled before the position was bought is not used; holdings with no price
are named even when nothing else is listed.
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
               "delayed_expired": " (an expired 1-minute candle, not tradable now)",
               "daily_close": " (last daily close, not a live price)",
               "unknown": " (not a live price)"}

# check_exit's reasons (plus the valuation exit the engine applies after it)
# -> the card's key and how the rule is named.
_DUE = {"STOP_LOSS": ("stop_due", "stop"),
        "TRAILING_STOP": ("trail_due", "trailing stop"),
        "TAKE_PROFIT": ("target_due", "target"),
        "SCORE_DECAY": ("score_decay_due", "score floor"),
        "MAX_HOLD": ("time_exit_due", "time limit"),
        "VAL_TARGET_DOWN": ("valuation_due", "valuation target"),
        "STOP_OVERDUE": ("stop_overdue_due", "day's close under the stop")}


def assess(row: dict, near_stop_pct: float = NEAR_STOP_PCT,
           market_open: bool = True) -> Optional[dict]:
    """One Positions row -> an At-risk entry, or None when it is not below its
    buy price, not near its stop or trailing stop and has no sale rule met (or
    has no price to judge by).

    WHICH RULE IS MET comes from the row's `rule_due` - check_exit itself, run
    by the Positions page on a copy of the position at the shown price, plus
    the valuation target as the engine applies it (review of 7 Dec: an earlier
    cut re-implemented parts of check_exit and missed the target and the
    valuation exit). A row without that key (older callers, unit tests) falls
    back to the stop, the trailing stop, a score below its floor and a reached
    time limit computed here. The wording says when the rule can act: markets
    closed, or a price the engine would not trade on, are stated."""
    if not row.get("ltp_available"):
        return None
    ltp = float(row.get("ltp") or 0.0)
    entry = float(row.get("entry_price") or 0.0)
    stop = float(row.get("stop_price") or 0.0)
    if ltp <= 0 or entry <= 0:
        return None
    gap = _gap_to_stop_pct(ltp, stop)
    trail = row.get("trail_level")
    trail = float(trail) if isinstance(trail, (int, float)) and trail > 0 else None
    trail_gap = _gap_pct(ltp, trail)
    below_buy = ltp < entry
    near_stop = gap is not None and gap <= near_stop_pct
    near_trail = trail_gap is not None and trail_gap <= near_stop_pct
    days, max_days = row.get("days_held"), row.get("max_hold_days")
    days_left = (max_days - days) if isinstance(days, int) and isinstance(max_days, int) else None
    score, floor = row.get("current_score"), row.get("decay_floor")
    score_exempt = bool(row.get("decay_exempt"))
    intraday = row.get("mode") == "intraday"
    close = row.get("intraday_close") or {}

    late = row.get("stop_overdue") if isinstance(row.get("stop_overdue"), dict) else None
    if "rule_due" in row:
        due_reason = row.get("rule_due") or ("STOP_OVERDUE" if late else None)
    elif gap is not None and gap <= 0:
        due_reason = "STOP_LOSS"
    elif trail_gap is not None and trail_gap <= 0:
        due_reason = "TRAILING_STOP"
    elif score is not None and floor is not None and not score_exempt and score < floor:
        due_reason = "SCORE_DECAY"
    elif days_left is not None and days_left <= 0:
        due_reason = "MAX_HOLD"
    else:
        due_reason = None
    if due_reason not in _DUE:
        due_reason = None
    square_off_due = intraday and bool(close.get("overdue"))
    if not (below_buy or near_stop or near_trail or due_reason or square_off_due):
        return None

    kind = row.get("price_kind") or ("live" if row.get("ltp_live") else "unknown")
    tradable = kind in ("live", "delayed")
    price_note = _PRICE_NOTE.get(kind, _PRICE_NOTE["unknown"])
    pnl_pct = (ltp / entry - 1) * 100.0
    peak = row.get("peak_price")
    target = row.get("target_price")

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

    levels = [(lvl, name) for lvl, name in ((stop if stop > 0 else None, "stop"),
                                             (trail, "trailing stop")) if lvl]
    level, level_name = max(levels) if levels else (None, None)
    level_gap = _gap_pct(ltp, level)

    def rule_text(reason: str) -> str:
        if reason == "STOP_LOSS":
            return f"stop ({_money(stop)})"
        if reason == "TRAILING_STOP":
            return f"trailing stop ({_money(trail)})" if trail else "trailing stop"
        if reason == "TAKE_PROFIT":
            return f"target ({_money(float(target))})" if isinstance(target, (int, float)) and target else "target"
        if reason == "SCORE_DECAY":
            return (f"score floor (score {score:.0f} under {floor:.0f})"
                    if score is not None and floor is not None else "score floor")
        if reason == "STOP_OVERDUE":
            return f"stop ({_money(stop)}) on a day's close"
        if reason == "MAX_HOLD":
            return f"time limit ({max_days} days)" if max_days else "time limit"
        return "valuation target (its monthly re-mark is at or below the price)"

    def due(reason: str) -> str:
        if reason == "STOP_OVERDUE" and late:
            sold = ("the first in-session check (from 09:15 IST) sells it" if not market_open
                    else "the next in-session check sells it; you can also sell it now")
            return (f"It closed at {_money(late['close'])} on {late['date']}, at or under its stop "
                    f"({_money(late['stop'])}), and was not sold that day; {sold} "
                    f"(your rule: a day's close under the stop sells).")
        what = rule_text(reason)
        if not market_open:
            return (f"Its {what} is met at its last price{price_note}. Markets are closed: the "
                    f"next in-session check (from 09:15 IST) sells it if a live price still "
                    f"meets the rule.")
        if not tradable:
            return (f"Its {what} is met at its last price{price_note}. The next in-session "
                    f"check sells it only if a live price also meets the rule.")
        return (f"Its {what} is already met. The next in-session check (every 30 minutes) "
                f"sells it; you can also sell it now.")

    # What the existing rules will do next, in the order the exit pass runs.
    if square_off_due:
        key = "square_off_due"
        advice = ("Its 15:25 IST square-off is overdue; it is retried on the next check that "
                  "has a live price, before any other rule.")
    elif due_reason:
        key, _ = _DUE[due_reason]
        advice = due(due_reason)
    elif intraday and close:
        key = "intraday_square_off"
        advice = ("It is squared off by 15:25 IST today if its "
                  + (f"{level_name} ({_money(level)}, {level_gap:.1f}% away)" if level else "stop")
                  + " does not sell it first.")
    elif level_gap is not None and level_gap <= near_stop_pct:
        key = "near_stop" if level_name == "stop" else "near_trail"
        advice = (f"Only {level_gap:.1f}% above its {level_name}. If the price falls that far, "
                  f"the {level_name} sells it automatically at about {_money(level)}; you can "
                  f"also sell it sooner.")
    elif (score is not None and floor is not None and not score_exempt
          and score <= floor + 5):
        key = "score_decay_soon"
        advice = (f"Its score ({score:.0f}) is within 5 points of its floor ({floor:.0f}); a "
                  f"score sale is likely on a coming check.")
    elif days_left is not None and 0 < days_left <= TIME_EXIT_SOON_DAYS:
        key = "time_exit_soon"
        advice = (f"Its time limit ends in {days_left} day(s); it is sold then if no other "
                  f"rule fires first.")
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
        "target_price": target, "to_target_pct": row.get("to_target_pct"),
        "days_held": days, "max_hold_days": max_days, "days_left": days_left,
        "current_score": score, "decay_floor": floor,
        "markers": [m.get("label") for m in (row.get("markers") or [])],
        "below_buy": below_buy, "near_stop": near_stop, "near_trail": near_trail,
        "rule_due": due_reason, "due": key.endswith("_due"),
        "facts": facts, "advice": advice, "advice_key": key,
    }


def at_risk(rows: list, near_stop_pct: float = NEAR_STOP_PCT, market_open: bool = True) -> dict:
    """{rows: a sale rule already met first, then closest to the next sale
    level (the stop or the trailing stop), not_judged: tickers with no live
    price, near_stop_pct, market_open}."""
    out = [a for a in (assess(r, near_stop_pct, market_open) for r in rows) if a]
    out.sort(key=lambda a: (0 if a["due"] else 1,
                            a["gap_to_sale_pct"] if a["gap_to_sale_pct"] is not None else 1e9,
                            a["pnl_pct"]))
    not_judged = sorted(r.get("ticker") for r in rows if not r.get("ltp_available"))
    # Row S5: a day's close under the stop is a fact that needs no live price,
    # so a holding without one is still named, with what happens next.
    overdue_no_price = []
    for r in rows:
        late = r.get("stop_overdue") if isinstance(r.get("stop_overdue"), dict) else None
        if late and not r.get("ltp_available"):
            overdue_no_price.append({
                "ticker": r.get("ticker"),
                "advice": (f"It closed at {_money(late['close'])} on {late['date']}, at or under "
                           f"its stop ({_money(late['stop'])}), and was not sold that day. It has "
                           f"no live price now: the first check with a fresh price sells it, or "
                           f"sell it yourself with a price you type."),
            })
    overdue_no_price.sort(key=lambda a: a["ticker"] or "")
    return {"rows": out, "not_judged": not_judged, "overdue_no_price": overdue_no_price,
            "near_stop_pct": near_stop_pct,
            "time_exit_soon_days": TIME_EXIT_SOON_DAYS, "market_open": market_open}
