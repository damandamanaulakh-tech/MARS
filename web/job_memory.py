"""Row D5: which background job pushes the app's memory up.

/healthz showed one number for the whole app, and the line written after each
job (web/memory_relief.py) was logged at a level nobody sees. This keeps, for
the last jobs, the memory at the start, the highest while it ran and at the
end, and which other jobs ran at the same time. It is read on /healthz.

The highest value comes from two sources: a look once a second, and the
kernel's own highest-ever figure, which also catches a spike between two looks
when it is a new record. A job cut off by a restart leaves its warnings in the
log: one each time memory has risen another 100 MB under it.

In memory only, bounded, and never the reason a job fails. Work started by a
login or a button is not a background job and is not listed.
"""
from __future__ import annotations

import logging
import resource
import threading
import time
from collections import deque
from datetime import datetime

from .memory_relief import rss_mb

log = logging.getLogger(__name__)

RECENT, STEP_MB, LOOK_S = 12, 100.0, 1.0
_LOCK = threading.Lock()
_RUNNING: dict = {}
_RECENT: deque = deque(maxlen=RECENT)
_WORST: dict = {}                  # job -> its highest reading since the app started
_LOOKER = None
_ENDED_FIRST: deque = deque(maxlen=50)      # the scheduler announces a start after it hands the job over: a quick job ends first


def _record_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def _look() -> None:
    now = rss_mb()
    if now is None:
        return
    with _LOCK:
        for job, r in _RUNNING.items():
            r["peak_mb"] = max(r["peak_mb"], now)
            if now >= r["_warn"]:
                r["_warn"] = now + STEP_MB
                log.warning("memory: %.0f MB while job %s runs (it started at %.0f MB)", now, job, r["start_mb"])


def _looking() -> None:
    global _LOOKER
    while True:
        with _LOCK:
            if not _RUNNING:
                _LOOKER = None
                return
        _look()
        time.sleep(LOOK_S)


def started(job: str, run: str = "") -> None:
    global _LOOKER
    now = rss_mb() or 0.0
    with _LOCK:
        if run and (job, run) in _ENDED_FIRST:
            _ENDED_FIRST.remove((job, run))
            return
        others = sorted(_RUNNING)
        for r in _RUNNING.values():
            r["with"].add(job)
        _RUNNING[job] = {"at": datetime.utcnow().isoformat(timespec="seconds"), "_t": time.monotonic(), "_record": _record_mb(),
                         "start_mb": now, "peak_mb": now, "with": set(others), "_warn": now + STEP_MB}
        if _LOOKER is None:
            _LOOKER = threading.Thread(target=_looking, name="job-memory", daemon=True)
            _LOOKER.start()


def ended(job: str, failed: bool = False, run: str = "") -> None:
    now, record = rss_mb() or 0.0, _record_mb()
    with _LOCK:
        r = _RUNNING.pop(job, None)
        if r is None:                              # over before its start was announced: no time to grow
            if not run:
                return
            _ENDED_FIRST.append((job, run))
            r = {"at": datetime.utcnow().isoformat(timespec="seconds"), "_t": time.monotonic(), "_record": record,
                 "start_mb": now, "peak_mb": now, "with": set(_RUNNING)}
        peak = max(r["peak_mb"], now, record if record > r["_record"] else 0.0)
        row = {"job": job, "at": r["at"], "seconds": round(time.monotonic() - r["_t"], 1), "start_mb": round(r["start_mb"]),
               "peak_mb": round(peak), "end_mb": round(now), "with": sorted(r["with"]), "failed": failed}
        _RECENT.append(row)
        if row["peak_mb"] >= _WORST.get(job, {}).get("peak_mb", -1):
            _WORST[job] = row
    if peak - r["start_mb"] >= STEP_MB / 2:
        log.warning("memory: job %s rose from %.0f to %.0f MB in %.0f s%s", job, r["start_mb"], peak, row["seconds"],
                    f" (with {', '.join(row['with'])})" if row["with"] else "")


def listen(event) -> None:
    """Scheduler listener for a job's start, end, error or skip. Never raises."""
    try:
        from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_SUBMITTED
        if event.code == EVENT_JOB_SUBMITTED:
            started(event.job_id, str(event.scheduled_run_times[-1]))
        else:
            ended(event.job_id, event.code == EVENT_JOB_ERROR, str(event.scheduled_run_time))
    except Exception:                                          # noqa: BLE001
        log.debug("job memory reading failed", exc_info=True)


def status() -> dict:
    """For /healthz: from memory, no database."""
    with _LOCK:
        return {"running": {j: {"since": r["at"], "start_mb": round(r["start_mb"]), "peak_mb": round(r["peak_mb"])}
                            for j, r in _RUNNING.items()},
                "highest": sorted(_WORST.values(), key=lambda r: -r["peak_mb"])[:8], "recent": list(_RECENT)[::-1]}
