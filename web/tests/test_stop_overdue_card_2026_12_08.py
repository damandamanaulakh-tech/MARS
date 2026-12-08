"""Row S5 on the Positions page: a holding the watchdog flagged (its last
completed day closed under its stop, not sold) is listed as due on the
At-risk card, with the close, the stop and when it sells."""
from datetime import datetime, timedelta

from trading.calendars import is_trading_day
from trading.stop_watch import previous_session
from web import state
from web.routes.positions import _today_ist
from web.tests.test_at_risk_list_2026_12_07 import _page, _pos


def _with_line(close_date):
    p = state.portfolio()
    before = len(p.decision_journal)
    p.decision_journal.append({"ts": datetime.utcnow().isoformat(), "action": "STOP_OVERDUE",
                               "ticker": "LATE.NS", "close_date": close_date,
                               "close": 94.0, "stop": 95.0, "why": "fixture"})
    return p, before


def test_a_flagged_holding_is_listed_as_due_with_its_close_and_stop(monkeypatch):
    last = previous_session(_today_ist(), is_trading_day).isoformat()
    p, before = _with_line(last)
    try:
        html = _page(monkeypatch, {"LATE.NS": _pos("LATE.NS", 100.0, 95.0)}, {"LATE.NS": 97.0})
    finally:
        del p.decision_journal[before:]
    block = html.split("at_risk_marker", 1)[1].split("marker_legend_marker", 1)[0]
    assert 'data-at-risk-row="LATE.NS" data-advice="stop_overdue_due"' in block
    assert f"It closed at ₹94.00 on {last}" in block and "(₹95.00)" in block


def test_a_line_about_an_older_day_is_not_shown(monkeypatch):
    old = (_today_ist() - timedelta(days=12)).isoformat()
    p, before = _with_line(old)
    try:
        html = _page(monkeypatch, {"LATE.NS": _pos("LATE.NS", 100.0, 95.0)}, {"LATE.NS": 97.0})
    finally:
        del p.decision_journal[before:]
    assert 'data-advice="stop_overdue_due"' not in html
