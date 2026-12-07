"""Row X8 (owner 7 Dec: "60 seconds"; no fresh price at a SALE = wait for the
next check; a BUY on an old price is skipped): a real-time Upstox price may be
used for a fill only within 60 s of when it was received. An older one is
fetched again first."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from trading import quote_evidence as qe
from trading.config import Config
from trading.engine import TradingEngine
from trading.paper import PaperPosition, Portfolio


def _ev(px, age_s=0.0, source="upstox", **kw):
    return qe.make(px, source, received=datetime.now(timezone.utc) - timedelta(seconds=age_s), **kw)


def _batch(prices: dict, age_s=0.0) -> qe.QuoteBatch:
    return qe.QuoteBatch(prices, evidence={t: _ev(px, age_s) for t, px in prices.items()})


# ------------------------------------------------------------- the rule itself

def test_fill_fresh_is_sixty_seconds_of_receipt_for_a_real_time_price():
    assert qe.FILL_MAX_AGE_SECONDS == 60
    assert qe.fill_fresh(_batch({"A": 100.0}, 30), "A")
    assert qe.fill_fresh(_batch({"A": 100.0}, 59), "A")
    assert not qe.fill_fresh(_batch({"A": 100.0}, 61), "A")
    assert qe.fill_fresh(_batch({"A": 100.0}, -5), "A")          # receipt after now: not old
    assert qe.executable(_batch({"A": 100.0}, 600), "A")          # display/marking unchanged
    assert qe.fill_fresh({"A": 100.0}, "A")                       # legacy plain mapping unchanged
    assert not qe.fill_fresh(qe.QuoteBatch({"A": 100.0}, evidence={"A": _ev(100.0, 0, "yf_close")}), "A")
    assert qe.evidence_fill_fresh(_ev(100.0, 10), "A") and not qe.evidence_fill_fresh(_ev(100.0, 90), "A")


# ------------------------------------------------------------- engine fixture

def _frame(n=300, seed=1):
    rng = np.random.default_rng(seed)
    close = 100 * np.cumprod(1 + rng.normal(0, 0.004, n))
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=n)
    return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99,
                         "Close": close, "Volume": np.full(n, 5e6)}, index=idx)


@pytest.fixture()
def eng(tmp_path, monkeypatch):
    cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum")
    cfg.apply_mode_preset()
    e = TradingEngine(cfg, Portfolio.fresh(cfg))
    frames = {"A.NS": _frame(seed=2), "B.NS": _frame(seed=3), cfg.benchmark: _frame(seed=4)}
    st = {"calls": [], "first_age": 90.0, "refetch": True, "fresh_px": {}}

    def quotes(tickers, upstox_client=None):
        tickers = list(tickers)
        st["calls"].append(tickers)
        px = {t: st["px"][t] for t in tickers if t in st["px"]}
        if len(st["calls"]) == 1:
            return _batch(px, st["first_age"])
        if not st["refetch"]:
            return qe.QuoteBatch()
        return _batch({t: st["fresh_px"].get(t, v) for t, v in px.items()}, 0.0)

    monkeypatch.setattr("trading.engine.fetch_daily",
                        lambda tickers, period="6mo": {t: frames[t].copy() for t in
                                                       ([tickers] if isinstance(tickers, str) else tickers)
                                                       if t in frames})
    monkeypatch.setattr("trading.engine.routed_fetch_quotes", quotes)
    monkeypatch.setattr(e, "square_off_intraday", lambda *a, **k: [])
    e._st = st
    return e


def _hold(e, ticker, *, entry=100.0, target=110.0, stop=90.0, mode="nifty200_momentum", **kw):
    e.portfolio.positions[ticker] = PaperPosition(
        ticker=ticker, qty=100, entry_price=entry, entry_date=datetime(2026, 11, 2),
        sector="Test", peak_price=entry, entry_score=70.0, reasoning="fixture",
        mode=mode, stop_price=stop, target_price=target, **kw)
    e.portfolio.cash -= 100 * entry


# ---------------------------------------------------------------------- sales

def test_an_old_price_is_fetched_again_and_the_sale_fills_on_the_fresh_one(eng):
    _hold(eng, "A.NS")                                  # target 110
    eng._st["px"] = {"A.NS": 112.0}
    eng._st["fresh_px"] = {"A.NS": 113.0}
    eng.refresh()
    trade = eng.portfolio.trades[-1]
    assert trade.ticker == "A.NS" and trade.reason == "TAKE_PROFIT"
    q = trade.trade_evidence["exit"]["quote"]
    assert q["price"] == 113.0 and q["receipt_age_seconds"] < 60
    assert trade.exit_price == pytest.approx(113.0, rel=0.01)
    assert len(eng._st["calls"]) == 2                   # one batched re-fetch, not one per name


def test_no_fresh_price_means_the_sale_waits_for_the_next_check(eng):
    _hold(eng, "A.NS")
    eng._st["px"] = {"A.NS": 112.0}
    eng._st["refetch"] = False
    eng.refresh()
    assert "A.NS" in eng.portfolio.positions and not eng.portfolio.trades
    held = [r for r in eng.portfolio.decision_journal
            if r.get("action") == "EXIT_DECISION" and r.get("ticker") == "A.NS"]
    assert held and held[-1]["why"] == "quote_older_than_60s_no_fresh_price"


def test_a_fresh_price_is_not_fetched_again(eng):
    _hold(eng, "A.NS")
    eng._st["px"] = {"A.NS": 112.0}
    eng._st["first_age"] = 5.0
    eng.refresh()
    assert eng.portfolio.trades[-1].reason == "TAKE_PROFIT"
    assert len(eng._st["calls"]) == 1


def test_the_booking_guard_holds_a_sale_whose_price_aged_past_sixty_seconds(eng):
    pos = PaperPosition(ticker="A.NS", qty=10, entry_price=100.0, entry_date=datetime(2026, 11, 2),
                        sector="T", peak_price=100.0, entry_score=70.0, reasoning="f",
                        stop_price=90.0, target_price=110.0)
    eng.portfolio.positions["A.NS"] = pos
    from trading import decision_evidence as de
    decision = de.exit_decision(pos, _batch({"A.NS": 112.0}, 90), datetime.utcnow())
    with de.capture(decision), pytest.raises(ValueError, match="quote_stale_before_exit"):
        eng._close("A.NS", 112.0, "TAKE_PROFIT", datetime.utcnow())
    assert "A.NS" in eng.portfolio.positions and not eng.portfolio.trades
    decision = de.exit_decision(pos, _batch({"A.NS": 112.0}, 10), datetime.utcnow())
    with de.capture(decision):
        eng._close("A.NS", 112.0, "TAKE_PROFIT", datetime.utcnow())
    assert "A.NS" not in eng.portfolio.positions


def test_a_guard_refusal_in_the_exit_loop_holds_that_name_and_the_pass_goes_on(eng, monkeypatch):
    _hold(eng, "A.NS")
    _hold(eng, "B.NS")
    eng._st["px"] = {"A.NS": 112.0, "B.NS": 112.0}
    eng._st["first_age"] = 5.0
    real = TradingEngine._guard_delayed_exit

    def guard(ticker, raw_price):
        if ticker == "A.NS":
            raise ValueError("quote_stale_before_exit")
        return real(ticker, raw_price)
    monkeypatch.setattr(eng, "_guard_delayed_exit", guard)
    eng.refresh()                                        # must not raise
    assert "A.NS" in eng.portfolio.positions
    assert [t.ticker for t in eng.portfolio.trades] == ["B.NS"]


def test_kill_switch_sells_only_on_a_fresh_price(eng):
    _hold(eng, "A.NS", target=200.0)
    eng._st["px"] = {"A.NS": 99.0}
    eng._st["refetch"] = False
    eng.risk.kill_switch = True
    eng.portfolio.risk_day = datetime.utcnow().date().isoformat()
    eng.portfolio.risk_day_killed = True
    eng.portfolio.risk_day_equity = eng.portfolio.cash + 100 * 99.0 + 1
    eng.refresh()
    assert "A.NS" in eng.portfolio.positions            # no fresh price: waits


def test_an_early_stop_sale_refused_at_booking_is_left_to_the_full_loop(eng, monkeypatch):
    _hold(eng, "A.NS", stop=95.0, target=200.0)
    eng._st["px"] = {"A.NS": 94.0}
    eng._st["first_age"] = 5.0
    calls = {"n": 0}
    real = TradingEngine._guard_delayed_exit

    def guard(ticker, raw_price):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("quote_stale_before_exit")
        return real(ticker, raw_price)
    monkeypatch.setattr(eng, "_guard_delayed_exit", guard)
    eng.refresh()
    assert [t.reason for t in eng.portfolio.trades] == ["STOP_LOSS"]   # sold by the full loop
    assert "stop_checked_before_rescoring" not in eng.portfolio.trades[-1].trade_evidence["exit"]


# ----------------------------------------------------------------------- buys

def test_the_booking_guard_refuses_a_buy_on_a_price_older_than_sixty_seconds(eng):
    pick = {"ticker": "A.NS", "reasoning": "f", "score": 80.0, "quote_evidence": _ev(100.0, 90)}
    with pytest.raises(ValueError, match="quote_stale_before_booking"):
        eng._open(pick, 10, 100.0, datetime.utcnow())
    assert "A.NS" not in eng.portfolio.positions
    pick["quote_evidence"] = _ev(100.0, 5)
    eng._open(pick, 10, 100.0, datetime.utcnow())
    assert "A.NS" in eng.portfolio.positions


def _scan(tmp_path, monkeypatch, *, refetch=True, first_age=90.0):
    from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine
    e = _scan_engine(tmp_path, monkeypatch)
    e.portfolio.positions.clear()
    e.portfolio.cash = e.cfg.starting_capital
    seen = {"UPP.NS": 0}
    calls = []
    base = None

    def quotes(tickers, upstox_client=None):
        nonlocal base
        tickers = list(tickers)
        calls.append(tickers)
        out = qe.QuoteBatch()
        for t in tickers:
            if t != "UPP.NS":
                continue
            seen[t] += 1
            if seen[t] == 1:
                base = 100.0
                out[t] = base
                out.evidence[t] = _ev(base, first_age)
            elif refetch:
                out[t] = 101.0
                out.evidence[t] = _ev(101.0, 0.0)
        return out
    monkeypatch.setattr("trading.engine.routed_fetch_quotes", quotes)
    return e, calls


def test_a_scan_buy_on_an_old_price_is_re_priced_before_sizing(tmp_path, monkeypatch):
    e, calls = _scan(tmp_path, monkeypatch)
    e.scan()
    pos = e.portfolio.positions.get("UPP.NS")
    assert pos is not None
    q = pos.trade_evidence["entry"]["quote"]
    assert q["price"] == 101.0 and q["receipt_age_seconds"] < 60
    assert pos.entry_price == pytest.approx(101.0, rel=0.01)


def test_a_scan_buy_with_no_fresh_price_is_skipped(tmp_path, monkeypatch):
    e, calls = _scan(tmp_path, monkeypatch, refetch=False)
    res = e.scan()
    assert "UPP.NS" not in e.portfolio.positions
    assert any(s.get("ticker") == "UPP.NS" and s.get("reason") == "quote_older_than_60s"
               for s in res.skipped)


def test_a_fresh_scan_quote_is_not_fetched_again(tmp_path, monkeypatch):
    e, calls = _scan(tmp_path, monkeypatch, first_age=5.0)
    e.scan()
    assert "UPP.NS" in e.portfolio.positions
    assert sum(1 for c in calls if "UPP.NS" in c) == 1


# ------------------------------------------------------- resting limit orders

@pytest.mark.parametrize("age,filled", [(90.0, False), (5.0, True)])
def test_a_limit_order_never_fills_on_a_price_older_than_sixty_seconds(eng, monkeypatch, age, filled):
    from trading import orders
    o = orders.place_limit(eng.portfolio, ticker="A.NS", limit_price=110.0, qty=10)
    monkeypatch.setattr("trading.quote_router.fetch_quotes",
                        lambda *a, **k: _batch({"A.NS": 100.0}, age))
    monkeypatch.setattr(eng, "_trading_allowed", lambda *a: True)
    orders.process_open_orders(eng)
    assert ("A.NS" in eng.portfolio.positions) is filled
    if not filled:
        assert o["status"] == "open" and o["note"] == "quote_stale_before_booking"


# ------------------------------------------------- square-off, danger, pyramid

def test_square_off_re_prices_a_quote_that_aged_past_sixty_seconds(eng, monkeypatch):
    from trading import intraday_recovery as ir
    _hold(eng, "A.NS", mode="intraday", target=200.0)
    monkeypatch.delattr(eng, "square_off_intraday")       # the real one
    monkeypatch.setattr(eng, "_trading_allowed", lambda now=None: True)
    monkeypatch.setattr(ir, "in_session", lambda now: True)
    monkeypatch.setattr(ir, "is_due", lambda pos, now: True)
    calls = []

    def quotes(tickers, upstox_client=None):
        calls.append(list(tickers))
        return _batch({"A.NS": 102.0}, 0)
    monkeypatch.setattr("trading.engine.routed_fetch_quotes", quotes)
    closed = eng.square_off_intraday(prices=_batch({"A.NS": 101.0}, 90))
    assert closed == ["A.NS"]
    t = eng.portfolio.trades[-1]
    assert t.reason == "SQUARE_OFF" and t.trade_evidence["exit"]["quote"]["price"] == 102.0
    assert calls == [["A.NS"]]


def test_square_off_with_no_fresh_price_waits(eng, monkeypatch):
    from trading import intraday_recovery as ir
    _hold(eng, "A.NS", mode="intraday", target=200.0)
    monkeypatch.delattr(eng, "square_off_intraday")
    monkeypatch.setattr(eng, "_trading_allowed", lambda now=None: True)
    monkeypatch.setattr(ir, "in_session", lambda now: True)
    monkeypatch.setattr(ir, "is_due", lambda pos, now: True)
    monkeypatch.setattr("trading.engine.routed_fetch_quotes", lambda *a, **k: qe.QuoteBatch())
    assert eng.square_off_intraday(prices=_batch({"A.NS": 101.0}, 90)) == []
    rec = eng.portfolio.positions["A.NS"].intraday_close
    assert rec["status"] == "waiting_quote" and rec["last_error"] == "quote_older_than_60s"


# ------------------------------------------------- review of the first X8 cut

def test_kill_switch_sells_on_a_re_fetched_fresh_price_and_waits_without_one(eng, monkeypatch):
    for refetch, sold in ((True, True), (False, False)):
        eng.portfolio.positions.clear()
        eng.portfolio.trades.clear()
        eng._st["calls"].clear()
        _hold(eng, "A.NS", target=200.0, stop=50.0)
        eng._st["px"] = {"A.NS": 99.0}
        eng._st["fresh_px"] = {"A.NS": 98.0}
        eng._st["refetch"] = refetch
        monkeypatch.setattr(eng, "_roll_risk_day", lambda *a, **k: None)
        monkeypatch.setattr(eng, "_update_drawdown", lambda *a, **k: [])
        eng.risk.kill_switch = True
        eng.refresh()
        trades = [t for t in eng.portfolio.trades if t.reason == "KILL_SWITCH"]
        assert bool(trades) is sold
        if sold:
            assert trades[0].trade_evidence["exit"]["quote"]["price"] == 98.0


def test_one_stale_refusal_does_not_stop_the_early_check_for_the_other_names(eng, monkeypatch):
    _hold(eng, "A.NS", stop=95.0, target=200.0)
    _hold(eng, "B.NS", stop=95.0, target=200.0)
    eng._st["px"] = {"A.NS": 94.0, "B.NS": 94.0}
    eng._st["first_age"] = 5.0
    real = TradingEngine._guard_delayed_exit

    def guard(ticker, raw_price):
        if ticker == "A.NS" and not getattr(guard, "done", False):
            guard.done = True
            raise ValueError("quote_stale_before_exit")
        return real(ticker, raw_price)
    monkeypatch.setattr(eng, "_guard_delayed_exit", guard)
    eng.refresh()
    by = {t.ticker: t.trade_evidence["exit"] for t in eng.portfolio.trades}
    assert by["B.NS"].get("stop_checked_before_rescoring") is True    # the sweep went on
    assert "A.NS" in by and not by["A.NS"].get("stop_checked_before_rescoring")


def test_a_danger_half_exit_without_a_fresh_price_waits_and_is_retried(eng, monkeypatch):
    from trading import danger
    _hold(eng, "A.NS", target=200.0, stop=50.0)
    eng._st["px"] = {"A.NS": 99.0}
    eng._st["refetch"] = False
    two = list(danger.VERIFIED)[:2]
    monkeypatch.setattr(danger, "evaluate_stock", lambda *a, **k: list(two))
    monkeypatch.setattr(danger, "auto_mode_active", lambda *a, **k: True)
    monkeypatch.setattr(danger, "externals_for", lambda *a, **k: {})
    eng._danger_pass(qe.select(_batch({"A.NS": 99.0}, 90), lambda t, v: True),
                     {"A.NS": _frame(seed=2)}, datetime.utcnow())
    acts = [r.get("action") for r in eng.portfolio.decision_journal if r.get("ticker") == "A.NS"]
    assert "DANGER_EXIT_HALF_WAITING" in acts and "DANGER_EXIT_HALF" not in acts
    assert eng.portfolio.positions["A.NS"].qty == 100
    assert "A.NS" not in (eng.portfolio.danger_acted or {}).get("tickers", [])   # retried next check


def test_kill_switch_re_fetches_a_price_that_aged_after_the_exit_loop(eng, monkeypatch):
    from freezegun import freeze_time
    with freeze_time("2026-12-08 04:00:00") as fz:
        _hold(eng, "A.NS", target=200.0, stop=50.0)
        eng._st["px"] = {"A.NS": 99.0}
        eng._st["fresh_px"] = {"A.NS": 98.0}
        eng._st["first_age"] = 5.0
        eng.cfg.pyramid_enabled = True        # a step between the loop and the kill switch
        monkeypatch.setattr("trading.pyramid.pyramid_plan",
                            lambda *a, **k: fz.tick(timedelta(seconds=70)) and None)
        monkeypatch.setattr(eng, "_roll_risk_day", lambda *a, **k: None)
        monkeypatch.setattr(eng, "_update_drawdown", lambda *a, **k: [])
        eng.risk.kill_switch = True
        eng.refresh()
        trades = [t for t in eng.portfolio.trades if t.reason == "KILL_SWITCH"]
        assert len(trades) == 1 and trades[0].trade_evidence["exit"]["quote"]["price"] == 98.0


def test_a_danger_half_exit_fills_on_a_re_fetched_fresh_price(eng, monkeypatch):
    from trading import danger
    _hold(eng, "A.NS", target=200.0, stop=50.0)
    eng._st["px"] = {"A.NS": 99.0}
    eng._st["fresh_px"] = {"A.NS": 98.0}
    eng._st["calls"].append(["primed"])          # the next quote call is the re-fetch
    two = list(danger.VERIFIED)[:2]
    monkeypatch.setattr(danger, "evaluate_stock", lambda *a, **k: list(two))
    monkeypatch.setattr(danger, "auto_mode_active", lambda *a, **k: True)
    monkeypatch.setattr(danger, "externals_for", lambda *a, **k: {})
    eng._danger_pass(qe.select(_batch({"A.NS": 99.0}, 90), lambda t, v: True),
                     {"A.NS": _frame(seed=2)}, datetime.utcnow())
    acts = [r.get("action") for r in eng.portfolio.decision_journal if r.get("ticker") == "A.NS"]
    assert "DANGER_EXIT_HALF" in acts
    assert eng.portfolio.positions["A.NS"].qty == 50
    assert eng.portfolio.trades[-1].trade_evidence["exit"]["quote"]["price"] == 98.0


def test_a_pyramid_add_needs_a_fresh_price(eng, monkeypatch):
    _hold(eng, "A.NS", target=200.0, stop=50.0)
    eng._st["px"] = {"A.NS": 105.0}
    eng._st["refetch"] = False
    eng.cfg.pyramid_enabled = True
    monkeypatch.setattr("trading.pyramid.pyramid_plan", lambda *a, **k: (10, 1050.0))
    eng.refresh()
    assert eng.portfolio.positions["A.NS"].qty == 100
    assert not [r for r in eng.portfolio.decision_journal if r.get("action") == "PYRAMID_ADD"]


@pytest.mark.parametrize("refetch", [119.2, 118.5, None])
def test_a_rotation_sale_needs_a_fresh_price(tmp_path, monkeypatch, refetch):
    # refetch: the fresh price (None = none came back). Rehearsed at 119.0: a
    # higher fresh price sells at it; a lower one waits (review of 8 Dec).
    """The S11 rotation case of test_audit_s4_s9 (a near-target OLD.NS sold to
    fund UPP.NS), with OLD.NS's price 90 s old when the group is sold."""
    from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine
    from trading.portfolio_marks import remember
    e = _scan_engine(tmp_path, monkeypatch, event=None)
    e.cfg.category_budgets_enabled = False
    e.portfolio.positions["FILL.NS"] = PaperPosition(
        ticker="FILL.NS", qty=4_90_000, entry_price=100.0,
        entry_date=datetime(2026, 8, 1), sector="Energy", peak_price=100.0,
        entry_score=70.0, reasoning="fixture book", mode="nifty200_momentum",
        target_price=200.0, tags=["owner_pick"])
    remember(e.portfolio.positions["FILL.NS"], 100.0, "quote_response", datetime(2026, 8, 1, 10))
    e.portfolio.positions["OLD.NS"].qty = 50_000
    upp = float(_scan_frames(e)["UPP.NS"]["Close"].iloc[-1])
    regroup = []

    def quotes(tickers, upstox_client=None):
        tickers = list(tickers)
        out = qe.QuoteBatch()
        if tickers == ["OLD.NS"]:
            regroup.append(tickers)
        if tickers == ["OLD.NS"] and len(regroup) >= 2:   # the group re-fetch before the sale
            if refetch:
                out["OLD.NS"] = refetch
                out.evidence["OLD.NS"] = _ev(refetch, 0)
            return out
        for t in tickers:
            if t == "UPP.NS":
                out[t] = upp
                out.evidence[t] = _ev(upp, 0)
            elif t == "OLD.NS":
                out[t] = 119.0
                out.evidence[t] = _ev(119.0, 90)
        return out
    monkeypatch.setattr("trading.engine.routed_fetch_quotes", quotes)
    e.scan()
    rot = [t for t in e.portfolio.trades if t.reason == "ROTATION_EXIT"]
    assert len(regroup) == 2, "rotation reads OLD.NS, then fetches the group again before it sells"
    if refetch == 119.2:
        assert [t.ticker for t in rot] == ["OLD.NS"]
        ev = rot[0].trade_evidence["exit"]
        assert ev["quote"]["price"] == 119.2
        assert ev["gates"]["rotation"]["value"]["rehearsed_price"] == 119.0
    else:
        assert not rot and "OLD.NS" in e.portfolio.positions
        if refetch == 118.5:
            assert any(r.get("action") == "ROTATION_PRICE_FELL" for r in e.portfolio.decision_journal)


