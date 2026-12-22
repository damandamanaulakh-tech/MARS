"""Overdue-stop watchdog (MARS Upgrade Table row S5).

Owner, 2 Dec 2026: flag a held name that sits under its stop with no sale,
then "Sell at the next pass". Owner, 8 Dec 2026, on what "under its stop"
means: "day's close only" - the day's CLOSING price, not a dip during the day
that recovered.

Why it exists: the stop is checked on live prices at each 30-minute check, so a
name can close under its stop between two checks (or on a day a check was held
for want of a price) and then open above it - and the stop never fires. The
owner's own trades show it: KALYANKJIL closed under its 684.14 stop on 17-19
Nov and was sold on 20 Nov; JUSTDIAL opened under its stop.

The rule, read only from the stored daily history and the position itself:
- the day judged is the LAST COMPLETED TRADING SESSION before today (IST). Only
  a bar dated exactly that session counts - a store running a day behind never
  makes an older close decide a sale, and a bar dated today (maybe still
  forming) never counts;
- its close is at or under BOTH the stop that was in force at that close and
  the stop in force now. The stop then is the current stop walked back through
  every recorded amendment made after that close (danger tightening, owner
  levels, boot re-tag, split/bonus restatement). Taking the lower of the two:
  a stop raised after the close (danger layer) still sells a close that was
  under the old stop; a stop the owner LOWERED since does not sell; across a
  split the comparison can only miss a sale, never invent one, whether the
  stored close is split-adjusted or not;
- the holding was in the book at that close: a holding entered after it (an
  owner import with a back-dated entry date included) is not judged on it;
- the position is not intraday (squared off the same day) and exits are not
  turned off (buy-and-hold).
When the record cannot say what the stop was at that close (older amendments
trimmed, or a split applied after the close with no restatement on record),
the holding is not judged on that close.

Nothing here sells; the engine's exit pass sells such a holding at its next
in-session check with a fresh price ("STOP_OVERDUE"). trading/exits.py is a
sealed research input and is not touched.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
CLOSE_TIME = time(15, 30)
_ISO_DAY = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _utc(value) -> Optional[datetime]:
    if value is None:
        return None
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _default_trading_day(d: date) -> bool:
    from .calendars import is_trading_day
    return is_trading_day(d)


def _implied(stop, entry, cfg) -> Optional[float]:
    """A stored stop, else check_exit's fallback: the segment's stop
    percentage from the entry price."""
    try:
        stop = float(stop or 0.0)
    except (TypeError, ValueError):
        return None
    if stop > 0:
        return stop
    try:
        entry = float(entry or 0.0)
    except (TypeError, ValueError):
        return None
    pct = getattr(cfg, "stop_loss_pct", None)
    if entry <= 0 or pct is None:
        return None
    return entry * (1 + float(pct))


def stop_level(position, cfg) -> Optional[float]:
    """The stop check_exit uses now: the position's own stop price, else the
    segment's stop percentage from the entry price."""
    return _implied(getattr(position, "stop_price", 0.0), getattr(position, "entry_price", 0.0), cfg)


def entered_at(position) -> Optional[datetime]:
    """When the holding came into this book (UTC): the later of its entry date
    and the time its entry was recorded. An owner import carries the
    owner-reported (earlier) entry date; the record says when it was booked."""
    times = []
    entry = _utc(getattr(position, "entry_date", None))
    if entry:
        times.append(entry)
    ev = getattr(position, "trade_evidence", None) or {}
    rec = ev.get("entry") if isinstance(ev, dict) else None
    booked = _utc(rec.get("at")) if isinstance(rec, dict) else None
    if booked:
        times.append(booked)
    return max(times) if times else None


