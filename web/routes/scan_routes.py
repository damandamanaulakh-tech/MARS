"""Scan + refresh routes."""

from __future__ import annotations

import logging
import threading

from trading import decision_evidence as de, entry_rules, quote_evidence as qe
from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import auth, market_gate, market_panels as mp, market_whatif, nse_files, score_record, state, stock_checks
from ..templating import templates


def _odds_bands() -> list:
    """What followed a Momentum score in 11 years; a missing file costs the card, never the page."""
    try:
        return score_record.bands()
    except Exception:                                   # noqa: BLE001
        log.exception("past odds")
        return []


def _funnel(p) -> list:
    """What each check left out; a damaged record costs the card, never the page."""
    try:
        return market_whatif.funnel(p)
    except Exception:                                   # noqa: BLE001
        log.exception("what each check left out")
        return []


log = logging.getLogger(__name__)
router = APIRouter()

_SCAN_LOCK = threading.Lock()
_SCAN_RUNNING = False
_LAST_SCAN_ERROR: str | None = None


def _momentum_preset():
    from trading.modes import get_preset
    return get_preset("nifty200_momentum")


def _universe_badge(cfg, p) -> dict:
    """What the 🎯 badge prints: the names the scan ACTUALLY reads.

    2026-10-16: engine.scan_universe drops every fund unit (ETF / liquid
    fund) that is not held, so a list carrying them is scanned SHORT of its
    length until the weekly rebuild removes them. The badge counts what is
    scanned and names how many were skipped, rather than calling the whole
    list "scanned in full"."""
    custom = list(getattr(cfg, "custom_universe", ()) or ())
    if not custom:
        return {"custom_universe_n": 0, "custom_universe_funds": 0}
    try:
        from trading.universes import fund_unit_tickers
        funds = fund_unit_tickers()
        held = set(getattr(p, "positions", {}) or {})
        skipped = sum(1 for t in custom if t in funds and t not in held)
    except Exception:
        skipped = 0
    return {"custom_universe_n": len(custom) - skipped,
            "custom_universe_funds": skipped}


def _next_friday():
    """The next scheduled batch rebuild: the weekly block's Friday slot."""
    from datetime import date, timedelta
    today = date.today()
    return today + timedelta(days=(4 - today.weekday()) % 7)


def _institutional(picks) -> dict:
    """{ticker: institutional holding row} for the scanned picks.

    ADOPTED 2026-08-29 (owner order "go ... 2") from the AshStocks review,
    which surfaces quarterly shareholdings on its scan rows. The data was
    already committed here and already parsed by external_panels for the
    /register page; this only puts it on the screen the owner buys from.

    QUARTERLY, never live: the numbers are as of the shareholding filing,
    which the page states and the tooltip dates. A stock whose filing is not
    stored yet reads as an em dash, never a zero. One database read a page
    (row D30), in front of the August 2026 file; no network.

    external_panels is a display module; a page route may import it (the
    boundary test bars engine/risk/orders/danger, not routes).
    """
    out: dict[str, dict] = {}
    try:
        from trading import company_facts, external_panels
        company_facts.warm((pk or {}).get("ticker") for pk in picks or [])         # row D30: one read for the page
    except Exception:
        log.exception("institutional holdings unavailable")
        return out
    for pk in picks or []:
        t = (pk or {}).get("ticker")
        if not t or t in out:
            continue
        try:
            row = external_panels.institutional_holdings(t)
        except Exception:
            log.exception("institutional holdings failed for %s", t)
            row = None
        if row:
            out[t] = {**row, "pledge": company_facts.stored(t).get("pledge")}
    return out



def _resting_orders(p) -> list:
    """Open limit orders for the table, each with the moment its day validity
    ends (S13 review, 14 Dec: the 15:25 rule turns on the IST placement time,
    so the table shows both in IST). Copies - the stored orders are untouched."""
    from trading.orders import valid_until_ist
    out = []
    for o in (p.pending_orders or []):
        if o.get("status") != "open":
            continue
        row = dict(o)
        until = valid_until_ist(o)
        row["valid_until"] = until.strftime("%a %d %b, %H:%M IST") if until else "—"
        out.append(row)
    return out

@router.get("/scan", response_class=HTMLResponse)
def scan_view(request: Request, error: str | None = None):
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    p = state.portfolio()
    cfg = state.cfg()
    with _SCAN_LOCK:
        running = _SCAN_RUNNING
        last_err = _LAST_SCAN_ERROR

    from collections import Counter
    from trading.category_budget import LABELS, MOMENTUM, OWNER_SEGMENTS
    scan_mode = (p.scan_matrix or {}).get("mode") or MOMENTUM
    scan_mode = scan_mode if scan_mode in OWNER_SEGMENTS else MOMENTUM
    picks = p.last_scan_picks or []
    piano = _build_piano(p.scan_matrix or {})
    # Owner order 2026-11-26 ("Watch Floor - 55 and above"): the label is
    # computed here for the page and never written onto the stored picks.
    watch = None
    try:
        from .. import market_panels as _mp
        _m = p.scan_matrix if isinstance(p.scan_matrix, dict) else {}
        _buy = float(_m.get("score_floor", entry_rules.floor_of(cfg)))
        _watch = float(getattr(cfg, "watch_floor", 55.0) or 0.0)
        watch = {"floor": _watch, "buy_floor": _buy,
                 "segment": LABELS.get(scan_mode, "this segment"),
                 "labels": {r.get("ticker"): _mp.watch_label(r.get("score"), _buy, _watch)
                            for r in picks if isinstance(r, dict)}}
    except Exception:
        log.exception("watch labels failed")
    # The owner's funnel arithmetic (their design 2026-08-13: "in real life
    # capital amount is fixed once i use 60-70% then cant use as using
    # here") — how many of these picks today's cash can actually fund, by
    # the same math risk.can_open enforces. Display only; a broken compute
    # hides the card, never the page.
    slots = None
    try:
        from trading.slots import slot_view
        # Audit F-14: each pick sized on the live slab ladder, from its own
        # score and STORED close history (no network on a page render).
        # Owner order 2026-10-04: the picks' own category share caps the
        # count too — the pass that produced them is named on the matrix.
        slots = slot_view(p, cfg, picks=picks, close_of=_desk_close_loader(),
                          category=((p.scan_matrix or {}).get("mode")
                                    or getattr(cfg, "mode", None)))
    except Exception:
        log.exception("slot view failed")
    # ADOPTED 2026-08-29 (owner order "go ... 2") from the AshStocks review:
    # it puts quarterly institutional shareholdings on the scan rows. AM07
    # held the same data — richer (FII/DII/MF/insurance + holder counts +
    # pledge, two quarters, 193 symbols) — but only inside /register, which
    # is not the screen the owner buys from. Nothing is fetched here.
    holdings = _institutional(picks)
    from .. import strategy_batch
    from ..clock import ist_today_iso
    from uuid import uuid4
    batch_status = strategy_batch.status(p)
    batch_request_id = f"{ist_today_iso()}:{uuid4()}"
    # F8: sector counts of the scanned picks
    sector_counts = Counter(cfg.sector_map.get(pk.get("ticker"), "Unknown")
                            for pk in picks)
    # F8: virtual shadow-book summary + rows (unbought YES picks marked to mkt)
    vbook = list((p.virtual_book or {}).values())
    vbook.sort(key=lambda v: -(v.get("pnl_pct") or 0))
    v_open = [v for v in vbook if v.get("status") == "open"]
    v_closed = sorted((v for v in vbook if v.get("status") != "open"), key=lambda v: str(v.get("exit_at") or ""), reverse=True)
    v_summary = {
        "count": len(vbook),
        "open": len(v_open),
        "target_hits": sum(1 for v in v_closed if v.get("status") == "target"),
        "stop_hits": sum(1 for v in v_closed if v.get("status") == "stop"),
        "open_avg": round(sum(v.get("pnl_pct", 0) for v in v_open) / len(v_open), 2) if v_open else 0.0,
    }
    return templates.TemplateResponse(
        request, "scan.html",
        {
            "user": auth.current_user(request),
            "active": "scan",
            # AUDIT FIX B8: ticket placeholders derive from the real momentum
            # preset instead of a hardcoded number that rots (it said "5"
            # while the live target was +12).
            "preset_stop": round(abs(_momentum_preset().stop_loss_pct) * 100, 1),
            "preset_target": round(_momentum_preset().take_profit_pct * 100, 1),
            "segments": {segment: LABELS[segment] for segment in OWNER_SEGMENTS},
            "scan_mode": scan_mode,
            "picks": picks,
            "beats": stock_checks.beats(p),
            "signals": score_record.signals_of(p, [k.get("ticker") for k in (picks or []) if isinstance(k, dict)]),
            "odds_bands": _odds_bands(),
            "funnel": _funnel(p),
            "watch": watch,
            "volume_view": _volume_gates_view(p.scan_matrix or {}, cfg),
            "pre_rise_on": _pre_rise_on(p),
            "slots": slots,
            **_universe_badge(cfg, p),
            # Owner ask 2026-09-04: this week's batch, on the screen they buy
            # from. Rebuilt Friday 16:30 IST; Monday only if Friday is missed.
            "universe_batch": p.universe_batch or {},
            "dashboard_carried_held": sum(t in p.positions for t in (p.universe_batch or {}).get("dashboard_carried") or []),
            # owner 2026-10-11 item 15: per-name moves, newest first
            "universe_ledger": list(reversed(
                (getattr(p, "universe_ledger", None) or [])[-400:])),
            # OWNER ORDER 2026-09-11: the card states whether the three-formula
            # filter is merely showing or actually gating, so the screen can
            # never imply a control it isn't exercising.
            "multi_gate_on": bool(getattr(cfg, "multi_formula_gate", False)),
            "next_rebuild": _next_friday().isoformat(),
            "skipped": p.last_scan_skipped or [],
            "intraday_data": getattr(p, "intraday_data_status", {}) or {},
            "opened": p.last_scan_opened or [],
            "last_scan": p.last_scan,
            "running": running,
            "error": error or last_err,
            "sector_counts": sorted(sector_counts.items(), key=lambda kv: -kv[1]),
            "vbook": v_open[:25] + v_closed[:15],       # both kinds, whichever fills up first
            "v_summary": v_summary,
            "holdings": holdings,
            "nse_tags": nse_files.tags_for([pk["ticker"] for pk in picks if pk.get("ticker")]),
            "strategy_batch": batch_status,
            "strategy_batch_request_id": batch_request_id,
            "piano": piano,
            "pending_orders": _resting_orders(p),
            "be_watch": _load_be_watch(),
            # Owner order 2026-10-12 (item 30i): the sector-moves strip and the
            # scan-coverage card moved here from the dashboard. Same panels,
            # same safety wrapper — a broken panel hides, the page renders.
            "sectors": mp.safe_panel(mp.sector_panel),
            "filings": mp.safe_panel(mp.filings_panel),
            "coverage": mp.safe_panel(mp.coverage_panel),
            # Owner order 2026-12-01: the Structural flags card moved here from
            # the Dashboard unchanged (same stored reading, same markup).
            "scan_flags": (p.scan_matrix or {}).get("flags") or {},
        },
    )


