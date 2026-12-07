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

from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from trading import quote_evidence as qe
from trading.config import Config
from trading import engine as engine_mod
from trading.engine import TradingEngine
from trading.exit_levels import stop_hit, trail_level
from trading.exits import check_exit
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


def _hold(e, ticker, *, below_stop, **kw):
    last = float(e._frames[ticker]["Close"].iloc[-1])
    entry = last / 0.90 if below_stop else last / 1.02      # -10% vs +2%
    p = e.portfolio
    fields = dict(ticker=ticker, qty=100, entry_price=entry, entry_date=datetime(2026, 11, 2),
                  sector="Test", peak_price=entry, entry_score=70.0, reasoning="fixture",
                  mode="nifty200_momentum", stop_price=entry * 0.95, target_price=entry * 1.20)
    fields.update(kw)
    p.positions[ticker] = PaperPosition(**fields)
    p.cash -= 100 * fields["entry_price"]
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
    assert eng._stop_sweep({"DOWN.NS": float(eng._frames["DOWN.NS"]["Close"].iloc[-1])}) == ([], [])
    assert "DOWN.NS" in eng.portfolio.positions


def test_no_executable_quote_means_no_early_sale(eng):
    _hold(eng, "DOWN.NS", below_stop=True)
    eng._state["expired"] = True                 # the quote is already stale
    assert eng._stop_sweep({"DOWN.NS": float(eng._frames["DOWN.NS"]["Close"].iloc[-1])}) == ([], [])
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


# ----------------------------------------------------------- review of 7 Dec
# Three reviewers mutated the sweep and found guards no test pinned. Each test
# below fails when its guard is removed.

def test_the_sale_records_that_the_context_comes_after_it(eng):
    _hold(eng, "DOWN.NS", below_stop=True)
    eng.refresh()
    trade = eng.portfolio.trades[-1]
    ctx = trade.trade_evidence["exit"]["market_context"]
    assert ctx["status"] == "unknown" and ctx["reason"] == "stop_sold_before_context_load"
    line = [r for r in eng.portfolio.decision_journal if r.get("action") == "EXIT_CONTEXT"]
    assert len(line) == 1 and line[0]["ticker"] == "DOWN.NS"
    assert line[0]["for_trade_id"] == trade.trade_evidence["trade_id"]
    assert line[0]["for_decision_id"] == trade.trade_evidence["exit"]["id"]
    # its own id: /decisions/<sale id> keeps finding the SELL row
    assert line[0]["evidence"]["id"] != trade.trade_evidence["exit"]["id"]
    assert "decision_id" not in line[0]
    assert line[0]["evidence"]["path"] == "exit_context"     # the sale row keeps "exit"
    sells = [r for r in eng.portfolio.decision_journal if r.get("action") == "SELL"]
    assert eng.portfolio.decision_journal.index(sells[-1]) < eng.portfolio.decision_journal.index(line[0])


def test_quote_expiring_between_the_check_and_the_sale_means_no_sale(eng, monkeypatch):
    _hold(eng, "DOWN.NS", below_stop=True)
    real = engine_mod.check_exit

    def expire_after(*a, **k):
        out = real(*a, **k)
        eng._state["expired"] = True             # the quote goes stale right here
        return out
    monkeypatch.setattr(engine_mod, "check_exit", expire_after)
    price = float(eng._frames["DOWN.NS"]["Close"].iloc[-1])
    assert eng._stop_sweep({"DOWN.NS": price}) == ([], [])
    assert "DOWN.NS" in eng.portfolio.positions and not eng.portfolio.trades


def test_market_closing_between_the_check_and_the_sale_means_no_sale(eng, monkeypatch):
    _hold(eng, "DOWN.NS", below_stop=True)
    eng._state["expired"] = False
    calls = []
    monkeypatch.setattr(eng, "_trading_allowed", lambda now=None: calls.append(now) and False)
    price = float(eng._frames["DOWN.NS"]["Close"].iloc[-1])
    assert eng._stop_sweep({"DOWN.NS": price}) == ([], [])
    assert calls, "the pre-sale session check must run"
    assert "DOWN.NS" in eng.portfolio.positions and not eng.portfolio.trades


