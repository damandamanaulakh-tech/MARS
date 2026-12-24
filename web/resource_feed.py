"""Cached public sources and explicit freshness, separate from trading decisions."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from threading import Lock
import time

from . import db

_REFRESH_LOCK = Lock()
_VOLATILE: dict = {}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _age_hours(value: str, now: datetime) -> float | None:
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return (now - stamp).total_seconds() / 3600
    except (TypeError, ValueError):
        return None


def record_attempt(key: str, status: str, reason: str = "") -> None:
    """Public-source diagnostics only. Failure to record cannot stop a job."""
    stamp = _now()
    stored = db.load_resource_feeds()
    if db.LAST_RESOURCE_READ_ERROR:
        return  # prior success is unreadable; do not replace it with blanks
    previous = _VOLATILE.get(key) or stored.get(key) or {}
    snapshot = {"last_attempt": stamp, "status": status,
                "last_success": stamp if status == "OK" else previous.get("last_success", ""),
                "error": reason[:300]}
    if not db.save_resource_feed(key, snapshot):
        _VOLATILE[key] = {**snapshot, "persisted": False}
    else:
        _VOLATILE.pop(key, None)


def refresh_resources(budget_s: float = 60) -> dict:
    """Fixed public URLs only; finite requests, no portfolio lock or scan.

    Last good notices survive outages. A refused database write remains
    visible in this process and is never described as persisted.
    """
    from trading.online_resources import FEEDS, fetch_feed
    if not _REFRESH_LOCK.acquire(blocking=False):
        return {"status": "BUSY"}
    try:
        old = db.load_resource_feeds()
        if db.LAST_RESOURCE_READ_ERROR:
            # A transient read failure is not an empty catalog. Replacing
            # those unreadable rows could erase the last good evidence.
            return {"status": "STORE_UNAVAILABLE", "error": db.LAST_RESOURCE_READ_ERROR}
        started = time.monotonic()
        results = {}
        for spec in FEEDS:
            key = spec["key"]
            previous = _VOLATILE.get(key) or old.get(key) or {}
            attempt = _now()
            remaining = budget_s - (time.monotonic() - started)
            if remaining <= 0:
                result = {"status": "DEFERRED", "error": "Refresh budget exhausted; next scheduled attempt."}
            else:
                try:
                    result = fetch_feed(spec, timeout=min(8.0, remaining))
                except Exception as exc:
                    result = {"status": "FAILED", "error": f"Fetch failed ({type(exc).__name__})."}
            good = result.get("status") in ("OK", "EMPTY", "PARTIAL")
            # Empty/failed results do not erase previously observed notices.
            incoming = result.get("items") or []
            items = incoming if incoming else previous.get("items", [])
            snapshot = {"key": key, "last_attempt": attempt,
                        "last_success": attempt if good else previous.get("last_success", ""),
                        "status": result.get("status", "FAILED"),
                        "error": str(result.get("error") or "")[:300],
                        "items": items[:40], "count": len(incoming),
                        "retained": not incoming and bool(items)}
            landed = db.save_resource_feed(key, snapshot)
            snapshot["persisted"] = landed
            if landed:
                _VOLATILE.pop(key, None)
            else:
                _VOLATILE[key] = snapshot
            results[key] = snapshot["status"] if landed else "NOT_STORED"
        return {"status": "COMPLETE", "sources": results}
    finally:
        _REFRESH_LOCK.release()


def resource_view(now: datetime | None = None) -> dict:
    """No external fetching on a page view; show observed data, not promises."""
    from trading.online_resources import FEEDS
    from trading import macro_feeds as mf
    from . import company_facts_job, intraday_store
    from .valuation_market_view import NSE_STALE_DAYS
    from . import state

    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    saved = {**db.load_resource_feeds(), **_VOLATILE}
    sources, notices, warnings = [], [], []
    for spec in FEEDS:
        snap = saved.get(spec["key"], {})
        status = snap.get("status", "NOT_FETCHED")
        age = _age_hours(snap.get("last_success", ""), now)
        if status in ("OK", "EMPTY", "PARTIAL") and (age is None or age < 0 or age > 18):
            status = "STALE"
        if snap.get("persisted") is False:
            status = "NOT_STORED"
        items = snap.get("items") or []
        sources.append({**spec, "status": status,
                        "as_of": max((x.get("published_at", "") for x in items), default=""),
                        "last_attempt": snap.get("last_attempt", ""),
                        "last_success": snap.get("last_success", ""),
                        "error": snap.get("error", ""),
                        "reason": ("Showing retained notices from an earlier successful fetch."
                                   if snap.get("retained") else "Recent public notices; this feed is not an exhaustive archive."),
                        "remedy": "Automatic checks at 09:10, 12:10 and 16:10 IST; open the official source for its full archive."})
        notices.extend({**x, "source": spec["name"], "feed_status": status} for x in items)

    # One cached database read serves all macro cards. Fetch time and economic
    # observation date remain separate (the Fed's FX release is weekly).
    latest = {}
    for row in db.latest_macro_resources():
        key = row.get("series", "")
        if key and str(row.get("date", "")) > str(latest.get(key, {}).get("date", "")):
            latest[key] = row
    catalog = [(k, mf.FRED_LABEL[k], "https://fred.stlouisfed.org/series/" + v,
                mf.FRED_STALE_DAYS[mf.fred_kind(k)]) for k, v in mf.FRED_SERIES.items()]
    catalog += [(k, v[0], v[1], v[2]) for k, v in mf.OTHER_SERIES.items()]
    catalog += [("rbi_repo", "RBI policy repo rate", "https://www.rbi.org.in/", mf.STALE_DAYS),
                ("rbi_usdinr", "RBI / FBIL USD–INR reference", "https://www.rbi.org.in/", mf.STALE_DAYS),
                ("gsec10y_yield", "10-year government bond yield", "https://upstox.com/developer/api-documentation/historical-candle-data-v3/", mf.STALE_DAYS)]
    for key, name, url, days in catalog:
        row = latest.get(key, {})
        stamp = row.get("date", "")
        age = _age_hours(stamp, now)
        valid_value = mf._num(row.get("value")) is not None
        status = "DATA_NEEDED" if not row or not valid_value else ("STALE" if age is None or age < 0 or age > days * 24 else "STORED")
        sources.append({"key": key, "name": name, "url": url, "kind": "Market data",
                        "status": status, "as_of": stamp, "last_success": row.get("fetched", ""),
                        "last_attempt": "", "error": "", "reason": row.get("source") or "No observation stored for this series.",
                        "remedy": "Scheduled market refresh at 09:20 and 15:35 IST. These are dated observations, not live quotes."})
    nse = [r for k, r in latest.items() if k.startswith("nse_pe:")]
    nse_asof = max((r.get("date", "") for r in nse), default="")
    expected_nse = {f"nse_pe:{name}" for name in mf.nse_index_names()}
    fresh_nse = {r["series"] for r in nse
                 if (age := _age_hours(r.get("date", ""), now)) is not None
                 and 0 <= age <= NSE_STALE_DAYS * 24
                 and mf._num(r.get("value")) is not None}
    nse_status = ("DATA_NEEDED" if not nse else "STALE" if not fresh_nse
                  else "PARTIAL" if expected_nse - fresh_nse else "STORED")
    sources.append({"key": "nse_valuation", "name": "NSE sector P/E and P/B", "url": "https://www.nseindia.com/market-data/live-market-indices",
                    "kind": "Market data", "status": nse_status,
                    "as_of": nse_asof, "reason": f"{len(fresh_nse & expected_nse)} of {len(expected_nse)} expected sector/index P/E readings within {NSE_STALE_DAYS} days; P/B availability varies by sector.",
                    "remedy": "Official NSE allIndices refresh; a failed or missing sector stays unavailable."})
    ist = now.astimezone(timezone(timedelta(hours=5, minutes=30)))
    sources += [intraday_store.source_row(ist), _fpi_sector_row(ist), *_news_job_rows(ist), *company_facts_job.source_rows(ist)]
    for item in sources:
        if item["kind"] != "Market data":
            continue
        attempt = saved.get(item["key"], {})
        item["last_attempt"] = attempt.get("last_attempt", "")
        item["last_success"] = attempt.get("last_success") or item.get("last_success", "")
        item["error"] = attempt.get("error", "")
        if attempt.get("status") in ("FAILED", "DEFERRED"):
            item["status"] = attempt["status"]
        if attempt.get("persisted") is False:
            item["status"] = "NOT_STORED"
    sector_row = _sector_lists_row(now)
    if sector_row:
        sources.append(sector_row)
    sources += _daily_price_rows(now)
    from trading.quote_router import status as quote_status
    quote = quote_status(getattr(getattr(state, "_ENGINE", None), "broker", None))
    sources.append({"key": "upstox", "name": "NSE / BSE prices and option chains", "url": "https://upstox.com/developer/api-documentation/",
                    "kind": "Stocks", "status": "CONNECTED" if quote.get("healthy") else "LOGIN_NEEDED",
                    "reason": "Live quotes and option chains use Upstox. Public daily candles can work without a login; options require listed F&O contracts.",
                    "remedy": "Connect Upstox using the existing secure login; never paste tokens into chat."})
    portfolio = state.portfolio()
    news = getattr(portfolio, "news_watch", {}) or {}
    news_age = _age_hours(news.get("ts", ""), now)
    news_rows = news.get("rows") or {}
    bad_news = {t for t, row in news_rows.items() if row.get("fetch_failed") or row.get("verdict") == "UNKNOWN"}
    bad_news.update(news.get("fetch_failed") or [])
    news_status = ("DATA_NEEDED" if news_age is None or not news_rows else
                   "STALE" if news_age < 0 or news_age > 36 else
                   "FAILED" if set(news_rows) <= bad_news else
                   "PARTIAL" if bad_news else "STORED")
    sources.append({"key": "company_news", "name": "Company news — Google News", "url": "https://news.google.com/",
                    "kind": "News", "status": news_status,
                    "as_of": max((r.get("asof", "") for r in (news.get("rows") or {}).values()), default=""),
                    "last_attempt": news.get("ts", ""), "reason": "Daily scan scope: up to 60 held and selected stocks. Each stock retains its own fetch-failure verdict.",
                    "remedy": "Open the stock's news detail for dated linked headlines; unavailable news is not a PASS."})
    filings = getattr(portfolio, "filings", []) or []
    journal = getattr(portfolio, "decision_journal", []) or []
    filing_attempt = next((e for e in reversed(journal)
                           if e.get("action") in ("FILINGS_REFRESH", "FILINGS_FAILED")), {})
    filing_success = next((e for e in reversed(journal)
                           if e.get("action") == "FILINGS_REFRESH"), {})
    filing_age = _age_hours(filing_attempt.get("ts", ""), now)
    filing_status = ("NOT_FETCHED" if not filing_attempt else
                     "FAILED" if filing_attempt.get("action") == "FILINGS_FAILED" else
                     "STALE" if filing_age is None or filing_age < 0 or filing_age > 36 else "PARTIAL")
    sources.append({"key": "bse_filings", "name": "BSE company announcements",
                    "url": "https://www.bseindia.com/corporates/ann.html", "kind": "Company filings",
                    "status": filing_status,
                    "as_of": max((f.get("when", "") for f in filings), default=""),
                    "last_attempt": filing_attempt.get("ts", ""),
                    "last_success": filing_success.get("ts", ""),
                    "error": "BSE announcement request failed; previous matches retained." if filing_status == "FAILED" else "",
                    "reason": "Held/watchlist company-name matches; two-day search, at most eight pages. Partial exchange coverage, not a complete filings archive.",
                    "remedy": "Existing 09:05 IST weekday refresh. Open BSE for issuer-specific filings and older announcements."})
    notices.extend({"title": f.get("headline", ""), "url": f.get("pdf", ""),
                    "source": "BSE company announcements", "ticker": f.get("ticker", ""),
                    "published_at": f.get("when", ""), "feed_status": filing_status}
                   for f in filings[:100] if f.get("headline"))
    cash_flows = db.latest_cash_flow_resources()
    for key, name, url, source_key in (
        ("fii", "FPI cash activity — NSDL settlement", "https://www.fpi.nsdl.co.in/web/Reports/Archive.aspx", "source"),
        ("dii", "DII cash activity — Upstox", "https://upstox.com/developer/api-documentation/", "dii_source"),
    ):
        row = cash_flows.get(key) or {}
        stamp = row.get("date", "")
        age = _age_hours(stamp, now)
        net = mf._num(row.get(f"{key}_net"))
        status = ("DATA_NEEDED" if net is None else "STALE" if age is None or age < 0 or age > 7 * 24 else "STORED")
        sources.append({"key": key + "_cash", "name": name, "url": url,
                        "kind": "Institutional flows", "status": status, "as_of": stamp,
                        "reason": (f"Net {net:,.2f} crore INR; source {row.get(source_key) or 'not recorded'}. "
                                   if net is not None else "No valid cash-flow observation stored. ")
                                  + "FPI and DII dates are independent; derivatives are a different dataset.",
                        "remedy": "NSDL weekly cash refresh and existing Upstox FII/DII trigger-pass snapshot. A seven-day diagnostic age threshold labels old readings; trading thresholds are unchanged."})
    for item in sources:
        item["used_by"] = USED_BY.get(item["key"], "")
    warnings.extend([
        "Feed availability does not establish coverage of every company or historical period.",
        "Financial statements, geographic sales, R&D, ESG, ratings and true short interest still need the relevant filing or licensed dataset; a news headline cannot fill them.",
        "Insufficient price or option history needs additional dated observations; valuation NOT COMPUTED can also indicate a compute or storage limit."])
    if not db.is_connected():
        warnings.insert(0, "Database unavailable: stored source coverage cannot be verified. No missing value should be interpreted as zero.")
    for error in (db.LAST_RESOURCE_READ_ERROR, db.LAST_MACRO_RESOURCE_READ_ERROR):
        if error:
            warnings.insert(0, error)
    return {"sources": sources, "notices": sorted(notices, key=lambda x: x.get("published_at", ""), reverse=True)[:160],
            "updated_at": max((s.get("last_attempt", "") for s in sources), default=""), "warnings": warnings}


def _ist(value: str) -> str:
    """A stored UTC stamp as an India date and time; the raw text if unreadable."""
    try:
        from .clock import to_ist
        return to_ist(value) or str(value)
    except Exception:
        return str(value)


def _fpi_sector_row(ist: datetime) -> dict:
    """Row D38: NSDL's fortnightly table. It comes some days after the 15th and the month's end."""
    from trading import fpi_sector as fs
    try:
        doc = (db.load_nse_days(fs.FEED, 1, strict=True) or [{}])[0]
    except Exception:                                   # noqa: BLE001
        doc = None
    due = fs.last_end(ist.date() - timedelta(days=12)).isoformat()
    return {"key": fs.FEED, "name": "Foreign money by sector, every two weeks", "url": fs.LIST_URL, "kind": "Market data",
            "status": "UNKNOWN" if doc is None else "DATA_NEEDED" if not doc else "STALE" if doc["day"] < due else "STORED",
            "as_of": (doc or {}).get("day") or "", "last_attempt": "", "last_success": "", "error": "",
            "reason": ("The database could not be read just now." if doc is None else "No table stored yet." if not doc else
                       f"{doc['start']} to {doc['day']}: {doc['total']:+,.0f} crore of shares over {len(doc['sectors'])} sectors."),
            "remedy": "Asked for on weekday evenings at 19:55 IST until the newest table is there."}


def _news_job_rows(ist: datetime) -> list:
    """Rows D40, D41: the filings and market headlines the app reads on weekdays (web/news_jobs.py)."""
    from trading import company_filings, world_news
    from . import news_jobs
    out, day = [], ist.date() if (ist.hour, ist.minute) >= (9, 0) else ist.date() - timedelta(days=1)
    while day.weekday() > 4:
        day -= timedelta(days=1)
    for key, name, url, what in (
            (news_jobs.FILINGS, "Company filings of the scan list", company_filings.URL, lambda d: f"{len(d['rows'])} notices since {d.get('since') or d['day']}."),
            (news_jobs.WORLD, "World and market headlines", "https://news.google.com/", lambda d: f"{sum(map(len, d['rows'].values()))} headlines on {len(d['rows'])} of {len(world_news.TOPICS)} subjects.")):
        try:
            doc = (db.load_nse_days(key, 1, strict=True) or [{}])[0]
        except Exception:                                   # noqa: BLE001
            doc = None
        out.append({"key": key, "name": name, "url": url, "kind": "News",
                    "status": "UNKNOWN" if doc is None else "DATA_NEEDED" if not doc else "STALE" if doc["day"] < day.isoformat() else "STORED",
                    "as_of": (doc or {}).get("day") or "", "last_attempt": "", "last_success": (doc or {}).get("at") or "", "error": "",
                    "reason": "The database could not be read just now." if doc is None else what(doc) if doc else "Nothing stored yet.",
                    "remedy": "Read on weekdays at 08:24, 12:14, 17:34 and 21:34 IST."})
    return out


def _daily_price_rows(now: datetime) -> list:
    """Row D27: who has yesterday's price and who has not - the morning top-up
    of the traded names, and NSE's evening file for the other listed stocks.
    One settings read; a fault costs these two rows."""
    try:
        from trading.corporate_actions import recent_sessions
        from . import db, nse_bars, scheduler, state
        try:                                            # a failed read is not "nothing stored yet"
            led = db.load_settings_strict(doc_id="data_refresh")
        except Exception:                               # noqa: BLE001
            led = None
        ist = now + timedelta(hours=5, minutes=30) if now.tzinfo is None else now.astimezone(timezone(timedelta(hours=5, minutes=30)))
        sessions = recent_sessions(ist.date(), 2)
        held = set(state.portfolio().positions)
    except Exception:                                   # noqa: BLE001
        return []
    out = []
    rep = (led or {}).get(scheduler.TOPUP_REPORT_KEY) or {}
    failed, no_key = list(rep.get("failed") or []), list(rep.get("no_key") or [])
    due = sessions[0] if (ist.hour, ist.minute) >= (9, 0) or sessions[0] != ist.date().isoformat() else sessions[1]
    status = ("UNKNOWN" if led is None else "DATA_NEEDED" if not rep else "STALE" if str(rep.get("day")) < due else
              "FAILED" if failed and not (rep.get("refreshed") or rep.get("fresh")) else
              "PARTIAL" if failed or no_key or rep.get("not_reached") or
              (rep.get("prices_to") and str(rep["prices_to"]) < str(rep.get("prices_due") or "")) else "STORED")
    bad = []
    if failed:
        bad.append(f"Not refreshed or not saved: {scheduler._topup_names(failed, held)}")
    if no_key:
        bad.append(f"No Upstox key (renamed, delisted or moved to another series): {scheduler._topup_names(no_key, held)}")
    if rep.get("prices_to") and str(rep["prices_to"]) < str(rep.get("prices_due") or ""):
        bad.append(f"Upstox's prices stop at {rep['prices_to']}: the day {rep['prices_due']} is not there yet")
    if rep.get("not_reached"):
        bad.append(f"{rep['not_reached']} name(s) not reached inside the time limit")
    out.append({"key": "daily_prices", "name": "Daily prices of the stocks the app scans and holds",
                "url": "https://upstox.com/developer/api-documentation/v3/get-historical-candle-data", "kind": "Market data",
                "status": status, "as_of": rep.get("prices_to") or "", "last_attempt": rep.get("at") or "",
                "last_success": rep.get("at") if rep.get("refreshed") or rep.get("fresh") else "", "error": ". ".join(bad),
                "reason": ("The database could not be read just now." if led is None else
                           "No top-up has reported yet." if not rep else
                           f"{rep.get('refreshed', 0)} refreshed, {rep.get('fresh', 0)} already fresh of {rep.get('asked', 0)} asked"
                           + (f", {rep['second_try']['refreshed']} of them at the second try" if rep.get("second_try") else "") + "."),
                "remedy": "Automatic at 08:30; names that failed then are asked once more before the 09:20 scan. "
                          "A holding with no key cannot be priced: check it on Positions."})
    rep = (led or {}).get(nse_bars.REPORT_KEY) or {}
    # the last session's file is owed once the 21:10 run is over
    due = sessions[0] if sessions[0] != ist.date().isoformat() or (ist.hour, ist.minute) >= (21, 20) else sessions[1]
    late = bool(rep.get("day")) and str(rep["day"]) < due
    bad = [f"{rep['refused']} bar(s) were not confirmed by the database"] if rep.get("refused") else []
    if rep.get("missing"):
        bad.append(f"NSE gave no file for {', '.join(rep['missing'])}")
    out.append({"key": "nse_daily_bars", "name": "Daily prices of the other listed stocks (NSE's evening file)",
                "url": "https://www.nseindia.com/all-reports", "kind": "Market data",
                "status": ("UNKNOWN" if led is None else "DATA_NEEDED" if not rep.get("day") else "STALE" if late else
                           "PARTIAL" if rep.get("refused") else "STORED"),
                "as_of": rep.get("day") or "", "last_attempt": rep.get("at") or "",
                "last_success": rep.get("last_ok") or "",
                "error": ". ".join(bad),
                "reason": ("The database could not be read just now." if led is None else
                           "No evening file has been stored yet." if not rep.get("day") else
                           f"{rep.get('added', 0)} bar(s) added at the last run"
                           + (f", first bar for {rep['new']} new listing(s)" if rep.get("new") else "")
                           + (f"; {rep['behind']} stock(s) wait for the "
                              + ("missing file" if rep.get("missing") else "weekly Upstox pull (a split or bonus, or a gap)")
                              if rep.get("behind") else "") + "."),
                "remedy": "Automatic at 19:40 and 21:10 IST on trading days; a missed evening is made up for a week. "
                          "For screens only: no buy or sell rule reads these bars."})
    try:
        from . import nse_files
        out += nse_files.source_rows(led, ist)
    except Exception:                                   # noqa: BLE001
        pass
    return out


#: Row D45: what reads each source. A rule that buys, sells or scores is named
#: first; "display only" means no rule reads it.
USED_BY = {
    "nse_announcements": "This page only", "nse_actions": "This page only", "sebi": "This page only", "fed_monetary": "This page only",
    "fred_sp500": "Dashboard strip: display only", "fred_nasdaq": "Dashboard strip: display only", "fred_dow": "Dashboard strip: display only",
    "fred_usdinr": "Dashboard strip and the Den's currency leg: display only", "fred_usdeur": "Dashboard strip and the Den's currency leg: display only",
    "fred_brent": "Dashboard strip: display only", "fred_us10y": "Dashboard strip: display only", "fred_dollar": "Dashboard strip: display only",
    "fred_copper": "Dashboard strip: display only", "gold_etf": "Dashboard strip: display only", "india_cpi": "Dashboard strip: display only",
    "rbi_repo": "Valuation: the target of some stocks; the Den", "rbi_usdinr": "Valuation: the target of IT stocks; the Den",
    "gsec10y_yield": "Valuation: the target of banks and lenders; the Den", "nse_valuation": "The Den: display only",
    "sector_lists": "Danger alarms (which stocks are peers); sector names on screens",
    "daily_prices": "Every scan, score, stop, target and danger alarm", "nse_daily_bars": "The weekly choice of which stocks are scanned; charts and whole-market counts",
    "upstox": "The price of every buy, sale and stop check", "company_news": "News tags and nine triggers: display only",
    "bse_filings": "List on the Dashboard: display only",
    "fii_cash": "Score: the money-flow part of every segment except Momentum; the Register, the Den and the Engine page", "dii_cash": "The Register: display only",
    "nse_tags": "Scan, Positions and the stock card: display only", "nse_deals": "Stock card, two triggers and the Register: display only",
    "nse_cash": "Score: the money-flow part of every segment except Momentum; the Den and the Engine page",
    "nse_oi": "Register, two triggers and the stock card; the score only if you switch it on",
    "intraday_bars": "Nothing yet: kept for a later Intraday test", "fpi_sector": "Scan, sector moves: display only",
    "shareholding": "Scan, the Register and the stock's page: display only; the valuation still reads the August 2026 file",
    "pledges": "Scan and the stock's page: display only", "results": "The stock's page and one trigger (results within days): display only",
    "filings": "Scan, new orders; the stock card when NSE does not answer: display only", "world_news": "The Den, valuation context: display only",
    "nse_shorts": "Stock card: display only", "nse_trades": "The Register: display only",
}


def _sector_lists_row(now: datetime) -> dict | None:
    """Row D37: the NSE membership lists. One that stops answering keeps its
    last copy, so the page must say that it failed, since when, and whether
    that copy may still be used. No network: the stored snapshot and this
    process's own refresh record. A fault here costs this one row."""
    try:
        from trading import sector_identity as si
        from . import sector_context
        data, where = si.read_snapshot()
        info = si.health(data, now)
        attempt = (sector_context.status() or {}).get("last_attempt") or {}
    except Exception:
        return None
    limit = f"{si.MAX_AGE_DAYS} days"
    # A refresh that ran and could not be saved leaves the stored copy looking
    # untouched: this process is the only place that knows.
    unsaved = attempt.get("status") in ("write_unacknowledged", "store_unavailable", "failed_retained")
    if where == "store_unreadable":
        status = "UNKNOWN"
    elif unsaved:
        status = "NOT_STORED"
    elif info["failing"] and len(info["failing"]) == info["total"]:
        status = "FAILED"
    elif not info["usable"]:
        status = "STALE" if info["too_old"] else "DATA_NEEDED"
    elif info["usable"] < info["total"] or info["failing"]:
        status = "PARTIAL"
    else:
        status = "STORED"
    problems = []
    if unsaved:
        problems.append(f"The refresh at {_ist(attempt.get('at'))} was not saved "
                        f"({str(attempt['status']).replace('_', ' ')}), so failures since then are not listed here")
    for row in info["failing"]:
        why = f"HTTP {row['http_status']}" if row["http_status"] else (row["error_type"] or "no answer")
        kept = ("no earlier copy is held" if not row["observed_at"] else
                f"still using the list read {_ist(row['observed_at'])}" if row["usable"] else
                f"the list read {_ist(row['observed_at'])} is over {limit} old and is no longer used")
        problems.append(f"{row['name']}: refresh failed since {_ist(row['failed_since'])} ({why}); {kept}")
    reason = f"{info['usable']} of {info['total']} official lists usable (read within {limit})."
    named = {row["name"] for row in info["failing"]}
    if [n for n in info["too_old"] if n not in named]:
        reason += " Too old to use: " + ", ".join(n for n in info["too_old"] if n not in named) + "."
    if [n for n in info["never_observed"] if n not in named]:
        reason += " Not held: " + ", ".join(n for n in info["never_observed"] if n not in named) + "."
    if where == "store_unreadable":
        reason = ("The saved lists could not be read from the database just now, so their state is unknown. "
                  "Until it answers, the app falls back to the lists shipped with it. ") + reason
    elif where == "seed":
        reason += " No refresh has been saved yet; these are the lists shipped with the app."
    return {"key": "sector_lists", "name": "NSE index and sector membership lists",
            "url": si.URLS["Total Market"], "kind": "Market data", "status": status,
            "as_of": info["oldest_observation"],
            "last_attempt": max(info["last_attempt"], str(attempt.get("at") or "")) if unsaved else info["last_attempt"],
            # the shipped copy's date is not the date of the last refresh
            "last_success": "" if where == "store_unreadable" else info["newest_observation"], "error": ". ".join(problems), "reason": reason,
            "remedy": ("Automatic refresh at 08:50, 12:50 and 16:50 IST and at start-up; a list that fails is tried again "
                       "at the next slot. The danger layer's peer check needs the Total Market list; the sector lists "
                       "name the sector index a decision is compared with.")}
