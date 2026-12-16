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


def _book(eng, monkeypatch, gains, now=NEXT_MORNING, quoted=None, armed=True):
    """Holdings bought at 100 whose live price is 100 x (1 + gain)."""
    frame = _clean()
    if armed:
        eng.portfolio.owner_orders = {ID: {"state": "armed"}}   # the start-up step on the live book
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
    assert "UP6.NS" in eng.portfolio.positions and _order(eng) == {"state": "armed"}   # still waiting to run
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


def test_a_price_that_is_not_tradeable_is_not_sold_on(eng, monkeypatch):
    """A price exists but is not tradeable (here a closing price, not an Upstox
    tick or a valid current 1-minute candle): the holding waits; it is never
    sold on that price (review of 16 Dec)."""
    from trading import quote_evidence as qe
    _book(eng, monkeypatch, {"UP6.NS": 0.06, "CLS.NS": 0.09})
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: qe.QuoteBatch(
                            {t: {"UP6.NS": 106.0, "CLS.NS": 109.0}[t] for t in tickers},
                            evidence={t: qe.make({"UP6.NS": 106.0, "CLS.NS": 109.0}[t],
                                                 "upstox" if t == "UP6.NS" else "nse_close",
                                                 datetime.utcnow()) for t in tickers}))
    eng.refresh()
    assert "CLS.NS" in eng.portfolio.positions
    assert [t.ticker for t in eng.portfolio.trades if t.reason == REASON] == ["UP6.NS"]
    assert _order(eng)["waiting"] == ["CLS.NS"]


def test_which_holdings_the_order_covers_is_settled_at_the_order(eng, monkeypatch):
    """Review of 16 Dec (critic): a holding below 5% at the order is never
    part of it, even if at that check its price was not usable for a sale
    (an expired 1-minute candle, a closing price) or it had no price at all
    but a stored mark. Only a holding with no price and no mark waits with its
    gain unknown."""
    from trading import portfolio_marks as pm
    from trading import quote_evidence as qe
    _book(eng, monkeypatch, {"UNP.NS": 0.02, "LOW.NS": 0.02, "NOM.NS": 0.02, "UNK.NS": 0.02, "UP7.NS": 0.07,
                             "OLD.NS": 0.09})
    pm.remember(eng.portfolio.positions["NOM.NS"], 102.0, "quote", NEXT_MORNING)
    # a mark stored days before the order (+3%) never decides: OLD.NS is
    # really up 9% and is judged by its first tradeable price
    pm.remember(eng.portfolio.positions["OLD.NS"], 103.0, "quote", datetime(2026, 12, 11, 9, 0))
    px = {"UNP.NS": 102.0, "LOW.NS": 102.0, "UP7.NS": 107.0}
    src = {"UNP.NS": "nse_close", "LOW.NS": "upstox", "UP7.NS": "upstox"}
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: qe.QuoteBatch(
                            {t: px[t] for t in tickers if t in px},
                            evidence={t: qe.make(px[t], src[t], datetime.utcnow())
                                      for t in tickers if t in px}))
    eng.refresh()
    rec = _order(eng)
    assert rec["below_threshold"] == 3 and set(rec["waiting"]) == {"UNK.NS", "OLD.NS"}
    assert sorted(x[0] for x in rec["left_out"]) == ["LOW.NS", "NOM.NS", "UNP.NS"]
    basis = {x[0]: x[2] for x in rec["left_out"]}
    assert basis["LOW.NS"] == "tradeable price" and basis["NOM.NS"] == "mark stored today"
    assert "nse_close" in basis["UNP.NS"]
    assert [t.ticker for t in eng.portfolio.trades if t.reason == REASON] == ["UP7.NS"]
    # next check: every holding is at +6% on a live price; only the one whose
    # gain was unknown at the order is sold by it
    _wire(monkeypatch, eng, {t: _clean() for t in ("UNP.NS", "LOW.NS", "NOM.NS", "UNK.NS", "OLD.NS")},
          {"UNP.NS": 106.0, "LOW.NS": 106.0, "NOM.NS": 106.0, "UNK.NS": 106.0, "OLD.NS": 109.0})
    eng.refresh()
    assert sorted(t.ticker for t in eng.portfolio.trades if t.reason == REASON) == ["OLD.NS", "UNK.NS", "UP7.NS"]
    assert {"UNP.NS", "LOW.NS", "NOM.NS"} <= set(eng.portfolio.positions)


