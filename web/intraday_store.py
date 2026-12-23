"""Row D39: every session's 5-minute bars of the Intraday list, kept.

Plumbing for a later test: which hundred stocks the Intraday scan read that day,
and their bars. Nothing here is read by a buy or a sell. Upstox serves past days
too, so a missed session is made up for a week; the list of the day is what nobody
else keeps.
"""
from __future__ import annotations

import logging
import math
import time
from datetime import date, datetime

log = logging.getLogger(__name__)
FEED = "intraday_bars"
MAKE_UP = 5                                # sessions looked back for a missed one
BUDGET_S = 420
CLOSED_AT = (15, 40)                       # today's bars are complete after it
_BARS = 75                                 # 09:15 to 15:30


def clean(frame, day: date) -> tuple[list, int]:
    """([[minutes after 09:15, open, high, low, close, volume]], rows refused): the
    regular session's bars of `day`, each once, on the 5-minute grid, possible prices."""
    import pandas as pd
    out, refused = {}, 0
    for stamp, row in zip(frame.index, frame[["Open", "High", "Low", "Close", "Volume"]].itertuples(index=False)):
        ts = pd.Timestamp(stamp)
        ts = ts.tz_convert("Asia/Kolkata") if ts.tzinfo else None
        if ts is None or ts.date() != day:
            refused += 1
            continue
        at = (ts.hour - 9) * 60 + ts.minute - 15
        if not 0 <= at < 5 * _BARS:                       # the closing auction after 15:30 is no session bar
            continue
        o, h, l, c, v = (float(x) for x in row)
        if at % 5 or ts.second or at in out or not all(map(math.isfinite, (o, h, l, c, v))) or min(o, h, l, c) <= 0 \
                or v < 0 or h < max(o, c) or l > min(o, c):
            refused += 1
            continue
        out[at] = [at, o, h, l, c, int(v)]
    return [out[k] for k in sorted(out)], refused


def day_list(day: date) -> list:
    """The Intraday list as the scan picks it: the most-traded names of the scan
    list over the twenty stored sessions before `day`."""
    import pandas as pd
    from trading.history_store import records_to_df
    from . import db, state
    eng = state.engine()
    pool = eng.scan_universe()[0]
    frames = {}
    for i in range(0, len(pool), 200):
        for t, doc in db.history_docs(pool[i:i + 200], 40, strict=True).items():      # a refused read must not make the list
            df = records_to_df(doc)
            if df is not None:
                frames[t] = df[df.index < pd.Timestamp(day)]
    if not frames:
        raise RuntimeError("no stored daily prices to pick the list from")
    return eng._intraday_universe(pool, frames)[0]


def _wants(head: dict | None) -> list | None:
    """The stocks to ask for: all (None) for a day not kept yet; later those without a
    bar, and each one with a gap until it has answered once more (a late answer; a
    halted stock stays short)."""
    if not head:
        return None
    n = head["counts"]
    return [t for t in head["names"] if not n.get(t) or (n[t] < _BARS and t not in head["again"])]


def keep_day(day: date, today: date, client, names: list, budget_s: float, have: dict | None = None) -> dict:
    """Fetch and store one session; {day, names, counts, bars, short, failed, again,
    stored}. An answer with fewer bars than the one already kept changes nothing."""
    from trading.brokers.upstox_instruments import to_instrument_keys
    from . import db
    until, keys = time.monotonic() + budget_s, to_instrument_keys(names)
    counts, docs, ask = dict((have or {}).get("counts") or {}), [], _wants(have)
    again = set((have or {}).get("again") or [])
    for t in names if ask is None else ask:
        try:
            if time.monotonic() > until:
                raise TimeoutError("out of time")
            past = {} if day == today else {"from_date": day.isoformat(), "to_date": day.isoformat()}
            bars, refused = clean(client.get_intraday_frame(keys[t], interval_minutes=5, timeout=8.0, **past), day)
        except Exception as e:                            # noqa: BLE001
            log.info("5-minute bars of %s on %s: %s", t, day, e)
            continue
        if refused:
            log.info("5-minute bars of %s on %s: %d refused", t, day, refused)
        if counts.get(t):
            again.add(t)
        if len(bars) > counts.get(t, 0):
            counts[t] = len(bars)
            docs.append({"_id": f"{day}|{t}", "day": day.isoformat(), "ticker": t, "bars": bars})
    head = {"day": day.isoformat(), "names": list(names), "counts": counts, "bars": sum(counts.values()),
            "short": [t for t in names if 0 < counts.get(t, 0) < _BARS], "failed": [t for t in names if not counts.get(t)],
            "again": sorted(again), "at": datetime.utcnow().isoformat(timespec="seconds")}
    head["stored"] = db.save_intraday_day(head, docs)          # without a bar too: the list of the day is what nobody else keeps
    return head


