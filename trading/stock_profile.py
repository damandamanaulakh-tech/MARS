"""Shipment set 2, part 3 (owner, 24 Dec 2026): what one stock's own numbers say in words.
Rows P7 (grade words), B3 (standing among the scanned), U19 (price levels), U7 (trend shape),
P8 (profitability within its industry).

Pure arithmetic on stored daily bars and company figures. No buy, sale, size or score reads it."""
from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import pandas as pd

#: a score input from 0 to 100 as a word; the bands are display choices, not measurements
GRADES = ((80.0, "excellent"), (65.0, "good"), (45.0, "average"), (30.0, "weak"), (-math.inf, "poor"))
PIVOT = 5                       # a turning point is the highest (lowest) of this many days on each side
SHAPE_DAYS, GAP_DAYS, ZONE_DAYS = 120, 120, 120
ZONES, HEAVY = 24, 3            # price bands the volume is put in, and how many heavy ones are named
SPLIT = 0.30                    # a jump this large overnight is a split or a demerger, not a gap
PEERS = 5                       # companies an industry needs before a rank is shown
OLDEST = 550                    # days: older company figures are not ranked


def grade(value) -> str:
    """A 0-100 score input in one word, "" when it is no number."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return ""
    return next(word for mark, word in GRADES if v >= mark) if math.isfinite(v) else ""


def words(parts: dict, mode: str | None) -> list:
    """[(input, 0-100, word)] of a score's inputs. One the segment gives no weight is left
    out, and one that stands at exactly 50 was not read: neither is "average"."""
    from .scoring import COMPOSITE_MODES, weights_for
    weight = weights_for(mode) if mode in COMPOSITE_MODES else None
    out = []
    for name, value in (parts or {}).items():
        word = grade(value)
        if word and (weight is None or weight.get(name)):
            label = "news and FII flow" if name == "catalyst" else name.replace("_", " ")
            out.append((label, float(value), "no reading" if float(value) == 50.0 else word))
    return out


def standing(score, scores) -> dict | None:
    """The share of the other scanned stocks with a lower score, in percent."""
    try:
        mine = float(score)
    except (TypeError, ValueError):
        return None
    all_ = [float(s) for s in scores if isinstance(s, (int, float)) and math.isfinite(s)]
    if len(all_) < 20 or not math.isfinite(mine):
        return None
    return {"beats": 100 * sum(s < mine for s in all_) / (len(all_) - 1 if mine in all_ else len(all_)), "n": len(all_)}


# ------------------------------------------------------------------ price levels --
def _bars(df) -> pd.DataFrame | None:
    if df is None or getattr(df, "empty", True):
        return None
    f = df[["Open", "High", "Low", "Close", "Volume"]].astype(float)
    f = f[(f[["Open", "High", "Low", "Close"]] > 0).all(axis=1)]
    return f if len(f) >= 2 else None


def one_basis(f: pd.DataFrame) -> tuple:
    """(the bars since the last split or demerger, its day or None). An overnight jump of
    SPLIT or more puts the days before it on another share basis."""
    move = np.abs(f["Open"].to_numpy()[1:] / f["Close"].to_numpy()[:-1] - 1)
    at = np.flatnonzero(move >= SPLIT)
    return (f.iloc[at[-1] + 1:], f.index[at[-1] + 1].date()) if len(at) else (f, None)


def _step(price: float) -> float:
    """The spacing of round numbers near a price: 1, 2 or 5 times a power of ten, 3% to 8% of it."""
    raw = price * 0.08
    unit = 10.0 ** math.floor(math.log10(raw))
    return next(k * unit for k in (5.0, 2.0, 1.0) if k * unit <= raw)


def gaps(f: pd.DataFrame) -> list:
    """[(low edge, high edge, day)] of the overnight gaps of the last days that no later price has filled."""
    h, l, c, days = f["High"].to_numpy(), f["Low"].to_numpy(), f["Close"].to_numpy(), f.index
    out = []
    for i in range(max(1, len(f) - GAP_DAYS), len(f)):
        if l[i] > h[i - 1] and l[i:].min() > h[i - 1]:
            out.append((float(h[i - 1]), float(l[i:].min()), days[i]))
        elif h[i] < l[i - 1] and h[i:].max() < l[i - 1]:
            out.append((float(h[i:].max()), float(l[i - 1]), days[i]))
    return out


def zones(f: pd.DataFrame) -> list:
    """[{low, high, share}] the traded shares of the last days by price band, lowest first. A
    day's shares are spread evenly over its range: the daily bar does not say more."""
    t = f.tail(ZONE_DAYS)
    lo, hi, vol = float(t["Low"].min()), float(t["High"].max()), t["Volume"].to_numpy()
    edges, put = np.linspace(lo, hi, ZONES + 1), np.zeros(ZONES)
    for low, high, v in zip(t["Low"], t["High"], vol):
        if not v > 0:
            continue
        over = np.clip(np.minimum(edges[1:], high) - np.maximum(edges[:-1], low), 0, None)
        put += v * (over / over.sum() if over.sum() > 0 else (edges[:-1] <= low) & (low < edges[1:]))
    return [{"low": float(a), "high": float(b), "share": float(x / put.sum())} for a, b, x in zip(edges[:-1], edges[1:], put)] if put.sum() > 0 else []


