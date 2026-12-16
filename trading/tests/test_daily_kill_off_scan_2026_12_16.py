"""Row S10 part 1: a day the old rule would have halted still buys when the
rule is switched off (the scan's own -2% check and a stored latch)."""
from __future__ import annotations

from datetime import datetime as _dt

from trading.tests.test_engine_direct import eng   # noqa: F401


def _latched_today(e):
    e.portfolio.risk_day = _dt.utcnow().date().isoformat()
    e.portfolio.risk_day_equity = e.portfolio.cash
    e.portfolio.risk_day_killed = True


def test_on_a_latched_day_blocks_every_entry(eng):
    _latched_today(eng)
    eng.scan()
    assert eng.portfolio.last_scan_opened == []
    assert any(s["reason"] == "kill_switch_active" for s in eng.portfolio.last_scan_skipped)


def test_off_a_latched_day_refuses_no_buy_for_the_kill_switch(eng):
    eng.cfg.daily_kill_switch_enabled = False
    _latched_today(eng)
    eng.scan()
    assert not any(s["reason"] == "kill_switch_active" for s in eng.portfolio.last_scan_skipped)
    assert eng.risk.kill_switch is False
    assert not any(r.get("action") == "KILL_SWITCH_SCAN" for r in eng.portfolio.decision_journal)
