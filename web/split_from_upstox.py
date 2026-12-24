"""Row S7 part 2: the ratio of a split or bonus from Upstox's own price history.

On the ex-date Upstox divides its past prices by the ratio. Before the open (08:57
and 09:06) the app asks Upstox for the last days of every held stock and lays them
beside the prices it held the stock at on those same days. The ratio they stand off
by is kept in memory for today; nothing is changed or sold here. The exit pass uses it
(trading/corporate_actions) when no announcement is on record, or when the announced
ratio does not explain the price - each time only if the live price is on that basis.
"""
from __future__ import annotations

import logging
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as clock_time, timedelta

from . import clock

log = logging.getLogger(__name__)
BUDGET_S, TIMEOUT_S, AT_ONCE = 100.0, 6.0, 4
FIRST_S, AGAIN_S = 60.0, 10.0           # how long an exit check waits for it at most
EARLY = clock_time(8, 50)               # Upstox may not have divided its prices before this
#: events that may move past prices and are no split; a dividend above this share of the
#: price too (Upstox divided OFSS by 1.139 and STAR by 1.152 for theirs in 2014)
OTHER_EVENT = re.compile(r"demerg|arrangement|amalgam|merger|spin|reduction|rights|hive", re.I)
BIG_DIVIDEND = 0.03
_LOCK = threading.Lock()
_READ: dict = {}                        # {"day": IST day, "at": the last finished run, "read": {stock: when it last answered}, "left": those that did not}


def _announced(rows: list, today: date, price: float) -> list | None:
    """The share ratios NSE names around today; None when something else is announced
    that moves past prices, or a split still to come: then nothing is read."""
    from trading import corporate_actions as ca
    near, out = {(today + timedelta(days=d)).isoformat() for d in range(-10, 4)}, []
    for r in rows:
        day, text = ca.iso_date(r.get("exDate") or r.get("ex_date")), str(r.get("subject") or "")
        if day not in near:
            continue
        ratio = ca.parse_subject(text).get("ratio")
        if OTHER_EVENT.search(text) or (ca.parse_dividend(text) or 0) > BIG_DIVIDEND * price or (ratio and day > today.isoformat()):
            return None
        if ratio and float(ratio) not in out:
            out.append(float(ratio))                        # the same row can stand in two lists
    return out


def _marks(pos, iso: str) -> dict:
    """The prices the holding was valued at on earlier days, by day."""
    from trading import corporate_actions as ca
    m = {d: v for d, v in ((d, ca._f(v)) for d, v in (getattr(pos, "session_marks", None) or {}).items()) if d < iso and v and v > 0}
    if not m:
        ref = ca.reference_mark(pos, {"symbol": ca.bare(pos.ticker), "ex_date": iso}, iso)
        m = {ref[0]: float(ref[1])} if ref and ref[0] < iso else {}
    # a single day is evidence only beside the buy price or an announcement: one bad price
    # would read as a split
    if len(m) == 1 and not ca.unresolved(pos) and not (pos.entry_price > 0 and abs(math.log(pos.entry_price / next(iter(m.values())))) <= ca.MAX_SESSION_MOVE_LOG):
        return {}
    return m


def run(where: str, now: datetime | None = None, client=None, budget_s: float = BUDGET_S, wait_s: float = 0.0, only_owed: bool = False) -> dict:
    """{symbol: ratio} read today, or {}. Never raises. `only_owed`: nothing when, by the
    time the lock is free, every stock has answered."""
    now = now or clock.ist_now()
    if not _LOCK.acquire(timeout=wait_s):
        return {}
    try:
        return {} if only_owed and _owed(now) is None else _run(where, now, client, budget_s, only_owed and _owed(now) == "some")
    except Exception:                                       # noqa: BLE001
        log.exception("[%s] splits from Upstox's history", where)
        return {}
    finally:
        _LOCK.release()


def _owed(now: datetime) -> str | None:
    """"all": nothing was read today since 08:50; "some": stocks that did not answer, ten
    minutes on; None: nothing to ask."""
    if _READ.get("day") != now.date().isoformat() or _READ["at"].time() < EARLY <= now.time():
        return "all"
    return "some" if _READ["left"] and now - _READ["at"] >= timedelta(minutes=10) else None


def first_of_day(where: str, now: datetime | None = None, client=None) -> None:
    """Before an exit check: nothing when every held stock was read today (08:57). Else one
    reading now - a restart lost it, or the app slept through it - and later, at most every
    ten minutes, a short one for the stocks that did not answer. A check that starts while
    another is reading waits for it."""
    now = now or clock.ist_now()
    if _LOCK.locked() or _owed(now):
        run(where, now, client, FIRST_S if _owed(now) != "some" else AGAIN_S, wait_s=FIRST_S, only_owed=True)


