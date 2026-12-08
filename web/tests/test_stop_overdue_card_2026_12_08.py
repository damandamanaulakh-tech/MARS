"""Row S5 on the Positions page and the phone: a holding the watchdog flagged
(its last completed session closed under its stop, not sold) is listed as due
on the At-risk card - with no live price too - while the flag still says what
the next in-session check does; and the 30-minute check pushes it."""
from datetime import datetime, timedelta
from unittest.mock import patch

from trading.stop_watch import next_check_session
from web import push_ntfy, scheduler, state
from web.tests.test_at_risk_list_2026_12_07 import _page, _pos
from web.tests.test_push_ntfy import _FakeDB, _wire


def _with_line(close_date, close=94.0, stop=95.0):
    p = state.portfolio()
    before = len(p.decision_journal)
    p.decision_journal.append({"ts": datetime.utcnow().isoformat(), "action": "STOP_OVERDUE",
                               "ticker": "LATE.NS", "close_date": close_date,
                               "close": close, "stop": stop, "why": "fixture"})
    return p, before


def _block(html):
    return html.split("at_risk_marker", 1)[1].split("marker_legend_marker", 1)[0]


def test_a_flagged_holding_is_listed_as_due_with_its_close_and_stop(monkeypatch):
    day = next_check_session(datetime.utcnow()).isoformat()
    p, before = _with_line(day)
    try:
        html = _page(monkeypatch, {"LATE.NS": _pos("LATE.NS", 100.0, 95.0)}, {"LATE.NS": 97.0})
    finally:
        del p.decision_journal[before:]
    block = _block(html)
    assert 'data-at-risk-row="LATE.NS" data-advice="stop_overdue_due"' in block
    assert f"It closed at ₹94.00 on {day}" in block and "(₹95.00)" in block


def test_a_flag_about_an_older_day_is_not_shown(monkeypatch):
    old = (datetime.utcnow().date() - timedelta(days=12)).isoformat()
    p, before = _with_line(old)
    try:
        html = _page(monkeypatch, {"LATE.NS": _pos("LATE.NS", 100.0, 95.0)}, {"LATE.NS": 97.0})
    finally:
        del p.decision_journal[before:]
    assert 'data-advice="stop_overdue_due"' not in html


def test_a_stop_lowered_under_the_close_since_ends_the_flag(monkeypatch):
    day = next_check_session(datetime.utcnow()).isoformat()
    p, before = _with_line(day)
    try:
        html = _page(monkeypatch, {"LATE.NS": _pos("LATE.NS", 100.0, 90.0)}, {"LATE.NS": 97.0})
    finally:
        del p.decision_journal[before:]
    assert 'data-advice="stop_overdue_due"' not in html


def test_a_flagged_holding_without_a_live_price_is_still_named(monkeypatch):
    day = next_check_session(datetime.utcnow()).isoformat()
    p, before = _with_line(day)
    try:
        html = _page(monkeypatch, {"LATE.NS": _pos("LATE.NS", 100.0, 95.0)}, {})
    finally:
        del p.decision_journal[before:]
    block = _block(html)
    assert 'data-at-risk-row="LATE.NS" data-advice="stop_overdue_no_price"' in block
    assert f"It closed at ₹94.00 on {day}" in block and "no live price now" in block


def test_a_flag_written_early_in_a_long_pass_still_reaches_the_phone(monkeypatch):
    fake = _FakeDB(); _wire(monkeypatch, fake)
    push_ntfy.enable()
    fake.doc["last_push_ts"] = "2026-12-08T03:00:00"
    p = state.portfolio()
    saved = list(p.decision_journal)
    p.decision_journal = ([{"ts": "2026-12-08T03:45:00", "action": "STOP_OVERDUE", "ticker": "LATE.NS",
                            "why": "closed under its stop"}]
                          + [{"ts": "2026-12-08T03:45:01", "action": "EXIT_DECISION"}] * 450)
    try:
        with patch("web.push_ntfy.httpx.post") as post:
            post.return_value.status_code = 200
            assert push_ntfy.push_journal_events() == 1
            assert "LATE.NS" in post.call_args[1]["content"].decode()
    finally:
        p.decision_journal = saved


def test_the_thirty_minute_check_pushes_its_events(monkeypatch):
    calls = []
    monkeypatch.setattr("trading.calendars.is_market_open", lambda *a, **k: True)
    monkeypatch.setattr(scheduler, "apply_corporate_actions_job", lambda *a, **k: None)
    monkeypatch.setattr(state.engine(), "refresh", lambda *a, **k: {})
    monkeypatch.setattr(scheduler, "_check_pending_orders", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "_push_phone_alerts", lambda where: calls.append(where))
    scheduler._session_refresh()
    assert calls == ["session"]
