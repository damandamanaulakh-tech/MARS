"""Owner order, 16 Dec 2026, one time, run from the back end: "exit from all
trade which are at 5% plus margin on positive" - "Its one time no button,
nothing is needed just do it from back end".

Through the real exit pass (engine.refresh): every holding whose fresh,
tradeable price is at least 5% above its buy price is sold once, through the
same sale path as every exit; a holding held back is retried while still up
5% or more; the order never runs twice, never outside market hours and lapses
after 17 Dec. The sale is the owner's, not a strategy verdict: measured Kelly
leaves it out and the trade check names it as the owner's order.
"""
from __future__ import annotations

from datetime import datetime

import pytest

from trading import engine as engine_mod
from trading import measured_kelly as mk
from trading.engine import OWNER_PROFIT_EXIT
from trading.paper import PaperPosition, Portfolio
from trading.tests.test_history_basis_engine_2026_12_15 import (  # noqa: F401
    NEXT_MORNING, _acts, _clean, _wire, eng)

ID = OWNER_PROFIT_EXIT["id"]
REASON = OWNER_PROFIT_EXIT["reason"]


def _hold(ticker, entry, mode="nifty200_momentum"):
    return PaperPosition(ticker=ticker, qty=100, entry_price=entry, entry_date=datetime(2026, 11, 2, 4, 0),
                         sector="IT", peak_price=entry, entry_score=80.0, reasoning="fixture",
                         stop_price=entry * 0.5, target_price=entry * 3.0, mode=mode)


def _book(eng, monkeypatch, gains, now=NEXT_MORNING, quoted=None):
    """Holdings bought at 100 whose live price is 100 x (1 + gain)."""
    frame = _clean()
    eng.portfolio.positions = {t: _hold(t, 100.0) for t in gains}
    prices = {t: 100.0 * (1 + g) for t, g in gains.items() if quoted is None or t in quoted}
    _wire(monkeypatch, eng, {t: frame for t in gains}, prices, now=now)
    return prices


def _order(eng):
    return (eng.portfolio.owner_orders or {}).get(ID) or {}


def test_holdings_up_5_percent_or_more_are_sold_once_and_the_rest_kept(eng, monkeypatch):
    _book(eng, monkeypatch, {"UP6.NS": 0.06, "UP5.NS": 0.05, "UP4.NS": 0.049, "DOWN.NS": -0.03})
    eng.refresh()
    held = set(eng.portfolio.positions)
    assert held == {"UP4.NS", "DOWN.NS"}
    sold = {t.ticker: t for t in eng.portfolio.trades}
    assert set(sold) == {"UP6.NS", "UP5.NS"}
    assert all(t.reason == REASON for t in sold.values())
    line, = _acts(eng, "OWNER_PROFIT_EXIT")
    assert {x["ticker"] for x in line["sold"]} == {"UP6.NS", "UP5.NS"}
    assert line["below_threshold"] == 2 and line["state"] == "done"
    assert _order(eng)["state"] == "done"
    # once: a later pass never sells again, even a holding now up 10%
    eng.portfolio.positions["NEW.NS"] = _hold("NEW.NS", 100.0)
    _wire(monkeypatch, eng, {t: _clean() for t in ("UP4.NS", "DOWN.NS", "NEW.NS")},
          {"UP4.NS": 110.0, "DOWN.NS": 110.0, "NEW.NS": 110.0})
    eng.refresh()
    assert set(eng.portfolio.positions) == {"UP4.NS", "DOWN.NS", "NEW.NS"}
    assert len(_acts(eng, "OWNER_PROFIT_EXIT")) == 1


def test_nothing_happens_outside_market_hours(eng, monkeypatch):
    monkeypatch.delenv("SB_IGNORE_MARKET_HOURS", raising=False)
    evening = datetime(2026, 12, 15, 11, 0)                 # 16:30 IST
    _book(eng, monkeypatch, {"UP6.NS": 0.06}, now=evening)
    monkeypatch.setattr(engine_mod.TradingEngine, "_trading_allowed", lambda self, now: False)
    eng.refresh()
    assert "UP6.NS" in eng.portfolio.positions and not _order(eng)
    assert not _acts(eng, "OWNER_PROFIT_EXIT")
    monkeypatch.setattr(engine_mod.TradingEngine, "_trading_allowed", lambda self, now: True)
    eng.refresh()
    assert "UP6.NS" not in eng.portfolio.positions and _order(eng)["state"] == "done"