# 🎹 Parameter Piano — turn the scan_matrix into grid sections. Every cell is
# a REAL computed check for one ticker; nothing is padded or invented.
_STUB_FACTORS: set = set()   # last stub (short_interest) went live 2026-08-23 (Node 7)
# Derived from trading/candles.py so a new structure can never be mis-styled
# here: gate-capable names colour the confirm lane, bearish names get the ⚠.
from trading import candles as _candles  # noqa: E402

_CANDLE_HIT = {"breakout", "urr"} | set(_candles._PATTERN_FUNCS)
_BEARISH_NAMES = set(_candles.BEARISH_PATTERNS)
_STRUCT_DEFS = {
    "breakout": "Closes above the last 20 days' high, in the upper half of the bar, on big volume. The engine's main entry trigger.",
    "urr": "Upthrust-Result-Retest: price pokes above resistance, pulls back, then holds on the retest. Confirms the level is real.",
    "engulfing": "A red bar completely swallowed by the next green bar. Buyers took control in one session.",
    "hammer": "Long lower shadow, tiny upper one. Sellers pushed down all day and failed — bottom reversal.",
    "morning_star": "Big red, then a small pause bar, then green closing above the red bar's middle. Three-day bottom turn.",
    "piercing": "Red bar, then green opening lower but closing past its midpoint. Buyers stepped in hard.",
    "tweezer_bottom": "Two bars bottoming at the same low — the floor held twice.",
    "three_soldiers": "Three strong green bars each closing higher. Sustained buying.",
    "inverted_hammer": "Long upper shadow after a fall — buyers tested higher. Needs next-day confirmation.",
    "bullish_harami": "Big red bar, then a small green body inside it. Selling pressure fading.",
    "bearish_engulfing": "⚠ A green bar swallowed by the next red bar. Sellers took control — top warning.",
    "evening_star": "⚠ Big green, pause, then red closing below the green's middle. Three-day top turn.",
    "dark_cloud_cover": "⚠ Green bar, then red opening above it and closing below its midpoint. Buyers trapped.",
    "tweezer_top": "⚠ Two bars topping at the same high — the ceiling held twice.",
    "three_black_crows": "⚠ Three strong red bars each closing lower. Sustained selling.",
    "shooting_star": "⚠ Long upper shadow, tiny lower one. Rally rejected at the top.",
    "doji": "Open and close almost equal — indecision. The trend is pausing, direction unclear.",
    "marubozu": "Body fills the whole bar, no shadows. One side in complete control that day.",
    "three_inside_up": "Harami (small green inside a big red) plus a third green closing above the red bar's open. Confirmed bottom turn.",
    "three_outside_up": "Bullish engulfing plus a third green bar closing higher still. The reversal followed through.",
    "three_line_strike": "Three falling red bars, then one green bar that takes back the whole decline in a day.",
    "abandoned_baby_bull": "Red bar, a doji gapping below it, then a green bar gapping back up. Sellers abandoned overnight — rare and strong.",
    "kicker_bull": "Red bar, then a green bar that opens ABOVE the red bar's open and never trades back into it. Sharpest one-bar turn.",
    "dragonfly_doji": "Doji with a long lower tail after a fall — sellers pushed all day and were fully rejected. Needs next-day confirmation.",
    "morning_doji_star": "Morning star whose pause bar is a true doji — even stronger indecision before the up-turn.",
    "three_inside_down": "⚠ Harami (small red inside a big green) plus a third red closing below the green bar's open. Confirmed top turn.",
    "three_outside_down": "⚠ Bearish engulfing plus a third red bar closing lower still. The breakdown followed through.",
    "abandoned_baby_bear": "⚠ Green bar, a doji gapping above it, then a red bar gapping back down. Buyers abandoned overnight.",
    "kicker_bear": "⚠ Green bar, then a red bar opening BELOW its open and never looking back. Sharpest one-bar top.",
    "gravestone_doji": "⚠ Doji with a long upper tail — the whole rally was sold back by the close.",
    "hanging_man": "⚠ Hammer shape after a RISE — the first crack in an uptrend.",
    "evening_doji_star": "⚠ Evening star whose pause bar is a true doji — stronger top signal.",
    "bearish_harami": "⚠ Big green bar, then a small red body inside it. Buying pressure fading.",
    "spinning_top": "Small body, long shadows both sides — a genuine coin-flip day. Neither side won.",
}


