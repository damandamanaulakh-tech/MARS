"""Shipment set 2, part 1 (owner, 24 Dec 2026: "make a fresh set of shipment with all formula
addition"): the trade report card. Rows B1 P1 P2 P3 P6 A2 A3 A6 U16 of the upgrade table.

Read only: it reads the closed trades, the holdings and the stored daily prices, and changes
nothing. One BUY is one trade, its partial sales together. A buy that is not the segment's own
work (your buys, your sales, book-wide sales) stands on its own line, never in a segment's."""
from __future__ import annotations

import logging
import math
from bisect import bisect_left
import threading
import time
from datetime import datetime, timedelta

import numpy as np

from trading import fees
from trading.history_store import records_to_df
from trading.measured_kelly import classify

from .trade_performance import SEGMENTS, segment_of

log = logging.getLogger("sourceborn.web")

OWN = "own"
LABEL = {**SEGMENTS, "unknown": "Unknown / legacy", OWN: "Yours and book-wide"}
FEW = 10                        # fewer buys than this: the figure is not shown
FEW_DAYS = 40                   # trading days a Sharpe or Sortino needs
SHUFFLES, CELLS = 10_000, 2_000_000      # orders drawn, and results held in memory at once
HORIZONS = (1, 2, 3, 5, 10, 15, 20, 30, 40, 60)
AFTER = (5, 10, 20)
NEAR = 0.02                     # a fill this far outside its day's low-high: the stored prices are on another share basis
KEEP_S = 1800
WAIT_S = 25                     # a second visitor waits this long for the first one's answer
CHUNK = 60


def _day(d) -> str:
    return (d + timedelta(hours=5, minutes=30)).date().isoformat()          # stored in UTC