def test_a_holding_with_no_tradeable_price_waits_and_is_sold_while_still_up(eng, monkeypatch):
    _book(eng, monkeypatch, {"UP6.NS": 0.06, "NOQ.NS": 0.08, "NOQ2.NS": 0.08, "LOW.NS": 0.02},
          quoted={"UP6.NS", "LOW.NS"})
    eng.refresh()
    assert set(eng.portfolio.positions) == {"NOQ.NS", "NOQ2.NS", "LOW.NS"}
    assert _order(eng)["state"] == "waiting" and set(_order(eng)["waiting"]) == {"NOQ.NS", "NOQ2.NS"}
    # next check: one is still up 7%, the other has fallen to +2%; a holding
    # that was below 5% at the order and has risen since is not part of it
    _wire(monkeypatch, eng, {t: _clean() for t in ("NOQ.NS", "NOQ2.NS", "LOW.NS")},
          {"NOQ.NS": 107.0, "NOQ2.NS": 102.0, "LOW.NS": 108.0})
    eng.refresh()
    assert set(eng.portfolio.positions) == {"NOQ2.NS", "LOW.NS"}
    assert _order(eng)["state"] == "done" and _order(eng)["waiting"] == []
    assert [t.ticker for t in eng.portfolio.trades if t.reason == REASON] == ["UP6.NS", "NOQ.NS"]


def test_a_booking_refusal_waits_for_the_next_check(eng, monkeypatch):
    _book(eng, monkeypatch, {"UP6.NS": 0.06})
    real = eng._close

    def refuse(ticker, price, reason, now):
        if reason == REASON:
            raise ValueError("market_closed_at_booking:test")
        return real(ticker, price, reason, now)
    monkeypatch.setattr(eng, "_close", refuse)
    eng.refresh()
    assert "UP6.NS" in eng.portfolio.positions and _order(eng)["waiting"] == ["UP6.NS"]
    monkeypatch.setattr(eng, "_close", real)
    eng.refresh()
    assert "UP6.NS" not in eng.portfolio.positions and _order(eng)["state"] == "done"


def test_one_holdings_fault_never_stops_the_order(eng, monkeypatch):
    _book(eng, monkeypatch, {"BAD.NS": 0.06, "UP6.NS": 0.07})
    real = eng._close

    def boom(ticker, price, reason, now):
        if ticker == "BAD.NS":
            raise RuntimeError("fixture fault")
        return real(ticker, price, reason, now)
    monkeypatch.setattr(eng, "_close", boom)
    eng.refresh()
    assert "UP6.NS" not in eng.portfolio.positions
    assert _order(eng)["state"] == "done" and _order(eng)["failed"] == ["BAD.NS: RuntimeError"]


def test_the_order_lapses_after_its_last_day(eng, monkeypatch):
    after = datetime(2026, 12, 18, 4, 30)                   # 10:00 IST, 18 Dec
    _book(eng, monkeypatch, {"UP6.NS": 0.06}, now=after)
    eng.refresh()
    assert "UP6.NS" in eng.portfolio.positions and _order(eng)["state"] == "lapsed"
    line, = _acts(eng, "OWNER_PROFIT_EXIT")
    assert line["state"] == "lapsed"
    eng.refresh()
    assert len(_acts(eng, "OWNER_PROFIT_EXIT")) == 1


def test_the_order_record_rides_the_book_both_ways(eng, monkeypatch, tmp_path):
    from web import state
    _book(eng, monkeypatch, {"UP6.NS": 0.06})
    eng.refresh()
    eng.portfolio.save()
    back = Portfolio.load_or_fresh(eng.cfg)
    assert back.owner_orders == eng.portfolio.owner_orders and back.owner_orders[ID]["state"] == "done"
    doc = eng.portfolio.to_dict() if hasattr(eng.portfolio, "to_dict") else None
    fresh = Portfolio.fresh(eng.cfg)
    state._hydrate_portfolio_from_mongo(fresh, {**(doc or {}), "owner_orders": eng.portfolio.owner_orders})
    assert fresh.owner_orders == eng.portfolio.owner_orders


def test_the_sale_is_the_owners_not_a_strategy_verdict():
    assert mk.classify(REASON) == "excluded"
    from web.exit_rule_check import OWNER_REASONS
    assert REASON in OWNER_REASONS and "16 Dec" in OWNER_REASONS[REASON]
