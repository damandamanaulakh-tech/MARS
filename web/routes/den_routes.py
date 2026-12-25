"""🧪 /den — MARS Den: every formula the engine runs, on one page.

OWNER ORDER 2026-10-12 (their words): "Instead of having universe lens,
trigger, weight, selection register, Engine regime can be merged in one
section named as MARS Den, where most of the formulas must be visible and
replica"; "Everest in the Engine regime also must show the parameters in
it"; "setting will only have the APP SETTINGS, NOT THE ALGO, that will move
to MARS Den"; "a special tab in left where I have all formulas, but editable
which will not change the app formula but assist for correction at that
time and have option to add any share over there".

TRUTH RULES FOR THIS PAGE
  * Every number is read at render time from the live Config, the module
    constants it points at (trading/targets.py, trading/sizing.py,
    trading/lens_v2.py, trading/danger.py, trading/risk_v2.py, ...) or
    stored portfolio state. The template never carries a typed number.
  * The ONE hand-written table is the owner's selection sequence status
    (SEQUENCE below; the page prints the stage count from it). It is dated on screen (SEQUENCE_STATUS_ASOF).
  * Section 10, the Sandbox, is an EDITABLE COPY: a draft lands in the
    settings store under doc_id="formula_drafts" and in process memory, and
    the stock readings are computed on a copy.copy() of the Config with the
    draft fields set. The live Config object is never written
    (test-pinned: dataclasses.asdict before == after a sandbox POST).

BOUNDARY: display only. Nothing here opens, closes, sizes or blocks a
trade; engine/risk/orders never import this module.
"""

from __future__ import annotations

import copy
import csv
import inspect
import logging
import re
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from trading import entry_rules

from .. import auth, db, score_record, state
from ..templating import templates

log = logging.getLogger(__name__)
router = APIRouter()

_ROOT = Path(__file__).resolve().parents[2]

# Section anchors, in page order. den.html renders a chip row from this and
# the test asserts every id is present on the page.
SECTIONS = [
    ("sequence",      "1 · Sequence"),
    ("engines",       "2 · Engines"),
    ("weights",       "3 · Weights"),
    ("triggers",      "4 · Triggers & Danger"),
    ("timing",        "5 · Timing"),
    ("capacity",      "6 · Sizing & capacity"),
    ("register",      "7 · Register"),
    ("evidence",      "8 · Evidence"),
    ("algo-settings", "9 · Algo settings"),
    ("sandbox",       "10 · Sandbox"),
    ("valuation",     "11 · Valuation context"),
    # Owner order 2026-10-14 ("lets hit the formulas work completion"):
    # stages 07-18 as code — snapshot, route, shares, normalised earnings,
    # quality, scenarios, justified range, verdict. Display only.
    ("chain",         "12 · Valuation chain"),
    # Owner order 2026-10-14 ("put the formulas in the den now … need
    # editable"): every formula of the chain printed, every ASSUMED number
    # editable as a DRAFT that §12 reads on this page only.
    ("formulas",      "13 · Formulas & assumptions"),
]

# --------------------------------------------------------------------- 1.
# The owner's selection sequence (codes 00-24 plus 17b; the page prints the
# count from this table). STATUS IS HAND-WRITTEN here (the
# one place that is acceptable on this page) and dated. "exists" = the stage
# runs in code today; "partly" = a piece of it runs, named in `where`;
# "not yet" = nothing in the repo does this.
SEQUENCE_STATUS_ASOF = "2026-12-01"
SEQUENCE: list[tuple[str, str, str, str]] = [
    # Owner order 2026-10-14 ("lets hit the formulas work completion"): the
    # valuation chain stages 07-18 run as code in trading/valuation/* and
    # print on Den §12. Display only — no gate reads any of it.
    # 2026-10-21 (valuation fixes batch 2, owner's choice cards): rows 07,
    # 11, 12, 13, 15, 16, 17 and 18 re-worded for what changed; statuses
    # unchanged (13 stays partly — CPI / GDP / Brent are not fed).
    # 2026-12-01 (owner's pending list, rows Q1 / Q6 / Q10 / Q13 — "fix the 5
    # & 6 first, no skipping, no changes in others"): 04 not yet -> partly;
    # 06 and 22 partly -> exists; 24 not yet -> exists; 02, 03, 05, 15, 17b,
    # 20 and 21 re-worded. TEXT ONLY — nothing the engine does changed.
    # Words in {braces} are printed from code by _sequence() (never typed).
    ("00", "Valuation basis by sector", "exists",
     "trading/valuation/route.py — the 21-row sector-method table, label from "
     "cfg.sector_map then the Nifty-500 industry file, keyword rules for the "
     "coarse labels, unmapped names UNDECLARED (never forced)"),
    ("01", "Evaluation mandate + batch plan", "partly",
     "weekly liquidity batch (scheduler.refresh_liquid_universe) + the owner's "
     "always-include list; no written mandate per batch"),
    ("02", "Capture + validate raw scan inputs", "partly",
     "store-first fetch_daily, stale docs refetched, SCAN_COVERAGE_SHORT "
     "journaled; the network part of one pass stops at 10 minutes and the "
     "names left out are journaled (SCAN_FETCH_TIME_LIMIT); Intraday's 5-minute bars are checked before scoring — each "
     "stock gets one status, a reason and a count of rejected bars "
     "(trading/intraday_bars.validate); the daily bars of the other segments "
     "get no such check"),
    ("03", "Scan captured inputs", "exists",
     "engine.scan — the {n_rot}-segment rotation at 09:20 and 14:30 (the "
     "09:20 one is resumed if a segment did not finish); plus an "
     "Intraday-only pass every 5 minutes from 09:20 to {last_buy} "
     "(scheduler._intraday_side_pass), skipped while a rotation runs. Whether "
     "Intraday may buy at all is the Intraday switch on the Dashboard"),
    ("04", "Per-stock checkpoint", "partly",
     "since 12 Nov 2026 every stock in every pass gets its own decision "
     "record with each check and the reason it stopped "
     "(trading/decision_evidence.py, SCAN_DECISION journal line; the 5-minute "
     "Intraday pass records only names that cleared the score); progress is "
     "saved per segment, not per stock (web/rotation_progress.py), so a pass "
     "that stops part-way re-runs that whole segment"),
    ("05", "Rotation reconciliation", "partly",
     "engine._rotation_exits funds only this scan's cleared picks (audit F-7 "
     "/ S-4) and, since 2026-12-03 (row S11), rehearses the opening loop "
     "(engine._simulate_opens through the same _plan_entry the loop books "
     "with) before each sale: a holding is sold only when that lets a pick "
     "open or buy at least one minimum ticket more, or under the owner's 5% "
     "cash rule on a day a pick passes every check (ROTATION_STOOD_DOWN "
     "otherwise); each segment's result and one ROTATION_SUMMARY line per "
     "rotation are recorded; no check afterwards that a sale's cash went to "
     "the pick it was sold for"),
    ("06", "Durable rotation save", "exists",
     "web/rotation_progress.py (since 2026-11-02): the rotation's progress is "
     "saved with the book after every segment, and the next segment starts "
     "only after that save is confirmed. If the 09:20 rotation stops "
     "part-way, only the segments that did not finish are run again — "
     "checked every 5 minutes in session, up to {resume_max} tries a day. "
     "The 14:30 rotation is not resumed"),
    ("07", "Financial snapshot", "partly",
     "trading/valuation/snapshot.py over the committed statements zip (200 "
     "Nifty-200 names) + the monthly Yahoo refresh (+ the tangible-book line "
     "for lenders, 2026-10-21); the other ~1,000 scan names read DATA_NEEDED "
     "until the batch fetch is approved"),
    ("08", "Point-in-time validation + source lock", "exists",
     "snapshot.py — period end, publication date (the day NSE got the results; 45 days ASSUMED only where "
     "it is not known), the ADR currency trap converted at the "
     "period-end USDINR and labelled, consolidated/standalone DATA_NEEDED, "
     "sha256 lock hash"),
    ("09", "Business model + valuation route", "exists",
     "route.py route_for — method, family, per-share metric, drivers, "
     "defended-by, policy links, PSU / holding overlays"),
    ("10", "Share capital + dilution", "exists",
     "trading/valuation/shares.py — basic / weighted / diluted, corporate "
     "actions parsed (split, bonus, rights, buyback), each period pair "
     "reconciled or named unexplained; ESOP pool DATA_NEEDED"),
    ("11", "Normalised earnings", "exists",
     "trading/valuation/normalise.py — one-offs and their tax effect stripped "
     "from reported PAT, cross-checked against the audited normalised line; "
     "since 2026-10-21 the target starts from normalised PAT on every route "
     "(banks included), reported PAT only when normalised is DATA_NEEDED"),
    ("12", "Earnings quality + balance sheet", "exists",
     "normalise.quality — cash conversion (3 FYs), FCF margin, receivable / "
     "working-capital days, net debt/EBITDA, interest cover, D/E, score with "
     "ASSUMED weights; lenders read DATA_NEEDED on the leverage lines, power "
     "utilities keep them (2026-10-21); a low score prints as a warning "
     "beside the verdict, never a gate"),
    ("13", "Company/sector/market conditions", "partly",
     "regime + breadth band + sector feed + damage store; since 2026-10-21 "
     "the chain reads the Upstox 10-year G-sec yield, the RBI repo rate and "
     "USD/INR (stored daily, dated, STALE when old) and FII + DII holding per "
     "stock; CPI / GDP / Brent not fed (owner's choice) — no per-company "
     "conditions sheet"),
    ("14", "Thesis + falsifier", "not yet", ""),
    ("15", "Revenue/margin/financing scenarios", "exists",
     "trading/valuation/scenarios.py — the owner's Tata Tech P/E-driver sheet "
     "reproduced cell for cell at the sheet's own inputs, with three faults "
     "in the sheet corrected on the owner's order of 2026-10-21 (TT01: the "
     "extra depreciation and interest now come off before tax, so they get "
     "their tax saving; TT02: new capex paid by debt adds to borrowings; "
     "TT03: a closing P/E that would go negative reads DATA_NEEDED); three "
     "cases with ASSUMED deltas; the repo and institutional rows are fed since "
     "2026-10-21, the rows the app does not store count 0 and are listed "
     "DATA_NEEDED"),
    ("16", "Scenario EPS", "exists",
     "scenarios.three_cases — downside / base / upside EPS, closing P/E, model "
     "price (printed beside the range as the what-if price when a P/E band "
     "exists, 2026-10-21); BVPS for the book route, EBITDA per share for the "
     "EV routes"),
    ("17", "Justified valuation range", "exists",
     "scenarios.justified_range per route family: EPS × P/E band (peer median "
     "+ own history on normalised EPS, extremes trimmed at 4+ readings), "
     "justified P/B for lenders on the filed / tangible book, one EV rule for "
     "the stock and its peers, typed NAV / embedded value and sum-of-parts "
     "from the Den inputs table (2026-10-21); cases never sorted; "
     "sensitivity grid"),
    # Owner order 2026-10-12 ("both, indian sector only, discount rate -
    # go"): the context stage sits between the justified range and the
    # selection — it verifies a standalone target against the sector, the
    # discount rate and the fear gauges. The target is typed in §11 or taken
    # from a §12 chain row ("use as §11 target").
    ("17b", "Market · sector · rates · sentiment context (target verify)",
     "exists",
     "trading/valuation_context.py + Den §11 — sector leg 1:1 and measured "
     "β side by side (Indian NSE indices), rates through the discount rate, "
     "sentiment as a wider buy discount, move split with a re-run flag; the "
     "standalone target is typed in §11 or taken from a §12 chain row "
     "(\"use as §11 target\")"),
    ("18", "Financial-selection assessment", "exists",
     "trading/valuation/assess.py — attractive / watch / unattractive / "
     "insufficient with the reasons and warnings beside it (quality, share "
     "bridge — 2026-10-21); printed on Den §12; NOT a buy permission — since "
     "2026-10-21 a judged verdict sets the EXIT target (stage 21, item 19)"),
    ("19", "IFR state", "exists",
     "trading/ifr.py — frozen thresholds over the 191 reference names, "
     "throttle applied in engine.scan"),
    ("20", "Unified risk governor", "exists",
     "risk.can_open (cash, reserve, a cash share only for {capped} — the "
     "other segments use whatever cash is left, sector, heat, ceiling, "
     "minimum) + drawdown governor + kill switch"),
    # Owner order 2026-10-21 ("Wire A3" + "Exit as tested"), after the
    # pre-registered test (TEST +5.68% vs k x ATR +5.46%): the first
    # decision a valuation verdict is permitted to drive is the EXIT target.
    ("21", "Permitted decision conditions", "exists",
     "item 19 — trading/valuation_exit.py. A new buy takes the valuation "
     "target only when all of these hold: the valuation-exit switch is on; "
     "the buy is not Intraday; the stored records are loaded; the stock has "
     "a record whose date can be read and is at most {max_age} days old; its "
     "verdict is attractive or watch; its range reads OK; its base is above "
     "zero; it was built on the default assumptions, not a Den draft; "
     "NSE's list shows no split, bonus or consolidation of the stock since "
     "the year-end its figures come from; the fill price is known; and the base is more than {margin_pct} above "
     "the fill. Otherwise the k × ATR target stands. A held k × ATR position is "
     "re-targeted once when the same checks pass against its entry price, it "
     "has no hand-set levels, it is not Intraday, it has had no split or "
     "bonus since it was bought, and today's price is no more than "
     "{ceiling_pct} above the base and not above the range high. Every closed "
     "month the target is re-marked with the Sensex / sector "
     "(VAL_TARGET_DOWN exit). Records precomputed 16:50 IST "
     "(scheduler.run_valuation_precompute). Entries still never read a "
     "verdict"),
    ("22", "Paper-engine decision capture", "exists",
     "trading/decision_evidence.py — since 12 Nov 2026 every buy, refusal "
     "and exit decision carries its conditions: a list of {n_entry} entry "
     "checks and {n_exit} exit checks; each check the decision reached is "
     "stored with its value, threshold and reason, the rest are marked "
     "skipped (SCAN_DECISION / EXIT_DECISION / TRADE_AMENDMENT journal "
     "lines), beside the BUY/SELL journal with config snapshot and "
     "stop/target/sizing"),
    ("23", "URR verification", "not yet", ""),
    ("24", "Persist decision + evidence", "exists",
     "since 12 Nov 2026 each open position and closed trade keeps its own "
     "trade record — the entry decision, every stop/target change and the "
     "exit decision (trade_evidence in trading/paper.py) — saved with the "
     "book; oversized records move to the database archive. A trade opened "
     "before then has no record and its row reads \"Historical gates "
     "unavailable\""),
]

