"""Daily auto-scan scheduler (APScheduler).

Two job tracks:
  1. Intraday tick — every 5 min of the session. Since 2026-11-26 it runs
     whatever the app's own mode is, as a quiet Intraday-only pass
     (`_intraday_side_pass`; switch: cfg.intraday_always_scan).
  2. Daily multi-mode scan — once at 09:20 IST: runs scan in intraday,
     short, swing, and positional in sequence. Opens whatever passes the
     gates in each mode. Target 60-70% weekly capital deployment.

The daily track is ON by default (paper-only). Set DAILY_SCHEDULER=0 in
Render env to switch it off. The legacy INTRADAY_SCHEDULER=1 toggle is
still honoured: with it AND mode=intraday the tick runs the old full
refresh + scan instead of the quiet pass.

TRUTH-PASS 2026-08-29: this header used to say "Disabled by default. Set
DAILY_SCHEDULER=1 to switch on", contradicting both the code below and
start_if_enabled's own docstring. Read daily_enabled() — never re-derive
the predicate.
"""

from __future__ import annotations

import logging
import os
import threading
from contextlib import contextmanager
import time
from datetime import datetime
from typing import Optional

log = logging.getLogger(__name__)

_SCHED = None


def _job_memory_mask() -> int:
    """Start, end, error, and a run that came too late and was skipped (row D5)."""
    from apscheduler.events import EVENT_JOB_MISSED, EVENT_JOB_SUBMITTED
    return _job_end_mask() | EVENT_JOB_SUBMITTED | EVENT_JOB_MISSED


def _job_end_mask() -> int:
    from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED
    return EVENT_JOB_EXECUTED | EVENT_JOB_ERROR


def _release_after_job(event) -> None:
    """Scheduler listener: give memory back after every job. Never raises."""
    try:
        from .memory_relief import release
        release(f"job {getattr(event, 'job_id', '?')}")
    except Exception:                                      # noqa: BLE001
        pass


def daily_enabled() -> bool:
    """Is the daily auto-scan track on? THE single source of truth.

    UNSET MEANS ON. This exists because the predicate was written out by
    hand in three places and one of them disagreed: the dashboard read
    `DAILY_SCHEDULER != "1"` and told the owner "Daily auto-scan is OFF"
    whenever the variable was simply absent — which is the default, and
    which render.yaml never sets. So the screen reported the engine idle
    while it scanned every morning. Lying-screen class (audit B batch);
    caught 2026-08-29 while auditing the external review's F-012.

    Every reader must call this. Never re-derive it from os.environ.
    """
    return os.environ.get("DAILY_SCHEDULER", "1") != "0"


def place_exit_checks() -> None:
    """The price and exit checks inside the session, at the interval in the settings: at the
    start, and again when settings a start could not read come later."""
    # OWNER ORDER 2026-09-10: price + exits + rotation every 30 minutes
    # inside the session. `minute="*/30"` over hours 9-15 gives 09:00,
    # 09:30, ... 15:30; the pass no-ops before 09:15 via is_market_open.
    if _SCHED is None or not daily_enabled():
        return
    _mins = 30
    try:
        from . import state as _st
        _mins = max(5, int(getattr(_st.cfg(), "intraday_refresh_minutes", 30)))
    except Exception:
        pass
    _SCHED.add_job(
        _session_refresh, "cron",
        day_of_week="mon-fri", hour="9-15", minute=f"*/{_mins}",
        id="session_refresh", replace_existing=True,
    )
    # Row S13 (owner 8 Dec, "Add 15:20 check"): with no booking after
    # 15:30:00, the 15:30 check can only record - one more stop/target
    # check before the close, ahead of the 15:25 intraday square-off.
    if _SCHED.get_job("session_refresh_1520"):
        _SCHED.remove_job("session_refresh_1520")
    if 20 % _mins:                      # not already a slot of the job above
        _SCHED.add_job(
            _session_refresh, "cron",
            day_of_week="mon-fri", hour=15, minute=20,
            id="session_refresh_1520", replace_existing=True,
        )
    # Row U18 (a switch that starts off): two late looks for a close check
    # still owed - the 15:20 check stood down behind a scan, or a restart
    # crossed it. With the switch off each look returns at once.
    _SCHED.add_job(
        _close_check_catchup, "cron",
        day_of_week="mon-fri", hour=15, minute="23,27",
        id="close_check_catchup", replace_existing=True,
    )


def start_if_enabled() -> None:
    """Called from FastAPI startup. Idempotent.

    Daily auto-trading is ON by default (paper-only). Set DAILY_SCHEDULER=0
    in Render env to disable. The 5-minute Intraday tick is registered on the
    same daily track (owner order 2026-11-26); cfg.intraday_always_scan = False
    makes it a no-op outside the legacy INTRADAY_SCHEDULER=1 + mode=intraday case.
    """
    global _SCHED
    intraday = os.environ.get("INTRADAY_SCHEDULER") == "1"
    daily = daily_enabled()
    if not (intraday or daily):
        log.info("Trading schedules disabled; portfolio save maintenance remains active")
    if _SCHED is not None:
        return
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        from pytz import timezone
    except ImportError:
        log.warning("apscheduler/pytz missing — scheduler skipped")
        return

    ist = timezone("Asia/Kolkata")
    # AUDIT E (2026-08-09): APScheduler's default misfire grace is ~1s — a GC
    # pause on the 512MB box at 15:25 could silently DISCARD the square-off
    # job. 5-minute grace + coalesce, so a late wake still runs once.
    _SCHED = BackgroundScheduler(
        timezone=ist,
        job_defaults={"misfire_grace_time": 300, "coalesce": True})
    # 2026-10-05 (owner: "go with memory fix"): every job hands its freed
    # memory back to the OS when it finishes — success or crash. Without
    # this the 512 MiB box ratcheted up job after job (353 MiB held after
    # the 09:20 rotation, 494 after 14:30) and Render killed it at 10:09 IST.
    # Row D5: first in the list, so a job's end is read before its memory is given back.
    from . import job_memory
    _SCHED.add_listener(job_memory.listen, _job_memory_mask())
    _SCHED.add_listener(_release_after_job, _job_end_mask())

    # XR-071: saving is independent of entry eligibility, market hours and
    # holdings. A halted empty book must still be able to recover.
    _SCHED.add_job(_portfolio_save_retry, "interval", seconds=60,
                   id="portfolio_save_retry", max_instances=1, coalesce=True)

    if daily:
        # OWNER ORDER 2026-11-27: "even in loss of network it should start as
        # soon internet connected". Segment-level resume has existed since
        # 2026-10-21 (web/rotation_progress.py) and is durable and tested —
        # but NOTHING called it on a timer. It fired only at boot + 120 s and
        # on an Upstox login, so a rotation that died at 09:25, or a network
        # drop that healed at 10:00, waited until 14:30, a restart or a
        # login. There was a 60-second loop healing the DATABASE and a tested
        # resume for the SCAN, and the two were never connected. This is the
        # wire between them.
        _SCHED.add_job(
            _rotation_resume_tick, "cron",
            day_of_week="mon-fri", hour="9-15", minute="*/5",
            id="rotation_resume_tick", max_instances=1, coalesce=True,
            replace_existing=True,
        )

    if intraday or daily:
        # Owner order 2026-11-26: the Intraday segment is scanned every five
        # minutes of the session whatever the app's own mode. The job is on
        # the always-on daily track now; `cfg.intraday_always_scan` is the
        # switch, and `_intraday_tick` keeps the legacy toggle's behaviour.
        _SCHED.add_job(
            _intraday_tick, "cron",
            day_of_week="mon-fri", hour="9-15", minute="*/5",
            id="intraday_tick", max_instances=1, replace_existing=True,
        )
    if daily or intraday:
        # 15:25 IST intraday square-off. Registered on the ALWAYS-ON daily
        # track (was intraday-toggle-only, which is off on Render — one of
        # two reasons intraday positions survived overnight).
        _SCHED.add_job(
            _square_off_pass, "cron",
            day_of_week="mon-fri", hour=15, minute=25,
            id="square_off",
        )
        # SEQ-02: deadlines live on holdings. The minute job recovers a
        # missed 15:25 slot and yesterday's overdue work at the next open.
        # It is independent of the opt-in intraday scanning track.
        _SCHED.add_job(
            _intraday_recovery_pass, "cron", day_of_week="mon-fri",
            hour="9-15", minute="*", id="intraday_close_recovery",
            max_instances=1, replace_existing=True,
        )
        from datetime import timedelta as _close_td
        _SCHED.add_job(
            _intraday_recovery_pass, "date", kwargs={"on_startup": True},
            run_date=startup_catchup_run_date(ist, _close_td(seconds=30)),
            id="intraday_close_startup", max_instances=1,
        )

    if daily:
        # 08:30 IST: top up the price store BEFORE the 09:20 scan (owner
        # order 2026-10-02, audit item 8) — up to 25 minutes (row S30), so it
        # finishes before the scan reads the store.
        _SCHED.add_job(
            _morning_topup_job, "cron",
            day_of_week="mon-fri", hour=8, minute=30,
            id="morning_topup",
        )
        # 08:50 IST: refresh the NSE universe master from Upstox's public
        # instrument file BEFORE the 09:20 scan — new listings enter the
        # rotation same day, delisted names drop (user ask 2026-07-21).
        _SCHED.add_job(
            _universe_refresh_job, "cron",
            day_of_week="mon-fri", hour=8, minute=50,
            id="universe_refresh",
        )
        # Row S7 part 1: NSE's corporate-action list, asked again every five
        # minutes until the open while the 08:50 ask has not been answered,
        # and once in the evening.
        _SCHED.add_job(_ca_window_tick, "cron", day_of_week="mon-fri", hour=8, minute=55,
                       id="ca_window_0855")
        _SCHED.add_job(_ca_window_tick, "cron", day_of_week="mon-fri", hour=9, minute="0,5,10",
                       id="ca_window_0900")
        # row D11: one size reading a day; the restore test when a month old
        from .storage_care import evening_job as _storage_evening
        _SCHED.add_job(_storage_evening, "cron", hour=21, minute=40, id="storage_care", max_instances=1)
        # row S57: scan refusals older than 90 days go into a file, then leave the journal
        from .journal_files import run as _old_refusals
        _SCHED.add_job(_old_refusals, "cron", hour=23, minute=10, args=["23:10"], id="journal_files", max_instances=1)
        # row D27: NSE's end-of-day file for the stocks the morning top-up does
        # not cover; 21:10 is for an evening the file was late
        for _nh, _nm in ((19, 40), (21, 10)):
            _SCHED.add_job(_nse_evening_bars, "cron", day_of_week="mon-fri", hour=_nh, minute=_nm,
                           args=[f"{_nh}:{_nm:02d}"], id=f"nse_bars_{_nh}", max_instances=1)
        # rows D1, D31, D32, D45: NSE's evening files; 08:40 and 12:40 are for a late one
        from .nse_files import run as _nse_files
        for _nh, _nm in ((8, 40), (12, 40), (19, 50), (21, 20)):
            _SCHED.add_job(_nse_files, "cron", day_of_week="mon-fri", hour=_nh, minute=_nm,
                           args=[f"{_nh:02d}:{_nm:02d}"], id=f"nse_files_{_nh}", max_instances=1)
        # row D39: the day's 5-minute bars of the Intraday list; 18:20 for what failed
        from .intraday_store import run as _bars_run
        for _nh, _nm in ((15, 50), (18, 20)):
            _SCHED.add_job(_bars_run, "cron", day_of_week="mon-fri", hour=_nh, minute=_nm,
                           args=[f"{_nh}:{_nm}"], id=f"intraday_bars_{_nh}", max_instances=1)
        # rows D6, D40, D41: news and filings; held stocks' news again at midday and after the close
        from .news_jobs import run as _news_run
        for _nh, _nm in ((8, 24), (12, 14), (17, 34), (21, 34)):
            _SCHED.add_job(_news_run, "cron", day_of_week="mon-fri", hour=_nh, minute=_nm,
                           args=[f"{_nh:02d}:{_nm:02d}", _nh in (12, 17)], id=f"news_{_nh}", max_instances=1)
        # rows D30, D33: who owns the scan list's companies, pledges, results dates
        from .company_facts_job import run as _facts_run
        _SCHED.add_job(_facts_run, "cron", day_of_week="mon-fri", hour=22, minute=10, args=["22:10"], id="company_facts", max_instances=1)
        # row D38: NSDL's fortnightly table, some days after the 15th and the month's end
        _SCHED.add_job(_fpi_sector_refresh, "cron", day_of_week="mon-fri", hour=19, minute=55, id="fpi_sector", max_instances=1)
        _SCHED.add_job(_ca_window_evening, "cron", day_of_week="mon-fri", hour=18, minute=40,
                       id="ca_window_evening")
        # rows A20 / A21: the evening search over the closed trades (New strategy)
        from .new_strategy import nightly as _strategy_run
        _SCHED.add_job(_strategy_run, "cron", day_of_week="mon-fri", hour=18, minute=52, id="new_strategy", max_instances=1)
        # row S7 part 2: a held stock whose past prices Upstox has divided; after a restart
        # the first exit check asks before it reads a stop (apply_corporate_actions_job)
        from .split_from_upstox import run as _split_run
        for _nh, _nm in ((8, 57), (9, 6)):
            _SCHED.add_job(_split_run, "cron", day_of_week="mon-fri", hour=_nh, minute=_nm, args=[f"{_nh:02d}:{_nm:02d}"], id=f"split_prices_{_nh}", max_instances=1)
        from datetime import timedelta as _share_log_td
        _SCHED.add_job(_share_log_refresh, "date", args=["start-up"],
                       run_date=startup_catchup_run_date(ist, _share_log_td(seconds=60)),
                       id="share_log_startup", max_instances=1)
        # 09:05 IST: filings feed v1 — company announcements for held +
        # watchlist names (owner-approved 2026-07-26). Before the scan so
        # the desk shows the morning's news next to the picks.
        _SCHED.add_job(
            _filings_job, "cron",
            day_of_week="mon-fri", hour=9, minute=5,
            id="filings_refresh",
        )
        # Public notices have their own job and never hold the portfolio
        # lock or invoke a scan. A slow news host cannot delay trade exits.
        _SCHED.add_job(
            _online_resources_refresh, "cron", hour="9,12,16", minute=10,
            id="online_resources", max_instances=1, replace_existing=True,
        )
        from datetime import timedelta as _resource_td
        _SCHED.add_job(_sector_identity_refresh, 'cron', hour='8,12,16', minute=50,
                       id='sector_identity', max_instances=1, replace_existing=True)
        _SCHED.add_job(_sector_identity_refresh, 'date',
                       run_date=startup_catchup_run_date(ist, _resource_td(seconds=45)),
                       id='sector_identity_startup', max_instances=1)
        _SCHED.add_job(
            _online_resources_refresh, "date",
            run_date=startup_catchup_run_date(ist, _resource_td(seconds=60)),
            id="online_resources_startup", max_instances=1,
        )
        # Daily morning scan across all modes (one pass each).
        _SCHED.add_job(
            _daily_multi_mode_scan, "cron",
            day_of_week="mon-fri", hour=9, minute=20,
            id="daily_multi_mode_scan",
        )
        # Afternoon: a second pass of all five categories (owner order
        # 2026-10-04, "14:30 scan as well"); each spends only its own share.
        _SCHED.add_job(
            _deployment_topup_scan, "cron",
            day_of_week="mon-fri", hour=14, minute=30,
            id="deployment_topup_scan",
        )
        # End-of-day refresh: mark positions + fire exit rules + journal holds.
        # Weekly data freshness (owner order 2026-07-27): 16:30 IST, market
        # closed. Tops up the stored OHLCV research store — merge, never
        # replace — and runs the six short data feeds first.
        #
        # SELF-HEALING SLOT 2026-08-29 (owner: "if Friday run is not done, it
        # should run on Monday not next Friday"). Registered mon-fri, not
        # fri: weekly_block_due() keeps the cadence weekly and returns
        # immediately on a day it already ran, so an ordinary Monday costs
        # one settings read. A cron job that misses its slot is otherwise
        # simply missed — this block had no catch-up at all, and a restart
        # across 16:30 on a Friday cost a whole week of data.
        _SCHED.add_job(
            _weekly_history_topup,
            "cron",
            day_of_week="mon-fri", hour=16, minute=30,
            id="weekly_history_topup",
            replace_existing=True,
        )
        _SCHED.add_job(
            _eod_refresh, "cron",
            day_of_week="mon-fri", hour=15, minute=35,
            id="eod_refresh",
        )
        # Owner order 2026-12-01: Upstox posts the day's daily index/sector
        # bar late in the evening; ask again hourly until it lands.
        _SCHED.add_job(
            _evening_close_refresh, "cron",
            day_of_week="mon-fri", hour="16-23", minute=40,
            id="evening_close_refresh", max_instances=1,
            replace_existing=True,
        )
        place_exit_checks()
        # Node 10: nightly register precompute over the full store — after
        # the close and the 15:35 refresh, when the box is otherwise idle.
        _SCHED.add_job(
            run_register_precompute, "cron",
            day_of_week="mon-fri", hour=16, minute=45,
            id="register_precompute",
        )
        # Item 19 (owner order 2026-10-21): the valuation records the
        # engine's exit target reads — after the register precompute, on a
        # quiet box. The 09:20 chain gets NO new load: a buy reads last
        # evening's record (the study used month-old valuations).
        _SCHED.add_job(
            _valuation_precompute_job, "cron",
            day_of_week="mon-fri", hour=16, minute=50,
            id="valuation_precompute",
        )

    if daily and os.environ.get("SB_DISABLE_CATCHUP") != "1":
        # Deploy-restart healing: if the process boots after a missed 09:20
        # (deploys kill in-flight jobs), run the day's scan once, 2 min in.
        #
        # 2026-09-28 (owner's Render log: 'Run time of job ... was missed by
        # 5:28:00' on EVERY boot): the run_date used to be a NAIVE
        # datetime.now(), which on Render is the UTC clock; APScheduler reads
        # a naive run_date in the scheduler's own timezone (IST), so the job
        # was born 5h28m overdue, past the 300 s grace, and DROPPED — this
        # catch-up had never once run on Render. Same clock class as the
        # 2026-09-16 exit drain. The clock must be IST-AWARE; a test pins it.
        from datetime import timedelta as _td
        _SCHED.add_job(lambda: catchup_scan_if_missed("startup"), "date",
                       run_date=startup_catchup_run_date(ist, _td(seconds=120)),
                       id="startup_catchup")
        # Item 19: stale valuation records are rebuilt after a boot — only
        # in the evening (>= 15:45 IST) or on a holiday, on a quiet box.
        _SCHED.add_job(lambda: valuation_catchup_if_stale("catchup"), "date",
                       run_date=startup_catchup_run_date(ist, _td(seconds=300)),
                       id="valuation_catchup")

    if daily:
        # Row S6 (owner "OK", 14 Dec 2026): trades the audit restated for a
        # split/bonus before S6 read CORPORATE_ACTION_RESTATED. One time,
        # after the boot catch-up's start; it reads the archived journal, so
        # it never runs inside start-up (a slow start-up fails the health
        # check). Not a catch-up: SB_DISABLE_CATCHUP does not switch it off.
        from datetime import timedelta as _td
        _SCHED.add_job(restated_reason_relabel, "date",
                       run_date=startup_catchup_run_date(
                           ist, _td(seconds=RESTATED_RELABEL_DELAY_S)),
                       id="restated_reason_relabel")
        # Row S53 (owner 22 Dec 2026): the one-time stop reset. Fifteen
        # minutes after start-up (it reads the archived journal: never on the
        # start-up path), and a standing 16:05 IST slot in case the retries
        # ran out - a no-op once the order is stamped on the book.
        _SCHED.add_job(stop_reset_job, "date",
                       run_date=startup_catchup_run_date(ist, _td(seconds=STOP_RESET_DELAY_S)),
                       id="stop_reset")
        _SCHED.add_job(stop_reset_job, "cron", day_of_week="mon-fri", hour=16, minute=5,
                       id="stop_reset_slot")

    if os.environ.get("SB_SCHEDULER_NO_START") == "1":
        # TEST-ONLY (2026-10-22). The web test suite boots the app, and the
        # app used to START this scheduler inside the test process: a CI run
        # that crossed 09:20 IST had the REAL 09:20 rotation fire mid-suite
        # (it took _ROTATION_LOCK, ten later tests read "busy", and a test's
        # cleanup released the job's lock). Every job is still registered —
        # tests inspect them — but none can ever run. Production never sets
        # this (render.yaml pinned); web/tests/conftest.py does.
        log.info("Scheduler built but NOT started (SB_SCHEDULER_NO_START=1 — tests)")
        return
    _SCHED.start()
    log.info("Schedulers started (intraday=%s, daily=%s)", intraday, daily)


def startup_catchup_run_date(tz, delay):
    """The boot catch-up's fire time: `delay` from NOW on the scheduler's
    OWN clock (tz-aware). Never a naive datetime — APScheduler reads a naive
    run_date in the scheduler's timezone, and on Render the naive clock is
    UTC, so the job would be born 5h28m in the past and discarded."""
    from datetime import datetime as _dt
    return _dt.now(tz) + delay


def catchup_scan_if_missed(reason: str = "catchup", lock_wait=None) -> bool:
    """If today's multi-mode scan never completed (dead Upstox token at
    09:20, deploy restart mid-run, crash), run it now in a background
    thread. Fired at startup and on every Upstox connect. Trading days
    only; no-op when today's scan already ran."""
    import os
    import threading
    from datetime import datetime as _dt

    from trading.calendars import is_market_open, is_trading_day

    if (not daily_enabled()
            or os.environ.get("SB_DISABLE_CATCHUP") == "1"
            or not is_trading_day()):
        return False
    # OWNER ORDER 2026-09-10: "trade are prohibited from now after market
    # hours". THIS was the hole. The guard above reads the DAY and never the
    # CLOCK, and this job fires ~2 minutes after EVERY boot — so a Render
    # restart at 21:00 on a Tuesday, or the owner logging in at night, ran a
    # full multi-mode scan that could open positions at prices nobody could
    # have traded. The scan still RUNS outside hours (they asked to keep
    # reviewing buy/watch/block lists); engine.scan simply opens nothing and
    # journals MARKET_CLOSED_NO_ENTRY. This line makes the intent explicit
    # and keeps the log honest about which it was.
    if not is_market_open():
        log.info("[catchup:%s] market closed — scan will score and show, "
                 "but open nothing (owner order 2026-09-10)", reason)
    from . import state
    p = state.portfolio()
    last = (p.last_scan or "")[:10]
    from .clock import ist_today_iso, to_ist
    from .rotation_progress import complete
    today = ist_today_iso()
    daily = (getattr(p, "rotation_report", None) or {}).get("daily")
    if complete(daily, _DAILY_MODE_ORDER, today):
        return False
    # Outside hours keep the existing score-once behavior, using IST dates.
    if not is_market_open() and to_ist(p.last_scan, "%Y-%m-%d") == today:
        return False
    if not _CATCHUP_LOCK.acquire(blocking=False):
        return False
    log.info("[catchup:%s] today's daily rotation is incomplete", reason)
    p.decision_journal.append({
        "ts": _dt.utcnow().isoformat(), "action": "SCAN_CATCHUP",
        "why": (f"Today's 09:20 rotation incomplete (last single-mode scan: {last or 'never'}); "
                f"triggered by {reason}. Running it now."),
    })

    def _catchup_run():
        try:
            # A boot after 08:50 also missed the universe refresh — do it first
            # so the catch-up scan sees today's market, not a stale list.
            # (row D28: by the day of the list in use, not the file's time)
            from . import universe_store
            if not universe_store.fetched_today():
                _universe_refresh_job()
            # Owner order 2026-10-21: held names absorb today's split/bonus
            # BEFORE the scan's exit pass can read a halved quote (BLSE).
            apply_corporate_actions_job("catchup")
            _daily_multi_mode_scan(lock_wait=lock_wait)
        except Exception as e:
            log.exception("[catchup:%s] preparation or rotation failed", reason)
            p.decision_journal.append({
                "ts": _dt.utcnow().isoformat(), "action": "SCAN_FAILED",
                "why": "Catch-up failed; daily category completion is still required.",
                "err": f"{type(e).__name__}: {str(e)[:120]}",
            })
            try:
                p.save()
            except Exception:
                log.exception("[catchup:%s] could not save failure", reason)
            raise
        finally:
            _CATCHUP_LOCK.release()

    try:
        from . import job_memory                   # row D5: this thread is the work, not the job that starts it
        threading.Thread(target=job_memory.listed("rotation_catchup", _catchup_run), daemon=True).start()
    except Exception:
        _CATCHUP_LOCK.release()
        raise
    return True


def _online_resources_refresh() -> None:
    from .resource_feed import refresh_resources
    try:
        result = refresh_resources()
        log.info("Public online resources: %s", result)
    except Exception:
        log.exception("Public online resources refresh failed")


def _universe_refresh_job() -> None:
    """08:50 IST: rebuild data/upstox_nse_equities.csv from Upstox's public
    NSE instrument master. Fail-safe: any error keeps the old file and goes
    into the journal — a stale universe beats an empty one, and silent
    failures are forbidden."""
    from datetime import datetime as _dt

    from trading.calendars import is_trading_day
    if not is_trading_day():
        return
    from . import state
    p = state.portfolio()
    # Owner order 2026-10-21 (the BLSE split): the keys the held names had
    # BEFORE today's master lands, so a changed ISIN is seen and journaled.
    before_keys = _held_instrument_keys(p)
    changed: list = []
    try:
        from trading.universe_refresh import refresh_universe
        s = refresh_universe()
        # before the copy is stored: after a restart the stored list carries the
        # new key, and the change could no longer be seen (row D28, review)
        try:
            changed = _note_isin_changes(p, before_keys)
        except Exception:
            log.exception("[08:50] ISIN check failed")
        from . import db, universe_store
        kept = universe_store.keep(summary=s)
        entry = {
            "ts": _dt.utcnow().isoformat(), "action": "UNIVERSE_REFRESH",
            "why": (f"Fresh NSE list from Upstox: {s['total']} stocks "
                    f"(+{s['added']} new, -{s['removed']} delisted/moved)."
                    + (" Over a tenth of the last list is missing: taken for a partial answer, not stored, and no stock is dropped by it."
                       if universe_store.STATUS["partial"] else "" if kept or not db.mongo_expected() else
                       " The database did not take a copy: after a restart today the older list is back until it is fetched again.")),
            "total": s["total"], "added": s["added_names"],
            "removed": s["removed_names"],
        }
        log.info("[08:50] %s", entry["why"])
    except Exception as e:
        entry = {
            "ts": _dt.utcnow().isoformat(), "action": "UNIVERSE_REFRESH_FAILED",
            "err": f"{type(e).__name__}: {str(e)[:120]}",
            "why": "Master download/parse failed — yesterday's list stays in use.",
        }
        log.exception("[08:50] Universe refresh failed: %s", e)
    try:
        p.decision_journal.append(entry)
        p.save()
        _push_phone_alerts("08:50")
    except Exception:
        pass
    # Owner order 2026-10-21: an ISIN change on a held name (a face-value
    # change re-lists the share under a new key; Upstox refuses the old one)
    # is journaled, the fresh key preferred everywhere, the name's history
    # re-fetched and its corporate actions fetched now; then today's NSE
    # corporate-action rows for every held name land in Mongo for the
    # ex-date adjuster. Isolated: a failure here never costs the universe.
    try:
        _corporate_actions_fetch_job("08:50", force=changed)
        _warn_isin_change_without_record(p, changed)
    except Exception:
        log.exception("[08:50] corporate-action fetch failed")
    # N1 series-watch (owner-approved 2026-07-26): refresh the BE/T2T
    # shadow list with real 6m returns. Slow (per-name fetch) — runs after
    # the main list so a failure here never blocks the universe.
    try:
        from trading.universe_refresh import refresh_series_watch
        sw = refresh_series_watch()
        p.decision_journal.append({
            "ts": _dt.utcnow().isoformat(), "action": "SERIES_WATCH_REFRESH",
            "why": (f"Shadow list rebuilt: {sw['total']} BE/T2T names, "
                    f"{sw['scored']} with live 6m returns."),
        })
        p.save()
    except Exception as e:
        try:
            p.decision_journal.append({
                "ts": _dt.utcnow().isoformat(), "action": "SERIES_WATCH_FAILED",
                "err": f"{type(e).__name__}: {str(e)[:120]}",
                "why": "Shadow list refresh failed — yesterday's stays.",
            })
            p.save()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Corporate actions on held names (owner order 2026-10-21, the BLSE split)
# ---------------------------------------------------------------------------
# Tickers whose OHLCV doc must be REPLACED by a fresh full fetch: a split /
# bonus the adjuster applied, or an ISIN change the 08:50 refresh saw. The one
# documented exception to merge-never-replace — Upstox back-adjusts the whole
# series, so merging new adjusted bars onto old raw ones leaves a 2× step.
_HISTORY_REFETCH_DUE: set = set()
CA_FETCH_PACE_S = 0.5
# After this many NSE failures in a row the rest of the held names are not
# asked this run (a blocked or hanging NSE would otherwise cost ~15 s per
# name, ≤ 60 names, inside the 08:50 / catch-up chain). They fall back to
# the store + committed file and are named in the journal.
CA_FETCH_MAX_FAILS = 3
HISTORY_REFETCH_YEARS = 12
# The IST day the held-name NSE fetch last completed in THIS process; the
# adjuster job runs it first when the 08:50 slot was slept through.
_CA_FETCH_DAY: str = ""
# Row S7 part 1 (EXR-01): the market-wide list is asked until NSE has answered
# that day: at 08:50, every 5 minutes to 09:15, then before an exit pass, at
# most once in CA_WINDOW_RETRY_S and one call of CA_WINDOW_TIMEOUT_S each.
CA_WINDOW_RETRY_S = 240.0
CA_WINDOW_TIMEOUT_S = 10.0
CA_WINDOW_FRESH_FROM = "08:00:00"          # IST; a list read before it is last night's
_CA_WINDOW_LOCK = threading.Lock()
# {"at": monotonic, "failed_since": iso, "unknown_day": day, "names_ok": (UTC time, names)}
_CA_WINDOW_LAST: dict = {}


def _ca_pace_s() -> float:
    """SB_CA_FETCH_PACE_S (tests set 0), default CA_FETCH_PACE_S."""
    import os
    try:
        return float(os.environ.get("SB_CA_FETCH_PACE_S", CA_FETCH_PACE_S))
    except ValueError:
        return CA_FETCH_PACE_S


def _ist_today_iso() -> str:
    from datetime import datetime as _dt, timedelta as _td
    return (_dt.utcnow() + _td(hours=5, minutes=30)).date().isoformat()


def _held_instrument_keys(p) -> dict:
    """{ticker: instrument_key} for the held names from the universe FILE
    (the thing the 08:50 refresh rewrites), {} when unreadable."""
    try:
        from trading.universe_refresh import default_universe_path, read_existing
        rows = read_existing(default_universe_path())
        return {t: (rows.get(t) or {}).get("instrument_key", "")
                for t in p.positions.keys()}
    except Exception as e:                      # noqa: BLE001
        log.warning("held instrument keys unreadable: %s", e)
        return {}


def _note_isin_changes(p, before_keys: dict) -> list:
    """Compare the held names' keys before/after the refresh. A change →
    journal INSTRUMENT_ISIN_CHANGED, prefer the fresh key everywhere, queue
    the history re-fetch. Returns the changed tickers."""
    from datetime import datetime as _dt
    if not before_keys:
        return []
    after = _held_instrument_keys(p)
    changed = []
    for t, old in before_keys.items():
        new = after.get(t, "")
        if old and new and old != new:
            changed.append(t)
    if not changed:
        return []
    try:
        from trading.brokers.upstox_instruments import prefer_keys
        prefer_keys({t: after[t] for t in changed})
    except Exception:                           # noqa: BLE001
        log.exception("prefer_keys failed")
    # A restart puts the repo copy of the universe file (old key) back, so
    # the next 08:50 sees the same change again: journal + re-fetch once per
    # (ticker, new key), the key preference above every time.
    tail = p.decision_journal[-2000:]
    seen = {(e.get("ticker"), e.get("new_key")) for e in tail
            if e.get("action") == "INSTRUMENT_ISIN_CHANGED"}
    refetched = {(e.get("ticker"), e.get("key")) for e in tail
                 if e.get("action") == "HISTORY_REFETCHED"}
    for t in changed:
        # the re-fetch is queued until one has landed on the NEW key (a
        # restart between the journal line and the re-fetch must not lose it)
        if (t, after.get(t)) not in refetched:
            _HISTORY_REFETCH_DUE.add(t)
    changed = [t for t in changed if (t, after.get(t)) not in seen]
    for t in changed:
        p.decision_journal.append({
            "ts": _dt.utcnow().isoformat(), "action": "INSTRUMENT_ISIN_CHANGED",
            "ticker": t, "old_key": before_keys.get(t), "new_key": after.get(t),
            "why": ("Upstox now lists this held name under a new ISIN (a face-value "
                    "change re-lists the share). The fresh key is used from now; the "
                    "stored history is re-fetched; its corporate actions are fetched "
                    "now so the ex-date adjuster can apply the split/bonus."),
        })
    try:
        p.save()
    except Exception:                           # noqa: BLE001
        pass
    return changed


def _warn_isin_change_without_record(p, changed: list) -> list:
    """A held name re-listed under a new ISIN is a face-value change; when no
    split/bonus row for it is reachable (NSE refused, the committed file is
    older), the ex-date adjuster cannot restate it and the next exit pass
    reads a halved quote as a -50% crash — the BLSE fault. Journaled loudly
    (CORPORATE_ACTION_RECORD_MISSING); nothing is sold or changed here."""
    from datetime import date as _date, datetime as _dt, timedelta as _td

    from trading import corporate_actions as tca
    if not changed:
        return []
    since = (_date.today() - _td(days=21)).isoformat()
    missing = []
    for t in changed:
        try:
            acts = tca.actions_for(t)
        except Exception:                       # noqa: BLE001
            acts = []
        if any(a.get("ratio") and a["kind"].split("+")[0] in tca.APPLIED_KINDS
               and a["ex_date"] >= since for a in acts):
            continue
        missing.append(t)
        p.decision_journal.append({
            "ts": _dt.utcnow().isoformat(), "action": "CORPORATE_ACTION_RECORD_MISSING",
            "ticker": t,
            "why": ("This HELD name was re-listed under a new ISIN (a face-value change) but "
                    "no split/bonus record is reachable — NSE's corporate-action API did not "
                    "answer and the committed file is older. The ex-date adjuster cannot "
                    "restate the position, so if the quote has halved the stop will read it "
                    "as a crash. Check the position by hand on /positions (DATA_NEEDED)."),
        })
    if missing:
        try:
            p.save()
        except Exception:                       # noqa: BLE001
            pass
    return missing


