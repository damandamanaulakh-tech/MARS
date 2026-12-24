"""Open positions + closed trades pages."""

from __future__ import annotations

from urllib.parse import quote
import logging
import math
from datetime import datetime

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import auth, market_gate, nse_files, price_labels, sector_labels, state
from ..templating import templates
from trading import corporate_actions, decision_evidence as de, quote_evidence as qe
from trading.paper import PaperPosition
from trading import category_budget as category_budgets
from trading.intraday_recovery import view as intraday_close_view


log = logging.getLogger(__name__)
router = APIRouter()


# Friendly category labels for the position's entry mode.
_MODE_LABEL = {
    "intraday":          "Intraday",
    "short":             "Short",
    "swing":             "Swing",
    "positional":        "Positional",
    "ocean":             "Ocean",
    "nifty200_momentum": "Momentum",
}


# Owner ask 2026-10-12 (item 38): "it shows orange triangle - add meaning of
# that like star". Every marker the page can print, in one place, each derived
# from a REAL stored field (PaperPosition.tags / custom_levels, the decay
# watch computed from the journal's HOLD scores, and the DANGER_TIGHTEN journal
# line the danger layer writes when it moves a stop). The template renders the
# legend from this list and the row markers from the same keys, so a marker
# can never appear on a row without a line in the legend.
MARKERS = (
    {"key": "decay", "icon": "⚠", "label": "DECAY",
     "meaning": ("score has fallen to within 5 points of its own category's "
                 "score-decay exit floor — the engine may sell it on a later "
                 "pass (never an owner pick or an Ocean position: the decay "
                 "exit does not apply to those)")},
    {"key": "owner_pick", "icon": "⭐", "label": "OWNER PICK",
     "meaning": ("you bought it (BUY button, order ticket, or the Buy Desk before 3 Dec 2026) — the "
                 "score-decay exit never sells it; stop, target and trail still do")},
    {"key": "buy_desk", "icon": "🛒", "label": "BUY DESK",
     "meaning": "opened by the Buy Desk batch on /scan (the desk was removed on 3 Dec 2026; its positions stay)"},
    {"key": "ocean", "icon": "🌊", "label": "OCEAN",
     "meaning": ("opened by the Ocean dip engine (its own ticket size and "
                 "8-slot cap; exempt from the decay exit)")},
    {"key": "danger", "icon": "⚡", "label": "DANGER-TIGHTENED",
     "meaning": ("a verified danger tripwire fired on this name and the stop "
                 "was pulled up under the live price (by a leash never narrower "
                 "than this position's own entry stop) — it is never loosened "
                 "again")},
    {"key": "custom", "icon": "✍", "label": "HAND-SET LEVELS",
     "meaning": ("stop/target typed by you on the order ticket (or a danger "
                 "tightening older than the in-memory journal) — the boot "
                 "retag leaves them alone")},
)
_MARKER_BY_KEY = {m["key"]: m for m in MARKERS}

# These tags are written by entry/import paths and carry engine policy or
# provenance. Notes may edit descriptive tags, never fabricate/remove these.
_SYSTEM_POSITION_TAGS = frozenset({
    "ocean", "owner_pick", "buy_desk", "manual_import",
    "seed_june_2026", "real_holding",
})


def _entry_day(entry_date):
    """The calendar day a position was opened. `entry_date` is a datetime on
    every engine-opened position; a hand-fed fixture or an old manual row can
    carry a bare `date` (it has no .date()), so both are accepted. None when
    the field is unreadable — the page then prints a dash, never a 0."""
    if entry_date is None:
        return None
    if hasattr(entry_date, "date") and callable(entry_date.date):
        try:
            return entry_date.date()
        except Exception:
            return None
    try:
        from datetime import date as _date
        if isinstance(entry_date, _date):
            return entry_date
    except Exception:
        pass
    return None


def _today_ist():
    """Today in IST — the days-held ruler. The engine keeps naive UTC clocks
    (datetime.utcnow()); a UTC `today` would read one day short for the
    first 5h30 of every IST day."""
    from trading.calendars import _ist_now
    return _ist_now().date()


def _decay_floor_for(pos, cfg, cache: dict) -> float:
    """The score-decay floor the exit pass ACTUALLY judges this position on.

    engine._exit_cfg hands check_exit a copy of the config with the
    position's OWN mode preset applied (audit F-6, 2026-10-02) — momentum and
    positional sell below 40, intraday/short/swing below 45. The page used the
    live config's floor for every row, so a swing holding read against
    momentum's 40 and the DECAY flag came 5 points late. Same rule as
    engine.mode_cfg: blank legacy mode = momentum, an unknown mode falls to
    the swing preset (modes.get_preset), owner per-mode edits included.
    One copy per mode, cached for the request."""
    mode = getattr(pos, "mode", "") or "nifty200_momentum"
    if mode not in cache:
        try:
            if mode == getattr(cfg, "mode", ""):
                floor = cfg.score_decay_exit
            else:
                import copy
                c = copy.copy(cfg)
                c.mode = mode
                c.apply_mode_preset()
                floor = c.score_decay_exit
            cache[mode] = float(floor)
        except Exception:
            cache[mode] = float(getattr(cfg, "score_decay_exit", 45.0))
    return cache[mode]


def _split_waiting(pos) -> str:
    """Why a sale at a new-basis price waits: 'split_beyond' when the announced ratio
    does not explain that price (row S7 part 2), else 'split_waiting' (row S20)."""
    recs = (getattr(pos, "ca_pending", None) or {}).values()
    return "split_beyond" if any(isinstance(r, dict) and r.get("beyond") and r.get("state") != "expired" for r in recs) else "split_waiting"


def _ca_check_rows(pos) -> list:
    """Row S20: the splits/bonuses on this holding the price check has not
    applied - waiting for a price, held because the price did not move by the
    ratio, held as a likely duplicate of one applied, ruled out, or closed as
    that duplicate."""
    from trading.corporate_actions import UNPRICED_CHECKS, unproven_old_price
    out = []
    for key, rec in sorted((getattr(pos, "ca_pending", None) or {}).items()):
        if not isinstance(rec, dict) or rec.get("covered"):
            continue                    # covered: a day inside a ratio read from Upstox, shown on its own record
        state = rec.get("state")
        if (state == "applied" and rec.get("check") in UNPRICED_CHECKS and not rec.get("proven_at")
                and unproven_old_price(rec, rec.get("ref_price"))):
            # row S21: applied on the company's ratio, no price on the new
            # basis seen yet - the old price is held out; 'suspect' once two
            # different prices traded on the old basis after the ex-date
            state = "suspect" if rec.get("suspect_at") else "unproven"
        elif state not in ("waiting", "unconfirmed", "duplicate", "expired", "duplicate_closed"):
            continue
        if rec.get("beyond") and state in ("waiting", "unconfirmed", "duplicate"):
            state = "beyond"            # row S7 part 2: the price moved by much more than the announced ratio
        last = rec.get("last") or {}
        out.append({"key": key, "state": state, "subject": rec.get("subject") or key,
                    "ex_date": rec.get("ex_date"), "ratio": rec.get("ratio"),
                    "ref_price": last.get("ref_price", rec.get("ref_price")),
                    "ref_day": last.get("ref_day", rec.get("ref_day")),
                    "quote": last.get("quote")})
    return out


def _history_basis_rows(p, pos) -> list:
    """Row S22: what the app did with this holding's stored price history
    across a split/bonus - restated with the company's ratio, or paused
    because the share basis of some stored days cannot be told."""
    from trading.history_basis import REASON_TEXT, paused_text
    out = []
    states = ((getattr(p, "history_basis", None) or {}).get("state") or {})
    for key, rec in sorted(states.items()):
        if not isinstance(rec, dict) or rec.get("ticker") != pos.ticker:
            continue
        if rec.get("state") not in ("restated", "undecided"):
            continue
        paused = list(rec.get("paused") or [])
        out.append({"key": key, "state": rec["state"], "ex_date": rec.get("ex_date"),
                    "ratio": rec.get("ratio"), "bars": rec.get("bars"),
                    "first": rec.get("first"), "last": rec.get("last"),
                    "paused": paused, "paused_text": paused_text(paused),
                    "carried": rec.get("carried", True) is not False,
                    "stored": bool(rec.get("stored")),
                    "since": str(rec.get("since") or "")[:10],
                    "reason": REASON_TEXT.get(rec.get("reason"), rec.get("reason") or "")})
    return out


