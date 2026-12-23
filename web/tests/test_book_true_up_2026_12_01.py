"""Owner book true-up, owner order 2026-12-01 (night): the results the Closed
Trades list does not show must not stay in the cash ("it should not exist
anywhere ... remove that all"), the worst half of the losing Intraday trades
leaves the list ("50% from booked and lose only not even profit one"), and
"no rules for money and buying selling or anything change".

Pinned: what is removed and what is not, the cash identity afterwards (Total
now = capital + Booked P&L + Open P&L), the order of writes and that every
retry gives the same answer and never takes a second "worst half".
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

import pytest

from trading import fees
from trading.config import Config
from trading.history_retention import approved_ids, fingerprint
from trading.paper import ClosedTrade, PaperPosition, Portfolio
from web import db, market_panels as mp, state

BASE = 10_00_000.0
DAY = datetime(2026, 11, 24, 6, 0)          # a closed trade's exit, naive UTC
OLD_IDS = ["a" * 64, "b" * 64]              # stand-ins for the 20 Nov removals


def _trade(t, net, mode, *, exit_=DAY, qty=10, entry=100.0):
    return ClosedTrade(ticker=t, qty=qty, entry_date=exit_ - timedelta(hours=2),
                       exit_date=exit_, entry_price=entry,
                       exit_price=entry + net / qty, gross_pnl=net, costs=0.0,
                       net_pnl=net, reason="STOP_LOSS" if net < 0 else "TAKE_PROFIT",
                       sector="IT", entry_score=70.0, reasoning="fixture", mode=mode)


def _position(t, qty, entry, *, fee=20.0, paid=True, day="2026-11-20"):
    pos = PaperPosition(ticker=t, qty=qty, entry_price=entry,
                        entry_date=datetime(2026, 11, 20, 4, 0), sector="IT",
                        peak_price=entry, entry_score=70.0, reasoning="fixture",
                        mode="nifty200_momentum")
    pos.cost_basis = {"orders": [{"id": t + "-1", "qty": qty, "remaining_qty": float(qty),
                                  "price": entry, "date_ist": day,
                                  "product": "delivery", "fee": {"total": fee},
                                  "remaining_fee": fee, "intraday_fee": fee,
                                  "remaining_intraday_fee": fee, "cash_paid": paid}]}
    return pos


class _Store:
    """The few database calls the true-up makes, held in memory."""

    def __init__(self, monkeypatch, *, policy_ok=True, selection_ok=True):
        self.settings = {"default": {}, "migrations": {}}
        self.policy = {"version": 1, "removed_fingerprints": list(OLD_IDS),
                       "note": "20 Nov owner cleanup"}
        self.saved = None
        self.policy_ok, self.selection_ok = policy_ok, selection_ok
        monkeypatch.setattr(db, "is_connected", lambda: True)
        monkeypatch.setattr(db, "load_settings",
                            lambda doc_id="default": dict(self.settings.get(doc_id, {})))
        monkeypatch.setattr(db, "load_settings_strict",
                            lambda doc_id="default": dict(self.settings.get(doc_id, {})))
        monkeypatch.setattr(db, "recovered_pending", lambda: False)
        monkeypatch.setattr(db, "save_settings", self._save_settings)
        monkeypatch.setattr(db, "closed_history_policy", lambda: dict(self.policy))
        monkeypatch.setattr(db, "save_closed_history_policy", self._save_policy)
        monkeypatch.setattr(db, "load_portfolio", lambda *a, **k: self.saved)

    def _save_settings(self, d, doc_id="default"):
        if doc_id == "migrations" and not self.selection_ok:
            return
        self.settings.setdefault(doc_id, {}).update(d)

    def _save_policy(self, policy):
        approved_ids(policy)
        if not self.policy_ok:
            return False
        self.policy = dict(policy)
        return True

    def attach(self, p):
        def _save():
            self.saved = {"cash": p.cash, "trades": [t.to_dict() for t in p.trades],
                          "book_true_up": dict(p.book_true_up)}
            return True
        p.save = _save
        return p


def _book(older_result=-9_000.0):
    """Capital 10 L: momentum +6,000 listed; Intraday losers -300 / -200 / -100
    and a +50 winner, plus a -500 loser closed AFTER the order (2 Dec); one
    open position (10 x 100) whose Rs 20 buy charge was paid at purchase; and
    `older_result` already in the cash for trades no longer listed."""
    cfg = Config()
    p = Portfolio.fresh(cfg)
    p.capital_base = BASE
    p.trades = [
        _trade("MOM.NS", 6_000.0, "nifty200_momentum"),
        _trade("I1.NS", -300.0, "intraday"),
        _trade("I2.NS", -200.0, "intraday"),
        _trade("I3.NS", -100.0, "intraday"),
        _trade("I4.NS", 50.0, "intraday"),
        _trade("LATE.NS", -500.0, "intraday", exit_=datetime(2026, 12, 2, 5, 0)),
    ]
    p.positions = {"A.NS": _position("A.NS", 10, 100.0)}
    listed = sum(t.net_pnl for t in p.trades)
    p.cash = BASE + listed + older_result - 10 * 100.0 - 20.0
    p.equity_history = [("2026-11-28T10:00:00", 9_90_000.0), ("2026-11-30T10:00:00", 9_91_000.0)]
    p.dd_peak_equity, p.risk_day, p.risk_day_equity = 10_02_000.0, "2026-11-30", 9_91_000.0
    p._durable_book_loaded = True
    return cfg, p


def test_the_worst_half_of_losing_intraday_trades_leaves_and_the_cash_trues_up(monkeypatch):
    store = _Store(monkeypatch)
    cfg, p = _book()
    store.attach(p)
    rec = state._migrate_book_true_up(cfg, p)
    assert rec is not None
    left = {t.ticker for t in p.trades}
    # worst half of the 3 losers closed by 1 Dec, rounded up = I1 and I2;
    # the winner, the smallest loser and the trade closed after the order stay
    assert left == {"MOM.NS", "I3.NS", "I4.NS", "LATE.NS"}
    assert rec["intraday_removed"] == 2 and rec["intraday_removed_loss"] == -500.0
    # Total now = capital + Booked P&L (listed) + Open P&L, to the rupee
    assert p.cash == pytest.approx(BASE + sum(t.net_pnl for t in p.trades) - 1_000.0)
    assert rec["adjustment"] == pytest.approx(9_000.0 + 500.0 + 20.0)
    assert rec["charges_moved_to_sale"] == 20.0
    assert rec["older_removed_and_other"] == pytest.approx(9_000.0)
    # the paid buy charge now waits for the sale
    assert p.positions["A.NS"].cost_basis["orders"][0]["cash_paid"] is False
    # removal list: the 20 Nov ones kept, the two new ones added, the note kept
    ids = approved_ids(store.policy)
    assert set(OLD_IDS) <= ids and len(ids) == 4
    assert store.policy["note"] == "20 Nov owner cleanup"
    assert store.policy["intraday_worst_half_removed"]["n"] == 2
    assert store.settings["migrations"][state.BOOK_TRUE_UP_MARKER]["cash_after"] == p.cash
    assert [j["action"] for j in p.decision_journal].count("OWNER_BOOK_TRUE_UP") == 1


def test_the_dashboard_identity_balances_after_the_true_up(monkeypatch):
    store = _Store(monkeypatch)
    cfg, p = _book()
    store.attach(p)
    before = mp.fund_summary(p, cfg, {"A.NS": 112.0}, kinds=["live"] * 1)
    assert before["reconcile"]["other"] == pytest.approx(-9_000.0 - 20.0)
    state._migrate_book_true_up(cfg, p)
    f = mp.fund_summary(p, cfg, {"A.NS": 112.0}, kinds=["live"] * 1)
    assert f["reconcile"]["other"] == pytest.approx(0.0, abs=0.01)
    assert f["equity"] == pytest.approx(BASE + f["reconcile"]["listed_booked"] + f["pnl"])
    # today's cash line names the correction, so it still adds up
    walk = f["trail"]
    assert walk["adjust"] == pytest.approx(9_520.0)
    assert walk["start_cash"] + walk["back"] - walk["spent"] + walk["adjust"] == pytest.approx(f["cash"])
    # the journal in memory is trimmed through the day; the stamp is not
    p.decision_journal.clear()
    assert mp.fund_summary(p, cfg, {"A.NS": 112.0}, kinds=["live"] * 1)["trail"]["adjust"] == pytest.approx(9_520.0)


def test_a_retry_never_takes_a_second_worst_half(monkeypatch):
    store = _Store(monkeypatch, policy_ok=False)
    cfg, p = _book()
    store.attach(p)
    first = state._migrate_book_true_up(cfg, p)              # removal list refused
    assert first is not None and state.BOOK_TRUE_UP_LAST["state"] == "pending"
    assert state.BOOK_TRUE_UP_MARKER not in store.settings["migrations"]
    cash_after_first = p.cash
    assert {t.ticker for t in p.trades} == {"MOM.NS", "I3.NS", "I4.NS", "LATE.NS"}
    store.policy_ok = True
    rec = state._migrate_book_true_up(cfg, p)               # next boot: list only
    assert rec is None and state.BOOK_TRUE_UP_LAST["state"] == "done"
    assert state.BOOK_TRUE_UP_MARKER in store.settings["migrations"]
    # same book: I3 (now the worst remaining loser) is NOT taken
    assert {t.ticker for t in p.trades} == {"MOM.NS", "I3.NS", "I4.NS", "LATE.NS"}
    assert p.cash == cash_after_first
    assert [j["action"] for j in p.decision_journal].count("OWNER_BOOK_TRUE_UP") == 1
    assert state._migrate_book_true_up(cfg, p) is None       # marker: never again


def test_an_unstored_selection_changes_nothing(monkeypatch):
    store = _Store(monkeypatch, selection_ok=False)
    cfg, p = _book()
    store.attach(p)
    cash, n = p.cash, len(p.trades)
    assert state._migrate_book_true_up(cfg, p) is None
    assert (p.cash, len(p.trades), store.saved) == (cash, n, None)
    assert p.positions["A.NS"].cost_basis["orders"][0]["cash_paid"] is True


def test_a_correction_too_large_or_a_broken_figure_changes_nothing(monkeypatch):
    store = _Store(monkeypatch)
    cfg, p = _book(older_result=-2_00_000.0)                 # 20% of capital
    store.attach(p)
    cash = p.cash
    assert state._migrate_book_true_up(cfg, p) is None
    assert p.cash == cash and store.saved is None and store.policy["removed_fingerprints"] == OLD_IDS
    store2 = _Store(monkeypatch)
    cfg, p = _book()
    p.trades[0].net_pnl = math.nan
    store2.attach(p)
    cash = p.cash
    with pytest.raises(ValueError):
        state._migrate_book_true_up(cfg, p)
    assert p.cash == cash and store2.saved is None


def test_no_database_changes_nothing(monkeypatch):
    monkeypatch.setattr(db, "is_connected", lambda: False)
    cfg, p = _book()
    cash = p.cash
    assert state._migrate_book_true_up(cfg, p) is None and p.cash == cash


def test_a_charge_moved_to_the_sale_is_taken_at_the_sale_once():
    """After the true-up the cash identity holds trade by trade: selling the
    position moves cash by exactly that trade's result, charge included."""
    when = datetime(2026, 11, 20, 4, 0)
    basis = fees.new_basis(10, 100.0, "nifty200_momentum", when, "TCS.NS", sector="IT")
    fee = basis["orders"][0]["fee"]["total"]
    basis["orders"][0]["cash_paid"] = False                   # what the true-up does
    pos = _position("TCS.NS", 10, 100.0)
    pos.cost_basis = basis
    cfg = Config()
    p = Portfolio.fresh(cfg)
    ev, _basis, _dp = fees.prepare_exit(p, pos, 10, 112.0, datetime(2026, 11, 25, 6, 0), cfg)
    net = 10 * (112.0 - 100.0) - ev["total"]
    assert ev["deferred_entry_charge"] == pytest.approx(fee)
    assert ev["cash_credit"] - 10 * 100.0 == pytest.approx(net)


