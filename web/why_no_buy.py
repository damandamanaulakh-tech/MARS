"""WHY NO BUY — the owner's 2026-10-21 ask: "why there is no pop for gates
or book, how do i know its blocked".

Pure functions. The rotation (web/scheduler._run_category_rotation) records
one entry per category pass in `portfolio.rotation_report` and journals ONE
ROTATION_SUMMARY line (pushed to the phone); the dashboard card reads the
record back. Nothing here buys, sells or gates — it only says what the
engine did and what stopped it, in the engine's own words.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import datetime
from typing import Any, Optional

from trading import category_budget as cb

# Journal actions written INSIDE a category pass that explain a refusal.
BLOCK_ACTIONS = (
    "BREADTH_BLOCKED", "CATEGORY_BUDGET_FULL", "MEASURED_KELLY_BLOCKED",
    "MEASURED_KELLY_NO_EDGE",
    "INTRADAY_ENTRIES_OFF",
    "CONSECUTIVE_LOSS_HALT", "KILL_SWITCH_SCAN", "OCEAN_BLOCKED",
    "SCAN_COVERAGE_SHORT", "MULTI_FORMULA_BLOCKED",
    "ROTATION_NOTHING_TO_FUND", "CORRECTION_BRAKE_OFF",
)

# Plain words for the engine's skip reasons (first token of `reason`).
REASON_WORDS = {
    "candle_wait_no_pattern": "waiting for a candle pattern",
    "candle_wait_insufficient_bars": "too few bars for the candle check",
    "already_held": "already held",
    "category_budget_full": "share full",
    "intraday_entries_off": "intraday entries switched off",
    "liquidity_rupee_vol": "turnover under the ₹5 Cr bar",
    "liquidity_spread": "spread too wide",
    "measured_kelly_no_edge": "Kelly check: no edge in the record",
    "consecutive_loss_halt": "daily loss halt",
    "qty_zero": "size came out zero",
    "reserve_breached": "regime cash reserve",
    "portfolio_heat_cap": "portfolio heat cap",
    "sector_cap": "sector cap",
    "sector_capital_cap": "sector capital cap",
    "correlation_gate": "too correlated with a held name",
    "timing_not_ok": "entry timing not met",
    "insufficient_cash": "not enough cash",
    "blocklisted": "blocklisted",
    "settings_not_read": "your stored settings not read yet",
    "new_strategy": "your New strategy limit",
    "volume_spike": "no volume jump",
    "correlated": "too correlated with a held name",
    "blackout": "results or another event of its own near",
    "halt_pre": "an event for the whole market near",
    "market_": "market closed",
    "below_min_value": "under the smallest size of a trade",
    "sector_exposure_cap": "sector capital cap",
    "costs_cash_short": "not enough cash with the charges",
    "no_headroom": "no cash left for it",
    "no_estimated_edge": "score at the floor: size zero",
    "ocean_reserve_full": "Ocean's money in use",
    "kill_switch": "daily loss rule",
    "drawdown_": "drawdown stop on new buys",
    "stale_data": "stored prices too old",
    "quote_": "no live price",
    "throttle_zero_qty": "size cut to zero",
    "nifty_chop": "Nifty without a trend",
    "intraday_entry_deadline": "after the last Intraday buy time",
    "portfolio_marks_incomplete": "a holding without a price",
    "liquidity_insufficient": "too few stored days",
    "liquidity_stuck": "stuck at its price limit",
}

BLOCK_WORDS = {
    "BREADTH_BLOCKED": "breadth band",
    "CATEGORY_BUDGET_FULL": "share full",
    "MEASURED_KELLY_BLOCKED": "Kelly check: no edge",
    "MEASURED_KELLY_NO_EDGE": "Kelly check: no edge, sizes capped at the minimum",
    "INTRADAY_ENTRIES_OFF": "Intraday entries switched off — picks shown, none bought",
    "CONSECUTIVE_LOSS_HALT": "daily loss halt",
    "KILL_SWITCH_SCAN": "kill switch",
    "OCEAN_BLOCKED": "Ocean rail",
    "SCAN_COVERAGE_SHORT": "scan coverage short",
    "MULTI_FORMULA_BLOCKED": "outside-formula gate",
    "ROTATION_NOTHING_TO_FUND": "rotation found nothing to fund",
    "CORRECTION_BRAKE_OFF": "correction brake off (info)",
}

KEEP_ROTATIONS = 4
# reasons that carry a name, a date or an amount: one kind each, not one per stock
KINDS = ("correlated", "blackout", "halt_pre")


def _kind(reason) -> str:
    first = str(reason or "").split(" ")[0][:40]
    return next((k for k in KINDS if first.startswith(k)), first)


def closed_count(rec: dict) -> int:
    """The picks of a look-only pass: the engine empties the list when the market is closed."""
    return sum(int(n) for r, n in rec.get("skipped") or [] if str(r).startswith("market_"))


def reason_words(reason: str) -> str:
    key = str(reason or "").split(" ")[0][:40]
    for k, w in REASON_WORDS.items():
        if key.startswith(k):
            return w
    return key.replace("_", " ") or "refused"


def pass_record(mode: str, res: Any, journal_since: list, floor: float,
                breadth: Optional[dict], now: Optional[datetime] = None) -> dict:
    """One category pass, counted from the engine's own ScanResult."""
    now = now or datetime.utcnow()
    ranked = list(getattr(res, "ranked", None) or [])
    picks = list(getattr(res, "picks", None) or [])
    opened = list(getattr(res, "opened", None) or [])
    skipped = list(getattr(res, "skipped", None) or [])
    above, at_floor = 0, set()
    for r in ranked:
        sc = r.get("score") if isinstance(r, dict) else None
        try:
            if sc is not None and float(sc) >= float(floor):
                above += 1
                at_floor.add(r.get("ticker"))
        except (TypeError, ValueError):
            pass
    names = []
    for o in opened:
        names.append(o.get("ticker") if isinstance(o, dict) else str(o))
    refused = [s for s in skipped if isinstance(s, dict)]
    reasons = Counter(_kind(s.get("reason", "")) for s in refused)
    # at the floor, no pick and no reason of its own: timing, its own momentum, or a check of the whole market
    quiet = at_floor - {s.get("ticker") for s in refused} - {k.get("ticker") for k in picks if isinstance(k, dict)}
    blocks = [{"action": str(e.get("action")),
               "category": str(e.get("category") or mode),
               "why": str(e.get("why") or e.get("detail") or "")[:240]}
              for e in journal_since
              if isinstance(e, dict) and e.get("action") in BLOCK_ACTIONS]
    b = breadth or {}
    return {
        "mode": mode,
        "label": cb.LABELS.get(mode, mode),
        "ts": now.isoformat(),
        "scanned": len(ranked),
        "floor": float(floor or 0),
        "above_floor": above,
        "picks": len(picks),
        "opened": len(opened),
        "opened_names": names[:15],
        "skipped": [[k, n] for k, n in reasons.most_common(8)],
        "refused": len(refused), "quiet": len(quiet),
        "blocks": blocks[:6],
        # row A10: who was refused because the trade could not reach the smallest size
        "small": [{"ticker": s.get("ticker"), "score": s.get("score")} for s in skipped
                  if isinstance(s, dict) and str(s.get("reason", "")).startswith("below_min_value")][:20],
        "breadth": {"pct": b.get("pct"), "population": b.get("population"),
                    "sample": b.get("sample")} if b else {},
        "error": None,
    }


