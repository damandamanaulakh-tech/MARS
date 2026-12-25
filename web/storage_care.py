"""Row D11: what the app stores, how fast it grows, a keep-rule for each kind,
and a repeatable proof that a copy can be restored.

NOTHING HERE DELETES THE APP'S DATA. The keep-rules are a proposal for the owner;
each stays "proposed" until the owner approves it, and removing anything is a
change of its own, with its scope reviewed first. Approved so far: the journal's
90 days (25 Dec 2026, row S57, web/journal_files.py).

The restore test copies the records that cannot be rebuilt to a file, loads that
FILE into a separate database, and compares every record byte for byte. It only
ever writes to, and at the end removes, the test database it created itself.
"""
from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import threading
import uuid
from datetime import datetime, timedelta

log = logging.getLogger(__name__)
LOG_DOC, DRILL_DOC = "storage_log", "restore_drill"      # settings docs
KEEP_DAYS = 120                 # daily size readings kept
DRILL_EVERY_DAYS = 30
DRILL_SUFFIX = "_restore_test"
DRILL_MARK = "_restore_test_owner"
DRILL_LEASE_MIN = 30            # a run older than this died
SOURCE_READ_MS = 60_000         # no single read of the live database may take longer
JOURNAL_ORDER = [("ts", -1), ("_id", -1)]        # the archive's own index
_DRILL_LOCK = threading.Lock()

#: The one reading taken before the daily ones exist (/healthz, 27 Nov 2026).
FIRST_READING = {"2026-11-27": {"journal_archive": [236.0, 120696]}}

ALWAYS, ROLL, CAP = "keep always", "keep for a time", "keep the newest"
#: collection: (what it is, proposed rule, why). Proposed 23 Dec 2026.
RULES = {
    "portfolio": ("The book: holdings, cash, recent journal", ALWAYS, "The live record. One document, rewritten at every save."),
    "trades": ("Closed trades that left the book's own list", ALWAYS, "Your trading record; cannot be rebuilt."),
    "trade_evidence": ("Why each trade was opened and closed", ALWAYS, "The proof behind each trade; cannot be rebuilt."),
    "portfolio_archive": ("Older books filed when two were found", ALWAYS, "Kept so no holding can ever be lost."),
    "settings": ("Settings and the jobs' own notes", ALWAYS, "Small; the app needs it."),
    "validation_events": ("Decision records exported from the book", ALWAYS, "What each buy and exit saw; cannot be rebuilt."),
    "validation_runs": ("The settings in force for each run", ALWAYS, "Small; explains the decision records."),
    "journal_archive": ("The journal: every line that left the screen", "trades and your own actions always; scan refusals 90 days (approved 25 Dec 2026)",
                        "Nearly all of it is one line per stock a scan looked at and did not buy. After 90 days those go into a "
                        "compressed file you can download below, and only then leave the journal."),
    "journal_files": ("Old scan refusals: the list of files", ALWAYS, "Tiny."),
    "journal_file_parts": ("Old scan refusals: the files", ALWAYS, "What left the journal after 90 days, at about a tenth of its size. The app never removes it."),
    "ohlcv": ("Daily prices of every stock", ALWAYS, "Every scan reads it. Grows by one bar per stock a day."),
    "fundamentals": ("Company figures", ALWAYS, "Refreshed in place; barely grows."),
    "delivery_daily": ("NSE delivery figures, a document a day", ALWAYS, "About 0.1 MB a day; the past is not published again for ever."),
    "pwoi_daily": ("Participant open interest", ALWAYS, "Tiny."), "fii_daily": ("FII and DII flows", ALWAYS, "Tiny."),
    "nse_daily": ("NSE's evening files: watch lists, deals, short selling, options", ALWAYS, "About 0.15 MB a day; past deals are not published again."),
    "intraday_bars": ("5-minute bars of the Intraday list", ALWAYS, "About 0.4 MB a day, for a later test; which stocks were on the list that day is kept nowhere else."),
    "company_facts": ("Who owns each company, brokers' ratings", ALWAYS, "Replaced in place, eight quarters a company: about 6 MB in all."),
    "macro_daily": ("Rates, currency and index ratios", ALWAYS, "Tiny."), "index_daily": ("Index closes", ALWAYS, "Tiny."),
    "sector_index": ("Sector index closes", ALWAYS, "Tiny."), "index_constituents": ("Monthly index member lists", ALWAYS, "The past lists cannot be fetched later."),
    "corporate_actions": ("Splits, bonuses and dividends", ALWAYS, "Holdings are restated from it."),
    "sebi_orders": ("SEBI orders matched to your stocks", ALWAYS, "Tiny."),
    "scan_readings": ("What every scanned stock read at each pass, for New strategy", ROLL + ": 500 days (already so)", "About 0.5 MB a trading day; a changed floor or limit is tested on it."),
    "watchlist_snapshots": ("Watchlist captures", CAP + " 120 (already so)", "The app already keeps 120."),
    "market_info_raw": ("Raw copies of Upstox's FII/DII answers", ROLL + ": 90 days", "The figures are stored apart; the raw copy only helps to check a parsing fault."),
    "resource_feeds": ("News and source readings", ROLL + ": 90 days", "News is read once; older items are on no screen."),
    "backtests": ("Backtest results", CAP + " 50", "You can run any of them again."),
    "operator_recovery_snapshots": ("Copies made before a repair", ALWAYS, "The way back from a past repair."),
    "upstox_token": ("Today's broker login", "replaced daily", "Never copied by the restore test."),
}
#: Copied by the restore test: what no feed can give back. (collection, which part of it)
DRILL_SCOPE = (("portfolio", "all"), ("portfolio_archive", "all"), ("trades", "all"), ("trade_evidence", "all"),
               ("validation_events", "all"), ("validation_runs", "all"), ("journal_archive", "day"),
               ("journal_files", "all"), ("journal_file_parts", "file"))