def test_the_trade_check_stops_marking_a_worst_half_once_it_was_removed():
    from web import exit_rule_check as erc
    trades = [_trade("I3.NS", -100.0, "intraday"), _trade("I5.NS", -80.0, "intraday")]
    before = erc.losing_intraday(trades)
    assert before["n_worst_half"] == 1
    after = erc.losing_intraday(trades, removed={"at": "2026-12-02T03:00:00", "n": 2,
                                                 "net_pnl": -500.0})
    assert after["n_worst_half"] == 0 and not any(r["worst_half"] for r in after["rows"])
    assert after["removed"]["n"] == 2
    assert [fingerprint(t) for t in erc.worst_half_losers(trades)] == [fingerprint(trades[0])]


def test_the_boot_runs_the_true_up_after_the_capital_sync():
    import ast
    import inspect
    def calls(f):
        fn = ast.parse(inspect.getsource(f)).body[0]
        return [ast.unparse(n.func) for n in sorted(
            (n for n in ast.walk(fn) if isinstance(n, ast.Call)), key=lambda n: (n.lineno, n.col_offset))]
    order = [c for c in calls(state._bootstrap) if c in ("_patch_portfolio_save_to_mirror_mongo",
                                                         "_settle_book", "_migrate_book_true_up")]
    assert order == ["_patch_portfolio_save_to_mirror_mongo", "_settle_book", "_migrate_book_true_up"]
    assert "p.sync_capital" in calls(state._settle_book)


