"""Row S30, review 1: without a rotation running, the mode lock's holder is a
single scan bounded by its 10-minute price-fetch limit, so the 30-minute exit
check waits for it (up to SESSION_EXIT_SCAN_WAIT_S) and then runs. Before, it
gave up after 60 s and the slot was lost (next check 30 minutes later)."""
from __future__ import annotations

import logging
import threading
import time

from web import scheduler, state


def _record(monkeypatch):
    events = []
    monkeypatch.setattr(state.engine(), "refresh", lambda: events.append("exit") or {})
    monkeypatch.setattr("trading.calendars.is_market_open", lambda *a, **k: True)
    monkeypatch.setattr(scheduler, "apply_corporate_actions_job", lambda where: None)
    monkeypatch.setattr(scheduler, "_check_pending_orders", lambda where: None)
    monkeypatch.setattr(scheduler, "_push_phone_alerts", lambda where: None)
    return events


def _hold_mode_lock(seconds):
    from trading.modes import MODE_LOCK
    held = threading.Event()

    def hold():
        with MODE_LOCK:
            held.set()
            time.sleep(seconds)
    t = threading.Thread(target=hold, daemon=True)
    t.start()
    assert held.wait(5)
    return t


def test_the_wait_is_the_scan_limit_plus_a_minute():
    from trading import engine
    assert scheduler.SESSION_EXIT_SCAN_WAIT_S == engine.SCAN_FETCH_LIMIT_S + 60
    assert scheduler.SESSION_EXIT_LOCK_WAIT_S == 60.0


def test_a_slow_single_scan_is_waited_for_and_the_exit_pass_then_runs(monkeypatch):
    events = _record(monkeypatch)
    monkeypatch.setattr(scheduler, "SESSION_EXIT_LOCK_WAIT_S", 0.2)
    monkeypatch.setattr(scheduler, "SESSION_EXIT_SCAN_WAIT_S", 10.0)
    t = _hold_mode_lock(1.0)                      # longer than the old 60 s (here 0.2 s)
    scheduler._session_refresh()
    t.join(5)
    assert events == ["exit"]


def test_a_holder_past_the_scan_wait_still_stands_down_and_says_so(monkeypatch, caplog):
    events = _record(monkeypatch)
    monkeypatch.setattr(scheduler, "SESSION_EXIT_LOCK_WAIT_S", 0.1)
    monkeypatch.setattr(scheduler, "SESSION_EXIT_SCAN_WAIT_S", 0.3)
    t = _hold_mode_lock(2.0)
    t0 = time.monotonic()
    with caplog.at_level(logging.INFO):
        scheduler._session_refresh()
    took = time.monotonic() - t0
    t.join(5)
    assert events == [] and took < 1.5
    assert "EXIT PASS SKIPPED" in caplog.text


def test_behind_a_rotation_the_short_wait_still_applies(monkeypatch, caplog):
    events = _record(monkeypatch)
    monkeypatch.setattr(scheduler, "SESSION_EXIT_LOCK_WAIT_S", 0.2)
    monkeypatch.setattr(scheduler, "SESSION_EXIT_SCAN_WAIT_S", 30.0)
    t = _hold_mode_lock(2.0)
    assert scheduler._ROTATION_LOCK.acquire(blocking=False)
    try:
        t0 = time.monotonic()
        with caplog.at_level(logging.INFO):
            scheduler._session_refresh()
        took = time.monotonic() - t0
    finally:
        scheduler._ROTATION_LOCK.release()
    t.join(5)
    assert events == [] and took < 1.5
    assert "its own exit pass covers this slot" in caplog.text
