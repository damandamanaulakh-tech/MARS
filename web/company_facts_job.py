"""Rows D30, D33: every evening, who owns the stocks of the scan list and when they next report.

- pledges of every listed company, once a week (one list);
- the shareholding filing of held and scan-list stocks whose newest stored quarter is
  older than the one that is due: at most PER_RUN a run, so a new quarter fills in
  about a week and a run never lasts;
- announced results dates (NSE's board meetings);
- brokers' ratings, estimates and the free float (Yahoo), once a month a stock.
Shown on the Register, Scan and the stock's page. NOT read by the valuation: its
foreign and Indian holding figures stay on the committed August 2026 file, because
newer ones move some profit targets (the owner sees a before/after list first).
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta

from . import clock

log = logging.getLogger(__name__)
PLEDGES, RESULTS = "pledges", "results"
PER_RUN, BUDGET_S, PAUSE_S = 150, 900.0, 0.25
DUE_DAYS = 21                       # SEBI: a quarter's holdings are told within 21 days
ASK_AGAIN_DAYS = 5                  # a company whose filing was not there yet
KEPT_QUARTERS = 8
RATINGS_DAYS = 30
MEETINGS_URL = "https://www.nseindia.com/api/corporate-board-meetings"
_LISTS: dict = {}                   # the two whole-market lists, read once in a while


def due_quarter(today: date) -> date:
    """The newest quarter every company must have told by now."""
    day = today - timedelta(days=DUE_DAYS)
    first = date(day.year, (day.month - 1) // 3 * 3 + 1, 1)
    return first - timedelta(days=1)


def run(where: str, today: date | None = None) -> dict:
    out = {}
    today = today or clock.ist_now().date()
    for name, work in ((PLEDGES, _pledges), (RESULTS, _results), ("filings", _filings), ("ratings", _ratings)):
        try:
            out[name] = work(today)
        except Exception as e:                              # noqa: BLE001
            log.exception("[%s] company facts, %s", where, name)
            out[name] = f"failed: {type(e).__name__}"
    _LISTS.clear()
    log.info("[%s] company facts: %s", where, out)
    return out


def _pledges(today: date) -> str:
    from trading import shareholding_filing as sf
    from . import db
    if not db.is_connected():
        return "no database"
    last = (_newest(PLEDGES) or {}).get("day")
    if last and (today - date.fromisoformat(last)).days < 7:
        return "a week old at most"
    rows, unmatched = sf.fetch_pledges()
    ok = db.save_nse_day(PLEDGES, {"day": today.isoformat(), "rows": rows, "unmatched": unmatched[:300]})
    return f"{len(rows)} companies, {len(unmatched)} names not listed" if ok else "refused by the database"


def results_dates(rows, today: date) -> dict:
    """{symbol: the next day its board meets about results}; a past day is no news."""
    from trading.shareholding_filing import day_of
    out: dict = {}
    for r in rows:
        day, said = day_of(r.get("bm_date")), f"{r.get('bm_purpose')} {r.get('bm_desc')}".lower()
        sym = str(r.get("bm_symbol") or "").strip()
        if sym and day and day >= today and "financial result" in said and (sym not in out or day.isoformat() < out[sym]):
            out[sym] = day.isoformat()
    return out


def _results(today: date) -> str:
    import httpx
    from trading.shareholding_filing import HEADERS
    from . import db
    if not db.is_connected():
        return "no database"
    r = httpx.get(MEETINGS_URL, params={"index": "equities", "from_date": f"{today:%d-%m-%Y}", "to_date": f"{today + timedelta(days=75):%d-%m-%Y}"},
                  headers=HEADERS, timeout=40, follow_redirects=True)
    r.raise_for_status()
    rows = r.json()
    if not isinstance(rows, list) or not rows:
        raise ValueError("no board meetings in NSE's answer")
    got = results_dates(rows, today)
    ok = db.save_nse_day(RESULTS, {"day": today.isoformat(), "dates": got})
    return f"{len(got)} dates" if ok else "refused by the database"


def _names() -> list:
    """Held stocks first, then the scan list, without the ending."""
    from . import state
    return list(dict.fromkeys(str(t).rsplit(".", 1)[0] for t in (*state.portfolio().positions, *(state.cfg().custom_universe or ()))))


def _days_since(day, today: date) -> int:
    return (today - date.fromisoformat(day)).days if day else 10_000


def _filings(today: date) -> str:
    from trading import company_facts, results_dates, shareholding_filing as sf
    from . import db
    if not db.is_connected():
        return "no database"
    due, names = due_quarter(today).isoformat(), _names()
    known = db.load_company_facts(names, strict=True)
    todo = []
    for s in names:
        doc = known.get(s) or {}
        newest = max((q["quarter"] for q in doc.get("quarters") or []), default="")
        if newest < due and _days_since(doc.get("asked"), today) >= ASK_AGAIN_DAYS:
            todo.append(s)
    until, new, silent, failed, refused = time.monotonic() + BUDGET_S, 0, 0, 0, 0
    for s in todo[:PER_RUN]:
        if time.monotonic() > until:
            break
        doc = known.get(s) or {}
        have = {q["quarter"]: q for q in doc.get("quarters") or []}
        try:
            fresh = [f for f in sf.filings(s)[:2] if f["day"] not in have]
            for f in fresh:
                time.sleep(PAUSE_S)
                have[f["day"]] = sf.fetch(f)
        except Exception as e:                              # noqa: BLE001
            log.warning("shareholding of %s: %s", s, e)
            failed += 1
            if failed >= 10 and failed > new + silent:      # NSE is refusing, not one company
                break
            fresh = []
        try:                                                # row D21: when it told its results, asked with the filing
            told = results_dates.fetch(s)
        except Exception as e:                              # noqa: BLE001
            log.info("results dates of %s: %s", s, e)
            told = {}
        rows = sf.one_a_quarter(list(have.values()), lambda q: sf.day_of(q.get("quarter")), lambda q: str(q.get("submitted") or ""))
        if not db.save_company_facts(s, {**{k: v for k, v in doc.items() if k != "_id"}, "quarters": rows[:KEPT_QUARTERS],
                                         "published": {**told, **(doc.get("published") or {})}, "asked": today.isoformat()}):
            refused += 1
            if refused >= 3:
                break
            continue
        new, silent = new + bool(fresh), silent + (not fresh)
        time.sleep(PAUSE_S)
    company_facts.set_reader(read)                          # what was kept in memory is old now
    return f"{len(todo)} behind {due}; {new} new, {silent} without a newer one, {failed} failed, {refused} refused by the database"


def _ratings(today: date) -> str:
    from trading import analyst_feed as af, company_facts
    from . import db
    if not db.is_connected():
        return "no database"
    names = _names()
    known = db.load_company_facts(names, strict=True)
    todo = [s for s in names if _days_since(((known.get(s) or {}).get("analysts") or {}).get("asked"), today) >= RATINGS_DAYS]
    if not todo:
        return "all asked this month"
    try:
        client, key = af.session()
    except af.Refused as e:
        return f"Yahoo refused: {e}"
    until, got, none, refused = time.monotonic() + BUDGET_S / 2, 0, 0, 0
    try:
        for s in todo[:PER_RUN]:
            if time.monotonic() > until:
                break
            try:
                new = af.ask(client, key, s)
            except af.Refused as e:
                return f"Yahoo refused after {got + none}: {e}"
            except Exception as e:                          # noqa: BLE001
                log.warning("ratings of %s: %s", s, e)
                continue
            doc = {k: v for k, v in (known.get(s) or {"quarters": []}).items() if k != "_id"}
            if not db.save_company_facts(s, {**doc, "analysts": {**(new or {}), "asked": today.isoformat()}}):
                refused += 1
                if refused >= 3:
                    break
                continue
            got, none = got + bool(new), none + (not new)
            time.sleep(0.5)                                 # Yahoo turns a faster caller away
    finally:
        client.close()
        company_facts.set_reader(read)
    return f"{len(todo)} due; {got} stored, {none} unknown to Yahoo, {refused} refused by the database"


def _newest(feed: str) -> dict | None:
    from . import db
    kept = _LISTS.get(feed)
    if kept is None or kept[0] < time.monotonic():
        kept = _LISTS[feed] = (time.monotonic() + 900, next(iter(db.load_nse_days(feed, 1)), None))
    return kept[1]


def read(symbols) -> dict:
    """What trading/company_facts.py asks for: ownership, pledge and results date of some stocks."""
    from . import db
    docs, pledge, dates = db.load_company_facts(list(symbols)), (_newest(PLEDGES) or {}).get("rows") or {}, (_newest(RESULTS) or {}).get("dates") or {}
    return {s: {"quarters": (docs.get(s) or {}).get("quarters") or [], "analysts": (docs.get(s) or {}).get("analysts") or {},
                "published": (docs.get(s) or {}).get("published") or {}, "pledge": pledge.get(s),
                "results": dates.get(s)} for s in symbols}


def source_rows(ist: datetime) -> list:
    """The two rows on /resources."""
    from trading import shareholding_filing as sf
    from . import db
    out = []
    try:
        n = db.count_company_facts(due_quarter(ist.date()).isoformat())
    except Exception:                                       # noqa: BLE001
        n = None
    out.append({"key": "shareholding", "name": "Who owns each company, quarterly", "url": sf.URL, "kind": "Company filings",
                "status": "UNKNOWN" if n is None else "STORED" if n[1] else "DATA_NEEDED", "as_of": due_quarter(ist.date()).isoformat() if n and n[1] else "",
                "last_attempt": "", "last_success": "", "error": "",
                "reason": "The database could not be read just now." if n is None else f"{n[1]} of {n[0]} stored companies have the quarter to {due_quarter(ist.date())}.",
                "remedy": f"Up to {PER_RUN} companies each weekday evening at 22:10 IST; a new quarter is due 21 days after its end."})
    for key, name, what, most in ((PLEDGES, "Shares pledged by promoters", lambda d: f"{len(d['rows'])} companies.", 9), (RESULTS, "Announced results dates", lambda d: f"{len(d['dates'])} companies.", 4)):
        try:
            doc = (db.load_nse_days(key, 1, strict=True) or [{}])[0]
        except Exception:                                   # noqa: BLE001
            doc = None
        out.append({"key": key, "name": name, "url": sf.PLEDGE_URL if key == PLEDGES else MEETINGS_URL, "kind": "Company filings",
                    "status": "UNKNOWN" if doc is None else "DATA_NEEDED" if not doc else "STALE" if (ist.date() - date.fromisoformat(doc["day"])).days > most else "STORED",
                    "as_of": (doc or {}).get("day") or "", "last_attempt": "", "last_success": "", "error": "",
                    "reason": "The database could not be read just now." if doc is None else what(doc) if doc else "Nothing stored yet.",
                    "remedy": "Read on weekday evenings at 22:10 IST" + (", once a week." if key == PLEDGES else ".")})
    return out