def _target_source(pos) -> dict:
    """Where THIS position's target came from (item 19, owner order
    2026-10-21), read from its stored val_target only: the valuation base
    (at entry or re-targeted), a hand-typed level, k x ATR with the reason
    no valuation applied, or a position opened before item 19."""
    vt = getattr(pos, "val_target", None) or {}
    src = vt.get("source") or ""
    out = {"kind": "legacy", "base": None, "asof": "", "verdict": "",
           "retarget_date": "", "exit_due": False, "remark_month": "",
           "remark_target": None, "reason": "", "stale_actions": [],
           "suspect_actions": []}
    if src in ("valuation", "retarget"):
        rows = vt.get("remarks") or []
        last = rows[-1] if rows else {}
        try:
            # a split / bonus this target's anchors were never restated for
            # (positions adjusted before 2026-11-30): the engine no longer
            # re-marks it, and the row has to say so
            from trading.corporate_actions import (val_target_suspect,
                                                   val_target_unrestated)
            stale = list(val_target_unrestated(pos))
            # set right after a split from a valuation dated before it: may
            # be on either basis - still re-marked, shown for a look
            suspect = list(val_target_suspect(pos))
        except Exception:
            stale, suspect = [], []
        out.update({"kind": src, "base": vt.get("base"),
                    "asof": str(vt.get("asof") or ""), "verdict": vt.get("verdict") or "",
                    "retarget_date": vt.get("retarget_date") or "",
                    "exit_due": bool(vt.get("exit_due")),
                    "remark_month": last.get("month") or "",
                    "remark_target": last.get("target"),
                    "stale_actions": stale, "suspect_actions": suspect})
    elif src == "owner":
        out.update({"kind": "owner", "reason": vt.get("reason") or ""})
    elif src == "k_atr":
        out.update({"kind": "k_atr", "reason": vt.get("reason") or ""})
    return out


def _decay_exempt(pos) -> bool:
    """exits.check_exit never sells an owner pick or an Ocean position on
    score decay (audit A4 2026-08-09, F-2 2026-10-02)."""
    tags = getattr(pos, "tags", None) or []
    return "owner_pick" in tags or "ocean" in tags


def _row_markers(pos, decay_watch: bool, danger_tightened: bool) -> list:
    """Which MARKERS apply to this position, from its stored fields only."""
    tags = set(getattr(pos, "tags", []) or [])
    keys = []
    if decay_watch:
        keys.append("decay")
    if "owner_pick" in tags:
        keys.append("owner_pick")
    if "buy_desk" in tags:
        keys.append("buy_desk")
    if "ocean" in tags:
        keys.append("ocean")
    if getattr(pos, "custom_levels", False):
        # One stored flag, two real causes: the danger layer sets it when it
        # tightens a stop (and journals DANGER_TIGHTEN), the order ticket
        # sets it for hand-typed levels. The journal line decides which.
        keys.append("danger" if danger_tightened else "custom")
    return [_MARKER_BY_KEY[k] for k in keys]


@router.get("/positions", response_class=HTMLResponse)
def positions_view(
    request: Request, error: str | None = None,
    removed: str | None = None, closed_all: str | None = None,
    no_price: str | None = None, sold: str | None = None,
):
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    p = state.portfolio()
    cfg = state.cfg()

    tickers = [pos.ticker for pos in p.positions.values()]
    prices, quotes_live = state.marks(tickers)
    # row S20 (review of 15 Dec, round 2): a holding whose split/bonus is still
    # open is shown at its last price on its own basis, not at a price that
    # already shows the action (a false loss, a false 'stop met')
    prices = price_labels.own_basis(p, prices)

    # F4: latest journaled current_score per ticker (from HOLD entries) so we
    # can flag positions decaying toward the score-decay exit floor — each
    # position's OWN category floor (_decay_floor_for), as the exit pass reads.
    floor_cache: dict[str, float] = {}
    latest_score: dict[str, float] = {}
    # Piano detail row: the per-factor scores journaled at BUY time — the
    # position itself only stores the total, the journal has the breakdown.
    buy_components: dict[str, dict] = {}
    # Item 38: the danger layer journals DANGER_TIGHTEN when it pulls a stop
    # up (engine._danger_pass) — the only record that says WHY custom_levels
    # is True on a name the owner never touched.
    danger_tightened: set[str] = set()
    for e in reversed(p.decision_journal or []):
        t = e.get("ticker")
        if t and t not in latest_score and e.get("score_paused"):
            # row S22: the newest check had no score (the stored history is
            # not on one share basis yet) - an older number is not shown
            latest_score[t] = None
        elif t and t not in latest_score and e.get("current_score") is not None:
            try:
                latest_score[t] = (float(e["current_score"]), e.get("ts"))
            except (TypeError, ValueError):
                pass
        if (t and t not in buy_components and e.get("action") == "BUY"
                and e.get("components")):
            buy_components[t] = e["components"]
        if t and e.get("action") == "DANGER_TIGHTEN":
            danger_tightened.add(t)

    today = _today_ist()
    rows = []
    tot_invested = tot_value = 0.0
    sec_index = sector_labels.nse_index()
    # Row X2 part 2: each holding's own time limit (its segment's exit
    # settings, as the exit pass reads them) for the At-risk list.
    try:
        exit_cfg_of = state.engine()._exit_cfg
    except Exception:
        exit_cfg_of = None
    # Row U18: the engine's own reading of each stop, fetched ONCE (the engine
    # getter takes the state lock), and not at all with the switch off.
    soc_view_of = _stop_on_close_reader(cfg)
    for pos in p.positions.values():
        # Owner pick 2026-12-01 "Show only": the label stored at the buy (or
        # the app's map) as before; a name both leave "Unknown" shows NSE's
        # industry. Display only — the buying limits never read it.
        sec = sector_labels.label_for(pos.ticker, pos.sector,
                                      cfg.sector_map.get(pos.ticker),
                                      index=sec_index)
        mode = category_budgets.category_of(pos)
        category = _MODE_LABEL.get(mode, mode.replace("_", " ").title())
        # Use the stop/target snapshotted at entry; fall back to the live cfg
        # percentages for manual/legacy positions that never stored them.
        stop_price = getattr(pos, "stop_price", 0.0) or 0.0
        target_price = getattr(pos, "target_price", 0.0) or 0.0
        if stop_price <= 0:
            stop_price = pos.entry_price * (1 + cfg.stop_loss_pct)
        if target_price <= 0:
            target_price = pos.entry_price * (1 + cfg.take_profit_pct)
        # Per-row honesty (owner 2026-07-31): say whether THIS price is a live
        # quote or the entry-price fallback. A page-level "quotes live" flag hid
        # the fact that individual names could be showing their entry price.
        _live_px = prices.get(pos.ticker)
        available = bool(_live_px and _live_px > 0)
        quote_ev = qe.observation(prices, pos.ticker)
        ltp_is_live = qe.executable(prices, pos.ticker, live_only=True)
        label = price_labels.of(pos, prices)
        ltp = label["price"]
        invested = pos.qty * pos.entry_price
        value = pos.qty * ltp
        pnl = value - invested
        pnl_pct = (ltp / pos.entry_price - 1) * 100 if pos.entry_price else 0.0
        tot_invested += invested
        tot_value += value
        # Row X2 review (7 Dec): a score journaled before this position was
        # bought belongs to an earlier holding of the same name - not used.
        cur_score = _score_since_entry(latest_score.get(pos.ticker), pos.entry_date)
        decay_floor = _decay_floor_for(pos, cfg, floor_cache)
        decay_watch = cur_score is not None and cur_score <= decay_floor + 5
        # Item 38: days held = today (IST) minus the entry DAY. A future-dated
        # entry (clock skew, a typo on the manual form) reads 0, never negative.
        entry_day = _entry_day(pos.entry_date)
        days_held = (max((today - entry_day).days, 0)
                     if entry_day is not None else None)
        # Row U18: how the exit pass judges this holding's stop right now.
        soc_seen, soc_info = _stop_on_close_for(pos, cfg, exit_cfg_of, soc_view_of)
        rows.append({
            "ticker": pos.ticker,
            "category": category,
            "intraday_close": intraday_close_view(pos, datetime.utcnow()),
            "qty": pos.qty,
            "entry_date": pos.entry_date.strftime("%Y-%m-%d"),
            "days_held": days_held,
            "markers": _row_markers(pos, decay_watch,
                                    pos.ticker in danger_tightened),
            "entry_price": pos.entry_price,
            "max_hold_days": _max_hold_days(pos, cfg, exit_cfg_of),
            "mode": getattr(pos, "mode", "") or "",
            "trail_level": _trail_level(pos, ltp if available else None, cur_score,
                                        cfg, exit_cfg_of),
            "rule_due": _rule_due(pos, ltp if available else None, cur_score, cfg, exit_cfg_of,
                                  seen=soc_seen),
            "stop_on_close": soc_info,
            "stop_overdue": _overdue_for(pos, cfg, exit_cfg_of),
            "price_kind": _price_kind(quote_ev, ltp_is_live,
                                      qe.executable(prices, pos.ticker) if available else False),
            "ltp": ltp,
            "ltp_live": ltp_is_live,
            "ltp_available": available,
            "price_label": label,
            "quote_evidence": quote_ev,
            "trade_id": (getattr(pos, "trade_evidence", {}) or {}).get("trade_id"),
            "value": value,
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "current_score": cur_score,
            "decay_watch": decay_watch,
            "decay_floor": decay_floor,
            "decay_exempt": _decay_exempt(pos),
            "target_price": target_price,
            "target_src": _target_source(pos),
            "ca_check": _ca_check_rows(pos),
            "history_basis": _history_basis_rows(p, pos),
            "stop_price": stop_price,
            "to_target_pct": (target_price / ltp - 1) * 100 if ltp else 0.0,
            "to_stop_pct": (stop_price / ltp - 1) * 100 if ltp else 0.0,
            "peak_price": getattr(pos, "peak_price", pos.entry_price),
            "sector": sec["label"],
            "sector_source": sec["source"],
            "sector_note": sec["note"],
            "entry_score": pos.entry_score,
            "components": buy_components.get(pos.ticker) or {},
            "reasoning": pos.reasoning,
            "entry_notes": getattr(pos, "entry_notes", "") or "",
            "tags": getattr(pos, "tags", []) or [],
            "editable_tags": [t for t in (getattr(pos, "tags", []) or [])
                              if t not in _SYSTEM_POSITION_TAGS],
            "system_tags": [t for t in (getattr(pos, "tags", []) or [])
                            if t in _SYSTEM_POSITION_TAGS],
        })
    rows.sort(key=lambda r: -r["value"])
    held_days = [r["days_held"] for r in rows if r["days_held"] is not None]
    totals = {
        "invested": tot_invested,
        "value": tot_value,
        "pnl": tot_value - tot_invested,
        "pnl_pct": ((tot_value / tot_invested - 1) * 100) if tot_invested else 0.0,
        # Item 38: the totals row says how many names and how long, on average,
        # they have been held. Average over the rows that HAVE a readable
        # entry day; None when none do (prints a dash, not a fake 0).
        "count": len(rows),
        "avg_days_held": (sum(held_days) / len(held_days)) if held_days else None,
    }
    # Legend = every marker the code can print, with how many rows carry it
    # today (0 stays listed, dimmed — the owner learns the vocabulary before
    # the marker turns up, which is the whole point of item 38).
    legend = []
    for m in MARKERS:
        n = sum(1 for r in rows if any(x["key"] == m["key"] for x in r["markers"]))
        legend.append({**m, "count": n})

    return templates.TemplateResponse(
        request, "positions.html",
        {
            "user": auth.current_user(request),
            "active": "positions",
            "rows": rows,
            "nse_tags": nse_files.tags_for([r["ticker"] for r in rows]),
            "legend": legend,
            "totals": totals,
            "quotes_live": quotes_live,
            "error": error,
            "removed": removed,
            "sold": sold,
            "closed_all": closed_all,
            "no_price": no_price,
            "quotes_age": state.marks_age(tickers),
            "segments": {segment: category_budgets.LABELS[segment]
                         for segment in category_budgets.OWNER_SEGMENTS},
            **_sector_event_context(p, cfg),
            "at_risk": _at_risk_context(rows),
        },
    )


