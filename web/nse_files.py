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
LAST_CHANCE = "12:40"                   # after it NSE serves the next day's deals only
FEEDS = {"tags": "Watch lists, price bands, F&O ban and position limits", "deals": "Bulk and block deals",
         "shorts": "Short-selling quantities", "trades": "Futures and options bought and sold by investor group",
         "cash": "FII and DII buying and selling of the day, provisional", "oi": "Open futures and options of each stock"}
OPTION_STOCKS, OPTION_TRIES = 100, 3    # a day's option levels are whole from so many stocks on (177 to 227 on 608 real days); a poor file is read three times
OI_SESSIONS, OI_PER_RUN = 25, 9         # the file is 1.4 MB: a gap fills over a few runs, newest day first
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
    stored = {f: {d["day"]: d for d in db.load_nse_days(f, OI_SESSIONS + 5 if f == "oi" else SESSIONS + 3, strict=True)} for f in FEEDS}
    last = (db.load_settings(doc_id="data_refresh") or {}).get(REPORT_KEY) or {}
    rep = {"at": datetime.utcnow().isoformat(), "saved": [], "refused": [], "failed": []}

    def keep(feed, doc):
        ok = db.save_nse_day(feed, doc)
        rep["saved" if ok else "refused"].append(f"{feed} {doc['day']}")
        if ok:
            stored[feed][doc["day"]] = doc

    def deals():                                            # first: NSE serves the newest day only; it may still be growing
        got = src.deals()
        if got and len(got["rows"]) > len((stored["deals"].get(got["day"]) or {}).get("rows") or ()):
            keep("deals", got)

    def tags():
        for day in sessions[:3]:                            # the newest evening there is; older lists say nothing about today
            old = stored["tags"].get(day.isoformat()) or {}
            have = tuple(old.get("parts") or ())
            got = src.surveillance(day, have) if len(have) < len(nse_daily.PARTS) else None
            if got:                                         # a part that came later joins the ones held
                keep("tags", {"day": got["day"], "parts": [x for x in nse_daily.PARTS if x in have or x in got["parts"]],
                              "tags": {**(old.get("tags") or {}), **got["tags"]}, "ban_day": got["ban_day"] or old.get("ban_day") or "",
                              "limits": got["limits"] or old.get("limits") or {}})
            if got or old:
                break

    def shorts():
        for reported, traded in zip(sessions[:-1], sessions[1:]):
            got = None if traded.isoformat() in stored["shorts"] else src.short_selling(reported)
            if got and got["day"] not in stored["shorts"]:
                keep("shorts", got)

    def trades():
        for day in sessions[:-1]:
            got = None if day.isoformat() in stored["trades"] else src.participant_trades(day)
            if got:
                keep("trades", got)

    def cash():                                             # the newest day; NSE revises it during the evening
        got = src.cash_flows()
        if got and {**got, "feed": "cash"} != {k: v for k, v in (stored["cash"].get(got["day"]) or {}).items() if k != "_id"}:
            keep("cash", got)

    def oi():
        sessions = recent_sessions(today, OI_SESSIONS)
        try:                                                    # rows P9, P10: a fault here must not cost the open interest
            from .option_card import last_seed_day
            tries, after = db.option_day_tries(OI_SESSIONS + 5), last_seed_day()
            again = [d for d in sessions if d in stored["oi"] and d > after and (d not in tries or 0 < tries[d] < OPTION_TRIES)]
        except Exception as e:                                  # noqa: BLE001
            log.warning("options: days held unknown: %r", e)
            tries, again = {}, []
        for iso in [*(d for d in sessions if d not in stored["oi"]), *again][:OI_PER_RUN]:
            got = src.open_interest(date.fromisoformat(iso))
            if got:
                options = got.pop("options", None)
                if iso not in stored["oi"]:
                    keep("oi", got)
                if options is not None:                         # a poor day is kept and counted too, or its file would be fetched for ever
                    whole = min(len(options), sum(x["iv"] is not None for x in options.values())) >= OPTION_STOCKS
                    tries[got["day"]] = 0 if whole else tries.get(got["day"], 0) + 1
                    if not db.save_nse_day("options", {"day": got["day"], "options": options, "tries": tries[got["day"]]}):
                        rep["refused"].append(f"options {got['day']}")
        rep["options_poor"] = sorted(d for d, n in tries.items() if n and d in sessions[:5])

    for feed, step in (("deals", deals), ("tags", tags), ("shorts", shorts), ("trades", trades), ("cash", cash), ("oi", oi)):
        try:
            step()
        except Exception:                                   # noqa: BLE001
            log.exception("[%s] NSE evening files: %s", where, feed)
            rep["failed"].append(feed)
    seen = {d for f in stored.values() for d in f}
    # A weekday no file exists for, once a later day's files are here, at two looks in
    # a row, was a holiday the app's list lacks (a day the exchange closes on short notice).
    newest = max(stored["trades"], default="")
    rep["absent"] = [d.isoformat() for d in sessions[1:-1] if d.isoformat() < newest and d.isoformat() not in seen]
    rep["no_session"] = sorted({d for d in last.get("no_session") or () if d not in seen}
                               | set(rep["absent"]) & set(last.get("absent") or ()))[-30:]
    rep["days"] = {f: max(stored[f], default="") for f in FEEDS}
    newest_tags = stored["tags"].get(rep["days"]["tags"]) or {}
    rep["tags_missing"] = [x for x in nse_daily.PARTS if x not in (newest_tags.get("parts") or ())] if newest_tags else []
    db.save_settings({REPORT_KEY: rep}, doc_id="data_refresh")
    _CACHE.clear()
    if any(x.startswith("deals") for x in rep["saved"]) or rep["no_session"] != (last.get("no_session") or []):
        from trading import external_panels
        external_panels.forget_deals()
    if any(x.startswith("oi") for x in rep["saved"]):
        from trading import external_panels
        from trading.signals import futures_oi
        external_panels.forget_fo_oi()
        futures_oi.forget()
    # the midday run is the last chance for a day of deals; a day with no file at all was no session
    owed = sessions[1].isoformat()
    if where == LAST_CHANCE and rep["days"]["deals"] < owed and owed in seen:
        why = ("were received but the database did not store them" if f"deals {owed}" in rep["refused"]
               else "could not be read (the file may have changed)" if "deals" in rep["failed"] else "were not received")
        state.portfolio().decision_journal.append({
            "ts": rep["at"], "action": "DATA_REFRESH_NSE_FILES", "where": where,
            "why": f"The bulk and block deals of {owed} {why}, and NSE does not publish a past day again: the two deal "
                   "triggers say DATA_NEEDED until every session of their window is stored. No buy or sell rule reads them."})
    return rep


