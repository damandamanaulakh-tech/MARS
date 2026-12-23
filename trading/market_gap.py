"""Index versus the typical stock — the owner's "bubble" measure.

Owner, 2026-11-26: "now market goes quite high but not much movement in
stocks, this bubble I want to define". On 25 November the Nifty was +7.2%
over 60 sessions while the median stock in the scan list was -2.9%: a gap of
10.1 points, with about a quarter of stocks beating the index.

DISPLAY ONLY. A pure reduction over daily closes the scan already holds: no
network, no config change, and no gate, size, stop or target reads it (a
test asserts engine entry code never branches on it). It describes what has
happened; nothing here was tested as a predictor, and the page says so.

For each window (20 and 60 sessions):
  index      = benchmark close now / close `window` sessions ago - 1
  median     = the median of the same return over the scan list's stocks
  gap        = index - median, in percentage points
  beat       = share of stocks whose return is above the index's
  up         = share of stocks with a positive return
Row D24 (23 Dec 2026): every stock and the index are read on the SAME two days.
The last day is the index's newest day that at least half of the stocks have a
close for, at most STALE_DAYS behind its newest; the first day is `window` index
sessions before it. A stock without a close on either day is left out and
counted. Before, each series used its own last bars, so a missing or late day
compared different stretches. Fewer than MIN_SAMPLE voters = no reading (None).
"""
from __future__ import annotations

from typing import Iterable, Optional

import pandas as pd

WINDOWS = (20, 60)
MIN_SAMPLE = 100
STALE_DAYS = 7

# The words on the card. ASSUMED cut-offs — chosen to describe the owner's
# own example (gap 10.1 points, 26% of stocks ahead of the index), not
# measured against any outcome. Shown on the page as assumptions.
NARROW_GAP_POINTS = 5.0
NARROW_BEAT_SHARE = 0.40
ASSUMED = {
    "narrow_gap_points": NARROW_GAP_POINTS,
    "narrow_beat_share": NARROW_BEAT_SHARE,
    "source": "owner's 25 Nov example; descriptive, not tested as a signal",
}


def _closes(frame) -> Optional[pd.Series]:
    try:
        series = frame["Close"].dropna()
    except Exception:                                          # noqa: BLE001
        return None
    return series if len(series) else None


def _by_day(series: pd.Series) -> dict:
    """{day: close}; the close of a day carries no time of day or time zone."""
    return {t.date(): float(v) for t, v in series.items() if hasattr(t, "date") and v > 0}


def _move(closes: dict, first, last) -> Optional[float]:
    then, now = closes.get(first), closes.get(last)
    return now / then - 1.0 if then and now else None


def state_for(gap_points: Optional[float], beat_share: Optional[float],
              index_return: Optional[float]) -> str:
    """'narrow' = the index is up and carried by few stocks; 'broad' = the
    typical stock is keeping up or ahead; 'falling' = the index itself is
    down; '' = not enough to say."""
    if gap_points is None or beat_share is None or index_return is None:
        return ""
    if index_return <= 0:
        return "falling"
    if gap_points >= NARROW_GAP_POINTS and beat_share < NARROW_BEAT_SHARE:
        return "narrow"
    return "broad"


def reading(history: dict, benchmark, exclude: Iterable[str] = (),
            windows: Iterable[int] = WINDOWS) -> Optional[dict]:
    """The gap reading, or None when the benchmark or the sample is too thin.

    `history` = {ticker: daily OHLCV frame}; `benchmark` = the index's frame;
    `exclude` = names that are not company shares (fund units)."""
    bench = _closes(benchmark)
    if bench is None:
        return None
    index = _by_day(bench)
    days = sorted(index)
    if not days:
        return None
    skip = set(exclude or ())
    stocks = [_by_day(s) for t, f in (history or {}).items() if t not in skip and (s := _closes(f)) is not None]
    last = next((d for d in reversed(days) if (days[-1] - d).days <= STALE_DAYS
                 and sum(d in s for s in stocks) * 2 >= len(stocks)), None)
    if last is None:
        return None
    days = days[:days.index(last) + 1]
    out: dict = {"asof": last.isoformat(), "windows": {}}
    for window in windows:
        if len(days) <= int(window):
            continue
        first = days[-1 - int(window)]
        index_return = _move(index, first, last)
        returns = [v for s in stocks if (v := _move(s, first, last)) is not None]
        if len(returns) < MIN_SAMPLE:
            continue
        ordered = pd.Series(returns)
        median = float(ordered.median())
        beat = float((ordered > index_return).mean())
        gap = (index_return - median) * 100.0
        out["windows"][str(int(window))] = {
            "index_pct": round(index_return * 100.0, 2),
            "median_pct": round(median * 100.0, 2),
            "gap_points": round(gap, 2),
            "beat_share": round(beat, 4),
            "up_share": round(float((ordered > 0).mean()), 4),
            "sample": int(len(returns)),
            "from": first.isoformat(), "to": last.isoformat(), "left_out": len(stocks) - len(returns),
            "state": state_for(gap, beat, index_return),
        }
    return out if out["windows"] else None
