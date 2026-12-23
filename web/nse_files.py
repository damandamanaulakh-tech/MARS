"""Rows D1, D31, D32, D45: NSE's evening files, stored once a day and shown.

Watch lists, price bands, the F&O ban and position limits per stock; every bulk
and block deal; short-selling quantities; contracts bought and sold by each
investor group. Read by screens only: no buy, sell, score or stop looks here
(blocking a watched stock is row F9, not built). Two deal triggers, themselves
display only, count the stored deals.
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta

log = logging.getLogger(__name__)
REPORT_KEY = "nse_files_report"         # settings doc "data_refresh"
SESSIONS = 5                            # a missed evening is made up for a week where NSE keeps the file
TAGS_MAX_AGE = 5                        # calendar days: older watch lists are not put beside a stock
TTL_S = 600
FEEDS = {"tags": "Watch lists, price bands, F&O ban and position limits", "deals": "Bulk and block deals",
         "shorts": "Short-selling quantities", "trades": "Futures and options bought and sold by investor group"}
_CACHE: dict = {}


def run(where: str, today: date | None = None, source=None) -> dict:
    """Fetch what is not stored yet. Never raises; {} when it did not run."""
    try:
        return _run(where, today, source)
    except Exception:                                       # noqa: BLE001
        log.exception("[%s] NSE evening files", where)
        return {}


def _run(where, today, source) -> dict:
    from trading import nse_daily
    from trading.corporate_actions import recent_sessions
    from . import db, state
    from .clock import ist_now
    if not db.is_connected():
        return {}
    src = source or nse_daily
    today = today or ist_now().date()
    sessions = [date.fromisoformat(d) for d in recent_sessions(today, SESSIONS + 1)]     # newest first
    stored = {f: {d["day"]: d for d in db.load_nse_days(f, SESSIONS + 3, strict=True)} for f in FEEDS}
    rep = {"at": datetime.utcnow().isoformat(), "saved": [], "refused": []}

    def keep(feed, doc):
        ok = db.save_nse_day(feed, doc)
        rep["saved" if ok else "refused"].append(f"{feed} {doc['day']}")
        if ok:
            stored[feed][doc["day"]] = doc

    for day in sessions[:3]:                                # the newest evening there is; older lists say nothing about today
        old = stored["tags"].get(day.isoformat())
        if old and len(old.get("parts") or ()) == 4:
            break
        got = src.surveillance(day)
        if got:
            if not old or len(got["parts"]) > len(old.get("parts") or ()):
                keep("tags", got)
            break
        if old:
            break
    got = src.deals()                                       # NSE serves the newest day only; it may still be growing
    if got and len(got["rows"]) > len((stored["deals"].get(got["day"]) or {}).get("rows") or ()):
        keep("deals", got)
    for reported, traded in zip(sessions[:-1], sessions[1:]):
        if traded.isoformat() not in stored["shorts"]:
            got = src.short_selling(reported)
            if got and got["day"] not in stored["shorts"]:
                keep("shorts", got)
        if reported.isoformat() not in stored["trades"]:
            got = src.participant_trades(reported)
            if got:
                keep("trades", got)
    rep["days"] = {f: max(stored[f], default="") for f in FEEDS}
    db.save_settings({REPORT_KEY: rep}, doc_id="data_refresh")
    if rep["saved"]:
        _CACHE.clear()
        if any(x.startswith("deals") for x in rep["saved"]):
            from trading import external_panels
            external_panels.forget_deals()
    # the morning run is the last chance for a day of deals
    owed = sessions[1].isoformat()
    if where == "08:40" and rep["days"]["deals"] < owed:
        state.portfolio().decision_journal.append({
            "ts": rep["at"], "action": "DATA_REFRESH_NSE_FILES", "where": where,
            "why": f"The bulk and block deals of {owed} were not received and NSE does not publish them again: the two deal "
                   "triggers say DATA_NEEDED until every session of their window is stored. No buy or sell rule reads them."})
    return rep


# ------------------------------------------------------------------ readers

def _docs(feed: str, n: int) -> list:
    """The newest n stored days, newest first. Kept ten minutes in memory."""
    hit = _CACHE.get(feed)
    if hit and time.monotonic() - hit[0] < TTL_S and hit[1] >= n:
        return hit[2][:n]
    from . import db
    docs = db.load_nse_days(feed, n)
    _CACHE[feed] = (time.monotonic(), n, docs)
    return docs


def _symbol(ticker: str) -> str:
    return ticker.upper().rsplit(".", 1)[0]


def _today() -> date:
    from .clock import ist_now
    return ist_now().date()


def _current() -> dict | None:
    """The watch-list day in force: the newest, unless it is too old to show."""
    docs = _docs("tags", 1)
    if not docs or date.fromisoformat(docs[0]["day"]) < _today() - timedelta(days=TAGS_MAX_AGE):
        return None
    return docs[0]


def _tags(doc: dict, ticker: str) -> list:
    from trading.nse_daily import MEANING
    out = []
    for tag in (doc.get("tags") or {}).get(_symbol(ticker)) or ():
        if tag == "F&O ban" and str(doc.get("ban_day") or "") < _today().isoformat():
            continue                                        # that session is over
        why = next((v for k, v in sorted(MEANING.items(), key=lambda x: -len(x[0])) if tag.startswith(k)), "")
        out.append({"text": tag, "why": f"{why}. NSE, {doc['day']}" + (f", for {doc['ban_day']}" if tag == "F&O ban" else "")})
    return out


def tags_for(tickers) -> dict:
    """{ticker: [{text, why}]} for the scan and positions rows. {} on any fault."""
    try:
        doc = _current()
        return {t: got for t in tickers if (got := _tags(doc, t))} if doc else {}
    except Exception:                                       # noqa: BLE001
        log.exception("NSE tags")
        return {}


def stock_facts(ticker: str) -> dict | None:
    """What NSE's files say about one stock, for its card. None on any fault."""
    try:
        sym, doc = _symbol(ticker), _current()
        shorts = [{"day": d["day"], "qty": (d.get("qty") or {}).get(sym, 0)} for d in _docs("shorts", SESSIONS)]
        days = _docs("deals", 10)
        rows = [{"kind": r[0], "day": r[1], "side": r[3], "qty": r[4], "price": r[5], "client": r[6]}
                for d in days for r in d.get("rows") or () if r[2] == sym]
        return {"day": doc["day"] if doc else "", "tags": _tags(doc, ticker) if doc else [],
                "limit_used": (doc.get("limits") or {}).get(sym) if doc else None,
                "shorts": shorts if any(s["qty"] for s in shorts) else [], "short_days": len(shorts),
                "deals": rows[:8], "deals_more": max(0, len(rows) - 8), "deals_from": days[-1]["day"] if days else ""}
    except Exception:                                       # noqa: BLE001
        log.exception("NSE facts for %s", ticker)
        return None