def ca_window_today() -> bool:
    """Has NSE's market-wide list been read today (IST)? A copy a night restart
    read before 08:00 stops counting at 08:00: NSE adds and moves rows until
    the morning, and the pre-open asks must not be used up at 02:20."""
    from trading import corporate_actions as tca
    held = tca.window_info()
    return held.get("day") == _ist_today_iso() and _ca_read_counts(str(held.get("at")))


def _ca_read_counts(at: str) -> bool:
    """Does something read from NSE at `at` (UTC) count as today's? From 08:00
    IST only what was read since 08:00 does."""
    from datetime import datetime as _dt, timedelta as _td
    try:
        read = (_dt.fromisoformat(at).replace(tzinfo=None) + _td(hours=5, minutes=30)).isoformat()
    except ValueError:
        return False
    today = _ist_today_iso()
    fresh = f"{today}T{CA_WINDOW_FRESH_FROM}"
    now = (_dt.utcnow() + _td(hours=5, minutes=30)).isoformat()
    return read[:10] == today and (now < fresh or read >= fresh)


def ask_nse_before_exit_check(where: str) -> None:
    """For every caller that checks stops outside apply_corporate_actions_job
    (a rotation, the owner's Refresh, a strategy batch): one bounded ask,
    nothing once today's list is held. engine.refresh() then applies it."""
    from . import state
    try:
        if os.environ.get("SB_CA_FETCH_ON_APPLY", "1") != "0" and state.portfolio().positions:
            _ca_window_ask(where, wait=True)
            from .split_from_upstox import first_of_day
            first_of_day(where)                     # row S7 part 2
    except Exception:                               # noqa: BLE001
        log.exception("[%s] corporate-action ask before the exit check", where)


def _ca_window_read(where: str, fetch, today) -> None:
    """The ask itself, on its own thread: read, hold, save. A slow answer may
    land after the asker has stopped waiting and is still kept."""
    from datetime import datetime as _dt
    from trading import corporate_actions as tca
    from . import db
    try:
        snap = fetch(today)
        if snap and tca.set_window(snap):
            _CA_WINDOW_LAST.pop("failed_since", None)
            log.info("[%s] NSE corporate-action list: %d rows, %s to %s", where, len(snap["rows"]),
                     snap["from"], snap["to"])
            if not db.save_ca_window(snap):
                log.warning("[%s] NSE's corporate-action list is held but not saved", where)
            return
    except Exception:                               # noqa: BLE001
        log.exception("[%s] NSE corporate-action list", where)
    _CA_WINDOW_LAST.setdefault("failed_since", _dt.utcnow().isoformat())
    log.warning("[%s] NSE's corporate-action list was not read", where)
    if not tca.window_in_use():
        # a start with the database down never loaded the stored copy
        tca.set_window(db.load_ca_window())


def _ca_window_ask(where: str, fetch=None, force: bool = False, wait: bool = False) -> bool:
    """Row S7 part 1: ask NSE for every equity's corporate actions of the next
    month in ONE call and hold the answer. True when today's list is held.
    A split missing from the app's records on its ex-date is a fall to the
    stop rule (BLSE, 6 Oct); the per-name asks gave each name one chance a day.
    Never raises, and never takes longer than CA_WINDOW_TIMEOUT_S however slowly
    NSE sends (a request's own timeout limits each read, not the whole call).
    `wait` (an exit check): when an ask is already under way, wait for its answer."""
    from datetime import date as _date
    import time as _time
    from trading import corporate_actions as tca
    if ca_window_today() and not force:
        return True
    if not (_CA_WINDOW_LOCK.acquire(timeout=CA_WINDOW_TIMEOUT_S + 2) if wait
            else _CA_WINDOW_LOCK.acquire(blocking=False)):
        return ca_window_today()
    try:
        last = _CA_WINDOW_LAST.get("at")
        if last is not None and _time.monotonic() - last < CA_WINDOW_RETRY_S and not force:
            return ca_window_today()
        _CA_WINDOW_LAST["at"] = _time.monotonic()
        today = _date.fromisoformat(_ist_today_iso())
        reader = threading.Thread(target=_ca_window_read, daemon=True, name="ca-window", args=(
            where, fetch or (lambda d: tca.fetch_nse_window(d, timeout=CA_WINDOW_TIMEOUT_S)), today))
        reader.start()
        reader.join(CA_WINDOW_TIMEOUT_S)
        return ca_window_today()
    except Exception:                               # noqa: BLE001
        log.exception("[%s] NSE corporate-action list", where)
        return ca_window_today()
    finally:
        _CA_WINDOW_LOCK.release()


def ca_window_status() -> dict:
    """For /healthz: what is held and whether today's ask is failing. Memory only."""
    from trading import corporate_actions as tca
    return {**tca.window_info(), "read_today": ca_window_today(),
            "failed_since": _CA_WINDOW_LAST.get("failed_since"), "share_log": tca.share_log_info()}


_SHARE_LOG_LOCK = threading.Lock()


def _share_log_refresh(where: str, fetch=None, force: bool = False) -> bool:
    """Row S29: the market's splits and bonuses of the last two years (one call,
    about 1.2 MB). Read at start-up when the stored list is over a day old and
    every evening; never inside an exit pass or a scan. Never raises."""
    from datetime import date as _date
    from trading import corporate_actions as tca
    from . import db
    if not _SHARE_LOG_LOCK.acquire(blocking=False):
        return False
    try:
        today = _date.fromisoformat(_ist_today_iso())
        held = tca.share_log_info().get("day")
        if held and not force and (today - _date.fromisoformat(held)).days <= 1:
            return True
        snap = (fetch or tca.fetch_share_log)(today)
        if not snap or not tca.set_share_log(snap):
            log.warning("[%s] NSE's two-year share-action list was not read", where)
            return False
        if not db.save_share_log(snap):
            log.warning("[%s] the share-action list is held but not saved", where)
        log.info("[%s] share-action list: %d rows since %s", where, len(snap["rows"]), snap["from"])
        return True
    except Exception:                               # noqa: BLE001
        log.exception("[%s] share-action list", where)
        return False
    finally:
        _SHARE_LOG_LOCK.release()


def _ca_window_tick() -> None:
    """08:55-09:10, every 5 minutes: nothing to do once today's list is held."""
    from trading.calendars import is_trading_day
    if is_trading_day():
        _ca_window_ask("pre-open")
        _share_log_refresh("pre-open")          # row S29: only when over a day old


def _ca_window_evening() -> None:
    """18:40: read it again, so a night with NSE silent in the morning still
    starts from the latest list."""
    from trading.calendars import is_trading_day
    if is_trading_day():
        _ca_window_ask("evening", force=True)
        _share_log_refresh("evening", force=True)


def _note_ca_unknown_today(p, where: str) -> None:
    """Once a day, when an exit pass starts without today's list: say it. The
    stop still works (owner's rule S7: no announcement on record = the fall is
    real), so the owner has to know which day that was."""
    from datetime import datetime as _dt
    from trading import corporate_actions as tca
    today = _ist_today_iso()
    at, names = _CA_WINDOW_LAST.get("names_ok") or ("", frozenset())
    asked_all = _ca_read_counts(at) and set(p.positions) <= names      # every holding answered on its own
    if _CA_WINDOW_LAST.get("unknown_day") == today or not p.positions or asked_all:
        return
    _CA_WINDOW_LAST["unknown_day"] = today
    info = tca.window_info()
    held = info.get("day")
    p.decision_journal.append({
        "ts": _dt.utcnow().isoformat(), "action": "CORPORATE_ACTIONS_NOT_READ_TODAY", "where": where,
        "last_read": held,
        "why": ("NSE has not given today's corporate-action list yet"
                + ("; no earlier list is held" if not held else
                   f"; the list of {held} is over a week old and is not used" if not info["in_use"] else
                   "; the list read before 08:00 today is used" if held == today else
                   f"; the list of {held} is used")
                + ". It is asked again before every exit check. A split or bonus announced since then is not "
                "known, and on its ex-date the fall would read as a real one."),
    })


def _corporate_actions_fetch_job(where: str = "manual", force=None,
                                 fetch=None, symbols=None, wait: bool = False) -> dict:
    """Fetch NSE's corporate-action rows for every HELD name (≤ ~60, paced),
    store them in Mongo `corporate_actions` (keyed symbol|ex_date|subject).
    Journals CORPORATE_ACTIONS_FETCHED only when a NEW split/bonus/rights row
    landed or a fetch failed; a quiet day costs no journal line. Mongo down
    = rows kept in process only (the engine falls back to the committed
    file). `force` names tickers fetched even when today's fetch already ran."""
    import time as _time
    from datetime import datetime as _dt

    from trading import corporate_actions as tca
    from . import db, state
    p = state.portfolio()
    if fetch is None:
        _ca_window_ask(where, wait=wait)         # row S7: every equity, one call, first
    held = sorted(set(symbols or []) | set(force or []) | set(p.positions.keys()))
    if not held:
        return {"fetched": 0, "new": 0, "failed": [], "skipped": "no held names"}
    fetch = fetch or tca.fetch_nse_actions
    live = fetch is tca.fetch_nse_actions        # pace the real NSE calls only
    pace = _ca_pace_s()
    new_rows, failed, skipped, fetched, n_new = [], [], [], 0, 0
    fails_in_row = with_rows = 0
    for i, t in enumerate(held):
        sym = tca.bare(t)
        if fails_in_row >= CA_FETCH_MAX_FAILS:
            skipped.append(sym)                  # NSE not answering: stop asking
            continue
        rows = fetch(sym)
        if rows is None:
            failed.append(sym)
            fails_in_row += 1
        else:
            fails_in_row = 0
            fetched += 1
            with_rows += bool(rows)
            # kept in process too: a Mongo outage must not hide the split
            tca.remember_rows(sym, rows)
            n = db.save_corporate_actions(rows) if db.is_connected() else 0
            if n:
                n_new += n
                new_rows += tca.parse_rows(rows, source="nse_api")
        if live and i + 1 < len(held) and pace > 0:
            _time.sleep(pace)
    out = {"fetched": fetched, "new": n_new, "failed": failed, "skipped": skipped,
           "names": held}
    try:
        _copy_lines = _preex_copy_step(p, where)
    except Exception:                           # noqa: BLE001
        log.exception("pre-ex history copy failed")
        _copy_lines = []
    if _copy_lines:
        with p._lock:
            for x in _copy_lines:
                p.decision_journal.append(x)
        try:
            p.save()
        except Exception:                       # noqa: BLE001
            pass
    if symbols is None:
        # one attempt a day over the whole held list: a blocked NSE must not
        # cost 45 s on every 30-minute exit pass (the 08:50 slot and an ISIN
        # change still ask again)
        global _CA_FETCH_DAY
        _CA_FETCH_DAY = _ist_today_iso()
        # an empty answer to every question is a refusal, not an answer
        if not failed and not skipped and with_rows:
            _CA_WINDOW_LAST["names_ok"] = (_dt.utcnow().isoformat(), frozenset(held))
    if new_rows or failed or skipped:
        p.decision_journal.append({
            "ts": _dt.utcnow().isoformat(), "action": "CORPORATE_ACTIONS_FETCHED",
            "where": where, "fetched": fetched, "failed": failed, "skipped": skipped,
            "new": [{"symbol": c["symbol"], "ex_date": c["ex_date"], "kind": c["kind"],
                     "ratio": c["ratio"], "subject": c["subject"]} for c in new_rows[:40]],
            "why": (f"NSE corporate actions for {fetched} of {len(held)} held names"
                    + (f"; {n_new} new row(s) stored, split/bonus/rights on file for "
                       f"those names: {len(new_rows)}" if n_new else "")
                    + (f"; FAILED for {', '.join(failed[:10])}" if failed else "")
                    + (f"; NOT ASKED after {CA_FETCH_MAX_FAILS} failures in a row: "
                       f"{', '.join(skipped[:10])}" if skipped else "")
                    + ("; the store and the committed file stand in" if failed or skipped
                       else "") + "."),
        })
        try:
            p.save()
        except Exception:                       # noqa: BLE001
            pass
    log.info("[%s] corporate actions: %s", where, out)
    return out


# ---------------------------------------------------------------------------
# Row S22 (EXR-04): one share basis in the STORED history (owner 15 Dec, "Also
# rewrite stored history"; owner rule S7: the company's own ratio)
# ---------------------------------------------------------------------------
def _preex_copy_step(p, where: str) -> list:
    """The 08:50 part of row S22: copy the stored closes of held names with a
    split/bonus ahead (never on the ex-date itself - the 08:30 top-up may
    already hold re-based days), and drop copies no longer needed."""
    from trading import corporate_actions as tca
    from trading.history_store import records_to_df
    from trading.history_basis import COPY_DEPTH
    from . import db
    today_iso = _ist_today_iso()
    _prune_preex_copies(p, today_iso)
    rows = tca.actions_for_many(list(p.positions))
    names = sorted({t for t, _, _ in _held_actions_ahead(p, rows, today_iso, False)})
    if not names or not db.is_connected():
        return []
    docs = db.history_docs(names, COPY_DEPTH + 20) or {}
    frames = {}
    for t, doc in docs.items():
        try:
            f = records_to_df(doc)
        except Exception:                       # noqa: BLE001
            f = None
        if f is not None and len(f):
            frames[t] = f
    return _capture_preex_copies(p, frames, rows, today_iso, where)


def _held_actions_ahead(p, rows, today_iso: str, include_today: bool) -> list:
    """(ticker, pos, ca) for every held name with a split/bonus/consolidation
    row whose ex-date is ahead (or today, for a doc written before today) and
    after the buy."""
    from datetime import date as _date, timedelta as _td
    from trading import corporate_actions as tca
    from trading.history_basis import COPY_AHEAD_DAYS
    horizon = (_date.fromisoformat(today_iso) + _td(days=COPY_AHEAD_DAYS)).isoformat()
    out = []
    for t, pos in list(p.positions.items()):
        entry = tca._ist_date(pos.entry_date).isoformat() if getattr(pos, "entry_date", None) else ""
        absorbed = set(str(k) for k in (getattr(pos, "ca_applied", None) or [])) | set(
            (getattr(pos, "ca_pending", None) or {}).keys())
        for ca in rows.get(tca.bare(t), []) or []:
            kind = str(ca.get("kind", "")).split("+")[0]
            ex = str(ca.get("ex_date") or "")
            if kind not in tca.APPLIED_KINDS or not ca.get("ratio") or not ex:
                continue
            # once the holding has absorbed it (or the price check holds it),
            # the stored doc and the marks are no longer pre-ex evidence
            # (review of 15 Dec: a first copy taken after the apply labelled
            # re-based days 'raw' against marks the apply had divided)
            if tca.ca_key(ca) in absorbed:
                continue
            ahead = ex > today_iso or (include_today and ex == today_iso)
            if ahead and ex <= horizon and entry < ex:
                out.append((t, pos, ca))
    return out


def _capture_preex_copies(p, frames: dict, rows: dict, today_iso: str, where: str,
                          include_today: bool = False) -> list:
    """Row S22: keep the app's own copy of each held stock's stored closes
    BEFORE its split/bonus ex-date - the same-day evidence that later tells
    which stored days are on the old share price, for every ratio. Taken by
    the 08:50 job on the days before the ex-date, and from the stored doc the
    ex-date's 08:30 top-up is about to replace (written before that day).
    Journals PRE_EX_HISTORY_COPIED once and HISTORY_ADJUSTED_EARLY once."""
    from datetime import datetime as _dt
    from trading import corporate_actions as tca, history_basis as hb
    lines = []
    for t, pos, ca in _held_actions_ahead(p, rows, today_iso, include_today):
        frame = frames.get(t)
        if frame is None:
            continue
        key = tca.ca_key(ca)
        # two actions close together: the copy starts after the latest earlier
        # one that was carried out (review round 2: a row the holding's record
        # shows not carried out - expired, or a revised ex-date's closed twin -
        # moved no stored day, so it cuts nothing; the rule's own cut agrees)
        pend = getattr(pos, "ca_pending", None) or {}
        since = max((str(o.get("ex_date") or "") for o in rows.get(tca.bare(t), []) or []
                     if str(o.get("kind", "")).split("+")[0] in tca.APPLIED_KINDS and o.get("ratio")
                     and str(o.get("ex_date") or "") < ca["ex_date"]
                     and (pend.get(tca.ca_key(o)) or {}).get("state") not in ("expired", "duplicate_closed")),
                    default="")
        with p._lock:
            hbs = dict(getattr(p, "history_basis", None) or {})
            copies = dict(hbs.get("copies") or {})
            cp, events = hb.update_copy(copies.get(key), t, ca["ex_date"], float(ca["ratio"]), frame,
                                        marks=getattr(pos, "session_marks", None) or {}, since=since)
            if cp is None:
                continue
            copies[key] = cp
            hbs["copies"] = copies
            p.history_basis = hbs
            for ev in events:
                if ev == "copied":
                    lines.append({"ts": _dt.utcnow().isoformat(), "action": "PRE_EX_HISTORY_COPIED",
                                  "ticker": t, "key": key, "ex_date": ca["ex_date"], "ratio": ca["ratio"],
                                  "days": len(cp["closes"]), "first": cp["first"], "last": cp["last"],
                                  "basis": cp.get("basis"), "where": where,
                                  "why": (f"{t}: kept the app's own copy of {len(cp['closes'])} stored "
                                          f"closes before the {ca['subject']} (ex {ca['ex_date']}), to "
                                          f"check later which stored days are on the old share price "
                                          f"(row S22).")})
                elif ev == "adjusted_early":
                    lines.append({"ts": _dt.utcnow().isoformat(), "action": "HISTORY_ADJUSTED_EARLY",
                                  "ticker": t, "key": key, "ex_date": ca["ex_date"], "where": where,
                                  "why": (f"{t}: Upstox re-based the stored history before the "
                                          f"{ca['ex_date']} ex-date; the earlier copy is kept, and the "
                                          f"days added from now on are marked as already on the new "
                                          f"share price (row S22).")})
    return lines


def _prune_preex_copies(p, today_iso: str) -> None:
    """Copies are kept for held names only, and while their ex-date lies
    inside the 2-year frame the exit pass reads."""
    from datetime import date as _date, timedelta as _td
    from trading import corporate_actions as tca
    oldest = (_date.fromisoformat(today_iso) - _td(days=800)).isoformat()
    held = {tca.bare(t) for t in p.positions}
    with p._lock:
        hbs = dict(getattr(p, "history_basis", None) or {})
        copies = hbs.get("copies") or {}
        keep = {k: v for k, v in copies.items()
                if str(k).split("|")[0] in held and str((v or {}).get("ex_date") or "") >= oldest}
        if len(keep) != len(copies):
            hbs["copies"] = keep
            p.history_basis = hbs


def _history_basis_normalizer(where: str, lines: list, today_iso: str = ""):
    """Row S22: the step every write of a stored daily history runs before it
    saves (`normalize(ticker, old_doc, old_frame, new_frame) -> (frame,
    stamp)`). Rows the doc's stamp already put on the new basis stay there
    (a raw row from a new download is divided; one that matches neither keeps
    the stored row). A held stock's split/bonus is judged on the app's own
    evidence; only days decided by same-day evidence or by sharing a stretch
    with them are written - never a guess across a step. The doc records
    what was done (`basis`)."""
    from datetime import datetime as _dt
    from trading import corporate_actions as tca, history_basis as hb
    from . import state
    p = state.portfolio()
    today_iso = today_iso or _ist_today_iso()
    try:
        rows = tca.actions_for_many(list(p.positions))
    except Exception:                               # noqa: BLE001
        rows = {}

    def normalize(ticker, old_doc, old, merged):
        stamp = (old_doc or {}).get("basis") or None
        frame, counts = hb.stamp_merge(old, stamp, merged)
        basis = stamp
        restated, info = 0, []
        pos = p.positions.get(ticker)
        if pos is not None:
            if old is not None:
                # the doc this write replaces was written before today: its
                # days before a split due today are certainly pre-ex
                lines.extend(_capture_preex_copies(p, {ticker: old}, rows, today_iso, where,
                                                   include_today=True))
            copies = (getattr(p, "history_basis", None) or {}).get("copies") or {}
            acts = hb.actions_for_position(pos, rows.get(tca.bare(ticker), []), copies, stamp,
                                           list(hb._days(frame)))
            res = hb.classify(frame, acts, cross_seam=False) if acts else None
            if res is not None:
                frame = res.frame
                basis = hb.stamp_for(res, _dt.utcnow().isoformat(), old=stamp)
                restated = sum(int(a.get("restated") or 0) for a in res.actions)
                info = [{k: a.get(k) for k in ("key", "state", "reason", "restated", "first", "last",
                                               "decided_from", "ratio", "ex_date", "carried")}
                        for a in res.actions if a.get("state") != "none"]
        if restated or counts["divided"] or counts["kept"]:
            lines.append({"ts": _dt.utcnow().isoformat(), "action": "HISTORY_BASIS_STORED",
                          "ticker": ticker, "where": where, "restated": restated,
                          "stamp_divided": counts["divided"], "stamp_kept": counts["kept"],
                          "actions": info,
                          "why": _stored_why(ticker, info, counts)})
        return frame, (basis or None)
    return normalize


def _stored_why(ticker: str, info: list, counts: dict) -> str:
    """The HISTORY_BASIS_STORED text, saying for each kind of action what was
    done (review round 2: an action not carried out was said 'divided')."""
    div = sum(int(a.get("restated") or 0) for a in info if a.get("carried", True))
    mul = sum(int(a.get("restated") or 0) for a in info if not a.get("carried", True))
    parts = []
    if div:
        parts.append(f"{div} day(s) still on the old share price were divided by the company's ratio")
    if mul:
        parts.append(f"{mul} day(s) Upstox had re-based for a split/bonus that was not carried out "
                     f"were put back on the old share price")
    if counts.get("divided"):
        parts.append(f"{counts['divided']} day(s) of the new download were put on the basis already stored")
    if counts.get("kept"):
        parts.append(f"{counts['kept']} day(s) that matched neither kept the stored value")
    return f"{ticker}: before saving its stored history, " + "; ".join(parts or ["nothing changed"]) + " (row S22)."


def _landing_save(landed: set):
    """save_doc for a write that records which docs really landed (row S22) and
    says so, so a refused save counts as a failed name (row D27)."""
    from . import db

    def _save(doc):
        if db.save_history_doc(doc) is False:
            return False
        landed.add(doc.get("_id"))
        return True
    return _save


def _journal_basis_lines(p, lines: list, landed) -> None:
    """Append the history-basis lines a write produced - a store line only
    for a doc whose write landed (`landed`: the set of tickers saved, or a
    bool for one write), and record the restatement on the book so Positions
    shows it (review of 15 Dec)."""
    if not lines:
        return

    def _ok(x):
        if x.get("action") != "HISTORY_BASIS_STORED":
            return True
        return x.get("ticker") in landed if isinstance(landed, (set, frozenset)) else bool(landed)
    keep = [x for x in lines if _ok(x)]
    if not keep:
        return
    with p._lock:
        hbs = dict(getattr(p, "history_basis", None) or {})
        states = dict(hbs.get("state") or {})
        for x in keep:
            p.decision_journal.append(x)
            if x.get("action") != "HISTORY_BASIS_STORED" or x.get("ticker") not in p.positions:
                continue
            for a in x.get("actions") or []:
                prev = states.get(a.get("key")) or {}
                if not a.get("restated") or prev.get("state") == "undecided":
                    continue
                states[a["key"]] = {"ticker": x["ticker"], "state": "restated", "stored": True,
                                    "carried": a.get("carried", True), "ratio": a.get("ratio"),
                                    "ex_date": a.get("ex_date"), "bars": a.get("restated"),
                                    "first": a.get("first"), "last": a.get("last"),
                                    "since": prev.get("since") or x.get("ts"), "paused": []}
        hbs["state"] = states
        p.history_basis = hbs
    try:
        p.save()
    except Exception:                               # noqa: BLE001
        pass


def _refetch_history(ticker: str, where: str, broker=None, today=None) -> bool:
    """REPLACE the stored OHLCV doc of one name with a fresh full (adjusted)
    fetch on its current key. Journals HISTORY_REFETCHED / _FAILED."""
    from datetime import date, datetime as _dt

    from . import db, state
    p = state.portfolio()
    eng = state.engine()
    from trading.data import history_broker
    broker = broker or getattr(eng, "broker", None) or history_broker()
    try:
        if broker is None:
            raise RuntimeError("no Upstox client")
        from trading.brokers.upstox_instruments import to_instrument_key
        from trading.history_store import df_to_records, download_ticker_history
        key = to_instrument_key(ticker)
        if not key:
            raise RuntimeError("no instrument key")
        if not db.is_connected():
            # save_history_doc is silent when Mongo is down — never journal a
            # replacement that did not land
            raise RuntimeError("Mongo offline — the stored history cannot be replaced")
        df = download_ticker_history(broker, key, HISTORY_REFETCH_YEARS, today or date.today(), enough=3)
        if df is None or df.empty:
            raise RuntimeError("Upstox returned no candles")
        whole = df.attrs.get("complete", True)
        # row S22: the replacement is put on one share basis first (the old
        # doc's stamp and the holding's own evidence), like every other write
        # A replacement whose basis could not be checked (the old doc could
        # not be read, or the check failed) is not written: it would erase
        # the doc's stamp (review round 2). The outer handler journals
        # HISTORY_REFETCH_FAILED and the next pass retries.
        basis_lines: list = []
        from trading.history_store import records_to_df
        old_doc = db.load_history_doc(ticker, strict=True)
        old = records_to_df(old_doc) if old_doc else None
        df, basis = _history_basis_normalizer(where, basis_lines)(ticker, old_doc, old, df)
        doc = df_to_records(ticker, df, basis=basis)
        if db.save_history_doc(doc) is False:   # replace_one: the whole series
            raise RuntimeError("Mongo refused the write — the stored history was not replaced")
        _journal_basis_lines(p, basis_lines, True)
        p.decision_journal.append({
            "ts": _dt.utcnow().isoformat(), "action": "HISTORY_REFETCHED",
            "ticker": ticker, "key": key, "bars": doc["n"], "start": doc["start"],
            "end": doc["end"], "where": where,
            "why": ("Stored history REPLACED by a fresh full fetch on the current key "
                    "(Upstox back-adjusts the series for the split/bonus; merging new "
                    "adjusted bars onto old raw ones would leave a step). The one "
                    "documented exception to merge-never-replace."
                    + ("" if whole else f" Upstox refused an older year twice, so the history now starts {doc['start']}; "
                       "the years the scan and the exit check read are complete.")),
        })
        _HISTORY_REFETCH_DUE.discard(ticker)
        return True
    except Exception as e:                      # noqa: BLE001
        log.warning("history re-fetch failed for %s: %s", ticker, e)
        # retried every exit pass until it lands; journaled once a day a name
        day = _dt.utcnow().date().isoformat()
        if not any(x.get("action") == "HISTORY_REFETCH_FAILED" and x.get("ticker") == ticker
                   and str(x.get("ts", "")).startswith(day)
                   for x in p.decision_journal[-300:]):
            p.decision_journal.append({
                "ts": _dt.utcnow().isoformat(), "action": "HISTORY_REFETCH_FAILED",
                "ticker": ticker, "err": f"{type(e).__name__}: {str(e)[:120]}", "where": where,
                "why": "Stored history NOT replaced; retried at the next run.",
            })
        return False


REFETCH_OWED_DAYS = 10


def _refetch_owed_from_journal(p) -> set:
    """Tickers the journal shows adjusted (CORPORATE_ACTION_APPLIED) with no
    HISTORY_REFETCHED after it, within REFETCH_OWED_DAYS. The in-process
    queues die with a restart; the journal does not, so an adjustment made
    just before a restart still gets its history replaced (a stored series
    with old raw bars under new adjusted ones reads as a -50% crash to the
    momentum score and the danger tripwires). A held name re-listed under a new
    ISIN is owed one too, until a re-fetch landed on that key (row D28 review:
    the stored stock list already carries the new key after a restart, so the
    08:50 comparison no longer sees the change)."""
    from datetime import datetime as _dt, timedelta as _td
    cutoff = (_dt.utcnow() - _td(days=REFETCH_OWED_DAYS)).isoformat()
    last_applied: dict = {}
    last_refetch: dict = {}
    relisted: dict = {}
    for e in (p.decision_journal or [])[-3000:]:
        act = e.get("action")
        ts = str(e.get("ts") or "")
        restated = (act == "TRADE_PRICE_CORRECTED" and e.get("kind") == "open"
                    and e.get("corporate_action"))     # row S36 review: an audit restatement
        if (act == "CORPORATE_ACTION_APPLIED" or restated) and ts >= cutoff:
            last_applied[e.get("ticker")] = max(ts, last_applied.get(e.get("ticker"), ""))
        elif act == "HISTORY_REFETCHED":
            last_refetch[e.get("ticker")] = max(ts, last_refetch.get(e.get("ticker"), ""))
            if relisted.get(e.get("ticker")) == e.get("key"):
                relisted.pop(e.get("ticker"), None)
        elif act == "INSTRUMENT_ISIN_CHANGED" and ts >= cutoff:
            relisted[e.get("ticker")] = e.get("new_key")
    return ({t for t, ts in last_applied.items() if t and last_refetch.get(t, "") < ts}
            | {t for t in relisted if t in (getattr(p, "positions", None) or {})})


def apply_corporate_actions_job(where: str = "manual", today=None) -> list:
    """The ex-date adjuster, run BEFORE any exit pass: engine.apply_corporate_
    actions (qty × ratio, entry ÷ ratio, levels ÷ ratio, journaled, no sale),
    then the OHLCV re-fetch for every adjusted name and every ISIN change
    the 08:50 refresh queued. Never raises — a fault here must not stop the
    scan or the exit pass that follows."""
    from . import state
    # The 08:50 slot is often slept through (free plan): the held names'
    # NSE rows are fetched first, once a day per process, so the adjuster
    # never runs on yesterday's knowledge on an ex-date.
    import os
    try:
        if (os.environ.get("SB_CA_FETCH_ON_APPLY", "1") != "0"
                and state.portfolio().positions):
            if _CA_FETCH_DAY != _ist_today_iso():
                _corporate_actions_fetch_job(where, wait=True)
            # row S7: the day is not "done" until NSE's list has been read. One
            # call, at most every 4 minutes; never the per-name loop again.
            else:
                _ca_window_ask(where, wait=True)
            if not ca_window_today():
                _note_ca_unknown_today(state.portfolio(), where)
            from .split_from_upstox import first_of_day
            first_of_day(where)                 # row S7 part 2: a restart lost the 08:57 reading
    except Exception:                           # noqa: BLE001
        log.exception("[%s] corporate-action fetch before the adjuster failed", where)
    try:
        eng = state.engine()
        applied = eng.apply_corporate_actions(today=today)
    except Exception as e:                      # noqa: BLE001
        log.exception("[%s] corporate-action apply failed: %s", where, e)
        applied = []
    # names the engine adjusted on its own (top of refresh()/scan()) since
    # the last run also need their history replaced
    try:
        from trading.engine import CA_REFETCH_DUE
        engine_due = set()
        while CA_REFETCH_DUE:                   # pop, not copy+clear: an add from
            engine_due.add(CA_REFETCH_DUE.pop())  # another thread is never lost
    except Exception:                           # noqa: BLE001
        engine_due = set()
    due = ({a["ticker"] for a in applied} | set(_HISTORY_REFETCH_DUE) | engine_due
           | _refetch_owed_from_journal(state.portfolio()))
    for t in sorted(due):
        try:
            if not _refetch_history(t, where, today=today):
                _HISTORY_REFETCH_DUE.add(t)     # retried at the next run
        except Exception:                       # noqa: BLE001
            _HISTORY_REFETCH_DUE.add(t)
            log.exception("history re-fetch crashed for %s", t)
    if applied or due:
        try:
            state.portfolio().save()
        except Exception:                       # noqa: BLE001
            pass
    return applied


def _filings_job() -> None:
    """Filings feed v1: BSE announcements matched to held + watchlist.
    Fail-visible; an empty feed day journals 0 matches, never invents."""
    import csv as _csv
    import os as _os
    from datetime import datetime as _dt

    from trading.calendars import is_trading_day
    if not is_trading_day():
        return
    from . import state
    p = state.portfolio()
    try:
        from trading.filings import build_watch_map, refresh_filings
        held = set(p.positions.keys())
        picks = {pk.get("ticker") for pk in (p.last_scan_picks or [])}
        tickers = held | {t for t in picks if t}
        uni = _os.path.join(_os.path.dirname(__file__), "..", "data",
                            "upstox_nse_equities.csv")
        with open(uni, newline="") as fh:
            rows = list(_csv.DictReader(fh))
        wm = build_watch_map(rows, tickers)
        s = refresh_filings(p, wm)
        p.decision_journal.append({
            "ts": _dt.utcnow().isoformat(), "action": "FILINGS_REFRESH",
            "why": (f"Exchange announcements: {s['scanned']} scanned, "
                    f"{s['matched']} matched held/watch, {s['new']} new."),
        })
        p.save()
    except Exception as e:
        try:
            p.decision_journal.append({
                "ts": _dt.utcnow().isoformat(), "action": "FILINGS_FAILED",
                "err": f"{type(e).__name__}: {str(e)[:120]}",
                "why": "Filings fetch failed — no fake news, list unchanged.",
            })
            p.save()
        except Exception:
            pass
    _push_phone_alerts("09:05")


def _intraday_tick() -> None:
    """Every 5 minutes of the session: the Intraday pass.

    Legacy track, unchanged: the app's own mode is Intraday AND the
    INTRADAY_SCHEDULER=1 toggle is set -> refresh + a full scan.
    Otherwise (owner order 2026-11-26, RUN-20261125-01: "scan every 5
    minutes all session, whatever the mode"): the quiet side pass below."""
    from . import state  # local import to avoid circular at module load
    cfg = state.cfg()
    if not (cfg.mode == "intraday" and os.environ.get("INTRADAY_SCHEDULER") == "1"):
        if getattr(cfg, "intraday_always_scan", False):
            outcome = _intraday_side_pass()
            log.info("[intraday 5-min] %s", outcome)
        return
    eng = state.engine()
    log.info("[%s] Intraday tick — scanning + refreshing",
             datetime.now().strftime("%H:%M:%S"))
    from trading.modes import holding_mode_lock
    try:
        with holding_mode_lock():           # audit S-6
            ask_nse_before_exit_check("intraday-tick")
            eng.refresh()
            eng.scan()
    except Exception as e:
        log.exception("Intraday tick failed: %s", e)
    _check_pending_orders("intraday-tick")