def _max_hold_days(pos, cfg, exit_cfg_of):
    """The holding's own time limit in days (None when it cannot be read)."""
    try:
        days = (exit_cfg_of(pos, cfg) if exit_cfg_of else cfg).max_hold_days
        return int(days) if days is not None else None
    except Exception:
        return None


# Row X8: the owner's sale buttons read a price at most this old (seconds), so
# it is still within the 60 s fill limit when the sale is booked.
_OWNER_FILL_MAX_AGE = 30


def _overdue_for(pos, cfg, exit_cfg_of):
    """Row S5: the holding's own flag (trade_evidence["stop_overdue"], written
    by the exit pass with its STOP_OVERDUE line) while it still says what the
    next in-session check does (stop_watch.still_due): about the session that
    check judges, the holding in the book at that close, and the close still at
    or under the current stop - a stop lowered since, or restated by a split,
    or a newer close deciding, ends it. The mark, not the journal line: one
    exit pass over a large book writes more than the journal keeps in memory.
    Display only."""
    ev = getattr(pos, "trade_evidence", None) or {}
    mark = ev.get("stop_overdue") if isinstance(ev, dict) else None
    if not isinstance(mark, dict) or mark.get("close") is None:
        return None
    try:
        from trading.stop_watch import still_due
        xcfg = exit_cfg_of(pos, cfg) if exit_cfg_of else cfg
        if not still_due(pos, mark, datetime.utcnow(), xcfg):
            return None
        return {"date": mark.get("close_date"), "close": float(mark.get("close")),
                "stop": float(mark.get("stop"))}
    except Exception:
        return None


def _score_since_entry(entry, entry_date):
    """(score, journal ts) -> the score, or None when it was journaled before
    the position's entry (an earlier holding of the same name)."""
    if not entry:
        return None
    score, ts = entry
    try:
        when = qe.utc(ts) if ts else None
        if when is not None and when < qe.utc(entry_date):
            return None
    except Exception:
        pass
    return score


def _entry_score_comparable(pos) -> bool:
    """check_exit only compares an intraday score with its entry score when
    the entry was scored on the same 5-minute frame (engine.refresh)."""
    if getattr(pos, "mode", "") != "intraday":
        return True
    entry_bar = (((getattr(pos, "trade_evidence", None) or {}).get("entry") or {})
                 .get("bar") or {})
    return entry_bar.get("interval") == "5m" and entry_bar.get("status") == "ready"


def _stop_on_close_segments() -> list:
    """Row U18: the segments "stop judged on the close" covers while it is on
    (for a page that replays sales the old way to say so), else []."""
    try:
        from trading import stop_on_close as soc
        cfg = state.cfg()
        return list(soc.modes(cfg)) if soc.enabled(cfg) else []
    except Exception:
        return []


def _stop_on_close_reader(cfg):
    """Row U18: the engine's `_stop_on_close_view`, or None with the switch off
    (nothing to read, and no engine call) or when the engine cannot be had."""
    try:
        from trading import stop_on_close as soc
        if not soc.enabled(cfg):
            return None
        return state.engine()._stop_on_close_view
    except Exception:
        return None


def _stop_on_close_for(pos, cfg, exit_cfg_of, view_of):
    """Row U18: (the holding as the exit pass would judge its stop right now,
    info or None) - the engine's own view (trading/stop_on_close.py), so the
    page and the exit pass cannot disagree. (pos, None) with the switch off,
    for a holding the rule does not cover, or when it cannot be read. Display
    only."""
    if view_of is None:
        return pos, None
    try:
        xcfg = exit_cfg_of(pos, cfg) if exit_cfg_of else cfg
        return view_of(pos, xcfg, datetime.utcnow())
    except Exception:
        return pos, None


def _rule_due(pos, ltp, cur_score, cfg, exit_cfg_of, seen=None):
    """Row X2 review (7 Dec): which sale rule the exit pass would fire at this
    price - check_exit itself on a copy of the position (it moves the peak;
    the copy keeps the real one untouched), then the valuation target as the
    engine applies it. None = no rule met, or no price. Display only.
    `seen` (row U18) is the holding as the exit pass judges its stop now: in
    the day, with "stop judged on the close" on, its stop is the hard stop."""
    if not ltp:
        return None
    try:
        import copy as _copy
        from trading.exits import check_exit
        xcfg = exit_cfg_of(pos, cfg) if exit_cfg_of else cfg
        ctx = {"score_available": cur_score is not None,
               "entry_score_comparable": _entry_score_comparable(pos)}
        with de.capture(ctx):
            hit, reason = check_exit(_copy.copy(seen if seen is not None else pos), float(ltp),
                                     cur_score if cur_score is not None else pos.entry_score,
                                     xcfg, datetime.utcnow())
        if (reason != "STOP_LOSS"
                and (getattr(pos, "val_target", None) or {}).get("exit_due")
                and bool(getattr(cfg, "valuation_exit_enabled", True))
                and not getattr(xcfg, "disable_exits", False)):
            return "VAL_TARGET_DOWN"
        return reason if hit else None
    except Exception:
        return None


def _trail_level(pos, ltp, cur_score, cfg, exit_cfg_of):
    """Row X2 review (7 Dec): the price at which the holding's own trailing
    stop sells it (exit_levels.trail_level, the check_exit rule), for the At-risk
    advice. None when there is no price, the trail is not armed, or it cannot
    be read. Display only."""
    if not ltp:
        return None
    try:
        from trading.exit_levels import trail_level
        xcfg = exit_cfg_of(pos, cfg) if exit_cfg_of else cfg
        return trail_level(pos, ltp, cur_score, xcfg,
                           score_available=cur_score is not None,
                           entry_score_comparable=_entry_score_comparable(pos))
    except Exception:
        return None


def _price_kind(quote_ev, live, tradable=False) -> str:
    """live / delayed (a 1-minute candle the engine would trade on now) /
    delayed_expired (a candle it would not) / daily_close (yfinance close,
    never tradable) / unknown, for the At-risk card's wording."""
    if live:
        return "live"
    src = (quote_ev or {}).get("source")
    if src == "upstox_1min_delayed":
        return "delayed" if tradable else "delayed_expired"
    if src == "yf_close":
        return "daily_close"
    return "unknown"


def _at_risk_context(rows) -> dict:
    """Row X2 part 2 (owner 2 Dec): holdings below their buy price or near
    their stop, under Event watch. Display only; a broken panel hides, never
    takes the page down (the /positions 500 lesson)."""
    try:
        from ..at_risk import at_risk
        from trading.calendars import is_market_open
        return at_risk(rows, market_open=is_market_open())
    except Exception:
        log.exception("at-risk panel failed")
        return {"rows": [], "not_judged": [], "near_stop_pct": None, "time_exit_soon_days": None}