def _factor_cell(f: str, v, t: str) -> tuple[str, str]:
    """One (cls, tip) for a 0-100 factor value — shared by the piano grid
    and the per-parameter page so the two can never disagree."""
    if f in _STUB_FACTORS:
        return "waiting", f"{t} · {f} stub — no live feed"
    if v is None:
        return "waiting", f"{t} · {f} not computed"
    if v >= 60:
        return "hit", f"{t} · {f} {v:.0f}"
    if v >= 40:
        return "weak", f"{t} · {f} {v:.0f}"
    return "blocked", f"{t} · {f} {v:.0f}"


def _candle_cell(lbl: str, t: str) -> tuple[str, str]:
    if lbl in _CANDLE_HIT:
        return "hit", f"{t} · supporting candle {lbl} · advisory only"
    if lbl == 'no_pattern':
        return "waiting", f"{t} · no supporting pattern · does not block eligible buys"
    return "waiting", f"{t} · candle {lbl or 'unavailable'} · advisory only"


def _outcome_cell(oc: str, t: str) -> tuple[str, str]:
    if oc == "opened":
        return "hit", f"{t} · OPENED"
    if oc:
        return "blocked", f"{t} · gate: {oc}"
    return "waiting", f"{t} · scored, not selected"


def _volume_cell(vol, part: str, summary: dict) -> tuple[str, str]:
    """(cell class, label) for one stock's volume reading. `part` = "t" (the
    trend, Gate 1) or "s" (the spike, Gate 2). Green = at or above the mark.
    A miss is red only where the gate could refuse a buy in that pass, amber
    where it is a reading; grey = off in this segment or could not be read."""
    gate = (summary or {}).get("gate1" if part == "t" else "gate2") or {}
    if part == "t" and gate.get("applies") is False:
        return "waiting", "off in this segment"
    if not isinstance(vol, dict) or vol.get(part + "k") is None:
        return "waiting", "could not be read"
    ratio = vol.get(part + "r")
    label = f"{ratio:.2f}×" if isinstance(ratio, (int, float)) else "—"
    need = gate.get("need")
    if isinstance(need, (int, float)):
        label += f" (needs {need:g}×)"
    if vol.get(part + "k"):
        return "hit", label
    return ("blocked" if gate.get("blocks") else "weak"), label


PRE_RISE_MAX_AGE_DAYS = 7     # a stored reading older than this is not shown as current


def _pre_rise_on(p, today=None) -> dict:
    """{ticker: stored pre-rise reading} for the stocks whose label is on in
    the last stored trigger pass. A page view computes nothing; a reading on
    bars older than a week is left out rather than shown as current."""
    from datetime import date as _date, datetime as _datetime
    out: dict = {}
    today = today or _datetime.utcnow().date()
    rows = ((getattr(p, "trigger_watch", None) or {}).get("rows") or {})
    for ticker, row in rows.items():
        reading = row.get("pre_rise") if isinstance(row, dict) else None
        if not (isinstance(reading, dict) and reading.get("on")):
            continue
        try:
            age = (today - _date.fromisoformat(str(reading.get("asof"))[:10])).days
        except Exception:                                      # noqa: BLE001
            continue
        if 0 <= age <= PRE_RISE_MAX_AGE_DAYS:
            out[ticker] = reading
    return out


def _volume_gates_view(matrix: dict, cfg) -> dict | None:
    """The two volume gates of the last stored pass, for the Scan page. None
    when that pass recorded no readings (a record stored before the gates)."""
    summary = matrix.get("volume_gates") if isinstance(matrix, dict) else None
    if not isinstance(summary, dict):
        return None
    from trading.category_budget import LABELS
    mode = str(matrix.get("mode") or "")
    refuses_in = []
    if bool(getattr(cfg, "volume_gate2_enabled", True)):
        refuses_in = [LABELS.get(m, str(m)) for m in (getattr(cfg, "volume_gate2_block_modes", ()) or ())]
    return {"segment": LABELS.get(mode, mode or "this segment"),
            "bars": "5-minute" if mode == "intraday" else "daily",
            "ts": matrix.get("ts"), "of": summary.get("of"),
            "gate1": summary.get("gate1") or {}, "gate2": summary.get("gate2") or {},
            "gate1_switch": bool(getattr(cfg, "volume_gate1_enabled", True)),
            "gate2_switch": bool(getattr(cfg, "volume_gate2_enabled", True)),
            "refuses_in": refuses_in,
            "short": int(getattr(cfg, "volume_short_days", 5)),
            "long": int(getattr(cfg, "volume_long_days", 20)),
            "lookback": int(getattr(cfg, "volume_gate2_lookback", 20))}


def _build_piano(matrix: dict) -> dict | None:
    rows = matrix.get("rows") or {}
    if not rows:
        return None
    floor = float(matrix.get("score_floor", 55.0))
    factor_names: list[str] = []
    for r in rows.values():
        for k in (r.get("c") or {}):
            if k not in factor_names:
                factor_names.append(k)

    sections: list[dict] = []
    n = 0

    def _add(name: str, cells: list[dict], key: str = "") -> None:
        nonlocal n
        for c in cells:
            n += 1
            c["n"] = n
        hits = sum(1 for c in cells if c["cls"] == "hit")
        sections.append({"name": name, "key": key, "cells": cells, "hit": hits,
                         "total": len(cells)})

    tickers = list(rows.keys())
    for f in factor_names:
        cells = [dict(zip(("cls", "tip"),
                          _factor_cell(f, (rows[t].get("c") or {}).get(f), t)),
                      t=t)
                 for t in tickers]
        _add(f.replace("_", " "), cells, key=f)

    _add(f"score ≥ {floor:g}", [
        {"t": t, "cls": "hit" if rows[t].get("score", 0) >= floor else "blocked",
         "tip": f"{t} · total {rows[t].get('score', 0)}"} for t in tickers],
        key="score")
    _add("timing", [
        {"t": t, "cls": "hit" if rows[t].get("timing") else "blocked",
         "tip": f"{t} · timing {'pass' if rows[t].get('timing') else 'fail'}"}
        for t in tickers], key="timing")
    # Owner decision 2026-11-26: the two volume gates as their own lanes. A
    # scan record stored before this (no readings) gets no lane — never a row
    # of blanks.
    if any(isinstance(rows[t].get("vol"), dict) for t in tickers):
        summary = matrix.get("volume_gates") if isinstance(matrix.get("volume_gates"), dict) else {}
        for name, key, part in (("volume trend (gate 1)", "vol_trend", "t"),
                                ("volume spike (gate 2)", "vol_spike", "s")):
            cells = []
            for t in tickers:
                cls, label = _volume_cell(rows[t].get("vol"), part, summary)
                cells.append({"t": t, "cls": cls, "tip": f"{t} · {name}: {label}"})
            _add(name, cells, key=key)
    _add("absolute momentum (6m > 0)", [
        {"t": t, "cls": "hit" if rows[t].get("abs_mom") else "blocked",
         "tip": f"{t} · 6m return {'positive' if rows[t].get('abs_mom') else 'negative'}"}
        for t in tickers], key="abs_mom")

    candle_cells = []
    for t in tickers:
        cls, tip = _candle_cell(rows[t].get("candle") or "", t)
        candle_cells.append({"t": t, "cls": cls, "tip": tip})
    _add("candle assistance", candle_cells, key="candle")

    # Owner ask 2026-07-26: every candle structure its OWN lane, so a single
    # structure can be tapped and its pass/fail stock list read.
    struct_names = []
    for r in rows.values():
        for k in (r.get("structures") or {}):
            if k not in struct_names:
                struct_names.append(k)
    for name in struct_names:
        cells = []
        for t in tickers:
            observed = (rows[t].get("structures") or {}).get(name)
            fired = observed is True
            bearish = name in _BEARISH_NAMES
            cls = ("blocked" if bearish else "hit") if fired else "waiting"
            cells.append({"t": t, "cls": cls,
                          "tip": f"{t} · {name.replace('_',' ')}: "
                                 f"{'unavailable' if observed is None else 'YES' if fired else 'no'}"
                                 f"{' (bearish warning)' if bearish and fired else ''}"})
        _add(("⚠ " if name in _BEARISH_NAMES else "") + name.replace("_", " "),
             cells, key=f"struct:{name}")

    outcome_cells = []
    for t in tickers:
        cls, tip = _outcome_cell(rows[t].get("outcome") or "", t)
        outcome_cells.append({"t": t, "cls": cls, "tip": tip})
    _add("outcome", outcome_cells, key="outcome")

    total = sum(s["total"] for s in sections)
    hits = sum(s["hit"] for s in sections)
    return {"ts": matrix.get("ts"), "mode": matrix.get("mode"),
            "universe_size": matrix.get("universe_size"),
            "scanned": len(tickers), "sections": sections,
            "hits": hits, "total": total}