@pytest.mark.parametrize("case", ["target", "trail", "max_hold"])
def test_only_the_stop_moves_earlier(eng, case):
    """A holding due on another rule is NOT sold by the early check; with the
    quote expired by the history load, the full loop holds it as before."""
    last = float(eng._frames["UP.NS"]["Close"].iloc[-1])
    kw = {"target": dict(entry_price=last / 1.25, target_price=last * 0.99, stop_price=last * 0.5),
          "trail": dict(entry_price=last / 1.02, peak_price=last * 1.30, stop_price=last * 0.5,
                        target_price=last * 2.0),
          "max_hold": dict(entry_price=last / 1.02, entry_date=datetime(2024, 1, 1),
                           stop_price=last * 0.5, target_price=last * 2.0)}[case]
    _hold(eng, "UP.NS", below_stop=False, **kw)
    pos = eng.portfolio.positions["UP.NS"]
    xcfg = eng._exit_cfg(pos, eng.cfg)
    assert check_exit(pos, last, 70.0, xcfg, datetime.utcnow())[0]   # due on its own rule
    eng.refresh()
    assert "UP.NS" in eng.portfolio.positions and not eng.portfolio.trades


def test_stop_hit_is_off_under_buy_and_hold():
    cfg = Config()
    cfg.disable_exits = True
    pos = PaperPosition(ticker="X.NS", qty=1, entry_price=100.0, entry_date=datetime(2026, 11, 2),
                        sector="T", peak_price=100.0, entry_score=70.0, reasoning="f",
                        stop_price=95.0, target_price=0.0)
    assert stop_hit(pos, 90.0, cfg) is False
    cfg.disable_exits = False
    assert stop_hit(pos, 90.0, cfg) is True


def test_a_fault_in_the_early_check_leaves_the_book_to_the_full_loop(eng, monkeypatch):
    _hold(eng, "DOWN.NS", below_stop=True)

    def boom(*a, **k):
        raise RuntimeError("fixture fault")
    monkeypatch.setattr(engine_mod, "stop_hit", boom, raising=False)
    import trading.exit_levels as levels_mod
    monkeypatch.setattr(levels_mod, "stop_hit", boom)
    out = eng.refresh()                           # must not raise
    assert "DOWN.NS" in eng.portfolio.positions   # quote expired: full loop holds it
    assert isinstance(out, dict)


def test_an_intraday_holding_due_for_square_off_is_left_to_deadline_recovery(eng, monkeypatch):
    _hold(eng, "DOWN.NS", below_stop=True, mode="intraday")
    eng._state["expired"] = False
    monkeypatch.setattr("trading.engine.ir.is_due", lambda pos, now: True)
    price = float(eng._frames["DOWN.NS"]["Close"].iloc[-1])
    assert eng._stop_sweep({"DOWN.NS": price}) == ([], [])
    assert "DOWN.NS" in eng.portfolio.positions


def test_live_quote_shape_delayed_candle_expiring_during_the_history_load(tmp_path, monkeypatch):
    """No executable() patch: a router-shaped 1-minute delayed quote, and a
    history load that takes five minutes. The old order held the holding
    (the candle expired); now the stop sells it on the fresh candle."""
    from freezegun import freeze_time
    with freeze_time("2026-12-07 04:31:00") as fz:   # 10:01 IST
        cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum")
        cfg.apply_mode_preset()
        e = TradingEngine(cfg, Portfolio.fresh(cfg))
        frames = {"DOWN.NS": _frame(seed=3), cfg.benchmark: _frame(seed=4)}
        last = float(frames["DOWN.NS"]["Close"].iloc[-1])
        entry = last / 0.90

        def fake_quotes(tickers, upstox_client=None):
            b = qe.QuoteBatch()
            for t in tickers:
                if t in frames:
                    b[t] = last
                    b.evidence[t] = qe.make(last, "upstox_1min_delayed",
                                            provider_at="2026-12-07T10:00:00+05:30",
                                            interval="1m", timestamp_kind="bar_start")
            return b

        def slow_history(tickers, period="6mo"):
            fz.tick(timedelta(minutes=5))
            tickers = [tickers] if isinstance(tickers, str) else tickers
            return {t: frames[t].copy() for t in tickers if t in frames}

        monkeypatch.setattr("trading.engine.fetch_daily", slow_history)
        monkeypatch.setattr("trading.engine.routed_fetch_quotes", fake_quotes)
        e.portfolio.positions["DOWN.NS"] = PaperPosition(
            ticker="DOWN.NS", qty=100, entry_price=entry, entry_date=datetime(2026, 11, 2),
            sector="Test", peak_price=entry, entry_score=70.0, reasoning="fixture",
            mode="nifty200_momentum", stop_price=entry * 0.95, target_price=entry * 1.20)
        e.portfolio.cash -= 100 * entry
        e.refresh()
        assert [t.reason for t in e.portfolio.trades] == ["STOP_LOSS"]
        ev = e.portfolio.trades[-1].trade_evidence["exit"]
        assert ev["quote"]["source"] == "upstox_1min_delayed"
        assert ev["quote"]["execution_eligible"] is True
        assert ev["stop_checked_before_rescoring"] is True


