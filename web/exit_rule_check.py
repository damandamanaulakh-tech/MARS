"""Closed trades checked against their own exit rule (owner order 1 Dec 2026).

Owner, 1 Dec 2026: "also remove the intraday trade which are negative, 50%
of negative but keep the rest" -> asked which trades, they chose the closed
ones (history). History is never rewritten (their own rule: the journal is
append-only), so the losing Intraday trades are LISTED for review, worst
first, with the worst half marked; nothing is deleted and no total moves.

Same day: "some trades are closed without meeting any exit rule, verify
that as well if any". A session cannot see the live book, so this runs on
the live box from /trades?check=1 (owner only). It reads ONLY what each
trade already stores -- no network, no quote, no config of today:

* trade_evidence.exit.gates -- the checks the exit path recorded at the
  moment it sold (since SEQ-03, 12 Nov 2026): for each rule its state
  (passed / failed / skipped / unavailable), the value it compared and the
  level it compared against;
* trade_evidence.exit.protection -- stop, target, entry, peak and segment at
  the moment of the sale;
* trade_evidence.amendments -- every change to the stop or target after the
  buy, with the layer that made it (danger leash, valuation re-mark, a
  split/bonus, the boot retag, your own levels);
* ca_applied -- the splits/bonuses the position was restated for.

A trade closed before the evidence existed carries none of this; it is
reported as NO RECORD with the one thing its prices can still say.

Display only: nothing here sells, buys, corrects or deletes anything.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Iterable
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# The exit gate the engine records for each reason it writes on a trade
# (trading/decision_evidence.EXIT_GATES; reasons from exits.check_exit and
# the engine's close calls).
REASON_GATE = {
    "STOP_LOSS": "stop",
    "TAKE_PROFIT": "target",
    "TRAILING_STOP": "trailing",
    "SCORE_DECAY": "score_decay",
    "MAX_HOLD": "max_hold",
    "VAL_TARGET_DOWN": "valuation_target",
    "STOP_OVERDUE": "stop_close",
    "SQUARE_OFF": "square_off",
    "KILL_SWITCH": "kill_switch",
    "DRAWDOWN_LADDER": "drawdown",
    "ROTATION_EXIT": "rotation",
}
OWNER_REASONS = {
    "OWNER_SELL": "your SELL tap",
    "OWNER_CLOSE_ALL": "your Close-all tap",
    "OWNER_SECTOR_EXIT": "your sector square-off tap",
    "OWNER_EXIT_5PCT": "your one-time order of 16 Dec: sell every holding up 5% or more",
}
# Owner sales whose PRICE the owner chose (a tap or a typed price). The
# one-time order of 16 Dec is the owner's decision too, but its price is the
# engine's live quote, so the quote and session notes still apply to it.
OWNER_PRICED = {"OWNER_SELL", "OWNER_CLOSE_ALL", "OWNER_SECTOR_EXIT"}
RULE_WORDS = {
    "stop": "stop-loss", "target": "target", "trailing": "trailing stop",
    "stop_close": "day's close under the stop (sold at the next check)",
    "score_decay": "score below the exit floor", "max_hold": "maximum hold",
    "valuation_target": "valuation target below the month-end close",
    "square_off": "Intraday 15:25 square-off", "kill_switch": "daily kill switch",
    "drawdown": "drawdown ladder", "rotation": "rotation (near-target sale to fund a pick)",
    "danger": "danger layer (two or more verified tripwires: sell half)",
    "owner": "your own tap",
}
AMENDMENT_WORDS = {
    "DANGER_TIGHTEN": "danger layer tightened the stop",
    "VALUATION_REMARK": "valuation re-mark moved the target",
    "VALUATION_RETARGET": "valuation re-target moved the target",
    "CORPORATE_ACTION": "a split/bonus restated the levels",
    "RETAG_EXITS": "boot retag reset the levels to the segment preset",
    "OWNER_LEVELS": "you set the levels",
    "PYRAMID_ADD": "a pyramid add changed the position",
    "STOP_RESET": "the one-time stop reset of 22 Dec moved the stop down to the entry-width leash",
}

# Verdicts, plain words on the page.
MET = "MET"
NOT_MET = "NOT MET"
OWNER = "YOUR TAP"
CHECK = "CHECK"
NO_RECORD = "NO RECORD"
BOOK = "BOOK RULE"
VERDICT_ORDER = {NOT_MET: 0, CHECK: 1, BOOK: 2, NO_RECORD: 3, MET: 4, OWNER: 5}
BOOK_GATES = {"kill_switch", "drawdown"}

# A quote older than this when the rule was judged is shown as CHECK: the
# rule may have been met on a price the market no longer showed. ASSUMED:
# half of the 30-minute in-session pass, printed on the page.
STALE_QUOTE_S = 900

# A recorded value is compared with its level allowing for float noise only.
_EPS = 1e-6


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _utc(value):
    if not isinstance(value, datetime):
        return None
    return (value.replace(tzinfo=timezone.utc) if value.tzinfo is None
            else value.astimezone(timezone.utc))


def gate_for(reason: str) -> str | None:
    reason = str(reason or "")
    if reason in REASON_GATE:
        return REASON_GATE[reason]
    if reason in OWNER_REASONS:
        return "owner"
    if reason.upper().startswith("DANGER"):
        return "danger"
    return None


def _values_agree(gate: str, g: dict) -> bool | None:
    """Does the recorded value really sit on the firing side of its level?
    None when the record does not carry comparable numbers."""
    value, level = g.get("value"), g.get("threshold")
    if gate in ("stop", "stop_close"):
        v, t = _f(value), _f(level)
        return None if v is None or t is None else v <= t + _EPS
    if gate == "target":
        v, t = _f(value), _f(level)
        return None if v is None or t is None else v >= t - _EPS
    if gate == "max_hold":
        v, t = _f(value), _f(level)
        return None if v is None or t is None else v >= t
    if gate == "score_decay":
        v, t = _f(value), _f(level)
        return None if v is None or t is None else v < t
    if gate == "trailing":
        if not isinstance(value, dict) or not isinstance(level, dict):
            return None
        r, frac = _f(value.get("return_from_peak")), _f(level.get("fraction"))
        return None if r is None or frac is None else r <= frac + _EPS
    if gate == "rotation":
        if not isinstance(value, dict) or not isinstance(level, dict):
            return None
        prog, need = _f(value.get("progress_pct")), _f(level.get("min_progress"))
        return None if prog is None or need is None else prog >= need * 100 - 0.05
    if gate == "kill_switch":
        if not isinstance(value, dict):
            return None
        if value.get("latched") is True:
            return True
        day, lim = _f(value.get("daily_pnl_pct")), _f(level)
        return None if day is None or lim is None else day <= lim + _EPS
    return None


def _plain(x):
    v = _f(x)
    if v is not None:
        return f"{v:,.2f}"
    if isinstance(x, dict):
        return ", ".join(f"{k} {_plain(v)}" for k, v in list(x.items())[:4])
    return str(x)


def _ist_text(stamp: str) -> str:
    try:
        dt = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
        return dt.astimezone(IST).strftime("%d %b %H:%M IST")
    except (TypeError, ValueError):
        return str(stamp)[:16]


def _pct(x):
    v = _f(x)
    return "?" if v is None else f"{v * 100:+.2f}%"


def _rule_text(gate: str, g: dict) -> str:
    """What the recorded check says, in words, for the page."""
    value, level = g.get("value"), g.get("threshold")
    try:
        if gate == "stop":
            return f"price {_f(value):,.2f} at or below the stop {_f(level):,.2f}"
        if gate == "stop_close":
            return (f"the day's close {_f(value):,.2f} was at or below the stop {_f(level):,.2f} "
                    f"and the holding was not sold that day, so it was sold at the next check")
        if gate == "target":
            return f"price {_f(value):,.2f} at or above the target {_f(level):,.2f}"
        if gate == "trailing":
            r = _f(value.get("return_from_peak"))
            frac = _f(level.get("fraction"))
            peak = _f(value.get("peak"))
            txt = (f"price {abs(r) * 100:.2f}% below its peak {peak:,.2f} "
                   f"(trailing stop {abs(frac) * 100:.2f}%)")
            if value.get("tightened"):
                txt += (f"; the trail was tightened to 60% of its width because the "
                        f"score {value.get('score')} had fallen 15+ points below the "
                        f"entry score {value.get('score_at_entry')}")
            return txt
        if gate == "score_decay":
            return f"score {_f(value):.1f} below the exit floor {_f(level):.0f}"
        if gate == "max_hold":
            return f"held {int(_f(value))} calendar days, the limit is {int(_f(level))}"
        if gate == "rotation":
            base = (f"{_f(value.get('progress_pct')):.1f}% of the way to its target "
                    f"{_f(value.get('target')):,.2f} (bar {_f(level.get('min_progress')) * 100:.0f}%)")
            enables = value.get("enables")
            if isinstance(enables, list):
                # Since 2026-12-03 (row S11) a rotation sale is rehearsed first
                # and records what it let through - one wording per kind of
                # sale the engine makes.
                before = value.get("refused_before") or {}
                fund = value.get("fund_ticker")
                partners = value.get("together_with") or []
                with_ = (f" together with the sale of {', '.join(partners)}"
                         if partners else "")
                refused = value.get("buy_refused") or {}
                not_made = ("" if value.get("buy_opened") is not False else
                            " - the buy was then not made ("
                            + ", ".join(f"{t}: {r or 'not opened'}" for t, r in refused.items())
                            + ")")
                if value.get("short_of") == "cash_floor":
                    floor = value.get("cash_floor_pct")
                    floor_txt = f"{_f(floor):.0f}%" if floor is not None else "5%"
                    return (base + f"; cash was under the {floor_txt} floor and "
                            f"today's pick {fund or 'a pick'} passed every check, "
                            f"so the sale freed its ticket (your rule of 10 Sep, (b))" + not_made)
                if enables:
                    why = ", ".join(f"{t} (refused before: {before.get(t) or 'unknown'})"
                                    for t in enables)
                    if value.get("buy_opened") is False:
                        # review of 9 Dec: the buy was refused after the sale
                        refused = value.get("buy_refused") or {}
                        then = ", ".join(f"{t}: {refused.get(t) or 'not opened'}" for t in enables)
                        return (base + f"; rehearsed first, the sale{with_} was to let {why} open - "
                                f"the buy was then not made ({then})")
                    return base + f"; rehearsed first, the sale{with_} let {why} open"
                more = _f(value.get("buys_more"))
                if fund and more > 0:
                    return (base + f"; rehearsed first, the sale{with_} let today's picks "
                            f"buy Rs {more:,.0f} more (most for {fund}) towards their "
                            f"own tickets" + not_made)
                return base + f"; rehearsed first, the sale{with_} let today's picks buy more" + not_made
            fund = value.get("fund_ticker")
            return (base + f", sold to fund {fund or 'a new buy'} (sold before "
                    f"3 Dec 2026: the buy was not rehearsed before the sale)")
        if gate == "kill_switch":
            return (f"the whole book was {_pct(value.get('daily_pnl_pct'))} on the day "
                    f"against the {_pct(level)} kill switch"
                    + (" (already latched earlier that day)" if value.get("latched") else ""))
        if gate == "drawdown":
            return "the whole book reached a drawdown-ladder level (see the journal's DRAWDOWN line)"
        if gate == "danger":
            fired = value.get("fired") if isinstance(value, dict) else None
            return f"verified danger tripwires fired: {', '.join(fired) if fired else '?'}"
        if gate == "square_off":
            return f"the Intraday closing deadline {level} had passed"
        if gate == "valuation_target":
            tgt = level.get("target") if isinstance(level, dict) else None
            return (f"a month-end valuation re-mark judged the target "
                    f"{_f(tgt):,.2f} below that month's close" if _f(tgt) is not None
                    else "a month-end valuation re-mark judged the target below that month's close")
    except Exception:                                    # noqa: BLE001
        pass
    return f"value {value} against level {level}"


def _amendments(ev: dict) -> list[dict]:
    out = []
    for a in (ev.get("amendments") or []):
        if not isinstance(a, dict):
            continue
        before, after = a.get("before") or {}, a.get("after") or {}
        moved = []
        for k in ("stop", "target"):
            b, n = _f(before.get(k)), _f(after.get(k))
            if b is not None and n is not None and abs(b - n) > _EPS:
                moved.append(f"{k} {b:,.2f} → {n:,.2f}")
        out.append({"reason": str(a.get("reason") or ""),
                    "what": AMENDMENT_WORDS.get(str(a.get("reason") or ""),
                                                str(a.get("reason") or "change")),
                    "moved": ", ".join(moved), "at": _ist_text(a.get("at"))})
    return out


def _exit_time_ist(trade):
    dt = _utc(getattr(trade, "exit_date", None))
    return dt.astimezone(IST) if dt else None


# Row S6 (owner "OK", 14 Dec 2026): the reason a trade reads once your audit
# tap restated it for a split/bonus; the reason it was SOLD under is kept on
# the trade as `reason_before`, and that is the rule this check judges.
RESTATED = "CORPORATE_ACTION_RESTATED"


def check_trade(trade) -> dict:
    """One closed trade -> {verdict, rule, why, notes[]} from its own record."""
    label = str(getattr(trade, "reason", "") or "")
    reason = label
    relabel_note = ""
    if label == RESTATED:
        # the sale was made under the booked reason; the label only says the
        # trade was restated afterwards - it is no exit rule of its own
        reason = str(getattr(trade, "reason_before", "") or "")
        relabel_note = (f"Relabelled {RESTATED} after your audit tap restated it for a "
                        f"split/bonus; it was sold as {reason or 'an unrecorded reason'}, "
                        f"and that rule is the one checked here.")
    gate = gate_for(reason)
    ev = getattr(trade, "trade_evidence", None) or {}
    ex = ev.get("exit") if isinstance(ev, dict) else None
    gates = (ex or {}).get("gates") or {}
    prot = (ex or {}).get("protection") or {}
    fill = (ex or {}).get("fill") or {}
    notes: list[str] = []

    if relabel_note:
        notes.append(relabel_note)
    amends = _amendments(ev if isinstance(ev, dict) else {})
    level_moves = [a for a in amends if a["moved"]]
    for a in level_moves:
        notes.append(f"After the buy, {a['what']} ({a['moved']}, {a['at']}).")
    omitted = int((ev or {}).get("amendments_omitted") or 0) if isinstance(ev, dict) else 0
    if omitted:
        notes.append(f"{omitted} older level change(s) are kept only in the journal "
                     "(TRADE_AMENDMENT lines).")
    ca = list(getattr(trade, "ca_applied", None) or [])
    if ca:
        notes.append("Restated for a split/bonus: " + ", ".join(ca)
                     + " — confirm the market really executed it (the price "
                       "fell by the ratio on the ex-date).")
    t_ist = _exit_time_ist(trade)
    if t_ist is not None and reason not in OWNER_PRICED:
        # Row S13 review (9 Dec): to the second - the session ends at 15:30:00,
        # so a sale at 15:30:25 (the DABUR case) is outside it.
        hms = (t_ist.hour, t_ist.minute, t_ist.second + t_ist.microsecond / 1e6)
        if t_ist.weekday() >= 5 or hms < (9, 15, 0) or hms > (15, 30, 0):
            notes.append(f"Sold at {t_ist:%a %d %b %H:%M:%S} IST, outside 09:15–15:30.")
    quote = gates.get("quote") or {}
    if ex and quote and quote.get("state") not in (None, "passed"):
        notes.append(f"The exit quote was recorded as {quote.get('state')}"
                     + (f" ({quote.get('reason')})" if quote.get("reason") else "") + ".")
    q = (ex or {}).get("quote") or {}
    q_src = q.get("source")
    q_age = _f(q.get("receipt_age_seconds"))
    stale_quote = False
    if ex and reason not in OWNER_PRICED:
        if q_src == "upstox_1min_delayed":
            notes.append("The sale price was the ~1-minute delayed public candle "
                         "(no live Upstox login at that moment).")
        elif q_src and q_src != "upstox":
            notes.append(f"The sale price came from '{q_src}', not a live Upstox quote.")
            stale_quote = True
        if q_age is not None and q_age > STALE_QUOTE_S:
            notes.append(f"The quote was {q_age / 60:.0f} minutes old when the rule was "
                         f"judged (more than {STALE_QUOTE_S // 60} minutes is flagged; ASSUMED).")
            stale_quote = True

    if label == RESTATED and not reason:
        return {"reason": label, "booked_reason": "", "rule": "unknown", "notes": notes,
                "level_moves": level_moves, "gate": None, "stop": _f(prot.get("stop")),
                "target": _f(prot.get("target")), "raw_price": _f(fill.get("raw_price")),
                "verdict": CHECK,
                "why": "Restated for a split/bonus, and the reason it was sold under was "
                       "not kept - the rule cannot be named from the record."}
    rule = RULE_WORDS.get(gate or "", reason or "unknown")
    base = {"reason": label, "booked_reason": reason, "rule": rule, "notes": notes,
            "level_moves": level_moves,
            "gate": gate, "stop": _f(prot.get("stop")), "target": _f(prot.get("target")),
            "raw_price": _f(fill.get("raw_price"))}

    if gate == "owner":
        return {**base, "verdict": OWNER,
                "why": f"Closed by {OWNER_REASONS[reason]} — no engine rule is involved."}

    if not ex:
        # Before SEQ-03 (12 Nov 2026) no exit checks were stored. Prices can
        # only show the obvious contradictions.
        entry, exit_ = _f(getattr(trade, "entry_price", None)), _f(getattr(trade, "exit_price", None))
        if reason == "TAKE_PROFIT" and entry and exit_ is not None and exit_ < entry:
            return {**base, "verdict": CHECK,
                    "why": "Closed as TAKE_PROFIT (target) at a price below the buy price, and no "
                           "levels were stored then — a target below the buy price "
                           "comes only from a valuation re-mark or a restated level."}
        if gate is None:
            return {**base, "verdict": CHECK,
                    "why": f"Reason '{reason}' is not one of the engine's exit rules, "
                           "and the trade predates stored exit checks."}
        return {**base, "verdict": NO_RECORD,
                "why": "Closed before the app stored its exit checks (12 Nov 2026); "
                       "the rule cannot be re-checked from the record."}

    if gate is None:
        return {**base, "verdict": NOT_MET if reason else CHECK,
                "why": f"Reason '{reason}' is not one of the engine's exit rules."}

    g = gates.get(gate)
    if not isinstance(g, dict):
        return {**base, "verdict": CHECK,
                "why": f"The record has exit checks but none for the {rule}."}
    state = g.get("state")
    agree = _values_agree(gate, g)
    if state != "passed":
        shown = ""
        if g.get("value") is not None or g.get("threshold") is not None:
            shown = f" (the record shows {_plain(g.get('value'))} against {_plain(g.get('threshold'))})"
        word = {"failed": "did NOT fire", "skipped": "was not even checked",
                "unavailable": "could not be checked"}.get(state, f"was recorded as '{state}'")
        return {**base, "verdict": NOT_MET,
                "why": f"Sold as {reason}, but at the sale the {rule} {word}{shown}."}
    if agree is False:
        return {**base, "verdict": NOT_MET,
                "why": f"The {rule} check says passed, but the recorded value "
                       f"({g.get('value')}) is not past its level ({g.get('threshold')})."}
    if gate == "square_off" and str(prot.get("mode") or "") not in ("", "intraday"):
        return {**base, "verdict": NOT_MET,
                "why": f"Closed by the Intraday square-off, but the position was "
                       f"recorded as segment '{prot.get('mode')}'."}
    why = f"The {rule} fired: {_rule_text(gate, g)}."
    # Row U18 ("stop judged on the close", a switch): which stop sold it. The
    # gate "stop" was judged against the level the exit pass used: the hard
    # stop in the day, the holding's own stop at the close check.
    on_close = (ex or {}).get("stop_on_close")
    if gate == "stop" and isinstance(on_close, dict) and on_close.get("sold_by"):
        own = _f(on_close.get("stop"))
        own_txt = f" {own:,.2f}" if own is not None else ""
        if on_close.get("sold_by") == "hard_stop":
            why = why.replace("at or below the stop", "at or below the HARD stop")
            notes.append("\"Stop judged on the close\" was on: of its two stops only the hard stop "
                         f"sells in the day; the holding's own stop{own_txt} is judged at the close check.")
        elif on_close.get("sold_by") == "close_check":
            notes.append("\"Stop judged on the close\" was on: sold at the close check "
                         f"(from {on_close.get('close_check_from', '15:15')} IST), on that check's price.")
        elif on_close.get("why") == "last_close_under_stop":
            notes.append("\"Stop judged on the close\" was on: the session before had closed at or "
                         "under the holding's stop of that day, so the close had decided and it "
                         "was sold at this check.")
        elif on_close.get("why") == "last_close_not_judged":
            notes.append("\"Stop judged on the close\" was on, but the last session's close could "
                         "not be judged for this holding (no price bar for that day, a split or "
                         "bonus not yet applied, no record of its stop then, or a failed read), so "
                         "its stop acted at this check as before.")
        else:
            notes.append("\"Stop judged on the close\" was on, but this holding's hard stop "
                         "could not be worked out, so its stop acted in the day as before.")
    if gate in BOOK_GATES:
        return {**base, "verdict": BOOK,
                "why": "Sold by a whole-book rule, not a rule on this stock: "
                       + _rule_text(gate, g) + "."}
    if stale_quote:
        return {**base, "verdict": CHECK,
                "why": why + " The price it was judged on is not a fresh live quote (see the notes)."}
    if level_moves:
        return {**base, "verdict": CHECK,
                "why": why + " The level it fired on had been moved after the buy "
                             "(see the notes) — the rule was met on the moved level."}
    if ca:
        return {**base, "verdict": CHECK, "why": why + " The levels were restated for a split/bonus."}
    return {**base, "verdict": MET, "why": why}


def check_all(trades: Iterable) -> dict:
    rows, counts = [], {MET: 0, NOT_MET: 0, OWNER: 0, CHECK: 0, NO_RECORD: 0, BOOK: 0}
    for t in trades:
        try:
            r = check_trade(t)
        except Exception as exc:                      # one bad record never hides the rest
            r = {"verdict": CHECK, "why": f"The record could not be read ({type(exc).__name__}).",
                 "reason": str(getattr(t, "reason", "")), "rule": "", "notes": [],
                 "level_moves": [], "gate": None, "stop": None, "target": None, "raw_price": None}
        r.update(ticker=getattr(t, "ticker", ""),
                 exit_date=(_exit_time_ist(t).strftime("%Y-%m-%d %H:%M") if _exit_time_ist(t) else ""),
                 net_pnl=_f(getattr(t, "net_pnl", None)),
                 exit_price=_f(getattr(t, "exit_price", None)),
                 entry_price=_f(getattr(t, "entry_price", None)))
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
        rows.append(r)
    flagged = sorted((r for r in rows if r["verdict"] in (NOT_MET, CHECK, BOOK)),
                     key=lambda r: (VERDICT_ORDER[r["verdict"]], r["exit_date"]))
    return {"rows": rows, "flagged": flagged, "counts": counts, "total": len(rows)}


def _intraday_split(trades: Iterable):
    """(all closed Intraday trades with a net result, the losing ones worst
    first). The one place both the review list and the owner's removal read."""
    from .trade_performance import segment_of
    all_intraday, losers = [], []
    for t in trades:
        try:
            if segment_of(t) != "intraday":
                continue
        except Exception:
            continue
        net = _f(getattr(t, "net_pnl", None))
        if net is None:
            continue
        all_intraday.append(t)
        if net < 0:
            losers.append(t)
    losers.sort(key=lambda t: float(t.net_pnl))
    return all_intraday, losers


