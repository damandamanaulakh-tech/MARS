"""Shipment set 2, part 5 (owner, 24 Dec 2026): what NSE's evening file of all options says of
each stock. Rows P9 (the strikes with the most open calls and puts, max pain), P10 (the implied
volatility, to be put against its own past).

Pure: one day's rows in, one short record a stock out. Shown on a stock's page only; no buy,
sale, stop or size reads it."""
from __future__ import annotations

import math
from datetime import date

MIN_DAYS = 7                    # the expiry read is the nearest one at least a week away
RATE = 0.065                    # interest rate in the option formula (ASSUMED)
LOW, HIGH = 0.03, 3.0           # a volatility outside this is a price that did not really trade


def _n(x: float) -> float:
    return (1 + math.erf(x / math.sqrt(2))) / 2


def price(kind: str, spot: float, strike: float, years: float, vol: float, rate: float = RATE) -> float:
    """The standard option formula (Black-Scholes), no dividend."""
    up = vol * math.sqrt(years)
    d1 = (math.log(spot / strike) + (rate + vol * vol / 2) * years) / up
    paid = strike * math.exp(-rate * years)
    return spot * _n(d1) - paid * _n(d1 - up) if kind == "CE" else paid * _n(up - d1) - spot * _n(-d1)


def implied(kind: str, spot: float, strike: float, years: float, paid: float) -> float | None:
    """The volatility at which the formula gives the price really paid; None when none does."""
    if not (paid > 0 and years > 0 and spot > 0 and strike > 0):
        return None
    lo, hi = LOW, HIGH
    if not price(kind, spot, strike, years, lo) < paid < price(kind, spot, strike, years, hi):
        return None
    for _ in range(50):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if price(kind, spot, strike, years, mid) < paid else (lo, mid)
    return (lo + hi) / 2


def max_pain(calls: dict, puts: dict) -> float | None:
    """The strike at which the holders of these options would be paid least."""
    strikes = sorted(set(calls) | set(puts))
    if not strikes or not sum(calls.values()) + sum(puts.values()):
        return None
    paid = lambda s: sum(n * max(0.0, s - k) for k, n in calls.items()) + sum(n * max(0.0, k - s) for k, n in puts.items())
    return min(strikes, key=paid)


def one_stock(rows: list, day: date) -> dict | None:
    """rows = [(expiry, "CE"/"PE", strike, open interest, close, contracts traded, stock price)] of one stock."""
    due = sorted({r[0] for r in rows if (r[0] - day).days >= MIN_DAYS})
    if not due:
        return None
    rows = [r for r in rows if r[0] == due[0]]
    spot = rows[0][6]
    calls = {r[2]: r[3] for r in rows if r[1] == "CE" and r[3] > 0}
    puts = {r[2]: r[3] for r in rows if r[1] == "PE" and r[3] > 0}
    if not spot > 0 or not calls or not puts:
        return None
    above, below = {k: n for k, n in calls.items() if k > spot}, {k: n for k, n in puts.items() if k < spot}
    most = lambda side: [[k, side[k]] for k in sorted(side, key=lambda k: -side[k])[:3]]
    years, traded = (due[0] - day).days / 365, {}
    for _, kind, strike, _, close, volume, _ in rows:
        if volume > 0:
            traded.setdefault(strike, {})[kind] = close
    vols = []
    if traded:
        near = min(traded, key=lambda k: (abs(k - spot), k))
        if abs(near / spot - 1) <= 0.05:
            vols = [v for kind, paid in traded[near].items() if (v := implied(kind, spot, near, years, paid)) is not None]
    return {"expiry": due[0].isoformat(), "spot": spot, "calls": most(above), "puts": most(below), "pain": max_pain(calls, puts),
            "pcr": round(sum(puts.values()) / sum(calls.values()), 3), "iv": round(sum(vols) / len(vols), 4) if vols else None}