def test_charges_of_buys_after_1_dec_stay_paid_and_the_identity_still_holds(monkeypatch):
    """Owner, same night: no rule change - a buy after 1 Dec keeps paying its
    charge at purchase; only orders dated up to 1 Dec move to the sale."""
    store = _Store(monkeypatch)
    cfg, p = _book()
    p.positions["B.NS"] = _position("B.NS", 5, 200.0, fee=30.0, day="2026-12-02")
    p.cash -= 5 * 200.0 + 30.0
    store.attach(p)
    rec = state._migrate_book_true_up(cfg, p)
    assert p.positions["A.NS"].cost_basis["orders"][0]["cash_paid"] is False
    assert p.positions["B.NS"].cost_basis["orders"][0]["cash_paid"] is True
    assert rec["charges_moved_to_sale"] == 20.0 and rec["charges_still_paid_after_1_dec"] == 30.0
    f = mp.fund_summary(p, cfg, {"A.NS": 112.0, "B.NS": 210.0}, kinds=["live"] * 2)
    eq = f["equation"]
    assert eq["charges"] == pytest.approx(30.0) and eq["other"] == pytest.approx(0.0, abs=0.01)
    assert f["equity"] == pytest.approx(BASE + eq["booked"] + eq["open"] - eq["charges"])


