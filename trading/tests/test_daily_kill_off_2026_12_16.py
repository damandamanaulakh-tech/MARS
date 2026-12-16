"""Row S10 part 1 (owner answers of 1-3 Dec 2026, built 16 Dec): "2% for
book sell is not a rule anymore ... not for whole book ever" and "New buy
will not stop: remove this rule too, as well as the whole sell".

With cfg.daily_kill_switch_enabled False the daily -2% rule never latches:
a losing day sells nothing (no KILL_SWITCH trade) and refuses no buy (no
kill_switch_active skip), and a latch stored earlier the same day is not
restored after a restart. The Config default stays True so the committed
replays and studies are unchanged.
"""
from __future__ import annotations

from datetime import datetime

from trading.config import Config
from trading.risk import RiskState, can_open, kill_switch_enabled
from trading.engine import TradingEngine
from trading.paper import Portfolio

from trading.tests.test_fill_price_age_2026_12_08 import eng, _hold   # noqa: F401


def test_the_code_default_stays_on_so_replays_and_studies_do_not_move():
    assert Config().daily_kill_switch_enabled is True
    assert Config().daily_loss_halt_pct == -0.02
    assert kill_switch_enabled(object()) is True      # a config without the field: old rule


def test_off_the_switch_never_latches_on_a_losing_day():
    cfg = Config()
    r = RiskState(cfg, 1_000_000.0)
    cfg.daily_kill_switch_enabled = False
    assert r.check_kill_switch(900_000.0) is False   # -10% on the day
    assert r.kill_switch is False
    cfg.daily_kill_switch_enabled = True
    assert r.check_kill_switch(900_000.0) is True    # same day, rule back on: old behaviour


def test_off_releases_a_latch_already_held():
    cfg = Config()
    r = RiskState(cfg, 1_000_000.0)
    assert r.check_kill_switch(970_000.0) is True
    cfg.daily_kill_switch_enabled = False
    assert r.check_kill_switch(970_000.0) is False
    assert r.kill_switch is False


def test_can_open_never_refuses_on_a_latch_while_the_rule_is_off():
    cfg = Config()
    r = RiskState(cfg, 5_00_00_000.0)
    r.kill_switch = True                     # a latch set by hand, as a restart might
    ok, why, _ = can_open(r, 5_00_00_000.0, 5_00_00_000.0, {}, "A.NS", 100.0, cfg)
    assert why == "kill_switch_active" and not ok
    cfg.daily_kill_switch_enabled = False
    ok, why, _ = can_open(r, 5_00_00_000.0, 5_00_00_000.0, {}, "A.NS", 100.0, cfg)
    assert why != "kill_switch_active"


def test_off_a_latched_day_sells_nothing_at_the_exit_check(eng, monkeypatch):
    """The whole-book sale: with the rule ON a latched day sells A.NS as
    KILL_SWITCH (the existing behaviour); OFF it is not sold."""
    for on, sold in ((True, True), (False, False)):
        eng.portfolio.positions.clear()
        eng.portfolio.trades.clear()
        eng._st["calls"].clear()
        _hold(eng, "A.NS", target=200.0, stop=50.0)
        eng._st["px"] = {"A.NS": 99.0}
        eng._st["fresh_px"] = {"A.NS": 98.0}
        eng._st["refetch"] = True
        eng.cfg.daily_kill_switch_enabled = on
        monkeypatch.setattr(eng, "_roll_risk_day", lambda *a, **k: None)
        monkeypatch.setattr(eng, "_update_drawdown", lambda *a, **k: [])
        eng.risk.kill_switch = True
        eng.refresh()
        trades = [t for t in eng.portfolio.trades if t.reason == "KILL_SWITCH"]
        assert bool(trades) is sold, on
        assert ("A.NS" in eng.portfolio.positions) is (not sold)


def test_off_a_real_losing_day_does_not_latch_at_the_exit_check(eng, monkeypatch):
    """A -40% day measured by the exit check itself (not a hand-set latch):
    ON it latches and is stored for the day; OFF nothing latches or is stored."""
    for on in (True, False):
        eng.portfolio.positions.clear()
        eng.portfolio.trades.clear()
        _hold(eng, "A.NS", target=200.0, stop=1.0)
        eng._st["px"] = {"A.NS": 99.0}
        eng.cfg.daily_kill_switch_enabled = on
        eng.portfolio.risk_day = datetime.utcnow().date().isoformat()
        eng.portfolio.risk_day_killed = False
        eng.risk.kill_switch = False
        eng.risk.day_start_equity = eng.portfolio.equity({"A.NS": 99.0}) / 0.6
        eng.portfolio.risk_day_equity = eng.risk.day_start_equity
        monkeypatch.setattr(eng, "_update_drawdown", lambda *a, **k: [])
        eng.refresh()
        assert bool(eng.portfolio.risk_day_killed) is on, on
        assert bool(eng.risk.kill_switch) is on, on


def test_off_a_latch_stored_earlier_today_is_not_restored_after_a_restart(tmp_path):
    cfg = Config(state_dir=str(tmp_path))
    p = Portfolio.fresh(cfg)
    p.risk_day = datetime.utcnow().date().isoformat()
    p.risk_day_equity = p.cash
    p.risk_day_killed = True
    eng = TradingEngine(cfg, p)
    eng._roll_risk_day(p.cash, datetime.utcnow())
    assert eng.risk.kill_switch is True               # ON: the old restore
    cfg.daily_kill_switch_enabled = False
    eng2 = TradingEngine(cfg, p)
    eng2._roll_risk_day(p.cash, datetime.utcnow())
    assert eng2.risk.kill_switch is False


def test_off_the_day_roll_line_says_the_rule_is_off(tmp_path):
    cfg = Config(state_dir=str(tmp_path))
    cfg.daily_kill_switch_enabled = False
    p = Portfolio.fresh(cfg)
    eng = TradingEngine(cfg, p)
    eng._roll_risk_day(p.cash, datetime.utcnow())
    line = [r for r in p.decision_journal if r.get("action") == "RISK_DAY_ROLL"][-1]
    assert "OFF" in line["why"] and "re-armed" not in line["why"]


def test_off_a_latch_the_check_never_reaches_still_sells_nothing(eng, monkeypatch):
    """The exit pass judges the day's loss only when every holding has a mark;
    otherwise a latch from earlier (an older build, a restore) reaches the
    sale block untouched. With the rule off that block must still sell
    nothing; with it on the latch sells as before."""
    monkeypatch.setattr(eng, "_risk_marks_ready", lambda *a, **k: False)
    monkeypatch.setattr(eng, "_roll_risk_day", lambda *a, **k: None)
    monkeypatch.setattr(eng, "_update_drawdown", lambda *a, **k: [])
    for on, sold in ((True, True), (False, False)):
        eng.portfolio.positions.clear()
        eng.portfolio.trades.clear()
        eng._st["calls"].clear()
        _hold(eng, "A.NS", target=200.0, stop=50.0)
        eng._st["px"] = {"A.NS": 99.0}
        eng._st["fresh_px"] = {"A.NS": 98.0}
        eng._st["refetch"] = True
        eng.cfg.daily_kill_switch_enabled = on
        eng.risk.kill_switch = True
        eng.refresh()
        trades = [t for t in eng.portfolio.trades if t.reason == "KILL_SWITCH"]
        assert bool(trades) is sold, on
