"""In-memory paper portfolio. Loaded from / persisted to JSON on disk."""

from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, date
from typing import Callable, Dict, List, Optional

from .config import Config

log = logging.getLogger(__name__)

# RAM caps for the always-on process (Render 512MB). The FULL journal is kept
# durably in Mongo (journal_archive) by the web/state save wrapper; RAM holds
# only the recent tail so these lists can't grow unbounded for days.
JOURNAL_RAM_CAP = 5000
SCAN_HISTORY_RAM_CAP = 500
REGIME_HISTORY_RAM_CAP = 200
# AUDIT M-10 (2026-10-02): closed trades kept in the ONE Mongo portfolio
# document (16 MB limit). Older ones move to the `trades` archive collection
# (web/state.py save wrapper), and only after that write succeeds — a trade
# is never trimmed without a durable copy. ~400 bytes each, so 5,000 is ~2 MB.
TRADES_DOC_CAP = 5000
# Owner 2026-10-11 item 15: the per-name universe move ledger kept on the
# portfolio doc. ~1,200 names can move a few hundred at a time on a rebuild;
# 1,500 rows ≈ 6 weeks of rebuilds at ~150 KB — bounded for the 512 MB box.
UNIVERSE_LEDGER_CAP = 1500
EQUITY_HISTORY_RAM_CAP = 5000  # (ts, equity) points; appended every refresh

# Decision snapshots are larger than legacy journal lines. Bound by bytes as
# well as rows so Mongo's portfolio document stays comfortably below 16 MB.
JOURNAL_BYTES_CAP = 2 * 1024 * 1024
TRADES_BYTES_CAP = 3 * 1024 * 1024


def tail_start(rows, count_cap, bytes_cap, encode=lambda row: row):
    size = 0
    start = len(rows)
    for index in range(len(rows)-1, -1, -1):
        nbytes = len(json.dumps(encode(rows[index]), default=str, ensure_ascii=False).encode("utf-8"))
        if start < len(rows) and (len(rows)-index > count_cap or size+nbytes > bytes_cap):
            break
        size += nbytes
        start = index
    return start


#: Callables run with the journal rows a save is about to move out of memory
#: (row S5 review, 8 Dec: the phone push reads them - one exit pass over a
#: large book writes more than the 2 MiB the journal keeps). Never raises.
JOURNAL_TRIM_HOOKS: list = []


def notify_journal_trim(rows) -> None:
    for hook in list(JOURNAL_TRIM_HOOKS):
        try:
            hook(rows)
        except Exception:
            log.exception("journal trim hook failed")


