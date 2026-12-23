"""Quote router: choose between Upstox (real-time) and yfinance (delayed).

When an Upstox access token is provided, route quote requests through the
Upstox REST quotes endpoint. Falls back to yfinance silently if:
  - No token is provided
  - Instrument key is unknown for that ticker
  - Upstox API returns an error or times out

This module is the single seam between the engine and the data source.
Engine code calls `fetch_quotes(tickers, upstox_client=...)` and doesn't
care which source produced the price.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Dict, Optional

from .brokers.upstox import UpstoxClient
from .brokers.upstox_instruments import to_instrument_keys
from .calendars import is_market_open
from .data import fetch_quotes as fetch_quotes_yf
from . import quote_evidence as qe
from .portfolio_marks import positive_price


log = logging.getLogger(__name__)


# External review on PR#40: per-ticker provenance so an export can never label
# a yfinance daily close as "live". Updated on every fetch; read-only for
# callers.
LAST_SOURCES: dict = {}
#: {"at": when Upstox last answered with a real-time price} (row D23, the header)
LAST_LIVE: dict = {}


def fetch_quotes(
    tickers: list[str],
    upstox_client: Optional[UpstoxClient] = None,
) -> Dict[str, float]:
    """Returns {ticker: last_price} using Upstox if available, else yfinance."""
    if not tickers:
        return qe.QuoteBatch()

    if upstox_client is None or not upstox_client.is_connected():
        # OWNER COMPLAINT 2026-08-26 ("you r like far away"): before this,
        # a login-less day fell straight to yfinance, which Yahoo
        # 429-blocks from Render — i.e. NO prices at all until the daily
        # login. Upstox intraday 1-minute candles are PUBLIC (verified
        # live), so a tokenless day now gets ~1-minute-delayed prices,
        # honestly labelled. yfinance stays as the last resort.
        out = _intraday_fallback(tickers)
        still = [t for t in tickers if t not in out]
        if still:
            yf = fetch_quotes_yf(still)
            qe.merge(out, yf)
            for t in yf:
                LAST_SOURCES[t] = "yf_close"
                out.evidence.setdefault(t, qe.make(yf[t], "yf_close", interval="1d"))
        return _complete_evidence(out, tickers)

    # BATCHED (2026-07-31): one HTTP call per 250 instruments instead of one
    # per stock. A 43-name book previously fired 43 sequential requests, slow
    # enough to time out and look like "no live prices".
    keymap = to_instrument_keys(tickers)
    out = qe.QuoteBatch()
    missing: list[str] = [t for t in tickers if t not in keymap]

    keys = [keymap[t] for t in tickers if t in keymap]
    prices_by_key: Dict[str, float] = {}
    if keys:
        try:
            prices_by_key = upstox_client.get_ltp(keys) or {}
        except Exception as e:  # noqa: BLE001
            log.warning("Upstox batch LTP failed (%d keys): %s", len(keys), e)

    for ticker in tickers:
        ikey = keymap.get(ticker)
        if not ikey:
            continue
        px = prices_by_key.get(ikey)
        if positive_price(px) is not None:
            out[ticker] = float(px)
            ev = (getattr(prices_by_key, "evidence", {}) or {}).get(ikey)
            out.evidence[ticker] = ev or qe.make(float(px), "upstox")
            LAST_SOURCES[ticker] = "upstox"
            if is_market_open():             # after the close Upstox repeats the last trade
                LAST_LIVE["at"] = datetime.now(timezone.utc)
        else:
            missing.append(ticker)

    # Fallback for anything Upstox LTP couldn't supply: today's public
    # 1-minute candle first (≈15-60s delayed, labelled), yfinance last.
    if missing:
        delayed = _intraday_fallback(missing, client=upstox_client)
        qe.merge(out, delayed)
        still = [t for t in missing if t not in delayed]
        if still:
            yf_fallback = fetch_quotes_yf(still)
            qe.merge(out, yf_fallback)
            for t in yf_fallback:
                LAST_SOURCES[t] = "yf_close"     # daily close, NOT a live tick
                out.evidence.setdefault(t, qe.make(yf_fallback[t], "yf_close", interval="1d"))

    return _complete_evidence(out, tickers)


def _complete_evidence(batch, tickers):
    for ticker in tickers:
        if ticker not in batch:
            batch.evidence[ticker] = qe.make(None, "unavailable", status="unavailable", reason="No provider returned a usable price")
            LAST_SOURCES.pop(ticker, None)
    return batch


def _intraday_fallback(tickers: list[str],
                       client: Optional[UpstoxClient] = None,
                       cap: int = 120) -> Dict[str, float]:
    """{ticker: last 1-minute close} from the PUBLIC intraday endpoint,
    labelled 'upstox_1min_delayed' in LAST_SOURCES. Works with no login:
    when no connected client is passed, the tokenless history client
    (attached at boot since 2026-08-20) carries the calls. Bounded to
    `cap` names — one HTTP call per instrument."""
    out = qe.QuoteBatch()
    if not tickers:
        return out
    if client is None:
        try:
            from .data import history_broker
            client = history_broker()
        except Exception:                                     # noqa: BLE001
            client = None
    if client is None:
        return out
    keymap = to_instrument_keys(tickers[:cap])
    for t in tickers[:cap]:
        ikey = keymap.get(t)
        if not ikey:
            continue
        try:
            r = client.get_intraday_last(ikey)
        except Exception:                                     # noqa: BLE001
            r = None
        if r and positive_price(r[0]) is not None:
            out[t] = float(r[0])
            out.evidence[t] = qe.make(float(r[0]), "upstox_1min_delayed",
                                      provider_at=r[1] if len(r) > 1 else None, interval="1m",
                                      timestamp_kind="bar_start")
            LAST_SOURCES[t] = "upstox_1min_delayed"
    return out


def status(upstox_client: Optional[UpstoxClient]) -> dict:
    """Returns which source the router will use right now, plus a health flag.

    FIX (2026-07-12): datacenter Yahoo is 429-blocked, so 'yfinance' really
    means 'degraded — prices may be stale/empty and scans can starve'. Surface
    that loudly + show hours until the Upstox token expires (03:30 IST daily)."""
    if upstox_client is None or not upstox_client.is_connected():
        return {
            "source": "yfinance", "reason": "no_upstox_token", "healthy": False,
            "hours_left": None,
            "message": "Upstox not connected — prices run on ~1-minute-"
                       "delayed public candles (2026-08-26 wire). Log in "
                       "for real-time ticks.",
        }
    hours = None
    try:
        hours = upstox_client.hours_until_expiry()
    except Exception:
        pass
    if hours is not None and hours <= 0:
        return {
            "source": "yfinance", "reason": "token_expired", "healthy": False,
            "hours_left": 0,
            "message": "Upstox token EXPIRED (they die 03:30 IST daily). "
                       "Prices run on ~1-minute-delayed public candles "
                       "until you reconnect.",
        }
    return {
        "source": "upstox", "reason": "ok", "healthy": True,
        "hours_left": round(hours, 1) if hours is not None else None,
        "message": "Upstox live" + (f" · token ~{hours:.0f}h left" if hours else ""),
    }