def test_the_correction_never_reads_as_a_gain_or_a_loss(monkeypatch):
    store = _Store(monkeypatch)
    cfg, p = _book()
    store.attach(p)
    rec = state._migrate_book_true_up(cfg, p)
    adj = rec["adjustment"]
    assert [pt[1] for pt in p.equity_history] == [9_90_000.0 + adj, 9_91_000.0 + adj,
                                                  9_91_000.0 + adj]
    assert p.equity_history[-1][0] > p.equity_history[-2][0]   # a fresh point, new time
    assert p.dd_peak_equity == 10_02_000.0 + adj and p.risk_day_equity == 9_91_000.0 + adj


def test_a_book_overwritten_by_the_old_process_is_corrected_again_without_a_second_pick(monkeypatch):
    """A deploy: the new process corrected the book, the old process then
    saved its old copy (old cash, no stamp; its save already honoured the new
    removal list). The next start-up re-applies the SAME choice."""
    store = _Store(monkeypatch)
    cfg, p = _book()
    store.attach(p)
    first = state._migrate_book_true_up(cfg, p)
    cfg2, old = _book()                                      # the old copy
    from trading.history_retention import retain
    old.trades = retain(old.trades, store.policy)
    store.attach(old)
    rec = state._migrate_book_true_up(cfg2, old)
    assert rec is not None
    assert {t.ticker for t in old.trades} == {"MOM.NS", "I3.NS", "I4.NS", "LATE.NS"}
    assert old.cash == pytest.approx(first["cash_after"])
    # the split is labelled from the stored choice, not from what this copy held
    assert (rec["intraday_removed"], rec["intraday_removed_loss"]) == (2, -500.0)
    assert rec["older_removed_and_other"] == pytest.approx(9_000.0)


