"""Row S12 (owner 8 Dec, "Sell anytime"): the owner's sale buttons do not wait
for a running exit pass, so the pass must tolerate a holding the owner sold a
moment earlier - skip it, never stop the pass (the remaining stops, the kill
switch, the ladder and the save would be skipped with it)."""
from __future__ import annotations

import threading
from datetime import datetime

import pytest

from trading import quote_evidence as qe
from trading.paper import PaperPosition
from trading.tests.test_stop_overdue_2026_12_08 import NOW, _frame, _pos, eng  # noqa: F401 (fixture)


def _hold(e, ticker, **kw):
    pos = _pos(ticker=ticker, mode="swing", **kw)
    e.portfolio.positions[ticker] = pos
    e.portfolio.cash -= pos.qty * pos.entry_price
    return pos


def test_closing_a_name_no_longer_held_is_refused_by_name(eng):
    with pytest.raises(ValueError, match="position_gone"):
        eng._close("NOPE.NS", 100.0, "STOP_LOSS", datetime.utcnow())
    with pytest.raises(ValueError, match="position_gone"):
        eng._exit_half("NOPE.NS", 100.0, "DANGER", datetime.utcnow())


def test_the_exit_pass_goes_on_when_the_owner_sold_a_name_meanwhile(eng, monkeypatch):
    for t in ("A.NS", "B.NS", "C.NS"):
        _hold(eng, t)
        eng._frames[t] = _frame(94.0)            # Monday closed under the 95 stop (row S5)
        eng._live[t] = 97.0                      # sold by the full exit loop, not the early check
    real_close = eng._close
    sold = []

    def close(ticker, *a, **k):
        if ticker == "B.NS":
            # the owner's Sell lands between the loop's read and this booking
            eng.portfolio.positions.pop("B.NS", None)
        sold.append(ticker)
        return real_close(ticker, *a, **k)
    monkeypatch.setattr(eng, "_close", close)
    saves = []
    monkeypatch.setattr(eng.portfolio, "save", lambda *a, **k: saves.append(1) or True)
    eng.refresh()                                  # does not raise
    reasons = {t.ticker: t.reason for t in eng.portfolio.trades}
    assert reasons.get("A.NS") == "STOP_OVERDUE" and reasons.get("C.NS") == "STOP_OVERDUE"
    assert "B.NS" not in reasons and saves and "B.NS" in sold     # B reached its booking


def test_the_kill_switch_skips_a_name_the_owner_sold(eng, monkeypatch):
    for t in ("A.NS", "B.NS"):
        _hold(eng, t)
        eng._frames[t] = _frame(99.0)
        eng._live[t] = 99.0
    # trip the switch TODAY (a stale trip is cleared by the daily roll)
    eng.portfolio.risk_day = NOW.astimezone(__import__("datetime").timezone.utc).date().isoformat()
    eng.portfolio.risk_day_killed = True
    eng.risk.kill_switch = True
    monkeypatch.setattr(eng.risk, "check_kill_switch", lambda eq: True)
    monkeypatch.setattr(eng, "_risk_marks_ready", lambda *a, **k: True)
    real_fresh = eng._fresh_fill_price

    calls = []

    def fresh(ticker, *a, **k):
        calls.append(ticker)
        if ticker == "B.NS" and calls.count("B.NS") == 2:
            # the exit loop asked first; the owner's Sell lands during the kill
            # switch's own re-fetch
            eng.portfolio.positions.pop("B.NS", None)
        return real_fresh(ticker, *a, **k)
    monkeypatch.setattr(eng, "_fresh_fill_price", fresh)
    eng.refresh()
    assert calls.count("B.NS") == 2
    assert [t.ticker for t in eng.portfolio.trades if t.reason == "KILL_SWITCH"] == ["A.NS"]


