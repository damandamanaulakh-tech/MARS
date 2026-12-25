"""MongoDB Atlas persistence.

If MONGO_URL env var is set, the portfolio + closed trades + settings
overrides + Upstox token are mirrored to Mongo on every save. If it's
missing or the connection fails, we silently fall back to on-disk JSON
so the app keeps working locally.

Collections in db `sourceborn`:
  - portfolio    : single doc keyed by _id="default" (or per-user later)
  - trades       : one doc per closed trade
  - settings     : single doc keyed by _id="default", Config overrides
  - upstox_token : single doc keyed by _id="default", access token + meta
"""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Optional

log = logging.getLogger(__name__)

_CLIENT = None
_DB = None
_CONNECTED = False


def _try_connect() -> None:
    global _CLIENT, _DB, _CONNECTED
    url = os.environ.get("MONGO_URL")
    if not url:
        log.info("MONGO_URL not set — using JSON fallback for persistence")
        return
    try:
        from pymongo import MongoClient
        from pymongo.errors import ConfigurationError, ConnectionFailure
    except ImportError:
        log.warning("pymongo not installed — using JSON fallback")
        return
    try:
        _CLIENT = MongoClient(
            url, serverSelectionTimeoutMS=3000, connectTimeoutMS=3000,
        )
        # Force a server check to fail fast
        _CLIENT.admin.command("ping")
        _DB = _CLIENT[os.environ.get("MONGO_DB", "sourceborn")]
        _CONNECTED = True
        log.info("MongoDB connected: %s", os.environ.get("MONGO_DB", "sourceborn"))
        try:
            from .journal_storage import ensure_indexes
            ensure_indexes(_DB.journal_archive)
        except Exception as index_error:
            # An export-index failure cannot discard an otherwise connected
            # financial book. Readers still surface unavailable exports.
            log.warning("Journal export index unavailable: %s", type(index_error).__name__)
    except (ConfigurationError, ConnectionFailure, Exception) as e:
        log.warning("MongoDB connection failed (%s) — JSON fallback active", e)
        _CLIENT = None
        _DB = None
        _CONNECTED = False


_try_connect()

# AUDIT FIX C1 (2026-08-09): the connection used to be attempted exactly ONCE,
# at import — a boot during a 30-second Atlas blip left the process on JSON-
# only persistence for its whole life, silently trading a fresh phantom book
# whose trades vanished at the next restart. Now every is_connected() check
# retries a dead connection at most once per minute, and the moment it
# recovers, web/state.heal_after_reconnect() replays what Mongo missed.
_RETRY_COOLDOWN_SEC = 60.0
_LAST_ATTEMPT = 0.0
_BOOT_DEGRADED = bool(os.environ.get("MONGO_URL")) and not _CONNECTED
_RECOVERED_PENDING = False


def mongo_expected() -> bool:
    """The owner configured Mongo — running without it is a DEGRADED state."""
    return bool(os.environ.get("MONGO_URL"))


def boot_was_degraded() -> bool:
    return _BOOT_DEGRADED


def recovered_pending() -> bool:
    """A reconnected or initially unread book still needs safe reconciliation."""
    return _RECOVERED_PENDING


def require_portfolio_recovery(reason: str) -> None:
    """A connected database with a refused initial book read is also degraded.

    Mark this before any migration or checkpoint can write a local fallback.
    The existing healer must read the durable book and reconcile it first.
    """
    global _BOOT_DEGRADED, _RECOVERED_PENDING
    _BOOT_DEGRADED = True
    _RECOVERED_PENDING = True
    portfolio_write_failed(reason)


def claim_recovery() -> None:
    global _RECOVERED_PENDING
    _RECOVERED_PENDING = False


def ensure_connected() -> bool:
    """Reconnect a dead Mongo link, at most once per cooldown window."""
    global _LAST_ATTEMPT, _RECOVERED_PENDING
    if _CONNECTED:
        return True
    if not mongo_expected():
        return False
    import time as _time
    now = _time.time()
    if now - _LAST_ATTEMPT < _RETRY_COOLDOWN_SEC:
        return False
    _LAST_ATTEMPT = now
    _try_connect()
    if _CONNECTED:
        log.warning("MongoDB RECONNECTED after outage — heal pass pending")
        _RECOVERED_PENDING = True
    return _CONNECTED


def is_connected() -> bool:
    if not _CONNECTED:
        ensure_connected()
    return _CONNECTED


def _is_link_error(exc: BaseException) -> bool:
    """The CLIENT cannot reach a usable server (no server selected, network
    timeout, no primary) — as opposed to a server that answered and refused
    the operation (over quota, not authorised), which is a healthy link."""
    try:
        from pymongo.errors import ConnectionFailure
    except ImportError:
        return False
    return isinstance(exc, ConnectionFailure)


def note_link_failure(exc: BaseException, where: str = "") -> bool:
    """Drop a client that can no longer reach its cluster, so the next
    `ensure_connected()` builds a NEW one. True when the link was dropped.

    RUN-20261126-02 (26 Nov, live): the Atlas cluster's tier was changed at
    about 18:35 IST. A tier change moves the cluster to new hosts; the SRV
    name follows, but a driver client that is already running keeps the OLD
    hosts and never finds a server again. `_CONNECTED` was only ever set at
    connect time, so this app kept saying "connected", every read and save
    timed out, nothing reconnected, and the dashboard went on printing the
    earlier storage-quota message for hours. Only a restart could have fixed
    it — and a restart discards whatever the book holds in memory.

    Now a link failure marks the connection down. `is_connected()` retries
    with a fresh client at most once per cooldown; on success the existing
    heal pass saves the in-memory book. A refused operation is NOT a link
    failure and leaves the connection alone."""
    global _CLIENT, _DB, _CONNECTED
    if not _is_link_error(exc):
        return False
    stale, _CLIENT, _DB, _CONNECTED = _CLIENT, None, None, False
    portfolio_write_failed(
        f"database unreachable ({type(exc).__name__}) — reconnecting with a fresh connection")
    log.warning("Mongo link lost at %s (%s) — client dropped, reconnect pending",
                where or "an operation", type(exc).__name__)
    try:
        if stale is not None:
            stale.close()
    except Exception:                                          # noqa: BLE001
        pass
    return True


def status() -> dict:
    return {
        "connected": _CONNECTED,
        "db": os.environ.get("MONGO_DB", "sourceborn") if _CONNECTED else None,
        "url_set": bool(os.environ.get("MONGO_URL")),
        "degraded": portfolio_entry_block_reason(reconnect=False) is not None,
        "boot_degraded": _BOOT_DEGRADED,
        # a connection that answers reads but refuses writes is NOT healthy:
        # the book is not being saved (2026-09-24, Atlas over quota)
        "write_error": LAST_WRITE_ERROR,
        "write_error_at": LAST_WRITE_ERROR_AT,
        "portfolio_save_confirmed_at": LAST_PORTFOLIO_SAVE_AT,
        "entry_block_reason": portfolio_entry_block_reason(reconnect=False),
        "book_conflict": LAST_BOOK_CONFLICT,
        "book_conflict_at": LAST_BOOK_CONFLICT_AT,
        # row S51 (7 Dec): how big the last saved book document was, part by
        # part, against the database's 16 MiB limit. From memory only.
        "book_doc": LAST_BOOK_DOC,
    }


def note_book_doc(info: Optional[dict]) -> None:
    """Remember the size of the book document about to be saved (row S51)."""
    global LAST_BOOK_DOC
    LAST_BOOK_DOC = info


def storage_stats(top: int = 12) -> Optional[dict]:
    """Atlas storage in MB — read-only, sizes only, never raises.

    OWNER ASK 2026-09-24 ("chk mongo / its hitting 512 +"): the free Atlas
    tier is capped at 512 MB and nothing in the app could say how close it
    was — a session cannot reach the owner's cluster, and estimating from
    code put the OHLCV store at ~70 MB with nothing else large, which does
    not explain a 512. So the number itself goes on /healthz, where both the
    owner and a session can read it without a login.

    `data_mb` + `index_mb` is what Atlas counts against the M0 limit;
    `storage_mb` is on-disk after compression and is shown for completeness.
    Collections are listed largest-first so the culprit, when there is one,
    is the first row. None when Mongo is offline or the command is refused.
    """
    if not _CONNECTED or _DB is None:
        return None
    try:
        # bytes, divided here: with a scale the server cuts every figure to
        # whole MB, and a small collection's growth cannot be read (row D11)
        scale = 1024 * 1024
        d = _DB.command("dbStats")
        out = {
            "data_mb": round(float(d.get("dataSize", 0)) / scale, 1),
            "index_mb": round(float(d.get("indexSize", 0)) / scale, 1),
            "storage_mb": round(float(d.get("storageSize", 0)) / scale, 1),
            "objects": int(d.get("objects", 0)),
            "collections": [],
        }
        rows = []
        for name in _DB.list_collection_names():
            try:
                c = _DB.command("collStats", name)
                rows.append({
                    "name": name,
                    "data_mb": round(float(c.get("size", 0)) / scale, 3),
                    "index_mb": round(float(c.get("totalIndexSize", 0)) / scale, 3),
                    "count": int(c.get("count", 0)),
                })
            except Exception:
                continue
        rows.sort(key=lambda r: -(r["data_mb"] + r["index_mb"]))
        out["collections"] = rows[:max(1, int(top))]
        # OWNER 2026-09-24 21:40 IST: "issue is at mongo 513 MB on 512 plan".
        # This db measures 68 MB, so the rest sits in ANOTHER database on the
        # same cluster (the free-tier cap counts the whole cluster). List
        # every database with its logical size so the hog is named here.
        out["cluster"] = _cluster_sizes(scale)
        out["last_write_error"] = LAST_WRITE_ERROR
        return out
    except Exception as e:
        log.warning("Mongo storage_stats failed: %s", e)
        # the health thread asks every minute: it is the app's heartbeat on
        # the link, so a dead client is noticed even when nothing is saving
        note_link_failure(e, "storage statistics")
        return None


def _cluster_sizes(scale: int) -> Optional[dict]:
    """Logical size (data + indexes) of EVERY database on the cluster —
    what Atlas counts against the 512 MB free-tier cap. Read-only; None when
    the user lacks listDatabases (then only the app's own db is known)."""
    if _CLIENT is None:
        return None
    try:
        rows = []
        for name in _CLIENT.list_database_names():
            if name in ("admin", "local", "config"):
                continue
            try:
                s = _CLIENT[name].command("dbStats", scale=scale)
                rows.append({
                    "name": name,
                    "data_mb": round(float(s.get("dataSize", 0)), 1),
                    "index_mb": round(float(s.get("indexSize", 0)), 1),
                    "storage_mb": round(float(s.get("storageSize", 0)), 1),
                    "collections": int(s.get("collections", 0)),
                })
            except Exception:                                 # noqa: BLE001
                rows.append({"name": name, "data_mb": None, "index_mb": None,
                             "storage_mb": None, "collections": None,
                             "note": "dbStats refused"})
        rows.sort(key=lambda r: -((r["data_mb"] or 0) + (r["index_mb"] or 0)))
        total = round(sum((r["data_mb"] or 0) + (r["index_mb"] or 0) for r in rows), 1)
        return {"databases": rows, "total_mb": total,
                "note": "data_mb + index_mb per database is what the Atlas "
                        "free tier counts against 512 MB, cluster-wide."}
    except Exception as e:                                    # noqa: BLE001
        log.warning("Mongo cluster sizes failed: %s", e)
        return None