# Sandbox knobs: form name + label. `kind` = "pct" means the box is typed as
# a percentage (stored as a fraction on the DRAFT config copy only). The
# prefill for every knob is the live value (_live_draft).
SANDBOX_KNOBS: list[dict] = [
    {"name": "floor",        "label": "Score floor (momentum)",     "kind": "num"},
    {"name": "blend_pct",    "label": "Quality blend %",            "kind": "pct"},
    {"name": "stop_pct",     "label": "Category stop % (floor of the ATR stop)", "kind": "pct"},
    {"name": "atr_stop_k",   "label": "ATR stop k (× ATR14)",       "kind": "num"},
    {"name": "atr_stop_cap_pct", "label": "ATR stop cap %",         "kind": "pct"},
    {"name": "target_k",     "label": "Target k (× ATR14)",         "kind": "num"},
    {"name": "slab",         "label": "Slab minimum (Rs)",          "kind": "num"},
    {"name": "kelly_m",      "label": "Kelly m",                    "kind": "num"},
    {"name": "breadth_low",  "label": "Breadth band low (0-1)",     "kind": "num"},
    {"name": "breadth_high", "label": "Breadth band high (0-1)",    "kind": "num"},
    {"name": "share_momentum",   "label": "Momentum share %",   "kind": "pct"},
    {"name": "share_intraday",   "label": "Intraday share %",   "kind": "pct"},
    {"name": "share_short",      "label": "Short share %",      "kind": "pct"},
    {"name": "share_swing",      "label": "Swing share %",      "kind": "pct"},
    {"name": "share_positional", "label": "Positional share %", "kind": "pct"},
    {"name": "share_ocean", "label": "Ocean share %", "kind": "pct"},
]
DRAFT_DOC_ID = "formula_drafts"
MAX_SANDBOX_SYMBOLS = 25

#: In-process copy of the last stored draft so the sandbox works (and the
#: test can see the draft) when Mongo is offline — exactly like the Settings
#: page's "In-memory only" behaviour. Mongo is the durable copy.
LAST_DRAFT: dict = {}


# --------------------------------------------------------------------- utils

def _safe(fn, *args, default=None):
    """A broken section must never take the whole Den down (the dashboard's
    _panel rule)."""
    try:
        return fn(*args)
    except Exception:                       # pragma: no cover - safety net
        log.exception("den section %s failed", getattr(fn, "__name__", fn))
        return default


def _pct(x, digits: int = 1) -> Optional[float]:
    try:
        return round(float(x) * 100.0, digits)
    except (TypeError, ValueError):
        return None


def _z_divisor() -> Optional[float]:
    """The score-to-z divisor is an inline literal in sizing.edge_estimate
    (z = (score - floor) / 30.0). Read it from there so the sizing ladder and
    the lens card print the live arithmetic, not a copy of it."""
    from trading import sizing
    try:
        src = inspect.getsource(sizing.edge_estimate)
    except Exception:
        return None
    return _literal(src, r"z\s*=\s*\(float\(score\)\s*-\s*float\(floor\)\)"
                         r"\s*/\s*(\d+(?:\.\d+)?)")


def _entry_prices(p) -> dict:
    return {t: pos.entry_price for t, pos in (p.positions or {}).items()}


def _scan_history() -> tuple:
    """Daily context history: momentum uses two years, others the scan default.
    Intraday signal history is separate: completed 5m bars over five regular
    trading sessions. The category rows state both units explicitly."""
    from trading.engine import TradingEngine
    other = "6mo"
    mom = "2y"
    try:
        other = str(inspect.signature(TradingEngine.scan)
                    .parameters["history_period"].default)
    except Exception:
        pass
    try:
        m = re.search(r'history_period\s*=\s*"([0-9]+[a-z]+)"',
                      inspect.getsource(TradingEngine.scan_universe))
        if m:
            mom = m.group(1)
    except Exception:
        pass
    return mom, other


_BLIND: Optional[dict] = None


def _stop_on_close_block(cfg) -> dict:
    """Row U18: what the Den prints about "stop judged on the close" - the
    switch, the segments it covers (in the owner's words) and the clock, read
    from trading/stop_on_close.py so the page cannot drift from the rule."""
    from trading import stop_on_close as soc
    names = {"nifty200_momentum": "Momentum", "intraday": "Intraday", "short": "Short",
             "swing": "Swing", "positional": "Positional", "ocean": "Ocean"}
    return {"enabled": soc.enabled(cfg),
            "segments": [names.get(m, m) for m in soc.modes(cfg)],
            "from": soc.CLOSE_CHECK_FROM.strftime("%H:%M"),
            "multiple": soc.HARD_STOP_MULTIPLE}


def _danger_blind() -> dict:
    """Which danger tripwires the layer can actually COUNT.

    History: XR-060 (upload review, measured here 2026-10-15). The layer
    counted a fire only when a tripwire returned the Python object True, so
    the eight that return a NumPy bool could never be counted. REPAIRED
    2026-11-27: `danger._verdict` reads an answer by value, so both boolean
    kinds count and this probe should report nothing blind.

    It still runs, because the question it answers is permanent: can the
    layer read what each tripwire returns? A tripwire is blind when it gives
    an answer the reader cannot use — today that means anything that is
    neither boolean kind nor an abstention. Measured by running each OHLCV
    tripwire once on a fixed synthetic history and passing its answer
    through the production reader, never by guessing from the type. Cached
    per process (the functions do not change while it runs)."""
    global _BLIND
    if _BLIND is not None:
        return _BLIND
    out = {"blind": [], "countable": [], "unknown": []}
    try:
        import numpy as np
        import pandas as pd
        from trading import danger
        n = 320
        i = np.arange(n, dtype=float)
        c = 100.0 * np.exp(0.0004 * i + 0.02 * np.sin(i / 7.0))
        df = pd.DataFrame({"Open": c * 0.998, "High": c * 1.01, "Low": c * 0.99,
                           "Close": c, "Volume": 2e5 + 5e4 * np.cos(i / 5.0)},
                          index=pd.bdate_range(end="2026-10-14", periods=n))
        x = danger._Ctx(df)
        for tid, fn in sorted(danger._FNS.items()):
            try:
                r = fn(x)
            except Exception:
                r = None
            if r is None:
                # Abstained on this synthetic history. Says nothing about
                # whether the layer could read a real answer.
                out["unknown"].append(tid)
            elif danger._verdict(r) is not None:
                out["countable"].append(tid)
            else:
                out["blind"].append(tid)
    except Exception:
        log.exception("den: danger blind check failed")
    _BLIND = out
    return out


def _literal(src: str, pattern: str) -> Optional[float]:
    """Read one numeric literal out of a function's source — for rules
    written inline (engines/ocean.py evaluate) rather than as constants.
    None when the line is not there any more, so the page prints
    DATA_NEEDED instead of a stale number."""
    m = re.search(pattern, src)
    if not m:
        return None
    try:
        return float(m.group(1))
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ 1. seq

def _sequence_tokens(cfg) -> dict:
    """The numbers the sequence text prints, read from code (rows Q1-Q13,
    2026-12-01). Each is read on its own; a failure leaves plain words, never
    an error — the page calls _sequence() through _safe and one raise would
    blank the whole table."""
    def pct(x) -> str:
        return f"{round((float(x) - 1.0) * 100):g}%"

    def n_rot():
        from .. import scheduler
        return str(len(scheduler._DAILY_MODE_ORDER))

    def resume_max():
        from .. import scheduler
        return str(int(scheduler.RESUME_MAX_ATTEMPTS_PER_DAY))

    def last_buy():
        value = str(getattr(cfg, "intraday_last_entry_time", "") or "").strip()
        if not value:
            raise ValueError("no last-buy time")
        return value

    def n_entry():
        from trading import decision_evidence as de
        return str(len(de.ENTRY_GATES))

    def n_exit():
        from trading import decision_evidence as de
        return str(len(de.EXIT_GATES))

    def max_age():
        from trading import valuation_exit as ve
        return str(int(ve.RECORD_MAX_AGE_DAYS))

    def margin_pct():
        from trading import valuation_exit as ve
        return pct(ve.VALUATION_EXIT_MARGIN)

    def ceiling_pct():
        from trading import valuation_exit as ve
        return pct(ve.RETARGET_PRICE_CEILING)

    def capped():
        if cfg is None:
            raise ValueError("no config")
        from trading import category_budget as cb
        names = [cb.LABELS.get(c, c) for c in cb.SHARE_FIELDS
                 if cb.share(cfg, c) is not None]
        return " and ".join(names) if names else "no segment"

    readers = {
        "n_rot": (n_rot, "five"),
        "resume_max": (resume_max, "a few"),
        "last_buy": (last_buy, "the last-buy time"),
        "n_entry": (n_entry, "the"),
        "n_exit": (n_exit, "the"),
        "max_age": (max_age, "a set number of"),
        "margin_pct": (margin_pct, "a set margin"),
        "ceiling_pct": (ceiling_pct, "a set margin"),
        "capped": (capped, "the segments set in config"),
    }
    out = {}
    for key, (read, fallback) in readers.items():
        try:
            out[key] = read()
        except Exception:
            out[key] = fallback
    return out