# Plain-language definition of every parameter — what it measures, the exact
# pass rule, and WHERE IN THE CODE to change it (the user's explicit ask:
# "so i can change in code if i need"). Unknown/new factor keys fall back to
# a generic entry so the page never breaks when a mode adds a factor.
_PARAM_DEFS: dict[str, dict] = {
    "momentum": {
        "title": "Momentum (6m + 12m, volatility-adjusted)",
        "what": ("Price strength over the last 6 and 12 months, divided by how "
                 "shaky the ride was, then ranked against every scanned stock. "
                 "The core buying signal of the momentum mode."),
        "rule": "6m and 12m return ÷ volatility, percentile-ranked, blended 50/50. 62+ = pass (the live floor).",
        "knob": "trading/strategies/nifty200_momentum.py (lookbacks) · blend vs quality: trading/config.py quality_blend_pct"},
    "quality": {
        "title": "Quality",
        "what": ("Business health — profitability, debt, earnings stability. "
                 "Blended into the momentum score so junk rallies rank lower."),
        "rule": "0–100 quality score, blended 35% with momentum. 62+ = pass (the live floor).",
        "knob": "trading/quality.py · blend weight: trading/config.py quality_blend_pct"},
    "momentum_1m": {
        "title": "1-month momentum",
        "what": "Short-term price push over ~21 trading days.",
        "rule": "0–100; 62+ = pass (the live floor), under 40 = blocked.",
        "knob": "trading/scoring.py score_momentum_1m · weight: trading/modes.py WEIGHTS"},
    "volume_expansion": {
        "title": "Volume expansion",
        "what": "Is trading volume swelling vs its own recent normal? Big moves need fuel.",
        "rule": "0–100 vs 20-day baseline; 62+ = pass (the live floor).",
        "knob": "trading/scoring.py score_volume_expansion (up-days only) · weight: trading/modes.py WEIGHTS"},
    "earnings_growth": {
        "title": "Earnings growth",
        "what": "Is the company's profit actually growing (latest reported numbers)?",
        "rule": "0–100 from reported growth; 62+ = pass (the live floor).",
        "knob": "trading/scoring.py score_earnings_growth · weight: trading/modes.py WEIGHTS"},
    "catalyst": {
        "title": "Catalyst (news)",
        "what": ("Live news sentiment for the stock, plus the FII money-flow "
                 "tide. Neutral 50 when no news feed key is set."),
        "rule": "0–100; 62+ = pass (the live floor).",
        "knob": "trading/signals/news.py + flows.py · weight: trading/modes.py WEIGHTS"},
    "relative_strength": {
        "title": "Relative strength vs Nifty",
        "what": "Is this stock beating the index itself? Leaders outrun the market.",
        "rule": "0–100 vs benchmark; 62+ = pass (the live floor).",
        "knob": "trading/scoring.py score_relative_strength · weight: trading/modes.py WEIGHTS"},
    "vol_adj_upside": {
        "title": "Volatility-adjusted upside",
        "what": "Recent gains per unit of wobble — smooth risers over wild swingers. "
                "Exactly: the last month's return divided by the stock's ANNUAL "
                "volatility (so not a Sharpe ratio, which would compare like with like).",
        "rule": "0–100 (50 = flat month; a month's gain equal to a year's volatility = 100); 62+ = pass (the live floor).",
        "knob": "trading/scoring.py score_vol_adj_upside · weight: trading/modes.py WEIGHTS"},
    "short_interest": {
        "title": "Short interest (futures-OI proxy)",
        "what": ("Bets against the stock, read from futures open interest — "
                 "a PROXY: true borrowed-share data has no free NSE source. "
                 "OI rising while price falls = shorts building = LOW score; "
                 "OI falling while price rises = short covering = HIGH. Only "
                 "~278 F&O names have futures; everything else reads neutral "
                 "50, and so does a panel older than 10 days — stale OI is "
                 "never dressed up as today's shorts. SWITCHED OFF in the score by "
                 "default since 23 Dec 2026 (it then reads neutral 50 for every "
                 "stock): tested over two years, it said nothing about later returns."),
        "rule": "0–100; 50 = neutral / switched off / no F&O / stale panel. Weight 5% in swing & positional only.",
        "knob": "MARS Den, Algo settings: Futures Open Interest in Score · trading/signals/futures_oi.py · NSE's daily F&O file"},
    "analyst_revision": {
        "title": "Analyst revisions",
        "what": "Are analysts raising or cutting their estimates for this stock?",
        "rule": "0–100; 62+ = pass (the live floor).",
        "knob": "trading/scoring.py _analyst_revision_score · weight: trading/modes.py WEIGHTS"},
    "breakout_quality": {
        "title": "Breakout quality",
        "what": "How clean is the price breakout — new high on real volume vs a messy poke.",
        "rule": "0–100; 62+ = pass (the live floor).",
        "knob": "trading/scoring.py score_breakout_quality · weight: trading/modes.py WEIGHTS"},
    "sector_alignment": {
        "title": "Sector alignment",
        "what": ("Is the stock's whole sector in favour? Includes the policy "
                 "boost (govt push) and hot-sector rotation bonus."),
        "rule": "0–100; 62+ = pass (the live floor).",
        "knob": "trading/scoring.py score_sector_alignment · weight: trading/modes.py WEIGHTS"},
    "score": {
        "title": "Total score vs floor",
        "what": ("All parameter scores weighted together into one 0–100 number. "
                 "Below the floor the stock cannot be bought, full stop."),
        "rule": "Weighted sum ≥ the mode's floor (shown live on this page).",
        "knob": "trading/config.py min_score_to_enter · per-mode: trading/modes.py PRESETS"},
    "timing": {
        "title": "Entry timing",
        "what": ("The mode's own 'is TODAY the day' check — e.g. price near "
                 "breakout, not overextended. A great stock on a bad day waits."),
        "rule": "Pass/fail per mode.",
        "knob": "trading/modes.py PRESETS (breakout_threshold_pct etc.)"},
    "vol_trend": {
        "title": "Volume Gate 1 — volume trend",
        "what": ("Is the stock trading more than usual lately? The average "
                 "volume of the last 5 bars divided by the average of the last "
                 "20. A bar is a 5-minute bar in Intraday and a day in the "
                 "other segments. This has always been one half of the timing "
                 "check; it is shown here on its own."),
        "rule": ("Needs each segment's own mark: Intraday 1.5×, Short 1.3×, "
                 "Swing 1.2×, Positional 1.2×. Off in Momentum. A stock below "
                 "the mark fails timing and is not bought, unless Volume "
                 "Gate 1 is switched off in Settings."),
        "knob": "trading/timing.py passes_volume_confirm · mark: trading/modes.py PRESETS volume_confirm_ratio · switch: volume_gate1_enabled"},
    "vol_spike": {
        "title": "Volume Gate 2 — volume spike",
        "what": ("Did the latest bar itself trade heavily? The latest bar's "
                 "volume divided by the average of the 20 bars before it. "
                 "Owner decision 26 November 2026. Whether this gate improves "
                 "returns has not been tested in any segment."),
        "rule": ("1.5× or more. It refuses a buy only in Intraday (a stock "
                 "that cleared its score and timing but has no spike is not "
                 "bought). In Short, Swing, Positional and Momentum it is a "
                 "reading only. Amber = below the mark where it is only a "
                 "reading; red = below the mark where it refuses."),
        "knob": "trading/timing.py passes_volume_spike · trading/config.py volume_gate2_ratio, volume_gate2_block_modes · switch: volume_gate2_enabled"},
    "abs_mom": {
        "title": "Absolute momentum (own 6m > 0)",
        "what": ("The stock's OWN 6-month return must be positive — never buy "
                 "a name in its own downtrend, however good it ranks. Earned "
                 "4/4 test windows in search v3."),
        "rule": "6-month return > 0, else blocked.",
        "knob": "trading/engine.py _abs_mom_ok"},
    "candle": {
        "advisory": True,
        "title": "Candle assistance",
        "what": ("Candle patterns provide supporting evidence or warnings. "
                 "Intraday uses completed 5-minute bars; other segments use daily bars. "
                 "No pattern does not block an otherwise eligible buy. "
                 "Invalid or missing inputs stay unavailable."),
        "rule": "Advisory only. Protective exits remain independent; score, ranking and sizing are unchanged.",
        "knob": "trading/config.py candle_confirm_enabled · patterns: trading/candles.py"},
    "outcome": {
        "title": "Final outcome",
        "what": ("The end of the funnel for each stock this scan: OPENED, or "
                 "the exact gate that blocked it (cash, regime, sector cap…), "
                 "or scored-but-not-selected."),
        "rule": "Decision record — not a check.",
        "knob": "gates live across trading/engine.py scan()"},
}

