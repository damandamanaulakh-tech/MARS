"""Row S5 (owner 2 Dec: "Sell at the next pass"; 8 Dec: "day's close only"):
a holding whose last completed day closed at or under its stop, with no sale,
is sold at the next in-session check - even if the price recovered since."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from trading import quote_evidence as qe, stop_watch as sw
from trading.config import Config
from trading.engine import TradingEngine
from trading.paper import PaperPosition, Portfolio

TODAY = datetime.now(timezone.utc).astimezone(sw.IST).date()


def _frame(last_close, last_day=None, n=300):
    last_day = last_day or (TODAY - timedelta(days=1))
    idx = pd.bdate_range(end=pd.Timestamp(last_day), periods=n)
    close = np.linspace(120.0, last_close, n)
    return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99,
                         "Close": close, "Volume": np.full(n, 5e6)}, index=idx)


def _pos(**kw):
    base = dict(ticker="A.NS", qty=100, entry_price=100.0,
                entry_date=datetime.utcnow() - timedelta(days=10), sector="T", peak_price=100.0,
                entry_score=70.0, reasoning="f", mode="swing", stop_price=95.0, target_price=130.0)
    base.update(kw)
    return PaperPosition(**base)


# ------------------------------------------------------------------ the rule

def test_a_close_under_the_stop_is_overdue_and_one_above_is_not():
    cfg = Config(mode="swing")
    late = sw.overdue(_pos(), _frame(94.0), datetime.utcnow(), cfg)
    assert late and late["close"] == 94.0 and late["stop"] == 95.0
    assert sw.overdue(_pos(), _frame(95.0), datetime.utcnow(), cfg)          # at the stop counts
    assert sw.overdue(_pos(), _frame(95.5), datetime.utcnow(), cfg) is None


def test_only_a_completed_day_counts_never_today_s_forming_bar():
    cfg = Config(mode="swing")
    f = _frame(99.0, last_day=TODAY - timedelta(days=1))
    f.loc[pd.Timestamp(TODAY)] = f.iloc[-1] * 0 + 90.0      # today's bar under the stop
    assert sw.overdue(_pos(), f, datetime.utcnow(), cfg) is None


def test_a_stop_raised_after_that_close_does_not_count():
    cfg = Config(mode="swing")
    pos = _pos(stop_price=97.5)
    pos.trade_evidence = {"amendments": [{"at": datetime.now(timezone.utc).isoformat(),
                                           "reason": "DANGER_TIGHTEN",
                                           "before": {"stop": 95.0}, "after": {"stop": 97.5}}]}
    assert sw.overdue(pos, _frame(96.0), datetime.utcnow(), cfg) is None    # 96 < 97.5 but stop set today
    assert sw.stop_set_since(pos) > datetime.now(timezone.utc) - timedelta(minutes=5)


def test_a_holding_bought_after_that_close_does_not_count():
    cfg = Config(mode="swing")
    pos = _pos(entry_date=datetime.utcnow())
    assert sw.overdue(pos, _frame(90.0), datetime.utcnow(), cfg) is None


def test_a_close_before_a_split_restated_the_stop_does_not_count():
    cfg = Config(mode="swing")
    pos = _pos(ca_applied=[f"A.NS|{TODAY.isoformat()}"])
    assert sw.overdue(pos, _frame(90.0), datetime.utcnow(), cfg) is None


def test_intraday_and_buy_and_hold_are_left_out():
    cfg = Config(mode="swing")
    assert sw.overdue(_pos(mode="intraday"), _frame(90.0), datetime.utcnow(), cfg) is None
    cfg.disable_exits = True
    assert sw.overdue(_pos(), _frame(90.0), datetime.utcnow(), cfg) is None


def test_no_stored_stop_uses_the_segment_percentage_like_check_exit():
    cfg = Config(mode="swing")
    cfg.stop_loss_pct = -0.05
    assert sw.overdue(_pos(stop_price=0.0), _frame(94.9), datetime.utcnow(), cfg)
    assert sw.overdue(_pos(stop_price=0.0), _frame(95.1), datetime.utcnow(), cfg) is None


def test_missing_or_broken_history_never_flags():
    cfg = Config(mode="swing")
    assert sw.overdue(_pos(), None, datetime.utcnow(), cfg) is None
    f = _frame(90.0)
    f.iloc[-1, f.columns.get_loc("Close")] = float("nan")
    assert sw.overdue(_pos(), f, datetime.utcnow(), cfg) is None


# --------------------------------------------------------------- the engine

@pytest.fixture()
def eng(tmp_path, monkeypatch):
    cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum")
    cfg.apply_mode_preset()
    e = TradingEngine(cfg, Portfolio.fresh(cfg))
    frames = {}
    monkeypatch.setattr("trading.engine.fetch_daily",
                        lambda tickers, period="6mo": {t: frames[t].copy() for t in
                                                       ([tickers] if isinstance(tickers, str) else tickers)
                                                       if t in frames})
    live = {}
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: qe.QuoteBatch(
                            {t: live[t] for t in tickers if t in live},
                            evidence={t: qe.make(live[t], "upstox") for t in tickers if t in live}))
    monkeypatch.setattr(e, "square_off_intraday", lambda *a, **k: [])
    # the score rule is not under test: a healthy score, so only the stop rules decide
    monkeypatch.setattr("trading.engine.score_for_mode", lambda *a, **k: (80.0, {}))
    e._frames, e._live = frames, live
    frames[cfg.benchmark] = _frame(100.0)
    return e


def _hold(e, ticker="A.NS", **kw):
    pos = _pos(ticker=ticker, mode="swing", **kw)
    e.portfolio.positions[ticker] = pos
    e.portfolio.cash -= pos.qty * pos.entry_price
    return pos


def test_the_exit_pass_sells_a_holding_whose_day_closed_under_its_stop(eng):
    _hold(eng)                                  # stop 95
    eng._frames["A.NS"] = _frame(94.0)          # yesterday closed under it
    eng._live["A.NS"] = 97.0                    # recovered today: the stop itself does not fire
    eng.refresh()
    t = eng.portfolio.trades[-1]
    assert t.ticker == "A.NS" and t.reason == "STOP_OVERDUE"
    g = t.trade_evidence["exit"]["gates"]["stop_close"]
    assert g["state"] == "passed" and g["value"] == 94.0 and g["threshold"] == 95.0
    lines = [r for r in eng.portfolio.decision_journal if r.get("action") == "STOP_OVERDUE"]
    assert len(lines) == 1 and lines[0]["close_date"] == (TODAY - timedelta(days=1)).isoformat()


def test_no_close_under_the_stop_means_no_sale(eng):
    _hold(eng)
    eng._frames["A.NS"] = _frame(96.0)
    eng._live["A.NS"] = 97.0
    eng.refresh()
    assert "A.NS" in eng.portfolio.positions and not eng.portfolio.trades


def test_market_closed_records_it_and_sells_nothing(eng, monkeypatch):
    _hold(eng)
    eng._frames["A.NS"] = _frame(94.0)
    eng._live["A.NS"] = 97.0
    monkeypatch.setattr(eng, "_trading_allowed", lambda now=None: False)
    eng.refresh()
    eng.refresh()
    assert "A.NS" in eng.portfolio.positions and not eng.portfolio.trades
    acts = [r.get("action") for r in eng.portfolio.decision_journal if r.get("ticker") == "A.NS"]
    assert acts.count("STOP_OVERDUE") == 1 and "EXIT_DUE_MARKET_CLOSED" in acts


def test_the_trade_check_page_reads_it_as_met():
    from web import exit_rule_check as erc
    assert erc.gate_for("STOP_OVERDUE") == "stop_close"
    assert erc._values_agree("stop_close", {"value": 94.0, "threshold": 95.0}) is True
    assert erc._values_agree("stop_close", {"value": 96.0, "threshold": 95.0}) is False


def test_it_counts_in_the_measured_record_and_reaches_the_phone():
    from trading import measured_kelly
    from web import push_ntfy
    assert "STOP_OVERDUE" in measured_kelly.STRATEGY_REASONS
    assert "STOP_OVERDUE" in push_ntfy.PUSH_ACTIONS


def test_previous_session_skips_weekends_and_holidays():
    mon = date(2026, 12, 7)
    assert sw.previous_session(mon, lambda d: d.weekday() < 5) == date(2026, 12, 4)
    assert sw.previous_session(date(2026, 12, 9), lambda d: d != date(2026, 12, 8)) == date(2026, 12, 7)