def _sector_event_context(p, cfg) -> dict:
    """Today's sector news alerts for the holdings page (owner pick C-narrow,
    2026-08-29). Display only — a broken panel hides, never takes the page
    down (the _panel() convention, and the /positions 500 lesson)."""
    try:
        from trading.sector_events import sector_alerts, unknown_feeds
        rows = (p.news_watch or {}).get("rows") or {}
        return {
            # Owner pick 2026-12-01 "Show only": grouped by cfg.sector_map as
            # before, then the label stored on the position, then NSE's
            # industry. The row tile keeps the stored label first, as before,
            # so the two differ only where both are real and differ (e.g. a
            # hand-typed "Defense" vs the map's "Capital Goods") - as before.
            "sector_alerts": sector_alerts(
                p.positions, rows,
                sector_labels.display_map(p.positions, cfg.sector_map)),
            "news_unknown": unknown_feeds(p.positions, rows),
            "news_asof": (p.news_watch or {}).get("ts", "")[:16],
        }
    except Exception:
        log.exception("sector event panel failed")
        return {"sector_alerts": [], "news_unknown": [], "news_asof": ""}


@router.get("/trades", response_class=HTMLResponse)
def trades_view(request: Request):
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    p = state.portfolio()
    cfg = state.cfg()
    from ..trade_performance import segment_label, segment_performance
    retained_trades = list(p.trades)
    performance = segment_performance(
        retained_trades, request.query_params.get("performance_period", "all"))

    starting_capital = cfg.starting_capital or 1.0
    # OWNER 2026-10-11 item 5: closed trades before 2026-09-15 IST live in
    # the Mongo archive (pre_mars), off this page by default. ?archive=1
    # shows them beside the live book, flagged; the live figures stay the
    # live book's own (the owner asked for the old record out of the way,
    # not out of existence).
    from .. import db
    from trading.paper import net_return_pct
    show_archive = request.query_params.get("archive") == "1"
    pre_mars_count = max(0, db.count_pre_mars("trades"))
    archived_rows: list = []
    if show_archive and pre_mars_count:
        from trading.paper import ClosedTrade
        for d in db.list_trades(include_pre_mars=True):
            if not d.get(db.PRE_MARS_FLAG):
                continue
            try:
                archived_rows.append(ClosedTrade.from_dict(
                    {k: v for k, v in d.items() if k != db.PRE_MARS_FLAG}))
            except Exception:                       # a malformed doc stays out
                continue
    rows = []
    for t in archived_rows + retained_trades:
        moved = (t.exit_price / t.entry_price - 1) * 100 if t.entry_price else 0
        hold = (t.exit_date.date() - t.entry_date.date()).days
        capital_used = t.qty * t.entry_price            # F9: rupees deployed
        pct_of_capital = capital_used / starting_capital * 100
        rows.append({
            "ticker": t.ticker,
            "qty": t.qty,
            "entry_date": t.entry_date.strftime("%Y-%m-%d"),
            "exit_date": t.exit_date.strftime("%Y-%m-%d"),
            "hold_days": hold,
            "entry_price": t.entry_price,
            "exit_price": t.exit_price,
            "capital_used": capital_used,
            "pct_of_capital": pct_of_capital,
            "net_pnl": t.net_pnl,
            "net_pct": net_return_pct(t), "moved": moved,
            "reason": t.reason,
            "reason_before": getattr(t, "reason_before", "") or "",
            "sector": t.sector,
            "pre_mars": t in archived_rows,
            "segment": segment_label(t),
            "trade_id": (getattr(t, "trade_evidence", {}) or {}).get("trade_id"),
        })

    wins = sum(1 for t in retained_trades if t.net_pnl > 0)
    losses = sum(1 for t in retained_trades if t.net_pnl < 0)
    total = len(retained_trades)
    win_rate = (wins / total * 100) if total else 0.0
    net_total = sum(t.net_pnl for t in retained_trades)
    # F9 + F19: gross profit vs gross loss so P&L reads next to win-rate
    gross_profit = sum(t.net_pnl for t in retained_trades if t.net_pnl > 0)
    gross_loss = sum(t.net_pnl for t in retained_trades if t.net_pnl < 0)
    total_capital_used = sum(r["capital_used"] for r in rows)
    net_pct_of_capital = net_total / starting_capital * 100
    # Audit M-10: once the book reaches the cap, older trades live in the
    # Mongo archive. Asked only then, so an ordinary render costs no query.
    from trading.paper import TRADES_DOC_CAP
    archived = 0
    if total >= TRADES_DOC_CAP:
        archived = db.count_archived_trades()

    # Owner 2026-10-21 ("BELS ... never go beyond 200, u r showing 49% loss
    # ... check all other"): ?audit=1 checks every fill against the public
    # Upstox candles for its day. Owner only — a viewer gets the normal page.
    audit = None
    audit_msg = _audit_messages(request)
    user = auth.current_user(request)
    if request.query_params.get("audit") == "1" and user and user.get("role") == "owner":
        audit = _run_trade_audit(p, cfg, db)
    # Owner 1 Dec 2026: every closed trade against its own exit rule, and
    # the losing Intraday trades listed for review. Reads the stored records
    # only (no network); owner only, like the price audit.
    trade_check = None
    if request.query_params.get("check") == "1" and user and user.get("role") == "owner":
        trade_check = _run_trade_check(p, db, total)

    from .. import new_strategy
    return templates.TemplateResponse(
        request, "trades.html",
        {
            "ns": new_strategy.page(request.query_params) if user and user.get("role") == "owner" else None,
            "ns_stop_on_close": _stop_on_close_segments(),
            "ns_said": request.query_params.get("ns_said", ""),
            "audit": audit,
            "trade_check": trade_check,
            "audit_msg": audit_msg,
            "flag_ok": "OK",
            "pre_mars_count": pre_mars_count,
            "show_archive": show_archive,
            "losses": losses,
            "gross_profit": gross_profit,
            "gross_loss": gross_loss,
            "total_capital_used": total_capital_used,
            "net_pct_of_capital": net_pct_of_capital,
            "starting_capital": starting_capital,
            "user": auth.current_user(request),
            "active": "trades",
            "rows": rows,
            "wins": wins,
            "total": total,
            "win_rate": win_rate,
            "net_total": net_total,
            "archived_trades": archived,
            "performance": performance,
            # owner order 2026-12-01: say when Intraday's record leaves out the
            # worst half of its losing trades (removed by that order)
            "intraday_removed": _intraday_removed(p),
        },
    )


@router.post("/trades/new-strategy/{what}")
async def new_strategy_change(request: Request, what: str):
    """Rows A20 / A21: 'Yes, use this' (the test is run again before anything is written),
    Undo and 'Store again'."""
    from starlette.concurrency import run_in_threadpool

    from .. import new_strategy
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    if what == "use":
        spec, error = new_strategy.parse(form)
        done, said = (await run_in_threadpool(new_strategy.use, spec)) if spec else (False, "bad")
    elif what == "undo":
        done, said = await run_in_threadpool(new_strategy.undo, str(form.get("id") or ""))
    elif what == "store":
        done, said = await run_in_threadpool(new_strategy.store_again)
    else:
        said = "bad"
    page = "/den" if form.get("back") == "den" else "/trades"
    return RedirectResponse(f"{page}?ns_said={said}#new-strategy", status_code=303)


def _run_trade_check(p, db, total: int) -> dict:
    """The exit-rule check + losing Intraday list over the live book's
    closed trades and, once the book reached its cap, the archived overflow
    (pre-MARS trades stay out, as on the rest of this page)."""
    from .. import exit_rule_check as erc
    from trading.paper import ClosedTrade, TRADES_DOC_CAP
    older, archive_note = [], ""
    if total >= TRADES_DOC_CAP:
        try:
            for d in db.list_trades() or []:
                try:
                    older.append(ClosedTrade.from_dict(
                        {k: v for k, v in d.items() if k != db.PRE_MARS_FLAG}))
                except Exception:                   # a malformed doc stays out
                    continue
        except Exception as e:                      # noqa: BLE001
            archive_note = f"archived trades could not be read ({type(e).__name__})"
    trades = older + list(p.trades)
    try:
        removed = _intraday_removed(p)
        return {"rules": erc.check_all(trades),
                "intraday": erc.losing_intraday(trades, removed=removed),
                "n_archived": len(older), "archive_note": archive_note, "error": None}
    except Exception as e:                          # noqa: BLE001
        log.exception("trade check failed: %s", e)
        return {"rules": None, "intraday": None, "n_archived": len(older),
                "archive_note": archive_note, "error": f"{type(e).__name__}: {e}"}


def _intraday_removed(p):
    """What the owner's 1 Dec removal took out of the Intraday record: the
    note stored with the removal list, else (list not stored yet) the stamp
    on the book, so the page never marks a second "worst half"."""
    meta = (getattr(p, "closed_history_policy", None) or {}).get("intraday_worst_half_removed")
    if meta:
        return meta
    stamp = getattr(p, "book_true_up", None) or {}
    if stamp.get("done"):
        sel = stamp.get("selection") or {}
        return {"n": sel.get("n", stamp.get("intraday_removed", 0)),
                "net_pnl": sel.get("net_pnl", stamp.get("intraday_removed_loss", 0.0)),
                "at": sel.get("at"), "done_at": stamp.get("at")}
    return None


def _audit_messages(request: Request) -> dict:
    """What the last POST /trades/correct did, carried on the redirect."""
    q = request.query_params
    out = {}
    if q.get("corrected") is not None:
        out["corrected"] = q.get("corrected")
        out["delta_cash"] = q.get("delta_cash") or "0"
    if q.get("refused"):
        out["refused"] = q.get("refused")
    if q.get("audit_error"):
        out["error"] = q.get("audit_error")
    return out


