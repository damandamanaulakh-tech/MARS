"""Short-interest proxy from futures open interest — Node 7 of the audit
work plan (owner order 2026-08-23: "start fixing ur pending and flaws one
by one").

THE FLAW THIS CLOSES (audit F6/Node 7): the AM07 composite's
`short_interest` component was a CONSTANT 50 — 5% of the swing and
positional score was a number that never moved, and both of those modes run
in the daily rotation and can buy. NSE serves no free short-interest feed,
but the committed F&O open-interest panel (data/fo_oi_daily_2024_2026.csv,
278 symbols) carries the honest cousin: futures OI read against price.

THE PROXY, and it is LABELLED a proxy: true short interest (borrowed-share
ratio) does not exist for NSE cash equities at ₹0. What futures OI gives:
  * OI RISING while price FALLS  = short build-up   → bearish → LOW score
  * OI FALLING while price RISES = short covering   → constructive → HIGH
  * OI RISING with price RISING  = long build-up    → mildly constructive
  * OI FALLING with price FALLING= long unwinding   → mildly bearish
Classic F&O read, computed over a 5-session window, scaled by the size of
the OI move (10% OI change = full tilt, capped).

ROW D2 (23 Dec 2026): the days since the committed file ended are stored every
evening from NSE's own F&O file. Tested before it could move a score again
(research/futures_oi_2026-12-23): over 76,807 readings the rank correlation with
the next 5, 20 and 60 sessions is between -0.015 and +0.014. So the score stays
at the neutral 50 it has had since the file went stale, unless the owner turns
on `futures_oi_score_enabled`; the reading itself is shown on the stock card.

HONESTY RULES:
  * STALENESS: the panel is a committed file that refreshes only when the
    owner's Colab run lands (or a future live chain job). A reading older
    than MAX_AGE_DAYS returns the NEUTRAL 50 — a 16-day-old OI signature
    must not wear today's confidence. The component self-activates
    whenever fresh data arrives, with no code change.
  * COVERAGE: only ~278 names trade F&O. Everything else returns neutral
    50 — absence of a derivatives market is not information about shorts.
  * NEVER raises: any failure returns 50.0, exactly the old stub value, so
    the failure mode of this fix is the world before it.
"""
from __future__ import annotations

import logging
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

_CSV = Path(__file__).resolve().parents[2] / "data" / "fo_oi_daily_2024_2026.csv"

#: Sessions over which OI and price direction are compared. ASSUMED (the
#: classic build-up read uses ~a week); registry defines no window.
WINDOW = 5
#: OI %-change treated as a full-strength move. ASSUMED, capped scaling.
FULL_TILT_OI_PCT = 0.10
#: A panel older than this returns neutral — stale OI is not today's shorts.
MAX_AGE_DAYS = 10
#: Open interest is counted in shares, so a split or bonus multiplies it overnight.
#: No reading across a one-day change beyond these: 129 of 109,776 stock-days since
#: July 2024, of which 22 at a share action, 54 in a contract's first three weeks
#: and 53 in index contracts or rare large moves (research/futures_oi_2026-12-23/jumps.py).
JUMP = (0.55, 1.9)
RETRY_S = 600                      # a reading made while the store could not be read is asked again after this

_READER = None                     # fn() -> {day: {symbol: [futures, calls, puts]}}
_SWITCH = None                     # fn() -> bool: may the reading enter the score
_cache: Optional[dict] = None      # {symbol: [(iso_date, fut_oi), ...] tail}
_cache_last: str = ""
_cache_until: Optional[float] = None


def set_reader(fn) -> None:
    global _READER
    _READER = fn


def set_switch(fn) -> None:
    global _SWITCH
    _SWITCH = fn


def in_score() -> bool:
    """Off unless switched on; never in a backtest, which would see today's
    positions on every past day."""
    from ..data import is_backtest_mode
    return bool(_SWITCH and _SWITCH()) and not is_backtest_mode()


def forget() -> None:
    """New days were stored: the next reading loads them."""
    global _cache
    _cache = None


def share_action_between(symbol: str, after: str, upto: str) -> bool:
    """A split, bonus or other share action with its ex-date after `after` and on
    or before `upto`, from the lists the app holds."""
    from .. import corporate_actions as tca
    try:
        rows = tca.parse_rows(tca.window_rows(symbol)) + [r for r in (tca._SHARE_LOG.get("rows") or ()) if r.get("symbol") == symbol]
    except Exception:                                        # noqa: BLE001
        return False
    return any(after < str(r.get("ex_date") or "") <= upto for r in rows)