def worst_half_losers(trades: Iterable) -> list:
    """The worst half (rounded up) of the losing closed Intraday trades — the
    rows the review list marks "worst half" (owner order 2026-12-01: "50% of
    negative ... lose only, not even profit one")."""
    _all, losers = _intraday_split(trades)
    return losers[:(len(losers) + 1) // 2]


def losing_intraday(trades: Iterable, removed: dict | None = None) -> dict:
    """The owner's review list: closed Intraday trades with a net loss, worst
    first; the worst half marked (their "50% of negative"). Once the owner's
    removal of that half has run (`removed`, stored with the removal policy),
    what remains is listed without a new "worst half" mark, so the page never
    points at a second half to remove."""
    from trading.paper import net_return_pct
    all_intraday, losers = _intraday_split(trades)
    half = 0 if removed else (len(losers) + 1) // 2   # the worst half, rounded up
    rows = []
    for i, t in enumerate(losers):
        chk = check_trade(t)
        entry, exit_ = _f(t.entry_price), _f(t.exit_price)
        t_ist = _exit_time_ist(t)
        rows.append({
            "rank": i + 1, "worst_half": i < half,
            "ticker": t.ticker, "qty": t.qty,
            "entry_date": t.entry_date.strftime("%Y-%m-%d") if isinstance(t.entry_date, datetime) else "",
            "exit_time": t_ist.strftime("%Y-%m-%d %H:%M") if t_ist else "",
            "entry_price": entry, "exit_price": exit_,
            "net_pnl": float(t.net_pnl),
            "net_pct": net_return_pct(t) if entry and t.qty else None,          # after charges (row A17)
            "reason": t.reason, "verdict": chk["verdict"], "why": chk["why"],
        })
    total_loss = sum(r["net_pnl"] for r in rows)
    worst = [r for r in rows if r["worst_half"]]
    winners = [t for t in all_intraday if float(t.net_pnl) > 0]
    by_reason: dict = {}
    for r in rows:
        by_reason.setdefault(r["reason"], [0, 0.0])
        by_reason[r["reason"]][0] += 1
        by_reason[r["reason"]][1] += r["net_pnl"]
    return {
        "rows": rows, "n_losers": len(rows), "n_intraday": len(all_intraday),
        "n_winners": len(winners), "won": sum(float(t.net_pnl) for t in winners),
        "total_loss": total_loss, "n_worst_half": len(worst),
        "worst_half_loss": sum(r["net_pnl"] for r in worst),
        "rest_loss": total_loss - sum(r["net_pnl"] for r in worst),
        "by_reason": sorted(((k, v[0], v[1]) for k, v in by_reason.items()), key=lambda x: x[2]),
        "removed": removed or None,
    }
