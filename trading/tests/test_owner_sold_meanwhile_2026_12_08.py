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
    p = eng.portfolio
    _hold(eng, "A.NS")
    before = p.cash + 100 * 100.0
    got = []
    p._lock.acquire()                              # an owner sale is booking
    th = threading.Thread(target=lambda: got.append(p.equity({"A.NS": 100.0})))
    th.start()
    th.join(0.3)
    p.positions.pop("A.NS")                        # the sale: holding out, cash in
    p.cash += 100 * 100.0
    p._lock.release()
    th.join(2)
    assert got and abs(got[0] - before) < 1e-6     # never cash-before + holdings-after