def comparable(symbol: str, days, values, today: Optional[date] = None) -> bool:
    """May the last WINDOW + 1 days of one stock's open interest be compared? The
    newest is at most MAX_AGE_DAYS old and not ahead, none is missing in between,
    and no share action or jump changed what a contract counts."""
    if len(days) < WINDOW + 1:
        return False
    days, values = [str(d)[:10] for d in days[-1 - WINDOW:]], [float(v) for v in values[-1 - WINDOW:]]
    first, last, now = date.fromisoformat(days[0]), date.fromisoformat(days[-1]), today or date.today()
    return (timedelta(0) <= now - last <= timedelta(days=MAX_AGE_DAYS) and last - first <= timedelta(days=MAX_AGE_DAYS)
            and all(a > 0 and JUMP[0] < b / a < JUMP[1] for a, b in zip(values, values[1:]))
            and not share_action_between(symbol, days[0], days[-1]))


def _load() -> dict:
    """One pass over the committed panel and the stored days since; keep only
    each symbol's tail. The store wins a day both hold."""
    global _cache, _cache_last, _cache_until
    if _cache is not None and (_cache_until is None or time.monotonic() < _cache_until):
        return _cache
    until = None
    import csv
    tails: dict[str, list] = {}
    last = ""
    try:
        with open(_CSV, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                d, s = row.get("date", ""), row.get("symbol", "")
                try:
                    oi = float(row.get("fut_oi") or 0)
                except ValueError:
                    continue
                if not d or not s or oi <= 0:
                    continue
                tails.setdefault(s, []).append((d, oi))
                if d > last:
                    last = d
    except OSError as e:
        log.warning("futures OI panel unreadable: %s", e)
        tails, last = {}, ""
    try:
        for d, day in (_READER() if _READER else {}).items():
            for s, v in day.items():
                if v[0] > 0:
                    tails.setdefault(s, []).append((d, float(v[0])))
            last = max(last, d)
    except Exception as e:                                   # noqa: BLE001
        log.warning("stored open interest unread: %s", e)
        until = time.monotonic() + RETRY_S
    for s in tails:
        tails[s] = sorted(dict(tails[s]).items())[-(WINDOW + 5):]
    _cache, _cache_last, _cache_until = tails, last, until
    return _cache


def panel_asof() -> str:
    """Newest date in the committed panel ('' when unreadable)."""
    _load()
    return _cache_last


def reading(ticker: str, close, today: Optional[date] = None) -> Optional[dict]:
    """{score, day, since, oi_pct, price_pct, what}, or None: no futures, two days
    that cannot be compared (see comparable), or no price on one of them.

    `close` is the price series the caller already holds. Both legs are read on
    the same two dates (row D2: they were each series' own last bars, so a price
    history a day longer compared other days)."""
    sym, now = ticker.rsplit(".", 1)[0].upper(), today or date.today()
    rows = [r for r in _load().get(sym) or () if r[0] <= now.isoformat()]      # a day ahead is no reading
    if not comparable(sym, [r[0] for r in rows], [r[1] for r in rows], now):
        return None
    (d0, then), (d1, oi) = rows[-1 - WINDOW], rows[-1]
    by_day = {str(k)[:10]: float(v) for k, v in close.dropna().tail(40).items()}
    if not by_day.get(d0) or not by_day.get(d1):
        return None
    oi_chg, px_chg = oi / then - 1.0, by_day[d1] / by_day[d0] - 1.0
    # Strength: 10% OI move = full tilt (25 points); capped.
    tilt = abs(max(-1.0, min(1.0, oi_chg / FULL_TILT_OI_PCT))) * 25.0
    # falling price: rising OI = short build-up (bad), falling OI = long
    # unwinding (mildly bad). Rising price: falling OI = short covering
    # (good), rising OI = long build-up (mildly good).
    if px_chg < 0:
        score, what = (50.0 - tilt, "shorts building") if oi_chg > 0 else (50.0 - tilt / 3, "longs leaving")
    else:
        score, what = (50.0 + tilt, "shorts covering") if oi_chg < 0 else (50.0 + tilt / 3, "longs building")
    return {"score": round(score, 1), "day": d1, "since": d0, "oi_pct": round(100 * oi_chg, 1), "price_pct": round(100 * px_chg, 1), "what": what}


def score_short_interest(ticker: str, close, today: Optional[date] = None) -> float:
    """0-100 component score. 50 = neutral (non-F&O name, stale panel, or
    any failure — the exact value the old stub always returned)."""
    try:
        got = reading(ticker, close, today)
        return got["score"] if got else 50.0
    except Exception as e:                                   # noqa: BLE001
        log.warning("short-interest proxy failed for %s: %s", ticker, e)
        return 50.0