def levels(df, today: date | None = None) -> dict | None:
    """{last, day, since, rows: [{name, price, to, away, note}] highest first, zones}. `to` = a
    band's upper edge; `since` = the day of a split or demerger everything is read from."""
    f = _bars(df)
    if f is None:
        return None
    f, since = one_basis(f)
    last, day = float(f["Close"].iloc[-1]), f.index[-1]
    year, week = f[f.index > day - timedelta(days=365)], f.index.isocalendar()
    keys = list(zip(week["year"], week["week"]))
    # the newest finished week: the last bar's own once its Friday is past
    over = today is not None and today > day.date() + timedelta(days=4 - day.weekday())
    before = [k for k in dict.fromkeys(keys) if over or k != keys[-1]]
    rows = [("Last day's high", float(f["High"].iloc[-1]), None, ""), ("Last day's low", float(f["Low"].iloc[-1]), None, "")]
    if before:
        w = f[[k == before[-1] for k in keys]]
        dates = f"{w.index[0]:%d %b} to {w.index[-1]:%d %b}"
        rows += [("Last week's high", float(w["High"].max()), None, dates), ("Last week's low", float(w["Low"].min()), None, dates)]
    span = "52-week" if len(year) < len(f) else f"{len(f)}-day"
    rows += [(f"{span} high", float(year["High"].max()), None, f"{year['High'].idxmax():%d %b %Y}"), (f"{span} low", float(year["Low"].min()), None, f"{year['Low'].idxmin():%d %b %Y}")]
    step = _step(last)
    under = math.floor(last / step) * step
    under = under if under < last else under - step
    rows += [("Round number", under + step if under + step > last else under + 2 * step, None, ""), ("Round number", under, None, "")]
    rows += [("Open gap", a, b, f"{d:%d %b %Y}") for a, b, d in gaps(f)]
    z = zones(f)
    rows += [("Heavy trading", x["low"], x["high"], f"{100 * x['share']:.0f}% of {min(len(f), ZONE_DAYS)} days' shares") for x in sorted(z, key=lambda x: -x["share"])[:HEAVY]]
    out = [{"name": n, "price": p, "to": q, "note": note, "away": (p if q is None or last < p else q if last > q else last) / last - 1} for n, p, q, note in rows if p > 0]
    return {"last": last, "day": day.date().isoformat(), "since": since, "rows": sorted(out, key=lambda r: -(r["to"] or r["price"])), "zones": z}