def test_each_sale_records_its_holdings_own_category(eng, monkeypatch):
    _book(eng, monkeypatch, {"UP6.NS": 0.06, "SW6.NS": 0.07})
    eng.portfolio.positions["SW6.NS"].mode = "swing"
    assert eng.cfg.mode == "nifty200_momentum"
    eng.refresh()
    cats = {x["ticker"]: x["category"] for x in _order(eng)["sold"]}
    assert cats == {"UP6.NS": "nifty200_momentum", "SW6.NS": "swing"}
    assert eng._owner_order_sold_by_category(NEXT_MORNING.date()) == {"nifty200_momentum": 1, "swing": 1}


def _many(n):
    return {f"W{i:02d}.NS": 0.06 for i in range(n)}


def test_a_mass_sale_saves_the_book_every_ten_sales(eng, monkeypatch):
    """S52 map critic (16 Dec): a sale of many holdings never rides on one save
    that could cross the 16 MiB document limit - the book and the order's
    record are saved after every 10 sales."""
    _book(eng, monkeypatch, _many(23))
    seen = []
    real = eng.portfolio.save

    def save():
        seen.append((len([t for t in eng.portfolio.trades if t.reason == REASON]),
                     len((_order(eng).get("sold") or []))))
        return real()
    monkeypatch.setattr(eng.portfolio, "save", save)
    eng.refresh()
    assert len([t for t in eng.portfolio.trades if t.reason == REASON]) == 23
    assert (10, 10) in seen and (20, 20) in seen       # checkpoints carry the record
    assert _order(eng)["state"] == "done"


def test_a_refused_checkpoint_save_stops_the_selling_for_this_check(eng, monkeypatch):
    _book(eng, monkeypatch, _many(23))
    real = eng.portfolio.save
    monkeypatch.setattr(eng.portfolio, "save", lambda: False)      # the database refuses
    eng.refresh()
    assert len([t for t in eng.portfolio.trades if t.reason == REASON]) == 10
    rec = _order(eng)
    assert rec["state"] == "waiting" and len(rec["waiting"]) == 13
    line = _acts(eng, "OWNER_PROFIT_EXIT")[-1]
    assert line["paused_for_save"] is True and "refused a save" in line["why"]
    # the next check, with saves landing again, sells the rest
    monkeypatch.setattr(eng.portfolio, "save", real)
    _wire(monkeypatch, eng, {t: _clean() for t in rec["waiting"]}, {t: 106.0 for t in rec["waiting"]})
    eng.refresh()
    assert len([t for t in eng.portfolio.trades if t.reason == REASON]) == 23
    assert _order(eng)["state"] == "done"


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
    # it never ran: the journal says so, never "nothing was outstanding"
    assert line["never_ran"] is True and "NEVER RAN" in line["why"] and "by the end of its last day" in line["why"]
    eng.refresh()
    assert len(_acts(eng, "OWNER_PROFIT_EXIT")) == 1


def test_an_order_that_ran_and_lapses_names_what_it_still_waited_for(eng, monkeypatch):
    _book(eng, monkeypatch, {"UP6.NS": 0.06, "NOQ.NS": 0.08}, quoted={"UP6.NS"})
    eng.refresh()
    assert _order(eng)["waiting"] == ["NOQ.NS"]
    _wire(monkeypatch, eng, {"NOQ.NS": _clean()}, {}, now=datetime(2026, 12, 18, 4, 30))
    eng.portfolio.positions["OTH.NS"] = _hold("OTH.NS", 100.0)
    _wire(monkeypatch, eng, {"NOQ.NS": _clean(), "OTH.NS": _clean()}, {"OTH.NS": 100.0},
          now=datetime(2026, 12, 18, 4, 30))
    eng.refresh()
    line = _acts(eng, "OWNER_PROFIT_EXIT")[-1]
    assert line["state"] == "lapsed" and line["never_ran"] is False
    assert "1 holding(s) it was still waiting for were not sold" in line["why"]


