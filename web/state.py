"""Shared in-process trading state. Single Portfolio + Engine for the app.

Persistence: if MONGO_URL env var is set, settings overrides + closed trades
are mirrored to MongoDB Atlas. JSON-on-disk remains the source-of-truth for
the in-progress Portfolio so the app keeps working when Mongo is down.
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from dataclasses import fields
from datetime import datetime
from typing import Optional

from trading.config import Config
from trading.engine import TradingEngine
from trading.paper import ClosedTrade, PaperPosition, Portfolio

from . import db
from . import push_ntfy as _push_ntfy  # noqa: F401  (registers the journal-trim hook, row S5)


log = logging.getLogger(__name__)

_LOCK = threading.Lock()
_CFG: Optional[Config] = None
_PORTFOLIO: Optional[Portfolio] = None
_ENGINE: Optional[TradingEngine] = None
# Monkey-patched flag so trading/paper.py stays pure; web/state.py wraps save()
_PORTFOLIO_SAVE_PATCHED = False
#: Row S44 review 2 (22 Dec): True while the scan list IN USE is known to be
#: ahead of the stored one - a Settings edit or a weekly rebuild whose write
#: the database did not take. Only then does a Settings save whose box came
#: back unchanged write the list (so "saved" covers it). Never set at start-up:
#: a boot that could not read the stored settings runs on the code default
#: list, and writing THAT over the stored weekly list would shrink the scan
#: after the next restart.
UNIVERSE_UNSAVED: dict = {"on": False}
#: Review 3: "put the list in use + store it + set the mark" is ONE step, for
#: the weekly rebuild and for a Settings save alike - without it a save and a
#: rebuild at the same moment could leave the older list stored, unmarked.
UNIVERSE_LOCK = threading.Lock()


def _hydrate_portfolio_from_mongo(p: Portfolio, doc: dict) -> None:
    """Replace JSON-loaded portfolio fields from a Mongo doc."""
    p.cash = float(doc.get("cash", p.cash))
    p.positions = {
        k: PaperPosition.from_dict(v) for k, v in (doc.get("positions") or {}).items()
    }
    p.trades = [ClosedTrade.from_dict(t) for t in (doc.get("trades") or [])]
    p.equity_history = list(doc.get("equity_history", []))
    p.last_scan = doc.get("last_scan")
    p.last_scan_live = doc.get("last_scan_live")
    p.last_scan_picks = list(doc.get("last_scan_picks", []))
    p.last_scan_skipped = list(doc.get("last_scan_skipped", []))
    p.intraday_data_status = dict(doc.get("intraday_data_status", {}) or {})
    p.cost_dp_days = dict(doc.get("cost_dp_days", {}) or {})
    p.closed_history_policy = dict(doc.get("closed_history_policy", {}) or {})
    p.book_true_up = dict(doc.get("book_true_up", {}) or {})
    from trading.history_retention import retain
    try:
        p.trades = retain(p.trades, p.closed_history_policy)
    except ValueError:
        log.error('Invalid closed-history policy; financial book retained for review')

    p.validation_state = dict(doc.get("validation_state", {}) or {})
    p.validation_pending = dict(doc.get("validation_pending", {}) or {})
    p.last_scan_opened = list(doc.get("last_scan_opened", []))
    p.scan_matrix = dict(doc.get("scan_matrix", {}))
    p.momentum_shortlist = dict(doc.get("momentum_shortlist", {}) or {})
    p.rotation_report = dict(doc.get("rotation_report", {}) or {})
    p.strategy_batch = dict(doc.get("strategy_batch", {}) or {})
    p.last_regime = doc.get("last_regime")
    p.last_ifr_fire_date = doc.get("last_ifr_fire_date")
    p.last_ifr_ratio_fire_date = doc.get("last_ifr_ratio_fire_date")
    p.regime_history = list(doc.get("regime_history", []))
    p.scan_history = list(doc.get("scan_history", []))
    p.decision_journal = list(doc.get("decision_journal", []))
    p.virtual_book = dict(doc.get("virtual_book", {}))
    p.pending_orders = list(doc.get("pending_orders", []))
    p.filings = list(doc.get("filings", []))
    # Daily kill-switch state — Mongo is the persistence that actually
    # survives a Render restart (/tmp JSON is wiped), so these MUST ride
    # in the mirror doc or the risk-day fix silently dies on redeploy.
    p.risk_day = doc.get("risk_day")
    p.risk_day_equity = float(doc.get("risk_day_equity", 0.0) or 0.0)
    p.risk_day_killed = bool(doc.get("risk_day_killed", False))
    # Legacy mirror docs predate capital_base. Owner order 2026-08-30
    # ("remove the 25 Lacs thing from the entire history"): the fallback is
    # the LIVE capital, so a pre-capital_base doc can no longer resurrect a
    # superseded book size on a restart.
    #
    # FIXED 2026-09-10: this was HARDCODED to Rs 50,00,000, which was the live
    # capital when the line was written and stopped being it the moment the
    # owner raised the book to Rs 5 crore. A legacy doc would then have read
    # as "base 50L vs configured 5Cr" and sync_capital would have injected a
    # phantom +4.5 crore of cash. Read the live config — the same fault the
    # 25L fallback caused, one book size later.
    _live_base = float(getattr(p.cfg, "starting_capital", 0.0) or 0.0)
    p.capital_base = float(doc.get("capital_base") or _live_base)
    p.dd_peak_equity = float(doc.get("dd_peak_equity", 0.0) or 0.0)
    p.dd_cut_level = str(doc.get("dd_cut_level") or "normal")
    p.dd_cut_pending = dict(doc.get("dd_cut_pending") or {})
    p.mark_snapshot = dict(doc.get("mark_snapshot") or {})
    p.loss_day = doc.get("loss_day")
    p.loss_count = int(doc.get("loss_count", 0) or 0)
    # owner order 2026-10-21: per-category losers ride the mirror BOTH ways
    p.loss_by_category = {str(k): int(v) for k, v in
                          (doc.get("loss_by_category") or {}).items()}
    p.trigger_watch = dict(doc.get("trigger_watch", {}) or {})
    # Mirror BOTH ways or a Render restart silently loses it — the risk_day
    # lesson from 2026-07-27.
    p.news_watch = dict(doc.get("news_watch", {}) or {})
    p.universe_batch = dict(doc.get("universe_batch", {}) or {})
    p.universe_ledger = list(doc.get("universe_ledger", []) or [])
    p.breadth_store = dict(doc.get("breadth_store", {}) or {})
    p.breadth_today = dict(doc.get("breadth_today", {}) or {})
    p.market_gap = dict(doc.get("market_gap", {}) or {})
    p.option_chain = dict(doc.get("option_chain", {}) or {})
    p.register_market = dict(doc.get("register_market", {}) or {})
    p.damage_store = dict(doc.get("damage_store", {}) or {})
    p.danger_alerts_start = doc.get("danger_alerts_start")
    p.danger_acted = doc.get("danger_acted") or {}
    p.history_basis = dict(doc.get("history_basis") or {})
    p.owner_orders = dict(doc.get("owner_orders") or {})
    p.last_save = doc.get("last_save")
    p._durable_book_loaded = True


def _load_startup_portfolio(p: Portfolio) -> bool:
    """Distinguish an empty durable store from an unavailable initial read."""
    expected = db.mongo_expected()
    try:
        persisted = db.load_portfolio(strict=True) if expected else db.load_portfolio()
        if persisted:
            _hydrate_portfolio_from_mongo(p, persisted)
    except Exception as exc:
        p._durable_book_read_confirmed = False
        p._durable_book_loaded = False
        db.require_portfolio_recovery("initial portfolio read failed:" + type(exc).__name__)
        log.warning("Initial portfolio read failed (%s); fallback cannot overwrite the durable book",
                    type(exc).__name__)
        return False
    if expected:
        # A successful strict read returning None permits initial creation.
        # This is separate from loading an existing durable financial book.
        p._durable_book_read_confirmed = True
    return True


def _confirm_startup_portfolio_save(p: Portfolio) -> bool:
    """Checkpoint a restored book before slow broker or scheduler work starts.

    Loading an old snapshot is not acknowledgement of this process's save.
    A failed Mongo read, however, must never authorize saving a fresh fallback
    over the durable book. Existing reconnect/reconciliation handles that case.
    """
    if (db.mongo_expected()
            and not getattr(p, "_durable_book_loaded", False)
            and not getattr(p, "_durable_book_read_confirmed", False)):
        log.warning("Startup portfolio checkpoint deferred: durable book not loaded")
        return False
    try:
        saved = p.save() is True
    except Exception as exc:
        p.save_error = "startup portfolio checkpoint failed:" + type(exc).__name__
        if db.mongo_expected():
            db.portfolio_write_failed(p.save_error)
        log.exception("Startup portfolio checkpoint failed; exits and retries remain enabled")
        return False
    if saved:
        log.info("Startup portfolio checkpoint acknowledged")
    else:
        log.warning("Startup portfolio checkpoint unconfirmed; new buys remain paused")
    return saved


def _patch_portfolio_save_to_mirror_mongo() -> None:
    """Wrap Portfolio.save() once so every save mirrors to Mongo (when connected)."""
    global _PORTFOLIO_SAVE_PATCHED
    if _PORTFOLIO_SAVE_PATCHED:
        return
    original_save = Portfolio.save

    def _checkpoint(save):
        from functools import wraps
        @wraps(save)
        def checked(self):
            # Serialize the complete snapshot + acknowledgement, not only the
            # local JSON write. Entry booking uses this same reentrant lock.
            with self._lock:
                self._entry_probe = buying_block
                try:
                    saved = save(self) is True
                    error = None if saved else "portfolio checkpoint not acknowledged"
                except Exception as exc:
                    saved, error = False, "portfolio checkpoint failed:" + type(exc).__name__
                    log.exception("Portfolio checkpoint failed; exits and retries remain enabled")
                self.save_error = error
                if saved and db.is_connected():
                    self._durable_book_loaded = True
                if error and db.mongo_expected() and not db.LAST_WRITE_ERROR:
                    db.portfolio_write_failed(error)
                return saved
        return checked

    def _archive_trade_overflow(self: Portfolio) -> None:
        """AUDIT M-10: move closed trades beyond TRADES_DOC_CAP to the
        `trades` archive, and trim the book ONLY when that write succeeded.
        Mongo down = keep everything in the book; the doc grows a little
        until the next save that can archive. A trade is never lost."""
        from trading.paper import TRADES_DOC_CAP, TRADES_BYTES_CAP
        import json
        if not db.is_connected():
            return
        if len(self.trades) > TRADES_DOC_CAP:
            overflow = self.trades[:-TRADES_DOC_CAP]
            if db.archive_trades([t.to_dict() for t in overflow]):
                self.trades = self.trades[-TRADES_DOC_CAP:]
        # Archive bulky evidence separately. Keep the complete numerical trade
        # ledger in RAM so performance and risk samples do not change.
        total = sum(len(json.dumps(t.trade_evidence, default=str).encode()) for t in self.trades)
        for trade in self.trades:
            ev = trade.trade_evidence
            if total <= TRADES_BYTES_CAP:
                break
            if not ev or ev.get("archived"):
                continue
            if not (ev.get("exit") or {}).get("id"):
                # archive_trade_evidence refuses a record with no exit id
                # without asking the database; it must not stop the pass below.
                continue
            if db.archive_trade_evidence(ev):
                small = {"schema": 1, "trade_id": ev["trade_id"], "archived": True,
                         "entry_id": ev.get("entry", {}).get("id"),
                         "exit_id": ev.get("exit", {}).get("id")}
                total -= len(json.dumps(ev, default=str).encode()) - len(json.dumps(small).encode())
                trade.trade_evidence = small
            else:
                # OWNER ORDER 2026-12-02 (row S33): one refused or timed-out
                # archive stops this pass (each call can wait up to 20 s while
                # the book lock is held); the evidence stays in RAM and the
                # next save tries again.
                break

    @_checkpoint
    def _save_with_mirror(self: Portfolio) -> bool:
        from trading.history_retention import retain
        connected = db.is_connected()
        stamp_before = db.LAST_WRITE_ERROR_AT
        if (db.recovered_pending() and db.boot_was_degraded()
                and not getattr(self, '_durable_book_loaded', False)):
            original_save(self)
            return False  # hydrate/reconcile before overwriting a recovered store
        try:
            policy = db.closed_history_policy() if connected else self.closed_history_policy
            self.closed_history_policy = policy or self.closed_history_policy
            self.trades = retain(self.trades, self.closed_history_policy)
        except Exception as exc:
            # Preserve the local book, but do not overwrite the durable policy
            # or resurrect removed history when its policy cannot be read.
            original_save(self)
            # Say what is failing NOW. On 26 Nov this path returned without a
            # word, so the dashboard kept an hours-old storage-quota message
            # while the real fault was a database the app could not reach.
            if connected and db.LAST_WRITE_ERROR_AT == stamp_before:
                db.portfolio_write_failed(
                    "portfolio save stopped before the write: "
                    + type(exc).__name__ + " reading the saved-history policy")
            return False

        from trading import forward_validation as fv
        try:
            fv.stage(self)
        except Exception as exc:
            self.validation_state["capture_error"] = "capture_failed:" + type(exc).__name__
            self.validation_state["capture_failures"] = self.validation_state.get("capture_failures", 0) + 1
        # Durable-archive the journal overflow BEFORE original_save trims RAM,
        # so the full append-only trail survives in Mongo (journal_archive)
        # while RAM stays bounded on the always-on process.
        from trading.paper import JOURNAL_RAM_CAP, JOURNAL_BYTES_CAP, notify_journal_trim, tail_start
        cut = tail_start(self.decision_journal, JOURNAL_RAM_CAP, JOURNAL_BYTES_CAP)
        if cut:
            overflow = self.decision_journal[:cut]
            notify_journal_trim(overflow)      # row S5: the phone push still sees them
            if db.archive_journal(overflow) or _spill_journal_overflow(self, overflow):
                self.decision_journal = self.decision_journal[cut:]
        _archive_trade_overflow(self)
        original_save(self)
        if not db.is_connected():
            # Local-only operation is valid; a configured but unavailable
            # Mongo store is not a durable checkpoint on an ephemeral host.
            return not db.mongo_expected()
        # OWNER ORDER 2026-12-07 (row S51): the saved document carries the
        # price frames and the exit settings manifest only until their export
        # is acknowledged; memory is unchanged (web/book_doc.py).
        from . import book_doc
        seen = set((self.validation_state or {}).get("seen", []))
        tally: dict = {}
        doc = {
            "cash": self.cash,
            "positions": book_doc.doc_positions(self.positions, seen, tally),
            "trades": book_doc.doc_trades(self.trades, seen, tally),
            "equity_history": self.equity_history,
            "last_scan": self.last_scan,
            "last_scan_live": getattr(self, "last_scan_live", None),
            "last_scan_picks": self.last_scan_picks,
            "last_scan_skipped": self.last_scan_skipped,
            "intraday_data_status": self.intraday_data_status,
            "cost_dp_days": self.cost_dp_days,
            "closed_history_policy": self.closed_history_policy,
            "book_true_up": getattr(self, "book_true_up", {}) or {},

            "validation_state": self.validation_state,
            "validation_pending": self.validation_pending,
            "last_scan_opened": self.last_scan_opened,
            "last_regime": self.last_regime,
            "last_ifr_fire_date": self.last_ifr_fire_date,
            "last_ifr_ratio_fire_date": self.last_ifr_ratio_fire_date,
            "regime_history": self.regime_history[-200:],
            "scan_history": self.scan_history[-500:],
            # the recent tail: save() trims RAM to JOURNAL_RAM_CAP (5,000)
            # lines after archiving the overflow to journal_archive above
            # (audit S-14: this said "full, never truncated")
            "decision_journal": self.decision_journal,
            "virtual_book": self.virtual_book,
            "scan_matrix": self.scan_matrix,
            "momentum_shortlist": getattr(self, "momentum_shortlist", {}) or {},
            "rotation_report": getattr(self, "rotation_report", {}) or {},
            "strategy_batch": getattr(self, "strategy_batch", {}) or {},
            "pending_orders": self.pending_orders[-200:],
            "filings": self.filings[:100],
            "risk_day": self.risk_day,
            "risk_day_equity": self.risk_day_equity,
            "risk_day_killed": self.risk_day_killed,
            "capital_base": self.capital_base,
            "dd_peak_equity": self.dd_peak_equity,
            "dd_cut_level": getattr(self, "dd_cut_level", "normal"),
            "dd_cut_pending": getattr(self, "dd_cut_pending", {}) or {},
            "mark_snapshot": getattr(self, "mark_snapshot", {}) or {},
            "loss_day": self.loss_day,
            "loss_count": self.loss_count,
            "loss_by_category": getattr(self, "loss_by_category", {}) or {},
            "trigger_watch": self.trigger_watch,
            "news_watch": self.news_watch,
            "universe_batch": self.universe_batch,
            "universe_ledger": self.universe_ledger[-1500:],
            "breadth_store": self.breadth_store,
            "breadth_today": self.breadth_today,
            "market_gap": self.market_gap,
            "option_chain": self.option_chain,
            "register_market": self.register_market,
            "damage_store": self.damage_store,
            "danger_alerts_start": self.danger_alerts_start,
            "danger_acted": self.danger_acted,
            "history_basis": self.history_basis,
            "owner_orders": self.owner_orders,
            "last_save": self.last_save,
        }
        info = book_doc.summary(book_doc.measure(doc), tally)
        db.note_book_doc(info)
        saved = db.save_portfolio(doc) is True
        if not saved:
            reason = book_doc.too_large_reason(info)
            if reason:
                db.portfolio_write_failed(reason)
        if saved:
            try:
                fv.flush(self, db.save_validation_event)
            except Exception as exc:
                self.validation_state['error'] = 'forward_export_failed:' + type(exc).__name__
                log.exception('Forward export retained for retry after acknowledged portfolio save')
        return saved

    Portfolio.save = _save_with_mirror  # type: ignore[assignment]
    _PORTFOLIO_SAVE_PATCHED = True


def _overflow_path(p: Portfolio) -> str:
    import os
    return os.path.join(p.cfg.state_dir, "journal_overflow.jsonl")


def _spill_journal_overflow(p: Portfolio, entries: list) -> bool:
    from trading.paper import spill_journal
    return spill_journal(p, entries)


def mongo_degraded() -> bool:
    """A connection alone cannot prove the current portfolio is writable."""
    return db.portfolio_entry_block_reason() is not None


def replay_journal_spill(p: Portfolio) -> bool:
    """Retry connected quota failures too; keep the file until every batch acks."""
    import json
    import os
    path = _overflow_path(p)
    with p._lock:
        if not os.path.exists(path):
            return True
        if not db.is_connected():
            return False
        try:
            # One network batch per invocation; a long outage must not hold
            # the book/mode lock across thousands of archive round trips.
            import tempfile
            from hashlib import sha256
            def decode(index, line):
                row = json.loads(line)
                if '_id' not in row:
                    row['_id'] = 'mars-legacy-spill:' + sha256(f'{index}:{line}'.encode()).hexdigest()
                return row
            with open(path) as stream:
                batch = []
                lines = enumerate(stream)
                for index, line in lines:
                    if line.strip():
                        batch.append(decode(index, line))
                    if len(batch) == 100:
                        break
                if batch and db.archive_journal(batch) is not True:
                    return False
                # Atomically retain the remainder. Before replacement any error
                # leaves the original intact, so replay is idempotent by ID.
                temp_path = None
                try:
                    remaining = False
                    with tempfile.NamedTemporaryFile(mode='w', dir=p.cfg.state_dir, delete=False) as pending:
                        temp_path = pending.name
                        for index, line in lines:
                            if line.strip():
                                pending.write(json.dumps(decode(index, line)) + '\n')
                                remaining = True
                        pending.flush()
                        os.fsync(pending.fileno())
                    os.replace(temp_path, path)
                    temp_path = None
                    if not remaining:
                        os.remove(path)
                    return not remaining
                finally:
                    if temp_path and os.path.exists(temp_path):
                        os.remove(temp_path)
        except Exception as exc:
            log.warning("Journal spill retry failed; retained: %s", type(exc).__name__)
            return False


def heal_after_reconnect() -> None:
    """AUDIT FIX C1/C2 (2026-08-09): one-shot repair after Mongo comes back.

    (1) Replays any spilled journal overflow into the durable archive.
    (2) If the BOOT happened during the outage (phantom fresh book) and the
        local book is still virgin — no positions, no trades — hydrate the
        real book from Mongo instead of overwriting it at the next save.
        A local book that already has activity is NEVER clobbered; the
        conflict is journaled for the owner instead.
    """
    if not db.recovered_pending():
        return
    p = portfolio()
    with p._lock:
        _heal_book_after_reconnect(p)


def _heal_book_after_reconnect(p: Portfolio) -> None:

    from datetime import datetime as _dt
    if db.boot_was_degraded() and not getattr(p, '_durable_book_loaded', False):
        virgin = not p.positions and not p.trades
        try:
            persisted = db.load_portfolio(strict=True)
        except Exception:
            db.portfolio_write_failed('recovery portfolio read unavailable; current book not saved')
            return
        if not persisted:
            db.portfolio_write_failed('recovery portfolio missing; current book not saved')
            return
        if virgin and persisted:
            _hydrate_portfolio_from_mongo(p, persisted)
            p.decision_journal.append({
                "ts": _dt.utcnow().isoformat(), "action": "MONGO_RECOVERED",
                "why": ("Boot happened during a Mongo outage; the real book "
                        "has been restored from Mongo (local book was empty)."),
            })
        elif persisted:
            if not _resolve_book_conflict(p, persisted):
                if not any(row.get('action') == 'MONGO_RECOVERED_CONFLICT'
                           for row in p.decision_journal[-100:]):
                    p.decision_journal.append({
                    "ts": _dt.utcnow().isoformat(),
                    "action": "MONGO_RECOVERED_CONFLICT",
                    "why": ("Mongo is back but this session already traded on a "
                            "fresh book started during the outage, and the two "
                            "books could not be told apart or filed away. "
                            "NOTHING was overwritten — owner must reconcile "
                            "before saving."),
                    })
                db.portfolio_write_failed('recovery book conflict; reconciliation required')
                return
    if p.save() is True:
        # Spill has its own independent retries; do not repeat hydration after
        # the recovered current book is acknowledged.
        db.claim_recovery()
    replay_journal_spill(p)


DATABASE_AWAY = ('SETTINGS_UNREAD', 'SETTINGS_READ', 'MONGO_OFFLINE_HALT')


def _book_activity_ts(journal) -> Optional[datetime]:
    """The newest timestamp a book's own journal carries.

    Every action this app takes journals a `ts`, so the newest one is when
    that book last did something. Rows whose stamp cannot be read are
    skipped rather than guessed at. A line that only says the database was
    away is no activity: written at the start, it would make a week-old book
    the newer one (review 24 Dec 2026).
    """
    newest = None
    for row in (journal or ()):
        if isinstance(row, dict) and row.get('action') in DATABASE_AWAY:
            continue
        when = _journal_time_utc(row.get('ts') if isinstance(row, dict) else None)
        if when is None:
            continue
        if newest is None or when > newest:
            newest = when
    return newest


def _journal_time_utc(raw) -> Optional[datetime]:
    """OWNER ORDER 2026-12-02 (table row S34, Priority Sequence goal R05).

    One form for every journal time before two are compared: a plain UTC
    time with no zone attached. The app writes most stamps as plain UTC
    (`datetime.utcnow().isoformat()`), but a stamp carrying a zone
    ("...+05:30", "...Z") or a datetime the database handed back can sit in
    the same journal - and Python refuses to order a zoned time against a
    plain one (TypeError), which used to stop the restart recovery dead and
    leave the book unsaved. A zoned stamp is moved to UTC and its zone
    dropped; a plain stamp is read as UTC, as the app writes it; anything
    unreadable is skipped, never guessed at.
    """
    from datetime import timezone as _tz
    if isinstance(raw, datetime):
        when = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            when = datetime.fromisoformat(raw.strip())
        except ValueError:
            return None
    else:
        return None
    if when.tzinfo is not None and when.utcoffset() is not None:
        when = when.astimezone(_tz.utc).replace(tzinfo=None)
    else:
        when = when.replace(tzinfo=None)
    return when


def _resolve_book_conflict(p: Portfolio, persisted: dict) -> bool:
    """XR-070. Two books, one of them real — keep the newer, file both.

    OWNER DECISION 2026-11-27, from an options card: "Keep the newer one, file
    the other". Before this, a conflict refused every save for the life of the
    process: nothing was overwritten (the journal line was true), but the book
    the session was actually trading on never reached the database and died at
    the next restart, and buying stayed blocked the whole time. That is what
    the 26 Nov rollback felt like from the owner's side.

    So: file BOTH books away verbatim, then keep whichever journalled an action
    last and continue on it. One whole book is kept — the two are never merged,
    because merging would have to invent a cash figure that two books both
    spent, and would resurrect a sell as an open position.

    Returns False — leaving the old refuse-and-journal path in charge — when
    either book's age cannot be read (nothing to choose on) or either archive
    write fails (never discard a book that could not be filed). A tie keeps the
    durable copy: on equal evidence the database is the one that survives a
    restart.
    """
    local_ts = _book_activity_ts(p.decision_journal)
    stored_ts = _book_activity_ts(persisted.get('decision_journal'))
    if local_ts is None or stored_ts is None:
        return False
    try:
        local_doc = p.snapshot()
    except Exception:
        log.exception('Book conflict: the running book could not be read for the archive')
        return False
    stored_id = db.archive_portfolio_snapshot(persisted, 'conflict-database')
    local_id = db.archive_portfolio_snapshot(local_doc, 'conflict-session')
    if not stored_id or not local_id:
        return False
    keep_stored = stored_ts >= local_ts
    n_local, n_stored = len(p.positions or {}), len(persisted.get('positions') or {})
    if keep_stored:
        _hydrate_portfolio_from_mongo(p, persisted)   # sets _durable_book_loaded
    else:
        # The durable book has now been read, filed and judged: this book is
        # the reconciled one, so the save guard must let it through. Without
        # this the session book would be refused for ever — the very fault
        # XR-070 is about.
        p._durable_book_loaded = True
    note = (f"Two books met at a restart. Kept the "
            f"{'database' if keep_stored else 'running session'} copy "
            f"({(n_stored if keep_stored else n_local)} positions, last action "
            f"{(stored_ts if keep_stored else local_ts).isoformat()}); filed the other "
            f"({(n_local if keep_stored else n_stored)} positions, last action "
            f"{(local_ts if keep_stored else stored_ts).isoformat()}) away unchanged.")
    p.decision_journal.append({
        "ts": datetime.utcnow().isoformat(),
        "action": "MONGO_RECOVERED_CONFLICT_RESOLVED",
        "why": note,
        "kept": "database" if keep_stored else "session",
        "database_archive_id": stored_id,
        "session_archive_id": local_id,
        "database_positions": n_stored,
        "session_positions": n_local,
        "database_last_action": stored_ts.isoformat(),
        "session_last_action": local_ts.isoformat(),
    })
    db.note_book_conflict(note + f" Both copies are in portfolio_archive as "
                                 f"{stored_id} and {local_id}.")
    return True


def _coerce_override(cfg, key: str, value):
    """Heal type-poisoned Mongo overrides (recheck fix, 2026-07-27).

    Before the settings bool fix, 1/0 toggles were stored as the STRING "0"
    (truthy). Applying such a stored override raw re-poisons the config on
    every boot, and the settings-save bool branch can't heal it because
    isinstance(existing, bool) is False once the string is in place. Coerce
    strings back to the Config field's real type here, at the only door
    stored overrides enter through."""
    expected = getattr(cfg, key, None)
    if isinstance(expected, bool) and isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    if isinstance(expected, (int, float)) and not isinstance(expected, bool) \
            and isinstance(value, str):
        try:
            return type(expected)(float(value))
        except ValueError:
            return value
    # custom_universe (2026-08-20): stored as a JSON list, the Config field
    # is a tuple — coerce so `if custom:` and equality checks behave.
    if isinstance(expected, tuple) and isinstance(value, list):
        return tuple(value)
    return value


# The owner's stored settings are in use: read at the start, or as soon as the database
# hands them over. Until then nothing new is bought (buying_block).
SETTINGS_READ = {"ok": True, "said": "", "settling": False}


def _in_hand() -> bool:
    """For the steps that put the stored settings to use: are they read, or being put to use
    just now? Everyone else asks for "ok", which is true only when all of them are in."""
    return SETTINGS_READ["ok"] or SETTINGS_READ["settling"]
INTRADAY_TAP: dict = {"want": None}             # the owner's last tap on the Intraday switch in this run


_STEPS = threading.local()


def steps_record() -> dict:
    """The record of the one-time steps already carried out. Raises when it was not read."""
    kept = getattr(_STEPS, "doc", None)
    if isinstance(kept, Exception):
        raise kept
    return db.load_settings_strict(doc_id="migrations") if kept is None else kept


@contextmanager
def _steps_read_once():
    """One reading of that record for a run of steps, not one for each: a slow database must
    hold neither the start nor, at a late reading, the exit checks for minutes."""
    if db.is_connected():
        try:
            _STEPS.doc = steps_record()
        except Exception as exc:                                # noqa: BLE001
            _STEPS.doc = exc
    try:
        yield
    finally:
        _STEPS.doc = None


def step_due(marker: str) -> Optional[bool]:
    """Was this one-time order never carried out? None = the database did not say. A
    refused read is not "never": on 24 Dec 2026 a review found that one refused read of
    this record at a start-up would have carried the order of 30 July out again and
    stored a capital of Rs 50 lakh. The step is left for the next start instead."""
    if not db.mongo_expected() and not db.is_connected():
        return True                             # a run without a database: in memory only
    if not _in_hand():
        return None                             # it would work on the app's own numbers
    try:
        return not steps_record().get(marker)
    except Exception as exc:                                    # noqa: BLE001
        log.warning("one-time step %s left for the next start: its record was not read (%s)", marker, type(exc).__name__)
        return None


def _stored_settings() -> Optional[dict]:
    """The owner's stored settings, asked for three times; None = not handed over."""
    import time
    if not db.mongo_expected() and not db.is_connected():
        return {}
    for wait in (0, 0.5, 2.0):
        time.sleep(wait)
        try:
            return db.load_settings_strict()
        except Exception as exc:                                # noqa: BLE001
            log.warning("stored settings not read: %s", type(exc).__name__)
    return None