# ---------- portfolio ----------

#: The reason the LAST book save was refused, or None — set by
#: save_portfolio, cleared by the next success. 2026-09-24: Atlas refused
#: every write for hours ("over your space quota") and the only trace was a
#: log line; the dashboard's STORAGE chip stayed green and each restart
#: rolled the book back to the last copy that had landed. Read by /healthz
#: and db.status() so a refused write is visible from outside.
LAST_WRITE_ERROR: Optional[str] = None
LAST_WRITE_ERROR_AT: Optional[str] = None
LAST_PORTFOLIO_SAVE_AT: Optional[str] = None

#: XR-070. Set when a restart found two different books and the healer kept
#: one of them. The journal carries the durable record and the archive holds
#: both copies; this is only so the owner SEES it on the dashboard instead of
#: having to download a CSV to learn their book was reconciled.
LAST_BOOK_CONFLICT: Optional[str] = None
LAST_BOOK_CONFLICT_AT: Optional[str] = None
# row S51 (7 Dec): size of the last book document handed to the save
LAST_BOOK_DOC: Optional[dict] = None


#: NEW-03 (2026-11-27). MongoClient is built with serverSelectionTimeoutMS and
#: connectTimeoutMS only, which bound FINDING a server and OPENING a socket.
#: Nothing bounded a read or a write: pymongo computes socket_timeout None, so a
#: server that accepted a request and then stopped answering was waited on for
#: ever. That is not theoretical — it is the state the cluster was in on 26 Nov
#: when its plan changed. The damage is that the exit pass saves the book while
#: holding BOTH the mode lock and the book lock, so one stalled request leaves
#: every stop and every target unchecked until the process restarts, while the
#: scheduler logs "rotation running - its own exit pass covers this slot". The
#: owner's own SELL button blocks on the same book lock.
#:
#: OWNER DECISION 2026-11-27, from an options card: bound the BOOK-SAVE AND SCAN
#: paths only, not the whole client. So the calls that run while a lock is held
#: get a per-operation limit and the heavy unlocked reads (the /healthz
#: statistics pass, the journal CSV export) keep their old behaviour, because a
#: limit there could pause buying on a merely slow day for no safety gain.
#:
#: 20 s is wide on purpose: the slowest single call measured against the live
#: cluster is on the order of half a second (the 13.04 s statistics figure is
#: ~25-30 round trips, not one). A pymongo NetworkTimeout IS a ConnectionFailure,
#: so a breach lands in _is_link_error -> note_link_failure, which drops the
#: client; is_connected() rebuilds it within 60 s and the heal pass saves the
#: book. The recovery machinery already exists; until now there was no failure
#: for it to act on, only a wait.
LOCKED_PATH_TIMEOUT_S = 20.0


@contextmanager
def bounded(label: str = ""):
    """Bound a database call that runs while the engine holds a lock.

    Exceptions are NOT swallowed: each call site already has a handler that
    records the failure, and a timeout must be reported, never hidden.
    """
    try:
        from pymongo import timeout as _pymongo_timeout
    except ImportError:                                  # pragma: no cover
        yield
        return
    with _pymongo_timeout(LOCKED_PATH_TIMEOUT_S):
        yield


def portfolio_write_failed(reason: str) -> None:
    """A ping, auxiliary write or restart never acknowledges the current book."""
    global LAST_WRITE_ERROR, LAST_WRITE_ERROR_AT
    LAST_WRITE_ERROR = reason[:240]
    LAST_WRITE_ERROR_AT = datetime.utcnow().isoformat()


def portfolio_entry_block_reason(*, reconnect=True) -> Optional[str]:
    if not mongo_expected():
        return None
    connected = is_connected() if reconnect else _CONNECTED
    if not connected:
        return "portfolio_save_unavailable"
    if LAST_WRITE_ERROR:
        return "portfolio_save_failed"
    if recovered_pending():
        return "portfolio_save_recovery_pending"
    if LAST_PORTFOLIO_SAVE_AT is None:
        return "portfolio_save_unconfirmed"
    return None


def closed_history_policy() -> dict:
    """A failed policy read must stop writes, not look like no owner cleanup."""
    if not _CONNECTED or _DB is None:
        raise RuntimeError('closed_history_policy_unavailable')
    from trading.history_retention import approved_ids
    try:
        with bounded('closed-history policy read'):
            row = _DB.settings.find_one({'_id': 'closed_history_retention'}) or {}
    except Exception as exc:
        note_link_failure(exc, "closed-history policy read")
        raise
    policy = row.get('policy') or {}
    approved_ids(policy)
    return policy

def save_closed_history_policy(policy: dict) -> bool:
    """Write the owner's closed-history removal policy (owner order
    2026-12-01: the worst half of the losing Intraday trades joins the 20 Nov
    removals) and READ IT BACK. True only when the stored policy now holds
    every fingerprint given. The policy is validated before it is written."""
    if not _CONNECTED or _DB is None:
        return False
    from trading.history_retention import approved_ids
    wanted = approved_ids(policy)          # raises on a malformed policy
    try:
        with bounded('closed-history policy write'):
            ack = _DB.settings.update_one({'_id': 'closed_history_retention'},
                                          {'$set': {'policy': policy}}, upsert=True)
        if ack.acknowledged is not True:
            return False
        return wanted <= approved_ids(closed_history_policy())
    except Exception as exc:
        note_link_failure(exc, "closed-history policy write")
        log.warning("closed-history policy write failed: %s", exc)
        return False


def save_validation_event(event: dict) -> bool:
    """Append-only, acknowledged, idempotent outbox export; no ledger writes."""
    if not _CONNECTED or _DB is None:
        return False
    try:
        from copy import deepcopy
        import base64
        import zlib
        from trading.validation import canonical
        row = deepcopy(event)
        run = row.pop("run")
        # OWNER ORDER 2026-12-02 (table row S33 / goal R02): this export runs
        # inside the book save, i.e. while the book lock is held. Every call
        # below shares the 20 s bound of the portfolio write; a timeout returns
        # False and the event stays in the outbox for the next save.
        with bounded("forward validation export"):
            if run.get("settings"):
                ack = _DB.validation_runs.update_one({"_id": run["id"]},
                    {"$setOnInsert": {**run, "_id": run["id"]}}, upsert=True)
                if ack.acknowledged is not True:
                    return False
            elif not _DB.validation_runs.find_one({"_id": run["id"]}, {"_id": 1}):
                return False  # retain the event until its full manifest is durable
            if row.get("kind") == "manifest":
                return True
            row["run_id"] = run["id"]
            exit_run = row.pop("exit_run", None)
            if exit_run and exit_run.get("settings"):
                ack = _DB.validation_runs.update_one({"_id": exit_run["id"]},
                    {"$setOnInsert": {**exit_run, "_id": exit_run["id"]}}, upsert=True)
                if ack.acknowledged is not True:
                    return False
                row["exit_run_id"] = exit_run["id"]
            elif exit_run:
                if not _DB.validation_runs.find_one({"_id": exit_run["id"]}, {"_id": 1}):
                    return False
                row["exit_run_id"] = exit_run["id"]
            if row.get("input"):
                data = row.pop("input")
                data.pop("run", None)
                row["input_zlib_base64"] = base64.b64encode(zlib.compress(canonical(data))).decode()
            ack = _DB.validation_events.update_one({"_id": row["_id"]},
                {"$setOnInsert": row}, upsert=True)
            return ack.acknowledged is True
    except Exception as exc:
        log.warning("Forward validation export failed: %s", type(exc).__name__)
        return False


def load_validation_events(limit: int = 5000):
    if not _CONNECTED or _DB is None:
        return [], False, "database_unavailable"
    try:
        limit = min(max(int(limit), 1), 5000)
        rows = list(_DB.validation_events.find({}, {"input_zlib_base64": 0})
                    .sort("observed_at", -1).limit(limit + 1))
        truncated = len(rows) > limit
        rows = rows[:limit]
        runs = {r["_id"]: r for r in _DB.validation_runs.find(
            {"_id": {"$in": list({r["run_id"] for r in rows})}})}
        for row in rows:
            row["run"] = runs.get(row["run_id"], {})
        return rows, truncated, None
    except Exception as exc:
        return [], False, "validation_read_failed:" + type(exc).__name__


def save_portfolio(doc: dict, doc_id: str = "default") -> bool:
    global LAST_WRITE_ERROR, LAST_WRITE_ERROR_AT, LAST_PORTFOLIO_SAVE_AT
    if not _CONNECTED or _DB is None:
        if doc_id == "default" and mongo_expected():
            portfolio_write_failed("portfolio database unavailable")
        return False
    try:
        from trading.history_retention import retain
        policy = closed_history_policy() or doc.get('closed_history_policy', {})
        if policy:
            doc = {**doc, 'closed_history_policy': policy,
                   'trades': retain(doc.get('trades', []), policy)}
        with bounded('portfolio save'):
            result = _DB.portfolio.replace_one({"_id": doc_id}, {**doc, "_id": doc_id}, upsert=True)
        if result.acknowledged is not True:
            raise RuntimeError("portfolio write not acknowledged")
        if doc_id == "default":
            LAST_WRITE_ERROR = None
            LAST_WRITE_ERROR_AT = None
            LAST_PORTFOLIO_SAVE_AT = datetime.utcnow().isoformat()
        return True
    except Exception as e:
        if doc_id == "default":
            portfolio_write_failed(f"{type(e).__name__}: {str(e)[:200]}")
        log.warning("Mongo save_portfolio failed: %s", e)
        note_link_failure(e, "portfolio save")
        return False


def load_portfolio(doc_id: str = "default", *, strict: bool = False) -> Optional[dict]:
    if not _CONNECTED or _DB is None:
        if strict:
            raise RuntimeError("portfolio database unavailable")
        return None
    try:
        doc = _DB.portfolio.find_one({"_id": doc_id})
        if doc:
            doc.pop("_id", None)
        return doc
    except Exception as e:
        log.warning("Mongo load_portfolio failed: %s", e)
        if strict:
            raise
        return None


def archive_portfolio_snapshot(doc: dict, label: str) -> Optional[str]:
    """File a whole book away, VERBATIM, and return the id it was stored under.

    XR-070. The healer needs this before it may choose between two books, so
    the one it does not keep is never gone. Deliberately NOT routed through
    `save_portfolio(doc, doc_id=...)`: that reads the closed-history policy
    first (which can raise and abort the archive) and re-applies the trade
    retention, so the copy filed away could come out trimmed. An archive that
    edits what it archives is not an archive.

    Returns None on any failure, and never raises — the caller treats None as
    "could not file this book" and refuses to discard anything.
    """
    if not _CONNECTED or _DB is None:
        return None
    snap_id = f"{label}-{datetime.utcnow().strftime('%Y%m%dT%H%M%S.%f')}"
    try:
        with bounded('portfolio archive'):
            result = _DB.portfolio_archive.replace_one(
                {"_id": snap_id}, {**doc, "_id": snap_id,
                                   "archived_at": datetime.utcnow().isoformat(),
                                   "archive_label": label}, upsert=True)
        if result.acknowledged is not True:
            return None
        return snap_id
    except Exception as e:
        log.warning("Mongo archive_portfolio_snapshot failed: %s", e)
        note_link_failure(e, "portfolio archive")
        return None


