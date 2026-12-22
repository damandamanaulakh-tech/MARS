"""Row S53 (owner 22 Dec 2026: "Add a reset row"): the one-time reset of stops
the OLD danger code narrowed below the width accepted at entry.

Before row S25 went live (22 Dec 2026, 15:03 IST) a danger tighten read the
entry width off the CURRENT stop. After one tighten had lifted the stop, the
width read smaller (0 once the stop was above the buy price), and the next
leash fell to the 2.5% / category floor - narrower than the risk accepted at
entry. The danger layer never lowers a stop, so those stops stayed narrow.

This module is PURE: it decides, per holding, from the holding and its own
danger journal lines. It writes nothing. The rule:

  * PROVE the record first. The holding's DANGER_TIGHTEN lines, in time order,
    must reproduce today's stop exactly (each line consistent with itself, each
    stop above the one before, the last equal to the stop now), and the first
    tighten's leash must not be narrower than the entry width on record.
    Anything else that moved the stop or the buy price (split / bonus,
    dividend, pyramid add, price correction) = not replayed. A holding that
    fails any of this is LISTED with the reason and left alone.
  * REPLAY with the fixed leash. At every tighten, and at every "existing stop
    already tighter" alert, the fixed code's leash is max(the leash that line
    recorded, the entry width) - the recorded leash already holds the 2.5% and
    category floors of that day, so neither is read again here.
  * The result can only be at or below today's stop (each replay step is at or
    below the recorded one). It is written only when it is lower by 5 paise or
    more and not below the entry stop. The step never raises a stop, so it
    cannot cause a sale.

Not replayed (said in the release record): row S26's "same bar never acts
twice" (old lines carry no bar; the full fixed code would have skipped a
repeat and may have acted later that day at another price, so its stop could
sit a little above or below the replay) and an alert line that never reached
the journal (the replay may then sit lower than the fixed code would have).
A missing tighten line is caught wherever it could change the replay, with
one exception said in the record: a lost line between two stops already above
the buy price, from before the holding's stop log began (9 Dec), on which the
category floor was different from its neighbours'.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Optional

ORDER_ID = "stop_reset_2026_12_22"
TIGHTEN = "DANGER_TIGHTEN"
ALERT = "DANGER_ALERT"
ALREADY_TIGHTER = "(existing stop already tighter)"
ACTIONS = (TIGHTEN, ALERT)
#: entry-width sources that are a record of the entry itself (engine._entry_stop_width).
TRUSTED_WIDTH_SOURCES = ("entry", "entry_record", "owner_ticket", "owner_ticket_note")
#: the stop before the holding's first recorded move: trusted only when the
#: journal shows no tighten before that move (_first_move_is_before_any_tighten)
FIRST_MOVE = "first_recorded_move"
PAISA = 0.011                 # two prices equal to the paisa
MIN_CHANGE = 0.05             # a reset smaller than 5 paise is not written
WIDTH_EPS = 0.0001            # two widths equal to 0.01 of a percent


def _utc(value) -> Optional[datetime]:
    if value is None:
        return None
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _num(value) -> Optional[float]:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def entered_at(position) -> Optional[datetime]:
    """When the holding came into the book (UTC): the later of its entry date
    and the time its entry was booked (trading.stop_watch.entered_at's rule)."""
    times = []
    entry = _utc(getattr(position, "entry_date", None))
    if entry:
        times.append(entry)
    ev = getattr(position, "trade_evidence", None)
    rec = ev.get("entry") if isinstance(ev, dict) else None
    booked = _utc(rec.get("at")) if isinstance(rec, dict) else None
    if booked:
        times.append(booked)
    return max(times) if times else None


def is_candidate(position) -> bool:
    """A holding the danger layer may have tightened: not intraday (sold the
    same day) and its levels marked as moved."""
    return (str(getattr(position, "mode", "") or "") != "intraday"
            and bool(getattr(position, "custom_levels", False)))


def lines_for(position, lines) -> list:
    """The holding's own danger lines since it was bought, oldest first, one
    per (time, action, price) - the journal is read from three places that can
    overlap. A line with an unreadable time is kept out."""
    since = entered_at(position)
    seen, out = set(), []
    for row in lines or ():
        if not isinstance(row, dict) or row.get("ticker") != getattr(position, "ticker", None):
            continue
        if row.get("action") not in ACTIONS:
            continue
        at = _utc(row.get("ts"))
        if at is None or (since is not None and at < since):
            continue
        key = (at, row.get("action"), row.get("price"))
        if key in seen:
            continue
        seen.add(key)
        out.append((at, row))
    out.sort(key=lambda pair: pair[0])
    return [row for _, row in out]


def _narrower(price: float, new_stop: float, width: float) -> bool:
    """Was this tighten's leash narrower than the entry width? Read off the
    line's own price and stop (exact to the paisa), with room for the paisa
    the stop was rounded to."""
    return (1.0 - new_stop / price) < width - (WIDTH_EPS + 0.006 / price)


def _rows(position, key: str) -> list:
    ev = getattr(position, "trade_evidence", None)
    rows = ev.get(key) if isinstance(ev, dict) else None
    return rows if isinstance(rows, list) else []


def _first_move_is_before_any_tighten(position, first_tighten: dict, entry: float) -> bool:
    """A holding bought before entry records (12 Nov) has no fill on file; the
    engine then reads the width off the stop BEFORE its first recorded move
    (source "first_recorded_move") - the entry stop only if no tighten came
    earlier. The journal settles it: that first recorded move is the holding's
    first tighten line itself, or it is older than every tighten line. Same
    order of lists as engine._entry_stop_width (the full record first)."""
    ev = getattr(position, "trade_evidence", None)
    if not isinstance(ev, dict):
        return False
    for key, omitted in (("amendments", "amendments_omitted"), ("stop_moves", "stop_moves_omitted")):
        rows = [r for r in _rows(position, key) if isinstance(r, dict)]
        if not rows or ev.get(omitted):
            continue
        first = rows[0]
        before = first.get("before") if isinstance(first.get("before"), dict) else {}
        after = first.get("after") if isinstance(first.get("after"), dict) else {}
        then_entry = _num(before.get("entry"))
        if then_entry is None or abs(then_entry - entry) > PAISA:
            return False                    # the buy price was changed since
        if first.get("reason") == TIGHTEN:
            moved_to, line_stop = _num(after.get("stop")), _num(first_tighten.get("new_stop"))
            return moved_to is not None and line_stop is not None and abs(moved_to - line_stop) <= PAISA
        at, line_at = _utc(first.get("at")), _utc(first_tighten.get("ts"))
        return at is not None and line_at is not None and line_at > at
    return False


def _listed(position, reason: str, **extra) -> dict:
    return {"status": "listed", "ticker": getattr(position, "ticker", ""), "reason": reason, **extra}


def plan(position, lines, width: float, width_source: str) -> dict:
    """What the reset does with ONE holding. `lines` = journal lines (any
    tickers, any order); `width`, `width_source` = engine._entry_stop_width.
    Returns {"status": "skip" | "unaffected" | "reset" | "listed", ...}.
    Never raises on a damaged record: that is a "listed" answer."""
    ticker = getattr(position, "ticker", "")
    if not is_candidate(position):
        return {"status": "skip", "ticker": ticker, "reason": "not_tightened"}
    own = lines_for(position, lines)
    tightens = [r for r in own if r.get("action") == TIGHTEN]
    if not tightens:
        if any(isinstance(m, dict) and m.get("reason") == TIGHTEN for m in _rows(position, "stop_moves")):
            # its own log shows a danger tighten the journal read did not return
            return _listed(position, "a_tighten_line_is_missing")
        note = str(getattr(position, "reasoning", "") or "")
        if "Custom levels:" in note:
            return {"status": "skip", "ticker": ticker, "reason": "owner_levels"}
        return _listed(position, "stop_moved_no_danger_line_on_record")
    if getattr(position, "ca_applied", None):
        return _listed(position, "split_or_bonus_on_record")
    if getattr(position, "dividends_applied", None):
        return _listed(position, "dividend_on_record")
    if int(getattr(position, "pyramid_adds", 0) or 0) > 0:
        return _listed(position, "pyramid_add_on_record")
    entry = _num(getattr(position, "entry_price", None))
    stop_now = _num(getattr(position, "stop_price", None))
    if not entry or entry <= 0 or not stop_now or stop_now <= 0:
        return _listed(position, "no_entry_price_or_stop")
    ev = getattr(position, "trade_evidence", None)
    fill = ((ev.get("entry") or {}).get("fill") or {}) if isinstance(ev, dict) else {}
    booked = _num(fill.get("price")) if isinstance(fill, dict) else None
    if booked is not None and abs(booked - entry) > PAISA:
        return _listed(position, "buy_price_changed_since_entry")
    w = _num(width)
    trusted = str(width_source or "") in TRUSTED_WIDTH_SOURCES or (
        str(width_source or "") == FIRST_MOVE and _first_move_is_before_any_tighten(position, tightens[0], entry))
    if w is None or not 0.0 < w < 1.0 or not trusted:
        return _listed(position, "entry_width_not_on_record", width_source=str(width_source or ""))
    entry_stop = round(entry * (1.0 - w), 2)
    # A width read from the owner's ticket NOTE is the percent as typed; the
    # stop the ticket really set was rounded to the paisa, so the width the
    # old code read off it can be smaller by up to half a paisa on the buy
    # price (review 2: it listed healthy tickets on shares under Rs 40).
    w_cmp = w - (0.006 / entry if str(width_source) == "owner_ticket_note" else 0.0)

    # 1. the record must reproduce today's stop
    prev = None
    for i, row in enumerate(tightens):
        price, new_stop, pct = _num(row.get("price")), _num(row.get("new_stop")), _num(row.get("leash_pct"))
        if not price or price <= 0 or not new_stop or new_stop <= 0 or pct is None or not 0.0 < pct < 100.0:
            return _listed(position, "tighten_line_unreadable")
        if abs(new_stop - price * (1.0 - pct / 100.0)) > price * 0.00006 + PAISA:
            return _listed(position, "tighten_line_inconsistent")
        if i == 0 and _narrower(price, new_stop, w_cmp):
            # the first tighten read the width off the ENTRY stop: a narrower
            # leash there means the width on record is not the one it had
            return _listed(position, "entry_width_disagrees_with_first_tighten")
        if prev is not None and not new_stop > prev:
            return _listed(position, "tighten_lines_out_of_order")
        if prev is not None and _narrower(price, new_stop, (entry - prev) / entry):
            # THE CHAIN (review 1): both the old and the fixed code never used
            # a leash narrower than the width between the buy price and the
            # stop the holding had at that moment. A narrower one means a
            # tighten between this line and the one before is missing from
            # what was read - and its price may be the one the replay needs.
            # (A stop at or above the buy price gives a width of 0 or less:
            # no leash is narrower than that.)
            return _listed(position, "a_tighten_line_is_missing")
        prev = new_stop
    if abs(prev - stop_now) > PAISA:
        return _listed(position, "record_does_not_reproduce_the_stop",
                       recorded=round(prev, 2), stop=round(stop_now, 2))
    # The holding's OWN log of stop moves (kept since 9 Dec, newest rows) must
    # agree with the journal: every danger tighten in it has its journal line,
    # and nothing else moved the stop once the tightening began.
    first_at = _utc(tightens[0].get("ts"))
    for move in _rows(position, "stop_moves"):
        if not isinstance(move, dict):
            continue
        before = _num((move.get("before") or {}).get("stop")) if isinstance(move.get("before"), dict) else None
        after = _num((move.get("after") or {}).get("stop")) if isinstance(move.get("after"), dict) else None
        if before is None or after is None or abs(after - before) <= PAISA:
            continue                        # a target-only change
        if move.get("reason") == TIGHTEN:
            if not any(abs(after - float(row["new_stop"])) <= PAISA for row in tightens):
                return _listed(position, "a_tighten_line_is_missing")
        else:
            at = _utc(move.get("at"))
            if at is None or first_at is None or at >= first_at:
                return _listed(position, "stop_moved_by_something_else")

    # 2. replay with the fixed leash
    fixed = entry_stop
    for row in own:
        price = _num(row.get("price"))
        if row.get("action") == TIGHTEN:
            new_stop = _num(row.get("new_stop"))
            # a tighten that was NOT narrower than the entry width is what the
            # fixed code would have set too: its own recorded stop, to the paisa
            step = round(price * (1.0 - w), 2) if _narrower(price, new_stop, w_cmp) else new_stop
        else:
            if ALREADY_TIGHTER not in str(row.get("why") or ""):
                continue                    # an alert-week line: no tighten was due
            pct = _num(row.get("leash_pct"))
            if not price or price <= 0 or pct is None or not 0.0 < pct < 100.0:
                return _listed(position, "alert_line_unreadable")
            # the line's leash is rounded to 0.01 of a percent: one that IS
            # the entry width (a fixed-code line) is replayed with the width
            leash = w if pct / 100.0 <= w + 0.00006 else pct / 100.0
            step = round(price * (1.0 - leash), 2)
        fixed = max(fixed, step)
    if not math.isfinite(fixed) or fixed <= 0:
        return _listed(position, "replay_not_a_price")
    if fixed > stop_now + PAISA:
        return _listed(position, "record_and_rule_disagree", replay=fixed, stop=round(stop_now, 2))
    if stop_now - fixed < MIN_CHANGE:
        return {"status": "unaffected", "ticker": ticker, "stop": round(stop_now, 2)}
    if fixed < entry_stop - PAISA:
        return _listed(position, "replay_below_entry_stop")
    return {"status": "reset", "ticker": ticker, "old_stop": round(stop_now, 2), "new_stop": fixed,
            "entry": round(entry, 2), "entry_width_pct": round(w * 100.0, 2),
            "width_source": str(width_source), "tightens": len(tightens),
            "lines": len(own)}


def may_write(result: dict, stop_now) -> bool:
    """The last check before a write, on the stop as it is NOW (under the
    locks): only down, by 5 paise or more, to a real price."""
    new, now = _num(result.get("new_stop")), _num(stop_now)
    return bool(result.get("status") == "reset" and new and now and new > 0
                and abs(now - float(result.get("old_stop") or 0.0)) <= PAISA
                and new <= now - MIN_CHANGE)