def _use_settings(cfg, stored: dict) -> None:
    for key, value in stored.items():
        if hasattr(cfg, key):
            try:
                setattr(cfg, key, _coerce_override(cfg, key, value))
            except Exception:                                   # noqa: BLE001
                pass


def settings_ready() -> bool:
    """Are the owner's stored settings in use? A start that could not read them runs on the
    app's own floors, switches, stock list and sizes. They are read again here and put to
    use as a start does; a change made in between that the database never got is lost, as
    at any restart. The owner's tap on the Intraday switch stands. Never raises."""
    if SETTINGS_READ["ok"]:
        return True
    from trading.modes import ModeBusy, holding_mode_lock
    try:
        if not db.is_connected() or db.recovered_pending():
            return False
        db.load_settings_strict()                   # asked first without the lock: one that does not answer holds no exit check up
        with holding_mode_lock(timeout=0):
            p, c = portfolio(), cfg()
            if SETTINGS_READ["ok"] or not UNIVERSE_LOCK.acquire(timeout=5):
                return SETTINGS_READ["ok"]
            try:
                stored, new = db.load_settings_strict(), Config()
                SETTINGS_READ["settling"] = True
                _settle(new, stored)
                for f in fields(new):
                    # a stock list rebuilt meanwhile that the database refused stays in use, and marked
                    if not (f.name == "custom_universe" and UNIVERSE_UNSAVED["on"]):
                        setattr(c, f.name, getattr(new, f.name))
                _settle_book(c, p)
                if INTRADAY_TAP["want"] is not None:
                    c.intraday_entries_enabled = INTRADAY_TAP["want"]
                SETTINGS_READ["ok"] = True          # last: a page that asks without the mode lock never finds half of them
            finally:
                SETTINGS_READ["settling"] = False
                UNIVERSE_LOCK.release()
            with p._lock:
                p.decision_journal.append({
                    "ts": datetime.utcnow().isoformat(), "action": "SETTINGS_READ",
                    "reason": "Your stored settings are in use again; buying goes on",
                    "why": "The database did not hand over your stored settings at the last start. They have been read now and are in use; new buys go on."})
            p.save()
        from .scheduler import place_exit_checks
        place_exit_checks()                         # every 30 minutes, or what the owner stored
    except ModeBusy:
        log.info("stored settings not read again yet: a pass is running")
    except Exception:                                           # noqa: BLE001
        log.exception("stored settings not read")
    return SETTINGS_READ["ok"]