def note_book_conflict(note: str) -> None:
    global LAST_BOOK_CONFLICT, LAST_BOOK_CONFLICT_AT
    LAST_BOOK_CONFLICT = note[:400]
    LAST_BOOK_CONFLICT_AT = datetime.utcnow().isoformat()


# ---------- closed-trade archive ----------
#
# AUDIT M-4 + M-10 (owner: "go for next", 2026-10-02). The `trades`
# collection had writer and reader code with no caller, while every closed
# trade lived in the ONE portfolio document — the only uncapped list in it,
# heading for Mongo's 16 MB document limit. The collection is now the
# overflow archive: the save wrapper (web/state.py) moves trades beyond
# trading.paper.TRADES_DOC_CAP here and trims the book only after the
# archive write succeeded, so a closed trade is never lost.

def _trade_key(d: dict) -> str:
    """Deterministic id, so a save that dies between the archive write and
    the trim re-archives the same trades without duplicating them."""
    return (f"{d.get('ticker')}|{d.get('entry_date')}|{d.get('exit_date')}|"
            f"{d.get('qty')}|{d.get('reason')}")


def archive_trades(trade_docs: list) -> bool:
    """Upsert closed-trade dicts (ClosedTrade.to_dict()) into the archive.
    True when every row is stored (or there is nothing to store)."""
    if not trade_docs:
        return True
    if not _CONNECTED or _DB is None:
        return False
    try:
        from pymongo import UpdateOne
        from trading.history_retention import retain
        trade_docs = retain(trade_docs, closed_history_policy())
        if not trade_docs:
            return True
        ops = [UpdateOne({"_id": _trade_key(d)},
                         {"$setOnInsert": {**dict(d), "_id": _trade_key(d)}},
                         upsert=True)
               for d in trade_docs]
        with bounded('closed-trade archive'):
            _DB.trades.bulk_write(ops, ordered=False)
        return True
    except Exception as e:
        log.warning("Mongo archive_trades failed: %s", e)
        return False


# OWNER 2026-10-11, item 5: "remove the entries before 15 September". The
# journal is append-only (standing rule 3), so nothing is deleted: trades and
# journal lines closed/stamped before this cut are moved to the archive
# collections with `pre_mars: True` and left out of every live reader by
# default. `include_pre_mars=True` brings them back (the /trades "show
# archive" switch and research scripts).
PRE_MARS_CUT_ISO = "2026-09-15T00:00:00"
PRE_MARS_FLAG = "pre_mars"


def _not_pre_mars(include_pre_mars: bool) -> dict:
    return {} if include_pre_mars else {PRE_MARS_FLAG: {"$ne": True}}


def list_trades(limit: int = 0, include_pre_mars: bool = False,
                with_ids: bool = False, strict: bool = False) -> list:
    """Archived closed trades, OLDEST first (the order the CSV wants).
    `limit` > 0 keeps the newest N. [] when Mongo is down. Trades archived
    as pre-MARS (before 2026-09-15) are left out unless asked for.
    `with_ids` keeps each row's `_id` (the price audit corrects by it).
    `strict` (row S55, the download with the stored records): a read that could
    not be made raises, so the caller can tell 'not read' from 'none there'; it
    is bounded in time, and leaves each record's two heavy copies in the database."""
    if not _CONNECTED or _DB is None:
        if strict and mongo_expected():
            raise RuntimeError("database not connected")
        return []
    try:
        def read():
            fields = {"_id": 0, **HEAVY_RECORD_PARTS_OF_A_TRADE} if strict else None if with_ids else {"_id": 0}
            cur = _DB.trades.find(_not_pre_mars(include_pre_mars), fields).sort("exit_date", -1)
            if limit and limit > 0:
                cur = cur.limit(int(limit))
            return list(reversed(list(cur)))
        if strict:
            with bounded("closed-trade archive for the download"):
                return read()
        return read()
    except Exception as e:
        log.warning("Mongo list_trades failed: %s", e)
        if strict:
            raise
        return []


def count_archived_trades(listed: bool = False) -> int:
    """How many trades the archive holds; `listed` = only those list_trades gives
    (not the ones archived as the time before MARS)."""
    if not _CONNECTED or _DB is None:
        return 0
    try:
        return int(_DB.trades.count_documents(_not_pre_mars(not listed), maxTimeMS=2000))
    except Exception as e:
        log.warning("Mongo count_archived_trades failed: %s", e)
        return 0


# Owner 2026-10-21 (trade price audit): the price fields of an ARCHIVED
# closed trade, rewritten on the owner's tap from /trades?audit=1. Live-book
# rows are rewritten in place and land through the normal save; only the
# archive needs this. The id (ticker|entry|exit|qty|reason) carries no price,
# so it is stable across a correction.
_TRADE_PRICE_FIELDS = ("entry_price", "exit_price", "gross_pnl", "costs", "net_pnl")
# qty moves only on a corporate-action restatement (a split between buy and
# sell: qty × ratio, entry ÷ ratio). The _id keeps the ORIGINAL qty — it is a
# key, not a figure; the row's own qty field carries the restated count.
_TRADE_INT_FIELDS = ("qty",)
# Row S6 (owner "OK", 14 Dec 2026): a restatement also relabels the exit
# reason. The only reason this helper writes is CORPORATE_ACTION_RESTATED; the
# booked one is kept beside it as `reason_before`.
_RESTATED_REASON = "CORPORATE_ACTION_RESTATED"


def update_trade_prices(trade_id: str, fields: dict) -> bool:
    """UpdateOne by _id with the price fields (+ qty, ca_applied and the
    restated reason on a restatement) only. False when Mongo is down, the row
    is missing, or the write fails — the caller then refuses the correction
    instead of moving cash for a row that did not change."""
    if not _CONNECTED or _DB is None or not fields:
        return False
    doc = {k: float(v) for k, v in fields.items() if k in _TRADE_PRICE_FIELDS}
    doc.update({k: int(v) for k, v in fields.items() if k in _TRADE_INT_FIELDS})
    if isinstance(fields.get("ca_applied"), (list, tuple)):
        doc["ca_applied"] = [str(x) for x in fields["ca_applied"]]
    if fields.get("reason") == _RESTATED_REASON:
        doc["reason"] = _RESTATED_REASON
        doc["reason_before"] = str(fields.get("reason_before") or "")[:120]
    if not doc:
        return False
    try:
        res = _DB.trades.update_one({"_id": trade_id}, {"$set": doc})
        return int(getattr(res, "matched_count", 0) or 0) > 0
    except Exception as e:
        log.warning("Mongo update_trade_prices failed: %s", e)
        return False


def relabel_archived_trade(trade_id: str) -> dict:
    """Row S6 start-up step: an ARCHIVED closed trade restated for a
    split/bonus before S6 reads CORPORATE_ACTION_RESTATED; its current reason
    is kept as `reason_before`. Returns {"state": "relabelled" | "already" |
    "missing", "reason_before": ...}. Raises when Mongo is down or a read or
    write fails, so the caller retries at the next start-up instead of
    counting the row as done."""
    if not _CONNECTED or _DB is None:
        raise RuntimeError("trade_archive_unavailable")
    with bounded("archived trade relabel"):
        row = _DB.trades.find_one({"_id": trade_id}, {"reason": 1, "reason_before": 1})
    if row is None:
        return {"state": "missing", "reason_before": ""}
    cur = str(row.get("reason") or "")
    if cur == _RESTATED_REASON:
        return {"state": "already", "reason_before": str(row.get("reason_before") or "")}
    with bounded("archived trade relabel"):
        res = _DB.trades.update_one({"_id": trade_id, "reason": row.get("reason")},
                                    {"$set": {"reason": _RESTATED_REASON,
                                              "reason_before": cur[:120]}})
    if int(getattr(res, "matched_count", 0) or 0) < 1:
        raise RuntimeError("trade_archive_row_changed")
    return {"state": "relabelled", "reason_before": cur}


def find_journal_archive_lines(actions, limit: int = 20000,
                               max_time_ms: int = 180000, since: str = "") -> list:
    """Archived journal lines whose top-level `action` (an envelope field of
    the packed archive format, so it is queryable) is one of `actions`,
    oldest first. Raises when Mongo is down, the read fails or times out, or
    more than `limit` lines match (a cut-off read is not a full read) — the
    row S6 start-up step must tell "none found" from "not read". There is no
    index on `action`: the read scans the archive, so it runs off every lock
    and off the start-up path."""
    if not _CONNECTED or _DB is None:
        raise RuntimeError("journal_archive_unavailable")
    from .journal_storage import decoded
    wanted = [actions] if isinstance(actions, str) else list(actions)
    query = {"action": {"$in": wanted}}
    if since:
        # row S53: `ts` is ISO text on every line (the index is on it), so a
        # date-only bound ("2026-11-30") cuts the scan; the caller cuts exactly
        query["ts"] = {"$gte": str(since)}
    cur = (_DB.journal_archive.find(query)
           .sort([("ts", 1), ("_id", 1)]).limit(int(limit) + 1)
           .max_time_ms(int(max_time_ms)))
    rows = [decoded(r) for r in cur]
    if len(rows) > int(limit):
        raise RuntimeError("journal_archive_read_truncated")
    return rows


# ---------- backtest archive ----------

def save_backtest(doc: dict) -> None:
    """Append a backtest summary row. Never overwrites — full history kept."""
    if not _CONNECTED or _DB is None:
        return
    try:
        _DB.backtests.insert_one(doc)
    except Exception as e:
        log.warning("Mongo save_backtest failed: %s", e)


def list_backtests(limit: int = 50) -> list:
    if not _CONNECTED or _DB is None:
        return []
    try:
        cur = _DB.backtests.find({}, {"_id": 0}).sort("ts", -1).limit(limit)
        return list(cur)
    except Exception as e:
        log.warning("Mongo list_backtests failed: %s", e)
        return []


# ---------- OHLCV history store (bulk Upstox download → durable) ----------

def save_history_doc(doc: dict) -> bool:
    """Upsert one ticker's full daily history (keyed by _id=ticker). Returns
    whether the write landed (row S22, review of 15 Dec: a write Atlas
    refused while connected was reported as stored)."""
    if not _CONNECTED or _DB is None:
        return False
    try:
        _DB.ohlcv.replace_one({"_id": doc["_id"]}, doc, upsert=True)
        return True
    except Exception as e:
        log.warning("Mongo save_history_doc failed: %s", e)
        return False


