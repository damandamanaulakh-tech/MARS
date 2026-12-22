"""Row S31 (owner 2026-12-21, "Until 15:00"): a 14:30 rotation lost to a
restart, a sleep or a busy lock runs at the next 5-minute check if it is
before 15:00 IST; after 15:00 it is skipped for the day and the journal says
so (NEW-26).

The 14:30 slot stamps `afternoon_owed` and keeps its own progress record
(rotation_report["afternoon"]), so a catch-up re-runs only the segments that
did not finish. The tick acts from 14:35 (the slot itself has 14:30), never
while a rotation is running, at most 3 times 10 minutes apart, and not at all
when the morning rotation itself ran after 14:30."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta

import pytest

from web import scheduler, state

TODAY = "2026-12-21"


def _ist(h, m):
    return datetime(2026, 12, 21, h, m)


def _done(where="09:20", finished="2026-12-21T05:30:00"):
    passes = {m: {"completed": True, "live": True} for m in scheduler._DAILY_MODE_ORDER}
    return {"date": TODAY, "where": where, "phase": "live", "status": "complete",
            "passes": passes, "finished": finished}


class _SyncThread:
    def __init__(self, target=None, daemon=None, name=None, **kw):
        self.target = target

    def start(self):
        self.target()


@pytest.fixture
def pm(monkeypatch):
    clock = {"now": _ist(14, 40)}
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda d=None: True)
    monkeypatch.setattr("trading.calendars.is_market_open", lambda now=None: True)
    monkeypatch.setattr("web.clock.ist_now", lambda: clock["now"])
    monkeypatch.setattr("web.clock.ist_today_iso", lambda: TODAY)
    monkeypatch.delenv("SB_DISABLE_CATCHUP", raising=False)
    monkeypatch.setattr(scheduler, "daily_enabled", lambda: True)
    monkeypatch.setattr(scheduler, "catchup_scan_if_missed",
                        lambda *a, **k: pytest.fail("the morning is complete"))
    runs = []
    monkeypatch.setattr(scheduler, "_deployment_topup_scan",
                        lambda lock_wait=None, where="14:30": runs.append((lock_wait, where)))
    monkeypatch.setattr(threading, "Thread", _SyncThread)
    p = state.portfolio()
    monkeypatch.setattr(p, "rotation_report", {"daily": _done()})
    monkeypatch.setattr(p, "decision_journal", [])
    monkeypatch.setattr(p, "save", lambda *a, **k: True)
    return p, runs, clock


def _rows(p, action):
    return [r for r in p.decision_journal if r.get("action") == action]


def test_a_1430_slot_slept_through_runs_before_1500(pm):
    p, runs, clock = pm
    scheduler._rotation_resume_tick()
    from trading.modes import MODE_LOCK_WAIT_S
    assert runs == [(MODE_LOCK_WAIT_S, "14:30 catch-up")]       # bounded wait, never parks
    r = _rows(p, "ROTATION_RESUME")[-1]
    assert r["slot"] == "14:30" and "did not run" in r["why"] and "15:00" in r["why"]
    assert p.rotation_report["resume"]["afternoon"]["attempts"] == 1


def test_an_unfinished_1430_rotation_is_resumed(pm):
    p, runs, clock = pm
    p.rotation_report["afternoon"] = {"date": TODAY, "where": "14:30", "phase": "live",
                                      "status": "running",
                                      "passes": {"nifty200_momentum": {"completed": True, "live": True}}}
    scheduler._rotation_resume_tick()
    assert len(runs) == 1
    assert "did not finish" in _rows(p, "ROTATION_RESUME")[-1]["why"]


def test_not_before_1435_the_slot_owns_1430(pm):
    p, runs, clock = pm
    clock["now"] = _ist(14, 30)
    scheduler._rotation_resume_tick()
    clock["now"] = _ist(14, 34)
    scheduler._rotation_resume_tick()
    assert runs == [] and _rows(p, "ROTATION_RESUME") == []


def test_a_complete_afternoon_is_left_alone(pm):
    p, runs, clock = pm
    p.rotation_report["afternoon"] = _done("14:30")
    for hm in ((14, 40), (15, 10)):
        clock["now"] = _ist(*hm)
        scheduler._rotation_resume_tick()
    assert runs == [] and p.decision_journal == []


def test_past_1500_it_is_skipped_and_said_once(pm):
    p, runs, clock = pm
    p.rotation_report["afternoon_owed"] = {"date": TODAY, "slot": "14:30"}
    for hm in ((15, 0), (15, 5), (15, 25)):
        clock["now"] = _ist(*hm)
        scheduler._rotation_resume_tick()
    assert runs == []
    rows = _rows(p, "ROTATION_AFTERNOON_SKIPPED")
    assert len(rows) == 1
    assert rows[0]["slot_fired"] is True and "past 15:00 IST" in rows[0]["why"]


def test_a_rotation_running_at_1500_is_not_called_skipped(pm):
    p, runs, clock = pm
    clock["now"] = _ist(15, 5)
    assert scheduler._ROTATION_LOCK.acquire(blocking=False)
    try:
        scheduler._rotation_resume_tick()
    finally:
        scheduler._ROTATION_LOCK.release()
    assert runs == [] and p.decision_journal == []


def test_nothing_starts_while_a_rotation_holds_the_lock(pm):
    p, runs, clock = pm
    assert scheduler._ROTATION_LOCK.acquire(blocking=False)
    try:
        scheduler._rotation_resume_tick()
    finally:
        scheduler._ROTATION_LOCK.release()
    assert runs == [] and p.decision_journal == []


def test_a_morning_that_finished_after_1430_does_not_cancel_the_afternoon(pm):
    """Review 1: the old exception read the morning record's finish time, so a
    morning resume that re-ran ONE segment after 14:30 cancelled the 14:30
    pass for the other four (and said nothing at 15:00)."""
    p, runs, clock = pm
    p.rotation_report["daily"] = _done(finished="2026-12-21T09:01:00")    # 14:31 IST
    p.rotation_report["afternoon_owed"] = {"date": TODAY, "slot": "14:30"}
    clock["now"] = _ist(14, 40)
    scheduler._rotation_resume_tick()
    assert len(runs) == 1


def _stuck_morning(p):
    passes = {m: {"completed": True, "live": True} for m in scheduler._DAILY_MODE_ORDER}
    passes["positional"] = {"completed": True, "live": True, "error": "RuntimeError: boom"}
    p.rotation_report["daily"] = {"date": TODAY, "where": "09:20", "phase": "live",
                                  "status": "partial", "passes": passes}
    p.rotation_report["resume"] = {"date": TODAY, "attempts": scheduler.RESUME_MAX_ATTEMPTS_PER_DAY,
                                   "last": "2026-12-21T05:00:00"}


def test_a_morning_that_cannot_finish_no_longer_blocks_the_afternoon(pm):
    p, runs, clock = pm
    _stuck_morning(p)
    p.rotation_report["afternoon"] = {"date": TODAY, "where": "14:30", "phase": "live",
                                      "status": "running",
                                      "passes": {"nifty200_momentum": {"completed": True, "live": True}}}
    scheduler._rotation_resume_tick()
    assert len(runs) == 1 and "did not finish" in _rows(p, "ROTATION_RESUME")[-1]["why"]


def test_past_1500_the_skip_line_is_written_whatever_the_morning_state(pm, monkeypatch):
    p, runs, clock = pm
    morning = []
    monkeypatch.setattr(scheduler, "catchup_scan_if_missed",
                        lambda reason="catchup", lock_wait=None: morning.append(reason) or True)
    p.rotation_report["daily"] = {"date": TODAY, "where": "09:20", "phase": "live",
                                  "status": "running", "passes": {}}      # morning still has tries
    p.rotation_report["afternoon_owed"] = {"date": TODAY, "slot": "14:30"}
    clock["now"] = _ist(15, 5)
    scheduler._rotation_resume_tick()
    assert runs == [] and len(_rows(p, "ROTATION_AFTERNOON_SKIPPED")) == 1
    assert morning == ["resume"]                         # the morning resume is unchanged


def test_a_skipped_afternoon_record_no_longer_reads_running(pm):
    p, runs, clock = pm
    p.rotation_report["afternoon"] = {"date": TODAY, "where": "14:30", "phase": "live",
                                      "status": "running", "passes": {}}
    clock["now"] = _ist(15, 5)
    scheduler._rotation_resume_tick()
    assert p.rotation_report["afternoon"]["status"] == "skipped_after_cutoff"


def test_at_most_three_tries_ten_minutes_apart(pm):
    p, runs, clock = pm
    scheduler._rotation_resume_tick()
    scheduler._rotation_resume_tick()                                   # inside the cooldown
    assert len(runs) == 1
    ares = p.rotation_report["resume"]["afternoon"]
    for _ in range(4):
        ares["last"] = (datetime.utcnow() - timedelta(minutes=11)).isoformat()
        scheduler._rotation_resume_tick()
    assert len(runs) == scheduler.RESUME_MAX_ATTEMPTS_PER_DAY == 3


def test_an_unfinished_morning_still_comes_first(pm, monkeypatch):
    p, runs, clock = pm
    called = []
    monkeypatch.setattr(scheduler, "catchup_scan_if_missed",
                        lambda reason="catchup", lock_wait=None: called.append(reason) or True)
    p.rotation_report["daily"] = {"date": TODAY, "where": "09:20", "phase": "live",
                                  "status": "running", "passes": {}}
    scheduler._rotation_resume_tick()
    assert called == ["resume"] and runs == []


# ---------- the slot's own record, the stamp, the real job ----------

def test_the_1430_slot_keeps_and_resumes_its_own_record(monkeypatch):
    from web import rotation_progress as progress

    class P:
        rotation_report = {}

        def save(self):
            return True
    p = P()
    rot = progress.begin(p, "14:30", TODAY, list(scheduler._DAILY_MODE_ORDER), True)
    rot["passes"]["nifty200_momentum"] = {"completed": True, "live": True}
    assert progress.checkpoint(p, rot)
    assert p.rotation_report["afternoon"]["passes"]["nifty200_momentum"]["completed"]
    assert "daily" not in p.rotation_report           # the morning record is not touched
    again = progress.begin(p, "14:30", TODAY, list(scheduler._DAILY_MODE_ORDER), True)
    assert again["run_id"] == rot["run_id"] and progress.done(again, "nifty200_momentum", live=True)
    tomorrow = progress.begin(p, "14:30", "2026-12-22", list(scheduler._DAILY_MODE_ORDER), True)
    assert tomorrow["run_id"] != rot["run_id"] and tomorrow["passes"] == {}
    other = progress.begin(p, "manual", TODAY, list(scheduler._DAILY_MODE_ORDER), True)
    assert other["run_id"] != rot["run_id"]


def test_the_slot_stamps_itself_owed_even_when_the_lock_is_busy(monkeypatch):
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a, **k: True)
    monkeypatch.setattr("web.clock.ist_today_iso", lambda: TODAY)
    monkeypatch.setattr(scheduler, "_degraded_halt", lambda where: False)
    monkeypatch.setattr(scheduler, "_check_pending_orders", lambda where: None)
    p = state.portfolio()
    monkeypatch.setattr(p, "rotation_report", {})
    assert scheduler._ROTATION_LOCK.acquire(blocking=False)
    try:
        scheduler._deployment_topup_scan()
    finally:
        scheduler._ROTATION_LOCK.release()
    assert p.rotation_report["afternoon_owed"] == {"date": TODAY, "slot": "14:30"}


def test_the_catch_up_does_not_stamp_and_a_complete_afternoon_never_reruns(monkeypatch):
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a, **k: True)
    monkeypatch.setattr("web.clock.ist_today_iso", lambda: TODAY)
    monkeypatch.setattr(scheduler, "_degraded_halt", lambda where: False)
    monkeypatch.setattr(scheduler, "apply_corporate_actions_job",
                        lambda where: pytest.fail("a complete afternoon must not run"))
    p = state.portfolio()
    monkeypatch.setattr(p, "rotation_report", {"afternoon": _done("14:30")})
    scheduler._deployment_topup_scan(where="14:30 catch-up")
    assert "afternoon_owed" not in p.rotation_report


def test_the_catch_up_reruns_only_the_unfinished_segments(monkeypatch):
    monkeypatch.setattr("web.clock.ist_now", lambda: _ist(14, 40))   # before the cut-off
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a, **k: True)
    monkeypatch.setattr("trading.calendars.is_market_open", lambda *a, **k: True)
    monkeypatch.setattr("web.clock.ist_today_iso", lambda: TODAY)
    monkeypatch.setattr(scheduler, "_degraded_halt", lambda where: False)
    monkeypatch.setattr(scheduler, "_exit_pass_due", lambda cfg: False)
    adjusted = []
    monkeypatch.setattr(scheduler, "apply_corporate_actions_job", lambda where: adjusted.append(where))
    monkeypatch.setattr(scheduler, "_push_phone_alerts", lambda where: None)
    monkeypatch.setattr(scheduler, "_check_pending_orders", lambda where: None)
    monkeypatch.setattr(scheduler, "_capture_watchlist", lambda *a, **k: None)
    cfg = state.cfg()
    eng = state.engine()
    scanned = []

    class _R:
        opened, skipped = [], []
    monkeypatch.setattr(eng, "scan", lambda: scanned.append(cfg.mode) or _R())
    p = state.portfolio()
    monkeypatch.setattr(p, "save", lambda *a, **k: True)
    monkeypatch.setattr(p, "rotation_report", {"afternoon": {
        "run_id": "R1", "date": TODAY, "where": "14:30", "phase": "live", "status": "running",
        "passes": {"nifty200_momentum": {"completed": True, "live": True}}}})
    original = cfg.mode
    try:
        scheduler._deployment_topup_scan(lock_wait=30, where="14:30 catch-up")
    finally:
        cfg.mode = original
        cfg.apply_mode_preset()
    assert adjusted == ["14:30 catch-up"]
    assert scanned == [m for m in scheduler._DAILY_MODE_ORDER if m != "nifty200_momentum"]
    aft = p.rotation_report["afternoon"]
    assert aft["run_id"] == "R1" and aft["status"] == "complete"


def test_healthz_shows_the_afternoon_rotation(monkeypatch):
    from fastapi.testclient import TestClient
    from web.main import app
    p = state.portfolio()
    monkeypatch.setattr(p, "rotation_report", {"daily": _done(),
                                               "afternoon_owed": {"date": TODAY, "slot": "14:30"}})
    monkeypatch.setattr("web.clock.ist_today_iso", lambda: TODAY)
    body = TestClient(app).get("/healthz").json()
    aft = body["rotation"]["afternoon"]
    assert aft["owed"] == TODAY and aft["complete_today"] is False and aft["segments_done"] == 0


def test_the_catch_up_stands_down_when_the_mode_lock_stays_busy(monkeypatch):
    """The resume path never parks on the mode lock (other book work holds it):
    the catch-up gives up after its bounded wait and the next tick retries."""
    from trading.modes import MODE_LOCK
    monkeypatch.setattr("web.clock.ist_now", lambda: _ist(14, 40))   # before the cut-off
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a, **k: True)
    monkeypatch.setattr("trading.calendars.is_market_open", lambda *a, **k: True)
    monkeypatch.setattr("web.clock.ist_today_iso", lambda: TODAY)
    monkeypatch.setattr(scheduler, "_degraded_halt", lambda where: False)
    monkeypatch.setattr(scheduler, "apply_corporate_actions_job", lambda where: None)
    monkeypatch.setattr(scheduler, "_push_phone_alerts", lambda where: None)
    monkeypatch.setattr(scheduler, "_check_pending_orders", lambda where: None)
    monkeypatch.setattr(state.engine(), "scan", lambda: pytest.fail("must stand down"))
    p = state.portfolio()
    monkeypatch.setattr(p, "rotation_report", {})
    held, release = threading.Event(), threading.Event()

    def holder():                     # MODE_LOCK is re-entrant: hold it from another thread
        with MODE_LOCK:
            held.set()
            release.wait(30)
    th = threading.Thread(target=holder, daemon=True)
    th.start()
    assert held.wait(5)
    try:
        import time
        t0 = time.monotonic()
        reached = []
        real = scheduler._run_category_rotation
        monkeypatch.setattr(scheduler, "_run_category_rotation",
                            lambda *a, **k: reached.append(k.get("lock_wait")) or real(*a, **k))
        scheduler._deployment_topup_scan(lock_wait=0.2, where="14:30 catch-up")
        assert time.monotonic() - t0 < 5
        assert reached == [0.2]                          # the rotation was reached and stood down
    finally:
        release.set()
        th.join(5)


def test_a_catch_up_never_starts_its_scans_at_or_after_1500(monkeypatch):
    """Review 1: the corporate-action step after a restart can take minutes;
    the catch-up checks the clock again just before the rotation."""
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a, **k: True)
    monkeypatch.setattr("web.clock.ist_today_iso", lambda: TODAY)
    monkeypatch.setattr("web.clock.ist_now", lambda: _ist(15, 1))
    monkeypatch.setattr(scheduler, "_degraded_halt", lambda where: False)
    adjusted = []
    monkeypatch.setattr(scheduler, "apply_corporate_actions_job", lambda where: adjusted.append(where))
    monkeypatch.setattr(scheduler, "_run_category_rotation",
                        lambda *a, **k: pytest.fail("no scans start at or after 15:00"))
    monkeypatch.setattr(scheduler, "_push_phone_alerts", lambda where: None)
    monkeypatch.setattr(scheduler, "_check_pending_orders", lambda where: None)
    monkeypatch.setattr(state.portfolio(), "rotation_report", {})
    scheduler._deployment_topup_scan(lock_wait=1, where="14:30 catch-up")
    assert adjusted == ["14:30 catch-up"]
    # the scheduled slot itself is never stopped by the clock
    ran = []
    monkeypatch.setattr(scheduler, "_run_category_rotation", lambda *a, **k: ran.append(1) or [])
    scheduler._deployment_topup_scan()
    assert ran == [1]


def test_healthz_says_whether_a_rotation_runs_now(monkeypatch):
    from fastapi.testclient import TestClient
    from web.main import app
    c = TestClient(app)
    assert c.get("/healthz").json()["rotation"]["running_now"] is False
    assert scheduler._ROTATION_LOCK.acquire(blocking=False)
    try:
        assert c.get("/healthz").json()["rotation"]["running_now"] is True
    finally:
        scheduler._ROTATION_LOCK.release()


def test_a_morning_that_never_fired_does_not_block_the_afternoon(pm):
    """No morning record and no morning stamp (the morning slot never fired):
    the afternoon catch-up is still considered."""
    p, runs, clock = pm
    p.rotation_report.pop("daily")
    scheduler._rotation_resume_tick()
    assert len(runs) == 1



def test_a_try_that_found_the_lock_busy_does_not_count(pm, monkeypatch):
    """Review 1 critic: at 14:35/14:40 the 5-minute Intraday pass can hold the
    mode lock; the catch-up stands down after its bounded wait. That try is
    given back, so the next check (5 minutes later) retries."""
    p, runs, clock = pm
    outcome = ["stood_down"]
    monkeypatch.setattr(scheduler, "_deployment_topup_scan",
                        lambda lock_wait=None, where="14:30": runs.append(where) or outcome[0])
    scheduler._rotation_resume_tick()                    # 14:40: the lock was busy
    ares = p.rotation_report["resume"]["afternoon"]
    assert ares["attempts"] == 0 and "last" not in ares
    clock["now"] = _ist(14, 45)
    outcome[0] = None
    scheduler._rotation_resume_tick()                    # retried at once, not after 10 minutes
    assert len(runs) == 2 and ares["attempts"] == 1


def test_the_cooldown_fixes_the_slots_against_scheduler_jitter(pm):
    p, runs, clock = pm
    assert scheduler.AFTERNOON_COOLDOWN_S == 590.0
    scheduler._rotation_resume_tick()
    ares = p.rotation_report["resume"]["afternoon"]
    ares["last"] = (datetime.utcnow() - timedelta(seconds=599.99)).isoformat()   # a tick a hair early
    clock["now"] = _ist(14, 50)
    scheduler._rotation_resume_tick()
    assert len(runs) == 2


def test_the_job_says_when_it_stood_down(monkeypatch):
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a, **k: True)
    monkeypatch.setattr("web.clock.ist_today_iso", lambda: TODAY)
    monkeypatch.setattr("web.clock.ist_now", lambda: _ist(14, 40))
    monkeypatch.setattr(scheduler, "_degraded_halt", lambda where: False)
    monkeypatch.setattr(scheduler, "apply_corporate_actions_job", lambda where: None)
    monkeypatch.setattr(scheduler, "_check_pending_orders", lambda where: None)
    monkeypatch.setattr(scheduler, "_push_phone_alerts", lambda where: None)
    monkeypatch.setattr(state.portfolio(), "rotation_report", {})
    monkeypatch.setattr(scheduler, "_run_category_rotation",
                        lambda *a, **k: ["14:30: another scan holds the mode lock — standing down"])
    assert scheduler._deployment_topup_scan(lock_wait=1, where="14:30 catch-up") == "stood_down"
    assert scheduler._ROTATION_LOCK.acquire(blocking=False)
    try:
        assert scheduler._deployment_topup_scan(where="14:30 catch-up") == "stood_down"
    finally:
        scheduler._ROTATION_LOCK.release()
    monkeypatch.setattr(scheduler, "_run_category_rotation", lambda *a, **k: ["momentum=1 opened/0 skipped"])
    assert scheduler._deployment_topup_scan(lock_wait=1, where="14:30 catch-up") is None
