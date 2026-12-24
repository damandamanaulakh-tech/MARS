"""Rows D6, D40, D41: news and filings the app reads by itself, a few times a day.

- the headlines of held stocks (the morning pass reads up to 60 stocks once);
- what every scan-list company told the exchange, with the size of new orders;
- market-wide headlines.
Display only, like the pages that show them. A source that fails keeps what was
stored before and is named in the log; a run never raises.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from . import clock

log = logging.getLogger(__name__)
FILINGS, WORLD = "filings", "world_news"
TEXT = 220                  # characters kept of a filing: the whole list is one document
KEPT_FILINGS = 1500


def run(where: str, held: bool = True) -> dict:
    out = {}
    for name, work in (("held", _held if held else None), (FILINGS, _filings), (WORLD, _world)):
        if work is None:
            continue
        try:
            out[name] = work(where)
        except Exception as e:                              # noqa: BLE001
            log.exception("[%s] news job, %s", where, name)
            out[name] = f"failed: {type(e).__name__}"
    log.info("[%s] news job: %s", where, out)
    return out


def _held(where: str) -> str:
    from . import state
    from .scheduler import run_news_feed
    names = sorted(state.portfolio().positions)
    if not names:
        return "nothing held"
    got = run_news_feed(where, limit=len(names), tickers=names, merge=True)
    return f"{len(names)} asked" if got else "failed"


def _filings(where: str) -> str:
    from trading import company_filings
    from . import company_news, db, state
    if not db.is_connected():
        return "no database"
    cfg, p, today = state.cfg(), state.portfolio(), clock.ist_now().date()
    mine = {str(t).rsplit(".", 1)[0] for t in (*(cfg.custom_universe or ()), *p.positions)}
    # from yesterday; after a weekend from the last day there is, five at most. A later run of the same day begins
    # where the first one did, or it would replace the weekend's filings with Sunday's.
    kept = db.load_nse_days(FILINGS, 1, strict=True)
    last = (kept[0].get("since") if kept[0]["day"] == today.isoformat() else kept[0]["day"]) if kept else None
    start = max(today - timedelta(days=5), min(today - timedelta(days=1), date.fromisoformat(last) if last else today))
    rows = [{**r, "text": r["text"][:TEXT]} for r in company_filings.fetch(start, today) if r["symbol"] in mine]
    if not rows:
        return "none of the scan list"                      # what is stored stays
    for r in rows:
        if r["crore"]:
            sales, year = company_news.sales_crore(r["symbol"] + ".NS")
            r["share"], r["year"] = (round(r["crore"] / sales * 100, 1), year) if sales else (None, "")
    ok = db.save_nse_day(FILINGS, {"day": today.isoformat(), "since": start.isoformat(), "at": datetime.utcnow().isoformat(), "rows": rows[:KEPT_FILINGS]})
    return f"{len(rows)} stored" if ok else "refused by the database"


def _world(where: str) -> str:
    from trading import world_news
    from . import db
    if not db.is_connected():
        return "no database"
    got = world_news.read()
    if not any(got["rows"].values()):
        return "no source answered"
    day = clock.ist_now().date().isoformat()
    before = next(iter(db.load_nse_days(WORLD, 1)), None) or {}
    for name in got["failed"]:                              # an unanswered question keeps its last answer, with its own dates
        if (before.get("rows") or {}).get(name):
            got["rows"][name] = before["rows"][name]
    ok = db.save_nse_day(WORLD, {"day": day, "at": datetime.utcnow().isoformat(), **got})
    return "stored" if ok else "refused by the database"


def latest(feed: str) -> dict | None:
    """The newest stored day of a feed, or None."""
    from . import db
    try:
        return next(iter(db.load_nse_days(feed, 1)), None)
    except Exception:                                       # noqa: BLE001
        log.exception("stored %s", feed)
        return None
