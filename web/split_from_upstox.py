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
_ANSWERED: dict = {}                    # {"day": IST day, "names": the stocks read today, "at": the last run, "left": not answered}


def _announced(sym: str, today: date, price: float) -> list | None:
    """The share ratios NSE names around today; None when something else is announced
    that moves past prices, or a split still to come: then nothing is read."""
    from trading import corporate_actions as ca
    near, out = {(today + timedelta(days=d)).isoformat() for d in range(-10, 4)}, []
    for r in ca.store_rows([sym]) + ca.remembered_rows(sym) + ca.window_rows(sym, today):
        day, text = ca.iso_date(r.get("exDate") or r.get("ex_date")), str(r.get("subject") or "")
        if day not in near:
            continue
        ratio = ca.parse_subject(text).get("ratio")
        if OTHER_EVENT.search(text) or (ca.parse_dividend(text) or 0) > BIG_DIVIDEND * price or (ratio and day > today.isoformat()):
            return None
        if ratio:
            out.append(float(ratio))
    return out


def _marks(pos, iso: str) -> dict:
    from trading import corporate_actions as ca
    m = {d: v for d, v in ((d, ca._f(v)) for d, v in (getattr(pos, "session_marks", None) or {}).items()) if d < iso and v and v > 0}
    # a single day is evidence only beside the buy price: one bad price would read as a split
    if len(m) == 1 and not (pos.entry_price > 0 and abs(math.log(pos.entry_price / next(iter(m.values())))) <= ca.MAX_SESSION_MOVE_LOG):
        return {}
    return m


def run(where: str, now: datetime | None = None, client=None, budget_s: float = BUDGET_S, wait_s: float = 0.0,
        unread_only: bool = False) -> dict:
    """{symbol: ratio} read today, or {}. Never raises."""
    now = now or clock.ist_now()
    if not _LOCK.acquire(timeout=wait_s):
        return {}
    try:
        return _run(where, now, client, budget_s, unread_only)
    except Exception:                                       # noqa: BLE001
        log.exception("[%s] splits from Upstox's history", where)
        return {}
    finally:
        _LOCK.release()


def first_of_day(where: str, now: datetime | None = None, client=None) -> None:
    """Before an exit check: nothing when every held stock was read today (08:57). Else one
    reading now - a restart lost it, or the app slept through it - and later, at most every
    ten minutes, a short one for the stocks that did not answer."""
    now = now or clock.ist_now()
    if _ANSWERED.get("day") != now.date().isoformat() or _ANSWERED["at"].time() < EARLY <= now.time():
        run(where, now, client, budget_s=FIRST_S, wait_s=FIRST_S)
    elif _ANSWERED["left"] and now - _ANSWERED["at"] >= timedelta(minutes=10):
        run(where, now, client, budget_s=AGAIN_S, unread_only=True)


def _run(where: str, now: datetime, client, budget_s: float, unread_only: bool) -> dict:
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
    if _ANSWERED.get("day") != iso:
        _ANSWERED.clear()
        _ANSWERED.update(day=iso, names=set(), left=[])
    _ANSWERED["at"] = now
    p, read = state.portfolio(), _ANSWERED["names"]
    marks = {t: m for t, m in ((t, _marks(pos, iso)) for t, pos in list(p.positions.items())) if m}
    keys = to_instrument_keys(list(marks))
    todo = sorted((t for t in marks if t in keys and not (unread_only and t in read)), key=lambda t: t in read)     # the unread first
    found, until = dict(ca.from_history(iso)), time.monotonic() + budget_s        # a stock that does not answer now keeps what was read earlier

    def ask(t):
        if time.monotonic() > until:
            return t, None
        try:
            df = client.ask_daily_candles(keys[t], min(marks[t]), iso, timeout=TIMEOUT_S)
        except Exception as e:                              # noqa: BLE001
            log.info("Upstox history of %s: %s", t, e)
            return t, None
        return t, {} if df is None else {d.date().isoformat(): float(c) for d, c in df["Close"].items()}

    with ThreadPoolExecutor(AT_ONCE) as pool:
        for t, closes in pool.map(ask, todo):
            if closes is None:
                continue
            read.add(t)
            sym, m = ca.bare(t), marks[t]
            told = _announced(sym, today, m[max(m)])
            if told is not None:                            # an open action keeps its ratio after NSE's row leaves the window
                told += [float(r["ratio"]) for r in (getattr(p.positions.get(t), "ca_pending", None) or {}).values()
                         if isinstance(r, dict) and r.get("state") in ca.UNRESOLVED and r.get("ratio")]
            ratio = None if told is None else ca.ratio_from_history(m, closes, iso, told)
            if ratio == 1 and not told:
                ratio = None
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
    left = _ANSWERED["left"] = [t for t in todo if t not in read]
    if left and not _ANSWERED.get("named") and where != "08:57":
        _ANSWERED["named"] = True
        p.decision_journal.append({"ts": datetime.utcnow().isoformat(), "action": "CORPORATE_ACTION_PRICES_UNREAD", "tickers": left[:40], "count": len(left),
                                   "why": f"Upstox's price history of {len(left)} held stock(s) could not be read today: a split of theirs that NSE has not announced would "
                                          f"read as a fall (row S7)."})
    log.info("[%s] splits from Upstox's history: %d of %d held stocks read, %s", where, len(todo) - len(left), len(todo), found or "none")
    return found