def spill_journal(portfolio, entries):
    if not entries:
        return True
    try:
        os.makedirs(portfolio.cfg.state_dir, exist_ok=True)
        path = os.path.join(portfolio.cfg.state_dir, "journal_overflow.jsonl")
        with open(path, "a") as f:
            for row in entries:
                # Assign before writing so a partial archive/retry has the same
                # identity even when Mongo was disconnected during the spill.
                if '_id' not in row:
                    from uuid import uuid4
                    row['_id'] = 'mars-journal:' + uuid4().hex
                f.write(json.dumps(row, default=str) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return True
    except OSError:
        log.exception("Journal archive failed; keep the unarchived evidence in the book")
        return False


@dataclass
class PaperPosition:
    ticker: str
    qty: int
    entry_price: float          # post-slippage
    entry_date: datetime
    sector: str
    peak_price: float
    entry_score: float
    reasoning: str
    entry_notes: str = ""       # user-editable journal note (why I entered)
    tags: List[str] = field(default_factory=list)  # free-form tags ("earnings_play")
    mode: str = ""              # trade category at entry: intraday/short/swing/positional/nifty200_momentum
    stop_price: float = 0.0     # hard stop price, snapshot at entry (0 = fall back to live cfg)
    target_price: float = 0.0   # take-profit/target price, snapshot at entry (0 = fall back to live cfg)
    custom_levels: bool = False  # owner set stop/target by hand (order ticket).
                                 # retag_positions_per_mode must NOT overwrite
                                 # these on boot (fixed 2026-07-31).
    orig_qty: int = 0           # F15: qty at first entry (pyramid tranche base; 0 = use qty)
    pyramid_adds: int = 0       # F15: how many pyramid tranches added so far
    # Owner order 2026-10-21 (the BLSE split): corporate actions already
    # absorbed by this position, as "SYMBOL|ex_date" keys, so the ex-date
    # adjuster (engine.apply_corporate_actions) never applies one twice.
    # Persisted JSON + Mongo both ways through to_dict/from_dict.
    ca_applied: List[str] = field(default_factory=list)
    # Item 19 (owner order 2026-10-21): how the target was set — the
    # valuation base (source valuation / retarget, with its legs and the
    # monthly re-marks) or k x ATR (source k_atr, with the reason). {} on
    # positions opened before this field existed.
    val_target: dict = field(default_factory=dict)
    # AUD-002: price evidence belongs to this holding and survives restarts.
    # Receipt time is not a provider timestamp; these are valuation marks only.
    last_mark: dict = field(default_factory=dict)
    # SEQ-02: unfinished square-off work belongs to this holding, not a job.
    intraday_close: dict = field(default_factory=dict)
    trade_evidence: dict = field(default_factory=dict)
    cost_basis: dict = field(default_factory=dict)
    # Row S20 (owner "OK", CA-01 / EXR-02): the last executable quote of each
    # IST day ({"YYYY-MM-DD": price}, the latest 7 days), kept so a split or
    # bonus can be checked against a price from before its ex-date; and the
    # price check's record per pending action ({"SYMBOL|ex_date": {...}}).
    session_marks: dict = field(default_factory=dict)
    ca_pending: dict = field(default_factory=dict)
    # Row S25 (EXR-08 / XR-060B, owner "OK"): the stop width accepted at entry
    # as a fraction of the buy price ((entry - stop) / entry), kept on the
    # holding so a danger tighten is never narrower than it - read from the
    # moved stop it shrank to 5% after one tighten. 0.0 = not recorded (an
    # older holding: engine._entry_stop_width reads it from the entry record,
    # else from the stop) and the source says where the number came from.
    entry_stop_width: float = 0.0
    entry_stop_width_source: str = ""
    # Row S26 (EXR-09, owner "OK"): the date of the daily bar the danger layer
    # last acted on for this holding. The same bar never causes a second
    # tighten or half sale; a new bar is new evidence.
    danger_bar: str = ""
    # Row S27 part 1: cash dividends already credited to this holding
    # ([{"key", "ex_date", "amount", ...}]). Kept APART from ca_applied: the
    # split machinery (history basis, valuation re-mark, marks) reads every
    # ca_applied key as a share action.
    dividends_applied: List[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["entry_date"] = self.entry_date.isoformat()
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "PaperPosition":
        d = dict(d)
        d["entry_date"] = datetime.fromisoformat(d["entry_date"])
        d.setdefault("entry_notes", "")
        d.setdefault("tags", [])
        d.setdefault("mode", "")
        d.setdefault("stop_price", 0.0)
        d.setdefault("target_price", 0.0)
        d.setdefault("custom_levels", False)
        d.setdefault("orig_qty", 0)
        d.setdefault("pyramid_adds", 0)
        d.setdefault("ca_applied", [])
        d["ca_applied"] = list(d.get("ca_applied") or [])
        d["val_target"] = dict(d.get("val_target") or {})
        d["last_mark"] = (dict(d["last_mark"])
                          if isinstance(d.get("last_mark"), dict) else {})
        d["trade_evidence"] = (dict(d["trade_evidence"])
                               if isinstance(d.get("trade_evidence"), dict) else {})
        d["intraday_close"] = (dict(d["intraday_close"])
                               if isinstance(d.get("intraday_close"), dict) else {})
        d["cost_basis"] = dict(d["cost_basis"]) if isinstance(d.get("cost_basis"), dict) else {}
        d["session_marks"] = (dict(d["session_marks"])
                              if isinstance(d.get("session_marks"), dict) else {})
        d["ca_pending"] = ({str(k): dict(v) for k, v in d["ca_pending"].items() if isinstance(v, dict)}
                           if isinstance(d.get("ca_pending"), dict) else {})
        try:
            w = float(d.get("entry_stop_width") or 0.0)
            d["entry_stop_width"] = w if 0.0 < w < 1.0 else 0.0
        except (TypeError, ValueError):
            d["entry_stop_width"] = 0.0
        d["entry_stop_width_source"] = str(d.get("entry_stop_width_source") or "")
        d["danger_bar"] = str(d.get("danger_bar") or "")
        d["dividends_applied"] = [dict(x) for x in (d.get("dividends_applied") or [])
                                  if isinstance(x, dict)]
        # A field a NEWER build wrote (ca_applied, val_target, the next one) must
        # not stop an older build from loading the book after a rollback: keys
        # this version does not know are dropped, never fatal (2026-10-21).
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


@dataclass
class ClosedTrade:
    ticker: str
    qty: int
    entry_date: datetime
    exit_date: datetime
    entry_price: float
    exit_price: float
    gross_pnl: float
    costs: float
    net_pnl: float
    reason: str
    sector: str
    entry_score: float
    reasoning: str
    entry_notes: str = ""
    tags: List[str] = field(default_factory=list)
    # 2026-10-05 ("make it momentum only"): the category the position was
    # opened under, copied from PaperPosition.mode at close. Blank on trades
    # closed before this field existed (measured_kelly.trade_category reads
    # the rest of the record for those).
    mode: str = ""
    # Owner order 2026-10-21 (the BLSE split): the corporate actions this
    # record is already stated on ("SYMBOL|ex_date"), copied from the
    # position at close or set by an owner-tapped restatement, so the price
    # audit never reads a restated trade as a wrongly-adjusted fill.
    ca_applied: List[str] = field(default_factory=list)
    intraday_close: dict = field(default_factory=dict)
    trade_evidence: dict = field(default_factory=dict)
    cost_evidence: dict = field(default_factory=dict)
    # Row S6 (owner "OK", 14 Dec 2026): a trade the owner's audit tap restated
    # for a split/bonus reads reason CORPORATE_ACTION_RESTATED; the reason it
    # was booked under (STOP_LOSS for BLSE, sold on the unadjusted price) is
    # kept here. Blank on every other trade.
    reason_before: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["entry_date"] = self.entry_date.isoformat()
        d["exit_date"] = self.exit_date.isoformat()
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "ClosedTrade":
        d = dict(d)
        d["entry_date"] = datetime.fromisoformat(d["entry_date"])
        d["exit_date"] = datetime.fromisoformat(d["exit_date"])
        d["cost_evidence"] = dict(d["cost_evidence"]) if isinstance(d.get("cost_evidence"), dict) else {}
        d.setdefault("entry_notes", "")
        d.setdefault("tags", [])
        d["ca_applied"] = list(d.get("ca_applied") or [])
        d["reason_before"] = str(d.get("reason_before") or "")
        d["trade_evidence"] = (dict(d["trade_evidence"])
                               if isinstance(d.get("trade_evidence"), dict) else {})
        d["intraday_close"] = (dict(d["intraday_close"])
                               if isinstance(d.get("intraday_close"), dict) else {})
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


def net_return_pct(t) -> float:
    """Profit after charges as a percent of the money paid for the shares (row A17: the
    figure called 'Net %' was the price change, so a trade that lost money after charges
    could show a plus)."""
    paid = t.qty * t.entry_price
    return t.net_pnl / paid * 100 if paid else 0.0


@dataclass
class Portfolio:
    cfg: Config
    cash: float = 0.0
    positions: Dict[str, PaperPosition] = field(default_factory=dict)
    trades: List[ClosedTrade] = field(default_factory=list)
    equity_history: List[tuple] = field(default_factory=list)  # (iso_ts, equity)
    last_scan: Optional[str] = None
    # AUDIT S-5 (2026-10-02): stamped only by a scan that ran INSIDE market
    # hours (one that could buy). `last_scan` is stamped by every scan, the
    # look-only ones before 09:15 and after 15:30 included.
    last_scan_live: Optional[str] = None
    # money that moved without a trade: [time, rupees, when the corrected fill was booked];
    # read by the Risk page's "Today's profit" only
    cash_moves: List[list] = field(default_factory=list)
    last_scan_picks: List[dict] = field(default_factory=list)
    last_scan_skipped: List[dict] = field(default_factory=list)
    intraday_data_status: dict = field(default_factory=dict)
    validation_state: dict = field(default_factory=dict)
    validation_pending: dict = field(default_factory=dict)
    cost_dp_days: dict = field(default_factory=dict)  # one delivery DP debit per symbol/IST day
    closed_history_policy: dict = field(default_factory=dict)
    # owner order 2026-12-01: the one-time book true-up's stamp, carried WITH
    # the book so a start-up can tell whether this copy already holds it
    book_true_up: dict = field(default_factory=dict)
    last_scan_opened: List[str] = field(default_factory=list)
    last_regime: Optional[str] = None
    last_ifr_fire_date: Optional[str] = None        # IFR damage cluster fire (ISO date)
    last_ifr_ratio_fire_date: Optional[str] = None  # IFR tail-damage-ratio fire (Q2)
    regime_history: List[dict] = field(default_factory=list)  # [{ts, prev, new, reason}]
    scan_history: List[dict] = field(default_factory=list)  # archived scan summaries
    decision_journal: List[dict] = field(default_factory=list)  # append-only: why bought/sold/held
    virtual_book: Dict[str, dict] = field(default_factory=dict)  # F8: unbought YES picks, marked to market
    scan_matrix: dict = field(default_factory=dict)  # 🎹 full scan hit-map (overwritten each scan)
    momentum_shortlist: dict = field(default_factory=dict)  # momentum pass's own record (audit S-11/S-13)
    rotation_report: dict = field(default_factory=dict)  # why-no-buy: the last rotations' per-category record (owner 2026-10-21)
    strategy_batch: dict = field(default_factory=dict)  # bounded dated owner requests; never replayed on boot
    trigger_watch: dict = field(default_factory=dict)  # ⚡ owner's trigger-layer daily result (display+watchlist only)
    news_watch: dict = field(default_factory=dict)     # 📰 news verdict per stock (display only, never blocks)
    universe_batch: dict = field(default_factory=dict)  # 📦 this week's liquidity batch: what came in/out (owner ask 2026-09-04)
    universe_ledger: List[dict] = field(default_factory=list)  # 📒 per-name moves {ts, ticker, move, turnover, rank, reason} — owner 2026-10-11 item 15; capped UNIVERSE_LEDGER_CAP
    breadth_store: dict = field(default_factory=dict)  # F3: full-store breadth reading {pct, sample, asof} the A3 gate prefers over the noisy bucket sample
    market_gap: dict = field(default_factory=dict)  # index vs the median stock (trading/market_gap.py), written by the momentum pass; display only
    breadth_today: dict = field(default_factory=dict)  # the day's scan-bucket breadth, computed once by the first pass that CAN (momentum pulls 2y; the other four pull 6mo and cannot see a 200DMA) and reused by the rest — one market reading per day, not one per mode
    option_chain: dict = field(default_factory=dict)   # Node 8: daily chain snapshot {asof, rows, history} (display/triggers only; needs the daily login)
    register_market: dict = field(default_factory=dict)  # Node 10: nightly full-store register market view {asof, sample, rows} (/register reads, never computes)
    damage_store: dict = field(default_factory=dict)     # Node 9: canonical tail_down3_5d reading from the scan panel (FII-08/09 read it; IFR journals it beside its own)
    pending_orders: List[dict] = field(default_factory=list)  # owner limit orders (day validity)
    filings: List[dict] = field(default_factory=list)  # matched exchange announcements (held+watch)
    # Daily loss-halt baseline. Persisted so a mid-day Render restart cannot
    # silently re-baseline the kill switch (RiskState is rebuilt on every boot).
    risk_day: Optional[str] = None            # ISO date the baseline belongs to
    risk_day_equity: float = 0.0              # equity the -2% halt measures from
    risk_day_killed: bool = False             # switch tripped today? (survives restart)
    danger_alerts_start: Optional[str] = None  # danger layer mode-C start date (owner order 2026-08-11)
    # XR-060 follow-up: which tickers the danger layer has already acted on
    # today. It used to be read back out of the decision journal, which is
    # byte-capped, so on a book of ~56 names one pass overflowed the cap and
    # four positions lost their guard and were half-sold again every pass.
    danger_acted: dict = field(default_factory=dict)   # {"day": iso, "tickers": [...]}
    # Row S22 (EXR-04): the app's own copies of held stocks' stored closes
    # taken BEFORE a split/bonus ex-date ("copies", keyed SYMBOL|ex-date) and
    # the state of each holding's history basis ("state"). Persisted both ways.
    history_basis: dict = field(default_factory=dict)
    # Owner one-time orders run from the back end (16 Dec 2026: sell every
    # holding up 5% or more, once). Each order's record lives on the book so
    # the sales and the "done" mark are saved together. Persisted both ways.
    owner_orders: dict = field(default_factory=dict)
    # Owner order 2026-07-30: the starting_capital this book's cash has been
    # synced to. Changing Starting Capital in Settings now really adds/removes
    # cash (journaled CAPITAL_ADJUST) instead of doing nothing to a live book.
    capital_base: float = 0.0
    # AUDIT FIX C11 (2026-08-09): the 2-losses-in-a-day halt was memory-only —
    # a mid-day Render restart forgot it on exactly the day it exists for.
    loss_day: Optional[str] = None
    loss_count: int = 0
    # Owner order 2026-10-21: the day's losing strategy exits PER CATEGORY
    # ({category: count}), so the per-category halt survives a restart too.
    loss_by_category: dict = field(default_factory=dict)
    # Drawdown governor peak (2026-07-31). DrawdownGovernor was rebuilt on
    # every boot with peak_equity=0, so after any Render restart the measured
    # drawdown was 0 and the governor's throttles/halts were disabled until a
    # new peak formed. Persisting the peak makes the governor survive restarts.
    dd_peak_equity: float = 0.0
    # The drawdown level whose ladder cut already ran (owner order 2026-10-02):
    # each level cuts ONCE. Persisted, or a restart would cut the same level
    # again on its first pass.
    dd_cut_level: str = "normal"
    # AUD-001: original cut quota and eligible position identities while
    # quotes are incomplete. Saved with the book, never recomputed smaller
    # from its remainder on the next refresh.
    dd_cut_pending: dict = field(default_factory=dict)
    mark_snapshot: dict = field(default_factory=dict)
    last_save: Optional[str] = None
    # Process-local acknowledgement state; a configured durable store supplies
    # its own fresh-start probe. Never restore a green flag from an old JSON file.
    save_error: Optional[str] = field(default=None, init=False, repr=False)
    _entry_probe: Optional[Callable] = field(default=None, init=False, repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def entry_block_reason(self) -> Optional[str]:
        if self.save_error:
            return "portfolio_save_failed"
        return self._entry_probe() if self._entry_probe else None

    @classmethod
    def fresh(cls, cfg: Config) -> "Portfolio":
        p = cls(cfg=cfg, cash=cfg.starting_capital,
                capital_base=cfg.starting_capital)
        return p

    def sync_capital(self, cfg: Config) -> Optional[str]:
        """Make the book's cash follow cfg.starting_capital (owner order
        2026-07-30). Adds/removes the DELTA so the P&L history stays real —
        never a reset. The drawdown peak and the day's start are scaled with
        the book (row S24). Journaled CAPITAL_ADJUST; a withdrawal that would
        push cash below zero is refused and journaled CAPITAL_ADJUST_BLOCKED.
        Idempotent via capital_base. Returns a note when something changed."""
        target = float(cfg.starting_capital)
        # Every Settings save comes through here on the event loop: with no
        # change to make it must not wait for a save that holds the book lock.
        if abs(target - float(self.capital_base or 0.0)) < 0.5:
            return None
        # Row S24: one block under the book lock. An owner sale takes no mode
        # lock, so without this its cash could be lost between the read and
        # the write, or its save could land between the baselines and the cash
        # and a restart would then apply this change a second time.
        with self._lock:
            delta = target - float(self.capital_base or 0.0)
            if abs(delta) < 0.5:
                return None
            if self.cash + delta < 0:
                self.decision_journal.append({
                    "ts": datetime.utcnow().isoformat(),
                    "action": "CAPITAL_ADJUST_BLOCKED",
                    "detail": (f"Capital {self.capital_base:,.0f} -> {target:,.0f} "
                               f"needs {-delta:,.0f} out but free cash is only "
                               f"{self.cash:,.0f}. Sell first, then retry."),
                })
                return None
            now = datetime.utcnow().isoformat()
            moved = self._rebase_for_capital(delta, now)
            self.cash += delta
            old = self.capital_base
            self.capital_base = target
            note = (f"Paper capital {old:,.0f} -> {target:,.0f} "
                    f"({'+' if delta >= 0 else ''}{delta:,.0f} cash). ")
            self.decision_journal.append({
                "ts": now,
                "action": "CAPITAL_ADJUST",
                "detail": note + f"Cash now {self.cash:,.0f}.",
                "cash_after": round(self.cash, 2),
                "baselines_moved": moved,
            })
            return note

    def _rebase_for_capital(self, delta: float, now_iso: str) -> dict:
        """Row S24 (EXR-07 / XR-058): the owner putting cash in or taking it
        out is not a gain or a loss, but the drawdown ladder and the daily
        loss rule read a PERCENTAGE of a remembered total. So both remembered
        totals are scaled with the book: the percentage each rule reads is the
        same just after the change as just before. Called before the cash
        moves, under the book lock.

        Moving them by the same rupees (the rule of 2 Oct 2026) did not do
        that: peak 5.50 Cr and book 5.00 Cr is -9.1%; take 1 Cr out and
        4.50 / 4.00 reads -11.1%, which sells half the holdings.

        The next day's start is read from the last equity point, so one point
        is added: the last real reading plus the cash moved."""
        total = self.equity({})
        factor = (total + delta) / total if total > 0 and total + delta > 0 else None
        moved = {}
        for name in ("dd_peak_equity", "risk_day_equity"):
            was = float(getattr(self, name, 0.0) or 0.0)
            if was <= 0:
                continue
            new = was * factor if factor is not None else max(0.0, was + delta)
            setattr(self, name, new)
            moved[name] = {"from": round(was, 2), "to": round(new, 2)}
        if self.add_flow_point(delta, now_iso):
            moved["equity_point"] = round(self.equity_history[-1][1], 2)
        return moved

    def add_flow_point(self, delta: float, now_iso: str, booked_at=None) -> bool:
        """Row S24: the last equity reading, restated for cash that moved
        without a trade. The daily loss rule starts the next day from the last
        point; without this one the moved cash reads as that day's result. No
        history yet = nothing to restate. One point per moment: a correction
        of several trades in one tap keeps one."""
        with self._lock:
            if not self.equity_history:
                return False
            stamp, last = self.equity_history[-1]
            try:
                value = float(last) + float(delta)
            except (TypeError, ValueError):
                return False
            if value != value or value <= 0:
                return False
            if stamp == now_iso:
                self.equity_history[-1] = (now_iso, value)
            else:
                self.equity_history.append((now_iso, value))
            self.cash_moves = [*self.cash_moves[-49:], [now_iso, float(delta), str(booked_at) if booked_at else None]]
            return True

    def equity(self, prices: Dict[str, float]) -> float:
        # Row S12 (owner 8 Dec, "Sell anytime"): an owner sale moves cash and
        # the position together under the book lock while an exit pass may be
        # reading. Read both under the same lock, or a sale landing between
        # the two reads shows the book a whole position lower (the daily kill
        # switch reads this number).
        with self._lock:
            return self.cash + self.deployed_value(prices)

    def deployed_value(self, prices: Dict[str, float]) -> float:
        from .portfolio_marks import valuation_price
        with self._lock:
            held = list(self.positions.values())
        return sum(p.qty * valuation_price(p, prices) for p in held)

    # ---------- persistence ----------

    def _state_path(self) -> str:
        os.makedirs(self.cfg.state_dir, exist_ok=True)
        return os.path.join(self.cfg.state_dir, "portfolio.json")

    def snapshot(self) -> dict:
        """The whole book as one plain dict — exactly what save() writes.

        XR-070 pulled this out of save() so a book can be filed away
        without being saved as the live one. It does NOT trim the journal
        or the capped histories; save() still does that first, so a
        snapshot taken on its own is the book as it stands.
        """
        with self._lock:
            return {
            "cash": self.cash,
            "positions": {k: v.to_dict() for k, v in self.positions.items()},
            "trades": [t.to_dict() for t in self.trades],
            "equity_history": self.equity_history,
            "last_scan": self.last_scan,
            "last_scan_live": self.last_scan_live,
            "cash_moves": self.cash_moves,
            "last_scan_picks": self.last_scan_picks,
            "last_scan_skipped": self.last_scan_skipped,
            "intraday_data_status": self.intraday_data_status,
            "cost_dp_days": self.cost_dp_days,
            "closed_history_policy": self.closed_history_policy,
            "book_true_up": self.book_true_up,

            "validation_state": self.validation_state,
            "validation_pending": self.validation_pending,
            "last_scan_opened": self.last_scan_opened,
            "last_regime": self.last_regime,
            "last_ifr_fire_date": self.last_ifr_fire_date,
            "last_ifr_ratio_fire_date": self.last_ifr_ratio_fire_date,
            "regime_history": self.regime_history[-200:],  # cap
            "scan_history": self.scan_history[-500:],      # cap
            "decision_journal": self.decision_journal,     # recent tail (full trail in Mongo journal_archive)
            "virtual_book": self.virtual_book,             # F8 shadow book of unbought YES picks
            "scan_matrix": self.scan_matrix,               # 🎹 one scan's hit-map, fixed size
            "momentum_shortlist": self.momentum_shortlist,  # momentum pass record (S-11/S-13)
            "rotation_report": self.rotation_report,       # why-no-buy record (owner 2026-10-21)
            "strategy_batch": self.strategy_batch,
            "trigger_watch": self.trigger_watch,           # ⚡ trigger-layer daily result
            "news_watch": self.news_watch,                 # 📰 news verdict per stock
            "universe_batch": self.universe_batch,         # 📦 weekly batch details
            "universe_ledger": self.universe_ledger[-UNIVERSE_LEDGER_CAP:],  # 📒 per-name moves
            "breadth_store": self.breadth_store,           # F3 full-store breadth
            "breadth_today": self.breadth_today,           # the day's shared bucket reading
            "market_gap": self.market_gap,                 # index vs median stock (display)
            "option_chain": self.option_chain,             # Node 8 chain snapshot
            "register_market": self.register_market,       # Node 10 precompute
            "damage_store": self.damage_store,             # Node 9 canonical damage
            "pending_orders": self.pending_orders[-200:],  # owner limit orders, capped
            "filings": self.filings[:100],                 # matched announcements, capped
            "risk_day": self.risk_day,                     # daily kill-switch baseline date
            "risk_day_equity": self.risk_day_equity,       # ...and the equity it measures from
            "risk_day_killed": self.risk_day_killed,       # tripped-today flag
            "danger_alerts_start": self.danger_alerts_start,  # danger layer C->B clock
            "danger_acted": self.danger_acted,
            "history_basis": self.history_basis,   # row S22 pre-ex copies + state
            "owner_orders": self.owner_orders,     # one-time owner orders (16 Dec)
            "capital_base": self.capital_base,   # capital the cash is synced to
            "dd_peak_equity": self.dd_peak_equity,  # drawdown-governor peak
            "dd_cut_level": self.dd_cut_level,      # ladder level already cut
            "dd_cut_pending": self.dd_cut_pending,
            "mark_snapshot": self.mark_snapshot,
            "loss_day": self.loss_day,               # 2-loss halt state
            "loss_count": self.loss_count,
            "loss_by_category": self.loss_by_category,  # per-category losers today
            "last_save": datetime.utcnow().isoformat(),
            }

    def save(self) -> bool:
        with self._lock:
            # Bound RAM: keep only the recent tail. Overflow is archived to the
            # durable Mongo journal_archive by the web/state save wrapper BEFORE
            # this runs, so nothing is lost — the full trail lives in Mongo.
            cut = tail_start(self.decision_journal, JOURNAL_RAM_CAP, JOURNAL_BYTES_CAP)
            if cut:
                notify_journal_trim(self.decision_journal[:cut])
            if cut and spill_journal(self, self.decision_journal[:cut]):
                self.decision_journal = self.decision_journal[cut:]
            self.scan_history = self.scan_history[-SCAN_HISTORY_RAM_CAP:]
            self.regime_history = self.regime_history[-REGIME_HISTORY_RAM_CAP:]
            self.equity_history = self.equity_history[-EQUITY_HISTORY_RAM_CAP:]
            data = self.snapshot()
            with open(self._state_path(), "w") as f:
                json.dump(data, f, indent=2)
            self.last_save = data["last_save"]
            return True

    @classmethod
    def load_or_fresh(cls, cfg: Config) -> "Portfolio":
        path = os.path.join(cfg.state_dir, "portfolio.json")
        if not os.path.exists(path):
            return cls.fresh(cfg)
        try:
            with open(path) as f:
                data = json.load(f)
            p = cls(cfg=cfg, cash=float(data.get("cash", cfg.starting_capital)))
            p.positions = {
                k: PaperPosition.from_dict(v) for k, v in data.get("positions", {}).items()
            }
            p.trades = [ClosedTrade.from_dict(t) for t in data.get("trades", [])]
            p.equity_history = list(data.get("equity_history", []))
            p.last_scan = data.get("last_scan")
            p.last_scan_live = data.get("last_scan_live")
            p.cash_moves = list(data.get("cash_moves") or [])
            p.last_scan_picks = list(data.get("last_scan_picks", []))
            p.last_scan_skipped = list(data.get("last_scan_skipped", []))
            p.intraday_data_status = dict(data.get("intraday_data_status", {}) or {})
            p.cost_dp_days = dict(data.get("cost_dp_days", {}) or {})
            p.closed_history_policy = dict(data.get("closed_history_policy", {}) or {})
            p.book_true_up = dict(data.get("book_true_up", {}) or {})
            from .history_retention import retain
            try:
                p.trades = retain(p.trades, p.closed_history_policy)
            except ValueError:
                log.error('Invalid closed-history policy; financial book retained for review')

            p.validation_state = dict(data.get("validation_state", {}) or {})
            p.validation_pending = dict(data.get("validation_pending", {}) or {})
            p.last_scan_opened = list(data.get("last_scan_opened", []))
            p.last_regime = data.get("last_regime")
            p.last_ifr_fire_date = data.get("last_ifr_fire_date")
            p.last_ifr_ratio_fire_date = data.get("last_ifr_ratio_fire_date")
            p.regime_history = list(data.get("regime_history", []))
            p.scan_history = list(data.get("scan_history", []))
            p.decision_journal = list(data.get("decision_journal", []))
            p.virtual_book = dict(data.get("virtual_book", {}))
            p.scan_matrix = dict(data.get("scan_matrix", {}))
            p.momentum_shortlist = dict(data.get("momentum_shortlist", {}) or {})
            p.rotation_report = dict(data.get("rotation_report", {}) or {})
            p.strategy_batch = dict(data.get("strategy_batch", {}) or {})
            p.trigger_watch = dict(data.get("trigger_watch", {}))
            p.news_watch = dict(data.get("news_watch", {}))
            p.universe_batch = dict(data.get("universe_batch", {}) or {})
            p.universe_ledger = list(data.get("universe_ledger", []) or [])
            p.breadth_store = dict(data.get("breadth_store", {}))
            p.breadth_today = dict(data.get("breadth_today", {}) or {})
            p.market_gap = dict(data.get("market_gap", {}) or {})
            p.option_chain = dict(data.get("option_chain", {}))
            p.register_market = dict(data.get("register_market", {}))
            p.damage_store = dict(data.get("damage_store", {}) or {})
            p.pending_orders = list(data.get("pending_orders", []))
            p.filings = list(data.get("filings", []))
            p.risk_day = data.get("risk_day")
            p.risk_day_equity = float(data.get("risk_day_equity", 0.0) or 0.0)
            p.risk_day_killed = bool(data.get("risk_day_killed", False))
            p.danger_alerts_start = data.get("danger_alerts_start")
            p.danger_acted = data.get("danger_acted") or {}
            p.history_basis = dict(data.get("history_basis") or {})
            p.owner_orders = dict(data.get("owner_orders") or {})
            # Legacy books predate capital_base. Owner order 2026-08-30
            # ("remove the 25 Lacs thing from the entire history"): the
            # fallback is the CURRENT configured capital, so a file with no
            # capital_base is treated as already synced. That also stops the
            # old fallback from injecting a phantom capital delta into cash
            # on any book that never actually started at the superseded
            # figure — the migration this once served ran in July 2026.
            p.capital_base = float(data.get("capital_base", 0.0)
                                   or cfg.starting_capital)
            p.dd_peak_equity = float(data.get("dd_peak_equity", 0.0) or 0.0)
            p.dd_cut_level = str(data.get("dd_cut_level") or "normal")
            p.dd_cut_pending = dict(data.get("dd_cut_pending") or {})
            p.mark_snapshot = dict(data.get("mark_snapshot") or {})
            p.loss_day = data.get("loss_day")
            p.loss_count = int(data.get("loss_count", 0) or 0)
            p.loss_by_category = {str(k): int(v) for k, v in
                                  (data.get("loss_by_category") or {}).items()}
            p.last_save = data.get("last_save")
            return p
        except Exception as e:
            # AUDIT FIX C12 (2026-08-09): a corrupt/unparseable state file
            # used to SILENTLY return a fresh book — positions and trades
            # gone at the JSON layer with no log, no journal, no evidence.
            # Now: the corrupt file is quarantined next to the new one, the
            # reset is journaled (and pushed — CORRUPT_STATE_RESET is a push
            # action), and Mongo hydration can still repair the book after.
            log.error("portfolio state file corrupt (%s) — quarantining and "
                      "starting fresh; Mongo hydrate may still restore", e)
            try:
                from datetime import datetime as _dt
                stamp = _dt.utcnow().strftime("%Y%m%dT%H%M%S")
                os.replace(path, path + f".corrupt-{stamp}")
            except OSError:
                pass
            fresh = cls.fresh(cfg)
            fresh.decision_journal.append({
                "ts": datetime.utcnow().isoformat(),
                "action": "CORRUPT_STATE_RESET",
                "err": f"{type(e).__name__}: {str(e)[:120]}",
                "why": ("portfolio.json was unreadable — quarantined as "
                        ".corrupt-*, fresh book started. If Mongo is "
                        "connected the real book hydrates over this."),
            })
            return fresh

    def reset(self) -> None:
        # Journal the reset itself, then clear trading state.
        # decision_journal / regime_history / scan_history are NEVER cleared —
        # full audit trail survives resets (user rule: nothing deleted).
        self.decision_journal.append({
            "ts": datetime.utcnow().isoformat(),
            "action": "RESET",
            "detail": f"Portfolio reset. {len(self.positions)} open positions and "
                      f"{len(self.trades)} closed trades archived in journal before clear.",
        })
        self.cash = self.cfg.starting_capital
        self.capital_base = self.cfg.starting_capital
        self.positions = {}
        self.mark_snapshot = {}
        self.trades = []
        self.equity_history = []
        self.last_scan = None
        self.last_scan_live = None
        self.cash_moves = []
        self.last_scan_picks = []
        self.last_scan_skipped = []
        self.intraday_data_status = {}
        self.cost_dp_days = {}
        # SEQ-11: a reset starts another observation period. Pending evidence
        # from the previous book must still export, never be erased here.
        self.validation_state = {"seen": self.validation_state.get("seen", [])}
        self.last_scan_opened = []
        self.scan_matrix = {}
        self.momentum_shortlist = {}
        self.save()
