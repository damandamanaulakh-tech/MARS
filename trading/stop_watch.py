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
- the most recent COMPLETED session's close (a bar dated before today, IST) is
  at or under the position's stop - the same stop check_exit uses (its own
  stop price, or the segment's stop percentage from entry when none is stored);
- that stop was already in force at that close: a close on or before the day
  the stop was last set or moved (entry, a recorded stop amendment such as the
  danger layer's tightening, a split/bonus restatement) does not count;
- the position is not intraday (squared off the same day) and exits are not
  turned off (buy-and-hold).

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


def stop_level(position, cfg) -> Optional[float]:
    """The stop check_exit uses: the position's own stop price, else the
    segment's stop percentage from the entry price."""
    stop = float(getattr(position, "stop_price", 0.0) or 0.0)
    if stop > 0:
        return stop
    entry = float(getattr(position, "entry_price", 0.0) or 0.0)
    pct = getattr(cfg, "stop_loss_pct", None)
    if entry <= 0 or pct is None:
        return None
    return entry * (1 + float(pct))


def stop_set_since(position) -> Optional[datetime]:
    """When the current stop came into force (UTC): the latest of the entry,
    a recorded amendment that moved the stop, and a split/bonus applied to the
    position (its ex-date, at the start of that day IST)."""
    times = []
    entry = _utc(getattr(position, "entry_date", None))
    if entry:
        times.append(entry)
    ev = getattr(position, "trade_evidence", None) or {}
    for a in ev.get("amendments") or []:
        before, after = (a.get("before") or {}), (a.get("after") or {})
        if before.get("stop") != after.get("stop"):
            when = _utc(a.get("at"))
            if when:
                times.append(when)
    for key in getattr(position, "ca_applied", None) or []:
        m = _ISO_DAY.search(str(key))
        if m:
            try:
                d = date.fromisoformat(m.group(1))
            except ValueError:
                continue
            times.append(datetime.combine(d, time(0, 0), IST).astimezone(timezone.utc))
    return max(times) if times else None


def last_completed_close(frame, now) -> Optional[tuple]:
    """(session date, close) of the latest daily bar dated before today (IST).
    A bar dated today may still be forming, so it never counts. None when the
    frame is missing or has no such bar."""
    if frame is None or getattr(frame, "empty", True) or "Close" not in getattr(frame, "columns", []):
        return None
    today = (_utc(now) or datetime.now(timezone.utc)).astimezone(IST).date()
    try:
        closes = frame["Close"]
        for idx in range(len(closes) - 1, -1, -1):
            stamp = closes.index[idx]
            d = stamp.date() if hasattr(stamp, "date") else date.fromisoformat(str(stamp)[:10])
            if d >= today:
                continue
            value = float(closes.iloc[idx])
            if value != value or value <= 0:      # NaN or not a price
                return None
            return d, value
    except Exception:
        return None
    return None


def overdue(position, frame, now, cfg) -> Optional[dict]:
    """{"date", "close", "stop", "stop_since"} when the position's last
    completed close was at or under the stop then in force, else None."""
    if getattr(cfg, "disable_exits", False):
        return None
    if getattr(position, "mode", "") == "intraday":
        return None
    stop = stop_level(position, cfg)
    if stop is None or stop <= 0:
        return None
    last = last_completed_close(frame, now)
    if last is None:
        return None
    day, close = last
    since = stop_set_since(position)
    close_at = datetime.combine(day, CLOSE_TIME, IST).astimezone(timezone.utc)
    if since is not None and close_at <= since:
        return None                                # the stop was set after that close
    if close > stop:
        return None
    return {"date": day.isoformat(), "close": round(close, 4), "stop": round(stop, 4),
            "stop_since": since.isoformat() if since else None}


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