def _sequence(cfg=None) -> dict:
    if cfg is None:
        try:
            cfg = state.cfg()
        except Exception:
            cfg = None
    tokens = _sequence_tokens(cfg)

    def fill(text):
        for key, value in tokens.items():
            text = text.replace("{" + key + "}", value)
        return text

    rows = [{"code": c, "name": n, "status": s, "where": fill(w)}
            for c, n, s, w in SEQUENCE]
    counts = Counter(r["status"] for r in rows)
    return {"asof": SEQUENCE_STATUS_ASOF, "rows": rows,
            "n": len(rows), "exists": counts.get("exists", 0),
            "partly": counts.get("partly", 0),
            "not_yet": counts.get("not yet", 0)}


# -------------------------------------------------------------- 2. engines

_MODE_LABELS = {
    "nifty200_momentum": "Momentum (Everest)",
    "intraday": "Intraday",
    "short": "Short",
    "swing": "Swing",
    "positional": "Positional",
}
_MODE_ORDER = ["nifty200_momentum", "intraday", "short", "swing", "positional"]


def _category_rows(cfg) -> list[dict]:
    from trading import candles, category_budget
    from trading import targets as T
    from trading.modes import PRESETS
    from trading.scoring import COMPOSITE_MODES
    po = getattr(cfg, "preset_overrides", None) or {}
    mk_modes = tuple(getattr(cfg, "measured_kelly_modes", ()) or ())
    hist_mom, hist_other = _scan_history()
    rows = []
    for m in _MODE_ORDER:
        pr = PRESETS.get(m)
        if pr is None:
            continue
        over = dict(po.get(m) or {})
        c2 = copy.copy(cfg)          # shallow copy: the live cfg is untouched
        c2.mode = m
        k = T.ATR_TARGET_K.get(m)
        band = T.TARGET_BAND.get(m, (0.0, 1.0))
        rows.append({
            "key": m, "name": _MODE_LABELS.get(m, m),
            "active": m == getattr(cfg, "mode", ""),
            "floor": float(over.get("min_score_to_enter", pr.min_score_to_enter)) if (used := entry_rules.new_floor(cfg, m)) is None else used,
            "preset_floor": float(pr.min_score_to_enter),
            "overrides": sorted(over.keys()),
            "scorer": ("6m+12m momentum blended with quality"
                       if m not in COMPOSITE_MODES else
                       "AM07 composite on this category's own weights"),
            "bar": "completed 5-minute" if m == "intraday" else "daily",
            "history": ("5 regular sessions; daily context " + hist_other if m == "intraday"
                        else hist_mom if m == "nifty200_momentum" else hist_other),
            "stop_pct": _pct(over.get("stop_loss_pct", pr.stop_loss_pct)),
            "atr_stop": (m in T.ATR_STOP_MODES
                         and bool(getattr(cfg, "atr_stop_enabled", True))),
            "target_k": k,
            "target_at_median_pct": (round(k * T.MEDIAN_ATR_PCT_OF_PRICE, 1)
                                     if k and m != "intraday" else None),
            "band_pct": [_pct(band[0]), _pct(band[1])],
            "fixed_target_pct": _pct(over.get("take_profit_pct", pr.take_profit_pct)),
            "trail_pct": _pct(over.get("trailing_stop_pct", pr.trailing_stop_pct)),
            "decay": float(over.get("score_decay_exit", pr.score_decay_exit)),
            "hold": int(over.get("max_hold_days", pr.max_hold_days)),
            "square_off": pr.square_off_time,
            "candle_gate": bool(candles.candle_gate_applies(c2)),
            "share_pct": _pct(category_budget.share(cfg, m)),
            "kelly_gated": bool(not mk_modes or m in mk_modes),
            "breakout_threshold_pct": _pct(pr.breakout_threshold_pct),
            "volume_confirm_ratio": pr.volume_confirm_ratio,
            "timing_off": bool(pr.breakout_threshold_pct >= 1.0
                               and pr.volume_confirm_ratio <= 0.0),
        })
    return rows


def _pre_rise_note() -> dict:
    """The pre-rise label's rule and measured record (owner decision 2026-11-26)."""
    try:
        from trading import pre_rise as PR
        return {"rule": PR.RULE_TEXT, "record": PR.record_text()}
    except Exception:                                          # noqa: BLE001
        return {"rule": "", "record": ""}


def _volume_gate_rules(cfg) -> dict:
    """The two volume gates as the code applies them, per segment (owner
    decision 2026-11-26). Read from the live settings and presets."""
    from trading import category_budget as cb
    from trading import modes as M
    gate1 = []
    for mode in cb.OWNER_SEGMENTS:
        preset = M.PRESETS.get(mode)
        if preset is None:
            continue
        over = (getattr(cfg, "preset_overrides", None) or {}).get(mode) or {}
        try:
            need = float(over.get("volume_confirm_ratio", preset.volume_confirm_ratio))
        except (TypeError, ValueError):
            need = float(preset.volume_confirm_ratio)
        gate1.append({"label": cb.LABELS.get(mode, mode), "need": need})
    gate2_on = bool(getattr(cfg, "volume_gate2_enabled", True))
    return {
        "gate1": gate1, "gate1_on": bool(getattr(cfg, "volume_gate1_enabled", True)),
        "short": int(cfg.volume_short_days), "long": int(cfg.volume_long_days),
        "gate2_need": float(getattr(cfg, "volume_gate2_ratio", 1.5)),
        "gate2_lookback": int(getattr(cfg, "volume_gate2_lookback", 20)),
        "gate2_on": gate2_on,
        "gate2_refuses_in": ([cb.LABELS.get(m, str(m))
                              for m in (getattr(cfg, "volume_gate2_block_modes", ()) or ())]
                             if gate2_on else []),
    }


def _vix_sizing_block(cfg) -> dict:
    """The VIX size multiplier as the code holds it, and its test result
    read from the committed run (never retyped)."""
    from trading import sizing as SZ
    bands, lower = [], None
    for edge, mult in SZ.VIX_SIZE_BANDS:
        bands.append({"label": (f"under {edge:g}" if lower is None else f"{lower:g} to under {edge:g}"),
                      "multiplier": mult})
        lower = edge
    bands.append({"label": f"{lower:g} and above", "multiplier": SZ.VIX_SIZE_TOP})
    out = {"on": bool(getattr(cfg, "vix_sizing_enabled", False)), "bands": bands, "test": None}
    try:
        import json as _json
        from pathlib import Path as _Path
        run = _json.loads((_Path(__file__).resolve().parents[2] / "research" / "vix_sizing_study"
                           / "run_2026-11-26" / "vix_sizing.json").read_text())
        whole = run["halves"]["whole period"]
        out["test"] = {"supported": bool(run["reading_rule"]["supported"]),
                       "buys": whole["buys"], "plain": whole["mean_outcome_pct"],
                       "with": whole["per_rupee_with_multiplier_pct"],
                       "by_band": [{"label": b["band"], "mean": b["mean_outcome_pct"], "buys": b["buys"]}
                                   for b in run["bands"]["whole period"]]}
    except Exception:                                          # noqa: BLE001
        out["test"] = None
    return out


def _sizing_block(cfg) -> dict:
    """The slab formula from trading/sizing.py, plus an ILLUSTRATION ladder
    computed with the same pure functions at a stated 20% annual vol. The
    sigma is an illustration input, not market data, and the card says so."""
    from trading import sizing
    from trading.modes import PRESETS
    floor = float(PRESETS["nifty200_momentum"].min_score_to_enter)
    po = (getattr(cfg, "preset_overrides", None) or {}).get("nifty200_momentum") or {}
    floor = float(po.get("min_score_to_enter", floor))
    ic = float(getattr(cfg, "kelly_ic", 0.05))
    m = float(getattr(cfg, "kelly_fraction", 0.29))
    cap = float(getattr(cfg, "kelly_max_pct", 0.05))
    slab = float(getattr(cfg, "position_slab_value", 0.0) or 0.0)
    equity = float(getattr(cfg, "starting_capital", 0.0))
    z_div = _z_divisor()
    sigma = 0.20
    ladder = []
    for score in ((floor + 1, 65.0, 68.0, 72.0, 80.0, 90.0) if z_div else ()):
        z = (score - floor) / z_div
        mu = ic * sigma * z
        f = sizing.kelly_fraction(mu, sigma, fraction=m, cap=cap)
        raw = f * equity
        notional = 0.0 if raw <= 0 else max(slab, raw)
        ladder.append({"score": round(score, 1), "z": round(z, 3),
                       "kelly_pct": round(f * 100, 3), "raw": round(raw),
                       "notional": round(notional),
                       "slab_applied": bool(0 < raw < slab),
                       "capped": bool(f >= cap - 1e-12 and mu > 0)})
    return {
        "mode": str(getattr(cfg, "sizing_mode", "")),
        "z_div": z_div,
        "slab": slab, "m": m, "ic": ic, "cap_pct": _pct(cap),
        "cap_rupees": cap * equity, "equity": equity, "floor": floor,
        # a lower floor in use in New strategy: those stocks open at the smallest size
        "low_floor": low if (low := entry_rules.new_floor(cfg, "nifty200_momentum")) is not None and low < floor else None,
        "min_position_value": float(getattr(cfg, "min_position_value", 0.0)),
        "position_size_value": float(getattr(cfg, "position_size_value", 0.0)),
        "sigma_pct": _pct(sigma, 0), "ladder": ladder,
        "vix": _vix_sizing_block(cfg),
    }


def _measured_kelly_block(cfg, p) -> dict:
    from trading import measured_kelly as MK
    modes = tuple(getattr(cfg, "measured_kelly_modes", ()) or ())
    cat = modes[0] if len(modes) == 1 else None
    reading = None
    try:
        reading = MK.measure(
            list(p.trades or []),
            fraction=float(getattr(cfg, "kelly_fraction", 0.29)),
            min_trades=int(getattr(cfg, "measured_kelly_min_trades", 0)),
            full_confidence=int(getattr(cfg, "measured_kelly_full_confidence",
                                        MK.FULL_CONFIDENCE)),
            clip_pct=MK.live_clip_pct(), category=cat)
    except Exception:
        log.exception("den: measured kelly reading failed")
    return {
        "enabled": bool(getattr(cfg, "measured_kelly_enabled", False)),
        # Owner 2026-11-27: a no-edge reading caps size; it refuses an
        # entry only while this is on.
        "vetoes": bool(getattr(cfg, "measured_kelly_block_enabled", False)),
        "modes": list(modes) or ["(all categories pooled)"],
        "prior_trades": MK.PRIOR_TRADES, "prior_win_rate": MK.PRIOR_WIN_RATE,
        "clip_pct": MK.live_clip_pct(),
        "full_confidence": int(getattr(cfg, "measured_kelly_full_confidence",
                                       MK.FULL_CONFIDENCE)),
        "reading": reading.to_dict() if reading is not None else None,
    }


