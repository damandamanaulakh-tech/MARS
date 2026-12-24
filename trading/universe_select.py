"""Pick the tradeable universe by real rupee liquidity — pure reduction.

OWNER ORDER 2026-08-30: "No automation for weekly new batch of stocks /
batch size also reduce to 500 from 2300+", and from the options card: "Top
500 by liquidity/turnover, weekly, replaces the 50".

WHY TURNOVER AND NOT TRADED QUANTITY. The committed delivery file carries
`ttl_trd_qnty` for every NSE name, which is tempting because it covers the
whole market — but it is a SHARE COUNT. Ranking on it puts penny stocks at
the top: ten million shares at Rs 3 is Rs 3 crore, while fifty thousand
shares at Rs 4,000 is Rs 20 crore. So the ranking uses close x volume, the
same rupee-turnover measure `risk.passes_liquidity` already gates entries
with. One measure of liquidity in the app, not two.

MEDIAN, not mean: one block deal or one delivery day must not lift a
normally-thin stock into the tradeable set.

HONEST LIMIT, and it is why `select_liquid_universe` returns the sample
size beside the list: this ranks the names the OHLCV store actually holds.
The store grows every Friday, so the ranking converges on a true top-500 of
the market as it fills. Until it does, the picked list is the top N of what
is stored — the caller states that on the page and in the journal rather
than shipping a short list as though it were a full 500.

Pure: no network, no config mutation, no engine import.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable, Optional

# Owner order 2026-08-30: 500, down from the ~2,300-name full-NSE list.
DEFAULT_TARGET = 500
# Bars of history a name needs before its liquidity is judged. A fortnight
# of trading; fewer and one quiet week decides the rank.
MIN_BARS = 10
# Rupee-turnover floor = the live entry gate's own bar.
#
# AUDIT F-11 (2026-10-02): this said "matched to the live entry gate (Rs 1
# crore)" while risk_v2.passes_liquidity refuses any buy under Rs 5 crore —
# so names between Rs 1 and 5 crore were scanned every day and could never
# be bought. The bar is now READ from LiquidityRules, so the two cannot drift
# apart again. The statistic stays a 20-day MEDIAN on purpose (one block-deal
# day must not lift a thin name in); the entry gate's 5-day mean still
# decides each buy.
from .risk_v2 import LiquidityRules as _LiquidityRules

# Row D13. A stock whose last bar is this many days behind the store's usual
# last day has stopped trading (ASSUMED: past any run of holidays, short of a
# month). A tradeable list shorter than MIN_LISTED is a fault, not a market.
OLD_BAR_DAYS = 15
MIN_LISTED = 1000

MIN_TURNOVER = float(_LiquidityRules().min_rupee_volume_5d_cr) * 1_00_00_000.0


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    n = len(s)
    mid = n // 2
    return s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2.0


def median_turnover(candles: Iterable, lookback: int = 20) -> Optional[float]:
    """Median daily close x volume over the last `lookback` bars.

    `candles` are the stored rows [date, o, h, l, c, v]. None when the name
    has too little history to judge — never 0.0, which would read as "known
    to be illiquid" rather than "not enough data".
    """
    rows = [c for c in (candles or []) if c and len(c) >= 6]
    if len(rows) < MIN_BARS:
        return None
    tail = rows[-int(lookback):] if lookback else rows
    vals = []
    for c in tail:
        try:
            close, vol = float(c[4]), float(c[5])
        except (TypeError, ValueError):
            continue
        if close > 0 and vol > 0:
            vals.append(close * vol)
    if len(vals) < MIN_BARS:
        return None
    return _median(vals)


def select_liquid_universe(docs: Iterable[dict],
                           target: int = DEFAULT_TARGET,
                           lookback: int = 20,
                           blocklist: Iterable[str] = (),
                           always_include: Iterable[str] = (),
                           exclude: Iterable[str] = (),
                           listed: Iterable[str] = (),
                           also: Iterable[str] = ()) -> dict:
    """Rank stored names by median rupee turnover and take the top `target`.

    docs            — raw store docs {ticker, candles}, e.g. db.history_tails
    always_include  — names that ride along whatever their rank. HELD names,
                      so a position can never fall out of its own scan
                      universe (the same rule engine.scan_universe applies),
                      and since 2026-09-10 also WATCHLIST names, on the
                      owner's order: "keep the entire watch list in new
                      download on friday ... some current work done on watch
                      list must be kept". A watched name is watched precisely
                      because it is not a position yet, so dropping it on a
                      turnover cut loses the reasoning the owner accumulated.
                      (The return key stays `held_added` for compatibility;
                      it means "carried in regardless of rank".)

    exclude         — names never RANKED (2026-10-16: fund units, which are
                      not stocks — universes.fund_unit_tickers), so none can
                      take one of the `target` slots by turnover. Counted as
                      `skipped_fund` so the batch card can say so. A name in
                      both sets is still CARRIED by always_include (a held
                      fund unit keeps its exits); the caller decides what
                      rides along.

    also            — names that ride along like always_include, but only while
                      they are listed and trading (row D43: the Dashboard's
                      watch list must not keep a stock that has left).

    listed          — the tradeable list in use (row D13). A stored stock that
                      is not on it is not ranked; a carried one still rides.

    Returns {tickers, ranked, sample, judged, skipped_thin, skipped_illiquid,
    skipped_fund, skipped_unlisted, skipped_old, short_by} — `short_by` is how many names the target is
    missing, so the caller can say so instead of presenting a short list as a
    full one.
    """
    banned = {t.upper() for t in (blocklist or ())}
    excluded = {t.upper() for t in (exclude or ())}
    # a list that short is a fault, not a market: no check rather than a purge
    known = {t.upper() for t in listed} if listed and len(listed) >= MIN_LISTED else None
    scored: list[tuple[float, str]] = []
    ends: dict = {}
    last: dict = {}                       # every stored stock's last day, ranked or not
    thin = illiquid = fund = 0
    unlisted: list = []
    for doc in docs or []:
        ticker = (doc or {}).get("ticker") or ""
        if not ticker or ticker.upper() in banned:
            continue
        if ticker.upper() in excluded:
            fund += 1
            continue
        if known is not None and ticker.upper() not in known:
            unlisted.append(ticker)
            continue
        last[ticker] = str((doc.get("candles") or [[""]])[-1][0])[:10]
        turnover = median_turnover(doc.get("candles"), lookback)
        if turnover is None:
            thin += 1
            continue
        if turnover < MIN_TURNOVER:
            illiquid += 1
            continue
        scored.append((turnover, ticker))
        ends[ticker] = last[ticker]

    # Row D13: a stock that stopped trading keeps its old turnover for ever.
    # Judged against the day most of the store reaches, not against today: a
    # store that is late as a whole still ranks, and one wrong date moves nothing.
    usual = sorted(ends.values())[len(ends) // 2] if ends else ""
    try:
        cutoff = (date.fromisoformat(usual) - timedelta(days=OLD_BAR_DAYS)).isoformat()
    except ValueError:
        cutoff = ""
    fresh = [(v, t) for v, t in scored if ends[t] >= cutoff]
    old, scored = sorted(t for _v, t in scored if ends[t] < cutoff), fresh
    scored.sort(key=lambda kv: (-kv[0], kv[1]))
    picked = [t for _v, t in scored[:int(target)]]

    riders = [t for t in (also or ()) if last.get(t) and last[t] >= cutoff]
    held = [t for t in dict.fromkeys([*(always_include or ()), *riders])
            if t and t not in picked and t.upper() not in banned]
    tickers = sorted(set(picked) | set(held))

    return {
        "tickers": tickers,
        "ranked": [{"ticker": t, "turnover": round(v, 2)}
                   for v, t in scored[:int(target)]],
        "sample": len(scored) + thin + illiquid + len(old),
        "judged": len(scored),
        "skipped_thin": thin,
        "skipped_illiquid": illiquid,
        "skipped_fund": fund,
        "skipped_unlisted": len(unlisted),
        "skipped_old": len(old),
        "unlisted": sorted(unlisted), "old": old,
        "held_added": sorted(held),
        "short_by": max(0, int(target) - len(picked)),
    }