# ------------------------------------------- trail_level == check_exit's trail

@pytest.mark.parametrize("mode", ["intraday", "swing", "short", "positional", "nifty200_momentum"])
@pytest.mark.parametrize("ocean", [False, True])
@pytest.mark.parametrize("score", [70.0, 50.0])
def test_trail_level_is_check_exit_s_trailing_stop(mode, ocean, score):
    from trading.modes import PRESETS
    cfg = Config(mode=mode)
    cfg.apply_mode_preset()
    assert cfg.trailing_stop_pct == PRESETS[mode].trailing_stop_pct
    for peak in (100.0, 104.0, 112.0, 130.0):
        pos = PaperPosition(ticker="X.NS", qty=1, entry_price=100.0, entry_date=datetime(2026, 11, 2),
                            sector="T", peak_price=peak, entry_score=70.0, reasoning="f",
                            stop_price=1.0, target_price=10_000.0,
                            tags=["ocean"] if ocean else [])
        level = trail_level(pos, 99.0, score, cfg)
        for price in (40.0, 60.0, 80.0, 90.0, 95.0, 97.0, 99.0, 99.9):
            if price > peak:
                continue
            probe = PaperPosition(**{**pos.__dict__})
            hit, reason = check_exit(probe, price, score, cfg)
            expect = level is not None and price <= level * (1 - 1e-12)
            if level is not None and abs(price - level) < 1e-9:
                continue                           # on the line: float rounding either way
            assert (reason == "TRAILING_STOP") is expect, (mode, ocean, score, peak, price, level)


# ---------------------------------------------------- second review, 7 Dec

def test_the_trade_itself_carries_the_context_read_after_the_sale(eng):
    _hold(eng, "DOWN.NS", below_stop=True)
    eng.refresh()
    ex = eng.portfolio.trades[-1].trade_evidence["exit"]
    assert ex["market_context"]["reason"] == "stop_sold_before_context_load"   # as at the sale
    after = ex["market_context_after_sale"]
    assert after["read_after_sale"] is True and after["ticker"] == "DOWN.NS"
    line = next(r for r in eng.portfolio.decision_journal if r.get("action") == "EXIT_CONTEXT")
    assert line["evidence"]["market_context"] == after
    sell = [r for r in eng.portfolio.decision_journal if r.get("action") == "SELL"][-1]
    assert sell["evidence"]["market_context"]["reason"] == "stop_sold_before_context_load"
    assert "market_context_after_sale" not in sell["evidence"]        # the sale row is not rewritten


def test_an_intraday_name_sold_early_adds_no_five_minute_read(eng, monkeypatch):
    _hold(eng, "DOWN.NS", below_stop=True, mode="intraday")
    monkeypatch.setattr("trading.engine.ir.is_due", lambda pos, now: False)
    monkeypatch.setattr(eng, "square_off_intraday", lambda *a, **k: [])
    fetched = []
    monkeypatch.setattr("trading.engine.idata.fetch",
                        lambda names, *a, **k: fetched.append(list(names)) or ({}, {}))
    eng.refresh()
    assert [t.reason for t in eng.portfolio.trades] == ["STOP_LOSS"]
    assert not fetched                                     # no 5-minute read for a sold name
    after = eng.portfolio.trades[-1].trade_evidence["exit"]["market_context_after_sale"]
    assert "daily context" in after["interval_note"]