def test_the_book_value_is_read_with_cash_and_holdings_together(eng):
    # Review round 2 (8 Dec): the earlier version held the book BEFORE the read
    # started, so the old unlocked code read both halves before the sale and
    # passed too. Here the reader is stopped between its two reads (cash read,
    # holdings not yet) and the owner's sale tries to land right there: without
    # the lock around both reads it lands, and a whole position goes missing.
    p = eng.portfolio
    _hold(eng, "A.NS")
    before = p.cash + 100 * 100.0
    real = p.deployed_value
    sold = threading.Event()

    def owner_sale():
        with p._lock:
            p.positions = {k: v for k, v in p.positions.items() if k != "A.NS"}
            p.cash += 100 * 100.0
        sold.set()

    def deployed_value(prices):                  # cash has just been read
        threading.Thread(target=owner_sale).start()
        sold.wait(0.5)                           # the sale lands now unless the book is held
        return real(prices)
    p.deployed_value = deployed_value
    try:
        got = p.equity({"A.NS": 100.0})
    finally:
        del p.deployed_value
    assert sold.wait(2) and "A.NS" not in p.positions      # the sale did land, afterwards
    assert abs(got - before) < 1e-6                 # never cash-before + holdings-after


def test_a_limit_fill_and_its_record_are_one_step_a_sale_cannot_split(tmp_path, monkeypatch):
    """Review round 2 (8 Dec): the owner's sale takes only the book lock; a sale
    landing after the limit order's open but before the order was marked filled
    made the fill raise, left the order open, and the next check bought the
    name again. The open and the order's record are now one step."""
    from trading import orders
    from trading.config import Config
    from trading.engine import TradingEngine
    from trading.paper import Portfolio
    monkeypatch.setenv("SB_IGNORE_MARKET_HOURS", "1")
    cfg = Config(state_dir=str(tmp_path))
    cfg.apply_mode_preset()
    p = Portfolio.fresh(cfg)
    monkeypatch.setattr(p, "save", lambda *a, **k: True)
    e = TradingEngine(cfg, p)
    o = orders.place_limit(p, ticker="LIM.NS", limit_price=100.0, qty=10, stop_pct=5, target_pct=10)
    real_open = e._open
    sale = {}

    def open_then_owner_sells(pick, qty, fill, now, cfg=None, **kw):
        real_open(pick, qty, fill, now, cfg=cfg, **kw)

        def sell():
            with p._lock:                        # the owner's Sell: book lock only
                e._close("LIM.NS", 99.0, "OWNER_SELL", datetime.utcnow())
            sale["done"] = True
        sale["thread"] = threading.Thread(target=sell)
        sale["thread"].start()
        sale["thread"].join(0.5)                 # lands now unless the fill holds the book
    monkeypatch.setattr(e, "_open", open_then_owner_sells)
    orders._fill(e, o, 99.0, datetime.utcnow())
    sale["thread"].join(5)
    assert sale.get("done")                                       # the sale landed, after
    assert o["status"] == "filled" and o["filled_qty"] == 10
    assert [j["action"] for j in p.decision_journal if j.get("order_id") == o["id"]][-1] == "OWNER_ORDER_FILLED"
    assert [t.reason for t in p.trades if t.ticker == "LIM.NS"] == ["OWNER_SELL"]
    # the sale waited for the fill's record-keeping: the sold holding already
    # carried the owner's tag (review round 3: without the lock, the sale
    # lands in the gap and the tag is never written)
    assert "owner_pick" in [t for t in p.trades if t.ticker == "LIM.NS"][0].tags
    monkeypatch.setattr("trading.quote_router.fetch_quotes", lambda *a, **k: {"LIM.NS": 99.0})
    assert orders.process_open_orders(e) == []                    # never bought again
    assert "LIM.NS" not in p.positions


def test_a_sale_replaces_the_holdings_dict_so_a_running_loop_is_never_disturbed(eng):
    for t in ("A.NS", "B.NS", "C.NS"):
        _hold(eng, t)
    seen = []
    for t, pos in eng.portfolio.positions.items():        # a pass iterating the book
        seen.append(t)
        if t == "A.NS":
            eng._close("B.NS", 100.0, "OWNER_SELL", datetime.utcnow())   # the owner's sale
    assert seen == ["A.NS", "B.NS", "C.NS"]                # no RuntimeError mid-loop
    assert "B.NS" not in eng.portfolio.positions


def test_a_rotation_sale_of_a_name_the_owner_sold_is_refused_by_name(eng):
    with pytest.raises(ValueError, match="position_gone"):
        eng._rotation_sell({"s": {"ticker": "NOPE.NS"}, "px": 100.0, "fund": {}}, {}, datetime.utcnow(),
                           [], 0.9, 0.0, [])