def failed_record(mode: str, err: str, now: Optional[datetime] = None) -> dict:
    now = now or datetime.utcnow()
    return {"mode": mode, "label": cb.LABELS.get(mode, mode), "ts": now.isoformat(),
            "scanned": 0, "floor": 0.0, "above_floor": 0, "picks": 0, "opened": 0,
            "opened_names": [], "skipped": [], "blocks": [], "breadth": {},
            "error": str(err)[:160]}


def stopped_by(rec: dict) -> str:
    """One plain sentence per category: what it did, or what stopped it."""
    if rec.get("error"):
        return f"scan failed: {rec['error']}"
    if rec.get("opened"):
        return f"bought {rec['opened']}"
    blocks = [b for b in (rec.get("blocks") or []) if b.get("action") != "CORRECTION_BRAKE_OFF"]
    if blocks:
        b = blocks[0]
        word = BLOCK_WORDS.get(b["action"], b["action"].lower().replace("_", " "))
        category = b.get("category")
        if category and category != rec.get("mode"):
            # Ocean is evaluated within a strategy pass. Keep its refusal
            # distinct from a block on the pass's own allocation.
            word = f"{cb.LABELS.get(category, category)}: {word}"
        why = (b.get("why") or "").strip()
        return f"{word}" + (f" — {why[:140]}" if why else "")
    scanned = int(rec.get("scanned") or 0)
    above = int(rec.get("above_floor") or 0)
    floor = rec.get("floor") or 0
    # stocks above the floor that never became a pick for a reason of their own
    before = {k: sum(int(n) for r, n in rec.get("skipped") or [] if str(r).startswith(k)) for k in ("new_strategy", "volume_spike")}
    said = [text for n, text in ((before["new_strategy"], f"{before['new_strategy']} refused by your New strategy limits"),
                                 (before["volume_spike"], f"{before['volume_spike']} without the volume jump it needs")) if n]
    if int(rec.get("picks") or 0) == 0 and closed_count(rec):
        return f"{closed_count(rec)} picks, none bought: the market was closed"
    if int(rec.get("picks") or 0) == 0:
        if above == 0:
            return f"no name cleared the floor {floor:g} ({scanned} scanned)"
        if said:
            rest = above - sum(before.values())
            return f"{above} above the floor {floor:g}: " + ", ".join(said + ([f"{rest} did not pass the other checks"] if rest > 0 else []))
        return (f"{above} above the floor {floor:g} but none passed momentum, "
                f"timing or liquidity")
    parts = [f"{reason_words(k)} {n}" for k, n in rec.get("skipped") or [] if not str(k).startswith(tuple(before))][:3]
    return (f"{rec.get('picks')} picks refused: " + ", ".join(parts) if parts else f"{rec.get('picks')} picks, none opened") + (f"; besides, {', '.join(said)}" if said else "")