def _num(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


# ------------------------------------------------------------------ one row per buy --
def _entry(rec) -> dict:
    """The buy's own record inside a trade's or a holding's evidence, or {}."""
    e = (getattr(rec, "trade_evidence", None) or {}).get("entry")
    return e if isinstance(e, dict) and isinstance(e.get("fill"), dict) else {}


def _charged(pos) -> float:
    """Buying charges of a holding that no sale has taken into its result yet."""
    try:
        return float(sum(o["remaining_fee"] for o in fees.basis_for(pos)["orders"]))
    except ValueError:                                      # a fund: no charge table
        return 0.0


def buys(portfolio, older=None) -> tuple:
    """([buy], left out). Every closed record belongs to exactly one buy; a holding is one too.
    A buy is one stock at one moment: partial sales, splits and corrections all keep it.
    `older` reads the buy records of trades whose evidence was moved out of the book."""
    groups, bad = {}, 0
    for n, t in enumerate(list(portfolio.trades)):
        net, entry, gone = _num(t.net_pnl), _num(t.entry_price), _num(t.exit_price)
        if net is None or not entry or entry <= 0 or not gone or gone <= 0 or not t.qty or not isinstance(t.entry_date, datetime) or not isinstance(t.exit_date, datetime):
            bad += 1
            continue
        groups.setdefault((t.ticker, t.entry_date), []).append(t)
    held = {}
    for ticker, pos in list(portfolio.positions.items()):
        if _num(pos.entry_price) and pos.entry_price > 0 and pos.qty and isinstance(pos.entry_date, datetime):
            held[(ticker, pos.entry_date)] = pos
        else:
            bad += 1
    keys = [*groups, *(k for k in held if k not in groups)]
    seen = {k: next((e for e in map(_entry, [*groups.get(k, []), held.get(k)]) if e), {}) for k in keys}
    away = {k: [t.trade_evidence["trade_id"] for t in groups.get(k, []) if (getattr(t, "trade_evidence", None) or {}).get("archived")] for k in keys if not seen[k]}
    read = older(sorted({i for ids in away.values() for i in ids})) if older and any(away.values()) else {}
    seen.update({k: next((read[i] for i in ids if i in read), {}) for k, ids in away.items()})
    out = []
    for key in keys:
        parts, pos = groups.get(key, []), held.get(key)
        one = parts[0] if parts else pos
        tags = set(getattr(one, "tags", None) or [])
        mine = bool(tags & {"owner_pick", "buy_desk", "manual_import"}) or any(classify(t.reason) == "excluded" and not str(t.reason).startswith("SQUARE_OFF") for t in parts)
        sales = sorted(({"qty": t.qty, "entry": float(t.entry_price), "day": _day(t.exit_date), "at": t.exit_date, "price": float(t.exit_price), "net": float(t.net_pnl),
                         "costs": _num(t.costs) or 0.0, "gross": _num(t.gross_pnl) or 0.0} for t in parts), key=lambda x: x["at"])
        # a split between two sales moves the buy price: each part keeps its own, the newest is the one the stored prices are on
        price = float(pos.entry_price) if pos else sales[-1]["entry"]
        fill = seen[key].get("fill") or {}
        bar = seen[key].get("bar") if isinstance(seen[key].get("bar"), dict) else {}
        first, paid, aim = _num(fill.get("stop")), _num(fill.get("price")), _num(fill.get("target"))
        out.append({
            "ticker": one.ticker if parts else pos.ticker, "group": OWN if mine else segment_of(one), "entry": price,
            "day": _day(one.entry_date), "at": one.entry_date + timedelta(hours=5, minutes=30), "open": pos is not None,
            "parts": sales, "left": pos.qty if pos else 0, "fee": _charged(pos) if pos else 0.0, "net": sum(float(t.net_pnl) for t in parts), "gross": sum(_num(t.gross_pnl) or 0.0 for t in parts),
            "costs": sum(_num(t.costs) or 0.0 for t in parts), "spent": sum(p["qty"] * p["entry"] for p in sales) + (pos.qty * price if pos else 0.0),
            # the first stop and target as shares of the price paid: a split never moves a share
            "risk": (paid - first) / paid if paid and first and 0 < first < paid else None,
            "aim": aim / paid - 1 if paid and aim and aim > paid > 0 else None,
            # the day whose close the score read (daily scans only)
            "signal": str(bar.get("last_bar") or "")[:10] if bar.get("interval") == "1d" else ""})
    return out, bad


# ------------------------------------------------------------------ stored prices --
def load_prices(tickers: list, since: str) -> dict:
    """{ticker: (days, high, low, close)} from the store, a few dozen stocks at a time."""
    from . import db
    rows = min(900, int((datetime.utcnow().date() - datetime.fromisoformat(since).date()).days * 5 / 7) + 15)
    out = {}
    for i in range(0, len(tickers), CHUNK):
        for t, doc in db.history_docs(tickers[i:i + CHUNK], rows=rows, strict=db.mongo_expected()).items():
            bars = arrays(records_to_df(doc))
            if bars is not None:
                out[t] = bars
    return out


def arrays(frame):
    """(days, high, low, close) of a stored frame's usable days, or None."""
    if frame is None:
        return None
    frame = frame[~frame.index.duplicated(keep="last")]
    v = frame[["High", "Low", "Close"]].to_numpy(dtype=float)
    ok = np.isfinite(v).all(axis=1) & (v > 0).all(axis=1)
    days = [d.date().isoformat() for d in frame.index[ok]]
    return (days, *v[ok].T) if days else None


def _on(bars, day: str, price: float):
    """The place of `day` in the bars when `price` belongs to that day, else None."""
    if bars is None:
        return None
    days, h, low, _ = bars
    i = bisect_left(days, day)
    if i >= len(days) or days[i] != day or not low[i] * (1 - NEAR) <= price <= h[i] * (1 + NEAR):
        return None
    return i


# ------------------------------------------------------------------ the figures --
def series(rows: list, prices: dict, days: list) -> dict:
    """The group's profit day by day (each holding at its stored close) and the money in it.
    A closed part's days always add up to its net profit. A stock whose stored prices do not
    fit its fills gives its whole profit on the day it was sold."""
    at = {d: n for n, d in enumerate(days)}                 # holds every buying and selling day
    pnl, used, unmarked = np.zeros(len(days)), np.zeros(len(days)), 0
    for b in rows:
        bars = prices.get(b["ticker"])
        a = at[b["day"]]
        pnl[a] -= b["fee"]
        for p in [*b["parts"], *([{"qty": b["left"], "entry": b["entry"], "day": None, "net": None, "price": None}] if b["left"] else [])]:
            closed, i = p["day"] is not None, _on(bars, b["day"], p["entry"])
            z = at[p["day"]] if closed else len(days) - 1
            used[a:max(z, a + 1) if closed else z + 1] += p["qty"] * p["entry"]
            j = _on(bars, p["day"], p["price"]) if closed else (len(bars[0]) - 1 if bars is not None else None)
            if i is None or j is None:
                unmarked += 1
                if closed:
                    pnl[z] += p["net"]
                continue
            last, total = p["entry"], 0.0
            for k in range(i, j if closed else j + 1):
                n = at.get(bars[0][k])
                if n is None:
                    continue
                step = p["qty"] * (bars[3][k] - last)
                pnl[n] += step
                total, last = total + step, bars[3][k]
            if closed:
                pnl[z] += p["net"] - total
    return {"pnl": pnl, "used": used, "unmarked": unmarked}


def falls(pnl) -> dict:
    """Worst fall from a peak, the longest stay under a peak and the present one, in days."""
    if not len(pnl):
        return {"worst": 0.0, "longest": 0, "now": 0}
    total = np.concatenate([[0.0], np.cumsum(pnl)])
    peak = np.maximum.accumulate(total)
    run = longest = 0
    for under in (total < peak - 0.005)[1:]:
        run = run + 1 if under else 0
        longest = max(longest, run)
    return {"worst": float((total - peak).min()), "longest": longest, "now": run}


def ratios(pnl) -> tuple:
    """Sharpe and Sortino of the daily profit, a year's worth. The size of the money cancels out."""
    if len(pnl) < FEW_DAYS:
        return None, None
    mean, sd, down = float(np.mean(pnl)), float(np.std(pnl, ddof=1)), float(np.sqrt(np.mean(np.minimum(pnl, 0.0) ** 2)))
    return (mean / sd * math.sqrt(252) if sd > 0 else None), (mean / down * math.sqrt(252) if down > 0 else None)


def bad_luck(nets: list, seed: int = 20261224) -> dict | None:
    """The same trades in 10,000 other orders: the middle worst fall, and the one only 1 order in 20 exceeds."""
    if len(nets) < FEW:
        return None
    x, rng, worst = np.asarray(nets, dtype=float), np.random.default_rng(seed), []
    size = max(1, min(SHUFFLES, CELLS // len(x)))
    done = 0
    while done < SHUFFLES:
        n = min(size, SHUFFLES - done)
        total = np.cumsum(rng.permuted(np.broadcast_to(x, (n, len(x))), axis=1), axis=1)
        worst.append((total - np.maximum(np.maximum.accumulate(total, axis=1), 0.0)).min(axis=1))
        done += n
    w = np.concatenate(worst)
    return {"middle": float(np.median(w)), "one_in_20": float(np.percentile(w, 5)), "real": falls(x)["worst"], "n": len(x), "orders": len(w)}


def streaks(rows: list) -> dict:
    """In the order they were sold: the longest run of losses, and how the buy after two losses did."""
    run = longest = after = won = 0
    for b in sorted(rows, key=lambda b: b["parts"][-1]["at"]):
        if run >= 2:
            after, won = after + 1, won + (b["net"] > 0)
        run = run + 1 if b["net"] < 0 else 0
        longest = max(longest, run)
    return {"longest": longest, "after_two": after, "won_after_two": won}


def excursion(rows: list, prices: dict) -> dict:
    """How far each finished trade was up and down while held. The buying day's high and low
    are left out: the stored bar does not say whether they came before the buy."""
    best, worst, got = [], [], []
    for b in rows:
        bars, gone = prices.get(b["ticker"]), b["parts"][-1]
        i, j = _on(bars, b["day"], b["entry"]), _on(bars, gone["day"], gone["price"])
        if i is None or j is None or j <= i:
            continue
        out = b["entry"] * sum(p["qty"] * p["price"] for p in b["parts"]) / sum(p["qty"] * p["entry"] for p in b["parts"])
        seen = [out, b["entry"]]
        best.append(max(*seen, *bars[1][i + 1:j]) / b["entry"] - 1)
        worst.append(min(*seen, *bars[2][i + 1:j]) / b["entry"] - 1)
        got.append(out / b["entry"] - 1)
    if len(got) < FEW:
        return {"n": len(got)}
    best, worst, got = map(np.array, (best, worst, got))
    won, lost = (got > 0) & (best > 0), got < 0
    return {"n": len(got), "best": 100 * float(best.mean()), "worst": 100 * float(worst.mean()), "got": 100 * float(got.mean()),
            "kept": 100 * float(np.median(got[won] / best[won])) if won.sum() >= FEW else None,
            "losers_up": 100 * float((best[lost] >= 0.03).mean()) if lost.sum() >= FEW else None}


def path(rows: list, prices: dict) -> list:
    """Where the price stood 1 to 60 trading days after the buy, sold or not. Holdings count
    too: closed trades alone would show the ones that moved."""
    got = {h: [] for h in HORIZONS}
    for b in rows:
        bars = prices.get(b["ticker"])
        i = _on(bars, b["day"], b["entry"])
        for h in HORIZONS if i is not None else ():
            if i + h < len(bars[0]):
                got[h].append(bars[3][i + h] / b["entry"] - 1)
    return [{"h": h, "n": len(v), "mean": 100 * float(np.mean(v)), "middle": 100 * float(np.median(v))} for h, v in got.items() if len(v) >= FEW]


WIDE, HIGH, LEFT, RIGHT, TOP, BASE = 360, 170, 38, 62, 10, 150


def drawing(points: list, stop, target) -> dict | None:
    """The place of every mark of one price-path chart: days across, percent from the buy up."""
    if len(points) < 3:
        return None
    stop = -stop if stop else None
    values = [0.0, *(p[k] for p in points for k in ("mean", "middle")), *(v for v in (stop, target) if v is not None)]
    lo, hi = min(values), max(values)
    pad = (hi - lo) * 0.06 or 1.0
    lo, hi = lo - pad, hi + pad
    x = lambda h: round(LEFT + (WIDE - LEFT - RIGHT) * h / HORIZONS[-1], 1)
    y = lambda v: round(TOP + (BASE - TOP) * (hi - v) / (hi - lo), 1)
    line = lambda k: " ".join(f"{x(h)},{y(v)}" for h, v in [(0, 0.0), *((p["h"], p[k]) for p in points)])
    return {"w": WIDE, "h": HIGH, "left": LEFT, "right": WIDE - RIGHT, "base": BASE, "zero": y(0.0), "mean": line("mean"), "middle": line("middle"),
            "dots": [{**p, "x": x(p["h"]), "y": y(p["mean"]), "y2": y(p["middle"])} for p in points], "ticks": [(x(h), h) for h in (0, 20, 40, 60)],
            "stop": None if stop is None else (y(stop), stop), "target": None if target is None else (y(target), target)}


def after_sale(moves: list) -> list:
    """[{h, n, mean, up}] of (close h days later / price then - 1)."""
    return [{"h": h, "n": len(v), "mean": 100 * float(np.mean(v)), "up": 100 * float(np.mean([x > 0 for x in v]))}
            for h, v in ((h, [m[h] for m in moves if h in m]) for h in AFTER) if len(v) >= FEW]


def _later(bars, i: int, price: float) -> dict:
    return {h: bars[3][i + h] / price - 1 for h in AFTER if i + h < len(bars[0])}


def pick_moves(picks: list, prices: dict) -> list:
    """Intraday picks nobody bought: from the close of the day they were picked."""
    out = []
    for day, ticker in picks:
        bars = prices.get(ticker)
        i = bisect_left(bars[0], day) if bars is not None else 0
        if bars is not None and i < len(bars[0]) and bars[0][i] == day:
            out.append(_later(bars, i, bars[3][i]))
    return out


GAPS = ((-math.inf, 0.0, "at or under the signal price"), (0.0, 0.005, "up to 0.5% above"), (0.005, 0.02, "0.5% to 2% above"), (0.02, math.inf, "more than 2% above"))


def fills(rows: list, prices: dict) -> dict:
    """What the paper fills cost against the price the score read (row U30) and against the
    middle of the day's prices (row B4: the exchange's own average price is not stored)."""
    chase, buy, sell = {}, [], []
    for b in rows:
        bars = prices.get(b["ticker"])
        i = _on(bars, b["day"], b["entry"])
        middle = lambda k: (bars[1][k] + bars[2][k] + bars[3][k]) / 3
        if i is not None:
            buy.append(b["entry"] / middle(i) - 1)
            n = bisect_left(bars[0], b["signal"]) if b["signal"] else i
            if n < i and bars[0][n] == b["signal"]:
                gap = round(b["entry"] / bars[3][n] - 1, 6)
                chase.setdefault(next(name for lo, hi, name in GAPS if lo < gap <= hi), []).append((gap, b))
        for p in b["parts"]:
            j = _on(bars, p["day"], p["price"])
            if j is not None:
                sell.append(p["price"] / middle(j) - 1)
    table = []
    for _, _, name in GAPS:
        got = chase.get(name) or []
        done = [100 * b["net"] / b["spent"] for _, b in got if not b["open"]]
        if got:
            table.append({"label": name, "n": len(got), "gap": 100 * float(np.mean([g for g, _ in got])), "done": len(done),
                          "win": 100 * float(np.mean([x > 0 for x in done])) if len(done) >= FEW else None, "each": float(np.mean(done)) if len(done) >= FEW else None})
    return {"signal": table, "buy": {"n": len(buy), "mean": 100 * float(np.mean(buy))} if len(buy) >= FEW else None,
            "sell": {"n": len(sell), "mean": 100 * float(np.mean(sell))} if len(sell) >= FEW else None}


SIZES = ((0, 200_000, "under ₹2 lakh"), (200_000, 500_000, "₹2 to 5 lakh"), (500_000, 1_500_000, "₹5 to 15 lakh"), (1_500_000, math.inf, "₹15 lakh and more"))
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def patterns(rows: list) -> list:
    """Wins, losses and profit by the buy's weekday, time and size."""
    def table(title, key, order):
        cells = {}
        for b in rows:
            cells.setdefault(key(b), []).append(b["net"])
        return {"title": title, "rows": [{"label": k, "n": len(cells[k]), "win": 100 * sum(x > 0 for x in cells[k]) / len(cells[k]), "net": sum(cells[k]),
                                          "lost": sum(x for x in cells[k] if x < 0)} for k in order if k in cells]}
    hour = lambda b: "09:15 to 11:00" if b["at"].hour < 11 else "11:00 to 14:00" if b["at"].hour < 14 else "14:00 to 15:30"
    size = lambda b: next(name for lo, hi, name in SIZES if lo <= b["spent"] < hi)
    return [table("Day of the buy", lambda b: WEEKDAYS[b["at"].weekday()], WEEKDAYS),
            table("Time of the buy", hour, ("09:15 to 11:00", "11:00 to 14:00", "14:00 to 15:30")),
            table("Size of the buy", size, [s[2] for s in SIZES])]


def by_company(rows: list, everyone: dict, industry: dict, today: str) -> dict | None:
    """Row P4: finished Momentum trades in companies with weak figures against the rest, each
    judged on the figures known on the day it was bought."""
    from trading import stock_profile as SP
    roes = [y["roe"] for y in SP.figures(everyone, today).values() if y["roe"] is not None]
    if not roes:
        return None
    low, got = float(np.percentile(roes, 100 / 3)), {True: [], False: []}
    for b in rows:
        s = b["ticker"].rsplit(".", 1)[0]
        tag = SP.weak(SP.known_on(everyone.get(s) or {}, b["day"]), low, industry.get(s) == "Financial Services")
        if tag is not None:
            got[tag].append(100 * b["net"] / b["spent"])
    show = lambda v: {"n": len(v), "win": 100 * float(np.mean([x > 0 for x in v])), "each": float(np.mean(v))} if len(v) >= FEW else {"n": len(v), "win": None, "each": None}
    return {"weak": show(got[True]), "rest": show(got[False]), "unknown": len(rows) - len(got[True]) - len(got[False]), "low": 100 * low}


def card(key: str, rows: list, prices: dict, days: list) -> dict:
    """One group's whole scorecard."""
    done = [b for b in rows if not b["open"]]
    out = {"key": key, "label": LABEL.get(key, key), "buys": len(rows), "done": len(done), "held": len(rows) - len(done),
           "net": sum(b["net"] for b in rows), "gross": sum(b["gross"] for b in rows), "costs": sum(b["costs"] for b in rows)}
    sold = sum(p["qty"] * p["entry"] for b in rows for p in b["parts"])
    out["costs_pct"] = 100 * out["costs"] / sold if sold else None
    if done:
        pct = [100 * b["net"] / b["spent"] for b in done]
        won, lost = [x for x, b in zip(pct, done) if b["net"] > 0], [x for x, b in zip(pct, done) if b["net"] < 0]
        r = [b["net"] / (b["spent"] * b["risk"]) for b in done if b["risk"]]
        out.update(win=100 * len(won) / len(done) if len(done) >= FEW else None, avg_win=float(np.mean(won)) if len(won) >= FEW else None, avg_loss=float(np.mean(lost)) if len(lost) >= FEW else None,
                   each=float(np.mean([b["net"] for b in done])), each_pct=float(np.mean(pct)), r=float(np.mean(r)) if len(r) >= FEW else None, r_n=len(r), **streaks(done))
    s = series(rows, prices, days)
    first = next((n for n, u in enumerate(s["used"]) if u > 0), len(days))
    pnl, used = s["pnl"][first:], s["used"][first:]
    f = falls(pnl)
    out.update(days=len(pnl), worst=f["worst"], under=f["longest"], under_now=f["now"], open_net=round(float(pnl.sum()) - out["net"], 2), unmarked=s["unmarked"],
               money=float(used[used > 0].mean()) if (used > 0).any() else 0.0, luck=bad_luck([b["net"] for b in sorted(done, key=lambda b: b["parts"][-1]["at"])]))
    out["on_money"] = 100 * float(pnl.sum()) / out["money"] if out["money"] else None
    out["sharpe"], out["sortino"] = ratios(pnl)
    out["seen"], out["path"] = excursion(done, prices), path(rows, prices)
    lines = {k: [b[k] for b in rows if b[k]] for k in ("risk", "aim")}
    out["drawing"] = drawing(out["path"], *(100 * float(np.mean(v)) if len(v) >= FEW else None for v in lines.values()))
    moves = []
    for b in done:
        gone, bars = b["parts"][-1], prices.get(b["ticker"])
        j = _on(bars, gone["day"], gone["price"])
        if j is not None:
            moves.append(_later(bars, j, gone["price"]))
    out["after"] = after_sale(moves)
    return out


def _split_companies(rows: list, companies, today: str):
    """by_company, or "failed": a fault in the company figures must not take the cards along."""
    try:
        return by_company(rows, *companies(), today)
    except Exception:                                       # noqa: BLE001
        log.exception("trade report: weak companies")
        return "failed"


def report(portfolio, prices_of, picks: list | None = None, older=None, companies=None) -> dict:
    rows, bad = buys(portfolio, older)
    picks = picks or []
    if not rows:
        return {"cards": [], "bad": bad, "patterns": [], "days": 0, "picks": [], "n_picks": 0}
    since = min([b["day"] for b in rows] + [d for d, _ in picks])
    prices = prices_of(sorted({b["ticker"] for b in rows} | {t for _, t in picks}), since)
    first = min(b["day"] for b in rows)
    days = sorted({d for bars in prices.values() for d in bars[0] if d >= first} | {p["day"] for b in rows for p in b["parts"]} | {b["day"] for b in rows})
    cards = [card(k, g, prices, days) for k in LABEL for g in [[b for b in rows if b["group"] == k]] if g]
    plan = [b for b in rows if b["group"] not in (OWN, "unknown") and not b["open"]]
    return {"cards": cards, "bad": bad, "patterns": patterns(plan), "fills": fills([b for b in rows if b["group"] not in (OWN, "unknown")], prices), "n_plan": len(plan), "company": _split_companies([b for b in plan if b["group"] == "nifty200_momentum"], companies, days[-1]) if companies else None, "days": len(days), "since": first, "to": days[-1],
            "no_prices": sorted({b["ticker"] for b in rows if b["ticker"] not in prices}), "picks": after_sale(pick_moves(picks, prices)), "n_picks": len(picks)}


# ------------------------------------------------------------------ for the page --
def unbought_picks(portfolio) -> list:
    """[(day, ticker)] Intraday picks refused only because Intraday buying is off: from the
    stored passes, and from the journal's daily line (its first 20 names) before those."""
    from . import db
    from .new_strategy import _open
    out = set()
    for e in list(portfolio.decision_journal):
        if e.get("action") == "INTRADAY_ENTRIES_OFF":
            out |= {(str(e.get("ts"))[:10], t) for t in e.get("picks") or []}
    since = (datetime.utcnow() - timedelta(days=180)).date().isoformat()
    with db.bounded("scan readings"):
        for doc in db.load_scan_readings("intraday", since):
            out |= {(doc["day"], t) for t, why in _open(doc)[1].items() if why == "intraday_entries_off"}
    return sorted(out)


def companies() -> tuple:
    """({symbol: yearly figures}, {symbol: NSE industry})."""
    from trading import register_v4

    from . import sector_labels
    return register_v4.all_fundamentals(), {t[:-3]: r["industry"] for t, r in sector_labels.nse_index()["rows"].items() if t.endswith(".NS")}


def older_buys(ids: list) -> dict:
    from . import db
    with db.bounded("buy records"):
        return db.buy_records(ids)


_LOCK, _KEPT = threading.Lock(), {}


def view() -> dict:
    """The report, kept for half an hour or until a trade is added. A fault is said, never raised."""
    from . import state
    p = state.portfolio()
    sig = (len(p.trades), str(p.trades[-1].exit_date) if p.trades else "", len(p.positions))
    if not _LOCK.acquire(timeout=WAIT_S):
        return {"error": "another visit is still working it out", "cards": []}
    try:
        if _KEPT.get("sig") == sig and time.monotonic() - _KEPT["t"] < KEEP_S:
            return _KEPT["r"]
        t = time.monotonic()
        try:
            r = report(p, load_prices, unbought_picks(p), older_buys, companies)
        except Exception as e:                                  # noqa: BLE001
            log.exception("trade report card")
            return {"error": type(e).__name__, "cards": []}
        r["took"], r["asof"] = round(time.monotonic() - t, 1), datetime.utcnow() + timedelta(hours=5, minutes=30)
        _KEPT.update(sig=sig, t=time.monotonic(), r=r)
        return r
    finally:
        _LOCK.release()