_GENERIC_DEF = {
    "title": "",
    "what": "A 0–100 scored check computed at scan time for every stock.",
    "rule": "62+ = pass (the live floor), 40–59 = weak, under 40 = blocked.",
    "knob": "trading/scoring.py · weight: trading/modes.py WEIGHTS",
}


def _structure_page(request: Request, name: str, rows: dict, matrix: dict):
    """One candle structure: what it means + which stocks show it today."""
    bearish = name in _BEARISH_NAMES
    d = {"title": ("⚠ " if bearish else "") + name.replace("_", " ").title(), "advisory": True,
         "what": _STRUCT_DEFS.get(name, "A candlestick structure read from the daily bars."),
         "rule": ("BEARISH — never triggers a buy; shown as a warning on the desk."
                  if bearish else
                  "BULLISH — supporting evidence only; absence does not block an eligible entry."),
         "knob": "trading/candles.py · enable per-mode: trading/config.py candle_patterns"}
    groups = {"hit": [], "weak": [], "blocked": [], "waiting": []}
    for t, r in rows.items():
        observed = (r.get("structures") or {}).get(name)
        fired = observed is True
        bucket = ("blocked" if bearish else "hit") if fired else "waiting"
        groups[bucket].append({"t": t, "label": "Unavailable" if observed is None else "YES" if fired else "no",
                               "score": r.get("score", 0),
                               "outcome": r.get("outcome") or ""})
    for g in groups.values():
        g.sort(key=lambda c: -float(c["score"] or 0))
    return templates.TemplateResponse(
        request, "parameter.html",
        {"user": auth.current_user(request), "active": "scan",
         "key": name, "d": d, "groups": groups,
         "mode": matrix.get("mode"), "ts": matrix.get("ts"), "candle_policy": matrix.get('candle_policy'),
         "scanned": len(rows), "floor": float(matrix.get("score_floor", 55.0))})


@router.get("/scan/parameter/{key}")
def parameter_page(request: Request, key: str):
    """🎹 One piano note, in full: plain-language definition of the
    parameter + every stock it passed/weakened/blocked in the last scan,
    with values. The user's tap-a-parameter view.

    Auth added 2026-07-31: this page was reachable WITHOUT logging in and
    exposed the whole scan — every ticker, score and gate outcome."""
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    p = state.portfolio()
    matrix = p.scan_matrix or {}
    rows = matrix.get("rows") or {}
    floor = float(matrix.get("score_floor", 55.0))

    if key.startswith("struct:"):
        return _structure_page(request, key.split(":", 1)[1], rows, matrix)

    known_factors = set()
    for r in rows.values():
        known_factors.update((r.get("c") or {}).keys())
    specials = {"score", "timing", "vol_trend", "vol_spike", "abs_mom", "candle", "outcome"}
    if key not in specials and key not in known_factors and key not in _PARAM_DEFS:
        return RedirectResponse("/scan", status_code=303)

    d = dict(_PARAM_DEFS.get(key) or dict(_GENERIC_DEF,
                                          title=key.replace("_", " ").title()))
    if key == "score":
        d["rule"] = f"Weighted total must be ≥ {floor:g} (this mode's floor)."
    # live weight for factor keys, straight from the mode's recipe
    try:
        from trading.modes import WEIGHTS
        w = (WEIGHTS.get(matrix.get("mode")) or {}).get(key)
        if w is not None:
            d["rule"] += f" Weight in this mode: {w * 100:.0f}%."
    except Exception:
        pass

    groups: dict[str, list] = {"hit": [], "weak": [], "blocked": [], "waiting": []}
    for t, r in rows.items():
        if key in specials:
            if key == "score":
                cls = "hit" if r.get("score", 0) >= floor else "blocked"
                label = f"{r.get('score', 0):.0f}"
            elif key == "timing":
                cls = "hit" if r.get("timing") else "blocked"
                label = "pass" if r.get("timing") else "fail"
            elif key in ("vol_trend", "vol_spike"):
                cls, label = _volume_cell(
                    r.get("vol"), "t" if key == "vol_trend" else "s",
                    matrix.get("volume_gates") if isinstance(matrix.get("volume_gates"), dict) else {})
            elif key == "abs_mom":
                cls = "hit" if r.get("abs_mom") else "blocked"
                label = "6m +" if r.get("abs_mom") else "6m −"
            elif key == "candle":
                cls, tip = _candle_cell(r.get("candle") or "", t)
                label = (r.get("candle") or "n/a")
            else:  # outcome
                cls, tip = _outcome_cell(r.get("outcome") or "", t)
                label = r.get("outcome") or "not selected"
        else:
            v = (r.get("c") or {}).get(key)
            cls, _tip = _factor_cell(key, v, t)
            label = "stub" if key in _STUB_FACTORS else \
                ("—" if v is None else f"{v:.0f}")
        groups[cls].append({"t": t, "label": label,
                            "score": r.get("score", 0),
                            "outcome": r.get("outcome") or ""})
    for g in groups.values():
        g.sort(key=lambda c: -float(c["score"] or 0))

    return templates.TemplateResponse(
        request, "parameter.html",
        {"user": auth.current_user(request), "active": "scan",
         "key": key, "d": d, "groups": groups,
         "mode": matrix.get("mode"), "ts": matrix.get("ts"), "candle_policy": matrix.get('candle_policy'),
         "scanned": len(rows), "floor": floor})


# Lazy per-ticker candles for the detail row (positions + stale picks).
# Tiny TTL cache so 50 open DETAILS clicks don't re-hit Upstox.
_CNDL_CACHE: dict[str, tuple[float, list]] = {}
_CNDL_TTL = 900.0