def say_settings_unread(p, where: str) -> None:
    """One line a day while the stored settings are not in use; it goes to the phone too."""
    today = datetime.utcnow().date().isoformat()
    with p._lock:
        if SETTINGS_READ["ok"] or SETTINGS_READ["said"] == today:
            return
        SETTINGS_READ["said"] = today
        p.decision_journal.append({"ts": datetime.utcnow().isoformat(), "action": "SETTINGS_UNREAD",
                                   "reason": "No new buys: your settings are not read yet",
                                   "why": f"[{where}] The database has not handed over your stored settings since the last start. Nothing new is bought until they are read; the app asks every minute no pass is running. Stops and other sales go on, on the app's own numbers."})


def buying_block() -> Optional[str]:
    """Why nothing new may be bought: the book cannot be saved, or the owner's settings
    were not read yet. Stops and other sales never ask."""
    return db.portfolio_entry_block_reason() or (None if SETTINGS_READ["ok"] else "settings_not_read")


def _migrate_slab_restore(cfg) -> bool:
    """One-time: clear a stored sizing_mode "fixed" left by the Settings-save
    bug (fixed 2026-10-04 — every save rewrote "slab" to "fixed"). Returns
    True when it restored slab. Marker in the migrations doc."""
    if not step_due("slab_restore_2026_10_04"):
        return False
    restored = False
    if str(db.load_settings().get("sizing_mode", "")).lower() == "fixed":
        db.unset_settings_keys(["sizing_mode"])
        cfg.sizing_mode = "slab"
        restored = True
        log.warning("sizing_mode: stored 'fixed' (Settings-save bug) "
                    "cleared — slab sizing restored")
    db.save_settings({"slab_restore_2026_10_04": True}, doc_id="migrations")
    return restored


POSITION_CEILING_MARKER = "position_ceiling_removed_2026_12_03"


def _migrate_remove_position_ceiling(cfg) -> bool:
    """OWNER ORDER 2026-12-02 (MARS Upgrade Table row Z14): "kindly remove 222
    bar forever". The Config field and its gate are gone; this clears a saved
    Settings value once, so a stored 222 (or 80) is not carried on the running
    config or written back by a later save. Marker in the migrations doc.
    Returns True when it ran."""
    if hasattr(cfg, "max_positions"):
        try:
            delattr(cfg, "max_positions")      # set only by a stored override
        except AttributeError:
            pass
    if not db.is_connected():
        return False
    if not step_due(POSITION_CEILING_MARKER):
        return False
    db.unset_settings_keys(["max_positions"])
    db.save_settings({POSITION_CEILING_MARKER: True}, doc_id="migrations")
    return True


INTRADAY_OFF_MARKER = "intraday_buying_off_2026_12_01"