def group_trades(group: str = "FII") -> dict | None:
    """Row D45: {day, rows: [[what, bought, sold]]} in contracts, or None."""
    try:
        docs = _docs("trades", 1)
        got = (docs[0].get("groups") or {}).get(group) if docs else None
        return {"day": docs[0]["day"], "rows": [[k, *v] for k, v in got.items()]} if got else None
    except Exception:                                       # noqa: BLE001
        log.exception("NSE participant trades")
        return None


def stored_deals() -> list:
    """For the deal triggers: the days of the last six weeks, oldest first."""
    return list(reversed(_docs("deals", 45)))


def source_rows(led: dict | None, now_ist: datetime) -> list:
    """One line per file on the data-sources page."""
    from trading.corporate_actions import recent_sessions
    rep = (led or {}).get(REPORT_KEY) or {}
    sessions = recent_sessions(now_ist.date(), 3)
    # tonight's files are owed once the 21:20 run is over
    at = 0 if sessions[0] != now_ist.date().isoformat() or (now_ist.hour, now_ist.minute) >= (21, 30) else 1
    urls = {"tags": "https://www.nseindia.com/reports/asm", "deals": "https://www.nseindia.com/report-detail/display-bulk-and-block-deals",
            "shorts": "https://www.nseindia.com/all-reports", "trades": "https://www.nseindia.com/all-reports-derivatives"}
    notes = {"tags": "Shown beside a stock on Scan, Positions and its card.",
             "deals": "Every deal of the day. NSE does not publish a past day again.",
             "shorts": "NSE reports these one session later.", "trades": "Contracts, not rupees. Shown on the register."}
    out = []
    for feed, name in FEEDS.items():
        day = (rep.get("days") or {}).get(feed) or ""
        due = sessions[at + 1] if feed == "shorts" else sessions[at]
        lost = [x.split(" ", 1)[1] for x in rep.get("refused") or () if x.startswith(feed + " ")]
        out.append({"key": f"nse_{feed}", "name": f"{name} (NSE)", "url": urls[feed], "kind": "Exchange files",
                    "status": "UNKNOWN" if led is None else "DATA_NEEDED" if not day else "STALE" if day < due else "STORED",
                    "as_of": day, "last_attempt": rep.get("at") or "", "last_success": "",
                    "error": f"The database did not confirm {', '.join(lost)}" if lost else "",
                    "reason": "The database could not be read just now." if led is None else notes[feed],
                    "remedy": "Automatic at 19:50 and 21:20 IST, and at 08:40 for a file that was late."})
    return out
