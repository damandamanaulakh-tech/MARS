"""Daily prices from Upstox's public candles (no login), and the offline stand-in used for testing."""
from __future__ import annotations

import gzip
import io
import json
import time
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pandas as pd

from .core import Ctx, on_basis

INDEX = {"^NSEI": "NSE_INDEX|Nifty 50", "^INDIAVIX": "NSE_INDEX|India VIX"}
SPAN = 3600         # Upstox answers at most ten years of daily candles in one request (3,660 days is refused)
NO_ANSWER = object()        # Upstox did not answer (asked again each time); a stock not yet listed answers with an empty list
COLS = ["Open", "High", "Low", "Close", "Volume"]


def _get(url, tries=5):
    for k in range(tries):
        try:
            q = urllib.request.Request(url, headers={"Accept": "*/*", "User-Agent": "python-research"})
            return urllib.request.urlopen(q, timeout=30).read()
        except Exception as e:                                       # noqa: BLE001
            if getattr(e, "code", 0) in (400, 404) or k == tries - 1:
                return None
            time.sleep(1.5 * (k + 1))


def keys() -> dict:
    """{ticker: Upstox key} of every NSE share listed today, and the two indices."""
    raw = _get("https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz")
    if raw is None:
        raise SystemExit("Upstox's stock list did not answer; run again in a minute")
    rows = json.loads(gzip.decompress(raw))
    return {**{r["trading_symbol"] + ".NS": r["instrument_key"] for r in rows if r.get("segment") == "NSE_EQ"}, **INDEX}


def candles(key: str, first: date, last: date):
    """One whole series in one answer: old and new bars are never joined, so a split cannot leave a false jump."""
    raw = _get(f"https://api.upstox.com/v2/historical-candle/{urllib.parse.quote(key, safe='')}/day/{last}/{first}")
    if raw is None:
        return NO_ANSWER
    c = (json.loads(raw).get("data") or {}).get("candles") if raw else None
    if not c:
        return None
    d = pd.DataFrame([x[:6] for x in c], columns=["day", *COLS])
    d.index = pd.to_datetime(d.pop("day").str[:10])
    d = d.astype(float).sort_index()
    return d[~d.index.duplicated(keep="last")]


def candles_long(key: str, first: date, last: date):
    """A span longer than one request may ask for, newest part first. Both parts are asked at the same time and
    stand on the same share basis; an older part that does not exist (a later listing) is simply absent. A part that
    did not answer is no such proof: the stock is then left without prices, and asked again on the next run."""
    parts, end = [], last
    while end >= first:
        start = max(first, end - timedelta(days=SPAN))
        d = candles(key, start, end)
        if d is NO_ANSWER:
            return None
        if d is None:
            break
        parts.append(d)
        end = start - timedelta(days=1)
    if not parts:
        return None
    d = pd.concat(parts).sort_index()
    return d[~d.index.duplicated(keep="last")]


def fetch(firsts: dict, last: date, threads: int = 6) -> dict:
    """{name: bars} for {name: first day wanted}; a name Upstox does not list or answer is absent."""
    k, names = keys(), list(firsts)
    with ThreadPoolExecutor(threads) as ex:
        got = dict(zip(names, ex.map(lambda n: candles_long(k[n], firsts[n], last) if n in k else None, names)))
    return {n: d for n, d in got.items() if d is not None and len(d)}


def offline(root, until="2026-07-17") -> tuple:
    """(bars, nifty, vix) from the files that come with the app: 191 stocks to 17 July 2026. For tests only."""
    bars = {}
    with zipfile.ZipFile(root / "data" / "history_upstox_export_2026-07-19.zip") as z:
        for n in z.namelist():
            if n.endswith(".NS.csv"):
                d = pd.read_csv(io.BytesIO(z.read(n)), index_col=0, parse_dates=True)[COLS].astype(float).sort_index()
                bars[n[:-4]] = d[d.index <= until]
    ix = pd.read_csv(root / "data" / "index_daily_15y.csv")
    ix.index = pd.to_datetime(ix.pop("trade_date"), format="%d-%m-%Y")
    ix = ix.sort_index()
    ix = ix[ix.index <= until]
    n = ix[["nifty_open", "nifty_high", "nifty_low", "nifty_close"]].astype(float).dropna()
    n.columns = COLS[:4]
    return bars, n.assign(Volume=0.0), ix["india_vix_close"].astype(float).dropna()


def place(ctx: Ctx) -> list:
    """Put each buy on the basis of the candles; return the buys that fit no candle (left out, and said)."""
    odd, moved = [], []
    for tr in ctx.trades:
        df = ctx.bars.get(tr.ticker)
        if df is None or tr.day not in df.index:
            odd.append(tr)
            continue
        b = df.loc[tr.day]
        tr.px = on_basis(tr.raw_px, b.Low, b.High, b.Close)
        if tr.px is None:
            odd.append(tr)
        elif tr.px != tr.raw_px:
            moved.append(f"{tr.ticker.replace('.NS', '')} ({tr.raw_px:g} read as {tr.px:g})")
    if moved:
        ctx.say(f"{len(moved)} buys were booked before a split or bonus; their price was put on today's share basis: " + ", ".join(moved[:30]) + ".")
    ctx.trades = [t for t in ctx.trades if t.px is not None]
    return odd


def window(trades) -> tuple:
    """(first day wanted for a traded stock, for a stock that only stands for the market). The app's Register page
    reads 2,600 sessions before a day (about 3,850 calendar days); market readings need under 1,600."""
    first = min(t.day for t in trades).date()
    return first - timedelta(days=3850), first - timedelta(days=2300)