def run(where: str, now=None, client=None) -> dict:
    """The session just over, and any of the week's still missing. Never raises."""
    from . import db, resource_feed
    try:
        got = _run(now, client)
    except Exception as e:                                # noqa: BLE001
        log.exception("[%s] 5-minute bars", where)
        got = {"why": f"{type(e).__name__}: {e}"}
    if got and db.is_connected():
        resource_feed.record_attempt(FEED, "FAILED" if got.get("why") else "OK", got.get("why") or "")
    return got


def _run(now, client) -> dict:
    from trading.corporate_actions import recent_sessions
    from trading.data import history_broker
    from . import db, state
    from .clock import ist_now
    if not db.is_connected():
        return {}
    now = now or ist_now()
    today = now.date()
    days = [d for d in recent_sessions(today, MAKE_UP) if d != today.isoformat() or (now.hour, now.minute) >= CLOSED_AT]
    held = {h["day"]: h for h in db.load_intraday_days(MAKE_UP + 3, strict=True)}
    owed = [d for d in days if _wants(held.get(d)) != []]
    client = client or getattr(state.engine(), "broker", None) or history_broker()
    if client is None:
        raise RuntimeError("no Upstox client")
    until, done, bad = time.monotonic() + BUDGET_S, [], []
    for iso in owed:
        day = date.fromisoformat(iso)
        names = (held.get(iso) or {}).get("names") or day_list(day)
        got = keep_day(day, today, client, names, until - time.monotonic(), held.get(iso))
        done.append({k: v for k, v in got.items() if k not in ("names", "counts", "again")})
        if got["stored"] < 0 or got["failed"]:
            bad.append(f"{iso}: " + ("the database did not confirm it" if got["stored"] < 0 else
                                     f"no bars for {len(got['failed'])} of {len(names)} stocks"))
    return {"days": done, "why": "; ".join(bad)}


def source_row(now_ist: datetime) -> dict:
    """The line on the data-sources page."""
    from trading.corporate_actions import recent_sessions
    from . import db
    try:
        heads, days = db.load_intraday_days(1, strict=True), db.count_intraday_days()
    except Exception:                                     # noqa: BLE001
        heads, days = None, 0
    sessions = recent_sessions(now_ist.date(), 2)
    due = sessions[0] if sessions[0] != now_ist.date().isoformat() or (now_ist.hour, now_ist.minute) >= (16, 0) else sessions[1]
    h = (heads or [{}])[0]
    return {"key": FEED, "name": "5-minute bars of the Intraday list", "url": "https://upstox.com/developer/api-documentation/v3/get-historical-candle-data",
            "kind": "Market data", "as_of": h.get("day") or "", "last_attempt": "", "last_success": h.get("at") or "", "error": "",
            "status": "UNKNOWN" if heads is None else "DATA_NEEDED" if not h else "STALE" if h["day"] < due else "PARTIAL" if h.get("failed") else "STORED",
            "reason": ("The database could not be read just now." if heads is None else "No session stored yet." if not h else
                       f"{h['bars']:,} bars of {len(h['names']) - len(h['failed'])} of {len(h['names'])} stocks on the last day"
                       + (f", {len(h['short'])} of them with a gap" if h.get("short") else "") + f". {days} session(s) kept."),
            "remedy": "Automatic at 15:50 and 18:20 IST; a missed session is made up for a week. Kept for a later test; no rule reads it."}