@router.get("/candles/{ticker}.json")
def candles_json(request: Request, ticker: str):
    if not auth.current_user(request):
        return JSONResponse({"error": "auth"}, status_code=401)
    import time as _time
    now = _time.time()
    hit = _CNDL_CACHE.get(ticker)
    if hit and now - hit[0] < _CNDL_TTL:
        return JSONResponse({"ticker": ticker, "candles": hit[1]})
    candles: list = []
    try:
        from trading.data import fetch_daily
        df = fetch_daily([ticker], period="3mo").get(ticker)
        if df is not None and not df.empty:
            candles = [[round(float(a), 2) for a in row] for row in
                       df[["Open", "High", "Low", "Close"]].tail(20).values]
    except Exception as e:
        log.warning("candles fetch failed for %s: %s", ticker, e)
    if len(_CNDL_CACHE) > 300:
        _CNDL_CACHE.clear()
    _CNDL_CACHE[ticker] = (now, candles)
    return JSONResponse({"ticker": ticker, "candles": candles})


@router.get("/scan.csv")
def scan_csv(request: Request):
    """F8: download the current scan (picks + skipped + shadow book) as CSV."""
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    import csv
    import io
    from fastapi.responses import StreamingResponse
    p = state.portfolio()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["section", "ticker", "score", "last_close", "candle",
                "opened", "status", "entry_px", "last_px", "pnl_pct", "reason"])
    for pk in (p.last_scan_picks or []):
        w.writerow(["PICK", pk.get("ticker"), pk.get("score"),
                    pk.get("last_close"), pk.get("candle"), pk.get("opened"),
                    "", "", "", "", pk.get("reasoning", "")[:60]])
    for s in (p.last_scan_skipped or []):
        w.writerow(["SKIPPED", s.get("ticker"), "", "", "", "", "", "", "",
                    "", s.get("reason", "")])
    for v in (p.virtual_book or {}).values():
        w.writerow(["VIRTUAL", v.get("ticker"), v.get("score"), "", "", "",
                    v.get("status"), v.get("entry_px"), v.get("last_px"),
                    v.get("pnl_pct"), v.get("skip_reason", "")])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]), media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=scan.csv"},
    )


@router.post("/scan/run")
def scan_run(request: Request):
    """Kick scan in a background thread so HTTP returns immediately.
    Universe + yfinance fetch take 30-60s, well past Render's 100s gateway
    limit when combined with risk gates — async avoids any 502."""
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)

    global _SCAN_RUNNING, _LAST_SCAN_ERROR
    with _SCAN_LOCK:
        if _SCAN_RUNNING:
            return RedirectResponse("/scan?error=already_running", status_code=303)
        _SCAN_RUNNING = True
        _LAST_SCAN_ERROR = None

    def _run():
        global _SCAN_RUNNING, _LAST_SCAN_ERROR
        try:
            # AUDIT S-6: a manual scan reads the active mode's preset for the
            # whole pass — hold the shared lock so nothing flips it mid-run.
            from trading.modes import holding_mode_lock
            from ..new_strategy import capture
            state.settings_ready()              # unread since the start: asked for again, before the lock an exit check needs
            with holding_mode_lock():
                state.engine().scan()
                capture(state.engine())         # rows A20 / A21; never raises
            try:
                from trading.orders import process_open_orders
                process_open_orders(state.engine())
            except Exception:
                log.exception("Pending-order pass after manual scan failed")
        except Exception as e:
            log.exception("Scan failed: %s", e)
            with _SCAN_LOCK:
                _LAST_SCAN_ERROR = f"{type(e).__name__}: {str(e)[:120]}"
        finally:
            with _SCAN_LOCK:
                _SCAN_RUNNING = False

    threading.Thread(target=_run, daemon=True).start()
    return RedirectResponse("/scan?error=started", status_code=303)


def _batch_same_origin(request: Request) -> bool:
    """Browser entry instructions require an authenticated same-origin POST."""
    from urllib.parse import urlsplit
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        return False
    try:
        parsed = urlsplit(source)
        return (parsed.scheme in {"http", "https"}
                and parsed.scheme == request.url.scheme
                and parsed.netloc.lower() == request.url.netloc.lower())
    except ValueError:
        return False


@router.get("/scan/strategy-batch")
def strategy_batch_status(request: Request):
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return JSONResponse({"status": "rejected", "reason": "owner_only"}, status_code=403)
    from .. import strategy_batch
    return JSONResponse(strategy_batch.status(state.portfolio()))


@router.post("/scan/strategy-batch")
def strategy_batch_start(request: Request, request_id: str = Form(...),
                         override_measured_performance: bool = Form(False)):
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return JSONResponse({"status": "rejected", "reason": "owner_only"}, status_code=403)
    if not _batch_same_origin(request):
        return JSONResponse({"status": "rejected", "reason": "same_origin_required"},
                            status_code=403)
    from .. import strategy_batch
    result = strategy_batch.start(
        state.engine(),
        requested_by=str(user.get("email") or user.get("name") or "owner"),
        request_id=request_id,
        override_measured_performance=override_measured_performance,
    )
    code = {"accepted": 202, "queued": 202, "running": 202, "busy": 409,
            "save_failed": 409, "rejected": 400, "expired": 410}.get(result.get("status"), 200)
    return JSONResponse(result, status_code=code)


_DL_LOCK = threading.Lock()
_DL_STATE = {"running": False, "done": 0, "total": 0, "last": "", "summary": None}


@router.post("/backtest/download-history")
def download_history_route(request: Request, years: int = 12):
    """Owner-only: bulk-pull `years` of daily OHLCV via the logged-in Upstox
    token and store to Mongo. The 15-year-proof unlock. Runs in background."""
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/backtest?error=owner_only", status_code=303)
    with _DL_LOCK:
        if _DL_STATE["running"]:
            return RedirectResponse("/backtest?error=download_running", status_code=303)
        _DL_STATE.update(running=True, done=0, total=0, last="", summary=None)

    def _run():
        from datetime import date
        from .. import db as _db
        from trading.history_store import download_history, df_to_records
        from trading.data import _instrument_key
        from trading.universes import NIFTY_200_TICKERS
        try:
            eng = state.engine()
            broker = eng.broker
            if broker is None:
                with _DL_LOCK:
                    _DL_STATE.update(running=False,
                                     summary={"error": "Upstox not connected"})
                return
            keys = {}
            for t in NIFTY_200_TICKERS:
                k = _instrument_key(t)
                if k:
                    keys[t] = k

            # row S22: a held stock's (or a stamped doc's) replacement is put
            # on one share basis first, like every other write of the store
            from web.scheduler import _history_basis_normalizer, _journal_basis_lines
            from trading.history_store import records_to_df as _r2d
            from web import state as _st
            basis_lines: list = []
            landed: set = set()
            normalize = _history_basis_normalizer("owner_download", basis_lines)

            def _save(ticker, df):
                # a doc whose basis could not be checked is not replaced (it
                # would lose its stamp - review round 2); the next download
                # tries again
                try:
                    old_doc = _db.load_history_doc(ticker, strict=True)
                    basis = None
                    if old_doc and (old_doc.get("basis") or ticker in _st.portfolio().positions):
                        df, basis = normalize(ticker, old_doc, _r2d(old_doc), df)
                except Exception:                       # noqa: BLE001
                    log.exception("history basis check failed for %s - not replaced", ticker)
                    return
                if _db.save_history_doc(df_to_records(ticker, df, basis=basis)) is not False:
                    landed.add(ticker)

            def _prog(done, total, tkr):
                with _DL_LOCK:
                    _DL_STATE.update(done=done, total=total, last=tkr)

            years_i = max(1, min(int(years), 20))
            summ = download_history(broker, keys, years_i, date.today(),
                                    save_one=_save, progress=_prog)
            _journal_basis_lines(_st.portfolio(), basis_lines, landed)
            with _DL_LOCK:
                _DL_STATE.update(running=False, summary=summ)
        except Exception as e:
            log.exception("history download failed: %s", e)
            with _DL_LOCK:
                _DL_STATE.update(running=False, summary={"error": str(e)[:120]})

    threading.Thread(target=_run, daemon=True).start()
    return RedirectResponse("/backtest?error=download_started", status_code=303)