def append_daily_bars(items: list, new: list = ()) -> tuple[int, int]:
    """Row D27: add ONE bar to each stored history without reading it back.
    items = [(ticker, last day now stored, last day Upstox gave, [day, o, h, l,
    c, v])]; a history whose last day is no longer that one is left alone, so a
    pull that lands in between is never followed by an older bar and no day is
    added twice. new = [(ticker, bar)]: a stock
    with no history at all. Returns (added, created), both as confirmed."""
    if not _CONNECTED or _DB is None:
        return 0, 0
    from pymongo import UpdateOne
    from pymongo.errors import BulkWriteError
    ops = [UpdateOne({"_id": t, "end": end}, {"$push": {"candles": bar}, "$inc": {"n": 1},
                                              "$set": {"end": bar[0], "upstox_end": up}}) for t, end, up, bar in items]
    ops += [UpdateOne({"_id": t}, {"$setOnInsert": {"ticker": t, "candles": [bar], "n": 1, "start": bar[0],
                                                    "end": bar[0], "upstox_end": ""}}, upsert=True) for t, bar in new]
    added = made = 0
    for i in range(0, len(ops), 500):
        try:
            res = _DB.ohlcv.bulk_write(ops[i:i + 500], ordered=False)
            added, made = added + int(res.modified_count or 0), made + int(res.upserted_count or 0)
        except BulkWriteError as e:
            det = e.details or {}
            added, made = added + int(det.get("nModified") or 0), made + int(det.get("nUpserted") or 0)
            log.warning("Mongo append_daily_bars: part refused (%s)", ((det.get("writeErrors") or [{}])[0] or {}).get("errmsg", ""))
        except Exception as e:                                  # noqa: BLE001
            log.warning("Mongo append_daily_bars failed after %d bar(s): %s", added, e)
            break
    return added, made


def history_ends(ticker: str) -> dict:
    """{end, upstox_end} of one stored history; {} when none or unreadable."""
    if not _CONNECTED or _DB is None:
        return {}
    try:
        return _DB.ohlcv.find_one({"_id": ticker}, {"end": 1, "upstox_end": 1}) or {}
    except Exception as e:                                      # noqa: BLE001
        log.warning("Mongo history_ends failed: %s", e)
        return {}


def load_history_doc(ticker: str, strict: bool = False) -> Optional[dict]:
    """The stored OHLCV doc, or None. `strict` (row S22, a writer about to
    replace the doc): a failed read raises instead of reading as 'no doc', so
    the doc's share-basis stamp is never lost to a transient error."""
    if not _CONNECTED or _DB is None:
        if strict:
            raise RuntimeError("Mongo offline - the stored doc cannot be read")
        return None
    try:
        return _DB.ohlcv.find_one({"_id": ticker})
    except Exception as e:
        log.warning("Mongo load_history_doc failed: %s", e)
        if strict:
            raise
        return None


def save_fii_rows(rows: list) -> int:
    """Upsert NSDL FPI daily rows (Node 3). rows = [(iso_date, buy, sell,
    net)]. Keyed by date so re-fetches overwrite, never duplicate. Returns
    how many were written (0 when Mongo is down — the caller journals)."""
    if not _CONNECTED or _DB is None or not rows:
        return 0
    n = 0
    try:
        for d, buy, sell, net in rows:
            # FII and DII arrive independently. Replacing this document
            # erased an acknowledged DII observation on every NSDL refresh.
            _DB.fii_daily.update_one(
                {"_id": str(d)},
                {"$set": {"date": str(d), "fii_buy": float(buy),
                          "fii_sell": float(sell), "fii_net": float(net),
                          "source": "nsdl_settlement"}},
                upsert=True)
            n += 1
    except Exception as e:
        log.warning("Mongo save_fii_rows failed: %s", e)
    return n


def latest_cash_flow_resources() -> dict:
    """Latest FII and DII observations independently, with their own dates.

    Two projected single-document reads, never a full-history page load.
    A failed leg stays unavailable while the other may still be displayed.
    This is display-only; FII scoring keeps its existing history path.
    """
    out = {"fii": {}, "dii": {}}
    if not _CONNECTED or _DB is None:
        return out
    for kind, source_field in (("fii", "source"), ("dii", "dii_source")):
        try:
            fields = {"_id": 0, "date": 1, source_field: 1,
                      f"{kind}_buy": 1, f"{kind}_sell": 1, f"{kind}_net": 1}
            row = _DB.fii_daily.find_one(
                {"date": {"$exists": True}, f"{kind}_net": {"$type": "number"}},
                fields, sort=[("date", -1)])
            out[kind] = dict(row or {})
        except Exception:
            log.warning("Latest %s cash-flow observation unavailable", kind.upper())
    return out


def load_fii_rows(since_iso: str = "") -> list:
    """FII daily rows from the store, ascending. [] when Mongo is down —
    flows.py treats an empty store as 'no store', never as zero flow."""
    if not _CONNECTED or _DB is None:
        return []
    try:
        q = {"date": {"$gte": since_iso}} if since_iso else {}
        return list(_DB.fii_daily.find(q).sort("date", 1))
    except Exception as e:
        log.warning("Mongo load_fii_rows failed: %s", e)
        return []


def save_index_rows(rows: list) -> int:
    """Upsert index-daily rows (Node 3 index tail). rows = [{'date': iso,
    'nifty_open': ..., ...}] in the committed CSV's column names. Keyed by
    date so re-fetches overwrite, never duplicate."""
    if not _CONNECTED or _DB is None or not rows:
        return 0
    n = 0
    try:
        for r in rows:
            d = str(r.get("date") or "")
            if not d:
                continue
            _DB.index_daily.replace_one(
                {"_id": d}, {**{k: v for k, v in r.items()}, "_id": d,
                             "date": d}, upsert=True)
            n += 1
    except Exception as e:
        log.warning("Mongo save_index_rows failed: %s", e)
    return n


def save_sector_rows(rows: list) -> int:
    """Upsert sector-index daily rows (owner order 2026-09-09 "fix it").
    Keyed by date|sector so a re-fetch overwrites rather than duplicates."""
    if not _CONNECTED or _DB is None or not rows:
        return 0
    n = 0
    try:
        for r in rows:
            d, s = str(r.get("date") or ""), str(r.get("sector") or "")
            if not d or not s:
                continue
            _DB.sector_index.replace_one(
                {"_id": f"{d}|{s}"}, {**r, "_id": f"{d}|{s}"}, upsert=True)
            n += 1
    except Exception as e:
        log.warning("Mongo save_sector_rows failed: %s", e)
    return n


def load_sector_rows(since_iso: str = "") -> list:
    """Stored sector rows, ascending. [] when Mongo is down — the sector
    card then hides rather than showing a stale or invented move."""
    if not _CONNECTED or _DB is None:
        return []
    try:
        q = {"date": {"$gte": since_iso}} if since_iso else {}
        return list(_DB.sector_index.find(q).sort("date", 1))
    except Exception as e:
        log.warning("Mongo load_sector_rows failed: %s", e)
        return []


def save_macro_rows(rows: list) -> int:
    """Upsert macro readings (VALFIX 2026-10-21: 10-year G-sec yield, RBI
    repo, RBI USD/INR; batch 3: FRED + NSE allIndices). Keyed series|date so
    a re-read overwrites its own day and never duplicates.

    Returns the count the store ACKNOWLEDGED (review 2026-10-21): one
    unordered bulk_write of ReplaceOne(upsert) per 500 rows;
    upserted + matched per chunk; a BulkWriteError counts what its details
    say landed; any other failure logs and returns what landed so far — the
    job journals the rows NOT stored instead of reading them as stored."""
    if not _CONNECTED or _DB is None or not rows:
        return 0
    from pymongo import ReplaceOne
    from pymongo.errors import BulkWriteError
    chunk_rows = 500          # the first FRED run upserts ~7k rows: 15 round trips, not 7k

    def _acked(res) -> int:
        # upserted + matched (a ReplaceOne on an existing _id is matched);
        # an unacknowledged write counts 0 — nothing proves it landed
        if res is None or not getattr(res, "acknowledged", True):
            return 0
        try:
            return int(res.upserted_count or 0) + int(res.matched_count or 0)
        except Exception:                                # noqa: BLE001
            return 0

    ops = []
    for r in rows:
        s, d = str(r.get("series") or ""), str(r.get("date") or "")
        if not s or not d:
            continue
        ops.append(ReplaceOne({"_id": f"{s}|{d}"}, {**r, "_id": f"{s}|{d}"}, upsert=True))
    n = 0
    for i in range(0, len(ops), chunk_rows):
        chunk = ops[i:i + chunk_rows]
        try:
            n += _acked(_DB.macro_daily.bulk_write(chunk, ordered=False))
        except BulkWriteError as e:
            det = e.details or {}
            got = int(det.get("nUpserted", 0) or 0) + int(det.get("nMatched", 0) or 0)
            n += got
            log.warning("Mongo save_macro_rows: %d of %d row(s) in a chunk refused (%s)",
                        len(chunk) - got, len(chunk),
                        ((det.get("writeErrors") or [{}])[0] or {}).get("errmsg", ""))
        except Exception as e:                           # noqa: BLE001
            log.warning("Mongo save_macro_rows failed after %d row(s): %s", n, e)
            return n
    return n


def save_resource_feed(key: str, snapshot: dict) -> bool:
    """Acknowledge one bounded public-feed snapshot; never touch the book."""
    if not _CONNECTED or _DB is None:
        return False
    try:
        result = _DB.resource_feeds.replace_one(
            {"_id": key}, {**snapshot, "_id": key}, upsert=True)
        return bool(result.acknowledged)
    except Exception:
        log.warning("Public resource snapshot was not stored: %s", key)
        return False


LAST_RESOURCE_READ_ERROR = ""
LAST_MACRO_RESOURCE_READ_ERROR = ""


def load_resource_feeds() -> dict:
    """Small source catalog only, with at most 40 notices per source."""
    global LAST_RESOURCE_READ_ERROR
    LAST_RESOURCE_READ_ERROR = ""
    if not _CONNECTED or _DB is None:
        LAST_RESOURCE_READ_ERROR = "Resource store is unavailable."
        return {}
    try:
        return {r["_id"]: r for r in _DB.resource_feeds.find({}).limit(40)}
    except Exception:
        LAST_RESOURCE_READ_ERROR = "Resource status could not be read from storage."
        log.warning("Public resource snapshots unavailable")
        return {}


def latest_macro_resources() -> list:
    """Latest observation per series, without loading years of history."""
    global LAST_MACRO_RESOURCE_READ_ERROR
    LAST_MACRO_RESOURCE_READ_ERROR = ""
    if not _CONNECTED or _DB is None:
        LAST_MACRO_RESOURCE_READ_ERROR = "Macro store is unavailable."
        return []
    try:
        return [r["row"] for r in _DB.macro_daily.aggregate([
            {"$sort": {"date": -1}},
            {"$group": {"_id": "$series", "row": {"$first": "$$ROOT"}}},
            {"$limit": 100},
        ], maxTimeMS=3000)]
    except Exception:
        LAST_MACRO_RESOURCE_READ_ERROR = "Macro observations could not be read from storage."
        log.warning("Latest macro resource observations unavailable")
        return []


def load_macro_rows(series: str = None) -> list:
    """Stored macro readings, ascending by date (one series or all). []
    when Mongo is down — the valuation view then says the feed was never
    read, never an invented value."""
    if not _CONNECTED or _DB is None:
        return []
    try:
        q = {"series": series} if series else {}
        return list(_DB.macro_daily.find(q).sort("date", 1))
    except Exception as e:
        log.warning("Mongo load_macro_rows failed: %s", e)
        return []


def load_index_rows(since_iso: str = "") -> list:
    """Stored index-daily rows, ascending. [] when Mongo is down — every
    consumer then behaves exactly as before Node 3 (committed CSV alone)."""
    if not _CONNECTED or _DB is None:
        return []
    try:
        q = {"date": {"$gte": since_iso}} if since_iso else {}
        return list(_DB.index_daily.find(q).sort("date", 1))
    except Exception as e:
        log.warning("Mongo load_index_rows failed: %s", e)
        return []