def test_a_book_not_loaded_from_the_database_waits(monkeypatch):
    store = _Store(monkeypatch)
    cfg, p = _book()
    p._durable_book_loaded = False
    store.attach(p)
    cash = p.cash
    assert state._migrate_book_true_up(cfg, p) is None
    assert p.cash == cash and store.saved is None
    assert state.BOOK_TRUE_UP_SELECTION not in store.settings["migrations"]
    assert state.BOOK_TRUE_UP_LAST["state"] == "pending"


def test_a_failed_settings_read_stops_it_instead_of_picking_again(monkeypatch):
    store = _Store(monkeypatch)
    cfg, p = _book()
    store.attach(p)
    def _boom(doc_id="default"):
        raise RuntimeError("settings read failed")
    monkeypatch.setattr(db, "load_settings_strict", _boom)
    cash = p.cash
    with pytest.raises(RuntimeError):
        state._migrate_book_true_up(cfg, p)
    assert p.cash == cash and store.saved is None


def test_a_correction_that_would_lower_the_cash_is_refused_and_shown(monkeypatch):
    store = _Store(monkeypatch)
    cfg, p = _book(older_result=+50_000.0)                   # cash ABOVE the identity
    store.attach(p)
    cash = p.cash
    assert state._migrate_book_true_up(cfg, p) is None
    assert p.cash == cash and store.saved is None
    assert state.BOOK_TRUE_UP_LAST["state"] == "refused"
    assert state.BOOK_TRUE_UP_REFUSED in store.settings["migrations"]
    assert [j["action"] for j in p.decision_journal].count("OWNER_BOOK_TRUE_UP_REFUSED") == 1


def test_a_save_that_fails_rolls_the_book_back(monkeypatch):
    store = _Store(monkeypatch)
    cfg, p = _book()
    p.save = lambda: False
    before = (p.cash, len(p.trades), list(p.equity_history), p.dd_peak_equity)
    assert state._migrate_book_true_up(cfg, p) is None
    assert (p.cash, len(p.trades), list(p.equity_history), p.dd_peak_equity) == before
    assert p.positions["A.NS"].cost_basis["orders"][0]["cash_paid"] is True
    assert not p.book_true_up and state.BOOK_TRUE_UP_LAST["state"] == "pending"
    assert "OWNER_BOOK_TRUE_UP" not in [j.get("action") for j in p.decision_journal]


def test_a_rolled_back_correction_leaves_no_journal_line_even_after_a_trim(monkeypatch):
    """The real save trims the journal from the FRONT before it can fail, so
    the line must be removed by identity, not by position."""
    store = _Store(monkeypatch)
    cfg, p = _book()
    p.decision_journal = [{"ts": "2026-11-30T04:00:00", "action": "SCAN", "i": i}
                          for i in range(5000)]
    def _save():
        p.decision_journal = p.decision_journal[1:]         # trimmed, then refused
        return False
    p.save = _save
    assert state._migrate_book_true_up(cfg, p) is None
    assert "OWNER_BOOK_TRUE_UP" not in [j.get("action") for j in p.decision_journal]


def test_no_database_at_start_up_shows_pending(monkeypatch):
    monkeypatch.setattr(db, "is_connected", lambda: False)
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    cfg, p = _book()
    assert state._migrate_book_true_up(cfg, p) is None
    assert state.BOOK_TRUE_UP_LAST["state"] == "pending"


def test_a_book_at_the_archive_cap_is_refused(monkeypatch):
    from trading.paper import TRADES_DOC_CAP
    store = _Store(monkeypatch)
    cfg, p = _book()
    p.trades = p.trades + [_trade(f"X{i}.NS", 1.0, "swing") for i in range(TRADES_DOC_CAP)]
    store.attach(p)
    cash = p.cash
    assert state._migrate_book_true_up(cfg, p) is None
    assert p.cash == cash and state.BOOK_TRUE_UP_LAST["state"] == "refused"


def test_the_trade_check_reads_the_book_stamp_while_the_list_is_unsaved(monkeypatch):
    from web.routes.positions import _intraday_removed
    store = _Store(monkeypatch, policy_ok=False)
    cfg, p = _book()
    store.attach(p)
    state._migrate_book_true_up(cfg, p)
    assert "intraday_worst_half_removed" not in (p.closed_history_policy or {})
    got = _intraday_removed(p)
    assert got["n"] == 2 and got["net_pnl"] == -500.0 and got["done_at"]