def stop_at(position, when: datetime, cfg) -> Optional[float]:
    """The stop in force at `when` (UTC): the current stop walked back through
    every recorded change made after `when` - first the trade's own small log
    of stop and entry changes (`stop_moves`, complete from `stop_moves_since`),
    then, for any earlier part, the amendment tail. None when the record cannot
    tell: a change after `when` may have been trimmed, or a split/bonus applied
    after `when` has no restatement on record."""
    ev = getattr(position, "trade_evidence", None) or {}
    if not isinstance(ev, dict):
        ev = {}
    # Row S20: while a split/bonus on this holding is neither applied nor ruled
    # out, stored closes are on an unknown basis - no judgement.
    from .corporate_actions import unresolved
    if unresolved(position):
        return None
    stop = getattr(position, "stop_price", 0.0)
    entry = getattr(position, "entry_price", 0.0)
    restated_after = False

    def walk(rows, upto=None):
        # Walk rows newest first back to `when`; rows at or after `upto` are
        # skipped (already walked in the log). Returns (stop, entry, oldest
        # walked time, reached `when`, restated) or None for a broken row.
        nonlocal stop, entry, restated_after
        oldest, reached = None, False
        for a in reversed([r for r in rows if isinstance(r, dict)]):
            at = _utc(a.get("at"))
            if at is None:
                return None
            if upto is not None and at >= upto:
                continue
            oldest = at
            if at <= when:
                reached = True
                break
            before = a.get("before") or {}
            if not isinstance(before, dict) or "stop" not in before:
                return None
            stop = before.get("stop")
            entry = before.get("entry") if before.get("entry") is not None else entry
            if a.get("reason") == "CORPORATE_ACTION":
                restated_after = True
        return oldest, reached

    since = _utc(ev.get("stop_moves_since"))
    if since is not None:
        got = walk(ev.get("stop_moves") or [])
        if got is None:
            return None
        oldest, reached = got
        if int(ev.get("stop_moves_omitted") or 0) and not reached and (oldest is None or oldest > when):
            return None                 # the log's own trimmed rows may be after `when`
    if since is None or since > when:
        # The part before the log began lives in the amendment tail only.
        got = walk(ev.get("amendments") or [], upto=since)
        if got is None:
            return None
        oldest, reached = got
        if int(ev.get("amendments_omitted") or 0) and not reached:
            # A trimmed amendment may sit between `when` and the oldest kept one.
            kept = [r for r in (ev.get("amendments") or []) if isinstance(r, dict)]
            first = _utc(kept[0].get("at")) if kept else None
            if first is None or first > when:
                return None
    when_day = when.astimezone(IST).date()
    for key in getattr(position, "ca_applied", None) or []:
        m = _ISO_DAY.search(str(key))
        if not m:
            continue
        try:
            ex = date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if ex > when_day and not restated_after:
            return None                 # stop restated by a split with no record of the old one
    return _implied(stop, entry, cfg)


def can_judge(position, now, cfg, is_trading_day=None) -> bool:
    """The rule applies to this holding for the judged session: not intraday,
    exits on, in the book at that close, and its stop then is on record."""
    if getattr(cfg, "disable_exits", False) or getattr(position, "mode", "") == "intraday":
        return False
    day = judged_session(now, is_trading_day)
    close_at = datetime.combine(day, CLOSE_TIME, IST).astimezone(timezone.utc)
    entered = entered_at(position)
    if entered is not None and close_at <= entered:
        return False
    return stop_at(position, close_at, cfg) is not None


def session_close(frame, day: date) -> Optional[float]:
    """The close of the daily bar dated exactly `day`, or None (no such bar,
    a broken frame, NaN or a non-price)."""
    if frame is None or getattr(frame, "empty", True) or "Close" not in getattr(frame, "columns", []):
        return None
    try:
        closes = frame["Close"]
        for idx in range(len(closes) - 1, -1, -1):
            stamp = closes.index[idx]
            d = stamp.date() if hasattr(stamp, "date") else date.fromisoformat(str(stamp)[:10])
            if d > day:
                continue
            if d < day:
                return None
            value = float(closes.iloc[idx])
            if value != value or value <= 0:      # NaN or not a price
                return None
            return value
    except Exception:
        return None
    return None


def previous_session(today: date, is_trading_day) -> date:
    """The latest trading day strictly before `today` (at most 15 days back)."""
    d = today - timedelta(days=1)
    for _ in range(15):
        try:
            if is_trading_day(d):
                return d
        except Exception:
            return d
        d -= timedelta(days=1)
    return d


def judged_session(now, is_trading_day=None) -> date:
    """The session whose close the engine judges at `now`: the last trading
    day before today (IST). A bar dated today never counts, even after 15:30."""
    is_trading_day = is_trading_day or _default_trading_day
    today = (_utc(now) or datetime.now(timezone.utc)).astimezone(IST).date()
    return previous_session(today, is_trading_day)