def _ocean_block(cfg) -> dict:
    from trading.engines import ocean
    src_eval = inspect.getsource(ocean.evaluate)
    src_surv = inspect.getsource(ocean.survival_check)
    try:
        cvr_sig = inspect.signature(ocean.climax_volume_ratio).parameters
        cvr_lookback = cvr_sig["lookback"].default
        cvr_baseline = cvr_sig["baseline"].default
    except Exception:
        cvr_lookback = cvr_baseline = None
    try:
        rsi_len = inspect.signature(ocean.weekly_rsi).parameters["length"].default
    except Exception:
        rsi_len = None
    return {
        "enabled": bool(getattr(cfg, "ocean_enabled", False)),
        "ticket": float(getattr(cfg, "ocean_position_value", 0.0)),
        "max_positions": int(getattr(cfg, "ocean_max_positions", 0)),
        # owner order 2026-12-02: the Ocean reserve, a fraction of the book
        "reserve_pct": float(getattr(cfg, "ocean_reserve_pct", 0.0) or 0.0),
        "everest_ticket": float(getattr(cfg, "position_size_value", 0.0)),
        # Selection literals, read out of evaluate()/survival_check() source
        # — None prints DATA_NEEDED if the line moves.
        "below_200dma_pct": _literal(src_eval, r"pct_below_200\s*>\s*(-?\d+(?:\.\d+)?)"),
        "weekly_rsi_max": _literal(src_eval, r"wrsi\s*>=\s*(\d+(?:\.\d+)?)"),
        "climax_ratio_min": _literal(src_eval, r"cvr\s*<\s*(\d+(?:\.\d+)?)"),
        "de_max": _literal(src_surv, r"de\s*>=\s*(\d+(?:\.\d+)?)"),
        "cvr_lookback": cvr_lookback, "cvr_baseline": cvr_baseline,
        "rsi_length": rsi_len,
        "rails": [
            {"id": "R1", "name": "VIX knife",
             "rule": (f"block while India VIX is above its {ocean.VIX_Q_WINDOW}-day "
                      f"{int(round(ocean.VIX_Q * 100))}th percentile AND rising, "
                      "unless the VIX-crush rule says the fear break already happened"),
             "source": "engines/ocean.py crash_guard_market · v4 study (+2.3pp)"},
            {"id": "R2", "name": "Damage cluster, own q90",
             "rule": ("block while the panel's canonical tail_down3_5d reading "
                      "sits above its OWN rolling 90th percentile (damage_store"
                      "['q90_cluster']); a missing or stale reading also blocks"),
             "source": "engines/ocean.py crash_guard_market · trading/internals.py · owner 2026-10-04"},
            {"id": "R3", "name": "Per-stock reclaim",
             "rule": ("no fresh 20-day low on the entry bar AND the close above "
                      "the prior bar's high — buy the turn, never the fall"),
             "source": "engines/ocean.py crash_guard_stock"},
            {"id": "R4", "name": "Danger veto",
             "rule": ("a danger tripwire firing blocks it: the ten "
                      "price tripwires on the name's own history, plus the sector-contagion "
                      "and index-overlay tripwires (row S41). When either of those two cannot "
                      "run (no verified peers, no exact index window, no NSE holiday list for the year), "
                      "the candidate is judged on the checks that did run and the buy reason "
                      "names the check and why (your order 21 Dec, 'Buy and record why'); "
                      "see §4 for which ones the layer can count today"),
             "source": "engines/ocean.py crash_guard_stock · trading/danger.py · engine._ocean_picks"},
        ],
        "exempt": ["breadth band (a dip engine exists for fallen markets)",
                   "candle confirmation (the reclaim rail is the confirmation)",
                   "score floor + absolute-momentum gate (Ocean's own rules replace them)",
                   "score-decay exit and the trail-tighten (audit F-2)"],
    }


def _risk_block(cfg) -> dict:
    from trading import danger, risk_v2
    stop = abs(float(getattr(cfg, "stop_loss_pct", 0.0)))
    leash = max(abs(float(danger.TIGHTEN_PCT)), stop)
    blind = _danger_blind()
    return {
        "danger_blind": blind["blind"], "danger_countable": blind["countable"],
        "danger_panel_fed": list(danger.PANEL_FED),
        "kill_switch_pct": _pct(getattr(cfg, "daily_loss_halt_pct", 0.0)),
        "kill_switch_on": bool(getattr(cfg, "daily_kill_switch_enabled", True)),
        "ladder": [{"threshold_pct": _pct(t), "level": n, "mult": mult,
                    "action": a,
                    # row S10 part 1b: a step the owner holds off
                    "held": (n in risk_v2.DEEP_SELL_STEPS
                             and not bool(getattr(cfg, "drawdown_deep_steps_enabled", True)))}
                   for t, n, mult, a in risk_v2.DRAWDOWN_LEVELS],
        "reserve": [{"regime": k, "pct": _pct(v, 0)}
                    for k, v in risk_v2.DYNAMIC_CASH_RESERVE.items()],
        "cash_reserve_pct": _pct(getattr(cfg, "cash_reserve_pct", 0.0)),
        "max_sector_positions": int(getattr(cfg, "max_sector_positions", 0)),
        "max_sector_exposure_pct": _pct(getattr(cfg, "max_sector_exposure_pct", 0.0), 0),
        "max_heat_pct": _pct(getattr(cfg, "max_portfolio_heat_pct", 0.0), 0),
        "liquidity_cr": risk_v2.LiquidityRules.min_rupee_volume_5d_cr,
        "liquidity_mcap_cr": risk_v2.LiquidityRules.min_market_cap_cr,
        "liquidity_spread_pct": _pct(risk_v2.LiquidityRules.max_spread_pct, 2),
        "loss_halt_fraction_pct": _pct(risk_v2.LOSS_HALT_BOOK_FRACTION, 0),
        "loss_halt_scope": str(getattr(cfg, "loss_halt_scope", "category") or "category"),
        "correction_brake": bool(getattr(cfg, "correction_brake_enabled", False)),
        "vix_reentry": bool(getattr(cfg, "correction_vix_reentry", False)),
        "rotation": bool(getattr(cfg, "rotation_auto_enabled", False)),
        "rotation_min_progress_pct": _pct(getattr(cfg, "rotation_min_progress", 0.0), 0),
        "rotation_cash_trigger_pct": _pct(getattr(cfg, "rotation_cash_trigger_pct", 0.0), 0),
        "danger_enabled": bool(getattr(cfg, "danger_layer_enabled", False)),
        "danger_alert_days": danger.ALERT_DAYS,
        "danger_tighten_pct": _pct(danger.TIGHTEN_PCT),
        "danger_leash_pct": _pct(-leash),
        "market_hours_only": bool(getattr(cfg, "market_hours_only", False)),
        "refresh_minutes": int(getattr(cfg, "intraday_refresh_minutes", 0)),
        "blocklist": list(getattr(cfg, "ticker_blocklist", ()) or ()),
        "max_stale_days": int(getattr(cfg, "max_stale_days", 0)),
        "disable_exits": bool(getattr(cfg, "disable_exits", False)),
        "slippage_bps": float(getattr(cfg, "slippage_bps", 0.0)),
    }


def _regime_block(p) -> dict:
    """Reuses the engine page's cached reading; NEVER fetches here (the
    engine page refreshes it, at most every 15 min)."""
    from . import regime_routes
    reading = getattr(regime_routes, "_LAST_REGIME", None)
    at = getattr(regime_routes, "_LAST_REGIME_AT", None)
    if reading is not None:
        return {"source": "engine page cache", "at": at,
                "regime": getattr(reading, "regime", None),
                "everest_active": getattr(reading, "everest_active", None),
                "ocean_active": getattr(reading, "ocean_active", None),
                "nifty_close": getattr(reading, "nifty_close", None),
                "nifty_200dma": getattr(reading, "nifty_200dma", None),
                "pct_below_52w_high": getattr(reading, "pct_below_52w_high", None),
                "vix": getattr(reading, "vix", None),
                "reasoning": getattr(reading, "reasoning", "")}
    return {"source": "stored portfolio.last_regime", "at": None,
            "regime": getattr(p, "last_regime", None),
            "everest_active": None, "ocean_active": None,
            "nifty_close": None, "nifty_200dma": None,
            "pct_below_52w_high": None, "vix": None, "reasoning": ""}


def _momentum_formula() -> dict:
    """The constants of the momentum and quality formulas, read out of the
    functions themselves (they are inline literals, not module constants).
    A None prints DATA_NEEDED on the page if a line moves — a stale number
    typed into the template would keep printing after the code changed."""
    from trading import quality as Q
    from trading.strategies.nifty200_momentum import momentum_score
    src = inspect.getsource(momentum_score)

    def _default(fn, name):
        try:
            return inspect.signature(fn).parameters[name].default
        except Exception:
            return None
    min_bars = _literal(src, r"len\(close\.dropna\(\)\)\s*<\s*(\d+)")
    return {
        "center": _literal(src, r"score\s*=\s*(\d+(?:\.\d+)?)\s*\+\s*raw_avg"),
        "slope": _literal(src, r"raw_avg\s*\*\s*(\d+(?:\.\d+)?)"),
        "min_bars": int(min_bars) if min_bars is not None else None,
        "low_vol_lookback": _default(Q.low_vol_score, "lookback"),
        "liquidity_lookback": _default(Q.liquidity_score, "lookback"),
        "doc": " ".join((momentum_score.__doc__ or "").split()),
    }


def _market_hours() -> Optional[str]:
    from trading import calendars
    try:
        (oh, om), (ch, cm) = calendars.MARKET_OPEN_IST, calendars.MARKET_CLOSE_IST
        return f"{oh:02d}:{om:02d}–{ch:02d}:{cm:02d} IST"
    except Exception:
        return None


def _entry_rules_block(cfg, p) -> dict:
    """Row E5 (owner's pending list, 2026-12-01): six live entry rules the
    Den did not print — the Budget / election halt, the one-stock results
    blackout, the look-alike (correlation) check, the IFR size cut, the
    Intraday rules and the Intraday buying switch. Display only. Every
    number is read from code: the halt days, the blackout days and the
    0.85 are inline literals in engine.scan, so they are read out of its
    source (the _literal pattern); a line the code no longer has prints
    DATA_NEEDED, never a stale number. Each piece is read on its own."""
    from trading import calendars as C
    from trading import ifr, intraday_bars, risk_v2
    from trading.engine import TradingEngine
    from ..clock import ist_today_iso

    out: dict = {}

    def put(key, fn):
        try:
            out[key] = fn()
        except Exception:
            log.exception("den entry rule %s could not be read", key)
            out[key] = None

    scan_src = ""
    try:
        scan_src = inspect.getsource(TradingEngine.scan)
    except Exception:
        pass
    today = date.fromisoformat(ist_today_iso())

    def as_int(v):
        return int(v) if v is not None else None

    put("halt_days", lambda: as_int(_literal(scan_src, r"is_system_event_within\(days=(\d+)\)")))
    exempt_words = {"expiry": "F&O monthly expiry", "rbi_mpc": "RBI policy meeting"}
    put("halt_exempt", lambda: [exempt_words.get(t, str(t)) for t in C.HALT_EXEMPT_EVENT_TYPES])

    def halt_next():
        for ev in C.upcoming_events(today, lookahead_days=400):
            if ev.impact == "system_wide" and ev.event_type not in C.HALT_EXEMPT_EVENT_TYPES:
                return {"what": ev.description, "date": ev.event_date.isoformat()}
        return None
    put("halt_next", halt_next)
    put("blackout_days", lambda: as_int(_literal(
        scan_src, r"is_ticker_event_within\(pick\[\"ticker\"\],\s*days=(\d+)\)")))

    def blackout():
        dates = [d for v in C.INDIA_EARNINGS_DATES_2026.values() for d in v]
        last = max(dates) if dates else None
        return {"names": len(C.INDIA_EARNINGS_DATES_2026),
                "last": last.isoformat() if last else None,
                "live": bool(last and last >= today)}
    put("blackout", blackout)
    put("corr_threshold", lambda: _literal(scan_src, r"open_returns,\s*threshold=(\d+(?:\.\d+)?)"))
    put("corr_window", lambda: int(inspect.signature(risk_v2.daily_returns).parameters["n"].default))
    put("corr_min_overlap", lambda: as_int(_literal(inspect.getsource(risk_v2.correlation), r"len\(df\)\s*<\s*(\d+)")))

    def ifr_rules():
        frozen = ifr.FROZEN or {}
        def two(x):
            return None if x is None else f"{float(x):.2f}"
        return {"cut_pct": _pct(ifr.THROTTLE_MULTIPLIER, 0),
                "min_fires": ifr.CLUSTER_MIN_FIRES, "window": ifr.CLUSTER_WINDOW,
                "hold_days": ifr.ACTIVE_DAYS_AFTER_FIRE,
                "cluster": two(frozen.get("cluster")), "ratio": two(frozen.get("ratio")),
                "names": len(frozen.get("tickers") or []),
                "min_names": ifr.MIN_REFERENCE_NAMES,
                "last_fire": getattr(p, "last_ifr_fire_date", None),
                "last_ratio_fire": getattr(p, "last_ifr_ratio_fire_date", None),
                "slab": float(getattr(cfg, "position_slab_value", 0) or 0)}
    put("ifr", ifr_rules)

    def intraday():
        from trading.modes import PRESETS
        pre = PRESETS.get("intraday")
        return {"on": bool(getattr(cfg, "intraday_entries_enabled", True)),
                "always_scan": bool(getattr(cfg, "intraday_always_scan", True)),
                "sessions": int(intraday_bars.SESSIONS),
                "universe": int(getattr(cfg, "intraday_universe_size", 0) or 0),
                "last_entry": str(getattr(cfg, "intraday_last_entry_time", "") or ""),
                "square_off": getattr(pre, "square_off_time", None) if pre else None,
                "max_positions": int(getattr(cfg, "intraday_max_positions", 0) or 0),
                "rebuy_after_stop": bool(getattr(cfg, "intraday_rebuy_after_stop", True)),
                "interval": intraday_bars.INTERVAL,
                "required_bars": int(intraday_bars.required_bars(cfg)),
                "years": sorted(intraday_bars.VERIFIED_CALENDAR_YEARS)}
    put("intraday", intraday)
    return out