def _run(where: str, now: datetime, client, budget_s: float, only_left: bool) -> dict:
    from trading import corporate_actions as ca
    from trading.brokers.upstox_instruments import to_instrument_keys
    from trading.calendars import is_trading_day
    from trading.data import history_broker
    from . import state
    today, iso = now.date(), now.date().isoformat()
    if not is_trading_day(today) or (now.hour, now.minute) >= (15, 30):
        return {}
    client = client or history_broker()
    if client is None:
        return {}
    p, until = state.portfolio(), time.monotonic() + budget_s
    read = _READ["read"] if _READ.get("day") == iso else {}
    marks = {t: m for t, m in ((t, _marks(pos, iso)) for t, pos in list(p.positions.items())) if m}
    keys = to_instrument_keys(list(marks))
    todo = sorted((t for t in marks if t in keys and not (only_left and t not in _READ["left"])), key=lambda t: read.get(t, datetime.min))     # longest unread first
    stored = {}
    for r in ca.store_rows(sorted(map(ca.bare, todo))):     # one read of the database for all
        stored.setdefault(str(r.get("symbol") or ""), []).append(r)
    found, answered, late = dict(ca.from_history(iso)), set(), set()       # a stock that does not answer now keeps what was read earlier

    def ask(t):
        if time.monotonic() > until:
            late.add(t)
            return t, None
        try:
            df = client.ask_daily_candles(keys[t], min(marks[t]), iso, timeout=TIMEOUT_S)
        except Exception as e:                              # noqa: BLE001
            log.info("Upstox history of %s: %s", t, e)
            return t, None
        return t, {} if df is None else {d.date().isoformat(): float(c) for d, c in df["Close"].items()}

    with ThreadPoolExecutor(AT_ONCE) as pool:
        for t, closes in pool.map(ask, todo):
            pos = p.positions.get(t)
            if closes is None or pos is None:
                continue
            read[t] = now
            answered.add(t)
            sym, m = ca.bare(t), marks[t]
            told = _announced(stored.get(sym, []) + ca.remembered_rows(sym) + ca.window_rows(sym, today), today, m[max(m)])
            if told is not None:                            # an open action keeps its ratio after NSE's row leaves the window
                told += [float(r["ratio"]) for r in (getattr(pos, "ca_pending", None) or {}).values()
                         if isinstance(r, dict) and r.get("state") in ca.UNRESOLVED and r.get("ratio") and float(r["ratio"]) not in told]
            ratio = None if told is None else ca.ratio_from_history(m, closes, iso, told)
            if ratio and ratio != 1 and sym not in found and not any(ca.same_ratio(ratio, r) for r in told):
                p.decision_journal.append({"ts": datetime.utcnow().isoformat(), "action": "CORPORATE_ACTION_SEEN_IN_PRICES", "ticker": t, "ratio": ratio,
                                           "announced": told, "marks": m, "upstox": {d: closes[d] for d in m if d in closes},
                                           "why": f"{t}: Upstox now gives its past prices divided by {ratio:g}; "
                                                  + (f"the announced ratio is {' and '.join(f'{r:g}' for r in told)}" if told else "no announcement is on record")
                                                  + ". If the price opens on that basis, the holding is restated before its stop is checked; if not, nothing changes (row S7)."})
            if ratio:
                found[sym] = ratio
            else:
                found.pop(sym, None)
            ca.set_from_history(iso, found)                 # at once: an exit check may be running
    # refused just now, or not reached in time and not read since 08:50 either
    left = [t for t in todo if t not in answered and not (t in late and t in read and read[t].time() >= EARLY)]
    named = _READ["named"] if _READ.get("day") == iso else set()
    new = [t for t in left if t not in named] if where != "08:57" and now.time() >= EARLY else []
    if new:
        named = named | set(new)
        p.decision_journal.append({"ts": datetime.utcnow().isoformat(), "action": "CORPORATE_ACTION_PRICES_UNREAD", "tickers": new[:40], "count": len(new),
                                   "why": f"Upstox's price history of {len(new)} held stock(s) could not be read today: a split of theirs that NSE has not announced would "
                                          f"read as a fall (row S7)."})
    _READ.clear()
    _READ.update(day=iso, at=now, read=read, left=left, named=named)                # only now: a check that began meanwhile has waited
    log.info("[%s] splits from Upstox's history: %d of %d held stocks read, %s", where, len(answered), len(todo), found or "none")
    return found