def _archived_trade_docs(db) -> list:
    """Every archived closed-trade doc (overflow + pre-MARS), for the audit.
    [] when Mongo is down — the live book is still checked."""
    try:
        # with the archive _id: it is the row id a correction updates by
        return list(db.list_trades(include_pre_mars=True, with_ids=True) or [])
    except Exception as e:                      # noqa: BLE001
        log.warning("archived trades unreadable for the audit: %s", e)
        return []


def _rotation_busy() -> bool:
    """A category rotation holds the box (~500 MiB on the 512 MB plan); the
    audit's candle fetch must not land on top of it (the OOM-kill class)."""
    try:
        from .. import scheduler
        return scheduler._ROTATION_LOCK.locked()
    except Exception:                           # noqa: BLE001
        return False


def _run_trade_audit(p, cfg, db, force: bool = False) -> dict:
    from .. import trade_audit
    try:
        return trade_audit.run_audit(p, _archived_trade_docs(db), cfg=cfg, force=force,
                                     busy=_rotation_busy)
    except Exception as e:                      # noqa: BLE001
        log.exception("trade audit failed: %s", e)
        return {"rows": [], "summary": None, "error": f"{type(e).__name__}: {e}",
                "budget_s": trade_audit.budget_s(), "elapsed_s": 0, "stopped": False,
                "tol_pct": trade_audit.TOL_PCT_DEFAULT, "tol_note": trade_audit.TOL_NOTE,
                "asof": ""}


@router.post("/trades/correct")
async def correct_trade_prices(request: Request):
    """Owner-only: rewrite the tapped trades' fills to the real Upstox candle
    prices (both sides unless side= limits it), recompute P&L through
    trade_costs, move cash by exactly the net delta, journal
    TRADE_PRICE_CORRECTED once per trade, save the book. Archived rows are
    updated in the Mongo `trades` archive as well. An unflagged id is refused
    unless force=1. Nothing happens without this tap."""
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return HTMLResponse("owner only", status_code=403)
    from urllib.parse import urlencode

    from starlette.concurrency import run_in_threadpool
    form = await request.form()
    ids = [v for v in form.getlist("id") if v]
    all_flagged = (form.get("all_flagged") or "") == "1"
    side = (form.get("side") or "").strip().upper()
    if side not in ("", "BUY", "SELL"):
        side = ""
    force = (form.get("force") or "") == "1"
    seen_asof = (form.get("ca_asof") or "").strip()     # row S36 review: the page's audit day
    # the audit read can fetch candles for up to the time budget: off the
    # event loop, so /healthz and every other page keep answering meanwhile
    q = await run_in_threadpool(_correct_trades, ids, all_flagged, side, force, seen_asof)
    return RedirectResponse("/trades?" + urlencode({"audit": "1", **q}) + "#audit",
                            status_code=303)


def _row_name(rid: str) -> str:
    """The ticker in an audit row id (closed: TICKER|…, open: POS|TICKER|…)."""
    parts = str(rid).split("|")
    return parts[1] if parts[0] == "POS" and len(parts) > 1 else parts[0]


def _correct_trades(ids: list, all_flagged: bool, side: str, force: bool,
                    seen_asof: str = "") -> dict:
    """Audit read + rewrite + save under trade_audit.APPLY_LOCK, so a double
    tap can never apply one correction twice. Returns the redirect params."""
    from .. import db, trade_audit
    p = state.portfolio()
    cfg = state.cfg()
    with trade_audit.APPLY_LOCK:
        result = _run_trade_audit(p, cfg, db)
        if result.get("error"):
            return {"audit_error": str(result["error"])[:200]}
        got = result.get("ca_asof") or {}
        now_asof = f"{got.get('day', '')}|{got.get('preopen') or ''}"
        if seen_asof and seen_asof != now_asof:
            # row S36 review: the page was read on another audit day (or the
            # other side of 09:15) - the rows it showed are not the ones now
            return {"audit_error": "the audit changed since you opened it (a new day or "
                                   "09:15 passed) - nothing was changed; reopen it and "
                                   "check again"}
        if all_flagged:
            # a row that needs the corporate-action record first is never
            # corrected on a guess; it stays flagged on the page
            ids = [r["id"] for r in result["rows"] if r["flagged"] and r.get("corrected")]
        if not ids:
            return {"audit_error": "nothing_selected"}
        # the rewrite itself waits for the book like every owner tap (S-6):
        # never mid exit pass, never beside the ex-date adjuster
        from trading.engine import _CA_LOCK
        from trading.modes import MODE_LOCK_WAIT_S, ModeBusy, holding_mode_lock
        try:
            with holding_mode_lock(timeout=MODE_LOCK_WAIT_S), _CA_LOCK:
                out = trade_audit.apply_corrections(
                    p, result, ids, cfg=cfg, side=side, force=force,
                    update_archived=db.update_trade_prices, now=datetime.utcnow())
                if out["done"]:
                    p.save()
        except ModeBusy:
            return {"audit_error": "a scan or exit pass holds the book — nothing was "
                                   "changed; tap again in a minute"}
    q = {"corrected": str(len(out["done"])), "delta_cash": f"{out['delta_cash']:.2f}"}
    refused = ", ".join(f"{_row_name(r['id'])}: {r['why']}" for r in out["refused"])
    if refused:
        q["refused"] = refused[:300]
    return q


@router.post("/positions/{ticker}/notes")
def update_notes(
    request: Request,
    ticker: str,
    entry_notes: str = Form(""),
    tags: str = Form(""),
):
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    from trading.modes import MODE_LOCK_WAIT_S, ModeBusy, holding_mode_lock
    try:
        # Read the current source tags after entry/exit work has finished;
        # a stale form never overwrites flags added while it was open.
        with holding_mode_lock(timeout=MODE_LOCK_WAIT_S):
            p = state.portfolio()
            pos = p.positions.get(ticker)
            if pos is None:
                return RedirectResponse("/positions?error=not_found", status_code=303)
            system_tags = [t for t in (getattr(pos, "tags", None) or [])
                           if t in _SYSTEM_POSITION_TAGS]
            user_tags = [t.strip() for t in tags.split(",") if t.strip()
                         and t.strip().casefold() not in _SYSTEM_POSITION_TAGS]
            pos.entry_notes = entry_notes.strip()
            pos.tags = system_tags + user_tags
            p.save()
    except ModeBusy:
        return RedirectResponse("/positions?error=scan_busy", status_code=303)
    return RedirectResponse("/positions", status_code=303)


# Row S12 (owner 8 Dec, "Sell anytime"): the owner's sale buttons do not wait
# for a running scan or exit pass. Each name is sold under the book lock after
# a re-check that it is still held; a name another pass sold first is skipped
# and reported, never an error page, and a multi-name sale always finishes
# with its journal line and save. Before any sale, today's split or bonus is
# applied to the holdings first, as every engine pass does (BLSE class).
_GONE = "position_gone"


def _owner_close(p, eng, ticker, price, reason, decision_of, now, expect_qty=None):
    """Sell one name for an owner button. Returns ("closed", None) or
    (outcome, why) with outcome in already_sold / no_fresh_price / left_open /
    changed. Never raises for a name; the book lock is held only for the
    re-check and the booking (no network inside it). `expect_qty`: the
    quantity the owner's page showed - a different one now (a split/bonus
    applied since, by any check) refuses a typed price ("changed")."""
    with p._lock:
        pos = p.positions.get(ticker)
        if pos is None:
            return "already_sold", "sold by another check before this one"
        if expect_qty is not None and int(pos.qty) != int(expect_qty):
            return "changed", f"quantity {expect_qty} on the page, {pos.qty} now"
        decision = decision_of(pos)
        try:
            with de.capture(decision):
                eng._close(ticker, float(price), reason, now)
        except ValueError as exc:
            why = str(exc)
            if why.startswith(_GONE):
                return "already_sold", "sold by another check before this one"
            if why.startswith("quote_stale_corporate_action"):
                # row S20: the price shows a split/bonus the holding does not
                # carry yet - or, on the day the price confirmed one, the price
                # is from before it
                if why.endswith((":applied_today", ":unproven")):
                    return "split_old_price", why
                return _split_waiting(pos), why
            if why.startswith("quote_stale"):
                return "no_fresh_price", why
            if why.startswith(("market_closed_at_booking", "intraday_market_closed")):
                if why.startswith("intraday_market_closed"):
                    # Round 3 (9 Dec): the booking check never ran for this
                    # refusal, so no MARKET_CLOSED_AT_BOOKING line exists - the
                    # held decision is the journal line.
                    de.journal_exit(p, decision, "held", why)
                return "market_closed", why             # row S13 (and an intraday holding's own refusal)
            return "left_open", why
    return "closed", None