def _migrate_intraday_buying_off(cfg, p) -> bool:
    """OWNER ORDER 2026-12-01, verbatim: "nothing need to change, just stop
    buying intraday, but scan the stock for that ... only stop buying the
    intraday so i can review why trades are more negative".

    ONE TIME: the first boot of this build that has its database sets the
    Intraday buying switch (cfg.intraday_entries_enabled, 2026-11-30) to OFF,
    so the owner taps nothing. After that the marker is stored and the
    owner's own taps govern - the Dashboard button or the Den box can switch
    buying back on and no later boot switches it off again.

    Nothing else is touched: the Config default stays ON (tests, replays and
    research read the default), no score, floor, stop, target or size moves,
    and the Intraday pass still scans, scores and shows its picks.

    The setting is written and READ BACK before the marker is stored. When
    the live app's database is down, or does not hand the value back, the
    order still holds for THIS RUN (buying off in memory) but nothing is
    stored and no marker is written, so the next boot tries again. A run
    with no database configured at all (dev, tests, replays) is untouched.
    Returns True only when this call switched buying off AND stored it."""
    from datetime import datetime as _dt
    if not db.is_connected():
        if db.mongo_expected():
            # The live app with its database down: nothing can be stored, but
            # the order still holds for this run. (A dev or test run has no
            # database configured at all and is left exactly as it is.)
            cfg.intraday_entries_enabled = False
            log.warning("intraday buying OFF (owner order 2026-12-01) holds "
                        "for this run only - the database is down; retried "
                        "at the next boot")
        return False
    if not (due := step_due(INTRADAY_OFF_MARKER)):
        if due is None and not _in_hand():
            for k, v in {"intraday_entries_enabled": False}.items():
                setattr(cfg, k, v)          # neither its marker nor the settings were read: it holds for this run
        return False
    was = bool(getattr(cfg, "intraday_entries_enabled", True))
    db.save_settings({"intraday_entries_enabled": False})
    if db.load_settings().get("intraday_entries_enabled") is not False:
        # not stored, so no marker and a retry at the next boot - but the
        # order still holds for this run
        cfg.intraday_entries_enabled = False
        log.warning("intraday buying OFF (owner order 2026-12-01) was not "
                    "confirmed by the database - it holds for this run and "
                    "is retried at the next boot")
        return False
    cfg.intraday_entries_enabled = False
    db.save_settings({INTRADAY_OFF_MARKER: True}, doc_id="migrations")
    if not was:
        return False                      # the owner had already switched it off
    p.decision_journal.append({
        "ts": _dt.utcnow().isoformat(),
        "action": "INTRADAY_ENTRIES_SWITCH",
        "from": True, "to": False, "settings_saved": True,
        "source": "owner order 2026-12-01, applied once at start-up",
        "why": ("Owner order of 1 December: stop buying intraday, keep "
                "scanning. Intraday buying is switched OFF. The Intraday "
                "segment still scans, scores and shows its picks; it opens "
                "no position. Held intraday positions keep their stops, "
                "targets and the 15:25 square-off; the owner's own BUY "
                "button is not gated. One tap on the "
                "Dashboard switches buying back on; this start-up step does "
                "not run again."),
    })
    return True


OCEAN_RESERVE_MARKER = "ocean_reserve_2026_12_02"
OCEAN_RESERVE_ORDER = {"ocean_reserve_pct": 0.05, "ocean_max_positions": 14}


def _migrate_ocean_reserve(cfg, p) -> bool:
    """OWNER ORDER 2026-12-02: "consider 5% of capital for this n spilt as
    mentioned in the app, infect do in the app too"; then, on the options
    card, "Kept for Ocean dips" with "25 lac yes ... at one time only one
    thing will happen and it can use full that time".

    ONE TIME, the OWN-INTRA-02 pattern: the first boot of this build that has
    its database stores an Ocean reserve of 5% of the book (Rs 25 L on Rs 5
    Cr) and lifts Ocean's slot ceiling from 8 to 14 so the pool can be used
    in full at the fixed Rs 1,68,750 ticket (14 x 1,68,750 = Rs 23.6 L; 8
    slots stopped at Rs 13.5 L). After that the stored values and the
    owner's own Settings edits govern; no later boot touches them.

    The Config defaults stay 0% and 8 (tests, committed replays and studies
    read the defaults). Written and READ BACK before the marker is stored;
    with the live database down or not handing the values back, the order
    holds for THIS RUN only and is retried at the next boot. A run with no
    database configured (dev, tests) is untouched. Returns True only when
    this call stored the order."""
    from datetime import datetime as _dt
    if not db.is_connected():
        if db.mongo_expected():
            for k, v in OCEAN_RESERVE_ORDER.items():
                setattr(cfg, k, v)
            log.warning("Ocean reserve (owner order 2026-12-02) holds for "
                        "this run only - the database is down; retried at "
                        "the next boot")
        return False
    if not (due := step_due(OCEAN_RESERVE_MARKER)):
        if due is None and not _in_hand():
            for k, v in OCEAN_RESERVE_ORDER.items():
                setattr(cfg, k, v)          # neither its marker nor the settings were read: it holds for this run
        return False
    was = {k: getattr(cfg, k, None) for k in OCEAN_RESERVE_ORDER}
    db.save_settings(dict(OCEAN_RESERVE_ORDER))
    stored = db.load_settings()
    if any(stored.get(k) != v for k, v in OCEAN_RESERVE_ORDER.items()):
        for k, v in OCEAN_RESERVE_ORDER.items():
            setattr(cfg, k, v)
        log.warning("Ocean reserve (owner order 2026-12-02) was not confirmed "
                    "by the database - it holds for this run and is retried "
                    "at the next boot")
        return False
    for k, v in OCEAN_RESERVE_ORDER.items():
        setattr(cfg, k, v)
    db.save_settings({OCEAN_RESERVE_MARKER: True}, doc_id="migrations")
    p.decision_journal.append({
        "ts": _dt.utcnow().isoformat(),
        "action": "OCEAN_RESERVE_SET",
        "from": was, "to": dict(OCEAN_RESERVE_ORDER), "settings_saved": True,
        "source": "owner order 2026-12-02, applied once at start-up",
        "why": ("Owner order of 2 December: keep 5% of the book for Ocean's "
                "dip buys only (Rs 25 L on Rs 5 Cr). No other segment may "
                "spend it; Ocean may use all of it in whatever market state "
                "is current, and its slot ceiling rises from 8 to 14 so the "
                "pool can be used in full at the fixed Rs 1,68,750 ticket. "
                "The market-state reserve (correction 20%, panic 40%) is "
                "unchanged for every other segment. Both numbers can be "
                "changed in Settings; this start-up step does not run again."),
    })
    return True


DAILY_KILL_OFF_MARKER = "daily_kill_off_2026_12_16"


def _migrate_daily_kill_off(cfg, p) -> bool:
    """OWNER ORDER, row S10 part 1 (answers of 1-3 Dec 2026, built 16 Dec):
    "2% for book sell is not a rule anymore ... not for whole book ever" and
    "New buy will not stop: remove this rule too, as well as the whole sell".

    ONE TIME: the first boot of this build that has its database switches the
    daily -2% rule off (cfg.daily_kill_switch_enabled = False): a day's loss
    no longer sells the book and no longer stops new buys. After that the
    marker is stored and the owner's own Settings edit governs; no later boot
    touches it.

    Nothing else changes: the -2% number, the drawdown ladder, stops,
    targets, sizes and every buy rule stay as they are, and the Config default
    stays True (tests, the committed replays and every study read it).

    Written and READ BACK before the marker is stored. With the live
    database down, or not handing the value back, the order still holds for
    THIS RUN (off in memory) but nothing is stored and no marker is written,
    so the next boot tries again. A run with no database configured (dev,
    tests, replays) is untouched. Returns True only when this call switched
    the rule off AND stored it."""
    from datetime import datetime as _dt

    def _off_for_this_run(why: str) -> bool:
        # a latch from earlier today stays on the book: it counts only while the rule is
        # on, and a late reading of the owner's settings may say that it is
        cfg.daily_kill_switch_enabled = False
        log.warning("daily kill switch OFF (owner order, row S10) holds for "
                    "this run only - %s; retried at the next boot", why)
        return False
    if not db.is_connected():
        if db.mongo_expected():
            return _off_for_this_run("the database is down")
        return False
    # Strict read (review, 16 Dec): a failed read must not look like "no
    # marker" and overwrite a later choice of the owner's.
    try:
        done = steps_record().get(DAILY_KILL_OFF_MARKER)
    except Exception:
        return _off_for_this_run("its marker could not be read")
    if done:
        # Review 16 Dec (critic): after the marker the STORED value governs,
        # read strictly. A failed start-up settings read leaves the code
        # default (ON) in the config, so the rule stays on only when the store
        # says True outright; a failed read or a missing key keeps it off.
        try:
            stored = db.load_settings_strict().get("daily_kill_switch_enabled")
        except Exception:
            stored = None
        if stored is not True:
            cfg.daily_kill_switch_enabled = False
        return False
    # Critic of row S10 part 1b, 21 Dec: the same for this order - an owner's
    # switch-back stored during a run that could not store the order stands.
    try:
        stored_now = db.load_settings_strict().get("daily_kill_switch_enabled")
    except Exception:
        return _off_for_this_run("its stored value could not be read")
    if stored_now is True:
        cfg.daily_kill_switch_enabled = True
        db.save_settings({DAILY_KILL_OFF_MARKER: True}, doc_id="migrations")
        return False
    was = bool(getattr(cfg, "daily_kill_switch_enabled", True))
    db.save_settings({"daily_kill_switch_enabled": False})
    if db.load_settings().get("daily_kill_switch_enabled") is not False:
        return _off_for_this_run("the database did not confirm the write")
    cfg.daily_kill_switch_enabled = False
    p.risk_day_killed = False             # a latch from earlier today means nothing now
    db.save_settings({DAILY_KILL_OFF_MARKER: True}, doc_id="migrations")
    if not was:
        return False                      # already off
    p.decision_journal.append({
        "ts": _dt.utcnow().isoformat(),
        "action": "DAILY_KILL_SWITCH_OFF",
        "from": True, "to": False, "settings_saved": True,
        "source": "owner order (row S10, part 1), applied once at start-up",
        "why": ("Your order: the -2% daily rule is no longer a rule. A day's "
                "loss no longer sells the whole book and no longer stops new "
                "buys. The drawdown ladder, stops, targets and sizes are "
                "unchanged. The setting 'Daily Kill Switch On' in Settings "
                "can switch it back; this start-up step does not run again."),
    })
    return True


DRAWDOWN_DEEP_OFF_MARKER = "drawdown_deep_off_2026_12_21"


def _migrate_drawdown_deep_steps_off(cfg, p) -> bool:
    """OWNER ORDER, row S10 part 1b (21 Dec 2026, "Hold both steps off"): the
    drawdown ladder's -15% step (sells 80% of the holdings) and -20% step
    (sells all of them) are held off until row S10 part 2.

    ONE TIME: the first boot of this build that has its database stores
    cfg.drawdown_deep_steps_enabled = False. After that the marker is stored
    and the owner's own Settings edit governs; no later boot touches it.

    Nothing else changes: the -5% (smaller new buys), -8% (no new buys) and
    -10% (cut half) steps, stops, targets, sizes and every buy rule stay as
    they are, and the Config default stays True (tests, the committed replays
    and every study read it).

    Written and READ BACK before the marker is stored - the pattern of the
    daily -2% order above: with the live database down, or not handing the
    value back, the order holds for THIS RUN (off in memory) but nothing is
    stored and no marker is written, so the next boot tries again. A run with
    no database configured (dev, tests, replays) is untouched. Returns True
    only when this call switched the steps off AND stored it."""
    from datetime import datetime as _dt

    def _off_for_this_run(why: str) -> bool:
        cfg.drawdown_deep_steps_enabled = False
        log.warning("drawdown -15%%/-20%% sell steps held off (owner order, row "
                    "S10 part 1b) for this run only - %s; retried at the next boot", why)
        return False
    if not db.is_connected():
        if db.mongo_expected():
            return _off_for_this_run("the database is down")
        return False
    try:
        done = steps_record().get(DRAWDOWN_DEEP_OFF_MARKER)
    except Exception:
        return _off_for_this_run("its marker could not be read")
    if done:
        # After the marker the STORED value governs, read strictly; the steps
        # come back only when the store says True outright.
        try:
            stored = db.load_settings_strict().get("drawdown_deep_steps_enabled")
        except Exception:
            stored = None
        if stored is not True:
            cfg.drawdown_deep_steps_enabled = False
        return False
    # Critic, 21 Dec: a run whose start-up could not store this order (database
    # down, marker unreadable) holds it in memory only; if the owner switched
    # the steps back on during that run, the stored True is their later choice
    # (the key exists only since this order) and stands.
    try:
        stored_now = db.load_settings_strict().get("drawdown_deep_steps_enabled")
    except Exception:
        return _off_for_this_run("its stored value could not be read")
    if stored_now is True:
        cfg.drawdown_deep_steps_enabled = True
        db.save_settings({DRAWDOWN_DEEP_OFF_MARKER: True}, doc_id="migrations")
        return False
    was = bool(getattr(cfg, "drawdown_deep_steps_enabled", True))
    db.save_settings({"drawdown_deep_steps_enabled": False})
    if db.load_settings().get("drawdown_deep_steps_enabled") is not False:
        return _off_for_this_run("the database did not confirm the write")
    cfg.drawdown_deep_steps_enabled = False
    db.save_settings({DRAWDOWN_DEEP_OFF_MARKER: True}, doc_id="migrations")
    if not was:
        return False                      # already off
    p.decision_journal.append({
        "ts": _dt.utcnow().isoformat(),
        "action": "DRAWDOWN_DEEP_STEPS_HELD",
        "from": True, "to": False, "settings_saved": True,
        "source": "owner order (row S10, part 1b), applied once at start-up",
        "why": ("Your order (21 Dec): the drawdown ladder's -15% step (sells 80% "
                "of the holdings) and -20% step (sells all of them) are held off. "
                "A deeper drawdown sells nothing beyond the -10% step (cut half). "
                "The -5%, -8% and -10% steps, stops, targets and sizes are "
                "unchanged; in a deep fall new buys stay stopped until the book "
                "is back above -8% of its peak or the remaining holdings leave on "
                "their own exits. The setting 'Drawdown -15/-20% Sell Steps On' in "
                "Settings can switch them back; this start-up step does not run "
                "again."),
    })
    return True