# ------------------------------------------------------------------ readers

def _docs(feed: str, n: int) -> list:
    """The newest n stored days, newest first. Kept ten minutes in memory. A read
    that fails raises: an empty answer would say "nothing stored"."""
    hit = _CACHE.get(feed)
    if hit and time.monotonic() - hit[0] < TTL_S and hit[1] >= n:
        return hit[2][:n]
    from . import db
    docs = db.load_nse_days(feed, n, strict=True)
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


def _ban_over(doc: dict) -> bool:
    """The ban list is for one session; after it, who is banned is not known."""
    return str(doc.get("ban_day") or "") < _today().isoformat()


def _tags(doc: dict, ticker: str) -> list:
    from trading.nse_daily import MEANING
    out = []
    for tag in [t for part in (doc.get("tags") or {}).values() for t in part.get(_symbol(ticker)) or ()]:
        if tag == "F&O ban" and _ban_over(doc):
            continue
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
        parts = [x for x in (doc.get("parts") or () if doc else ()) if x != "F&O ban" or not _ban_over(doc)]
        held = {x for x, got in ((doc or {}).get("tags") or {}).items() if sym in got}
        clear = {"watch lists": "none of the watch lists", "price bands": "no price band under 20%", "F&O ban": "no F&O ban"}
        return {"day": doc["day"] if doc else "", "tags": _tags(doc, ticker) if doc else [],
                "none_of": [v for k, v in clear.items() if k in parts and k not in held],
                "missing": [k for k in clear if k not in parts],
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
    """For the deal triggers: the days of the last six weeks, oldest first, and the
    weekdays found to be no session, as days without a deal. Raises on a failed read."""
    from . import db
    days = {d["day"]: d for d in _docs("deals", 45)}
    if days:
        led = (db.load_settings_strict(doc_id="data_refresh") or {}).get(REPORT_KEY) or {}
        days.update({d: {"day": d, "rows": []} for d in led.get("no_session") or () if d not in days and d > min(days)})
    return [days[d] for d in sorted(days)]


def stored_oi() -> dict:
    """{day: {symbol: [futures, calls, puts]}} for the open-interest readers. Raises on a failed read."""
    return {d["day"]: d.get("oi") or {} for d in _docs("oi", 60)}


def stored_cash(since: str = "") -> list:
    """For the flow window: one row per stored day, in the flow store's own names."""
    return [{"date": d["day"], **{f"{who}_{k}": v for who in ("fii", "dii") for k, v in zip(("buy", "sell", "net"), d[who])}}
            for d in reversed(_docs("cash", 60)) if d["day"] >= since]


def source_rows(led: dict | None, now_ist: datetime) -> list:
    """One line per file on the data-sources page."""
    from trading.corporate_actions import recent_sessions
    rep = (led or {}).get(REPORT_KEY) or {}
    sessions = recent_sessions(now_ist.date(), 3)
    # tonight's files are owed once the 21:20 run is over
    at = 0 if sessions[0] != now_ist.date().isoformat() or (now_ist.hour, now_ist.minute) >= (21, 30) else 1
    urls = {"tags": "https://www.nseindia.com/reports/asm", "deals": "https://www.nseindia.com/report-detail/display-bulk-and-block-deals",
            "shorts": "https://www.nseindia.com/all-reports", "trades": "https://www.nseindia.com/all-reports-derivatives",
            "cash": "https://www.nseindia.com/reports/fii-dii", "oi": "https://www.nseindia.com/all-reports-derivatives"}
    from trading.signals import futures_oi
    notes = {"tags": "Shown beside a stock on Scan, Positions and its card.",
             "deals": "Every deal of the day. NSE does not publish a past day again.",
             "shorts": "NSE reports these one session later.", "trades": "Contracts, not rupees. Shown on the register.",
             "cash": "NSE's first figure of the day. It is the one used for that day; NSDL's settled figure fills the days it is missing.",
             "oi": "Read by the register, two triggers and the stock card. " + (
                 "Its reading counts in the Swing and Positional score (you switched it on)." if futures_oi.in_score() else
                 "The score does not use it (tested, no information in it).")}
    out = []
    for feed, name in FEEDS.items():
        day = (rep.get("days") or {}).get(feed) or ""
        due = sessions[at + 1] if feed == "shorts" else sessions[at]
        lost = [x.split(" ", 1)[1] for x in rep.get("refused") or () if x.startswith(feed + " ") or feed == "oi" and x.startswith("options ")]
        poor = (rep.get("options_poor") or ())[-3:] if feed == "oi" else ()
        gone = rep.get("tags_missing") or () if feed == "tags" else ()
        error = " ".join([*(["The file could not be read at the last look; it may have changed."] if feed in (rep.get("failed") or ()) else []),
                          *([f"The database did not confirm {', '.join(lost)}."] if lost else []),
                          *([f"Not received for {day}: {', '.join(gone)}."] if gone and day else []),
                          *([f"The option levels of {', '.join(poor)} are missing or incomplete: NSE may have changed its file."] if poor else [])])
        out.append({"key": f"nse_{feed}", "name": f"{name} (NSE)", "url": urls[feed], "kind": "Exchange files",
                    "status": "UNKNOWN" if led is None else "DATA_NEEDED" if not day else "STALE" if day < due else "PARTIAL" if gone else "STORED",
                    "as_of": day, "last_attempt": rep.get("at") or "", "last_success": "",
                    "error": error,
                    "reason": "The database could not be read just now." if led is None else notes[feed],
                    "remedy": "Automatic at 19:50 and 21:20 IST, and at 08:40 and 12:40 for a file that was late."})
    return out