def _absorb_first(eng, typed=""):
    """Apply today's split/bonus to held names before an owner sale - the
    same step every engine pass takes first. Returns the tickers it changed.
    Never raises; called before the book lock is taken. `typed` = the holding
    being sold at a typed price: an action still open is judged by its live
    price first (row S7 part 2)."""
    try:
        before = {t: len(getattr(pos, "ca_applied", None) or [])
                  for t, pos in list(eng.portfolio.positions.items())}
        eng._absorb_corporate_actions("owner_sale")
        if typed and corporate_actions.unresolved(eng.portfolio.positions.get(typed)):
            prices, _live = state.marks([typed], max_age=_OWNER_FILL_MAX_AGE)
            eng._absorb_corporate_actions("owner_sale_quote", prices, asked=[typed])
        return {t for t, pos in list(eng.portfolio.positions.items())
                if len(getattr(pos, "ca_applied", None) or []) > before.get(t, 0)}
    except Exception:                                   # noqa: BLE001
        log.exception("corporate-action adjuster failed before an owner sale")
        return set()


def _sold_today(p, ticker) -> bool:
    today = datetime.utcnow().date()
    for t in reversed(p.trades[-200:]):
        if t.ticker == ticker and getattr(t, "exit_date", None) and t.exit_date.date() == today:
            return True
    return False


@router.post("/positions/{ticker}/sell")
async def sell_position(request: Request, ticker: str):
    """Owner-only: SELL this position. It lands in Closed Trades with real P&L.

    Replaces the old ✕ (owner 2026-08-04: "i just did exist from divilabs, it
    just vanished, why not going to closed trade, or instead of coss give sell
    option so it go to closed trade"). ✕ called remove_position(), which POPPED
    the position and refunded its ENTRY cash — no closed trade, no P&L, no exit
    price. The trade disappeared from the owner's record entirely. That was
    data loss dressed up as a button.

    Price: the live quote if we have one, else whatever price the owner types.
    An exit is NEVER blocked for want of a quote — the owner can always name
    their own fill. Which of the two was used is journaled, so the record says
    where the number came from.

    Row S12: the work runs off the web server's event loop (a wait for the book
    lock behind a save must never freeze every page, /healthz included).
    """
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/positions?error=owner_only", status_code=303)
    form = await request.form()
    typed = (form.get("price") or "").strip()
    shown = (form.get("shown_qty") or "").strip()
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(_sell_one, ticker, typed, shown)


def _sell_one(ticker: str, typed: str, shown: str = ""):
    p = state.portfolio()
    if ticker not in p.positions:
        err = "already_sold" if _sold_today(p, ticker) else "not_found"
        return RedirectResponse(f"/positions?error={err}&t={quote(ticker)}", status_code=303)
    price, source, quote_ev = None, "", None
    if typed:
        try:
            price = float(typed)
            source = "owner_typed"
            quote_ev = qe.make(price, "owner_typed", reason="Owner supplied execution price; no market timestamp")
        except ValueError:
            return RedirectResponse(f"/positions?error=bad_price&t={quote(ticker)}",
                                    status_code=303)
        if not math.isfinite(price):
            return RedirectResponse(f"/positions?error=bad_price&t={quote(ticker)}",
                                    status_code=303)

    # Owner order 2026-09-10: no trades outside market hours, their own
    # buttons included (asked directly, answered "yes all block").
    _blocked = market_gate.trading_blocked(state.cfg())
    if _blocked:
        return market_gate.blocked_redirect("/positions", _blocked)

    eng = state.engine()
    if ticker in _absorb_first(eng, ticker if typed else "") and typed:
        # The screen the price was typed on showed the holding before today's
        # split/bonus; booking that price on the restated quantity would be
        # wrong. The owner sees the new quantity and sells again.
        return RedirectResponse(f"/positions?error=split_applied&t={quote(ticker)}", status_code=303)
    if price is None:
        # Row X8 (owner 7 Dec, "60 seconds"): a sale fills on a price fetched
        # within the last 30 s here (the screen's cache keeps up to 120 s), so
        # it is still under 60 s when the book is written. A typed price is
        # the owner's own and is not a quote.
        prices, live = state.marks([ticker], max_age=_OWNER_FILL_MAX_AGE)
        if ticker in prices:
            # row S20 (review of 15 Dec): the sale's own live price settles an
            # open split/bonus first - as every engine pass does with its
            # quotes - so a confirmed action is applied before the booking, and
            # a price on the other basis is never used (it leaves `prices`)
            held_out = eng._absorb_corporate_actions("owner_sale_quote", prices, asked=[ticker]) or {}
            if ticker not in prices:
                # which side the price is on decides the message (review of
                # 15 Dec): it shows an action not applied yet, or it is still
                # on the old basis of one already applied
                held_why = held_out.get(ticker, "pending")
                err = ("split_due_today" if held_why == "due_at_open"          # row S23
                       else _split_waiting(p.positions.get(ticker)) if held_why == "pending" else "split_old_price")
                return RedirectResponse(f"/positions?error={err}&t={quote(ticker)}", status_code=303)
        px = prices.get(ticker)
        if px and px > 0 and live and (not isinstance(prices, qe.QuoteBatch) or qe.executable(prices, ticker, live_only=True)):
            quote_ev = qe.observation(prices, ticker)
            price, source = float(px), quote_ev["source"]
    if price is not None and not math.isfinite(price):
        return RedirectResponse(f"/positions?error=bad_price&t={quote(ticker)}",
                                status_code=303)
    if not price or price <= 0:
        # Not a refusal — the owner just has to name the fill, because no live
        # quote exists and this app does not invent one.
        return RedirectResponse(f"/positions?error=need_price&t={quote(ticker)}",
                                status_code=303)
    _blocked = market_gate.trading_blocked(state.cfg())     # row S12: re-checked after the fetch
    if _blocked:
        return market_gate.blocked_redirect("/positions", _blocked)

    now = datetime.utcnow()

    def decision_of(pos):
        d = de.exit_decision(pos, {ticker: price}, now)
        d["quote"] = quote_ev
        de.put(d, "owner", "SELL", "explicit owner command", passed=True, role="exit_trigger")
        de.put(d, "quote", quote_ev, "owner price or real-time routed quote", passed=True)
        return d

    expect = None
    if typed and shown.isdigit():
        expect = int(shown)     # a typed price belongs to the quantity the page showed
    outcome, why = _owner_close(p, eng, ticker, price, "OWNER_SELL", decision_of, now, expect_qty=expect)
    if outcome == "changed":
        # Row S12 review (round 2): the quantity moved since the page loaded -
        # an app sale (danger half exit), a pyramid add, a split another check
        # applied. Not necessarily a split. (A sale and re-buy of the same
        # quantity is not seen here - the form carries the ticker, not the trade.)
        return RedirectResponse(f"/positions?error=qty_changed&t={quote(ticker)}", status_code=303)
    if outcome == "market_closed":
        p.save()        # review of 9 Dec: keep the MARKET_CLOSED_AT_BOOKING line across a restart
        return market_gate.blocked_redirect("/positions", "after_close")     # row S13
    if outcome == "already_sold":
        return RedirectResponse(f"/positions?error=already_sold&t={quote(ticker)}", status_code=303)
    if outcome == "no_fresh_price":
        return RedirectResponse(f"/positions?error=price_too_old&t={quote(ticker)}", status_code=303)
    if outcome in ("split_waiting", "split_beyond", "split_old_price", "split_due_today"):
        return RedirectResponse(f"/positions?error={outcome}&t={quote(ticker)}", status_code=303)
    if outcome == "left_open":
        return RedirectResponse(f"/positions?error=not_sold&t={quote(ticker)}&why={why[:60]}", status_code=303)
    p.decision_journal.append({
        "ts": now.isoformat(),
        "action": "OWNER_SELL",
        "ticker": ticker,
        "price": round(float(price), 2),
        "price_source": source,
        "why": (f"Owner sold {ticker} at ₹{price:,.2f} "
                f"({source.replace('_', ' ')})."
                " Booked to Closed Trades with real P&L."),
        "cash_after": round(p.cash, 2),
    })
    p.save()
    return RedirectResponse(f"/positions?sold={ticker}", status_code=303)


@router.post("/positions/{ticker}/remove")
def remove_position(request: Request, ticker: str):
    """LEGACY, no longer reachable from the UI — kept only so an old bookmarked
    form cannot 404. It now redirects to the sell flow instead of silently
    deleting a trade: dropping a position without booking it destroyed the
    owner's record (DIVISLAB, 2026-08-04)."""
    return RedirectResponse(f"/positions?error=use_sell&t={ticker}",
                            status_code=303)