BOOK_TRUE_UP_MARKER = "book_true_up_2026_12_01"
BOOK_TRUE_UP_SELECTION = "book_true_up_2026_12_01_selection"
BOOK_TRUE_UP_REFUSED = "book_true_up_2026_12_01_refused"
BOOK_TRUE_UP_MAX_SHARE = 0.10        # refuse a correction above 10% of capital
# The order was given on 1 Dec 2026: only trades closed by its end (IST) are
# chosen from, and only buy orders dated up to that day have their charge
# moved to the sale. The engine's dates are naive UTC (23:59:59 IST =
# 18:29:59 UTC); order dates are IST day strings.
BOOK_TRUE_UP_EXIT_CUTOFF_UTC = datetime(2026, 12, 1, 18, 29, 59)
BOOK_TRUE_UP_ORDER_CUTOFF_IST = "2026-12-01"
# what the last start-up did, for the dashboard notice (in-process only)
BOOK_TRUE_UP_LAST: dict = {}


def _true_up_note(state_: str, reason: str = "") -> None:
    BOOK_TRUE_UP_LAST.clear()
    BOOK_TRUE_UP_LAST.update({"state": state_, "reason": reason,
                              "at": datetime.utcnow().isoformat()})


def _valid_selection(sel) -> bool:
    return (isinstance(sel, dict) and isinstance(sel.get("fingerprints"), list)
            and len(sel["fingerprints"]) > 0)


def _migrate_book_true_up(cfg, p) -> dict | None:
    """OWNER ORDER 2026-12-01 (night), verbatim: shown where the Rs 6.77 L of
    listed profit went - "Result of 335 older closed trades taken off the list
    on 20 Nov ... about -9,34,000 / Buy charges already paid on positions
    still open about -55,000 ... it should not exist anywhere either in app or
    anywhere, remove that all, just do plz and current intrday i said 50% from
    booked and lose only not even profit one" - and, the same night, "no rules
    for money and buying selling or anything change".

    What it does, once per book (a stamp travels WITH the book):
      1. the worst half (rounded up) of the LOSING closed Intraday trades
         closed by the end of 1 Dec IST leaves the book - exactly the rows
         the Trade check marked "worst half"; profitable trades stay. The
         selection is chosen ONCE, stored and read back, and every later run
         reuses it (it is also kept with the removal list), so nothing can
         ever take a second "worst half";
      2. the buy charges already paid on positions bought up to 1 Dec move to
         the sale (flagged unpaid, so fees.prepare_exit takes them at the
         sale, inside that trade's Booked P&L - the way older holdings work).
         Buys after 1 Dec are not touched: they keep paying at purchase;
      3. cash = capital + sum(net P&L of the listed closed trades) - sum(qty x
         entry price of the open positions) - the buy charges still paid on
         open positions. So Total now = capital + Booked P&L + Open P&L - those
         charges, to the rupee, and the same answer whenever it is repeated;
      4. the equity history, today's loss-halt start point and the drawdown
         peak move by the same amount, so the correction never reads as a
         trading gain or loss (kill switch and drawdown ladder unaffected).
    Runs only on a book loaded from the database. Reads are strict: a failed
    read stops it, never looks like "not done yet". Order: selection -> book
    (saved, read back; rolled back in memory if either fails) -> removal list
    (read back) -> marker. A correction that would LOWER the cash, or exceed
    10% of capital, or meet a broken figure is refused and shown. Journal
    lines are kept (the owner's append-only rule). No buying, selling, sizing
    or exit rule changes. Returns the record when the book was changed."""
    import copy
    import math
    from datetime import datetime as _dt
    from trading.history_retention import approved_ids, fingerprint
    from .exit_rule_check import worst_half_losers
    if not db.is_connected():
        if db.mongo_expected():
            _true_up_note("pending", "the database could not be reached at "
                                     "start-up; it is retried at the next start-up")
        return None
    if not getattr(p, "_durable_book_loaded", False) or db.recovered_pending():
        _true_up_note("pending", "the book was not loaded from the database at "
                                 "start-up; the correction waits for a normal start-up")
        return None
    from trading.paper import TRADES_DOC_CAP
    if len(p.trades) >= TRADES_DOC_CAP:
        # the Trade check then also reads the archived overflow; the choice
        # would not be the rows the owner saw marked
        _true_up_note("refused", f"the book holds {len(p.trades)} closed trades "
                                 "(the archive cap); the choice would differ from "
                                 "the Trade check's")
        return None
    migrations = db.load_settings_strict(doc_id="migrations")
    policy = dict(db.closed_history_policy() or {})
    meta = dict(policy.get("intraday_worst_half_removed") or {})
    stamp = dict(getattr(p, "book_true_up", None) or {})

    sel = migrations.get(BOOK_TRUE_UP_SELECTION)
    if not _valid_selection(sel):
        sel = (stamp.get("selection") if _valid_selection(stamp.get("selection"))
               else (meta if _valid_selection(meta) else None))
    if not _valid_selection(sel):
        if migrations.get(BOOK_TRUE_UP_MARKER) or meta or stamp:
            _true_up_note("refused", "the stored choice of trades is missing; "
                                     "nothing is chosen a second time")
            return None
        closed_by_order = [t for t in p.trades
                           if isinstance(getattr(t, "exit_date", None), _dt)
                           and t.exit_date <= BOOK_TRUE_UP_EXIT_CUTOFF_UTC]
        picked = worst_half_losers(closed_by_order)
        if not picked:
            _true_up_note("refused", "no losing Intraday trade closed by 1 Dec "
                                     "is in the loaded book")
            return None
        sel = {"at": _dt.utcnow().isoformat(),
               "fingerprints": [fingerprint(t) for t in picked],
               "n": len(picked),
               "net_pnl": round(sum(float(t.net_pnl) for t in picked), 2)}
        approved_ids({"version": 1, "removed_fingerprints": sel["fingerprints"]})
        db.save_settings({BOOK_TRUE_UP_SELECTION: sel}, doc_id="migrations")
        stored = db.load_settings_strict(doc_id="migrations").get(BOOK_TRUE_UP_SELECTION) or {}
        if stored.get("fingerprints") != sel["fingerprints"]:
            _true_up_note("pending", "the choice of trades could not be stored")
            return None
    sel = {k: sel[k] for k in ("at", "fingerprints", "n", "net_pnl") if k in sel}
    chosen = set(sel["fingerprints"])

    rec = None
    if not stamp.get("done"):
        def _num(v):
            x = float(v or 0.0)
            if not math.isfinite(x):
                raise ValueError("non-finite figure in the book")
            return x

        orders = [o for pos in p.positions.values()
                  for o in ((getattr(pos, "cost_basis", None) or {}).get("orders") or [])]
        flip = [o for o in orders if o.get("cash_paid")
                and str(o.get("date_ist") or "")[:10] <= BOOK_TRUE_UP_ORDER_CUTOFF_IST]
        flip_ids = {id(o) for o in flip}
        moved = sum(_num(o.get("remaining_fee")) for o in flip)
        still_paid = sum(_num(o.get("remaining_fee")) for o in orders
                         if o.get("cash_paid") and id(o) not in flip_ids)
        base = _num(getattr(p, "capital_base", 0.0)) or _num(cfg.starting_capital)
        kept = [t for t in p.trades if fingerprint(t) not in chosen]
        removed_now = [t for t in p.trades if fingerprint(t) in chosen]
        booked = sum(_num(t.net_pnl) for t in kept)
        invested = sum(_num(pos.qty) * _num(pos.entry_price) for pos in p.positions.values())
        cash_before = _num(p.cash)
        target = round(base + booked - invested - still_paid, 2)
        adjustment = round(target - cash_before, 2)
        if adjustment < -0.01 or adjustment > BOOK_TRUE_UP_MAX_SHARE * base:
            why = (f"the correction would move the cash by Rs {adjustment:,.2f} "
                   f"(allowed: 0 to Rs {BOOK_TRUE_UP_MAX_SHARE * base:,.0f}); nothing changed")
            _true_up_note("refused", why)
            log.error("book true-up refused: %s", why)
            if not migrations.get(BOOK_TRUE_UP_REFUSED):
                db.save_settings({BOOK_TRUE_UP_REFUSED: {"at": _dt.utcnow().isoformat(),
                                                         "why": why}}, doc_id="migrations")
                p.decision_journal.append({"ts": _dt.utcnow().isoformat(),
                                           "action": "OWNER_BOOK_TRUE_UP_REFUSED", "why": why})
            return None
        # the Intraday part is the stored choice's own figures: on a re-apply
        # (an old copy saved over the corrected one) those trades are already
        # off the list, but their losses are still in that copy's cash
        rec = {
            "at": _dt.utcnow().isoformat(),
            "cash_before": round(cash_before, 2), "cash_after": target,
            "adjustment": adjustment,
            "intraday_removed": int(sel.get("n") or len(removed_now)),
            "intraday_removed_loss": round(_num(sel.get("net_pnl")), 2),
            "charges_moved_to_sale": round(moved, 2),
            "charges_still_paid_after_1_dec": round(still_paid, 2),
            "listed_booked": round(booked, 2), "invested": round(invested, 2),
            "capital": base,
        }
        # positive = credited for the older removed trades and anything else
        # the listed trades do not explain
        rec["older_removed_and_other"] = round(
            adjustment + rec["intraday_removed_loss"] - rec["charges_moved_to_sale"], 2)
        snap = (list(p.trades), p.cash, copy.deepcopy(p.equity_history),
                p.risk_day_equity, p.dd_peak_equity, len(p.decision_journal),
                copy.deepcopy(stamp))

        def _rollback():
            (p.trades, p.cash, p.equity_history, p.risk_day_equity,
             p.dd_peak_equity, _n, p.book_true_up) = snap
            # the save in between may trim the journal from the front, so the
            # line is removed by identity, never by position
            p.decision_journal[:] = [j for j in p.decision_journal if j is not entry]
            for o in flip:
                o["cash_paid"] = True

        p.trades = kept
        for o in flip:
            o["cash_paid"] = False
        p.cash = target
        if adjustment:
            p.equity_history = [(pt[0], float(pt[1]) + adjustment)
                                for pt in (p.equity_history or [])]
            if p.equity_history:
                # a fresh point carries the new level; the forward-validation
                # record stages the newest point only, so it gets a new time
                # instead of a second value for an old one
                p.equity_history.append((_dt.utcnow().isoformat(),
                                         float(p.equity_history[-1][1])))
            if float(p.risk_day_equity or 0.0) > 0:
                p.risk_day_equity = float(p.risk_day_equity) + adjustment
            if float(p.dd_peak_equity or 0.0) > 0:
                p.dd_peak_equity = float(p.dd_peak_equity) + adjustment
        p.book_true_up = {"done": True, "selection": sel, **rec}
        entry = None
        if removed_now or abs(adjustment) >= 0.01 or moved > 0:
            entry = {
                "ts": rec["at"], "action": "OWNER_BOOK_TRUE_UP", **rec,
                "source": "owner order 2026-12-01, applied once to the book",
                "why": ("Owner order of 1 December: results the Closed Trades list "
                        "does not show must not stay in the cash. The worst half of "
                        "the losing Intraday trades left the list; the 335 trades "
                        "removed on 20 Nov, those Intraday losses and the buy charges "
                        "already paid on positions bought up to 1 Dec are taken out "
                        "of the cash (those charges are taken at the sale instead, "
                        "inside that trade's result). No buying, selling or sizing "
                        "rule changed; journal lines are kept."),
            }
            p.decision_journal.append(entry)
        try:
            saved = bool(p.save())
            doc = (db.load_portfolio(strict=True) or {}) if saved else {}
        except Exception:
            saved, doc = False, {}
        if not (saved and abs(float(doc.get("cash", -1)) - target) <= 0.01
                and len(doc.get("trades") or []) == len(kept)
                and (doc.get("book_true_up") or {}).get("done")):
            _rollback()
            _true_up_note("pending", "the corrected book could not be saved and "
                                     "read back; it is retried at the next start-up")
            return None

    # the removal list: the 20 Nov fingerprints plus this choice, read back
    have = approved_ids(policy) if policy else set()
    if not (chosen <= have and meta.get("fingerprints") == sel["fingerprints"]):
        done_at = (rec or stamp).get("at") or _dt.utcnow().isoformat()
        policy.update({"version": 1, "removed_fingerprints": sorted(have | chosen),
                       "intraday_worst_half_removed": {**sel, "done_at": done_at}})
        if not db.save_closed_history_policy(policy):
            _true_up_note("pending", "the book is corrected; the list of removed "
                                     "trades could not be stored and is retried "
                                     "at the next start-up")
            return rec
        p.closed_history_policy = policy
    if not migrations.get(BOOK_TRUE_UP_MARKER):
        db.save_settings({BOOK_TRUE_UP_MARKER: rec or {"at": stamp.get("at")}},
                         doc_id="migrations")
    _true_up_note("done")
    if rec:
        log.info("book true-up done: cash %.2f -> %.2f", rec["cash_before"], rec["cash_after"])
    return rec