def _valuation_target_rules(cfg) -> dict:
    from trading import valuation_exit as VE
    return {"on": bool(getattr(cfg, "valuation_exit_enabled", True)),
            "judged": list(VE.JUDGED),
            "max_age_days": int(VE.RECORD_MAX_AGE_DAYS),
            "margin_pct": round((float(VE.VALUATION_EXIT_MARGIN) - 1.0) * 100),
            "retarget_ceiling_pct": round((float(VE.RETARGET_PRICE_CEILING) - 1.0) * 100)}


def _engines(cfg, p) -> dict:
    from trading import targets as T
    mf = _momentum_formula()
    return {
        "categories": _category_rows(cfg),
        "quality_blend_pct": _pct(getattr(cfg, "quality_blend_pct", 0.0), 0),
        "momentum": mf,
        "momentum_doc": mf["doc"],
        "market_hours": _market_hours(),
        "volume_gates": _volume_gate_rules(cfg),
        "entry_rules": _safe(_entry_rules_block, cfg, p, default={}),
        "abs_mom_rule": ("own 6-month return > 0 (engine.scan _abs_mom_ok: "
                         "last close above the close 126 bars earlier) — "
                         "momentum pass only"),
        "breadth": {
            "enabled": bool(getattr(cfg, "breadth_gate_enabled", False)),
            "low": float(getattr(cfg, "breadth_block_low", 0.0)),
            "high": float(getattr(cfg, "breadth_block_high", 0.0)),
            "min_sample": int(getattr(cfg, "breadth_min_sample", 0)),
            "store_max_age_days": int(getattr(cfg, "breadth_store_max_age_days", 0)),
            "today": dict(getattr(p, "breadth_today", None) or {}),
        },
        "stop": {
            "k": T.ATR_STOP_K, "cap_pct": _pct(T.ATR_STOP_CAP),
            "modes": list(T.ATR_STOP_MODES), "source": T.ATR_STOP_SOURCE,
            "enabled": bool(getattr(cfg, "atr_stop_enabled", True)),
            "window": T.ATR_WINDOW,
            # Row U18: the stop judged on the day's close (a switch, off as shipped)
            "on_close": _stop_on_close_block(cfg),
        },
        "target": {
            "k": dict(T.ATR_TARGET_K), "median_atr_pct": T.MEDIAN_ATR_PCT_OF_PRICE,
            "band": {m: [_pct(lo), _pct(hi)] for m, (lo, hi) in T.TARGET_BAND.items()},
            "window": T.ATR_WINDOW,
            # Row E6 (2026-12-01): the valuation target replaced k x ATR for
            # non-intraday buys on 2026-10-21; printed from its own constants.
            "valuation": _safe(_valuation_target_rules, cfg, default=None),
        },
        "candle_skip_modes": list(getattr(cfg, "candle_confirm_skip_modes", ()) or ()),
        "candle_enabled": bool(getattr(cfg, "candle_confirm_enabled", False)),
        "sizing": _sizing_block(cfg),
        "measured_kelly": _measured_kelly_block(cfg, p),
        "shares_enabled": bool(getattr(cfg, "category_budgets_enabled", False)),
        "ocean": _ocean_block(cfg),
        "risk": _risk_block(cfg),
        "regime": _regime_block(p),
        "live_mode": getattr(cfg, "mode", ""),
    }


# -------------------------------------------------------------- 3. weights

def _bar_span(bars: int, minutes_per_bar: int) -> str:
    total = int(bars) * int(minutes_per_bar)
    if total < 120:
        return f"{total} minutes of trading"
    h, m = divmod(total, 60)
    return (f"{h} h {m} min" if m else f"{h} h") + " of trading"


def _intraday_descriptions(cfg) -> dict:
    """Row W11 (owner's pending list, 2026-12-01). The shared descriptions
    (strategy_routes.COMPONENT_DESCRIPTIONS, also read by /strategy and the
    daily segments' tables) talk in DAYS; Intraday scores the same windows on
    completed 5-minute bars (trading/intraday_scoring.py), so on the Den's
    Intraday table a "21-day return" is 21 bars = 105 minutes. Intraday-only
    text, every count read from the running config and intraday_bars.INTERVAL;
    the shared dict is not touched. Display only."""
    from trading import intraday_bars, intraday_scoring
    iv = int(intraday_bars.INTERVAL)
    mom = int(cfg.momentum_lookback_days)
    med = int(cfg.medium_lookback_days)
    brk = int(cfg.breakout_lookback_days)
    vs, vl = int(cfg.volume_short_days), int(cfg.volume_long_days)
    vold = int(cfg.volatility_days)
    word = {1: "one", 3: "three", 5: "five", 10: "ten", 15: "fifteen"}.get(iv, str(iv))
    bars = f"{word}-minute bars"
    ann = ""
    m = None
    try:
        m = re.search(r"np\.sqrt\((\d+)\s*\*\s*(\d+)\)",
                      inspect.getsource(intraday_scoring.compute))
        if m:
            ann = (f", annualised ({m.group(2)} bars a session × "
                   f"{m.group(1)} sessions)")
    except Exception:
        ann = ""
    session = " — less than one session" if m and med < int(m.group(2)) else ""
    return {
        "momentum_1m": (f"Return over the last {mom} {bars} ({_bar_span(mom, iv)}), "
                        "absolute (not ranked against other stocks): 50 + 10 x "
                        "return %, so +5% scores 100 and -5% scores 0"),
        "volume_expansion": (f"Average volume of the last {vs} {bars} "
                             f"({_bar_span(vs, iv)}) ÷ the last {vl} "
                             f"({_bar_span(vl, iv)}) (1.0 = 50, 2.0 = 100); a "
                             f"{word}-minute bar that closed flat or down scores 0 "
                             "whatever its volume"),
        "relative_strength": (f"Return over the last {med} {bars} "
                              f"({_bar_span(med, iv)}{session}) minus the Nifty "
                              "50's over the same bars: 50 + 5 x the gap; "
                              "neutral 50 when the Nifty's bars do not line up"),
        "vol_adj_upside": (f"Return over the last {mom} {bars} "
                           f"({_bar_span(mom, iv)}) ÷ the volatility of the last "
                           f"{vold} bar-to-bar moves{ann}"),
        "breakout_quality": (f"Distance below the highest close of the last {brk} "
                             f"{bars} ({_bar_span(brk, iv)}): at the high = 100, "
                             "5% below = 0"),
        "sector_alignment": (f"Sector peers' average return over the last {mom} "
                             f"{bars} ({_bar_span(mom, iv)}) + PIB policy boost"),
    }


def _weights(cfg) -> dict:
    from trading.scoring import COMPOSITE_MODES, weights_for
    from .strategy_routes import COMPONENT_DESCRIPTIONS
    try:
        intraday_text = _intraday_descriptions(cfg)
    except Exception:
        log.exception("den intraday descriptions could not be read")
        intraday_text = {}
    tables = []
    for m in COMPOSITE_MODES:
        w = weights_for(m)
        own = intraday_text if m == "intraday" else {}
        rows = sorted(({"component": c, "weight_pct": round(v * 100, 1),
                        "description": own.get(c) or COMPONENT_DESCRIPTIONS.get(c, ("?", "?"))[0],
                        "status": COMPONENT_DESCRIPTIONS.get(c, ("?", "?"))[1]}
                       for c, v in w.items()), key=lambda r: -r["weight_pct"])
        tables.append({"mode": m, "label": _MODE_LABELS.get(m, m),
                       "active": m == getattr(cfg, "mode", ""),
                       "rows": rows, "total_pct": round(sum(w.values()) * 100, 1)})
    return {"tables": tables,
            "momentum_blend_pct": _pct(getattr(cfg, "quality_blend_pct", 0.0), 0),
            "live_mode": getattr(cfg, "mode", "")}


# ------------------------------------------------------ 4. triggers/danger

def _run_date(csv_path) -> Optional[str]:
    """The date of a calibration run, read from its folder name
    (run_2026-08-09_strict15 -> 2026-08-09). Row T7, 2026-12-01."""
    m = re.search(r"(\d{4}-\d{2}-\d{2})", Path(csv_path).parent.name)
    return m.group(1) if m else None


def _triggers(p) -> dict:
    from trading import danger
    from trading.selection_sequence import STAGES, STAGE_META
    from trading.triggers import (CALIBRATION, CHAIN_FED, COMPUTABLE,
                                  EXTERNAL, EXTERNAL_PENDING, EXTERNAL_WIRED,
                                  GATE_ROWS, NEWS_FED, SCORE_NOTE, TRIGGERS)
    # Row T7 (2026-12-01): two calibration runs judge these tripwires and
    # do not always agree. The danger layer acts on its own run (`labels`);
    # the Triggers page chips read triggers.CALIBRATION (the ±10% runs).
    # Both are printed per row so neither page contradicts the other.
    tripwires = sorted(
        ({"id": k, **v, "chip": CALIBRATION.get(k)}
         for k, v in danger.VERIFIED.items()),
        key=lambda r: -float(r.get("lift") or 0.0))
    # The two evidence bars, named by the tripwires' own `labels` field so the
    # footnote can never disagree with the table above it.
    ohlcv_labels = sorted({str(t.get("labels")) for t in tripwires
                           if not t.get("needs_panels")})
    panel_labels = sorted({str(t.get("labels")) for t in tripwires
                           if t.get("needs_panels")})
    fam = Counter(t.family for t in TRIGGERS)
    fam_ready = Counter(t.family for t in TRIGGERS if t.ohlcv_ready or t.ext_fn)
    families = [{"name": f, "n": n, "computing": fam_ready.get(f, 0)}
                for f, n in sorted(fam.items(), key=lambda kv: kv[0])]
    cal = Counter(str(v.get("proof_tag")) for v in CALIBRATION.values())
    tw = getattr(p, "trigger_watch", None) or {}
    auto = False
    try:
        auto = danger.auto_mode_active(getattr(p, "danger_alerts_start", "") or "",
                                       date.today().isoformat())
    except Exception:
        pass
    return {
        "tripwires": tripwires, "n_tripwires": len(tripwires),
        "blind": _danger_blind()["blind"],
        "countable": _danger_blind()["countable"],
        "alert_days": danger.ALERT_DAYS, "tighten_pct": _pct(danger.TIGHTEN_PCT),
        "auto_mode": auto,
        "alerts_start": getattr(p, "danger_alerts_start", None),
        "panel_fed": list(danger.PANEL_FED),
        "ohlcv_labels": ohlcv_labels, "panel_labels": panel_labels,
        "strict_run": _safe(_run_date, danger._STRICT_CSV, default=None),
        "external_run": _safe(_run_date, danger._EXTERNAL_CSV, default=None),
        "n_triggers": len(TRIGGERS), "n_computable": len(COMPUTABLE),
        "n_external": len(EXTERNAL), "n_external_wired": len(EXTERNAL_WIRED),
        "n_external_pending": len(EXTERNAL_PENDING),
        "n_news_fed": len(NEWS_FED), "n_chain_fed": len(CHAIN_FED),
        "families": families,
        "calibration": sorted(cal.items(), key=lambda kv: -kv[1]),
        "n_calibrated": sum(cal.values()),
        "gates": [{"id": g[0], "name": g[1], "logic": g[2]} for g in GATE_ROWS],
        "score_note": SCORE_NOTE,
        "ladder": [{"stage": s, **STAGE_META[s]} for s in STAGES],
        "watch_rows": len(tw.get("rows") or {}),
        "watchlist": len(tw.get("watchlist") or []),
        "watch_ts": tw.get("ts") or tw.get("asof"),
        "pre_rise": _pre_rise_note(),
    }