def _owner_sell_many(p, eng, tickers, reason, put_owner_gate):
    """Row S12: sell several names for an owner button. Each name is re-checked
    under the book lock; one already sold is skipped, a market that closes
    mid-way stops the rest, and nothing raises - the caller always writes its
    journal line and saves. Returns (closed, already_sold, no_price, left_open)."""
    closed, already_sold, no_price, left_open = [], [], [], []
    prices, _live = state.marks(tickers, max_age=_OWNER_FILL_MAX_AGE)   # row X8
    # row S20 (review of 15 Dec, round 2): the live prices in hand settle an
    # open split/bonus first, as a single Sell does (outside the book lock)
    had = set(prices)
    held_out = {}
    try:
        held_out = eng._absorb_corporate_actions("owner_sale_quote", prices, asked=list(tickers)) or {}
    except Exception:                                   # noqa: BLE001
        log.exception("corporate-action check before a bulk owner sale failed")
    held_for_split = had - set(prices)
    market_closed = False
    for t in tickers:
        if market_closed or market_gate.trading_blocked(state.cfg()):
            market_closed = True
            left_open.append(f"{t}: market closed before it was reached")
            continue
        if t in held_for_split:
            if held_out.get(t) == "due_at_open":        # row S23
                left_open.append(f"{t}: split/bonus due today is not applied to the holding yet - a quoted "
                                 f"price may already be on the new share basis; left open")
            elif held_out.get(t, "pending") == "pending":
                left_open.append(f"{t}: split/bonus not settled yet - the price shows it, the holding does not; left open")
            else:
                left_open.append(f"{t}: split/bonus applied - the price is still on the old share basis; left open")
            continue
        px = prices.get(t)
        if not px or px <= 0:
            no_price.append(t)          # never close at a stale/guessed price
            continue
        if isinstance(prices, qe.QuoteBatch) and not qe.executable(prices, t, live_only=True):
            no_price.append(t)
            continue
        now = datetime.utcnow()

        def decision_of(pos, _t=t):
            d = de.exit_decision(pos, prices, now)
            put_owner_gate(d)
            return d

        try:
            outcome, why = _owner_close(p, eng, t, px, reason, decision_of, now)
        except Exception as exc:                        # noqa: BLE001
            log.exception("owner sale of %s failed", t)
            outcome, why = "left_open", type(exc).__name__
        if outcome == "closed":
            closed.append(t)
        elif outcome == "already_sold":
            already_sold.append(t)
        elif outcome == "no_fresh_price":
            no_price.append(t)          # row X8: price over 60 s old - left open
        elif outcome == "market_closed":
            market_closed = True        # row S13: the close came at this name's booking
            left_open.append(f"{t}: market closed before it was reached")
        elif outcome == "split_waiting":
            left_open.append(f"{t}: split/bonus not settled yet - the price shows it, the holding does not; left open")
        elif outcome == "split_beyond":
            left_open.append(f"{t}: the announced split/bonus does not explain the price - not settled yet; left open")
        elif outcome == "split_old_price":
            left_open.append(f"{t}: split/bonus applied - the price is still on the old share basis; left open")
        else:
            left_open.append(f"{t}: {why}")
    return closed, already_sold, no_price, left_open


def _many_redirect(closed, already_sold, no_price, left_open):
    q = f"/positions?closed_all={len(closed)}"
    if no_price:
        q += f"&no_price={len(no_price)}"
    if already_sold:
        q += f"&already_sold={len(already_sold)}"
    if left_open:
        q += f"&left_open={len(left_open)}"
    return RedirectResponse(q, status_code=303)


@router.post("/positions/close-all")
def close_all_positions(request: Request):
    """Owner order 2026-07-31: "close all positions right away / put in the
    closed trade".

    Every position is SOLD at its LIVE price and lands in Closed Trades with
    real P&L, costs and slippage — the engine's own exit path, so nothing is
    special-cased. If a live price is missing for a name it is NOT closed at a
    stale mark; it stays open and is reported. Closing at an invented price
    would be exactly the fault the owner is angry about.

    Row S12: a name another check sold first is skipped and reported; the
    CLOSE_ALL line and the save are always written.
    """
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/positions?error=owner_only", status_code=303)

    # Owner order 2026-09-10: no trades outside market hours — their
    # own buttons included ("yes all block").
    _blocked = market_gate.trading_blocked(state.cfg())
    if _blocked:
        return market_gate.blocked_redirect("/positions", _blocked)

    p = state.portfolio()
    eng = state.engine()
    _absorb_first(eng)
    tickers = sorted(list(p.positions.keys()))
    if not tickers:
        return RedirectResponse("/positions?error=nothing_to_close", status_code=303)

    closed, already_sold, no_price, left_open = [], [], [], []
    try:
        closed, already_sold, no_price, left_open = _owner_sell_many(
            p, eng, tickers, "OWNER_CLOSE_ALL",
            lambda d: de.put(d, "owner", "OWNER_CLOSE_ALL", "explicit owner command",
                             passed=True, role="exit_trigger"))
    finally:
        p.decision_journal.append({
            "ts": datetime.utcnow().isoformat(),
            "action": "CLOSE_ALL",
            "closed": len(closed),
            "already_sold": already_sold,
            "skipped_no_live_price": no_price,
            "left_open": left_open,
            "why": ("Owner order 2026-07-31: close all positions. Exits taken at "
                    "live prices; names without a live quote were left open "
                    "rather than closed at a stale mark; names another check "
                    "sold first are listed as already sold."),
            "cash_after": round(p.cash, 2),
        })
        p.save()
    return _many_redirect(closed, already_sold, no_price, left_open)


@router.post("/positions/sector-exit")
async def sector_exit(request: Request):
    """One tap to square off a segment the owner judges hit by an event.

    Owner pick C-narrow (2026-08-29), answering "how will app algorithm
    decide to exit the affected stock/segment like IT, metals, healthcare".
    The app does NOT decide: it groups the holdings a risk headline named,
    and this closes them only when the owner presses the button. No rule
    fires by itself — news cannot be calibrated here, so it never gets to
    move money on its own.

    `scope=flagged` (default) closes only the names news actually named.
    `scope=sector` closes every holding in that segment — the owner's own
    words were "exit the effected stock/segement", and a sanctions headline
    naming three metal names is usually a whole-segment event. Which one ran
    is journaled, so the record says what was intended.

    Same exit path as every other sale (`eng._close`), so costs, slippage
    and Closed Trades are identical. A name with no live quote is LEFT OPEN
    and reported — closing at an invented price is the fault this app does
    not commit. Row S12: off the event loop; a name already sold is skipped
    and reported; the journal line and save are always written.
    """
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/positions?error=owner_only", status_code=303)
    form = await request.form()
    sector = (form.get("sector") or "").strip()
    scope = (form.get("scope") or "flagged").strip()
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(_sector_exit, sector, scope)


def _sector_exit(sector: str, scope: str):
    # Owner order 2026-09-10: no trades outside market hours — their
    # own buttons included ("yes all block").
    _blocked = market_gate.trading_blocked(state.cfg())
    if _blocked:
        return market_gate.blocked_redirect("/positions", _blocked)
    if not sector:
        return RedirectResponse("/positions?error=no_sector", status_code=303)

    p, cfg = state.portfolio(), state.cfg()
    eng = state.engine()
    _absorb_first(eng)
    from trading.sector_events import sector_alerts
    held = dict(list(p.positions.items()))
    # The SAME grouping the card printed, so a button closes exactly the
    # names listed under it (display labels; buying limits never read them).
    alerts = sector_alerts(held, (p.news_watch or {}).get("rows") or {},
                           sector_labels.display_map(held, cfg.sector_map))
    hit = next((a for a in alerts if a["sector"] == sector), None)
    if not hit:
        return RedirectResponse("/positions?error=sector_not_flagged",
                                status_code=303)

    targets = (hit["held"] if scope == "sector"
               else [f["ticker"] for f in hit["flagged"]])
    targets = [t for t in targets if t in held]
    if not targets:
        return RedirectResponse("/positions?error=nothing_to_close",
                                status_code=303)

    closed, already_sold, no_price, left_open = [], [], [], []
    try:
        closed, already_sold, no_price, left_open = _owner_sell_many(
            p, eng, targets, "OWNER_SECTOR_EXIT",
            lambda d: de.put(d, "owner", "OWNER_SECTOR_EXIT", "explicit owner command",
                             passed=True, role="exit_trigger"))
    finally:
        p.decision_journal.append({
            "ts": datetime.utcnow().isoformat(),
            "action": "OWNER_SECTOR_EXIT",
            "sector": sector,
            "scope": scope,
            "closed": closed,
            "already_sold": already_sold,
            "skipped_no_live_price": no_price,
            "left_open": left_open,
            "why": (f"Owner squared off {sector} after risk news named "
                    f"{hit['n_flagged']} of {hit['n_held']} holding(s) in that "
                    f"segment ({', '.join(f['ticker'] for f in hit['flagged'])}). "
                    f"Scope={scope}. Exits at live prices; names without a live "
                    f"quote were left open rather than closed at a stale mark; "
                    f"names another check sold first are listed as already sold. "
                    f"Owner-initiated — no news rule fires on its own."),
            "cash_after": round(p.cash, 2),
        })
        p.save()
    return _many_redirect(closed, already_sold, no_price, left_open)