def test_the_order_record_rides_the_book_both_ways(eng, monkeypatch, tmp_path):
    _book(eng, monkeypatch, {"UP6.NS": 0.06})
    eng.refresh()
    eng.portfolio.save()
    back = Portfolio.load_or_fresh(eng.cfg)
    assert back.owner_orders == eng.portfolio.owner_orders and back.owner_orders[ID]["state"] == "done"


def test_the_order_record_is_in_the_saved_database_document(monkeypatch):
    """Review of 16 Dec: the live book's only durable copy is the Mongo
    document (the JSON lives in /tmp on Render) - the real save writes the
    record and a restart reads it back."""
    from web import db, state
    p = state.portfolio()
    saved = dict(getattr(p, "owner_orders", None) or {})
    monkeypatch.setattr(db, "closed_history_policy", lambda: {})
    monkeypatch.setattr(db, "is_connected", lambda: True)
    docs = []
    monkeypatch.setattr(db, "save_portfolio", lambda doc: docs.append(doc))
    try:
        p.owner_orders = {ID: {"state": "done", "sold": [{"ticker": "UP6.NS"}]}}
        p.save()
        assert docs and docs[-1]["owner_orders"] == p.owner_orders
        back = Portfolio.fresh(state.cfg())
        state._hydrate_portfolio_from_mongo(back, docs[-1])
        assert back.owner_orders == p.owner_orders
    finally:
        p.owner_orders = saved


def test_the_sale_is_the_owners_not_a_strategy_verdict():
    assert mk.classify(REASON) == "excluded"
    from web.exit_rule_check import OWNER_REASONS
    assert REASON in OWNER_REASONS and "16 Dec" in OWNER_REASONS[REASON]


def test_a_book_the_order_was_never_armed_on_is_never_touched(eng, monkeypatch):
    """A test book, a replay or a JSON-only run: no start-up step armed the
    order there, so a holding up 21% is judged by its own rules only."""
    _book(eng, monkeypatch, {"UP21.NS": 0.21}, armed=False)
    eng.refresh()
    assert not _order(eng) and not _acts(eng, "OWNER_PROFIT_EXIT")
    assert all(t.reason != REASON for t in eng.portfolio.trades)


def test_the_start_up_step_arms_it_once_on_the_live_book_only(monkeypatch, tmp_path):
    from web import db, state
    from trading.config import Config
    p = Portfolio.fresh(Config(state_dir=str(tmp_path)))
    saves = []
    monkeypatch.setattr(p, "save", lambda: saves.append(1))
    # no database configured (tests, a JSON-only run): never armed
    monkeypatch.delenv("MONGO_URL", raising=False)
    p._durable_book_loaded = True
    assert not state._arm_owner_orders(p) and not p.owner_orders
    monkeypatch.setenv("MONGO_URL", "mongodb://example.invalid")
    monkeypatch.setattr(db, "recovered_pending", lambda: False)
    # a book not loaded from the database at this start-up: never armed
    p._durable_book_loaded = False
    assert not state._arm_owner_orders(p)
    p._durable_book_loaded = True
    import web.state as st

    class Clock(datetime):
        @classmethod
        def utcnow(cls):
            return datetime(2026, 12, 16, 4, 0)
    monkeypatch.setattr(st, "datetime", Clock)
    assert state._arm_owner_orders(p) and p.owner_orders[ID]["state"] == "armed"
    assert not saves     # saved by the start-up checkpoint, not by the arming step
    line = [e for e in p.decision_journal if e["action"] == "OWNER_ORDER_ARMED"]
    assert len(line) == 1
    # never twice, whatever state the order reached
    p.owner_orders[ID]["state"] = "done"
    assert not state._arm_owner_orders(p) and p.owner_orders[ID]["state"] == "done"
    # never after its last day
    p.owner_orders = {}

    class Late(datetime):
        @classmethod
        def utcnow(cls):
            return datetime(2026, 12, 18, 4, 0)
    monkeypatch.setattr(st, "datetime", Late)
    assert not state._arm_owner_orders(p) and not p.owner_orders