def test_the_valuation_pass_skips_a_name_the_owner_sold(eng):
    eng._valuation_retarget_one(None, "NOPE.NS", {}, datetime.utcnow().date(), datetime.utcnow())   # no KeyError


def test_a_scan_survives_the_owner_selling_a_name_it_just_bought(tmp_path, monkeypatch):
    # review of 8 Dec: the scan's bookkeeping read every opened name from the
    # book and raised KeyError when the owner had sold it straight away.
    from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine
    e = _scan_engine(tmp_path, monkeypatch)
    e.portfolio.positions.pop("OLD.NS", None)
    e.portfolio.cash = 50_000_000.0
    monkeypatch.setattr(e.portfolio, "save", lambda *a, **k: True)
    real_open = e._open

    def open_then_owner_sells(pick, *a, **k):
        real_open(pick, *a, **k)
        with e.portfolio._lock:               # the owner's Close all lands now
            e._close(pick["ticker"], 100.0, "OWNER_CLOSE_ALL", datetime.utcnow())
    monkeypatch.setattr(e, "_open", open_then_owner_sells)
    r = e.scan()                               # does not raise
    assert r.opened
    picks = {x["ticker"]: x for x in e.portfolio.last_scan_picks}
    for t in r.opened:
        assert picks[t]["decision_id"]         # the entry record, read from the closed trade
    assert e.portfolio.last_scan_opened == r.opened         # the pass finished its bookkeeping


def test_a_pyramid_add_never_debits_for_a_holding_the_owner_sold(eng, monkeypatch):
    from trading import fees
    pos = _hold(eng, "A.NS")
    eng._frames["A.NS"] = _frame(99.0)
    eng._live["A.NS"] = 120.0                  # a winner below its 130 target
    eng.cfg.pyramid_enabled = True
    monkeypatch.setattr("trading.pyramid.pyramid_plan", lambda pos, ltp, cash, cfg: (10, 1300.0))
    real_basis = fees.add_basis

    reached = []

    def basis_then_owner_sells(p_, *a, **k):
        reached.append(1)
        out = real_basis(p_, *a, **k)
        with eng.portfolio._lock:              # the owner's Sell lands before the book is free
            eng._close("A.NS", 130.0, "OWNER_SELL", datetime.utcnow())
        return out
    monkeypatch.setattr("trading.engine.fees.add_basis", basis_then_owner_sells)
    eng.refresh()
    assert reached                             # the pyramid step really ran
    cash_after_sale = [t for t in eng.portfolio.trades if t.ticker == "A.NS"]
    assert cash_after_sale and not any(j.get("action") == "PYRAMID_ADD" for j in eng.portfolio.decision_journal)
    assert "A.NS" not in eng.portfolio.positions and pos.pyramid_adds == 0


def test_the_entry_record_waits_for_a_sale_part_way_through(eng):
    """Review round 3 (9 Dec): a sale part-way through _close (the holding gone,
    its trade not yet written) is waited for under the book lock, so the scan's
    bookkeeping finds the entry record on the closed trade."""
    import time
    from trading.paper import ClosedTrade
    p = eng.portfolio
    _hold(eng, "X.NS")
    started = threading.Event()

    def sale_in_progress():
        with p._lock:
            p.positions = {k: v for k, v in p.positions.items() if k != "X.NS"}
            started.set()
            time.sleep(0.3)                      # the trade is written a moment later
            p.trades.append(ClosedTrade(
                ticker="X.NS", qty=1, entry_date=datetime(2026, 12, 1), exit_date=datetime(2026, 12, 8),
                entry_price=100.0, exit_price=100.0, gross_pnl=0.0, costs=0.0, net_pnl=0.0,
                reason="OWNER_SELL", sector="T", entry_score=70.0, reasoning="t",
                trade_evidence={"entry": {"id": "ENTRY-X"}}))
    th = threading.Thread(target=sale_in_progress)
    th.start()
    started.wait(2)
    assert eng._entry_record("X.NS") == {"id": "ENTRY-X"}
    th.join(2)