def _intraday_side_pass() -> str:
    """One quiet Intraday selection pass; returns what happened in a word.

    Before 25 Nov's fix the Intraday segment was scored twice a day, inside
    the 09:20 and 14:30 rotations, and both times its 5-minute bars had
    expired before scoring. This pass gives the segment its own clock.

    It NEVER waits and never competes:
      * outside 09:15-15:30 IST, before the day's first 5-minute bar has
        closed (09:20), or past the last-buy time (14:45) -> nothing;
      * while a 09:20 / 14:30 rotation runs (it has its own Intraday pass),
        or any other book work holds the mode lock -> this tick is skipped,
        the next one is five minutes away;
      * while the book cannot be saved -> skipped (no buy could be kept, and
        a pass would only add records to a full database).
    It runs `engine.scan(side_pass=True)`: Intraday entries only; the Scan
    page, Ocean, rotation selling and every other segment are untouched.
    Exits keep their own clocks (30-minute pass, 15:25 square-off, the
    one-minute deadline recovery) — this pass adds no exit check."""
    from datetime import datetime as _dt
    from trading import intraday_recovery as ir
    from trading.calendars import is_market_open
    from trading.modes import ModeBusy, holding_mode_lock
    from . import state
    if not is_market_open():
        return "skipped: market closed"
    if not ir.first_bar_complete(_dt.utcnow()):
        return "skipped: no completed 5-minute bar yet"
    cfg = state.cfg()
    if not ir.auto_entry_allowed("intraday", _dt.utcnow(), cfg):
        return "skipped: past the last intraday buy time"
    if _ROTATION_LOCK.locked():
        return "skipped: a category rotation is running"
    if _degraded_halt("intraday 5-min"):
        return "skipped: new buys are paused"
    from .split_from_upstox import first_of_day
    first_of_day("intraday-5m")                     # row S7 part 2: this pass marks the holdings too; before the lock
    try:
        with holding_mode_lock(timeout=0):
            eng = state.engine()
            original_mode = getattr(cfg, "mode", "swing")
            try:
                if original_mode != "intraday":
                    cfg.mode = "intraday"
                    cfg.apply_mode_preset()
                res = eng.scan(side_pass=True)
                from . import new_strategy
                new_strategy.capture(eng)       # rows A20 / A21; never raises
            finally:
                if cfg.mode != original_mode:
                    cfg.mode = original_mode
                    cfg.apply_mode_preset()
    except ModeBusy:
        return "skipped: other book work is running"
    except Exception as e:
        log.exception("Intraday 5-minute pass failed: %s", e)
        return f"failed: {type(e).__name__}"
    if res.opened:
        _push_phone_alerts("intraday 5-min")
    return (f"scored {len(res.ranked)}, cleared {len(res.picks)}, "
            f"opened {len(res.opened)}")


def _intraday_recovery_pass(on_startup: bool = False) -> None:
    """Short retry; never wait behind a long rotation or fetch full history."""
    from trading.calendars import is_market_open
    if not on_startup and not is_market_open():
        return
    from trading.modes import ModeBusy
    from . import state
    try:
        closed = state.engine().square_off_intraday()
        if closed:
            log.info("Intraday deadline recovery closed %s", ", ".join(closed))
    except ModeBusy:
        log.info("Intraday recovery deferred: scan holds lock; saved deadlines remain due")
    except Exception:
        log.exception("Intraday recovery failed; saved deadlines remain due")


def _square_off_pass() -> None:
    """At 15:25 IST: force-close all INTRADAY-mode positions.

    BUG FIX: previously gated on cfg.mode == "intraday" (the app's GLOBAL
    mode) and delegated to refresh(), which honours disable_exits — so
    intraday picks opened by the 09:20 rotation survived overnight while
    the app ran in momentum mode. Now closes by position tag, always.
    """
    from trading.calendars import is_trading_day
    if not is_trading_day():
        return
    from . import state
    from trading.modes import ModeBusy
    try:
        closed = state.engine().square_off_intraday()
        if closed:
            log.info("[15:25] Square-off closed %d intraday positions: %s",
                     len(closed), ", ".join(closed))
        else:
            pending = sum(getattr(p, "mode", "") == "intraday"
                          for p in state.portfolio().positions.values())
            log.info("[15:25] Square-off: %d intraday positions remain pending", pending)
    except ModeBusy:
        # Row S13 review (9 Dec): another pass (the 15:20 exit check, a late
        # rotation) holds the book; that pass squares off due intraday holdings
        # itself, and the minute job retries.
        log.info("[15:25] Square-off deferred: another pass holds the book and squares off itself")
    except Exception as e:
        log.exception("Square-off pass failed: %s", e)
    # Day validity for owner limit orders ends here, like a real broker.
    try:
        from trading.orders import expire_day_orders
        n = expire_day_orders(state.portfolio())
        if n:
            log.info("[15:25] Expired %d unfilled owner limit orders", n)
    except Exception as e:
        log.exception("Order expiry failed: %s", e)
    _push_phone_alerts("15:25")


# Daily mode rotation. Intraday runs first (entered + squared-off same day),
# then short, swing, positional fire scans in sequence to fill the book.
# P1/F1 fix: the primary momentum strategy was MISSING from the morning
# rotation (book filled only via 14:30 top-up). Momentum now fills first.
# OWNER ORDER 2026-08-30 ("make sure category — Intraday, short, swing &
# positional & N200 momentum execute the trades"): all FIVE categories are
# back in the daily rotation. This supersedes their 2026-07-27 decision
# ("u can remove intraday but but in 3 sections") which had dropped intraday.
#
# Intraday's own preset (±2.5/1.5, 1-day max hold) is unchanged, and the
# 15:25 square-off job still closes every intraday-tagged position the same
# day. Unquoted or missed deadlines remain pending and retry in-session.
# Momentum stays FIRST so the primary strategy gets first call on the cash.
_DAILY_MODE_ORDER = ["nifty200_momentum", "intraday", "short", "swing",
                     "positional"]

def _deployment_topup_scan(lock_wait=None, where: str = "14:30") -> None:
    """14:30 IST: a second pass of ALL FIVE categories (owner order
    2026-10-04, "14:30 scan as well").

    Row S31 (owner 2026-12-21, "Until 15:00"): the slot stamps
    `afternoon_owed` before anything can stop it and keeps its own progress
    record (rotation_report["afternoon"]); a 14:30 rotation lost to a restart,
    a sleep or a busy lock is resumed by the 5-minute tick before 15:00 IST
    (`_afternoon_catchup_tick`), which calls this with a bounded lock wait.

    Before this it scanned ONE category — whatever `cfg.mode` held after the
    09:20 rotation restored it, normally momentum — and skipped entirely
    once 60% of the STARTING capital was deployed, so intraday, short, swing
    and positional got exactly one chance a day. Now it runs the same
    rotation as 09:20 (`_run_category_rotation`), and the old 60% skip is
    gone: since the same day's order each category spends only its own cash
    share (trading/category_budget.py), so `risk.can_open` already stops a
    category that has spent its share, and a book-wide 60% line would only
    stop the categories that still have room."""
    from trading.calendars import is_trading_day
    if not is_trading_day():
        return
    from . import state
    if where == "14:30":
        try:
            from .clock import ist_today_iso as _today
            p = state.portfolio()
            report = getattr(p, "rotation_report", None)
            if not isinstance(report, dict):
                report = {}
                p.rotation_report = report
            report["afternoon_owed"] = {"date": _today(), "slot": "14:30"}
        except Exception:
            log.exception("[14:30] could not stamp the afternoon rotation as owed")
    if _degraded_halt(where):
        return
    if not _ROTATION_LOCK.acquire(blocking=False):
        log.warning("[%s] a category rotation is still running — skipped", where)
        _check_pending_orders("top-up-skip")
        return "stood_down"
    try:
        from .clock import ist_today_iso
        from .rotation_progress import complete
        if complete((getattr(state.portfolio(), "rotation_report", None) or {}).get("afternoon"),
                    _DAILY_MODE_ORDER, ist_today_iso()):
            return
        # Owner order 2026-10-21 (BLSE): a process woken after the morning
        # (free plan) meets the ex-date here first — absorb the split and
        # replace the history before the rotation's exit pass reads either.
        apply_corporate_actions_job(where)
        if where != "14:30":
            from .clock import ist_now as _ist_now
            _n = _ist_now()
            if (_n.hour, _n.minute) >= AFTERNOON_CUTOFF:
                # Row S31 (review 1): the corporate-action step can take
                # minutes after a restart; a catch-up never STARTS its scans
                # at or after 15:00 (the next tick journals the skip).
                log.info("[%s] past 15:00 IST before the scans began — not started", where)
                return
        summary = _run_category_rotation(state.engine(), state.cfg(), "14:30",
                                         lock_wait=lock_wait)
        if any("standing down" in str(x) for x in summary or []):
            # Row S31 (review 1 critic): the mode lock stayed busy (the
            # 5-minute Intraday pass at 14:35/14:40) - nothing ran; the
            # catch-up gives this try back so the next check retries.
            return "stood_down"
        if (state.portfolio().rotation_report.get("active") or {}).get("status") == "save_failed":
            return
        log.info("[%s] Top-up rotation complete: %s", where, " · ".join(summary))
    finally:
        _ROTATION_LOCK.release()
    _push_phone_alerts(where)
    _check_pending_orders("top-up")


def _check_pending_orders(where: str) -> None:
    """Owner limit orders: fill the touched ones wherever the engine
    already looks at live prices. Never lets an order error break a scan."""
    from . import state
    try:
        from trading.orders import process_open_orders
        acted = process_open_orders(state.engine())
        if acted:
            # Row S13: an order past its 15:25 day validity is expired here too,
            # so the list is "filled or expired", not "filled".
            log.info("[orders:%s] filled or expired: %s", where, ", ".join(acted))
    except Exception as e:
        log.exception("Pending-order pass failed (%s): %s", where, e)


def _push_phone_alerts(where: str) -> None:
    """Batch any new push-worthy journal events to the owner's phone.

    Called after every pass that can buy, sell or fail. Must never break
    the pass itself — push_ntfy.send already swallows transport errors,
    this guards everything else."""
    try:
        from . import push_ntfy
        n = push_ntfy.push_journal_events()
        if n:
            log.info("[%s] pushed %d event(s) to phone", where, n)
    except Exception as e:
        log.warning("[%s] phone-alert push failed: %s", where, e)


#: Item 19 (2026-10-21): the register precompute and the valuation
#: precompute never run at the same time. On the live box the register
#: precompute peaks ~350 MiB between 16:45 and 16:55; the valuation job
#: starts at 16:50 and waits for it instead of stacking on top.
_PRECOMPUTE_LOCK = threading.Lock()
#: The register precompute waits at most this long for the lock, then runs
#: anyway (the old behaviour) — a hung holder must never stall the weekly
#: block behind it.
REGISTER_WAIT_S = 900.0


def run_register_precompute(where: str = "manual") -> dict:
    """The register precompute (see _register_precompute_body), one at a
    time with the valuation precompute (item 19)."""
    got = _PRECOMPUTE_LOCK.acquire(timeout=REGISTER_WAIT_S)
    if not got:
        log.warning("[register:%s] the shared precompute lock was held for "
                    "%.0f s — running anyway", where, REGISTER_WAIT_S)
    try:
        return _register_precompute_body(where)
    finally:
        if got:
            _PRECOMPUTE_LOCK.release()


def _register_precompute_body(where: str = "manual") -> dict:
    """Node 10 (owner order 2026-08-24: "continue with node 10"): the
    register's MARKET view precomputed nightly over the FULL stored panel.

    THE F5 FLAW THIS LIFTS: /register computed its market-level items (PX
    panic signatures, breadth, dispersion, tails) at page-render time over
    a 50-member, 320-bar sample — the 512MB RAM guard — so every panic
    number was panel-relative to whichever 50 names loaded first, and the
    page paid the compute cost on every open.

    The precompute reads ONLY closes, via the same streamed Mongo $slice
    tail query the F3 breadth fix uses — the full ~2,700-name store costs a
    few MB, not the OOM the cap guarded against. The result is stored on
    `portfolio.register_market` (JSON+Mongo both ways); the page reads it
    while fresh and falls back to the old capped live compute otherwise —
    degrade-to-before, never to something new.

    Thin store (< min names — sandbox, Mongo down, young store) journals
    REGISTER_PRECOMPUTE_SKIPPED and stores nothing: a 60-name "full panel"
    wearing the wide label is the exact lie F5's disclosure existed to
    prevent.
    """
    from datetime import datetime as _dt

    from . import db, state
    p = state.portfolio()

    def _journal(action, why):
        try:
            p.decision_journal.append(
                {"ts": _dt.utcnow().isoformat(), "action": action, "why": why})
            p.save()
        except Exception:
            pass

    MIN_NAMES = 150       # below this the capped live view is just as honest
    try:
        import pandas as pd

        import trading.register_v4 as rv
        from trading.universes import fund_unit_tickers, get_nifty_200_universe
        # 2026-10-16: fund units (ETFs / liquid funds) are not company
        # shares; they leave the market panel as they left breadth.
        funds = fund_unit_tickers()
        panel: dict = {}
        newest = ""
        for doc in db.history_tails(340):
            candles = doc.get("candles") or []
            t = doc.get("ticker") or ""
            if not t or len(candles) < 60 or t in funds:
                continue
            try:
                # ALL FIVE columns — register_v4's normalizer (the 2026-08-09
                # lowercase-fixture lesson) rejects close-only frames, and a
                # rejected member silently drops out of the panel. My first
                # cut here built Close-only and every PX item read NA with
                # 2,700 names loaded; the $slice docs carry o/h/l/c/v anyway.
                idx = pd.to_datetime([c[0] for c in candles])
                panel[t] = pd.DataFrame({
                    "Open": [float(c[1]) for c in candles],
                    "High": [float(c[2]) for c in candles],
                    "Low": [float(c[3]) for c in candles],
                    "Close": [float(c[4]) for c in candles],
                    "Volume": [float(c[5]) for c in candles],
                }, index=idx)
            except (TypeError, ValueError, IndexError):
                continue
            end = str(doc.get("end") or "")
            if end > newest:
                newest = end
        if len(panel) < MIN_NAMES:
            log.info("[register:%s] store too thin (%d names) — page keeps "
                     "its capped live view", where, len(panel))
            return {}
        _, sector_map = get_nifty_200_universe()
        inputs = rv.load_market_inputs()
        mv = rv.market_view(panel, index_close=inputs.get("index"),
                            vix_close=inputs.get("vix"),
                            bond_yield=inputs.get("bond"),
                            flows=inputs.get("flows"),
                            pwoi=inputs.get("pwoi"),
                            sectors=sector_map,
                            damage_store=p.damage_store)
        rows = {rid: {"state": r.state,
                      "value": None if r.value is None else float(r.value),
                      "note": r.note}
                for rid, r in mv.items()}
        p.register_market = {"asof": newest,
                             "ts": _dt.utcnow().isoformat(),
                             "sample": len(panel), "rows": rows}
        p.save()
        _journal("REGISTER_PRECOMPUTE",
                 f"Register market view precomputed over the FULL store: "
                 f"{len(panel)} names, closes to {newest}, "
                 f"{len(rows)} items. /register now reads this instead of "
                 "the 50-name render-time sample.")
        log.info("[register:%s] %d names, %d items, closes to %s", where,
                 len(panel), len(rows), newest)
        return p.register_market
    except Exception as e:
        log.exception("register precompute failed: %s", e)
        try:
            _journal("REGISTER_PRECOMPUTE_FAILED",
                     f"Register precompute crashed: {e} — the page keeps "
                     "its capped live view.")
        except Exception:
            pass
        return {}


VALUATION_PRECOMPUTE_MAX = 120
VALUATION_PRECOMPUTE_BUDGET_S_DEFAULT = 120.0
VALUATION_PRECOMPUTE_CHUNK = 25        # names per price query (the Den's row cap)
VALUATION_CATCHUP_AFTER_IST = (15, 45)  # the boot catch-up never runs before this
#: How long the 16:50 job / the catch-up wait for a running register
#: precompute (it ran ~10 min on the live box). The owner's button never waits.
VALUATION_WAIT_FOR_REGISTER_S = 1200.0
#: How long it waits for a Den §12 open that is computing rows (its own
#: budget is 20 s).
VALUATION_WAIT_FOR_DEN_S = 30.0
_VALUATION_LOCK = threading.Lock()


def valuation_precompute_budget_s() -> float:
    """Seconds the valuation precompute may spend (env
    SB_VALUATION_PRECOMPUTE_BUDGET_S; <= 0 = no budget)."""
    try:
        return float(os.environ.get("SB_VALUATION_PRECOMPUTE_BUDGET_S",
                                    VALUATION_PRECOMPUTE_BUDGET_S_DEFAULT))
    except ValueError:
        return VALUATION_PRECOMPUTE_BUDGET_S_DEFAULT


def _valuation_busy() -> tuple[str, str]:
    """(kind, why) the precompute must not run now; ("", "") = free."""
    if _ROTATION_LOCK.locked():
        return "busy", "a scan rotation is running"
    from . import valuation_chain_view as cv
    ceiling = cv.rss_ceiling_mb()
    if ceiling > 0:
        try:
            from .memory_relief import rss_mb
            r = rss_mb()
        except Exception:                               # noqa: BLE001
            r = None
        if r is not None and r >= ceiling:
            return "memory", (f"the app is using {r:.0f} MiB (the valuation "
                              f"precompute runs below {ceiling:.0f})")
    return "", ""


def run_valuation_precompute(where: str = "manual") -> dict:
    """ITEM 19 (owner order 2026-10-21, "Wire A3" + "Exit as tested"): the
    valuation RECORDS the engine's exit target reads (trading/
    valuation_exit.py), one per name in scope — held names, the momentum
    shortlist by score, the last scan picks, the Den §11 targets (capped
    VALUATION_PRECOMPUTE_MAX, held first).

    Each record is the Den §12 chain row (valuation_chain_view.row_for, the
    stored peer base, closes in one query per chunk, DEFAULT assumptions —
    the tested rule) reduced to the RECORD shape, plus beta on the Sensex
    (252 sessions) and the sector index. A time budget stops new names
    (they keep their previous record, or none); nothing runs while a scan
    rotation holds the lock or the process is above the Den's memory
    ceiling (checked again before every chunk of names) — journaled
    VALUATION_PRECOMPUTE_SKIPPED with the reason. It waits for a running
    register precompute (the owner's button does not wait) and for a Den
    §12 open that is computing, so the evening jobs never stack in memory.

    Stored in settings doc "valuation_records" + the in-process copy."""
    from datetime import datetime as _dt

    from . import state
    from . import valuation_chain_view as cv

    p = state.portfolio()
    cfg = state.cfg()

    def _journal(action: str, fields: dict) -> None:
        try:
            p.decision_journal.append({"ts": _dt.utcnow().isoformat(),
                                       "action": action, **fields})
            p.save()
        except Exception:                               # noqa: BLE001
            pass

    def _skip(kind: str, why: str) -> dict:
        _journal("VALUATION_PRECOMPUTE_SKIPPED", {
            "where": where, "reason": kind,
            "why": f"Valuation records not rebuilt: {why}. The engine keeps "
                   "reading the records it has (k x ATR where none qualifies)."})
        return {"status": "skipped", "reason": kind, "why": why}

    kind, why = _valuation_busy()
    if kind:
        return _skip(kind, why)
    if not _VALUATION_LOCK.acquire(blocking=False):
        return {"status": "skipped", "reason": "running",
                "why": "a valuation precompute is already running"}
    held: list = []
    try:
        # never at the same time as the register precompute (16:45) or a
        # Den §12 open that is computing — the three would stack in memory
        wait = 0.0 if where == "owner-button" else VALUATION_WAIT_FOR_REGISTER_S
        got = (_PRECOMPUTE_LOCK.acquire(timeout=wait) if wait > 0
               else _PRECOMPUTE_LOCK.acquire(blocking=False))
        if not got:
            return _skip("register", "the register precompute is still running")
        held.append(_PRECOMPUTE_LOCK)
        if not cv._SECTION_LOCK.acquire(timeout=VALUATION_WAIT_FOR_DEN_S):
            return _skip("den", "a Den §12 open is computing valuation rows")
        held.append(cv._SECTION_LOCK)
        kind, why = _valuation_busy()          # again, after any wait
        if kind:
            return _skip(kind, why)
        return _valuation_precompute_body(where, p, cfg, _journal)
    finally:
        for lock in reversed(held):
            lock.release()
        _VALUATION_LOCK.release()
        try:
            from .memory_relief import release
            release("valuation precompute")
        except Exception:                               # noqa: BLE001
            pass


def _valuation_precompute_body(where: str, p, cfg, _journal) -> dict:
    """The records loop (run_valuation_precompute holds the locks)."""
    import time as _time
    from datetime import datetime as _dt

    from . import valuation_chain_view as cv
    from . import valuation_exit_feed as feed

    t0 = _time.monotonic()
    try:
        names, cut = feed.precompute_scope(p, VALUATION_PRECOMPUTE_MAX)
        prev_rows = dict(feed.current_doc().get("rows") or {})
        budget = valuation_precompute_budget_s()
        ctx = cv._Render(budget, t0)
        prev_ctx = getattr(cv._RENDER, "ctx", None)
        cv._RENDER.ctx = ctx
        rows: dict = {}
        kept: list = []
        failed: list = []
        stopped = ""

        def _keep(t: str) -> None:
            if t in prev_rows:
                rows[t] = prev_rows[t]
            kept.append(t)
        try:
            sensex = cv._index_series("sensex_close")
            cv._warm_owners(names, at_once=True)        # NEW-44: every stock's newest ownership in one read, a minute-old fault or not
            for i in range(0, len(names), VALUATION_PRECOMPUTE_CHUNK):
                chunk = names[i:i + VALUATION_PRECOMPUTE_CHUNK]
                if not stopped and not ctx.budget_spent():
                    # a rotation that starts, or memory that climbs, while
                    # this runs stops it at the next chunk
                    kind, why = _valuation_busy()
                    if kind:
                        stopped = why
                pre = {} if (stopped or ctx.budget_spent()) else cv._prefetch_closes(chunk)
                for t in chunk:
                    if not stopped and ctx.budget_spent():
                        stopped = f"the {budget:g} s budget"
                    if stopped:
                        _keep(t)
                        continue
                    if t in pre:
                        closes, src = pre[t], "store"
                    else:
                        closes, src = cv._zip_close_series(t), "repo copy"
                    try:
                        rec = cv.row_for(t, cfg, p, closes=closes, price_source=src,
                                         tested_rule=True)
                    except cv._BudgetSpent:
                        stopped = stopped or f"the {budget:g} s budget"
                        _keep(t)
                        continue
                    except Exception as e:              # noqa: BLE001
                        log.warning("valuation precompute: %s failed: %s", t, e)
                        failed.append(t)
                        continue
                    rows[t] = feed.record_from_row(t, rec, closes, sensex, cfg, where)
                pre = None
                try:
                    from .memory_relief import release
                    release("valuation precompute")
                except Exception:                       # noqa: BLE001
                    pass
        finally:
            cv._RENDER.ctx = prev_ctx
        judged = sorted(t for t, r in rows.items()
                        if r.get("verdict") in ("attractive", "watch")
                        and r.get("range_status") == "OK")
        asofs = [r.get("asof") for r in rows.values() if r.get("asof")]
        elapsed = round(_time.monotonic() - t0, 1)
        doc = {"rows": rows, "built": _dt.utcnow().isoformat(),
               "asof": max(asofs) if asofs else "", "n": len(rows),
               "n_judged": len(judged), "where": where, "elapsed_s": elapsed,
               "stopped": stopped,
               "skipped": {"budget": len(kept), "failed": len(failed),
                           "cap": len(cut)}}
        stored = feed.store(doc)
        _journal("VALUATION_PRECOMPUTE", {
            "where": where, "n": len(rows), "n_judged": len(judged),
            "skipped": doc["skipped"], "elapsed_s": elapsed,
            "stopped": stopped or None, "stored": stored,
            "why": (f"Valuation records rebuilt for {len(rows)} name(s) "
                    f"({len(judged)} judged: {', '.join(judged[:12])}"
                    f"{' …' if len(judged) > 12 else ''}) in {elapsed} s"
                    + (f"; STOPPED on {stopped}, {len(kept)} name(s) kept their "
                       "previous record (or none)" if stopped else "")
                    + (f"; {len(failed)} failed" if failed else "")
                    + (f"; {len(cut)} past the {VALUATION_PRECOMPUTE_MAX}-name cap"
                       if cut else "")
                    + ("" if stored else "; NOT saved to the database (write "
                       "refused or no database) — this process keeps them in "
                       "memory until it restarts") + ".")})
        log.info("[valuation:%s] %d records, %d judged, %.1fs", where,
                 len(rows), len(judged), elapsed)
        return {"status": "ok", **doc}
    except Exception as e:                              # noqa: BLE001
        log.exception("valuation precompute failed: %s", e)
        _journal("VALUATION_PRECOMPUTE_FAILED", {
            "where": where,
            "why": f"Valuation precompute crashed: {e} — the previous records stand."})
        return {"status": "failed", "why": str(e)}


def _valuation_precompute_job() -> None:
    """16:50 IST mon-fri: the records on a trading day."""
    from trading.calendars import is_trading_day
    if not is_trading_day():
        return
    run_valuation_precompute("16:50")


# Row S6 one-time start-up step (see restated_reason_relabel).
RESTATED_RELABEL_MARKER = "restated_reason_2026_12_15"
# the live trades the step relabelled, kept beside the marker: a book an older
# build saves over after a failed deploy is checked against it at every
# start-up (review of 15 Dec, critic C1)
RESTATED_RELABEL_LIVE = "restated_reason_2026_12_15_live"
RESTATED_RELABEL_DELAY_S = 240        # after the boot catch-up (120 s) has begun
RESTATED_RELABEL_RETRY_S = 900        # could not finish: try again in 15 minutes
RESTATED_RELABEL_TRIES = 8            # ... up to 2 hours; then at the next start-up


def _journal_spill_lines(p) -> list:
    """The journal lines waiting in the local overflow file (an archive write
    that was refused), read-only. Raises when the file cannot be read."""
    import json as _json
    import os as _os
    from . import state
    path = state._overflow_path(p)
    if not _os.path.exists(path):
        return []
    out = []
    with open(path) as fh:
        for line in fh:
            if line.strip():
                out.append(_json.loads(line))
    return out


def _retry_restated_relabel(attempt: int) -> bool:
    if attempt >= RESTATED_RELABEL_TRIES or _SCHED is None:
        return False
    from datetime import timedelta as _td
    from pytz import timezone
    _SCHED.add_job(restated_reason_relabel, "date", kwargs={"attempt": attempt + 1},
                   run_date=startup_catchup_run_date(
                       timezone("Asia/Kolkata"), _td(seconds=RESTATED_RELABEL_RETRY_S)),
                   id="restated_reason_relabel", replace_existing=True)
    return True


def restated_reason_relabel(attempt: int = 1) -> dict:
    """Row S6 (owner "OK", 14 Dec 2026): every closed trade the owner's audit
    tap restated for a split/bonus before S6 reads CORPORATE_ACTION_RESTATED,
    its booked reason kept (web/trade_audit.relabel_restated_trades). ONE
    TIME: the marker is stored only when the book in memory is the durable
    one, the in-memory journal, the overflow file and the WHOLE archived
    journal were read, every relabel landed and the book save (if the book
    changed) was confirmed. Otherwise it tries again in 15 minutes (8 tries)
    and at the next start-up. The journal is read in the order RAM, overflow
    file, archive, so a line a save moves out of RAM meanwhile is still in
    the first copy. No price, quantity, P&L or cash moves."""
    from datetime import datetime as _dt

    from trading.engine import _CA_LOCK
    from trading.modes import MODE_LOCK_WAIT_S, ModeBusy, holding_mode_lock

    from . import db, state, trade_audit

    def again(status: str, **extra) -> dict:
        retried = _retry_restated_relabel(attempt)
        log.warning("row S6 relabel not finished (%s, try %d)%s", status, attempt,
                    " - tried again in 15 minutes" if retried else " - tried again at the next start-up")
        return {"status": status, "attempt": attempt, "retry": retried, **extra}

    if not db.is_connected():
        return again("no_database")
    try:
        marks = db.load_settings_strict(doc_id="migrations")
    except Exception:                                   # noqa: BLE001
        return again("record_unread")
    if marks.get(RESTATED_RELABEL_MARKER):
        return _recheck_restated_relabel(list(marks.get(RESTATED_RELABEL_LIVE) or []), again)
    p = state.portfolio()
    if not getattr(p, "_durable_book_loaded", False) or db.recovered_pending():
        # a fallback book holds none of the live trades: every line would read
        # "not found" and the marker would be stored for nothing
        return again("book_not_durable")
    ram = list(p.decision_journal or [])
    try:
        spill = _journal_spill_lines(p)
        archived = db.find_journal_archive_lines(
            ("TRADE_PRICE_CORRECTED", trade_audit.RELABEL_ACTION))
    except Exception as exc:                            # noqa: BLE001
        return again("journal_unread", error=type(exc).__name__)
    try:
        with trade_audit.APPLY_LOCK:
            with holding_mode_lock(timeout=MODE_LOCK_WAIT_S), _CA_LOCK:
                out = trade_audit.relabel_restated_trades(
                    p, ram + spill + list(archived), db.relabel_archived_trade,
                    now=_dt.utcnow())
                # always a confirmed save before the marker: a retry after a
                # refused save finds its own unsaved relabels as "already"
                saved = bool(p.save())
    except ModeBusy:
        return again("busy")
    if out["failed"] or not saved:
        return again("incomplete", **out)
    db.save_settings({RESTATED_RELABEL_MARKER: True, RESTATED_RELABEL_LIVE: out["live"]},
                     doc_id="migrations")
    log.info("row S6 relabel: %d relabelled, %d already, %d not found (of %d lines)",
             len(out["relabelled"]), len(out["already"]), len(out["missing"]), out["lines"])
    return {"status": "done", **out}


# Row S53 one-time step (see stop_reset_job).
STOP_RESET_DELAY_S = 900              # 15 minutes after start-up, off the start-up path
STOP_RESET_RETRY_S = 900              # could not run: again in 15 minutes
STOP_RESET_TRIES = 8                  # ... up to 2 hours; then the 16:05 slot or the next start-up


def _retry_stop_reset(attempt: int) -> bool:
    if attempt >= STOP_RESET_TRIES or _SCHED is None:
        return False
    from datetime import timedelta as _td
    from pytz import timezone
    _SCHED.add_job(stop_reset_job, "date", kwargs={"attempt": attempt + 1},
                   run_date=startup_catchup_run_date(
                       timezone("Asia/Kolkata"), _td(seconds=STOP_RESET_RETRY_S)),
                   id="stop_reset", replace_existing=True)
    return True


def stop_reset_job(attempt: int = 1) -> dict:
    """Row S53 (owner 22 Dec 2026: "Add a reset row"): ONE TIME, the stops the
    old danger code narrowed below the width accepted at the buy are moved
    back DOWN to the entry-width leash (rule: trading/stop_reset.py; apply:
    web/stop_reset_apply.py). Runs on the live book only (loaded from the
    database), never on a test book or a JSON-only run. The whole danger
    journal since the oldest tightened holding was bought is read STRICTLY
    (memory, overflow file, archive) off every lock; a read that fails means
    "not read" and the job tries again in 15 minutes (8 tries), at 16:05 IST
    on weekdays and at the next start-up. The changes and the "done"
    mark live on the book and are saved together. No stop is raised, so the
    step cannot cause a sale."""
    from datetime import datetime as _dt
    from datetime import timedelta as _td

    from trading import stop_reset as sr
    from trading.engine import _CA_LOCK
    from trading.modes import MODE_LOCK_WAIT_S, ModeBusy, holding_mode_lock

    from . import db, state, stop_reset_apply, trade_audit

    def again(status: str, **extra) -> dict:
        retried = _retry_stop_reset(attempt)
        log.warning("row S53 stop reset not run (%s, try %d)%s", status, attempt,
                    " - tried again in 15 minutes" if retried else " - tried again at 16:05 IST or the next start-up")
        return {"status": status, "attempt": attempt, "retry": retried, **extra}

    if not db.mongo_expected():
        return {"status": "no_database_configured"}
    p = state.portfolio()
    if (getattr(p, "owner_orders", None) or {}).get(sr.ORDER_ID):
        return {"status": "done_before"}
    if not db.is_connected():
        return again("no_database")
    if not getattr(p, "_durable_book_loaded", False) or db.recovered_pending():
        return again("book_not_durable")
    lines = []
    ram = list(p.decision_journal or [])
    bought = [sr.entered_at(pos) for pos in list(p.positions.values()) if sr.is_candidate(pos)]
    if bought:
        # the day before the oldest buy, as bare text: every time stamp on a
        # journal line starts with its UTC date; the rule cuts exactly
        since = "" if any(t is None for t in bought) else (min(bought) - _td(days=1)).date().isoformat()
        try:
            spill = _journal_spill_lines(p)
            archived = db.find_journal_archive_lines(sr.ACTIONS, since=since)
        except Exception as exc:                            # noqa: BLE001
            return again("journal_unread", error=type(exc).__name__)
        lines = list(archived) + spill + ram
    try:
        with trade_audit.APPLY_LOCK:
            with holding_mode_lock(timeout=MODE_LOCK_WAIT_S), _CA_LOCK:
                if (getattr(p, "owner_orders", None) or {}).get(sr.ORDER_ID):
                    return {"status": "done_before"}
                # Lines written since the first read (a tighten during it) are
                # read again from memory; the rule drops the copies. Review 1:
                # that is only complete while the newest line of the FIRST read
                # is still in memory - a save that moved it out may have moved
                # a newer danger line out with it, into an archive read before
                # the line existed. Then nothing is judged: tried again.
                now_ram = list(p.decision_journal or [])
                if ram and not any(row is ram[-1] for row in now_ram):
                    moved = True
                else:
                    moved = False
                    out = stop_reset_apply.apply(p, lines + now_ram, _dt.utcnow())
                    saved = bool(p.save())
    except ModeBusy:
        return again("busy")
    if moved:
        return again("journal_moved")
    log.info("row S53 stop reset: %d reset, %d listed, %d unchanged%s", len(out["reset"]),
             len(out["listed"]), out["unaffected"], "" if saved else " (book save not confirmed yet)")
    return {"status": "done" if saved else "done_save_pending", **out}


