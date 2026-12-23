"""⚡ /triggers — the owner's Pre-Rise/Fall Trigger Layer, on screen.

Wired 2026-08-04 on the owner's order ("wire it") after the gap was measured:
112 designed triggers, 0 running. Scope they approved: DISPLAY + WATCHLIST.
This page and its routes never open, close or size a position — the entry
gate's verdict is shown, not executed, per the owner's own
REQUIRES_15Y_BACKTEST rule in their sheets.

Data honesty: everything is computed from STORED daily history and labelled
with its as-of date; a stock with no stored history gets DATA_NEEDED, and the
33 external-data triggers are listed with exactly what would unlock them.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import auth, state
from ..templating import templates

log = logging.getLogger(__name__)
router = APIRouter()


def _universe_names() -> list[str]:
    """Full auto-refreshed universe for the search box datalist."""
    try:
        from trading.universes import load_full_universe
        # FIXED 2026-08-09: load_full_universe returns a flat list; the old
        # [0] indexed the FIRST TICKER STRING, so the search datalist held
        # the characters of "20MICRONS.NS" instead of 2,400+ names.
        return sorted(load_full_universe())
    except Exception:
        return []


def _n_calibrated():
    try:
        from trading.triggers import CALIBRATION
        return len(CALIBRATION)
    except Exception:
        return None


def _danger_state() -> str:
    """on / alerts / off — what a held-stock fire does today (row T7)."""
    try:
        from datetime import date
        from trading import danger
        cfg, p = state.cfg(), state.portfolio()
        if not getattr(cfg, "danger_layer_enabled", False):
            return "off"
        return ("on" if danger.auto_mode_active(getattr(p, "danger_alerts_start", "") or "",
                                                 date.today().isoformat()) else "alerts")
    except Exception:
        return "unknown"


def _n_danger():
    """How many tripwires the danger layer acts on (row T7, 2026-12-01)."""
    try:
        from trading import danger
        return len(danger.VERIFIED)
    except Exception:
        return None


def _pre_rise_note() -> dict:
    """The rule and its measured record, for both trigger pages."""
    try:
        from trading import pre_rise as _pre_rise
        return {"rule": _pre_rise.RULE_TEXT, "record": _pre_rise.record_text()}
    except Exception:
        log.exception("pre-rise note failed")
        return {"rule": "", "record": ""}


@router.get("/triggers", response_class=HTMLResponse)
def triggers_page(request: Request):
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    from trading.triggers import (COMPUTABLE, EXTERNAL, SCORE_NOTE,
                                  EXTERNAL_PENDING, EXTERNAL_WIRED, GATE_ROWS,
                                  TRIGGERS)
    from trading.selection_sequence import STAGE_META, STAGES, stage_for
    p = state.portfolio()
    tw = p.trigger_watch or {}
    nw = p.news_watch or {}
    news_rows = (nw.get("rows") or {})
    held = set(p.positions.keys())
    rows = []
    for t, r in sorted((tw.get("rows") or {}).items(),
                       key=lambda kv: (-len(kv[1].get("gates_passed") or []),
                                       -(kv[1].get("scores") or {}).get("RISE", 0))):
        # Stage: stored by the daily pass since 2026-08-15; derived here for
        # rows persisted before that, so old state never renders a blank.
        stage = r.get("stage") or stage_for(r.get("family_counts"),
                                            r.get("gates_passed"),
                                            held=t in held)
        rows.append({"ticker": t, **r, "news": news_rows.get(t),
                     "stage": stage})
    # The owner's ladder view: every scored stock on its rung, highest first.
    ladder = [
        {"stage": s, "meta": STAGE_META[s],
         "tickers": sorted(x["ticker"] for x in rows
                           if x["stage"]["stage"] == s)}
        for s in reversed(STAGES)
    ]
    return templates.TemplateResponse(
        request, "triggers.html",
        {
            "user": user,
            "active": "triggers",
            "tw": tw,
            "price_info": tw.get("prices") or {},
            "rows": rows,
            "ladder": ladder,
            "stage_meta": STAGE_META,
            "watchlist": tw.get("watchlist") or [],
            "news": nw,
            "no_history": tw.get("no_history") or [],
            "n_triggers": len(TRIGGERS),
            "n_computable": len(COMPUTABLE),
            "n_external": len(EXTERNAL),
            # Since 2026-08-13 some external triggers compute from committed
            # panels; the header must not keep claiming all 33 are blocked.
            "n_external_wired": len(EXTERNAL_WIRED),
            "n_external_pending": len(EXTERNAL_PENDING),
            "gate_rows": GATE_ROWS,
            "score_note": SCORE_NOTE,
            "n_danger": _n_danger(),
            "n_calibrated": _n_calibrated(),
            "danger_state": _danger_state(),
            "pre_rise": _pre_rise_note(),
            "universe": _universe_names(),
            "detail": None,
        },
    )




@router.post("/triggers/run")
def triggers_run_now(request: Request):
    """Owner button: run the trigger-layer pass now (same job as post-scan)."""
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/triggers?error=owner_only", status_code=303)
    from ..scheduler import run_trigger_layer
    run_trigger_layer("owner-button")
    return RedirectResponse("/triggers", status_code=303)


@router.post("/triggers/{ticker}/chain")
def trigger_chain_read(request: Request, ticker: str):
    """Owner button (order 2026-09-08: "build 1"): read this one stock's
    option chain now through the stored Upstox login. Display only."""
    user = auth.current_user(request)
    t = ticker.strip().upper()
    if not t.endswith(".NS"):
        t += ".NS"
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user.get("role") != "owner":
        return RedirectResponse(f"/triggers/{t}?chain=owner_only",
                                status_code=303)
    from ..scheduler import read_option_chain_now
    res = read_option_chain_now(t, "owner-button")
    return RedirectResponse(f"/triggers/{t}?chain={res.get('status')}",
                            status_code=303)


@router.get("/triggers/{ticker}", response_class=HTMLResponse)
def trigger_detail(request: Request, ticker: str):
    """One stock through all 112 triggers: fired, quiet, and DATA_NEEDED —
    computed now from stored history, labelled with its as-of date."""
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    from trading.triggers import (EXTERNAL, EXTERNAL_PENDING, SCORE_NOTE,
                                  EXTERNAL_WIRED, GATE_ROWS,
                                  TRIGGERS, stock_view)
    from ..candle_chart import load_ohlcv

    ticker = ticker.strip().upper()
    if not ticker.endswith(".NS"):
        ticker += ".NS"
    df = load_ohlcv(ticker, tail=420)
    detail, price_info = None, {}
    if df is not None and not df.empty:
        asof = ""
        try:
            asof = str(df.index[-1].date() if hasattr(df.index[-1], "date")
                       else df.iloc[-1].get("date", ""))[:10]
        except Exception:
            pass
        # Panels for this one stock (sector/RS, delivery, F&O OI, deals).
        # None on any failure → those triggers read DATA_NEEDED, as before.
        news_detail = ((state.portfolio().news_watch or {}).get("rows")
                       or {}).get(ticker)
        if news_detail:
            # Validate stored/legacy URLs at display time too, not just at fetch.
            from trading.online_resources import safe_url
            news_detail = {**news_detail, "headlines": [
                {**h, "url": safe_url(h.get("url", ""))}
                for h in (news_detail.get("headlines") or []) if isinstance(h, dict)]}
        ext = None
        try:
            from trading import external_panels
            prices, price_info = external_panels.live_prices(
                [*(state.cfg().custom_universe or ()), *state.portfolio().positions], [ticker])
            # The STORED news verdict goes in with the panels so the nine
            # news-fed triggers compute here exactly as they did in the daily
            # pass. Nothing here fetches news — the page never hits the
            # network; a stock the daily pass did not cover simply reads
            # DATA_NEEDED on those nine.
            ext = external_panels.prepare(
                [ticker],
                news=({ticker: news_detail} if news_detail else None),
                chain=(state.portfolio().option_chain or None),
                # One stock, but the delivery source streams the whole
                # 3.5M-row file regardless (+153 MB peak, measured
                # 2026-09-24) — a page tap must not cost a third of the box.
                sources=external_panels.PROD_SOURCES, prices=prices,
            ).for_ticker(ticker)
        except Exception:
            ext = None
        view = stock_view(df, asof=asof, ext=ext)
        from trading.triggers import CALIBRATION
        # Row T7 (2026-12-01): the chip shows the ±10% run; a danger
        # tripwire also carries the run the danger layer acts on, which can
        # disagree (T12W_0085: REJECTED here, VERIFIED on the strict run).
        from trading import danger
        by_family: dict[str, list[dict]] = {}
        for t in TRIGGERS:
            h = view["hits"].get(t.id)
            by_family.setdefault(t.family, []).append({
                "id": t.id, "name": t.name, "side": t.side,
                "weight": t.weight, "definition": t.definition,
                "formula": t.formula,
                "status": ("DATA_NEEDED" if h is None and not t.ohlcv_ready
                           else "n/a" if h is None
                           else "FIRED" if h else "quiet"),
                "needs": t.needs,
                "cal": CALIBRATION.get(t.id),
                "danger": danger.VERIFIED.get(t.id),
            })
        from trading.selection_sequence import STAGE_META, stage_for
        stage = stage_for(view["family_counts"],
                          [g["id"] for g in view["gates"]
                           if g["status"] == "PASS"],
                          held=ticker in state.portfolio().positions)
        # Stored SEBI enforcement orders for this stock (weekly refresh).
        # Display only — "no block just show".
        sebi = []
        try:
            from .. import db
            sebi = db.load_sebi_orders(ticker)[:10]
        except Exception:
            log.exception("sebi events load failed")
        # Option chain for this stock: today's snapshot row (daily job or
        # the owner's read-now button), shown ONLY while fresh — a stale
        # chain never wears today's confidence. Owner order 2026-09-08.
        chain = {"row": None, "asof": "", "days": 0, "no_fo": False,
                 "deterioration": getattr(ext, "chain_deterioration", None),
                 "msg": request.query_params.get("chain", "")}
        try:
            from trading.options_chain import is_fresh
            oc = state.portfolio().option_chain or {}
            crow = (oc.get("rows") or {}).get(ticker)
            chain["asof"] = str(oc.get("asof") or "")
            chain["days"] = len((oc.get("history") or {}).get(ticker) or [])
            chain["no_fo"] = ticker in (oc.get("skipped_no_fo") or [])
            if isinstance(crow, dict) and is_fresh(chain["asof"]):
                chain["row"] = crow
        except Exception:
            log.exception("chain context failed")
        # Owner decision 2026-11-26: the pre-rise label, from the same stored
        # bars. Display only.
        pre = {"reading": None, "text": ""}
        try:
            from trading import pre_rise as _pre_rise
            pre["reading"] = _pre_rise.reading(df)
            pre["text"] = _pre_rise.describe(pre["reading"])
        except Exception:
            log.exception("pre-rise reading failed")
            pre["text"] = "could not be computed"
        detail = {"ticker": ticker, "view": view, "by_family": by_family,
                  "bars": len(df), "news": news_detail,
                  "sebi": sebi, "chain": chain, "pre_rise": pre,
                  "stage": stage, "stage_meta": STAGE_META[stage["stage"]]}
    return templates.TemplateResponse(
        request, "triggers.html",
        {
            "user": user,
            "active": "triggers",
            "tw": state.portfolio().trigger_watch or {},
            "price_info": price_info,
            "rows": [],
            "watchlist": [],
            "no_history": [],
            "n_triggers": len(TRIGGERS),
            "n_computable": sum(1 for t in TRIGGERS if t.ohlcv_ready),
            "n_external": len(EXTERNAL),
            "n_external_wired": len(EXTERNAL_WIRED),
            "n_external_pending": len(EXTERNAL_PENDING),
            "gate_rows": GATE_ROWS,
            "score_note": SCORE_NOTE,
            "pre_rise": _pre_rise_note(),
            "universe": _universe_names(),
            "detail": detail,
            "detail_ticker": ticker,
        },
    )
