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


def _flagged(day, close=94.0, stop=95.0, stop_price=95.0):
    pos = _pos("LATE.NS", 100.0, stop_price)
    pos.trade_evidence = {"schema": 1, "trade_id": "t", "amendments": [], "amendments_omitted": 0,
                          "stop_overdue": {"close_date": day, "close": close, "stop": stop}}
    return pos


def _block(html):
    return html.split("at_risk_marker", 1)[1].split("marker_legend_marker", 1)[0]


def test_a_flagged_holding_is_listed_as_due_with_its_close_and_stop(monkeypatch):
    day = next_check_session(datetime.utcnow()).isoformat()
    html = _page(monkeypatch, {"LATE.NS": _flagged(day)}, {"LATE.NS": 97.0})
    block = _block(html)
    assert 'data-at-risk-row="LATE.NS" data-advice="stop_overdue_due"' in block
    assert f"It closed at ₹94.00 on {day}" in block and "(₹95.00)" in block


def test_the_card_reads_the_holding_s_own_flag_not_the_journal(monkeypatch):
    # review of 8 Dec (second round): one exit pass over a large book writes
    # more than the journal keeps in memory, so a journal line vanished.
    day = next_check_session(datetime.utcnow()).isoformat()
    p = state.portfolio()
    before = len(p.decision_journal)
    p.decision_journal.append({"ts": datetime.utcnow().isoformat(), "action": "STOP_OVERDUE",
                               "ticker": "LATE.NS", "close_date": day, "close": 94.0, "stop": 95.0})
    try:
        html = _page(monkeypatch, {"LATE.NS": _pos("LATE.NS", 100.0, 95.0)}, {"LATE.NS": 97.0})
    finally:
        del p.decision_journal[before:]
    assert 'data-advice="stop_overdue_due"' not in html      # a line alone is not the flag


def test_a_flag_about_an_older_day_is_not_shown(monkeypatch):
    old = (datetime.utcnow().date() - timedelta(days=12)).isoformat()
    html = _page(monkeypatch, {"LATE.NS": _flagged(old)}, {"LATE.NS": 97.0})
    assert 'data-advice="stop_overdue_due"' not in html


def test_a_stop_lowered_under_the_close_since_ends_the_flag(monkeypatch):
    day = next_check_session(datetime.utcnow()).isoformat()
    html = _page(monkeypatch, {"LATE.NS": _flagged(day, stop_price=90.0)}, {"LATE.NS": 97.0})
    assert 'data-advice="stop_overdue_due"' not in html


def test_a_flagged_holding_without_a_live_price_is_still_named(monkeypatch):
    day = next_check_session(datetime.utcnow()).isoformat()
    html = _page(monkeypatch, {"LATE.NS": _flagged(day)}, {})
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


def test_a_line_a_save_moved_out_of_memory_still_reaches_the_phone(monkeypatch):
    from trading.paper import notify_journal_trim
    fake = _FakeDB(); _wire(monkeypatch, fake)
    push_ntfy.enable()
    fake.doc["last_push_ts"] = "2026-12-08T03:00:00"
    p = state.portfolio()
    saved = list(p.decision_journal)
    early = {"ts": "2026-12-08T03:44:00", "action": "SELL", "ticker": "EARLY.NS", "reason": "STOP_LOSS"}
    notify_journal_trim([early, {"ts": "2026-12-08T03:44:00", "action": "EXIT_DECISION"}])
    p.decision_journal = [{"ts": "2026-12-08T03:45:01", "action": "EXIT_DECISION"}]
    try:
        with patch("web.push_ntfy.httpx.post") as post:
            post.return_value.status_code = 200
            assert push_ntfy.push_journal_events() == 1
            assert "EARLY.NS" in post.call_args[1]["content"].decode()
            assert push_ntfy.push_journal_events() == 0      # pushed once
    finally:
        p.decision_journal = saved
        push_ntfy._TRIMMED.clear()


def test_the_save_wrapper_hands_trimmed_lines_to_the_push(monkeypatch):
    from trading import paper
    got = []
    monkeypatch.setattr(paper, "JOURNAL_TRIM_HOOKS", [got.extend])
    monkeypatch.setattr(paper, "JOURNAL_RAM_CAP", 3)
    p = state.portfolio()
    saved = list(p.decision_journal)
    p.decision_journal = [{"ts": f"2026-12-08T03:4{i}:00", "action": "SELL", "ticker": f"T{i}.NS"} for i in range(6)]
    try:
        p.save()
    finally:
        p.decision_journal = saved
    assert [r["ticker"] for r in got][:3] == ["T0.NS", "T1.NS", "T2.NS"]


def test_the_thirty_minute_check_pushes_its_events(monkeypatch):
    calls = []
    monkeypatch.setattr("trading.calendars.is_market_open", lambda *a, **k: True)
    monkeypatch.setattr(scheduler, "apply_corporate_actions_job", lambda *a, **k: None)
    monkeypatch.setattr(state.engine(), "refresh", lambda *a, **k: {})
    monkeypatch.setattr(scheduler, "_check_pending_orders", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "_push_phone_alerts", lambda where: calls.append(where))
    scheduler._session_refresh()
    assert calls == ["session"]