def save_constituent_snapshot(month: str, name: str, rows: list) -> bool:
    """One dated constituents list (Node 3 forward-PIT record). Keyed by
    (month, list name); a re-run in the same month overwrites its own doc."""
    if not _CONNECTED or _DB is None or not rows:
        return False
    try:
        _DB.index_constituents.replace_one(
            {"_id": f"{month}:{name}"},
            {"_id": f"{month}:{name}", "month": month, "name": name,
             "fetched": datetime.utcnow().isoformat(),
             "rows": rows},
            upsert=True)
        return True
    except Exception as e:
        log.warning("Mongo save_constituent_snapshot failed: %s", e)
        return False


def save_market_info_raw(kind: str, day: str, payload) -> bool:
    """Archive one raw Market-Information payload (owner order 2026-08-24:
    Upstox FII/DII wire). Keyed kind:day so a re-run overwrites its own
    day. The raw copy exists so a mapper shape-miss loses nothing."""
    if not _CONNECTED or _DB is None or payload is None:
        return False
    try:
        _DB.market_info_raw.replace_one(
            {"_id": f"{kind}:{day}"},
            {"_id": f"{kind}:{day}", "kind": kind, "day": day,
             "fetched": datetime.utcnow().isoformat(), "payload": payload},
            upsert=True)
        return True
    except Exception as e:
        log.warning("Mongo save_market_info_raw failed: %s", e)
        return False


def load_market_info_raw(kind: str) -> Optional[dict]:
    """Newest archived market-info payload of one kind ("fii" / "dii").
    None when Mongo is down or nothing stored. Used by
    `market_info_shape` for the /healthz shape probe (audit M-3)."""
    if not _CONNECTED or _DB is None:
        return None
    try:
        return _DB.market_info_raw.find_one({"kind": kind},
                                            sort=[("day", -1)])
    except Exception as e:
        log.warning("Mongo load_market_info_raw failed: %s", e)
        return None


def _shape(v, depth: int = 0):
    """Structure only — key names, types, list lengths — never a value."""
    if depth > 5:
        return "..."
    if isinstance(v, dict):
        return {str(k): _shape(x, depth + 1) for k, x in list(v.items())[:40]}
    if isinstance(v, list):
        return {"list_len": len(v),
                "first": _shape(v[0], depth + 1) if v else None}
    return type(v).__name__


def market_info_shape(kind: str) -> Optional[dict]:
    """AUDIT M-3 (2026-10-02): the Upstox FII/DII mapper has never produced
    a row from the payloads stored in the live database, and a session
    cannot read that database. This exposes the STRUCTURE of the newest
    stored payload — key names, types, list lengths, no numbers — so the
    mapper can be fixed against what Upstox really sends."""
    doc = load_market_info_raw(kind)
    if not doc:
        return None
    return {"day": doc.get("day"), "shape": _shape(doc.get("payload"))}


def save_delivery_days(docs: list) -> int:
    """Upsert whole DAYS of delivery data (owner 2026-11-27: "Data is needed").

    One document per trading day — {_id: "2026-11-26", rows: {SYMBOL: [traded,
    delivered]}} — not one per symbol-day, which for the ~75 days missing since
    August would be ~150,000 documents for the same information. A day holds
    ~2,800 symbols and is comfortably inside Mongo's document limit.

    The committed data/delivery_daily_2019_2026.csv.gz is NEVER rewritten: it
    stays the fixed base and these rows are layered on top at read time, the
    pattern FII and the index tail already use. That keeps the repository the
    same size, which matters because Render clones all of it on every deploy.
    """
    if not _CONNECTED or _DB is None or not docs:
        return 0
    from pymongo import ReplaceOne
    from pymongo.errors import BulkWriteError
    ops = []
    for d in docs:
        day = str(d.get("date") or "")
        if not day or not d.get("rows"):
            continue
        ops.append(ReplaceOne({"_id": day}, {**d, "_id": day}, upsert=True))
    if not ops:
        return 0
    try:
        with bounded("delivery day store"):
            res = _DB.delivery_daily.bulk_write(ops, ordered=False)
        if not getattr(res, "acknowledged", True):
            return 0
        return int(res.upserted_count or 0) + int(res.matched_count or 0)
    except BulkWriteError as e:
        det = e.details or {}
        return int(det.get("nUpserted", 0) or 0) + int(det.get("nMatched", 0) or 0)
    except Exception as e:                                   # noqa: BLE001
        log.warning("Mongo save_delivery_days failed: %s", e)
        return 0


def load_delivery_days(since: str = "") -> list:
    """Stored delivery days after `since` (an ISO date), oldest first."""
    if not _CONNECTED or _DB is None:
        return []
    try:
        where = {"_id": {"$gt": str(since)}} if since else {}
        with bounded("delivery day read"):
            return list(_DB.delivery_daily.find(where).sort("_id", 1))
    except Exception as e:                                   # noqa: BLE001
        log.warning("Mongo load_delivery_days failed: %s", e)
        return []


def latest_delivery_day() -> Optional[str]:
    """The newest stored delivery day, so a refresh resumes from it."""
    if not _CONNECTED or _DB is None:
        return None
    try:
        with bounded("delivery day tail"):
            row = _DB.delivery_daily.find_one(sort=[("_id", -1)],
                                              projection={"_id": 1})
        return str(row["_id"]) if row else None
    except Exception as e:                                   # noqa: BLE001
        log.warning("Mongo latest_delivery_day failed: %s", e)
        return None


def latest_pwoi_day() -> Optional[str]:
    if not _CONNECTED or _DB is None:
        return None
    try:
        with bounded("pwoi tail"):
            row = _DB.pwoi_daily.find_one(sort=[("date", -1)],
                                          projection={"date": 1})
        return str(row["date"]) if row else None
    except Exception as e:                                   # noqa: BLE001
        log.warning("Mongo latest_pwoi_day failed: %s", e)
        return None


def save_pwoi_rows(rows: list) -> int:
    """Upsert PWOI-shaped FII rows from the Upstox market/fii feed. Keyed
    date|client_type so re-fetches overwrite, never duplicate."""
    if not _CONNECTED or _DB is None or not rows:
        return 0
    n = 0
    try:
        for r in rows:
            d, ct = str(r.get("date") or ""), str(r.get("client_type") or "")
            if not d or not ct:
                continue
            result = _DB.pwoi_daily.replace_one(
                {"_id": f"{d}|{ct}"}, {**r, "_id": f"{d}|{ct}"}, upsert=True)
            if result.acknowledged:
                n += 1
    except Exception as e:
        log.warning("Mongo save_pwoi_rows failed: %s", e)
    return n


def load_pwoi_rows() -> list:
    """Stored Upstox-fed PWOI rows, ascending by date. [] when Mongo is
    down — the register then reads the committed panel alone."""
    if not _CONNECTED or _DB is None:
        return []
    try:
        return list(_DB.pwoi_daily.find({}).sort("date", 1))
    except Exception as e:
        log.warning("Mongo load_pwoi_rows failed: %s", e)
        return []


def save_nse_day(feed: str, doc: dict) -> bool:
    """One evening of one NSE file (rows D1, D31, D32, D45), replaced whole."""
    if not _CONNECTED or _DB is None:
        return False
    key = f"{feed}|{doc['day']}"
    try:
        return bool(_DB.nse_daily.replace_one({"_id": key}, {**doc, "_id": key, "feed": feed}, upsert=True).acknowledged)
    except Exception as e:
        log.warning("Mongo save_nse_day failed: %s", e)
        return False


def save_company_facts(symbol: str, doc: dict) -> bool:
    """One company's ownership rows (row D30), replaced whole; True only when the database took them."""
    if not _CONNECTED or _DB is None:
        return False
    try:
        return bool(_DB.company_facts.replace_one({"_id": symbol}, {**doc, "_id": symbol}, upsert=True).acknowledged)
    except Exception as e:
        log.warning("Mongo save_company_facts failed: %s", e)
        return False


def load_company_facts(symbols: list, strict: bool = False) -> dict:
    """{symbol: doc}. {} on a fault, unless `strict`: a job must not take a fault for "nothing stored"."""
    if not _CONNECTED or _DB is None:
        if strict:
            raise RuntimeError("the database is not connected")
        return {}
    try:
        return {d["_id"]: d for d in _DB.company_facts.find({"_id": {"$in": list(symbols)}}, max_time_ms=8000)}
    except Exception as e:
        if strict:
            raise
        log.warning("Mongo load_company_facts failed: %s", e)
        return {}


def count_company_facts(quarter: str) -> tuple:
    """(companies stored, those with this quarter or a later one). Raises on a fault."""
    if not _CONNECTED or _DB is None:
        raise RuntimeError("the database is not connected")
    c = _DB.company_facts
    return c.count_documents({"quarters": {"$exists": True}}, maxTimeMS=5000), c.count_documents({"quarters.quarter": {"$gte": quarter}}, maxTimeMS=5000)


def load_nse_days(feed: str, limit: int, strict: bool = False) -> list:
    """The newest `limit` stored days of one file, newest first. The id is
    "feed|day", so its own index serves the read. [] on a fault, unless `strict`."""
    if not _CONNECTED or _DB is None:
        if strict:
            raise RuntimeError("database_unavailable")
        return []
    try:
        return list(_DB.nse_daily.find({"_id": {"$gte": f"{feed}|", "$lt": f"{feed}}}"}}).sort("_id", -1).limit(int(limit)))
    except Exception as e:
        if strict:
            raise
        log.warning("Mongo load_nse_days failed: %s", e)
        return []


def option_day_tries(limit: int) -> dict:
    """Rows P9, P10: {day: 0 when that day's option levels are whole, else how often its poor file was
    read}, the newest days, without their contents. Raises on a fault."""
    if not _CONNECTED or _DB is None:
        raise RuntimeError("database_unavailable")
    find = _DB.nse_daily.find({"_id": {"$gte": "options|", "$lt": "options}"}}, {"day": 1, "tries": 1}, max_time_ms=8000)
    return {d["day"]: int(d.get("tries") or 0) for d in find.sort("_id", -1).limit(int(limit))}


def option_rows(symbol: str, limit: int) -> list:
    """Rows P9, P10: [(day, the stock's option levels or None, is that day whole?)], newest first,
    without the other stocks' part of each day. Raises on a fault."""
    if not _CONNECTED or _DB is None:
        raise RuntimeError("database_unavailable")
    find = _DB.nse_daily.find({"_id": {"$gte": "options|", "$lt": "options}"}}, {"day": 1, "tries": 1, f"options.{symbol}": 1}, max_time_ms=8000)
    return [(d["day"], (d.get("options") or {}).get(symbol), not d.get("tries")) for d in find.sort("_id", -1).limit(int(limit))]