def _recheck_restated_relabel(live: list, again) -> dict:
    """Every later start-up, cheap (no archive read; the book is locked only
    when something needs it):
    - a live trade the step relabelled that reads its booked reason again, or
      lost the booked reason (a book saved over by an older build after a
      failed deploy), is relabelled again / gets it back;
    - a restatement an older build journaled meanwhile (in memory or the
      overflow file, without reason_after) is relabelled like the first run.
    Newly relabelled live trades join the record kept beside the marker."""
    from datetime import datetime as _dt

    from trading.engine import _CA_LOCK
    from trading.modes import MODE_LOCK_WAIT_S, ModeBusy, holding_mode_lock

    from . import db, state, trade_audit
    p = state.portfolio()
    if not getattr(p, "_durable_book_loaded", False) or db.recovered_pending():
        return again("book_not_durable")
    try:
        lines = list(p.decision_journal or []) + _journal_spill_lines(p)
    except Exception as exc:                            # noqa: BLE001
        return again("journal_unread", error=type(exc).__name__)
    pending = [e for e in trade_audit._restated_lines(lines)]
    if not trade_audit.needs_reapply(p, live) and not pending:
        return {"status": "done_before"}
    try:
        with trade_audit.APPLY_LOCK:
            with holding_mode_lock(timeout=MODE_LOCK_WAIT_S), _CA_LOCK:
                now = _dt.utcnow()
                done = trade_audit.reapply_relabels(p, live, now=now)
                out = trade_audit.relabel_restated_trades(p, lines, db.relabel_archived_trade, now=now)
                changed = bool(done or out["relabelled"] or out.get("journaled_late"))
                saved = bool(p.save()) if changed else True
    except ModeBusy:
        return again("busy")
    if not saved or out["failed"]:
        return again("reapply_unsaved" if not saved else "incomplete", reapplied=done, **out)
    known = {str(x.get("key")) for x in live if isinstance(x, dict)}
    grown = live + [x for x in out["live"] if x["key"] not in known and x.get("reason_before")]
    if len(grown) != len(live):
        db.save_settings({RESTATED_RELABEL_LIVE: grown}, doc_id="migrations")
    if changed:
        log.warning("row S6 relabel at start-up: %d re-applied, %d newly relabelled",
                    len(done), len(out["relabelled"]))
        return {"status": "reapplied", "reapplied": done, **out}
    return {"status": "done_before"}


def valuation_catchup_if_stale(where: str = "catchup", now_ist=None) -> bool:
    """After a boot: rebuild the valuation records when they are older than
    one trading day — only in the evening (>= 15:45 IST) or on a holiday,
    so the 09:20 and 14:30 chains never carry this load. The precompute's
    own guards (rotation lock, memory ceiling) still apply."""
    from trading.calendars import is_trading_day

    from . import valuation_exit_feed as feed
    if not daily_enabled() or os.environ.get("SB_DISABLE_CATCHUP") == "1":
        return False
    if now_ist is None:
        from datetime import datetime as _dt
        try:
            from pytz import timezone
            now_ist = _dt.now(timezone("Asia/Kolkata"))
        except Exception:                               # noqa: BLE001
            return False
    today = now_ist.date()
    if is_trading_day(today) and (now_ist.hour, now_ist.minute) < VALUATION_CATCHUP_AFTER_IST:
        return False
    if not feed.records_stale(feed.built_date(), today):
        return False
    return run_valuation_precompute(where).get("status") == "ok"


def run_option_chain_snapshot(where: str = "manual") -> dict:
    """Node 8 (owner order 2026-08-23: "continue with node 8"): one option-
    chain snapshot per trading day, through the owner's own Upstox token.

    Scope = the custom universe plus held names (the index rides along as
    ^NSEI). Feeds T12W_0102 (the LAST unwired trigger), W-022 true PCR and
    W-007 per-stock IV. HONESTLY TOKEN-DEPENDENT (audit F8): with no login
    there is no chain — journaled OPTION_CHAIN_SKIPPED, every consumer
    reads DATA_NEEDED. Runs from the 09:20 job and again on Upstox connect;
    the once-per-day guard makes the second arrival a no-op.
    """
    from datetime import date as _date, datetime as _dt

    from . import state
    p = state.portfolio()

    def _journal(action, why):
        try:
            p.decision_journal.append(
                {"ts": _dt.utcnow().isoformat(), "action": action, "why": why})
            p.save()
        except Exception:
            pass

    try:
        today = _date.today().isoformat()
        # Already snapped today — but only a UNIVERSE snapshot counts. The
        # owner's one-stock "read the chain now" button (2026-09-08) also
        # stamps today's date with scope "single"; that must not stop the
        # daily universe pass.
        if ((p.option_chain or {}).get("asof") == today
                and (p.option_chain or {}).get("scope", "universe") == "universe"):
            return p.option_chain
        eng = state.engine()
        broker = getattr(eng, "broker", None)
        if broker is None or not getattr(broker, "is_connected",
                                         lambda: False)():
            # once per day, not once per attempt — the 09:20 miss and the
            # catch-up miss are the same fact
            if (p.option_chain or {}).get("skip_noted") != today:
                p.option_chain = {**(p.option_chain or {}),
                                  "skip_noted": today}
                _journal("OPTION_CHAIN_SKIPPED",
                         "Option-chain snapshot skipped: the option "
                         "endpoints need the daily Upstox login (unlike "
                         "historical candles). T12W_0102 / W-022 / W-007 "
                         "read DATA_NEEDED today.")
            return {}
        from trading.brokers.upstox_instruments import to_instrument_keys
        from trading.options_chain import (HISTORY_KEEP, OPTION_CHAIN_MAX_TICKERS,
                                           OPTION_CHAIN_PACE_S, snapshot_universe)
        cfg = state.cfg()
        # SCOPE BOUNDED 2026-09-24 (owner: "upstox login issue as well / its
        # hitting 512+ / layoff unwanted"). This used to be custom_universe +
        # held = ~1,200 names since the liquidity rebuild, i.e. TWO
        # authenticated calls per name = ~2,400 in one burst, fired at the
        # moment of login beside the 5-mode scan and the FII pull. Upstox
        # allows 1,000 calls per 30 minutes: the back ~1,900 silently 429'd
        # while the box hammered for twenty minutes at its memory ceiling.
        #
        # The chain informs T12W_0102 on a held or watched name, and W-022 /
        # W-007 per stock on the register — none of that needs the whole
        # scanned universe. Scope = held + today's picks + the trigger/news
        # watchlist + the owner's hand-ordered list, capped, paced.
        from trading.universes import OWNER_UNIVERSE_2026_08_20 as _OWNER
        # Row D16: this was sorted(all of them)[:120], so a holding late in the
        # alphabet was never read. Holdings first, then today's picks, the
        # watch list and the owner's list; within each, a stock whose options
        # were read before leads. One found without options waits behind them all,
        # longest-waiting first, so only free places ask it again. Remembered by
        # stock, not by run (review): each run asks other stocks.
        before = p.option_chain or {}
        seen = set(before.get("history") or {})
        no_fo = {t: d for t, d in (before.get("no_fo") or dict.fromkeys(before.get("skipped_no_fo") or [], today)).items()
                 if t not in seen}
        groups = (sorted(p.positions), [pk.get("ticker") for pk in (p.last_scan_picks or []) if pk.get("ticker")],
                  sorted(_watchlist_names(p)), sorted(_OWNER))
        ordered = list(dict.fromkeys(t for g in groups for t in sorted(g, key=lambda t: t not in seen)))
        ordered.sort(key=lambda t: no_fo.get(t, ""))
        tickers, cut = ordered[:OPTION_CHAIN_MAX_TICKERS], ordered[OPTION_CHAIN_MAX_TICKERS:]
        cut_held = [t for t in cut if t in p.positions and t not in no_fo]
        keys = to_instrument_keys(tickers)
        snap = snapshot_universe(broker, tickers, keys.get,
                                 _date.today(), pace_s=OPTION_CHAIN_PACE_S)
        if not snap["rows"]:
            _journal("OPTION_CHAIN_FAILED",
                     f"Option-chain snapshot returned nothing "
                     f"({len(snap['failed'])} failed, "
                     f"{len(snap['skipped_no_fo'])} without options) — "
                     "consumers keep DATA_NEEDED.")
            return {}
        # bounded per-ticker history — the forward archive T12W_0102's
        # deterioration leg needs
        hist = dict((p.option_chain or {}).get("history") or {})
        for t, r in snap["rows"].items():
            rows = list(hist.get(t) or [])
            rows = [x for x in rows if x[0] != snap["asof"]]
            rows.append((snap["asof"], r.get("pcr_oi"), r.get("iv_skew")))
            hist[t] = rows[-HISTORY_KEEP:]
        # an empty answer for a stock whose options were read before is a failed
        # request, not a stock without options
        no_fo.update({t: today for t in snap["skipped_no_fo"] if t not in seen})
        p.option_chain = {"asof": snap["asof"], "ts": snap["ts"], "no_fo": no_fo,
                          "rows": snap["rows"], "history": hist,
                          "skipped_no_fo": snap["skipped_no_fo"],
                          "failed": snap["failed"], "scope": "universe"}
        p.save()
        _journal("OPTION_CHAIN_SNAPSHOT",
                 f"Option chain snapped for {len(snap['rows'])} name(s) "
                 f"incl. ^NSEI ({len(snap['skipped_no_fo'])} without "
                 f"options, {len(snap['failed'])} failed). Feeds "
                 "T12W_0102, W-022, W-007."
                 + (f" {len(cut)} name(s) past the {OPTION_CHAIN_MAX_TICKERS}-name limit were not asked"
                    + (f", holdings among them: {_topup_names(cut_held, set())}" if cut_held else "") + "." if cut else ""))
        log.info("[chain:%s] %d rows, %d no-F&O, %d failed", where,
                 len(snap["rows"]), len(snap["skipped_no_fo"]),
                 len(snap["failed"]))
        return p.option_chain
    except Exception as e:
        log.exception("option chain snapshot failed: %s", e)
        try:
            _journal("OPTION_CHAIN_FAILED",
                     f"Option-chain snapshot crashed: {e}")
        except Exception:
            pass
        return {}


def read_option_chain_now(ticker: str, where: str = "owner-button") -> dict:
    """Owner button (order 2026-09-08: "build 1"): read ONE stock's option
    chain right now through the stored Upstox login and keep it beside the
    daily snapshot. Display only — feeds the same three consumers
    (T12W_0102 / W-022 / W-007) the daily job feeds; nothing here touches
    an entry or an exit.

    Returns {"status": ok | needs_login | no_fo | failed, ...}. The reason a
    read cannot happen is returned, never hidden: the option endpoints need
    the daily token (unlike candles), and a stock without an options market
    has nothing to read.

    Storage rule: if today's snapshot already exists, the row is merged into
    it (scope kept). If the stored snapshot is older, a NEW today's dict with
    this one row replaces it and is stamped scope "single" — older rows are
    dropped rather than left wearing today's as-of (the stale-chain fault
    attach_chain exists to prevent), and the "single" scope tells the 09:20
    universe job it still has to run.
    """
    from datetime import date as _date, datetime as _dt

    from . import state
    p = state.portfolio()
    t = (ticker or "").strip().upper()
    if t and not t.endswith(".NS"):
        t += ".NS"

    def _journal(action, why):
        try:
            p.decision_journal.append(
                {"ts": _dt.utcnow().isoformat(), "action": action,
                 "ticker": t, "why": why})
            p.save()
        except Exception:
            pass

    eng = state.engine()
    broker = getattr(eng, "broker", None)
    if broker is None or not getattr(broker, "is_connected",
                                     lambda: False)():
        return {"status": "needs_login", "ticker": t}
    try:
        from trading.brokers.upstox_instruments import to_instrument_keys
        from trading.options_chain import HISTORY_KEEP, snapshot_universe
        today = _date.today()
        keys = to_instrument_keys([t])
        snap = snapshot_universe(broker, [t], keys.get, today,
                                 include_index=False)
    except Exception as e:
        log.exception("option chain read failed for %s: %s", t, e)
        _journal("OPTION_CHAIN_READ_FAILED",
                 f"Owner chain read for {t} crashed: {e}")
        return {"status": "failed", "ticker": t, "why": str(e)}
    if t in snap["skipped_no_fo"]:
        return {"status": "no_fo", "ticker": t}
    if t not in snap["rows"]:
        _journal("OPTION_CHAIN_READ_FAILED",
                 f"Owner chain read for {t}: Upstox answered but the chain "
                 "carried no usable open interest — DATA_NEEDED, not zero.")
        return {"status": "failed", "ticker": t}
    row = snap["rows"][t]
    asof = today.isoformat()
    cur = dict(p.option_chain or {})
    if cur.get("asof") == asof:
        rows = dict(cur.get("rows") or {})
        rows[t] = row
        cur.update({"rows": rows, "ts": snap["ts"]})
        cur["skipped_no_fo"] = [x for x in (cur.get("skipped_no_fo") or [])
                                if x != t]
        cur["failed"] = [x for x in (cur.get("failed") or []) if x != t]
    else:
        cur = {"asof": asof, "ts": snap["ts"], "rows": {t: row},
               "history": dict(cur.get("history") or {}),
               "no_fo": dict(cur.get("no_fo") or {}),
               "skipped_no_fo": [], "failed": [], "scope": "single"}
    hist = dict(cur.get("history") or {})
    kept = [x for x in (hist.get(t) or []) if x[0] != asof]
    kept.append((asof, row.get("pcr_oi"), row.get("iv_skew")))
    hist[t] = kept[-HISTORY_KEEP:]
    cur["history"] = hist
    p.option_chain = cur
    p.save()
    _journal("OPTION_CHAIN_READ",
             f"Owner read the option chain for {t} ({where}): PCR(OI) "
             f"{row.get('pcr_oi')}, IV skew {row.get('iv_skew')}, expiry "
             f"{row.get('expiry')}; {len(hist[t])} recording(s) held for "
             "the 15-day pattern. Display only.")
    return {"status": "ok", "ticker": t, "row": row, "days": len(hist[t])}


def run_market_fii_snapshot(where: str = "manual") -> bool:
    """Owner order 2026-08-24 ("with upstox key u can wire the FII data"):
    one daily pull of the Upstox Market Information FII + DII endpoints.

    FII derivatives (index/stock futures + options, segment-level — no
    feed anywhere serves daily PER-STOCK FII) extend the committed PWOI
    panel, so FII-04/05 on /register stop being frozen at the 2026-08-07
    Colab fetch. DII (NSE Cash) is the first LIVE DII source since the
    NSDL DII archive proved OTP-walled (F7) — rows merge onto fii_daily.

    AUTH: the daily login token, or UPSTOX_ANALYTICS_TOKEN in Render (the
    owner can generate one on the Upstox Developer Apps page — that keeps
    this feed alive even before the day's login). The FII shape was
    verified from the live stored payload on 2026-10-04 and the mappers
    fixed to it (time_stamp in ms; DII needs data_type=NSE_EQ|CASH). The
    raw payload is still archived either way, the mappers still refuse rows
    they can't prove, and a shape miss journals instead of guessing.
    """
    import os
    from . import db, state
    try:
        if not db.is_connected():
            return False                 # nowhere to store; weekly jobs journal Mongo-down
        today = _ist_today_iso()
        guard = db.load_settings(doc_id="data_refresh")
        fii_done = guard.get("market_fii_stored_day") == today
        dii_done = guard.get("market_dii_stored_day") == today
        if fii_done and dii_done:
            return True
        eng = state.engine()
        broker = getattr(eng, "broker", None)
        if broker is None or not getattr(broker, "is_connected",
                                         lambda: False)():
            from trading import data as tdata
            broker = tdata.history_broker()
        has_env = bool(os.environ.get("UPSTOX_ANALYTICS_TOKEN", "").strip())
        has_token = bool(broker is not None
                         and getattr(broker, "access_token", None))
        if broker is None or not (has_token or has_env):
            if guard.get("market_fii_skip_noted") != today:
                db.save_settings({"market_fii_skip_noted": today},
                                 doc_id="data_refresh")
                _refresh_journal(
                    "MARKET_FII_SKIPPED",
                    "Upstox FII/DII snapshot skipped: needs the daily "
                    "login token or UPSTOX_ANALYTICS_TOKEN in Render. "
                    "FII-04/05 read the committed panel today.")
            return False
        from trading import data_refresh as dr
        fii_raw = broker.get_market_fii(list(dr.FII_DATA_TYPES)) if not fii_done else None
        dii_raw = broker.get_market_dii() if not dii_done else None
        if fii_raw is None and dii_raw is None:
            _refresh_journal("MARKET_FII_FAILED",
                             "Upstox FII/DII snapshot: both endpoints "
                             "returned nothing — consumers keep the "
                             "committed panels.")
            return False
        if fii_raw is not None:
            db.save_market_info_raw("fii", today, fii_raw)
        if dii_raw is not None:
            db.save_market_info_raw("dii", today, dii_raw)
        pwoi_rows = dr.map_market_fii(fii_raw) if fii_raw else []
        dii_rows = dr.map_market_dii(dii_raw) if dii_raw else []
        n_p = db.save_pwoi_rows(pwoi_rows)
        n_d = db.update_dii_rows(dii_rows)
        # Mapping and persistence are separate from receiving a payload.
        # Retrying one failed leg must not suppress or repeat the other.
        marks = {}
        if pwoi_rows and n_p == len(pwoi_rows):
            fii_done = True
            marks["market_fii_stored_day"] = today
        if dii_rows and n_d == len(dii_rows):
            dii_done = True
            marks["market_dii_stored_day"] = today
        if fii_done and dii_done:
            marks["market_fii_day"] = today
        if marks:
            db.save_settings(marks, doc_id="data_refresh")
        parts = []
        if n_p:
            parts.append(f"{n_p} FII derivative day-row(s) -> FII-04/05")
        elif fii_raw is not None:
            parts.append("FII payload archived but UNMAPPED (shape "
                         "differs from the documented fields — raw kept, "
                         "mapper needs one look at it)")
        if n_d:
            parts.append(f"{n_d} DII cash day-row(s) (first live DII "
                         "since F7)")
        elif dii_raw is not None:
            parts.append("DII payload archived but UNMAPPED")
        _refresh_journal("MARKET_FII_SNAPSHOT",
                         "Upstox market FII/DII: " + "; ".join(parts) + ".")
        log.info("[market-fii:%s] pwoi=%d dii=%d", where, n_p, n_d)
        if not (fii_done and dii_done):
            _refresh_journal("MARKET_FII_FAILED", "FII/DII mapping or storage incomplete; unfinished legs will retry at the next trigger pass.")
        return fii_done and dii_done
    except Exception as e:
        log.exception("market FII/DII snapshot failed: %s", e)
        try:
            _refresh_journal("MARKET_FII_FAILED",
                             f"Upstox FII/DII snapshot crashed: {e}")
        except Exception:
            pass
        return False


def _session_by_index():
    """is_session(day): the stored index closes say which days traded, up to
    their newest; past that, and without them, the trading calendar does."""
    from trading.calendars import is_trading_day
    from . import db
    try:
        days = {str(r.get("date") or "")[:10] for r in db.load_index_rows()}
        days.discard("")
    except Exception:                                      # noqa: BLE001
        days = set()
    first, last = min(days, default="9"), max(days, default="")
    return lambda d: d.isoformat() in days if first <= d.isoformat() <= last else is_trading_day(d)


def _weekly_fii_refresh() -> None:
    """Node 3 (owner order 2026-08-23): weekly NSDL FPI tail into Mongo.

    Runs inside the Friday 16:30 job. Fetches the last two calendar months
    of daily FPI equity cash (report-date shift + cumulative-row guard
    handled in trading/signals/fii_nsdl.py), upserts them into the
    `fii_daily` collection keyed by date, and journals the outcome either
    way — a silent skip is forbidden. Failure changes nothing: get_flows
    keeps its other two sources and the staleness guard stays in charge.
    """
    from datetime import datetime as _dt

    from . import db, state
    p = state.portfolio()

    def _journal(action, why):
        try:
            p.decision_journal.append(
                {"ts": _dt.utcnow().isoformat(), "action": action, "why": why})
            p.save()
        except Exception:
            pass

    if not db.is_connected():
        _journal("DATA_REFRESH_FII_SKIPPED",
                 "Weekly FII refresh skipped: Mongo offline (nowhere to "
                 "store the rows).")
        return
    try:
        from trading.signals.fii_nsdl import missing_sessions, recent_rows
        rows = recent_rows(months=2)
        if not rows:
            _journal("DATA_REFRESH_FII_FAILED",
                     "Weekly FII refresh: NSDL archive returned nothing — "
                     "flows keep their committed-CSV + live-API sources.")
            return
        n = db.save_fii_rows(rows)
        gaps = missing_sessions(rows, _session_by_index())
        _journal("DATA_REFRESH_FII",
                 f"Weekly FII refresh: {n} NSDL rows stored "
                 f"({rows[0][0]} → {rows[-1][0]}, settlement basis, "
                 "trading-dated). The 5-day FII sum stays live."
                 + (f" No flow of their own for {', '.join(gaps[:8])}: NSDL published no report on a bank holiday "
                    "and counts such a day, when it does, with the session before it." if gaps else ""))
        log.info("[fri 16:30] FII refresh: %d rows to %s", n, rows[-1][0])
    except Exception as e:
        log.exception("weekly FII refresh failed: %s", e)
        _journal("DATA_REFRESH_FII_FAILED", f"Weekly FII refresh crashed: {e}")


def _refresh_journal(action: str, why: str) -> None:
    """Append-only journal line for the Node 3 refresh jobs."""
    from datetime import datetime as _dt

    from . import state
    try:
        p = state.portfolio()
        p.decision_journal.append(
            {"ts": _dt.utcnow().isoformat(), "action": action, "why": why})
        p.save()
    except Exception:
        pass


def _weekly_index_refresh() -> None:
    """Index-daily tail — DAILY since 2026-08-26 (owner fault report:
    "still on sensex and all, it show 7 august" — the weekly Friday slot
    meant the first run had never fired). Runs before the 09:20 scans,
    at boot catch-up, and in the Friday block; idempotent, quiet when
    already current.

    Fetches the four dashboard indices' candles PAST the newest date we
    hold (committed CSV or stored tail, whichever is later) via the public
    Upstox candle endpoint — tokenless, the F1 fact — and upserts them into
    the `index_daily` collection. Consumers (dashboard sparklines, register
    index/VIX inputs, the T12W_0095 index overlay in the danger layer)
    merge this tail onto the committed CSV; Mongo down or fetch dead =
    the committed file alone, exactly the pre-Node-3 world.
    """
    from . import db
    if not db.is_connected():
        _refresh_journal("DATA_REFRESH_INDEX_SKIPPED",
                         "Weekly index refresh skipped: Mongo offline "
                         "(nowhere to store the tail).")
        return
    try:
        from trading import data as tdata, data_refresh as dr
        last = dr.committed_index_last()
        stored = dr.stored_index_rows()
        if stored:
            last = max(last, str(stored[-1].get("date") or ""))
        if not last:
            _refresh_journal("DATA_REFRESH_INDEX_FAILED",
                             "Weekly index refresh: committed index CSV "
                             "unreadable — nothing to extend from.")
            return
        broker = tdata.history_broker()
        if broker is None:
            _refresh_journal("DATA_REFRESH_INDEX_SKIPPED",
                             "Weekly index refresh skipped: no Upstox "
                             "client object (API keys unset).")
            return
        rows = dr.fetch_index_tail(broker, last)
        if not rows:
            # daily since 2026-08-26 — an already-current day is the normal
            # case and must not write a journal line every morning
            log.info("index refresh: already current to %s", last)
            return
        n = db.save_index_rows(rows)
        _refresh_journal("DATA_REFRESH_INDEX",
                         f"Weekly index refresh: {n} day(s) stored "
                         f"({rows[0]['date']} → {rows[-1]['date']}). "
                         "Dashboard sparklines, register index/VIX and the "
                         "T12W_0095 overlay now read past the committed "
                         "CSV.")
        log.info("[fri 16:30] index refresh: %d rows to %s", n,
                 rows[-1]["date"])
    except Exception as e:
        log.exception("weekly index refresh failed: %s", e)
        _refresh_journal("DATA_REFRESH_INDEX_FAILED",
                         f"Weekly index refresh crashed: {e}")


def _evening_close_refresh() -> None:
    """Owner order 2026-12-01 ("system says 30 Nov … why this glitch is not
    going"): Upstox publishes each day's DAILY index and sector bar late in
    the evening — measured 1 Dec: still absent at 21:35 IST — so the 15:35
    refresh finds nothing and every chart read the day before until 09:20.
    This asks again every hour 16:40-23:40 IST on a trading day, for the index
    bars and the sector bars SEPARATELY, until today's are all stored. Official
    daily bars only, through the same refresh functions; nothing provisional
    is ever written.

    A partial index row (one index posted, another not yet) is completed by
    re-asking for today only and merging, never left as it is: the normal
    refresh only asks for dates AFTER the newest stored row, so a partial row
    would otherwise stay partial for good.

    The index store feeds the T12W_0095 danger overlay; it only gets today's
    official bar earlier, and the danger pass runs in session hours only.
    """
    from datetime import date as _date, timedelta as _td
    from trading.calendars import is_trading_day
    from .clock import ist_today_iso
    if not is_trading_day():
        return
    from . import db
    if not db.is_connected():
        return
    try:
        from trading import data as tdata, data_refresh as dr
        today = ist_today_iso()
        cols = [f"{prefix}_close" for prefix in dr.INDEX_FIELDS.values()]
        mine = [r for r in (dr.stored_index_rows() or [])[-5:]
                if str(r.get("date") or "")[:10] == today]
        if not mine:
            _weekly_index_refresh()
        elif any(mine[-1].get(c) in (None, "") for c in cols):
            broker = tdata.history_broker()
            before = (_date.fromisoformat(today) - _td(days=1)).isoformat()
            fresh = [r for r in dr.fetch_index_tail(broker, before)
                     if r.get("date") == today] if broker is not None else []
            if fresh:
                merged = {k: v for k, v in mine[-1].items() if k != "_id"}
                merged.update(fresh[0])
                db.save_index_rows([merged])
        have = {str(r.get("sector")) for r in (db.load_sector_rows(since_iso=today) or [])
                if str(r.get("date") or "")[:10] == today}
        if len(have) < len(dr.SECTOR_INDEX_KEYS):
            _sector_index_refresh()
    except Exception:
        log.exception("evening close refresh failed")


def _sector_identity_refresh() -> None:
    from .sector_context import refresh
    result = refresh()
    log.info('Sector identity refresh: %s', result)


def _sector_index_refresh() -> None:
    """Real NSE sector-index daily closes (owner order 2026-09-09 "fix it":
    Nifty IT fell 10% in six sessions and no screen in the app said so).

    Runs beside the index tail — before the 09:20 scans, at boot catch-up,
    in the 15:35 EOD pass, hourly 16:40-23:40 until today's bar lands
    (Upstox posts it late in the evening, 2026-12-01) and in the Friday
    block. Tokenless public candles; idempotent; quiet when already current.

    DISPLAY ONLY, deliberately. The calibration-VERIFIED danger tripwires
    T12W_0094/0095 keep their OWN equal-weight sector construction: their
    lift was measured on that definition, and swapping the input under a
    verified trigger would silently void its evidence.
    """
    from . import db
    if not db.is_connected():
        _refresh_journal("DATA_REFRESH_SECTOR_SKIPPED",
                         "Sector index refresh skipped: Mongo offline.")
        return
    try:
        from trading import data as tdata, data_refresh as dr
        stored = db.load_sector_rows()
        # each sector's own newest date (VALFIX batch 3): a sector the store
        # never held — the six added 2026-10-21 — is seeded, not skipped
        last_by = _sector_dates(stored, newest=True)
        last = max(last_by.values(), default="")
        broker = tdata.history_broker()
        if broker is None:
            _refresh_journal("DATA_REFRESH_SECTOR_SKIPPED",
                             "Sector index refresh skipped: no Upstox client "
                             "object (API keys unset).")
            return
        rows = dr.fetch_sector_tail(broker, last, last_by_sector=last_by)
        if not rows:
            log.info("sector refresh: already current to %s", last or "(empty)")
        else:
            n = db.save_sector_rows(rows)
            got = sorted({r["sector"] for r in rows})
            missing = [s for s in dr.SECTOR_INDEX_KEYS if s not in got]
            _refresh_journal(
                "DATA_REFRESH_SECTOR",
                f"Sector index refresh: {n} row(s) stored for {len(got)} of "
                f"{len(dr.SECTOR_INDEX_KEYS)} sectors, to {max(r['date'] for r in rows)}."
                + (f" No data for: {', '.join(missing)}." if missing else ""))
            log.info("sector refresh: %d rows, %d sectors", n, len(got))
        _fill_sector_holes(broker, [*stored, *rows])
    except Exception as e:
        log.exception("sector index refresh failed: %s", e)
        _refresh_journal("DATA_REFRESH_SECTOR_FAILED",
                         f"Sector index refresh crashed: {e}")
    # The valuation context stage (owner order 2026-10-12) reads the sector
    # index at the VALUATION DATE and regresses a β over 252 sessions; the
    # 30-day seed above cannot serve either. One-time, idempotent backfill.
    try:
        backfill_sector_history()
    except Exception:
        log.exception("sector history backfill failed")


SECTOR_HOLE_DAYS = 45
_SECTOR_HOLES_TRIED: dict = {}


def _fill_sector_holes(broker, rows: list) -> int:
    """Row D15: a sector index that missed one day keeps that hole for ever,
    because the refresh asks only for newer days. A day most sectors have and
    one lacks is asked for again, once a day. The other sectors say which days
    were sessions, so an unknown holiday is never a hole."""
    from collections import Counter
    from datetime import date as _date, timedelta as _td

    from trading import data_refresh as dr
    from . import db
    today = _date.today()
    have: dict = {}
    for r in rows:
        if str(r.get("date") or "") >= (today - _td(days=SECTOR_HOLE_DAYS)).isoformat():
            have.setdefault(r.get("sector"), set()).add(str(r["date"])[:10])
    votes = Counter(d for days in have.values() for d in days)
    sessions = {d for d, n in votes.items() if n * 2 > len(have)}
    holes = {s: sorted(d for d in sessions if min(days) < d < max(days) and d not in days)
             for s, days in have.items() if s in dr.SECTOR_INDEX_KEYS}
    holes = {s: d for s, d in holes.items() if d and _SECTOR_HOLES_TRIED.get(s) != (today, tuple(d))}
    got: list = []
    for s, days in holes.items():
        _SECTOR_HOLES_TRIED[s] = (today, tuple(days))
        got += [r for r in dr.fetch_sector_history(broker, days[0], days[-1], sectors=[s]) if r["date"] in days]
    if not holes:
        return 0
    n = db.save_sector_rows(got) if got else 0
    filled = {(r["sector"], r["date"]) for r in got} if n else set()
    left = [f"{s} {d}" for s, days in holes.items() for d in days if (s, d) not in filled]
    _refresh_journal("DATA_REFRESH_SECTOR_HOLES",
                     f"Sector indices: {n} missing day(s) filled in."
                     + (f" Still missing, asked again tomorrow: {', '.join(left[:12])}"
                        + (f" and {len(left) - 12} more" if len(left) > 12 else "") + "." if left else ""))
    return n


def _sector_dates(rows: list, newest: bool) -> dict:
    """{sector: its newest (or oldest) stored date} from stored sector rows."""
    out: dict = {}
    for r in rows or []:
        sec, d = r.get("sector"), str(r.get("date") or "")[:10]
        if not sec or not d:
            continue
        cur = out.get(sec)
        if cur is None or (d > cur if newest else d < cur):
            out[sec] = d
    return out