PRE_MARS_MARKER = "archive_pre_mars_2026_09_15"


def _arm_owner_orders(p) -> bool:
    """Owner one-time orders run from the back end arm themselves ONCE, on the
    live book only (loaded from the database at this start-up): the 16 Dec
    order "exit from all trade which are at 5% plus margin on positive" /
    "Its one time no button, nothing is needed just do it from back end"
    (trading.engine.OWNER_PROFIT_EXIT). The exit pass acts on an armed order
    only, so a test book, a replay or a JSON-only run is never touched. Not
    armed after its last day, and never twice (its record stays on the book,
    saved with it). Journals OWNER_ORDER_ARMED. Returns True when armed."""
    from trading import corporate_actions as _ca
    from trading.engine import OWNER_PROFIT_EXIT as order
    if (not db.mongo_expected() or not getattr(p, "_durable_book_loaded", False)
            or db.recovered_pending()):
        return False
    orders = dict(getattr(p, "owner_orders", None) or {})
    if order["id"] in orders:
        return False
    now = datetime.utcnow()
    if _ca._ist_date(now).isoformat() > order["valid_until"]:
        return False
    orders[order["id"]] = {"state": "armed", "armed_at": now.isoformat(),
                           "min_gain": order["min_gain"], "valid_until": order["valid_until"]}
    p.owner_orders = orders
    p.decision_journal.append({
        "ts": now.isoformat(), "action": "OWNER_ORDER_ARMED", "order": order["id"],
        "why": (f"Your one-time order of 16 Dec is armed: at the next exit check in market hours "
                f"every holding up {order['min_gain']:.0%} or more from its buy price is sold at "
                f"its live price (until {order['valid_until']}). No rule changes.")})
    # No save here: the start-up checkpoint (_confirm_startup_portfolio_save)
    # saves this durable book a few steps later, armed record included; a
    # second save would break its one-save start-up order. If that save never
    # lands, the next start-up reloads a book without the record and arms it again.
    return True


def _migrate_archive_pre_mars(p: Portfolio) -> dict:
    """OWNER ORDER 2026-10-11, item 5: "remove the entries before 15
    September, any file u need for back or data, keep rest needs to rest".

    ARCHIVE, NEVER DELETE — standing rule 3 says the journal is append-only,
    and the closed trades are the evidence behind every measured number.
    Closed trades whose exit is before 2026-09-15 00:00 IST and journal lines
    stamped before it move to the Mongo archive collections (`trades`,
    `journal_archive`) flagged `pre_mars: True`, which every live reader
    skips by default (web/db.py). Only AFTER the archive write is read back
    with at least as many flagged rows as were sent does the live book drop
    them. Mongo down, write refused, or a short read-back = nothing trimmed,
    no marker, retried on the next boot. Git history is untouched.

    Returns {trades, journal, done} for the journal line and the tests."""
    from datetime import datetime as _dt, timedelta as _td

    out = {"trades": 0, "journal": 0, "done": False}
    if not step_due(PRE_MARS_MARKER):
        return out
    if not db.is_connected():
        return out
    # 2026-09-15 00:00 IST = 2026-09-14 18:30 UTC; stamps are naive UTC.
    cut_utc = _dt(2026, 9, 15) - _td(hours=5, minutes=30)
    old_trades = [t for t in p.trades
                  if getattr(t, "exit_date", None) is not None
                  and t.exit_date < cut_utc]
    old_journal = [e for e in p.decision_journal
                   if str(e.get("ts", ""))[:19] < cut_utc.isoformat()[:19]]
    t_docs = [{**t.to_dict(), db.PRE_MARS_FLAG: True} for t in old_trades]
    j_docs = [{**dict(e), db.PRE_MARS_FLAG: True} for e in old_journal]
    if t_docs and not db.archive_trades(t_docs):
        log.warning("pre-MARS archive: trade write failed — nothing trimmed")
        return out
    if j_docs and not db.archive_journal(j_docs):
        log.warning("pre-MARS archive: journal write failed — nothing trimmed")
        return out
    # Read back before trimming (the save-then-verify rule of the sequence).
    if t_docs and db.count_pre_mars("trades") < len(t_docs):
        log.warning("pre-MARS archive: trade read-back short — nothing trimmed")
        return out
    if j_docs and db.count_pre_mars("journal_archive") < len(j_docs):
        log.warning("pre-MARS archive: journal read-back short — nothing trimmed")
        return out
    keep_t = [t for t in p.trades if t not in old_trades]
    keep_j = [e for e in p.decision_journal if e not in old_journal]
    p.trades = keep_t
    p.decision_journal = keep_j
    out.update({"trades": len(t_docs), "journal": len(j_docs), "done": True})
    p.decision_journal.append({
        "ts": _dt.utcnow().isoformat(), "action": "MARS_ARCHIVE_PRE_2026_09_15",
        "why": (f"Owner order 2026-10-11 item 5: {len(t_docs)} closed trades "
                f"and {len(j_docs)} journal lines dated before 2026-09-15 IST "
                "moved to the Mongo archive (pre_mars flag), read back, then "
                "left the live book. Nothing deleted; '?archive=1' on /trades "
                "shows them.")})
    db.save_settings({PRE_MARS_MARKER: True}, doc_id="migrations")
    return out


def _migrate_segment_allocation(cfg, overrides: dict) -> bool:
    """Apply the 21-Nov owner allocation once, without touching the book.

    Shares and marker use one atomic settings merge: a failed write cannot
    leave a durable marker claiming an allocation which was never stored.
    Runtime still uses the requested policy; a failed acknowledgement is
    logged and retried on next boot. Subsequent owner settings edits survive.
    """
    from trading import category_budget as cb
    if overrides.get(cb.OWNER_ALLOCATION_MARKER) is True:
        return False
    update = {cb.SHARE_FIELDS[c]: v for c, v in cb.OWNER_SHARES.items()}
    update["category_budgets_enabled"] = True
    db.save_settings({**update, cb.OWNER_ALLOCATION_MARKER: True})
    for key, value in update.items():
        setattr(cfg, key, value)
    saved = db.load_settings()
    confirmed = (saved.get(cb.OWNER_ALLOCATION_MARKER) is True
                 and all(saved.get(k) == v for k, v in update.items()))
    if confirmed:
        log.info("Six-segment allocation 2026-11-21 persisted and confirmed")
    else:
        log.warning("Six-segment allocation active in memory; settings save "
                    "not confirmed, retry on next boot")
    return confirmed