def _load_be_watch(limit: int = 15):
    """N1 shadow list: top BE/T2T movers by real 6m return (never traded
    by the engine; visibility only)."""
    import csv as _csv
    import os as _os
    path = _os.path.join(_os.path.dirname(__file__), "..", "..", "data",
                         "upstox_nse_be_watch.csv")
    try:
        with open(path, newline="") as fh:
            rows = [r for r in _csv.DictReader(fh) if r.get("r126_pct")]
        rows.sort(key=lambda r: -float(r["r126_pct"]))
        return rows[:limit]
    except (OSError, ValueError):
        return []


def _parse_pos_float(raw: str) -> float | None:
    """Lenient positive-number parse for ticket fields ('8', '-8', '+20',
    '₹450.5' -> 8 / 8 / 20 / 450.5). None for blank; ValueError if junk."""
    s = (raw or "").strip().replace("₹", "").replace("%", "").replace(",", "")
    if not s:
        return None
    v = abs(float(s))
    import math
    if not math.isfinite(v) or v <= 0:
        raise ValueError("must be > 0")
    return v


@router.post("/scan/buy")
def owner_buy(request: Request, ticker: str = Form(...),
              qty: str = Form(""), order_type: str = Form("market"),
              limit_price: str = Form(""), stop_pct: str = Form(""),
              target_pct: str = Form(""), mode: str = Form("nifty200_momentum")):
    """Owner-only order ticket. Market: open NOW at the live Upstox price
    through the engine's own entry path. Limit: rest a day-validity order
    filled when the price touches. qty blank = engine auto-size; stop/
    target blank = the selected segment preset. The owner's call
    overrides the regime entry-halt but uses that segment's funds. Paper
    book only, as always."""
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/scan?error=owner_only", status_code=303)
    # Owner order 2026-09-10: no trades outside market hours, their own BUY
    # button included ("After Hours yes all block"). A RESTING limit order is
    # different and is left alone — it is an instruction for the next
    # session, not a trade now; it fills on an in-session price pass.
    _blocked = market_gate.trading_blocked(state.cfg())
    if _blocked and (order_type or "market").strip().lower() != "limit":
        return market_gate.blocked_redirect("/scan", _blocked)
    from datetime import datetime

    from trading.quote_router import fetch_quotes

    tkr = ticker.strip().upper()
    if not (tkr.endswith(".NS") or tkr.endswith(".BO")):
        tkr += ".NS"
    eng = state.engine()
    cfg = state.cfg()
    p = state.portfolio()
    from trading.owner_allocation import segment, available, refusal
    try:
        selected_mode = segment(mode)
    except ValueError:
        return RedirectResponse("/scan?error=bad_segment", status_code=303)
    decision = de.new(tkr, selected_mode, "owner_market", datetime.utcnow())
    de.put(decision, "owner", "BUY", "explicit owner command", passed=True, role="authority")
    de.put(decision, "market_session", not bool(_blocked), True, passed=not bool(_blocked))
    def refuse(reason, gate, value=None, threshold=None, unavailable=False):
        de.put(decision, gate, value, threshold, state="unavailable" if unavailable else "failed", reason=reason)
        de.journal_decision(p, decision, "blocked", reason)
        p.save()
        return RedirectResponse(f"/scan?error={reason}", status_code=303)
    if tkr in (getattr(cfg, "ticker_blocklist", ()) or ()):
        return refuse("blocklisted", "ticker_blocklist", tkr, list(cfg.ticker_blocklist))
    if tkr in p.positions:
        return RedirectResponse("/scan?error=already_held", status_code=303)

    try:
        want_qty = _parse_pos_float(qty)
        stop = _parse_pos_float(stop_pct)
        target = _parse_pos_float(target_pct)
        limit = _parse_pos_float(limit_price)
    except ValueError:
        return RedirectResponse("/scan?error=bad_ticket", status_code=303)
    if want_qty is not None and (not want_qty.is_integer() or (qty or "").strip().startswith("-")):
        return RedirectResponse("/scan?error=bad_ticket", status_code=303)
    want_qty = int(want_qty) if want_qty else None

    if order_type == "limit":
        if not limit:
            return RedirectResponse("/scan?error=bad_ticket", status_code=303)
        from trading.orders import place_limit
        place_limit(p, ticker=tkr, limit_price=limit, qty=want_qty,
                    stop_pct=stop, target_pct=target, mode=selected_mode)
        return RedirectResponse("/scan?error=order_placed", status_code=303)

    prices = fetch_quotes([tkr], upstox_client=eng.broker)
    price = prices.get(tkr)
    import math
    decision["quote"] = qe.observation(prices, tkr, datetime.utcnow())
    de.put(decision, "quote", decision["quote"], "Positive routed quote", passed=qe.executable(prices, tkr),
           state="unavailable" if decision["quote"]["source"] in ("unknown", "unavailable") else None)
    if not qe.executable(prices, tkr, datetime.utcnow()):
        return refuse("no_quote", "quote", decision["quote"], "Positive routed quote", True)

    # Snapshot the chosen segment under the same lock as automatic entries.
    # AUDIT S-6 (2026-10-02): the swap happens under the shared mode lock so a
    # scan pass cannot flip the Config underneath it (or read it mid-swap).
    from trading.modes import MODE_LOCK, MODE_LOCK_WAIT_S
    if not MODE_LOCK.acquire(timeout=MODE_LOCK_WAIT_S):
        return RedirectResponse("/scan?error=scan_busy", status_code=303)
    try:
        if tkr in p.positions:
            return RedirectResponse("/scan?error=already_held", status_code=303)
        if not qe.fill_fresh(prices, tkr, datetime.utcnow()):
            # Row X8 (owner 7 Dec, "60 seconds"): waiting for the book can
            # age the price past 60 s - fetch it again before sizing; still
            # not fresh = the buy is not placed.
            prices = fetch_quotes([tkr], upstox_client=eng.broker)
            price = prices.get(tkr)
            decision["quote"] = qe.observation(prices, tkr, datetime.utcnow())
            if not price or not qe.fill_fresh(prices, tkr, datetime.utcnow()):
                return refuse("quote_older_than_60s", "quote_age", decision["quote"],
                              f"Real-time price at most {qe.FILL_MAX_AGE_SECONDS} s old", True)
        cfg = eng.mode_cfg(selected_mode)
        marks = {pos.ticker: pos.entry_price for pos in p.positions.values()}
        equity = p.equity(marks)
        # AUDIT FIX A11 (2026-08-09): size through the ONE shared entry point
        # so manual buys can never silently diverge from engine sizing. With
        # no score/history passed it resolves to the owner's fixed rupee
        # amount under every sizing mode — a manual buy is the owner's own
        # number by design, and now by a single code path.
        from trading.sizing import position_notional_for
        notional, _diag = position_notional_for(cfg, equity)
        funds, left = available(p, cfg, selected_mode)
        auto_qty = int(min(notional, funds) // float(price))
        if not want_qty and auto_qty > 0:
            from trading import fees
            try:
                auto_qty = fees.affordable_qty(auto_qty, float(price), p.cash, selected_mode, datetime.utcnow(), tkr)
            except ValueError as exc:
                return refuse(str(exc), "trading_costs", unavailable=True)
        use_qty = want_qty or auto_qty
        why = refusal(p, cfg, selected_mode, use_qty * float(price))
        if use_qty < 1:
            why = "category_budget_full" if left is not None and left < float(price) else "insufficient_cash"
        de.put(decision, "category_budget", use_qty * float(price), left, state="skipped" if left is None else None, passed=left is None or use_qty * float(price) <= left)
        de.put(decision, "cash", use_qty * float(price), p.cash, passed=use_qty * float(price) <= p.cash)
        if why:
            return refuse(why, "quantity" if use_qty < 1 else "allocation", use_qty * float(price), {"cash": p.cash, "segment_left": left})
        pick = next((dict(pk) for pk in (p.last_scan_picks or [])
                     if pk.get("ticker") == tkr), None) or \
            {"ticker": tkr, "score": 0.0, "components": {}, "timing_pass": True}
        # The owner selected a manual strategy segment. A copied Ocean
        # shortlist signal is context, not authority to change that segment.
        pick.pop("ocean", None)
        pick["reasoning"] = ("OWNER BUY CALL — user pushed this YES pick into "
                            "the book (regime halt overridden by owner). "
                            + str(pick.get("reasoning", "")))[:220]
        quote_ev = qe.observation(prices, tkr, datetime.utcnow())
        pick["fill_source"] = quote_ev["source"]
        pick["quote_evidence"] = quote_ev
        pick["entry_path"] = "owner_market"
        decision["selection_reference"] = {"decision_id": pick.get("decision_id"), "scan_at": p.last_scan}
        de.put(decision, "owner", "BUY", "explicit owner command", passed=True, role="authority")
        de.put(decision, "category_budget", use_qty * float(price), left, state="skipped" if left is None else None, passed=left is None or use_qty * float(price) <= left)
        de.put(decision, "cash", use_qty * float(price), p.cash, passed=use_qty * float(price) <= p.cash)
        de.put(decision, "quote", quote_ev, "current routed price", passed=True,
               state="unavailable" if quote_ev["source"] in ("unknown", "unavailable") else None)
        pick["decision"] = decision
        from trading.intraday_recovery import entry_allowed
        fill_now = datetime.utcnow()
        de.put(decision, "entry_deadline_final", fill_now, "Before 15:25 IST for intraday", passed=entry_allowed(selected_mode, fill_now))
        if not entry_allowed(selected_mode, fill_now):
            return refuse("intraday_entry_deadline", "entry_deadline_final", fill_now, "Before 15:25 IST for intraday")
        # Row S13 review (9 Dec): the buy and the owner's tag and levels are one
        # step under the book lock - an owner Sell takes only that lock
        # ("Sell anytime"); in the gap it made the next lines raise after the
        # buy was booked (a 500, the buy unsaved).
        with p._lock:
            try:
                eng._open(pick, use_qty, float(price), fill_now, cfg=cfg)
            except ValueError as exc:
                if str(exc).startswith("category_budget_"):
                    gate = decision.get("gates", {}).get("category_budget_final", {})
                    return refuse(str(exc), "category_budget_final",
                                  gate.get("value"), gate.get("threshold"))
                if str(exc).startswith("market_closed_at_booking"):
                    # Row S13: the close came while this buy waited (price fetch,
                    # the book); nothing was bought. Review of 9 Dec: the refused
                    # decision is journaled and saved like every other refusal.
                    de.put(decision, "market_session_final", "after_close", "Booked by 15:30:00 IST",
                           state="failed", reason="market_closed_at_booking")
                    de.journal_decision(p, decision, "blocked", "market_closed_at_booking")
                    p.save()
                    return market_gate.blocked_redirect("/scan", "after_close")
                if str(exc).startswith(("intraday_", "costs_", "portfolio_save_", "quote_stale", "settings_not_read")):
                    return refuse(str(exc), "portfolio_save" if str(exc).startswith(("portfolio_save_", "settings_not_read")) else "entry_data_final", unavailable=True)
                raise
            # AUDIT FIX A4 (2026-08-09): an owner's deliberate pick is never
            # auto-sold by score decay (check_exit skips SCORE_DECAY for this
            # tag). Stop/target/trail/max-hold still protect it.
            held_now = p.positions.get(tkr)
            if held_now is not None:
                held_now.tags.append("owner_pick")
                from trading.orders import apply_custom_levels
                note = apply_custom_levels(held_now, stop, target, portfolio=p, now=fill_now)
                if note:
                    held_now.reasoning += f" Custom levels: {note}."
        p.save()
    finally:
        MODE_LOCK.release()
    return RedirectResponse("/positions", status_code=303)


def _desk_close_loader():
    """Close series from the STORED history (Mongo first, repo zip second) —
    what the slab ladder needs; no network."""
    def _close_of(ticker: str):
        from ..candle_chart import load_ohlcv
        df = load_ohlcv(ticker, tail=300)
        if df is None or "Close" not in df:
            return None
        return df["Close"].dropna()
    return _close_of


# The Buy Desk (owner order 2026-09-24: a one-tap shortlist buy up to a
# rupee budget, with an optional one-time market-hours bypass) was REMOVED on
# 3 Dec 2026 by the owner's order (MARS Upgrade Table row S1): "buy desk ...
# is no more needed, u should remove it entirely, as we allocated the fund
# now, so no big or after hour buy is need to feed the app". Positions it
# bought stay in the book with their 'buy_desk' tag and history.


@router.post("/scan/order/cancel")
def owner_order_cancel(request: Request, order_id: str = Form(...)):
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/scan?error=owner_only", status_code=303)
    from trading.modes import ModeBusy
    from trading.orders import cancel
    try:
        done = cancel(state.portfolio(), order_id)
    except ModeBusy:
        # Row S12: a scan or exit pass is filling orders; the cancel waited its
        # turn for 30 s and changed nothing.
        return RedirectResponse("/scan?error=cancel_busy", status_code=303)
    if not done:
        return RedirectResponse("/scan?error=order_not_open", status_code=303)
    return RedirectResponse("/scan?error=order_cancelled", status_code=303)


@router.get("/backtest/history-export.zip")
def history_export(request: Request):
    """Owner-only: stream the entire stored OHLCV history (Mongo `ohlcv`)
    as a zip of per-ticker CSVs — the research-side handoff for search v3.
    ~191 tickers x 12y ≈ 25 MB, built transiently (fits the 512 MB box)."""
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/backtest?error=owner_only", status_code=303)
    import io
    import zipfile
    from fastapi.responses import StreamingResponse
    from .. import db as _db
    buf = io.BytesIO()
    n = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for m in _db.list_history_meta():
            doc = _db.load_history_doc(m.get("_id"))
            if not doc or not doc.get("candles"):
                continue
            lines = ["Date,Open,High,Low,Close,Volume"]
            lines += [",".join(str(x) for x in row) for row in doc["candles"]]
            z.writestr(f"{str(doc['_id']).replace('/', '_')}.csv",
                       "\n".join(lines))
            n += 1
        z.writestr("MANIFEST.txt",
                   f"tickers={n}\nsource=Mongo ohlcv (Upstox bulk download)\n")
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]), media_type="application/zip",
        headers={"Content-Disposition":
                 "attachment; filename=sourceborn_history_export.zip"})