def _num_or_none(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _macro_new_rows(rows: list, stored: list) -> list:
    """Rows that add a date or change a stored value (quiet-when-current)."""
    have = {(r.get("series"), r.get("date")): r.get("value") for r in stored}
    return [r for r in rows
            if have.get((r["series"], r["date"]), object()) != r["value"]]


def _macro_feeds_refresh() -> None:
    """Valuation macro feeds (owner order 2026-10-21, VALFIX batch 2 item 10):
    the 10-year G-sec yield from Upstox's public candles (owner chose Upstox
    only), and the policy repo rate + USD/INR reference rate from RBI's home
    page. DISPLAY ONLY — the valuation chain reads them; no gate, stop or
    size does.

    Same slots as the sector refresh (the 09:20 job — AFTER the rotation,
    reviewer defect 6 — and the 15:35 EOD pass, so the 1.30pm reference
    rate lands the same day). Each leg is isolated; a failure journals
    MACRO_FEEDS_FAILED and never costs the job. Quiet when current: a
    journal line only when a new date or a changed value lands — and the
    repo rate, dated the day it is read, is journaled only when the RATE
    changes (the daily row is still stored; reviewer defect 7).
    """
    from . import db
    if not db.is_connected():
        log.warning("macro feeds skipped: Mongo offline (nowhere to store)")
        return
    from trading import macro_feeds as mf
    stored = db.load_macro_rows() or []
    repo_prev = max((r for r in stored if r.get("series") == "rbi_repo"),
                    key=lambda r: str(r.get("date") or ""), default=None)
    repo_prev_v = _num_or_none(repo_prev.get("value")) if repo_prev else None
    landed: list = []
    failed: list = []

    # Leg 1: 10-year G-sec yield (tokenless Upstox candles).
    try:
        from trading import data as tdata
        g_old = [r for r in stored if r.get("series") == "gsec10y_yield"]
        last = max((str(r.get("date") or "") for r in g_old), default="")
        rows = mf.fetch_gsec10y(tdata.history_broker(), last)
        new = _macro_new_rows(rows, stored)
        if new:
            db.save_macro_rows(new)
            landed += new
        elif not last or mf.is_stale(last):
            failed.append("10-year yield: no Upstox candles for any 9-11-year "
                          "G-sec" + (f" since {last}" if last else ""))
    except Exception as e:                                     # noqa: BLE001
        log.exception("macro feed (G-sec) failed")
        failed.append(f"10-year yield crashed: {e}")

    # Leg 2: RBI home page (repo + USD/INR). Skipped once both are read
    # today (the 15:35 pass still runs when only yesterday's rate is held).
    try:
        today = mf._today_ist().isoformat()
        have_today = {r.get("series") for r in stored if r.get("date") == today}
        if not {"rbi_repo", "rbi_usdinr"} <= have_today:
            rows = mf.fetch_rbi_home()
            got = {r["series"] for r in rows}
            missing = [s for s in ("rbi_repo", "rbi_usdinr") if s not in got]
            if missing:
                failed.append("RBI home page answered without "
                              + " and ".join(missing))
            new = _macro_new_rows(rows, stored)
            if new:
                db.save_macro_rows(new)
                landed += new
    except Exception as e:                                     # noqa: BLE001
        log.exception("macro feed (RBI home) failed")
        failed.append(f"RBI home page fetch failed: {e}")

    if landed:
        parts = []
        g = [r for r in landed if r["series"] == "gsec10y_yield"]
        if g:
            r = g[-1]
            parts.append(f"10-year yield {r['value']:.2f}% ({r.get('bond')}, "
                         f"close {r.get('price')} on {r['date']}, Upstox; "
                         f"{len(g)} day(s))")
        for s, label in (("rbi_repo", "RBI repo"), ("rbi_usdinr", "USD/INR")):
            x = [r for r in landed if r["series"] == s]
            if s == "rbi_repo" and repo_prev_v is not None:
                # an unchanged repo is today's row, not news (defect 7)
                x = [r for r in x if _num_or_none(r.get("value")) != repo_prev_v]
            if x:
                parts.append(f"{label} {x[-1]['value']} ({x[-1]['date']})")
        b = [r for r in landed if r["series"] == "rbi_gsec10y"]
        if b:
            parts.append(f"RBI 10-year benchmark {float(b[-1]['value']):.2f}% "
                         f"({b[-1].get('bond') or 'bond not named'}, {b[-1]['date']}; "
                         "display only beside the Upstox yield)")
        if parts:
            _refresh_journal("MACRO_FEEDS",
                             "Macro feeds stored: " + "; ".join(parts)
                             + ". Display only (valuation chain).")
    if failed:
        _refresh_journal("MACRO_FEEDS_FAILED",
                         "Macro feeds: " + "; ".join(failed)
                         + ". The valuation chain keeps the last stored "
                         "reading, dated.")


def _nse_close_held(rows: list, day_iso: str) -> bool:
    """True when the stored NSE rows hold that day's CLOSING reading."""
    return any(str(r.get("date") or "")[:10] == day_iso and r.get("session_closed")
               for r in rows or [])


def _nse_new_rows(rows: list, stored: list) -> list:
    """NSE rows that add a date, change a value, or turn a stored intraday
    reading into the day's close."""
    have = {(r.get("series"), str(r.get("date") or "")[:10]): r for r in stored or []}
    out = []
    for r in rows:
        old = have.get((r["series"], r["date"]))
        if (old is None or old.get("value") != r["value"]
                or (r.get("session_closed") and not old.get("session_closed"))):
            out.append(r)
    return out


#: The market-feeds job's ASSUMED numbers, each with its source (VALFIX
#: batch 3 review, 2026-10-21). budget_s = the seconds one run may spend
#: before it stops starting new series (env SB_MARKET_FEEDS_BUDGET_S).
MARKET_FEEDS_ASSUMED = {
    "budget_s": {"value": 90.0,
                 "source": "90 s start budget retained; 8 s per HTTP request, domestic NSE first, "
                           "then five FRED series so foreign timeouts cannot starve NSE "
                           "(online resource repair 2026-11-04)"},
}
MARKET_FEEDS_BUDGET_S_DEFAULT = float(MARKET_FEEDS_ASSUMED["budget_s"]["value"])


def market_feeds_budget_s() -> "float | None":
    """Seconds one market-feeds run may spend (SB_MARKET_FEEDS_BUDGET_S,
    default 90). None = unbounded, chosen only by setting it <= 0."""
    raw = os.environ.get("SB_MARKET_FEEDS_BUDGET_S", "")
    try:
        v = float(raw) if raw.strip() else MARKET_FEEDS_BUDGET_S_DEFAULT
    except ValueError:
        v = MARKET_FEEDS_BUDGET_S_DEFAULT
    return v if v > 0 else None


def _market_feeds_refresh(time_budget_s: "float | None" = None) -> None:
    """Global indices, the rupee and NSE's sector P/E (owner order
    2026-10-21, VALFIX batch 3): FRED S&P 500 / Nasdaq / Dow / USD-INR /
    USD-per-EUR (keyless fredgraph.csv) and NSE's allIndices P/E / P/B for
    the app's sector indices (stored daily, dated by NSE's own session).
    DISPLAY ONLY — the valuation chain's market, currency and sector-total
    lines read them; no gate, stop or size does.

    Same slots as _macro_feeds_refresh (the 09:20 job AFTER the rotation,
    and the 15:35 EOD pass); its own journal lines (MARKET_FEEDS /
    MARKET_FEEDS_FAILED) so a dead foreign feed never reads as the macro
    feeds failing. Each series is isolated. Quiet when current. Render's
    reach to FRED and nseindia is unproven: a failure is journaled and the
    chain prints DATA_NEEDED / STALE with the stored date — never an old
    value as fresh.

    Review fixes (2026-10-21): only the rows the store ACKNOWLEDGED count as
    landed (db.save_macro_rows returns that count; a short count journals
    MARKET_FEEDS_FAILED naming the rows NOT stored), and a time budget
    (`time_budget_s`; None = market_feeds_budget_s(), env
    SB_MARKET_FEEDS_BUDGET_S, default 90 s; <= 0 = unbounded): a series not
    yet started once it is spent is skipped and named on the MARKET_FEEDS
    line ("STOPPED on the 90 s budget: … skipped — next slot"); the NSE step
    runs first so a foreign host outage cannot starve it.
    """
    from . import db
    from .resource_feed import record_attempt
    if not db.is_connected():
        log.warning("market feeds skipped: Mongo offline (nowhere to store)")
        return
    from trading import macro_feeds as mf
    budget = market_feeds_budget_s() if time_budget_s is None else (
        float(time_budget_s) if float(time_budget_s) > 0 else None)
    t0 = time.monotonic()

    def _spent() -> bool:
        return budget is not None and time.monotonic() - t0 >= budget

    landed: list = []
    failed: list = []
    skipped: list = []
    today = mf._today_ist()

    def _store(new: list, label: str) -> bool:
        # count what the store acknowledged, never what was handed to it
        try:
            n = int(db.save_macro_rows(new) or 0)
        except (TypeError, ValueError):
            n = 0
        n = max(0, min(n, len(new)))
        landed.extend(new[:n])
        if n < len(new):
            failed.append(f"{label}: {len(new) - n} of {len(new)} row(s) NOT stored "
                          "(write refused?)")
        return n == len(new)

    # NSE allIndices — skipped once today's CLOSING reading is held. The
    # 09:20 pass runs during the session, so it stores an intraday reading
    # (labelled); the 15:35 pass replaces it with the close. Attempted first
    # so a slow global host cannot starve the domestic valuation feed.
    if _spent():
        skipped.append("NSE allIndices")
        record_attempt("nse_valuation", "DEFERRED", "Refresh budget exhausted.")
    else:
        try:
            names = mf.nse_index_names()
            held = db.load_macro_rows(f"nse_pe:{names[0]}") if names else []
            if not _nse_close_held(held, today.isoformat()):
                payload = mf.fetch_nse_all_indices()
                fetched = datetime.now(mf.IST).isoformat(timespec="seconds")
                rows = mf.parse_nse_all_indices(payload, names, fetched_iso=fetched)
                if not rows:
                    failed.append("NSE allIndices answered with no P/E for the app's indices")
                stored = []
                for sname in sorted({r["series"] for r in rows}):
                    stored += db.load_macro_rows(sname) or []
                new = _nse_new_rows(rows, stored)
                stored_ok = _store(new, "NSE allIndices") if new else True
                record_attempt("nse_valuation", "OK" if rows and stored_ok else "FAILED",
                               "" if rows and stored_ok else "NSE returned no usable valuation rows or storage was incomplete.")
        except Exception as e:                                 # noqa: BLE001
            log.exception("market feed (NSE allIndices) failed")
            failed.append(f"NSE allIndices fetch failed: {e}")
            record_attempt("nse_valuation", "FAILED", f"NSE request failed ({type(e).__name__}).")

    # Global series follow the independent domestic attempt.
    # FRED, one series at a time; then gold and India's inflation (row D34)
    from trading import data as tdata
    feeds = [(s, f"FRED {fid}", mf.FRED_STALE_DAYS[mf.fred_kind(s)], lambda last, s=s: mf.fetch_fred(s, last))
             for s, fid in mf.FRED_SERIES.items()]
    feeds += [("gold_etf", "Gold (GOLDBEES)", mf.OTHER_SERIES["gold_etf"][2],
               lambda last: mf.fetch_gold(tdata.history_broker(), last)),
              ("india_cpi", "India CPI", mf.OTHER_SERIES["india_cpi"][2], lambda last: mf.fetch_cpi())]
    for series, label, limit, fetch in feeds:
        if _spent():
            skipped.append(label)
            record_attempt(series, "DEFERRED", "Refresh budget exhausted.")
            continue
        try:
            old = db.load_macro_rows(series) or []
            last = max((str(r.get("date") or "") for r in old), default="")
            rows = fetch(last)
            new = _macro_new_rows(rows, old)
            if new:
                stored_ok = _store(new, label)
                record_attempt(series, "OK" if stored_ok else "FAILED",
                               "" if stored_ok else "Some fetched observations were not stored.")
            else:
                if not last or mf.is_stale(last, today, limit):
                    failed.append(f"{label}: nothing new"
                                  + (f" since {last}" if last else " and nothing stored"))
                    record_attempt(series, "FAILED", "No fresh observation returned.")
                else:
                    record_attempt(series, "OK")
        except Exception as e:                                 # noqa: BLE001
            log.exception("market feed (%s) failed", label)
            failed.append(f"{label} fetch failed: {e}")
            record_attempt(series, "FAILED", f"{label.split(' ')[0]} request failed ({type(e).__name__}).")

    stop_txt = (f"STOPPED on the {budget:g} s budget: {', '.join(skipped)} skipped — next slot"
                if skipped and budget is not None else "")
    parts = []
    if landed:
        names = {**mf.FRED_LABEL, **{k: v[0] for k, v in mf.OTHER_SERIES.items()}}
        for series, label, _limit, _fetch in feeds:
            x = [r for r in landed if r["series"] == series]
            if x:
                parts.append(f"{names[series]} {x[-1]['value']} ({x[-1]['date']}, "
                             f"{label}; {len(x)} {'month' if _limit > 31 else 'day'}(s))")
        pe = [r for r in landed if str(r["series"]).startswith("nse_pe:")]
        if pe:
            sess = max(r["date"] for r in pe)
            parts.append(f"NSE P/E + P/B for {len({r['index'] for r in pe})} index(es), "
                         f"session {sess}")
    if parts:
        _refresh_journal("MARKET_FEEDS",
                         "Market feeds stored: " + "; ".join(parts)
                         + (f"; {stop_txt}" if stop_txt else "")
                         + ". Display only (valuation chain).")
    elif stop_txt:
        _refresh_journal("MARKET_FEEDS",
                         f"Market feeds: {stop_txt} (nothing new stored before it). "
                         "Display only (valuation chain).")
    if failed:
        _refresh_journal("MARKET_FEEDS_FAILED",
                         "Market feeds: " + "; ".join(failed)
                         + ". The valuation chain prints the last stored reading with "
                         "its date (STALE when old), or DATA_NEEDED.")


SECTOR_HISTORY_DAYS = 760          # ~2 years + margin for the 252-session β
#: One attempt per process per day PER DEPTH: {"day": iso, "from": the
#: deepest start date already attempted that day}. A request no deeper than
#: one already tried today returns "already_tried_today" WITHOUT reading the
#: store; a deeper one (an older valuation date typed on the Den) gets one
#: attempt of its own.
_SECTOR_BACKFILL_DAY: dict = {}


def backfill_sector_history(days: int = SECTOR_HISTORY_DAYS,
                            force: bool = False) -> dict:
    """Fill the sector-index store BACKWARDS to ~`days` calendar days once
    (owner order 2026-10-12, the valuation context stage). Idempotent: when
    the oldest stored row already reaches back that far nothing is fetched;
    when it does not, every sector's missing window is fetched in ONE
    public-candle call per index (22 indices since 2026-10-21, tokenless) and
    stored. One attempt per process per day (per depth) unless `force` — a
    dead feed must not cost those calls on every owner tap. Returns a small report for
    the caller (the Den's valuation POST calls this, with the days the
    typed valuation date needs).

    2026-10-15: the day guard is set BEFORE the store read. It used to be
    set only when a fetch happened, so a store that was already deep enough
    was read in FULL (the whole sector_index collection) on every 09:20 /
    15:35 refresh and on every Den save."""
    from datetime import date as _date, timedelta as _td

    from trading import data as tdata, data_refresh as dr
    from . import db
    today = _date.today().isoformat()
    rep = {"fetched": 0, "stored": 0, "skipped": "", "oldest": ""}
    if not db.is_connected():
        rep["skipped"] = "mongo_offline"
        return rep
    want_from = (_date.today() - _td(days=int(days))).isoformat()
    tried = (_SECTOR_BACKFILL_DAY.get("from")
             if _SECTOR_BACKFILL_DAY.get("day") == today else None)
    if not force and tried is not None and tried <= want_from:
        rep["skipped"] = "already_tried_today"
        return rep
    broker = tdata.history_broker()
    if broker is None:
        rep["skipped"] = "no_history_client"
        return rep
    # BEFORE the read: the attempt counts even when the store turns out deep
    # enough (keep the deepest start tried today, a forced shallow call
    # must not re-open a deeper one).
    _SECTOR_BACKFILL_DAY.update(
        day=today, **{"from": min(tried, want_from) if tried else want_from})
    stored = db.load_sector_rows()
    oldest_by = _sector_dates(stored, newest=False)
    oldest = min(oldest_by.values(), default="")
    rep["oldest"] = oldest
    # Per sector (VALFIX batch 3): the six indices added 2026-10-21 start
    # with an empty history while the others reach back two years, so one
    # store-wide "oldest" would call the store deep enough and never fill
    # them. An index launched recently is asked only from its first bar.
    windows: dict = {}
    for sector in dr.SECTOR_INDEX_KEYS:
        floor = max(want_from, dr.SECTOR_INDEX_FIRST_BAR.get(sector, ""))
        have = oldest_by.get(sector, "")
        if have and have <= floor:
            continue
        end = ((_date.fromisoformat(have) - _td(days=1)).isoformat()
               if have else today)
        if floor > end:
            continue
        windows.setdefault((floor, end), []).append(sector)
    if not windows:
        rep["skipped"] = "deep_enough"
        return rep
    rows: list = []
    for (floor, end), sectors in sorted(windows.items()):
        rows += dr.fetch_sector_history(broker, floor, end, sectors=sectors)
    end = max(e for _f, e in windows)
    rep["fetched"] = len(rows)
    if not rows:
        _refresh_journal("DATA_REFRESH_SECTOR_FAILED",
                         f"Sector history backfill fetched nothing for "
                         f"{want_from} → {end} ({sum(len(v) for v in windows.values())} "
                         "sector(s) asked).")
        return rep
    rep["stored"] = db.save_sector_rows(rows)
    got = sorted({r["sector"] for r in rows})
    _refresh_journal(
        "DATA_REFRESH_SECTOR",
        f"Sector history backfill: {rep['stored']} row(s) stored for "
        f"{len(got)} of {len(dr.SECTOR_INDEX_KEYS)} sectors, "
        f"{want_from} → {end} (valuation context stage).")
    return rep


def _monthly_constituents_snapshot() -> None:
    """Node 3: monthly Nifty 50/200/500 constituents re-snapshot — the
    forward point-in-time record data/index_constituents/ (2026-08-09)
    started. Month-guarded via the data_refresh settings doc; a quiet skip
    inside the month is by design (it ran already), only failures journal.
    """
    from datetime import date as _date

    from . import db
    if not db.is_connected():
        return                      # weekly retry; the index job journaled
    month = _date.today().isoformat()[:7]
    try:
        ledger = db.load_settings(doc_id="data_refresh") or {}
        if ledger.get("constituents_month") == month:
            return
        from trading import data_refresh as dr
        # row D7: the lists already stored this month; the month is done only
        # when every one of them is
        kept = ledger.get(CONSTITUENTS_SAVED_KEY) or {}
        have = set(kept.get("lists") or []) if kept.get("month") == month else set()
        lists = {n: rows for n, rows in dr.fetch_constituents().items() if n not in have}
        if weekly_step_abandoned():
            return
        name = lambda n: n.replace('ind_', '').replace('list', '')     # noqa: E731
        still = "Still owed this month: " + ", ".join(name(n) for n in dr.CONSTITUENT_LISTS if n not in have)
        if not lists:
            _refresh_journal("DATA_REFRESH_CONSTITUENTS_FAILED",
                             "Monthly constituents snapshot: niftyindices "
                             f"returned nothing usable for what is missing. {still} — "
                             "asked again at the next weekly slot.")
            return
        saved = [n for n, rows in lists.items()
                 if db.save_constituent_snapshot(month, n, rows)]
        if not saved:
            _refresh_journal("DATA_REFRESH_CONSTITUENTS_FAILED",
                             "Monthly constituents snapshot: fetched but "
                             f"Mongo refused the docs. {still} — asked again at the next weekly slot.")
            return
        if weekly_step_abandoned():
            return
        have |= set(saved)
        owed = [n for n in dr.CONSTITUENT_LISTS if n not in have]
        db.save_settings({CONSTITUENTS_SAVED_KEY: {"month": month, "lists": sorted(have)},
                          **({} if owed else {"constituents_month": month})},
                         doc_id="data_refresh")
        counts = ", ".join(f"{name(n)} {len(lists[n])}" for n in saved)
        _refresh_journal("DATA_REFRESH_CONSTITUENTS",
                         f"Monthly constituents snapshot stored for {month}: "
                         f"{counts}."
                         + (f" STILL OWED this month: {', '.join(name(n) for n in owed)} "
                            "(not received or not saved) - asked again at the next weekly slot."
                            if owed else " The forward PIT record grows."))
        log.info("[fri 16:30] constituents snapshot %s: %s", month, saved)
    except Exception as e:
        log.exception("constituents snapshot failed: %s", e)
        _refresh_journal("DATA_REFRESH_CONSTITUENTS_FAILED",
                         f"Monthly constituents snapshot crashed: {e}")


# Owner order 2026-10-12 ("add a time budget on the fundamentals step").
# The step used to loop every scanned name with one 20 s-timeout Yahoo GET
# and no total bound: ~1,205 names since the liquidity universe, so when
# Yahoo hung the weekly block sat in it for 89 minutes (Fri 10-09) and
# again Mon 10-12, and the universe rebuild + OHLCV pull behind it never
# ran. Now: a per-run budget (seconds; env SB_FUNDAMENTALS_BUDGET_S), the
# names already attempted this month kept in the ledger, and an unfinished
# run keeps the weekly block due the NEXT trading day — the OHLCV pull's own
# resume pattern (PR #103). Display-only feed: nothing here touches entries
# or exits.
FUNDAMENTALS_BUDGET_S_DEFAULT = 600.0
FUNDAMENTALS_DONE_KEY = "fundamentals_done"        # {"month", "symbols": [...]}
FUNDAMENTALS_LEFT_KEY = "fundamentals_remaining"   # int; > 0 = block due tomorrow
#: NEW-02: names fetched between two writes of the progress ledger. Small
#: enough that a restart costs at most this many re-fetches, large enough
#: that the ledger write is not the dominant cost (~50 names ~= 32 s).
FUNDAMENTALS_BATCH = 50
#: Row D7: the Nifty lists stored so far this month ({"month", "lists"}).
CONSTITUENTS_SAVED_KEY = "constituents_saved"


def fundamentals_time_budget_s() -> "float | None":
    """Seconds one fundamentals run may spend (SB_FUNDAMENTALS_BUDGET_S,
    default 600). None = unbounded, chosen only by setting it <= 0."""
    raw = os.environ.get("SB_FUNDAMENTALS_BUDGET_S", "")
    try:
        v = float(raw) if raw.strip() else FUNDAMENTALS_BUDGET_S_DEFAULT
    except ValueError:
        v = FUNDAMENTALS_BUDGET_S_DEFAULT
    return v if v > 0 else None


#: Row D7 review: the count of names still owed when the database refused to
#: take it (it refuses the count at the same moment as the figures). The end of
#: the block writes it again with its own stamp, so the block stays due.
_FUNDAMENTALS_UNSAVED: dict = {}


def _save_fundamentals_left(db, left: int, **more) -> bool:
    ok = db.save_settings({**more, FUNDAMENTALS_LEFT_KEY: int(left)}, doc_id="data_refresh") is not False
    if ok:
        _FUNDAMENTALS_UNSAVED.clear()
    else:
        _FUNDAMENTALS_UNSAVED["left"] = int(left)
    return ok


def _fundamentals_complete(db, month: str) -> None:
    """Stamp the month done and clear the resume state."""
    db.save_settings({"fundamentals_month": month, FUNDAMENTALS_LEFT_KEY: 0},
                     doc_id="data_refresh")
    try:
        db.unset_settings_keys([FUNDAMENTALS_DONE_KEY], doc_id="data_refresh")
    except Exception:
        log.exception("fundamentals done-list could not be cleared")


def _monthly_fundamentals_refresh() -> None:
    """Node 3: monthly fundamentals refresh (Yahoo direct timeseries — the
    raw endpoint, since the yfinance wrapper returns empty where the
    endpoint has data). Scope = custom universe + held names.
    register_v4.load_fundamentals overlays the stored rows on the committed
    CSV; the cache is cleared after a successful store so the page and the
    nightly precompute see the new quarters without a restart.

    TIME-BUDGETED AND RESUMABLE (owner order 2026-10-12): each run spends
    at most `fundamentals_time_budget_s()` on Yahoo, saves what it got,
    records the names it attempted under FUNDAMENTALS_DONE_KEY, and — when
    names are left — sets FUNDAMENTALS_LEFT_KEY so `weekly_block_due` brings
    the block back tomorrow to continue. The month is stamped only once
    every name has been attempted. A run Yahoo refuses entirely stores
    nothing, counts nothing as done, and does NOT ask for a next-day rerun
    (that would be a 10-minute hang every evening); it waits for the next
    weekly slot as before."""
    from datetime import date as _date

    from . import db, state
    if not db.is_connected():
        return                      # weekly retry; the index job journaled
    month = _date.today().isoformat()[:7]
    try:
        ledger = db.load_settings(doc_id="data_refresh") or {}
        if ledger.get("fundamentals_month") == month:
            return
        from trading import data_refresh as dr
        cfg = state.cfg()
        p = state.portfolio()
        syms = sorted({t.replace(".NS", "")
                       for t in (tuple(cfg.custom_universe or ())
                                 + tuple((p.positions or {}).keys()))})
        if not syms:
            return
        done_doc = ledger.get(FUNDAMENTALS_DONE_KEY) or {}
        done = (set(done_doc.get("symbols") or [])
                if done_doc.get("month") == month else set())
        todo = [s for s in syms if s not in done]
        if not todo:
            # every name was attempted on earlier runs this month (the list
            # shrank since) — nothing left to fetch, stamp and clear
            _fundamentals_complete(db, month)
            log.info("[fri 16:30] fundamentals refresh %s: nothing left", month)
            return
        budget = fundamentals_time_budget_s()
        # NEW-02 (2026-11-27): fetch and record in batches. Before this the
        # whole run was one call and the ledger was written ONCE, strictly
        # after the unbounded save — so anything that ended the process during
        # that save (a deploy, a restart, a kill) wrote neither the done list
        # nor the remaining count. The next run read an empty `done`, rebuilt
        # `todo` as the whole sorted list and re-fetched the same leading names
        # for another 600 s, so the month could never converge and names late
        # in the alphabet were never refreshed. Worse, FUNDAMENTALS_LEFT_KEY
        # was in that same refused write, so weekly_block_due never saw a
        # positive balance and PR #164's "resume tomorrow" path could not fire
        # for an interrupted run — only for one that had finished anyway.
        #
        # `done` means ATTEMPTED, not succeeded, exactly as before: a symbol
        # Yahoo answers nothing for still counts, which is what lets the month
        # finish. The one case that must NOT advance it is a run where Yahoo
        # returned nothing AT ALL — so attempted names are buffered and only
        # flushed into the ledger by a batch that actually produced rows.
        import time as _time
        t0 = _time.monotonic()
        rows_total = n_ok = stored = 0
        attempted, pending = [], []
        owed, refused = [], 0           # row D7: names whose rows the database did not take
        stopped = None
        while todo:
            if budget:
                spent = _time.monotonic() - t0
                if spent >= budget:
                    stopped = "time_budget"
                    break
                batch_budget = budget - spent
            else:
                batch_budget = None
            batch, todo = todo[:FUNDAMENTALS_BATCH], todo[FUNDAMENTALS_BATCH:]
            res = dr.fetch_fundamentals_budgeted(batch, time_budget_s=batch_budget)
            todo = list(res["remaining"]) + todo       # never reached: resume here
            got = list(res["attempted"])
            attempted += got
            pending += got
            n_ok += res["n_ok"]
            if weekly_step_abandoned():
                return                      # row D10: nothing more is written
            if res["rows"]:
                rows_total += len(res["rows"])
                took = db.save_fundamentals_rows(res["rows"])
                stored += took
                # a row without a name, field or date is never written, so it is not owed
                if took < sum(bool(r.get("symbol") and r.get("field") and r.get("as_of"))
                              for r in res["rows"]):
                    # Row D7: the database did not take them all and does not
                    # say which. These names are not done: they are owed, and
                    # the next run asks again. The rest go on; two refusals in
                    # a row mean the database, not the rows, and end the run.
                    # A name the source had nothing for stays in `pending`: it
                    # was asked, and no row of it was refused.
                    had = {str(r.get("symbol")) for r in res["rows"]}
                    owed += [s for s in pending if s in had]
                    pending = [s for s in pending if s not in had]
                    refused += 1
                    _save_fundamentals_left(db, len(todo) + len(owed))
                    if refused >= 2:
                        stopped = "store_refused"
                        break
                    if res["stopped"]:
                        stopped = res["stopped"]
                        break
                    continue
                refused = 0
                # Write progress the moment it exists, before anything else
                # can end the process. `pending` carries the names attempted
                # since the last flush, including earlier batches Yahoo
                # answered nothing for.
                done |= set(pending)
                pending = []
                _save_fundamentals_left(db, len(todo) + len(owed), **{
                    FUNDAMENTALS_DONE_KEY: {"month": month, "symbols": sorted(done)}})
            if res["stopped"]:
                stopped = res["stopped"]
                break
            if not got:
                # The fetcher attempted nothing and handed the batch back.
                # Without this the loop would re-offer the same names until the
                # budget expired, doing no work for up to 600 s.
                stopped = stopped or "no_progress"
                todo = list(batch) + todo
                break
        left = len(todo) + len(owed)
        n_ok = min(n_ok, len(attempted))
        res = {"elapsed_s": round(_time.monotonic() - t0, 1), "stopped": stopped}
        rows, n = rows_total, stored
        if not rows:
            # Nothing came back: keep the progress already made, count none
            # of these as done, and do not re-run tomorrow for it.
            db.save_settings({FUNDAMENTALS_LEFT_KEY: 0}, doc_id="data_refresh")
            _refresh_journal("DATA_REFRESH_FUNDAMENTALS_FAILED",
                             f"Monthly fundamentals refresh: Yahoo returned "
                             f"nothing for all {len(attempted)} symbols tried "
                             f"in {res['elapsed_s']}s ({len(done)} of "
                             f"{len(syms)} already done this month) — will "
                             "retry at the next weekly slot.")
            return
        # The run produced rows, so every name attempted counts as attempted —
        # including any trailing batch Yahoo answered nothing for. Without this
        # flush the month could be stamped complete with a short done list.
        if weekly_step_abandoned():
            return
        done |= set(pending)
        pending = []
        noted = True
        if left:
            noted = _save_fundamentals_left(db, left, **{
                FUNDAMENTALS_DONE_KEY: {"month": month, "symbols": sorted(done)}})
        else:
            _fundamentals_complete(db, month)
        try:
            import trading.register_v4 as rv
            rv.clear_fundamentals_cache()
        except Exception:
            log.exception("fundamentals cache clear failed")
        budget_txt = f"{int(budget)} s" if budget else "no"
        _refresh_journal("DATA_REFRESH_FUNDAMENTALS",
                         f"Monthly fundamentals refresh for {month}: "
                         f"{n} datapoints stored"
                         + (f" of {rows} fetched (the store refused "
                            f"{rows - n})" if n != rows else "")
                         + f", {n_ok}/{len(attempted)} "
                         f"symbols answered in {res['elapsed_s']}s"
                         + ((f". The database did not take the rows of {len(owed)} name(s), so they are not "
                             f"counted as done" if owed else "")
                            + (f". STOPPED on the {budget_txt} time budget" if stopped == "time_budget"
                               else ". STOPPED" if todo else "")
                            + f" with {left} name(s) left ({len(done)}/{len(syms)} "
                            "done this month) — the weekly block runs again "
                            "next trading day and resumes from there."
                            + ("" if noted else " The database did not take this note either; it is written "
                               "again when tonight's block ends.")
                            if left else
                            f". Complete: {len(done)}/{len(syms)} names this "
                            "month. /register H/W/X items read the fresh "
                            "quarters."))
        log.info("[fri 16:30] fundamentals refresh: %d rows, %d/%d ok, "
                 "%d left", n, n_ok, len(attempted), left)
    except Exception as e:
        log.exception("fundamentals refresh failed: %s", e)
        _refresh_journal("DATA_REFRESH_FUNDAMENTALS_FAILED",
                         f"Monthly fundamentals refresh crashed: {e}")


#: OWNER 2026-11-27: "Data is needed". The last dates in the committed files,
#: so a first run knows where to start. Pinned by a test against the files
#: themselves, because a constant that must match a file is a drift risk.
DELIVERY_COMMITTED_THROUGH = "2026-08-07"
PWOI_COMMITTED_THROUGH = "2026-08-07"
#: Days fetched per run. ~0.5 s each, and the step has its own wall-clock cap
#: (OPS-03), so this is about leaving room for the six feeds behind it rather
#: than about the archive being slow. The ledger resumes, so a gap of any size
#: closes over consecutive runs.
NSE_ARCHIVE_DAYS_PER_RUN = 40


def _archive_days_to_fetch(last_iso: str, today=None, cap: int = 0) -> list:
    """The trading days after `last_iso`, up to `cap`, oldest first."""
    from datetime import date as _date, timedelta as _td

    from trading.calendars import is_trading_day
    try:
        y, m, d = (int(x) for x in str(last_iso)[:10].split("-"))
        cursor = _date(y, m, d)
    except (TypeError, ValueError):
        return []
    end = today or _date.today()
    out = []
    while cursor < end and (not cap or len(out) < cap):
        cursor += _td(days=1)
        if cursor >= end:
            break
        if is_trading_day(cursor):
            out.append(cursor)
    return out


def _weekly_nse_archives_refresh() -> None:
    """Catch the delivery and participant-OI panels up from NSE's archive.

    OWNER 2026-11-27 ("Data is needed", and "render have enough storage to
    expand so no worry"). Both files were frozen at 2026-08-07 because every
    note in this repo said nsearchives.nseindia.com blocks this host and the
    owner's own Colab notebook was the only path. Checked with real requests on
    2026-11-27 across seven dates, including a Saturday that correctly returned
    404: it answers. ~0.5 s a day, so the gap is a minute or two of fetching.

    Nothing rewrites a committed CSV — fresh rows go to Mongo and are layered
    on at read time, the pattern FII and the index tail already use. The
    repository therefore does not grow, which matters because Render clones all
    of it on every deploy.
    """
    from . import db, state
    from trading import data_refresh as dr
    if not db.is_connected():
        _refresh_journal("DATA_REFRESH_ARCHIVES_SKIPPED",
                         "NSE archive catch-up skipped: the database is not "
                         "reachable, and these rows are stored there rather "
                         "than in the repository.")
        return
    p = state.portfolio()
    del p                                      # only the journal is needed

    stored_dlv = db.latest_delivery_day() or DELIVERY_COMMITTED_THROUGH
    stored_pwoi = db.latest_pwoi_day() or PWOI_COMMITTED_THROUGH
    dlv_days = _archive_days_to_fetch(stored_dlv, cap=NSE_ARCHIVE_DAYS_PER_RUN)
    pwoi_days = _archive_days_to_fetch(stored_pwoi, cap=NSE_ARCHIVE_DAYS_PER_RUN)

    docs, absent = [], 0
    for day in dlv_days:
        if weekly_step_abandoned():
            break                       # row D10: the days already here are stored below
        doc = dr.fetch_delivery_day(day)
        if doc:
            docs.append(doc)
        else:
            absent += 1
    saved_dlv = db.save_delivery_days(docs) if docs else 0

    rows, pwoi_absent = [], 0
    for day in pwoi_days:
        if weekly_step_abandoned():
            break
        got = dr.fetch_participant_oi_day(day)
        if got:
            rows.extend(got)
        else:
            pwoi_absent += 1
    saved_pwoi = db.save_pwoi_rows(rows) if rows else 0
    if weekly_step_abandoned():
        return              # oldest first, so the next run goes on from the last day stored

    left_dlv = len(_archive_days_to_fetch(
        (docs[-1]["date"] if docs else stored_dlv)))
    _refresh_journal("DATA_REFRESH_ARCHIVES",
                     f"NSE archive catch-up: delivery {len(docs)} day(s) "
                     f"fetched and {saved_dlv} stored"
                     + (f" ({absent} not published)" if absent else "")
                     + f", from {stored_dlv}; participant OI {len(rows)} row(s) "
                     f"stored"
                     + (f" ({pwoi_absent} not published)" if pwoi_absent else "")
                     + f", from {stored_pwoi}."
                     + (f" {left_dlv} delivery day(s) still outstanding — the "
                        "next weekly block resumes from there."
                        if left_dlv else " Delivery is up to date."))
    log.info("[fri 16:30] nse archives: delivery %d/%d stored, pwoi %d rows, "
             "%d delivery day(s) left", saved_dlv, len(docs), saved_pwoi, left_dlv)


def _weekly_sebi_refresh() -> None:
    """Owner order 2026-08-25 ("wire the SEBI enforcement orders feed
    too"): weekly pull of SEBI's live enforcement-orders listing, matched
    by exact title word against EVERY custom-universe + held company
    name (SEBI hits any sector). Most orders concern individuals — an
    empty week means no order NAMED these companies, and the journal
    carries the scanned count so absence is dated evidence. Display only:
    no order ever blocks a buy or moves a stop."""
    from . import db, state
    if not db.is_connected():
        _refresh_journal("DATA_REFRESH_SEBI_SKIPPED",
                         "Weekly SEBI refresh skipped: Mongo offline "
                         "(nowhere to store orders).")
        return
    try:
        from trading import sebi_feed
        cfg = state.cfg()
        p = state.portfolio()
        tickers = set(tuple(cfg.custom_universe or ())) | \
            set(p.positions or {})
        import csv as _csv
        from pathlib import Path as _Path
        uf = _Path(__file__).resolve().parents[1] / "data" / \
            "upstox_nse_equities.csv"
        with open(uf) as f:
            rows = {r["ticker"]: r.get("name", "")
                    for r in _csv.DictReader(f)}
        name_map = {t: rows[t] for t in sorted(tickers) if rows.get(t)}
        if not name_map:
            return
        orders = sebi_feed.fetch_orders()
        if not orders:
            _refresh_journal("DATA_REFRESH_SEBI_FAILED",
                             "Weekly SEBI refresh: the listing endpoint "
                             "returned no parseable orders — will retry "
                             "next Friday.")
            return
        matched = sebi_feed.match_orders(orders, name_map)
        n_new = db.save_sebi_orders(matched)
        hits = sorted({m["ticker"] for m in matched})
        _refresh_journal(
            "DATA_REFRESH_SEBI",
            f"SEBI weekly: {len(orders)} order(s) scanned against "
            f"{len(name_map)} name(s); {len(matched)} matched, {n_new} "
            "new." + (f" Named: {', '.join(hits)}." if hits
                      else " No order named these companies."))
        log.info("[fri 16:30] SEBI: %d orders, %d matched, %d new",
                 len(orders), len(matched), n_new)
    except Exception as e:
        log.exception("weekly SEBI refresh failed: %s", e)
        _refresh_journal("DATA_REFRESH_SEBI_FAILED",
                         f"Weekly SEBI refresh crashed: {e}")


def refresh_breadth_store(where: str = "manual") -> dict:
    """F3 fix (owner order 2026-08-20): compute market breadth from the
    Mongo OHLCV store (one streamed $slice query) and persist the reading on
    the portfolio for the A3 gate to prefer.

    2026-10-16 ("new position are not added ... relook n fix"): the reading
    the gate prefers is now the 191-name STUDY PANEL the 40-65% band was
    measured on, with the whole-store number beside it as context — the gate
    had been comparing the band's edges with a different population (see
    trading.breadth.gate_breadth). The paragraph below is the F3 history.

    The gate used to read the scan's own ~50-name bucket — ±7pp sampling
    noise against a <=50% line, so buy-or-block flapped on which 50 names the
    rotation served that day. The full-store reading has ~±1pp noise and
    carries its as-of date (store closes can trail up to a week between
    Friday top-ups; the F1 fix made those reliable).

    Fail-safe: any failure leaves the previous reading in place and the gate
    falls back to the bucket sample once the reading is stale — behaviour
    then degrades to exactly the pre-fix gate, never to something new.
    """
    from datetime import datetime as _dt

    from trading.breadth import gate_breadth
    from . import db, state
    p = state.portfolio()
    try:
        dma = 200
        from trading.universes import fund_unit_tickers
        # 2026-10-16: ONE pass over the store gives the reading the gate
        # reads — the study panel the 40-65% band was measured on — with the
        # whole-store number (fund units left out) beside it as context.
        # + 15: up to a week of NSE's evening bars is left out of the gate's view
        reading = gate_breadth(db.history_tails(dma + 15), dma=dma,
                               exclude=fund_unit_tickers())
        if reading is None:
            log.info("[breadth:%s] no usable full-store reading "
                     "(store thin or Mongo down) — gate keeps its fallback",
                     where)
            return {}
        reading["computed"] = _dt.utcnow().isoformat()
        p.breadth_store = reading
        p.save()
        log.info("[breadth:%s] %s: %.1f%% of %d above 200DMA (closes to "
                 "%s, %d stale + %d short excluded; whole store %s%%)", where,
                 reading.get("population"), reading["pct"] * 100,
                 reading["sample"], reading["asof"],
                 reading["excluded_stale"], reading["excluded_short"],
                 (None if reading.get("full_pct") is None
                  else round(reading["full_pct"] * 100, 1)))
        return reading
    except Exception as e:
        log.exception("full-store breadth refresh failed: %s", e)
        return {}


# The weekly data block's completion ledger, in the settings doc the other
# day/month guards already use. Written only AFTER the block finishes — the
# guard-set-before-the-work fault this file has been bitten by before.
WEEKLY_BLOCK_KEY = "weekly_block_date"
# How many names the bounded OHLCV pull still owes (2026-09-11). While
# this is above zero the block is due again the NEXT trading day, not
# in seven — otherwise a pull that stops on its time budget would stamp
# "done" and leave the store short for a week, which is the shape of
# the bug this whole round is fixing.
WEEKLY_BLOCK_LEFT_KEY = "weekly_block_remaining"


def weekly_block_due(today=None) -> tuple[bool, str]:
    """Should the weekly data block run today? (bool, plain-language reason)

    ADOPTED 2026-08-29 (owner order "go ... 3") from the AshStocks review,
    whose continuous market-hours loop self-heals a missed slot where a cron
    job simply misses it. Copying that loop wholesale is wrong here — the
    block pulls ~2,400 names and the box has 512 MB — so the self-healing is
    taken without the loop: the job is registered mon-fri at the SAME 16:30
    slot (market closed, nothing competing) and returns immediately unless
    it is actually due.

    This is also the owner's own decision, verbatim: "If Friday run is not
    done, it should run on Monday not next Friday."

    Friday remains the slot. The 4-day arm is what returns the cadence TO
    Friday after a Monday catch-up — without it a single miss would move the
    block to Mondays for ever.
    """
    from datetime import date as _date
    today = today or _date.today()
    try:
        from . import db
        ledger = db.load_settings(doc_id="data_refresh") or {}
    except Exception:
        log.exception("weekly block ledger unreadable")
        ledger = {}
    last_iso = ledger.get(WEEKLY_BLOCK_KEY)
    try:
        left = int(ledger.get(WEEKLY_BLOCK_LEFT_KEY) or 0)
    except (TypeError, ValueError):
        left = 0
    if left > 0:
        return True, (f"the OHLCV pull still owes {left} name(s) — it stopped "
                      f"on its time budget, so it resumes today")
    # Owner order 2026-10-12: the fundamentals step is time-budgeted and
    # resumable the same way — an unfinished month brings the block back
    # tomorrow (the other feeds are cheap and idempotent; the pull skips
    # fresh names).
    try:
        fleft = int(ledger.get(FUNDAMENTALS_LEFT_KEY) or 0)
    except (TypeError, ValueError):
        fleft = 0
    if fleft > 0:
        return True, f"the fundamentals refresh still owes {fleft} name(s), so it resumes today"
    if not last_iso:
        return True, "the weekly data block has no recorded completion yet"
    try:
        last = _date.fromisoformat(str(last_iso)[:10])
    except ValueError:
        return True, f"unreadable last-completion stamp {last_iso!r}"
    days = (today - last).days
    if days < 0:
        return True, f"last completion {last} is in the future — clock skew"
    if today.weekday() == 4:                       # Friday, the normal slot
        return (days >= 4,
                f"Friday slot, {days} day(s) since the last completion")
    return (days >= 7,
            f"catch-up check, {days} day(s) since the last completion "
            f"({last}) — Friday's run did not complete")


def _mark_weekly_block_done(remaining: int = 0) -> None:
    """Record completion, and what the bounded pull still owes.

    `remaining > 0` keeps the block due tomorrow instead of in seven days —
    the pull is incremental, so an unfinished store is a reason to run again,
    not a failure to report.
    """
    from datetime import date as _date
    try:
        from . import db
        owed = ({FUNDAMENTALS_LEFT_KEY: _FUNDAMENTALS_UNSAVED["left"]}
                if _FUNDAMENTALS_UNSAVED.get("left") else {})     # row D7 review: one write, both land or neither
        if db.save_settings({WEEKLY_BLOCK_KEY: _date.today().isoformat(),
                             WEEKLY_BLOCK_LEFT_KEY: int(remaining or 0), **owed},
                            doc_id="data_refresh") is not False:
            _FUNDAMENTALS_UNSAVED.clear()
    except Exception:
        log.exception("could not record the weekly block completion")


def _watchlist_names(p) -> set:
    """Every name the app is actively watching, from both watch surfaces.

    `trigger_watch["watchlist"]` is the owner's own 112-trigger gate result;
    `news_watch["scan_list"]` is a stock a news event of the morning pass named
    (`triggered` in a book stored before row D6). Both are display
    surfaces, but the NAMES are work the owner accumulated and must survive a
    universe rebuild. Defensive about shape: these dicts are persisted and
    hydrated from Mongo, so a partial doc must degrade to "no watchlist"
    rather than raise inside the Friday block.
    """
    out: set = set()
    news = getattr(p, "news_watch", None)
    for doc, key in ((getattr(p, "trigger_watch", None), "watchlist"),
                     (news, "scan_list" if isinstance(news, dict) and "scan_list" in news else "triggered")):
        if not isinstance(doc, dict):
            continue
        names = doc.get(key)
        if isinstance(names, dict):
            names = list(names.keys())
        if not isinstance(names, (list, tuple, set)):
            continue
        out |= {str(t) for t in names if t}
    return out


def _listed_now() -> set:
    """The tradeable list in use; empty (= no check) when it cannot be read, is
    the weeks-old copy shipped with the app, or came in partial."""
    from trading.universes import load_full_universe
    from . import universe_store
    if not universe_store.tells_who_is_listed():
        return set()
    try:
        return set(load_full_universe(strict=True))
    except Exception:                                      # noqa: BLE001
        log.exception("stock list unreadable: the rebuild does not check who is still listed")
        return set()


def refresh_liquid_universe(where: str = "weekly") -> dict:
    """Rebuild the tradeable universe as the top-N names by rupee turnover.

    OWNER ORDER 2026-08-30: "No automation for weekly new batch of stocks /
    batch size also reduce to 500 from 2300+", and their pick from the
    options card: "Top 500 by liquidity/turnover, weekly, replaces the 50".

    This retires the hand-typed 50-name list of 2026-08-20 as the *source*
    of the universe — the owner no longer has to refresh it by hand, which
    was their own stated workflow and the thing that went stale ("system
    still use old stocks"). Held names always ride along, so a position can
    never fall out of its own scan universe.

    Ranked from the OHLCV store, which the Friday pull grows, so the list
    converges on a true market top-500 as the store fills. Until it does the
    list is the top of what is stored, and the journal SAYS the sample size
    rather than presenting a short list as a full 500.
    """
    from datetime import datetime as _dt

    from . import db, state
    from trading import universe_select as _us
    from trading.universe_select import DEFAULT_TARGET, select_liquid_universe

    cfg, p = state.cfg(), state.portfolio()

    def _journal(action, why, **extra):
        try:
            p.decision_journal.append(
                {"ts": _dt.utcnow().isoformat(), "action": action,
                 "why": why, **extra})
            p.save()
        except Exception:
            log.exception("universe journal failed")

    if not db.is_connected():
        _journal("UNIVERSE_BATCH_SKIPPED",
                 "Weekly liquidity universe skipped: Mongo offline, so the "
                 "OHLCV store could not be read. The previous list stands.")
        return {}
    try:
        target = int(getattr(cfg, "universe_target_size", DEFAULT_TARGET) or
                     DEFAULT_TARGET)
        # OWNER ORDER 2026-09-10, item 8: "you add keep the entire watch list
        # in new download on friday (x+watch list =2400), so some current work
        # done on watch list must be kept ... also in future i can track the n
        # see why its in watch and check many other parameter".
        #
        # THE GAP THIS CLOSES. always_include carried HELD names only, so a
        # name the trigger layer had flagged WATCH — or one the news module
        # had marked TRIGGER — dropped out of the scanned universe the moment
        # it fell below the turnover cut, taking its accumulated reasoning
        # with it. The owner watches names precisely because they are not
        # positions yet; losing them on a Friday is losing the work.
        #
        # Their clarification the same day settles the other half: "universe
        # means the stocks app will analysis for trade - do not even think or
        # touch or dlt the years data". Nothing here reads or writes stored
        # candles; this rebuilds the LIST only.
        keep = _watchlist_names(p)
        # OWNER ORDER 2026-09-16 ("add defence, shipbuilding, pharma names to
        # the scan list") meets OWNER ORDER 2026-09-24 ("update scan to
        # 1200"). Both stand: the liquidity rebuild fills the list to the
        # 1,200 target, and the names the owner put on the list BY HAND ride
        # along whatever their turnover rank — the same rule held and watched
        # names already get. Without this line the first Friday after 09-16
        # could silently drop a hand-ordered defence or pharma name that
        # ranked below the cut, and "why is HAL not scanned" would have had
        # no visible answer.
        from trading.universes import OWNER_UNIVERSE_2026_08_20 as _OWNER
        from trading.universes import fund_unit_tickers
        owner_list = set(_OWNER)
        # 2026-10-16: fund units (INF ISIN) are not stocks. NONE is ranked —
        # a held one included, or it would take one of the `target` stock
        # slots by turnover — and none rides in on the watchlist or owner
        # rule. A HELD fund unit is still CARRIED (always_include) so its
        # exits keep running, outside the ranked count.
        funds = set(fund_unit_tickers())
        held = set(p.positions.keys())
        # Row D43: the names the Dashboard's watch list shows ride along too.
        from .market_panels import dashboard_watch_names
        dash = dashboard_watch_names(p, cfg) - held
        carry = held | ((keep | owner_list) - funds)
        res = select_liquid_universe(
            db.history_tails(40), target=target,
            blocklist=getattr(cfg, "ticker_blocklist", ()) or (),
            always_include=sorted(carry), also=sorted(dash),
            exclude=funds, listed=(listed := _listed_now()))
        if weekly_step_abandoned():
            return res              # row D10: a late list never replaces a newer one
        picked = res["tickers"]
        # THE GUARD MUST READ WHAT THE STORE CONTRIBUTED, not the union.
        # Caught by test_an_empty_result_never_empties_the_universe the day
        # the owner list joined always_include (2026-09-24): with 83 names
        # always riding along, `picked` is never empty, so on a Friday when
        # Mongo answers nothing the rebuild would have REPLACED a ~1,200-name
        # universe with those 83 — the exact "emptied the universe" failure
        # this branch exists to prevent, at 83 instead of 0. "Nothing ranked"
        # = every name in the result got there by rule, none by turnover.
        ranked_by_store = [t for t in picked if t not in carry | dash]
        if not ranked_by_store:
            _journal("UNIVERSE_BATCH_FAILED",
                     "Weekly liquidity universe produced NO names — the "
                     "previous list stands rather than emptying the "
                     "universe. Store sample was "
                     f"{res.get('sample', 0)} names.")
            return res
        before = list(getattr(cfg, "custom_universe", ()) or ())
        picked_set = set(picked)
        # Row S44 review 3: in use + stored + mark is one step (state.UNIVERSE_LOCK,
        # shared with the Settings save), so neither can store over the other.
        with state.UNIVERSE_LOCK:
            cfg.custom_universe = tuple(picked)
            stored_ok = db.save_settings({"custom_universe": list(picked)})
            if db.mongo_expected():
                # Row S44 review 2: a rebuild the database did not take leaves the
                # list in use ahead of the stored one; the next Settings save then
                # writes it (and says so if that fails too). Not a read-back.
                state.UNIVERSE_UNSAVED["on"] = not stored_ok
        added = sorted(set(picked) - set(before))
        dropped = sorted(set(before) - set(picked))
        # Owner ask 2026-09-04 ("where is details for new batch"): keep the
        # whole story on the portfolio (persisted JSON + Mongo, the risk_day
        # lesson) so /scan can show it without digging through the journal.
        p.universe_batch = {
            "ts": _dt.utcnow().isoformat(), "where": where,
            "count": len(picked), "target": target,
            "sample": res["sample"], "judged": res["judged"],
            "short_by": res["short_by"],
            "skipped_thin": res["skipped_thin"],
            "skipped_illiquid": res["skipped_illiquid"],
            "skipped_fund": res.get("skipped_fund", 0),
            "skipped_unlisted": res.get("skipped_unlisted", 0), "skipped_old": res.get("skipped_old", 0),
            "listed_checked": bool(listed),
            "added": added, "dropped": dropped,
            "held_added": res.get("held_added", []),
            # Owner order 2026-09-10 item 8: which watched names were carried
            # through the rebuild, so the owner can SEE their work survived
            # rather than trusting that it did.
            "watchlist_kept": sorted(keep & picked_set),
            # The hand-ordered list (2026-09-16) is protected the same way;
            # this is how many of those names are in today's universe (all
            # of them, unless one left the tradeable file) and how many rode
            # in BELOW the turnover cut on the owner's rule alone.
            "owner_list_kept": len(owner_list & picked_set),
            "owner_list_carried": sorted(
                owner_list & set(res.get("held_added", ()))),
            # Carried = in the universe but NOT by rank, i.e. it would have
            # been dropped without the owner's rule. `picked` is already the
            # FINAL list (top-N plus always_include), so the ones added
            # outside the rank are exactly res["held_added"].
            "watchlist_carried": sorted(keep & set(res.get("held_added", ()))),
            "dashboard_kept": len(dash & picked_set),
            "dashboard_carried": sorted(dash & set(res.get("held_added", ()))),
            "held_carried": sorted(held & set(res.get("held_added", ()))),
        }
        # OWNER 2026-10-11 item 15: "when the shares are moved from the
        # universe of 1200, verify that some part do things in code, but
        # some you keep quiet". What was quiet: the per-name REASON and DATE.
        # One ledger row per move, kept on the portfolio (JSON + Mongo both
        # ways), capped at UNIVERSE_LEDGER_CAP rows.
        try:
            from trading.paper import UNIVERSE_LEDGER_CAP
            rank_of = {r["ticker"]: (i + 1, r["turnover"])
                       for i, r in enumerate(res.get("ranked") or [])}
            always_set = carry | dash
            stamp = _dt.utcnow().isoformat()
            rows = []
            for t in added:
                rk, tv = rank_of.get(t, (None, None))
                if t in always_set and rk is None:
                    why = ("held" if t in p.positions else
                           "owner list" if t in owner_list else "watchlist" if t in keep else "Dashboard watch list")
                    reason = f"carried in by rule: {why}"
                elif rk is not None:
                    reason = f"ranked {rk} of {target} by median turnover"
                else:
                    reason = "in the final list (no rank recorded)"
                rows.append({"ts": stamp, "ticker": t, "move": "in",
                             "turnover": tv, "rank": rk, "reason": reason})
            for t in dropped:
                if t in funds:
                    reason = ("a fund unit (ETF / liquid fund, ISIN INF...), "
                              "not a company share — fund units are never "
                              "scanned (2026-10-16)")
                elif t in (res.get("unlisted") or ()):
                    reason = "no longer on NSE's tradeable list"
                elif t in (res.get("old") or ()):
                    reason = "its last price is over 15 days older than the other stocks': not trading"
                elif t not in always_set:
                    reason = ("below the turnover cut (not in the top "
                              f"{target}) and not held / watched / "
                              "owner-listed")
                else:
                    reason = "left the tradeable file or blocklisted"
                rows.append({"ts": stamp, "ticker": t, "move": "out",
                             "turnover": None, "rank": None, "reason": reason})
            ledger = list(getattr(p, "universe_ledger", []) or []) + rows
            p.universe_ledger = ledger[-UNIVERSE_LEDGER_CAP:]
        except Exception:
            log.exception("universe ledger failed (batch card unaffected)")
        carried = sorted(keep & set(res.get("held_added", ())))
        kept_note = ("" if not keep else
                     f" Watchlist kept: {len(keep)} name(s), "
                     f"{len(carried)} of them carried in below the turnover "
                     f"cut so their accumulated reasoning survives.")
        note = ("" if not res["short_by"] else
                f" SHORT BY {res['short_by']}: only {res['judged']} of the "
                f"{res['sample']} stored names cleared the checks above, "
                f"so this is the top of what is stored, not a full {target}.")
        _journal("UNIVERSE_BATCH",
                 f"[{where}] Tradeable universe rebuilt by median rupee "
                 f"turnover: {len(picked)} names (target {target}). "
                 f"{len(added)} added, {len(dropped)} dropped. "
                 f"{kept_note}"
                 f"{res['skipped_thin']} skipped for thin history, "
                 f"{res['skipped_illiquid']} below the Rs "
                 f"{_us.MIN_TURNOVER / 1e7:.0f} crore entry-gate floor, "
                 f"{res.get('skipped_fund', 0)} fund unit(s) (ETF / liquid "
                 f"fund) left out — not company shares. "
                 f"{res.get('skipped_unlisted', 0)} no longer listed, {res.get('skipped_old', 0)} not trading (last price over 15 days behind)."
                 + ("" if listed else " Who is still listed was not checked: the stock list in use is old or partial.")
                 + note,
                 added=added[:25], dropped=dropped[:25],
                 sample=res["sample"], short_by=res["short_by"])
        log.info("[%s] liquidity universe: %d names (+%d/-%d)",
                 where, len(picked), len(added), len(dropped))
        return res
    except Exception as e:
        log.exception("liquidity universe refresh failed: %s", e)
        _journal("UNIVERSE_BATCH_FAILED",
                 f"Weekly liquidity universe crashed ({e}) — the previous "
                 "list stands.")
        return {}


#: OPS-03 (2026-11-27). A wall-clock cap per weekly step.
#:
#: The 2026-08-29 isolation below protects the block from a feed that CRASHES.
#: It does nothing about a feed that simply never answers: `fn()` was called
#: and waited on with no bound, so one unresponsive host held the whole block
#: and every step queued behind it never ran. Two live readings proved it was
#: still happening on 27 Nov, 58 days after the last completion:
#:   scan_universe.last_rebuild = "2026-09-30" (the stamp the LAST pre-pull
#:   step writes), and history_tickers 2233 against a universe file of 2678 —
#:   445 of the owner's own names had never had a price fetched.
#: The block is brought back every weekday when it does not finish, so it was
#: retrying and hanging again every single evening.
#:
#: A Python thread cannot be killed, so a step that overruns is ABANDONED, not
#: stopped: the block moves on. Row D10 (23 Dec 2026): the orphan reads
#: weekly_step_abandoned() at its next checkpoint, stops there and records no
#: completion; one stuck inside a single request ends when that request does.
#: The caps are therefore generous — they exist to catch a hang, never to cut
#: short honest work.
WEEKLY_STEP_TIMEOUT_S = 600.0


def weekly_step_timeout_s(label: str = "") -> float:
    """The cap for one weekly step. Env override: SB_WEEKLY_STEP_TIMEOUT_S.

    A step that carries its OWN budget gets that budget plus slack, so this
    cap can never fire before the step's own bound does.
    """
    try:
        base = float(os.environ.get("SB_WEEKLY_STEP_TIMEOUT_S",
                                    WEEKLY_STEP_TIMEOUT_S))
    except (TypeError, ValueError):
        base = WEEKLY_STEP_TIMEOUT_S
    if base <= 0:
        return 0.0                              # 0 = unbounded, as before
    own = 0.0
    if "fundamentals" in label:
        own = float(fundamentals_time_budget_s() or 0.0)
    elif "OHLCV" in label or "top-up" in label:
        try:
            own = float(os.environ.get("SB_TOPUP_BUDGET_S", "2400"))
        except (TypeError, ValueError):
            own = 2400.0
    return max(base, own + 300.0) if own else base


#: OWNER ORDER 2026-11-27, the resume tick's guards.
#:
#: Why not every 60 seconds like the save retry: a persistent outage makes a
#: rotation sit in network timeouts (up to 120 names at a 30 s timeout each),
#: so re-entering it every minute would stack timeout storms instead of
#: recovering. Five minutes, a cooldown and a per-day cap keep it to a handful
#: of honest attempts. The counters live in portfolio.rotation_report, which is
#: already mirrored to Mongo both ways, because a module variable would reset
#: on exactly the restart this is meant to survive.
RESUME_TICK_COOLDOWN_S = 600.0          # no second attempt within 10 minutes
RESUME_MAX_ATTEMPTS_PER_DAY = 3
RESUME_START_HOUR_MIN = (9, 20)         # never before the 09:20 slot itself


def _resume_state(p) -> dict:
    report = getattr(p, "rotation_report", None)
    if not isinstance(report, dict):
        report = {}
        p.rotation_report = report
    state = report.get("resume")
    if not isinstance(state, dict):
        state = {}
        report["resume"] = state
    return state


def _rotation_resume_tick() -> None:
    """Re-run an unfinished rotation while the market is still open.

    This adds NO resume logic: `catchup_scan_if_missed` and
    `rotation_progress` already re-run only the segments that did not finish,
    and `engine.scan` already skips a name the book already holds, so a
    segment that died cannot double-buy. All of this function is guards.
    """
    from datetime import datetime as _dt

    from trading.calendars import is_market_open, is_trading_day

    if not daily_enabled() or os.environ.get("SB_DISABLE_CATCHUP") == "1":
        return
    if not is_trading_day() or not is_market_open():
        # Outside the session an interrupted day still reads incomplete, so
        # without this the tick would re-run score-only scans all evening.
        return
    from .clock import ist_now, ist_today_iso
    now_ist = ist_now()
    if (now_ist.hour, now_ist.minute) < RESUME_START_HOUR_MIN:
        # Before 09:20 there is nothing to resume, and running would pre-empt
        # the real slot.
        return
    from . import state
    from .rotation_progress import complete
    try:
        p = state.portfolio()
    except Exception:
        return
    today = ist_today_iso()
    report = getattr(p, "rotation_report", None) or {}
    daily_rec = report.get("daily")
    if (now_ist.hour, now_ist.minute) >= AFTERNOON_CUTOFF:
        # Row S31 (review 1): past the cut-off the afternoon half only writes
        # its skip line, so it runs whatever state the morning is in.
        _afternoon_catchup_tick(p, report, now_ist, today)
    if complete(daily_rec, _DAILY_MODE_ORDER, today):
        _afternoon_catchup_tick(p, report, now_ist, today)
        return
    # Is a rotation actually owed today? Either one started and left a record,
    # or the 09:20 slot fired and stopped before its first checkpoint — which
    # is the case the owner cares about most, because a network outage stops
    # it there and leaves no record at all.
    started_today = bool(daily_rec) and daily_rec.get("date") == today
    owed = (report.get("daily_owed") or {}).get("date") == today
    if not (started_today or owed):
        _afternoon_catchup_tick(p, report, now_ist, today)
        return
    res = _resume_state(p)
    if res.get("date") != today:
        res.clear()
        res["date"] = today
    attempts = int(res.get("attempts") or 0)
    if attempts >= RESUME_MAX_ATTEMPTS_PER_DAY:
        # Row S31 (review 1): a morning that cannot finish (a segment failing
        # every try) no longer shuts the afternoon catch-up off for the day.
        _afternoon_catchup_tick(p, report, now_ist, today)
        return
    last = res.get("last")
    if last:
        try:
            if (_dt.utcnow() - _dt.fromisoformat(last)).total_seconds() < RESUME_TICK_COOLDOWN_S:
                return
        except (TypeError, ValueError):
            pass
    if _degraded_halt("resume"):
        return                                  # nothing can be bought yet: this try is not used up
    res["attempts"] = attempts + 1
    res["last"] = _dt.utcnow().isoformat()
    log.info("[resume] today's rotation is incomplete — attempt %d of %d",
             res["attempts"], RESUME_MAX_ATTEMPTS_PER_DAY)
    p.decision_journal.append({
        "ts": _dt.utcnow().isoformat(), "action": "ROTATION_RESUME",
        "attempt": res["attempts"],
        "why": (f"Today's category rotation did not finish and the market is "
                f"still open — resuming the segments that did not complete "
                f"(attempt {res['attempts']} of "
                f"{RESUME_MAX_ATTEMPTS_PER_DAY}). Segments that already "
                f"finished are left alone; a name the book already holds is "
                f"skipped."),
    })
    try:
        p.save()
    except Exception:
        # A book that cannot be saved is already halted by _degraded_halt
        # below; the save retry heals the link within a minute and the next
        # tick finds a writable book. That sequence IS "as soon as the
        # internet is back".
        log.info("[resume] book not saved yet; the save retry will heal it")
    from trading.modes import MODE_LOCK_WAIT_S
    # The resume path never parks on the mode lock: if other book work holds
    # it, standing down and trying again in five minutes is a recovery; waiting
    # indefinitely is a new way to hang.
    catchup_scan_if_missed("resume", lock_wait=MODE_LOCK_WAIT_S)


# Row S31 (owner 2026-12-21, "Until 15:00"): a 14:30 rotation lost to a restart,
# a sleep or a busy lock is run (or resumed) by the 5-minute tick from 14:35 -
# the scheduled slot itself has 14:30 - and a catch-up never starts its scans at
# or after 15:00 IST. Past the cut-off an owed afternoon rotation is journaled
# once as skipped for the day. A rotation already running at 15:00 is not cut;
# the cut-off is for starting one.
AFTERNOON_CATCHUP_FROM = (14, 35)
AFTERNOON_CUTOFF = (15, 0)
# Just under 10 minutes, so with checks exactly 5 minutes apart the tries land
# on fixed slots (14:35, 14:45, 14:55) and scheduler jitter cannot push one
# out of the window (review 1 critic: a strict 600 s against 600 s apart did).
AFTERNOON_COOLDOWN_S = 590.0


def _afternoon_catchup_tick(p, report: dict, now_ist, today: str) -> None:
    """The 14:30 half of the resume tick (called once the morning rotation
    is complete). All guards; the run itself is `_deployment_topup_scan`."""
    import threading
    from datetime import datetime as _dt

    from .rotation_progress import complete
    aft = report.get("afternoon")
    if complete(aft, _DAILY_MODE_ORDER, today):
        return
    hm = (now_ist.hour, now_ist.minute)
    if hm < AFTERNOON_CATCHUP_FROM:
        return
    started = bool(aft) and aft.get("date") == today
    stamped = (report.get("afternoon_owed") or {}).get("date") == today
    if _ROTATION_LOCK.locked():
        return                           # a rotation is running (the 14:30 slot itself, or a resume)
    res = _resume_state(p)
    if res.get("date") != today:
        res.clear()
        res["date"] = today
    ares = res.get("afternoon")
    if not isinstance(ares, dict):
        ares = {}
        res["afternoon"] = ares
    if hm >= AFTERNOON_CUTOFF:
        if not ares.get("skipped_journaled"):
            ares["skipped_journaled"] = True
            if started and isinstance(aft, dict):
                aft["status"] = "skipped_after_cutoff"     # health: not "running" all evening
            p.decision_journal.append({
                "ts": _dt.utcnow().isoformat(), "action": "ROTATION_AFTERNOON_SKIPPED",
                "started": started, "slot_fired": stamped,
                "why": ("The 14:30 category rotation "
                        + ("did not finish" if started else "did not run")
                        + " and it is past 15:00 IST, your cut-off for a catch-up, so it is "
                          "skipped for today. Exit checks run as usual; the morning "
                          "rotation tomorrow scans every category again."),
            })
            try:
                p.save()
            except Exception:
                log.info("[resume] book not saved yet; the save retry will heal it")
        return
    attempts = int(ares.get("attempts") or 0)
    if attempts >= RESUME_MAX_ATTEMPTS_PER_DAY:
        return
    last = ares.get("last")
    if last:
        try:
            if (_dt.utcnow() - _dt.fromisoformat(last)).total_seconds() < AFTERNOON_COOLDOWN_S:
                return
        except (TypeError, ValueError):
            pass
    if _degraded_halt("14:30 catch-up"):
        return                                  # nothing can be bought yet: this try is not used up
    ares["attempts"] = attempts + 1
    ares["last"] = _dt.utcnow().isoformat()
    log.info("[resume] today's 14:30 rotation %s — attempt %d of %d",
             "is incomplete" if started else "did not run",
             ares["attempts"], RESUME_MAX_ATTEMPTS_PER_DAY)
    p.decision_journal.append({
        "ts": _dt.utcnow().isoformat(), "action": "ROTATION_RESUME",
        "slot": "14:30", "attempt": ares["attempts"],
        "why": ("Today's 14:30 category rotation "
                + ("did not finish" if started else "did not run")
                + f" and it is before 15:00 IST, your cut-off, so it runs now (attempt "
                  f"{ares['attempts']} of {RESUME_MAX_ATTEMPTS_PER_DAY}). Segments that "
                  "already finished are left alone; a name the book already holds is skipped."),
    })
    try:
        p.save()
    except Exception:
        log.info("[resume] book not saved yet; the save retry will heal it")
    from trading.modes import MODE_LOCK_WAIT_S

    def _run():
        try:
            out = _deployment_topup_scan(lock_wait=MODE_LOCK_WAIT_S, where="14:30 catch-up")
        except Exception:
            log.exception("[14:30 catch-up] failed")
            return
        if out == "stood_down":
            # nothing ran (a lock stayed busy): this try does not count, and
            # the next 5-minute check may retry (review 1 critic)
            ares["attempts"] = max(0, int(ares.get("attempts") or 1) - 1)
            ares.pop("last", None)
            log.info("[14:30 catch-up] a lock stayed busy — nothing ran; the next check retries")
    threading.Thread(target=_run, daemon=True, name="afternoon-catchup").start()


# Row D10: a step that ran past its cap keeps running in its own thread (Python
# cannot stop it). It carries this flag, reads it at its next checkpoint and
# stops there; above all it never records a completion the block has moved past.
_WEEKLY_STEP = threading.local()


def weekly_step_abandoned() -> bool:
    """Was the weekly step running in THIS thread given up on? False anywhere
    else (a job run by hand, a daily job, a test)."""
    flag = getattr(_WEEKLY_STEP, "abandoned", None)
    if flag is None or not flag.is_set():
        return False
    if not getattr(_WEEKLY_STEP, "said", False):
        _WEEKLY_STEP.said = True
        log.warning("weekly sub-job %s was abandoned: it stops here and records nothing",
                    getattr(_WEEKLY_STEP, "label", "?"))
    return True


def _run_weekly_step(label: str, fn, journal) -> bool:
    """Run ONE Friday sub-job so its failure cannot take out the others.

    FIX 2026-08-29 (owner order "fix it"): every weekly sub-job used to sit
    in a SINGLE try block, so the first crash silently skipped every feed
    below it and the only trace was one DATA_REFRESH_FAILED line naming the
    OHLCV pull. Most sub-jobs already catch their own exceptions; this is
    the outer guarantee that an import error or an unexpected escape in one
    feed cannot cost the owner the other seven.

    OPS-03 2026-11-27: and now a wall-clock cap, so a feed that hangs cannot
    cost them the other seven either. See WEEKLY_STEP_TIMEOUT_S.
    """
    cap = weekly_step_timeout_s(label)
    outcome: dict = {}
    abandoned = threading.Event()

    def run():
        try:
            _WEEKLY_STEP.abandoned, _WEEKLY_STEP.label, _WEEKLY_STEP.said = abandoned, label, False
            fn()
            outcome["ok"] = True
        except Exception as e:                  # noqa: BLE001 - isolation
            outcome["error"] = e
        finally:
            _WEEKLY_STEP.abandoned = None

    try:
        if cap <= 0:
            run()
        else:
            worker = threading.Thread(target=run, name=f"weekly:{label}",
                                      daemon=True)
            worker.start()
            worker.join(cap)
            if worker.is_alive():
                abandoned.set()
                log.warning("weekly sub-job %s did not finish inside %.0fs — "
                            "abandoned so the rest of the block can run",
                            label, cap)
                journal("DATA_REFRESH_STEP_TIMEOUT",
                        f"Friday data block: {label} did not answer within "
                        f"{int(cap)}s and was given up on so the other "
                        f"weekly feeds and the price pull could go ahead. "
                        f"It stops at its next checkpoint; a step without one "
                        f"finishes late in the background. Neither can mark the "
                        f"month or this block as done. Whatever it had already stored is kept. If this "
                        f"repeats every week, that feed is the one to fix.")
                return False
        if "error" in outcome:
            raise outcome["error"]
        return bool(outcome.get("ok"))
    except Exception as e:                      # noqa: BLE001 - isolation
        log.exception("weekly sub-job %s failed: %s", label, e)
        journal("DATA_REFRESH_STEP_FAILED",
                f"Friday data block: {label} crashed ({e}) — the other "
                f"weekly feeds still ran.")
        return False
    finally:
        # 2026-10-05: each Friday feed hands its memory back before the next
        # one loads (the block's peak was 326 MiB on 09-30).
        from .memory_relief import release as release_memory
        release_memory(f"weekly {label}")


def _do_weekly_pull(eng, broker, _journal) -> int:
    """The full-universe OHLCV top-up. Returns the names still outstanding.

    Extracted from _weekly_history_topup by OPS-03 so it can run under the
    same wall-clock cap as every other weekly step. Behaviour unchanged.
    """
    _left = 0
    try:
        from datetime import date
        from trading.brokers.upstox_instruments import to_instrument_keys
        from trading.history_store import top_up_history

        from . import db
        tickers = {m["ticker"] for m in db.list_history_meta() if m.get("ticker")}
        tickers |= set(eng.portfolio.positions.keys())
        # REVIEW FIX (PR #68): the scope used to be "already stored +
        # held", so the store could never GROW — it sat at the original 191
        # names, which also starved the F3 breadth reading of the wide
        # sample it claims. The full universe file (~2,400 tradeable names)
        # is now included: tokenless since F1, one bounded request per
        # stale name, off-hours on Friday, merged one doc at a time so the
        # 512 MB box never holds more than one name's frame.
        try:
            from trading.universes import load_full_universe
            tickers |= set(load_full_universe())
        except Exception:
            log.exception("weekly top-up: universe file unreadable — "
                          "refreshing stored+held only")
        keys = to_instrument_keys(sorted(tickers))
        # BOUNDED (2026-09-11): 40 minutes, then stop and finish the block.
        # The store lacked 2,075 of the universe's names and the pull needs
        # ~1.8s each — over an hour in one go, on a box that restarts on
        # every deploy, so it never completed and everything sequenced after
        # it never ran. Each run now saves what it fetched and the next run
        # resumes; the ledger below records a real completion either way.
        basis_lines: list = []
        landed: set = set()
        summ = top_up_history(
            broker, keys,
            # a failed read is a failed name, never "no doc": a 1-year doc
            # saved in its place would truncate the history and drop its
            # share-basis stamp (row S22, review round 2)
            load_doc=lambda t: db.load_history_doc(t, strict=True),
            save_doc=_landing_save(landed),
            today=date.today(),
            time_budget_s=float(os.environ.get("SB_TOPUP_BUDGET_S", "2400")),
            normalize=_history_basis_normalizer("weekly_topup", basis_lines),
            should_stop=weekly_step_abandoned,
        )
        from . import state as _state
        _journal_basis_lines(_state.portfolio(), basis_lines, landed)
        _left = summ.get("remaining", 0)
        _failed, _no_key = summ.get("failed_tickers") or [], [t for t in sorted(tickers) if t not in keys]
        _held = set(eng.portfolio.positions)
        if weekly_step_abandoned():
            return _left            # the block has already recorded this pull as unfinished
        _journal("DATA_REFRESH_WEEKLY",
                 f"Weekly OHLCV top-up: {summ['ok']} refreshed, "
                 f"{summ['skipped_fresh']} already fresh, "
                 f"{summ['failed']} failed of {summ['total']} "
                 f"in {summ.get('elapsed_s', 0)}s."
                 + (f" STOPPED on the {summ.get('stopped')} with {_left} "
                    f"name(s) left — the next run resumes from there, and "
                    f"the names already saved stay saved."
                    if _left else " Complete.")
                 + (f" Not refreshed or not saved: {_topup_names(_failed, _held)}." if _failed else "")
                 + (f" No Upstox key today for {len(_no_key)}: {_topup_names(_no_key, _held)}." if _no_key else ""))
        log.info("[fri 16:30] weekly history top-up: %s", summ)
    except Exception as e:
        log.exception("weekly history top-up failed: %s", e)
        _journal("DATA_REFRESH_FAILED", f"Weekly OHLCV top-up crashed: {e}")
    return _left


def _weekly_history_topup() -> None:
    """Friday 16:30 IST: merge fresh candles into the Mongo OHLCV store.

    Runs with or without the daily Upstox login — historical candles are a
    public endpoint (F1 fix 2026-08-20); only a missing client object or
    Mongo offline skips, and both journal DATA_REFRESH_SKIPPED instead of
    silently doing nothing.

    ORDER (2026-08-29): journal DATA_REFRESH_WEEKLY_START, then the six
    short store-independent feeds each isolated, THEN the OHLCV pull
    (journals DATA_REFRESH_WEEKLY with the counts), then the two
    store-derived recomputes. A crashed or interrupted pull can no longer
    cost the week's FII/constituents/fundamentals/SEBI data.

    Scope of the pull = tickers already in the store, plus anything held,
    plus the full universe file (~2,400 names since PR #68 — the store
    could not grow before that). Merged one name at a time, so the 512 MB
    box never holds more than one frame."""
    from datetime import date, datetime as _dt

    from trading.calendars import is_trading_day
    if not is_trading_day():
        return          # AUDIT E: every other job checks; this one didn't
    from . import db, state
    eng = state.engine()

    def _journal(action, why):
        try:
            eng.portfolio.decision_journal.append(
                {"ts": _dt.utcnow().isoformat(), "action": action, "why": why})
            eng.portfolio.save()
        except Exception:
            pass

    # AUDIT F1 FIX (2026-08-20, owner: "fix F1"): this job used to also
    # require broker.is_connected() — but Upstox HISTORICAL candles are a
    # PUBLIC endpoint (get_daily_candles now works tokenless), so gating a
    # Friday-evening data refresh on the 03:30-dead login token skipped the
    # top-up any week the owner hadn't logged in, for no reason. Only a
    # missing broker OBJECT (no API keys configured at all) still skips,
    # because there is then no client to fetch with.
    from trading.data import history_broker
    broker = getattr(eng, "broker", None) or history_broker()
    if broker is None:
        _journal("DATA_REFRESH_SKIPPED",
                 "Weekly OHLCV top-up skipped: no Upstox client configured "
                 "(historical candles need no login, but they do need the "
                 "API client to exist — set the API keys in Render).")
        return
    if not db.is_connected():
        _journal("DATA_REFRESH_SKIPPED",
                 "Weekly OHLCV top-up skipped: Mongo offline.")
        return
    # Self-healing slot (owner order 2026-08-29: "if Friday run is not done,
    # it should run on Monday not next Friday"). Registered mon-fri now, so
    # this is the gate that keeps it weekly. Cheap: one settings read.
    due, why = weekly_block_due()
    if not due:
        log.info("[16:30] weekly data block not due — %s", why)
        return
    # FIX 2026-08-29 (owner order "fix it", after they asked "is the Friday
    # trigger captured"): the SHORT, store-independent feeds now run FIRST,
    # each isolated, BEFORE the long OHLCV pull.
    #
    # WHY: all eight sub-jobs used to run in one try block AFTER a
    # ~2,400-name top-up that takes the better part of an hour. A crash —
    # or a container restart mid-pull, which NO try block can catch —
    # silently skipped everything below it, and the weekly block has no
    # catch-up, so the miss cost a full week. Three of the eight have a
    # daily counterpart and survived that (index tail, breadth, register
    # precompute); FOUR do not (FII tide, constituents, fundamentals,
    # SEBI). Measured on the live box 2026-08-28: the store held
    # 573 of 2,428 names after two full-scope Fridays — the pull was not
    # finishing, so those five were the ones paying for it.
    _topup_remaining = 0
    _journal("DATA_REFRESH_WEEKLY_START",
             f"Weekly data block started ({why}): short feeds first, then "
             f"the full-universe OHLCV top-up.")

    # Independent of the store's freshness — cheap, so they go first and
    # are done long before anything can interrupt the pull.
    for _label, _fn in (
        ("FII tide (NSDL)", _weekly_fii_refresh),
        ("index tail", _weekly_index_refresh),
        ("sector indices", _sector_index_refresh),
        ("constituents snapshot", _monthly_constituents_snapshot),
        ("fundamentals refresh", _monthly_fundamentals_refresh),
        ("SEBI orders", _weekly_sebi_refresh),
        # OWNER 2026-11-27 ("Data is needed"): delivery + participant OI from
        # NSE's archive, which answers this host after all. Store-only, so it
        # needs nothing the pull provides and sits with the other short feeds.
        ("NSE archives", _weekly_nse_archives_refresh),
        # MOVED IN FRONT OF THE PULL 2026-09-11 (owner: "why system still
        # stucking at 49"). It used to sit AFTER the ~hour-long OHLCV pull,
        # the exact position that cost five other feeds a week each and that
        # I moved THEM out of on 2026-08-29 — and unlike its two remaining
        # post-pull neighbours it has NO daily counterpart, so a pull cut
        # short by a container restart meant the universe was never rebuilt
        # at all. Measured evidence it never ran: the live store sat at 573
        # names for twelve days while custom_universe stayed the hand-typed
        # 49. It ranks whatever the store ALREADY holds and never needed the
        # pull to have just finished, so nothing is lost by running first —
        # the list is simply one pull behind, which beats never.
        ("liquidity universe", lambda: refresh_liquid_universe("weekly")),
    ):
        _run_weekly_step(_label, _fn, _journal)

    # OPS-03: the pull is the ONE step that was not even inside
    # _run_weekly_step, so nothing bounded it but its own internal budget —
    # and that budget is checked between names, not inside one. A single
    # unresponsive request therefore held the block, and the two steps after
    # it (breadth, the register and valuation precomputes, the post-pull
    # rebuild) never ran. It now goes through the same cap as every other
    # step, set to its own budget plus slack so the cap can never fire first.
    _pulled: dict = {"remaining": 0}

    def _pull() -> None:
        _pulled["remaining"] = _do_weekly_pull(eng, broker, _journal)

    pull_ok = _run_weekly_step("OHLCV top-up", _pull, _journal)
    _topup_remaining = _pulled["remaining"]
    if not pull_ok and not _topup_remaining:
        # The pull was abandoned on the cap (or crashed) before it could say
        # how many names it still owes. The block reaches its completion
        # stamp below either way, so without this the store would be recorded
        # as finished and the block would wait a week — losing exactly the
        # resume behaviour PR #103 built. A remainder of 1 is NOT a measured
        # count; it is "unfinished", which is the only honest thing we know,
        # and it brings the block back tomorrow.
        _topup_remaining = 1

    # These two READ the store, so they can only follow the top-up. They are
    # isolated from it and from each other: a failed or partial pull still
    # leaves closes worth recomputing over, and before this fix a crashed
    # pull skipped both. Each also runs daily, so neither is a single point
    # of failure — unlike the six above.
    for _label, _fn in (
        # F3: fresh closes -> recompute the full-store breadth reading the
        # A3 gate prefers.
        ("breadth store", lambda: refresh_breadth_store("post-topup")),
        # Node 10: refresh the precomputed register view over the store.
        ("register precompute", lambda: run_register_precompute("post-topup")),
        # Item 19: the valuation records over the fresh closes.
        ("valuation precompute", lambda: run_valuation_precompute("post-topup")),
        # The universe rebuild runs a SECOND time here, now that the pull has
        # added names: the pre-pull run guarantees it happens at all, this one
        # picks up whatever the pull just landed. Idempotent — same ranking
        # over a larger store.
        ("liquidity universe (post-pull)",
         lambda: refresh_liquid_universe("post-topup")),
    ):
        _run_weekly_step(_label, _fn, _journal)

    # Completion is recorded LAST, and deliberately counts the SEQUENCE, not
    # the pull's internal result: the OHLCV top-up is incremental by nature
    # (it skips names already fresh and journals its own failures), so tying
    # the ledger to it would re-run an hour-long pull every single evening
    # whenever a handful of names failed. A block that never reaches here —
    # a crash, or a container restart mid-run — leaves no stamp, so the next
    # trading day picks it up. That is the owner's Monday rule.
    #
    # The ONE thing the ledger does take from the pull is its REMAINDER
    # (2026-09-11): the pull is now time-bounded, so "the sequence ran" and
    # "the store is full" are different facts. A remainder keeps the block
    # due tomorrow rather than in seven days, so the store fills over
    # consecutive evenings instead of needing one uninterrupted hour.
    _mark_weekly_block_done(_topup_remaining)


def _session_refresh() -> None:
    """Every `cfg.intraday_refresh_minutes` inside the session (owner order
    2026-09-10, "A - instead of 20 u can do in 30").

    Row U18: called by one of the two late looks (`_LATE_LOOK`, set on that
    look's own thread), it asks once the lock is held whether the day's close
    check is still owed - the check it was waiting behind may just have made
    it - and runs no pass if it is not.

    Updates prices, fires stops AND targets on the same clock, then checks
    the owner's resting limit orders (audit S-7, 2026-10-02 — before this
    they were only checked after the 09:20 and 14:30 scans, so an order the
    price touched at 11:00 waited hours, and above 60% deployed the 14:30
    check never ran at all). Rotation is NOT run here; it runs inside the
    scan, which is where the picks it funds come from (audit S-14).

    WHY STOPS TOO, stated because it is a real change: firing targets every
    30 minutes while stops waited for the 15:35 pass would take profits fast
    and losses slow, which is the classic way to lose money. The owner
    approved the symmetric version ("A- OK"). The -5% stop is now checked
    about thirteen times a day instead of twice, so intraday dips that used to
    recover by the close will now sell. UNTESTED live; the window judges it.

    engine.refresh() is itself gated on market hours, so this is safe to fire
    at any clock — but the job is registered in-session only so a closed
    market costs nothing.
    """
    from trading.calendars import is_market_open
    if not is_market_open():
        return
    from . import state
    from trading.modes import ModeBusy, holding_mode_lock
    # FIX 2026-10-04 (owner: "fix the 30 min exit pass too"): this used to
    # wait with NO timeout behind the 09:20 rotation's mode lock, and
    # APScheduler (max_instances 1) DROPPED every later run that fell due
    # while it waited — stop checks simply stopped for as long as the
    # rotation ran. Now: wait a short while for an ordinary holder (an owner
    # tap, one scan pass), and if a rotation still holds the lock, stand
    # down — the rotation runs the same exit pass itself between categories
    # (`_run_category_rotation`), so the check happens either way.
    # Row S30 (review 1): without a rotation running, the holder is a single
    # scan (the 5-minute Intraday pass refetching its daily panel, an owner
    # Refresh) bounded by its 10-minute price-fetch limit, so the exit pass
    # waits for it and then runs, instead of losing the whole slot after 60 s.
    # Row S30 (review 2): who holds the mode lock decides the wait, and it is
    # re-read while waiting - not the rotation lock read once. A resume or the
    # 14:30 catch-up holds the rotation lock while it prepares, WITHOUT the mode
    # lock, and may then stand down; reading that as "a rotation runs its own
    # exit pass" lost the slot. Only a rotation that holds the mode lock (and
    # so runs the exit pass before its next category) ends the wait after 60 s.
    wait = max(SESSION_EXIT_LOCK_WAIT_S, SESSION_EXIT_SCAN_WAIT_S)
    try:
        with _exit_check_mode_lock():
            if getattr(_LATE_LOOK, "on", False) and not _close_check_owed(state.cfg(), late=True):
                return
            # Owner order 2026-10-21: a split must be absorbed before any exit
            # pass of an ex-date (BLSE). With the 30-minute interval the first
            # one is the 09:20 rotation's refresh or this 09:30 pass, not 09:15
            # (EXR-03; row S21 holds an old price out until the new basis trades).
            apply_corporate_actions_job("session")
            _exit_pass_begins()
            state.engine().refresh()
            _mark_exit_pass()
    except ModeBusy:
        # NEW-03: this used to assert a rotation was running and that its own
        # exit pass covered the slot. When the holder is a stalled database
        # call rather than a rotation, both halves are false and the log was
        # the reason the freeze looked like nothing at all. The rotation runs
        # an exit pass before each category (_LAST_EXIT_PASS), so when it IS
        # the holder the slot really is covered — say which case this is
        # instead of assuming the good one.
        if _ROTATION_HOLDS_MODE["on"]:
            log.info("[session] rotation running — its own exit pass covers this slot")
        else:
            log.warning("[session] EXIT PASS SKIPPED: the mode lock is held by "
                        "something that is not a rotation after %ss — stops and "
                        "targets were NOT checked this slot", wait)
    except Exception as e:
        log.exception("session refresh failed: %s", e)
    _check_pending_orders("session")
    # Row S5 review (8 Dec): this check sells and flags (STOP_OVERDUE) every
    # 30 minutes; without a push here those lines reached the phone only if
    # they were still near the end of the journal at the next scheduled push.
    _push_phone_alerts("session")


# How long the 30-minute exit pass waits for the mode lock before standing
# down to the rotation's own exit pass. Short on purpose: anything longer
# than a single scan pass is a rotation, which checks exits itself.
SESSION_EXIT_LOCK_WAIT_S = 60.0
# Row S30 (review 1, review 2): when no rotation holds the mode lock, the exit
# pass waits this long for the holder, then runs. Sized on the 5-minute
# Intraday pass that reaches the scan's 10-minute price-fetch limit: 600 s,
# + up to 30 s for the request already running at the limit, + 30 s for the
# benchmark fetch, + the 90 s intraday-bar budget, + a minute for scoring =
# 810 s. Waiting less skipped the slot (next check 30 minutes later), so stops
# went an hour unchecked behind one slow scan. NOT bounded (review 3): the
# news call each scored name makes (Intraday weights the catalyst 10%) - on a
# network where Yahoo stalls but Upstox answers, a pass can outlast 810 s and
# the check then stands down with its warning (a known limit in the record).
SESSION_EXIT_SCAN_WAIT_S = 810.0
# How often the waiting exit check looks again at who holds the lock.
SESSION_EXIT_POLL_S = 5.0
# True while _run_category_rotation, or the owner's strategy batch
# (web/strategy_batch.py, review 3), holds the mode lock: both run the exit
# pass themselves before each category. The rotation LOCK alone does not say
# that: a resume or catch-up holds it while it prepares, then may stand down.
_ROTATION_HOLDS_MODE: dict = {"on": False}
_LAST_EXIT_PASS: dict = {"t": None}


@contextmanager
def _exit_check_mode_lock():
    """Row S30 (review 2): the mode lock for the 30-minute exit check. Waits up
    to SESSION_EXIT_SCAN_WAIT_S for a single holder; stands down after
    SESSION_EXIT_LOCK_WAIT_S only while a rotation holds the lock (it runs the
    same exit pass itself). The holder is looked at again every
    SESSION_EXIT_POLL_S, so a rotation that starts or ends mid-wait counts.
    Raises ModeBusy when it stands down."""
    from trading.modes import MODE_LOCK, ModeBusy
    start = time.monotonic()
    while True:
        waited = time.monotonic() - start
        rotation = bool(_ROTATION_HOLDS_MODE["on"])
        limit = (SESSION_EXIT_LOCK_WAIT_S if rotation
                 else max(SESSION_EXIT_LOCK_WAIT_S, SESSION_EXIT_SCAN_WAIT_S))
        left = limit - waited
        if left <= 0:
            raise ModeBusy("a rotation holds the mode lock" if rotation
                           else "the mode lock stayed busy")
        if MODE_LOCK.acquire(timeout=min(SESSION_EXIT_POLL_S, left)):
            break
    try:
        yield
    finally:
        MODE_LOCK.release()


def _exit_pass_begins() -> None:
    """Row U18: note the IST minute an exit pass starts, for _close_check_owed."""
    try:
        from .clock import ist_now
        _LAST_EXIT_PASS["begins"] = ist_now()
    except Exception:
        _LAST_EXIT_PASS["begins"] = None


def _mark_exit_pass() -> None:
    _LAST_EXIT_PASS["t"] = time.monotonic()
    # Row U18: when the pass that just ended began (IST)
    _LAST_EXIT_PASS["began"] = _LAST_EXIT_PASS.pop("begins", None)


# Row U18: set on the thread of a late look (15:23, 15:27) while it runs the
# exit check, so that check runs a pass only if the close check is still owed.
_LATE_LOOK = threading.local()


def _close_check_owed(cfg, now=None, eng=None, late=False) -> bool:
    """Row U18 ("stop judged on the close", a switch that starts off): from
    15:15 IST the day's close check is owed until one exit pass has BEGUN
    inside 15:15-15:30 and judged a covered holding's stop. With the switch
    off this is always False, so nothing changes. Why: the 15:20 check stands
    down behind a running rotation, and the rotation's own exit pass was due
    only every 30 minutes - with the switch on that could leave a Momentum
    stop unjudged for the day (it is then sold next morning on the day's
    close, row S5).

    A pass that began in the window but judged NO covered stop though the
    book holds one (no quotes came back, or the one sale was refused) is not
    the close check: it stays owed. `late` (the 15:23 and 15:27 looks) also
    counts it owed while ANY covered holding is left unjudged (one name had no
    price at 15:20); the rotation does not, so one name without a price does
    not cost it a pass before every category once another was judged.
    COST, stated in the record: while NO covered stop can be judged (no
    quotes), a rotation inside the window runs an exit pass before each of its
    remaining categories and one at its end - at most six short passes, all
    before 15:30. Never raises."""
    try:
        from trading import stop_on_close as soc
        if not soc.enabled(cfg):
            return False
        if now is None:
            from .clock import ist_now
            now = ist_now()
        if not soc.is_close_check(now):
            return False
        began = _LAST_EXIT_PASS.get("began")
        if not (began is not None and began.date() == now.date() and soc.is_close_check(began)):
            return True
        if eng is None:
            from . import state
            eng = state.engine()
        done = eng.close_check_state()
        return bool(done["left"]) and (late or not done["judged"])
    except Exception:
        return False


def _close_check_catchup() -> None:
    """Row U18: at 15:23 and 15:27 IST, run the exit check once more when the
    day's close check is still owed (`_close_check_owed`). With the switch off
    it is never owed and this returns at once. The check itself is the same
    `_session_refresh` as every 30-minute slot (same lock wait, same stand-down
    behind a rotation, which then runs the owed check itself); it asks again
    once it holds the lock, so a check it waited behind is not run twice.
    Never raises."""
    try:
        from . import state
        if not _close_check_owed(state.cfg(), late=True):
            return
    except Exception:
        log.exception("close-check catch-up could not read its state")
        return
    _LATE_LOOK.on = True                   # the check asks again once it holds the lock
    try:
        _session_refresh()
    finally:
        _LATE_LOOK.on = False


def _exit_pass_due(cfg) -> bool:
    """True when the last in-session exit pass is at least one refresh
    interval old (or none has run since this process started)."""
    last = _LAST_EXIT_PASS["t"]
    if last is None:
        return True
    mins = max(5, int(getattr(cfg, "intraday_refresh_minutes", 30) or 30))
    return (time.monotonic() - last) >= mins * 60


def _rotation_exit_pass(eng, where: str) -> None:
    """The exit pass a rotation runs itself while it holds the mode lock (the
    30-minute checks stand down behind it). Never raises."""
    try:
        # row S7 review: the 30-minute checks stand down while a
        # rotation runs, so it asks NSE itself (one bounded call,
        # nothing once today's list is held); refresh() applies it
        ask_nse_before_exit_check(where)
        _exit_pass_begins()
        eng.refresh()
        _mark_exit_pass()
    except Exception:
        log.exception("[%s] exit pass inside the rotation failed", where)


def _run_category_rotation(eng, cfg, where: str, lock_wait=None) -> list:
    """Scan every category in `_DAILY_MODE_ORDER` under ONE held mode lock,
    restoring the owner's mode at the end. Shared by 09:20 and 14:30.

    Exit checks keep running during the rotation (owner order 2026-10-04):
    before each category pass, inside market hours, if the last exit pass
    is a refresh interval old, `engine.refresh()` runs here. It reads each
    position's OWN category rules (`engine._exit_cfg`), never the shared
    cfg.mode the rotation is flipping, so running it mid-rotation is safe.
    Caller holds `_ROTATION_LOCK`."""
    from trading import entry_rules
    from trading.calendars import is_market_open
    from trading.modes import MODE_LOCK
    from .memory_relief import release as release_memory
    summary: list = []
    # Owner 2026-10-21 ("how do i know its blocked"): every pass is recorded
    # on portfolio.rotation_report and ONE ROTATION_SUMMARY line is journaled
    # (pushed to the phone) when the loop ends — web/why_no_buy.py.
    from .clock import ist_today_iso
    from . import why_no_buy as wnb
    from . import rotation_progress as progress
    live = is_market_open()
    previous = (getattr(eng.portfolio, "rotation_report", None) or {}).get("daily")
    if where == "09:20" and progress.complete(
            previous, _DAILY_MODE_ORDER, ist_today_iso(), live=live):
        return ["daily rotation already complete"]
    rot = progress.begin(eng.portfolio, where, ist_today_iso(), _DAILY_MODE_ORDER, live)
    # AUDIT S-6 (2026-10-02): the lock is held for the WHOLE rotation,
    # restore included. Releasing it between passes left cfg.mode on the
    # previous pass's category, so an owner buy that slipped in between read
    # (and restored) the wrong preset. Owner web actions wait up to 30 s and
    # then say a scan is running.
    # OWNER ORDER 2026-11-27: the scheduled 09:20 and 14:30 slots still wait
    # as long as it takes — they own their slot. The resume tick passes a
    # wait, because a resume thread parked here indefinitely behind other
    # book work is a new way to hang, not a recovery.
    if lock_wait is None:
        MODE_LOCK.acquire()
    elif not MODE_LOCK.acquire(timeout=float(lock_wait)):
        log.info("[%s] mode lock busy after %.0fs — standing down", where,
                 float(lock_wait))
        return [f"{where}: another scan holds the mode lock — standing down"]
    _ROTATION_HOLDS_MODE["on"] = True     # row S30 review 2: read by the exit check
    original_mode = getattr(cfg, "mode", "swing")
    try:
        if not progress.checkpoint(eng.portfolio, rot):
            return ["rotation stopped: progress save not acknowledged"]
        for m in _DAILY_MODE_ORDER:
            if progress.done(rot, m, live=live):
                summary.append(f"{m}=already completed")
                continue
            # row U18 (switch, default off: never owed): or the day's close
            # check is still owed
            if is_market_open() and (_exit_pass_due(cfg) or _close_check_owed(cfg, eng=eng)):
                _rotation_exit_pass(eng, where)
            j0 = len(eng.portfolio.decision_journal)
            try:
                cfg.mode = m
                cfg.apply_mode_preset()
                pass_live = is_market_open()
                res = eng.scan()
                summary.append(f"{m}={len(res.opened)} opened/{len(res.skipped)} skipped")
                try:
                    rot["passes"][m] = wnb.pass_record(
                        m, res, eng.portfolio.decision_journal[j0:],
                        entry_rules.floor_of(cfg),
                        getattr(eng.portfolio, "breadth_today", None))
                    rot["passes"][m].update(completed=True,
                                            live=pass_live and is_market_open())
                except Exception:
                    log.exception("[%s] why-no-buy record for %s failed", where, m)
                    rot["passes"][m] = wnb.failed_record(m, "category result could not be recorded")
                # OWNER 2026-10-11 item 28: the watchlist capture is taken
                # RIGHT AFTER the momentum pass, while scan_matrix /
                # last_scan_skipped / last_scan_opened still hold THAT pass —
                # at the end of the rotation they hold positional's, and a
                # capture taken there mixed two passes (found by the
                # positions/reports agent 2026-10-12). Never raises.
                if m == "nifty200_momentum":
                    _capture_watchlist(eng, cfg, where)
                from . import new_strategy
                new_strategy.capture(eng)       # rows A20 / A21; never raises
            except Exception as e:
                log.exception("[%s] scan for mode=%s failed: %s", where, m, e)
                summary.append(f"{m}=error")
                rot["passes"][m] = wnb.failed_record(m, f"{type(e).__name__}: {str(e)[:120]}")
                # Silent dead mornings are forbidden: the failure goes into the
                # journal so the dashboard trigger card SHOWS it the same day.
                try:
                    from datetime import datetime as _dt
                    eng.portfolio.decision_journal.append({
                        "ts": _dt.utcnow().isoformat(), "action": "SCAN_FAILED",
                        "mode": m,
                        "err": f"{type(e).__name__}: {str(e)[:120]}",
                        "why": f"{where} scan pass failed — check Upstox login/data.",
                    })
                    eng.portfolio.save()
                except Exception:
                    pass
            finally:
                # 512 MB guard: drop each mode's OHLCV panels before the next
                # mode downloads its own — and hand the freed pages back to
                # the OS (2026-10-05: gc alone left the process holding
                # 353-494 MiB after a rotation; see web/memory_relief.py).
                release_memory(f"{where} {m}")
            if not progress.checkpoint(eng.portfolio, rot):
                return summary + ["rotation stopped: progress save not acknowledged"]
        _record_rotation(eng, rot)
    finally:
        # AUDIT FIX C3: the restore is in a finally — an escape mid-loop
        # used to leave cfg.mode stuck on whatever mode the loop died in.
        try:
            cfg.mode = original_mode
            cfg.apply_mode_preset()
        finally:
            # Row U18 (switch, default off: never owed): the 15:20 check stood
            # down behind this rotation, and the check above runs only BEFORE
            # a category. A close check still owed when the rotation ends -
            # after its last category, or stopped early - runs here, while the
            # lock is still held (an exit pass reads each holding's own
            # segment rules, never cfg.mode).
            try:
                if is_market_open() and _close_check_owed(cfg, eng=eng):
                    _rotation_exit_pass(eng, where)
            except Exception:
                log.exception("[%s] owed close check after the rotation failed", where)
            _ROTATION_HOLDS_MODE["on"] = False
            MODE_LOCK.release()
    return summary


def _record_rotation(eng, rot: dict) -> None:
    """Store the rotation record and journal the ROTATION_SUMMARY line.
    Never raises — a failure here must not cost the scan."""
    from datetime import datetime as _dt
    from . import why_no_buy as wnb
    try:
        from . import rotation_progress as progress
        rot["status"] = "complete" if all(
            progress.done(rot, m, live=rot.get("phase") == "live")
            for m in rot["order"]) else "partial"
        rot["finished"] = _dt.utcnow().isoformat()
        rot["opened_total"] = sum(int(r.get("opened") or 0) for r in rot["passes"].values())
        text = wnb.summary_text(rot)
        eng.portfolio.rotation_report = wnb.add_rotation(
            getattr(eng.portfolio, "rotation_report", None), rot)
        eng.portfolio.decision_journal.append({
            "ts": rot["finished"], "action": "ROTATION_SUMMARY",
            "where": rot["where"], "opened_total": rot["opened_total"],
            "categories": {m: wnb.stopped_by(r) for m, r in rot["passes"].items()},
            "why": text,
        })
        progress.checkpoint(eng.portfolio, rot)
    except Exception:
        log.exception("[%s] rotation record failed", rot.get("where"))


def _capture_watchlist(eng, cfg, where: str) -> dict:
    """Owner item 28 — one dated watchlist capture per rotation, taken right
    after the momentum pass (web/watchlist_capture.py, bounded). Journals
    WATCHLIST_CAPTURED or WATCHLIST_CAPTURE_FAILED so an empty Reports
    card is never a mystery. Returns the capture result (tests)."""
    from datetime import datetime as _dt
    res: dict = {}
    try:
        from . import db
        from .watchlist_capture import capture
        try:
            res = capture(eng.portfolio, cfg, _dt.utcnow(), db_module=db,
                          state_dir=getattr(cfg, "state_dir", None)) or {}
            action = "WATCHLIST_CAPTURED" if res.get("ok") else "WATCHLIST_CAPTURE_FAILED"
            why = (f"[{where}] {res.get('n_rows', 0)} rows captured at "
                   f"{res.get('ts') or '?'} · mongo={'yes' if res.get('mongo') else 'no'}"
                   f" · csv={'yes' if res.get('csv') else 'no'}"
                   + (f" · {res.get('error')}" if res.get("error") else "")
                   + (f" · {res.get('note')}" if res.get("note") else ""))
        except Exception as e:                           # noqa: BLE001
            log.exception("[%s] watchlist capture crashed", where)
            res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            action, why = "WATCHLIST_CAPTURE_FAILED", f"[{where}] {res['error']}"
        eng.portfolio.decision_journal.append(
            {"ts": _dt.utcnow().isoformat(), "action": action, "why": why,
             "n_rows": res.get("n_rows", 0)})
        eng.portfolio.save()
    except Exception:
        log.exception("[%s] watchlist capture journal failed", where)
    # No memory_relief.release() here on purpose: the capture is a few
    # hundred small dicts, the last category pass already released, and the
    # rotation pins count exactly one release per category (CI red on
    # 5181c89 when this had its own release).
    return res


def _eod_refresh() -> None:
    """15:35 IST: mark all positions and journal HOLD decisions.

    NOTE since 2026-09-10: this runs five minutes AFTER the close, so it no
    longer fires exits — engine.refresh() marks only outside 09:15-15:30.
    Exits moved to _session_refresh, inside the session, where a fill is a
    price that could actually have been got. The pass still marks the book,
    keeps the equity curve, and carries the two index refreshes below.
    """
    from trading.calendars import is_trading_day
    if not is_trading_day():
        return
    from . import state
    from trading.modes import holding_mode_lock
    try:
        with holding_mode_lock():           # audit S-6
            state.engine().refresh()
        log.info("[15:35] EOD refresh done")
    except Exception as e:
        log.exception("EOD refresh failed: %s", e)
    # OWNER FAULT REPORT 2026-08-30 ("grey line = stored shape to 27 Aug —
    # still it show old data"). The index tail refreshed DAILY, but only at
    # 09:20 — BEFORE the market opens — so it could only ever reach the
    # PREVIOUS day's close. Today's close waited until tomorrow morning, and
    # Friday's until Monday. CORRECTION 2026-12-01: at 15:35 Upstox has
    # normally NOT published today's daily bar yet (measured: still absent at
    # 21:35 IST), so this run usually finds nothing; _evening_close_refresh
    # asks again hourly until 23:40, and 09:20 stays the catch-up.
    # Isolated: a failed index pull must never cost the exit pass above.
    try:
        _weekly_index_refresh()
    except Exception:
        log.exception("index refresh failed after the close")
    try:
        _sector_index_refresh()
    except Exception:
        log.exception("sector refresh failed after the close")
    # VALFIX 2026-10-21: today's 1.30pm USD/INR reference rate and today's
    # bond close land here; isolated like the two refreshes above.
    try:
        _macro_feeds_refresh()
    except Exception:
        log.exception("macro feeds failed after the close")
    # VALFIX batch 3: FRED + NSE sector P/E, same slot, isolated
    try:
        _market_feeds_refresh()
    except Exception:
        log.exception("market feeds failed after the close")
    _push_phone_alerts("15:35")


_ROTATION_LOCK = threading.Lock()
_CATCHUP_LOCK = threading.Lock()


def _settings_unread(where: str) -> bool:
    """The last start could not read the owner's settings: they are read again here, and
    until that works nothing new is bought. Stops and other exits go on."""
    from . import state
    if state.settings_ready():
        return False
    log.error("[%s] stored settings not read since the start; no new buys", where)
    state.say_settings_unread(state.portfolio(), where)
    return True


def _degraded_halt(where: str) -> bool:
    """Retry a blocked checkpoint before deciding whether this pass must halt.

    Warning deduplication must never suppress recovery. Keep the mode lock:
    scans also mutate shared configuration and evidence outside the book lock.
    A busy scan defers this attempt without touching the book or its journal.
    """
    from datetime import datetime as _dt
    from trading.modes import ModeBusy, holding_mode_lock
    from . import state

    state.db.is_connected()
    p = state.portfolio()
    if not state.mongo_degraded() and not p.save_error:
        return _settings_unread(where)
    try:
        with holding_mode_lock(timeout=0):
            state.heal_after_reconnect()
            p = state.portfolio()
            if not state.mongo_degraded() and not p.save_error:
                return _settings_unread(where)
            if state.db.recovered_pending():
                log.warning("[%s] Portfolio recovery unresolved; new buys remain paused", where)
                return True
            with p._lock:
                today = _dt.utcnow().date().isoformat()
                if not any(e.get("action") == "MONGO_OFFLINE_HALT"
                           and str(e.get("ts", "")).startswith(today)
                           for e in p.decision_journal[-100:]):
                    p.decision_journal.append({
                        "ts": _dt.utcnow().isoformat(), "action": "MONGO_OFFLINE_HALT",
                        "why": (f"[{where}] Portfolio save is unavailable, unconfirmed or refused — "
                                "new buys paused until an acknowledged save. Protective exits and retries remain active."),
                        "reason": p.entry_block_reason() or state.db.portfolio_entry_block_reason(),
                    })
                # Retry even when this day's warning came from an older process.
                p.save()
            # A truthy return or a database ping alone is not an acknowledgement.
            if not state.mongo_degraded() and not p.save_error:
                log.info("[%s] Portfolio save confirmed; entry checks may proceed", where)
                return _settings_unread(where)
    except ModeBusy:
        log.info("[%s] Portfolio save retry deferred by active work; new buys remain paused", where)
        return True
    except Exception:
        log.exception("[%s] Portfolio recovery save failed; new buys remain paused", where)
        return True
    log.error("[%s] Portfolio save not confirmed — scan entries halted", where)
    return True


def _portfolio_save_retry() -> None:
    """Never trade or fetch quotes. Defer behind active book operations."""
    from trading.modes import ModeBusy, holding_mode_lock
    from . import state
    try:
        with holding_mode_lock(timeout=0):
            state.db.is_connected()
            state.heal_after_reconnect()
            p = state.portfolio()
            if state.db.recovered_pending():
                return  # unresolved recovery must never be overwritten by retry
            if p.save_error or state.mongo_degraded() or p.validation_pending:
                p.save()
            state.replay_journal_spill(p)
    except ModeBusy:
        return
    except Exception:
        log.exception("Portfolio save retry failed; entries remain blocked")
    # what the last start could not read; asked for without the lock an exit check needs
    from . import universe_store
    if state.settings_ready() and universe_store.STATUS.get("unread"):
        universe_store.restore()                    # the stock list of the last fetch
    from . import new_strategy
    new_strategy.retry()                            # rows A20 / A21; never raises


def _daily_multi_mode_scan(lock_wait=None) -> None:
    """Once a day at 09:20 IST: scan in each mode and open whatever passes.

    Target: 60-70% capital deployed across the week. Each scan is fully
    gated by the engine's risk controls, so this only opens picks that
    pass score + timing + correlation + drawdown + liquidity + earnings
    blackouts. Aborted modes (e.g. blacklisted regime) are skipped silently.
    """
    from . import state
    eng = state.engine()
    cfg = state.cfg()
    from trading.calendars import is_trading_day
    if not is_trading_day():
        log.info("[09:20] NSE holiday — daily scan skipped")
        return
    # OWNER ORDER 2026-11-27: stamp that the slot fired and a rotation is OWED
    # before anything can stop us. On a network outage the rotation halts
    # before its first checkpoint, so without this there is no record for
    # today at all and the resume tick could not tell that work was due —
    # exactly the case the owner asked about.
    try:
        from .clock import ist_today_iso as _today
        report = getattr(eng.portfolio, "rotation_report", None)
        if not isinstance(report, dict):
            report = {}
            eng.portfolio.rotation_report = report
        report["daily_owed"] = {"date": _today(), "slot": "09:20"}
    except Exception:
        log.exception("[09:20] could not stamp the rotation as owed")
    if _degraded_halt("09:20"):
        if not state.SETTINGS_READ["ok"]:
            _session_refresh()                      # the first exit check of the day is the rotation's; without one it is made here
        return
    # AUDIT FIX C3: the startup/login catch-up thread and the 09:20 cron
    # could run this concurrently — two loops fighting over cfg.mode,
    # double entries, double journals. One at a time, second one skips.
    if not _ROTATION_LOCK.acquire(blocking=False):
        log.warning("[09:20] another multi-mode scan is already running — skipped")
        return
    try:
        from .clock import ist_today_iso
        from .rotation_progress import complete
        if complete((getattr(eng.portfolio, "rotation_report", None) or {}).get("daily"),
                    _DAILY_MODE_ORDER, ist_today_iso()):
            return
        log.info("[09:20] Daily multi-mode scan starting (target 60-70%% deployed)")
        # Owner order 2026-10-21 (the BLSE split): the ex-date adjuster runs
        # FIRST — before the top-up merges adjusted bars and before any exit
        # pass compares an adjusted quote with an unadjusted entry.
        apply_corporate_actions_job("09:20")
        # OWNER ORDER 2026-10-02 (audit item 8): fresh bars FIRST. The top-up
        # used to run after the passes below, so they scored on bars one trading
        # day stale. Normally 08:30 already did it and this is one settings read.
        try:
            _topup_once_today("09:20")
        except Exception:
            log.exception("daily top-up failed before the scan")
        # F3: refresh the full-store breadth reading BEFORE the scans, so the A3
        # gate judges today's entries on ~2,700 names instead of the day's
        # ~50-name bucket. Isolated — a failure leaves the previous reading and
        # the gate's bucket fallback intact, and can never stop the scan.
        try:
            refresh_breadth_store("09:20")
        except Exception:
            log.exception("breadth refresh failed before daily scan")
        # OWNER FAULT REPORT 2026-08-26 ("still on sensex and all, it show
        # 7 august"): the index tail was wired WEEKLY (Friday 16:30) on a
        # Sunday — so no run had ever happened and every page read the CSV
        # frozen at its commit date. The refresh is idempotent and cheap
        # (4 public candle calls, only dates past the newest held row), so it
        # now runs DAILY here and at boot catch-up; Friday keeps its slot.
        try:
            _weekly_index_refresh()
        except Exception:
            log.exception("index refresh failed before daily scan")
        try:
            _sector_index_refresh()
        except Exception:
            log.exception("sector refresh failed before daily scan")
        summary = _run_category_rotation(eng, cfg, "09:20", lock_wait=lock_wait)
    except Exception as e:
        log.exception("[09:20] daily rotation failed")
        from datetime import datetime as _dt
        eng.portfolio.decision_journal.append({
            "ts": _dt.utcnow().isoformat(), "action": "SCAN_FAILED",
            "why": "Daily rotation preparation or execution failed; catch-up remains required.",
            "err": f"{type(e).__name__}: {str(e)[:120]}",
        })
        try:
            eng.portfolio.save()
        except Exception:
            log.exception("[09:20] could not save scan failure")
        return
    finally:
        _ROTATION_LOCK.release()
    if ((getattr(eng.portfolio, "rotation_report", None) or {}).get("active") or {}).get("status") == "save_failed":
        return
    _check_pending_orders("post-scan")
    # Valuation macro feeds (display only) AFTER the rotation — reviewer
    # defect 6 (2026-10-21): their legs run in series with 30 s timeouts
    # each (RBI bond list, ~6 Upstox candle calls, the RBI home page), so
    # ahead of the scan a hanging RBI or Upstox could hold it back 4-5 min.
    try:
        _macro_feeds_refresh()
    except Exception:
        log.exception("macro feeds failed after daily scan")
    # VALFIX batch 3: FRED + NSE sector P/E, same slot (after the rotation)
    try:
        _market_feeds_refresh()
    except Exception:
        log.exception("market feeds failed after daily scan")
    # The daily store top-up ("all fresh", owner order 2026-08-20) now runs
    # BEFORE the scans above (audit item 8, 2026-10-02).
    # 2026-10-05: the trigger layer loads its panels on top of whatever the
    # rotation left resident — that is what tipped the box over 512 MiB at
    # 10:09 IST. Give the memory back first, and again after.
    from .memory_relief import release as release_memory
    release_memory("09:20 before trigger layer")
    run_trigger_layer("09:20")
    release_memory("09:20 after trigger layer")
    _push_phone_alerts("09:20")
    log.info("[09:20] Daily multi-mode scan complete: %s", " · ".join(summary))


TOPUP_REPORT_KEY = "daily_topup_report"
TOPUP_RETRY_LIMIT_S = 300.0


def _topup_names(names, held, limit: int = 20) -> str:
    """'HELD: A, B; C, D and 5 more' - the holdings first, by name."""
    h = [t for t in names if t in held]
    rest = [t for t in names if t not in held]
    s = lambda xs: ", ".join(str(t).replace(".NS", "") for t in xs[:limit]) + (      # noqa: E731
        f" and {len(xs) - limit} more" if len(xs) > limit else "")
    return "; ".join(x for x in (f"HELD: {s(h)}" if h else "", s(rest) if rest else "") if x)


def _merged_topup_report(rep: dict, before) -> dict:
    """The second try fills in the morning's report, it does not replace it: what
    the first run did not reach is still not reached (row D27, review)."""
    old = dict(before or {})
    if not rep["retry"] or old.get("day") != rep["day"]:
        return rep
    old.update(retry=True, at=rep["at"], failed=rep["failed"], no_key=rep["no_key"],
               refreshed=int(old.get("refreshed") or 0) + rep["refreshed"], fresh=int(old.get("fresh") or 0) + rep["fresh"],
               second_try={k: rep[k] for k in ("asked", "refreshed", "fresh")})
    return old


def _daily_universe_topup(only=None, second_try_follows: bool = False) -> bool:
    """Merge fresh daily candles into the Mongo store for the scanned
    universe + held names, so the 09:20 scan reads yesterday's close from the
    store instead of the network. Runs at 08:30 and, if that did not
    complete, first thing in the 09:20 job (audit item 8, 2026-10-02 — it
    used to run AFTER the scans, a day late). Daily counterpart of the Friday job; skips names already
    fresh to yesterday. Only runs when a custom universe is set — the
    rotating full-NSE mode keeps the weekly cadence.

    SCALE, truth-passed 2026-09-24: this used to say "bounded to ~50 names".
    Since the liquidity rebuild (2026-08-30, target 1,200 since 2026-09-10)
    writes the scanned list into cfg.custom_universe, this pass covers up to
    ~1,200 names, one Upstox fetch each (~1.8 s), so ~35 minutes on a full
    day. It is TIME, not memory — each name is loaded, merged and saved
    before the next, so the working set stays one frame deep. Since row S30
    (owner 2026-12-21) one run stops at DAILY_TOPUP_LIMIT_S (25 minutes):
    held names go first (those the last run left out at their head), then the
    breadth gate's study panel, then the other names the last run left out,
    then the rest; the names not reached are named in the journal. It is also
    load-bearing: fetch_daily treats a stored doc older than
    data.STORE_MAX_AGE_DAYS as stale and falls back to the network, which is
    capped at MAX_NETWORK_FALLBACK names per scan — without this pass the
    scan would journal SCAN_COVERAGE_SHORT every day between Fridays."""
    from datetime import date, datetime as _dt

    from . import db, state
    cfg = state.cfg()
    custom = tuple(getattr(cfg, "custom_universe", ()) or ())
    if not custom:
        return False
    eng = state.engine()
    from trading.data import history_broker
    broker = getattr(eng, "broker", None) or history_broker()
    if broker is None or not db.is_connected():
        log.info("[daily-topup] skipped: %s",
                 "no Upstox client" if broker is None else "Mongo offline")
        return False
    try:
        from trading.brokers.upstox_instruments import to_instrument_keys
        from trading.history_store import top_up_history
        # 2026-10-16: the breadth gate reads the 191-name study panel, so
        # those names are kept fresh every day whatever the scan list holds.
        from trading.breadth import study_panel
        held = sorted(eng.portfolio.positions.keys())
        scope = set(custom) | set(held) | set(study_panel())
        # Row S30 (owner 2026-12-21: the morning top-up at most 25 minutes):
        # held names first (those the last run's limit left out at their
        # head), then the study panel, then the other names it left out, then
        # the rest (review 1: a cut HELD name went back to its alphabetical
        # place and was cut again every morning).
        carry = [t for t in _topup_carry() if t in scope]
        held_set = set(held)
        # then the study panel the breadth gate reads (review 1: behind the
        # carry, its alphabetical tail went a day stale on alternate mornings)
        names = list(dict.fromkeys([t for t in carry if t in held_set] + held
                                   + sorted(study_panel()) + carry + sorted(scope)))
        if only is not None:                    # row D27: the one retry of this morning's failures
            names = [t for t in names if t in set(only)]
        limit = DAILY_TOPUP_LIMIT_S if only is None else TOPUP_RETRY_LIMIT_S
        keys = to_instrument_keys(names)
        no_key = [t for t in names if t not in keys]
        basis_lines: list = []
        landed: set = set()
        summ = top_up_history(
            broker, keys,
            # a failed read is a failed name, never "no doc": a 1-year doc
            # saved in its place would truncate the history and drop its
            # share-basis stamp (row S22, review round 2)
            load_doc=lambda t: db.load_history_doc(t, strict=True),
            save_doc=_landing_save(landed),
            today=date.today(),
            fresh_within_days=1,
            time_budget_s=limit,
            normalize=_history_basis_normalizer("daily_topup", basis_lines),
        )
        _journal_basis_lines(eng.portfolio, basis_lines, landed)
        log.info("[daily-topup] custom universe: %s", summ)
        left = list(summ.get("remaining_tickers") or [])
        failed = list(summ.get("failed_tickers") or [])
        _save_topup_carry(left if only is None else list(dict.fromkeys(carry + left)))
        from trading.corporate_actions import recent_sessions
        due = next((d for d in recent_sessions(date.today(), 2) if d < date.today().isoformat()), "")
        got_to = str(summ.get("prices_to") or "")
        _save_topup_report({
            "day": date.today().isoformat(), "at": _dt.utcnow().isoformat(), "retry": only is not None,
            # the day most of the stocks' Upstox prices really reach, and the
            # last session that was over when this ran
            "prices_to": got_to, "prices_due": due,
            "asked": len(names), "refreshed": summ.get("ok", 0), "fresh": summ.get("skipped_fresh", 0),
            "failed": failed + (left if only is not None else []), "no_key": no_key,
            "not_reached": len(left) if only is None else 0})
        stopped = summ.get("stopped") == "time_budget" and left
        late, bad_bars = bool(got_to and due and got_to < due), summ.get("refused_bars") or {}
        if summ.get("failed") or stopped or no_key or late or bad_bars or only is not None:
            what = "Daily top-up for the custom universe" if only is None else "Daily top-up, second try of the names that failed"
            why = (f"{what}: {summ.get('ok', 0)} "
                   f"refreshed, {summ.get('skipped_fresh', 0)} already fresh, "
                   f"{summ.get('failed', 0)} FAILED of {summ.get('total', 0)}.")
            if failed:
                why += (f" Not refreshed or not saved: {_topup_names(failed, held_set)}."
                        + (" They are asked once more before the 09:20 scan, for about five minutes at most."
                           if second_try_follows else ""))
            if bad_bars:
                why += (f" {sum(map(len, bad_bars.values()))} impossible bar(s) refused, the stored ones kept: "
                        + ", ".join(f"{str(t).replace('.NS', '')} {b[-1][0]} ({b[-1][1]})" for t, b in list(bad_bars.items())[:10]) + ".")
            if late:
                why += f" Upstox's prices stop at {got_to}: the day {due} is not there yet."
            if no_key:
                why += (f" {len(no_key)} name(s) have no Upstox key today (renamed, delisted or moved to another "
                        f"series) and get no price from it: {_topup_names(no_key, held_set)}.")
            entry = {"ts": _dt.utcnow().isoformat(), "action": "DATA_REFRESH_DAILY",
                     "failed": failed[:60], "no_key": no_key[:60]}
            if stopped:
                shown = [str(t).replace(".NS", "") for t in left[:30]]
                more = len(left) - len(shown)
                why += (f" STOPPED at the {int(limit // 60)}-minute "
                        f"limit with {len(left)} name(s) not refreshed this "
                        f"morning: {', '.join(shown)}"
                        + (f" and {more} more" if more > 0 else "")
                        + ". At the next top-up the held ones among them go first "
                        "and the rest come right after the held names and the "
                        "breadth gate's study panel; until they are fetched the "
                        "scan uses whatever is stored for them (a day or more "
                        "older, or nothing for a name just added to the list).")
                entry.update({"stopped": "time_limit", "not_refreshed": len(left),
                              "names": shown})
            entry["why"] = why
            eng.portfolio.decision_journal.append(entry)
            eng.portfolio.save()
        return True
    except Exception as e:
        log.exception("daily universe top-up failed: %s", e)
        return False


DAILY_TOPUP_KEY = "daily_topup_date"
# Row S30 (owner 2026-12-21, "10 min scan, 25 min top-up"): one morning
# top-up stops after 25 minutes. When the app slept through 08:30 it runs
# inside the 09:20 job before the scans, so an unbounded run on a bad network
# held the day's buying back for as long as it took (exits were not held: the
# top-up does not take the mode lock). A run that stops still counts as the
# day's top-up (09:20 does not start another 25 minutes); the names it did not
# reach are kept under DAILY_TOPUP_CARRY_KEY and come right after the held
# names and the study panel at the next top-up.
DAILY_TOPUP_LIMIT_S = 1500.0
DAILY_TOPUP_CARRY_KEY = "daily_topup_carry"


def _topup_carry() -> list:
    """The names the last top-up's time limit left out ([] when none or
    unreadable - order only, never a reason to skip the run)."""
    try:
        from . import db
        if not db.is_connected():
            return []
        got = db.load_settings(doc_id="data_refresh").get(DAILY_TOPUP_CARRY_KEY)
        return [str(t) for t in got] if isinstance(got, list) else []
    except Exception:                                          # noqa: BLE001
        return []


def _save_topup_report(rep: dict) -> None:
    """What this morning's top-up did, for the 09:20 retry and the sources page."""
    try:
        from . import db
        if db.is_connected():
            before = db.load_settings(doc_id="data_refresh").get(TOPUP_REPORT_KEY) if rep["retry"] else None
            db.save_settings({TOPUP_REPORT_KEY: _merged_topup_report(rep, before)}, doc_id="data_refresh")
    except Exception:                                          # noqa: BLE001
        log.exception("[daily-topup] could not record the report")


def _save_topup_carry(names: list) -> None:
    try:
        from . import db
        if db.is_connected():
            db.save_settings({DAILY_TOPUP_CARRY_KEY: list(names)}, doc_id="data_refresh")
    except Exception:                                          # noqa: BLE001
        log.exception("[daily-topup] could not record the names left for next time")
# 09:20 WAITS on this while an 08:30 pass is still running, then finds the
# ledger written and skips — never two pulls of the same names at once.
_TOPUP_LOCK = threading.Lock()


def _topup_once_today(where: str) -> None:
    """Run the daily price top-up at most once per trading day (owner order
    2026-10-02, audit item 8).

    The top-up used to run AFTER the 09:20 scan passes, so every morning's
    scan read bars that ended the day before yesterday's close — one
    trading day stale. It now runs at 08:30 IST, and 09:20 calls this
    again BEFORE the scans: when 08:30 already completed it, this is one
    settings read; when the process was asleep at 08:30, the top-up runs
    first and the scans start after it. The ledger is written only after a
    pass completes, so a failed pass is retried by the next caller."""
    from datetime import date
    from . import db
    with _TOPUP_LOCK:
        today = date.today().isoformat()
        try:
            led = db.load_settings(doc_id="data_refresh") if db.is_connected() else {}
            if led.get(DAILY_TOPUP_KEY) == today:
                # row D27: the names that failed at 08:30 are asked once more,
                # for at most five minutes, before the 09:20 scan reads them
                rep = led.get(TOPUP_REPORT_KEY) or {}
                again = list(rep.get("failed") or []) + list(rep.get("no_key") or [])
                if rep.get("day") == today and not rep.get("retry") and rep.get("failed"):
                    _daily_universe_topup(only=again)
                return
        except Exception:
            log.exception("[%s] daily top-up ledger", where)
        if _daily_universe_topup(second_try_follows=where == "08:30"):
            try:
                db.save_settings({DAILY_TOPUP_KEY: today},
                                 doc_id="data_refresh")
            except Exception:
                log.exception("[%s] could not record the daily top-up", where)


def keep_scan_downloads(frames: dict) -> None:
    """Row D29: a scan had to download these stocks (their morning top-up had
    failed); store them, merged like a top-up, so the next pass today reads the
    store. On its own thread: the scan does not wait."""
    threading.Thread(target=_save_scan_downloads, args=(frames,), daemon=True, name="scan-downloads").start()


def _save_scan_downloads(frames: dict) -> dict:
    from datetime import date
    try:
        from trading.history_store import Served, fits_store, top_up_history
        from . import db, state
        if not db.is_connected():
            return {}
        kept, lines, landed = 0, [], set()
        normalize = _history_basis_normalizer("scan_download", lines)
        for t, f in frames.items():
            # one stock at a time, read just before its write (review: read up
            # front, a full re-fetch in between was written over, and 120 long
            # histories sat in memory beside the scan)
            with _TOPUP_LOCK:
                if t in _HISTORY_REFETCH_DUE:
                    continue
                doc = db.load_history_doc(t, strict=True)
                if fits_store(doc, f):
                    kept += top_up_history(Served({t: f}), {t: t}, load_doc=lambda _t, d=doc: d, save_doc=_landing_save(landed),
                                           today=date.today(), fresh_within_days=1, normalize=normalize)["ok"]
        _journal_basis_lines(state.portfolio(), lines, landed)
        log.info("[scan downloads] %d of %d kept", kept, len(frames))
        return {"ok": kept, "asked": len(frames)}
    except Exception:                                       # noqa: BLE001
        log.exception("[scan downloads] not kept")
        return {}


def _fpi_sector_refresh(today=None, fetch=None) -> dict:
    """Row D38: NSDL's newest fortnight, asked for until it is stored. Never raises."""
    from trading import fpi_sector as fs
    from . import db, resource_feed
    from .clock import ist_now
    if not db.is_connected():
        return {}
    try:
        have = max((d["day"] for d in db.load_nse_days(fs.FEED, 1, strict=True)), default="")
        if have >= fs.last_end(today or ist_now().date()).isoformat():
            return {"have": have}
        got = (fetch or fs.fetch)()
        saved = got["day"] > have and db.save_nse_day(fs.FEED, got)
        why = "" if saved or got["day"] <= have else "the database did not confirm it"
    except Exception as e:                                  # noqa: BLE001
        log.warning("[fpi sectors] %s", e)
        got, saved, why = {}, False, f"{type(e).__name__}: {e}"
    resource_feed.record_attempt(fs.FEED, "FAILED" if why else "OK", why)
    return {"day": got.get("day", ""), "saved": bool(saved), "why": why}


def _nse_evening_bars(where: str) -> None:
    """Row D27 part 1 (web/nse_bars.py): never on a holiday, never raises."""
    from trading.calendars import is_trading_day
    if is_trading_day():
        from . import nse_bars
        nse_bars.run(where)


def _morning_topup_job() -> None:
    from trading.calendars import is_trading_day
    if not is_trading_day():
        return
    _topup_once_today("08:30")


TRIGGER_LAYER_MAX_TICKERS = 80    # bounded work on the 512 MB box


def _watch_scope(p) -> list:
    """Who the trigger layer and the news feed read, in priority order.

    AUDIT S-13 (owner: "go for next", 2026-10-02): held names first (the
    owner's own money), then the MOMENTUM pass's ranked top and its
    floor-clearing rows (`portfolio.momentum_shortlist`). This used to read
    `last_scan_picks` and the scan matrix, which every pass overwrites — and
    positional runs last, so the 09:20 trigger/news pass was watching the
    positional pass's names. Falls back to the old lists when no momentum
    record exists yet. Callers de-duplicate and cap."""
    ms = getattr(p, "momentum_shortlist", None) or {}
    out = list(p.positions.keys())
    if ms.get("ts"):
        out += list(ms.get("top") or [])
        out += list((ms.get("rows") or {}).keys())
    out += [pk.get("ticker") for pk in (p.last_scan_picks or [])]
    out += list(((p.scan_matrix or {}).get("rows") or {}).keys())
    return out


def run_trigger_layer(where: str = "manual") -> dict:
    """⚡ The owner's Pre-Rise/Fall trigger layer (wired on their order,
    2026-08-04: "wire it"). Runs AFTER the scan, over the day's scanned bucket
    + held + picked names, from STORED history — display and watchlist only.
    Touches no entry, no exit, no engine state beyond `portfolio.trigger_watch`
    and the journal. A crash here can never break the scan that preceded it.
    """
    from datetime import datetime as _dt
    from . import state
    p = state.portfolio()
    try:
        from trading.triggers import stock_view
        from .candle_chart import load_ohlcv
        tickers: list[str] = []
        seen: set[str] = set()
        for t in _watch_scope(p):
            if t and t not in seen:
                seen.add(t)
                tickers.append(t)
        tickers = tickers[:TRIGGER_LAYER_MAX_TICKERS]

        # News runs FIRST, over the same filtered list (owner's funnel: "u
        # will run the feed that time only and it kept on that stock"). It has
        # to precede the trigger pass because nine of the owner's triggers
        # read a news flag as one of their two legs. Isolated: if the feed is
        # down those nine stay DATA_NEEDED and every other trigger is
        # unaffected — a news outage must never change a price verdict.
        news_rows: dict = {}
        try:
            news_rows = (run_news_feed(where, tickers=tickers) or {}).get(
                "rows") or {}
        except Exception:
            log.exception("news feed pass failed before trigger layer")

        # Node 8: today's option-chain snapshot (token-dependent; a skip is
        # journaled and T12W_0102 reads DATA_NEEDED). Runs before the
        # trigger pass for the same reason news does — a consumer must not
        # run before its feed.
        chain: dict = {}
        try:
            chain = run_option_chain_snapshot(where) or {}
        except Exception:
            log.exception("option chain snapshot failed before trigger layer")
        # Owner order 2026-08-24: daily Upstox FII/DII pull (same auth
        # story as the chain; once-per-day guard inside; failure isolated).
        try:
            run_market_fii_snapshot(where)
        except Exception:
            log.exception("market FII/DII snapshot failed before trigger layer")
        # External panels (sector/RS, delivery, F&O OI, deals) — ONE batch
        # load for the whole run: the delivery file is 3.5M rows and a
        # per-stock pass would be 80 passes. A failure here leaves ext None,
        # which keeps those triggers at DATA_NEEDED instead of breaking the
        # layer (owner order 2026-08-13 wired them; they must never be able to
        # take the job down).
        ext_batch, price_info = None, {}
        try:
            from trading import external_panels
            # row D35: today's market from the price store, not July's file
            prices, price_info = external_panels.live_prices([*(state.cfg().custom_universe or ()), *p.positions], tickers)
            # PROD_SOURCES = everything but the delivery file (owner
            # 2026-09-24, "hitting 512+ / layoff unwanted"): that one stream
            # peaked at +153 MB per run for a REJECTED trigger on data frozen
            # at 2026-08-07. See the note on PROD_SOURCES for the numbers.
            ext_batch = external_panels.prepare(
                tickers, news=news_rows, chain=chain,
                sources=external_panels.PROD_SOURCES, prices=prices)
        except Exception as e:
            log.warning("[triggers] external panels unavailable: %s", e)

        prev_watch = set((p.trigger_watch or {}).get("watchlist") or [])
        rows: dict[str, dict] = {}
        watchlist: list[str] = []
        no_history: list[str] = []
        for t in tickers:
            df = load_ohlcv(t, tail=420)
            if df is None or df.empty:
                no_history.append(t)          # DATA_NEEDED — never guessed
                continue
            asof = ""
            try:
                asof = str(df.index[-1].date() if hasattr(df.index[-1], "date")
                           else df.iloc[-1].get("date", ""))[:10]
            except Exception:
                pass
            view = stock_view(df, asof=asof,
                              ext=(ext_batch.for_ticker(t) if ext_batch
                                   else None))
            gates_passed = [g["id"] for g in view["gates"]
                            if g["status"] == "PASS"]
            # The owner's selection sequence (their named gap, 2026-08-12
            # audit Node 1): one rung on the quiet→compressing→accumulating→
            # reclaim→entry-window→post-entry-watch ladder, derived from the
            # numbers just computed. Watchlist-only, like everything here.
            from trading.selection_sequence import stage_for
            stage = stage_for(view["family_counts"], gates_passed,
                              held=t in p.positions)
            # Owner decision 2026-11-26: compression + volume ignition read
            # as ONE label. Display only; a failure costs the label, never
            # the trigger pass.
            try:
                from trading import pre_rise as _pre_rise
                pre = _pre_rise.reading(df)
            except Exception:
                log.exception("pre-rise reading failed for %s", t)
                pre = None
            rows[t] = {
                "asof": view["asof"],
                "family_counts": view["family_counts"],
                "scores": view["scores"],
                "data_quality": view["data_quality"],
                "gates_passed": gates_passed,
                "fired": [f["id"] for f in view["fired"]],
                "watch": view["watch"],
                "stage": stage,
                "pre_rise": pre,
            }
            if view["watch"]:
                watchlist.append(t)

        p.trigger_watch = {
            "ts": _dt.utcnow().isoformat(),
            "rows": rows,
            "watchlist": watchlist,
            "no_history": no_history,
            "scanned": len(rows),
            "prices": price_info,
        }
        for t in watchlist:
            if t not in prev_watch:            # journal each name once
                p.decision_journal.append({
                    "ts": _dt.utcnow().isoformat(),
                    "action": "TRIGGER_WATCHLIST",
                    "ticker": t,
                    "gates": rows[t]["gates_passed"],
                    "why": ("Owner's trigger layer: GATE_RISE_WATCH_01 passed "
                            "(compression>=2, accumulation>=2, distribution=0)."
                            " Watchlist only — no order placed."),
                })
        p.save()
        log.info("[triggers:%s] %d scored, %d on watchlist, %d no-history",
                 where, len(rows), len(watchlist), len(no_history))
        return p.trigger_watch
    except Exception as e:
        log.exception("Trigger layer pass failed: %s", e)
        try:
            p.decision_journal.append({
                "ts": _dt.utcnow().isoformat(),
                "action": "TRIGGER_LAYER_FAILED",
                "err": f"{type(e).__name__}: {str(e)[:120]}",
                "why": "Trigger-layer pass crashed — scan itself unaffected.",
            })
            p.save()
        except Exception:
            pass
        return {}


def run_news_feed(where: str = "manual", limit: int = 60,
                  tickers: Optional[list[str]] = None, merge: bool = False) -> dict:
    """📰 The owner's news pass — their design, on their order.

    Owner 2026-08-13: "when i will fetch new universe for stocks, u will run
    the feed that time only and it kept on that stock ... if it value it
    trigger or it pass", then "no block just show".

    So this runs ONCE per daily cycle (called at the START of the trigger
    layer, which follows the 09:20 scan), over the names the scan already
    filtered plus everything held — never on a separate schedule, and never
    over the whole universe. The verdict is stored per stock in
    `portfolio.news_watch` and shown; it blocks nothing, sizes nothing and
    cannot place an order.

    It runs BEFORE the trigger pass because nine of the owner's own triggers
    take a news flag as one of their two legs (T12W_0097/0099/0103/0104/0106/
    0107/0108/0109/0110). `tickers` lets the trigger layer hand over the exact
    list it is about to score, so the two passes can never disagree about
    which names were looked at.

    `merge` (row D6): a later reading of some stocks joins the morning's; a
    stock whose news could not be fetched keeps the reading it had. `scan_list`
    stays the morning's: the weekly rebuild carries those names, so a later
    reading can never put a stock among what may be bought.

    A crash here can no more break the scan than the trigger layer can.
    """
    from datetime import datetime as _dt
    from . import state
    p = state.portfolio()
    try:
        from trading import news_feed
        if tickers is None:
            tickers = []
            seen: set[str] = set()
            # held first — the owner's own money is the priority read
            for t in _watch_scope(p):
                if t and t not in seen:
                    seen.add(t)
                    tickers.append(t)
        if not tickers:
            return {}
        readings = news_feed.run(tickers, limit=limit)
        rows = {t: r.to_dict() for t, r in readings.items()}
        asked, before = list(rows), p.news_watch or {}
        if merge:
            old = before.get("rows") or {}
            # the reading it had stays, marked: the screens name it as not read now
            rows = {**old, **{t: {**old[t], "reread_failed": True} if r["fetch_failed"] and t in old else r for t, r in rows.items()}}
            if len(rows) > 60:                      # the whole list is part of the book's one document
                per = max(1, 720 // len(rows))
                rows = {t: {**r, "headlines": (r.get("headlines") or [])[:per]} for t, r in rows.items()}
        triggered = sorted(t for t, r in rows.items()
                           if r.get("verdict") == "TRIGGER")
        unknown = sorted(t for t, r in rows.items() if r.get("fetch_failed") or r.get("reread_failed"))
        prev = set((p.news_watch or {}).get("triggered") or [])
        p.news_watch = {
            # the time of the last reading: a run that reached nobody read nothing
            "ts": _dt.utcnow().isoformat() if not merge or any(not readings[t].fetch_failed for t in asked) else before.get("ts", ""),
            "rows": rows,
            "triggered": triggered,
            "scan_list": triggered if not merge else before.get("scan_list", before.get("triggered") or []),
            "fetch_failed": unknown,
            "scanned": len(rows),
            "lookback_days": news_feed.LOOKBACK_DAYS,
            "note": ("display only — a news verdict never blocks a buy or "
                     "moves a stop; news cannot be calibrated (no archive)"),
        }
        for t in triggered:
            if t not in prev:                  # journal each name once
                r = rows[t]
                p.decision_journal.append({
                    "ts": _dt.utcnow().isoformat(),
                    "action": "NEWS_TRIGGER",
                    "ticker": t,
                    "tags": r["tags"],
                    "why": (f"News verdict TRIGGER: {r['why']}"),
                })
        if unknown:
            p.decision_journal.append({
                "ts": _dt.utcnow().isoformat(),
                "action": "NEWS_FETCH_FAILED",
                "why": (f"{len(unknown)} name(s) could not be fetched "
                        f"({', '.join(unknown[:6])}) — recorded as UNKNOWN, "
                        "never as 'no news'."),
            })
        p.save()
        log.info("[news:%s] %d read, %d TRIGGER, %d unfetchable",
                 where, len(rows), len(triggered), len(unknown))
        return p.news_watch
    except Exception as e:
        log.exception("News feed pass failed: %s", e)
        try:
            p.decision_journal.append({
                "ts": _dt.utcnow().isoformat(),
                "action": "NEWS_FEED_FAILED",
                "err": f"{type(e).__name__}: {str(e)[:120]}",
                "why": "News pass crashed — scan and trigger layer unaffected.",
            })
            p.save()
        except Exception:
            pass
        return {}
