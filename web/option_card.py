"""Shipment set 2, part 5 (owner, 24 Dec 2026): a stock's option levels from NSE's evening file.
Rows P9 (largest call and put strikes, max pain), P10 (implied volatility against its own past
year). Needs no Upstox login.

Read only, shown on a stock's page. Whether such levels mean anything was tested first
(research/option_levels_2026_12_24); the answer stands beside them. No buy, sale, stop or size
reads them."""
from __future__ import annotations

import gzip
import json
from datetime import date
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "data" / "option_iv_2024_2026.csv.gz"        # one line a stock; the first line holds the days
RESULT = ROOT / "research" / "option_levels_2026_12_24" / "result.json"
YEAR, NEED = 250, 120           # sessions the volatility is ranked against; fewer than NEED say nothing
OLD = 5                         # calendar days: older levels are not shown as today's
MOVED = 0.15                    # the price is this far from the file's: a split the app does not know of, or a large move, and the levels no longer fit
NEAR = 20                       # days to the expiry from which the test's readings of the last days are the ones to show


@lru_cache(maxsize=1)
def _seed_days() -> tuple:
    with gzip.open(SEED, "rt") as f:
        return tuple(f.readline().rstrip("\n").split(",")[1:])


def last_seed_day() -> str:
    return _seed_days()[-1]


def _seed(symbol: str) -> dict:
    """{day: implied volatility} of one stock from the file that comes with the app."""
    with gzip.open(SEED, "rt") as f:
        for line in f:
            if line.startswith(symbol + ","):
                return {d: float(v) for d, v in zip(_seed_days(), line.rstrip("\n").split(",")[1:]) if v}
    return {}


@lru_cache(maxsize=2)
def tested(near: bool) -> dict:
    """What the test of these levels found, in the figures the page prints; read about a month
    before the expiry, or about a week before it."""
    r = json.loads(RESULT.read_text())
    at = r["last_days"] if near else r
    mean = lambda rows, key: sum(x["n"] * x[key] for x in rows) / sum(x["n"] for x in rows)           # noqa: E731
    top = [x for k, x in r["iv"].items() if k.endswith("|4")]
    side = lambda s: [x for k, x in at["walls"].items() if k.startswith(s)]                            # noqa: E731
    return {"cases": at["stock_expiries"], "expiries": r["expiries"], "from": r["from"][:4], "to": r["to"][:4], "when": "a week" if near else "a month",
            "call": mean(side("call"), "beyond"), "call_chance": mean(side("call"), "chance"), "put": mean(side("put"), "beyond"), "put_chance": mean(side("put"), "chance"),
            "nearer": mean(at["pain"].values(), "nearer"),
            "inside": at["inside"], "priced": mean(top, "iv"), "moved": mean(top, "moved")}


def rank(now: float, past: list) -> dict | None:
    """The share of the past year's readings below today's, in percent."""
    past = [v for v in past if v is not None][-YEAR:]
    return {"below": 100 * sum(v < now for v in past) / len(past), "n": len(past), "low": min(past), "high": max(past)} if len(past) >= NEED else None


def _moved(spot: float, day: str, closes) -> bool:
    """Do the stored daily closes say that the file's prices are on another share basis, or far away?
    Closes from before the file's day say nothing about it."""
    if closes is None or not len(closes):
        return False
    since = closes[closes.index.strftime("%Y-%m-%d") >= day]        # the first can be the file's own day, put on the new basis since
    return any(abs(float(c) / spot - 1) > MOVED for c in (*since[:1], *since[-1:]) if c > 0)


def view(symbol: str, today: date, closes=None) -> dict:
    """What the page shows, or {"why": …}. Raises when the database cannot be read."""
    from trading.corporate_actions import share_actions_between
    from . import db
    rows = db.option_rows(symbol, YEAR + 10)
    if not rows:
        return {"why": "NSE's evening file is not stored yet"}
    day, got, whole = next((r for r in rows if r[1] or r[2]), rows[0])      # a file that could not be read completely does not hide the one before it
    file = f"NSE's option file of {date.fromisoformat(day):%d %b}"
    if (today - date.fromisoformat(day)).days > OLD:
        return {"why": f"the newest one that could be read, {file}, is too old"}
    if not got:
        return {"why": f"{file} has nothing under this name" + ("" if whole else "; it could not be read completely")}
    expiry = date.fromisoformat(got["expiry"])
    left = (expiry - today).days
    if left < 1:
        return {"why": f"the options in {file} ended on {expiry:%d %b}"}
    if share_actions_between(symbol, day, today):
        return {"why": f"the stock had a split or a bonus after {file}, so its levels no longer fit"}
    if _moved(got["spot"], day, closes):
        return {"why": f"{file} has the stock at ₹{got['spot']:,.2f}, and its price is far from that now, so its levels no longer fit"}
    past = {**_seed(symbol), **{d: r["iv"] for d, r, _ in rows if r}}
    iv = got.get("iv")
    return {**got, "day": date.fromisoformat(day), "until": expiry, "near": left <= NEAR, "move": 100 * iv * (left / 365) ** 0.5 if iv else None,
            "iv_rank": rank(iv, [v for d, v in sorted(past.items()) if d < day]) if iv else None, "test": tested(left <= NEAR)}