def summary_text(rot: dict) -> str:
    """The phone line: one sentence per category."""
    total = int(rot.get("opened_total") or 0)
    head = f"{rot.get('where', '?')} rotation: {'NO BUYS' if total == 0 else f'{total} buys'}."
    parts = []
    # Ocean has a cash share but no separate scheduled strategy pass.
    for m in rot.get("order") or list(cb.OWNER_SEGMENTS):
        rec = (rot.get("passes") or {}).get(m)
        if not rec:
            parts.append(f"{cb.LABELS.get(m, m)}: not run")
            continue
        parts.append(f"{rec.get('label', m)}: {stopped_by(rec)}")
    return (head + " " + "; ".join(parts))[:900]


def add_rotation(report: Optional[dict], rot: dict) -> dict:
    """Newest first, bounded."""
    old = list((report or {}).get("rotations") or [])
    if rot.get("run_id"):
        old = [r for r in old if r.get("run_id") != rot["run_id"]]
    return {**(report or {}), "rotations": ([deepcopy(rot)] + old)[:KEEP_ROTATIONS]}


def latest_passes(portfolio) -> list:
    """[(segment, record of its newest pass)], the running rotation first."""
    report = getattr(portfolio, "rotation_report", None) or {}
    runs = [r for r in [report.get("active"), *(report.get("rotations") or [])] if isinstance(r, dict) and r.get("passes")]
    got = ((m, next((r["passes"][m] for r in runs if r["passes"].get(m)), None)) for m in cb.OWNER_SEGMENTS)
    return [(m, rec) for m, rec in got if rec is not None]


def too_small(portfolio, limit: float) -> dict:
    """Row A10: per segment, the picks its latest pass refused as too small, for /risk. A
    pass recorded before the names were kept shows its count only."""
    rows = []
    for m, rec in latest_passes(portfolio):
        n = sum(int(k[1]) for k in rec.get("skipped") or [] if str(k[0]).startswith("below_min_value"))
        names = rec.get("small") or []
        rows.append({"label": rec.get("label") or cb.LABELS.get(m, m), "at": rec.get("ts"), "n": max(n, len(names)), "names": names, "picks": rec.get("picks") or 0, "error": rec.get("error")})
    return {"rows": rows, "limit": limit}