def test_a_waiting_holding_that_drops_out_is_named(eng, monkeypatch):
    """Review of 16 Dec: a holding held back that falls below 5% before it can
    be sold is listed, with a journal line saying so."""
    _book(eng, monkeypatch, {"UP6.NS": 0.06, "NOQ.NS": 0.08}, quoted={"UP6.NS"})
    eng.refresh()
    _wire(monkeypatch, eng, {"NOQ.NS": _clean()}, {"NOQ.NS": 103.0})
    eng.refresh()
    rec = _order(eng)
    assert rec["state"] == "done" and rec["dropped"][0]["ticker"] == "NOQ.NS"
    assert "below 5%" in rec["dropped"][0]["why"]
    second = _acts(eng, "OWNER_PROFIT_EXIT")[-1]
    assert second["dropped"][0]["ticker"] == "NOQ.NS" and "no longer part of it" in second["why"]


def test_a_waiting_holding_sold_by_another_check_is_named(eng, monkeypatch):
    """A holding the order waits for that another check sells meanwhile (say
    its stop) is listed as no longer part of the order, and the order closes."""
    _book(eng, monkeypatch, {"UP6.NS": 0.06, "NOQ.NS": 0.08, "OTH.NS": 0.01}, quoted={"UP6.NS", "OTH.NS"})
    eng.refresh()
    assert _order(eng)["waiting"] == ["NOQ.NS"]
    eng.portfolio.positions.pop("NOQ.NS")          # sold by another check
    _wire(monkeypatch, eng, {"OTH.NS": _clean()}, {"OTH.NS": 101.0})
    eng.refresh()
    rec = _order(eng)
    assert rec["state"] == "done" and rec["waiting"] == []
    assert rec["dropped"] == [{"ticker": "NOQ.NS", "why": "sold by another check meanwhile"}]
    assert _acts(eng, "OWNER_PROFIT_EXIT")[-1]["dropped"][0]["ticker"] == "NOQ.NS"


def test_a_holding_bought_back_after_the_order_is_another_holding(eng, monkeypatch):
    """Review of 16 Dec: a waiting holding sold meanwhile and bought again is
    not the holding the order was given for."""
    _book(eng, monkeypatch, {"NOQ.NS": 0.08, "OTH.NS": 0.01}, quoted={"OTH.NS"})
    eng.refresh()
    assert _order(eng)["waiting"] == ["NOQ.NS"]
    new = _hold("NOQ.NS", 100.0)
    new.entry_date = datetime(2026, 12, 15, 5, 0)          # a later buy
    eng.portfolio.positions["NOQ.NS"] = new
    _wire(monkeypatch, eng, {"NOQ.NS": _clean(), "OTH.NS": _clean()}, {"NOQ.NS": 110.0, "OTH.NS": 101.0})
    eng.refresh()
    assert "NOQ.NS" in eng.portfolio.positions
    assert _order(eng)["dropped"][0]["why"].startswith("sold meanwhile")


def test_the_phone_names_the_order(monkeypatch):
    from unittest.mock import patch
    from web import push_ntfy, state
    from web.tests.test_push_ntfy import _FakeDB, _wire as _wire_push
    fake = _FakeDB(); _wire_push(monkeypatch, fake)
    push_ntfy.enable()
    fake.doc.pop("last_push_ts", None)
    p = state.portfolio()
    saved = list(p.decision_journal)
    p.decision_journal = [
        {"ts": "2026-12-16T05:00:00", "action": "SELL", "ticker": "UP6.NS", "exit_reason": REASON},
        {"ts": "2026-12-16T05:00:01", "action": "OWNER_PROFIT_EXIT", "why": "Your one-time order of 16 Dec"},
    ]
    try:
        with patch("web.push_ntfy.httpx.post") as post:
            post.return_value.status_code = 200
            assert push_ntfy.push_journal_events() == 2
            body = post.call_args[1]["content"].decode()
            assert "SELL (your one-time +5% order) UP6.NS" in body and "Your one-time order" in body
    finally:
        p.decision_journal = saved