LEVELS_OFF = {"journal_archive"}                 # grows only until its oldest scan refusal is 90 days old
ONE_DOCUMENT = {"portfolio", "upstox_token"}     # rewritten in place, never a yearly figure


# ------------------------------------------------------------------ growth

def record_sizes(today=None, stats=None) -> bool:
    """One reading a day: {collection: [MB, records]}. False when not stored."""
    from . import db
    from .clock import ist_today_iso
    day = today or ist_today_iso()
    got = stats if stats is not None else db.storage_stats(top=80)
    if not got or not got.get("collections"):
        return False
    # strict: a failed read must not be taken for "no readings yet" and saved over them
    days = dict((db.load_settings_strict(doc_id=LOG_DOC) or {}).get("days") or {})
    days[day] = {c["name"]: [round(c["data_mb"] + c["index_mb"], 3), c["count"]] for c in got["collections"]}
    days = {d: days[d] for d in sorted(days)[-KEEP_DAYS:]}
    return db.save_settings({"days": days}, doc_id=LOG_DOC) is not False


def growth(days: dict) -> list:
    """Per collection: size now and MB / records a day over the last 30 days'
    readings. None = not enough readings yet, never a guess."""
    known = {d: dict(v) for d, v in {**FIRST_READING, **(days or {})}.items()}
    if not days:
        return []
    last = max(days)
    since = (datetime.fromisoformat(last) - timedelta(days=30)).date().isoformat()
    out = []
    for name, (mb, n) in sorted(known[last].items(), key=lambda kv: -kv[1][0]):
        seen = [d for d in sorted(known) if since <= d < last and name in known[d]]
        gap = (datetime.fromisoformat(last) - datetime.fromisoformat(seen[0])).days if seen else 0
        rate = (mb - known[seen[0]][name][0]) / gap if gap else None
        what, rule, why = RULES.get(name, (name.replace("_", " "), "no rule yet", "New since the rules were written."))
        out.append({"name": name, "what": what, "mb": mb, "records": n, "mb_day": round(rate, 3) if rate is not None else None,
                    "records_day": round((n - known[seen[0]][name][1]) / gap) if gap else None,
                    # only growth is projected
                    "year_mb": round(mb + rate * 365) if rate is not None and rate > 0 and name not in ONE_DOCUMENT | LEVELS_OFF else None,
                    "levels": name in LEVELS_OFF, "since": seen[0] if seen else "",
                    "rule": rule, "why": why})
    return out