def card(portfolio, cfg, today_iso: str) -> dict:
    """What the dashboard shows. Reads the stored record only."""
    report = getattr(portfolio, "rotation_report", None) or {}
    rots = [r for r in (report.get("rotations") or []) if r.get("date") == today_iso]
    active = report.get("active") or {}
    if active.get("date") == today_iso:
        rots = [active] + [r for r in rots if r.get("run_id") != active.get("run_id")]
    latest = rots[0] if rots else None
    rows = []
    if latest:
        for m in latest.get("order") or list(cb.OWNER_SEGMENTS):
            rec = (latest.get("passes") or {}).get(m)
            if not rec:
                rows.append({"mode": m, "label": cb.LABELS.get(m, m), "scanned": 0,
                             "floor": 0, "above_floor": 0, "picks": 0, "opened": 0,
                             "opened_names": [], "stopped_by": "not run (rotation cut short)",
                             "blocks": []})
                continue
            rows.append({**rec, "stopped_by": stopped_by(rec)})
    book = []
    bt = getattr(portfolio, "breadth_today", None) or {}
    if bt.get("pct") is not None:
        lo = float(getattr(cfg, "breadth_block_low", 0.40) or 0.40) * 100
        hi = float(getattr(cfg, "breadth_block_high", 0.65) or 0.65) * 100
        pct = float(bt["pct"]) * 100
        inside = lo <= pct < hi
        book.append(f"Breadth {pct:.1f}% ({bt.get('population') or 'scan'} panel, "
                    f"{bt.get('sample') or '?'} names) — "
                    + (f"INSIDE the {lo:.0f}-{hi:.0f}% band = every category blocked"
                       if inside else f"outside the {lo:.0f}-{hi:.0f}% band = buyable"))
    # Row S10 part 1: a latch stored earlier today means nothing once the
    # owner's order has switched the daily rule off - buys go through.
    from trading.risk import kill_switch_enabled
    if getattr(portfolio, "risk_day_killed", False) and kill_switch_enabled(cfg):
        book.append("Kill switch tripped today — no entries until tomorrow")
    lc = int(getattr(portfolio, "loss_count", 0) or 0)
    if lc:
        book.append(f"Losing exits counted today: {lc} (the daily loss halt stops entries at "
                    f"max(2, 10% of open + lost))")
    for e in reversed(list(getattr(portfolio, "decision_journal", None) or [])[-400:]):
        act = e.get("action")
        if act in ("MEASURED_KELLY_BLOCKED", "MEASURED_KELLY_NO_EDGE") and str(e.get("ts", ""))[:10] == today_iso:
            # Say which policy ran: a refusal and a size cap are different
            # facts and must never read the same (owner 2026-11-27).
            lead = ("Kelly check blocked momentum"
                    if act == "MEASURED_KELLY_BLOCKED"
                    else "Kelly check found no edge — momentum entries capped "
                         "at the minimum ticket, not refused")
            book.append(f"{lead}: {str(e.get('why', ''))[:200]}")
            break
    note = ""
    if latest and latest.get("status") != "complete":
        status = latest.get("status", "unknown")
        note = ("Progress save not acknowledged — rotation stopped; retry is required."
                if status == "save_failed" else
                f"Rotation {status}: pending or failed categories are not complete; "
                "a stopped process needs catch-up. No completed Momentum pass means its gate result is unknown.")
    elif latest and latest.get("phase") == "look_only":
        note = "Look-only rotation outside market hours; a live rotation is still required."
    if not latest:
        note = ("No rotation recorded today — the 09:20 / 14:30 chain has not run on this "
                "process (asleep, killed, or before the slot). The journal (Reports CSV) is "
                "the record. A single-mode scan does not prove a completed daily rotation.")
    return {"rotation": latest, "rows": rows, "book": book, "note": note,
            "last_scan": getattr(portfolio, "last_scan", None),
            "momentum_completed": report.get("momentum_completed"),
            "earlier": [{"where": r.get("where"), "opened_total": r.get("opened_total")}
                        for r in rots[1:]]}