# --------------------------------------------------------------- 5. timing

def _timing(cfg, p, categories: list[dict]) -> dict:
    from trading import candles
    from .scan_routes import _build_piano
    piano = None
    try:
        full = _build_piano(dict(getattr(p, "scan_matrix", None) or {}))
        if full:
            piano = {k: full.get(k) for k in ("ts", "mode", "scanned",
                                               "universe_size", "hits", "total")}
            piano["sections"] = [{"name": s["name"], "hit": s["hit"],
                                  "total": s["total"]} for s in full["sections"]]
    except Exception:
        log.exception("den: piano summary failed")
    gate_capable = sorted(candles._PATTERN_FUNCS)
    configured = list(getattr(cfg, "candle_patterns", ()) or ())
    return {
        "bullish": list(candles.BULLISH_PATTERNS),
        "bearish": list(candles.BEARISH_PATTERNS),
        "neutral": list(candles.NEUTRAL_PATTERNS),
        "n_structures": (len(candles.BULLISH_PATTERNS) + len(candles.BEARISH_PATTERNS)
                         + len(candles.NEUTRAL_PATTERNS)),
        "gate_capable": gate_capable, "configured": configured,
        "lookback": int(getattr(cfg, "candle_breakout_lookback", 0)),
        "vol_mult": float(getattr(cfg, "candle_volume_mult", 0.0)),
        "enabled": bool(getattr(cfg, "candle_confirm_enabled", False)),
        "per_category": [{"name": c["name"], "key": c["key"],
                          "gate": c["candle_gate"]} for c in categories],
        "piano": piano,
    }


# ------------------------------------------------------------- 6. capacity

def _capacity(cfg) -> dict:
    from trading import lens_v2

    def _default(fn, name):
        try:
            return inspect.signature(fn).parameters[name].default
        except Exception:
            return None

    def _int_literal(fn, pattern):
        try:
            v = _literal(inspect.getsource(fn), pattern)
        except Exception:
            v = None
        return int(v) if v is not None else None
    return {
        "ic": lens_v2.DEFAULT_IC, "lens_kelly_fraction": lens_v2.KELLY_FRACTION,
        "impact_y": lens_v2.IMPACT_Y, "trading_days": lens_v2.TRADING_DAYS,
        "max_impact_bps": _default(lens_v2.capacity_notional, "max_impact_bps"),
        "adv_days": _default(lens_v2.adv_rupees, "days"),
        "skew_days": _default(lens_v2.return_skew, "days"),
        # Inline literals in lens_v2, read from the functions themselves.
        "sigma_days": _int_literal(lens_v2.impact_bps, r"\.tail\((\d+)\)"),
        "min_bars": _int_literal(lens_v2._closes, r"len\(c\)\s*>=\s*(\d+)"),
        "trap_flags": _int_literal(lens_v2.is_trap, r"len\(flags\)\s*>=\s*(\d+)"),
        "z_div": _z_divisor(),
        "live_m": float(getattr(cfg, "kelly_fraction", 0.0)),
        "live_ic": float(getattr(cfg, "kelly_ic", 0.0)),
        "live_cap_pct": _pct(getattr(cfg, "kelly_max_pct", 0.0)),
    }


# ------------------------------------------------------------- 7. register

