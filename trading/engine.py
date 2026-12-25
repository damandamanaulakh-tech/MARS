"""The thing that actually runs.

scan() -> rank universe by AM 07 score, optionally enter top picks
refresh() -> mark positions to latest prices, fire exits
A typical day:
  1. user opens dashboard -> engine.refresh() updates everything
  2. user clicks "run scan" (or it auto-runs once before market open)
  3. engine.scan() returns ranked picks and opens those that pass timing + risk
  4. through the session, engine.refresh() exits anything that hits a rule
"""

from __future__ import annotations

import copy
import logging
import math
import time
import uuid
from contextlib import contextmanager
from functools import wraps
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import pandas as pd

log = logging.getLogger(__name__)

# OWNER ORDER, 16 Dec 2026 (one time, run from the back end): "exit from all
# trade which are at 5% plus margin on positive" - asked whether once or as a
# rule, and whether a button: "Its one time no button, nothing is needed just
# do it from back end". Every holding at least 5% above its buy price at the
# order - judged at the first exit check in market hours after this build is
# live, by that check's price or a mark stored that day - is sold once at a
# tradeable price; a holding held back at that check (no tradeable
# price, a split/bonus hold, a booking refusal) is retried at later checks while
# it is still up 5% or more, until the order closes (nothing waiting) or 17 Dec
# ends. No rule changes: targets, stops and every other exit stay as they are.
# The order acts only once a start-up step has ARMED it on the live book
# (web/state._arm_owner_orders: a book loaded from the database), so no other
# book - a test, a replay, a JSON-only run - is ever touched by it.
OWNER_PROFIT_EXIT = {
    "id": "exit_5pct_2026_12_16",
    "min_gain": 0.05,
    "valid_until": "2026-12-17",            # IST date; after it the order lapses
    "reason": "OWNER_EXIT_5PCT",
    # The book is saved after every this many sales, and a save the database
    # refuses stops the selling for that check (the rest wait for the next
    # one): a mass sale never rides on one save that could cross the 16 MiB
    # document limit (S52 map critic, 16 Dec).
    "save_every": 10,
}

# Owner order 2026-10-21 (the BLSE split): one ex-date adjustment at a time
# (the scheduler thread and a web refresh must never both double a position),
# and the names adjusted since the scheduler last re-fetched their history.
import threading as _threading
_CA_LOCK = _threading.Lock()
CA_REFETCH_DUE: set = set()

from .config import Config, STUB_COMPONENTS
from .costs import slippage_price
from . import fees
from .data import fetch_daily, fetch_daily_network, network_time_limit

# Row S30 (owner 2026-12-21, "10 min scan, 25 min top-up"): one scan pass may
# spend at most this many seconds fetching, over the network, the prices it
# does not have stored. The names not reached in time are left out of that
# pass and named in the journal (SCAN_FETCH_TIME_LIMIT); the next pass (for the
# 5-minute Intraday pass, the first full fetch after its 30-minute reuse) or the
# morning top-up fetches them. Covers the scanned list's fetch, not the one
# benchmark fetch after it (one name, its own 30-second timeout).
SCAN_FETCH_LIMIT_S = 600.0
from .quote_router import fetch_quotes as routed_fetch_quotes
from .exits import check_exit
from .paper import ClosedTrade, PaperPosition, Portfolio
from . import portfolio_marks as pm
from . import intraday_recovery as ir
from . import decision_evidence as de
from . import quote_evidence as qe
from . import intraday_bars as ib, intraday_data as idata, intraday_scoring as isc
from . import context_inputs as ci
from . import stop_watch as sw
from . import stop_on_close as soc
from . import entry_rules as er
from .calendars import is_market_open, market_state
from .candles import candle_assessment
from .risk import RiskState, can_open, kill_switch_enabled
from .scoring import (
    MOMENTUM_MODE, compute_hot_sectors, compute_score, reasoning_text,
    score_for_mode, set_scoring_context, weights_for,
)
from .timing import gate2_blocks, timing_ok, volume_gates


@dataclass
class ScanResult:
    ts: datetime
    ranked: List[dict]            # all symbols with their scores (for debugging)
    picks: List[dict]             # subset that pass min_score + timing
    opened: List[str]             # actually opened (passed risk gates too)
    skipped: List[dict]           # for the picks we couldn't open, why


def _level(price: float, pct: float) -> str:
    """A held position's stop/target for the journal: its own stored price
    when it has one, else the category percentage."""
    if price and price > 0:
        return f"₹{float(price):,.2f}"
    return f"{float(pct) * 100:+.0f}%"


def _book_lock(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self.portfolio._lock:
            return method(self, *args, **kwargs)
    return locked


class TradingEngine:
    def __init__(self, cfg: Config, portfolio: Portfolio):
        self.cfg = cfg
        self.portfolio = portfolio
        self.risk = RiskState(cfg=cfg, starting_capital=cfg.starting_capital)
        # Optional broker client for real-time quotes. Set via .attach_broker()
        # so the engine module stays free of web/auth deps.
        self.broker = None  # UpstoxClient | None
        # Owner batch authority belongs only to the worker executing it. A
        # concurrent scheduled scan must never inherit its one-time exception.
        self._strategy_batch_local = _threading.local()
        # v5: graduated drawdown + consecutive-loss controls (stateful, persist
        # across scans within a session)
        from .risk_v2 import ConsecutiveLossTracker, DrawdownGovernor
        self.drawdown_gov = DrawdownGovernor()
        self.loss_tracker = ConsecutiveLossTracker()
        # AUDIT FIX C11: hydrate the 2-loss daily halt from the portfolio —
        # it was memory-only, so a mid-day restart forgot the halt on
        # exactly the kind of day it exists for.
        try:
            from datetime import date as _date
            if getattr(portfolio, "loss_day", None):
                self.loss_tracker.today = _date.fromisoformat(portfolio.loss_day)
                self.loss_tracker.losses_today = int(portfolio.loss_count or 0)
                # owner order 2026-10-21: the per-category counts too
                self.loss_tracker.by_category = {
                    str(k): int(v) for k, v in
                    (getattr(portfolio, "loss_by_category", None) or {}).items()}
        except (ValueError, TypeError, AttributeError):
            pass

    def attach_broker(self, broker_client) -> None:
        """Plug in a broker client (e.g. UpstoxClient) for real-time quotes.

        When attached, refresh() routes quote lookups through the broker first
        and falls back to yfinance for any unknown instruments. Passing None
        reverts to pure yfinance behaviour.
        """
        self.broker = broker_client

    # ---------- public API ----------

    @contextmanager
    def strategy_batch_request(self, *, batch_id: str, actor: str,
                               authorized_date_ist: str,
                               override_measured_performance: bool = False):
        """Scope a dated owner paper batch without changing any saved setting."""
        previous = self._active_strategy_batch()
        self._strategy_batch_local.authority = {
            "batch_id": batch_id, "actor": actor,
            "authorized_date_ist": authorized_date_ist,
            "override": {"scope": "measured_performance",
                         "authorized": override_measured_performance is True,
                         "applied": False},
            "execution": "paper",
        }
        try:
            yield
        finally:
            self._strategy_batch_local.authority = previous

    def _active_strategy_batch(self):
        return getattr(self._strategy_batch_local, "authority", None)

    def _strategy_batch_decision(self, decision: dict, original_path=None):
        authority = self._active_strategy_batch()
        if authority is None:
            return
        previous = decision.get("strategy_batch") or {}
        metadata = copy.deepcopy(authority)
        metadata["original_path"] = (original_path or previous.get("original_path")
                                     or decision.get("path", "scan"))
        if previous.get("batch_id") == authority["batch_id"]:
            metadata["override"]["applied"] = bool((previous.get("override") or {}).get("applied"))
        decision["path"] = "owner_strategy_batch"
        decision["strategy_batch"] = metadata

    def _strategy_batch_guard(self, cfg=None, decision=None):
        """Final wall-clock authority check; captured scan times cannot replay it."""
        authority = self._active_strategy_batch()
        if authority is None:
            return
        from .calendars import is_trading_day, MARKET_OPEN_IST, MARKET_CLOSE_IST
        from zoneinfo import ZoneInfo
        clock = ir.utc(datetime.utcnow()).astimezone(ZoneInfo("Asia/Kolkata"))
        mode = (cfg or self.cfg).mode
        reason = None
        if authority.get("authorized_date_ist") != clock.date().isoformat():
            reason = "strategy_batch_expired"
        elif mode not in ("nifty200_momentum", "short", "swing", "positional"):
            reason = "strategy_batch_segment_not_authorized"
        elif (not is_trading_day(clock.date())
              or not (MARKET_OPEN_IST <= (clock.hour, clock.minute) < MARKET_CLOSE_IST)):
            reason = "strategy_batch_market_closed"
        if decision is not None:
            self._strategy_batch_decision(decision)
            de.put(decision, "strategy_batch_authority", {
                "authorized_date_ist": authority.get("authorized_date_ist"),
                "checked_at": clock.isoformat(), "mode": mode},
                "Same authorized IST date, continuous market session, non-intraday segment",
                passed=reason is None, reason=reason or "Dated owner authority valid")
        if reason:
            raise ValueError(reason)

    def _strategy_batch_quote_ok(self, pick, now, *, require_request=False):
        """A batch cannot fill on legacy unknown adapters or an aged quote."""
        quote = pick.get("quote_evidence") or {}
        ticker = pick["ticker"]
        batch = qe.QuoteBatch({ticker: quote.get("price")}, evidence={ticker: quote})
        observation = qe.observation(batch, ticker, now)
        from zoneinfo import ZoneInfo
        received = qe.utc(observation.get("received_at")) if observation.get("received_at") else None
        provider = qe.utc(observation.get("provider_at")) if observation.get("provider_at") else None
        clock = qe.utc(now)
        receipt_proved = bool(received and received <= clock and
            (provider is None or provider <= clock) and
            received.astimezone(ZoneInfo("Asia/Kolkata")).date() ==
            clock.astimezone(ZoneInfo("Asia/Kolkata")).date())
        if require_request:
            requested = qe.utc(pick.get("_strategy_batch_quote_requested_at")) if pick.get("_strategy_batch_quote_requested_at") else None
            recorded_request = qe.utc(observation.get("execution_request_started_at")) if observation.get("execution_request_started_at") else None
            receipt_proved = bool(receipt_proved and requested and
                                  recorded_request == requested and
                                  requested <= received <= clock)
        # Keep the router's existing execution policy (including completed
        # minute expiry). This exception does not invent another age limit.
        ok = qe.executable(batch, ticker, now) and receipt_proved
        if pick.get("decision") is not None:
            de.put(pick["decision"], "strategy_batch_quote", observation,
                   ("Executable quote received from this candidate's new execution request"
                    if require_request else
                    "Existing executable quote policy and proved same-session receipt timestamp"),
                   passed=ok, reason="Fresh quote required for this owner batch")
        return ok

    def _strategy_batch_execution_quote(self, pick):
        """Fetch this candidate again before sizing; never reuse the scan LTP.

        A same-day receipt proves when a provider answered, not that an old
        quote remains executable hours later. Bound the receipt to this new
        request instead of adding an unrelated global age threshold.
        """
        self._strategy_batch_guard(decision=pick.get("decision"))
        self._check_entry_persistence(pick.get("decision"))
        started = qe.utc(datetime.utcnow())
        pick["_strategy_batch_quote_requested_at"] = started.isoformat()
        try:
            quotes = routed_fetch_quotes([pick["ticker"]], upstox_client=self.broker)
        except Exception as exc:
            pick["quote_evidence"] = qe.make(None, "unavailable", datetime.utcnow(),
                reason="Execution quote request failed", execution_request_started_at=started.isoformat())
            if pick.get("decision") is not None:
                pick["decision"]["quote"] = copy.deepcopy(pick["quote_evidence"])
                de.put(pick["decision"], "strategy_batch_execution_quote", pick["quote_evidence"],
                       "New executable quote before sizing", passed=False,
                       reason="Request failed: " + type(exc).__name__)
            raise ValueError("strategy_batch_quote_refresh_failed") from exc
        checked = datetime.utcnow()
        observation = qe.observation(quotes, pick["ticker"], checked)
        observation["execution_request_started_at"] = started.isoformat()
        pick["quote_evidence"] = observation
        if pick.get("decision") is not None:
            pick["decision"]["quote"] = copy.deepcopy(observation)
        # A slow provider must not let a saved scan clock place a late order.
        self._strategy_batch_guard(decision=pick.get("decision"))
        quote_ok = self._strategy_batch_quote_ok(pick, checked, require_request=True)
        quote_ok = (quote_ok and isinstance(quotes, qe.QuoteBatch)
                    and quotes.get(pick["ticker"]) == observation.get("price"))
        if pick.get("decision") is not None:
            de.put(pick["decision"], "strategy_batch_execution_quote", observation,
                   "New executable quote received after this candidate's request began",
                   passed=quote_ok, reason="Sizing and fill use this returned price; no earlier-price fallback")
        if not quote_ok:
            raise ValueError("strategy_batch_quote_unavailable_or_stale")
        # Retain the request proof when the normal sizing loop observes it.
        return qe.QuoteBatch({pick["ticker"]: quotes[pick["ticker"]]},
                             evidence={pick["ticker"]: observation})

    def scan_universe(self, history_period: str = "6mo") -> tuple:
        """Which tickers today's scan reads, and how much history.

        Extracted from scan() 2026-08-20 (unchanged logic + one new branch)
        so the selection is testable on its own. Priority in momentum mode:
          1. cfg.custom_universe — OWNER ORDER 2026-08-20 ("reduce the
             universe to 50 share only but all fresh"): the exact list, no
             rotation, scanned in full every day. Held names always ride
             along so exits/correlation keep their history.
          2. the rotating full-NSE bucket (P1, evidence-earned breadth).
          3. Nifty 200 when full_universe_scan is off.
        The owner blocklist applies to EVERY branch — a banned name cannot
        enter via the custom list either.
        """
        cfg = self.cfg
        held = list(self.portfolio.positions.keys())
        custom = tuple(getattr(cfg, "custom_universe", ()) or ())
        # REVIEW FIX (PR #68): the custom list applies to EVERY mode,
        # not only momentum — the 09:20 rotation also runs short/swing/
        # positional, each of which can OPEN positions, so a momentum-only
        # restriction would have let the other three passes buy outside the
        # owner's 50 and overwrite /scan with off-list results. "Reduce the
        # universe to 50" means the app's universe, not one mode's.
        if custom and cfg.mode != "nifty200_momentum":
            universe = list(dict.fromkeys(held + list(custom)))
            try:
                from .universes import apply_blocklist, drop_fund_units
                universe = apply_blocklist(
                    universe, self.portfolio.positions.keys(),
                    getattr(cfg, "ticker_blocklist", ()))
                # 2026-10-16: fund units (INF ISIN) are not stocks — see
                # universes.drop_fund_units. Held ones stay for their exits.
                universe = drop_fund_units(universe,
                                           self.portfolio.positions.keys())
            except ImportError:
                pass
            return universe, history_period
        # v5: nifty200_momentum mode needs 2 years of history for the
        # momentum_score() to be valid.
        # P1 (search v2.1 evidence, user-approved 2026-07-19): momentum's
        # edge lives at BREADTH — scan the FULL 2,376 NSE universe via the
        # deterministic rotating bucket (~50 fresh names/day, complete
        # coverage each cycle) instead of only Nifty 200. Held tickers are
        # always included so exits/correlation keep their history. The live
        # liquidity + min-value gates do the tradability filtering the
        # close-only research panel could not.
        if cfg.mode == "nifty200_momentum":
            history_period = "2y"
            try:
                if custom:
                    universe = list(dict.fromkeys(held + list(custom)))
                elif getattr(cfg, "full_universe_scan", False):
                    from .universes import (NIFTY_200_TICKERS,
                                            load_full_universe,
                                            rotating_bucket)
                    full = load_full_universe()
                    if full:
                        bucket = rotating_bucket(
                            full, 50, datetime.utcnow().date().toordinal())
                    else:
                        bucket = NIFTY_200_TICKERS
                    universe = list(dict.fromkeys(held + bucket))
                else:
                    from .universes import NIFTY_200_TICKERS
                    universe = NIFTY_200_TICKERS
            except ImportError:
                universe = cfg.universe
        else:
            universe = cfg.universe
        # Owner blocklist (2026-07-21): banned names never enter any scan
        # path; held ones stay visible so exits keep working.
        try:
            from .universes import apply_blocklist, drop_fund_units
            universe = apply_blocklist(
                universe, self.portfolio.positions.keys(),
                getattr(cfg, "ticker_blocklist", ()))
            universe = drop_fund_units(universe,
                                       self.portfolio.positions.keys())
        except ImportError:
            pass
        return universe, history_period

    def _intraday_universe(self, universe: list, history: dict) -> tuple:
        """The names the intraday pass reads, and how many it chose from.

        OWNER ORDER 2026-11-26 (question 11, default approved): "a fixed list
        of about 100 most-traded stocks, all read every pass". The scan list
        (~850-1,200 names) shared 119 five-minute fetch slots, so each stock
        was seen about once in ten passes and its bars were rarely fresh.

        Rule: rank the scan list by MEDIAN rupee turnover (close x volume)
        over the last 20 stored daily bars — the same rupee measure the
        liquidity gate and the weekly rebuild use — and keep the top
        `cfg.intraday_universe_size`. Names already held are left out (they
        cannot be bought again; their exits run in refresh()). A list that
        already fits is returned unchanged. A name with no daily history
        cannot be ranked: it only fills a slot the ranked names leave empty,
        in scan-list order, so a missing daily file never empties the pass.
        The list is never longer than the fetch cap allows with the
        benchmark. 0 = the whole list (old rule). Returns (names, pool_size).
        """
        cfg = self.cfg
        pool = list(universe)
        try:
            size = int(getattr(cfg, "intraday_universe_size", 0) or 0)
        except (TypeError, ValueError):
            size = 0
        if size <= 0:
            return pool, len(pool)
        from .data import MAX_NETWORK_FALLBACK
        size = min(size, max(1, int(MAX_NETWORK_FALLBACK) - 1))
        if len(pool) <= size:
            return pool, len(pool)
        held = set(self.portfolio.positions.keys())
        ranked, unranked = [], []
        for t in pool:
            if t in held:
                continue
            value = 0.0
            df = (history or {}).get(t)
            try:
                if df is not None and not df.empty:
                    turn = (df["Close"].astype(float) * df["Volume"].astype(float)).tail(20).dropna()
                    if not turn.empty:
                        value = float(turn.median())
            except (KeyError, TypeError, ValueError):
                value = 0.0
            if value > 0:
                ranked.append((-value, t))
            else:
                unranked.append(t)
        ranked.sort()
        names = [t for _, t in ranked[:size]]
        names += unranked[:max(0, size - len(names))]
        return names, len(pool)

    def scan(self, history_period: str = "6mo", *, side_pass: bool = False) -> ScanResult:
        """One selection pass for the category in `cfg.mode`.

        `side_pass=True` is the 5-minute Intraday pass the scheduler runs
        while the app's own mode is another category (owner order
        2026-11-26: "scan every 5 minutes all session, whatever the mode").
        It is the SAME selection and the SAME gates, and it may open Intraday
        positions. What it leaves alone, so every other screen and segment
        behaves exactly as before:
          * the Scan page / dashboard record of the last category pass
            (last_scan*, scan_matrix, scan_history, shadow book);
          * Ocean entries and rotation selling — those keep their 09:20 and
            14:30 slots and are not multiplied by 66 passes a day;
          * the journal: one INTRADAY_PASS summary line plus a full decision
            record for every stock that cleared its score and was bought or
            refused — not one "not selected" record per stock per pass
            (RUN-20261126-01: scan decisions are already 94% of a journal
            that filled the database)."""
        if side_pass and self.cfg.mode != "intraday":
            raise ValueError("side_pass is the intraday 5-minute pass only")
        self.square_off_intraday()  # overdue exits precede slow history/scoring
        # Row S13 review (9 Dec, round 3): a scan holds the mode lock, so the
        # 15:25 square-off job waits for it; a long pass squares off itself
        # when an intraday deadline that lay ahead at its start passes.
        scan_next_due = self._next_intraday_deadline()

        def _watch_deadline() -> None:
            # Cheap (a clock read) until the deadline passes; then one sweep.
            nonlocal scan_next_due
            scan_next_due = self._sweep_if_crossed(scan_next_due)
        cfg = self.cfg

        def _context_line(entry: dict) -> None:
            # Market-context lines that EVERY pass repeats while their
            # condition holds (festival window, VIX re-entry, brake off, IFR
            # fired today). The 09:20 and 14:30 rotations write them as
            # before. A 5-minute side pass must not add up to 66 copies a
            # day — CORRECTION_VIX_REENTRY is also pushed to the phone.
            if not side_pass:
                self.portfolio.decision_journal.append(entry)

        def _daily_reading(name: str, load):
            # FII/DII flows and the market regime are built from DAILY data:
            # one figure a day. An ordinary pass reads them fresh, as always.
            # The side pass reuses a reading for SIDE_DAILY_REUSE_S instead
            # of asking NSE and the index feed again every five minutes
            # (each live flow read alone can wait 20 s on a blocked feed).
            return self._side_reuse(name, load) if side_pass else load()

        universe, history_period = self.scan_universe(history_period)
        # Daily bars do not change inside a session, so the 5-minute side
        # pass loads the daily panel once and reuses it (_side_daily_panel).
        # Loading ~850 names of 6-month history — and retrying up to 120
        # slow downloads for names the store holds stale — every five
        # minutes would hold the mode lock the 30-minute exit pass needs.
        daily = self._side_daily_panel(universe, history_period) if side_pass else None
        if daily is not None:
            history, cover, bench = daily
        else:
            with network_time_limit(SCAN_FETCH_LIMIT_S):
                history = fetch_daily(universe, period=history_period)
            # 2026-09-11: fetch_daily is store-first and BOUNDS its network
            # fallback, so a scan can legitimately cover fewer names than it
            # asked for while the store fills. Say so in the journal rather
            # than letting a 1,200-name universe read as fully scanned when
            # 170 names were seen — the lying-screen fault class. Captured
            # before the benchmark fetch below overwrites the stats.
            from .data import LAST_FETCH_STATS as _fs
            cover = dict(_fs)
            self._journal_fetch_time_limit(cover, side_pass)
            bench = fetch_daily([cfg.benchmark], period=history_period).get(cfg.benchmark)
            if side_pass:
                self._side_daily_keep(universe, history_period, history, cover, bench)
        _watch_deadline()                                          # the fetch may have crossed 15:25
        # Owner order 2026-11-26: the index-versus-typical-stock gap, read
        # once a pass by the Momentum scan (two years of bars for the whole
        # list are in hand here). Display only — nothing below reads it.
        if cfg.mode == MOMENTUM_MODE and not side_pass:
            self._store_market_gap(history, bench)
        # Daily panels retain their daily purpose: liquidity, breadth, regime,
        # damage and risk sizing. Intraday signals have a separate validated path.
        # RUN-20261125-01 (owner order 2026-11-26): the signal inputs — the
        # 5-minute bars for the intraday pass, and each stock's decision
        # record built from them — are prepared by ONE step. Daily categories
        # run it here, exactly where it always ran. The intraday pass runs it
        # immediately before scoring instead (below): on 25 Nov the bars were
        # fetched here, about 19 minutes of market/book work followed, and
        # every bar was past its 6-minute validity when scoring began — 0 of
        # 1,133 stocks scored, twice. Nothing between here and the scoring
        # loop reads these inputs, so only the moment of the fetch changes.
        # The whole scan list keeps feeding the market-wide readings (sector
        # heat, Ocean's search, structural flags) exactly as before; only the
        # names that are FETCHED AND SCORED on 5-minute bars are narrowed.
        scan_pool = list(universe)
        stage = {"started": time.monotonic()}
        if cfg.mode == "intraday":
            universe, intraday_pool = self._intraday_universe(universe, history)
        else:
            intraday_pool = None

        def _prepare_signal_inputs():
            signal_history, signal_bench = history, bench
            intraday_details = {}
            if cfg.mode == "intraday":
                from .data import MAX_NETWORK_FALLBACK
                offset = (self.portfolio.intraday_data_status or {}).get("next_offset", 0)
                stage["fetch_started"] = time.monotonic()
                signal_history, intraday_details = idata.fetch(
                    [cfg.benchmark] + list(universe), cfg, self.broker, datetime.utcnow(),
                    offset=offset, priority=[cfg.benchmark])
                stage["fetch_done"] = time.monotonic()
                signal_bench = signal_history.get(cfg.benchmark)
                signal_history = {t: f for t, f in signal_history.items() if t != cfg.benchmark}
                self.portfolio.intraday_data_status = {
                    "at": intraday_details.get(cfg.benchmark, {}).get("asof", de.stamp()),
                    "interval": "5m", "asked": len(universe),
                    "pool": intraday_pool,
                    "list_rule": (f"top {len(universe)} of {intraday_pool} by median rupee turnover, last 20 daily bars"
                                  if intraday_pool and intraday_pool > len(universe) else "whole scan list"),
                    "ready": sum(t in signal_history for t in universe),
                    "next_offset": (offset + max(0, MAX_NETWORK_FALLBACK - 1)) % max(1, len(universe)),
                    "request_cap": MAX_NETWORK_FALLBACK, "deadline_seconds": idata.FETCH_BUDGET_SECONDS,
                    "windows": ib.window_description(cfg),
                    "benchmark": intraday_details.get(cfg.benchmark),
                    "rows": {t: intraday_details[t] for t in universe}}
            decisions = {t: de.new(t, cfg.mode, "scan", datetime.utcnow(), signal_history.get(t))
                         for t in universe}
            for decision in decisions.values():
                self._strategy_batch_decision(decision, "scan")
            context_inputs = ci.prepare(universe, cfg, datetime.utcnow(), client=self.broker)
            for t, d in decisions.items():
                d["market_context"] = ci.observation(context_inputs, t, signal_history.get(t), signal_bench, cfg, datetime.utcnow())
                h = signal_history.get(t)
                info = intraday_details.get(t)
                de.put(d, "history", len(h) if h is not None else None,
                       "completed current-session 5m bars with full lookback" if info else "usable daily history",
                       state="passed" if h is not None and not h.empty else "unavailable",
                       reason=info["reason"] if info else "Actual scan path uses daily bars")
                d["benchmark"] = {"ticker": cfg.benchmark, **(intraday_details.get(cfg.benchmark) or de.bar_context(signal_bench))}
                if info:
                    d["bar"] = de.clean(info)
                    d["daily_context"] = de.bar_context(history.get(t))
                    d["windows"] = ib.window_description(cfg)
                    de.put(d, "intraday_data", info, "completed, aligned, current session, contiguous required window",
                           state="passed" if info["status"] == "ready" else "unavailable", reason=info["reason"])
            return signal_history, signal_bench, intraday_details, decisions, context_inputs

        if cfg.mode != "intraday":
            (signal_history, signal_bench, intraday_details,
             decisions, context_inputs) = _prepare_signal_inputs()
        if cover.get("asked") and cover.get("covered", 0) < cover["asked"]:
            self._journal_once_a_day("SCAN_COVERAGE_SHORT", datetime.utcnow(), {
                "asked": cover["asked"], "covered": cover["covered"],
                "from_store": cover.get("from_store"),
                "from_network": (cover.get("from_upstox", 0)
                                 + cover.get("from_yahoo", 0)),
                "not_fetched_cap": cover.get("not_fetched_cap"),
                "why": (f"Scanned {cover['covered']} of {cover['asked']} names "
                        f"({cover.get('from_store', 0)} from the stored "
                        f"history, "
                        f"{cover.get('from_upstox', 0) + cover.get('from_yahoo', 0)}"
                        f" fetched). "
                        + (f"{cover['not_fetched_cap']} were left for the "
                           f"off-hours top-up so the scan window could close. "
                           if cover.get("not_fetched_cap") else "")
                        + (f"{cover['not_fetched_time']} were not reached "
                           f"within the 10-minute price-fetch limit. "
                           if cover.get("not_fetched_time") else "")
                        + ("" if (cover.get("not_fetched_cap")
                                  or cover.get("not_fetched_time")) else
                           "The rest had no usable history.")),
            })

        # v4: regime-aware. If Ocean is the active engine (panic/correction),
        # Everest is dormant. Either way we score everything so the UI shows
        # full ranking; only the entry-filtering changes per engine.
        regime = None
        try:
            from .regime import fetch_regime
            # FIX (2026-07-12): wire real FII/DII net into the regime. Live NSE
            # feed 403s from cloud → committed data/fii_dii_cash.csv fallback.
            # classify() already treats FII net-selling < -1000 Cr as a
            # correction confirm; it was ALWAYS None before (never fed).
            fii_5d = None
            try:
                from .signals.flows import get_flows, fii_net_last_n_days
                fii_5d = fii_net_last_n_days(_daily_reading("flows", get_flows), n=5)
            except Exception as e:
                log.debug("FII flow fetch failed: %s", e)
            regime = _daily_reading(
                "regime", lambda: fetch_regime(fii_5d_net_override=fii_5d))
        except Exception as e:
            log.warning("Regime classification failed: %s", e)
            regime_feed_down_brake = self._sticky_regime_brake("failed")
        else:
            regime_feed_down_brake = False
        # XR-050 (2026-11-27). The C7 brake above lives in the `except`, but
        # fetch_regime catches its OWN fetch failure and RETURNS a permissive
        # neutral reading rather than raising — so on the COMMON failure
        # control took the `else` and the brake was switched off. A reading
        # that says it is not trustworthy is now treated exactly as no reading
        # at all: the same sticky brake, no write to last_regime, and the cash
        # reserve taken from the last regime we actually measured.
        #
        # OWNER'S CHOICE 2026-11-27, from an options card: "Keep yesterday's
        # reading until the feed answers" — declining "always take the
        # defensive side", which would have paused buying on a brief glitch.
        # With nothing stored at all (a fresh book) this carries on as before.
        regime_trusted = regime is not None and getattr(regime, "feed_ok", True)
        if regime is not None and not regime_trusted:
            if self._sticky_regime_brake("untrusted"):
                regime_feed_down_brake = True

        # v5: detect regime switch + persist + notify
        # XR-050: an UNTRUSTED reading must not be written here. One dead-feed
        # day used to overwrite a stored "panic" with "neutral", and the brake
        # then could not arm on the next dead-feed day either.
        if regime_trusted and regime.regime != self.portfolio.last_regime:
            entry = {
                "ts": datetime.utcnow().isoformat(),
                "prev": self.portfolio.last_regime,
                "new": regime.regime,
                "reason": regime.reasoning,
            }
            entry["said"] = False
            self.portfolio.regime_history.append(entry)
            try:
                from .alerts import notify_regime_switch
                notify_regime_switch(
                    self.portfolio.last_regime or "unknown",
                    regime.regime, regime.reasoning,
                )
            except Exception:
                pass
            self.portfolio.last_regime = regime.regime
        if regime_trusted and not side_pass:
            self._say_market_state(regime)

        # F2: festival/seasonal context — journaled so the ⚡card and the
        # journal show WHY seasonal names may be moving. Flag only, no alpha.
        # FIX (2026-07-12): `now` was referenced here but only defined ~150
        # lines later, so this block silently NameError'd every scan (festival
        # journaling never fired). Define it up front.
        now = datetime.utcnow()

        # Roll the daily loss-halt baseline at the day's FIRST engine action,
        # BEFORE _record_equity appends today's marks. Recheck fixes
        # (2026-07-27): rolling only inside refresh() meant (a) the 15:35 call
        # measured "daily" loss from today's own 14:30 mark — a one-hour
        # window — and (b) a kill-switch liquidation emptied the book, which
        # made refresh() early-return forever, so the tripped switch never
        # re-armed and all automatic buying stayed dead until a restart.
        # Roll after assembling the held-book marks below, before any new
        # equity point. Entry-only gaps cannot establish a new loss baseline.

        # AUDIT FIX A3 (2026-08-09): the -2% daily halt was EVALUATED only in
        # refresh() (15:35), so the 09:20 scan and the 14:30 top-up happily
        # bought on a day already past the halt — buy-at-2pm, force-sell-at-
        # 3:35 churn on exactly the worst days. Evaluate it here with live
        # marks on the held book; can_open then blocks every new entry with
        # "kill_switch_active". Retain earlier observed marks when a quote
        # is absent; never trip a halt on an entry-only valuation gap.
        # Owner order 2026-10-21 (BLSE): a held name's split must be absorbed
        # before the kill switch below marks the book on live quotes — a
        # halved quote on an unadjusted position reads as a crash.
        if self.portfolio.positions:
            self._absorb_corporate_actions("scan")
        held_now = list(self.portfolio.positions.keys())
        held_px: dict = {}
        if held_now:
            try:
                held_px = routed_fetch_quotes(held_now, upstox_client=self.broker)
            except Exception:
                held_px = {}
            # row S20: the price check sees these exact quotes (with their
            # evidence) before the kill switch marks the book on them
            if held_px:
                # an empty answer (an outage) is no evidence about any holding
                self._absorb_corporate_actions("scan_quotes", held_px, asked=held_now)
        # kept as a QuoteBatch (review of 15 Dec): its evidence lets
        # _freshest_marks drop a non-executable 1-minute candle, as refresh does
        held_px = qe.select(held_px or {}, lambda t, value: pm.positive_price(value) is not None)
        risk_marks = self._freshest_marks(held_px, history)
        marks_ready = self._risk_marks_ready(risk_marks, now)
        if (marks_ready or self.portfolio.equity_history
                or self.portfolio.risk_day == now.date().isoformat()):
            self._roll_risk_day(self.portfolio.equity(risk_marks), now)
        if held_now:
            if marks_ready and self.risk.check_kill_switch(self.portfolio.equity(risk_marks)):
                if not self.portfolio.risk_day_killed:
                    self.portfolio.decision_journal.append({
                        "ts": now.isoformat(), "action": "KILL_SWITCH_SCAN",
                        "why": (f"Daily loss past {self.cfg.daily_loss_halt_pct:.1%} "
                                "at scan time — new entries blocked for the day."),
                    })
                self.portfolio.risk_day_killed = True
        elif self.risk.check_kill_switch(self.portfolio.equity({})):
            # empty book = all cash, equity is exact without quotes
            self.portfolio.risk_day_killed = True

        try:
            from .calendars import festival_context
            fest = festival_context(days=5)
            if fest:
                _context_line({
                    "ts": now.isoformat(),
                    "action": "CONTEXT",
                    "festival": fest,
                    "why": f"Festival window active: {fest} — seasonal demand context.",
                })
        except Exception as e:
            log.debug("Festival context skipped: %s", e)

        # P2/B2: dynamic cash reserve — 0% in bull/neutral (deploy fully) but
        # correction/panic force protective cash back in.
        # XR-050: on an untrusted reading this took the fallback's "neutral"
        # and set the reserve to 0% — losing Rs 1 crore of protective cash in
        # a correction and Rs 2 crore in a panic, on exactly the days a feed
        # is most likely to be down. It now reads the last regime that was
        # actually measured; with nothing stored it leaves the reserve alone.
        reserve_regime = (regime.regime if regime_trusted
                          else (self.portfolio.last_regime or None))
        if reserve_regime:
            try:
                from .risk_v2 import dynamic_cash_reserve_pct
                cfg.cash_reserve_pct = dynamic_cash_reserve_pct(
                    reserve_regime, floor=0.0,
                )
            except Exception:
                pass

        # v5: alternative scoring path for nifty200_momentum mode
        n200_scorer = None
        if cfg.mode == "nifty200_momentum":
            try:
                from .strategies.nifty200_momentum import momentum_score as n200_scorer
            except ImportError:
                n200_scorer = None

        # v5: build shared scoring context (FII tide + hot sectors) once per scan
        fii_score = None
        try:
            from .signals.flows import (
                get_flows, fii_flow_score, fii_net_last_n_days,
            )
            flows = _daily_reading("flows", get_flows)   # live NSE -> committed CSV, staleness-guarded
            fii_5d = fii_net_last_n_days(flows, n=5)
            # pass how many days the sum really covers — the live endpoint
            # returns ONE day, so an un-normalised 5-day threshold would read a
            # strong single day as a weak week (fixed 2026-07-31)
            fii_score = fii_flow_score(fii_5d, days=min(len(flows or []), 5) or 5)
        except Exception as e:
            log.debug("FII scoring context skipped: %s", e)

        try:
            hot_sectors = compute_hot_sectors(
                {t: history[t] for t in scan_pool if t in history},
                cfg.sector_map, cfg,
            )
        except Exception:
            hot_sectors = set()

        set_scoring_context(fii_score=fii_score, hot_sectors=hot_sectors)

        if cfg.mode == "intraday":
            # Fetch the 5-minute bars NOW, with scoring as the very next step.
            (signal_history, signal_bench, intraday_details,
             decisions, context_inputs) = _prepare_signal_inputs()

        ranked: List[dict] = []
        floor = er.floor_of(cfg)               # the segment's own, or the one put to use in 'New strategy'
        for t in universe:
            _watch_deadline()                  # scoring ~1,200 names can cross 15:25
            if t not in signal_history or signal_history[t].empty:
                continue
            if cfg.mode == "intraday":
                score, components, intraday_diag = isc.compute(
                    t, signal_history[t], signal_bench, signal_history, cfg, datetime.utcnow())
                decisions[t]["intraday_score"] = intraday_diag
                if score is None:
                    de.put(decisions[t], "score", state="unavailable", reason=intraday_diag["reason"])
                    continue
                reasoning = reasoning_text(components, score, weights_for(cfg.mode))
                reasoning += " Completed 5m bars; rolling windows recorded in evidence."
            elif n200_scorer is not None:
                ms = n200_scorer(history[t]["Close"])
                if ms is None:
                    de.put(decisions[t], "score", threshold=floor,
                           state="unavailable", reason="Insufficient momentum history")
                    continue
                # C1: blend a value/quality tilt (low-vol + liquidity) into the
                # momentum rank so the book isn't 100% high-beta leaders.
                from .quality import quality_score, blend_scores
                q = quality_score(history[t]["Close"], history[t].get("Volume"))
                b = getattr(cfg, "quality_blend_pct", 0.0)
                score = blend_scores(ms, q, b)
                components = {"momentum": round(ms, 1), "quality": round(q, 1)}
                reasoning = (
                    f"MOM {ms:.0f} + QUALITY {q:.0f} (blend {int(b*100)}%) = {score:.0f}"
                )
            else:
                score, components = compute_score(t, history[t], bench, history,
                                                  cfg, mode=cfg.mode)
                from .scoring import weights_for as _wf
                reasoning = reasoning_text(components, score, _wf(cfg.mode))
            de.put(decisions[t], "score", score, floor, passed=score >= floor)
            decisions[t]["components"] = de.clean(components)
            decisions[t]["multi_formula_interval"] = "1d"
            from .scoring import weights_for as evidence_weights
            decisions[t]["weights"] = de.clean({"momentum": 1-b, "quality": b} if n200_scorer is not None else evidence_weights(cfg.mode))
            with de.capture(decisions[t]):
                timing_pass, timing_diag = timing_ok(signal_history[t], cfg)
            # Owner decision 2026-11-26: the two volume gates as separate
            # readings on the bars this pass scores on. A reading only; what
            # each one may refuse is decided in the pick loop below.
            try:
                vol_gates = volume_gates(signal_history[t], cfg)
            except Exception:
                log.exception("volume gates failed for %s", t)
                vol_gates = None
            # OWNER ORDER 2026-09-11 ("go with these formula" / "ash08 68"):
            # every scanned name carries the ASH08 and AshStocks verdicts
            # beside our own. Computed HERE, where the history is already in
            # hand, so the pages cost one dict lookup and no refetch. Pure
            # function; a failure costs the extra columns, never the scan.
            try:
                from .multi_formula import evaluate as _mf_evaluate
                multi = _mf_evaluate(history[t]["Close"], score, floor)
            except Exception:
                log.exception("multi-formula view failed for %s", t)
                multi = None
            ranked.append({
                "ticker": t,
                "decision": decisions[t],
                "score": score,
                "components": components,
                "timing_pass": timing_pass,
                "timing_diag": timing_diag,
                "volume_gates": vol_gates,
                "reasoning": reasoning,
                "multi": multi,
                "last_close": float(signal_history[t]["Close"].iloc[-1]),
                # Carried so _target_for can read the name's own ATR without
                # a second fetch. Never serialised into the portfolio.
                "history": signal_history[t],
                "risk_history": history.get(t),
            })
        ranked.sort(key=lambda r: -r["score"])
        # Owner decision 2026-11-26: the 20-session rank is a COLUMN on the
        # Scan page, written onto the view each row already carries. Nothing
        # below reads it; a failure costs the column, never the scan.
        # Rows A20 / A21: the 5-minute pass ranks too, or a 'New strategy'
        # limit on the rank would refuse nothing in it.
        try:
            from .multi_formula import rank_mom20
            rank_mom20(ranked)
        except Exception:
            log.exception("20-session rank failed")
        stage["scored"] = time.monotonic()
        if cfg.mode == "intraday" and "fetch_done" in stage:
            # RUN-20261125-01 acceptance: record the stage timing. `scored
            # after` is the number that was ~19 minutes on 25 Nov; the bars
            # are valid for 6.
            self.portfolio.intraday_data_status["timing"] = {
                "before_fetch_s": round(stage["fetch_started"] - stage["started"], 1),
                "fetch_s": round(stage["fetch_done"] - stage["fetch_started"], 1),
                "scored_after_fetch_s": round(stage["scored"] - stage["fetch_done"], 1),
                "scored": len(ranked)}

        # Engine selection: which picks are eligible for entry today?
        everest_picks: List[dict] = []

        # P0/A2 — ABSOLUTE momentum filter (dual momentum): relative rank alone
        # buys the "least-bad faller" in a weak tape. In momentum mode a pick
        # must also have a positive 6-month return of its own.
        def _abs_mom_ok(t: str) -> bool:
            if cfg.mode != "nifty200_momentum":
                return True
            c = history[t]["Close"].dropna()
            return len(c) > 127 and float(c.iloc[-1]) > float(c.iloc[-127])

        # v4 correction playbook (user-approved 2026-07-21): in a correction
        # the brake holds UNTIL the VIX crushes to <=75% of its recent spike
        # peak — the tested V-recovery signal (docs/archive/PARAM_SEARCH_V4.md:
        # +24% COVID, +7.3% 2022, +2.0% current episode; never fires in
        # mild corrections, so cash remains the default stance).
        vix_reentry = False
        if (regime is not None and not regime.everest_active
                and getattr(cfg, "correction_vix_reentry", False)):
            episode_start = None
            try:
                from .regime import correction_episode_start, vix_crush_ok
                # The v4 study measured the VIX peak from the START of the
                # correction (Nifty's current run below its 200-DMA), not
                # over a fixed window (owner order 2026-10-02, audit item 4).
                nif = fetch_daily([cfg.benchmark], period="2y").get(cfg.benchmark)
                if nif is not None and not nif.empty:
                    episode_start = correction_episode_start(nif["Close"])
                vixd = fetch_daily(["^INDIAVIX"], period="2y").get("^INDIAVIX")
                if (episode_start is not None and vixd is not None
                        and not vixd.empty):
                    vix_reentry = vix_crush_ok(vixd["Close"],
                                               since=episode_start)
            except Exception as e:
                log.warning("VIX-crush check failed: %s", e)
            if vix_reentry:
                _context_line({
                    "ts": now.isoformat(), "action": "CORRECTION_VIX_REENTRY",
                    "episode_start": str(getattr(episode_start, "date",
                                                 lambda: episode_start)()),
                    "why": ("Correction regime, but India VIX has crushed to "
                            "<=75% of its peak since this correction began "
                            "— the v4-tested V-recovery signal. Momentum "
                            "entries re-enabled."),
                })

        # Everest: usual momentum + timing rules. Active in bull/neutral —
        # and in correction once the VIX-crush re-entry signal fires.
        # AUDIT FIX C7: with the feed down, the last known correction/panic
        # keeps the brake on (regime_feed_down_brake) instead of failing open.
        # XR-050: `regime is not None` let the fallback's everest_active=True
        # lift the entry block a true PANIC reading would have applied.
        everest_ok = (regime.everest_active if regime_trusted
                      else not regime_feed_down_brake)
        # OWNER ORDER 2026-08-09 ("take risk on 200 DMA" -> brake fully
        # off): with correction_brake_enabled False, the CORRECTION regime
        # alone no longer blocks entries. PANIC still does, and a dead
        # regime feed still brakes (C7) — this override needs a live
        # reading that says "correction", never a guess.
        brake_off = (regime_trusted and regime.regime == "correction"
                     and not getattr(cfg, "correction_brake_enabled", True))
        if brake_off and not everest_ok:
            _context_line({
                "ts": now.isoformat(), "action": "CORRECTION_BRAKE_OFF",
                "why": ("Correction regime (Nifty < 200DMA) but the owner "
                        "has switched the brake off (2026-08-09 order) — "
                        "momentum entries proceed under all other gates."),
            })
        # OWNER-SWITCHED three-formula filter (2026-09-11). DEFAULT OFF: the
        # committed measurement (research/ash_formula_study/) says ASH08's
        # floor removes 3% of our candidates and AshStocks' live rule scored
        # negative in both halves, so the evidence sets the default and the
        # owner sets the switch. Fails open on unjudgeable names.
        def _multi_blocks(r: dict) -> Optional[str]:
            enabled = getattr(cfg, "multi_formula_gate", False)
            if not enabled:
                de.put(r["decision"], "multi_formula", state="skipped", reason="Owner switch off")
                return None
            from .multi_formula import gate_blocks
            blocked = gate_blocks(r.get("multi"))
            de.put(r["decision"], "multi_formula", r.get("multi"), "configured three-formula rules",
                   state="unavailable" if r.get("multi") is None else None,
                   passed=not blocked, reason=blocked or "Unknown inputs retain existing fail-open policy")
            return blocked

        # Collected here, reported below: `skipped` and `now` are not bound
        # until the entry section further down this method.
        multi_blocked: List[dict] = []
        rule_blocked: List[dict] = []               # rows A20 / A21
        # Volume Gate 2 (the spike) refuses a buy only in the segments the
        # owner named — Intraday. Names it stops are reported below with the
        # other refusals and counted in the pass summary.
        spike_blocks = gate2_blocks(cfg)
        volume_blocked: List[str] = []
        for d in decisions.values():
            de.put(d, "regime", {"reading": regime.regime if regime else None,
                "last_known": self.portfolio.last_regime, "vix_reentry": vix_reentry,
                "brake_off": brake_off, "feed_down_brake": regime_feed_down_brake},
                "Everest active or approved override",
                state="unavailable" if regime is None else None,
                passed=everest_ok or vix_reentry or brake_off,
                reason="Existing last-known regime policy" if regime is None else "")
        if everest_ok or vix_reentry or brake_off:
            everest_picks = []
            for r in ranked:
                if not (r["score"] >= floor and r["timing_pass"]):
                    continue
                if r["score"] <= cfg.min_score_to_enter and floor < cfg.min_score_to_enter:
                    r["new_floor"] = True              # let in by 'New strategy' alone
                if spike_blocks:
                    spike = (r.get("volume_gates") or {}).get("gate2") or {}
                    spike_ok = spike.get("ok")
                    de.put(r["decision"], "volume_spike", spike.get("ratio"), spike.get("need"),
                           passed=bool(spike_ok),
                           state="unavailable" if spike_ok is None else None,
                           reason=("Latest bar's volume against the mean of the "
                                   f"{int(getattr(cfg, 'volume_gate2_lookback', 20))} bars before it; "
                                   "required in this segment"))
                    if not spike_ok:
                        volume_blocked.append(r["ticker"])
                        continue
                abs_ok = _abs_mom_ok(r["ticker"])
                daily = history.get(r["ticker"])
                close = daily["Close"].dropna() if daily is not None else None
                abs_value = float(close.iloc[-1] / close.iloc[-127] - 1) if close is not None and len(close) > 127 else None
                de.put(r["decision"], "absolute_momentum", abs_value, 0,
                       state="skipped" if cfg.mode != MOMENTUM_MODE else "unavailable" if abs_value is None else None,
                       passed=abs_ok, reason="126-session own return; positive required only in Momentum")
                if not abs_ok:
                    continue
                rule = self._entry_rule_refusing(r, abs_ok, signal_history.get(r["ticker"]))
                if rule:
                    rule_blocked.append({"ticker": r["ticker"], "rule": rule})
                    continue
                blocked = _multi_blocks(r)
                if blocked:
                    multi_blocked.append({
                        "ticker": r["ticker"], "reason": blocked,
                        "score": round(float(r["score"]), 1)})
                    continue
                everest_picks.append(r)

        # Node 9, moved up 2026-08-26: the canonical damage reading now
        # computes BEFORE pick assembly so Ocean's rail 2 reads TODAY'S
        # panel, not yesterday's. Same panel IFR reads, same store.
        canonical = None
        try:
            from .internals import damage_reading
            canonical = damage_reading(history)
            if canonical is not None:
                canonical["computed"] = now.isoformat()
                self.portfolio.damage_store = canonical
        except Exception:
            pass

        # Ocean (owner approval 2026-08-26: "Approve as specced") — runs in
        # PARALLEL with Everest in every regime. Its four crash-guard rails
        # replace the momentum gates for dip entries; see _ocean_picks().
        ocean_picks = [] if side_pass else self._ocean_picks(regime, history, scan_pool, now)
        for pick in ocean_picks:
            d = pick.setdefault("decision", de.new(pick["ticker"], cfg.mode, "ocean", now, history.get(pick["ticker"])))
            self._strategy_batch_decision(d, "ocean")
            d['market_context'] = ci.observation(context_inputs, pick['ticker'],
                signal_history.get(pick['ticker']), signal_bench, cfg, datetime.utcnow())
            decisions[pick["ticker"] + ":ocean"] = d

        picks = everest_picks

        # A3 breadth gate (owner-ordered wire, 2026-07-27; KEPT ON by owner
        # choice 2026-08-26): when half the panel is below its own 200DMA,
        # relative rank is picking least-bad fallers — block new MOMENTUM
        # entries this scan. Ocean picks are exempt BY DESIGN: a dip engine
        # exists exactly for fallen markets, where breadth is always low —
        # gating it here would mean Ocean could never buy at all; its own
        # four rails are its gate. Exits are never touched.
        entries_blocked = False
        breadth_trace = de.new("market", cfg.mode, "context", now)
        breadth_blocked = False
        if picks:
            with de.capture(breadth_trace):
                breadth_blocked = self._breadth_gate_blocks(history, now, n_picks=len(picks), bypass=vix_reentry)
            for pick in picks:
                gate = breadth_trace["gates"].get("breadth")
                if gate:
                    pick["decision"]["gates"]["breadth"] = copy.deepcopy(gate)
                else:
                    de.put(pick["decision"], "breadth", breadth_blocked, False,
                           state="unavailable", reason="Gate returned without input diagnostics")
        if picks and breadth_blocked:
            picks = []
            entries_blocked = True
        elif not picks:
            # S-8: no momentum pick today still owes the later passes a
            # reading (a failure here only costs the cache, never the scan).
            try:
                self._cache_breadth_today(history, now)
            except Exception as e:
                log.warning("breadth cache failed: %s", e)
        # stocks let in by a 'New strategy' floor come after every other pick
        picks = ([p for p in picks if not p.get("new_floor")] + ocean_picks
                 + [p for p in picks if p.get("new_floor")])

        # v4: HALT NEW ENTRIES around known binary events (elections, RBI, Budget).
        binary_event = None
        binary_event_available = True
        try:
            from .calendars import is_system_event_within
            binary_event = is_system_event_within(days=3)
        except Exception:
            binary_event_available = False

        # v4: Sector blacklist — drop picks in sectors that bled us historically.
        blacklist = set(getattr(cfg, "blacklisted_sectors", []) or [])
        kept = []
        for pk in picks:
            pk.setdefault("decision", de.new(pk["ticker"], cfg.mode, "ocean" if pk.get("ocean") else "scan", now, history.get(pk["ticker"])))
            self._strategy_batch_decision(pk["decision"], "ocean" if pk.get("ocean") else "scan")
            sec = cfg.sector_map.get(pk["ticker"], "Unknown")
            de.put(pk["decision"], "sector_blacklist", sec, sorted(blacklist),
                   state="skipped" if not blacklist else "unavailable" if sec == "Unknown" else None,
                   passed=sec not in blacklist, reason="Unmapped identity remains unknown")
            if sec not in blacklist:
                kept.append(pk)
        picks = kept

        # v4: Nifty trend gate — only enter if Nifty itself is trending (ADX > N).
        # Skips entries during chop where momentum strategies bleed.
        nifty_chop = False
        nifty_adx = None
        try:
            from .signals.technicals import adx as _adx
            if bench is not None and len(bench) > 30 and cfg.nifty_min_adx > 0:
                nifty_adx = _adx(bench["High"], bench["Low"], bench["Close"])
                if nifty_adx is not None and nifty_adx < cfg.nifty_min_adx:
                    nifty_chop = True
        except Exception:
            pass

        opened: List[str] = []
        opened_entry: dict = {}     # row S12: entry records captured at each open
        skipped: List[dict] = [
            {"ticker": t, "reason": "intraday_data_" + info["reason"]}
            for t, info in intraday_details.items()
            if t in universe and info["status"] != "ready"]
        now = datetime.utcnow()
        prices = {r["ticker"]: r["last_close"] for r in ranked}
        # AUDIT S-9: the book's equity (drawdown governor, sizing, equity
        # curve) is marked at the freshest price per held name — the live
        # quotes fetched at the top of this scan, else the stored close —
        # not at yesterday's scan close or the entry price.
        # held_px was already recorded at receipt above. Reusing the batch
        # here must not move that observation's clock forward during a scan.
        marks = self._freshest_marks({}, history, fallback=prices)
        marks_ready = self._risk_marks_ready(marks, now)

        # The owner's three-formula filter, if they have switched it on: say
        # on the page AND in the journal which names it removed, and why. A
        # gate that silently shrinks the buy list is the lying-screen class.
        for ticker in volume_blocked:
            skipped.append({"ticker": ticker, "reason": "volume_spike"})
        for b in rule_blocked:
            skipped.append({"ticker": b["ticker"], "reason": f"new_strategy: {er.words(b['rule'])}"})
        if rule_blocked:
            self._journal_once_a_day("NEW_STRATEGY_BLOCKED", now,
                {"mode": cfg.mode, "tickers": [b["ticker"] for b in rule_blocked][:40], "count": len(rule_blocked),
                 "why": f"{len(rule_blocked)} stock(s) cleared the score but not your New strategy limits in this segment (rows A20 / A21)."}, each="mode")
        for b in multi_blocked:
            skipped.append({"ticker": b["ticker"], "reason": b["reason"]})
            self._journal_once_a_day(
                "MULTI_FORMULA_BLOCKED", now,
                {"ticker": b["ticker"],
                 "why": (f"{b['ticker']} cleared AM07 ({b['score']} >= "
                         f"{floor:g}) but the owner's "
                         f"three-formula filter is ON and {b['reason']}.")})

        # Node 9: `canonical` was computed earlier this scan (moved before
        # pick assembly 2026-08-26 so Ocean's rail 2 reads today's panel);
        # the IFR journal below still writes it beside IFR's own numbers.

        # v6/v7: IFR check — DAMAGE_CLUSTER + TAIL_DAMAGE_RATIO (Q2-validated)
        ifr_snapshot = None
        try:
            from .ifr import check_damage_cluster
            # XR-041, the third door to the same place: this `except` used to
            # leave ifr_snapshot None, which _throttled_qty reads as
            # multiplier 1.0 — so a crash in the damage check LIFTED a
            # throttle that was already running, exactly like the thin-panel
            # branch did. A crash is not evidence that the crowd-fear window
            # has closed, so the saved dates decide instead.
            ifr_snapshot = check_damage_cluster(
                history, now=now,
                last_fire_date=self.portfolio.last_ifr_fire_date,
                ratio_last_fire_date=self.portfolio.last_ifr_ratio_fire_date,
            )
            self.portfolio.last_ifr_fire_date = ifr_snapshot.last_fire_date
            self.portfolio.last_ifr_ratio_fire_date = ifr_snapshot.ratio_last_fire_date
            if ifr_snapshot.fired_today:
                _context_line({
                    "ts": now.isoformat(),
                    "action": "IFR_SIGNAL_FIRED",
                    "which": list(ifr_snapshot.which_fired),
                    "cluster_fires_in_window": ifr_snapshot.fires_in_window,
                    "tail_down3_5d": ifr_snapshot.tail_down3_5d_today,
                    "cluster_threshold": ifr_snapshot.threshold_value,
                    "ratio_today": ifr_snapshot.ratio_today,
                    "ratio_threshold": ifr_snapshot.ratio_threshold,
                    "sizing_multiplier": ifr_snapshot.sizing_multiplier,
                    # Node 9 step 2: the canonical number beside IFR's own.
                    # IFR counts stocks with any single -3% DAY in 5 days;
                    # the owner's formula takes the worst 3-DAY return in
                    # 5 days. 60 days of these pairs decide step 3.
                    "canonical_tail_down3_5d": (
                        None if canonical is None else canonical["value"]),
                    "canonical_static_cluster": (
                        None if canonical is None
                        else canonical["static_cluster"]),
                    "canonical_q90_cluster": (
                        None if canonical is None
                        else canonical["q90_cluster"]),
                    "why": ifr_snapshot.reason,
                })
        except Exception:
            log.exception("IFR damage check failed; falling back to the saved "
                          "fire dates so an open throttle is not lifted")
            if ifr_snapshot is None:
                try:
                    from .ifr import held_throttle_snapshot
                    ifr_snapshot = held_throttle_snapshot(
                        now,
                        last_fire_date=self.portfolio.last_ifr_fire_date,
                        ratio_last_fire_date=self.portfolio.last_ifr_ratio_fire_date,
                        reason="damage check crashed",
                    )
                except Exception:
                    ifr_snapshot = None

        # v5: Update drawdown governor with current equity
        prev_dd_level = self.drawdown_gov.active_level
        # The scan reads the governor's halt/sizing; it never cuts (the cut
        # belongs to refresh). See _update_drawdown for the persisted peak.
        self._update_drawdown(prices, now, cut_allowed=False, marks=marks)
        # v5: notify on drawdown level escalation
        if self.drawdown_gov.active_level != prev_dd_level:
            try:
                from .alerts import notify_drawdown
                snap = self.drawdown_gov.snapshot()
                notify_drawdown(
                    snap["level"], snap["drawdown_pct"],
                    snap["peak"], snap["current"],
                )
            except Exception:
                pass

        # v5: Build correlation-gate state (returns of each open position)
        # AUDIT E (2026-08-09): vol_adjusted_qty was imported here and never
        # called — dead code that read as a live control. Deleted with the
        # rest of the never-wired vol-tier scheme.
        from .risk_v2 import (
            correlation_gate_blocks, daily_returns, passes_liquidity,
        )
        open_returns = {}
        for held in self.portfolio.positions:
            if held in history:
                r = daily_returns(history[held]["Close"])
                if r is not None:
                    open_returns[held] = r

        # v5: per-ticker earnings blackout — 3 days before a known event
        try:
            from .calendars import is_ticker_event_within
        except ImportError:
            is_ticker_event_within = None

        # AUDIT FIX A10 (2026-08-09): entries used to fill at YESTERDAY'S
        # close +5bps even with a live broker attached — every paper fill
        # ignored the overnight gap, so the 60-day verdict was measured on
        # fills nobody could get. One batched quote call for today's picks;
        # a pick with no live quote falls back to the prior close and the
        # BUY journal says which one was used (fill_source).
        live_fill_px: dict = {}
        if picks:
            try:
                live_fill_px = routed_fetch_quotes(
                    [pk["ticker"] for pk in picks], upstox_client=self.broker,
                )
                if live_fill_px is None:
                    live_fill_px = qe.QuoteBatch()
            except Exception as e:
                live_fill_px = qe.QuoteBatch()
                log.warning("fill quotes unavailable: %s", e)

        # OWNER ORDER 2026-09-10: "trade are prohibited from now after market
        # hours ... yes all block, but i can run the advisery to review buy,
        # watch and block list". Everything above this line is READ-ONLY —
        # scoring, gates, picks, the scan matrix, the journal — and still runs
        # at any hour so the owner can review. Nothing below it may trade.
        #
        # This closes the real hole: catchup_scan_if_missed gated on
        # is_trading_day(), the DAY and never the CLOCK, and fires ~2 minutes
        # after every boot — so a Render restart at 21:00 opened positions at
        # prices nobody could have traded at.
        if not self._trading_allowed(now):
            state = self._market_state(now)
            if not side_pass:
                self.portfolio.last_scan = now.isoformat()
            self._journal_once_a_day("MARKET_CLOSED_NO_ENTRY", now, {
                "market_state": state,
                "picks_held_back": [pk["ticker"] for pk in picks],
                "why": (f"Market is {state.replace('_', ' ')} — {len(picks)} "
                        f"pick(s) scored and shown for review, none bought. "
                        f"Owner order 2026-09-10: no trades outside "
                        f"09:15-15:30 IST on a trading day."),
            })
            for pk in picks:
                de.put(pk["decision"], "market_session", state, "open", passed=False)
                skipped.append({"ticker": pk["ticker"], "reason": f"market_{state}"})
            picks = []

        # AUDIT S-4 (owner: "go for next", 2026-10-02): the entry gates run in
        # TWO passes. Pass 1 (below) applies every gate that can refuse a pick
        # — macro halt, earnings blackout, chop, drawdown and loss halts,
        # already held, stale data, liquidity and correlation. Rotation
        # then funds ONLY the picks that cleared all of them, and pass 2 sizes
        # and opens. Before this, rotation ran first and could sell a
        # near-target position for a pick a later gate refused (on an RBI or
        # Budget week every pick is refused).
        # AUDIT F-9 (owner: "F9- write it", 2026-10-02): the measured-Kelly
        # check runs. One reading per scan, from the book's OWN closed trades
        # (trading/measured_kelly.py). ACTIVE caps each new entry's size;
        # NO_SAMPLE does nothing. NO_POSITIVE_EDGE caps every new entry at the
        # minimum ticket (owner 2026-11-27, "cap only, never block") and only
        # refuses the entry while cfg.measured_kelly_block_enabled is on.
        mk = self._measured_kelly(now) if picks else None
        # OWNER REQUEST 2026-11-30: the intraday segment has its own switch.
        # OFF means "show me the trade but do not add a position in that":
        # the pass above has already scored and STORED the picks and the scan
        # matrix, so every screen still lists them; each is refused here and
        # lands in last_scan_skipped, so the page reads shown-not-bought
        # rather than silently empty. Held intraday positions are untouched -
        # their stops, targets and the 15:25 square-off all still run - and
        # the owner's own BUY button is not gated by it.
        intraday_off = (cfg.mode == "intraday" and not bool(
            getattr(cfg, "intraday_entries_enabled", True)))
        cleared: list = []
        for pick in picks:
            _watch_deadline()
            with de.capture(pick["decision"]):
                if intraday_off:
                    de.put(pick["decision"], "intraday_switch", False, True,
                           passed=False,
                           reason="Intraday entries switched off by the owner "
                                  "— shown, not bought")
                    skipped.append({"ticker": pick["ticker"],
                                    "reason": "intraday_entries_off"})
                    continue
                try:
                    self._check_entry_persistence(pick["decision"])
                except ValueError as exc:
                    skipped.append({"ticker": pick["ticker"], "reason": str(exc)})
                    continue
                d = pick["decision"]
                de.put(d, "market_session", self._market_state(now), "open", passed=True)
                entry_clock = datetime.utcnow()
                de.put(d, "intraday_deadline", de.stamp(entry_clock), ir.auto_entry_limit_text(cfg), passed=ir.auto_entry_allowed(cfg.mode, entry_clock, cfg),
                       state="skipped" if cfg.mode != "intraday" else None)
                if not ir.auto_entry_allowed(cfg.mode, entry_clock, cfg):
                    skipped.append({"ticker": pick["ticker"], "reason": "intraday_entry_deadline"})
                    continue
                de.put(d, "portfolio_marks", {k: v for k, v in self.portfolio.mark_snapshot.items() if k != "positions"}, "complete observed valuation", passed=marks_ready)
                if not marks_ready:
                    skipped.append({"ticker": pick["ticker"],
                                    "reason": "portfolio_marks_incomplete"})
                    continue
                # 2026-10-05 ("make it momentum only"): the reading is this
                # category's own record, so an Ocean pick (its own category, its
                # own exits) is not judged by it.
                mk_vetoes = bool(getattr(cfg, "measured_kelly_block_enabled", False))
                # The observation stays FAILED on a no-edge reading whatever
                # the policy does with it — the reason says what was done.
                de.put(d, "measured_kelly", de.clean(vars(mk)) if mk is not None else None, "positive measured edge when sufficient sample",
                       state="skipped" if pick.get("ocean") else "unavailable" if mk is None else None,
                       passed=not (mk is not None and mk.block_new_entries),
                       reason="Ocean exempt" if pick.get("ocean")
                       else "" if mk is None or not mk.block_new_entries
                       else "No measured edge — entry refused (veto on)" if mk_vetoes
                       else "No measured edge — size capped at the minimum ticket, entry not refused (owner 2026-11-27)")
                if (mk is not None and mk.block_new_entries
                        and not pick.get("ocean")):
                    authority = self._active_strategy_batch()
                    if authority and authority["override"]["authorized"]:
                        try:
                            self._strategy_batch_guard(decision=d)
                        except ValueError as exc:
                            skipped.append({"ticker": pick["ticker"], "reason": str(exc)})
                            continue
                        # The observed gate remains FAILED. Authority is a
                        # separate fact; never rewrite a loss as an edge.
                        # Consulted whichever policy is live: the owner's dated
                        # authority lifts the no-edge CONSEQUENCE, which is the
                        # veto when the switch is on and the minimum-ticket cap
                        # when it is off. Before 2026-11-27 a no-edge reading
                        # carried no cap at all (_measured_kelly_cap returned
                        # None off ACTIVE), so an authorized batch took its full
                        # segment size - that size is preserved below.
                        d["strategy_batch"]["override"]["applied"] = True
                        de.put(d, "measured_performance_override", copy.deepcopy(d["strategy_batch"]),
                               "Owner-authorized dated exception to the measured-performance entry veto and size cap only",
                               passed=True)
                    elif mk_vetoes:
                        skipped.append({"ticker": pick["ticker"],
                                        "reason": "measured_kelly_no_edge"})
                        continue
                de.put(d, "system_event", {"event_type": binary_event.event_type, "event_date": str(binary_event.event_date)} if binary_event else None,
                       {"lookahead_days": 3}, passed=binary_event is None,
                       state=None if binary_event_available else "unavailable", reason="Known calendar only; no matching event" if binary_event is None else "Upcoming binary event")
                if binary_event is not None:
                    skipped.append({
                        "ticker": pick["ticker"],
                        "reason": f"halt_pre_{binary_event.event_type}_{binary_event.event_date}",
                    })
                    continue
                # v5: ticker-specific event blackout (earnings)
                if is_ticker_event_within is not None:
                    tic_event = is_ticker_event_within(pick["ticker"], days=3)
                    de.put(d, "ticker_event", {"event_type": tic_event.event_type, "event_date": str(tic_event.event_date)} if tic_event else None,
                           {"lookahead_days": 3}, passed=tic_event is None, reason="Known calendar only")
                    if tic_event is not None:
                        skipped.append({
                            "ticker": pick["ticker"],
                            "reason": f"blackout_{tic_event.event_type}_{tic_event.event_date}",
                        })
                        continue
                if is_ticker_event_within is None:
                    de.put(d, "ticker_event", state="unavailable", reason="Calendar reader unavailable")
                de.put(d, "benchmark_trend", nifty_adx, cfg.nifty_min_adx, passed=not nifty_chop,
                       state="skipped" if cfg.nifty_min_adx <= 0 else "unavailable" if nifty_adx is None else None,
                       reason="Benchmark ADX; existing policy allows absent input")
                if nifty_chop:
                    skipped.append({
                        "ticker": pick["ticker"],
                        "reason": "nifty_chop_low_adx",
                    })
                    continue
                # v5: graduated drawdown halt
                de.put(d, "drawdown_halt", self.drawdown_gov.snapshot(), "halt_new_entries=False", passed=not self.drawdown_gov.halt_new_entries)
                if self.drawdown_gov.halt_new_entries:
                    skipped.append({
                        "ticker": pick["ticker"],
                        "reason": f"drawdown_{self.drawdown_gov.active_level}",
                    })
                    continue
                # v5: consecutive-loss halt. OWNER ORDER 2026-10-21 ("Halt only
                # the category that lost"): judged for THIS pick's category —
                # ocean for an Ocean pick, else the pass's mode — against that
                # category's own losers and open count. cfg.loss_halt_scope
                # "book" = the old book-wide rule.
                halt_cat = self._loss_halt_category(pick, cfg)
                halt_open = self._halt_open_in_category(halt_cat, now.date())
                halted = self.loss_tracker.halted(
                        today=now.date(),
                        open_positions=len(self.portfolio.positions) + self._owner_order_sold_on(now.date()),
                        category=halt_cat,
                        open_in_category=halt_open,
                        scope=self._loss_halt_scope(cfg))
                de.put(d, "loss_halt", {"category": halt_cat, "losses": self.loss_tracker.by_category.get(halt_cat, 0),
                    "book_losses": self.loss_tracker.losses_today, "count_day": str(self.loss_tracker.today), "evaluated_day": str(now.date()), "counts_current": self.loss_tracker.today == now.date(), "open_in_category": self._open_in_category(halt_cat), "sold_by_owner_order": self._owner_order_sold_on(now.date(), halt_cat)},
                    {"scope": self._loss_halt_scope(cfg), "category_limit": self.loss_tracker.limit(halt_open + self.loss_tracker.losses_in(halt_cat)), "book_limit": self.loss_tracker.limit()}, passed=not halted)
                if halted:
                    skipped.append({
                        "ticker": pick["ticker"],
                        "reason": "consecutive_loss_halt",
                        "category": halt_cat,
                    })
                    continue
                de.put(d, "already_held", pick["ticker"] in self.portfolio.positions, False, passed=pick["ticker"] not in self.portfolio.positions)
                if pick["ticker"] in self.portfolio.positions:
                    skipped.append({"ticker": pick["ticker"], "reason": "already_held"})
                    continue
                why = self._intraday_entry_rule(pick, d, now)
                if why:
                    skipped.append({"ticker": pick["ticker"], "reason": why})
                    continue
                # v5: liquidity hard floor
                if cfg.mode == "intraday":
                    ih = signal_history.get(pick["ticker"])
                    ih, info = ib.validate(ih, datetime.utcnow(), min_bars=ib.required_bars(cfg))
                    de.put(d, "intraday_data", info, "completed current-session 5m bars",
                           state="passed" if info["status"] == "ready" else "unavailable", reason=info["reason"])
                    if info["status"] != "ready":
                        skipped.append({"ticker": pick["ticker"], "reason": "intraday_data_" + info["reason"]})
                        continue
                    if pick.get("ocean"):
                        d["daily_selection_context"] = d.get("bar")
                    pick["history"] = ih
                    pick["risk_history"] = history.get(pick["ticker"])
                    d["bar"] = info
                tic_hist = history.get(pick["ticker"])
                if tic_hist is not None:
                    # P2: never buy on stale candles (dead feed / unnoticed holiday).
                    age_known = True
                    try:
                        stale = (now.date() - tic_hist.index[-1].date()).days
                    except Exception:
                        stale = 0
                        age_known = False
                    de.put(d, "data_age", stale if age_known else None, getattr(cfg, "max_stale_days", 7), passed=stale <= getattr(cfg, "max_stale_days", 7),
                           state=None if age_known else "unavailable", reason="Calendar days since last daily bar; unknown index retains existing fail-open policy")
                    if stale > getattr(cfg, "max_stale_days", 7):
                        skipped.append({
                            "ticker": pick["ticker"],
                            "reason": f"stale_data_{stale}d",
                        })
                        continue
                    last_open = float(tic_hist["Open"].iloc[-1]) if "Open" in tic_hist else None
                    last_high = float(tic_hist["High"].iloc[-1]) if "High" in tic_hist else None
                    last_low = float(tic_hist["Low"].iloc[-1]) if "Low" in tic_hist else None
                    last_close = float(tic_hist["Close"].iloc[-1])
                    # v5: skip live mcap fetch — yfinance .info is slow + often
                    # fails from cloud IPs. The rupee-turnover floor already
                    # block illiquid names; live mcap was a redundant second gate.
                    mcap_cr = None
                    spread_pct = None
                    if self.broker is not None:
                        try:
                            bid, ask = self.broker.bid_ask(pick["ticker"])
                            if bid and ask and bid > 0:
                                spread_pct = (ask - bid) / ((ask + bid) / 2)
                        except Exception:
                            pass
                    ok_liq, reason_liq = passes_liquidity(
                        tic_hist["Close"], tic_hist["Volume"],
                        last_high=last_high, last_low=last_low,
                        last_open=last_open, last_close=last_close,
                        market_cap_cr=mcap_cr, spread_pct=spread_pct,
                    )
                    if not ok_liq:
                        skipped.append({
                            "ticker": pick["ticker"],
                            "reason": f"liquidity_{reason_liq}",
                        })
                        continue
                    # v5: correlation gate — was 0.70, tightened to 0.85 because
                    # N200 stocks routinely correlate 0.55-0.75 with each other
                    # (banks + financials cluster) and the strict 0.70 was blocking
                    # every diversification candidate. 0.85 still catches the
                    # genuinely-same-bet pairs.
                    cand_ret = daily_returns(tic_hist["Close"])
                    blocker = correlation_gate_blocks(
                        cand_ret, open_returns, threshold=0.85,
                    )
                    if blocker is not None:
                        skipped.append({
                            "ticker": pick["ticker"],
                            "reason": f"correlated_{blocker[0]}_{blocker[1]:.2f}",
                        })
                        continue
                    # SEQ-07: observe support, absence or missing data without a
                    # veto. Score/rank, sizing, quote/risk gates and exits retain
                    # their own rules, including Ocean's separate reclaim rail.
                    advice = candle_assessment(signal_history.get(pick["ticker"], tic_hist), cfg)
                    de.put(d, "candle", advice, "Advisory only; no entry or exit veto",
                           state=advice['state'], role="advisory",
                           reason=advice['contribution'])
                else:
                    de.put(d, "liquidity_history", state="unavailable", reason="History missing on entry path")
                quote_ev = qe.observation(live_fill_px, pick["ticker"], datetime.utcnow())
                pick["quote_evidence"] = quote_ev
                d["quote"] = copy.deepcopy(quote_ev)
                quote_ok = qe.executable(live_fill_px, pick["ticker"], datetime.utcnow())
                de.put(d, "quote", quote_ev, "Positive routed LTP or intraday close; daily/retained marks excluded",
                       state="unavailable" if quote_ev.get("source") in ("unknown", "unavailable") else None, passed=quote_ok)
                if isinstance(live_fill_px, qe.QuoteBatch) and not quote_ok:
                    skipped.append({"ticker": pick["ticker"], "reason": "quote_unavailable_or_non_executable"})
                    continue
                if self._active_strategy_batch() is not None:
                    pick["quote_evidence"] = quote_ev
                    try:
                        self._strategy_batch_guard(decision=d)
                    except ValueError as exc:
                        skipped.append({"ticker": pick["ticker"], "reason": str(exc)})
                        continue
                    if not self._strategy_batch_quote_ok(pick, datetime.utcnow()):
                        skipped.append({"ticker": pick["ticker"], "reason": "strategy_batch_quote_unavailable_or_stale"})
                        continue
                cleared.append(pick)
        # OWNER ORDER 2026-09-04: rotation executes. Runs BEFORE the opening
        # pass so the cash it frees is there when can_open counts it, and
        # AFTER the gates (S-4) so it only ever funds a pick that will buy.
        if not ir.auto_entry_allowed(cfg.mode, datetime.utcnow(), cfg):
            skipped.extend({"ticker": pk["ticker"], "reason": "intraday_entry_deadline"}
                           for pk in cleared)
            cleared = []
        if self.portfolio.entry_block_reason():
            for pk in cleared:
                reason = self.portfolio.entry_block_reason()
                de.put(pk["decision"], "portfolio_save", reason, "Confirmed portfolio save", passed=False, reason=reason)
                skipped.append({"ticker": pk["ticker"], "reason": reason})
            cleared = []
        if self._active_strategy_batch() is not None:
            try:
                self._strategy_batch_guard()
            except ValueError as exc:
                skipped.extend({"ticker": pk["ticker"], "reason": str(exc)} for pk in cleared)
                cleared = []
        _watch_deadline()                                          # the gate pass may have crossed 15:25
        self._rotation_funded = []
        try:
            # nothing held is sold for a stock that only a 'New strategy' floor let in
            rotated_out = [] if side_pass else self._rotation_exits(
                [pk for pk in cleared if not pk.get("new_floor")], now, entries_blocked=entries_blocked, history=history,
                mk=mk, ctx={"quotes": live_fill_px, "marks": marks,
                            "ifr_snapshot": ifr_snapshot, "regime": regime})
        except Exception as e:
            log.exception("rotation exits failed — picks proceed on cash as-is: %s", e)
            rotated_out = []
        if rotated_out:
            cleared = [pk for pk in cleared if pk["ticker"] not in rotated_out]

        market_closed_mid_pass = False      # row S13
        for pick in cleared:
            _watch_deadline()
            if market_closed_mid_pass or not self._trading_allowed(datetime.utcnow()):
                # Row S13: the market closed during this pass - no pick is
                # re-fetched, sized or booked; the next session's scan rescores.
                market_closed_mid_pass = True
                skipped.append({"ticker": pick["ticker"], "reason": "market_closed_at_booking",
                                "category": self._loss_halt_category(pick, cfg)})
                continue
            with de.capture(pick["decision"]):
                if not ir.auto_entry_allowed(cfg.mode, datetime.utcnow(), cfg):
                    skipped.append({"ticker": pick["ticker"], "reason": "intraday_entry_deadline"})
                    continue
                # The cap is re-read here with the LIVE count: the gate pass
                # above saw the book before this pass opened anything.
                why = self._intraday_entry_rule(pick, None, datetime.utcnow())
                if why:
                    skipped.append({"ticker": pick["ticker"], "reason": why})
                    continue
                clock = datetime.utcnow()
                if (self._active_strategy_batch() is None
                        and qe.executable(live_fill_px, pick["ticker"], clock)
                        and not qe.fill_fresh(live_fill_px, pick["ticker"], clock)):
                    # (an owner strategy batch fetches each pick again itself)
                    # Row X8: this pick's price is older than 60 s - fetch the
                    # remaining picks again in one call (not one per pick).
                    self._refetch_quotes([pick["ticker"]] + [pk["ticker"] for pk in cleared],
                                         live_fill_px)
                plan = self._plan_entry(
                    pick, cfg=cfg, quotes=live_fill_px, marks=marks, mk=mk,
                    ifr_snapshot=ifr_snapshot, regime=regime, now=now,
                    history=history)
                if not plan["ok"]:
                    skipped.append(plan["skip"])
                    continue
                qty, fill = plan["qty"], plan["fill"]
                initial_stop = plan["initial_stop"]
                entry_now = datetime.utcnow()
                de.record("entry_deadline_final", de.stamp(entry_now), ir.auto_entry_limit_text(cfg), passed=ir.auto_entry_allowed(cfg.mode, entry_now, cfg),
                          state="skipped" if cfg.mode != "intraday" else None)
                if not ir.auto_entry_allowed(cfg.mode, entry_now, cfg):
                    skipped.append({"ticker": pick["ticker"], "reason": "intraday_entry_deadline"})
                    continue
                if cfg.mode == "intraday":
                    _, final_data = ib.validate(pick.get("history"), entry_now, min_bars=ib.required_bars(cfg))
                    de.record("intraday_data_final", final_data, "still current at entry",
                              state="passed" if final_data["status"] == "ready" else "unavailable", reason=final_data["reason"])
                    if final_data["status"] != "ready":
                        skipped.append({"ticker": pick["ticker"], "reason": "intraday_data_" + final_data["reason"]})
                        continue
                try:
                    self._open(pick, qty, fill, entry_now, initial_stop=initial_stop)
                except ValueError as exc:
                    if str(exc).startswith("market_closed_at_booking"):
                        # Row S13: the close came during this pass - no later
                        # pick books either; the next session's scan rescores.
                        skipped.append({"ticker": pick["ticker"], "reason": "market_closed_at_booking",
                                        "category": self._loss_halt_category(pick, cfg)})
                        market_closed_mid_pass = True
                        continue
                    if str(exc).startswith(("intraday_", "costs_", "portfolio_save_", "category_budget_", "strategy_batch_", "quote_stale")):
                        skipped.append({"ticker": pick["ticker"], "reason": str(exc),
                                        "category": self._loss_halt_category(pick, cfg)})
                        continue
                    raise
                opened.append(pick["ticker"])
                # Row S12 review: the entry record is captured now - the owner
                # may sell this holding before the bookkeeping below runs.
                opened_entry[pick["ticker"]] = self._entry_record(pick["ticker"])
        self._journal_budget_full(skipped, now)
        self._journal_intraday_off(skipped, now)
        self._journal_loss_halt(skipped, now)
        self._journal_rotation_buys(opened, skipped)

        if side_pass:
            if opened:
                self._keep_pass_readings(
                    [(r, _abs_mom_ok(r["ticker"]), self._structures(signal_history.get(r["ticker"]), cfg))
                     for r in ranked if r["ticker"] in opened], {}, opened, (), now, side=True)
            self._finish_side_pass(decisions, ranked, everest_picks, opened, skipped, now,
                                   opened_entry=opened_entry)
            self.square_off_intraday()  # a long pass may have crossed 15:25
            self._record_equity(marks, datetime.utcnow())
            self.portfolio.save()
            return ScanResult(ts=now, ranked=ranked, picks=picks, opened=opened, skipped=skipped)

        self.portfolio.last_scan = now.isoformat()
        if self._trading_allowed(now) and not market_closed_mid_pass:
            self.portfolio.last_scan_live = now.isoformat()

        def _candle_label(tkr: str) -> str:
            # Record supporting pattern or explicit unavailable/disabled state so
            # the dashboard can SHOW it with no refetch — history is in RAM.
            h = signal_history.get(tkr)
            if h is None:
                return ""
            try:
                return candle_assessment(h, cfg)['reason']
            except Exception:
                return ""

        def _all_structures(tkr: str) -> dict:
            _watch_deadline()                  # the matrix build reads every row
            # Owner ask 2026-07-26: every candle structure is its OWN
            # parameter, not one lumped "candle confirm" lane. 18 structures
            # (10 bullish / 6 bearish / 2 neutral) recorded per stock.
            return self._structures(signal_history.get(tkr), cfg)

        self.portfolio.last_scan_picks = [
            {
                "ticker": r["ticker"], "score": r["score"],
                "decision_id": (opened_entry.get(r["ticker"], {}).get("id") if r["ticker"] in opened else r["decision"]["id"]),
                "reasoning": r["reasoning"], "last_close": r["last_close"],
                "timing_pass": r["timing_pass"],
                "bar": de.bar_context(signal_history.get(r["ticker"])),
                "components": r.get("components") or {},
                "market_context": r["decision"].get("market_context"),
                "candles": signal_history[r["ticker"]][["Open", "High", "Low", "Close"]].tail(20).values.tolist(),
                "candle": _candle_label(r["ticker"]),
                "structures": _all_structures(r["ticker"]),
                "multi": r.get("multi"),
                "volume_gates": r.get("volume_gates"),
                "opened": r["ticker"] in opened,
            }
            for r in ranked[:50]
        ]
        self.portfolio.last_scan_skipped = list(skipped)
        self.portfolio.last_scan_opened = list(opened)

        # Retain every actual selection path, including absent/unscored names.
        skip_reasons = {r["ticker"]: r["reason"] for r in skipped}
        for d in decisions.values():
            ticker = d["ticker"]
            failures, unavailable = de.refusals(d)     # second review of S41
            reason = skip_reasons.get(ticker) or (failures[0] if failures else unavailable[0] if unavailable else "not selected")
            bought_here = ticker in opened and opened_entry.get(ticker, {}).get("id") == d["id"]
            outcome = "bought" if bought_here else "blocked" if ticker in skip_reasons or failures else "unavailable" if unavailable else "not_selected"
            observed = opened_entry[ticker] if bought_here else d
            de.journal_decision(self.portfolio, observed, outcome, "Entry executed" if bought_here else reason)

        # 🎹 Parameter Piano — the FULL scan hit-map, every ticker × every real
        # computed check (factor scores, timing, absolute momentum, candle,
        # gate outcome). Rendered as the grid on /scan. Overwritten per scan,
        # fixed size (~universe × factors) — no RAM growth.
        skip_by_t = {s.get("ticker"): str(s.get("reason", ""))[:90]
                     for s in skipped if s.get("ticker")}
        self.portfolio.scan_matrix = {
            "ts": now.isoformat(),
            "candle_policy": "advisory",
            "mode": getattr(cfg, "mode", "?"),
            "score_floor": floor,
            "universe_size": len(universe),
            "volume_gates": self._volume_gate_summary(ranked, skipped, cfg),
            "rows": {
                r["ticker"]: {
                    "decision_id": (opened_entry.get(r["ticker"], {}).get("id") if r["ticker"] in opened else r["decision"]["id"]),
                    **self._row_readings(r, _abs_mom_ok(r["ticker"]), _all_structures(r["ticker"])),
                    "candle": _candle_label(r["ticker"]),
                    "outcome": ("opened" if r["ticker"] in opened
                                else skip_by_t.get(r["ticker"], "")),
                }
                for r in ranked
            },
        }
        self._keep_pass_readings(
            [(r, _abs_mom_ok(r["ticker"]), self.portfolio.scan_matrix["rows"][r["ticker"]]["structures"]) for r in ranked],
            skip_by_t, opened, set(self.portfolio.positions) | set(rotated_out), now)
        # AUDIT S-11 / S-13 (owner: "go for next", 2026-10-02): the scan
        # matrix above is overwritten by every pass, and positional runs LAST
        # — so the trigger/news scope would read the positional
        # pass, not momentum. The momentum pass keeps its own small record.
        if getattr(cfg, "mode", "") == MOMENTUM_MODE:
            try:
                self._store_momentum_shortlist(ranked, history, skip_by_t, now,
                                               _abs_mom_ok)
            except Exception:
                log.exception("momentum shortlist store failed")

        # Structural flags (owner-approved 2026-07-26): context markers from
        # the same history panel — display/journal only, never a gate.
        try:
            from .flags import compute_flags
            self.portfolio.scan_matrix["flags"] = compute_flags(
                {t: history[t] for t in scan_pool if t in history},
                list(self.portfolio.positions.keys()), cfg.sector_map)
        except Exception:
            pass

        # F8: shadow-book the YES-scored picks we did NOT buy (opportunity
        # cost of the gates), then mark the whole book to market.
        try:
            from .virtual import record_virtual, mark_virtual
            _OPP = ("candle_wait", "reserve", "cash",
                    "sector_exposure_cap", "below_min_value", "throttle",
                    "correlated")
            rank_by_t = {r["ticker"]: r for r in ranked}
            tgt = float(getattr(cfg, "take_profit_pct", 0.30))
            stp = float(getattr(cfg, "stop_loss_pct", -0.12))
            for s in skipped:
                reason = str(s.get("reason", ""))
                tkr = s.get("ticker")
                if tkr and any(k in reason for k in _OPP) and tkr in rank_by_t:
                    record_virtual(
                        self.portfolio.virtual_book, tkr,
                        float(rank_by_t[tkr]["last_close"]),
                        float(rank_by_t[tkr]["score"]),
                        cfg.sector_map.get(tkr, "Unknown"), reason,
                        tgt, stp, now.isoformat())
            # cap the shadow book so it can't grow unbounded (512 MB)
            if len(self.portfolio.virtual_book) > 300:
                keep = sorted(self.portfolio.virtual_book.items(),
                              # one still followed is never dropped to keep a finished one
                              key=lambda kv: (kv[1].get("status") == "open", kv[1].get("first_seen", "")))[-300:]
                self.portfolio.virtual_book = dict(keep)
            mark_virtual(self.portfolio.virtual_book, prices, now.isoformat())
        except Exception as e:
            log.debug("Shadow-book update skipped: %s", e)

        # v5: archive a compact scan summary for the history page
        self.portfolio.scan_history.append({
            "ts": now.isoformat(),
            "regime": regime.regime if regime is not None else None,
            "ranked_count": len(ranked),
            "picks_count": len(picks),
            "opened_count": len(opened),
            "skipped_count": len(skipped),
            "top_score": float(ranked[0]["score"]) if ranked else 0.0,
        })
        self.square_off_intraday()  # a long scan may have crossed 15:25
        self._record_equity(marks, datetime.utcnow())
        self.portfolio.save()

        return ScanResult(ts=now, ranked=ranked, picks=picks, opened=opened, skipped=skipped)

    # How long the side pass may reuse one loaded daily panel. Thirty minutes
    # is the exit pass's own cadence: about 11 loads a session instead of 66,
    # and a panel loaded before the morning top-up finished is replaced soon.
    SIDE_DAILY_REUSE_S = 1800.0

    def _side_reuse(self, name: str, load):
        """`load()`'s value for `name`, reused for SIDE_DAILY_REUSE_S. A load
        that raises is not kept: the caller's own failure handling runs."""
        kept = self.__dict__.setdefault("_side_kept", {})
        hit = kept.get(name)
        if hit is not None and time.monotonic() - hit[0] <= self.SIDE_DAILY_REUSE_S:
            return hit[1]
        value = load()
        kept[name] = (time.monotonic(), value)
        return value

    def _side_daily_key(self, universe, history_period) -> tuple:
        return (self._ist(datetime.utcnow()).date().isoformat(), history_period,
                self.cfg.benchmark, frozenset(universe))

    def _side_daily_panel(self, universe, history_period):
        """(history, cover, bench) kept by an earlier side pass today for
        this exact list, or None when there is none or it is too old. The
        scan only READS the daily panel, so handing the same frames to the
        next pass is safe."""
        kept = getattr(self, "_side_daily", None)
        if not kept or kept["key"] != self._side_daily_key(universe, history_period):
            return None
        if time.monotonic() - kept["loaded"] > self.SIDE_DAILY_REUSE_S:
            return None
        return kept["history"], dict(kept["cover"]), kept["bench"]

    def _side_daily_keep(self, universe, history_period, history, cover, bench) -> None:
        self._side_daily = {"key": self._side_daily_key(universe, history_period),
                            "loaded": time.monotonic(), "history": history,
                            "cover": dict(cover), "bench": bench}

    @classmethod
    def _row_readings(cls, r: dict, abs_ok, structures: dict, exact: bool = False) -> dict:
        """One stock's readings as the scan's record keeps them, to one decimal; `exact` =
        as they were compared, for 'New strategy' (rows A20 / A21)."""
        kept = float if exact else (lambda v: round(float(v), 1))
        return {"c": {k: kept(v) for k, v in (r.get("components") or {}).items()},
                "score": kept(r["score"]), "timing": bool(r["timing_pass"]),
                "vol": cls._volume_gate_cell(r.get("volume_gates")), "abs_mom": bool(abs_ok),
                "structures": structures, "multi": r.get("multi")}

    @staticmethod
    def _structures(frame, cfg) -> dict:
        """Every candle structure of one stock's last bar; {} when it cannot be read."""
        if frame is None:
            return {}
        try:
            from .candles import scan_all_patterns
            return scan_all_patterns(
                frame, int(getattr(cfg, "candle_breakout_lookback", 20)),
                float(getattr(cfg, "candle_volume_mult", 1.5)))
        except Exception:
            return {}

    #: what the last pass read, for web/new_strategy.capture, which takes it away
    pass_readings: Optional[dict] = None

    def _keep_pass_readings(self, rows: list, outcomes: dict, opened, held, now, side: bool = False) -> None:
        """Rows A20 / A21: the exact readings of each stock of a pass that could buy, and
        what became of it: '' = refused by the pass's own checks before a buy was tried.
        A 5-minute pass keeps the stocks it bought. A fault costs the record only."""
        self.pass_readings = None
        try:
            if not self._trading_allowed(now):
                return
            out = {**outcomes, **{t: "held" for t in held}, **{t: "opened" for t in opened}}
            self.pass_readings = {
                "segment": self.cfg.mode, "ts": now, "side": side, "floor": er.floor_of(self.cfg),
                "rows": {r["ticker"]: er.readings(self._row_readings(r, ok, seen, exact=True)) for r, ok, seen in rows},
                "out": {r["ticker"]: out[r["ticker"]] for r, _, _ in rows if out.get(r["ticker"])}}
        except Exception:                           # noqa: BLE001
            log.exception("the pass's readings were not kept")

    def _entry_rule_refusing(self, r: dict, abs_ok, frame) -> Optional[dict]:
        """The 'New strategy' limit in use that this pick does not meet, or None. With no
        limit in use nothing is computed. A fault refuses nothing."""
        cfg = self.cfg
        try:
            rules = er.rules_of(cfg, cfg.mode)
            if not rules:
                return None
            seen = self._structures(frame, cfg) if any(x["param"].startswith("candle:") for x in rules) else {}
            read = er.readings(self._row_readings(r, abs_ok, seen, exact=True))
            rule = er.refused_by(rules, cfg.mode, read)
            missing = [er.label(x["param"]) for x in rules if x["param"] not in read]
            de.put(r["decision"], "new_strategy", None if rule is None else read.get(rule["param"]), None if rule is None else er.words(rule),
                   passed=rule is None, state="unavailable" if missing and rule is None else None,
                   reason=f"Not read for this stock, so not checked: {', '.join(missing)}" if missing else "")
            return rule
        except Exception:                           # noqa: BLE001
            log.exception("New strategy limits not checked for %s", r.get("ticker"))
            return None

    @staticmethod
    def _volume_gate_cell(gates) -> Optional[dict]:
        """One stock's two volume readings in the compact form the scan
        record keeps: t = trend (Gate 1), s = spike (Gate 2); *k = passed
        (None = could not be read), *r = the ratio."""
        if not isinstance(gates, dict):
            return None
        g1, g2 = gates.get("gate1") or {}, gates.get("gate2") or {}
        return {"tk": g1.get("ok"), "tr": g1.get("ratio"),
                "sk": g2.get("ok"), "sr": g2.get("ratio")}

    @staticmethod
    def _volume_gate_summary(ranked, skipped, cfg) -> dict:
        """How many scored stocks pass each volume gate in this pass, the
        mark each needs here, and whether it can refuse a buy here. `stopped`
        = stocks that cleared score and timing and were refused by the spike
        gate alone (zero wherever the gate is only a reading)."""
        rows = [r.get("volume_gates") for r in ranked if isinstance(r.get("volume_gates"), dict)]
        out: dict = {"of": len(ranked)}
        for key in ("gate1", "gate2"):
            cells = [g.get(key) or {} for g in rows]
            known = [c for c in cells if c.get("ok") is not None]
            first = cells[0] if cells else {}
            out[key] = {"need": first.get("need"), "blocks": bool(first.get("blocks")),
                        "known": len(known), "passed": sum(1 for c in known if c.get("ok"))}
            if key == "gate1":
                out[key]["applies"] = bool(first.get("applies"))
        if not rows:
            # nothing scored: still say what this segment's rule is
            out["gate1"].update(need=float(cfg.volume_confirm_ratio),
                                applies=float(cfg.volume_confirm_ratio) > 0,
                                blocks=float(cfg.volume_confirm_ratio) > 0
                                and bool(getattr(cfg, "volume_gate1_enabled", True)))
            out["gate2"].update(need=float(getattr(cfg, "volume_gate2_ratio", 1.5)),
                                blocks=gate2_blocks(cfg))
        out["gate2"]["stopped"] = sum(1 for row in skipped if row.get("reason") == "volume_spike")
        return out

    def _finish_side_pass(self, decisions, ranked, cleared_score, opened, skipped, now,
                          opened_entry=None) -> None:
        """Record a 5-minute Intraday pass without touching the shared
        screens. One INTRADAY_PASS line always; a full SCAN_DECISION record
        only for a stock that cleared its score and was then bought or
        refused. Every other stock is counted by reason in the summary.

        Storage (RUN-20261126-01): the full record is ~2 KB a stock. A
        hundred stocks x 66 passes a day would add ~13 MB a day to a journal
        that already filled the database; this writes ~66 short lines a day
        plus the decisions that mattered. A stock refused for the SAME reason
        pass after pass is recorded once a day, not every five minutes."""
        skip_reasons = {r["ticker"]: r["reason"] for r in skipped if r.get("ticker")}
        material = set(opened) | {pk["ticker"] for pk in cleared_score} | set(skip_reasons)
        day = self._ist(now).date().isoformat()
        seen = getattr(self, "_side_pass_seen", None)
        if not seen or seen.get("day") != day:
            seen = self._side_pass_seen = {"day": day, "rows": {}}
        reasons: Dict[str, int] = {}
        for d in decisions.values():
            ticker = d["ticker"]
            failures, unavailable = de.refusals(d)     # second review of S41
            reason = skip_reasons.get(ticker) or (
                failures[0] if failures else unavailable[0] if unavailable else "not selected")
            # Row S12 review (round 2): the entry record captured at the open
            # (as the main scan does), not the live book - the owner may sell
            # the name before this bookkeeping runs ("Sell anytime").
            entry = (opened_entry or {}).get(ticker)
            if entry is None:
                pos = self.portfolio.positions.get(ticker)
                entry = (pos.trade_evidence.get("entry") or {}) if pos is not None else {}
            bought_here = ticker in opened and (entry or {}).get("id") == d["id"]
            if bought_here:
                de.journal_decision(self.portfolio, entry, "bought", "Entry executed")
                continue
            reasons[reason] = reasons.get(reason, 0) + 1
            if ticker in material and seen["rows"].get(ticker) != reason:
                seen["rows"][ticker] = reason
                outcome = ("blocked" if ticker in skip_reasons or failures
                           else "unavailable" if unavailable else "not_selected")
                de.journal_decision(self.portfolio, d, outcome, reason)
        status = self.portfolio.intraday_data_status or {}
        # a stock stopped by the volume gate or a New strategy limit had cleared its score
        cleared = len(cleared_score) + sum(str(r) == "volume_spike" or str(r).startswith("new_strategy:") for r in skip_reasons.values())
        top = sorted(reasons.items(), key=lambda kv: -kv[1])[:8]
        summary = {
            "at": now.isoformat(),
            "asked": status.get("asked"), "ready": status.get("ready"),
            "scored": len(ranked), "cleared_score": cleared,
            "opened": list(opened),
            "not_bought": [{"reason": k, "stocks": n} for k, n in top],
            "timing": status.get("timing"),
            "volume_gates": self._volume_gate_summary(ranked, skipped, self.cfg),
        }
        status["last_pass"] = summary
        self.portfolio.intraday_data_status = status
        bought = ", ".join(opened) if opened else "none"
        why = (f"5-minute Intraday pass: {summary['ready']} of {summary['asked']} stocks had "
               f"usable 5-minute bars, {len(ranked)} scored, {cleared} cleared the "
               f"score, bought: {bought}.")
        if top:
            why += " Not bought — " + "; ".join(
                f"{k.replace('_', ' ')}: {n}" for k, n in top[:4]) + "."
        spike = (summary.get("volume_gates") or {}).get("gate2") or {}
        if spike.get("blocks"):
            why += (f" Volume spike gate ({spike.get('need'):g}x): "
                    f"{spike.get('stopped', 0)} stock(s) that cleared score and timing were stopped by it.")
        self.portfolio.decision_journal.append({
            "ts": now.isoformat(), "action": "INTRADAY_PASS", "mode": "intraday",
            "why": why, **{k: v for k, v in summary.items() if k != "at"}})

    def square_off_intraday(self, prices: dict | None = None) -> list[str]:
        """Retry due intraday deadlines, only on valid in-session quotes.

        The position carries the deadline through restarts. This method is
        also used by scans/refreshes, so a missed cron job is not final.
        The shared lock serializes retries with the category rotation.
        """
        from .modes import holding_mode_lock
        with holding_mode_lock(timeout=0):
            return self._recover_intraday_locked(prices)

    def _recover_intraday_locked(self, prices=None):
        p = self.portfolio
        now = datetime.utcnow()
        changed = ir.ensure_book(p, now)
        targets = {t: pos for t, pos in p.positions.items() if ir.is_due(pos, now)}
        if not targets:
            if changed:
                p.save()
            return []
        if not self._trading_allowed(now) or not ir.in_session(now):
            for pos in targets.values():
                pos.intraday_close["status"] = "waiting_market"
            p.save()
            return []

        self._absorb_corporate_actions("intraday_close")
        for pos in targets.values():
            record = pos.intraday_close
            record.update(status="pending", last_attempt=ir.utc(now).isoformat(),
                          attempts=int(record.get("attempts", 0) or 0) + 1,
                          last_error=None)
        # Save unfinished work BEFORE the potentially failing quote request.
        p.save()
        quote_error = None
        if prices is None:
            try:
                prices = routed_fetch_quotes(list(targets), upstox_client=self.broker)
            except Exception as exc:
                prices, quote_error = {}, type(exc).__name__
                log.warning("Intraday deadline quote lookup failed: %s", quote_error)
        if prices:
            self._absorb_corporate_actions("intraday_close_quotes", prices,
                                           asked=list(targets))               # row S20
        closed = []
        for ticker, pos in targets.items():
            if p.positions.get(ticker) is not pos:
                continue
            now = datetime.utcnow()  # a slow quote lookup can cross the close
            record = pos.intraday_close
            if not self._trading_allowed(now) or not ir.in_session(now):
                record["status"] = "waiting_market"
                continue
            price = pm.positive_price((prices or {}).get(ticker))
            decision = de.exit_decision(pos, prices, now)
            de.put(decision, "square_off", de.stamp(now), record.get("deadline"), passed=True, role="exit_trigger")
            record["last_quote"] = qe.observation(prices, ticker, now)
            if price is not None and qe.executable(prices, ticker, now) and not qe.fill_fresh(prices, ticker, now):
                # Row X8: an earlier holding's save can take this quote past
                # 60 s - fetch it again before the square-off books.
                fresh_px = self._fresh_fill_price(ticker, prices)
                if fresh_px is None:
                    record.update(status="waiting_quote", last_error="quote_older_than_60s")
                    self._journal_intraday_pending(pos, now)
                    de.journal_exit(p, decision, "held", "square_off_quote_older_than_60s")
                    continue
                price = fresh_px
                decision = de.exit_decision(pos, prices, datetime.utcnow())
                de.put(decision, "square_off", de.stamp(now), record.get("deadline"), passed=True, role="exit_trigger")
                record["last_quote"] = qe.observation(prices, ticker, datetime.utcnow())
            if price is None or not qe.executable(prices, ticker, now):
                record.update(status="waiting_quote", last_error=quote_error or ("quote_non_executable_or_unavailable" if price is not None else None))
                self._journal_intraday_pending(pos, now)
                de.journal_exit(p, decision, "held", "square_off_waiting_quote")
                continue
            try:
                with de.capture(decision):
                    self._close(ticker, price, "SQUARE_OFF", now)
                closed.append(ticker)
                p.save()  # checkpoint each completed holding independently
            except Exception as exc:
                if p.positions.get(ticker) is pos:
                    record.update(status="retry_pending", last_error=type(exc).__name__)
                log.exception("Intraday close failed for %s; recovery remains pending", ticker)
        p.save()
        return closed

    def _journal_intraday_pending(self, pos, now):
        record = pos.intraday_close
        # One visible journal row per holding/deadline/day; attempts live in
        # the persisted record, so minute retries do not flood the journal.
        key = now.date().isoformat()
        if record.get("noted_day") == key:
            return
        record["noted_day"] = key
        self.portfolio.decision_journal.append({
            "ts": now.isoformat(), "action": "SQUARE_OFF_HELD_NO_QUOTE",
            "ticker": pos.ticker, "deadline": record["deadline"],
            "why": ("Intraday closing deadline is due but no valid quote is available. "
                    "Original segment, stop and target remain; retry at the next "
                    "in-session recovery pass. No estimated fill is used."),
        })

    def refresh(self) -> dict:
        """Pull latest prices, mark portfolio, fire exits."""
        deadline_exits = self.square_off_intraday()
        cfg = self.cfg
        if not self.portfolio.positions:
            # Empty book still rolls the risk day — otherwise a kill-switch
            # liquidation (which empties the book) would freeze the tripped
            # switch here forever (recheck fix, 2026-07-27).
            prices = {}
            self._roll_risk_day(self.portfolio.equity(prices), datetime.utcnow())
            summary = self._summary_dict(prices)
            summary["exits_this_refresh"] = deadline_exits
            return summary

        # Owner order 2026-10-21 (BLSE): absorb today's split/bonus on held
        # names BEFORE any quote is compared with an entry — whichever path
        # (scheduler, owner button, rotation) called this pass.
        self._absorb_corporate_actions("refresh")
        tickers = list(self.portfolio.positions.keys())
        prices = routed_fetch_quotes(tickers, upstox_client=self.broker)
        prices = qe.select(prices, lambda t, value: t in self.portfolio.positions and pm.positive_price(value) is not None)
        ca_emptied = False
        ca_held: dict = {}
        if prices:
            # row S20: the price check sees these exact quotes before the stop
            # sweep, the marks and the kill switch read them
            ca_held = self._absorb_corporate_actions("refresh_quotes", prices, asked=tickers) or {}
            # every quote was on the other basis than its holding: not an outage
            ca_emptied = not prices
        if not prices:
            # FIX (2026-07-12): stale-data guard. No live quotes = we must NOT
            # fire exits on entry-price marks (a missed Upstox login would
            # falsely trip/skip stops). Journal it loudly and hold, once/day.
            today_iso = datetime.utcnow().date().isoformat()
            already = any(
                e.get("action") == "DATA_STALE" and str(e.get("ts", "")).startswith(today_iso)
                for e in self.portfolio.decision_journal[-50:]
            )
            for pos in self.portfolio.positions.values():
                de.journal_exit(self.portfolio, de.exit_decision(pos, prices, datetime.utcnow(),
                    session=self._trading_allowed(datetime.utcnow())), "held", "quote_unavailable")
            marks = self._freshest_marks({}, {})
            # Row S5 review (8 Dec): a day's close under the stop is a fact that
            # needs no live price - flag it (journal + phone) even in an outage.
            try:
                self._stop_overdue_flags(fetch_daily(tickers, period="2y"), datetime.utcnow(),
                                         not self._trading_allowed(datetime.utcnow()))
            except Exception:
                log.exception("stop-watch flags in the stale-data branch failed")
            if not already and not ca_emptied:
                self.portfolio.decision_journal.append({
                    "ts": datetime.utcnow().isoformat(), "action": "DATA_STALE",
                    "why": "No live quotes (Upstox down + Yahoo blocked). Exits "
                           "held to avoid false triggers on stale marks. Reconnect Upstox.",
                })
            self.portfolio.save()
            log.warning("refresh: no live quotes — exits held (stale-data guard)")
            summary = self._summary_dict(marks)
            summary["exits_this_refresh"] = deadline_exits
            return summary

        # OWNER ORDER 2026-12-02 (row X2 part 1, "Stop will also be checked"):
        # every stop loss is checked on these fresh quotes BEFORE the history
        # load and re-scoring below. A delayed (1-minute) quote expires while
        # those run, and the loop then held a position already under its stop
        # ("quote_expired_during_rescoring"). Same stop rule, checked earlier.
        early_stops, early_sold = (self._stop_sweep(prices)
                                   if self._trading_allowed(datetime.utcnow()) else ([], []))
        # the owner's one-time order of 16 Dec (sell holdings up 5% or more)
        self._owner_profit_exit(prices)

        now = datetime.utcnow()
        # 2y, not 1y: the momentum ruler needs 252 bars and one calendar
        # year is only ~248-252 trading days — on the short side every
        # momentum position would have scored nothing (owner order
        # 2026-10-02, exits judged on the entry ruler).
        history_raw = fetch_daily(tickers, period="2y")
        # Row S22 (EXR-04): one share basis inside each held stock's stored
        # history before any score, tripwire or peer reads it (the stop watch
        # and the valuation re-mark keep the frames as stored: each carries
        # its own corporate-action guard)
        history, basis_report = self._history_basis(history_raw, now)
        basis_score_paused = {t for t, r in basis_report.items() if r["paused"].get("score")}
        basis_danger_paused = {t for t, r in basis_report.items() if r["paused"].get("danger")}
        # as a PEER of other holdings a stock is left out only while an
        # undecided day sits in the 22 closes those readings take (review
        # round 2: the 70-bar target window kept it out ~49 sessions too long)
        basis_peer_paused = {t for t, r in basis_report.items() if r.get("peer")}
        bench = fetch_daily([cfg.benchmark], period="6mo").get(cfg.benchmark)
        intraday_names = [t for t, p in self.portfolio.positions.items() if p.mode == "intraday"]
        intraday_history, refresh_data = ({}, {})
        if intraday_names:
            intraday_history, refresh_data = idata.fetch(
                [cfg.benchmark] + intraday_names, cfg, self.broker, datetime.utcnow())
        refresh_context = ci.prepare(tickers, cfg, datetime.utcnow(), interval='1d')
        intraday_context = (ci.prepare(intraday_names, cfg, datetime.utcnow(), client=self.broker, interval='5m')
                            if intraday_names else None)
        self._journal_early_stop_context(early_sold, history, bench, refresh_context)
        # Recover deadlines crossed during history retrieval with a new quote
        # lookup; never turn an old pre-fetch clock into an after-hours fill.
        deadline_exits.extend(self.square_off_intraday())
        now = datetime.utcnow()

        # OWNER ORDER 2026-09-10: no trades outside 09:15-15:30 IST, and the
        # 30-minute in-session pass now carries stops AND targets (owner: "A -
        # OK", both on the same clock). So a closed-market refresh MARKS the
        # book — cash, equity, P&L, journal all update, screens stay honest —
        # and fires nothing. Exits are not lost, they moved INSIDE the session
        # where they can actually be filled.
        #
        # This is a real change to when a stop can fire. It used to fire at
        # 15:35, five minutes after the close, on a price nobody could trade.
        marking_only = not self._trading_allowed(now)
        if marking_only:
            self._journal_once_a_day("MARKET_CLOSED_MARK_ONLY", now, {
                "market_state": self._market_state(now),
                "positions": len(tickers),
                "why": (f"Market {self._market_state(now).replace('_', ' ')} — book "
                        f"marked, no exits fired. Stops and targets run on the "
                        f"in-session pass every "
                        f"{int(getattr(cfg, 'intraday_refresh_minutes', 30))} "
                        f"minutes."),
            })

        # OWNER ORDER 2026-08-11 danger layer (C then auto B): the strict-
        # calibration-VERIFIED danger tripwires guard HELD names. Sell side
        # only; runs before the exit loop so a tightened stop is live today.
        try:
            if not marking_only:
                # Row S22: a stock whose stored history cannot be put on one
                # basis is left out (None) - no tripwire on it, and as a peer
                # it counts as missing instead of being re-read from the store
                danger_history = {**history, **{t: None for t in basis_danger_paused}}
                peer_history = {**history, **{t: None for t in basis_peer_paused}}
                self._danger_pass(qe.select(prices, lambda t, px: qe.executable(prices, t, datetime.utcnow())),
                                  danger_history, now, peer_history=peer_history)
        except Exception:
            log.exception("danger layer pass failed")
            self.portfolio.decision_journal.append({
                "ts": now.isoformat(), "action": "DANGER_LAYER_FAILED",
                "why": "danger pass raised; positions untouched this run",
            })

        # Daily kill switch check. Roll the baseline FIRST — without this the
        # baseline stays pinned at starting_capital forever and the "-2% daily"
        # halt becomes "-2% since inception", force-closing the whole book on
        # an ordinary drawdown.
        # AUDIT S-9: a held name with no live quote is marked at its latest
        # stored close (or entry, if it was bought after that close) for the
        # BOOK's equity — kill switch, drawdown governor, equity curve. Exits
        # and cuts still act only on real quotes (`prices`), never on marks.
        marks = self._freshest_marks(prices, history)
        current_eq = self.portfolio.equity(marks)
        marks_ready = self._risk_marks_ready(marks, now)
        if (marks_ready or self.portfolio.equity_history
                or self.portfolio.risk_day == now.date().isoformat()):
            self._roll_risk_day(current_eq, now)
        if marks_ready and self.risk.check_kill_switch(current_eq):
            # Persist the trip so a mid-day restart can't forget the halt.
            self.portfolio.risk_day_killed = True

        # Track which tickers already have a HOLD entry today (avoid spam on
        # multiple refreshes per day) — one why-retained line per ticker per day.
        today_iso = now.date().isoformat()
        # Row S22 (review round 2): a HOLD line is also written when the
        # score pause starts or lifts during the day, so Positions never shows
        # a score the exit pass no longer uses, or hides one it now uses.
        held_today = {}
        for e in self.portfolio.decision_journal[-200:]:
            if e.get("action") == "HOLD" and e.get("ts", "").startswith(today_iso):
                held_today[e.get("ticker")] = e.get("score_paused") == "history_basis"

        # ITEM 19 (owner order 2026-10-21): re-target held k x ATR positions
        # whose valuation record now qualifies (once), and re-mark every
        # valuation target when a month has closed — BEFORE the exit loop, so
        # a target set or moved here is judged on this same pass. The
        # re-target runs in-session only: the study set it and judged the
        # exit on one close, so a target set at night never sells on the
        # next morning's gap.
        try:
            self._valuation_pass(prices, history_raw, now, retarget=not marking_only)
        except Exception:
            log.exception("valuation exit pass failed")
            self._journal_once_a_day("VALUATION_PASS_FAILED", now, {
                "why": "valuation re-target / re-mark raised; targets untouched this pass"})

        # Row S5: which holdings closed their last session at or under the
        # stop - judged for every holding, priced or not, so the flag reaches
        # the journal and the phone even when no sale is possible now.
        stop_flags = self._stop_overdue_flags(history_raw, now, marking_only, prices)
        # Row U18 (nothing with the switch off: the list is empty): a covered
        # holding whose last close could not be judged keeps its plain stop.
        # The early stop check ran before that was known, and a delayed quote
        # expires in the slow loop below, so those names are judged here.
        late_stops = ([] if marking_only else
                      self._second_stop_check(prices, history, bench, refresh_context))
        exits: list[str] = list(deadline_exits) + early_stops + late_stops
        score_universe = {t: f for t, f in history.items() if t not in basis_peer_paused}
        no_quote_held: list[str] = []
        # Row S13 review (9 Dec): the 15:20 check holds the mode lock, so the
        # 15:25 square-off job cannot run until this pass ends. The pass itself
        # squares off once the earliest intraday deadline passes - at the top of
        # whichever holding the loop is on, and again at the end - instead of
        # only when the loop happens to reach a due intraday name.
        # Only a deadline still ahead when the loop starts: one already passed
        # was handled (or found unpriced) by the recovery at the top of this
        # pass, and re-sweeping it would only re-save and re-fetch (review of
        # 9 Dec, round 3).
        loop_start = ir.utc(datetime.utcnow())
        next_due = min((d for d in (ir.deadline(p) for p in self.portfolio.positions.values())
                        if d is not None and d > loop_start), default=None)
        for ticker in list(self.portfolio.positions.keys()):
            if next_due is not None and ir.utc(datetime.utcnow()) >= next_due:
                next_due = None
                exits.extend(self._sweep_due_intraday())
            pos = self.portfolio.positions.get(ticker)
            if pos is None:
                continue  # an earlier deadline recovery may close several names
            price = prices.get(ticker)
            if not price or price <= 0 or not qe.executable(prices, ticker, datetime.utcnow()):
                # AUDIT FIX A2 (2026-08-09): the stale-data guard above only
                # fires when ALL quotes fail. A single missing quote used to
                # fall back to the ENTRY price — so a winner whose peak sat
                # >= ~17.7% above entry "showed" a -15% trail breach and was
                # closed at entry, erasing the recorded gain. No quote = no
                # exit decision for that name, journaled once per day.
                if ticker in ca_held:
                    # S23 review: a quote that arrived and was held out on
                    # purpose (split/bonus basis, CORPORATE_ACTION_PRICE_HELD)
                    # is not an outage - no "reconnect Upstox" line or alert
                    de.journal_exit(self.portfolio, de.exit_decision(pos, prices, now, session=not marking_only),
                                    "held", f"corporate_action_price_held:{ca_held[ticker]}")
                    continue
                no_quote_held.append(ticker)
                self._unnote_if_due(ticker, pos, ticker in stop_flags, price)     # row U18
                de.journal_exit(self.portfolio, de.exit_decision(pos, prices, now, session=not marking_only), "held", "quote_unavailable_or_non_executable")
                today_key = now.date().isoformat()
                seen = any(e.get("action") == "EXIT_HELD_NO_QUOTE"
                           and e.get("ticker") == ticker
                           and str(e.get("ts", "")).startswith(today_key)
                           for e in self.portfolio.decision_journal[-100:])
                if not seen:
                    self.portfolio.decision_journal.append({
                        "ts": now.isoformat(), "action": "EXIT_HELD_NO_QUOTE",
                        "ticker": ticker,
                        "why": ("No live quote for this name — exit rules "
                                "held rather than evaluated on the entry-"
                                "price mark. Reconnect Upstox / check the "
                                "instrument mapping."),
                    })
                continue
            # Recompute the score for the score-decay / trail-tighten check on
            # the SAME ruler the position was bought on (owner order
            # 2026-10-02). A momentum position used to be re-scored on the
            # AM07 composite here, while it was bought on the momentum +
            # quality blend — a different number, sold on a different floor.
            current_score = pos.entry_score
            score_available = False
            score_frame, score_bench = history.get(ticker), bench
            intraday_score_diag = None
            if getattr(pos, "mode", "") == "intraday":
                score_frame = intraday_history.get(ticker)
                score_bench = intraday_history.get(cfg.benchmark)
                rescored, _, intraday_score_diag = isc.compute(
                    ticker, score_frame, score_bench, intraday_history, cfg, datetime.utcnow())
                if rescored is not None:
                    current_score, score_available = rescored, True
            elif ticker in basis_score_paused:
                # Row S22: the stored history cannot be put on one share basis
                # yet - no score from it (decay and the tightened trail wait);
                # stop, target, trail and holding limit still judge the price
                pass
            elif ticker in history:
                rescored, _ = score_for_mode(
                    getattr(pos, "mode", "") or MOMENTUM_MODE,
                    ticker, history[ticker], bench, score_universe, cfg,
                    missing=None)
                # Too little history to score = no evidence of decay; the
                # position keeps its entry score rather than reading 0.
                if rescored is not None:
                    current_score = rescored
                    score_available = True
            if ir.is_due(pos, datetime.utcnow()):
                # Rescoring can cross 15:25 or the market close. Re-enter
                # deadline recovery with a new quote/time check, never execute
                # this earlier quote using the pre-scoring clock.
                exits.extend(self.square_off_intraday())
                continue
            if not marking_only and qe.executable(prices, ticker, datetime.utcnow()):
                # Row X8 (owner 7 Dec, "60 seconds"): re-scoring the earlier
                # names can take this name's real-time price past 60 s. Fetch
                # the book again in one call; no fresh price = the sale (if
                # any) waits for the next check.
                fresh_px = self._fresh_fill_price(ticker, prices,
                                                  also=list(self.portfolio.positions))
                if fresh_px is None:
                    # row U18: also on the price the re-fetch brought and no sale may use
                    self._unnote_if_due(ticker, pos, ticker in stop_flags, price, prices.get(ticker))
                    de.journal_exit(self.portfolio, de.exit_decision(pos, prices, datetime.utcnow(), session=True),
                                    "held", "quote_older_than_60s_no_fresh_price")
                    continue
                price = fresh_px
            xcfg = self._exit_cfg(pos, cfg)
            decision = de.exit_decision(pos, prices, datetime.utcnow(), session=not marking_only)
            decision["score_available"] = score_available
            if ticker in basis_report:
                decision["history_basis"] = self._basis_evidence(basis_report[ticker])
            decision["market_context"] = ci.observation(
                intraday_context if pos.mode == 'intraday' else refresh_context,
                ticker, score_frame, score_bench, xcfg, datetime.utcnow())
            decision["bar"] = intraday_score_diag or de.bar_context(score_frame)
            decision["benchmark"] = {"ticker": cfg.benchmark, **de.bar_context(score_bench)}
            if intraday_score_diag:
                decision["benchmark"] = {"ticker": cfg.benchmark, **refresh_data.get(cfg.benchmark, {})}
                decision["intraday_data"] = refresh_data.get(ticker, intraday_score_diag)
                decision["intraday_score"] = intraday_score_diag
                entry_bar = ((getattr(pos, "trade_evidence", {}) or {}).get("entry") or {}).get("bar") or {}
                decision["entry_score_comparable"] = entry_bar.get("interval") == "5m" and entry_bar.get("status") == "ready"
                decision["entry_score_comparison"] = {
                    "entry_interval": entry_bar.get("interval", "unavailable"),
                    "current_interval": "5m", "comparable": decision["entry_score_comparable"],
                    "reason": "same proved timeframe" if decision["entry_score_comparable"] else "Legacy daily/unproved entry score cannot establish a drop in five-minute score"}
            if not qe.executable(prices, ticker, datetime.utcnow()):
                # row U18 (`price` is the re-fetched one, when there was a re-fetch)
                self._unnote_if_due(ticker, pos, ticker in stop_flags, price)
                de.journal_exit(self.portfolio, decision, "held", "quote_expired_during_rescoring")
                continue  # an expired candle cannot change the peak/trail either
            # Row U18 (switch, default off): in the day check_exit is handed a
            # copy of the holding whose stop is the hard stop, so a dip under
            # the stop does not sell and every other rule is still judged.
            # a holding whose last close was at or under its stop, or could
            # not be judged this pass, keeps its plain stop (the stop-watch
            # read is above)
            seen, on_close = self._stop_on_close_view(pos, xcfg, datetime.utcnow(), judged_by="pass")
            with de.capture(decision):
                should_exit, reason = check_exit(seen, price, current_score, xcfg, now)
            soc.sync(pos, seen)
            self._stop_on_close_gate(decision, on_close, price, reason)
            stop_under = (not should_exit) and soc.under_stop(on_close, price)
            stop_waits = stop_under and soc.waits(on_close, price)
            de.put(decision, "valuation_target", (getattr(pos, "val_target", None) or {}).get("exit_due"),
                   {"enabled": bool(getattr(cfg, "valuation_exit_enabled", True)), "target": pos.target_price},
                   state="skipped" if reason == "STOP_LOSS" or xcfg.disable_exits or not getattr(cfg, "valuation_exit_enabled", True) or not getattr(pos, "val_target", None) else None,
                   passed=bool((getattr(pos, "val_target", None) or {}).get("exit_due")), role="exit_trigger")
            # ITEM 19: a month-end re-mark put the valuation target at or
            # below that month-end's close — exit at this pass's price. The
            # stop keeps its priority, as in the tested check_exit order. It
            # is a target exit, so buy-and-hold (disable_exits) holds it too.
            if (reason != "STOP_LOSS"
                    and (getattr(pos, "val_target", None) or {}).get("exit_due")
                    and bool(getattr(cfg, "valuation_exit_enabled", True))
                    and not getattr(xcfg, "disable_exits", False)):
                should_exit, reason = True, "VAL_TARGET_DOWN"
            if not should_exit:
                # Row S5 (owner 2 Dec "Sell at the next pass"; 8 Dec "day's
                # close only"): the last completed day closed at or under the
                # stop in force then, and the holding was not sold - it is
                # sold now, even if the price has recovered since.
                late = stop_flags.get(ticker)
                if late:
                    should_exit, reason = True, "STOP_OVERDUE"
                    de.put(decision, "stop_close", late["close"], late["stop"], passed=True,
                           role="exit_trigger",
                           reason=(f"Daily close on {late['date']} at or under the stop in force "
                                   f"then (₹{late['stop_then']:,.2f}) and now (₹{late['stop_now']:,.2f}), "
                                   f"and not sold that day (owner 8 Dec: day's close only)"))
            # Row U18, the close check: a holding with a sale due (any rule)
            # counts as judged only once that sale is booked; one with nothing
            # due was judged above its stop on this fresh price. (A close that
            # has decided its sale overrides any note: `close_check_state`.)
            if should_exit:
                self._unnote_close_check(ticker)
            else:
                self._note_close_check(ticker, datetime.utcnow(), on_close)
            if should_exit and marking_only:
                # Owner order 2026-09-10: outside 09:15-15:30 the rule is SEEN
                # and RECORDED, never executed — a fill after the close is a
                # price nobody could get. It fires on the next in-session pass.
                self.portfolio.decision_journal.append({
                    "ts": now.isoformat(), "action": "EXIT_DUE_MARKET_CLOSED",
                    "ticker": ticker, "rule": reason,
                    "price": round(float(price), 2),
                    "why": (f"{reason} is due on {ticker} at ₹{price:,.2f}, but "
                            f"the market is {self._market_state(now).replace('_', ' ')}. "
                            f"It will fire on the next in-session pass."),
                })
            elif should_exit and qe.executable(prices, ticker, datetime.utcnow()):
                try:
                    with de.capture(decision):
                        self._close(ticker, price, reason, datetime.utcnow())
                except ValueError as exc:
                    if str(exc).startswith("position_gone"):
                        continue        # row S12: the owner sold it meanwhile
                    if not self._held_for_later(exc):
                        raise
                    de.journal_exit(self.portfolio, decision, "held", str(exc))
                    continue
                exits.append(ticker)
                self._note_close_check(ticker, datetime.utcnow(), on_close)
            elif ticker not in held_today or held_today[ticker] != (ticker in basis_score_paused):
                # WHY-RETAINED journal entry — why we kept it today
                upct = (price / pos.entry_price - 1) * 100 if pos.entry_price else 0
                self.portfolio.decision_journal.append({
                    "ts": now.isoformat(),
                    "action": "HOLD",
                    "ticker": ticker,
                    "price": round(price, 2),
                    "unrealised_pct": round(upct, 2),
                    "current_score": (None if ticker in basis_score_paused
                                      else round(current_score, 1)),
                    **({"score_paused": "history_basis"} if ticker in basis_score_paused else {}),
                    "score_at_entry": round(pos.entry_score, 1),
                    # FIX 2026-10-04: the text names THIS position's own
                    # levels and category rules (xcfg, the config the exit
                    # check above really used) — it printed the live mode's,
                    # so a positional holding read "max 200d" under momentum.
                    "why": (
                        (soc.words(on_close) + " Under its stop now, not sold. "
                         if stop_under and not should_exit else "")
                        + f"{reason + chr(32) + 'pending valid quote;' if should_exit else 'No exit rule hit;'} ret {upct:+.1f}% with "
                        f"stop({_level(pos.stop_price, xcfg.stop_loss_pct)})"
                        f"/target({_level(pos.target_price, xcfg.take_profit_pct)}), "
                        + (f"score {current_score:.0f} vs decay-floor {xcfg.score_decay_exit:.0f}, "
                           if score_available else
                           ("score paused - the stored history is not on one share basis yet "
                            "(row S22); score-based exits held, " if ticker in basis_score_paused
                            else "current score unavailable; score-based exits held, "))
                        + f"held {(now.date() - pos.entry_date.date()).days}d of max "
                        f"{xcfg.max_hold_days}d ({getattr(pos, 'mode', '') or MOMENTUM_MODE})"
                    ),
                })

            if ticker in self.portfolio.positions:
                # the wait line is for the session only, on the clock of this
                # moment (a pass can cross 15:30 between its start and here)
                if stop_waits and not should_exit and self._trading_allowed(datetime.utcnow()):
                    self._journal_stop_waits(pos, on_close, price, now)
                de.journal_exit(self.portfolio, decision, "held",
                    "quote_unavailable_or_non_executable" if not qe.executable(prices, ticker, datetime.utcnow())
                    else reason or ("stop_waits_for_close_check" if stop_waits
                                    else "under_stop_market_closed_the_close_decides" if stop_under
                                    else "No exit trigger"))

        now = datetime.utcnow()
        marking_only = not self._trading_allowed(now)
        # F15: pyramid — add tranches to winners (opt-in, cfg.pyramid_enabled).
        # A pyramid add is a BUY; the market-hours rule covers it.
        if (getattr(cfg, "pyramid_enabled", False) and not marking_only
                and self._active_strategy_batch() is None):
            try:
                from .pyramid import pyramid_plan, apply_pyramid
                for ticker in list(self.portfolio.positions.keys()):
                    pos = self.portfolio.positions.get(ticker)
                    if pos is None:
                        continue        # row S12: sold by the owner meanwhile
                    if ir.is_due(pos, datetime.utcnow()):
                        continue  # pending square-off cannot grow its position
                    if not qe.executable(prices, ticker, now):
                        continue
                    # Row X8: a pyramid add is a buy - a price at most 60 s
                    # old (one re-fetch of the book) or no add this pass.
                    ltp = self._fresh_fill_price(ticker, prices,
                                                 also=list(self.portfolio.positions))
                    if ltp is None:
                        continue
                    if self._under_covered_stop(pos, ltp):
                        continue  # row U18: at or under its stop (it may be waiting for the close check)
                    plan = pyramid_plan(pos, ltp, self.portfolio.cash, cfg)
                    if plan is None:
                        continue
                    add_qty, notional = plan
                    fill = slippage_price(ltp, "BUY", cfg)
                    try:
                        next_basis = fees.add_basis(pos, add_qty, fill, now)
                    except ValueError:
                        continue    # row S12: e.g. the owner sold it during the re-fetch
                    buy_cost = next_basis["orders"][-1]["fee"]["total"]
                    if add_qty * fill + buy_cost > self.portfolio.cash + 1e-8:
                        continue
                    with self.portfolio._lock:
                        if self.portfolio.positions.get(ticker) is not pos:
                            continue    # row S12: the owner sold it before the book was free
                        try:
                            # Row S13 (review of 9 Dec): the same booking check as
                            # every buy and sale - one named MARKET_CLOSED_AT_BOOKING
                            # line per holding and day.
                            self._booking_check(ticker, "BUY", "PYRAMID_ADD", now)
                        except ValueError:
                            continue
                        if not qe.fill_fresh(prices, ticker, datetime.utcnow()):
                            continue    # row X8: aged past 60 s waiting for the book
                        if self.portfolio.entry_block_reason() == "settings_not_read":
                            continue
                        if self.portfolio.entry_block_reason():
                            self._journal_once_a_day("PORTFOLIO_SAVE_ENTRY_HALT", now, {
                                "why": "Pyramid buys paused until the current book save is acknowledged; exits remain active.",
                                "reason": self.portfolio.entry_block_reason()})
                            continue
                        # An add spends the holding's own segment share, even
                        # when refresh runs under a different active mode.
                        # Recheck under the book lock after planning: another
                        # entry may have consumed the room in the meantime.
                        from . import category_budget as cb
                        category = cb.category_of(pos)
                        left = cb.room(cfg, self.portfolio.positions, category,
                                       self.portfolio.equity(marks))
                        if left is not None and add_qty * fill > left + 1e-8:
                            self.portfolio.decision_journal.append({
                                "ts": now.isoformat(), "action": "PYRAMID_CATEGORY_BUDGET_FULL",
                                "ticker": ticker, "category": category,
                                "wanted": add_qty * fill, "room": left,
                                "why": "Pyramid tranche exceeds its segment's remaining allocation; existing protection remains active.",
                            })
                            continue
                        if add_qty * fill + buy_cost > self.portfolio.cash + 1e-8:
                            continue
                        self.portfolio.cash -= add_qty * fill + buy_cost
                        pos.cost_basis = next_basis
                        prev_adds = pos.pyramid_adds
                        before = de.protection(pos)
                        apply_pyramid(pos, add_qty, fill)
                        de.amendment(pos, before, "PYRAMID_ADD", now, portfolio=self.portfolio, details={"qty": add_qty, "fill": fill, "buy_costs": copy.deepcopy(next_basis["orders"][-1]["fee"])})
                        self.portfolio.decision_journal.append({
                            "ts": now.isoformat(), "action": "PYRAMID_ADD",
                            "ticker": ticker, "add_qty": add_qty,
                            "price": round(fill, 2), "tranche": prev_adds + 1,
                            "new_qty": pos.qty, "new_avg_entry": round(pos.entry_price, 2),
                            "why": f"Winner up {(ltp/pos.entry_price-1)*100:.1f}% — pyramid tranche {prev_adds+1}.",
                        })
            except Exception as e:
                log.warning("Pyramid add failed: %s", e)

        # If kill switch tripped, force-close everything else — unless exits are
        # disabled (buy-and-hold). AUDIT FIX A2: only names with a REAL quote
        # are closed; an unpriced name stays open (visible above) instead of
        # being force-filled at its entry price.
        if (self.risk.kill_switch and kill_switch_enabled(cfg)
                and not getattr(cfg, "disable_exits", False)
                and not marking_only):
            for ticker in list(self.portfolio.positions.keys()):
                held = self.portfolio.positions.get(ticker)
                if held is None:
                    continue  # row S12: sold by the owner meanwhile
                if ir.is_due(held, now):
                    continue  # deadline recovery owns the fresh quote/retry
                price = prices.get(ticker)
                if not price or price <= 0:
                    continue
                # Row X8: a fresh price (<= 60 s) or the sale waits.
                price = self._fresh_fill_price(ticker, prices,
                                               also=list(self.portfolio.positions))
                if price is None:
                    continue
                held = self.portfolio.positions.get(ticker)
                if held is None:
                    continue  # row S12: sold by the owner meanwhile
                decision = de.exit_decision(held, prices, datetime.utcnow())
                de.put(decision, "kill_switch", {"daily_pnl_pct": self.risk.daily_pnl_pct(current_eq),
                       "latched": self.risk.kill_switch, "baseline": self.risk.day_start_equity},
                       cfg.daily_loss_halt_pct, passed=True, role="exit_trigger")
                try:
                    with de.capture(decision):
                        self._close(ticker, price, "KILL_SWITCH", now)
                except ValueError as exc:
                    if str(exc).startswith("position_gone"):
                        continue        # row S12
                    if str(exc).startswith(("market_closed_at_booking", "intraday_market_closed")):
                        # both mean the market is closed (an intraday holding's own
                        # refusal is raised only outside the session)
                        de.journal_exit(self.portfolio, decision, "held", str(exc))
                        break           # row S13: the rest waits; the new day resets (owner 8 Dec)
                    if not self._held_for_later(exc):
                        raise           # review of 9 Dec: an expired 1-minute candle waits too
                    de.journal_exit(self.portfolio, decision, "held", str(exc))
                    continue
                exits.append(ticker)

        # P1/F3: drawdown-ladder crash brake — sells the worst positions when
        # the book falls -10% / -15% / -20% from its peak. Runs EVEN in hold
        # mode. Rules (owner order 2026-10-02) live in _update_drawdown.
        if not marking_only:
            self._freshen_for_fill(prices, list(self.portfolio.positions))   # row X8
        executable = qe.select(prices, lambda t, px: self.portfolio.positions.get(t) is not None
                      and not ir.is_due(self.portfolio.positions.get(t), now)
                      and qe.fill_fresh(prices, t, datetime.utcnow()))
        exits.extend(self._update_drawdown(executable, now,
                                           cut_allowed=not marking_only,
                                           marks=marks))

        if next_due is not None and ir.utc(datetime.utcnow()) >= next_due:
            exits.extend(self._sweep_due_intraday())   # row S13 review: the pass crossed 15:25 after its loop
        self._record_equity(marks, now)
        self.portfolio.save()
        summary = self._summary_dict(marks)
        summary["exits_this_refresh"] = exits
        return summary

    def _next_intraday_deadline(self):
        """The earliest intraday deadline still ahead (UTC), or None."""
        now = ir.utc(datetime.utcnow())
        return min((d for d in (ir.deadline(p) for p in list(self.portfolio.positions.values()))
                    if d is not None and d > now), default=None)

    def _sweep_if_crossed(self, next_due):
        """Square off once when `next_due` has passed; returns the deadline
        still to watch (None once swept)."""
        if next_due is not None and ir.utc(datetime.utcnow()) >= next_due:
            self._sweep_due_intraday()
            return None
        return next_due

    def _sweep_due_intraday(self) -> list:
        """Row S13 review (9 Dec): square off due intraday holdings from inside a
        long pass (the 15:25 job waits for the pass's mode lock). Never raises:
        when another thread holds the mode lock, that pass or the minute job
        squares off instead."""
        from .modes import ModeBusy
        if not any(ir.is_due(p, datetime.utcnow()) for p in list(self.portfolio.positions.values())):
            return []
        try:
            return self.square_off_intraday()
        except ModeBusy:
            return []

    # ---------- internals ----------

    def _check_entry_persistence(self, decision=None) -> None:
        reason = self.portfolio.entry_block_reason()
        if decision is not None:
            de.put(decision, "portfolio_save", reason or "acknowledged_or_local_only",
                   "Current book save acknowledged; no pending failure", passed=reason is None,
                   reason=reason or "No failed portfolio checkpoint")
        if reason == "settings_not_read":
            raise ValueError(reason)            # said once a day in its own line (state.say_settings_unread)
        if reason:
            self._journal_once_a_day("PORTFOLIO_SAVE_ENTRY_HALT", datetime.utcnow(), {
                "why": "New buys paused until a portfolio save is acknowledged. Protective exits and save retries remain active.",
                "reason": reason})
            raise ValueError(reason)

    @_book_lock
    def _open(self, pick: dict, qty: int, fill_price: float, now: datetime,
              cfg: Optional[Config] = None, *, initial_stop: Optional[float] = None) -> None:
        """Book a new position. `cfg` is the trade category's config; the
        engine's own (the live shared one) when not given. Audit F-17
        (2026-10-02): an owner limit fill passes a momentum COPY here instead
        of flipping the shared cfg.mode for the duration of the fill."""
        self._check_entry_persistence(pick.get("decision"))
        cfg = cfg if cfg is not None else self.cfg
        self._strategy_batch_guard(cfg, pick.get("decision"))
        if (not ir.entry_allowed(cfg.mode, now)
                or not ir.entry_allowed(cfg.mode, datetime.utcnow())):
            raise ValueError("intraday_entry_deadline")
        # Audit S-12 (2026-10-02): the target is computed BEFORE the BUY line
        # so the line can carry how it was set (k, ATR, band) — it used to be
        # computed after, and the journal never said.
        target_price = self._target_for(pick, fill_price, cfg=cfg, now=now)
        # OWNER ORDER 2026-10-05 ("Go for A"): the stop is sized the same way
        # — the wider of the category stop and 2 x the name's own ATR, capped
        # (momentum only; see targets.py for the measurement). Computed here
        # so the BUY line carries how it was set.
        stop_price = (self._stop_for(pick, fill_price, cfg=cfg)
                      if initial_stop is None else float(initial_stop))
        if initial_stop is not None and not (math.isfinite(stop_price) and 0 < stop_price < fill_price):
            raise ValueError("invalid_proposed_stop")
        # Slow target/scoring work can outlive the bar or the entry window.
        # Recheck immediately before any journal/cash/position write. Owner
        # instructions have their own path and do not claim automatic signals.
        decision_path = (pick.get("decision") or {}).get("path")
        if cfg.mode == "intraday" and decision_path in ("scan", "ocean"):
            final_clock = datetime.utcnow()
            _, data_check = ib.validate(pick.get("history"), final_clock,
                                        min_bars=ib.required_bars(cfg))
            de.put(pick["decision"], "intraday_data_final", data_check, "still current at booking",
                   state="passed" if data_check["status"] == "ready" else "unavailable", reason=data_check["reason"])
            if data_check["status"] != "ready":
                raise ValueError("intraday_data_" + data_check["reason"])
        if not ir.entry_allowed(cfg.mode, datetime.utcnow()):
            raise ValueError("intraday_entry_deadline")
        quote = pick.get("quote_evidence") or {}
        if quote.get("source") == "upstox_1min_delayed":
            batch = qe.QuoteBatch({pick["ticker"]: quote.get("price")},
                                  evidence={pick["ticker"]: quote})
            quote_ok = qe.executable(batch, pick["ticker"], datetime.utcnow())
            if pick.get("decision"):
                de.put(pick["decision"], "quote_final", qe.observation(batch, pick["ticker"], datetime.utcnow()),
                       "Executable completed candle at booking", passed=quote_ok)
            if not quote_ok:
                raise ValueError("intraday_quote_expired_before_booking")
        notional = qty * fill_price
        cost_basis = fees.new_basis(qty, fill_price, cfg.mode, now, pick["ticker"], sector=cfg.sector_map.get(pick["ticker"], ""))
        buy_cost = cost_basis["orders"][0]["fee"]["total"]
        self._check_entry_persistence(pick.get("decision"))
        if notional + buy_cost > self.portfolio.cash + 1e-8:
            raise ValueError("costs_cash_short")
        # This is the final locked booking boundary for scans, owner entries
        # and limits. A prior eligibility check cannot reserve a cash share.
        # Retained marks value the book here; they are never execution prices.
        from . import category_budget as cb
        category = self._loss_halt_category(pick, cfg)
        left = cb.room(cfg, self.portfolio.positions, category,
                       self.portfolio.equity({}))
        within_share = left is None or notional <= left + 1e-8
        if pick.get("decision") is not None:
            de.put(pick["decision"], "category_budget_final",
                   {"category": category, "notional": notional, "room": left},
                   "Entry cost within remaining segment allocation at booking",
                   passed=within_share, state="skipped" if left is None else None)
        if not within_share:
            raise ValueError("category_budget_full")
        if self._active_strategy_batch() is not None:
            self._strategy_batch_guard(cfg, pick.get("decision"))
            if not self._strategy_batch_quote_ok(pick, datetime.utcnow(), require_request=True):
                raise ValueError("strategy_batch_quote_unavailable_or_stale")
            # capture_entry reads pick.decision, so attach authority before
            # both immutable trade evidence and forward-observation capture.
            pick.setdefault("decision", de.new(pick["ticker"], cfg.mode,
                            "ocean" if pick.get("ocean") else "scan", now, pick.get("history")))
            self._strategy_batch_decision(pick["decision"])
        quote = pick.get("quote_evidence") or {}
        if quote.get("source") == "upstox":
            # Row X8: the final booking boundary - a real-time price at most
            # 60 s old by its receipt time (a wait for the book lock behind a
            # save can age it). The caller skips the buy. After the strategy
            # batch's own request-bound check, which names its refusal first.
            fresh = qe.evidence_fill_fresh(quote, pick["ticker"], datetime.utcnow())
            if pick.get("decision"):
                de.put(pick["decision"], "quote_age_final",
                       qe.observation(qe.QuoteBatch({pick["ticker"]: quote.get("price")},
                                                    evidence={pick["ticker"]: quote}),
                                      pick["ticker"], datetime.utcnow()),
                       f"Real-time price at most {qe.FILL_MAX_AGE_SECONDS} s old at booking",
                       passed=fresh)
            if not fresh:
                raise ValueError("quote_stale_before_booking")
        if cfg.mode != "intraday":
            # Row S13: market hours re-checked at the booking itself (intraday
            # has its own 15:25 deadline above). Before anything is written.
            self._booking_check(pick["ticker"], "BUY", "entry", now)
        decision = copy.deepcopy(pick.get("decision") or de.new(pick["ticker"], cfg.mode, pick.get("entry_path", "direct"), now, pick.get("history")))
        decision.setdefault("market_context", ci.unavailable(pick["ticker"], now))
        de.put(decision, "entry_deadline_final", ir.utc(now).isoformat(), "Before intraday square-off deadline", passed=True,
               state="skipped" if cfg.mode != "intraday" else None, reason="Final engine guard; other segments exempt")
        decision["quote"] = copy.deepcopy(pick.get("quote_evidence") or qe.observation({}, pick["ticker"], now))
        decision["fill"] = {"price": fill_price, "qty": qty, "notional": notional,
            "stop": stop_price, "target": target_price, "slippage_bps": cfg.slippage_bps,
            "target_method": de.clean(pick.get("target_diag") or {}), "stop_method": de.clean(pick.get("stop_diag") or {})}
        decision["fill"]["buy_costs"] = copy.deepcopy(cost_basis["orders"][0]["fee"])
        decision["sizing"] = de.clean(pick.get("size_diag") or {})
        decision["ifr_multiplier"] = pick.get("ifr_applied_multiplier")
        decision["ifr_last_fire"] = self.portfolio.last_ifr_fire_date
        entry_evidence = de.finish(decision, "bought", pick.get("reasoning", ""))
        trade_evidence = {"schema": 1, "trade_id": decision["id"], "entry": entry_evidence,
                          "amendments": [], "amendments_omitted": 0}
        # SEQ-11: version the actual filled entry. Observation never changes eligibility.
        try:
            from .validation import capture_entry
            trade_evidence["validation"] = capture_entry(self.portfolio, cfg, pick, now, qty)
        except Exception as exc:
            trade_evidence["validation_error"] = type(exc).__name__
        self.portfolio.cash -= notional + buy_cost
        # WHY-BOUGHT journal entry — full decision context, never deleted
        self.portfolio.decision_journal.append({
            "ts": now.isoformat(),
            "action": "BUY",
            "trade_id": trade_evidence["trade_id"],
            "decision_id": decision["id"],
            "evidence": copy.deepcopy(entry_evidence),
            "ticker": pick["ticker"],
            "qty": qty,
            "price": round(fill_price, 2),
            "notional": round(notional, 2),
            "score": round(pick.get("score", 0), 2),
            "components": {k: round(v, 1) for k, v in (pick.get("components") or {}).items()},
            "timing_pass": pick.get("timing_pass"),
            "mode": getattr(cfg, "mode", "?"),
            "regime": self.portfolio.last_regime,
            "drawdown_level": getattr(self.drawdown_gov, "active_level", "?"),
            "ifr_active": (pick["ifr_applied_multiplier"] < 1 if "ifr_applied_multiplier" in pick else None),
            "ifr_multiplier": pick.get("ifr_applied_multiplier"),
            "ifr_last_fire": self.portfolio.last_ifr_fire_date,
            "why": pick.get("reasoning", ""),
            "cash_after": round(self.portfolio.cash, 2),
            # AUDIT FIX A10: where the fill price came from — live_quote when
            # the broker answered, prev_close when it didn't. Never hidden.
            "fill_source": pick.get("fill_source", "prev_close"),
            # Owner order 2026-07-30: how this size was decided (½-Kelly inputs
            # or "fixed"), so any trade's size can be re-derived later.
            "sizing": pick.get("size_diag") or {"mode": "fixed"},
            "target": {"price": target_price,
                       **(pick.get("target_diag") or {})},
            "stop": {"price": stop_price,
                     **(pick.get("stop_diag") or {})},
            # P2: config snapshot so every decision stays reproducible after
            # settings change later.
            "config_snapshot": {
                "stop_loss_pct": cfg.stop_loss_pct,
                "take_profit_pct": cfg.take_profit_pct,
                "cash_reserve_pct": cfg.cash_reserve_pct,
                "sizing_mode": getattr(cfg, "sizing_mode", "fixed"),
                "kelly_fraction": getattr(cfg, "kelly_fraction", 0.0),
                "kelly_ic": getattr(cfg, "kelly_ic", 0.0),
                "kelly_max_pct": getattr(cfg, "kelly_max_pct", 0.0),
                "position_size_value": getattr(cfg, "position_size_value", 0.0),
                "max_position_pct": cfg.max_position_pct,
                "min_score_to_enter": cfg.min_score_to_enter,
                "disable_exits": getattr(cfg, "disable_exits", False),
            },
        })
        # Snapshot the trade category + exit levels at entry so the position
        # carries its own stop/target (the daily scan rotates cfg.mode across
        # intraday/short/swing/positional, so the live cfg won't match later).
        new_pos = PaperPosition(
            ticker=pick["ticker"], qty=qty, entry_price=fill_price,
            entry_date=now, sector=cfg.sector_map.get(pick["ticker"], "Unknown"),
            peak_price=fill_price, entry_score=pick["score"],
            reasoning=pick["reasoning"],
            mode=getattr(cfg, "mode", ""),
            trade_evidence=copy.deepcopy(trade_evidence),
            cost_basis=cost_basis,
            stop_price=stop_price,
            # Row S25: the stop width accepted at this buy, kept on the holding
            entry_stop_width=((fill_price - stop_price) / fill_price
                              if 0 < (stop_price or 0) < fill_price else 0.0),
            entry_stop_width_source=("entry" if 0 < (stop_price or 0) < fill_price else ""),
            # OWNER ORDER 2026-09-10 ("C- k x ATR"): the target is k average
            # days of range away, per horizon, not a flat percentage — a quiet
            # name gets a nearer target than a wild one. Falls back to the
            # mode's fixed percentage when the ATR cannot be computed; the
            # diagnostic in the BUY journal says which was used, so a screen
            # can never show an ATR target that was really the old number.
            target_price=target_price,
            # the tag is the Ocean slot counter (max 8) and the audit trail
            tags=(["ocean"] if pick.get("ocean") else []),
            # Item 19: where the target came from (valuation base or k x ATR)
            val_target=copy.deepcopy(pick.pop("val_target", None) or {}),
        )
        # Row S12 review (8 Dec): the holdings dict is REPLACED, never changed in
        # place, so a pass reading the old one (owner sales run anytime) never
        # meets "dictionary changed size during iteration".
        self.portfolio.positions = {**self.portfolio.positions, pick["ticker"]: new_pos}
        pm.remember(self.portfolio.positions[pick["ticker"]], fill_price,
                    "entry_fill", now, asof=now.date().isoformat())
        ir.ensure(self.portfolio.positions[pick["ticker"]], now)

    def _store_momentum_shortlist(self, ranked: list, history: dict,
                                  skip_by_t: dict, now: datetime,
                                  abs_mom_ok) -> None:
        """The momentum pass's own record for the trigger /
        news scope (audit S-11 / S-13, 2026-10-02). Kept small on purpose —
        only rows at or above the floor, plus the top 50 tickers in rank
        order — because it rides in the portfolio document.

        `liq` is the entry gate's own liquidity verdict
        (`risk_v2.passes_liquidity`, same inputs as the gate) computed for
        EVERY stored row. The old shortlist read "no liquidity_* outcome" as
        "cleared liquidity", but a pass stopped earlier by the breadth band,
        a halt or the market clock never reaches the liquidity gate, so an
        illiquid name read as cleared. None = no history to judge."""
        from .risk_v2 import passes_liquidity
        cfg = self.cfg
        floor = er.floor_of(cfg)
        rows: dict = {}
        for r in ranked:
            t = r["ticker"]
            if float(r["score"]) < floor:
                continue
            liq, why = None, "no_history"
            h = history.get(t)
            if h is not None:
                try:
                    liq, why = passes_liquidity(
                        h["Close"], h["Volume"],
                        last_high=float(h["High"].iloc[-1]),
                        last_low=float(h["Low"].iloc[-1]),
                        last_open=float(h["Open"].iloc[-1]),
                        last_close=float(h["Close"].iloc[-1]))
                except Exception:
                    liq, why = None, "liquidity_check_failed"
            rows[t] = {
                "score": round(float(r["score"]), 1),
                "abs_mom": bool(abs_mom_ok(t)),
                "timing": bool(r["timing_pass"]),
                "liq": liq, "liq_why": (why or "")[:60],
                "outcome": skip_by_t.get(t, ""),
                "c": {k: round(float(v), 1)
                      for k, v in (r.get("components") or {}).items()},
            }
        self.portfolio.momentum_shortlist = {
            "ts": now.isoformat(), "mode": MOMENTUM_MODE,
            "score_floor": floor,
            "top": [r["ticker"] for r in ranked[:50]],
            "rows": rows,
        }

    @staticmethod
    def _throttled_qty(qty: int, throttle: float, fill: float,
                       slab: float) -> int:
        """Apply the IFR / drawdown size throttle to an approved quantity.

        AUDIT F-5 (2026-10-02): a throttle shrinks a bet, it never takes it
        below the owner's minimum ticket. The slab (owner order 2026-09-10,
        "150000 slab as minimum") was being halved to Rs 75,000 AFTER the risk
        check had approved it. Never more than the approved quantity."""
        out = int(qty * throttle)
        if throttle < 1.0 and slab > 0 and fill > 0 and qty * fill >= slab:
            out = max(out, min(int(qty), int(math.ceil(slab / fill))))
        return out

    def _target_for(self, pick: dict, fill_price: float,
                    cfg: Optional[Config] = None,
                    now: Optional[datetime] = None) -> float:
        """Target for a new position: k x ATR (owner order 2026-09-10),
        replaced by the valuation base when the name's stored record is
        judged (item 19, owner order 2026-10-21) — see _valuation_target.

        `pick` carries the scan's own history frame under "history" when the
        caller has one; without it the fallback is the mode's fixed percentage
        — never an invented range.
        """
        from .targets import target_price_for
        cfg = cfg if cfg is not None else self.cfg
        df = pick.get("history")
        try:
            price, diag = target_price_for(
                getattr(cfg, "mode", ""), float(fill_price), df,
                float(cfg.take_profit_pct))
        except Exception:
            log.exception("ATR target failed — mode percentage used")
            diag = {"source": "fixed", "reason": "atr_failed"}
            price = round(float(fill_price) * (1 + cfg.take_profit_pct), 2)
        pick["target_diag"] = diag
        try:
            return self._valuation_target(pick, float(fill_price), price, cfg, now)
        except Exception:
            log.exception("valuation exit target failed — k x ATR kept")
            pick["val_target"] = {"source": "k_atr", "reason": "valuation_failed"}
            return price

    def _valuation_target(self, pick: dict, fill: float, k_atr: float,
                          cfg: Config, now: Optional[datetime]) -> float:
        """ITEM 19 (owner order 2026-10-21, "Wire A3" + "Exit as tested").

        Every new buy — scan, Ocean, owner BUY, limit fill (they
        all come through _open) — takes the name's valuation base as its
        target when the stored record is judged (attractive / watch, range
        OK), at most RECORD_MAX_AGE_DAYS old and above fill x 1.05: the rule
        measured in the pre-registered study (TEST +5.68% vs k x ATR
        +5.46%). Else k x ATR exactly as before, with the reason. Intraday
        is left out: it is squared off the same day. A hand-typed target on
        the owner ticket replaces either one afterwards (orders.py)."""
        from . import valuation_exit as VE
        k_diag = dict(pick.get("target_diag") or {})
        now = now or datetime.utcnow()
        today = self._ist(now).date()
        mode = getattr(cfg, "mode", "") or MOMENTUM_MODE
        enabled = bool(getattr(cfg, "valuation_exit_enabled", True))
        rec = None
        if not enabled:
            target, vdiag = None, {"reason": "disabled"}
        elif mode == "intraday":
            target, vdiag = None, {"reason": "intraday"}
        elif not VE.ready():
            target, vdiag = None, {"reason": "no_reader"}
        else:
            rec = VE.records_for([pick["ticker"]]).get(pick["ticker"])
            target, vdiag = VE.target_from_record(rec, fill, today)
            if target is not None:
                # row S29: a split or bonus since the statements makes the base
                # too high by its ratio
                refused = VE.share_basis(rec, pick["ticker"], today)
                if refused:
                    target, vdiag = None, refused
        if target is None:
            pick["val_target"] = {"source": "k_atr", "reason": vdiag.get("reason"),
                                  "k_atr_target": k_atr}
            pick["target_diag"] = {**k_diag, "k_atr_target": k_atr,
                                   "valuation": vdiag.get("reason"),
                                   **({"valuation_detail": vdiag} if vdiag.get("ex_date") else {})}
            return k_atr
        sector_index = rec.get("sector_index") or VE.MARKET_SECTOR
        kind, name = VE.leg_for(sector_index)
        pick["val_target"] = {
            "source": "valuation", "base": target, "asof": vdiag["asof"],
            "verdict": vdiag["verdict"], "family": vdiag["family"],
            "t_entry": target, "k_atr_target": k_atr,
            # levels at the BUY (the latest stored close); the re-mark reads
            # the anchor day's own close and falls back to these
            "sensex_entry": VE.level("sensex"),
            "sector_entry": VE.level(kind, name),
            "sector_index": sector_index, "beta": rec.get("beta"),
            "entry_fill_date": today.isoformat(), "anchor_date": today.isoformat(),
            "last_remark_month": None, "remarks": [], "exit_due": False,
        }
        pick["target_diag"] = {"source": "valuation", "base": target,
                               "asof": vdiag["asof"], "verdict": vdiag["verdict"],
                               "family": vdiag["family"], "k_atr_target": k_atr,
                               "k_atr_source": k_diag.get("source")}
        return target

    def _valuation_pass(self, prices: dict, history: dict, now: datetime,
                        retarget: bool = True) -> None:
        """ITEM 19 on HELD positions: the A3 re-target (in-session passes
        only — `retarget`), then the monthly re-mark (see
        trading/valuation_exit.py). Switched off = nothing here runs and
        every held target stays as it is."""
        from . import valuation_exit as VE
        if not bool(getattr(self.cfg, "valuation_exit_enabled", True)):
            return
        if not self.portfolio.positions or not VE.ready():
            return
        today = self._ist(now).date()
        if retarget:
            self._valuation_retarget(VE, today, now, prices)
        for ticker in list(self.portfolio.positions.keys()):
            pos = self.portfolio.positions.get(ticker)
            if pos is None:
                continue                # row S12: sold by the owner meanwhile
            vt = getattr(pos, "val_target", None) or {}
            if vt.get("source") not in VE.SOURCE_SET:
                continue
            month = VE.month_closed(today, vt.get("last_remark_month"))
            if month is None:
                continue
            try:
                self._valuation_remark(VE, pos, vt, month, history, prices, now)
            except Exception:
                # one bad position never stops the others' re-marks
                log.exception("valuation re-mark failed for %s", ticker)
                self._journal_once_a_day("VALUATION_PASS_FAILED", now, {
                    "ticker": ticker,
                    "why": f"re-mark of {ticker} raised; its target is unchanged"})

    def _valuation_retarget(self, VE, today, now: datetime,
                            prices: Optional[dict] = None) -> None:
        """A3 ("also do it on open positions"): a held position still on
        k x ATR (or opened before item 19) whose record NOW qualifies —
        judged, fresh, base above its ENTRY price x 1.05, and still judged at
        this pass's price (VE.retarget_price_ok) — takes the base as its
        target, once. Hand-set levels and intraday positions are left
        alone. Legs are anchored at today."""
        cand = []
        for t, pos in self.portfolio.positions.items():
            vt = getattr(pos, "val_target", None) or {}
            if vt.get("source") not in (None, "", "k_atr") or vt.get("retargeted"):
                continue
            if getattr(pos, "custom_levels", False):
                continue
            if (getattr(pos, "mode", "") or "") == "intraday":
                continue
            cand.append(t)
        if not cand:
            return
        recs = VE.records_for(cand)
        for t in cand:
            try:
                self._valuation_retarget_one(VE, t, recs.get(t), today, now,
                                             (prices or {}).get(t))
            except Exception:
                # one bad position never stops the others' re-targets
                log.exception("valuation re-target failed for %s", t)
                self._journal_once_a_day("VALUATION_PASS_FAILED", now, {
                    "ticker": t,
                    "why": f"re-target of {t} raised; its target is unchanged"})

    def _valuation_retarget_one(self, VE, t: str, rec, today, now: datetime,
                                price=None) -> None:
        """A3 for one held position (see _valuation_retarget)."""
        pos = self.portfolio.positions.get(t)
        if pos is None:
            return                      # row S12: sold by the owner meanwhile
        target, diag = VE.target_from_record(rec, pos.entry_price, today)
        if target is None:
            return
        from . import corporate_actions as _ca
        absorbed = _ca.absorbed_actions(pos)
        if absorbed:
            # VAL-16, the second door. This position has been through a split
            # or bonus since it was bought. The stored valuation is built from
            # per-share figures in the company's statements at whatever share
            # count they carried when last fetched; the app cannot tell
            # whether that includes the action. When it does not, a base that
            # failed entry x 1.05 the day before clears it ratio-times over
            # against the restated entry (Rs 980 on a Rs 100 share, "upside
            # 880%"). Waiting for a newer record does not help - its date is
            # the date of the PRICE it was valued at, not of the statements.
            # So it is not re-targeted at all; it keeps its k x ATR target.
            # Said once, on the position's own record.
            vt = getattr(pos, "val_target", None) or {}
            if list(vt.get("retarget_held_back") or []) != absorbed:
                pos.val_target = {**vt, "retarget_held_back": list(absorbed)}
                self.portfolio.decision_journal.append({
                    "ts": now.isoformat(), "action": "VALUATION_RETARGET_HELD_BACK",
                    "ticker": t, "record_asof": str((rec or {}).get("asof") or ""),
                    "record_base": VE.num((rec or {}).get("base_target")),
                    "entry_price": round(float(pos.entry_price or 0.0), 2),
                    "corporate_actions": list(absorbed),
                    "why": (f"{t} has been through a split or bonus since it was "
                            f"bought ({', '.join(absorbed)}). The stored valuation "
                            "works from per-share figures in the company's "
                            "statements, which may not include that change, so a "
                            "valuation target could be several times too high "
                            f"(its record reads {(rec or {}).get('base_target')} "
                            f"against an entry of {float(pos.entry_price or 0.0):,.2f}). "
                            "It is not re-targeted; it keeps its current target.")})
            return
        # row S29: bought after a split or bonus the statements do not carry -
        # the position absorbed nothing, so the check above cannot see it. Not
        # known today = asked again at the next pass.
        if VE.share_basis(rec, t, today):
            return
        # the study's re-target read a verdict on that same close: a price
        # now above base x 1.10 or the range high would read unattractive
        if not VE.retarget_price_ok(rec, price)[0]:
            return
        old = float(getattr(pos, "target_price", 0.0) or 0.0)
        sector_index = rec.get("sector_index") or VE.MARKET_SECTOR
        kind, name = VE.leg_for(sector_index)
        entry_day = VE.as_date(getattr(pos, "entry_date", None))
        # built in full before anything on the position changes
        vt = {
            "source": "retarget", "retargeted": True,
            "retarget_date": today.isoformat(), "old_target": round(old, 2),
            "base": target, "asof": diag["asof"], "verdict": diag["verdict"],
            "family": diag["family"], "t_entry": target, "k_atr_target": round(old, 2),
            "sensex_entry": VE.level("sensex"), "sector_entry": VE.level(kind, name),
            "sector_index": sector_index, "beta": rec.get("beta"),
            "entry_fill_date": entry_day.isoformat() if entry_day else "",
            "anchor_date": today.isoformat(),
            "last_remark_month": None, "remarks": [], "exit_due": False,
        }
        before = de.protection(pos)
        pos.target_price = target
        pos.val_target = vt
        de.amendment(pos, before, "VALUATION_RETARGET", now, portfolio=self.portfolio, details=diag)
        self.portfolio.decision_journal.append({
            "ts": now.isoformat(), "action": "VALUATION_RETARGET",
            "ticker": t, "old_target": round(old, 2), "new_target": target,
            "asof": diag["asof"], "verdict": diag["verdict"],
            "family": diag["family"], "price": round(float(price), 2),
            "why": (f"Held on k x ATR ({old:,.2f}); its valuation record of "
                    f"{diag['asof']} is {diag['verdict']} with base "
                    f"{target:,.2f} above entry {pos.entry_price:,.2f} x "
                    f"{VE.VALUATION_EXIT_MARGIN} — the base is its target "
                    "now (owner order 2026-10-21, 'also do it on open "
                    "positions'), re-marked each closed month."
                    + (f" The price {float(price):,.2f} is already at or above "
                       "it, so it takes profit on this pass."
                       if float(price) >= target else "")),
        })

    def _valuation_remark(self, VE, pos, vt: dict, month: str, history: dict,
                          prices: dict, now: datetime) -> None:
        """A2: re-mark ONE valuation target for a closed month."""
        me = VE.month_end(month)
        anchor = VE.as_date(vt.get("anchor_date"))
        if me is None or anchor is None or anchor >= me:
            # bought / re-targeted after that month-end: nothing to re-mark
            vt["last_remark_month"] = month
            return
        me_iso, an_iso = me.isoformat(), anchor.isoformat()
        from . import corporate_actions as _ca
        stale = _ca.val_target_unrestated(pos)
        if stale:
            # This position absorbed a split / bonus BEFORE the anchors were
            # restated with it (fixed 2026-11-30), so t_entry is still on the
            # old per-share basis. Re-marking would write a target off by the
            # ratio - again. Whether an earlier re-mark already did so cannot
            # be read from the record, so nothing is repaired by guesswork:
            # the position is named (journal + the Positions page) and its
            # target is left exactly where it is. Stop, trail and max-hold
            # are per-share levels the adjuster DID restate and still protect.
            vt["last_remark_month"] = month
            pos.val_target = vt
            self.portfolio.decision_journal.append({
                "ts": now.isoformat(), "action": "VALUATION_REMARK",
                "ticker": pos.ticker, "month": month, "skipped": True,
                "reason": "anchors_predate_corporate_action",
                "corporate_actions": stale,
                "target_price": round(float(pos.target_price or 0.0), 2),
                "entry_price": round(float(pos.entry_price or 0.0), 2),
                "why": (f"{month}: {pos.ticker} went through a split, bonus or "
                        f"consolidation ({', '.join(stale)}) after its valuation "
                        "target was set, and the level that target is re-marked "
                        "from was never restated with the shares. It is NOT "
                        "re-marked - the re-mark would start from the old "
                        "per-share level and write a wrong target. Target left "
                        f"at {float(pos.target_price or 0.0):,.2f} against an "
                        f"entry of {float(pos.entry_price or 0.0):,.2f}; if "
                        "that target is far from the price, an earlier re-mark "
                        "has already written a wrong one. Its stop, trail and "
                        "max-hold still protect it; the Positions page marks "
                        "it, and SELL there closes it.")})
            return
        sx_me = VE.level("sensex", None, me_iso)
        if sx_me is None:
            # the month-end close is not stored yet — retried next pass
            self._journal_once_a_day("VALUATION_REMARK_WAITING", now, {
                "month": month,
                "why": (f"Month {month} closed but the Sensex close of {me_iso} "
                        "is not stored yet; valuation targets are re-marked on "
                        "the next pass that has it.")})
            return
        sx_an = VE.level("sensex", None, an_iso) or VE.num(vt.get("sensex_entry"))
        kind, name = VE.leg_for(vt.get("sector_index"))
        leg = vt.get("sector_index") or VE.MARKET_SECTOR
        k_me = VE.level(kind, name, me_iso)
        k_an = VE.level(kind, name, an_iso) or (
            VE.num(vt.get("sector_entry")) if k_me is not None else None)
        if kind == "sector" and (k_me is None or k_an is None):
            # the sector index does not reach these dates: the market leg
            k_me = VE.level("nifty", None, me_iso)
            k_an = VE.level("nifty", None, an_iso)
            leg = f"{VE.MARKET_SECTOR} (no stored {name} close)"
        t_m = VE.remarked_target(vt.get("t_entry"), sx_an, sx_me, k_an, k_me,
                                 vt.get("beta"))
        if t_m is None:
            vt["last_remark_month"] = month
            self.portfolio.decision_journal.append({
                "ts": now.isoformat(), "action": "VALUATION_REMARK",
                "ticker": pos.ticker, "month": month, "skipped": True,
                "why": (f"{month}: a leg level is missing (Sensex {sx_an}->{sx_me}, "
                        f"{leg} {k_an}->{k_me}) — target left at "
                        f"{pos.target_price:,.2f} this month, as the study skipped it.")})
            return
        # A corporate action that took effect AFTER the bar the month would be
        # judged against leaves that close on an ambiguous per-share basis (the
        # back-adjusted history re-fetch may not have landed). The target still
        # moves; the month is not JUDGED against that close - a wrong
        # comparison would sell the name. The date compared is the bar's own:
        # a missing month-end bar makes an earlier one stand in for it.
        # Only a STORED bar can be on the old basis. With no stored bar the
        # month waits for one as it always has, and after the wait the pass's
        # own live price is used - that one is on the current basis, so the
        # comparison is valid and is made.
        close, close_src, bar_day = self._month_end_bar(pos.ticker, history, me, prices)
        ref_day = bar_day if (close_src == "history" and bar_day is not None) else None
        straddle = (_ca.val_target_straddle(vt, ref_day.isoformat())
                    if ref_day is not None else [])
        if straddle:
            close, close_src = None, "corporate_action"
        if (not straddle and close_src != "history"
                and (self._ist(now).date() - me).days <= VE.REMARK_CLOSE_WAIT_DAYS):
            # the study compared T_m with the stock's OWN month-end close; the
            # store gets it with the next morning's top-up — wait for it
            # rather than judge on today's price (retried next pass)
            self._journal_once_a_day("VALUATION_REMARK_WAITING", now, {
                "month": month, "ticker": pos.ticker,
                "why": (f"Month {month} closed but {pos.ticker}'s own close of "
                        f"{me_iso} is not stored yet; its valuation target is "
                        "re-marked on the next pass that has it (after "
                        f"{VE.REMARK_CLOSE_WAIT_DAYS} days the pass's own price "
                        "is used and named).")})
            return
        down = False if straddle else VE.target_down(t_m, close)
        # a target set right after a split from a record valued before it may
        # be on either basis: re-marked as normal, named for the owner's look
        suspect = _ca.val_target_suspect(pos)
        old = float(pos.target_price or 0.0)
        sm, sc = sx_me / sx_an - 1.0, k_me / k_an - 1.0
        beta = VE.num(vt.get("beta"))
        # the history row is built before the position changes
        rows = list(vt.get("remarks") or [])
        rows.append(VE.remark_entry(month, me, sm, sc, beta if beta is not None else 1.0,
                                    t_m, close, leg))
        before = de.protection(pos)
        pos.target_price = round(float(t_m), 2)
        # Row S28 (EXR-11): the sale mark follows the NEWEST judgement. A
        # month judged "down" whose sale could not happen (no executable
        # quote, the exit switched off) used to keep its mark for ever, so a
        # later month that judged the target healthy still sold the holding.
        # Only a real comparison may remove it: a month that compared nothing
        # (a split straddles it, or no close and no price at all), one whose
        # close may be on another share basis (a split or bonus still waiting
        # for its price check), one whose newest stored bar is from an earlier
        # month (it may be the very close that set the mark), and every early
        # return above leave the mark exactly as it is.
        judged = not straddle and VE.num(close) is not None
        old_bar = bool(judged and ref_day is not None
                       and (ref_day.year, ref_day.month) != (me.year, me.month))
        marked_by = str(vt.get("exit_due_month") or "") if vt.get("exit_due") else None
        ca_open = _ca.unresolved(pos)
        cleared = (judged and not down and marked_by is not None
                   and not ca_open and not old_bar)
        de.amendment(pos, before, "VALUATION_REMARK", now, portfolio=self.portfolio,
                     details={"month": month, **({"exit_due_cleared": True} if cleared else {})})
        vt["remarks"] = rows[-VE.REMARKS_CAP:]
        vt["last_remark_month"] = month
        if down:
            vt["exit_due"] = True
            vt["exit_due_month"] = month
        elif cleared:
            vt["exit_due"] = False
            vt.pop("exit_due_month", None)
        pos.val_target = vt
        # what the target was really compared with (review of 23 Dec: a live
        # price used after the wait was called the month-end close)
        against = "" if not judged else (
            f"this pass's price {close:,.2f} (no close of {me_iso} is stored)" if ref_day is None else
            f"the {ref_day.isoformat()} close {close:,.2f}"
            + ("" if ref_day == me else f" (the last one stored on or before {me_iso})"))
        self.portfolio.decision_journal.append({
            "ts": now.isoformat(), "action": "VALUATION_REMARK",
            "ticker": pos.ticker, "month": month, "month_end": me_iso,
            "old_target": round(old, 2), "new_target": pos.target_price,
            "sensex_move_pct": round(sm * 100, 2), "sector_move_pct": round(sc * 100, 2),
            "sector_leg": leg, "beta": beta if beta is not None else 1.0,
            "beta_source": "record" if beta is not None else "fallback_1",
            "close": None if close is None else round(close, 2),
            "close_source": close_src, "close_day": None if ref_day is None or not judged else ref_day.isoformat(),
            "exit_due": bool(vt.get("exit_due")),
            "why": (f"{month} closed: target {old:,.2f} -> {pos.target_price:,.2f} "
                    f"(Sensex {sm * 100:+.2f}%, {leg} {sc * 100:+.2f}%, beta "
                    f"{beta if beta is not None else 1.0:.2f}). "
                    + ("Not judged against the month-end close this month: "
                       f"{', '.join(str(c.get('key')) for c in straddle)} took "
                       f"effect after {ref_day.isoformat()}, the day of the "
                       "stored close it would be compared with, so that close "
                       "may still be on the old per-share basis. The judgement "
                       "resumes next month."
                       if straddle else
                       f"At or below {against} — exits on "
                       "the next in-session pass (VAL_TARGET_DOWN)."
                       if down else
                       f"Not judged this month: no close of {me_iso} is stored "
                       "and no price came in, so there was nothing to compare "
                       "the target with. The judgement resumes next month."
                       if not judged else f"Above {against} — held.")
                    + ((f" The sale mark set {('for ' + marked_by) if marked_by else 'by an earlier month'} "
                        "is removed: that sale never happened and this newer "
                        "judgement says hold.") if cleared else "")
                    + ((f" The sale mark set {('for ' + marked_by) if marked_by else 'by an earlier month'} "
                        "stays: this month compared nothing, so it still sells "
                        "on the next in-session pass with a price.")
                       if not judged and marked_by is not None else
                       f" The sale mark set {('for ' + marked_by) if marked_by else 'by an earlier month'} "
                       "stays: a split or bonus on this stock is still being "
                       "checked, so this month's close may be on another "
                       "share basis. It still sells on the next in-session "
                       "pass with a price."
                       if judged and not down and marked_by is not None and ca_open else
                       f" The sale mark set {('for ' + marked_by) if marked_by else 'by an earlier month'} "
                       f"stays: the stock has no stored close in {month}, so there "
                       "is no newer price that says hold. It still sells on the "
                       "next in-session pass with a price."
                       if judged and not down and marked_by is not None and old_bar else "")
                    + ((" CHECK THIS TARGET: it was set on or right after a split "
                        f"or bonus ({', '.join(suspect)}) from a valuation dated "
                        "before it, so it may be on the old per-share price. It "
                        "is still re-marked; if it is many times the price it is "
                        "wrong, and only the stop, trail and max-hold protect "
                        "the position.") if suspect else "")),
            **({"judgement": "skipped_corporate_action",
                "corporate_actions": [c.get("key") for c in straddle]}
               if straddle else {} if judged else
               {"judgement": "skipped_no_close"}),
            **({"exit_due_cleared": True, "exit_due_was_set_for": marked_by or None}
               if cleared else {}),
            **({"check": "target_set_right_after_corporate_action",
                "set_after": suspect} if suspect else {}),
        })

    @staticmethod
    def _month_end_bar(ticker: str, history: dict, me, prices: dict):
        """(close, source, bar_day): the stock's own stored close on or
        before the month-end when its history reaches that day - with the
        DATE of that bar - else the live price of this pass ("live_mark",
        no bar), else (None, "none", None)."""
        frame = (history or {}).get(ticker)
        try:
            c = frame["Close"].dropna()
            c.index = pd.to_datetime(c.index)
            if len(c) and c.index[-1].date() >= me:
                part = c[c.index <= pd.Timestamp(me)]
                if len(part):
                    return float(part.iloc[-1]), "history", part.index[-1].date()
        except Exception:
            pass
        px = (prices or {}).get(ticker)
        if px and float(px) > 0:
            return float(px), "live_mark", None
        return None, "none", None

    def _stop_for(self, pick: dict, fill_price: float,
                  cfg: Optional[Config] = None) -> float:
        """Stop for a new position (owner order 2026-10-05, "Go for A"):
        the wider of the category's stop and ATR_STOP_K x ATR14, capped —
        momentum only, measured in research/stop_cooldown_study. Every other
        case, and any failure, is the category's fixed stop; the diagnostic
        on the pick says which."""
        from .targets import stop_price_for
        cfg = cfg if cfg is not None else self.cfg
        df = pick.get("history")
        try:
            price, diag = stop_price_for(
                getattr(cfg, "mode", ""), float(fill_price), df,
                float(cfg.stop_loss_pct),
                enabled=bool(getattr(cfg, "atr_stop_enabled", True)))
        except Exception:
            log.exception("ATR stop failed — category stop used")
            pick["stop_diag"] = {"source": "fixed", "reason": "atr_failed"}
            return round(float(fill_price) * (1 + cfg.stop_loss_pct), 2)
        pick["stop_diag"] = diag
        return price

    # ------------------------------------------------------------------
    # Row S22 (EXR-04): one share basis inside a held stock's stored history
    # ------------------------------------------------------------------
    def _ca_rows_cached(self, symbols) -> dict:
        """Parsed corporate-action rows for the held names, read once a
        minute (the marks are taken several times a pass)."""
        from . import corporate_actions as _ca
        syms = tuple(sorted({_ca.bare(t) for t in symbols or [] if t}))
        key = (syms, datetime.utcnow().strftime("%Y-%m-%dT%H:%M"))
        cache = getattr(self, "_ca_rows_cache", None)
        if cache and cache[0] == key:
            return cache[1]
        try:
            rows = _ca.actions_for_many(list(syms)) if syms else {}
        except Exception:                           # noqa: BLE001
            log.exception("corporate-action rows unreadable for the history basis check")
            rows = {}
        self._ca_rows_cache = (key, rows)
        return rows

    def _history_basis(self, history: dict, now: datetime):
        """Row S22 (owner S7 "stored history is adjusted with the company's own
        ratio"; owner 15 Dec "Also rewrite stored history"). Each held stock's
        frame is put on one share basis with its own records as evidence
        (trading.history_basis). Returns (frames, report): report[ticker] =
        {"paused": {"score": reason|None, "danger": reason|None}, "actions":
        [...]}. Never raises: a failure leaves the frames as they were."""
        from . import history_basis as hb, corporate_actions as _ca
        out = dict(history or {})
        report: dict = {}
        held = [(t, p) for t, p in self.portfolio.positions.items() if out.get(t) is not None]
        if not held:
            return out, report
        rows = self._ca_rows_cached([t for t, _ in held])
        copies = (getattr(self.portfolio, "history_basis", None) or {}).get("copies") or {}
        read = set()
        for t, pos in held:
            frame = out[t]
            try:
                days = list(hb._days(frame))
                acts = hb.actions_for_position(pos, rows.get(_ca.bare(t), []), copies,
                                               (getattr(frame, "attrs", None) or {}).get("basis"), days)
                res = hb.classify(frame, acts) if acts else None
                read.add(t)
                if res is None:
                    continue
                window = (hb.WINDOW_MOMENTUM if (getattr(pos, "mode", "") or MOMENTUM_MODE) == MOMENTUM_MODE
                          else hb.WINDOW_COMPOSITE)
                if res.changed:
                    out[t] = res.frame
                for a in res.actions:
                    # what THIS action pauses (review round 2: one ticker-level
                    # pause was written on every undecided action)
                    age = a.get("unknown_age")
                    a["paused"] = [c for c, w in (("score", window), ("danger", hb.WINDOW_DANGER))
                                   if a.get("undecided") and age is not None and age < w]
                report[t] = {"paused": res.paused(window), "peer": res.peer_paused(),
                             "actions": res.actions}
            except Exception:                       # noqa: BLE001
                log.exception("history basis check failed for %s", t)
        try:
            self._note_history_basis(report, now, read=read)
        except Exception:                           # noqa: BLE001
            log.exception("history basis journal failed")
        return out, report

    @staticmethod
    def _basis_evidence(rep: dict) -> dict:
        acts = [{k: a.get(k) for k in ("key", "ratio", "ex_date", "boundary", "state", "reason",
                                       "restated", "first", "last", "evidence", "unknown_days")}
                for a in rep.get("actions") or [] if a.get("state") != "none"]
        return {"paused": [c for c, v in (rep.get("paused") or {}).items() if v],
                "actions": acts}

    def _note_history_basis(self, report: dict, now: datetime, read=None) -> None:
        """Journal the state changes (RESTATED once; UNDECIDED when it starts
        and once an IST day while something is paused; DECIDED whenever a
        pause lifts, also when the undecided days age out of what the checks
        read) and keep the state on the book for the Positions page. The guard
        lives on the book, not in the journal (the XR-060 lesson: the journal
        is trimmed). Records are MERGED (review of 15 Dec): a holding missing
        from one pass keeps its record; for a holding read this pass (`read`),
        a record whose action is no longer one of its actions (a revised
        ex-date's twin closed as the same action) retires, and a read-side
        restatement the stored history no longer needs retires (review round
        2)."""
        from . import history_basis as hb, corporate_actions as _ca
        today = _ca._ist_date(now).isoformat()
        oldest = (_ca._ist_date(now) - timedelta(days=800)).isoformat()
        held = set(self.portfolio.positions)
        read = set(report) if read is None else set(read) | set(report)
        with self.portfolio._lock:
            hbs = dict(getattr(self.portfolio, "history_basis", None) or {})
            states = {k: v for k, v in (hbs.get("state") or {}).items()
                      if isinstance(v, dict) and v.get("ticker") in held
                      and str(v.get("ex_date") or "") >= oldest}
            lines = []

            def _subject(t, a):
                ratio = ("ratio not on record" if a.get("reason") == "ratio_unknown"
                         else f"ratio {float(a.get('ratio') or 0):g}")
                return f"{t}: the split/bonus of {a.get('ex_date')} ({ratio})"

            def _decided(t, k, a, prev, why):
                lines.append({"action": "HISTORY_BASIS_DECIDED", "ticker": t, "key": k,
                              "resumed": list(prev.get("paused") or []),
                              "why": f"{_subject(t, a)}: {why}; {hb.resume_text(prev.get('paused'))} (row S22)."})

            for t in read:
                rep = report.get(t) or {}
                reported = {a["key"] for a in rep.get("actions") or []}
                for k, v in list(states.items()):
                    if v.get("ticker") != t or k in reported:
                        continue
                    if v.get("state") == "undecided" and v.get("paused"):
                        _decided(t, k, v, v, "it is no longer an open split/bonus of this holding "
                                             "(for example a revised ex-date closed as the same action)")
                    states.pop(k, None)
            for t, rep in report.items():
                for a in rep.get("actions") or []:
                    k = a["key"]
                    prev = states.get(k) or {}
                    ap = list(a.get("paused") or [])
                    if a.get("undecided"):
                        st = "undecided"
                    elif a.get("restated"):
                        st = "restated"
                    elif prev.get("state") == "undecided" and a.get("state") != "none":
                        st = "decided"
                    elif (prev.get("state") == "restated" and not prev.get("stored")
                          and a.get("state") == "consistent"):
                        # the stored history no longer needs the read-side
                        # restatement (Upstox or a write put it on one basis)
                        states.pop(k, None)
                        continue
                    else:
                        continue                 # nothing new: a stored restatement stays as it was
                    carried = bool(a.get("carried", True))
                    subject = _subject(t, a)
                    if prev.get("state") == "undecided" and st != "undecided" and prev.get("paused"):
                        _decided(t, k, a, prev, "the stored history is on one share basis again")
                    elif st == "undecided" and prev.get("paused") and not ap and prev.get("state") == "undecided":
                        _decided(t, k, a, prev, "the days it cannot tell are now older than "
                                                "what the checks read")
                    if st == "decided":
                        states.pop(k, None)
                        continue
                    rec = {"ticker": t, "state": st, "reason": a.get("reason"), "carried": carried,
                           "ex_date": a.get("ex_date"),
                           "ratio": None if a.get("reason") == "ratio_unknown" else a.get("ratio"),
                           "bars": a.get("restated"), "first": a.get("first"), "last": a.get("last"),
                           "paused": ap if st == "undecided" else [],
                           "stored": False,
                           "since": prev.get("since") if prev.get("state") == st else now.isoformat(),
                           "journaled_day": prev.get("journaled_day")}
                    if st == "restated" and prev.get("state") != "restated":
                        if carried:
                            what = (f"{a.get('restated')} stored days from {a.get('first')} to "
                                    f"{a.get('last')} were still on the old share price; the score and "
                                    f"danger checks read them divided by {a.get('ratio'):g}, the "
                                    f"company's ratio (owner rule S7), so they compare like with like")
                        else:
                            what = (f"the split/bonus was not carried out, but {a.get('restated')} stored "
                                    f"days from {a.get('first')} to {a.get('last')} had been re-based; "
                                    f"the score and danger checks read them put back on the old share "
                                    f"price (x {a.get('ratio'):g})")
                        lines.append({"action": "HISTORY_BASIS_RESTATED", "ticker": t, "key": k,
                                      "ratio": a.get("ratio"), "ex_date": a.get("ex_date"),
                                      "carried": carried, "bars": a.get("restated"), "first": a.get("first"),
                                      "last": a.get("last"), "evidence": a.get("evidence"),
                                      "where": "exit_pass",
                                      "why": f"{subject}: {what}. Nothing sold (row S22)."})
                    starts = st == "undecided" and prev.get("state") != "undecided" and bool(ap)
                    if st == "undecided" and (starts or (ap and prev.get("journaled_day") != today)):
                        rec["journaled_day"] = today
                        lines.append({"action": "HISTORY_BASIS_UNDECIDED", "ticker": t, "key": k,
                                      "reason": a.get("reason"), "paused": ap,
                                      "unknown_days": a.get("unknown_days"),
                                      "why": (f"{subject}: the app cannot tell which share price some "
                                              f"stored days are on - {hb.REASON_TEXT.get(a.get('reason'), a.get('reason'))}. "
                                              f"{hb.paused_text(ap)}; its stop, target, trailing stop and "
                                              f"holding limit still sell it on a real fall (row S22).")})
                    states[k] = rec
            hbs["state"] = states
            self.portfolio.history_basis = hbs
            for line in lines:
                self.portfolio.decision_journal.append({"ts": now.isoformat(), **line})

    def _marks_history(self, history: Optional[dict], now: datetime) -> Optional[dict]:
        """Row S22 (goal R09, before-open marks): a held stock with a split/
        bonus due today or earlier that it has not absorbed yet (before 09:15
        on the ex-date the adjuster holds it back) has stored closes on an
        unknown basis - the 08:30 top-up can store an adjusted close. Its
        stored close is not used as a mark; the last observed mark is carried."""
        if not history:
            return history
        from . import corporate_actions as _ca
        held = [(t, p) for t, p in self.portfolio.positions.items() if (history or {}).get(t) is not None]
        if not held:
            return history
        today = _ca._ist_date(now).isoformat()
        # the adjuster absorbs a row within its 5-session window; an older one
        # it never absorbed is a different fault (audit U2), not this check's
        recent = (_ca._ist_date(now) - timedelta(days=10)).isoformat()
        rows = self._ca_rows_cached([t for t, _ in held])
        drop = set()
        for t, pos in held:
            entry = _ca._ist_date(pos.entry_date).isoformat() if getattr(pos, "entry_date", None) else ""
            seen = set(str(k) for k in (getattr(pos, "ca_applied", None) or [])) | set(
                (getattr(pos, "ca_pending", None) or {}).keys())
            for ca in rows.get(_ca.bare(t), []):
                kind = str(ca.get("kind", "")).split("+")[0]
                if (kind in _ca.APPLIED_KINDS and ca.get("ratio") and entry < ca["ex_date"] <= today
                        and ca["ex_date"] >= recent and _ca.ca_key(ca) not in seen):
                    drop.add(t)
                    break
        if not drop:
            return history
        return {t: f for t, f in history.items() if t not in drop}

    @staticmethod
    def _entry_stop_width(pos) -> tuple:
        """Row S25 (EXR-08 / XR-060B): the stop width accepted at entry, as a
        fraction of the buy price, and where it was read. In order:
          * "entry" / a stored source - the width kept on the holding;
          * "entry_record" - the fill's own stop and price in the holding's
            entry evidence (every buy booked since decision evidence, 12 Nov);
          * "current_stop" - the holding's stop while it is still below the buy
            price (the old reading; for a holding whose stop was already moved
            before evidence existed this can be narrower than the entry width,
            but never narrower than what the old code used);
          * "unknown" - 0.0: the floor is the 2.5% leash and the category stop.
        A fraction, so a split or bonus (both prices divided alike) leaves it
        unchanged. Never raises."""
        try:
            w = float(getattr(pos, "entry_stop_width", 0.0) or 0.0)
            if 0.0 < w < 1.0:
                return w, str(getattr(pos, "entry_stop_width_source", "") or "entry")
        except (TypeError, ValueError):
            pass
        ev = getattr(pos, "trade_evidence", None)
        ev = ev if isinstance(ev, dict) else {}

        def _w(side):
            try:
                s_, e_ = float((side or {}).get("stop") or 0.0), float((side or {}).get("entry") or 0.0)
            except (TypeError, ValueError, AttributeError):
                return 0.0
            return (e_ - s_) / e_ if 0.0 < s_ < e_ else 0.0
        amends = [r for r in (ev.get("amendments") or []) if isinstance(r, dict)] \
            if isinstance(ev.get("amendments"), list) else []
        moves = [r for r in (ev.get("stop_moves") or []) if isinstance(r, dict)] \
            if isinstance(ev.get("stop_moves"), list) else []
        # Review 16 Dec: the owner's own ticket stop, applied right after the
        # buy (an OWNER_LEVELS row before any danger tighten), is the width the
        # owner accepted - the fill's stop is the engine's, which the ticket
        # replaced.
        for row in amends:
            if row.get("reason") == "DANGER_TIGHTEN":
                break
            if row.get("reason") == "OWNER_LEVELS" and (row.get("details") or {}).get("stop_pct"):
                w = _w(row.get("after"))
                if w:
                    return w, "owner_ticket"
        for row in moves:
            if row.get("reason") == "DANGER_TIGHTEN":
                break
            if (row.get("reason") == "OWNER_LEVELS"
                    and (row.get("before") or {}).get("stop") != (row.get("after") or {}).get("stop")):
                w = _w(row.get("after"))
                if w:
                    return w, "owner_ticket"
        # Review 2 (21 Dec): the OWNER_LEVELS row can be trimmed from the
        # record (8 KB cap after two danger tightens) for a ticket bought
        # before the stop-move log (9 Dec). The ticket also wrote its stop
        # into the holding's own note ("Custom levels: stop -10% (Rs 90)"),
        # which is never trimmed - read it before the fill's (replaced) stop.
        import re as _re
        m = _re.search(r"Custom levels: stop [\u2212-]([0-9]+(?:\.[0-9]+)?)%",
                       str(getattr(pos, "reasoning", "") or ""))
        if m:
            try:
                w = float(m.group(1)) / 100.0
            except ValueError:
                w = 0.0
            if 0.0 < w < 1.0:
                return w, "owner_ticket_note"
        try:
            fill = (ev.get("entry") or {}).get("fill") or {}
            fp = float(fill.get("price") or 0.0)
            fs = float(fill.get("stop") or 0.0)
            if 0.0 < fs < fp:
                return (fp - fs) / fp, "entry_record"
        except (TypeError, ValueError, AttributeError):
            pass
        # Review 16 Dec (critic): a holding bought before entry evidence whose
        # stop was moved since has its stop before the first recorded move on
        # file - read it when nothing earlier was dropped from the record.
        if amends and not ev.get("amendments_omitted"):
            w = _w(amends[0].get("before"))
            if w:
                return w, "first_recorded_move"
        if moves and not ev.get("stop_moves_omitted"):
            w = _w(moves[0].get("before"))
            if w:
                return w, "first_recorded_move"
        try:
            sp = float(getattr(pos, "stop_price", 0.0) or 0.0)
            ep = float(getattr(pos, "entry_price", 0.0) or 0.0)
            if 0.0 < sp < ep:
                return (ep - sp) / ep, "current_stop"
        except (TypeError, ValueError):
            pass
        return 0.0, "unknown"

    def _danger_bar_on_record(self, pos) -> str:
        """Row S26: the date of the daily bar that last caused a danger action
        on this holding. Review 2 (21 Dec): a holding that acted before this
        build has no `danger_bar`, but the bar is on record - the last
        DANGER_TIGHTEN amendment's decision, and the exit record of a danger
        half sale of the same trade. Read once and kept on the holding, so a
        stuck bar does not act a second time across the deploy. Never raises."""
        kept = str(getattr(pos, "danger_bar", "") or "")
        if kept:
            return kept
        found = ""
        try:
            ev = getattr(pos, "trade_evidence", None)
            ev = ev if isinstance(ev, dict) else {}
            for row in (ev.get("amendments") or []) if isinstance(ev.get("amendments"), list) else []:
                if isinstance(row, dict) and row.get("reason") == "DANGER_TIGHTEN":
                    lb = ((((row.get("details") or {}).get("decision") or {}).get("bar") or {})
                          .get("last_bar"))
                    if lb:
                        found = max(found, str(lb)[:10])
            tid = ev.get("trade_id")
            if tid:
                for t in getattr(self.portfolio, "trades", None) or []:
                    tev = getattr(t, "trade_evidence", None)
                    if not (getattr(t, "ticker", None) == pos.ticker and isinstance(tev, dict)
                            and tev.get("trade_id") == tid):
                        continue
                    exit_ = tev.get("exit") or {}
                    # only a danger half sale: every exit record carries a danger
                    # gate (finish() fills missing gates as "skipped"), so the
                    # gate must have PASSED (review 3, 22 Dec)
                    if (((exit_.get("gates") or {}).get("danger") or {})
                            .get("state")) != "passed":
                        continue
                    lb = (exit_.get("bar") or {}).get("last_bar")
                    if lb:
                        found = max(found, str(lb)[:10])
        except Exception:                            # noqa: BLE001 - the read is best effort
            return ""
        if found:
            pos.danger_bar = found
        return found

    def _danger_pass(self, prices: dict, history: dict, now: datetime, peer_history=None) -> None:
        """Mode C (alerts, first 7 days) then mode B (auto per-stock defence).
        1 VERIFIED danger trigger on a held name -> tighten stop to -2.5%
        off the live price (never loosened); 2+ -> exit half. Journaled and
        pushed; once per ticker per day."""
        cfg = self.cfg
        if not getattr(cfg, "danger_layer_enabled", False):
            return
        from . import danger
        if not danger.VERIFIED:
            return                      # calibration file missing = inert
        today_iso = now.date().isoformat()
        if not self.portfolio.danger_alerts_start:
            self.portfolio.danger_alerts_start = today_iso
            self.portfolio.decision_journal.append({
                "ts": now.isoformat(), "action": "DANGER_LAYER_ARMED",
                "why": (f"Danger layer live (owner order 2026-08-11): "
                        f"{len(danger.VERIFIED)} VERIFIED tripwires "
                        f"({len(danger.PANEL_FED)} panel-fed, added on the "
                        "2026-08-13 order, cleared the main +/-10% labels; the "
                        "rest cleared strict +/-15%) "
                        f"watch held names. Alerts-only for "
                        f"{danger.ALERT_DAYS} days, then auto per-stock "
                        "defence (tighten/-2.5% on 1 fire, exit half on 2+)."),
            })
        auto = danger.auto_mode_active(self.portfolio.danger_alerts_start,
                                       today_iso)
        # Panels for the panel-fed tripwires (owner order 2026-08-13: Index
        # Risk Overlay + Sector Contagion Count). ONE light load for the whole
        # held book — peer panel + index only, never the 3.5M-row delivery
        # file. None on any failure, which makes those two abstain instead of
        # guessing; journaled once a day so a silent loss of cover is visible.
        held = list(self.portfolio.positions.keys())
        ext_map = (danger.externals_for(held, history if peer_history is None else peer_history, now)
                   if danger.PANEL_FED else None)
        if danger.PANEL_FED and ext_map is None and held:
            already = any(
                e.get("action") == "DANGER_PANELS_UNAVAILABLE"
                and str(e.get("ts", "")).startswith(today_iso)
                for e in self.portfolio.decision_journal[-300:])
            if not already:
                self.portfolio.decision_journal.append({
                    "ts": now.isoformat(),
                    "action": "DANGER_PANELS_UNAVAILABLE",
                    "why": (f"{len(danger.PANEL_FED)} panel-fed tripwires "
                            f"({', '.join(danger.PANEL_FED)}) could not read "
                            "their panels this run and abstained. The "
                            f"{len(danger.VERIFIED) - len(danger.PANEL_FED)} "
                            "OHLCV tripwires still ran."),
                })
        # XR-060 FOLLOW-UP, found in adversarial review of the verdict repair
        # and reproduced: this guard used to be read back out of
        # `decision_journal[-300:]`. The in-RAM journal is BYTE-capped
        # (paper.JOURNAL_BYTES_CAP, 2 MiB) and trimmed inside the save this
        # pass itself calls, and one pass on a 56-position book writes about
        # 112 rows (a DANGER_* row and a SELL_PARTIAL row per acted name) of
        # which only ~103 survive. So four names lost their own guard every
        # pass and were half-sold again, and again: 56 intended half-sales
        # became 104 over one day's thirteen passes, and the worst position
        # was cut from 1,000 shares to 250.
        #
        # The record now lives on the book itself, which is persisted to JSON
        # and Mongo both ways (the risk_day lesson) and is not subject to the
        # journal's cap. It rolls over by date, so nothing accumulates.
        acted = self.portfolio.danger_acted or {}
        if acted.get("day") != today_iso:
            acted = {"day": today_iso, "tickers": []}
        self.portfolio.danger_acted = acted
        seen_today = set(acted.get("tickers") or ())
        for ticker in list(self.portfolio.positions.keys()):
            if ticker in seen_today:
                continue
            price = prices.get(ticker)
            df = history.get(ticker)
            if not price or price <= 0 or df is None or len(df) < 60:
                continue                # no quote / thin history = no action
            held = self.portfolio.positions.get(ticker)
            if held is None:
                continue                # row S12: sold by the owner meanwhile
            danger_decision = de.exit_decision(held, prices, now)
            danger_decision["bar"] = de.bar_context(df)
            try:                                    # row S26: the bar judged
                bar = pd.Timestamp(df.index[-1]).date().isoformat()
            except Exception:
                bar = ""
            danger_decision['external_context'] = de.clean(getattr((ext_map or {}).get(ticker), 'context', {}))
            with de.capture(danger_decision):
                fired = danger.evaluate_stock(df, ext=(ext_map or {}).get(ticker))
            reading = danger.plan(ticker, fired, auto)
            action_clock = datetime.utcnow()
            if not qe.executable(prices, ticker, action_clock) or not self._trading_allowed(action_clock):
                de.journal_exit(self.portfolio, danger_decision, "held", "quote_or_session_expired_during_danger_check")
                continue
            de.put(danger_decision, "danger", {"fired": fired, "automatic": auto, "action": reading.action},
                   {"tighten": "1 trigger", "exit_half": ">=2 triggers", "alert_only_days": danger.ALERT_DAYS},
                   passed=bool(fired), role="exit_trigger")
            if reading.action == "NONE":
                de.journal_exit(self.portfolio, danger_decision, "held", "No danger action")
                continue
            pos = self.portfolio.positions.get(ticker)
            if pos is None:
                continue                # row S12: sold by the owner meanwhile
            # OWNER ORDER 2026-09-16: the danger layer may tighten a stop, but
            # never tighter than the stop the owner chose.
            #
            # WHY. danger.TIGHTEN_PCT is -2.5% off the LIVE price and is an
            # ASSUMED number — no measurement anywhere in this repo backs it,
            # unlike the 12 tripwires themselves (lift 1.6-4.1x, strict
            # labels). It also predates the 30-minute in-session pass
            # (2026-09-10), which took stop checking from ~2 times a day to
            # ~13. A 2.5% leash checked 13 times a day in a five-week decline
            # sells almost anything, and because the tighten sets
            # custom_levels the position never gets its -5% back.
            #
            # The LEASH LENGTH is floored at the owner's own stop width, so
            # this still trails a winner up (the stop rises with the price) but
            # can no longer be narrower than the risk they accepted. Reads
            # cfg, so if they ever set -3% the floor follows them.
            # FIX 2026-10-04: the width is the POSITION's own category stop
            # (engine._exit_cfg, the same per-mode config every other exit
            # reads since audit F-6). It read the live shared cfg — so with the
            # app in momentum, a positional holding's -10% stop was tightened
            # to momentum's -5% and sold at -6%, a loss its own stop would
            # have held (found by the 2026-10-04 exit-per-category check).
            pos_cfg = self._exit_cfg(pos, cfg)
            # 2026-10-05 ("Go for A"): a momentum buy may carry a stop WIDER
            # than the category's -5% (2 x its own ATR). The risk accepted at
            # entry is that width, so the leash is floored at it too — the
            # same rule as above, read off the position's own stop. A stop
            # already tightened above entry contributes nothing here.
            # Row S25 (EXR-08 / XR-060B): the width accepted at ENTRY, kept on
            # the holding. It used to be read off the CURRENT stop, so after one
            # tighten lifted the stop above the buy price the width read 0 and
            # the next leash fell to the category's 5% (traced 12% -> 5%).
            entry_width, width_source = self._entry_stop_width(pos)
            if entry_width > 0 and not float(getattr(pos, "entry_stop_width", 0) or 0) > 0:
                pos.entry_stop_width = entry_width       # remembered from now on
                pos.entry_stop_width_source = width_source
            leash = max(abs(float(danger.TIGHTEN_PCT)),
                        abs(float(getattr(pos_cfg, "stop_loss_pct", -0.05))),
                        entry_width)
            entry = {
                "ts": now.isoformat(), "ticker": ticker,
                "fired": reading.fired, "price": round(price, 2),
                "leash_pct": round(leash * 100, 2),
                "entry_width_pct": round(entry_width * 100, 2),
                "entry_width_source": width_source,
                "bar": bar,
                "why": danger.describe(reading, auto, leash_pct=leash),
            }
            if (reading.action in ("TIGHTEN", "EXIT_HALF") and bar
                    and self._danger_bar_on_record(pos) == bar):
                # Row S26 (EXR-09): this bar already caused an action on this
                # holding (a stored daily bar that did not advance - the morning
                # top-up missed it). The same evidence never acts twice. Review
                # 16 Dec: this does NOT use up the once-a-day guard - a new bar
                # landing later today is judged at the next check - and the line
                # is written once per holding per bar per day.
                same = acted.setdefault("same_bar", {})
                if same.get(ticker) != bar:
                    same[ticker] = bar
                    entry["action"] = "DANGER_SAME_BAR"
                    entry["why"] += (f" (no action: the daily bar of {bar} already caused a "
                                     "danger action on this holding; a new bar is needed)")
                    self.portfolio.decision_journal.append(entry)
                    de.journal_exit(self.portfolio, danger_decision, "held",
                                    f"danger_already_acted_on_bar_{bar}")
                continue
            elif reading.action == "ALERT":
                entry["action"] = "DANGER_ALERT"
            elif reading.action == "TIGHTEN":
                new_stop = round(price * (1 - leash), 2)
                if new_stop > (pos.stop_price or 0):
                    before = de.protection(pos)
                    pos.stop_price = new_stop
                    pos.custom_levels = True   # survives boot retag
                    de.amendment(pos, before, "DANGER_TIGHTEN", now, portfolio=self.portfolio, details={"fired": reading.fired, "leash": leash, "decision": de.finish(danger_decision, "stop_amended", "DANGER_TIGHTEN", exit=True)})
                    entry["action"] = "DANGER_TIGHTEN"
                    entry["new_stop"] = new_stop
                    if bar:
                        pos.danger_bar = bar             # row S26
                else:
                    entry["action"] = "DANGER_ALERT"
                    entry["why"] += " (existing stop already tighter)"
            elif reading.action == "EXIT_HALF":
                decision = danger_decision
                de.put(decision, "danger", {"fired": reading.fired, "action": reading.action, "automatic": auto},
                       {"leash": leash, "exit_half": ">=2 verified triggers with automatic mode active"}, passed=True, role="exit_trigger")
                fresh_px = self._fresh_fill_price(ticker, prices)          # row X8
                if fresh_px is None:
                    entry["action"] = "DANGER_EXIT_HALF_WAITING"
                    entry["why"] += " (no price within 60 s: the half exit waits for the next check)"
                else:
                    decision["quote"] = qe.observation(prices, ticker, datetime.utcnow())
                    try:
                        with de.capture(decision):
                            self._exit_half(ticker, fresh_px,
                                            danger.describe(reading, auto, leash_pct=leash), now)
                        entry["action"] = "DANGER_EXIT_HALF"
                        _left = self.portfolio.positions.get(ticker)
                        if bar and _left is not None:
                            _left.danger_bar = bar       # row S26
                    except ValueError as exc:
                        if str(exc).startswith("position_gone"):
                            continue    # row S12: sold by the owner meanwhile
                        if not self._held_for_later(exc):
                            raise
                        entry["action"] = "DANGER_EXIT_HALF_WAITING"
                        entry["why"] += (" (market closed at booking: waits for the next session)"
                                         if "market_closed" in str(exc) else
                                         " (the price is on the other share basis than the holding "
                                         "- a split/bonus not settled yet: waits for the next check)"
                                         if "corporate_action" in str(exc) else
                                         " (price older than 60 s at booking: waits for the next check)")
            self.portfolio.decision_journal.append(entry)
            if entry.get("action") == "DANGER_EXIT_HALF_WAITING":
                continue        # row X8: not done - the next check retries it
            # Record the action where the journal's byte cap cannot evict it.
            if ticker not in seen_today:
                seen_today.add(ticker)
                acted.setdefault("tickers", []).append(ticker)
        self.portfolio.save()

    def _rotation_exits(self, picks: list, now: datetime,
                        entries_blocked: bool = False,
                        history: Optional[dict] = None, *,
                        mk=None, ctx: Optional[dict] = None) -> list:
        """OWNER ORDER 2026-09-04 ("skipper exit suggestion is there but not
        executed — make it happen"): the F6 rotation suggester EXECUTES.

        The suggester's own rule, unchanged: a position >= rotation_min_progress
        of the way to its target has little upside left, so if a fresh pick
        cannot be funded from cash, that position is sold to free the capital
        and the opening loop that follows funds the pick.

        Guards, each with its reason:
          * a sale is made only when the rehearsed opening loop shows it lets
            one more of today's picks open (owner order 2026-12-02, row S11:
            "check the buy first") - otherwise the target handles the
            near-target name, and selling early just gives up its last stretch;
          * only as many rotations as the picks need, highest progress first,
            each one judged on top of the sales before it; when no single sale
            is enough, the fewest holdings that TOGETHER let a pick buy are
            sold as one group (never a holding the others do not need);
          * owner_pick positions are exempt, the same rule the score-decay
            exit follows: the owner's own picks are theirs to sell;
          * a LIVE quote is fetched for every candidate, and a name with none
            is left alone and journaled — never an invented fill (the
            2026-08-04 rule). The suggester reads progress off the live quote,
            so an unquoted name cannot even be suggested.
        Returns the tickers rotated out.
        """
        if self.portfolio.entry_block_reason():
            return []  # funding a new buy is distinct from protective selling
        cfg = self.cfg
        try:
            self._strategy_batch_guard(cfg)
        except ValueError:
            return []
        if not ir.auto_entry_allowed(cfg.mode, datetime.utcnow(), cfg):
            return []
        if not bool(getattr(cfg, "rotation_auto_enabled", True)):
            return []
        held = self.portfolio.positions
        fresh = [pk for pk in (picks or [])
                 if pk.get("ticker") and pk["ticker"] not in held]
        if not held:
            return []

        # FIX 1 of 2 (owner order 2026-09-16). Rotation is a SALE, and the
        # owner's 2026-09-10 order was "yes all block" outside 09:15-15:30 IST.
        # refresh() honoured that via marking_only; this branch never did — it
        # sits AFTER the market-hours gate in scan(), which only empties the
        # pick list and then falls through to here. The catch-up scan fires ~2
        # minutes after every boot, so a Render restart at 21:00 could sell the
        # owner's position at a price nobody could have got.
        if not self._trading_allowed(now):
            self._journal_once_a_day("ROTATION_MARKET_CLOSED", now, {
                "market_state": self._market_state(now),
                "why": (f"Rotation stood down — market is "
                        f"{self._market_state(now).replace('_', ' ')}. A rotation is "
                        f"a sale, and sales outside 09:15-15:30 IST are blocked "
                        f"(owner order 2026-09-10)."),
            })
            return []

        # FIX 2 of 2. Rotation exists to FUND A BUY. When the breadth gate has
        # just refused every entry, there is no buy to fund — yet the watchlist
        # fallback (removed by audit F-7, 2026-10-02) would still find scored
        # names and sell a near-target winner to chase one the engine will not
        # purchase today. That is the drain the owner reported: positions
        # leave, nothing arrives. Kept for its distinct journal line.
        #
        # Deliberately narrow: a real funded pick still rotates normally. Ocean
        # is exempt from the breadth gate, so an ocean pick reaching here IS a
        # buy that will happen, and rotation may fund it.
        if entries_blocked and not fresh:
            self._journal_once_a_day("ROTATION_STOOD_DOWN", now, {
                "why": ("Rotation stood down — the breadth gate blocked every "
                        "entry this scan, so there is nothing to fund. Selling "
                        "a near-target position to chase a name the engine has "
                        "refused to buy today would shrink the book for "
                        "nothing."),
            })
            return []

        # OWNER ORDER 2026-12-02 (table row S11, record EXR-10, Priority
        # Sequence goal R15): "check the buy first; in today's picks if there
        # is anything to buy, only then [sell]". The XR-052 pre-check this
        # replaces (risk.blocked_regardless_of_cash) could in practice catch
        # only the kill switch: it read a price key real picks never carry, so
        # every pick was priced at Rs 1; it read an owner flag positions never
        # carry, so every holding counted as sold for the sector gates; and it
        # judged the flat Rs 1.25 L ticket, not the slab/Kelly one. Rotation's
        # own cash arithmetic then counted sales at their gross value and left
        # out costs, the throttle, the intraday cap and the round-up.
        #
        # Now rotation REHEARSES the opening loop - the very same _plan_entry
        # the loop books with - on a copy of the book: first as it stands,
        # then with each near-target holding sold in turn (highest progress
        # first, at its live price less selling costs). A holding is sold only
        # if that sale lets at least one more of today's picks open in the
        # rehearsal. Nothing is sold when every pick already opens without a
        # sale, when no sale changes the outcome, or when the rehearsal itself
        # fails (a check that cannot run is not a check that passed).
        cash_floor = float(getattr(cfg, "rotation_cash_trigger_pct", 0.05) or 0.0)
        eq_cost = self.portfolio.cash + sum(
            float(p.qty) * float(p.entry_price) for p in held.values())
        cash_low = eq_cost > 0 and (self.portfolio.cash / eq_cost) < cash_floor
        if not fresh:
            if cash_low:
                self._journal_once_a_day("ROTATION_NOTHING_TO_FUND", now, {
                    "cash_pct": round(self.portfolio.cash / eq_cost * 100, 2),
                    "why": (f"Cash is {self.portfolio.cash / eq_cost * 100:.1f}% of "
                            f"the book, under the {cash_floor * 100:.0f}% "
                            f"rotation trigger, but this scan has no pick to "
                            f"buy — nothing is sold to fund a name the engine "
                            f"is not buying (audit F-7, 2026-10-02)."),
                })
            return []

        try:
            ctx = ctx or self._rotation_context(fresh, history)
            base_open, base_refused, base_invested, base_short = self._simulate_opens(
                fresh, cash=self.portfolio.cash, positions=dict(held),
                ctx=ctx, mk=mk, history=history, now=now)
        except Exception as exc:
            log.exception("rotation rehearsal failed - nothing sold: %s", exc)
            self._journal_once_a_day("ROTATION_STOOD_DOWN", now, {
                "rehearsal_error": type(exc).__name__,
                "why": ("Rotation could not rehearse today's buys, so no "
                        "holding was sold: a sale is made only when the buy "
                        "it funds has passed every check first (owner order "
                        "2026-12-02, row S11)."),
            })
            return []
        waiting = [pk for pk in fresh if pk["ticker"] not in base_open]
        # A pick that opens below its own ticket (held smaller by cash or its
        # segment share) can still be funded by a sale; one already at its
        # ticket cannot. Nothing to fund at all = no quotes fetched, no sale.
        min_gain = float(getattr(cfg, "min_position_value", 0.0) or 0.0)
        underfunded = sum(base_short.values()) >= max(min_gain, 1.0)
        # A pick refused for a reason no sale can change (the kill switch, no
        # estimated edge, no usable quote, a bad stop, the entry deadline) is
        # not waiting for money: no holding's quote is fetched for it and the
        # rotation stands down with the reason (review of 3 Dec).
        fixable = [pk for pk in waiting
                   if not self._sale_cannot_fix(base_refused.get(pk["ticker"]))]
        if not fixable and not underfunded and not cash_low:
            if waiting:
                self._journal_once_a_day("ROTATION_STOOD_DOWN", now, {
                    "waiting": {pk["ticker"]: base_refused.get(pk["ticker"])
                                for pk in waiting[:20]},
                    "why": ("This scan has picks that cannot be bought now, for "
                            "reasons no sale can change (each one's reason is "
                            "listed), so no holding was sold (owner order "
                            "2026-12-02, row S11: check the buy first)."),
                })
            return []

        candidates = [t for t, p in held.items()
                      if "owner_pick" not in (getattr(p, "tags", None) or [])]
        if not candidates:
            return []
        try:
            live = routed_fetch_quotes(candidates, upstox_client=self.broker)
            live = qe.select(live, lambda t, px: qe.executable(live, t, datetime.utcnow()))
            # row S20: a price on the other basis than its holding never
            # measures a rotation's progress (review of 15 Dec)
            self._drop_ca_conflicts(live, datetime.utcnow(), "rotation")
        except Exception as e:
            log.warning("rotation: live quotes unavailable: %s", e)
            live = {}
        unquoted = sorted(t for t in candidates
                          if not live.get(t) or float(live.get(t) or 0) <= 0)
        if unquoted:
            self.portfolio.decision_journal.append({
                "ts": now.isoformat(), "action": "ROTATION_HELD_NO_QUOTE",
                "tickers": unquoted,
                "why": (f"Rotation could not assess {', '.join(unquoted)}: no "
                        f"live quote, so no invented fill. "
                        f"{len(fixable) + (sum(1 for v in base_short.values() if v > 0) if underfunded else 0)} "
                        f"pick(s) of this scan wait for money (cannot open, or "
                        f"open below their own ticket)."),
            })

        from .rotation import rotation_suggestions
        min_prog = float(getattr(cfg, "rotation_min_progress", 0.90) or 0.90)
        suggestions = rotation_suggestions(
            {t: held[t] for t in candidates}, live, fresh, cfg,
            min_progress=min_prog)
        if not suggestions:
            return []
        # The rest of the book stays valued at the scan's own marks (ctx
        # ["marks"]) - exactly what the opening loop sizes with after the sale.
        # Only the holding being sold is credited at its live price, less
        # selling costs, as _close credits it. Valuing the book at fresher
        # prices than the loop uses would let the rehearsal approve a sale the
        # loop then refuses (review of 3 Dec, finding 1).
        min_gain_x = max(min_gain, 1.0)
        offers: list = []          # (suggestion, live price, cash credit), progress order
        for s in suggestions:
            t = s["ticker"]
            px = float(live.get(t) or 0)
            if px <= 0 or t not in held or not qe.executable(live, t, datetime.utcnow()):
                continue
            try:
                cost_ev, _basis, _dp = fees.prepare_exit(
                    self.portfolio, held[t], int(held[t].qty),
                    slippage_price(px, "SELL", cfg), now, cfg)
            except Exception as exc:
                log.warning("rotation: selling costs for %s unavailable - not sold: %s", t, exc)
                continue
            offers.append((s, px, float(cost_ev["cash_credit"])))

        trials = {"n": 0, "capped": False}

        def _trial(sold: list):
            """The rehearsed loop with these holdings sold (on the real book's
            copy, from the current plan). None when it cannot run, or once the
            rehearsal budget for this rotation is spent (review of 3 Dec: each
            rehearsal re-runs the whole opening loop, and the rotation holds the
            scan's lock, so planning is bounded)."""
            if trials["n"] >= self.ROTATION_MAX_REHEARSALS:
                trials["capped"] = True
                return None
            trials["n"] += 1
            gone = {o[0]["ticker"] for o in sold}
            try:
                return self._simulate_opens(
                    fresh, cash=plan_cash + sum(o[2] for o in sold),
                    positions={k: v for k, v in plan_pos.items() if k not in gone},
                    ctx=ctx, mk=mk, history=history, now=now)
            except Exception as exc:
                log.warning("rotation rehearsal for %s failed - not sold: %s",
                            sorted(gone), exc)
                return None

        def _helps(r) -> bool:
            # A sale must let today's picks BUY MORE: one more pick opens, or
            # the picks invest at least one minimum ticket more (a pick held to
            # a small size by cash or its segment share is topped up towards
            # its own ticket - what rotation has done since 2026-09-04). The
            # minimum ticket is the app's own smallest trade
            # (cfg.min_position_value, Rs 1.5 L).
            if r is None:
                return False
            got, _ref, got_invested, _short = r
            # Never at the cost of a pick an earlier planned sale let open:
            # each sale's record names the buy it was made for, and that buy
            # must still happen (review of 3 Dec).
            if not set(opened) <= set(got):
                return False
            gain = sum(got_invested.values()) - sum(sizes.values())
            return len(got) > len(opened) or gain >= min_gain_x

        # Plan the sales on the copy. One at a time first, highest progress
        # first, each judged on top of the sales already planned. When no
        # single sale helps, the fewest holdings, in progress order, that
        # TOGETHER let a pick buy are planned as one group (review of 3 Dec,
        # finding 2: on a fully deployed book with the Ocean pool held back,
        # often no one sale is enough). Nothing is sold when even all of them
        # together would not let a pick buy.
        plan_cash, plan_pos = float(self.portfolio.cash), dict(held)
        opened, sizes = list(base_open), dict(base_invested)
        refused_now = dict(base_refused)
        chosen: list = []
        remaining = list(offers)

        def _commit(group: list, result) -> None:
            nonlocal plan_cash, plan_pos, opened, sizes, refused_now, remaining
            got, got_refused, got_invested, _short = result
            gain = sum(got_invested.values()) - sum(sizes.values())
            enables = [x for x in got if x not in opened]
            grown = sorted(((got_invested.get(x, 0.0) - sizes.get(x, 0.0), x)
                            for x in got if x in opened), reverse=True)
            fund = enables[0] if enables else (grown[0][1] if grown else None)
            # Why each newly opened pick was refused just BEFORE this plan
            # step - not before any sale (review of 3 Dec, finding 3).
            before = {x: refused_now.get(x) for x in enables}
            names = [o[0]["ticker"] for o in group]
            gid = len({c.get("group") for c in chosen})
            enable_sectors = {cfg.sector_map.get(x, "Unknown") for x in enables}
            for o in group:
                held_pos = plan_pos.get(o[0]["ticker"]) or held.get(o[0]["ticker"])
                chosen.append({"s": o[0], "px": o[1], "credit": o[2], "enables": enables,
                               "group": gid,
                               "sector_freed": cfg.sector_map.get(
                                   o[0]["ticker"], getattr(held_pos, "sector", "Unknown")) in enable_sectors,
                               "fund": fund, "gain": round(gain, 2),
                               "refused_before": before,
                               "together_with": [n for n in names if n != o[0]["ticker"]]})
            gone = set(names)
            plan_cash += sum(o[2] for o in group)
            plan_pos = {k: v for k, v in plan_pos.items() if k not in gone}
            opened, sizes, refused_now = got, dict(got_invested), dict(got_refused)
            remaining = [o for o in remaining if o[0]["ticker"] not in gone]

        progress = True
        while remaining and progress and not trials["capped"]:
            progress = False
            # One sweep of single sales, highest progress first, each judged
            # on top of the sales already planned (no restart after a sale).
            for o in list(remaining):
                if o not in remaining:
                    continue
                r = _trial([o])
                if _helps(r):
                    _commit([o], r)
                    progress = True
            if progress or len(remaining) < 2 or trials["capped"]:
                continue
            # No single sale helps: the shortest run, in progress order, that
            # TOGETHER lets a pick buy, then drop every member the others do
            # not need - lowest progress first, so the holdings nearest their
            # target are the ones sold (review of 3 Dec).
            acc: list = []
            group, result = None, None
            for o in remaining:
                acc.append(o)
                r = _trial(acc)
                if _helps(r):
                    group, result = list(acc), r
                    break
            if group is None:
                break
            for o in reversed(list(group)):
                if len(group) == 1:
                    break
                rest = [x for x in group if x is not o]
                r = _trial(rest)
                if _helps(r):
                    group, result = rest, r
            if trials["capped"]:
                # The limit was reached before the group could be trimmed:
                # an untrimmed group may hold sales the buy does not need, so
                # it is not sold (third review, 7 Dec).
                break
            _commit(group, result)
            progress = True
        capped_main, rehearsals_main = trials["capped"], trials["n"]
        n_main = len(chosen)
        ran_cash_rule = False

        # OWNER ORDER 2026-09-10, rule (b): "for b there is simple trigger
        # point when cash is below 5%". Kept, and gated by row S11: it frees a
        # ticket only on a day when at least one of today's picks passes the
        # full rehearsal (cash, ticket, sector, live price) - never for a buy
        # that cannot happen. Highest progress first, until the sales cover
        # what today's picks will spend, each sale rehearsed like the others.
        if not chosen and cash_low and base_open:
            # Rule (b) has its own rehearsal budget, so a long fruitless pass
            # above cannot use it up (third review, 7 Dec).
            trials.update(n=0, capped=False)
            ran_cash_rule = True
            want_cash = sum(base_invested.values())
            freed_plan = 0.0
            for o in offers:
                if freed_plan >= want_cash:
                    break
                s, px, credit = o
                t = s["ticker"]
                if t not in plan_pos:
                    continue
                r = _trial([o])
                if r is None:
                    continue
                got, got_refused, got_invested, _short = r
                if not set(opened) <= set(got):
                    continue
                gain = sum(got_invested.values()) - sum(sizes.values())
                chosen.append({"s": s, "px": px, "credit": credit, "enables": [],
                               "group": len({c.get("group") for c in chosen}),
                               "fund": base_open[0], "gain": round(gain, 2),
                               "cash_floor": True,
                               "refused_before": {}, "together_with": []})
                plan_cash += credit
                plan_pos = {k: v for k, v in plan_pos.items() if k != t}
                opened, sizes, refused_now = got, dict(got_invested), dict(got_refused)
                freed_plan += credit
            if chosen:
                self._journal_once_a_day("ROTATION_CASH_TRIGGER", now, {
                    "cash": round(self.portfolio.cash, 2),
                    "cash_pct": round(self.portfolio.cash / eq_cost * 100, 2),
                    "floor_pct": round(cash_floor * 100, 2),
                    "picks_that_pass": list(base_open)[:20],
                    "why": (f"Cash is {self.portfolio.cash / eq_cost * 100:.1f}% of the "
                            f"book, under the {cash_floor * 100:.0f}% floor (owner's "
                            f"rotation trigger, 2026-09-10), and today's pick(s) "
                            f"{', '.join(list(base_open)[:5])} pass every check, so "
                            f"near-target holdings are sold to free their tickets "
                            f"(owner order 2026-12-02, row S11)."),
                })
        capped_cash = ran_cash_rule and trials["capped"]
        if capped_main or capped_cash:
            # Rule (b) only runs when the search above committed nothing, and
            # it rehearses at most one sale per offer the search already
            # tried, so it can reach the limit only after the search did.
            # The line names who planned what (fourth review, 7 Dec).
            before = [c["s"]["ticker"] for c in chosen[:n_main]]
            after = [c["s"]["ticker"] for c in chosen[n_main:]]
            rehearsals_cash = trials["n"] if ran_cash_rule else 0
            why = (f"Rotation stopped its search at the limit of "
                   f"{self.ROTATION_MAX_REHEARSALS} rehearsals of the opening loop; "
                   f"{len(before)} sale(s) planned before the limit stand and no "
                   f"further holding was tried in that search.")
            if ran_cash_rule:
                why += (f" The 5% cash rule then ran with its own allowance of "
                        f"{self.ROTATION_MAX_REHEARSALS} rehearsals and planned "
                        f"{len(after)} sale(s)"
                        + (", and also reached its limit." if capped_cash else "."))
            self._journal_once_a_day("ROTATION_PLAN_CAPPED", now, {
                "rehearsals": rehearsals_main + rehearsals_cash,
                "rehearsals_search": rehearsals_main,
                "rehearsals_cash_floor_rule": rehearsals_cash,
                "planned": before + after,
                "planned_before_limit": before,
                "planned_by_cash_floor_rule": after,
                "cash_floor_rule_ran": ran_cash_rule,
                "cash_floor_rule_capped": bool(capped_cash),
                "why": why,
            })
            if not chosen:
                return []
        if not chosen and not waiting:
            return []
        if not chosen:
            reasons = {pk["ticker"]: base_refused.get(pk["ticker"]) for pk in waiting}
            if reasons and all(r == "category_budget_full" for r in reasons.values()):
                from . import category_budget as cb
                cat = self._loss_halt_category(waiting[0], cfg)
                self._journal_once_a_day("ROTATION_BUDGET_FULL", now, {
                    "category": cat,
                    "picks": [pk["ticker"] for pk in waiting][:20],
                    "why": (f"{cb.LABELS.get(cat, cat)} has spent its cash "
                            f"share, and selling a near-target holding would "
                            f"still not make room for these picks, so nothing "
                            f"was sold (owner orders 2026-10-04 and 2026-12-02, "
                            f"row S11: check the buy first)."),
                })
                return []
            self._journal_once_a_day("ROTATION_STOOD_DOWN", now, {
                "waiting": {pk["ticker"]: base_refused.get(pk["ticker"])
                            for pk in waiting[:20]},
                "near_target": [s["ticker"] for s in suggestions][:20],
                "why": ("This scan has picks that cannot be bought now, but "
                        "selling a near-target holding would not let any of "
                        "them through (each one's reason is listed), so no "
                        "holding was sold (owner order 2026-12-02, row S11: "
                        "check the buy first)."),
            })
            return []

        # A group of sales was rehearsed as one, and each later sale was
        # planned on top of the ones before it: every check is made for the
        # whole group BEFORE its first sale, and the plan stops at the first
        # group that cannot be carried out as rehearsed - never half a group
        # (review of 3 Dec).
        rotated: list = []
        self._rotation_funded = []     # review of 9 Dec: what each sale was rehearsed to fund
        i = 0
        while i < len(chosen):
            gid = chosen[i]["group"]
            members = [c for c in chosen[i:] if c["group"] == gid]
            try:
                self._strategy_batch_guard(cfg)
            except ValueError:
                break  # expired new-entry authority must not fund another buy
            clock = datetime.utcnow()
            if not ir.auto_entry_allowed(cfg.mode, clock, cfg):
                break
            if not self._trading_allowed(clock):
                break
            # Row X8: the rehearsals can take these prices past 60 s - fetch
            # the group again; every member needs a fresh price or none sells.
            self._freshen_for_fill(live, [c["s"]["ticker"] for c in members])
            clock = datetime.utcnow()
            if any(c["s"]["ticker"] not in self.portfolio.positions
                   or not qe.fill_fresh(live, c["s"]["ticker"], clock) for c in members):
                break
            # The rehearsal proved the buy opens on THESE proceeds; a lower
            # fresh price could leave it short, so the group then waits for
            # the next check (review of 8 Dec). A higher one only adds cash.
            lower = [c["s"]["ticker"] for c in members if float(live[c["s"]["ticker"]]) < c["px"]]
            if lower:
                self.portfolio.decision_journal.append({
                    "ts": datetime.utcnow().isoformat(), "action": "ROTATION_PRICE_FELL",
                    "tickers": lower,
                    "why": ("The fresh price is below the price the buy was rehearsed on, so "
                            "the sale waits for the next check (row X8)."),
                })
                break
            for c in members:
                c["rehearsed_px"], c["px"] = c["px"], float(live[c["s"]["ticker"]])
            try:
                for c in members:
                    self._rotation_sell(c, live, datetime.utcnow(), fresh, min_prog, cash_floor, rotated)
            except ValueError as exc:
                if not self._held_for_later(exc):
                    raise
                log.warning("rotation sale held: %s", exc)
                sold_here = [c["s"]["ticker"] for c in members if c["s"]["ticker"] in rotated]
                if sold_here:
                    # Review of 9 Dec: the rehearsed buy needed the whole group;
                    # part of it sold before the refusal (the close, an old
                    # price, an owner sale). Say so - the buy will not open on
                    # these proceeds this pass.
                    held_here = [c["s"]["ticker"] for c in members if c["s"]["ticker"] not in rotated]
                    picks = sorted({x for c in members for x in (c.get("enables") or [c.get("fund")]) if x})
                    self.portfolio.decision_journal.append({
                        "ts": datetime.utcnow().isoformat(), "action": "ROTATION_GROUP_CUT",
                        "sold": sold_here, "held": held_here, "picks": picks, "reason": str(exc),
                        "why": (f"The buy of {', '.join(picks) or 'the pick'} was rehearsed on the sale of "
                                f"{', '.join(sold_here + held_here)} together. {', '.join(sold_here)} sold; "
                                f"{', '.join(held_here)} did not ({exc}). The rest of the plan stops; the "
                                "opening loop still decides on the cash the book now has, and a "
                                "ROTATION_BUY_NOT_MADE line follows if the buy does not open."),
                    })
                break
            i += len(members)
        return rotated

    def _journal_rotation_buys(self, opened: list, skipped: list) -> None:
        """Review of 9 Dec: a rotation sale's record says the rehearsed buy
        opens. When the buy is then refused in the opening loop (the close at
        its booking, an old price, the cash re-check), say so: one
        ROTATION_BUY_NOT_MADE line, and the sold trade's record carries
        buy_opened False (or True) for the trade check page. Never raises."""
        try:
            funded = getattr(self, "_rotation_funded", None) or []
            if not funded:
                return
            reasons = {}
            for r in skipped:
                if r.get("ticker"):
                    reasons[r["ticker"]] = r.get("reason")
            for f in funded:
                not_made = [x for x in f["picks"] if x not in opened]
                gate = None
                for tr in reversed(self.portfolio.trades[-50:]):
                    if tr.ticker == f["sold"] and tr.reason == "ROTATION_EXIT":
                        gate = ((((getattr(tr, "trade_evidence", None) or {}).get("exit") or {})
                                 .get("gates") or {}).get("rotation"))
                        break
                if isinstance(gate, dict) and isinstance(gate.get("value"), dict):
                    gate["value"]["buy_opened"] = not not_made
                    if not_made:
                        gate["value"]["buy_refused"] = {x: reasons.get(x) or "not opened" for x in not_made}
                if not_made:
                    why = ", ".join(f"{x}: {reasons.get(x) or 'not opened'}" for x in not_made)
                    self.portfolio.decision_journal.append({
                        "ts": datetime.utcnow().isoformat(), "action": "ROTATION_BUY_NOT_MADE",
                        "sold": f["sold"], "picks": not_made,
                        "reasons": {x: reasons.get(x) for x in not_made},
                        "why": (f"The sale of {f['sold']} was rehearsed to let {', '.join(not_made)} "
                                f"open; the buy was not made this pass ({why}). The cash stays in the "
                                "book; the next pass decides again."),
                    })
        except Exception:
            log.exception("rotation buy record failed")
        finally:
            self._rotation_funded = []

    ROTATION_MAX_REHEARSALS = 40   # rehearsals of the opening loop per rotation

    @staticmethod
    def _rotation_short_of(c: dict) -> str:
        """What a planned sale frees, read from why its pick(s) were refused
        just before it (review of 3 Dec: 'cash' was written for sales made for
        a sector or Intraday slot)."""
        if c.get("cash_floor"):
            return "cash_floor"
        reasons = set((c.get("refused_before") or {}).values())
        if "category_budget_full" in reasons:
            return "category_share"
        if reasons & {"sector_cap_reached", "sector_exposure_cap"} and c.get("sector_freed", True):
            return "sector"
        if "intraday_position_cap" in reasons:
            return "intraday_slot"
        if not c.get("enables"):
            return "top_up"
        return "cash"

    def _rotation_sell(self, c: dict, live, now: datetime, fresh: list,
                       min_prog: float, cash_floor: float, rotated: list) -> None:
        """Book one planned rotation sale and its journal line."""
        s, px = c["s"], c["px"]
        t = s["ticker"]
        pos = self.portfolio.positions.get(t)
        if pos is None:
            raise ValueError("position_gone")   # row S12: the owner sold it meanwhile
        fund = c["fund"]
        short_of = self._rotation_short_of(c)
        partners = c.get("together_with") or []
        decision = de.exit_decision(pos, live, now)
        # The trade's own record carries what the rehearsal showed, so the
        # owner's trade check (/trades?check=1) can say it plainly for each
        # kind of sale (review of 3 Dec).
        de.put(decision, "rotation", {"progress_pct": s["progress_pct"], "target": s["target"],
               "enables": c["enables"], "refused_before": c["refused_before"],
               "fund_ticker": fund, "short_of": short_of, "buys_more": c["gain"],
               "together_with": partners,
               "rehearsed_price": c.get("rehearsed_px"), "sale_price": c["px"],
               "cash_floor_pct": (round(cash_floor * 100, 2) if c.get("cash_floor") else None)},
               {"min_progress": min_prog, "rule": "sell only when the rehearsed buy opens"},
               passed=True, role="exit_trigger")
        cash_before = self.portfolio.cash
        with de.capture(decision):
            self._close(t, px, "ROTATION_EXIT", now)
        rotated.append(t)
        funded = getattr(self, "_rotation_funded", None)
        picks_for = list(c["enables"]) or ([fund] if fund else [])
        if funded is not None and picks_for:
            # every kind of rotation sale: a pick it let open, the cash-floor
            # ticket, or the top-up of today's picks (round 3: all recorded)
            funded.append({"sold": t, "picks": picks_for})
        freed = self.portfolio.cash - cash_before
        fund_score = next((pk.get("score") for pk in fresh if pk["ticker"] == fund), None)
        with_ = f" together with the sale of {', '.join(partners)}" if partners else ""
        if c.get("cash_floor"):
            because = (f"cash is under the {cash_floor * 100:.0f}% floor and "
                       f"today's pick {fund} passes every check, so this frees "
                       f"its ticket (owner rule 2026-09-10 (b))")
        elif c["enables"]:
            because = (f"without this sale{with_} {', '.join(c['enables'])} could "
                       f"not be bought ("
                       + ", ".join(f"{x}: {c['refused_before'].get(x) or 'refused'}"
                                   for x in c["enables"])
                       + "); with it, it opens")
        else:
            because = (f"this sale{with_} lets today's picks buy ₹{c['gain']:,.0f} "
                       f"more (most for {fund}), towards their own tickets (held "
                       f"smaller by cash or their share before the sale)")
        self.portfolio.decision_journal.append({
            "ts": now.isoformat(), "action": "ROTATION_EXIT", "ticker": t,
            "price": round(px, 2), "progress_pct": s["progress_pct"],
            "target": s["target"], "freed": round(freed, 2),
            "fund_ticker": fund, "fund_score": fund_score,
            "enables": c["enables"], "refused_before": c["refused_before"],
            "buys_more": c["gain"], "short_of": short_of,
            "together_with": partners,
            "why": (f"Rotated out {t} at ₹{px:,.2f} — {s['progress_pct']}% "
                    f"of the way to its ₹{s['target']:,.2f} target — freeing "
                    f"₹{freed:,.0f} after costs. Rehearsed first: {because}. "
                    "Owner orders 2026-09-04 (the suggester executes) and "
                    "2026-12-02 (check the buy first)."),
            "cash_after": round(self.portfolio.cash, 2),
        })

    @staticmethod
    def _sale_cannot_fix(reason) -> bool:
        """True for an entry refusal no rotation sale can change. (Not
        throttle_zero_qty: a ticket held tiny by cash can be throttled to
        nothing, and more cash fixes that.)"""
        r = str(reason or "")
        return (r in ("kill_switch_active", "no_estimated_edge",
                      "invalid_proposed_stop", "invalid_fill_price",
                      "intraday_entry_deadline")
                or r.startswith(("quote_", "rehearsal_failed")))

    def _rotation_context(self, picks: list, history: Optional[dict]) -> dict:
        """What the opening loop prices and sizes with, for a rotation called
        outside scan(). scan() passes its own: the quote batch it fetched for
        today's picks, its marks, the IFR snapshot and the market reading."""
        try:
            quotes = routed_fetch_quotes([pk["ticker"] for pk in picks],
                                         upstox_client=self.broker)
        except Exception as e:
            log.warning("rotation: pick quotes unavailable: %s", e)
            quotes = None
        if quotes is None:
            quotes = qe.QuoteBatch()
        return {"quotes": quotes, "marks": self._freshest_marks({}, history or {}),
                "ifr_snapshot": None, "regime": None}

    def _simulate_opens(self, picks: list, *, cash: float, positions: dict,
                        ctx: dict, mk, history: Optional[dict], now: datetime):
        """Rehearse the opening loop on a copy of the book (owner order
        2026-12-02, row S11). The same steps, in the same order, as scan()'s
        loop: entry deadline, the intraday cap and re-buy rule, then
        _plan_entry (quote, ticket, caps, can_open, throttle, minimum), then
        the two booking checks _open makes (cost within cash, segment room at
        retained marks). Each pick that would open is booked into the copy, so
        the next pick sees the cash, slots, sector and segment it leaves.
        Nothing on the real book, picks or their decision records changes.

        Not rehearsed, because they depend on the moment of booking: the
        strategy batch's own quote re-fetch (the scan's quote stands in), the
        intraday bars still being current, and a delayed quote expiring.
        Returns (tickers that would open, {ticker: reason refused},
        {ticker: rupees that buy would invest}, {ticker: rupees short of its
        own ticket})."""
        from .paper import PaperPosition
        from . import category_budget as cb
        cfg = self.cfg
        shadow = dict(positions)
        left = float(cash)
        opened: list = []
        refused: dict = {}
        invested: dict = {}
        short: dict = {}
        for pick in picks:
            t = pick["ticker"]
            clock = datetime.utcnow()
            if not ir.auto_entry_allowed(cfg.mode, clock, cfg):
                refused[t] = "intraday_entry_deadline"
                continue
            why = self._intraday_entry_rule(pick, None, clock, positions=shadow)
            if why:
                refused[t] = why
                continue
            rehearsal = dict(pick)
            rehearsal["decision"] = {**(pick.get("decision") or {}), "gates": {}}
            rehearsal["decision"].setdefault("bar", {})
            try:
                with de.capture(rehearsal["decision"]):
                    plan = self._plan_entry(
                        rehearsal, cfg=cfg, quotes=ctx["quotes"], marks=ctx["marks"],
                        mk=mk, ifr_snapshot=ctx.get("ifr_snapshot"),
                        regime=ctx.get("regime"), now=now, history=history or {},
                        cash=left, positions=shadow, dry_run=True)
            except Exception as exc:
                refused[t] = "rehearsal_failed:" + type(exc).__name__
                continue
            if not plan["ok"]:
                refused[t] = plan["skip"].get("reason")
                continue
            qty, fill = int(plan["qty"]), float(plan["fill"])
            try:
                total = fees.entry_total(qty, fill, cfg.mode, now, t)
            except Exception as exc:
                refused[t] = "costs_" + type(exc).__name__
                continue
            if total > left + 1e-8:
                refused[t] = "costs_cash_short"
                continue
            room = cb.room(cfg, shadow, self._loss_halt_category(pick, cfg),
                           self._book_equity(left, shadow, {}))
            if room is not None and qty * fill > room + 1e-8:
                refused[t] = "category_budget_full"
                continue
            left -= total
            invested[t] = qty * fill
            wanted = (float(plan["notional_arg"]) if plan.get("notional_arg") is not None
                      else float(cfg.position_notional()))
            # Short of its own ticket by what cash or its share allowed (the
            # size before the throttle); within one share = full. A throttled
            # pick is not 'short' - no sale lifts a throttle (review of 3 Dec).
            gate_qty = int(plan.get("gate_qty") or qty)
            short[t] = max(0.0, wanted - gate_qty * fill - fill)
            shadow[t] = PaperPosition(
                ticker=t, qty=qty, entry_price=fill, entry_date=now,
                sector=cfg.sector_map.get(t, "Unknown"), peak_price=fill,
                entry_score=float(pick.get("score") or 0.0),
                reasoning="rotation rehearsal", mode=getattr(cfg, "mode", ""),
                stop_price=float(plan.get("initial_stop") or 0.0),
                tags=(["ocean"] if pick.get("ocean") else []))
            opened.append(t)
        return opened, refused, invested, short


    def _plan_entry(self, pick: dict, *, cfg, quotes, marks, mk, ifr_snapshot,
                    regime, now, history, cash: Optional[float] = None,
                    positions: Optional[dict] = None, dry_run: bool = False) -> dict:
        """ONE rule for "would this buy open, and at what size" (owner order
        2026-12-02, table row S11: "check the buy first").

        This is the opening loop's own sizing and checking code - quote, fill,
        slab/Kelly ticket, Ocean ticket, measured-Kelly cap, VIX multiplier,
        initial stop, risk.can_open, the IFR/drawdown throttle and the minimum
        value - moved here unchanged so that rotation can rehearse the very same
        decision before it sells anything, and the two can never disagree again.

        Live (dry_run False): reads and books against the real portfolio and is
        called inside the loop's de.capture(pick["decision"]), exactly as the
        code ran before. Dry run: `cash` and `positions` are a shadow book (the
        real one after the planned sales); the caller hands a copy of the pick
        and captures evidence in a scratch record, so nothing on the real pick,
        decision or book changes. A strategy batch's per-pick quote re-fetch is
        skipped in a dry run (it is a network call that writes evidence); the
        scan's own quote stands in for it, and the live loop still re-fetches.

        Returns {"ok": True, "qty", "fill", "gate_qty", "initial_stop",
        "notional_arg"} (gate_qty = the size the money gates allowed, before
        the throttle) or
        {"ok": False, "skip": <the loop's skipped row, unchanged>}.
        """
        if cash is None:
            cash = self.portfolio.cash
        if positions is None:
            positions = self.portfolio.positions

        def _refused(row: dict) -> dict:
            return {"ok": False, "skip": row}

        entry_quotes = quotes
        if self._active_strategy_batch() is not None and not dry_run:
            try:
                entry_quotes = self._strategy_batch_execution_quote(pick)
            except ValueError as exc:
                return _refused({"ticker": pick["ticker"], "reason": str(exc),
                                "category": self._loss_halt_category(pick, cfg)})
        if (not dry_run and qe.executable(entry_quotes, pick["ticker"], datetime.utcnow())
                and not qe.fill_fresh(entry_quotes, pick["ticker"], datetime.utcnow())):
            # Row X8 (owner 7 Dec, "60 seconds"): the opening loop has just
            # fetched the remaining picks again in one call when this pick's
            # price was older than 60 s; if it is still not fresh, the buy is
            # skipped. Rehearsals (dry_run) keep the scan's quote.
            de.put(pick["decision"], "quote_age", qe.observation(entry_quotes, pick["ticker"], datetime.utcnow()),
                   f"Real-time price at most {qe.FILL_MAX_AGE_SECONDS} s old at the fill",
                   passed=False, reason="No fresh price after one re-fetch; the buy is skipped")
            return _refused({"ticker": pick["ticker"], "reason": "quote_older_than_60s",
                             "category": self._loss_halt_category(pick, cfg)})
        live_px = entry_quotes.get(pick["ticker"])
        quote_ev = qe.observation(entry_quotes, pick["ticker"], datetime.utcnow())
        pick["quote_evidence"] = quote_ev
        executable = qe.executable(entry_quotes, pick["ticker"], datetime.utcnow())
        de.put(pick["decision"], "quote", quote_ev,
               "Positive routed LTP or completed current-session minute close within interval + 60s of its end",
               passed=executable, state="unavailable" if quote_ev.get("source") in ("unknown", "unavailable") else None,
               reason="Price source/time retained; unknown injected adapters remain explicit")
        if isinstance(entry_quotes, qe.QuoteBatch) and not executable:
            return _refused({"ticker": pick["ticker"], "reason": "quote_unavailable_or_non_executable"})
        if live_px and live_px > 0:
            # 2026-08-26: the router can now serve a ~1-minute-delayed
            # public candle when no login token exists — label it as
            # such, never as a live tick (the 2026-07-31 lesson).
            src = quote_ev.get("source", "unknown")
            raw_fill = float(live_px)
            pick["fill_source"] = ("live_quote" if src == "upstox"
                                   else src)
        else:
            raw_fill, pick["fill_source"] = pick["last_close"], "prev_close"
            pick["quote_evidence"] = qe.make(raw_fill, "prev_close", now, interval="1d",
                provider_date=pick["decision"]["bar"].get("last_bar"), reason="Legacy injected adapter fallback")
        fill = slippage_price(raw_fill, "BUY", cfg)
        current_eq = (self.portfolio.equity(marks) if not dry_run
                      else self._book_equity(cash, positions, marks))
        # Owner order 2026-07-30: size by ½-Kelly off this stock's own
        # estimated edge and volatility instead of a flat rupee amount.
        # Falls back to the fixed size when history is missing, and every
        # risk gate inside can_open still applies to the result.
        from .sizing import position_notional_for
        cand_close = history.get(pick["ticker"], {}).get("Close") \
            if isinstance(history.get(pick["ticker"]), dict) else None
        if cand_close is None:
            try:
                cand_close = history[pick["ticker"]]["Close"].dropna()
            except Exception:
                cand_close = None
        kelly_notional_rs, size_diag = position_notional_for(
            cfg, current_eq, score=pick.get("score"), close=cand_close)
        if pick.get("ocean"):
            # Owner-approved 2026-08-26: Ocean entries are HALF size
            # (Rs 1,68,750, owner order 2026-08-30) — the rails are the
            # edge claim, the size is
            # the humility. Every can_open gate still applies.
            ocean_rs = float(getattr(cfg, "ocean_position_value",
                                     168_750.0) or 168_750.0)
            size_diag = {"mode": "ocean_fixed", "notional": ocean_rs}
            notional_arg = ocean_rs
        else:
            notional_arg = (kelly_notional_rs
                            if size_diag.get("mode") != "fixed" else None)
            # An owner batch holding a dated, authorized
            # measured-performance override takes the size it would
            # have taken before 2026-11-27, when a no-edge reading
            # carried no cap: the authority lifts the no-edge
            # consequence. An ACTIVE reading still caps, because
            # block_new_entries is False there (pinned by
            # test_positive_performance_size_cap_survives_override_authority).
            cap_rs = self._measured_kelly_cap_for(mk, cfg, current_eq)
            if cap_rs is not None:
                want = (notional_arg if notional_arg is not None
                        else float(cfg.position_notional()))
                size_diag = dict(size_diag)
                size_diag["measured_kelly"] = {
                    "status": mk.status, "usable": mk.usable,
                    "fraction": mk.fraction, "cap": round(cap_rs, 0),
                    "wanted": round(float(want), 0),
                    "capped": bool(want > cap_rs)}
                if want > cap_rs:
                    notional_arg = cap_rs
            # VIX size multiplier (owner decision 2026-11-26; default
            # OFF — its pre-registered test did not support it). On:
            # the size this buy wants is scaled by the India VIX band,
            # never below the minimum ticket and never above the 5%
            # cap or the measured-Kelly cap. Ocean's fixed ticket
            # (above) and the owner's own BUY paths are not scaled.
            if bool(getattr(cfg, "vix_sizing_enabled", False)):
                from .sizing import apply_vix_multiplier
                want = (notional_arg if notional_arg is not None
                        else float(cfg.position_notional()))
                ceiling = float(getattr(cfg, "kelly_max_pct", 0.0) or 0.0) * float(current_eq)
                if cap_rs is not None:
                    ceiling = min(ceiling, float(cap_rs)) if ceiling > 0 else float(cap_rs)
                scaled, vix_diag = apply_vix_multiplier(
                    want, getattr(regime, "vix", None) if regime is not None else None,
                    slab=float(getattr(cfg, "position_slab_value", 0.0) or 0.0),
                    cap=ceiling if ceiling > 0 else None)
                size_diag = dict(size_diag)
                size_diag["vix"] = vix_diag
                if vix_diag.get("applied"):
                    notional_arg = scaled
        # Owner order 2026-11-21: all six segments, including Ocean,
        # spend only their own share of deployable capital.
        initial_stop = self._stop_for(pick, fill, cfg=cfg)
        ok, reason, qty = can_open(
            self.risk, cash, current_eq,
            positions, pick["ticker"], fill, cfg,
            notional_override=notional_arg,
            when=now, proposed_stop_price=initial_stop,
            category=self._loss_halt_category(pick, cfg),
        )
        # The size the money gates allowed, before the IFR/drawdown throttle:
        # rotation asks whether a pick is held small by CASH or its share,
        # which a sale can fix - never by the throttle, which it cannot.
        gate_qty = qty if ok else 0
        pick["size_diag"] = size_diag
        # v7: size throttle = MIN of (strength, IFR) instead of product.
        # Previously we multiplied them, which compounded to 0.25-0.35x
        # and zeroed qty on expensive stocks. The throttles are designed
        # as alternative defensive measures, not stacking damages — take
        # whichever is more restrictive at any one time.
        if ok:
            s = pick.get("score", 0)
            # Under Kelly the score ALREADY sets the size (mu is derived
            # from it), so applying the strength ladder too would count the
            # score twice and shrink good picks for no reason. The IFR
            # throttle stays either way — it is a damage-cluster defence,
            # not a score judgement.
            # AUDIT FIX A1 (2026-08-09): the strength ladder
            # (0.5/0.7/1.0x by score) is GONE. Under Kelly it double-
            # counted the score; under fixed it silently cut the owner's
            # written Rs 1.25L to Rs 87.5k for every 62-74.9 pick — the
            # size is the owner's number, not a suggestion. The IFR
            # throttle stays: it is a damage-cluster defence, not a
            # score judgement.
            ifr_mult = ifr_snapshot.sizing_multiplier if ifr_snapshot else 1.0
            # AUDIT E (2026-08-09): the drawdown governor's documented
            # "watchful → size 75%" tier was set in update() and consumed
            # by NOTHING — the risk page described a control that never
            # ran. It throttles for real now (most restrictive wins).
            dd_mult = float(getattr(self.drawdown_gov,
                                    "sizing_multiplier", 1.0) or 1.0)
            throttle = min(ifr_mult, dd_mult)
            pick["ifr_applied_multiplier"] = ifr_mult
            pick["decision"]["overlays"] = {"ifr": de.clean(vars(ifr_snapshot)) if ifr_snapshot is not None else {"status": "unavailable", "applied_default": 1.0},
                                               "drawdown": de.clean(self.drawdown_gov.snapshot())}
            de.record("size_throttle", {"ifr_multiplier": ifr_mult, "drawdown_multiplier": dd_mult, "before_qty": qty},
                      {"rule": "minimum", "multiplier": throttle}, passed=throttle > 0, role="sizing")
            qty = self._throttled_qty(
                qty, throttle, fill,
                float(getattr(cfg, "position_slab_value", 0) or 0))
            from .risk import min_trade_value
            min_val = min_trade_value(
                cfg, notional_arg if notional_arg is not None
                else float(cfg.position_notional()))
            de.record("quantity_after_throttle", qty, 1, passed=qty >= 1, role="sizing")
            de.record("minimum_value_after_throttle", qty * fill, min_val, passed=qty * fill >= min_val, role="sizing")
            if qty > 0 and min_val > 0 and qty * fill < min_val:
                return _refused({
                    "ticker": pick["ticker"],
                    "reason": f"below_min_value_{int(min_val)}",
                })
            if qty <= 0:
                return _refused({
                    "ticker": pick["ticker"],
                    "reason": f"throttle_zero_qty (ifr={ifr_mult})",
                })
        if not ok:
            return _refused({"ticker": pick["ticker"], "reason": reason,
                            "category": self._loss_halt_category(pick, cfg)})
        return {"ok": True, "qty": qty, "fill": fill, "gate_qty": gate_qty,
                "initial_stop": initial_stop, "notional_arg": notional_arg}

    def _book_equity(self, cash: float, positions: dict, marks: dict) -> float:
        """Portfolio.equity(marks) for a shadow book: cash plus each holding at
        the same valuation price the real book uses."""
        from .portfolio_marks import valuation_price
        return float(cash) + sum(p.qty * valuation_price(p, marks)
                                 for p in positions.values())

    @staticmethod
    def _guard_delayed_exit(ticker: str, raw_price: float) -> None:
        """Last booking boundary for evidence-bearing price exits: a delayed
        candle must still be executable, and (row X8, owner 7 Dec: "60
        seconds") a real-time Upstox price at most 60 s old by its receipt
        time. Every sale caller fetches a fresh price first; this only bites
        when the book lock waited behind a save. Raises quote_stale_before_exit
        and the caller holds the sale for the next check."""
        decision = de.current() or {}
        quote = decision.get("quote") or {}
        if quote.get("source") == "upstox_1min_delayed":
            batch = qe.QuoteBatch({ticker: raw_price}, evidence={ticker: quote})
            if not qe.executable(batch, ticker, datetime.utcnow()):
                raise ValueError("intraday_quote_expired_before_exit")
        if (quote.get("source") == "upstox"
                and not qe.evidence_fill_fresh({**quote, "price": raw_price}, ticker, datetime.utcnow())):
            raise ValueError("quote_stale_before_exit")

    @staticmethod
    def _note_ca_check(trade_ev: dict, pos) -> None:
        """Row S20: a sale made while a split/bonus was not applied - still
        being checked, ruled out, or taken as a duplicate - is a trade on the
        old basis (the booking guard refused any price that showed the
        action); the record travels with the trade so the owner's audit never
        restates it from the NSE row."""
        judged = {k: {f: v.get(f) for f in ("state", "ratio", "ex_date", "subject")}
                  for k, v in (getattr(pos, "ca_pending", None) or {}).items()
                  if isinstance(v, dict) and v.get("state") in (
                      "waiting", "unconfirmed", "duplicate", "expired", "duplicate_closed")}
        if judged and isinstance(trade_ev.get("exit"), dict):
            trade_ev["exit"]["corporate_action_check"] = judged

    def _guard_corporate_action_basis(self, ticker: str, raw_price: float, now=None) -> None:
        """Row S20: the last booking boundary for a split/bonus. While an action
        on this holding is neither applied nor ruled out (corporate_actions.
        UNRESOLVED), a sale at a price that shows it carried out would book the
        unadjusted quantity at the new price - the BLSE fault
        (quote_stale_corporate_action:pending). On the day the price confirmed
        an action, a sale at a price still on the old basis is a quote from
        before the restatement (quote_stale_corporate_action:applied_today).
        The pass's own intake already drops such prices (_drop_ca_conflicts);
        this catches every other price - an owner's typed one, a rotation's or
        a re-fetch's. `now` is the booking's own time (review of 15 Dec: the
        real clock made the day's test depend on the calendar). Reads the
        holding only: no network, no lock of its own (callers hold the book
        lock)."""
        from . import corporate_actions as _ca
        pos = self.portfolio.positions.get(ticker)
        if pos is None:
            return
        today = _ca._ist_date(now or datetime.utcnow()).isoformat()
        why = _ca.price_conflict(pos, raw_price, today)
        if why:
            raise ValueError(f"quote_stale_corporate_action:{why}")

    def _refetch_quotes(self, tickers, prices):
        """Row X8: fetch these names again in ONE batched call and merge the
        fresh quotes into `prices` in place. Never raises; a failed call leaves
        `prices` as it was."""
        names = [t for t in dict.fromkeys(tickers or []) if t]
        if not names:
            return prices
        try:
            fresh = routed_fetch_quotes(names, upstox_client=self.broker)
        except Exception as exc:
            log.warning("X8 quote re-fetch failed: %s", type(exc).__name__)
            return prices
        fresh = qe.select(fresh or {}, lambda t, v: pm.positive_price(v) is not None)
        # row S20: a re-fetched price on the other basis than its holding never
        # replaces the pass's quote (review of 15 Dec); the sale then waits
        try:
            self._drop_ca_conflicts(fresh, datetime.utcnow(), "x8_refetch")
        except Exception:                           # noqa: BLE001
            log.exception("corporate-action price filter failed on the re-fetch")
        if isinstance(prices, qe.QuoteBatch) and isinstance(fresh, qe.QuoteBatch):
            # Only names that came back priced replace their quote AND its
            # evidence together (review of 8 Dec: an unpriced name's
            # 'unavailable' evidence used to overwrite a kept old price's).
            qe.merge(prices, qe.QuoteBatch(dict(fresh), evidence={
                t: fresh.evidence[t] for t in fresh if t in fresh.evidence}))
        else:
            prices.update(fresh)
        clock = time.monotonic()
        tried = self.__dict__.setdefault("_x8_unrefreshed", {})
        for t in names:
            if qe.fill_fresh(prices, t, datetime.utcnow()):
                tried.pop(t, None)
            else:
                tried[t] = clock
        return prices

    def _refetch_recently_failed(self, ticker) -> bool:
        """Row X8 (review of 8 Dec): a name a re-fetch could not freshen in
        the last 30 s is not fetched again on every later name of the same
        pass (a provider outage used to cost one full-book call per name)."""
        when = (self.__dict__.get("_x8_unrefreshed") or {}).get(ticker)
        return when is not None and time.monotonic() - when < qe.FILL_MAX_AGE_SECONDS / 2

    def _freshen_for_fill(self, prices, tickers) -> None:
        """Row X8: when any of `tickers` has an executable real-time price
        older than 60 s, fetch all of them again in one call."""
        clock = datetime.utcnow()
        stale = [t for t in tickers
                 if qe.executable(prices, t, clock) and not qe.fill_fresh(prices, t, clock)]
        if stale and not all(self._refetch_recently_failed(t) for t in stale):
            self._refetch_quotes(tickers, prices)

    def _fresh_fill_price(self, ticker, prices, *, also=()):
        """Row X8: the price a sale may fill at now, or None.

        Not executable at all -> None (unchanged: the caller's existing hold).
        Fresh (a real-time price at most 60 s old, or a valid delayed candle)
        -> that price. Executable but older than 60 s -> one re-fetch of this
        name (and `also`, in the same call) and re-check; still not fresh ->
        None, and the owner's rule applies: the sale waits for the next check."""
        clock = datetime.utcnow()
        if not qe.executable(prices, ticker, clock):
            return None
        if not qe.fill_fresh(prices, ticker, clock):
            if self._refetch_recently_failed(ticker):
                return None
            self._refetch_quotes([ticker, *also], prices)
            if not qe.fill_fresh(prices, ticker, datetime.utcnow()):
                return None
        return pm.positive_price(prices.get(ticker))

    @_book_lock
    def _exit_half(self, ticker: str, raw_price: float, reason: str,
                   now: datetime) -> None:
        """Sell half the position at the live price (full close if qty==1).
        Same slippage/cost model as _close; the sold half becomes a real
        ClosedTrade — nothing vanishes from the record."""
        if ticker not in self.portfolio.positions:
            # Row S12 (owner 8 Dec, "Sell anytime"): the owner's Sell buttons
            # sell under the book lock without waiting for a running pass, so a
            # name can be sold by either side first. The other side is told
            # here, under the same lock, and skips the name.
            raise ValueError("position_gone")
        self._guard_delayed_exit(ticker, raw_price)
        self._guard_corporate_action_basis(ticker, raw_price, now)         # row S20
        pos = self.portfolio.positions[ticker]
        if pos.mode == "intraday" and not ir.in_session(datetime.utcnow()):
            raise ValueError("intraday_market_closed")
        self._booking_check(ticker, "SELL_PARTIAL", reason[:40], now)       # row S13
        if pos.qty <= 1:
            self._close(ticker, raw_price, reason, now)
            return
        half = pos.qty // 2
        exit_price = slippage_price(raw_price, "SELL", self.cfg)
        gross = (exit_price - pos.entry_price) * half
        cost_ev, cost_basis, dp_change = fees.prepare_exit(self.portfolio, pos, half, exit_price, now, self.cfg)
        costs = cost_ev["total"]
        self.portfolio.cash += cost_ev["cash_credit"]
        fees.commit_exit_state(self.portfolio, pos, cost_basis, dp_change)
        trade_ev = de.exit_snapshot(pos, raw_price, exit_price, half, reason, now, self.cfg)
        try:
            from .validation import identity
            trade_ev["exit"]["validation_run"] = identity(self._exit_cfg(pos, self.cfg))
        except Exception as exc:
            trade_ev["exit"]["validation_error"] = type(exc).__name__
        trade_ev["exit"]["accounting"] = {"gross_pnl": gross, "costs": costs, "net_pnl": gross-costs, "method": cost_ev["model"], "charge_evidence": copy.deepcopy(cost_ev)}
        self._note_ca_check(trade_ev, pos)                                  # row S20
        self.portfolio.trades.append(ClosedTrade(
            ticker=ticker, qty=half, trade_evidence=trade_ev, cost_evidence=copy.deepcopy(cost_ev),
            entry_date=pos.entry_date, exit_date=now,
            entry_price=pos.entry_price, exit_price=exit_price,
            gross_pnl=gross, costs=costs, net_pnl=gross - costs,
            reason=reason, sector=pos.sector,
            entry_score=pos.entry_score, reasoning=pos.reasoning,
            entry_notes=getattr(pos, "entry_notes", "") or "",
            tags=list(getattr(pos, "tags", []) or []),
            mode=getattr(pos, "mode", "") or "",
            ca_applied=list(getattr(pos, "ca_applied", []) or []),
        ))
        self.portfolio.decision_journal.append({"ts": now.isoformat(), "action": "SELL_PARTIAL",
            "ticker": ticker, "qty": half, "trade_id": trade_ev["trade_id"], "decision_id": trade_ev["exit"]["id"],
            "evidence": copy.deepcopy(trade_ev["exit"]), "exit_reason": reason})
        pos.qty -= half

    def _entry_record(self, ticker: str) -> dict:
        """Row S12 review: a just-opened holding's entry record - from the book,
        or from its closed trade when the owner sold it straight away."""
        # Review round 3 (9 Dec): under the book lock - an owner sale part-way
        # through _close (the holding gone, its trade not yet written) is
        # waited for, never read half-done.
        with self.portfolio._lock:
            pos = self.portfolio.positions.get(ticker)
            if pos is not None:
                return ((getattr(pos, "trade_evidence", None) or {}).get("entry")) or {}
            for tr in reversed(self.portfolio.trades[-50:]):
                if tr.ticker == ticker:
                    return ((getattr(tr, "trade_evidence", None) or {}).get("entry")) or {}
            return {}

    @_book_lock
    def _close(self, ticker: str, raw_price: float, reason: str, now: datetime) -> None:
        if ticker not in self.portfolio.positions:
            # Row S12 (owner 8 Dec, "Sell anytime"): the owner's Sell buttons
            # sell under the book lock without waiting for a running pass, so a
            # name can be sold by either side first. The other side is told
            # here, under the same lock, and skips the name.
            raise ValueError("position_gone")
        self._guard_delayed_exit(ticker, raw_price)
        self._guard_corporate_action_basis(ticker, raw_price, now)         # row S20
        if (getattr(self.portfolio.positions[ticker], "mode", "") == "intraday"
                and not ir.in_session(datetime.utcnow())):
            raise ValueError("intraday_market_closed")
        self._booking_check(ticker, "SELL", reason, now)                    # row S13
        pos = self.portfolio.positions[ticker]
        close_evidence = copy.deepcopy(getattr(pos, "intraday_close", {}) or {})
        if close_evidence:
            close_evidence.update(status="closed", closed_at=ir.utc(now).isoformat(),
                                  exit_reason=reason)
        exit_price = slippage_price(raw_price, "SELL", self.cfg)
        gross = (exit_price - pos.entry_price) * pos.qty
        cost_ev, cost_basis, dp_change = fees.prepare_exit(self.portfolio, pos, pos.qty, exit_price, now, self.cfg)
        costs = cost_ev["total"]
        # Row S12 review (8 Dec): replace the holdings dict instead of changing it
        # in place - a pass iterating the old dict is never disturbed.
        self.portfolio.positions = {k: v for k, v in self.portfolio.positions.items() if k != ticker}
        self.portfolio.cash += cost_ev["cash_credit"]
        fees.commit_exit_state(self.portfolio, pos, cost_basis, dp_change)
        net_pnl = gross - costs
        trade_ev = de.exit_snapshot(pos, raw_price, exit_price, pos.qty, reason, now, self.cfg)
        try:
            from .validation import identity
            trade_ev["exit"]["validation_run"] = identity(self._exit_cfg(pos, self.cfg))
        except Exception as exc:
            trade_ev["exit"]["validation_error"] = type(exc).__name__
        trade_ev["exit"]["accounting"] = {"gross_pnl": gross, "costs": costs, "net_pnl": net_pnl, "method": cost_ev["model"], "charge_evidence": copy.deepcopy(cost_ev)}
        self._note_ca_check(trade_ev, pos)                                  # row S20
        self.portfolio.trades.append(ClosedTrade(
            ticker=ticker, qty=pos.qty, trade_evidence=trade_ev, cost_evidence=copy.deepcopy(cost_ev),
            entry_date=pos.entry_date, exit_date=now,
            entry_price=pos.entry_price, exit_price=exit_price,
            gross_pnl=gross, costs=costs, net_pnl=net_pnl,
            reason=reason, sector=pos.sector,
            entry_score=pos.entry_score, reasoning=pos.reasoning,
            entry_notes=getattr(pos, "entry_notes", "") or "",
            tags=list(getattr(pos, "tags", []) or []),
            mode=getattr(pos, "mode", "") or "",
            ca_applied=list(getattr(pos, "ca_applied", []) or []),
            intraday_close=close_evidence,
        ))
        # WHY-SOLD journal entry — full exit context, never deleted
        hold_days = (now.date() - pos.entry_date.date()).days
        self.portfolio.decision_journal.append({
            "ts": now.isoformat(),
            "action": "SELL",
            "trade_id": trade_ev["trade_id"],
            "decision_id": trade_ev["exit"]["id"],
            "evidence": copy.deepcopy(trade_ev["exit"]),
            "ticker": ticker,
            "qty": pos.qty,
            "entry_price": round(pos.entry_price, 2),
            "exit_price": round(exit_price, 2),
            "net_pnl": round(net_pnl, 2),
            "net_pct": round(net_pnl / (pos.entry_price * pos.qty) * 100, 2) if pos.entry_price and pos.qty else 0,    # after charges (row A17)
            "price_change_pct": round((exit_price / pos.entry_price - 1) * 100, 2) if pos.entry_price else 0,
            "hold_days": hold_days,
            "exit_reason": reason,
            "intraday_close": close_evidence,
            "peak_price": round(pos.peak_price, 2),
            "gave_back_from_peak_pct": round((exit_price / pos.peak_price - 1) * 100, 2) if pos.peak_price else 0,
            "regime": self.portfolio.last_regime,
            "why_bought_was": pos.reasoning,
            "entry_notes": getattr(pos, "entry_notes", "") or "",
            "cash_after": round(self.portfolio.cash, 2),
        })
        # v5: feed the consecutive-loss tracker. Owner order 2026-10-21:
        # with the closed position's category, so the halt can be judged
        # per category.
        try:
            from . import category_budget as _cb
            self.loss_tracker.record_close(now.date(), net_pnl, reason=reason,
                                           category=_cb.category_of(pos))
            # AUDIT FIX C11: persist so a restart can't forget the halt
            self.portfolio.loss_day = (self.loss_tracker.today.isoformat()
                                       if self.loss_tracker.today else None)
            self.portfolio.loss_count = int(self.loss_tracker.losses_today)
            self.portfolio.loss_by_category = dict(self.loss_tracker.by_category)
        except AttributeError:
            pass  # backward compat if engine was built before risk_v2

    def _breadth_gate_blocks(self, history: dict, now: datetime,
                             n_picks: int = 0, bypass: bool = False) -> bool:
        """A3 breadth gate (owner-ordered wire 2026-07-27; RE-CUT 2026-09-09).

        Blocks new momentum entries while breadth sits in the measured DEAD
        BAND (cfg.breadth_block_low..high, 40-65%). It is not a "weak market"
        gate any more: measured on the engine's own picks, a washed-out tape
        (< 40% above their 200DMA) was one of the BEST states to buy, and the
        old "block at <= 50%" rule blocked the better days on the fitted half
        and was worth +0.02pp on the holdout, i.e. nothing. See the ENTRY
        BREADTH BAND note in config.py for the numbers and the holdout.

        Exits are never touched. Fail-open on thin samples or errors, so a data
        hiccup can never freeze buying by accident.

        EVERY MODE, not just momentum (owner order 2026-09-16, after reporting
        "how all positions got exit / no new position are getting added").

        WHY IT HAD TO CHANGE. The gate used to return False for any mode but
        nifty200_momentum, and the 09:20 job runs five passes. So in the dead
        band the ONE pass that holds for 200 days was blocked while swing
        (floor 60 — LOWER than momentum's 62), short and intraday kept buying.
        Intraday positions are force-closed at 15:25 the same day BY DESIGN and
        swing sells at 20 days, so the book filled with names that could not
        stay and emptied again. The owner saw positions leaving and nothing
        arriving; that asymmetry is what they were looking at.

        HONEST LIMIT, because it matters: the breadth study measured MOMENTUM
        picks only. Applying the same 40-65% band to swing/short/positional/
        intraday is the owner's reasoned order, not a measured result — if the
        tape is too weak to buy a 200-day hold it is too weak to buy a 20-day
        one. Nothing re-measures it; say so if asked.

        THE READING IS ONE NUMBER PER DAY, NOT ONE PER MODE. Only momentum
        pulls 2y of history; the other four pull 6mo, and compute_breadth drops
        every ticker with fewer than 200 bars — so their own bucket read is
        (None, 0) and, alone, this gate would have stayed a no-op for exactly
        the passes it now has to cover. Momentum runs FIRST in the rotation, so
        whichever pass can compute the reading caches it on
        portfolio.breadth_today and the rest read that. Market breadth is a
        property of the market, not of the pass looking at it.
        """
        cfg = self.cfg
        # Owner decision 2026-07-27 ("yes — we cant wait for recovery, that
        # is movement of entries"): when the VIX-crush re-entry fires, its
        # entries BYPASS the breadth gate. At the exact turn of a crash,
        # breadth is always still <=50% — stacking the two gates would have
        # blocked the v4-tested +24% COVID rebound entirely. Breadth still
        # guards every normal bull/neutral day.
        if bypass:
            de.record("breadth", state="skipped", reason="Approved VIX-crush bypass")
            return False
        if not getattr(cfg, "breadth_gate_enabled", False):
            de.record("breadth", state="skipped", reason="Owner switch off")
            return False
        try:
            # F3 FIX (owner order 2026-08-20: "fix F3"): PREFER the stored
            # reading (computed by scheduler.refresh_breadth_store from one
            # streamed Mongo query) over the scan's own reading. The stored
            # reading is trusted only while its closes are fresh
            # (cfg.breadth_store_max_age_days).
            # 2026-10-16 ("new position are not added ... relook n fix"):
            # both readings are now taken over the 191-name STUDY PANEL the
            # 40-65% band was measured on (breadth.gate_breadth) — the
            # whole store sat 5-7pp away from the panel and the gate held
            # all five categories back on a number its evidence never
            # measured.
            from .breadth import is_fresh, population_label
            breadth = sample = None
            source = ""
            stored = getattr(self.portfolio, "breadth_store", None) or {}
            # 2026-10-16: a stored reading without a `population` was taken
            # over the whole store — a number the band was never measured on
            # — so it is not used; the scan's own study-panel reading is.
            if (stored.get("population")
                    and is_fresh(stored, now.date(),
                                 getattr(cfg, "breadth_store_max_age_days",
                                         10))):
                breadth = float(stored["pct"])
                sample = int(stored["sample"])
                source = (f"{population_label(stored)}, closes to "
                          f"{stored.get('asof')}")
            else:
                breadth, sample = self._cache_breadth_today(history, now)
                if breadth is not None and sample > 0:
                    source = population_label(
                        getattr(self.portfolio, "breadth_today", None))
                else:
                    # This pass's own history is too short (every mode but
                    # momentum pulls 6mo). Reuse today's reading rather than
                    # failing open and letting the short-horizon passes buy
                    # into a tape momentum was just blocked from.
                    cached = getattr(self.portfolio, "breadth_today", None) or {}
                    # 2026-10-16: a reading with no `population` was taken
                    # over the whole scan list before the fix — the
                    # population the band was never measured on, set aside
                    # here exactly as the stored one is above.
                    if (cached.get("population")
                            and cached.get("asof") == now.date().isoformat()):
                        breadth = float(cached.get("pct"))
                        sample = int(cached.get("sample") or 0)
                        source = (f"today's {cached.get('mode') or 'scan'} "
                                  f"reading, {population_label(cached)} — "
                                  f"this pass holds only 6mo of history, too "
                                  f"short for a 200DMA")
            lo = float(getattr(cfg, "breadth_block_low", 0.40))
            hi = float(getattr(cfg, "breadth_block_high", 0.65))
            known = breadth is not None and sample >= getattr(cfg, "breadth_min_sample", 30)
            de.record("breadth", {"fraction": breadth, "sample": sample, "source": source},
                      {"block_from": lo, "block_below": hi, "min_sample": getattr(cfg, "breadth_min_sample", 30)},
                      state=None if known else "unavailable", passed=not (known and lo <= breadth < hi),
                      reason="Insufficient input retains existing fail-open policy" if not known else "")
            if (breadth is not None
                    and sample >= getattr(cfg, "breadth_min_sample", 30)
                    and lo <= breadth < hi):
                self.portfolio.decision_journal.append({
                    "ts": now.isoformat(), "action": "BREADTH_BLOCKED",
                    "mode": getattr(cfg, "mode", ""),
                    "why": (f"Breadth gate [{getattr(cfg, 'mode', '?')}]: "
                            f"{breadth*100:.1f}% above their "
                            f"200DMA sits in the measured dead band "
                            f"{lo*100:.0f}-{hi*100:.0f}% — {source}. "
                            f"{n_picks} pick(s) held back; exits unaffected. "
                            f"(Below {lo*100:.0f}% the tape is washed out and "
                            f"entries are ALLOWED — re-cut 2026-09-09.)"),
                })
                return True
        except Exception as e:
            de.record("breadth", state="unavailable", reason=f"{type(e).__name__}; existing fail-open policy")
            log.warning("breadth gate failed (fail-open): %s", e)
        return False

    def _store_market_gap(self, history: dict, bench) -> None:
        """Keep the day's index-versus-median-stock reading for the dashboard
        (trading/market_gap.py). Written only on a real reading — a thin or
        failed one never replaces a good one. Display only; never raises."""
        try:
            from .market_gap import reading
            try:
                from .universes import fund_unit_tickers
                funds = fund_unit_tickers()
            except Exception:
                funds = frozenset()
            got = reading(history, bench, exclude=funds)
            if got:
                got["computed"] = datetime.utcnow().isoformat()
                got["benchmark"] = self.cfg.benchmark
                self.portfolio.market_gap = got
        except Exception:
            log.exception("market gap reading failed — the previous one stands")

    def _cache_breadth_today(self, history: dict, now: datetime):
        """Compute the scan bucket's breadth and cache it on
        portfolio.breadth_today for the passes that cannot see a 200DMA (they
        pull only 6mo). Written only on a real reading — a miss must never
        overwrite a good one. Returns (pct, sample) or (None, 0).

        AUDIT S-8 (2026-10-02): this used to happen only INSIDE the gate, and
        the gate is consulted only when the momentum pass has picks. On a day
        momentum picked nothing, no reading was cached, so the swing, short,
        positional and intraday passes read no breadth at all and fell open —
        buying into a tape the band would have blocked."""
        from .regime import compute_breadth
        from .breadth import PANEL_MIN_SAMPLE, study_panel
        try:
            from .universes import fund_unit_tickers
            funds = fund_unit_tickers()
        except Exception:
            funds = frozenset()
        # 2026-10-16: the gate's band was measured on the study panel's
        # breadth (breadth.gate_breadth explains), so the scan's own reading
        # is taken over the panel names it holds; only when too few of them
        # have a 200-DMA does it fall back to the whole scan — and a held
        # fund unit, riding in the scan for its exits, never votes.
        panel = study_panel()
        population = "scan_panel"
        breadth, sample = compute_breadth(
            {t: h for t, h in history.items() if t in panel})
        if breadth is None or sample < PANEL_MIN_SAMPLE:
            population = "scan"
            breadth, sample = compute_breadth(
                {t: h for t, h in history.items() if t not in funds})
        if breadth is not None and sample > 0:
            self.portfolio.breadth_today = {
                "pct": float(breadth), "sample": int(sample),
                "asof": now.date().isoformat(),
                "mode": getattr(self.cfg, "mode", ""),
                "population": population,
                "ts": now.isoformat(),
            }
            return breadth, sample
        return None, 0

    def _ocean_journal_once(self, now: datetime, action: str, why: str) -> None:
        today_iso = now.date().isoformat()
        if not any(e.get("action") == action
                   and str(e.get("ts", "")).startswith(today_iso)
                   for e in self.portfolio.decision_journal[-60:]):
            self.portfolio.decision_journal.append(
                {"ts": now.isoformat(), "action": action, "why": why})

    # --- market-hours gate (owner order 2026-09-10) -----------------------
    #: IST is UTC+5:30. See _ist() — this is the whole of the 2026-09-16 fault.
    _IST_OFFSET = timedelta(hours=5, minutes=30)

    def _ist(self, now: Optional[datetime]) -> Optional[datetime]:
        """Convert the engine's `now` to IST before asking the calendar.

        THE 2026-09-16 FAULT, and it inverted the owner's own order. Every
        `now` inside this engine is `datetime.utcnow()` — NAIVE UTC. But
        `calendars._ist_now` documents a naive datetime as "assumed already
        IST" and passes it straight through, so the whole 09:15-15:30 session
        was read 5h30m late. Measured:

            real 09:20 IST (the daily scan) -> engine passed 03:50 -> CLOSED
            real 09:15-14:45 IST            -> CLOSED
            real 14:45-15:30 IST            -> OPEN
            real 15:35 IST (the EOD pass)   -> OPEN
            real 21:00 IST                  -> OPEN

        So since 2026-09-10 the 09:20 scan believed the market was shut and
        bought NOTHING, every exit due in the morning was deferred with
        EXIT_DUE_MARKET_CLOSED and they all fired together in the last 45
        minutes, and the post-close passes traded freely — the exact opposite
        of "trade are prohibited after market hours". That is what the owner
        reported as "how all positons got exist / no new position are getting
        added".

        The fix lives HERE, not in calendars: `is_market_open()` with no
        argument is correct (real IST clock) and its naive-means-IST contract
        is pinned by tests, so moving the conversion there would break every
        honest caller. Every naive `now` reaching this engine is UTC.
        """
        if now is None or now.tzinfo is not None:
            return now
        return now + self._IST_OFFSET

    def _market_state(self, now: Optional[datetime] = None) -> str:
        """market_state() on the engine's clock — see _ist(). A journal line
        that names the wrong session is the lying-screen class. Row S13: the
        15:30 minute after 15:30:00 reads "after_close"."""
        state = market_state(self._ist(now))
        if state == "open" and not ir.in_session(now if now is not None else datetime.utcnow()):
            return "after_close"
        return state

    def _trading_allowed(self, now: Optional[datetime] = None) -> bool:
        """Can a position be opened or closed RIGHT NOW?

        One predicate, one place. `cfg.market_hours_only` exists so tests and
        backtests (which replay closed days by definition) are not gated, and
        so the owner can switch the rule off from Settings if they ever want
        the old behaviour back — but it defaults ON per their order.
        """
        if not bool(getattr(self.cfg, "market_hours_only", True)):
            return True
        # Row S13 (EXR-13): the shared calendar has minute precision and reads
        # the whole 15:30 minute as open (a DABUR sale booked at 15:30:25);
        # the session ends at 15:30:00 to the second, as intraday recovery
        # already reads it.
        clock = now if now is not None else datetime.utcnow()
        return is_market_open(self._ist(clock)) and ir.in_session(clock)

    def _held_for_later(self, exc) -> bool:
        """Row S13: a booking refused for a reason the next check retries -
        an old price (X8), a holding the owner sold meanwhile (S12), or the
        market closing before the booking (S13). The pass goes on."""
        return str(exc).startswith(("quote_stale", "intraday_quote_expired",
                                    "position_gone", "market_closed_at_booking",
                                    # review of 9 Dec: an intraday holding's own
                                    # after-close refusal waits the same way
                                    "intraday_market_closed"))

    def _booking_check(self, ticker: str, side: str, rule: str, decided_at=None) -> None:
        """Row S13 (owner "OK": re-check market hours right before every buy
        and sale; anything not done by 15:30 waits for the next session and is
        journaled). Called at the booking itself, after every slow step (quote
        fetches, lock waits, saves). One MARKET_CLOSED_AT_BOOKING line per
        holding, side and day; raises ValueError("market_closed_at_booking")."""
        clock = datetime.utcnow()
        if self._trading_allowed(clock):
            return
        day = self._ist(clock).date().isoformat()
        seen = getattr(self, "_mcab_seen", None)
        if seen is None or seen.get("day") != day:
            seen = self._mcab_seen = {"day": day, "keys": set()}
        key = (ticker, side)
        if key not in seen["keys"]:
            seen["keys"].add(key)
            ist = self._ist(clock)
            self.portfolio.decision_journal.append({
                "ts": clock.isoformat(), "action": "MARKET_CLOSED_AT_BOOKING",
                "ticker": ticker, "side": side, "rule": rule,
                "decided_at": decided_at.isoformat() if hasattr(decided_at, "isoformat") else decided_at,
                "checked_at": clock.isoformat(), "market_state": self._market_state(clock),
                "why": (f"{side} {ticker} reached its booking at {ist:%H:%M:%S} IST, after the "
                        f"15:30 close - nothing booked. It waits for the next session (09:15 IST)."),
            })
        raise ValueError("market_closed_at_booking")

    def _measured_kelly(self, now: datetime):
        """The measured-Kelly reading for this scan, or None when switched off.

        AUDIT F-9 (owner: "F9- write it", 2026-10-02). Reads the closed trades
        held in the book (the newest TRADES_DOC_CAP; older ones are archived
        in Mongo, which trading/ never imports). A crash in the estimator
        reads as None — the check can only cut or stop buying, so a broken
        check must not stop buying on its own. A block is journaled once a
        day with the numbers that caused it.
        """
        cfg = self.cfg
        if not bool(getattr(cfg, "measured_kelly_enabled", False)):
            return None
        # OWNER ORDER 2026-10-05 ("make it momentum only"): the check runs
        # only in a listed category's pass and reads only that category's
        # closed trades. Any other pass = no reading, no block, no cap.
        modes = tuple(getattr(cfg, "measured_kelly_modes", ()) or ())
        category = None
        if modes:
            if str(getattr(cfg, "mode", "") or "") not in modes:
                return None
            category = str(cfg.mode)
        try:
            from .measured_kelly import live_clip_pct, measure
            r = measure(
                self.portfolio.trades,
                fraction=float(getattr(cfg, "kelly_fraction", 0.29) or 0.29),
                min_trades=int(getattr(cfg, "measured_kelly_min_trades", 0) or 0),
                full_confidence=int(getattr(
                    cfg, "measured_kelly_full_confidence", 300) or 300),
                clip_pct=live_clip_pct(), category=category)
        except Exception as e:
            log.exception("measured Kelly failed — check skipped: %s", e)
            return None
        if r.block_new_entries:
            # A line named BLOCKED on a day nothing was blocked is the
            # lying-screen class, so the action names the policy that ran.
            vetoes = bool(getattr(cfg, "measured_kelly_block_enabled", False))
            self._journal_once_a_day(
                "MEASURED_KELLY_BLOCKED" if vetoes else "MEASURED_KELLY_NO_EDGE",
                now, {
                    "category": r.category, "other_category": r.other_category,
                    "usable": r.usable, "excluded": r.excluded,
                    "win_rate": r.raw_win_rate, "payoff": r.payoff_ratio,
                    "kelly": r.raw_kelly,
                    "policy": "block" if vetoes else "cap_only",
                    "why": r.note + ("" if vetoes else
                                     " Entries are NOT refused: each new scan "
                                     "entry is capped at the minimum ticket "
                                     "until the record shows an edge.")})
        return r

    def _measured_kelly_cap_for(self, mk, cfg, equity: float):
        """The cap a new entry will ACTUALLY face, owner override included.

        ONE rule for the two places that must agree: the sizing site, which
        caps the buy, and the rotation shortfall, which decides how much held
        capital to sell to fund it. When they disagreed (2026-11-27, found by
        an adversarial read of the cap-only change) rotation sized the need on
        the UNCAPPED score ticket - Rs 6-25 lakh for a strong score - while the
        buy spent only the Rs 1.5 lakh floor, so it could sell several
        near-target winners to free cash the capped entries could never use.
        """
        auth = self._active_strategy_batch()
        if (mk is not None and mk.block_new_entries and auth
                and auth["override"]["authorized"]):
            return None
        return self._measured_kelly_cap(mk, cfg, equity)

    @staticmethod
    def _measured_kelly_cap(mk, cfg, equity: float):
        """Rupee ceiling per new entry, or None when the check does not cap.

        The cap is fraction x equity, never below the slab: the owner's
        Rs 1.5 lakh is a stated MINIMUM ("150000 slab as minimum"), so the
        measured cap trims the score ladder above it and never opens a trade
        smaller than the slab. Under fixed sizing the floor is the dust guard
        (min_position_value) instead.
        """
        if mk is None:
            return None
        if str(getattr(cfg, "sizing_mode", "")) == "slab":
            floor = float(getattr(cfg, "position_slab_value", 0) or 0)
        else:
            floor = float(getattr(cfg, "min_position_value", 0) or 0)
        if mk.block_new_entries:
            # OWNER 2026-11-27 "cap only, never block". A no-edge reading
            # carries fraction 0.0, and a cap of zero would still be a veto
            # wearing a cap's clothes, so the honest smallest bet is the
            # owner's own stated minimum ticket. With the veto switched on the
            # gate refuses the pick before sizing, so the value is unused.
            return None if bool(getattr(
                cfg, "measured_kelly_block_enabled", False)) else floor
        if mk.status != "ACTIVE" or not mk.fraction:
            return None
        cap = float(mk.fraction) * float(equity)
        return max(cap, floor)

    def _journal_intraday_off(self, skipped: list, now: datetime) -> None:
        """ONE line a day when the owner's intraday switch refused this pass's
        picks (owner request 2026-11-30). Once a day, not once a stock: the
        intraday pass can list ~100 names and a line each would bury the
        journal. A refusal the owner cannot see is the lying-screen class."""
        names = [r["ticker"] for r in skipped
                 if r.get("reason") == "intraday_entries_off"]
        if not names:
            return
        today_iso = now.date().isoformat()
        if any(e.get("action") == "INTRADAY_ENTRIES_OFF"
               and str(e.get("ts", "")).startswith(today_iso)
               for e in self.portfolio.decision_journal):
            return
        self.portfolio.decision_journal.append({
            "ts": now.isoformat(), "action": "INTRADAY_ENTRIES_OFF",
            "category": "intraday", "picks": names[:20], "n": len(names),
            "why": (f"Intraday found {len(names)} pick(s) and bought none — "
                    "the Intraday Entries switch is off (MARS Den, Algo settings). The "
                    "trades are still shown on the scan page. Held intraday "
                    "positions keep their stops, targets and the 15:25 "
                    "square-off; your own BUY button still works."),
        })

    def _journal_budget_full(self, skipped: list, now: datetime) -> None:
        """One CATEGORY_BUDGET_FULL line per category per day when this pass
        refused picks because its share was spent (owner order 2026-10-04).
        A refusal the owner cannot see is the lying-screen class."""
        cfg = self.cfg
        by_category = {}
        for row in skipped:
            if row.get("reason") == "category_budget_full":
                cat = row.get("category") or (getattr(cfg, "mode", "") or MOMENTUM_MODE)
                by_category.setdefault(cat, []).append(row["ticker"])
        if not by_category:
            return
        today_iso = now.date().isoformat()
        written = {e.get("category") for e in self.portfolio.decision_journal
                   if e.get("action") == "CATEGORY_BUDGET_FULL"
                   and str(e.get("ts", "")).startswith(today_iso)}
        from . import category_budget as cb
        positions = self.portfolio.positions
        base = self.portfolio.equity({})
        for cat, names in by_category.items():
            if cat in written:
                continue
            lim = cb.limit(cfg, cat, base) or 0.0
            spent = cb.used(positions.values(), cat)
            self.portfolio.decision_journal.append({
                "ts": now.isoformat(), "action": "CATEGORY_BUDGET_FULL",
                "category": cat,
                "share": cb.share(cfg, cat),
                "limit": round(lim, 0), "used": round(spent, 0),
                "refused": names[:20], "refused_count": len(names),
                "why": (f"{cb.LABELS.get(cat, cat)} has insufficient room in its "
                        f"{(cb.share(cfg, cat) or 0) * 100:.0f}% share "
                        f"(Rs {spent:,.0f} of Rs {lim:,.0f}); {len(names)} pick(s) "
                        f"waited. The other segments keep their own shares — "
                        f"owner order 2026-11-21."),
            })

    # ------------------------------------------------- loss halt per category
    # Owner order 2026-10-21 ("Halt only the category that lost").
    @staticmethod
    def _loss_halt_scope(cfg) -> str:
        s = str(getattr(cfg, "loss_halt_scope", "category") or "category")
        return s if s in ("category", "book") else "category"

    @staticmethod
    def _loss_halt_category(pick: dict, cfg) -> str:
        if pick.get("ocean"):
            return "ocean"
        return getattr(cfg, "mode", "") or MOMENTUM_MODE

    def _intraday_stopped_today(self, now: datetime) -> set:
        """Tickers closed on a STOP today while held as intraday positions."""
        today = self._ist(now).date()
        out = set()
        for tr in self.portfolio.trades:
            if getattr(tr, "mode", "") != "intraday":
                continue
            if str(getattr(tr, "reason", "")) not in ("STOP_LOSS", "TRAILING_STOP"):
                continue
            try:
                if self._ist(tr.exit_date).date() == today:
                    out.add(tr.ticker)
            except (AttributeError, TypeError, ValueError):
                continue
        return out

    def _intraday_entry_rule(self, pick: dict, d, now: datetime,
                             positions: Optional[dict] = None) -> Optional[str]:
        """The owner's two intraday entry rules (order 2026-11-26, defaults
        approved): at most `intraday_max_positions` intraday positions open
        at once, and no intraday re-buy of a stock stopped out intraday the
        same day (unless `intraday_rebuy_after_stop`). Returns the refusal
        reason or None. Applies to the intraday scan only; Ocean picks, the
        other categories and the owner's own orders are untouched. `d` is
        the decision record to write the two gates on (None = do not write).
        `positions` is a book to count in (rotation's rehearsal passes its
        copy, row S11); None = the real book.
        """
        cfg = self.cfg
        if cfg.mode != "intraday" or pick.get("ocean"):
            return None
        try:
            cap = int(getattr(cfg, "intraday_max_positions", 0) or 0)
        except (TypeError, ValueError):
            cap = 0
        open_now = self._open_in_category("intraday", positions)
        cap_ok = cap <= 0 or open_now < cap
        rebuy_ok = bool(getattr(cfg, "intraday_rebuy_after_stop", True))
        stopped = (not rebuy_ok) and pick["ticker"] in self._intraday_stopped_today(now)
        if d is not None:
            de.put(d, "intraday_position_cap", open_now, cap if cap > 0 else None,
                   passed=cap_ok, state="skipped" if cap <= 0 else None,
                   reason="open intraday positions against the owner's cap")
            de.put(d, "intraday_rebuy_after_stop", stopped, False, passed=not stopped,
                   state="skipped" if rebuy_ok else None,
                   reason="stopped out intraday today" if stopped else "not stopped out intraday today")
        if not cap_ok:
            return "intraday_position_cap"
        if stopped:
            return "intraday_rebuy_after_stop"
        return None

    @staticmethod
    def _owner_order_price_today(prices, ticker, pos, clock, today) -> tuple:
        """(price, basis) for the one-time order's eligibility, or (None, None):
        this check's own price (tradeable or not), else a mark stored on the
        IST day `today`. An older mark never decides (review of 16 Dec)."""
        from . import corporate_actions as _ca

        def _day(stamp):
            try:
                t = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                return None
            return _ca._ist_date(t).isoformat()
        px = pm.positive_price((prices or {}).get(ticker))
        if px is not None:
            if qe.executable(prices, ticker, clock):
                return px, "tradeable price"
            return px, f"this check's {qe.observation(prices, ticker, clock).get('source')} price"
        mark = pm.last_mark(pos)
        if mark and _day(mark.get("received_at")) == today:
            return pm.positive_price(mark.get("price")), "mark stored today"
        return None, None

    def _owner_order_sold_by_category(self, day) -> dict:
        rec = (getattr(self.portfolio, "owner_orders", None) or {}).get(OWNER_PROFIT_EXIT["id"]) or {}
        iso = day.isoformat() if hasattr(day, "isoformat") else str(day)
        out: dict = {}
        for x in rec.get("sold") or []:
            if str(x.get("at", ""))[:10] == iso:
                c = x.get("category") or MOMENTUM_MODE
                out[c] = out.get(c, 0) + 1
        return out

    def halt_book_counts(self, day) -> tuple:
        """(holdings, holdings by category) the daily loss halt reads: open now
        plus those the owner's one-time order sold on `day` - the scan's
        decision, its journal line and the /risk card all use this one count."""
        by = self._open_by_category()
        sold = self._owner_order_sold_by_category(day)
        for c, n in sold.items():
            by[c] = by.get(c, 0) + n
        return len(self.portfolio.positions) + sum(sold.values()), by

    def _owner_order_sold_on(self, day, category: Optional[str] = None) -> int:
        """Holdings the owner's one-time +5% order (16 Dec) sold on `day` (the
        loss tracker's day), in `category` or in all. The daily loss halt's
        limit is 10% of the book the day started with; the order's mass sale of
        winners would shrink that book mid-day and tighten the halt (review of
        16 Dec), so these sales are counted back as still part of it."""
        rec = (getattr(self.portfolio, "owner_orders", None) or {}).get(OWNER_PROFIT_EXIT["id"]) or {}
        iso = day.isoformat() if hasattr(day, "isoformat") else str(day)
        return sum(1 for x in (rec.get("sold") or [])
                   if str(x.get("at", ""))[:10] == iso
                   and (category is None or x.get("category") == category))

    def _halt_open_in_category(self, category: str, day) -> int:
        return self._open_in_category(category) + self._owner_order_sold_on(day, category)

    def _open_in_category(self, category: str,
                          positions: Optional[dict] = None) -> int:
        from . import category_budget as cb
        book = self.portfolio.positions if positions is None else positions
        return sum(1 for p in book.values()
                   if cb.category_of(p) == category)

    def _open_by_category(self) -> dict:
        from . import category_budget as cb
        out: dict = {}
        for p in self.portfolio.positions.values():
            c = cb.category_of(p)
            out[c] = out.get(c, 0) + 1
        return out

    def _journal_loss_halt(self, skipped: list, now: datetime) -> None:
        """One CONSECUTIVE_LOSS_HALT line per category per day when this
        pass refused picks on the loss halt, carrying the category and the
        per-category counts (owner order 2026-10-21)."""
        refused = [s for s in skipped
                   if s.get("reason") == "consecutive_loss_halt"]
        if not refused:
            return
        cfg = self.cfg
        scope = self._loss_halt_scope(cfg)
        by_cat: dict = {}
        for s in refused:
            by_cat.setdefault(s.get("category") or (getattr(cfg, "mode", "")
                                                    or MOMENTUM_MODE),
                              []).append(s["ticker"])
        today_iso = now.date().isoformat()
        # Today's lines already written, by category. Walk back through
        # TODAY's entries only (the journal is in time order): a fixed
        # last-60 window let a second line through on a busy day.
        written: set = set()
        for e in reversed(self.portfolio.decision_journal):
            ts = str(e.get("ts", ""))[:10]
            if ts and ts < today_iso:
                break
            if e.get("action") == "CONSECUTIVE_LOSS_HALT" and ts == today_iso:
                written.add(e.get("category"))
        from . import category_budget as cb
        for cat, names in by_cat.items():
            if cat in written:
                continue
            t = self.loss_tracker
            n_open = self._halt_open_in_category(cat, now.date())
            n_sold = self._owner_order_sold_on(now.date(), cat if scope == "category" else None)
            open_txt = (f"{n_open - n_sold} open + {n_sold} sold by your one-time order of 16 Dec"
                        if n_sold else f"{n_open} open")
            lim = (t.category_limit(cat, n_open) if scope == "category"
                   else t.limit())
            lost = t.losses_in(cat) if scope == "category" else t.losses_today
            label = cb.LABELS.get(cat, cat.replace("_", " "))
            uncat = t.uncategorised()
            # the pre-order record: today's losers carry no category, so the
            # whole-book rule held this category (risk_v2 halted())
            legacy = scope == "category" and lost < lim and uncat > 0
            if legacy:
                why = (f"{uncat} of today's {t.losses_today} losing strategy "
                       f"exit(s) were recorded before per-category counting "
                       f"began, so the whole-book limit of {t.limit()} stands "
                       f"for the rest of today; {len(names)} "
                       f"{label.lower()} pick(s) waited.")
            elif scope == "category":
                why = (f"{label} lost {lost} strategy exit(s) today, at or "
                       f"past its limit of {lim} (max(2, 10% of its {open_txt} "
                       f"+ {lost} lost)); {len(names)} {label.lower()} "
                       f"pick(s) waited. The other categories keep buying "
                       f"— owner order 2026-10-21 ('Halt only the category "
                       f"that lost').")
            else:
                why = (f"The book lost {lost} strategy exit(s) today, at or "
                       f"past the book-wide limit of {lim}; {len(names)} "
                       f"pick(s) waited (Loss halt scope = book).")
            self.portfolio.decision_journal.append({
                "ts": now.isoformat(), "action": "CONSECUTIVE_LOSS_HALT",
                "category": cat, "scope": scope,
                "losses": lost, "max_allowed": lim, "open_in_category": n_open - n_sold,
                "sold_by_owner_order": n_sold,
                "by_category": dict(t.by_category),
                "uncategorised": uncat,
                "refused": names[:20], "refused_count": len(names),
                "why": why,
            })

    def _say_market_state(self, regime) -> None:
        """Row D42: one journal line (and phone message) for a change of the market
        state. The stored state can flip and flip back when one feed fails for a pass,
        so the line compares with the last state that was SAID; the 5-minute pass, which
        may read half an hour old numbers, says nothing; and a reading without the VIX
        does not end a panic, the only state the VIX decides."""
        past = self.portfolio.regime_history
        said = next((h.get("new") for h in reversed(past) if h.get("said", True)), None)
        if not past or past[-1].get("new") != regime.regime or said == regime.regime \
                or (said == "panic" and regime.vix is None):
            return
        past[-1]["said"] = True
        if said:                                  # a first reading is not a change
            self.portfolio.decision_journal.append({
                "ts": datetime.utcnow().isoformat(), "action": "MARKET_STATE_CHANGE", "prev": said, "new": regime.regime,
                "why": f"{said.replace('_', ' ')} -> {regime.regime.replace('_', ' ')}. {regime.reasoning}"})

    def _journal_fetch_time_limit(self, cover: dict, side_pass: bool) -> None:
        """Row S30: one SCAN_FETCH_TIME_LIMIT line for a pass whose price
        fetch reached the 10-minute limit, naming the names it left out (the
        first 30, with the count). Written where the fetch happens, so a side
        pass reusing a kept panel does not repeat it."""
        n = int(cover.get("not_fetched_time") or 0)
        if n <= 0:
            return
        names = [str(t).replace(".NS", "") for t in (cover.get("time_limited") or [])][:30]
        more = n - len(names)
        mode = self.cfg.mode + (" (5-minute pass)" if side_pass else "")
        self.portfolio.decision_journal.append({
            "ts": datetime.utcnow().isoformat(), "action": "SCAN_FETCH_TIME_LIMIT",
            "mode": self.cfg.mode, "side_pass": bool(side_pass),
            "not_fetched": n, "names": names,
            "limit_s": SCAN_FETCH_LIMIT_S,
            "why": (f"{mode} scan: fetching prices that were not stored reached "
                    f"the {int(SCAN_FETCH_LIMIT_S // 60)}-minute limit, so {n} "
                    f"name(s) were left out of this pass: {', '.join(names)}"
                    + (f" and {more} more" if more > 0 else "")
                    + (". The 5-minute pass reuses this list for up to 30 minutes; the "
                       "first full fetch after that, or the morning top-up, fetches them; "
                       if side_pass else
                       ". The next pass or the morning top-up fetches them; ")
                    + "names that were already stored were scanned as usual."),
        })

    def _journal_once_a_day(self, action: str, now: datetime,
                            fields: dict, each: str = "") -> None:
        """Append `action` at most once per calendar day (`each` = once for every value of
        that field, e.g. one line a segment).

        The window is the last 60 entries, the same bound _ocean_journal_once
        uses. NOTE for future tests: a repeated same-day run against a
        persistent state dir will therefore SKIP the second append — count
        only your own test's appends, never a tail slice of the journal (the
        2026-08-24 fault class).
        """
        today_iso = now.date().isoformat()
        if any(e.get("action") == action
               and str(e.get("ts", "")).startswith(today_iso)
               and (not each or e.get(each) == fields.get(each))
               for e in self.portfolio.decision_journal[-60:]):
            return
        entry = {"ts": now.isoformat(), "action": action}
        entry.update(fields)
        self.portfolio.decision_journal.append(entry)

    def _ocean_picks(self, regime, history: dict, universe, now: datetime) -> List[dict]:
        """Ocean dip candidates behind the owner-approved crash guard
        (2026-08-26: "Approve as specced", max 8
        slots, four rails). Runs in PARALLEL with Everest in every regime
        — the market works both ways (owner's words); Ocean's own
        selection (30% under the 200DMA, weekly RSI < 25, climax volume,
        fundamentals survival) makes candidates rare outside sell-offs.

        The 2026-07-27 park is superseded by the approval. What replaced
        the missing guard, all evidence-traced (engines/ocean.py):
        R1 VIX knife (v4's measured VIX-crush is the only tested dip
        entry), R2 the damage cluster on the canonical store judged against
        the panel's own 90th percentile (2026-10-04; was the fixed 0.213,
        ON 84% of days on our list), R3 per-stock reclaim (no fresh 20d low, close above prior
        high), R4 the 12 VERIFIED danger tripwires as a veto. Every block
        journals its rail; unknowable = blocked, never assumed safe.
        """
        cfg = self.cfg
        if not getattr(cfg, "ocean_enabled", False):
            return []
        catalog = {}
        accepted = set()
        try:
            from .engines.ocean import (crash_guard_market, crash_guard_stock,
                                        scan as ocean_scan)
            # Cap: at most ocean_max_positions concurrent Ocean holdings.
            max_slots = int(getattr(cfg, "ocean_max_positions", 8) or 8)
            open_ocean = sum(1 for p in self.portfolio.positions.values()
                             if "ocean" in (getattr(p, "tags", None) or []))
            free = max_slots - open_ocean
            if free <= 0:
                for t in universe:
                    catalog[t] = de.new(t, cfg.mode, "ocean", now, history.get(t))
                    de.put(catalog[t], "ocean_slots", open_ocean, max_slots, passed=False)
                return []
            hist_map = {t: history[t] for t in universe if t in history}
            with de.capture({"ocean_catalog": catalog, "at": now}):
                candidates = ocean_scan(hist_map, cfg)
            for c in candidates:
                catalog.setdefault(c.ticker, de.new(c.ticker, cfg.mode, "ocean", now, hist_map.get(c.ticker)))
                de.put(catalog[c.ticker], "ocean_slots", open_ocean, max_slots, passed=True)
            if not candidates:
                return []
            # Rails 1+2 — market level, once per scan.
            vix = None
            try:
                vixd = fetch_daily(["^INDIAVIX"], period="1y").get("^INDIAVIX")
                if vixd is not None and not vixd.empty:
                    vix = vixd["Close"]
            except Exception:
                pass
            market_trace = de.new("market", cfg.mode, "ocean", now)
            with de.capture(market_trace):
                ok_mkt, why_mkt = crash_guard_market(vix, self.portfolio.damage_store)
            for c in candidates:
                catalog[c.ticker]["gates"].update(copy.deepcopy(market_trace["gates"]))
                de.put(catalog[c.ticker], "ocean_market", why_mkt, "ok", passed=ok_mkt)
            if not ok_mkt:
                self._ocean_journal_once(
                    now, "OCEAN_BLOCKED",
                    f"{len(candidates)} Ocean candidate(s) but the market "
                    f"rail said no: {why_mkt}. A dip engine must prove the "
                    "fall is exhausted — it never assumes.")
                return []
            picks: List[dict] = []
            blocked: list[str] = []
            from . import danger
            work = candidates[:free * 2]         # bounded work per scan
            # Row S41 (XR-057): the sector-contagion and index-overlay
            # tripwires the held book gets, from the same builder over the
            # scan's own history; a fire blocks the dip buy like any other
            # tripwire. Owner 21 Dec, "Buy and record why": when either check
            # cannot run (no verified peers, no exact index window, a builder
            # failure), the candidate is judged on the checks that did run and
            # the abstention is written into its buy reason and its record.
            # The review measured why blocking was not chosen: the sector
            # check could judge 0 of the 191 panel names live, and the index
            # check can never refuse a candidate the reclaim rail R3 passes.
            ext_map = None
            if danger.PANEL_FED:
                try:
                    ext_map = danger.externals_for([c.ticker for c in work], history, now)
                except Exception:               # noqa: BLE001
                    ext_map = None
            for c in work:
                df = hist_map.get(c.ticker)
                ext = (ext_map or {}).get(c.ticker) if danger.PANEL_FED else None
                # Review of S41: the candidate's record carries the panel
                # readings' own context and every tripwire's verdict, the way
                # the held book's danger record does, so an accepted pick whose
                # sector or index check abstained says so instead of reading
                # as a plain "passed".
                if ext is not None:
                    catalog[c.ticker]["external_context"] = de.clean(getattr(ext, "context", {}))
                try:
                    with de.capture(catalog[c.ticker]):
                        fired = danger.evaluate_stock(df, ext=ext)
                except Exception:
                    fired = ["danger_unverifiable"]
                with de.capture(catalog[c.ticker]):
                    ok_stk, why_stk = crash_guard_stock(df, fired)
                de.put(catalog[c.ticker], "ocean_stock", why_stk, "ok", passed=ok_stk)
                if not ok_stk:
                    blocked.append(f"{c.ticker}:{why_stk}")
                    continue
                accepted.add(c.ticker)
                not_run = []
                if danger.PANEL_FED:
                    for tid, what in (("T12W_0094", "sector check"), ("T12W_0095", "index check")):
                        g = (catalog[c.ticker].get("gates") or {}).get("danger:" + tid) or {}
                        if g.get("state") != "passed" and g.get("state") != "failed":
                            not_run.append(f"{what} not run ({g.get('reason') or 'no reading'})")
                picks.append({
                    "decision": catalog[c.ticker],
                    "ticker": c.ticker,
                    "score": 100 + c.pct_below_200dma,  # deepest first
                    "components": {},
                    "timing_pass": True,
                    "timing_diag": {"ocean": True},
                    "reasoning": (
                        f"OCEAN: {c.pct_below_200dma:.1f}% off 200DMA, "
                        f"weekly RSI {c.weekly_rsi:.1f}, "
                        f"climax vol {c.climax_volume_ratio:.1f}x; rails ok "
                        f"({why_mkt})"
                        + ("; " + "; ".join(not_run) if not_run else "")
                    ),
                    "last_close": c.price,
                    "ocean": True,
                })
                if len(picks) >= free:
                    break
            if blocked:
                self._ocean_journal_once(
                    now, "OCEAN_STOCK_BLOCKED",
                    "Ocean per-stock rails blocked: " + " · ".join(blocked))
            return picks
        except Exception:
            log.exception("ocean picks failed")
            return []   # Ocean is bonus; never block the Everest path
        finally:
            for ticker, trace in catalog.items():
                self._strategy_batch_decision(trace, "ocean")
                if ticker not in accepted:
                    failed, missing = de.refusals(trace)      # second review of S41
                    de.journal_decision(self.portfolio, trace, "blocked" if failed else "unavailable" if missing else "not_selected",
                        failed[0] if failed else missing[0] if missing else "Ocean selection or per-scan work limit")

    def apply_corporate_actions(self, today=None, actions_for=None, now=None,
                                quotes=None, asked=None, dividends_for=None) -> list:
        """OWNER ORDER 2026-10-21 ("Yes — adjust held positions on the
        ex-date"), the BLSE lesson: a 10 → 5 split on a held name halved
        the quote, nothing adjusted the position, the −5% stop fired and a
        −49% loss was booked on a −1% move. Runs at the start of the 09:20
        job, the 14:30 rotation, the boot catch-up and the in-session exit
        pass (web/scheduler, which also re-fetches the name's history), AND
        at the top of refresh() and scan() themselves — so no exit check,
        kill switch or rotation sale can read an adjusted quote against an
        unadjusted entry, whichever path woke the process.

        For every held name with a split / consolidation / bonus whose
        ex-date is after the buy, on or before today and within the last
        LOOKBACK_SESSIONS sessions (the app sleeps), not yet in
        pos.ca_applied: qty × ratio (whole shares; the fractional remainder
        is credited to cash at the adjusted entry, cost-neutral), entry ÷
        ratio, stop / target / peak ÷ ratio, custom_levels kept. On the
        ex-date itself this waits for 09:15 IST (before the open the quote is
        yesterday's unadjusted last trade). Journals
        CORPORATE_ACTION_APPLIED once per action. NO sale, ever. Rights
        issues are reported (CORPORATE_ACTION_UNAPPLIED, once a day per
        name) and left alone — their price effect needs the issue price. A
        crash in one name never stops the others or the job; the book is
        saved when anything changed. One application at a time (a lock), so
        two threads can never both double one position. Returns the applied
        journal bodies; the tickers also land in CA_REFETCH_DUE for the
        scheduler's history re-fetch.

        Row S20 (owner "OK", CA-01 / EXR-02): a split/bonus/consolidation whose
        ratio the price can tell apart from a real move (corporate_actions.
        decisive) is applied only when the price confirms it: an executable
        quote from this pass (`quotes`, the pass's own QuoteBatch) compared
        with the position's own last session mark from before the ex-date.
        Moved by the ratio -> applied, the confirming quote becomes the mark.
        Not moved -> held (CORPORATE_ACTION_UNCONFIRMED once a day), checked
        again every pass, and CORPORATE_ACTION_NOT_CARRIED_OUT once if it never
        moves in its 5-session window. No quote yet -> it waits (refresh and
        scan call this again with their quotes, before any exit reads them).
        A ratio the price cannot tell (small bonuses), or no mark from before
        the ex-date, is applied as before (the owner's S7 rule: the company's
        announced ratio is the authority). Every sale also refuses a price the
        check would read as "moved" while the action waits (_close).

        Row S7 part 2: a call that has not asked for a holding's price applies nothing to
        it that the price could contradict, a small bonus included (it can be a part of a
        larger action): it stays open until the pass that has asked."""
        from . import corporate_actions as _ca
        now = now or datetime.utcnow()
        now_ist = now + timedelta(hours=5, minutes=30)
        today = today or _ca._ist_date(now)
        if isinstance(today, datetime):
            today = today.date()
        today_iso = today.isoformat()
        applied, changed = [], False
        with _CA_LOCK:
            held = list(self.portfolio.positions.items())
            if not held:
                return []
            overruled: dict = {}                    # row S7: rows NSE has since replaced
            if actions_for is None:
                try:
                    batch = _ca.actions_for_many([t for t, _ in held], overruled)
                except Exception as e:              # noqa: BLE001
                    log.warning("corporate actions unreadable: %s", e)
                    return []
                lookup = lambda sym: batch.get(sym, [])  # noqa: E731
            else:
                lookup = actions_for
            sessions = None
            window = _ca.recent_sessions(today)
            acts_by_sym: dict = {}                  # row S27: the share actions, for dividends
            for ticker, pos in held:
                quote = self._ca_quote(quotes, ticker, now)
                try:
                    acts = lookup(_ca.bare(ticker))
                except Exception as e:              # noqa: BLE001
                    log.warning("corporate actions unreadable for %s", ticker)
                    acts = None
                acts_by_sym[_ca.bare(ticker)] = acts
                try:
                    # every pending action in its window; the 09:15 ex-date wait
                    # is kept wherever the price does not decide (row S20) ...
                    pending = _ca.pending_for_position(pos, acts or [], today)
                    timed = {_ca.ca_key(c) for c in
                             _ca.pending_for_position(pos, acts or [], today, now_ist=now_ist)}
                    # ... and every action still open past its window, from its own
                    # record: it is settled by the next pass that carries quotes
                    # (review of 15 Dec, round 2: the window end no longer applies
                    # or rules out anything from a call with no price)
                    seen_keys = {_ca.ca_key(c) for c in pending}
                    for key, rec in sorted((getattr(pos, "ca_pending", None) or {}).items()):
                        if (key not in seen_keys and isinstance(rec, dict)
                                and rec.get("state") in _ca.UNRESOLVED and rec.get("ex_date")
                                and rec.get("ratio") and key not in (pos.ca_applied or [])):
                            # NSE's row of that day as it stands now (row S7 part 2: the
                            # missing part can reach its list late), else the record's own
                            row = next((c for c in acts or [] if _ca.ca_key(c) == key and c.get("ratio")
                                        and str(c.get("kind") or "").split("+")[0] in _ca.APPLIED_KINDS), None)
                            pending.append(row or {"symbol": rec.get("symbol") or key.split("|")[0],
                                                   "ex_date": rec["ex_date"], "ratio": rec["ratio"],
                                                   "subject": rec.get("subject") or "",
                                                   "kind": rec.get("kind") or "split"})
                            timed.add(key)
                    if not pending and quote is not None and (now_ist.hour, now_ist.minute) >= _ca.OPEN_IST:
                        # row S7 part 2: no announcement on record - the ratio Upstox's
                        # own history shows, if this pass's price is on the new basis
                        found = _ca.action_from_history(pos, today_iso, quote["price"])
                        if found:
                            pending.append(found)
                            timed.add(_ca.ca_key(found))
                    if pending:
                        for ca in pending:
                            key = _ca.ca_key(ca)
                            # all share actions still to be applied, together: two of
                            # different days with no price between them (row S7 part 2). The
                            # same ratio twice is one action NSE has moved to another day
                            together = math.prod({float(c["ratio"]) for c in pending
                                                 if _ca.ca_key(c) not in (pos.ca_applied or [])})
                            if key in (pos.ca_applied or []):
                                continue            # belt and braces: never twice
                            closed = (getattr(pos, "ca_pending", None) or {}).get(key) or {}
                            if closed.get("covered") or (closed.get("beyond") and closed.get("state") == "expired"):
                                continue            # row S7 part 2: a part of one applied, or settled as a real fall
                            if quote is not None:   # row S7 part 2: only part of it on record
                                ca = _ca.whole_action(pos, ca, today_iso, quote["price"], together)
                            if self.portfolio.positions.get(ticker) is not pos:
                                break               # sold by another check meanwhile
                            if not _ca.leaves_whole_share(pos, ca):
                                # a qty-0 position would break every later pass;
                                # named for a hand settlement, once a day
                                self._journal_ca_unapplied(
                                    ticker, ca, now,
                                    f"{ca['subject']} would leave less than one whole share "
                                    f"({pos.qty} × {ca['ratio']:g}) — not applied; settle the "
                                    f"holding by hand (cash in lieu).")
                                continue
                            # this call priced THIS holding: it carries quotes and
                            # asked for this name (review of 15 Dec, round 2: a
                            # batch for other names is no evidence about this one)
                            priced = quotes is not None and (
                                ticker in quotes if asked is None else ticker in asked)
                            verdict, check = self._ca_price_check(
                                pos, ca, quote, today_iso, window, key in timed, now,
                                priced_pass=priced, rows=(acts or []) + overruled.get(_ca.bare(ticker), []),
                                together=together)
                            changed = changed or check.pop("_changed", False)
                            if verdict != "apply":
                                continue
                            line = self._ca_apply_one(ticker, pos, ca, check, now)
                            if line is None:
                                break               # sold under the book lock meanwhile
                            applied.append(line)
                            changed = True
                    if acts:
                        # a rights issue is named, never applied (issue price unknown)
                        entry_day = _ca._ist_date(pos.entry_date).isoformat()
                        for ca in acts:
                            if ca["kind"] != "rights":
                                continue
                            if not (entry_day < ca["ex_date"] <= today_iso):
                                continue
                            if sessions is None:
                                sessions = set(window)
                            if ca["ex_date"] not in sessions:
                                continue
                            self._journal_ca_unapplied(
                                ticker, ca, now,
                                "Rights issue on a held name — not applied: the price "
                                "effect depends on the issue price (DATA_NEEDED). Check "
                                "the position by hand.")
                    if quote is not None and self.portfolio.positions.get(ticker) is pos:
                        # row S21: a price on the new basis lifts the hold on an
                        # action applied on the company's ratio; a price still on
                        # the old basis is remembered, and two of them after the
                        # ex-date name the action as looking not carried out
                        with self.portfolio._lock:
                            proved = _ca.prove_new_basis(pos, quote["price"], today_iso, now.isoformat())
                            suspect = _ca.note_old_price(pos, quote["price"], today_iso, now.isoformat())
                        for key in proved:
                            rec = pos.ca_pending.get(key) or {}
                            changed = True
                            self.portfolio.decision_journal.append({
                                "ts": now.isoformat(), "action": "CORPORATE_ACTION_NEW_BASIS_SEEN",
                                "ticker": ticker, "key": key, "price": quote["price"],
                                "source": quote["source"], "received_at": quote["received_at"],
                                "ref_price": rec.get("ref_price"), "ref_day": rec.get("ref_day"),
                                "why": (f"{ticker}: {quote['price']:,.2f} is on the new basis of "
                                        f"{rec.get('subject') or key} (old price {rec.get('ref_price')} "
                                        f"on {rec.get('ref_day')}): prices are used again for its exits, "
                                        f"marks and checks (row S21).")})
                        for key in suspect:
                            rec = pos.ca_pending.get(key) or {}
                            changed = True
                            self.portfolio.decision_journal.append({
                                "ts": now.isoformat(), "action": "CORPORATE_ACTION_SUSPECT",
                                "ticker": ticker, "key": key, "held_prices": rec.get("held_prices"),
                                "ref_price": rec.get("ref_price"),
                                "why": (f"{ticker}: {rec.get('subject') or key} was applied on the company's "
                                        f"ratio, but the price keeps trading on the old basis "
                                        f"({', '.join(f'{x:,.2f}' for x in rec.get('held_prices') or [])} against "
                                        f"{rec.get('ref_price')} before the ex-date): the action looks not "
                                        f"carried out. Its exits stay held (the restated quantity at the old "
                                        f"price would be a false sale) - check the holding by hand (row S21).")})
                    if (quote is not None and self.portfolio.positions.get(ticker) is pos
                            and (now_ist.hour, now_ist.minute) >= _ca.OPEN_IST
                            and _ca.price_conflict(pos, quote["price"], today_iso) is None):
                        # after judging: today's mark never becomes its own
                        # reference. Only an in-session price (before the open
                        # the last price is yesterday's) on the holding's own
                        # basis (review of 15 Dec: a new-basis mark beside an
                        # open action poisoned its reference)
                        _ca.record_session_mark(pos, today_iso, quote["price"])
                except Exception as e:              # noqa: BLE001
                    log.exception("corporate action apply failed for %s: %s", ticker, e)
            # Row S27 part 1: cash dividends on held names (credited, levels lowered)
            try:
                div_lines = self._apply_dividends(today, window, now, now_ist, dividends_for,
                                                  share_acts=acts_by_sym)
            except Exception as e:                  # noqa: BLE001
                log.exception("dividend step failed: %s", e)
                div_lines = []
            if div_lines:
                # not added to `applied`: that list drives the history re-fetch
                # of a split name, which a dividend does not need
                changed = True
            if applied or changed:
                try:
                    self.portfolio.save()
                except Exception:                   # noqa: BLE001
                    log.exception("save after corporate actions failed")
        return applied

    def _apply_dividends(self, today, window, now, now_ist, dividends_for=None,
                         share_acts=None) -> list:
        """Row S27 part 1 (EXR-12, owner "OK"): a cash dividend on a held name.
        On its ex-date the price drops by about the dividend; the app neither
        credited the cash nor moved the levels, so the drop read as a loss and
        a large special dividend could fire the stop (a STOP_LOSS on a holding
        whose owner lost nothing).

        For every held name whose dividend ex-date is after the buy, on or
        before today and inside the last LOOKBACK_SESSIONS sessions, not yet in
        pos.dividends_applied: the cash (rupees per share x the shares held
        before the ex-date) is credited, and the stop, target, trail peak and
        the last mark from before the ex-date are lowered by the rupees per
        share. The buy price is unchanged (it is the cost). On the ex-date
        itself this waits for 09:15 IST, as a split does. NO sale, ever.

        Review 16 Dec: kept in pos.dividends_applied, never in ca_applied (the
        split machinery reads every ca_applied key as a share action); a split
        or bonus on the SAME ex-date is settled first and the dividend is paid
        on the old shares (cash = amount x qty / ratio, levels lowered by
        amount / ratio) - while that share action still waits, so does the
        dividend; the same amount credited within 10 days under another
        ex-date (a revised date) is not credited again. Journals
        DIVIDEND_CREDITED once per dividend (DIVIDEND_NOT_CREDITED_TWICE for a
        revised date). Never raises for one name; returns the journal bodies."""
        from datetime import timezone
        from . import corporate_actions as _ca
        held = list(self.portfolio.positions.items())
        if not held:
            return []
        lookup = dividends_for or _ca.dividends_for_many
        try:
            batch = lookup([t for t, _ in held]) or {}
        except Exception as e:                      # noqa: BLE001
            log.warning("dividends unreadable: %s", e)
            return []
        share_acts = share_acts or {}
        today_iso = today.isoformat()
        sessions = set(window)
        after_open = (now_ist.hour, now_ist.minute) >= _ca.OPEN_IST
        lines = []
        for ticker, pos in held:
            try:
                sym = _ca.bare(ticker)
                entry_day = _ca._ist_date(pos.entry_date).isoformat()
                for div in batch.get(sym, []) or []:
                    ex = div.get("ex_date") or ""
                    # row S7 part 2: a split of that day or before whose ratio does not explain
                    # the price can stay open longer than five sessions: the dividend waits
                    # for it, and is paid on the day it is settled
                    kept_open = [r for r in (getattr(pos, "ca_pending", None) or {}).values()
                                 if isinstance(r, dict) and r.get("beyond_since") and str(r.get("ex_date")) <= ex]
                    if any(r.get("state") in _ca.UNRESOLVED for r in kept_open):
                        continue
                    if not (entry_day < ex <= today_iso) or (ex not in sessions and not any(
                            today_iso in (r.get("applied_day"), str(r.get("closed_at"))[:10]) for r in kept_open)):
                        continue
                    if ex == today_iso and not after_open:
                        continue                    # the open moves the price, not before
                    key = _ca.dividend_key(div)
                    done = [d for d in (getattr(pos, "dividends_applied", None) or [])
                            if isinstance(d, dict)]
                    if any(d.get("key") == key for d in done):
                        continue
                    amt = float(div.get("amount") or 0.0)
                    if not (math.isfinite(amt) and amt > 0):
                        continue
                    # a revised ex-date: the same amount already credited close by
                    twin = None
                    for d in done:
                        try:
                            gap = abs((datetime.fromisoformat(str(d.get("ex_date"))) -
                                       datetime.fromisoformat(ex)).days)
                        except (TypeError, ValueError):
                            continue
                        if (gap <= 10 and abs(float(d.get("amount") or 0) - amt) < 1e-6
                                and str(d.get("kind") or "") == _ca._div_kind(div.get("subject", ""))):
                            twin = d             # second review: an interim and a final are two dividends
                            break
                    # a split / bonus on the same ex-date: settled first
                    ratio, wait = 1.0, False
                    whole = _ca.covered_by_history(pos, ex)     # row S7 part 2: read from Upstox, all of the day's actions in one
                    if whole:
                        ratio = float(whole["ratio"])
                    for ca in [] if whole else share_acts.get(sym) or []:
                        earlier = entry_day < str(ca.get("ex_date")) < ex and ca["ex_date"] in sessions
                        if not ca.get("ratio") or not (earlier or ca.get("ex_date") == ex):
                            continue
                        if not all(k in _ca.APPLIED_KINDS for k in str(ca.get("kind") or "").split("+")):
                            continue
                        ck = _ca.ca_key(ca)
                        if ck in (pos.ca_applied or []):
                            ratio *= 1.0 if earlier else float(ca["ratio"])
                        else:
                            rec = (getattr(pos, "ca_pending", None) or {}).get(ck) or {}
                            if not rec or rec.get("state") in _ca.UNRESOLVED:
                                wait = True
                    if wait:
                        continue                    # the share action decides the basis first
                    with self.portfolio._lock:
                        if self.portfolio.positions.get(ticker) is not pos:
                            break                   # sold meanwhile
                        if twin is not None:
                            pos.dividends_applied = done + [{"key": key, "ex_date": ex, "amount": amt,
                                                             "credited": 0.0,
                                                             "kind": _ca._div_kind(div.get("subject", "")),
                                                             "same_as": twin.get("key")}]
                            body = {"ts": now.isoformat(), "action": "DIVIDEND_NOT_CREDITED_TWICE",
                                    "ticker": ticker, "key": key, "same_as": twin.get("key"),
                                    "why": (f"{ticker}: {div.get('subject', 'dividend')} (ex-date {ex}) "
                                            f"has the amount already credited for {twin.get('ex_date')} "
                                            "- read as the same dividend under a revised date; not "
                                            "credited again (row S27).")}
                            self.portfolio.decision_journal.append(body)
                            continue
                        before = de.protection(pos)
                        old_qty = int(pos.qty) / ratio
                        level = amt / ratio
                        cash = round(amt * old_qty, 2)
                        self.portfolio.cash += cash
                        if (pos.stop_price or 0) > 0:
                            pos.stop_price = round(max(0.01, pos.stop_price - level), 2)
                        if (pos.target_price or 0) > 0:
                            pos.target_price = round(max(0.01, pos.target_price - level), 2)
                        if (pos.peak_price or 0) > 0:
                            pos.peak_price = round(max(0.01, pos.peak_price - level), 2)
                        mark = dict(getattr(pos, "last_mark", None) or {})
                        pre_ex = False                   # second review: read the receipt in IST
                        if mark.get("asof"):
                            pre_ex = str(mark["asof"])[:10] < ex
                        elif mark.get("received_at"):
                            try:
                                got = datetime.fromisoformat(str(mark["received_at"]).replace("Z", "+00:00"))
                                got_ist = (got.replace(tzinfo=None) if got.tzinfo is None else
                                           got.astimezone(timezone.utc).replace(tzinfo=None)) + timedelta(hours=5, minutes=30)
                                pre_ex = (got_ist.date().isoformat() < ex or
                                          (got_ist.date().isoformat() == ex and
                                           (got_ist.hour, got_ist.minute) < _ca.OPEN_IST))
                            except (TypeError, ValueError):
                                pre_ex = False
                        if mark.get("price") and pre_ex:
                            mark["price"] = round(max(0.01, float(mark["price"]) - level), 4)
                            mark["dividend_adjusted"] = key
                            pos.last_mark = mark
                        pos.dividends_applied = done + [{"key": key, "ex_date": ex, "amount": amt,
                                                         "credited": cash, "ratio": ratio,
                                                         "kind": _ca._div_kind(div.get("subject", "")),
                                                         "at": now.isoformat()}]
                    de.amendment(pos, before, "DIVIDEND_EX_DATE", now, portfolio=self.portfolio,
                                 details={"key": key, "amount_per_share": amt, "credited": cash,
                                          "same_day_share_ratio": ratio})
                    body = {
                        "ts": now.isoformat(), "action": "DIVIDEND_CREDITED", "ticker": ticker,
                        "key": key, "ex_date": ex, "amount_per_share": amt,
                        "shares_paid": round(old_qty, 4), "credited": cash, "subject": div.get("subject", ""),
                        "same_day_share_ratio": ratio,
                        "stop": [before.get("stop"), pos.stop_price],
                        "target": [before.get("target"), pos.target_price],
                        "why": (f"{ticker}: {div.get('subject', 'dividend')} (ex-date {ex}) - "
                                f"Rs {amt:,.2f} a share x {old_qty:,.0f} = Rs {cash:,.2f} credited to "
                                f"cash; stop, target and trail lowered by Rs {level:,.2f} so the "
                                "ex-dividend drop is not read as a loss. Nothing was sold (row S27)."),
                    }
                    self.portfolio.decision_journal.append(body)
                    lines.append(body)
            except Exception as e:                  # noqa: BLE001
                log.exception("dividend apply failed for %s: %s", ticker, e)
        return lines

    @staticmethod
    def _ca_quote(quotes, ticker, now):
        """Row S20: this pass's executable quote for a name, with its receipt
        time, or None. Only a QuoteBatch carries the evidence that makes a price
        executable (live Upstox, or a completed 1-minute candle); a plain price
        or a Yahoo close never decides a corporate action."""
        if not isinstance(quotes, qe.QuoteBatch) or ticker not in quotes:
            return None
        price = pm.positive_price(quotes.get(ticker))
        if price is None or not qe.executable(quotes, ticker, now):
            return None
        ev = (getattr(quotes, "evidence", None) or {}).get(ticker) or {}
        return {"price": price, "received_at": ev.get("received_at") or now.isoformat(),
                "source": ev.get("source", "")}

    def _ca_price_check(self, pos, ca, quote, today_iso, window, open_ok, now,
                        priced_pass=False, rows=(), together=0.0):
        """Row S20: ('apply' | 'wait' | 'hold', check record) for one pending
        action. `open_ok` = the 09:15 ex-date wait has passed (it governs every
        apply the price does not decide, and a 'not moved' reading: before the
        open the last price is yesterday's). `priced_pass` = this call carries
        the pass's own quotes: only such a call settles an action at or past
        the end of its 5-session window. `rows` = the stored rows for the name
        (an action the previous build applied is known from them).

        States (corporate_actions.UNRESOLVED while open): waiting (no evidence
        yet), unconfirmed (two different prices traded on the old basis after
        the ex-date), duplicate (a same-ratio action applied a few sessions
        apart: most likely the same action under a revised ex-date). The price
        decides at every pass, however long ago the reference was (review of
        15 Dec, round 2). Once the price has spoken (unconfirmed) or the row
        looks like a duplicate, only a price on the new basis may apply it -
        never the company-ratio fallback."""
        from . import corporate_actions as _ca
        key, ratio = _ca.ca_key(ca), float(ca["ratio"])
        pend = dict(getattr(pos, "ca_pending", None) or {})
        rec = dict(pend.get(key) or {})
        state = rec.get("state")
        base = {"ratio": ratio, "ex_date": ca["ex_date"], "subject": ca["subject"],
                "kind": ca.get("kind", ""), "symbol": ca.get("symbol", key.split("|")[0]), "beyond": False}
        ref = _ca.reference_mark(pos, ca, today_iso)
        # its 5th session or later: the end of its window has come (and
        # 'late' once the window is behind it)
        past_end = bool(window) and ca["ex_date"] <= window[-1]
        late = {"late": True} if window and ca["ex_date"] < window[-1] else {}

        def store(**fields):
            # one new record, published once under the book lock: a save may be
            # reading the old one (review of 15 Dec: never changed in place)
            new_rec = {**rec, **base, **fields}
            with self.portfolio._lock:
                p2 = dict(getattr(pos, "ca_pending", None) or {})
                p2[key] = new_rec
                pos.ca_pending = p2
            return True

        def journal(action, why, **extra):
            self.portfolio.decision_journal.append({
                "ts": now.isoformat(), "action": action, "ticker": pos.ticker, "key": key,
                "subject": ca["subject"], "ex_date": ca["ex_date"], "ratio": ratio, **extra,
                "why": why})

        # the same ratio applied to this holding a few sessions apart: a second
        # row is most likely the same action under a revised ex-date (EXR-02).
        # Bounded (review of 15 Dec): farther apart it is a second real action.
        # The previous build's applies are known only from pos.ca_applied and
        # the stored rows (review of 15 Dec, round 2).
        def _near(other_ex):
            lo, hi = sorted((str(other_ex), ca["ex_date"]))
            return _ca.sessions_between(lo, hi) <= _ca.DUPLICATE_SESSIONS
        same = {}
        for k2, r2 in pend.items():
            if (k2 != key and isinstance(r2, dict) and r2.get("state") == "applied"
                    and r2.get("ratio") is not None):
                same[k2] = (float(r2["ratio"]), r2.get("ex_date", ""))
        for row in rows or ():
            k2 = _ca.ca_key(row) if row.get("symbol") and row.get("ex_date") else None
            if k2 and k2 != key and k2 in (pos.ca_applied or []) and k2 not in same and row.get("ratio"):
                same[k2] = (float(row["ratio"]), row["ex_date"])
        dup = sorted(k2 for k2, (r2, ex2) in same.items()
                     if abs(r2 - ratio) < 1e-9 and _near(ex2))

        def hold_duplicate(**info):
            fields = {"state": "duplicate", "duplicate_of": dup or rec.get("duplicate_of") or [],
                      "first_unconfirmed": rec.get("first_unconfirmed") or now.isoformat()}
            if info:
                fields["last"] = info
            if rec.get("journaled_day") != today_iso:
                fields["journaled_day"] = today_iso
                journal("CORPORATE_ACTION_UNCONFIRMED",
                        f"{pos.ticker}: {ca['subject']} ex {ca['ex_date']} (ratio {ratio:g}) is NOT "
                        f"applied: the same ratio was already applied for "
                        f"{', '.join(fields['duplicate_of'])} - most likely the same action under a "
                        f"revised ex-date. Only a price that moves by the ratio again applies it "
                        f"(row S20).", duplicate_of=fields["duplicate_of"])
            store(**fields)
            return "hold", {"_changed": True}

        def close(how, **info):
            # the end of its window, settled from a pass that carries quotes
            judged = how == "expired"
            store(state=how, closed_at=now.isoformat(), **({"last": info} if info else {}))
            if judged:
                said = ("two sessions on, Upstox has divided no past price of this stock: not carried out, never "
                        "applied, and its price is used again (row S7)" if base["beyond"] else
                        "the price kept trading on the old basis through its 5 sessions: not carried out, never "
                        "applied (row S20)")
                journal("CORPORATE_ACTION_NOT_CARRIED_OUT",
                        f"{pos.ticker}: {ca['subject']} ex {ca['ex_date']} - {said}.", last=info or rec.get("last"))
            else:
                journal("CORPORATE_ACTION_DUPLICATE_CLOSED",
                        f"{pos.ticker}: {ca['subject']} ex {ca['ex_date']} - the same ratio was "
                        f"already applied for {', '.join(rec.get('duplicate_of') or dup)}: taken as the "
                        f"same action under a revised ex-date, never applied (row S20).",
                        duplicate_of=rec.get("duplicate_of") or dup)
            return "hold", {"_changed": True}

        def fallback(status, **info):
            if not open_ok:
                return "wait", {}
            if status == "not_decisive" and not priced_pass:
                # until then no price of this holding is used (price_conflict)
                return "wait", ({} if state in _ca.UNRESOLVED else
                                {"_changed": store(state="waiting", since=now.isoformat(), price_not_asked=True)})
            if state == "unconfirmed" or (rec.get("beyond") and quote is None):
                # the price already read 'not moved' (or moved by much more than the
                # ratio, row S7 part 2): the company ratio does not overrule it
                # (review of 15 Dec); only a price that moves by the ratio does
                return "wait", {}
            if dup or state == "duplicate":
                return hold_duplicate(**info)
            return "apply", {"status": status, **info}

        info = ({"ref_price": ref[1], "ref_day": ref[0],
                 "sessions": _ca.sessions_between(ref[0], today_iso)} if ref else {})
        base["price_not_asked"] = False if priced_pass else bool(rec.get("price_not_asked"))
        q = quote["price"] if quote is not None and ref is not None and not _ca.no_trade_since(quote["price"], ref[1]) else None
        shown = _ca.reading_of(pos, today_iso)
        # held for ten sessions at most (ten lists of NSE, ten readings of Upstox): after
        # that the announced ratio is used, as before
        since = str(rec.get("beyond_since") or today_iso) if rec.get("beyond") else today_iso
        over = _ca.sessions_between(since, today_iso) >= _ca.HOLD_SESSIONS
        if (q is not None and not over and not (shown and _ca.same_ratio(shown, ratio)) and not _ca.near_new_basis(together, ref[1], q)
                and (_ca.beyond(ratio, ref[1], q) or (_ca.decisive(ratio) and _ca.basis_verdict(ratio, ref[1], q) == "moved"
                                                       and not _ca.near_new_basis(ratio, ref[1], q)))):
            # row S7 part 2: moved, but not to where the announced ratio puts it (a split
            # and a bonus on one day with one of them on record, or a wrong ratio).
            # Restating by it would sell at a fraction of the value: its prices stay
            # unused until NSE's list, or Upstox's history (read every morning), gives
            # the ratio that fits
            if not open_ok:
                return "wait", {}
            info.update(quote=q, quote_source=quote["source"], quote_at=quote["received_at"], x=round(q / ref[1], 6))
            if shown == 1 and _ca.sessions_between(ca["ex_date"], today_iso) >= 2:
                # two sessions on Upstox has divided nothing: no split, a real fall
                base["beyond"] = True
                return close("expired", **info)
            fields = {"state": state if state in _ca.UNRESOLVED else "waiting", "beyond": True, "beyond_since": since, "last": info,
                      "since": rec.get("since") or now.isoformat()}
            if rec.get("journaled_day") != today_iso:
                fields["journaled_day"] = today_iso
                journal("CORPORATE_ACTION_UNCONFIRMED",
                        f"{pos.ticker}: {ca['subject']} ex {ca['ex_date']} (ratio {ratio:g}) is NOT applied: the "
                        f"price went from {ref[1]:,.2f} ({ref[0]}) to {q:,.2f}, which the announced ratio does not "
                        f"explain. Its prices are not used and nothing is sold until NSE's list or "
                        f"Upstox's price history (read at 08:57) gives the ratio that fits, for ten "
                        f"sessions at most; then the announced ratio is used (row S7).", **info)
            store(**fields)
            return "hold", {"_changed": True}
        if not _ca.decisive(ratio):
            return fallback("not_decisive", **info)
        if ref is None:
            return fallback("no_reference")
        ref_day, ref_px = ref
        if quote is not None and _ca.no_trade_since(quote["price"], ref_px):
            # the last price has not changed since the reference: no trade since
            # (halted, or before the first trade) - no evidence either way
            quote = None
        if quote is None:
            if not open_ok:
                return "wait", {}
            if priced_pass and past_end:
                # the end of its window and this pass's own quotes gave no
                # evidence: settled now
                if state == "unconfirmed":
                    return close("expired", **info)
                if state == "duplicate":
                    return close("duplicate_closed", **info)
                return fallback("window_end_unpriced", **info, **late)
            if state not in _ca.UNRESOLVED:
                return "wait", {"_changed": store(state="waiting", since=now.isoformat(), **info)}
            return "wait", {}
        verdict = _ca.basis_verdict(ratio, ref_px, quote["price"])
        info.update(quote=quote["price"], quote_source=quote["source"],
                    quote_at=quote["received_at"], x=round(quote["price"] / ref_px, 6))
        if verdict == "moved":
            out = {"status": "confirmed", **info,
                   "quote_mark": {"price": quote["price"], "received_at": quote["received_at"]}}
            out.update(late)
            return "apply", out
        if not open_ok:
            # before the open the last price is yesterday's trade: not a
            # verdict (review of 15 Dec: it wrote a false 'not applied' line)
            return "wait", {}
        if dup or state == "duplicate":
            if priced_pass and past_end:
                return close("duplicate_closed", **info)
            return hold_duplicate(**info)
        # 'not moved' needs evidence of trading on the old basis: two different
        # prices after the ex-date (review of 15 Dec, round 2: one first
        # reading can be the official close or a halted name's last trade)
        seen = [round(float(x), 2) for x in (rec.get("seen_old") or [])]
        px = round(float(quote["price"]), 2)
        traded = state == "unconfirmed" or (bool(seen) and px not in seen)
        if not traded:
            if priced_pass and past_end:
                return fallback("window_end_unpriced", **info, **late)
            return "hold", {"_changed": store(state="waiting", since=rec.get("since") or now.isoformat(),
                                              seen_old=(seen + [px])[-5:], last=info)}
        if priced_pass and past_end:
            return close("expired", **info)
        first = state != "unconfirmed"
        fields = {"state": "unconfirmed", "last": info, "checks": int(rec.get("checks", 0)) + 1,
                  "seen_old": (seen + ([px] if px not in seen else []))[-5:],
                  "first_unconfirmed": rec.get("first_unconfirmed") or now.isoformat()}
        if rec.get("journaled_day") != today_iso:
            fields["journaled_day"] = today_iso
            journal("CORPORATE_ACTION_UNCONFIRMED",
                    f"{pos.ticker}: {ca['subject']} ex {ca['ex_date']} (ratio {ratio:g}) is NOT applied "
                    f"yet: the price {quote['price']:,.2f} is trading on the old basis (last price on it: "
                    f"{ref_px:,.2f} on {ref_day}); carried out, it would be near {ref_px / ratio:,.2f}. "
                    f"Checked again at every pass{' (first check)' if first else ''}; nothing sold for "
                    f"it (row S20).", **info)
        store(**fields)
        return "hold", {"_changed": True}

    def _ca_apply_one(self, ticker, pos, ca, check, now) -> dict:
        """Restate one holding for one action (the existing adjuster step), with
        the price check's record on the journal line."""
        from . import corporate_actions as _ca
        before = de.protection(pos)
        with self.portfolio._lock:
            if self.portfolio.positions.get(ticker) is not pos:
                # sold (owner Sell, S12) between the price check and this lock:
                # nothing to restate, no cash, no journal line (review of 15 Dec)
                return None
            qm = check.pop("quote_mark", None)
            ref_price, ref_day = check.get("ref_price"), check.get("ref_day")
            mark_before = dict(getattr(pos, "last_mark", None) or {})
            # row S22: the holding's own prices from before the restatement
            # (it divides them) - same-day evidence of which basis each stored
            # day is on
            old_marks = {str(d): float(v) for d, v in (getattr(pos, "session_marks", None) or {}).items()
                         if _ca._f(v)}
            if check.get("status") in _ca.UNPRICED_CHECKS:
                # row S21: the freshest price certainly on the old basis - the
                # session mark the check used, or the holding's last mark when
                # it is certainly on the old basis and traded later (read
                # BEFORE the restatement moves it)
                ob = _ca.old_basis_mark(pos, ca["ex_date"])
                if ob is not None and (not ref_day or ob[0] > str(ref_day)):
                    ref_day, ref_price = ob
            body = _ca.apply_to_position(pos, ca, **({"quote_mark": qm} if qm else {}))
            if (not qm and not getattr(pos, "last_mark", None) and ref_price
                    and float(mark_before.get("price") or 0) > 0):
                # row S21 (review of 15 Dec): a mark the restatement dropped (seen
                # after the pre-open began) is kept on the holding's new basis -
                # divided when it is on the old one, as it is when it already
                # shows the action - so the book never loses its mark
                mp = float(mark_before["price"])
                on_new = _ca.basis_verdict(float(ca["ratio"]), ref_price, mp) == "moved"
                pos.last_mark = {**mark_before, "price": mp if on_new else mp / float(ca["ratio"]),
                                 "corporate_actions": list(mark_before.get("corporate_actions") or [])
                                 + [_ca.ca_key(ca)]}
            # every applied action is recorded: the duplicate check and the
            # booking guard read it (row S20)
            rec = (getattr(pos, "ca_pending", None) or {}).get(_ca.ca_key(ca))
            pend = dict(getattr(pos, "ca_pending", None) or {})
            pend[_ca.ca_key(ca)] = {**(rec or {}), "ratio": float(ca["ratio"]),
                                     "ex_date": ca["ex_date"], "subject": ca["subject"],
                                     "kind": ca.get("kind", ""),
                                     "state": "applied", "beyond": False, "check": check.get("status"),
                                     "applied_day": _ca._ist_date(now).isoformat(),
                                     "ref_price": ref_price, "ref_day": ref_day,
                                     "old_marks": old_marks}
            if ca.get("source") == "upstox_history":
                # row S7 part 2: this ratio holds every share action since the old price; a
                # row NSE sends later for one of those days is a part of it, never a second one
                pend[_ca.ca_key(ca)]["source"] = "upstox_history"
                for d in _ca.recent_sessions(_ca._ist_date(now), _ca.DUPLICATE_SESSIONS):
                    k2 = f"{_ca.bare(ticker)}|{d}"
                    if d > str(ref_day) and k2 not in pend and k2 not in pos.ca_applied:
                        pend[k2] = {"state": "duplicate_closed", "ratio": float(ca["ratio"]), "ex_date": d,
                                    "subject": ca["subject"], "duplicate_of": [_ca.ca_key(ca)], "covered": True}
            pos.ca_pending = pend
            # the position IS restated and stamped now: the cash credit and the
            # journal line below must follow whatever the evidence record does
            # (a raise here used to lose both, and with the journal line the
            # history re-fetch)
            try:
                de.amendment(pos, before, "CORPORATE_ACTION", now, portfolio=self.portfolio, details=body)
            except Exception:                       # noqa: BLE001
                log.exception("corporate-action evidence not recorded for %s", ticker)
            self.portfolio.cash += float(body["cash_credit"])
        check_text = {
            "confirmed": (f" The price confirmed it: {check.get('quote', 0):,.2f} against "
                          f"{check.get('ref_price', 0):,.2f} on {check.get('ref_day')}, the last "
                          f"price on the old basis (row S20)."),
            "not_decisive": (" A ratio this small cannot be told from a normal move by the price: "
                             "applied on the company's announced ratio (row S20)."),
            "no_reference": (" No price from before the ex-date to check it against: applied on "
                             "the company's announced ratio (row S20)."),
            "window_end_unpriced": (" No price showed it traded on either basis in its 5-session "
                                    "window: applied on the company's announced ratio (row S20)."),
        }.get(check.get("status"), "")
        if check.get("late"):
            check_text += " Applied after its 5-session window ended."
        line = {"ts": now.isoformat(), "action": "CORPORATE_ACTION_APPLIED",
                **body, "price_check": {k: v for k, v in check.items() if not k.startswith("_")},
                "why": (f"{ticker}: {ca['subject']} ex {ca['ex_date']} "
                        f"(ratio {ca['ratio']:g}) — qty "
                        f"{body['before']['qty']} → {body['after']['qty']}, "
                        f"entry {body['before']['entry_price']:.2f} → "
                        f"{body['after']['entry_price']:.2f}, stop/target/"
                        f"peak ÷ {ca['ratio']:g}"
                        + (", and the valuation target's own anchor ÷ "
                           f"{ca['ratio']:g}" if body.get("val_target_restated")
                           else "")
                        + ". Nothing sold; the exit pass "
                        f"now compares like with like (owner order 2026-10-21)." + check_text),
                "cash_after": round(self.portfolio.cash, 2)}
        self.portfolio.decision_journal.append(line)
        CA_REFETCH_DUE.add(ticker)
        return line

    def _journal_ca_unapplied(self, ticker: str, ca: dict, now, why: str) -> None:
        """CORPORATE_ACTION_UNAPPLIED, at most once a day per name."""
        today_iso = now.date().isoformat()
        if any(e.get("action") == "CORPORATE_ACTION_UNAPPLIED"
               and e.get("ticker") == ticker
               and str(e.get("ts", "")).startswith(today_iso)
               for e in self.portfolio.decision_journal[-200:]):
            return
        self.portfolio.decision_journal.append({
            "ts": now.isoformat(), "action": "CORPORATE_ACTION_UNAPPLIED",
            "ticker": ticker, "subject": ca["subject"], "ex_date": ca["ex_date"],
            "why": why,
        })

    def _absorb_corporate_actions(self, where: str, quotes=None, asked=None) -> dict:
        """The ex-date adjuster as the first step of refresh() / scan() - and,
        row S20, again right after the pass's own quote fetch with those
        quotes, so an action they confirm is applied before any exit, mark or
        kill switch reads them; then any price still on the other basis than
        its holding is taken out of the pass (_drop_ca_conflicts). Never
        raises — a fault here must not cost the exit pass."""
        try:
            self.apply_corporate_actions(quotes=quotes, asked=asked)
        except Exception:                           # noqa: BLE001
            log.exception("corporate-action adjuster failed before %s", where)
        if quotes is not None:
            try:
                return self._drop_ca_conflicts(quotes, datetime.utcnow(), where)
            except Exception:                       # noqa: BLE001
                log.exception("corporate-action price filter failed in %s", where)
        return {}

    def _drop_ca_conflicts(self, quotes, now, where: str = "") -> dict:
        """Row S20 (review of 15 Dec): a price on the other basis than its
        holding - the action still open while the price shows it, or an old
        price on the day the price confirmed it - is taken out of this pass's
        quotes in place (price and evidence), so no exit check, stop sweep,
        trail peak, danger tighten, mark, kill switch or drawdown point reads
        it. The holding is treated as unquoted this pass (the exit waits, the
        last mark stands). CORPORATE_ACTION_PRICE_HELD once a day per name."""
        from . import corporate_actions as _ca
        dropped = {}
        if not quotes:
            return dropped
        today = _ca._ist_date(now).isoformat()
        due = self._ca_due_not_applied(list(quotes.keys()), today)
        for ticker in list(quotes.keys()):
            pos = self.portfolio.positions.get(ticker)
            if pos is None:
                continue
            px = pm.positive_price(quotes.get(ticker))
            if px is None:
                continue
            if ticker in due:
                why = "due_at_open"
            else:
                why = _ca.price_conflict(pos, px, today)
            if not why:
                continue
            quotes.pop(ticker, None)
            ev = getattr(quotes, "evidence", None)
            if isinstance(ev, dict):
                ev.pop(ticker, None)
            dropped[ticker] = why
            # once a day per name AND reason (S23 review): a pre-open
            # due_at_open line must not hide a different hold later that day
            if not any(e.get("action") == "CORPORATE_ACTION_PRICE_HELD" and e.get("ticker") == ticker
                       and e.get("reason") == why
                       and str(e.get("ts", "")).startswith(now.date().isoformat())
                       for e in self.portfolio.decision_journal[-300:]):
                self.portfolio.decision_journal.append({
                    "ts": now.isoformat(), "action": "CORPORATE_ACTION_PRICE_HELD",
                    "ticker": ticker, "price": px, "reason": why, "where": where,
                    "why": ((f"{ticker}: the price {px:,.2f} already shows a split/bonus the app has "
                             f"not applied yet - it is not used for any exit, mark or check until the "
                             f"price check settles the action (row S20).") if why == "pending" else
                            (f"{ticker}: the price {px:,.2f} is still on the old share basis of the "
                             f"split/bonus applied on the company's ratio (no trade on the new basis seen "
                             f"yet) - not used for any exit, mark or check until one is (row S21).")
                            if why == "unproven" else
                            ((f"{ticker}: today is its split/bonus ex-date and the app applies it at the "
                              f"open - until then the price {px:,.2f} may already be on the new share "
                              f"basis while the holding is not, so it is not used for any exit, mark, "
                              f"kill switch or equity point (row S23).")
                             if self._market_state(now) == "pre_open" else
                             (f"{ticker}: today is its split/bonus ex-date and the app has NOT applied it "
                              f"to the holding (see CORPORATE_ACTION_UNAPPLIED or an error line) - the "
                              f"price {px:,.2f} may already be on the new share basis while the holding is "
                              f"not, so it is not used for any exit, mark, kill switch or equity point "
                              f"today (row S23); settle the action by hand, or sell at a price you type."))
                            if why == "due_at_open" else
                            (f"{ticker}: the price {px:,.2f} is from before today's split/bonus "
                             f"restatement - not used for any exit, mark or check (row S20)."))})
        return dropped

    def _ca_due_not_applied(self, tickers, today: str) -> set:
        """Row S23 (EXR-06, owner "OK": do not judge a holding on a price taken
        while its split/bonus is due but not applied). Held names with a
        split/bonus/consolidation whose ex-date is TODAY that the holding has
        not absorbed (not applied, no open record): before 09:15 the adjuster
        waits for the open, and a ratio the price cannot decide (a 1:2 or 1:3
        bonus) has no record yet - the pre-open price may already be on the
        new basis while the quantity is not. Reproduced on eaa8f37: a 1:2
        bonus marked at its pre-open price at 09:10 latched the kill switch
        and the 09:30 check sold the whole book as KILL_SWITCH. Never raises
        (no rows = nothing held)."""
        from . import corporate_actions as _ca
        held = [(t, self.portfolio.positions.get(t)) for t in tickers or []]
        held = [(t, p) for t, p in held if p is not None]
        if not held:
            return set()
        try:
            rows = self._ca_rows_cached([t for t, _ in held])
        except Exception:                           # noqa: BLE001
            return set()
        due = set()
        for t, pos in held:
            entry = _ca._ist_date(pos.entry_date).isoformat() if getattr(pos, "entry_date", None) else ""
            seen = set(str(k) for k in (getattr(pos, "ca_applied", None) or [])) | set(
                (getattr(pos, "ca_pending", None) or {}).keys())
            for ca in rows.get(_ca.bare(t), []) or []:
                kind = str(ca.get("kind", "")).split("+")[0]
                ratio = ca.get("ratio")
                if (kind in _ca.APPLIED_KINDS and ratio and float(ratio) != 1.0
                        and str(ca.get("ex_date") or "") == today and entry < today
                        and _ca.ca_key(ca) not in seen):
                    due.add(t)
                    break
        return due

    def _sticky_regime_brake(self, how: str) -> bool:
        """AUDIT FIX C7, extended by XR-050: the last KNOWN regime is sticky.

        A regime reading we cannot trust used to FAIL OPEN — the
        `regime is None or everest_active` gate re-enabled full-size buying
        with the correction brake silently gone, exactly when a broken feed is
        most likely (a panic). If the last regime we actually measured was
        correction or panic, the brake stays on until the feed answers again.
        Journaled once a day. Nothing stored = nothing to be sticky about, so
        the day proceeds as before (the owner's own choice, 2026-11-27).

        `how` says which route got here: "failed" (fetch_regime raised) or
        "untrusted" (it returned a reading with no evidence behind it). Both
        are the same fault to the book; naming them keeps the journal honest.
        """
        last_known = (self.portfolio.last_regime or "").lower()
        if last_known not in ("correction", "panic"):
            return False
        today_key = datetime.utcnow().date().isoformat()
        already = any(
            e2.get("action") == "REGIME_FEED_DOWN"
            and str(e2.get("ts", "")).startswith(today_key)
            for e2 in self.portfolio.decision_journal[-100:])
        if not already:
            self.portfolio.decision_journal.append({
                "ts": datetime.utcnow().isoformat(),
                "action": "REGIME_FEED_DOWN",
                "route": how,
                "why": (f"The market-state feed {how} and the last known "
                        f"regime was {last_known.upper()} — the correction "
                        "brake STAYS ON, and the cash reserve stays at that "
                        "regime's level, until the feed answers."),
            })
        return True

    def _roll_risk_day(self, current_equity: float, now: datetime) -> None:
        """Re-baseline the daily loss halt once per trading day.

        RiskState.__post_init__ pins day_start_equity to starting_capital and
        RiskState.roll_day() was only ever called from backtest.py — so in the
        live app the "-2% daily loss halt" measured against the original
        forever. A -2% *cumulative* drawdown therefore tripped the kill switch
        and force-closed every position.

        The baseline for a new day is yesterday's last mark (the previous
        equity_history point), not today's — today's move is exactly what the
        halt is supposed to measure. Both the date and the baseline live on the
        portfolio so a mid-day restart restores them instead of starting over.
        """
        p = self.portfolio
        # `now` is UTC (refresh uses datetime.utcnow()). IST is UTC+5:30, so the
        # two dates only diverge between 00:00 and 05:30 IST — outside market
        # hours and outside every scheduled job (09:20 / 14:30 / 15:25 / 15:35
        # IST all land on the same UTC date). Safe as written.
        today = now.date().isoformat()

        if p.risk_day == today:
            # Same day, possibly after a restart: restore the stored baseline
            # AND the tripped flag — otherwise a mid-day restart on a halted
            # day would buy again at catch-up, re-trip at 15:35, and churn.
            if p.risk_day_equity > 0:
                self.risk.day_start_equity = p.risk_day_equity
            if getattr(p, "risk_day_killed", False) and kill_switch_enabled(self.cfg):
                # row S10 part 1: with the daily rule switched off a latch
                # stored earlier today is never restored
                self.risk.kill_switch = True
            return

        prior_eq = None
        if p.equity_history:
            try:
                prior_eq = float(p.equity_history[-1][1])
            except (TypeError, ValueError, IndexError):
                prior_eq = None
        baseline = prior_eq if prior_eq and prior_eq > 0 else current_equity

        self.risk.roll_day(baseline)
        p.risk_day = today
        p.risk_day_equity = baseline
        p.risk_day_killed = False
        p.decision_journal.append({
            "ts": now.isoformat(), "action": "RISK_DAY_ROLL",
            "why": (f"Daily loss baseline set to Rs {baseline:,.0f} for {today}. "
                    + (f"Kill switch re-armed at "
                       f"{self.cfg.daily_loss_halt_pct * 100:.1f}% of that."
                       if kill_switch_enabled(self.cfg) else
                       "The daily -2% kill switch is OFF (your order): it "
                       "sells nothing and stops no buy today. The drawdown "
                       "ladder and the per-category loss halt still apply.")),
        })

    def _owner_profit_exit(self, prices) -> list[str]:
        """The owner's one-time order of 16 Dec 2026 (OWNER_PROFIT_EXIT): sell
        every holding at least 5% above its buy price at the order - once, at a
        tradeable price. Which holdings is settled at the first run by that
        check's price or a mark stored that day (an older mark never decides;
        the ones left out are listed in the record). Same sale path as every exit (_close: its booking
        checks, split/bonus holds and evidence), in market hours only. The
        record lives on the book (portfolio.owner_orders), so the sales and the
        mark are saved together: a save that never lands leaves both undone and
        the next process runs it again on the book it reloads. A holding held
        back is retried while still up 5% or more; the order closes when
        nothing waits, or lapses after its last day. Never raises."""
        order = OWNER_PROFIT_EXIT
        sold: list[str] = []
        try:
            from . import corporate_actions as _ca
            orders = dict(getattr(self.portfolio, "owner_orders", None) or {})
            rec = dict(orders.get(order["id"]) or {})
            if rec.get("state") not in ("armed", "waiting"):
                return sold                     # never armed on this book, or finished
            clock = datetime.utcnow()
            today = _ca._ist_date(clock).isoformat()
            if today > order["valid_until"]:
                rec.update(state="lapsed", lapsed_at=clock.isoformat())
                orders[order["id"]] = rec
                self.portfolio.owner_orders = orders
                self.portfolio.decision_journal.append({
                    "ts": clock.isoformat(), "action": "OWNER_PROFIT_EXIT", "order": order["id"],
                    "state": "lapsed", "waiting": rec.get("waiting") or [],
                    "never_ran": not rec.get("first_run_at"),
                    "why": (f"Your one-time order of 16 Dec (sell every holding up "
                            f"{order['min_gain']:.0%} or more) ended on {order['valid_until']}; "
                            + (f"{len(rec.get('waiting') or [])} holding(s) it was still waiting for "
                               f"were not sold by it." if rec.get("first_run_at") else
                               "it NEVER RAN: no exit check reached it in market hours by the end "
                               "of its last day (no live prices, or no holdings), so nothing was "
                               "sold by it."))})
                return sold
            if not self._trading_allowed(clock):
                return sold
            first = rec.get("state") == "armed"
            scope = list(self.portfolio.positions.keys()) if first else list(rec.get("waiting") or [])
            done_list = list(rec.get("sold") or [])
            failed = list(rec.get("failed") or [])
            dropped = list(rec.get("dropped") or [])
            # the holding the order was given for, by its buy time (review of
            # 16 Dec: a holding sold meanwhile and bought back is another one)
            held_at = dict(rec.get("held_at") or {})
            waiting, below, dropped_now = [], 0, []
            save_held = False                   # a checkpoint save was refused this check
            left_out: list = []                 # below 5% at the order: [ticker, gain %, judged on]

            def _ident(p):
                return p.entry_date.isoformat() if getattr(p, "entry_date", None) else ""

            for ticker in scope:
                pos = self.portfolio.positions.get(ticker)
                if pos is None:
                    if not first:
                        dropped_now.append({"ticker": ticker, "why": "sold by another check meanwhile"})
                    continue
                if not first and held_at.get(ticker) not in (None, _ident(pos)):
                    dropped_now.append({"ticker": ticker, "why": "sold meanwhile; the holding now is a new buy"})
                    continue
                clock = datetime.utcnow()
                price = prices.get(ticker)
                entry = float(pos.entry_price or 0)
                if first:
                    # Which holdings the order covers is settled at the order
                    # (reviews of 16 Dec): by a price observed TODAY - this
                    # check's price, even one not usable for a sale, or a mark
                    # stored today. A holding with neither waits with its gain
                    # unknown and is judged by its first tradeable price; an
                    # older mark never decides it.
                    seen, basis = self._owner_order_price_today(prices, ticker, pos, clock, today)
                    if seen is not None and entry > 0 and seen / entry - 1 < order["min_gain"]:
                        below += 1
                        left_out.append([ticker, round((seen / entry - 1) * 100, 2), basis])
                        continue
                if save_held:
                    waiting.append(ticker)      # a save was refused: nothing more is sold this check
                    held_at[ticker] = _ident(pos)
                    continue
                if not price or price <= 0 or not qe.executable(prices, ticker, clock):
                    waiting.append(ticker)      # no tradeable price: looked at again next check
                    held_at[ticker] = _ident(pos)
                    continue
                gain = price / entry - 1 if entry > 0 else None
                if gain is None or gain < order["min_gain"]:
                    below += 1
                    if not first:
                        dropped_now.append({"ticker": ticker, "why": (
                            f"below {order['min_gain']:.0%} when it could be priced "
                            f"({(gain or 0) * 100:+.2f}%)")})
                    continue
                if ir.is_due(pos, clock):
                    continue                    # the Intraday square-off sells it this pass
                if not self._trading_allowed(clock):
                    waiting.append(ticker)
                    held_at[ticker] = _ident(pos)
                    continue
                decision = de.exit_decision(pos, prices, clock, session=True)
                de.put(decision, "owner", order["reason"], "explicit owner command",
                       passed=True, role="exit_trigger")
                decision["owner_order"] = order["id"]
                try:
                    with de.capture(decision):
                        self._close(ticker, price, order["reason"], clock)
                except ValueError as exc:
                    if self._held_for_later(exc):
                        waiting.append(ticker)  # a booking refusal or a split hold: retried
                        held_at[ticker] = _ident(pos)
                    else:
                        failed.append(f"{ticker}: {str(exc)[:120]}")
                    continue
                except Exception as exc:        # noqa: BLE001 - one name never stops the order
                    log.exception("owner one-time sale of %s failed", ticker)
                    failed.append(f"{ticker}: {type(exc).__name__}")
                    continue
                sold.append(ticker)
                from . import category_budget as _cbo
                done_list.append({"ticker": ticker, "price": round(float(price), 4),
                                  "entry": round(entry, 4), "gain_pct": round(gain * 100, 2),
                                  "category": _cbo.category_of(pos), "at": clock.isoformat()})
                if len(sold) % order["save_every"] == 0:
                    # checkpoint: the sales so far and the order's record, saved
                    # together; a restart after it reruns the order on the rest
                    rec["sold"] = list(done_list)
                    rec["waiting"] = [t for t in (rec.get("waiting") or []) if t not in sold]
                    orders[order["id"]] = dict(rec)
                    self.portfolio.owner_orders = orders
                    if self.portfolio.save() is not True:
                        save_held = True
            dropped.extend(dropped_now)
            rec.update(state="done" if not waiting else "waiting", sold=done_list,
                       waiting=waiting, failed=failed, dropped=dropped,
                       held_at={t: held_at[t] for t in waiting if t in held_at},
                       min_gain=order["min_gain"],
                       first_run_at=rec.get("first_run_at") or datetime.utcnow().isoformat(),
                       last_run_at=datetime.utcnow().isoformat())
            if first:
                rec["below_threshold"] = below
                rec["left_out"] = left_out
            orders[order["id"]] = rec
            self.portfolio.owner_orders = orders
            if first or sold or dropped_now:
                self.portfolio.decision_journal.append({
                    "ts": datetime.utcnow().isoformat(), "action": "OWNER_PROFIT_EXIT",
                    "order": order["id"], "state": rec["state"],
                    "sold": [x for x in done_list if x["ticker"] in sold],
                    "waiting": waiting, "failed": failed, "dropped": dropped_now,
                    "below_threshold": below if first else None,
                    "paused_for_save": save_held,
                    "why": (f"Your one-time order of 16 Dec: sell every holding up "
                            f"{order['min_gain']:.0%} or more from its buy price. Sold "
                            f"{len(sold)} at their live prices"
                            + (f"; {len(waiting)} waiting for a tradeable price or a "
                               f"booking check, retried while still up {order['min_gain']:.0%}"
                               if waiting else "")
                            + (f"; {below} holding(s) were below {order['min_gain']:.0%}"
                               if first else "")
                            + (f"; {len(dropped_now)} no longer part of it (see 'dropped')"
                               if dropped_now else "")
                            + (f"; {len(failed)} could not be sold (see 'failed')" if failed else "")
                            + ("; selling stopped for this check because the database refused a "
                               "save - the rest wait for the next check" if save_held else "")
                            + ". No rule changed.")})
        except Exception:                               # noqa: BLE001
            log.exception("owner one-time profit exit failed")
        return sold

    def _stop_sweep(self, prices, only=None, judged_by="sweep", context=None) -> tuple[list[str], list[dict]]:
        """Row X2 part 1: sell every position whose stop loss is hit on its
        fresh, executable quote, before the slow part of the exit pass.

        Only the stop loss (owner: "stop means stop loss"); target, trail,
        score decay, max-hold and the valuation target stay in the full loop.
        Same rule as check_exit (exit_levels.stop_hit), same sale path (_close), same
        evidence, plus `stop_checked_before_rescoring` on the decision. A name
        without an executable quote, or due for its intraday square-off, is
        left to the full loop exactly as before. Never raises: a fault here
        leaves every position to the full loop.

        NOTHING IS READ BEFORE THE SALE (review of 7 Dec). The full loop's stop
        sale carried a same-window market context, which needs history and
        sector reads; reading them here first would put back the very delay
        this check removes. So the sale records that the context was not yet
        loaded (ci.unavailable, reason stop_sold_before_context_load) and the
        refresh appends one EXIT_CONTEXT journal line per sale, linked by
        trade and decision id, and adds `market_context_after_sale` to the
        trade's exit evidence, once the context is read in the same pass
        (_journal_early_stop_context). The sale's journal row is never
        rewritten. Returns (sold tickers, sale records for that line).

        Row U18: the second stop check (`_second_stop_check`) runs AFTER the
        pass's history and context are loaded and hands them in as `context`:
        its sale carries that context as its own and says which check sold
        it, and gets no "read after the sale" line (it would not be true)."""
        from .exit_levels import stop_hit
        sold: list[str] = []
        records: list[dict] = []
        try:
            for ticker in list(self.portfolio.positions.keys()):
                pos = self.portfolio.positions.get(ticker)
                if pos is None or (only is not None and ticker not in only):
                    continue
                clock = datetime.utcnow()
                price = prices.get(ticker)
                if (not price or price <= 0 or not qe.executable(prices, ticker, clock)
                        or ir.is_due(pos, clock)):
                    # row U18: a price no sale may use still says that an
                    # earlier "above the stop" note does not stand
                    self._unnote_if_due(ticker, pos, False, price)
                    continue
                xcfg = self._exit_cfg(pos, self.cfg)
                # Row U18 (switch, default off): in the day the level that
                # sells at once is the hard stop; `seen` is the holding itself
                # whenever the rule does not apply or the close check is on.
                seen, on_close = self._stop_on_close_view(pos, xcfg, clock, judged_by=judged_by)
                if not stop_hit(seen, price, xcfg):
                    # above the stop, on a price a sale could be booked at (a
                    # real-time price older than 60 s judges nothing)
                    if on_close and qe.fill_fresh(prices, ticker, clock):
                        self._note_close_check(ticker, clock, on_close)
                    continue
                # the stop is hit: an earlier "above the stop" note does not
                # stand, whatever becomes of this pass; it is judged again
                # only once the sale is booked
                self._unnote_close_check(ticker)
                decision = de.exit_decision(pos, prices, clock, session=True)
                decision["score_available"] = False
                decision["stop_checked_before_rescoring"] = True
                if context is None:
                    decision["market_context"] = ci.unavailable(
                        ticker, clock, "stop_sold_before_context_load")
                else:
                    decision["stop_checked_after_stop_watch_read"] = True
                    decision["market_context"] = self._loaded_context(ticker, xcfg, context, clock)
                with de.capture(decision):
                    should_exit, reason = check_exit(seen, price, pos.entry_score, xcfg, clock)
                self._stop_on_close_gate(decision, on_close, price, reason)
                clock = datetime.utcnow()
                if (should_exit and reason == "STOP_LOSS" and qe.executable(prices, ticker, clock)
                        and self._trading_allowed(clock)):
                    try:
                        with de.capture(decision):
                            self._close(ticker, price, reason, clock)
                    except ValueError as exc:
                        if not self._held_for_later(exc):
                            raise
                        continue   # the full loop re-fetches and decides (row X8)
                    sold.append(ticker)
                    self._note_close_check(ticker, clock, on_close)
                    trade = self.portfolio.trades[-1] if self.portfolio.trades else None
                    ev = (getattr(trade, "trade_evidence", None) or {}) if trade is not None and trade.ticker == ticker else {}
                    records.append({"ticker": ticker, "pos": pos, "xcfg": xcfg,
                                    "trade_id": ev.get("trade_id"),
                                    "decision_id": (ev.get("exit") or {}).get("id")})
        except Exception:
            log.exception("early stop check failed; the full exit loop still runs")
        return sold, records

    def _journal_early_stop_context(self, records, history, bench, refresh_context) -> None:
        """Row X2: the same-window market context for each early stop sale,
        read in this same pass just after it, from the DAILY inputs the pass
        has already loaded for every name held at its start (history, the
        benchmark, the 1-day context). No extra read: an intraday name sold
        early is not added to the 5-minute fetch (that would delay the rest of
        the book's exits by up to the fetch budgets), so its context is the
        daily one and says so.

        Two records, both written once and never rewritten: an EXIT_CONTEXT
        journal line (what the market-context page reads), and the trade's own
        exit evidence gains `market_context_after_sale` beside the honest
        `market_context` marker, so the trade screens and the trade evidence
        archive carry it (review of 7 Dec). Never raises."""
        for r in records or []:
            try:
                ticker, pos, xcfg = r["ticker"], r["pos"], r["xcfg"]
                intraday = getattr(pos, "mode", "") == "intraday"
                frame = (history or {}).get(ticker)
                now = datetime.utcnow()
                context = (ci.observation(refresh_context, ticker, frame, bench, xcfg, now)
                           if refresh_context is not None
                           else ci.unavailable(ticker, now, "context_inputs_unavailable"))
                context = de.clean(context)
                context["read_after_sale"] = True
                if intraday:
                    context["interval_note"] = ("daily context: the 5-minute context is not "
                                                "read for a name already sold")
                for t in reversed(self.portfolio.trades):
                    ev = getattr(t, "trade_evidence", None) or {}
                    if ev.get("trade_id") == r.get("trade_id") and (ev.get("exit") or {}).get("id") == r.get("decision_id"):
                        ev["exit"].setdefault("market_context_after_sale", context)
                        break
                self.portfolio.decision_journal.append({
                    "ts": now.isoformat(), "action": "EXIT_CONTEXT", "ticker": ticker,
                    # linked, not "decision_id": /decisions/<id> must keep
                    # finding the SELL row itself
                    "for_trade_id": r.get("trade_id"), "for_decision_id": r.get("decision_id"),
                    "evidence": de.clean({"ticker": ticker, "mode": getattr(pos, "mode", "") or "",
                                 # its own path: the market-context page lists the
                                 # latest row per (ticker, mode, path), so the sale
                                 # row stays listed beside this one
                                 "path": "exit_context", "id": uuid.uuid4().hex,
                                 "for_decision_id": r.get("decision_id"),
                                 "for_trade_id": r.get("trade_id"),
                                 "at": de.stamp(now), "market_context": context,
                                 "bar": de.bar_context(frame),
                                 "benchmark": {"ticker": self.cfg.benchmark, **de.bar_context(bench)},
                                 "context_for": "STOP_LOSS sold before the context read"}),
                    "why": ("Same-window market context for the stop sale above, read just "
                            "after the sale so the stop never waited for it."),
                })
            except Exception:
                log.exception("early stop context line failed for %s", r.get("ticker"))

    # Row S5: at most this many held names a pass whose stored daily history
    # lacks the judged session are fetched from Upstox (in session only).
    STOP_WATCH_FETCH_MAX = 10
    # ...and each name is asked at most this many times a session.
    STOP_WATCH_FETCH_TRIES = 3

    def _stop_overdue_flags(self, history: dict, now: datetime, marking_only: bool,
                            prices=None) -> dict:
        """Row S5: {ticker: flag} for every holding whose last completed
        session closed at or under its stop (stop_watch.overdue), with one
        STOP_OVERDUE journal line per holding per closing day. In session, a
        holding whose stored history lacks that session's bar (the morning
        top-up failed for it) gets its daily bars fetched once, bounded.
        Never raises: a failure here costs the flag, never the exit pass."""
        flags: dict = {}
        # Row U18: this pass's own reading; None until the read has finished
        # = "not known this pass". The screens keep the last finished one.
        self._stop_close_pass = None
        failed: set = set()
        try:
            utc_now = datetime.utcnow()
            frames = dict(history or {})
            judged = []
            for ticker, pos in list(self.portfolio.positions.items()):
                xcfg = self._exit_cfg(pos, self.cfg)
                judged.append((ticker, pos, xcfg))
            # Bars fetched for this session are kept for later passes (the
            # store stays behind until the next top-up), and each pass asks
            # for the names tried fewest times first, so a gap wider than one
            # pass's bound is worked through, never the same names forever.
            session = sw.judged_session(utc_now)
            cache = getattr(self, "_stop_watch_bars", None)
            if not cache or cache.get("session") != session:
                cache = {"session": session, "frames": {}, "tries": {}}
                self._stop_watch_bars = cache
            for t, f in cache["frames"].items():
                if sw.session_close(frames.get(t), session) is None:
                    frames[t] = f
            if not marking_only:
                missing = [t for t, pos, xcfg in judged
                           if sw.needs_bar(pos, frames.get(t), utc_now, xcfg)
                           and cache["tries"].get(t, 0) < self.STOP_WATCH_FETCH_TRIES]
                # Fewest tries first, so the same names are never asked for
                # ever. Row U18 (switch on only; with it off every name ranks
                # the same and the order is as before): among names asked
                # equally often, a covered holding at or under its stop goes
                # first - whether it is sold now turns on that close.
                first = self._stop_watch_first(judged, prices)
                missing.sort(key=lambda t: (cache["tries"].get(t, 0), first.get(t, 1)))      # stable: book order within a count and rank
                if missing:
                    asked = missing[:self.STOP_WATCH_FETCH_MAX]
                    try:
                        got = fetch_daily_network(asked, "1mo") or {}
                    except Exception:
                        log.exception("stop-watch daily fetch failed")
                        got = {}
                    for t in asked:
                        cache["tries"][t] = cache["tries"].get(t, 0) + 1
                        f = got.get(t)
                        if f is not None and sw.session_close(f, session) is not None:
                            cache["frames"][t] = f
                            frames[t] = f
                    if len(missing) > len(asked):
                        log.warning("stop watch: %d held name(s) lack the judged session's bar; "
                                    "fetched %d this pass", len(missing), len(asked))
            # S23 review (critic): on a held stock's split/bonus ex-date, before
            # the action is applied, the stored close may already be adjusted
            # while the stop is not - no "stop overdue" flag from it
            from . import corporate_actions as _ca
            due = self._ca_due_not_applied([t for t, _, _ in judged], _ca._ist_date(utc_now).isoformat())
            # row S7 part 2: a stored close Upstox has already divided is not the day's close
            due |= {t for t, pos, _ in judged if _ca.split_in_history(pos, _ca._ist_date(utc_now).isoformat())}
            for ticker, pos, xcfg in judged:
                if ticker in due:
                    continue
                try:
                    late = sw.overdue(pos, frames.get(ticker), utc_now, xcfg)
                except Exception:
                    log.exception("stop-watch check failed for %s", ticker)
                    failed.add(ticker)
                    continue
                if late:
                    flags[ticker] = late
                    self._journal_stop_overdue(pos, late, now, marking_only)
            # Row U18 (switch, default off: `applies` is False for every
            # holding and the map stays empty): the covered holdings whose
            # stop acts as before at this pass, and why - the last completed
            # close was at or under the stop (the close has decided the sale),
            # or it could not be judged above.
            plain: dict = {}
            for ticker, pos, xcfg in judged:
                try:
                    if not soc.applies(pos, xcfg):
                        continue
                    if ticker in flags:
                        plain[ticker] = soc.LAST_CLOSE_UNDER_STOP
                    elif (ticker in due or ticker in failed
                          or soc.close_unjudged(pos, frames.get(ticker), utc_now, xcfg)):
                        plain[ticker] = soc.LAST_CLOSE_NOT_JUDGED
                except Exception:
                    plain[ticker] = soc.LAST_CLOSE_NOT_JUDGED
            self._stop_close_pass = {"session": session, "plain": plain,
                                     "at": utc_now.replace(tzinfo=timezone.utc),
                                     # a reading taken with the rule off names no holding
                                     "on": bool(getattr(self.cfg, "stop_on_close_enabled", False))}
            if not marking_only:
                # the screens read the last reading of a pass that could sell
                # (one that cannot fetches no missing bar), and keep it while
                # the next read runs
                self._stop_close_page = self._stop_close_pass
        except Exception:
            log.exception("stop-watch pass failed")
        return flags

    def _journal_stop_overdue(self, pos, late, now, marking_only) -> None:
        """Row S5: one STOP_OVERDUE line per holding per closing day (the phone
        push reads it). The mark lives on the position's own record, so a long
        journal or a trimmed one never writes it twice; never raises."""
        try:
            ev = de.ensure_trade(pos)
            seen = ev.get("stop_overdue") if isinstance(ev.get("stop_overdue"), dict) else {}
            if seen.get("close_date") == late["date"]:
                return
            when = ("at the first in-session check (from 09:15 IST)" if marking_only
                    else "at this check if a fresh price is available, else at the next check")
            self.portfolio.decision_journal.append({
                "ts": now.isoformat(), "action": "STOP_OVERDUE", "ticker": pos.ticker,
                "close_date": late["date"], "close": late["close"], "stop": late["stop"],
                "stop_then": late["stop_then"], "stop_now": late["stop_now"],
                "why": (f"{pos.ticker} closed at ₹{late['close']:,.2f} on {late['date']}, at or under its "
                        f"stop ₹{late['stop']:,.2f}, and was not sold that day. It is sold {when} "
                        f"(owner rule: a day's close under the stop sells)."),
            })
            # The screen reads this mark, not the journal line: one exit pass
            # over a large book writes more than the journal keeps in memory.
            ev["stop_overdue"] = {"close_date": late["date"], "close": late["close"],
                                  "stop": late["stop"], "stop_then": late["stop_then"],
                                  "stop_now": late["stop_now"], "at": de.stamp(now)}
        except Exception:
            log.exception("stop-overdue journal line failed for %s", getattr(pos, "ticker", "?"))

    def _stop_on_close_view(self, pos, xcfg, clock, judged_by="page"):
        """Row U18 (trading/stop_on_close.py): (the holding to hand to
        check_exit, info or None). With the switch off, or for a holding the
        rule does not cover, this is (pos, None) and nothing changes. In the
        day it is a COPY of the holding whose stop is the hard stop; from
        15:15 IST in a check that can sell it is the holding itself, so the
        stop is judged on that check's price.

        A holding whose last completed close was at or under its stop (the
        close has decided the sale), or whose last close row S5 could not
        judge, keeps its plain stop while a sale can be booked: that close is
        the rule's safety net, and without it the old rule is the safe one.
        Who asks decides which reading counts (`judged_by`):
        - "pass", the main exit loop and the second stop check that follows
          the stop-watch read: this pass's own read; a read that failed counts
          as not judged for every covered holding;
        - "sweep", the early stop check, which runs before that read: never
          (it sells only at the hard stop or in the close check);
        - "page", the screens: the last finished read of a pass that could
          sell, when it is of the session judged now and the holding was in
          the book when it was taken (a name sold and bought again is new).
        For the early stop check and the screens a close that DECIDED is read
        from the holding's own record instead (`_close_decided`: row S5's mark,
        while it still holds), so neither needs a reading for it.
        Out of session the reading is not used: the next check that can sell
        judges a newer close, and fetches a bar this one could not.
        Never raises: a fault here leaves the plain stop, exactly as before."""
        try:
            if not soc.applies(pos, xcfg):
                return pos, None
            entry_width, _ = self._entry_stop_width(pos)
            tradable = self._trading_allowed(clock)
            close_check = tradable and soc.is_close_check(self._ist(clock))
            why, unread_yet = None, False
            if tradable and judged_by == "pass":
                read = getattr(self, "_stop_close_pass", None)
                if read is not None and read.get("session") != sw.judged_session(clock):
                    read = None
                why = read["plain"].get(pos.ticker) if read is not None else soc.LAST_CLOSE_NOT_JUDGED
            elif tradable:
                if self._close_decided(pos, xcfg, clock):
                    why = soc.LAST_CLOSE_UNDER_STOP
                elif judged_by == "page":
                    read = getattr(self, "_stop_close_page", None)
                    session, entered = sw.judged_session(clock), sw.entered_at(pos)
                    if read is not None and read.get("on") and read.get("session") == session:
                        taken = read.get("at")
                        if entered is None or taken is None or entered <= taken:
                            why = read["plain"].get(pos.ticker)
                    else:
                        # no check has read that close with the rule on yet (a
                        # new day, a restart, the switch just turned on); that
                        # matters only for a holding in the book at that close
                        close_at = datetime.combine(session, sw.CLOSE_TIME, sw.IST).astimezone(timezone.utc)
                        unread_yet = entered is None or entered < close_at
                    if why == soc.LAST_CLOSE_UNDER_STOP:
                        why = None          # that reason is the mark's alone, above
            seen, info = soc.view(pos, xcfg, close_check=close_check, entry_width=entry_width,
                                  in_session=tradable, plain_why=why)
            if unread_yet:
                # for the screens only: the next check may find the close decided the sale
                info = {**info, "last_close_unread_yet": True}
            return seen, info
        except Exception:
            log.exception("stop-on-close view failed for %s; its plain stop stays",
                          getattr(pos, "ticker", "?"))
            return pos, None

    def _close_decided(self, pos, xcfg, clock) -> bool:
        """Row U18: has the last completed close DECIDED this holding's sale?
        True while the holding's own record carries row S5's mark (written
        with its STOP_OVERDUE line) and that mark still holds
        (`stop_watch.still_due`: the session the next check judges, the
        holding in the book at that close, the close still at or under the
        stop). Read from the holding itself, so a name sold and bought again
        is not "decided", and a restart loses nothing. Never raises."""
        try:
            ev = getattr(pos, "trade_evidence", None)
            mark = ev.get("stop_overdue") if isinstance(ev, dict) else None
            return isinstance(mark, dict) and bool(sw.still_due(pos, mark, clock, xcfg))
        except Exception:
            return False

    def _unnote_close_check(self, ticker) -> None:
        """Row U18: a sale of this holding is due and not booked yet: its stop
        does not count as judged (a refused sale leaves it to the late looks).
        Never raises."""
        try:
            done = getattr(self, "_close_check_judged", None)
            if done:
                done["tickers"].discard(ticker)
        except Exception:
            log.exception("close-check note could not be taken back for %s", ticker)

    def _unnote_if_due(self, ticker, pos, flagged, *seen) -> None:
        """Row U18: a check leaves this holding for want of a price a sale may
        use. If row S5 flagged its last close in this pass (`flagged`), or a
        price the check did see (the one the holding came with, or the one a
        re-fetch brought) is at or under the holding's own stop, an earlier
        "above the stop" note does not stand: the late looks try again. (A
        close marked as decided overrides any note in `close_check_state`
        too; the flag covers the rare mark that no longer says so.) Nothing
        with the switch off: no note exists and no holding is covered. Never
        raises."""
        try:
            if flagged or any(self._under_covered_stop(pos, price) for price in seen):
                self._unnote_close_check(ticker)
        except Exception:
            log.exception("close-check note could not be re-read for %s", ticker)

    def _note_close_check(self, ticker, clock, on_close) -> None:
        """Row U18: this holding's stop has been JUDGED in today's close check
        (`close_check_state`): a check that can sell had a price a sale could
        be booked at, and sold the holding or found nothing due on it. A sale
        that is due and not booked (refused, or no such price) is not noted
        (`_unnote_close_check`), so the late looks try again. Nothing with the
        switch off. Never raises."""
        try:
            if not on_close or not on_close.get("in_close_check"):
                return
            day = self._ist(clock).date()
            done = getattr(self, "_close_check_judged", None)
            if not done or done.get("day") != day:
                done = self._close_check_judged = {"day": day, "tickers": set()}
            done["tickers"].add(ticker)
        except Exception:
            log.exception("close-check note failed for %s", ticker)

    def _loaded_context(self, ticker, xcfg, context, clock) -> dict:
        """The market context of a sale by the second stop check, from the
        daily inputs this pass has already loaded (the same reading the early
        stop check adds after its sale). Never raises."""
        try:
            inputs = context.get("inputs")
            if inputs is None:
                return ci.unavailable(ticker, clock, "context_inputs_unavailable")
            return ci.observation(inputs, ticker, (context.get("history") or {}).get(ticker),
                                  context.get("bench"), xcfg, clock)
        except Exception:
            log.exception("context for the second stop check failed for %s", ticker)
            return ci.unavailable(ticker, clock, "context_inputs_unavailable")

    @staticmethod
    def _stop_on_close_gate(decision, on_close, price, reason) -> None:
        """Row U18: put the rule on the decision record, so a sale or a hold
        says which stop judged it. check_exit recorded the gate "stop" against
        the level it was handed (the hard stop in the day); this adds the
        holding's own stop beside it. Never raises."""
        if not on_close:
            return
        try:
            stop = on_close.get("stop")
            under = stop is not None and float(price) <= float(stop)
            rule = on_close.get("rule")
            sold_by = None
            if reason == "STOP_LOSS":
                sold_by = "hard_stop" if rule in (soc.IN_DAY, soc.OUT_OF_SESSION) else rule
            decision["stop_on_close"] = {**on_close, "under_stop": under, "sold_by": sold_by}
            de.put(decision, "stop_on_close", price, stop, passed=under,
                   reason=soc.words(on_close), role="advisory")
        except Exception:
            log.exception("stop-on-close record failed")

    def close_check_state(self, clock=None) -> dict:
        """Row U18, for the scheduler: {"judged": how many holdings' stops a
        check judged in today's close-check window (sold, or priced above the
        stop: `_note_close_check`), "left": the covered holdings in the book no
        check has judged there yet (no price then, a sale that was refused,
        or no check yet)}. A covered holding whose last close has DECIDED its
        sale (`_close_decided`) is left, whatever was noted for it and by
        whichever route: that sale is due until it is booked. Nothing is
        covered with the switch off. Never raises."""
        try:
            clock = clock or datetime.utcnow()
            day = self._ist(clock).date()
            done = getattr(self, "_close_check_judged", None) or {}
            judged = set(done.get("tickers") or ()) if done.get("day") == day else set()
            covered = []
            for t, pos in list(self.portfolio.positions.items()):
                xcfg = self._exit_cfg(pos, self.cfg)
                if not soc.applies(pos, xcfg):
                    continue
                covered.append(t)
                if self._close_decided(pos, xcfg, clock):
                    judged.discard(t)
            left = sorted(t for t in covered if t not in judged)
            return {"judged": len(judged), "left": left}
        except Exception:
            log.exception("close-check state could not be read")
            return {"judged": 0, "left": []}

    def _under_covered_stop(self, pos, price) -> bool:
        """Row U18: a holding the rule covers whose price is at or under its
        own stop. False with the switch off. Never raises."""
        try:
            xcfg = self._exit_cfg(pos, self.cfg)
            if not soc.applies(pos, xcfg):
                return False
            stop = sw.stop_level(pos, xcfg)
            return stop is not None and float(price) <= float(stop)
        except Exception:
            return False

    def _stop_watch_first(self, judged, prices) -> dict:
        """Row U18: {ticker: 0} for each holding the rule covers whose price
        this pass is at or under its stop; every other name ranks behind it.
        Empty with the switch off. Never raises."""
        first: dict = {}
        try:
            for ticker, pos, xcfg in judged:
                if not soc.applies(pos, xcfg):
                    continue
                price = pm.positive_price((prices or {}).get(ticker))
                stop = sw.stop_level(pos, xcfg)
                if price is not None and stop is not None and price <= stop:
                    first[ticker] = 0
        except Exception:
            log.exception("stop-watch order could not be read")
        return first

    def _second_stop_check(self, prices, history, bench, refresh_context) -> list[str]:
        """Row U18: the stop check that follows the stop-watch read, for the
        covered holdings whose stop acts as before at this pass - the last
        close was at or under the stop, or could not be judged; every covered
        holding when the read itself failed. The early stop check held them
        only to their hard stop, and the slow loop below can find their price
        expired (a 1-minute delayed quote), so they are judged here, on a
        price fetched again when theirs has expired: at or under the stop =
        sold, exactly as with the switch off. Same rule and sale path as the
        early stop check. [] with the switch off (no name) or when no sale
        can be booked. Never raises."""
        try:
            clock = datetime.utcnow()
            if not self._trading_allowed(clock):
                return []
            read = getattr(self, "_stop_close_pass", None)    # this pass's own; None = it failed
            # only holdings the rule covers NOW (none with the switch off,
            # whatever an older reading says)
            names = [t for t, pos in list(self.portfolio.positions.items())
                     if soc.applies(pos, self._exit_cfg(pos, self.cfg))
                     and (read is None or t in read["plain"])]
            if not names:
                return []
            if any(not qe.executable(prices, t, clock) for t in names):
                self._refetch_quotes(names, prices)
            sold, _ = self._stop_sweep(prices, only=set(names), judged_by="pass",
                                       context={"history": history, "bench": bench,
                                                "inputs": refresh_context})
            return sold
        except Exception:
            log.exception("second stop check failed; the full exit loop still runs")
            return []

    def _journal_stop_waits(self, pos, on_close, price, now) -> None:
        """Row U18: one STOP_WAITS_FOR_CLOSE line per holding per day, the
        first time a check in the session finds it under its stop and leaves
        it for the close check. The mark lives on the holding's own record
        (as the stop-overdue mark does). Never raises."""
        try:
            ev = de.ensure_trade(pos)
            day = self._ist(now).date().isoformat()
            seen = ev.get("stop_waits") if isinstance(ev.get("stop_waits"), dict) else {}
            if seen.get("day") == day:
                return
            self.portfolio.decision_journal.append({
                "ts": now.isoformat(), "action": "STOP_WAITS_FOR_CLOSE", "ticker": pos.ticker,
                "price": round(float(price), 2), "stop": on_close.get("stop"),
                "hard_stop": on_close.get("hard_stop"),
                "why": (f"{pos.ticker} is at ₹{float(price):,.2f}, at or under its stop "
                        f"₹{on_close['stop']:,.2f}, and is not sold now. " + soc.words(on_close)
                        + " If the day's official close ends at or under the stop without a sale, "
                          "it is sold at the next in-session check; if that close cannot be read, "
                          "its stop acts at that check as before."),
            })
            ev["stop_waits"] = {"day": day, "price": round(float(price), 2),
                                "stop": on_close.get("stop"), "hard_stop": on_close.get("hard_stop"),
                                "at": de.stamp(now)}
        except Exception:
            log.exception("stop-waits journal line failed for %s", getattr(pos, "ticker", "?"))

    def _exit_cfg(self, pos, cfg: Config) -> Config:
        """The exit rules of the trade category this position was BOUGHT
        under (owner order 2026-10-02, audit item 5).

        check_exit reads the trailing stop, the decay floor and the max-hold
        from the config it is handed. The exit pass used to hand it the LIVE
        config — the owner's mode, momentum — so a swing trade (20-day hold)
        or a short trade (63-day hold) was held up to momentum's 200 days
        under momentum's trail. Each position now gets a copy of the config
        with its own mode's preset applied (owner per-mode Settings edits
        included). A blank legacy mode is momentum, matching retag. The
        stop and target already come from the position itself."""
        mode = getattr(pos, "mode", "") or "nifty200_momentum"
        return self.mode_cfg(mode, cfg)

    def mode_cfg(self, mode: str, cfg: Optional[Config] = None) -> Config:
        """A config for one trade category, without touching the shared one.

        The given (default: live) config when it is already in that mode;
        otherwise a fresh shallow copy with the mode's preset applied (owner
        per-mode Settings edits included). apply_mode_preset only assigns
        scalar fields, so the shared config is never mutated, and nothing
        cached can outlive a Settings edit."""
        cfg = cfg if cfg is not None else self.cfg
        if mode == getattr(cfg, "mode", ""):
            return cfg
        import copy
        c = copy.copy(cfg)
        c.mode = mode
        c.apply_mode_preset()
        return c

    def _update_drawdown(self, prices: Dict[str, float], now: datetime,
                         *, cut_allowed: bool,
                         marks: Optional[Dict[str, float]] = None) -> List[str]:
        """Update the drawdown governor and, when allowed, run the ladder cut.

        Persisted peak (2026-07-31): the governor is rebuilt on every boot
        with peak 0, so the peak lives on the portfolio (JSON + Mongo). The
        SAVED value is the source of truth — it is the only place a capital
        change or a reset can move it, and the governor writes it straight
        back after every update, so the two only differ when one of those
        has just happened.

        OWNER ORDER 2026-10-02 ("fix 1 to 3") — three faults in the old code:
        1. The cut fired on EVERY refresh while the level held, so "cut half"
           halved the book, then halved the rest on the next 30-minute pass,
           and so on: a 40-name book was empty in 7 passes (~3.5 hours).
           Now each level cuts ONCE; `portfolio.dd_cut_level` records which
           level already cut (persisted, so a restart cannot cut again). A
           worse level cuts again; a recovery re-arms the ladder.
        2. An empty book in a halting drawdown could never recover — cash
           does not grow back to the old peak — so new entries stayed halted
           for good. When the book is empty and the level halts entries, the
           peak resets to today's equity (journaled DRAWDOWN_PEAK_RESET).
        3. A Starting-Capital change moved cash but not the peak, so it read
           as a drawdown (or a hidden cushion). paper.sync_capital scales
           the peak with the book (row S24, 23 Dec 2026: by the same share,
           not the same rupees - the levels here are percentages).
        Returns the tickers the cut closed."""
        from .risk_v2 import DEEP_SELL_STEPS, DRAWDOWN_LEVELS
        order = ["normal"] + [name for _, name, _, _ in DRAWDOWN_LEVELS]
        gov = self.drawdown_gov
        # Row S10 part 1b (owner 21 Dec 2026, "Hold both steps off", then
        # "Keep the -10% step"): while the switch is off the ladder ACTS at
        # most at its -10% step; the governor's own reading is kept for the
        # "already cut" bookkeeping, so a held pass never rewrites a finished
        # -15%/-20% cut as -10% (review round 2: switching back on would cut
        # the same level twice).
        deep_held = not bool(getattr(self.cfg, "drawdown_deep_steps_enabled", True))
        saved = float(getattr(self.portfolio, "dd_peak_equity", 0.0) or 0.0)
        if saved > 0:
            gov.peak_equity = saved
        # S-9: equity on the freshest marks; the cut below still ranks and
        # fills only on real quotes (`prices`).
        valuation_marks = marks if marks is not None else prices
        marks_ready = self._risk_marks_ready(valuation_marks, now)
        real_level = None
        if marks_ready:
            gov.update(self.portfolio.equity(valuation_marks))
            real_level = gov.active_level if gov.active_level in order else "normal"

        if deep_held and gov.active_level in DEEP_SELL_STEPS:
            step = {"mostly_cash": "-15%", "full_halt": "-20%"}[gov.active_level]
            gov.reason += f"; the {step} step is held off by your order - nothing more is sold"
            gov.active_level, gov.forced_cut = "cut_half", 0.50
            gov.halt_new_entries, gov.sizing_multiplier = True, 0.0
        level = gov.active_level if gov.active_level in order else "normal"
        done = getattr(self.portfolio, "dd_cut_level", "normal") or "normal"
        if done not in order:
            done = "normal"
        if real_level is not None and order.index(real_level) < order.index(done):
            # Recovered to a milder level: a later re-escalation cuts again.
            done = real_level
            self.portfolio.dd_cut_level = real_level

        closed: List[str] = []
        p = self.portfolio
        pending = p.dd_cut_pending
        prior_pending = copy.deepcopy(pending)
        # A stop/owner exit can satisfy the reduction between refreshes.
        # Entry identity prevents a later holding of the same ticker from
        # inheriting the old obligation. No synthetic fill is recorded.
        if pending:
            for ticker, entry in list(pending["eligible"].items()):
                pos = p.positions.get(ticker)
                if pos is None or pos.entry_date.isoformat() != entry:
                    pending["eligible"].pop(ticker)
                    pending["remaining_count"] = max(0, pending["remaining_count"] - 1)
        half_book = pending.get("half") if pending else None
        if (pending and pending.get("level") in DEEP_SELL_STEPS and isinstance(half_book, dict)
                and real_level is not None):
            # Row S10 part 1b (owner 21 Dec: -15%/-20% held, the -10% step kept;
            # on a running deeper sale, "go with B" - cut it back to what the
            # -10% step still owes). A deeper plan keeps one tally of the -10%
            # step: {"owed": n, "from": the plan's remaining_count when that
            # obligation began}, or {"armed": True} after a recovery above -10%
            # once the obligation was met. Reductions under the plan (its
            # sales, stops, the owner) count against it. Review rounds 5 and 6.
            remaining_now = int(pending.get("remaining_count") or 0)
            above_minus_10 = order.index(real_level) < order.index("cut_half")
            if half_book.get("armed"):
                if not above_minus_10:          # a new fall: a fresh half is owed
                    pending["half"] = {"owed": max(1, int(len(p.positions) * 0.5)),
                                       "from": remaining_now}
            else:
                outstanding = max(0, int(half_book.get("owed") or 0)
                                  - max(0, int(half_book.get("from") or 0) - remaining_now))
                if above_minus_10 and outstanding == 0:
                    pending["half"] = {"armed": True}   # met, then recovered: re-armed

        if deep_held and pending and pending.get("level") in DEEP_SELL_STEPS:
            # An unfinished -15%/-20% cut sells nothing beyond what the -10%
            # step still owes (its tally above). A plan made before this build
            # has no tally: it sells nothing more, said in the journal.
            # Switching the steps back on later starts them afresh on the
            # holdings then (80% / all of what is held, as the old ladder does
            # after its -10% half); review round 4 found that keeping the old
            # plan aside to resume it could outlive its drawdown and leave a cut
            # that never finishes, so it is not kept.
            remaining = int(pending.get("remaining_count") or 0)
            half_book = pending.get("half")
            armed = isinstance(half_book, dict) and bool(half_book.get("armed"))
            recovered = real_level is not None and order.index(real_level) < order.index("cut_half")
            # The -10% tally decides first (review round 7): a fresh half
            # opened by a new fall still owes even when stops have met the
            # deeper plan's own count, and an armed tally (book back above
            # -10%) leaves the -10% step armed.
            if armed:
                owed = 0
                basis = ("its -10% half was done and the book recovered above -10%, so the -10% "
                         "step judges a new fall afresh")
            elif isinstance(half_book, dict):
                owed = max(0, int(half_book.get("owed") or 0)
                           - max(0, int(half_book.get("from") or 0) - remaining))
                basis = ("the deeper cut's own count was already met" if not owed and remaining == 0
                         else "counted with the plan")
            elif remaining == 0:
                owed = 0
                basis = "the deeper cut's own count was already met"
            else:
                owed = 0
                basis = ("made before this build: it stores no count of what the -10% step owed, "
                         "so nothing more is sold" + (" and the -10% step counts as done"
                                                      if not recovered else
                                                      "; the book is above -10%, so a new fall is judged afresh"))
            eligible_now = dict(pending["eligible"])
            if owed > len(eligible_now):
                # A new fall's half is counted on everything held, so it is
                # taken from everything held: holdings that joined after the
                # old plan was made (owner buys) count too (round-7 critic).
                eligible_now = {t: pos.entry_date.isoformat() for t, pos in p.positions.items()}
            still = sorted(eligible_now)
            owed = min(owed, len(still))
            p.decision_journal.append({
                "ts": now.isoformat(), "action": "DRAWDOWN_LADDER_STEP_HELD",
                "level": pending.get("level"), "remaining_count": remaining,
                "still_held": still, "half_owed": owed, "basis": basis,
                "why": ("Your order (21 Dec): the drawdown ladder's -15% and -20% sell "
                        "steps are held off and the -10% step is kept. This unfinished "
                        "deeper cut sells nothing beyond the -10% step: "
                        + (f"up to {owed} of the {len(still)} holding(s) it still covered "
                           "are sold (worst first) to finish the -10% step's half."
                           if owed else
                           ("the -10% step's half is done." if basis == "counted with the plan"
                            else f"{basis}; nothing more is sold." if remaining == 0
                            else f"{basis}."))
                        + " If the -15%/-20% steps are switched back on later, they start "
                          "afresh on the holdings then."
                        + " New buys stay stopped while the book is 8% or more below its peak."),
            })
            if owed:
                pending = {"level": "cut_half", "cut_fraction": 0.50,
                           "started_at": pending.get("started_at") or now.isoformat(),
                           "remaining_count": owed, "eligible": eligible_now,
                           "converted_from": pending.get("level")}
                p.dd_cut_pending = pending
            else:
                old_level = pending.get("level")
                pending = {}
                p.dd_cut_pending = {}
                if armed or recovered:
                    # Back above -10%: the recovery has already re-armed the
                    # ladder; the -10% step stays armed for the next fall
                    # (review round 7: completing here at the deeper level
                    # marked the -10% step done while the book was above it).
                    pass
                elif remaining == 0:
                    # Its whole count already met (stops, the owner, its own
                    # sales): it completes as it would with the steps on, so a
                    # later switch-back does not cut that level again.
                    done = p.dd_cut_level = old_level
                elif order.index(done) < order.index("cut_half"):
                    done = p.dd_cut_level = "cut_half"

        cut = gov.forced_cut
        pending_level = pending["level"] if pending else done
        if (marks_ready and cut_allowed and cut > 0 and p.positions
                and order.index(level) > order.index(pending_level)):
            # Freeze the quota before any sale. A deeper level replaces the
            # older plan using today's remaining book, without weakening an
            # unfinished reduction. The original worst-priced-first rule
            # still applies only to names with usable live quotes.
            prev = pending
            pending = {
                "level": level, "cut_fraction": cut,
                "started_at": now.isoformat(),
                "remaining_count": max(1, int(len(p.positions) * cut),
                                       pending.get("remaining_count", 0)),
                "eligible": {t: pos.entry_date.isoformat()
                             for t, pos in p.positions.items()},
            }
            # Row S10 part 1b: a deeper plan's tally of the -10% step (see
            # above), for a conversion if the deeper steps are held later.
            if level in DEEP_SELL_STEPS:
                new_rem = pending["remaining_count"]
                prev_half = prev.get("half") if prev else None
                if prev and prev.get("level") == "cut_half":
                    owed_now = int(prev.get("remaining_count") or 0)
                elif isinstance(prev_half, dict) and not prev_half.get("armed"):
                    owed_now = max(0, int(prev_half.get("owed") or 0) - max(
                        0, int(prev_half.get("from") or 0) - int(prev.get("remaining_count") or 0)))
                elif prev:
                    # An older plan with no tally (an armed tally never reaches
                    # here: the update above turns it into a fresh one first).
                    owed_now = None
                elif order.index(done) >= order.index("cut_half"):
                    owed_now = 0                                    # the -10% cut already finished
                else:
                    owed_now = max(1, int(len(p.positions) * 0.5))  # gapped past -10%
                if owed_now is not None:
                    pending["half"] = {"owed": owed_now, "from": new_rem}
            p.dd_cut_pending = pending

        if pending and cut_allowed and pending["remaining_count"] > 0:
            priced = [t for t in pending["eligible"]
                      if prices.get(t) is not None and p.positions.get(t) is not None
                      and math.isfinite(prices[t]) and prices[t] > 0]
            entry_px = {}
            for t in priced:
                held = p.positions.get(t)          # row S12: may be sold meanwhile
                if held is not None and held.entry_price:
                    entry_px[t] = held.entry_price
            by_pnl = sorted(entry_px, key=lambda t: prices[t] / entry_px[t])
            for ticker in by_pnl[:pending["remaining_count"]]:
                if not qe.executable(prices, ticker, datetime.utcnow()):
                    continue
                held = p.positions.get(ticker)
                if held is None:
                    continue            # row S12: sold by the owner meanwhile
                decision = de.exit_decision(held, prices, now)
                de.put(decision, "drawdown", {"snapshot": gov.snapshot(), "pending": copy.deepcopy(pending)},
                       DRAWDOWN_LEVELS, passed=True, role="exit_trigger")
                try:
                    with de.capture(decision):
                        self._close(ticker, prices[ticker], "DRAWDOWN_LADDER", now)
                except ValueError as exc:
                    if str(exc).startswith("position_gone"):
                        continue        # row S12
                    if str(exc).startswith(("market_closed_at_booking", "intraday_market_closed")):
                        de.journal_exit(p, decision, "held", str(exc))
                        break           # row S13: the pending cut finishes next session (both mean closed)
                    if not self._held_for_later(exc):   # row X8; review of 9 Dec: expired candle too
                        raise
                    de.journal_exit(p, decision, "held", str(exc))
                    continue
                closed.append(ticker)
                pending["eligible"].pop(ticker)
                pending["remaining_count"] -= 1

        if pending:
            complete = pending["remaining_count"] == 0
            def _no_tally(plan):            # row S10 part 1b: the -10% tally alone is not news
                return {k: v for k, v in (plan or {}).items() if k != "half"}
            if closed or _no_tally(pending) != _no_tally(prior_pending) or complete:
                p.decision_journal.append({
                    "ts": now.isoformat(),
                    "action": "DRAWDOWN_LADDER_CUT" if closed else "DRAWDOWN_LADDER_PENDING",
                    "level": pending["level"], "cut_fraction": pending["cut_fraction"],
                    "closed": closed, "remaining_count": pending["remaining_count"],
                    "eligible": sorted(pending["eligible"]) if not complete else [],
                    "complete": complete,
                    "drawdown_pct": round(gov.snapshot()["drawdown_pct"], 2),
                    "why": ("The original cut is complete; this level will not cut again."
                            if complete else
                            "The original cut is unfinished; new entries remain halted "
                            "and eligible holdings are retried on later quote passes."),
                })
            if complete:
                p.dd_cut_level = pending["level"]
                p.dd_cut_pending = {}
            else:
                # A mark recovery must not allow new buys to replace an
                # unfinished protective reduction (scan calls this too).
                gov.halt_new_entries = True
                gov.sizing_multiplier = 0.0
                gov.reason += f"; drawdown cut pending: {pending['remaining_count']} exit(s)"

        if not self.portfolio.positions and gov.halt_new_entries:
            old_peak = gov.peak_equity
            eq = self.portfolio.equity(prices)
            gov.peak_equity = eq
            gov.update(eq)
            self.portfolio.dd_cut_level = "normal"
            self.portfolio.decision_journal.append({
                "ts": now.isoformat(), "action": "DRAWDOWN_PEAK_RESET",
                "old_peak": round(old_peak, 2), "new_peak": round(eq, 2),
                "why": ("The book is empty, so its equity is all cash and can "
                        "never climb back to the old peak — the entry halt "
                        "would have been permanent. Peak reset to today's "
                        "equity; the ladder measures from here."),
            })

        self.portfolio.dd_peak_equity = float(gov.peak_equity)
        return closed

    def _freshest_marks(self, live: Optional[Dict[str, float]],
                        history: Optional[dict],
                        fallback: Optional[Dict[str, float]] = None
                        ) -> Dict[str, float]:
        """AUD-002: persisted observations, with no entry-price regression.

        Quote receipt is labelled explicitly; the router does not yet provide
        an exchange timestamp. Carried marks never become executable quotes.
        """
        now = datetime.utcnow()
        live = qe.select(live, lambda t, px:
            qe.observation(live, t, now).get("source") != "upstox_1min_delayed"
            or qe.executable(live, t, now))
        return pm.collect(self.portfolio, live, self._marks_history(history, now), fallback, now)

    def _risk_marks_ready(self, prices: Dict[str, float], now: datetime) -> bool:
        missing = pm.missing_marks(self.portfolio, prices)
        if missing:
            self._journal_once_a_day("PORTFOLIO_MARKS_INCOMPLETE", now, {
                "tickers": missing,
                "why": ("No observed price for these holdings. Entry-price estimates "
                        "do not set a loss halt, drawdown level or equity-history point. "
                        "New scan entries wait; quoted protective exits still run."),
            })
        return not missing

    def _record_equity(self, prices: Dict[str, float], now: datetime) -> None:
        if not self._risk_marks_ready(prices, now):
            return
        eq = self.portfolio.equity(prices)
        self.portfolio.equity_history.append((now.isoformat(), eq))
        if len(self.portfolio.equity_history) > 50_000:
            self.portfolio.equity_history = self.portfolio.equity_history[-50_000:]

    def _summary_dict(self, prices: Dict[str, float]) -> dict:
        eq = self.portfolio.equity(prices)
        deployed = self.portfolio.deployed_value(prices)
        return {
            "equity": eq,
            "cash": self.portfolio.cash,
            "deployed": deployed,
            "open_positions": len(self.portfolio.positions),
            "closed_trades": len(self.portfolio.trades),
            "return_pct": (eq / self.cfg.starting_capital - 1) * 100,
            "kill_switch": self.risk.kill_switch,
            "valuation_complete": not pm.missing_marks(self.portfolio, prices),
            "valuation_missing": pm.missing_marks(self.portfolio, prices),
            "mark_snapshot": self.portfolio.mark_snapshot,
        }