@router.post("/positions/purge-universe")
def purge_universe(request: Request):
    """Owner order 2026-07-31: "remove all the old universe right away".

    Drops every cached/stale universe artefact so nothing old can be scanned
    or displayed again: the scan matrix, last picks/skips/opened, the virtual
    shadow book, and the on-disk Upstox instrument cache. Then pulls a FRESH
    universe from Upstox's public instrument file. Journaled, append-only —
    trade history is untouched.
    """
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/settings?saved=denied", status_code=303)

    p = state.portfolio()
    before = {
        "scan_matrix_rows": len((p.scan_matrix or {}).get("rows") or {}),
        "last_picks": len(p.last_scan_picks or []),
        "virtual_book": len(p.virtual_book or {}),
    }
    p.scan_matrix = {}
    p.last_scan_picks = []
    p.last_scan_skipped = []
    p.intraday_data_status = {}
    p.last_scan_opened = []
    p.virtual_book = {}
    p.last_scan = None

    # blow away the cached instrument master so the refresh is genuinely fresh
    refreshed: dict = {}
    try:
        from trading.brokers.upstox_instruments import CACHE_FILE, get_lookup
        try:
            CACHE_FILE.unlink()
        except (OSError, FileNotFoundError):
            pass
        get_lookup(force_refresh=True)
    except Exception as e:
        log.warning("instrument cache purge failed: %s", e)
    try:
        from trading.universe_refresh import refresh_universe
        refreshed = refresh_universe() or {}
        from .. import db, universe_store
        if not universe_store.keep(summary=refreshed) and db.mongo_expected():      # row D28
            refreshed["copy"] = "not stored: a restart brings the older list back"
    except Exception as e:
        log.warning("universe refresh after purge failed: %s", e)
        refreshed = {"error": str(e)[:120]}

    p.decision_journal.append({
        "ts": datetime.utcnow().isoformat(),
        "action": "UNIVERSE_PURGE",
        "cleared": before,
        "refreshed": {k: refreshed.get(k) for k in ("count", "file_date", "error", "copy")
                      if k in refreshed},
        "why": "Owner order 2026-07-31: remove all the old universe.",
    })
    p.save()
    state.reload_config()
    return RedirectResponse(
        f"/settings?saved=universe_purged&n={refreshed.get('count', 0)}",
        status_code=303)


# Manual sector hints for tickers not in cfg.sector_map yet
_SECTOR_HINTS = {
    "COCHINSHIP.NS": "Defense",
    "ATGL.NS":       "Energy",
    "SBINEQWETF.NS": "ETF",
    "COALINDIA.NS":  "Metal",
}


@router.post("/positions/new")
def add_manual_position(
    request: Request,
    ticker: str = Form(...),
    qty: int = Form(...),
    entry_price: float = Form(...),
    entry_date: str = Form(...),
    sector: str = Form(""),
    entry_notes: str = Form(""),
    tags: str = Form(""),
    mode: str = Form(category_budgets.MOMENTUM),
):
    """Manual position open — for real-world holdings you want to track here.

    Row S12 (AUD-003, owner 8 Dec): the duplicate check, the cash check, the
    debit, the new holding and its record are ONE operation - under the mode
    lock (no scan or exit pass runs meanwhile; 30 s wait, then "busy, nothing
    changed") and the book lock (a save never sees half of it). Two taps can no
    longer debit twice, and a scan can no longer overwrite the holding.
    Owner 8 Dec: refuse when cash is short ("Refuse if short")."""
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    p = state.portfolio()
    cfg = state.cfg()

    ticker = ticker.strip().upper()
    if not ticker.endswith(".NS") and not ticker.endswith(".BO"):
        ticker = f"{ticker}.NS"
    if ticker in p.positions:
        return RedirectResponse("/positions?error=already_held", status_code=303)
    # Validate before touching the book: negative quantities create cash,
    # and NaN/infinity poison every later equity and risk calculation.
    if qty <= 0 or not math.isfinite(entry_price) or entry_price <= 0:
        return RedirectResponse("/positions?error=bad_manual_values", status_code=303)
    try:
        notional = qty * entry_price
    except OverflowError:
        return RedirectResponse("/positions?error=bad_manual_values", status_code=303)
    if not math.isfinite(notional):
        return RedirectResponse("/positions?error=bad_manual_values", status_code=303)
    try:
        entry_dt = datetime.fromisoformat(entry_date)
    except ValueError:
        entry_dt = datetime.utcnow()
    # This records a holding already owned, so it is accounted even when
    # the chosen share is full. It does not simulate a new BUY or change the
    # holding's exit exemptions. Legacy callers default to Momentum.
    if not isinstance(mode, str):
        mode = category_budgets.MOMENTUM  # direct calls omitting FastAPI Form
    mode = mode.strip()
    if mode not in category_budgets.OWNER_SEGMENTS:
        return RedirectResponse("/positions?error=bad_segment", status_code=303)
    entry_tags = [t.strip() for t in tags.split(",") if t.strip()]
    if category_budgets.OCEAN in entry_tags:
        return RedirectResponse("/positions?error=bad_segment_tags", status_code=303)
    if "manual_import" not in entry_tags:
        entry_tags.append("manual_import")
    sec = (sector.strip() or cfg.sector_map.get(ticker)
           or _SECTOR_HINTS.get(ticker) or "Unknown")
    from trading.modes import MODE_LOCK_WAIT_S, ModeBusy, holding_mode_lock
    try:
        with holding_mode_lock(timeout=MODE_LOCK_WAIT_S):
            with p._lock:
                if ticker in p.positions:
                    return RedirectResponse("/positions?error=already_held", status_code=303)
                if notional > p.cash:
                    short = notional - max(p.cash, 0.0)
                    return RedirectResponse(f"/positions?error=cash_short&short={short:.0f}",
                                            status_code=303)
                pos = PaperPosition(
                    ticker=ticker, qty=qty, entry_price=float(entry_price),
                    entry_date=entry_dt, sector=sec, peak_price=float(entry_price),
                    entry_score=70.0, reasoning="Manual entry — real holding tracked here.",
                    entry_notes=entry_notes.strip(),
                    tags=entry_tags, mode=mode,
                )
                reported_at = datetime.utcnow()
                d = de.new(ticker, mode, "owner_import", reported_at)
                de.put(d, "owner", {"entry_date_reported": entry_dt, "qty": qty}, "Owner reported an existing holding", passed=True, role="authority")
                de.put(d, "quote", state="unavailable", reason="Historical owner-reported price; no market quote was fetched")
                d["fill"] = {"price": entry_price, "qty": qty, "notional": notional, "reported_entry_at": entry_dt.isoformat()}
                d["quote"] = qe.make(entry_price, "owner_reported", reported_at, reason="Owner-entered historical holding, not a contemporaneous quote")
                entry = de.finish(d, "imported", "Recorded existing holding; automatic selection gates were not run")
                pos.trade_evidence = {"schema": 1, "trade_id": d["id"], "entry": entry, "amendments": [], "amendments_omitted": 0}
                p.cash -= notional
                # Row S12 review: replace the holdings dict, never change it in
                # place (a pass may be iterating the old one).
                p.positions = {**p.positions, ticker: pos}
                de.journal_decision(p, d, "imported", entry["reason"])
            p.save()
    except ModeBusy:
        return RedirectResponse("/positions?error=add_busy", status_code=303)
    return RedirectResponse("/positions", status_code=303)


@router.get("/positions/risk", response_class=HTMLResponse)
def risk_sheet_view(request: Request):
    """Shipment set 2, part 2: what each holding and pick risks. Owner only; reads, never writes."""
    from .. import risk_sheet
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(request, "risk_sheet.html", {"user": user, "active": "positions", "r": risk_sheet.view(),
                                                                   "stop_on_close": _hard_stop_gap()})


def _hard_stop_gap():
    """Row U18, for the risk sheet: None with the switch off; else {n}: how many
    holdings are sold in the day only at their hard stop right now (the sheet's
    "at risk" figures stop at the stop). n is None when it cannot be read.
    Reads only."""
    try:
        cfg = state.cfg()
        view_of = _stop_on_close_reader(cfg)
        if view_of is None:
            return None
        exit_cfg_of = state.engine()._exit_cfg
        n = 0
        for pos in list(state.portfolio().positions.values()):
            _, info = _stop_on_close_for(pos, cfg, exit_cfg_of, view_of)
            # also inside 15:15 to 15:30: the same holdings, whose stop the
            # close check judges and which hold to the hard stop again tomorrow
            if (info and info.get("rule") in ("in_day", "out_of_session", "close_check")
                    and isinstance(info.get("hard_stop"), (int, float))):
                n += 1
        return {"n": n}
    except Exception:
        return {"n": None}


@router.get("/trades/report", response_class=HTMLResponse)
def trade_report_view(request: Request):
    """Shipment set 2, part 1: the trade report card. Owner only; reads, never writes."""
    from .. import trade_report
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(request, "trade_report.html", {
        "user": user, "active": "trades", "r": trade_report.view(), "few": trade_report.FEW, "few_days": trade_report.FEW_DAYS, "intraday_off": not state.cfg().intraday_entries_enabled,
        "intraday_removed": _intraday_removed(state.portfolio())})


@router.get("/trades/cost-comparison")
def trading_cost_comparison(request: Request):
    """Owner read only: no repricing, writes, fills or ledger restatement."""
    from fastapi.responses import JSONResponse, Response
    from .. import cost_comparison
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return Response("Owner only", status_code=403)
    report = cost_comparison.view(state.portfolio())
    fmt = request.query_params.get("format", "html")
    if fmt == "json":
        return JSONResponse(report)
    if fmt == "csv":
        import csv, io, json
        out = io.StringIO()
        fields = ['ticker','mode','qty','entry_date','exit_date','stored_costs','modeled_costs',
                  'cost_delta','stored_net','modeled_net','status','note','details','model','coverage','assumption']
        writer = csv.DictWriter(out,fieldnames=fields,extrasaction='ignore'); writer.writeheader()
        for row in report['rows']:
            writer.writerow({**row,'details':json.dumps(row['details']), 'model':report['model'],
                             'coverage':json.dumps(report['coverage']),'assumption':report['assumption']})
        return Response(out.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename="trading-cost-comparison.csv"'})
    return templates.TemplateResponse(request, 'cost_comparison.html', {'user':user,'report':report})