# ------------------------------------------------------------------ restore test

class Busy(RuntimeError):
    """Another run holds the test database: not a failure, nothing to record."""


def _last_full_day(collection):
    """The query for the newest complete IST day that has journal lines; None
    when there is no such day (one read of the ts index each)."""
    newest = lambda q: next(iter(collection.find({"ts": q}, {"ts": 1}).sort(JOURNAL_ORDER).limit(1)), None)      # noqa: E731
    row = newest({"$type": "string"})
    row = row and newest({"$lt": str(row["ts"])[:10], "$type": "string"})
    if not row:
        return None
    day = datetime.fromisoformat(str(row["ts"])[:10])
    return {"ts": {"$gte": day.isoformat()[:10], "$lt": (day + timedelta(days=1)).isoformat()[:10]}}


def _newest_file(collection):
    """The query for the pieces of the newest file of old scan refusals (row S57)."""
    row = next(iter(collection.find({}, {"_id": 1}).sort([("_id", -1)]).limit(1)), None)
    return row and {"_id": {"$gte": str(row["_id"])[:10] + "#", "$lt": str(row["_id"])[:10] + "$"}}


def _raw(collection):
    from bson.codec_options import CodecOptions
    from bson.raw_bson import RawBSONDocument
    return collection.with_options(codec_options=CodecOptions(document_class=RawBSONDocument))


def _claim(client, name, run) -> None:
    """Take the test database for this run, or raise."""
    from pymongo.errors import DuplicateKeyError
    test, now = client[name], datetime.utcnow()
    if test.list_collection_names():
        mark = test[DRILL_MARK].find_one({"_id": "mars"})
        if mark is None:
            raise RuntimeError(f"a database called {name} exists and was not made by this test: left alone")
        if str(mark.get("at")) > (now - timedelta(minutes=DRILL_LEASE_MIN)).isoformat():
            raise Busy("a restore test is already running in another copy of the app")
        client.drop_database(name)                        # what a run that died left behind
    try:
        test[DRILL_MARK].insert_one({"_id": "mars", "run": run, "at": now.isoformat()})
    except DuplicateKeyError:
        raise Busy("a restore test is already running in another copy of the app") from None


def restore_test(client, source, workdir=None) -> dict:
    """Copy DRILL_SCOPE from database `source` to files, load the files into a
    separate database, compare, remove that database. Bytes are compared, not
    values: a record that comes back changed in any way fails.

    The source is read in the order its own indexes give. Asking for the
    journal day sorted by _id made the server walk the whole archive (620,000
    rows read for 19,000; row D11, review)."""
    from bson import decode_file_iter
    from bson.codec_options import CodecOptions
    from bson.raw_bson import RawBSONDocument
    raw_opts = CodecOptions(document_class=RawBSONDocument)
    test_name, run = source.name + DRILL_SUFFIX, uuid.uuid4().hex
    _claim(client, test_name, run)
    test = client[test_name]
    out = {"database": test_name, "collections": [], "ok": True}
    try:
        with tempfile.TemporaryDirectory(dir=workdir, prefix="mars_restore_") as folder:
            for name, part in DRILL_SCOPE:
                one_day, src = part == "day", _raw(source[name])
                query = _last_full_day(source[name]) if one_day else _newest_file(source[name]) if part == "file" else {}
                path = os.path.join(folder, name + ".bson")
                want = []
                with open(path, "wb") as fh:
                    if query is not None:
                        cur = src.find(query).max_time_ms(SOURCE_READ_MS)
                        for doc in cur.sort(JOURNAL_ORDER) if one_day else cur:
                            fh.write(doc.raw)
                            want.append(hashlib.sha256(doc.raw).digest())
                into, batch, size = _raw(test[name]), [], 0
                with open(path, "rb") as fh:              # from the FILE: what a real restore would have
                    for doc in decode_file_iter(fh, codec_options=raw_opts):
                        batch.append(doc)
                        size += len(doc.raw)
                        if len(batch) == 200 or size > 8_000_000:
                            into.insert_many(batch, ordered=False)
                            batch, size = [], 0
                if batch:
                    into.insert_many(batch, ordered=False)
                got = [hashlib.sha256(doc.raw).digest() for doc in into.find({})]
                same = sorted(got) == sorted(want)
                out["ok"] = out["ok"] and same
                out["collections"].append({"name": name, "records": len(want), "restored": len(got), "same": same,
                                           "mb": round(os.path.getsize(path) / 1048576, 2),
                                           "part": ("all of it" if part == "all" else "no full day yet" if query is None and one_day
                                                    else "none yet" if query is None else (query.get("ts") or query["_id"])["$gte"][:10])})
                os.remove(path)
    finally:
        # only while it is still ours: a run that lost its lease leaves the next one alone
        if (test[DRILL_MARK].find_one({"_id": "mars"}) or {}).get("run") == run:
            client.drop_database(test_name)
    return out