@router.get("/backtest/download-status")
def download_status(request: Request):
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    with _DL_LOCK:
        st = dict(_DL_STATE)
    from .. import db as _db
    meta = _db.list_history_meta()
    st["stored_tickers"] = len(meta)
    st["stored_sample"] = [{"ticker": m.get("_id"), "n": m.get("n"),
                            "start": m.get("start"), "end": m.get("end")}
                           for m in meta[:8]]
    return JSONResponse(st)


@router.get("/proof")
def proof_ledger(request: Request):
    """C3: read-only proof-gap ledger — the app's honest 'what's unproven' status."""
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    from trading.proof import proof_gap_ledger
    return JSONResponse({"proof_gap_ledger": proof_gap_ledger()})


@router.post("/refresh")
def refresh(request: Request):
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    eng = state.engine()
    from trading.modes import ModeBusy, MODE_LOCK_WAIT_S, holding_mode_lock
    try:
        with holding_mode_lock(MODE_LOCK_WAIT_S):     # audit S-6
            from ..scheduler import ask_nse_before_exit_check
            ask_nse_before_exit_check("owner refresh")          # row S7: before any stop is checked
            eng.refresh()
    except ModeBusy:
        return RedirectResponse("/scan?error=scan_busy", status_code=303)
    except Exception as e:
        return RedirectResponse(f"/?error={type(e).__name__}", status_code=303)
    return RedirectResponse("/", status_code=303)
