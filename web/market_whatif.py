"""Shipment set 2, part 4 (owner, 24 Dec 2026): "Market what-if". Rows P5 (what a fall of
Nifty would do to the book, and what a put on it costs), R4 (today's best profit against
now), U25 (how many stocks each check of a scan left out).

Read only. No buy, sale, stop or size reads any of it; nothing is ever bought as a hedge."""
from __future__ import annotations

import math
from datetime import datetime, time, timedelta, timezone

from trading import category_budget as cb

FALLS = (0.05, 0.10)
PUT_DAYS, RATE = 30, 0.065      # a one-month put; the interest rate its price is worked out with
IST = timedelta(hours=5, minutes=30)
OPENS = time(9, 15)


def book_fall(rows: list, betas: dict) -> dict | None:
    """What the holdings would lose with Nifty 5% and 10% down. `rows` = the risk page's
    holdings; a stock whose own movement cannot be read counts as moving with Nifty."""
    if not rows:
        return None
    beta = {r["ticker"]: betas.get(r["ticker"]) for r in rows}
    used = {t: 1.0 if b is None else b for t, b in beta.items()}
    moves_with = sum(r["value"] * used[r["ticker"]] for r in rows)
    value = sum(r["value"] for r in rows)
    out = []
    for fall in FALLS:
        drop = {r["ticker"]: min(1.0, fall * used[r["ticker"]]) for r in rows}
        # every stop holding: no stock loses more than the way down to its stop; one under its stop goes at once
        kept = sum(r["value"] * (0.0 if r["under"] else min(drop[r["ticker"]], r["risk"]) if r["risk"] is not None else drop[r["ticker"]]) for r in rows)
        out.append({"fall": fall, "loss": sum(r["value"] * drop[r["ticker"]] for r in rows), "with_stops": kept,
                    "stopped": sum(r["under"] or (r["risk"] is not None and drop[r["ticker"]] >= r["risk"]) for r in rows)})
    return {"value": value, "moves_with": moves_with, "beta": moves_with / value if value else None, "falls": out, "unread": sum(b is None for b in beta.values())}


def put_cost(amount: float, vix) -> dict | None:
    """The price of a one-month Nifty put at today's level on `amount` rupees of Nifty, by the
    standard option formula with India VIX as its volatility. {cost, share, pays: {fall: rupees}}."""
    if vix is None or not vix > 0 or not amount > 0:
        return None
    t, s = PUT_DAYS / 365, vix / 100
    up = s * math.sqrt(t)
    d1 = (RATE + s * s / 2) * t / up
    n = lambda x: (1 + math.erf(x / math.sqrt(2))) / 2
    share = math.exp(-RATE * t) * n(up - d1) - n(-d1)
    return {"cost": share * amount, "share": share, "pays": {f: f * amount for f in FALLS}, "vix": vix}


def _ist(stamp) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at) + IST


def day_profit(portfolio, now: datetime | None = None) -> dict | None:
    """Today's profit now, its best and its worst so far with the time (IST), from the book's
    marks since 09:15 against the last mark of an earlier day. Money the owner put in or took
    out is no profit; a fill booked today at a wrong price counts as corrected from its start."""
    from trading.calendars import is_trading_day
    today = ((now or datetime.now(timezone.utc).replace(tzinfo=None)) + IST).date()
    if not is_trading_day(today):
        return None
    moves = [(_ist(m[0]), float(m[1]), _ist(m[2]) if m[2] else None) for m in getattr(portfolio, "cash_moves", None) or []]
    moves = [m for m in moves if m[0] and m[0].date() == today]
    base, points = None, []
    for stamp, value in list(portfolio.equity_history)[-4000:]:
        at = _ist(stamp)
        try:
            v = float(value)
        except (TypeError, ValueError):
            continue
        if at is None or not math.isfinite(v) or at.date() > today:
            continue
        if at.date() < today:
            base = (at, v)
        elif base and at.time() >= OPENS:
            for moved, rupees, booked in moves:
                if booked and booked.date() == today:
                    v += rupees if booked <= at < moved else 0.0            # yesterday's mark never held the wrong rupees
                elif at >= moved:
                    v -= rupees
            points.append((at, v - base[1]))
    if not points:
        return None
    best, worst = max(points, key=lambda p: p[1]), min(points, key=lambda p: p[1])
    return {"now": points[-1][1], "at": f"{points[-1][0]:%H:%M}", "best": best[1], "best_at": f"{best[0]:%H:%M}", "worst": worst[1], "worst_at": f"{worst[0]:%H:%M}", "base": base[1], "base_at": f"{base[0]:%a %d %b, %H:%M}"}


def funnel(portfolio) -> list:
    """Per segment, its latest rotation pass: stocks scored, at the floor or above, picks,
    bought, and how many each check left out."""
    from .why_no_buy import closed_count, latest_passes, reason_words
    rows = []
    for m, rec in latest_passes(portfolio):
        left, unscored, listed = {}, 0, 0
        for reason, n in rec.get("skipped") or []:
            listed += int(n)
            if str(reason).startswith("intraday_data"):
                unscored += int(n)                          # never scored: no usable 5-minute prices
            else:
                left[reason_words(reason)] = left.get(reason_words(reason), 0) + int(n)
        quiet = int(rec.get("quiet") or 0)
        if quiet:
            band = any(b.get("action") == "BREADTH_BLOCKED" and b.get("category") in (None, m) for b in rec.get("blocks") or [])
            left["held back by the breadth band, timing or their own momentum" if band else "did not pass timing, their own momentum or a market check"] = quiet
        rows.append({"label": rec.get("label") or cb.LABELS.get(m, m), "at": rec.get("ts"), "scanned": rec.get("scanned") or 0, "floor": rec.get("floor") or 0, "above": rec.get("above_floor") or 0,
                     "picks": rec.get("picks") or closed_count(rec), "opened": rec.get("opened") or 0, "left": sorted(left.items(), key=lambda x: -x[1]), "unscored": unscored,
                     "more": max(0, int(rec.get("refused") or 0) - listed), "error": rec.get("error")})
    return rows