def run_drill(where: str) -> dict:
    """The test on the live database, one at a time. Never raises; the result
    (or why it failed) is stored, journaled and shown on Reports."""
    from . import db, state
    if not db.is_connected():
        return {"ok": False, "error": "the database is not connected"}
    if not _DRILL_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "a restore test is already running"}
    try:
        at = datetime.utcnow()
        try:
            rep = restore_test(db._CLIENT, db._DB)
        except Busy as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:                                  # noqa: BLE001
            log.exception("restore test")
            rep = {"ok": False, "collections": [], "error": f"{type(e).__name__}: {e}"[:300]}
        rep.update(at=at.isoformat(), where=where, seconds=round((datetime.utcnow() - at).total_seconds(), 1))
        # a failed test leaves the last pass as it is
        db.save_settings({"last": rep, **({"last_ok": at.isoformat()} if rep["ok"] else {})}, doc_id=DRILL_DOC)
        p = state.portfolio()
        n = sum(c["records"] for c in rep["collections"])
        old_files = "the newest file of old scan refusals " if any(c["name"] == "journal_file_parts" and c["records"] for c in rep["collections"]) else ""
        day = next((c["part"] for c in rep["collections"] if c["name"] == "journal_archive"), "")
        p.decision_journal.append({
            "ts": at.isoformat(), "action": "RESTORE_TEST_PASSED" if rep["ok"] else "RESTORE_TEST_FAILED", "where": where,
            "why": (f"A copy of {n:,} records (the book, closed trades and their evidence, decision records, run settings, {old_files}and "
                    f"{'no journal line: ' + day if day == 'no full day yet' else 'the journal of ' + day}) "
                    "was written to a file, loaded into a separate test database and compared: every record came back the same. "
                    "The test database was removed." if rep["ok"] else
                    "The restore test did not pass: " + (rep.get("error") or ", ".join(
                        f"{c['name']} {c['restored']} of {c['records']}" for c in rep["collections"] if not c["same"]))
                    + ". The app's own data was not touched.")})
        try:
            p.save()
        except Exception:                                       # noqa: BLE001
            pass
        return rep
    finally:
        _DRILL_LOCK.release()


def evening_job() -> None:
    """21:40 every day: one size reading; the restore test when the last good
    one is a month old. Never raises."""
    from . import db
    try:
        if not db.is_connected():
            return
        record_sizes()
        ok = str((db.load_settings(doc_id=DRILL_DOC) or {}).get("last_ok") or "")
        if not ok or datetime.utcnow() - datetime.fromisoformat(ok) >= timedelta(days=DRILL_EVERY_DAYS):
            run_drill("monthly")
    except Exception:                                           # noqa: BLE001
        log.exception("stored-data evening job")


def section() -> dict:
    """For Reports: two settings reads, no size query."""
    from . import db
    try:
        if not db.is_connected():
            return {"error": "The database is not connected."}
        days = (db.load_settings(doc_id=LOG_DOC) or {}).get("days") or {}
        return {"rows": growth(days), "as_of": max(days) if days else "", "drill": db.load_settings(doc_id=DRILL_DOC) or {}}
    except Exception as e:                                      # noqa: BLE001
        log.exception("stored-data section")
        return {"error": f"Could not be read: {type(e).__name__}"}