def _register(p) -> dict:
    import trading.register_v4 as rv
    from trading import danger
    status_csv = _ROOT / "docs" / "REGISTER_STATUS_2026-08-10.csv"
    cats: Counter = Counter()
    trades = 0
    try:
        with open(status_csv, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                c = str(row.get("category") or "")
                cats[c.split("+")[0]] += 1
                if c == "TRADES":
                    trades += 1
    except OSError:
        log.warning("den: register status CSV missing")
    stored = getattr(p, "register_market", None) or {}
    rows = stored.get("rows") or {}
    # LIVE state of the market-view items = the nightly precompute's own
    # per-row states. NOT len(_STOCK_DATA_NEEDED): that dict is the FALLBACK
    # reason each item prints only when its feed has no row for a symbol
    # (register_v4 applies it with setdefault after the wiring), so its length
    # is not a count of anything missing today.
    states = Counter(str((r or {}).get("state", "NA")) for r in rows.values())
    min_names = None
    try:
        from .. import scheduler
        # item 19: the body moved behind a lock wrapper; the guard lives there
        body = getattr(scheduler, "_register_precompute_body",
                       scheduler.run_register_precompute)
        v = _literal(inspect.getsource(body), r"MIN_NAMES\s*=\s*(\d+)")
        min_names = int(v) if v is not None else None
    except Exception:
        log.exception("den: register precompute guard unreadable")
    return {
        "n_registry": len(rv.REGISTRY), "have": len(rv.AM07_HAVE),
        "stock_fallbacks": len(rv._STOCK_DATA_NEEDED),
        "market_fallbacks": len(rv._MARKET_DATA_NEEDED),
        "trades": trades, "danger": len(danger.VERIFIED),
        "money_path": trades + len(danger.VERIFIED),
        "status_counts": sorted(cats.items(), key=lambda kv: -kv[1]),
        "status_asof": status_csv.stem.rsplit("_", 1)[-1],
        "status_file": status_csv.name,
        "assumed": len(rv.ASSUMED_CONSTANTS),
        "precompute_asof": stored.get("asof"),
        "precompute_sample": stored.get("sample"),
        "precompute_rows": len(rows),
        "precompute_states": sorted(states.items(), key=lambda kv: -kv[1]),
        "precompute_data_needed": states.get("DATA_NEEDED", 0),
        "precompute_min_names": min_names,
    }


# ------------------------------------------------------------- 8. evidence

def _evidence(p) -> dict:
    from .. import market_panels as mp
    return {
        "evidence": _safe(mp.evidence_panel),
        "horizons": _safe(mp.horizons_panel, default=[]),
        "atr_rows": _safe(mp.atr_panel, sorted((p.positions or {}).keys()), default=[]),
    }


# -------------------------------------------------------------- 10. sandbox

def _live_draft(cfg) -> dict:
    """The sandbox prefill = the live numbers, in the DRAFT's own units."""
    from trading import targets as T
    from trading.modes import PRESETS
    po = (getattr(cfg, "preset_overrides", None) or {}).get("nifty200_momentum") or {}
    pr = PRESETS["nifty200_momentum"]
    return {
        "floor": float(po.get("min_score_to_enter", pr.min_score_to_enter)),
        "blend_pct": _pct(getattr(cfg, "quality_blend_pct", 0.0), 2),
        "stop_pct": abs(_pct(po.get("stop_loss_pct", pr.stop_loss_pct), 2) or 0.0),
        "atr_stop_k": float(T.ATR_STOP_K),
        "atr_stop_cap_pct": _pct(T.ATR_STOP_CAP, 2),
        "target_k": float(T.ATR_TARGET_K["nifty200_momentum"]),
        "slab": float(getattr(cfg, "position_slab_value", 0.0) or 0.0),
        "kelly_m": float(getattr(cfg, "kelly_fraction", 0.0)),
        "breadth_low": float(getattr(cfg, "breadth_block_low", 0.0)),
        "breadth_high": float(getattr(cfg, "breadth_block_high", 0.0)),
        "share_momentum": _pct(getattr(cfg, "budget_share_momentum", 0.0), 2),
        "share_intraday": _pct(getattr(cfg, "budget_share_intraday", 0.0), 2),
        "share_short": _pct(getattr(cfg, "budget_share_short", 0.0), 2),
        "share_swing": _pct(getattr(cfg, "budget_share_swing", 0.0), 2),
        "share_positional": _pct(getattr(cfg, "budget_share_positional", 0.0), 2),
        "share_ocean": _pct(getattr(cfg, "budget_share_ocean", 0.0), 2),
        "symbols": "",
    }


def load_draft() -> dict:
    """The draft: this process's copy first (the one the owner just typed —
    db.save_settings swallows a failed write, so Mongo can hold an OLDER
    draft), then the Mongo doc "formula_drafts" (survives a restart).
    Empty dict = no draft yet."""
    if LAST_DRAFT:
        return dict(LAST_DRAFT)
    try:
        return dict(db.load_settings(DRAFT_DOC_ID) or {})
    except Exception:
        return {}


#: An NSE/BSE symbol as the store keys it (GVT&D and M&M carry an ampersand,
#: BAJAJ-AUTO a hyphen). Anything else is dropped before it reaches a lookup.
_SYMBOL_RE = re.compile(r"^[A-Z0-9&\-]{1,20}(\.NS|\.BO)?$")


def _parse_symbols(raw: str) -> list[str]:
    names = [n.strip().upper() for n in re.split(r"[,\s]+", str(raw or "")) if n.strip()]
    names = [n for n in names if _SYMBOL_RE.match(n)]
    names = [n if n.endswith((".NS", ".BO")) else n + ".NS" for n in names]
    return list(dict.fromkeys(names))[:MAX_SANDBOX_SYMBOLS]


def _draft_from_form(form, live: dict) -> dict:
    """Numbers typed into the sandbox, falling back to the live value for a
    blank or unreadable box — never to a guess."""
    out: dict = {}
    for k in SANDBOX_KNOBS:
        raw = form.get(k["name"])
        try:
            out[k["name"]] = float(str(raw).strip()) if raw not in (None, "") else live[k["name"]]
        except (TypeError, ValueError):
            out[k["name"]] = live[k["name"]]
    out["symbols"] = " ".join(_parse_symbols(form.get("symbols", "")))
    out["ts"] = datetime.now().isoformat(timespec="seconds")
    return out


def _draft_cfg(cfg, draft: dict):
    """A COPY of the live Config with the draft's fields set. copy.copy is a
    shallow copy: scalar attributes set here never reach the live object
    (the lists it shares are not touched)."""
    c2 = copy.copy(cfg)
    c2.mode = "nifty200_momentum"
    c2.sizing_mode = "slab"
    c2.entry_rules = []                         # a draft speaks for itself, not for New strategy
    c2.min_score_to_enter = float(draft["floor"])
    c2.quality_blend_pct = float(draft["blend_pct"]) / 100.0
    c2.position_slab_value = float(draft["slab"])
    c2.kelly_fraction = float(draft["kelly_m"])
    c2.stop_loss_pct = -abs(float(draft["stop_pct"])) / 100.0
    c2.breadth_block_low = float(draft["breadth_low"])
    c2.breadth_block_high = float(draft["breadth_high"])
    c2.budget_share_momentum = float(draft["share_momentum"]) / 100.0
    c2.budget_share_intraday = float(draft["share_intraday"]) / 100.0
    c2.budget_share_short = float(draft["share_short"]) / 100.0
    c2.budget_share_swing = float(draft["share_swing"]) / 100.0
    c2.budget_share_positional = float(draft["share_positional"]) / 100.0
    c2.budget_share_ocean = float(draft.get("share_ocean", cfg.budget_share_ocean * 100)) / 100.0
    return c2


def _sandbox_readings(cfg, p, draft: dict) -> list[dict]:
    """What the DRAFT would say for each symbol, from STORED history only
    (web.candle_chart.load_ohlcv — zero network) through the PURE scoring,
    stop, target and sizing functions. No stored history = DATA_NEEDED."""
    from trading import targets as T
    from trading.quality import blend_scores, quality_score
    from trading.sizing import position_notional_for
    from trading.strategies.nifty200_momentum import momentum_score
    from ..candle_chart import load_ohlcv

    c2 = _draft_cfg(cfg, draft)
    live_blend = float(getattr(cfg, "quality_blend_pct", 0.0))
    # The live MOMENTUM floor (preset + owner override), the same number the
    # prefill shows — cfg.min_score_to_enter is whichever category the
    # config is switched to at this moment.
    used = entry_rules.new_floor(cfg, "nifty200_momentum")
    live_floor = float(_live_draft(cfg)["floor"]) if used is None else used
    equity = float(p.equity(_entry_prices(p)))
    lo, hi = T.TARGET_BAND.get("nifty200_momentum", (0.0, 1.0))
    out = []
    for t in _parse_symbols(draft.get("symbols", "")):
        row: dict[str, Any] = {"ticker": t, "status": "DATA_NEEDED", "why": ""}
        df = load_ohlcv(t, tail=420)
        if df is None or df.empty or "Close" not in df.columns:
            row["why"] = "no stored history for this name"
            out.append(row)
            continue
        close = df["Close"].dropna()
        ms = momentum_score(close)
        if ms is None:
            row["why"] = f"{len(close)} stored bars — momentum needs 252"
            out.append(row)
            continue
        vol = df["Volume"] if "Volume" in df.columns else None
        q = quality_score(close, vol)
        d_blend = blend_scores(ms, q, float(draft["blend_pct"]) / 100.0)
        l_blend = blend_scores(ms, q, live_blend)
        last = float(close.iloc[-1])
        asof = close.index[-1]
        stop_pct, sdiag = T.stop_pct_for(
            "nifty200_momentum", last, df, -abs(float(draft["stop_pct"])) / 100.0,
            enabled=True, k=float(draft["atr_stop_k"]),
            cap=float(draft["atr_stop_cap_pct"]) / 100.0)
        a = T.atr(df)
        if a is None:
            tgt_pct, tdiag = None, {"source": "no_atr"}
        else:
            raw = float(draft["target_k"]) * a / last
            tgt_pct = max(lo, min(hi, raw))
            tdiag = {"source": "atr", "raw_pct": round(raw * 100, 2),
                     "clamped": bool(abs(tgt_pct - raw) > 1e-12)}
        notional, ndiag = position_notional_for(c2, equity, d_blend, close)
        row.update({
            "status": "OK",
            "asof": asof.strftime("%d %b %Y") if hasattr(asof, "strftime") else str(asof),
            "bars": int(len(close)), "last": round(last, 2),
            "momentum": round(ms, 1), "quality": round(q, 1),
            "draft_blend": d_blend, "live_blend": l_blend,
            "draft_pass": bool(d_blend >= float(draft["floor"])),
            "live_pass": bool(l_blend >= live_floor),
            "stop_pct": round(abs(stop_pct) * 100, 2), "stop_source": sdiag.get("source"),
            "stop_price": round(last * (1 + stop_pct), 2),
            "atr": round(a, 2) if a else None,
            "atr_pct": round(a / last * 100, 2) if a else None,
            "target_pct": round(tgt_pct * 100, 2) if tgt_pct is not None else None,
            "target_price": round(last * (1 + tgt_pct), 2) if tgt_pct is not None else None,
            "target_source": tdiag.get("source"), "target_clamped": tdiag.get("clamped"),
            "notional": round(notional), "size_reason": ndiag.get("reason", ""),
            "kelly_pct": ndiag.get("kelly_pct"), "sigma_pct": ndiag.get("sigma_pct"),
        })
        out.append(row)
    return out


def _sandbox_book(cfg, p, draft: dict) -> dict:
    """The two book-level knobs, read against stored state: the breadth band
    verdict on the stored breadth reading (the engine's own rule: block while
    low <= breadth < high with a big enough sample), and each category's cash
    share in rupees on the book's equity at entry prices. Live beside draft;
    nothing is fetched and nothing is written."""
    from trading import category_budget as cb
    from trading.breadth import is_fresh
    c2 = _draft_cfg(cfg, draft)
    today = date.today()
    reading, source = None, ""
    stored = getattr(p, "breadth_store", None) or {}
    try:
        if (stored.get("population")
                and is_fresh(stored, today,
                             getattr(cfg, "breadth_store_max_age_days", 10))):
            from trading.breadth import population_label
            reading = {"pct": float(stored["pct"]), "sample": int(stored["sample"])}
            source = (f"{population_label(stored)}, closes to "
                      f"{stored.get('asof')}")
    except Exception:
        reading = None
    if reading is None:
        cached = getattr(p, "breadth_today", None) or {}
        if cached.get("pct") is not None:
            reading = {"pct": float(cached["pct"]),
                       "sample": int(cached.get("sample") or 0)}
            source = (f"scan reading of {cached.get('asof')} "
                      f"({cached.get('mode') or 'scan'} pass)")

    def _blocks(c) -> Optional[bool]:
        if reading is None or not getattr(c, "breadth_gate_enabled", False):
            return None if reading is None else False
        if reading["sample"] < int(getattr(c, "breadth_min_sample", 30)):
            return False
        return bool(float(c.breadth_block_low) <= reading["pct"]
                    < float(c.breadth_block_high))
    equity = float(p.equity(_entry_prices(p)))
    positions = p.positions or {}
    live_rows = {r["category"]: r for r in cb.usage(cfg, positions, equity)}
    shares = []
    for r in cb.usage(c2, positions, equity):
        lv = live_rows.get(r["category"], {})
        shares.append({"label": r["label"], "used": r["used"],
                       "live_share_pct": _pct(lv.get("share")),
                       "live_limit": lv.get("limit"),
                       "draft_share_pct": _pct(r["share"]),
                       "draft_limit": r["limit"], "draft_left": r["left"]})
    return {"breadth": reading, "breadth_source": source,
            "breadth_pct": _pct(reading["pct"]) if reading else None,
            "live_blocks": _blocks(cfg), "draft_blocks": _blocks(c2),
            "shares": shares, "shares_on": bool(cb.enabled(cfg)),
            "draft_share_total_pct": _pct(cb.share_total(c2)),
            # owner 2026-11-30: a typed share for a freed segment does nothing
            "uncapped_labels": cb.uncapped_labels(c2),
            "capped_labels": [cb.LABELS[k] for k in cb.SHARE_FIELDS
                              if k in cb.capped_segments(c2)]}


def _sandbox(cfg, p, saved_flag: Optional[str]) -> dict:
    live = _live_draft(cfg)
    draft = load_draft()
    values = dict(live)
    for k in SANDBOX_KNOBS:
        if k["name"] in draft:
            values[k["name"]] = draft[k["name"]]
    values["symbols"] = " ".join(_parse_symbols(draft.get("symbols", "")))
    readings = _safe(_sandbox_readings, cfg, p, values, default=[]) if values["symbols"] else []
    diffs = [k["name"] for k in SANDBOX_KNOBS
             if abs(float(values[k["name"]]) - float(live[k["name"]])) > 1e-9]
    # 2026-10-15: the key is "vals", NOT "values" — in a Jinja template
    # `sbx.values` resolves to the dict's built-in .values METHOD, so every
    # draft box rendered empty and, once a breadth reading existed (after
    # any scan), `sbx.values.breadth_low` raised and the WHOLE Den returned
    # a 500 on the live box.
    return {"knobs": SANDBOX_KNOBS, "vals": values, "live": live,
            "draft_ts": draft.get("ts"), "has_draft": bool(draft),
            "changed": diffs, "readings": readings, "saved": saved_flag,
            "max_symbols": MAX_SANDBOX_SYMBOLS,
            "equity": float(p.equity(_entry_prices(p))),
            "measured_kelly_on": bool(getattr(cfg, "measured_kelly_enabled", False)),
            "book": _safe(_sandbox_book, cfg, p, values, default=None),
            "doc_id": DRAFT_DOC_ID}


# ---------------------------------------------------------------- routes

@router.get("/den", response_class=HTMLResponse)
def den_page(request: Request, draft: Optional[str] = None,
             val: Optional[str] = None, val_err: Optional[str] = None,
             chain: Optional[str] = None, terms: Optional[str] = None,
             fa: Optional[str] = None, fa_err: Optional[str] = None,
             walk: Optional[str] = None, sb: Optional[str] = None,
             sb_err: Optional[str] = None, vi: Optional[str] = None,
             vi_err: Optional[str] = None, vp: Optional[str] = None,
             sfx: Optional[str] = None, sfx_err: Optional[str] = None):
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    from . import settings_routes
    from .. import (den_walk, valuation_chain_view, valuation_exit_feed,
                    valuation_market_view, valuation_view)
    cfg = state.cfg()
    p = state.portfolio()
    eng = _safe(_engines, cfg, p, default={}) or {}
    typed = (chain or "").strip()[:24]
    chain_ctx = _safe(valuation_chain_view.section, cfg, p, typed,
                      bool(terms), default=None)
    if chain_ctx is None:
        # the chain could not be read at all — a template-safe shell
        chain_ctx = {"rows": [], "n": 0, "max_rows": valuation_chain_view.MAX_ROWS,
                     "typed": typed, "typed_full": "", "show_terms": False,
                     "error": "the valuation chain could not be read — see the log",
                     "n_statements": 0, "assumed": {}, "today": "",
                     "row_ttl_min": int(valuation_chain_view.ROW_TTL_S // 60),
                     "budget_s": 0.0, "elapsed_s": 0.0, "computed": 0,
                     "cached": 0, "skipped_budget": 0, "skipped_busy": 0,
                     "busy": ""}
    ctx = {
        "user": user, "active": "den",
        "sections": SECTIONS,
        "seq": _safe(_sequence, cfg, default={}),
        "eng": eng,
        "wts": _safe(_weights, cfg, default={}),
        "rec": _safe(score_record.inputs, cfg, default=None),
        "trg": _safe(_triggers, p, default={}),
        "tim": _safe(_timing, cfg, p, eng.get("categories") or [], default={}),
        "cap": _safe(_capacity, cfg, default={}),
        "reg": _safe(_register, p, default={}),
        "evd": _safe(_evidence, p, default={}),
        "sbx": _safe(_sandbox, cfg, p, draft, default={}),
        "val": _safe(valuation_view.section, cfg, p, val, (val_err or "")[:120],
                     default=valuation_view.empty_section(
                         "invalid", "the context could not be read — see the log")),
        "chain": chain_ctx,
        # owner's inputs table (VAL-01 / VAL-14b), printed under §12
        "vin": _safe(valuation_chain_view.inputs_section, (vi or "")[:20], (vi_err or "")[:300],
                     default={"flag": "invalid", "error": "the inputs table could not be read",
                              "rows": [], "n": 0, "max": valuation_chain_view.MAX_INPUT_SYMBOLS,
                              "doc_id": valuation_chain_view.INPUTS_DOC_ID}),
        # VALFIX batch 3: the per-sector currency table (§13, editable)
        "sfx": _safe(valuation_market_view.sector_fx_section, (sfx or "")[:20],
                     (sfx_err or "")[:300],
                     default=valuation_market_view.empty_sector_fx_section(
                         "invalid", "the sector currency table could not be read")),
        # §1 walk tree (owner order 2026-10-21): one stock, §12's guards
        "walk": _safe(den_walk.section, cfg, p, (walk or "").strip()[:24], (sb or "")[:20],
                      (sb_err or "")[:300],
                      default=den_walk.empty_section("the walk could not be read — see the log")),
        # item 9: §13's "no effect yet" labels follow what §12 fed on this render
        "fml": _safe(valuation_chain_view.formulas_section, fa, (fa_err or "")[:200],
                     _safe(valuation_chain_view.page_live, chain_ctx.get("rows") or [],
                           default=None),
                     default=valuation_chain_view.empty_formulas_section(
                         "invalid", "the formulas could not be read — see the log")),
        "is_owner": user.get("role") == "owner",
        "db_status": state.db_status(),
        # Item 19: the stored valuation records the exit target reads
        "vexit": _safe(valuation_exit_feed.summary, default={}) or {},
        "vexit_on": bool(getattr(cfg, "valuation_exit_enabled", True)),
        "vexit_note": VP_NOTES.get(vp or "", ""),
    }
    # Section 9: the algo half of Settings, same form/action/field names.
    ctx.update(_safe(settings_routes.algo_context, default={}) or {})
    from .. import new_strategy
    ctx["ns"], ctx["ns_said"] = {"labels": new_strategy.SEGMENT_NAMES, "in_use": new_strategy.in_use(), "unsaved": new_strategy.UNSAVED["on"], "unread": not state.SETTINGS_READ["ok"]}, request.query_params.get("ns_said", "")
    return templates.TemplateResponse(request, "den.html", ctx)


@router.get("/den/valuation/scenarios", response_class=HTMLResponse)
def den_valuation_scenarios(request: Request):
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user.get("role") != "owner":
        return HTMLResponse("Owner access is required for valuation scenarios.", status_code=403)
    from .. import valuation_exit_feed, valuation_sensitivity
    # Reuse dated saved records; opening a scenario never rebuilds or saves them.
    scenario = valuation_sensitivity.build(request.query_params,
                                           valuation_exit_feed.current_doc())
    return templates.TemplateResponse(request, "valuation_scenarios.html", {
        "user": user, "scenario": scenario,
    }, status_code=422 if scenario["errors"] else 200)


@router.post("/den/sandbox")
async def den_sandbox_save(request: Request):
    """Owner-only. Stores the DRAFT (Mongo settings doc "formula_drafts" +
    in-process copy) and returns to the sandbox. The live Config is never
    written — a draft is a draft."""
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user.get("role") != "owner":
        return RedirectResponse("/den?draft=denied#sandbox", status_code=303)
    form = await request.form()
    draft = _draft_from_form(form, _live_draft(state.cfg()))
    LAST_DRAFT.clear()
    LAST_DRAFT.update(draft)
    try:
        db.save_settings(dict(draft), doc_id=DRAFT_DOC_ID)
    except Exception:
        log.exception("den: draft save failed (in-memory copy kept)")
    return RedirectResponse("/den?draft=saved#sandbox", status_code=303)


@router.post("/den/valuation")
async def den_valuation_save(request: Request):
    """Owner-only (order 2026-10-12). Stores ONE standalone target with its
    date and basis, plus the assumptions, in settings doc
    "valuation_targets"; the GET reads the context for every stored
    target. If the typed valuation date lies before the stored sector
    series, the sector backfill runs now for the days THAT date needs
    (tokenless public candles, once per process per day per depth). The
    live Config is never written.

    2026-10-15: this route is async, so the blocking calls (the settings
    write and the backfill — a store read and up to 16 network calls) run
    in the threadpool; on the event loop they froze every request on the
    server while they ran."""
    from starlette.concurrency import run_in_threadpool

    from .. import valuation_view as vv
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user.get("role") != "owner":
        return RedirectResponse("/den?val=denied#valuation", status_code=303)
    form = await request.form()
    entry, assumptions, err = vv.parse_form(form)
    if entry is None:
        return RedirectResponse(f"/den?val=invalid&val_err={quote(err)}#valuation",
                                status_code=303)
    ok, err = await run_in_threadpool(vv.save_target, entry, assumptions)
    if not ok:
        return RedirectResponse(f"/den?val=invalid&val_err={quote(err)}#valuation",
                                status_code=303)
    stored = err != "memory"                      # row S44
    try:
        await run_in_threadpool(vv.ensure_sector_depth, entry["asof"])
    except Exception:
        log.exception("den: sector backfill after a valuation save failed")
    return RedirectResponse("/den?val=" + ("saved" if stored else "memory") + "#valuation",
                            status_code=303)


VP_NOTES = {
    "ok": "Valuation records rebuilt — the counts are below.",
    "skipped": ("Not rebuilt: the box is busy (a scan rotation, or memory above the "
                "Den's ceiling) or a rebuild is already running — the journal line "
                "VALUATION_PRECOMPUTE_SKIPPED says which. The records it has stand."),
    "failed": ("The rebuild crashed — journal line VALUATION_PRECOMPUTE_FAILED; "
               "the previous records stand."),
    "denied": "Only the owner can rebuild the valuation records.",
}


@router.post("/den/valuation/precompute")
async def den_valuation_precompute(request: Request):
    """Owner-only (item 19, 2026-10-21): rebuild the valuation records the
    exit target reads, now. Runs in the threadpool (it reads the store and
    computes up to 120 chain rows inside its time budget); the same guards
    as the 16:50 job apply."""
    from starlette.concurrency import run_in_threadpool

    from .. import scheduler
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user.get("role") != "owner":
        return RedirectResponse("/den?vp=denied#chain", status_code=303)
    try:
        res = await run_in_threadpool(scheduler.run_valuation_precompute, "owner-button")
    except Exception:
        log.exception("den: valuation precompute failed")
        res = {"status": "failed"}
    status = (res or {}).get("status") or "failed"
    return RedirectResponse(f"/den?vp={quote(status)}#chain", status_code=303)


@router.post("/den/valuation/assumptions")
async def den_assumptions_save(request: Request):
    """Owner-only (order 2026-10-14). Stores the assumption DRAFT (settings
    doc "valuation_assumptions" + in-process copy). §12 reads it on this
    page; the live Config and the engine never do. A single bad field
    refuses the whole form — nothing is stored."""
    from .. import valuation_chain_view as cv
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user.get("role") != "owner":
        return RedirectResponse("/den?fa=denied#formulas", status_code=303)
    form = await request.form()
    values, errors = cv.parse_assumptions_form(form)
    if errors:
        return RedirectResponse(f"/den?fa=invalid&fa_err={quote('; '.join(errors)[:400])}#formulas",
                                status_code=303)
    stored = cv.save_assumptions(values)
    return RedirectResponse("/den?fa=" + ("saved" if stored else "memory") + "#formulas",
                            status_code=303)


@router.post("/den/valuation/assumptions/clear")
async def den_assumptions_clear(request: Request):
    """Owner-only: forget the assumption draft — every number back to its
    module default. Nothing in the live Config changes."""
    from .. import valuation_chain_view as cv
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user.get("role") != "owner":
        return RedirectResponse("/den?fa=denied#formulas", status_code=303)
    stored = cv.clear_assumptions()               # row S44 review: read back
    return RedirectResponse("/den?fa=" + ("cleared" if stored else "clear_memory") + "#formulas",
                            status_code=303)


@router.post("/den/valuation/inputs")
async def den_inputs_save(request: Request):
    """Owner-only (VAL-01 / VAL-14b, 2026-10-21): add or replace ONE
    symbol's row of the Den inputs table (settings doc "valuation_inputs" +
    in-process copy). A single bad field refuses the row; nothing stored.
    §12 reads it on this page; the live Config and the engine never do."""
    from starlette.concurrency import run_in_threadpool

    from .. import valuation_chain_view as cv
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user.get("role") != "owner":
        return RedirectResponse("/den?vi=denied#chain-inputs", status_code=303)
    form = await request.form()
    sym, row, errors = cv.parse_inputs_form(form)
    if errors:
        return RedirectResponse(f"/den?vi=invalid&vi_err={quote('; '.join(errors)[:400])}"
                                f"#chain-inputs", status_code=303)
    ok, err = await run_in_threadpool(cv.save_input_row, sym, row)
    if not ok:
        return RedirectResponse(f"/den?vi=invalid&vi_err={quote(err[:400])}#chain-inputs",
                                status_code=303)
    return RedirectResponse(f"/den?vi=saved&chain={quote(sym)}#chain-inputs", status_code=303)


@router.post("/den/valuation/inputs/remove")
async def den_inputs_remove(request: Request):
    """Owner-only: drop one symbol's row from the inputs table."""
    from starlette.concurrency import run_in_threadpool

    from .. import valuation_chain_view as cv
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user.get("role") != "owner":
        return RedirectResponse("/den?vi=denied#chain-inputs", status_code=303)
    form = await request.form()
    await run_in_threadpool(cv.remove_input_row, str(form.get("ticker") or ""))
    return RedirectResponse("/den?vi=removed#chain-inputs", status_code=303)


@router.post("/den/valuation/sector-fx")
async def den_sector_fx_save(request: Request):
    """Owner-only (VALFIX batch 3, owner order 2026-10-21: "one per sector,
    editable"): the whole per-sector currency table — USD share, EUR share
    (negative = an importer), pass-through margin points — in settings doc
    "valuation_sector_fx". A single bad value refuses the whole table;
    nothing stored. §12 reads it on this page; the engine never does."""
    from starlette.concurrency import run_in_threadpool

    from .. import valuation_market_view as mv
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user.get("role") != "owner":
        return RedirectResponse("/den?sfx=denied#sector-fx", status_code=303)
    form = await request.form()
    table, errors = mv.parse_sector_fx_form(form)
    if errors:
        return RedirectResponse(f"/den?sfx=invalid&sfx_err={quote('; '.join(errors)[:400])}"
                                f"#sector-fx", status_code=303)
    ok, err = await run_in_threadpool(mv.save_sector_fx, table)
    if not ok:
        # READ_FAILED changed nothing; any other refusal = the table applies in
        # this process but did not reach the store (review 2026-10-21) — said
        # in amber, never "stored"
        flag = "invalid" if err == mv.READ_FAILED else "unsaved"
        return RedirectResponse(f"/den?sfx={flag}&sfx_err={quote(err[:400])}#sector-fx",
                                status_code=303)
    return RedirectResponse("/den?sfx=saved#sector-fx", status_code=303)


def _walk_back(form) -> str:
    """Keep the walked stock across a branch save."""
    w = re.sub(r"[^A-Za-z0-9&\-.]", "", str(form.get("walk") or ""))[:24]
    return f"&walk={quote(w)}" if w else ""


@router.post("/den/sequence/branch")
async def den_branch_save(request: Request):
    """Owner-only (2026-10-21): add a branch under any node of the §1 walk
    tree, or edit one of yours (form `id`). Settings doc
    "sequence_branches"; nothing computes it."""
    from starlette.concurrency import run_in_threadpool

    from .. import den_walk
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user.get("role") != "owner":
        return RedirectResponse("/den?sb=denied#walk", status_code=303)
    form = await request.form()
    ok, err, _nid = await run_in_threadpool(den_walk.save_branch, form)
    back = _walk_back(form)
    if not ok:
        return RedirectResponse(f"/den?sb=invalid&sb_err={quote(err[:300])}{back}#walk",
                                status_code=303)
    return RedirectResponse(f"/den?sb=saved{back}#walk", status_code=303)


@router.post("/den/sequence/branch/remove")
async def den_branch_remove(request: Request):
    """Owner-only: remove one of your branches and everything under it."""
    from starlette.concurrency import run_in_threadpool

    from .. import den_walk
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user.get("role") != "owner":
        return RedirectResponse("/den?sb=denied#walk", status_code=303)
    form = await request.form()
    n = await run_in_threadpool(den_walk.remove_branch, str(form.get("id") or ""))
    # −1 = the stored branches could not be read; nothing was written
    flag = ("removed" if n > 0 else
            "invalid&sb_err=" + quote(den_walk.READ_FAILED if n < 0
                                      else "no branch of yours with that id"))
    return RedirectResponse(f"/den?sb={flag}{_walk_back(form)}#walk", status_code=303)


@router.post("/den/valuation/clear")
async def den_valuation_clear(request: Request):
    """Owner-only: forget one stored target. Nothing else changes. The
    settings write runs in the threadpool (async route, blocking store)."""
    from starlette.concurrency import run_in_threadpool

    from .. import valuation_view as vv
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user.get("role") != "owner":
        return RedirectResponse("/den?val=denied#valuation", status_code=303)
    form = await request.form()
    ticker = vv.normalise_symbol(str(form.get("ticker") or ""))
    stored = True
    if ticker:
        stored = await run_in_threadpool(vv.clear_target, ticker)   # row S44 review: read back
    return RedirectResponse("/den?val=" + ("cleared" if stored else "clear_memory") + "#valuation",
                            status_code=303)


@router.post("/den/sandbox/clear")
async def den_sandbox_clear(request: Request):
    """Owner-only: forget the draft (the sandbox refills from the live
    numbers). Nothing in the live Config changes."""
    user = auth.current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user.get("role") != "owner":
        return RedirectResponse("/den?draft=denied#sandbox", status_code=303)
    LAST_DRAFT.clear()
    try:
        keys = [k["name"] for k in SANDBOX_KNOBS] + ["symbols", "ts"]
        db.unset_settings_keys(keys, doc_id=DRAFT_DOC_ID)
    except Exception:
        log.exception("den: draft clear failed")
    return RedirectResponse("/den?draft=cleared#sandbox", status_code=303)
