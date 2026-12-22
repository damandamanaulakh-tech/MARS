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


def test_the_wait_covers_the_longest_single_scan():
    """Review 2: the 5-minute Intraday pass that reaches the 10-minute limit
    holds the lock for the limit + the request already running (30 s) + the
    benchmark (30 s) + the intraday-bar budget + a minute of scoring."""
    from trading import engine, intraday_data
    assert scheduler.SESSION_EXIT_SCAN_WAIT_S == (
        engine.SCAN_FETCH_LIMIT_S + 30 + 30 + intraday_data.FETCH_BUDGET_SECONDS + 60)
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
    monkeypatch.setattr(scheduler, "SESSION_EXIT_POLL_S", 0.05)
    monkeypatch.setitem(scheduler._ROTATION_HOLDS_MODE, "on", True)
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


# ------------------------------------------------------------ review 2 (22 Dec)

def test_a_rotation_that_is_only_preparing_does_not_cost_the_slot(monkeypatch):
    """Review 2: a resume or the 14:30 catch-up holds the rotation lock while
    it prepares (no mode lock), then may stand down. A single scan holding
    the mode lock meanwhile is waited for, and the exit check runs."""
    events = _record(monkeypatch)
    monkeypatch.setattr(scheduler, "SESSION_EXIT_LOCK_WAIT_S", 0.2)
    monkeypatch.setattr(scheduler, "SESSION_EXIT_SCAN_WAIT_S", 10.0)
    monkeypatch.setattr(scheduler, "SESSION_EXIT_POLL_S", 0.05)
    assert scheduler._ROTATION_HOLDS_MODE["on"] is False
    t = _hold_mode_lock(1.0)                      # the single scan
    assert scheduler._ROTATION_LOCK.acquire(blocking=False)   # the preparing resume
    try:
        scheduler._session_refresh()
    finally:
        scheduler._ROTATION_LOCK.release()
    t.join(5)
    assert events == ["exit"], "the slot was lost behind a rotation that held no mode lock"


def test_a_rotation_taking_the_lock_mid_wait_ends_the_wait(monkeypatch, caplog):
    """The holder is looked at again while waiting: once a rotation holds the
    mode lock, the check stands down after the short wait (the rotation runs
    the exit pass before its next category)."""
    events = _record(monkeypatch)
    monkeypatch.setattr(scheduler, "SESSION_EXIT_LOCK_WAIT_S", 0.3)
    monkeypatch.setattr(scheduler, "SESSION_EXIT_SCAN_WAIT_S", 30.0)
    monkeypatch.setattr(scheduler, "SESSION_EXIT_POLL_S", 0.05)
    from trading.modes import MODE_LOCK
    held, done = threading.Event(), threading.Event()

    def rotation():
        with MODE_LOCK:
            held.set()
            time.sleep(0.2)
            scheduler._ROTATION_HOLDS_MODE["on"] = True
            done.wait(5)
            scheduler._ROTATION_HOLDS_MODE["on"] = False
    t = threading.Thread(target=rotation, daemon=True)
    t.start()
    assert held.wait(5)
    t0 = time.monotonic()
    try:
        with caplog.at_level(logging.INFO):
            scheduler._session_refresh()
        took = time.monotonic() - t0
    finally:
        done.set()
        t.join(5)
    assert events == [] and took < 3.0
    assert "its own exit pass covers this slot" in caplog.text


def test_the_rotation_says_when_it_holds_the_mode_lock(monkeypatch):
    seen = []
    cfg = state.cfg()
    original = cfg.mode
    eng = state.engine()

    class _R:
        opened, skipped = [], []
    monkeypatch.setattr(eng, "scan", lambda: seen.append(scheduler._ROTATION_HOLDS_MODE["on"]) or _R())
    monkeypatch.setattr(eng, "refresh", lambda: {})
    monkeypatch.setattr("trading.calendars.is_market_open", lambda *a, **k: False)
    try:
        scheduler._run_category_rotation(eng, cfg, "catch-up")
    finally:
        cfg.mode = original
        cfg.apply_mode_preset()
    assert seen and all(seen)
    assert scheduler._ROTATION_HOLDS_MODE["on"] is False


def test_the_flag_is_cleared_when_a_pass_crashes(monkeypatch):
    cfg = state.cfg()
    original = cfg.mode
    eng = state.engine()
    monkeypatch.setattr("trading.calendars.is_market_open", lambda *a, **k: False)
    monkeypatch.setattr(scheduler, "_record_rotation",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))

    class _R:
        opened, skipped = [], []
    monkeypatch.setattr(eng, "scan", lambda: _R())
    try:
        try:
            scheduler._run_category_rotation(eng, cfg, "catch-up")
        except RuntimeError:
            pass
    finally:
        cfg.mode = original
        cfg.apply_mode_preset()
    assert scheduler._ROTATION_HOLDS_MODE["on"] is False