def next_check_session(now, is_trading_day=None) -> date:
    """The session whose close the NEXT in-session check judges: before 15:30
    on a trading day, the previous session; after it (or on a closed day) the
    latest completed session. A screen uses it to drop a flag about an older
    day once a newer close will decide."""
    is_trading_day = is_trading_day or _default_trading_day
    ist = (_utc(now) or datetime.now(timezone.utc)).astimezone(IST)
    today = ist.date()
    try:
        trading_today = is_trading_day(today)
    except Exception:
        trading_today = False
    if trading_today and ist.time() >= CLOSE_TIME:
        return today
    return previous_session(today, is_trading_day)


def needs_bar(position, frame, now, cfg, is_trading_day=None) -> Optional[date]:
    """The session date when the rule can judge this holding but the frame has
    no bar for it (so the caller may fetch it), else None. A holding the rule
    cannot judge anyway (entered after that close, stop then unknown, intraday)
    never asks for a fetch."""
    day = judged_session(now, is_trading_day)
    if session_close(frame, day) is not None:
        return None
    return day if can_judge(position, now, cfg, is_trading_day) else None


def dividend_drop_after(position, day) -> float:
    """Row S27: the rupees per share the stop was lowered by for cash
    dividends whose ex-date is after `day` (pos.dividends_applied). 0.0 when
    none, or a record that cannot be read."""
    total = 0.0
    for d in getattr(position, "dividends_applied", None) or []:
        if not isinstance(d, dict) or not d.get("credited"):
            continue
        try:
            ex = date.fromisoformat(str(d.get("ex_date")))
            amt = float(d.get("amount") or 0.0) / float(d.get("ratio") or 1.0)
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        if ex > day and amt > 0:
            total += amt
    return total


def overdue(position, frame, now, cfg, is_trading_day=None) -> Optional[dict]:
    """{"date", "close", "stop", "stop_then", "stop_now"} when the last
    completed session closed at or under the stop in force then AND now, else
    None. `stop` is the lower of the two (the level the close was judged on)."""
    if getattr(cfg, "disable_exits", False):
        return None
    if getattr(position, "mode", "") == "intraday":
        return None
    day = judged_session(now, is_trading_day)
    close = session_close(frame, day)
    if close is None:
        return None
    close_at = datetime.combine(day, CLOSE_TIME, IST).astimezone(timezone.utc)
    entered = entered_at(position)
    if entered is not None and close_at <= entered:
        return None                                # not in the book at that close
    stop_now = stop_level(position, cfg)
    stop_then = stop_at(position, close_at, cfg)
    if stop_now is None or stop_then is None or stop_now <= 0 or stop_then <= 0:
        return None
    # Row S27 (review, 16 Dec): a cash dividend credited AFTER the judged close
    # lowered today's stop by the dividend; the judged close is on the
    # cum-dividend price, so it is compared with the stop on that same basis.
    stop_now = stop_now + dividend_drop_after(position, day)
    level = min(stop_now, stop_then)
    if close > level:
        return None
    return {"date": day.isoformat(), "close": round(close, 4), "stop": round(level, 4),
            "stop_then": round(stop_then, 4), "stop_now": round(stop_now, 4)}


def still_due(position, line: dict, now, cfg, is_trading_day=None) -> bool:
    """A recorded flag (a STOP_OVERDUE journal line) still describes what the
    next in-session check will do: it is about the session that check judges,
    the holding entered before that close, and the close is still at or under
    the current stop (a stop lowered since, or restated by a split, ends it)."""
    try:
        day = date.fromisoformat(str(line.get("close_date") or "")[:10])
        close, level = float(line.get("close")), float(line.get("stop"))
    except (TypeError, ValueError):
        return False
    if getattr(cfg, "disable_exits", False) or getattr(position, "mode", "") == "intraday":
        return False
    if day != next_check_session(now, is_trading_day):
        return False
    close_at = datetime.combine(day, CLOSE_TIME, IST).astimezone(timezone.utc)
    entered = entered_at(position)
    if entered is not None and close_at <= entered:
        return False
    stop_now = stop_level(position, cfg)
    if stop_now is None:
        return False
    stop_now = stop_now + dividend_drop_after(position, day)     # row S27, as in overdue()
    return close <= level and close <= stop_now
