"""Row X2 part 1 (owner 2 Dec: "Stop will also be checked"): every stop loss is
checked on the fresh quote BEFORE the exit pass loads history and re-scores.

The fault (engine.refresh): quotes are fetched first, then two years of history,
intraday bars and context are loaded, then each position is re-scored. A delayed
(1-minute) quote is executable only while its bar is current, so it can expire
during that work, and the loop then held a position that was already under its
stop ("quote_unavailable_or_non_executable" / "quote_expired_during_rescoring").
These tests drive the real refresh with only the network seams replaced.
"""
from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from trading import quote_evidence as qe
from trading.config import Config
from trading.engine import TradingEngine
from trading.exits import check_exit, stop_hit
from trading.paper import PaperPosition, Portfolio


def _frame(n=300, start=100.0, drift=0.0, seed=1):
    rng = np.random.default_rng(seed)
    close = start * np.cumprod(1 + drift / n + rng.normal(0, 0.004, n))
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=n)
    return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99,
                         "Close": close, "Volume": np.full(n, 5e6)}, index=idx)


@pytest.fixture()
def eng(tmp_path, monkeypatch):
    cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum")
    cfg.apply_mode_preset()
    e = TradingEngine(cfg, Portfolio.fresh(cfg))
    frames = {"DOWN.NS": _frame(seed=3), "UP.NS": _frame(seed=2),
              cfg.benchmark: _frame(seed=4)}
    state = {"expired": False, "history_loads": 0}

    def fake_fetch_daily(tickers, period="6mo"):
        if isinstance(tickers, str):
            tickers = [tickers]
        # the slow step: by the time it returns, the delayed quotes have expired
        state["history_loads"] += 1
        state["expired"] = True
        return {t: frames[t].copy() for t in tickers if t in frames}

    def fake_quotes(tickers, upstox_client=None):
        state["expired"] = False
        return {t: float(frames[t]["Close"].iloc[-1]) for t in tickers if t in frames}

    real_exec = qe.executable

    def executable(batch, ticker, now=None, **kw):
        return False if state["expired"] else real_exec(batch, ticker, now, **kw)

    monkeypatch.setattr("trading.engine.fetch_daily", fake_fetch_daily)
    monkeypatch.setattr("trading.engine.routed_fetch_quotes", fake_quotes)
    monkeypatch.setattr(qe, "executable", executable)
    e._frames, e._state = frames, state
    return e


def _hold(e, ticker, *, below_stop):
    last = float(e._frames[ticker]["Close"].iloc[-1])
    entry = last / 0.90 if below_stop else last / 1.02      # -10% vs +2%
    p = e.portfolio
    p.positions[ticker] = PaperPosition(
        ticker=ticker, qty=100, entry_price=entry, entry_date=datetime(2026, 11, 2),
        sector="Test", peak_price=entry, entry_score=70.0, reasoning="fixture",
        mode="nifty200_momentum", stop_price=entry * 0.95, target_price=entry * 1.20)
    p.cash -= 100 * entry
    return last


def test_a_stop_is_sold_on_the_fresh_quote_before_the_history_load(eng):
    last = _hold(eng, "DOWN.NS", below_stop=True)
    eng.refresh()
    p = eng.portfolio
    assert "DOWN.NS" not in p.positions
    trade = p.trades[-1]
    assert trade.ticker == "DOWN.NS" and trade.reason == "STOP_LOSS"
    assert trade.exit_price == pytest.approx(last, rel=0.02)
    ev = trade.trade_evidence["exit"]
    assert ev.get("stop_checked_before_rescoring") is True
    assert ev["gates"]["stop"]["state"] == "passed"
    # the full loop still ran its history load afterwards for the rest of the book
    assert eng._state["history_loads"] >= 1


def test_a_position_above_its_stop_is_left_to_the_full_loop(eng):
    _hold(eng, "UP.NS", below_stop=False)
    eng.refresh()
    p = eng.portfolio
    assert "UP.NS" in p.positions and not p.trades
    # with the quote expired, the full loop holds it exactly as before
    held = [r for r in p.decision_journal if r.get("action") == "EXIT_DECISION"
            and r.get("ticker") == "UP.NS"]
    assert held and held[-1]["why"] == "quote_unavailable_or_non_executable"


def test_one_sale_only_and_the_rest_of_the_book_untouched(eng):
    _hold(eng, "DOWN.NS", below_stop=True)
    _hold(eng, "UP.NS", below_stop=False)
    out = eng.refresh()
    assert [t.ticker for t in eng.portfolio.trades] == ["DOWN.NS"]
    assert out["exits_this_refresh"].count("DOWN.NS") == 1
    assert "UP.NS" in eng.portfolio.positions


def test_the_market_closed_pass_checks_but_sells_nothing(eng, monkeypatch):
    _hold(eng, "DOWN.NS", below_stop=True)
    monkeypatch.setattr(eng, "_trading_allowed", lambda now=None: False)
    eng.refresh()
    assert "DOWN.NS" in eng.portfolio.positions and not eng.portfolio.trades


def test_buy_and_hold_turns_the_early_stop_off_as_it_turns_the_stop_off(eng, monkeypatch):
    _hold(eng, "DOWN.NS", below_stop=True)
    eng._state["expired"] = False
    real = eng._exit_cfg

    def bh(pos, cfg):
        x = real(pos, cfg)
        x.disable_exits = True
        return x
    monkeypatch.setattr(eng, "_exit_cfg", bh)
    assert eng._stop_sweep({"DOWN.NS": float(eng._frames["DOWN.NS"]["Close"].iloc[-1])}) == []
    assert "DOWN.NS" in eng.portfolio.positions


def test_no_executable_quote_means_no_early_sale(eng):
    _hold(eng, "DOWN.NS", below_stop=True)
    eng._state["expired"] = True                 # the quote is already stale
    assert eng._stop_sweep({"DOWN.NS": float(eng._frames["DOWN.NS"]["Close"].iloc[-1])}) == []
    assert "DOWN.NS" in eng.portfolio.positions


@pytest.mark.parametrize("stop,price,entry,pct,expect", [
    (95.0, 95.0, 100.0, -0.05, True),     # at the stop
    (95.0, 95.01, 100.0, -0.05, False),
    (0.0, 95.0, 100.0, -0.05, True),      # no stop price: the percentage rule
    (0.0, 95.1, 100.0, -0.05, False),
])
def test_stop_hit_is_the_stop_rule_of_check_exit(stop, price, entry, pct, expect):
    cfg = Config()
    cfg.stop_loss_pct = pct
    pos = PaperPosition(ticker="X.NS", qty=1, entry_price=entry, entry_date=datetime(2026, 11, 2),
                        sector="T", peak_price=entry, entry_score=70.0, reasoning="f",
                        stop_price=stop, target_price=0.0)
    assert stop_hit(pos, price, cfg) is expect
    hit, reason = check_exit(pos, price, 70.0, cfg, datetime(2026, 11, 3))
    assert (reason == "STOP_LOSS") is expect
