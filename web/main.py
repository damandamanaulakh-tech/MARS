"""FastAPI app entry point. Run with: `uvicorn web.main:app --reload`."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

# 2026-10-05 (owner: "go with memory fix"): cap glibc's malloc arenas
# BEFORE the scheduler and server threads start, so each new thread shares a
# small set of heaps instead of growing and fragmenting its own. Same effect
# as MALLOC_ARENA_MAX=2 without depending on a Render dashboard setting.
# See web/memory_relief.py for the 2026-10-05 measurements.
from . import memory_relief

memory_relief.limit_arenas()

from . import health_stats, readiness, scheduler  # noqa: E402
from .routes import (  # noqa: E402
    auth, dashboard, positions, scan_routes, settings_routes,
    upstox, backtest_routes, regime_routes,
    strategy_routes, reports_routes, risk_routes, alerts_routes,
    chart_routes, lens_routes, trigger_routes,
    register_routes, den_routes, resource_routes, evidence_routes,
)
# The Signal page (signal_routes) was removed 2026-10-12 on the owner's order
# (item 1: "signal file also can be removed, not working and zero utility").
# den_routes = MARS Den (item 23): one tab for every formula and the algo
# controls; the lens/triggers/register/strategy/engine pages stay reachable
# from it.


WEB_DIR = Path(__file__).parent

# ADOPTED 2026-08-29 (owner order "go ... 1") from the AshStocks review:
# fail closed instead of falling back. On Render a missing MONGO_URL used to
# put the live book in /tmp (erased on restart) and a missing password used
# to seed a guessable one — both silently. This raises BEFORE the app object
# is served, so `uvicorn web.main:app` fails with the reason and Render keeps
# the last good deploy running. No-op outside production; SB_ALLOW_INSECURE=1
# overrides it loudly. See web/readiness.py.
readiness.assert_ready()


app = FastAPI(
    title="Sourceborn AM07",
    description="AM07 trading engine — control panel",
    version="2.0.0-dev",
)

# OWNER 2026-10-11, item 35: "I want to share with someone ... another can't
# see any kind of formula, only the user dashboard". A `viewer` account (see
# web/auth.py, VIEWER_PASSWORD) reaches the book only — dashboard, open
# positions and closed trades, all read-only. Every other path, and every
# POST, answers 403 with a plain line. Enforced HERE, in one place, so a new
# route can never leak a formula to a viewer by forgetting a role check.
# ORDER MATTERS: this middleware is registered BEFORE SessionMiddleware so it
# runs INSIDE it (Starlette wraps later additions outside earlier ones) and
# can read request.session. Registered the other way round it would see no
# session and silently pass every viewer — test-pinned.
VIEWER_ALLOWED_EXACT = {"/", "/positions", "/trades", "/logout", "/login",
                        "/healthz", "/sw.js"}
VIEWER_ALLOWED_PREFIXES = ("/static/",)


def viewer_may_pass(path: str, method: str) -> bool:
    if path.startswith(VIEWER_ALLOWED_PREFIXES):
        return True
    if path in ("/login", "/logout"):
        return True
    if method.upper() not in ("GET", "HEAD"):
        return False
    return path in VIEWER_ALLOWED_EXACT


@app.middleware("http")
async def _viewer_guard(request, call_next):
    try:
        user = request.session.get("user") if "session" in request.scope else None
    except Exception:
        user = None
    if user and user.get("role") == "viewer" and not viewer_may_pass(
            request.url.path, request.method):
        from fastapi.responses import HTMLResponse
        return HTMLResponse(
            "<p style='font-family:sans-serif;padding:2rem'>Viewer account: "
            "this login sees the dashboard, open positions and closed trades "
            "only. <a href='/'>Back to the dashboard</a></p>",
            status_code=403)
    return await call_next(request)


# Session cookies for simple role-based auth (no JWT yet — keep beginner-friendly)
app.add_middleware(
    SessionMiddleware,
    secret_key=os.environ.get("SESSION_SECRET", "dev-only-change-me-in-render-env"),
    same_site="lax",
    # AUDIT E: Secure cookies on Render (it sets RENDER=true and terminates
    # HTTPS for us). Plain HTTP — local dev and the test client — would never
    # receive a Secure cookie, so the flag must follow the deployment, not be
    # hardcoded. SESSION_SECURE=1 forces it on anywhere else.
    https_only=bool(
        os.environ.get("RENDER") or os.environ.get("SESSION_SECURE") == "1"
    ),
    max_age=30 * 24 * 60 * 60,  # keep the owner logged in for 30 days
)

app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

app.include_router(auth.router)
app.include_router(dashboard.router)
app.include_router(positions.router)
app.include_router(scan_routes.router)
app.include_router(settings_routes.router)
app.include_router(upstox.router)
app.include_router(backtest_routes.router)
app.include_router(regime_routes.router)
app.include_router(strategy_routes.router)
app.include_router(reports_routes.router)
app.include_router(risk_routes.router)
app.include_router(alerts_routes.router)
app.include_router(chart_routes.router)
app.include_router(lens_routes.router)
app.include_router(trigger_routes.router)
app.include_router(register_routes.router)
app.include_router(den_routes.router)
app.include_router(resource_routes.router)
app.include_router(evidence_routes.router)
from .routes import validation_routes
app.include_router(validation_routes.router)


@app.on_event("startup")
def _on_startup() -> None:
    scheduler.start_if_enabled()
    # Mongo statistics for /healthz run on a timer in their own thread; the
    # health probe answers from memory (see web/health_stats.py).
    health_stats.start()


@app.get("/sw.js")
def service_worker():
    """PWA service worker — must be served at root scope."""
    from fastapi.responses import FileResponse
    return FileResponse(WEB_DIR / "static" / "sw.js",
                        media_type="application/javascript")


# 2026-09-26 — Render's Events log for every deploy since PR #116 showed:
#     INFO: Uvicorn running on http://0.0.0.0:10000
#     INFO: 127.0.0.1:49914 - "HEAD / HTTP/1.1" 405 Method Not Allowed
# and this route was added so that probe answers 200. CORRECTED 2026-09-28
# from a fuller log: that HEAD is Render's PORT-DETECTION probe, it printed
# 405 on the old build too and those deploys succeeded — it was never the
# failure. The deploys were ending `==> Timed Out` because the real health
# check, GET /healthz, ran Mongo statistics slower than Render's timeout
# (see web/health_stats.py). HEAD / stays: liveness only, no body, no auth
# state; GET / still redirects to login. render.yaml's healthCheckPath is
# /healthz — keep the Render dashboard's Health Check Path on /healthz too.
@app.head("/", include_in_schema=False)
def root_head():
    from fastapi.responses import Response
    return Response(status_code=200)


def _build_commit():
    """RENDER_GIT_COMMIT when it reads as a git commit id, else None. Never
    raises — it runs inside the health probe (row P13, 2026-12-01)."""
    try:
        import re
        raw = (os.environ.get("RENDER_GIT_COMMIT") or "").strip().lower()
        return raw if re.fullmatch(r"[0-9a-f]{7,40}", raw) else None
    except Exception:
        return None


@app.api_route("/healthz", methods=["GET", "HEAD"])
def healthz() -> dict:
    """For Render's health checks. history_tickers = stored OHLCV count so
    bulk-download completion is externally verifiable (a count leaks nothing);
    universe = size + last-refresh date of the NSE master (proof the daily
    auto-refresh ran, visible without login).

    PROBE-PATH RULE (2026-09-28): nothing below touches Mongo. The stored
    count and the storage sizes come from web/health_stats.py's snapshot,
    refreshed on a timer in its own thread — a slow cluster made every
    deploy since PR #117 time out on this very page and took the app off
    the air for two days. `stats` names the snapshot's age so a stale
    number is visible as stale."""
    from . import state, sector_context
    stats = health_stats.snapshot()
    hist = stats.get("history_tickers")
    universe = None
    try:
        import os
        from datetime import date

        from trading.universe_refresh import default_universe_path
        upath = default_universe_path()
        with open(upath) as fh:
            n = sum(1 for _ in fh) - 1
        universe = {"count": n,
                    "file_date": date.fromtimestamp(os.path.getmtime(upath)).isoformat()}
        # rows D28 / D12: the day of the list in use and where it came from
        # (the file's own time is the deploy's), and the age of the key list
        # prices are asked with. Memory only.
        from trading.brokers import upstox_instruments
        from . import universe_store
        universe["list_day"], universe["list_source"] = universe_store.STATUS["day"], universe_store.STATUS["source"]
        keys = upstox_instruments.status()
        universe["price_keys"] = {"source": keys["lookup_source"], "day": keys["lookup_day"], "count": keys["lookup_size"]}
    except Exception:
        pass
    # Readiness is booleans + the names of any unset variables, never their
    # values — safe on an unauthenticated endpoint, and it means a
    # misconfigured deploy is visible from outside instead of only in logs.
    # OWNER ASK 2026-09-24 ("update scan to 1200 / chk mongo / its hitting
    # 512 +"): both 512s — Render's RAM and Atlas's free-tier storage — were
    # invisible from outside, and so was the size of the list the scan
    # actually reads (a session only ever saw the local default). All three
    # go here. Sizes and counts only; nothing here leaks a value.
    memory = None
    try:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0  # KiB -> MiB
        rss = None
        try:
            with open("/proc/self/statm") as fh:       # Linux (Render)
                rss = (int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
                       / (1024.0 * 1024.0))            # MiB, same unit as peak
        except Exception:
            pass
        memory = {"rss_mb": round(rss, 0) if rss is not None else None,
                  "peak_mb": round(peak, 0)}
        from . import job_memory                       # row D5: which job rose how far
        memory["jobs"] = job_memory.status()
    except Exception:
        pass
    scan_universe = None
    try:
        cfg = state.cfg()
        custom = tuple(getattr(cfg, "custom_universe", ()) or ())
        batch = getattr(state.portfolio(), "universe_batch", None) or {}
        scan_universe = {
            "count": len(custom),
            "target": int(getattr(cfg, "universe_target_size", 0) or 0),
            "last_rebuild": (str(batch.get("ts") or "")[:10] or None),
            "rebuild_count": batch.get("count"),
        }
    except Exception:
        pass
    # OWNER ASK 2026-11-27 ("if i put task it should run its in auto"):
    # /healthz carried no scan progress at all, so neither the owner nor a
    # session could tell from outside whether today's rotation finished — the
    # one question behind the whole resume repair. Read-only, from the record
    # the rotation already keeps.
    rotation = None
    try:
        from .clock import ist_today_iso
        from .rotation_progress import complete
        from .scheduler import _DAILY_MODE_ORDER
        report = getattr(state.portfolio(), "rotation_report", None) or {}
        rec = report.get("daily") or {}
        passes = rec.get("passes") or {}
        rotation = {
            "date": rec.get("date"),
            "status": rec.get("status"),
            "where": rec.get("where"),
            "segments_done": sum(1 for m in _DAILY_MODE_ORDER
                                 if (passes.get(m) or {}).get("completed")
                                 and not (passes.get(m) or {}).get("error")),
            "segments_total": len(_DAILY_MODE_ORDER),
            "complete_today": complete(rec, _DAILY_MODE_ORDER, ist_today_iso()),
            "owed": (report.get("daily_owed") or {}).get("date"),
            "resume_attempts": (report.get("resume") or {}).get("attempts"),
            "resume_last": (report.get("resume") or {}).get("last"),
        }
        # Row S31: the 14:30 rotation's own record and its catch-up state.
        aft = report.get("afternoon") or {}
        apasses = aft.get("passes") or {}
        aresume = (report.get("resume") or {}).get("afternoon") or {}
        rotation["afternoon"] = {
            "date": aft.get("date"),
            "status": aft.get("status"),
            "segments_done": sum(1 for m in _DAILY_MODE_ORDER
                                 if (apasses.get(m) or {}).get("completed")
                                 and not (apasses.get(m) or {}).get("error")),
            "complete_today": complete(aft, _DAILY_MODE_ORDER, ist_today_iso()),
            "owed": (report.get("afternoon_owed") or {}).get("date"),
            "catchup_attempts": aresume.get("attempts"),
            "catchup_last": aresume.get("last"),
        }
        # Row S31 (review 1): a stored status can outlive a killed process;
        # this says whether a rotation (either slot) is running right now.
        from .scheduler import _ROTATION_LOCK
        rotation["running_now"] = _ROTATION_LOCK.locked()
    except Exception:
        pass
    mongo = stats.get("mongo")
    forward = None
    try:
        book = state.portfolio()
        capture = book.validation_state
        forward = {key: capture.get(key) for key in
                   ("started_at", "last_acknowledged", "error", "capture_error", "capture_failures")}
        forward["pending_exports"] = len(book.validation_pending)
    except Exception:
        pass
    # OWNER ORDER 2026-12-01: the Intraday buying switch, so "is it off?" can
    # be answered from outside. One boolean read from memory, in its own
    # guard - this is the health-check path and must never raise.
    intraday_buying = None
    try:
        intraday_buying = bool(getattr(state.cfg(), "intraday_entries_enabled",
                                       True))
    except Exception:
        pass
    # Row S10 part 1: is the daily -2% rule switched off? One boolean read
    # from memory, own guard (probe path).
    daily_kill_switch = None
    try:
        daily_kill_switch = bool(getattr(state.cfg(), "daily_kill_switch_enabled",
                                         True))
    except Exception:
        pass
    # Row S10 part 1b: are the ladder's -15%/-20% sell steps on? Same shape.
    drawdown_deep_steps = None
    try:
        drawdown_deep_steps = bool(getattr(state.cfg(), "drawdown_deep_steps_enabled",
                                           True))
    except Exception:
        pass
    # Row U18: is "stop judged on the close" on (a switch that starts off)?
    # One boolean from memory, own guard (probe path).
    stop_on_close = None
    try:
        stop_on_close = bool(getattr(state.cfg(), "stop_on_close_enabled", False))
    except Exception:
        pass
    # Row S53: did the one-time stop reset run? Counts only (no names), read
    # from memory, own guard (probe path).
    stop_reset = None
    try:
        _rec = (getattr(state.portfolio(), "owner_orders", None) or {}).get("stop_reset_2026_12_22")
        stop_reset = ({"state": _rec.get("state"), "at": _rec.get("at"),
                       "reset": len(_rec.get("reset") or []), "listed": len(_rec.get("listed") or []),
                       "unaffected": _rec.get("unaffected")}
                      if isinstance(_rec, dict) else {"state": "not_run"})
    except Exception:
        pass
    # Row S7 part 1: has NSE's corporate-action list been read today? Dates and
    # a count from memory, own guard (probe path).
    corporate_actions = None
    try:
        from .scheduler import ca_window_status
        corporate_actions = ca_window_status()
    except Exception:
        pass
    # Row S57: the last evening run that filed old scan refusals; memory only.
    journal_files = None
    try:
        from .journal_files import status as _files_status
        journal_files = _files_status()
    except Exception:
        pass
    # OWNER'S PENDING LIST 2026-12-01 (row P13): which build is live, readable
    # without a login. Render's own build variable; a value that is not a git
    # commit id prints null, never a guess. Own guard: this is the probe path.
    build_commit = None
    try:
        build_commit = _build_commit()
    except Exception:
        pass
    return {"ok": True, "db": state.db_status(), "history_tickers": hist,
            "forward_validation": forward,
            "sector_context": sector_context.status(),
            "universe": universe, "scan_universe": scan_universe,
            "rotation": rotation,
            "intraday_buying": intraday_buying,
            "daily_kill_switch": daily_kill_switch,
            "drawdown_deep_steps": drawdown_deep_steps,
            "stop_on_close": stop_on_close,
            "stop_reset": stop_reset,
            "corporate_actions": corporate_actions,
            "journal_files": journal_files,
            "build_commit": build_commit,
            "memory": memory, "mongo": mongo,
            # audit M-3: structure only (key names / types / list lengths)
            "market_info_shape": stats.get("market_info_shape"),
            "stats": {"asof": stats.get("asof"), "age_s": stats.get("age_s"),
                      "pending": stats.get("pending"),
                      "elapsed_s": stats.get("elapsed_s"),
                      "error": stats.get("error")},
            "readiness": readiness.status()}