def _scan_frames(e):
    import trading.engine as eng_mod
    return eng_mod.fetch_daily(["UPP.NS"])



def test_a_failed_re_fetch_is_not_repeated_for_every_later_name(eng):
    for t in ("A.NS", "B.NS"):
        _hold(eng, t)
    eng._st["px"] = {"A.NS": 112.0, "B.NS": 112.0}
    eng._st["refetch"] = False
    eng.refresh()
    refetches = eng._st["calls"][1:]
    assert len(refetches) == 1, refetches           # one book re-fetch, not one per name
    assert set(eng.portfolio.positions) == {"A.NS", "B.NS"}


def test_a_re_fetch_that_misses_a_name_keeps_its_old_price_and_evidence_together(eng, monkeypatch):
    batch = _batch({"A.NS": 100.0, "B.NS": 100.0}, 90)

    def partial(tickers, upstox_client=None):
        out = qe.QuoteBatch({"A.NS": 101.0}, evidence={"A.NS": _ev(101.0, 0),
                            "B.NS": qe.make(None, "unavailable")})
        return out
    monkeypatch.setattr("trading.engine.routed_fetch_quotes", partial)
    eng._refetch_quotes(["A.NS", "B.NS"], batch)
    assert batch["A.NS"] == 101.0 and batch.evidence["A.NS"]["price"] == 101.0
    assert batch["B.NS"] == 100.0 and batch.evidence["B.NS"]["source"] == "upstox"


def test_a_danger_half_exit_fills_when_the_fresh_price_equals_the_old(eng, monkeypatch):
    from trading import danger
    _hold(eng, "A.NS", target=200.0, stop=50.0)
    eng._st["px"] = {"A.NS": 99.0}
    eng._st["fresh_px"] = {"A.NS": 99.0}                # same price, fresh receipt
    eng._st["calls"].append(["primed"])
    two = list(danger.VERIFIED)[:2]
    monkeypatch.setattr(danger, "evaluate_stock", lambda *a, **k: list(two))
    monkeypatch.setattr(danger, "auto_mode_active", lambda *a, **k: True)
    monkeypatch.setattr(danger, "externals_for", lambda *a, **k: {})
    eng._danger_pass(qe.select(_batch({"A.NS": 99.0}, 90), lambda t, v: True),
                     {"A.NS": _frame(seed=2)}, datetime.utcnow())
    assert eng.portfolio.positions["A.NS"].qty == 50
