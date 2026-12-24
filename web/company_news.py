"""Rows D6, D40, D41: one stock's news and filings, and the world's headlines.

The stock card asks when it is opened and keeps the answer 30 minutes in memory.
Display only: nothing here buys, sells, moves a stop or changes a score.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timedelta

from trading import company_filings, news_feed, shareholding_filing

from . import clock

log = logging.getLogger(__name__)
KEEP_S = 1800.0             # row D6: kept for 30 minutes
RETRY_S = 120.0             # a source that did not answer is asked again after this
FILING_DAYS = 45            # one quarter's results and what followed them
SHOW_FILINGS = 20
OLD_SALES = 550             # days: a year end older than about 18 months is not "last year"
MAX_KEPT = 60               # stocks held in memory
_KEPT: dict = {}
_LOCK = threading.Lock()


def sales_crore(ticker: str) -> tuple:
    """(last reported year's sales in crore, the year's end), or (None, why not)."""
    from trading.valuation import snapshot
    from .candle_chart import load_ohlcv
    try:
        bars = load_ohlcv(ticker, tail=5)
        price = float(bars["Close"].dropna().iloc[-1]) if bars is not None and len(bars) else None
        rec = snapshot.snapshot(ticker, price=price)
    except Exception as e:
        log.warning("sales of %s: %s", ticker, e)
        return None, "last year's sales could not be read"
    sales = (rec.get("fields") or {}).get("revenue")
    if not isinstance(sales, (int, float)) or sales <= 0:
        return None, "last year's sales are not stored for this company"
    year = str(rec.get("period_end") or "")
    if year < (clock.ist_now().date() - timedelta(days=OLD_SALES)).isoformat():
        return None, f"the last stored year's sales are old (year to {year or 'unknown'})"
    return sales / 1e7, year


def _filings(ticker: str, today: date) -> dict:
    symbol = ticker.rsplit(".", 1)[0]
    rows = [r for r in company_filings.fetch(today - timedelta(days=FILING_DAYS), today, symbol=symbol, timeout=12.0) if r["symbol"] == symbol]
    if any(r["crore"] for r in rows):
        sales, year = sales_crore(ticker)
        for r in rows:
            if r["crore"]:
                r["share"] = round(r["crore"] / sales * 100, 1) if sales else None
                r["year"] = year
    return {"rows": rows[:SHOW_FILINGS], "more": max(0, len(rows) - SHOW_FILINGS), "since": (today - timedelta(days=FILING_DAYS)).isoformat()}


def _headlines(ticker: str) -> dict:
    found = news_feed.fetch_headlines(ticker, limit=news_feed.CARD_HEADLINES, attempts=1, timeout=10.0, newest=True)
    if found is None:
        raise RuntimeError("Google News did not answer")
    news_feed.judge(ticker, found, "")                          # puts the event tags on every headline
    return {"rows": [{**news_feed.headline_row(h), "day": clock.gmt_day(h.published)} for h in found], "days": news_feed.LOOKBACK_DAYS}


def _stored_filings(ticker: str) -> dict:
    """What the app itself read last, for when NSE does not answer the card."""
    from . import news_jobs
    doc = news_jobs.latest(news_jobs.FILINGS) or {}
    rows = [r for r in doc.get("rows") or [] if r.get("symbol") == ticker.rsplit(".", 1)[0]]
    return {"rows": rows, "since": doc.get("since") or doc.get("day"), "stored_at": clock.to_ist(doc.get("at"), "%d %b %H:%M")} if rows else {}


def _owners(ticker: str, today: date) -> dict:
    """Row D30: the stored ownership when it is this quarter's, else NSE is asked; with the pledge and the next results day."""
    from trading import company_facts, external_panels
    from .company_facts_job import due_quarter
    facts, rows = company_facts.stored(ticker), company_facts.quarters(ticker)
    beside = {"change": {}, "pledge": facts.get("pledge"), "results": facts.get("results")}
    newest = rows[0] if rows and rows[0].get("shares") else None
    if not newest or str(newest["quarter"]) < due_quarter(today).isoformat():
        try:
            return {**shareholding_filing.latest(ticker.rsplit(".", 1)[0]), **beside}
        except Exception as e:                              # noqa: BLE001
            log.warning("shareholding of %s: %s", ticker, e)
            if not newest:
                return {"error": True, **beside}
    held = external_panels.institutional_holdings(ticker) or {}
    return {**newest, "day": str(newest["quarter"]), **beside, "change": {k: held.get(f"{k}_delta") for k in ("fii", "dii", "mf")}}


FIGURE_WORDS = {"TotalRevenue": "sales", "NetIncome": "profit", "BasicEPS": "earnings a share", "OperatingIncome": "operating profit", "EBITDA": "EBITDA",
                "TotalDebt": "debt", "OperatingCashFlow": "cash from operations", "FreeCashFlow": "free cash flow"}


def figures(ticker: str) -> dict | None:
    """Row D17: where the stored yearly and quarterly figures come from, and which were restated since the app first read them."""
    from . import db
    rows = db.load_figures(ticker.rsplit(".", 1)[0])
    if not rows:
        return None
    changed = []
    for r in rows:
        for w in (r.get("was") or [])[-1:]:
            name = str(r["field"])
            yearly = name.startswith("annual")
            name = name.removeprefix("annual").removeprefix("quarterly")
            changed.append({"what": FIGURE_WORDS.get(name, name), "yearly": yearly, "as_of": r["as_of"], "was": w["value"], "now": r["value"], "seen": w.get("until") or ""})
    read = [r["fetched"] for r in rows if r.get("fetched")]
    return {"currency": sorted({r["currency"] for r in rows if r.get("currency")}), "source": rows[0].get("source") or "", "read": max(read, default=""),
            "to": max(r["as_of"] for r in rows), "changed": sorted(changed, key=lambda c: (c["seen"], c["as_of"]), reverse=True)[:6]}


def for_card(ticker: str) -> dict:
    """{headlines, filings, options}, each {...} or {error}; each source kept on its own. And the stored figures' origin."""
    today, out = clock.ist_now().date(), {}
    for part, ask in (("headlines", lambda: _headlines(ticker)), ("filings", lambda: _filings(ticker, today)),
                      ("options", lambda: _owners(ticker, today))):
        key = (part, ticker, today)
        with _LOCK:
            kept = _KEPT.get(key)
        if kept is None or time.monotonic() > kept[0]:
            try:
                got = {**ask(), "asked": clock.ist_now().strftime("%H:%M")}
            except Exception as e:
                log.warning("%s of %s: %s", part, ticker, e)
                got = {"error": True, "asked": clock.ist_now().strftime("%H:%M"), **(_stored_filings(ticker) if part == "filings" else {})}
            kept = (time.monotonic() + (RETRY_S if got.get("error") else KEEP_S), got)
            with _LOCK:
                _KEPT.pop(key, None)
                _KEPT[key] = kept
                while len(_KEPT) > 3 * MAX_KEPT:
                    _KEPT.pop(next(iter(_KEPT)))
        out[part] = kept[1]
    out["figures"] = figures(ticker)
    return out
