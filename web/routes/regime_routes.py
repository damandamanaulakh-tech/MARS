"""Regime + Ocean engine status page."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import auth, state as app_state
from ..templating import templates


router = APIRouter()
_LAST_REGIME = None
_LAST_REGIME_AT: Optional[datetime] = None


@router.get("/engine", response_class=HTMLResponse)
def engine_view(request: Request):
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)

    global _LAST_REGIME, _LAST_REGIME_AT
    # Refresh regime read every 15 min max (network-bound)
    needs_refresh = (
        _LAST_REGIME is None
        or _LAST_REGIME_AT is None
        or (datetime.utcnow() - _LAST_REGIME_AT).total_seconds() > 900
    )
    if needs_refresh:
        try:
            from trading.regime import fetch_regime
            _LAST_REGIME = fetch_regime()
            _LAST_REGIME_AT = datetime.utcnow()
        except Exception as e:
            _LAST_REGIME = None

    # AUDIT FIX B2 (2026-08-09): the page showed "OCEAN ACTIVE" from
    # regime.ocean_active alone while the owner's park switch had Ocean off —
    # mis-explaining the empty book. The template needs the real switch.
    cfg = app_state.cfg()
    return templates.TemplateResponse(
        request, "engine.html",
        {
            "user": auth.current_user(request),
            "active": "engine",
            "regime": _LAST_REGIME,
            "regime_at": _LAST_REGIME_AT,
            "ocean_enabled": bool(getattr(cfg, "ocean_enabled", False)),
            # Row E22 (2026-12-01): the cards printed "50% size" from
            # sizing_multiplier_*, which no buy path reads (XR-053). What the
            # regime does change is the cash held back and whether new
            # score-based buys may open — printed from the code instead.
            "reserve_pct": _reserve_pct(_LAST_REGIME),
            "everest": _everest_verdict(_LAST_REGIME, cfg),
            "vix_reentry": bool(getattr(cfg, "correction_vix_reentry", True)),
            "correction_brake": bool(getattr(cfg, "correction_brake_enabled", True)),
            "flow_status": _flow_status(),
        },
    )


def _everest_verdict(regime, cfg) -> dict:
    """ONE reading for the Everest card's badge, border and headline (row
    E22, 2026-12-01), mirroring engine.scan: an untrusted reading brakes only
    when the last MEASURED regime was correction or panic
    (engine._sticky_regime_brake); a correction with the owner's brake off
    still lets scored buys through."""
    try:
        last = (getattr(app_state.portfolio(), "last_regime", None) or "").lower()
    except Exception:
        last = ""
    if regime is None:
        return {"active": False, "text": "No regime reading yet"}
    if not getattr(regime, "feed_ok", True):
        if last in ("correction", "panic"):
            return {"active": False,
                    "text": f"Feed not trusted — the engine keeps the last measured regime's brake ({last})"}
        if last:
            return {"active": True,
                    "text": f"Feed not trusted — the last measured regime ({last.replace('_', ' ')}) sets no brake"}
        return {"active": True,
                "text": "Feed not trusted — no measured regime stored, so no brake is applied"}
    if regime.everest_active:
        return {"active": True, "text": "Regime allows new buys"}
    if regime.regime == "correction" and not bool(getattr(cfg, "correction_brake_enabled", True)):
        return {"active": True, "text": "Regime allows new buys — your correction brake is OFF"}
    reentry = (" (unless the VIX-crush re-entry fires)"
               if bool(getattr(cfg, "correction_vix_reentry", True)) else "")
    return {"active": False, "text": "Regime stops new scored buys" + reentry}


def _reserve_pct(regime) -> Optional[int]:
    """The reserve the engine applies for this reading. On a reading the
    feed does not trust the engine uses the last MEASURED regime
    (engine.scan, XR-050), so the page does too — never the fallback's 0%."""
    try:
        from trading.risk_v2 import DYNAMIC_CASH_RESERVE
        name = regime.regime if getattr(regime, "feed_ok", True) else (
            getattr(app_state.portfolio(), "last_regime", None) or None)
        if not name:
            return None
        return round(float(DYNAMIC_CASH_RESERVE[name]) * 100)
    except Exception:
        return None


def _flow_status() -> dict:
    """Owner 2026-07-26: "FII 5-day net — why its not wired yet?" It IS wired;
    the SOURCE is dead (NSE blocks cloud IPs, committed CSV ends Sep-2024).
    Show that plainly instead of the old literal 'not wired'."""
    try:
        from trading.signals.flows import flow_status
        return flow_status()
    except Exception as e:
        return {"state": "DATA_NEEDED", "why": f"flow check failed: {e}",
                "newest": None, "age_days": None, "fii_5d_net": None}


@router.post("/engine/refresh")
def engine_refresh(request: Request):
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    global _LAST_REGIME, _LAST_REGIME_AT
    try:
        from trading.regime import fetch_regime
        _LAST_REGIME = fetch_regime()
        _LAST_REGIME_AT = datetime.utcnow()
    except Exception:
        pass
    return RedirectResponse("/engine", status_code=303)