def save_intraday_day(head: dict, docs: list) -> int:
    """Row D39: one session's 5-minute bars, a document a stock, then the day's own
    (the list, what is missing). -1 when the database did not confirm all of it:
    the day's document goes last, so an unfinished day is asked for again."""
    if not _CONNECTED or _DB is None:
        return -1
    try:
        from pymongo import ReplaceOne
        if docs:
            got = _DB.intraday_bars.bulk_write([ReplaceOne({"_id": d["_id"]}, d, upsert=True) for d in docs], ordered=False)
            if not got.acknowledged or got.matched_count + got.upserted_count != len(docs):
                return -1
        key = f"head|{head['day']}"
        return len(docs) if _DB.intraday_bars.replace_one({"_id": key}, {**head, "_id": key}, upsert=True).acknowledged else -1
    except Exception as e:
        log.warning("Mongo save_intraday_day failed: %s", e)
        return -1


def load_intraday_days(limit: int, strict: bool = False) -> list:
    """The newest `limit` sessions' own documents, newest first."""
    if not _CONNECTED or _DB is None:
        if strict:
            raise RuntimeError("database_unavailable")
        return []
    try:
        return list(_DB.intraday_bars.find({"_id": {"$gte": "head|", "$lt": "head}"}}).sort("_id", -1).limit(int(limit)))
    except Exception as e:
        if strict:
            raise
        log.warning("Mongo load_intraday_days failed: %s", e)
        return []


def count_intraday_days() -> int:
    return _DB.intraday_bars.count_documents({"_id": {"$gte": "head|", "$lt": "head}"}}) if _CONNECTED and _DB is not None else 0


def update_dii_rows(rows: list) -> int:
    """Merge DII cash legs onto the fii_daily docs (keyed by date) — the
    first LIVE DII source since the NSDL DII archive proved OTP-walled."""
    if not _CONNECTED or _DB is None or not rows:
        return 0
    n = 0
    try:
        for r in rows:
            d = str(r.get("date") or "")
            if not d:
                continue
            result = _DB.fii_daily.update_one(
                {"_id": d},
                {"$set": {"date": d, "dii_buy": float(r["dii_buy"]),
                          "dii_sell": float(r["dii_sell"]),
                          "dii_net": float(r["dii_net"]),
                          "dii_source": "upstox_market_dii"}},
                upsert=True)
            if result.acknowledged:
                n += 1
    except Exception as e:
        log.warning("Mongo update_dii_rows failed: %s", e)
    return n


def save_sebi_orders(rows: list) -> int:
    """Upsert SEBI enforcement-order matches (owner order 2026-08-25).
    Keyed ticker|order_id; returns how many were NEW so the journal can
    name fresh orders without re-announcing old ones."""
    if not _CONNECTED or _DB is None or not rows:
        return 0
    new = 0
    try:
        for r in rows:
            key = f"{r.get('ticker')}|{r.get('order_id')}"
            res = _DB.sebi_orders.replace_one(
                {"_id": key}, {**r, "_id": key}, upsert=True)
            if res.upserted_id is not None:
                new += 1
    except Exception as e:
        log.warning("Mongo save_sebi_orders failed: %s", e)
    return new


# Owner order 2026-10-21 (the BLSE split): corporate-action rows for HELD
# names, fetched daily from NSE's API by the 08:50 job and read by the
# engine's ex-date adjuster through trading.corporate_actions.set_store_reader.
def save_corporate_actions(rows: list) -> int:
    """Upsert raw NSE CA rows keyed symbol|ex_date|subject. Returns how many
    were NEW so the journal names fresh actions only."""
    if not _CONNECTED or _DB is None or not rows:
        return 0
    new = 0
    try:
        for r in rows:
            sym = str(r.get("symbol") or "").strip().upper()
            ex = str(r.get("exDate") or r.get("ex_date") or "").strip()
            subj = str(r.get("subject") or "").strip()
            if not sym or not ex or not subj:
                continue
            key = f"{sym}|{ex}|{subj[:80].lower()}"
            doc = {**r, "_id": key, "symbol": sym}
            res = _DB.corporate_actions.replace_one({"_id": key}, doc, upsert=True)
            if res.upserted_id is not None:
                new += 1
    except Exception as e:
        log.warning("Mongo save_corporate_actions failed: %s", e)
    return new


def save_ca_window(snapshot: dict) -> bool:
    """Row S7: NSE's corporate-action list for every equity, as ONE document
    replaced whole (never merged into `corporate_actions`: a row NSE moves to
    another date must not stay). True only when the database confirms it."""
    if not _CONNECTED or _DB is None:
        return False
    try:
        return _DB.settings.replace_one({"_id": "ca_window"}, {**snapshot, "_id": "ca_window"},
                                        upsert=True).acknowledged is True
    except Exception as e:
        log.warning("Mongo save_ca_window failed: %s", e)
        return False


def load_ca_window():
    """The stored list, or None (none stored, or the database is down)."""
    if not _CONNECTED or _DB is None:
        return None
    try:
        doc = _DB.settings.find_one({"_id": "ca_window"})
    except Exception as e:
        log.warning("Mongo load_ca_window failed: %s", e)
        return None
    if doc:
        doc.pop("_id", None)
    return doc or None


def save_share_log(snapshot: dict) -> bool:
    """Row S29: the market's splits and bonuses of the last two years, as one
    document replaced whole. True only when the database confirms it."""
    if not _CONNECTED or _DB is None:
        return False
    try:
        return _DB.settings.replace_one({"_id": "share_log"}, {**snapshot, "_id": "share_log"},
                                        upsert=True).acknowledged is True
    except Exception as e:
        log.warning("Mongo save_share_log failed: %s", e)
        return False


def load_share_log():
    if not _CONNECTED or _DB is None:
        return None
    try:
        doc = _DB.settings.find_one({"_id": "share_log"})
    except Exception as e:
        log.warning("Mongo load_share_log failed: %s", e)
        return None
    if doc:
        doc.pop("_id", None)
    return doc or None


def load_corporate_actions(symbols=None) -> list:
    """Stored raw CA rows for the symbols (all when None). [] when Mongo is
    down — the reader then falls back to the committed file."""
    if not _CONNECTED or _DB is None:
        return []
    try:
        q = {}
        if symbols:
            q = {"symbol": {"$in": [str(s).strip().upper() for s in symbols]}}
        return list(_DB.corporate_actions.find(q).limit(5000))
    except Exception as e:
        log.warning("Mongo load_corporate_actions failed: %s", e)
        return []


def load_sebi_orders(ticker: str = "") -> list:
    """Stored SEBI order matches, newest first. [] when Mongo is down."""
    if not _CONNECTED or _DB is None:
        return []
    try:
        q = {"ticker": ticker} if ticker else {}
        return list(_DB.sebi_orders.find(q).sort("date", -1).limit(200))
    except Exception as e:
        log.warning("Mongo load_sebi_orders failed: %s", e)
        return []


def save_fundamentals_rows(rows: list) -> int:
    """Upsert fundamentals rows (Node 3 monthly refresh). rows =
    [{'symbol','field','as_of','value'}] — the committed CSV's own schema.
    Keyed by symbol|field|as_of so a re-fetch updates in place.

    Row D17: each figure is stored with its currency, source and the day it was
    fetched, and one that changes keeps the earlier values (the newest five) in
    `was`, each with the days it was read. An unchanged figure keeps its history.

    NEW-01 (2026-11-27): this used to send ONE replace_one per row in a plain
    loop, with no batching and no bound, after the fetch's own time budget had
    already expired. A first-of-the-month run fetches ~929 symbols at ~60 rows
    each = ~55,700 separate round trips to the cluster, with the weekly
    universe rebuild and the OHLCV pull queued behind it. It now mirrors
    save_macro_rows in this same file — unordered bulk_write of
    UpdateOne(upsert) in chunks of 500, 112 round trips for the same rows —
    and, like that helper, returns only what the store ACKNOWLEDGED, so the
    journal can no longer report refused writes as stored.
    """
    if not _CONNECTED or _DB is None or not rows:
        return 0
    from pymongo import UpdateOne
    from pymongo.errors import BulkWriteError
    chunk_rows = 500

    def _acked(res) -> int:
        if res is None or not getattr(res, "acknowledged", True):
            return 0
        try:
            return int(res.upserted_count or 0) + int(res.matched_count or 0)
        except Exception:                                # noqa: BLE001
            return 0

    ops = []
    for r in rows:
        sym, field, as_of = (str(r.get("symbol") or ""), str(r.get("field") or ""),
                             str(r.get("as_of") or ""))
        if not sym or not field or not as_of:
            continue
        key = f"{sym}|{field}|{as_of}"
        changed = {"$and": [{"$isNumber": "$value"}, {"$ne": ["$value", {"$literal": r.get("value")}]}]}
        earlier = {"value": "$value", "currency": {"$ifNull": ["$currency", ""]}, "fetched": {"$ifNull": ["$fetched", ""]}, "until": {"$literal": str(r.get("fetched") or "")}}
        kept = {"$ifNull": ["$was", []]}
        ops.append(UpdateOne({"_id": key}, [{"$set": {**{k: {"$literal": v} for k, v in r.items() if k not in ("_id", "was")},
                                                      "was": {"$cond": [changed, {"$slice": [{"$concatArrays": [kept, [earlier]]}, -5]}, kept]}}}], upsert=True))
    n = 0
    for i in range(0, len(ops), chunk_rows):
        chunk = ops[i:i + chunk_rows]
        try:
            n += _acked(_DB.fundamentals.bulk_write(chunk, ordered=False))
        except BulkWriteError as e:
            det = e.details or {}
            got = int(det.get("nUpserted", 0) or 0) + int(det.get("nMatched", 0) or 0)
            n += got
            log.warning("Mongo save_fundamentals_rows: %d of %d row(s) in a chunk "
                        "refused (%s)", len(chunk) - got, len(chunk),
                        ((det.get("writeErrors") or [{}])[0] or {}).get("errmsg", ""))
        except Exception as e:                           # noqa: BLE001
            log.warning("Mongo save_fundamentals_rows failed after %d row(s): %s", n, e)
            return n
    return n


def load_fundamentals_rows() -> list:
    """All stored fundamentals rows. [] when Mongo is down — register_v4
    then reads the committed CSV alone, the pre-Node-3 world."""
    if not _CONNECTED or _DB is None:
        return []
    try:
        return list(_DB.fundamentals.find({}, {"_id": 0, "symbol": 1, "field": 1, "as_of": 1, "value": 1}))        # what the readers use, no more in memory
    except Exception as e:
        log.warning("Mongo load_fundamentals_rows failed: %s", e)
        return []


def load_figures(symbol: str) -> list:
    """Row D17: one company's stored figures with currency, source, fetch day and earlier values. [] on a fault."""
    if not _CONNECTED or _DB is None:
        return []
    try:
        return list(_DB.fundamentals.find({"_id": {"$gte": f"{symbol}|", "$lt": f"{symbol}}}"}}, max_time_ms=5000))
    except Exception as e:
        log.warning("Mongo load_figures failed: %s", e)
        return []


def history_tails(rows: int):
    """Stream every stored ticker's LAST `rows` candles (F3 breadth fix).

    One find() with a $slice projection — the server trims each doc's
    candles array to its tail, so ~2,700 names' worth of 200-close windows
    arrive in a single streamed query instead of 2,700 full-history loads
    (each full doc is ~12y of rows; the tail is ~7% of it). Yields raw docs
    {ticker, end, candles}; trading/breadth.py does the reduction. Empty
    iterator when Mongo is down — the caller treats that as "no reading",
    never as breadth of zero.
    """
    if not _CONNECTED or _DB is None:
        return
    try:
        cur = _DB.ohlcv.find(
            {}, {"ticker": 1, "end": 1, "upstox_end": 1, "candles": {"$slice": -int(rows)}})
        for doc in cur:
            yield doc
    except Exception as e:
        log.warning("Mongo history_tails failed: %s", e)
        return