# ------------------------------------------------------------------ the trend's shape --
def shape(df) -> dict | None:
    """{label, why, at, above, below}: rising highs and lows, falling ones, neither, or a
    turn; a close above `above` or under `below` proves the label wrong. `at` = the prices
    `why` speaks of."""
    f = _bars(df)
    t = one_basis(f)[0].tail(SHAPE_DAYS) if f is not None else ()
    if not len(t):
        return None
    h, l, last = t["High"].to_numpy(), t["Low"].to_numpy(), float(t["Close"].iloc[-1])
    inside = range(PIVOT, len(t) - PIVOT)
    tops = [float(h[i]) for i in inside if h[i] == h[i - PIVOT:i + PIVOT + 1].max() and h[i] > h[i - 1]]
    lows = [float(l[i]) for i in inside if l[i] == l[i - PIVOT:i + PIVOT + 1].min() and l[i] < l[i - 1]]
    if len(tops) < 2 or len(lows) < 2:
        return None
    (h1, h2), (l1, l2) = tops[-2:], lows[-2:]
    say = lambda label, why, at=(), above=None, below=None: {"label": label, "why": why, "at": list(at), "above": above, "below": below}
    if h2 > h1 and l2 > l1:
        if last > l2:
            return say("uptrend", "the last two highs and the last two lows are each higher", below=l2)
        return say("turning", "it was rising, but closed under its last low of", [l2])
    if h2 < h1 and l2 < l1:
        if last < h2:
            return say("downtrend", "the last two highs and the last two lows are each lower", above=h2)
        return say("turning", "it was falling, but closed above its last high of", [h2])
    top, low = max(h1, h2), min(l1, l2)
    if low < last < top:
        return say("range", "highs and lows do not move the same way", above=top, below=low)
    return say("turning", "it left its range of", [low, top])


# ------------------------------------------------------------------ company figures --
def known_on(rows: dict, today: str) -> dict | None:
    """Sales growth, margin and return on equity of the newest yearly figures known on
    `today`. A profit beside an operating loss came from elsewhere: no margin, no return."""
    sales, profit, own, debt, work = (rows.get(f"annual{k}") or {} for k in ("TotalRevenue", "NetIncome", "StockholdersEquity", "TotalDebt", "OperatingIncome"))
    known = sorted(d for d in sales if d in profit and (date.fromisoformat(today) - date.fromisoformat(d[:10])).days >= 45)
    if not known or (date.fromisoformat(today) - date.fromisoformat(known[-1][:10])).days > OLDEST:
        return None
    end = known[-1]
    if not sales[end] > 0:
        return None
    back = [d for d in sales if 330 <= (date.fromisoformat(end[:10]) - date.fromisoformat(d[:10])).days <= 400 and sales[d] > 0]
    equity, once = own.get(end), work.get(end, 0.0) < 0 < profit[end]
    good = bool(equity and equity > 0)
    return {"year": end[:10], "growth": sales[end] / sales[back[0]] - 1 if back else None, "margin": None if once else profit[end] / sales[end], "once": once, "equity": equity,
            "roe": profit[end] / equity if good and not once else None, "debt": debt[end] / equity if good and end in debt else None, "under_water": equity is not None and equity <= 0}


def figures(all_rows: dict, today: str) -> dict:
    """{symbol: the figures of its newest year known on that day}."""
    return {s: y for s, y in ((s, known_on(rows, today)) for s, rows in list(all_rows.items())) if y}


def weak(year: dict | None, low_roe: float, lender: bool) -> bool | None:
    """Row P4: a return on equity in the lowest third, or (lenders aside) debt above the
    equity or no equity left. None when the figures do not say."""
    if year and year.get("under_water") and not lender:
        return True
    if not year or year["roe"] is None:
        return None
    return year["roe"] < low_roe or bool(not lender and year["debt"] is not None and year["debt"] > 1)


NAMES = (("growth", "Sales growth"), ("margin", "Profit margin"), ("roe", "Return on equity"))
LENDERS = "Financial Services"   # what Yahoo calls their revenue is not their income: only the return is compared


def among_peers(symbol: str, table: dict, industry: dict) -> dict | None:
    """Where a company stands on each figure within its industry: rank 1 is the best."""
    mine, group = table.get(symbol), industry.get(symbol)
    if not mine or not group:
        return None
    peers = [s for s in table if industry.get(s) == group]
    rows = []
    for key, name in NAMES if group != LENDERS else NAMES[2:]:
        vals = [table[s][key] for s in peers if table[s][key] is not None]
        if mine[key] is not None and len(vals) >= PEERS:
            rows.append({"name": name, "value": mine[key], "rank": 1 + sum(v > mine[key] for v in vals), "n": len(vals)})
    return {"industry": group, "year": mine["year"], "rows": rows, "peers": len(peers), "once": mine["once"]}