@_steps_read_once()
def _settle(cfg, stored: dict) -> None:
    """The stored settings over the app's own, then the one-time orders and the category's
    numbers: what a start does, and a late reading too."""
    _use_settings(cfg, stored)
    # Owner order 2026-07-30 ("change the capital to 50 lack, 80 stocks,
    # roughly 1-1.25 for each trade — change it now"; corrected same day:
    # "1.25 lac, 125000, not percentage"): applied ONCE over any stale saved
    # overrides, marker in the separate `migrations` settings doc (the
    # Settings form replaces the `default` doc, so a marker there would not
    # survive the next save). v2 supersedes the same-day v1 (which read the
    # size as 1.25%). Future Settings edits stay fully free.
    if step_due("capital_order_2026_07_30_v2"):
        cfg.starting_capital = 50_00_000.0
        cfg.position_size_value = 125_000.0
        cfg.max_position_pct = 0.025
        db.save_settings({**stored, "starting_capital": 50_00_000.0,
                          "position_size_value": 125_000.0,
                          "max_position_pct": 0.025})
        db.save_settings({"capital_order_2026_07_30": True,
                          "capital_order_2026_07_30_v2": True},
                         doc_id="migrations")

    # Owner order 2026-08-04 ("still u r making 30000 positions"): back to the
    # FIXED Rs 1.25 lakh per trade they actually asked for on 2026-07-30
    # ("1.25 lac, 125000, not percentage"). Half-Kelly was adopted from MY
    # question, and at scores just over the 62 floor it sizes Rs 20k-60k
    # (measured: score 63 -> Rs 20,719 · 65 -> Rs 62,158) — which is the
    # "30000 positions" they are seeing. Their written number wins over my
    # maths. Kelly stays available in Settings (sizing_mode=half_kelly).
    if step_due("fixed_size_order_2026_08_04"):
        cfg.sizing_mode = "fixed"
        cfg.position_size_value = 125_000.0
        db.save_settings({**db.load_settings(), "sizing_mode": "fixed",
                          "position_size_value": 125_000.0})
        db.save_settings({"fixed_size_order_2026_08_04": True},
                         doc_id="migrations")

    # Owner order 2026-08-24 (Node 12): exit bracket -5/+20/trail-15 — the
    # owner picked "Switch to D" after both exit studies (floor-55 committed
    # + floor-62 live-era rerun) showed it beating +12 in all four windows.
    # The preset now carries +20; this one-time migration clears any STORED
    # exit override (top-level settings or per-mode preset_overrides) so a
    # pre-order Settings edit can't silently pin the superseded +12.
    if step_due("exit_order_2026_08_24"):
        db.unset_settings_keys(["take_profit_pct", "trailing_stop_pct"])
        po = dict(stored.get("preset_overrides") or {})
        mo = {k: v for k, v in dict(po.get("nifty200_momentum") or {}).items()
              if k not in ("take_profit_pct", "trailing_stop_pct")}
        if mo:
            po["nifty200_momentum"] = mo
        else:
            po.pop("nifty200_momentum", None)
        db.save_settings({"preset_overrides": po})
        cfg.preset_overrides = po
        db.save_settings({"exit_order_2026_08_24": True}, doc_id="migrations")

    # Owner approval 2026-08-26 ("Approve as specced"): Ocean un-parked
    # behind the crash guard. The park era stored ocean_enabled=False in
    # Mongo; this one-time migration clears that override so the new
    # default (ON) rules. The Settings toggle still works afterwards.
    if step_due("ocean_order_2026_08_26"):
        db.unset_settings_keys(["ocean_enabled"])
        cfg.ocean_enabled = True
        db.save_settings({"ocean_order_2026_08_26": True},
                         doc_id="migrations")

    # Owner order 2026-09-09 ("fix it"): the breadth gate is a measured DEAD
    # BAND (40-65%), not a "block below 50%" rule. Any stored breadth_min_pct
    # from the old shape is dead config now; clear it so a Settings edit made
    # under the superseded rule cannot linger, and clear any stored band
    # values so the measured defaults rule on the first boot after the change.
    if step_due("breadth_band_2026_09_09"):
        db.unset_settings_keys(["breadth_min_pct", "breadth_block_low",
                                "breadth_block_high"])
        cfg.breadth_block_low = 0.40
        cfg.breadth_block_high = 0.65
        db.save_settings({"breadth_band_2026_09_09": True},
                         doc_id="migrations")

    # OWNER BATCH 2026-09-10. Capital Rs 50L -> Rs 5 crore, ceiling 80 -> 222,
    # and the SLAB sizing model (Rs 1.5 lakh floor, score-driven above it, at
    # m = 0.29). Stored overrides from the fixed-size era would otherwise pin
    # the old numbers on the live box, so they are unset rather than left to
    # win — save_settings is a $set merge and cannot delete on its own.
    #
    # The cash move itself is NOT done here: _PORTFOLIO does not exist yet at
    # this point in the boot (it loads further down), and the existing
    # sync_capital call after it already moves cash by the delta and journals
    # CAPITAL_ADJUST. This migration only has to make sure the CONFIG says
    # Rs 5 crore before that call runs, and that no stored override from the
    # fixed-size era survives to overwrite it.
    if step_due("owner_batch_2026_09_10"):
        db.unset_settings_keys([
            "starting_capital", "max_positions", "sizing_mode",
            "kelly_fraction", "position_slab_value", "position_size_value",
            "universe_target_size", "market_hours_only",
            "intraday_refresh_minutes", "rotation_cash_trigger_pct",
        ])
        cfg.starting_capital = 5_00_00_000.0
        cfg.sizing_mode = "slab"
        cfg.position_slab_value = 150_000.0
        cfg.kelly_fraction = 0.29
        cfg.universe_target_size = 1200
        cfg.market_hours_only = True
        cfg.intraday_refresh_minutes = 30
        cfg.rotation_cash_trigger_pct = 0.05
        db.save_settings({"owner_batch_2026_09_10": True},
                         doc_id="migrations")

    # FIX 2026-10-04: the Settings save rewrote sizing_mode "slab" -> "fixed"
    # on EVERY save (its validation list never learned "slab"), so any save
    # since 2026-09-10 left a stored "fixed" pinning flat Rs 1.25 lakh trades
    # against the owner's written order ("no flat size to follow"). The owner
    # never ordered fixed after that date, so a stored "fixed" is the bug's
    # footprint: cleared once, and slab rules again. The Settings field still
    # accepts "fixed" for a deliberate choice made after this boot.
    _migrate_slab_restore(cfg)

    # Explicit owner instruction applies to the running app, including
    # persisted overrides from the old five-share allocation.
    if _in_hand():                              # unread, the stored shares would be written over
        _migrate_segment_allocation(cfg, stored)

    # OWNER ORDER 2026-12-02 (row Z14): the 222 open-positions ceiling is gone.
    _migrate_remove_position_ceiling(cfg)

    # Apply mode preset (sets stops, target, etc. per chosen horizon)
    cfg.apply_mode_preset()
    # Policy C (user-approved 2026-07-16): exits ON — pinned here so a stale
    # `disable_exits` in an old Mongo settings doc can never re-freeze exits.
    cfg.disable_exits = False


@_steps_read_once()
def _settle_book(cfg, p) -> None:
    """The one-time orders that also write a journal line, and the book's cash."""
    # OWNER ORDER 2026-12-01 ("only stop buying the intraday ... scan the
    # stock for that"): Intraday buying is switched OFF once, on the first
    # boot of this build that has its database. Afterwards the owner's taps
    # govern. A failure here changes nothing and is retried at the next boot.
    try:
        if _migrate_intraday_buying_off(cfg, p):
            p.save()
    except Exception:
        log.exception("intraday-buying-off order not applied")

    # OWNER ORDER 2026-12-02 ("Kept for Ocean dips", "25 lac yes"): 5% of
    # the book is held for Ocean once, on the first boot with the database.
    try:
        if _migrate_ocean_reserve(cfg, p):
            p.save()
    except Exception:
        log.exception("Ocean reserve order not applied")

    # OWNER ORDER (row S10 part 1): the daily -2% rule is switched off once, on
    # the first boot with the database - no whole-book sale, no buy stop.
    try:
        if _migrate_daily_kill_off(cfg, p):
            p.save()
    except Exception:
        log.exception("daily kill switch order not applied")
    # OWNER ORDER 21 Dec 2026 (row S10 part 1b): the ladder's -15%/-20% sell
    # steps held off, once; own guard, the daily order above is independent.
    try:
        if _migrate_drawdown_deep_steps_off(cfg, p):
            p.save()
    except Exception:
        log.exception("drawdown deep-steps order not applied")

    # Owner order 2026-07-30: cash follows starting_capital (delta, journaled).
    if _in_hand() and p.sync_capital(cfg):
        p.save()


def _bootstrap() -> None:
    global _CFG, _PORTFOLIO, _ENGINE
    _CFG = Config()
    # Row D28: a restart brings back the stock list shipped with the app; put
    # the last fetched one back before anything reads it.
    from . import universe_store
    universe_store.restore()
    # Apply Mongo-persisted settings overrides (mode + tunables)
    stored = _stored_settings()
    SETTINGS_READ.update(ok=stored is not None, said="")
    _settle(_CFG, stored or {})

    # Node 3 (2026-08-23): hand flows.py its Mongo FII-store reader — the
    # broker-attach pattern, so the trading module never imports web.db.
    try:
        from trading.signals import flows as _flows
        _flows.set_store_reader(db.load_fii_rows)
    except Exception:
        log.exception("FII store reader attach failed")

    # Node 3 rest (2026-08-24): same pattern for the index-daily tail and
    # the fundamentals overlay — trading modules never import web.db.
    try:
        from trading import data_refresh as _dr
        _dr.set_index_reader(db.load_index_rows)
        _dr.set_fundamentals_reader(db.load_fundamentals_rows)
        _dr.set_pwoi_reader(db.load_pwoi_rows)
    except Exception:
        log.exception("data_refresh reader attach failed")

    # OWNER 2026-11-27 ("Data is needed"): the delivery panel's stored tail,
    # same injected-reader pattern. The committed 50 MB file stays the fixed
    # base and the days fetched since are layered on top at read time, so the
    # repository — cloned on every Render deploy — does not grow.
    try:
        from trading import external_panels as _ep
        _ep.set_delivery_reader(
            lambda: db.load_delivery_days(_ep.DELIVERY_BASE_THROUGH))
    except Exception:
        log.exception("delivery reader attach failed")

    # VALFIX 2026-10-21: the valuation chain's macro feeds (10-year yield,
    # RBI repo, RBI USD/INR) read their stored rows through this reader.
    try:
        from trading import macro_feeds as _mf
        _mf.set_reader(db.load_macro_rows)
    except Exception:
        log.exception("macro_feeds reader attach failed")
    # Owner order 2026-10-21 (the BLSE split): the engine's ex-date adjuster
    # reads the daily NSE corporate-action fetch from Mongo through this
    # reader; unattached or down = the committed CA file alone.
    try:
        from trading import corporate_actions as _tca
        _tca.set_store_reader(db.load_corporate_actions)
        # row S7: the last market-wide list, so a restart before NSE answers
        # still knows the splits it announced
        _tca.set_window(db.load_ca_window())
        _tca.set_share_log(db.load_share_log())             # row S29
    except Exception:
        log.exception("corporate-actions store reader attach failed")

    # 2026-09-11 (owner: "why system still stucking at 49"): the scan reads
    # the OHLCV store FIRST and only falls back to the network for what the
    # store lacks or holds stale. Without this reader every name was fetched
    # one request at a time — ~3 hours for a 1,200-name universe, which is
    # why the universe could never grow. Same injection pattern as above.
    try:
        from trading import data as _tdata
        _tdata.set_history_store(db.history_docs)
        from .scheduler import keep_scan_downloads
        _tdata.set_history_saver(keep_scan_downloads)          # row D29
        from trading import external_panels as _panels
        from trading.signals import flows as _fl, futures_oi as _foi
        from .nse_files import stored_cash, stored_deals, stored_oi
        _panels.set_deals_reader(stored_deals)                 # row D31
        _panels.set_fo_oi_reader(stored_oi)                    # row D2
        _foi.set_reader(stored_oi)
        _foi.set_switch(lambda: bool(getattr(_CFG, "futures_oi_score_enabled", False)))
        _fl.set_daily_reader(stored_cash)                      # row D45
    except Exception:
        log.exception("history store reader attach failed")

    try:
        from trading import sector_identity as _identity, context_inputs as _context
        _identity.set_reader(db.load_sector_identity)
        _context.set_sector_reader(db.load_sector_rows)
    except Exception:
        log.exception('sector context readers attach failed')

    # Item 19 (owner order 2026-10-21): the engine reads the stored valuation
    # records and the index / sector closes through injected readers — the
    # same pattern; trading/ never imports web.
    try:
        from trading import valuation_exit as _vexit
        from . import valuation_exit_feed as _vfeed
        _vexit.set_record_reader(_vfeed.records_for)
        _vexit.set_level_reader(_vfeed.level)
    except Exception:
        log.exception("valuation exit readers attach failed")

    # Load portfolio: prefer Mongo (survives restarts), fall back to JSON
    _PORTFOLIO = Portfolio.load_or_fresh(_CFG)
    _load_startup_portfolio(_PORTFOLIO)

    # Wire save() to mirror to Mongo from now on
    _patch_portfolio_save_to_mirror_mongo()
    _PORTFOLIO._entry_probe = buying_block

    # Owner order 2026-10-11 item 5: pre-15-September trades and journal
    # lines leave the live book for the archive (never deleted). One-time,
    # marker in the migrations doc, retried on the next boot if Mongo was
    # down or the read-back came up short.
    try:
        if _migrate_archive_pre_mars(_PORTFOLIO).get("done"):
            _PORTFOLIO.save()
    except Exception:
        log.exception("pre-MARS archive migration failed — nothing trimmed")

    _settle_book(_CFG, _PORTFOLIO)

    # OWNER ORDER 2026-12-01 (night): the book is trued up once - the results
    # the Closed Trades list no longer shows leave the cash, and the worst half
    # of the losing Intraday trades leaves the list. No rule changes. A failure
    # changes nothing durable and is repeated at the next boot.
    try:
        _migrate_book_true_up(_CFG, _PORTFOLIO)
    except Exception:
        log.exception("book true-up not applied")

    # OWNER ORDER 2026-12-16 (one time, from the back end): arm the order that
    # sells every holding up 5% or more at the next exit check in market hours.
    try:
        _arm_owner_orders(_PORTFOLIO)
    except Exception:
        log.exception("owner one-time order not armed")

    # Policy C migration: re-snapshot every open position's stop/target from
    # its own mode's table (unknown / blank tags -> momentum preset).
    # Overdue intraday positions keep their original protection.
    # Journaled per position; idempotent, so later boots are no-ops.
    try:
        from trading.exits import retag_positions_per_mode
        if retag_positions_per_mode(_PORTFOLIO) > 0:
            _PORTFOLIO.save()
    except Exception:
        log.exception("Policy C retag failed — positions keep old stops")

    # SEQ-02: enroll legacy holdings before scheduling recovery. No quote or
    # trade occurs during hydration; each deadline is derived from its entry.
    from trading.intraday_recovery import ensure_book
    if ensure_book(_PORTFOLIO, datetime.utcnow()):
        _PORTFOLIO.save()

    _ENGINE = TradingEngine(_CFG, _PORTFOLIO)
    say_settings_unread(_PORTFOLIO, "start-up")

    # XR-071 follow-up: an unchanged restored book still needs this process's
    # acknowledgement. Do it before provider work can delay the minute retry.
    _confirm_startup_portfolio_save(_PORTFOLIO)

    # Attach Upstox broker if a token is persisted in Mongo
    _attach_broker_if_persisted()