def history_docs(tickers, rows: int = 0, strict: bool = False) -> dict:
    """{ticker: doc} for the NAMED tickers, in ONE query.

    Added 2026-09-11 for the scan's store-first read (owner: "why system
    still stucking at 49"). `history_tails` streams EVERY stored name, which
    is right for breadth but wrong here — the scan wants a named subset.
    One find() with an $in filter and, when `rows` is set, a $slice
    projection so the server trims each candles array to its tail.

    Mongo down or query failure returns {} — the caller then falls back to
    the network, exactly as it behaved before the store was consulted.
    """
    if not _CONNECTED or _DB is None:
        if strict:
            raise RuntimeError("database_unavailable")
        return {}
    names = [str(t) for t in (tickers or []) if t]
    if not names:
        return {}
    proj = {"ticker": 1, "end": 1, "start": 1, "candles": 1, "basis": 1, "upstox_end": 1}
    if rows and int(rows) > 0:
        proj["candles"] = {"$slice": -int(rows)}
    out: dict = {}
    try:
        # AUDIT M-9 (2026-10-02): filter on `_id`, which Mongo always
        # indexes, not on the unindexed `ticker` field (a collection scan).
        # Every writer stores _id == ticker (history_store builds the doc).
        with bounded('scan history read'):
            docs = list(_DB.ohlcv.find({"_id": {"$in": names}}, proj))
        for doc in docs:
            t = doc.get("ticker") or doc.get("_id")
            if t:
                out[t] = doc
    except Exception as e:
        if strict:                                         # a refused read is not an empty store
            raise
        log.warning("Mongo history_docs failed: %s", e)
        return {}
    return out


def list_history_meta() -> list:
    """Lightweight index of what's stored: ticker, n, start, end (no candles)."""
    if not _CONNECTED or _DB is None:
        return []
    try:
        cur = _DB.ohlcv.find({}, {"candles": 0}).sort("_id", 1)
        return list(cur)
    except Exception as e:
        log.warning("Mongo list_history_meta failed: %s", e)
        return []


# ---------- decision-journal archive (append-only) ----------
# One exception (owner, 25 Dec 2026, "keep 90 days"): web/journal_files.py moves
# scan refusals older than 90 days into a checked file.

def archive_journal(entries: list) -> bool:
    """Append journal entries leaving the in-RAM cap to a durable, unbounded
    collection. The FULL audit trail lives here; RAM keeps only the recent
    tail — this is what stops the always-on process creeping past 512 MB."""
    if not entries:
        return True
    if not _CONNECTED or _DB is None:
        return False
    try:
        from .journal_storage import append
        with bounded('journal archive append'):
            return append(_DB.journal_archive, entries)
    except Exception as e:
        log.warning("Mongo archive_journal failed: %s", e)
        return False


def list_journal_archive(limit: int = 20000,
                         include_pre_mars: bool = False) -> list:
    """Archived journal lines, OLDEST first, newest `limit` of them. Read by
    the /reports decision-journal CSV (audit M-5, 2026-10-02 — it had no
    caller, so lines that left the in-RAM cap could not be downloaded).
    Lines archived as pre-MARS (before 2026-09-15) are left out unless
    asked for."""
    if not _CONNECTED or _DB is None:
        return []
    try:
        return list(iter_journal_archive(limit, include_pre_mars))
    except Exception as e:
        log.warning("Mongo list_journal_archive failed: %s", e)
        return []


def iter_journal_archive(limit: int = 20000, include_pre_mars: bool = False):
    if not _CONNECTED or _DB is None:
        raise RuntimeError('journal_archive_unavailable')
    from .journal_storage import iter_latest
    yield from iter_latest(_DB.journal_archive, _not_pre_mars(include_pre_mars), limit)


def count_pre_mars(collection: str) -> int:
    """How many archived rows carry the pre-MARS flag in `trades` or
    `journal_archive`. -1 when Mongo is down or the count fails — the
    migration reads this back BEFORE trimming anything, and -1 must never
    look like "zero rows landed"."""
    if not _CONNECTED or _DB is None:
        return -1
    try:
        return int(_DB[collection].count_documents({PRE_MARS_FLAG: True},
                                                   maxTimeMS=4000))
    except Exception as e:
        log.warning("Mongo count_pre_mars(%s) failed: %s", collection, e)
        return -1


# ---------- settings overrides ----------

def save_settings(overrides: dict[str, Any], doc_id: str = "default") -> bool:
    """MERGE the given keys into the settings doc — never replace it.

    REVIEW FIX (PR #68): this was replace_one, so any PARTIAL writer
    wiped every other stored override — the dashboard's mode quick-switch
    saves only {"mode": ...} and was silently deleting the owner's custom
    universe (and every other override) from Mongo; the in-memory values
    survived until the next restart, then bootstrap restored defaults over
    the owner's choices. Latent for every override since the beginning —
    the custom-universe list just made it visible. $set merges instead.
    """
    # Row S44: returns whether the database acknowledged the write (False
    # offline or on a refusal). A True is not a read-back - a screen that
    # says "saved" reads the value back (settings_routes._settings_stored).
    if not _CONNECTED or _DB is None:
        return False
    try:
        r = _DB.settings.update_one(
            {"_id": doc_id},
            {"$set": dict(overrides)},
            upsert=True,
        )
        return bool(getattr(r, "acknowledged", True))
    except Exception as e:
        log.warning("Mongo save_settings failed: %s", e)
        return False


def unset_settings_keys(keys: list, doc_id: str = "default") -> None:
    """Remove specific keys from a settings doc ($unset). save_settings is
    a $set merge by design (PR #68) and cannot delete — migrations that
    retire a stored override need this."""
    if not _CONNECTED or _DB is None or not keys:
        return
    try:
        _DB.settings.update_one(
            {"_id": doc_id},
            {"$unset": {str(k): "" for k in keys}},
        )
    except Exception as e:
        log.warning("Mongo unset_settings_keys failed: %s", e)


def load_settings_strict(doc_id: str = "default") -> dict:
    """Like load_settings, but a failed read RAISES instead of looking like an
    empty document - for one-time steps where "absent" must mean absent
    (owner book true-up 2026-12-01: a failed read must never pick a second
    "worst half")."""
    if not _CONNECTED or _DB is None:
        raise RuntimeError("settings_unavailable")
    try:
        with bounded("settings read"):
            doc = _DB.settings.find_one({"_id": doc_id})
    except Exception as exc:
        note_link_failure(exc, "settings read")
        raise
    doc = dict(doc or {})
    doc.pop("_id", None)
    return doc


def load_settings_to_change(doc_id: str = "default") -> dict:
    """The document a change is built on. A failed read raises instead of looking empty: what
    is written next would replace everything the owner has stored (review 24 Dec 2026:
    branches, inputs, targets, the phone's topic)."""
    return load_settings_strict(doc_id=doc_id) if mongo_expected() else load_settings(doc_id=doc_id)


def load_settings(doc_id: str = "default") -> dict:
    if not _CONNECTED or _DB is None:
        return {}
    try:
        doc = _DB.settings.find_one({"_id": doc_id})
        if doc:
            doc.pop("_id", None)
            return doc
    except Exception as e:
        log.warning("Mongo load_settings failed: %s", e)
    return {}


def load_sector_identity():
    """None = no saved snapshot; read errors are not an empty successful feed."""
    if not _CONNECTED or _DB is None:
        raise RuntimeError('sector_identity_store_unavailable')
    doc = _DB.settings.find_one({'_id': 'sector_identity'})
    if doc is not None:
        doc.pop('_id', None)
        if doc.get('schema') != 1 or not isinstance(doc.get('sources'), dict):
            raise ValueError('sector_identity_store_invalid')
    return doc


_SECTOR_IDENTITY_WRITE = {'status': 'not_attempted', 'at': None, 'reason': None,
                          'error_type': None, 'code': None}


def sector_identity_write_status() -> dict:
    """Process-local acknowledgement; safe codes only, never raw server text."""
    return dict(_SECTOR_IDENTITY_WRITE)


def save_sector_identity(snapshot) -> bool:
    global _SECTOR_IDENTITY_WRITE
    from datetime import timezone
    diagnostic = {'status': 'failed', 'at': datetime.now(timezone.utc).isoformat(),
                  'reason': 'store_unavailable', 'error_type': None, 'code': None}
    if not _CONNECTED or _DB is None:
        _SECTOR_IDENTITY_WRITE = diagnostic
        return False
    try:
        result = _DB.settings.replace_one({'_id': 'sector_identity'},
            {**snapshot, '_id': 'sector_identity'}, upsert=True)
        acknowledged = result.acknowledged is True
        diagnostic.update(status='acknowledged' if acknowledged else 'failed',
                          reason=None if acknowledged else 'write_unacknowledged')
        _SECTOR_IDENTITY_WRITE = diagnostic
        return acknowledged
    except Exception as exc:
        code = getattr(exc, 'code', None)
        code = code if isinstance(code, int) else None
        reason = 'store_write_failed'
        if code == 8000 and 'over your space quota' in str(exc).lower():
            reason = 'store_quota_exceeded'
        elif code == 13:
            reason = 'store_permission_denied'
        diagnostic.update(reason=reason, error_type=type(exc).__name__, code=code)
        _SECTOR_IDENTITY_WRITE = diagnostic
        log.warning('Sector identity write failed: %s code=%s reason=%s',
                    diagnostic['error_type'], code, reason)
        return False


# ---------- upstox token persistence ----------

#: The reason the LAST token save did not land, or None. Read by the OAuth
#: callback so a failed save is journaled and shown on the dashboard instead
#: of surfacing days later as "token EXPIRED" (owner 2026-09-24: "still red").
LAST_TOKEN_SAVE_ERROR: Optional[str] = None


def save_upstox_token(token_doc: dict, doc_id: str = "default") -> bool:
    """Persist Upstox access token + user metadata to Mongo so it survives
    Render restarts. Token still expires at 03:30 IST Upstox-side.

    Returns True only when the write landed. 2026-09-24: this used to return
    nothing and log a warning on failure, so the callback could not know the
    engine would re-read YESTERDAY's token a line later — the owner saw a
    green "Upstox: <name>" pill beside a red "token EXPIRED" bar after every
    successful login. The failure is now a value the caller must handle.
    """
    global LAST_TOKEN_SAVE_ERROR
    if not _CONNECTED or _DB is None:
        LAST_TOKEN_SAVE_ERROR = "mongo_disconnected"
        return False
    try:
        _DB.upstox_token.replace_one(
            {"_id": doc_id},
            {**token_doc, "_id": doc_id},
            upsert=True,
        )
        LAST_TOKEN_SAVE_ERROR = None
        return True
    except Exception as e:
        LAST_TOKEN_SAVE_ERROR = f"{type(e).__name__}: {str(e)[:160]}"
        log.warning("Mongo save_upstox_token failed: %s", e)
        return False