def test_the_trade_check_still_reads_the_price_of_an_order_sale():
    """Review of 16 Dec: the order's price is the engine's quote, not a typed
    one, so the delayed-price and session notes still apply."""
    from web.exit_rule_check import check_trade
    from trading.paper import ClosedTrade
    t = ClosedTrade(ticker="UP6.NS", qty=100, entry_date=datetime(2026, 11, 2, 4, 0),
                    exit_date=datetime(2026, 12, 16, 5, 0), entry_price=100.0, exit_price=106.0,
                    gross_pnl=600.0, costs=10.0, net_pnl=590.0, reason=REASON, sector="IT",
                    entry_score=80.0, reasoning="fixture")
    t.trade_evidence = {"trade_id": "t1", "exit": {"id": "x1", "gates": {"owner": {"passed": True}},
                                                   "quote": {"source": "upstox_1min_delayed"}}}
    out = check_trade(t)
    assert out["verdict"] == "YOUR TAP" and "one-time order" in out["why"]
    assert any("delayed public candle" in n for n in out["notes"])


@pytest.mark.parametrize("scope", ["category", "book"])
def test_the_loss_halt_still_counts_the_holdings_the_order_sold(tmp_path, monkeypatch, scope):
    """Review of 16 Dec (critic): the daily loss halt's limit is 10% of the
    book the day started with. Selling many winners at once must not shrink
    that book mid-day: 20 momentum holdings and 2 losers today = limit 3, not
    halted; after the order sells 15 of them the limit stays 3, so a momentum
    pick still opens (on the shrunk book it would read 7 -> limit 2, halted)."""
    from trading.tests.test_audit_s4_s9_2026_10_02 import _near_target, _scan_engine
    from trading.tests.test_loss_halt_category_2026_10_21 import _two_losing_momentum_exits

    def run(order_record):
        e = _scan_engine(tmp_path / f"{scope}{order_record}", monkeypatch, event=None)
        now = datetime.utcnow()
        _two_losing_momentum_exits(e, now)
        e.cfg.loss_halt_scope = scope
        from trading import portfolio_marks as pm
        for i in range(5):
            e.portfolio.positions[f"F{i}.NS"] = _near_target(f"F{i}.NS")
            pm.remember(e.portfolio.positions[f"F{i}.NS"], 110.0, "quote", now)
        if order_record:
            e.portfolio.owner_orders = {ID: {"state": "done", "sold": [
                {"ticker": f"S{i}.NS", "category": "nifty200_momentum", "at": now.isoformat()}
                for i in range(15)]}}
        e.scan()
        return e

    held_back = run(False)
    sk = {s["ticker"]: s["reason"] for s in held_back.portfolio.last_scan_skipped}
    assert sk.get("UPP.NS") == "consecutive_loss_halt"
    e = run(True)
    assert "UPP.NS" in e.portfolio.positions


def test_the_halt_line_names_the_order_sales_apart_from_the_open_holdings(tmp_path, monkeypatch):
    """Review of 16 Dec: when the halt does bite, its journal line says how
    many holdings are open and how many the order sold - it never calls a sold
    holding open."""
    from trading.tests.test_audit_s4_s9_2026_10_02 import _near_target, _scan_engine
    from trading.tests.test_loss_halt_category_2026_10_21 import _two_losing_momentum_exits
    from trading import portfolio_marks as pm
    e = _scan_engine(tmp_path, monkeypatch, event=None)
    now = datetime.utcnow()
    _two_losing_momentum_exits(e, now)
    e.portfolio.positions["F0.NS"] = _near_target("F0.NS")
    pm.remember(e.portfolio.positions["F0.NS"], 110.0, "quote", now)
    e.portfolio.owner_orders = {ID: {"state": "done", "sold": [
        {"ticker": "S0.NS", "category": "nifty200_momentum", "at": now.isoformat()}]}}
    # 1 open + 1 sold + 2 lost: limit 2, halted
    n0 = len(e.portfolio.decision_journal)
    e.scan()
    line = [x for x in e.portfolio.decision_journal[n0:] if x.get("action") == "CONSECUTIVE_LOSS_HALT"][0]
    assert line["open_in_category"] == 1 and line["sold_by_owner_order"] == 1
    assert "1 open + 1 sold by your one-time order of 16 Dec" in line["why"]