def _attach_broker_if_persisted() -> None:
    """Build a UpstoxClient from the Mongo-persisted token and attach it
    to the engine so refresh() uses real-time quotes."""
    if _ENGINE is None:
        return
    try:
        from trading.brokers.upstox import UpstoxClient, UpstoxConfigError
    except ImportError:
        return
    try:
        client = UpstoxClient.from_env()
    except UpstoxConfigError:
        return
    token_doc = db.load_upstox_token()
    if token_doc and token_doc.get("access_token"):
        client.access_token = token_doc.get("access_token")
        client.user_id = token_doc.get("user_id")
        client.user_name = token_doc.get("user_name")
        client.connected_at = token_doc.get("connected_at")
        _ENGINE.attach_broker(client)
    # Route ALL historical candles through Upstox too (Yahoo 429-blocks
    # cloud IPs; scans/backtests starve on yfinance alone).
    #
    # ROOT CAUSE OF "prices are still not live" (owner, 2026-08-20): this
    # attach used to RETURN EARLY when no token was stored — so before the
    # day's login (the token dies at 03:30 IST) there was NO client at all,
    # every historical fetch fell to Yahoo's 429 wall, and scans/charts
    # starved even though Upstox HISTORICAL candles are public and work
    # TOKENLESS (F1 fix). The history client is now attached with or
    # without a token; only LIVE quotes still wait for the daily login —
    # that is an Upstox rule, not ours.
    from trading import data as trading_data
    trading_data.set_history_broker(client)


def refresh_broker_attachment() -> None:
    """Public hook: re-attach broker after a fresh OAuth callback or disconnect."""
    with _LOCK:
        if _ENGINE is None:
            return
        _attach_broker_if_persisted()
        # If Mongo cleared the token, the engine forgets it (live quotes are
        # honestly absent until the next login) — but the HISTORY client
        # stays: the candle endpoint is public, so a logout must not send
        # history fetching back to Yahoo's 429 wall.
        if db.load_upstox_token() is None:
            _ENGINE.attach_broker(None)


# {ticker: (price, fetched_at_epoch)} — per-ticker timestamps, because a
# single cache-wide timestamp let dead prices masquerade as live (see below).
_MARKS_LOCK = threading.Lock()   # AUDIT E: the cache was mutated lock-free across scheduler+request threads
_MARKS_CACHE: dict = {"prices": {}}
MARKS_MAX_AGE_SEC = 120.0        # older than this is NOT a live price


def marks(tickers: list[str], max_age: float = MARKS_MAX_AGE_SEC
          ) -> tuple[dict, bool]:
    """Latest prices for tickers. Returns (prices, live).

    FIXED 2026-07-31 — the owner caught the app showing TCS at a price that
    was not the market. The old cache kept one shared timestamp and, when a
    quote fetch FAILED, still returned every previously-cached price and
    reported live=True. A quote pulled hours (or a session) earlier was
    therefore displayed as real-time. That is how a wrong price reached the
    screen while the header claimed "Upstox real-time".

    Now: every price carries its own fetch time, anything older than
    `max_age` is DISCARDED rather than served, and `live` is True only when at least one retained price is an
    Upstox LTP; each price carries its own source separately. Callers fall back to entry marks — clearly
    labelled — instead of trusting a corpse.
    """
    import time
    from trading import quote_evidence as qe
    from trading.portfolio_marks import positive_price
    if not tickers:
        return qe.QuoteBatch(), False
    now = time.time()
    cache: dict = _MARKS_CACHE["prices"]
    evidence = _MARKS_CACHE.setdefault("evidence", {})

    # AUDIT E (2026-08-09): all cache reads/writes are under _MARKS_LOCK now —
    # the old lock-free dict was mutated by scheduler threads while a request
    # iterated it, which could 500 the positions page with "dict changed size
    # during iteration".
    with _MARKS_LOCK:
        for t in [k for k, (_p, ts) in list(cache.items()) if now - ts > max_age]:
            cache.pop(t, None)
            evidence.pop(t, None)
        need = [t for t in tickers if t not in cache]

    if need:
        try:
            from trading.quote_router import fetch_quotes as _rq
            got = _rq(need, upstox_client=engine().broker)
        except Exception:
            got = {}
        with _MARKS_LOCK:
            received = time.time()
            for t, px in (got or {}).items():
                if positive_price(px) is not None:
                    cache[t] = (float(px), received)
                    evidence[t] = qe.observation(got, t)

    with _MARKS_LOCK:
        out = qe.QuoteBatch({t: cache[t][0] for t in tickers if t in cache},
                           evidence={t: evidence[t] for t in tickers if t in cache and t in evidence
                                     and evidence[t].get("price") == cache[t][0]})
    return out, any(qe.executable(out, t, live_only=True) for t in out)


def marks_sources(tickers) -> dict:
    """{ticker: 'upstox'|'yf_close'} for the tickers we have prices for —
    External review on PR#40: an export must know whether a mark was a real
    live tick or a delayed daily close."""
    with _MARKS_LOCK:
        ev = _MARKS_CACHE.get("evidence", {})
        prices = _MARKS_CACHE["prices"]
        return {t: ev[t].get("source") for t in tickers if t in prices and t in ev
                and ev[t].get("price") == prices[t][0]}


def marks_age(tickers: list[str]) -> float | None:
    """Seconds since the OLDEST live price among `tickers` was fetched.
    None when nothing live is cached. Lets the UI state the age instead of
    implying freshness."""
    import time
    cache = _MARKS_CACHE["prices"]
    ages = [time.time() - ts for t, (_p, ts) in cache.items() if t in set(tickers)]
    return max(ages) if ages else None


# {key: (rows, fetched_at)} — per-key timestamps. A single shared timestamp
# had the same defect as the old marks cache: any later fetch refreshed the
# clock for EVERY entry, so old candles kept looking fresh indefinitely.
_CANDLE_CACHE: dict = {"data": {}}
_CANDLE_TTL = 600.0


def recent_candles(ticker: str = "^NSEI", bars: int = 40) -> list[dict]:
    """F17: last `bars` daily OHLC for a candle chart. 10-min cached, Upstox-
    first via the history router. Returns [] if no data (chart hides itself).

    A FAILED fetch is never cached (2026-07-31): caching the empty result
    blanked the chart for the full TTL after one transient error, and made a
    failure indistinguishable from "this stock genuinely has no data"."""
    import time
    now = time.time()
    key = f"{ticker}:{bars}"
    hit = _CANDLE_CACHE["data"].get(key)
    if hit is not None and (now - hit[1]) < _CANDLE_TTL:
        return hit[0]
    out: list[dict] = []
    try:
        from trading import data as _data
        hist = _data.fetch_daily([ticker], period="4mo").get(ticker)
        if hist is not None and not hist.empty:
            tail = hist.dropna(subset=["Close"]).tail(bars)
            for ts, row in tail.iterrows():
                out.append({
                    "t": ts.strftime("%d-%b") if hasattr(ts, "strftime") else str(ts),
                    "o": round(float(row["Open"]), 2),
                    "h": round(float(row["High"]), 2),
                    "l": round(float(row["Low"]), 2),
                    "c": round(float(row["Close"]), 2),
                })
    except Exception:
        pass
    if out:                     # only cache a real result, never a failure
        _CANDLE_CACHE["data"][key] = (out, now)
    return out


def attach_broker_client(client) -> None:
    """Hand the engine a client the OAuth callback just built — the token
    goes to the engine IN MEMORY, never via a Mongo round trip.

    OWNER FAULT 2026-09-24 ("upstox is not getting connected ... still
    red"): the callback used to save the token to Mongo and then have the
    engine READ IT BACK. On the live box that read returned yesterday's
    document after every fresh login (the write was not landing), so the
    engine ran on a dead token — red "token EXPIRED" bar, "no live quote"
    on every index card, a Reconnect link that repeated the whole loop —
    while the browser cookie proudly showed the owner's name. Mongo is for
    surviving a restart; the running process gets the token directly.
    """
    with _LOCK:
        if _ENGINE is None:
            _bootstrap()
        assert _ENGINE is not None
        _ENGINE.attach_broker(client)
        try:
            from trading import data as trading_data
            trading_data.set_history_broker(client)
        except Exception:                                     # noqa: BLE001
            log.exception("history broker attach failed")


def _broker_is_stale(broker) -> bool:
    """None, or a token whose 03:30 IST expiry has passed."""
    if broker is None:
        return True
    try:
        hours = broker.hours_until_expiry()
    except Exception:                                         # noqa: BLE001
        return False
    return hours is not None and hours <= 0


def _heal_stale_broker() -> None:
    """If the engine's token is missing or expired but Mongo holds a FRESHER
    one, attach that. One cheap find_one, and only while stale.

    Covers the case the in-memory attach cannot: a Render redeploy overlaps
    two processes for a moment, the login lands on the old one, and the new
    one booted with the previous day's document. Before this the new process
    kept the dead token for its whole life (the lazy attach in engine() only
    ever fired when the broker was None, never when it was expired).
    Caller holds _LOCK.
    """
    if _ENGINE is None or not _broker_is_stale(_ENGINE.broker):
        return
    doc = db.load_upstox_token()
    if not doc or not doc.get("access_token"):
        return
    current = getattr(_ENGINE.broker, "connected_at", None)
    if _ENGINE.broker is not None and doc.get("connected_at") == current:
        return                                  # same dead token, nothing fresher
    _attach_broker_if_persisted()


def quote_source_status() -> dict:
    """Reports whether the engine is currently sourcing quotes from Upstox or yfinance."""
    from trading.quote_router import status as router_status
    if _ENGINE is None:
        return {"source": "yfinance", "reason": "engine_not_initialised"}
    with _LOCK:
        _heal_stale_broker()
        broker = _ENGINE.broker
    return router_status(broker)


def reload_config() -> None:
    """Reload config + apply mode preset + rebuild engine. Called after Settings save."""
    global _ENGINE
    with _LOCK:
        if _CFG is None or _PORTFOLIO is None:
            _bootstrap()
            return
        _CFG.apply_mode_preset()
        # 2026-09-26 (owner: "still upstox not connecting"): the rebuilt
        # engine used to start with NO broker, so the token the login had
        # just handed the engine in memory was dropped by any Settings save
        # or the dashboard mode switch; the next read healed from Mongo,
        # which holds a stale document while the Atlas quota refuses writes
        # — red "token EXPIRED" minutes after a green login. The broker is
        # the owner's session, not configuration: carry it across.
        broker = _ENGINE.broker if _ENGINE is not None else None
        _ENGINE = TradingEngine(_CFG, _PORTFOLIO)
        if broker is not None:
            _ENGINE.attach_broker(broker)


def db_status() -> dict:
    return {**db.status(), "settings_read": SETTINGS_READ["ok"]}


def cfg() -> Config:
    with _LOCK:
        if _CFG is None:
            _bootstrap()
        assert _CFG is not None
        return _CFG


def portfolio() -> Portfolio:
    with _LOCK:
        if _PORTFOLIO is None:
            _bootstrap()
        assert _PORTFOLIO is not None
        return _PORTFOLIO


def engine() -> TradingEngine:
    with _LOCK:
        if _ENGINE is None:
            _bootstrap()
        assert _ENGINE is not None
        # Lazy auto-attach: if the engine has no broker but Mongo has a
        # token, attach on demand. This handles the case where Upstox was
        # connected *after* the engine bootstrapped. 2026-09-24: also when
        # the broker it holds is EXPIRED and Mongo has a fresher one.
        _heal_stale_broker()
        return _ENGINE