def load_upstox_token(doc_id: str = "default") -> Optional[dict]:
    if not _CONNECTED or _DB is None:
        return None
    try:
        doc = _DB.upstox_token.find_one({"_id": doc_id})
        if doc:
            doc.pop("_id", None)
            return doc
    except Exception as e:
        log.warning("Mongo load_upstox_token failed: %s", e)
    return None


def clear_upstox_token(doc_id: str = "default") -> None:
    if not _CONNECTED or _DB is None:
        return
    try:
        _DB.upstox_token.delete_one({"_id": doc_id})
    except Exception as e:
        log.warning("Mongo clear_upstox_token failed: %s", e)


# ---------- watchlist captures (owner item 28, 2026-10-12) ----------
#
# One document per capture of the day's scan watchlist, keyed by its IST
# minute (`_id` == `ts_key`, e.g. "2026-10-12T0935"). BOUNDED: the collection
# keeps the newest WATCHLIST_SNAPSHOT_KEEP documents and each document holds
# at most watchlist_capture.MAX_ROWS rows (300), so the collection can never
# exceed ~120 x ~60 KB = ~7 MB on the 512 MB free cluster. The trim runs only
# AFTER a successful insert — a refused write must not delete history.

WATCHLIST_SNAPSHOT_KEEP = 120


def save_watchlist_snapshot(doc: dict) -> bool:
    """Upsert one watchlist capture (keyed by its `ts_key`) and trim the
    collection to the newest WATCHLIST_SNAPSHOT_KEEP. True only when the
    write landed; never raises (the caller is the end of the 09:20 rotation
    and must not die for a report)."""
    if not _CONNECTED or _DB is None:
        return False
    key = str((doc or {}).get("ts_key") or "")
    if not key:
        return False
    try:
        _DB.watchlist_snapshots.replace_one(
            {"_id": key}, {**doc, "_id": key}, upsert=True)
    except Exception as e:
        log.warning("Mongo save_watchlist_snapshot failed: %s", e)
        return False
    # Retention: only after the insert landed, only the oldest beyond the cap.
    try:
        cur = (_DB.watchlist_snapshots.find({}, {"_id": 1})
               .sort("_id", -1).skip(WATCHLIST_SNAPSHOT_KEEP))
        old = [d["_id"] for d in cur]
        if old:
            _DB.watchlist_snapshots.delete_many({"_id": {"$in": old}})
    except Exception as e:
        log.warning("Mongo watchlist_snapshots trim failed: %s", e)
    return True


# Rows A20 / A21: the readings of every scanned stock, one compressed document per pass
SCAN_READINGS_DAYS = 500


def save_scan_readings(doc: dict) -> bool:
    """Upsert one pass and drop those older than SCAN_READINGS_DAYS. Never raises."""
    if not _CONNECTED or _DB is None:
        return False
    try:
        with bounded('scan readings'):
            _DB.scan_readings.replace_one({"_id": doc["_id"]}, doc, upsert=True)
            _DB.scan_readings.delete_many({"_id": {"$lt": (datetime.fromisoformat(doc["day"]) - timedelta(days=SCAN_READINGS_DAYS)).date().isoformat()}})
        return True
    except Exception as e:
        log.warning("Mongo save_scan_readings failed: %s", e)
        return False


def load_scan_readings(segment: str, since: str):
    """The stored passes of one segment from `since` on, oldest first, one at a time.
    Raises when a configured database cannot be read: half an answer would be judged."""
    if not _CONNECTED or _DB is None:
        if mongo_expected():
            raise RuntimeError("scan readings: no database")
        return
    yield from _DB.scan_readings.find({"_id": {"$gte": since}, "segment": segment}).sort("_id", 1).batch_size(10)


def buy_records(trade_ids: list) -> dict:
    """{trade id: the buy's score, its parts, volume readings, fill and price day} of trades whose record
    was moved out of the book (state._archive_trade_overflow). Raises as above."""
    if not trade_ids:
        return {}
    if not _CONNECTED or _DB is None:
        raise RuntimeError("buy records: no database")
    gates = {f"entry.gates.{g}.value": 1 for g in ("score", "volume", "volume_spike")}
    _DB.trade_evidence.create_index("trade_id")
    rows = _DB.trade_evidence.find({"trade_id": {"$in": list(trade_ids)}}, {"_id": 0, "trade_id": 1, "entry.components": 1, **gates,
                                                                                         **{f"entry.fill.{k}": 1 for k in ("price", "stop", "target")}, "entry.bar.interval": 1, "entry.bar.last_bar": 1})
    return {r["trade_id"]: r["entry"] for r in rows if r.get("entry")}


def list_watchlist_snapshots(limit: int = 60, fields=None) -> list:
    """Newest first, `_id` stripped. `fields` = the keys to return (a
    projection), None = whole documents. Rows are small when the caller
    asks for the summary keys only — the /reports card does."""
    if not _CONNECTED or _DB is None:
        return []
    proj = {"_id": 0}
    if fields:
        proj.update({str(f): 1 for f in fields})
    try:
        cur = _DB.watchlist_snapshots.find({}, proj).sort("_id", -1)
        if limit and limit > 0:
            cur = cur.limit(int(limit))
        out = []
        for d in cur:
            d = dict(d)
            d.pop("_id", None)      # the projection drops it; belt and braces
            out.append(d)
        return out
    except Exception as e:
        log.warning("Mongo list_watchlist_snapshots failed: %s", e)
        return []


def load_watchlist_snapshot(ts_key: str) -> Optional[dict]:
    """One capture by its key, `_id` stripped; None when absent or Mongo is
    down (the caller then falls back to the CSV on disk, or says so)."""
    if not _CONNECTED or _DB is None or not ts_key:
        return None
    try:
        doc = _DB.watchlist_snapshots.find_one({"_id": str(ts_key)})
        if doc:
            doc.pop("_id", None)
            return dict(doc)
    except Exception as e:
        log.warning("Mongo load_watchlist_snapshot failed: %s", e)
    return None


# SEQ-03: append-only decision evidence, separate from the numerical ledger.
def archive_trade_evidence(evidence: dict) -> bool:
    if not _CONNECTED or _DB is None:
        return False
    key = (evidence.get("exit") or {}).get("id")
    if not key:
        return False
    try:
        # OWNER ORDER 2026-12-02 (table row S33 / goal R02): called from the
        # book save while the book lock is held - same 20 s bound as the
        # portfolio write; on a timeout the evidence stays in RAM for the
        # next save.
        with bounded("trade evidence archive"):
            result = _DB.trade_evidence.update_one({"_id": key},
                {"$setOnInsert": dict(evidence)}, upsert=True)
        return bool(result.acknowledged)
    except Exception as exc:
        log.warning("Trade evidence archive failed: %s", type(exc).__name__)
        return False


#: the two copies that make a stored record heavy: the price bars of the buy, the settings manifest of the sale
HEAVY_RECORD_PARTS = {"validation": 0, "exit.validation_run": 0}
HEAVY_RECORD_PARTS_OF_A_TRADE = {"trade_evidence." + k: 0 for k in HEAVY_RECORD_PARTS}


def read_trade_records(exit_ids) -> dict:
    """Row S55: the stored records of closed trades by the id of their sale, in one read, without
    the two heavy copies (the price bars of the buy, the settings manifest of the sale). STRICT:
    it raises when the database cannot answer; a missing id is simply absent from the answer."""
    ids = [i for i in dict.fromkeys(exit_ids or ()) if i]
    if not ids:
        return {}
    if not _CONNECTED or _DB is None:
        raise RuntimeError("database not connected")
    with bounded("trade records for the download"):
        rows = _DB.trade_evidence.find({"_id": {"$in": ids}}, HEAVY_RECORD_PARTS)
        return {r["_id"]: {k: v for k, v in r.items() if k != "_id"} for r in rows}


def read_trade_evidence(trade_id: str) -> list:
    if not _CONNECTED or _DB is None:
        return []
    try:
        return list(_DB.trade_evidence.find({"trade_id": trade_id}, {"_id": 0}).limit(100))
    except Exception as exc:
        log.warning("Trade evidence read failed: %s", type(exc).__name__)
        return []


def read_decision(decision_id: str) -> dict | None:
    if not _CONNECTED or _DB is None:
        return None
    try:
        from .journal_storage import decoded
        row = _DB.journal_archive.find_one({"decision_id": decision_id}, sort=[("ts", -1)])
        row = decoded(row) if row else None
        return row.get("evidence") if row else None
    except Exception as exc:
        log.warning("Decision evidence read failed: %s", type(exc).__name__)
        return None


def read_trade_amendments(trade_id: str) -> list:
    if not _CONNECTED or _DB is None:
        return []
    try:
        from .journal_storage import decoded
        rows = (decoded(r) for r in _DB.journal_archive.find({"trade_id": trade_id, "action": "TRADE_AMENDMENT"}).sort("ts", -1).limit(200))
        return [r["evidence"] for r in rows if r.get("evidence")]
    except Exception as exc:
        log.warning("Trade amendment read failed: %s", type(exc).__name__)
        return []



def read_archived_trade_evidence(trade_id: str) -> list:
    if not _CONNECTED or _DB is None:
        return []
    try:
        rows = _DB.trades.find({"trade_evidence.trade_id": trade_id}, {"trade_evidence": 1, "_id": 0}).limit(100)
        return [r["trade_evidence"] for r in rows if r.get("trade_evidence")]
    except Exception as exc:
        log.warning("Archived trade evidence read failed: %s", type(exc).__name__)
        return []


def search_decision_archive(ticker: str = "", mode: str = "", limit: int = 500) -> list:
    """Filter in storage so unrelated recent symbols cannot hide a requested one."""
    if not _CONNECTED or _DB is None:
        return []
    from .journal_storage import decoded, decision_query
    query = decision_query(ticker, mode)
    try:
        return [decoded(r) for r in _DB.journal_archive.find(query).sort("ts", -1).limit(min(max(limit, 1), 500))]
    except Exception as exc:
        log.warning("Decision archive search failed: %s", type(exc).__name__)
        return []


def cost_comparison_archive(limit: int = 5000) -> dict:
    """Bounded read with coverage evidence; an outage is never an empty success."""
    if not _CONNECTED or _DB is None:
        return {"rows": [], "archive_status": "unavailable", "archive_total": None, "archive_loaded": 0}
    try:
        total = int(_DB.trades.count_documents({}, maxTimeMS=2000))
        # Keep large historical gate snapshots out of this 512 MiB service read.
        projection = {field: 1 for field in (
            "ticker", "qty", "entry_date", "exit_date", "entry_price", "exit_price",
            "gross_pnl", "costs", "net_pnl", "mode", "sector", "reason", "ca_applied",
            "cost_evidence", "trade_evidence.trade_id", "trade_evidence.entry.fill.qty",
            "trade_evidence.amendments.reason")}
        projection["_id"] = 0
        rows = list(_DB.trades.find({}, projection).sort("exit_date", -1).limit(limit).max_time_ms(3000))
        return {"rows": rows, "archive_status": "complete" if len(rows)==total else "partial",
                "archive_total": total, "archive_loaded": len(rows), "archive_limit": limit}
    except Exception as exc:
        log.warning("Fee comparison archive unavailable: %s", type(exc).__name__)
        return {"rows": [], "archive_status": "unavailable", "archive_total": None, "archive_loaded": 0}
