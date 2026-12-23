"""Row S7 part 2: a split or bonus whose announcement did not reach the app.

On the ex-date Upstox divides its past prices by the ratio. Before the open (08:57
and 09:06), and shortly after a restart in the session, the app asks Upstox for the
last days of every held stock and lays them beside the prices it held the stock at
on those same days. Where all of them stand off by one known ratio, that ratio is
kept in memory for today. The exit pass uses it only if NSE's announcement is not
on record and the opening price itself is on the new basis
(trading/corporate_actions.action_from_history); nothing is changed or sold here.
"""
from __future__ import annotations

import logging
import math
import re
import threading
import time
from datetime import date, datetime, timedelta

from . import clock

log = logging.getLogger(__name__)
BUDGET_S, TIMEOUT_S = 150.0, 6.0
#: company events that also move past prices and are no split: never read as one
OTHER_EVENT = re.compile(r"demerg|arrangement|amalgam|merger|spin|reduction|rights|hive", re.I)
_LOCK = threading.Lock()


def _announced(sym: str, today: date) -> bool:
    """NSE names a share action or another company event for the stock around today:
    then the announcement decides, or a person does."""
    from trading import corporate_actions as ca
    near = {(today + timedelta(days=d)).isoformat() for d in range(-10, 4)}
    for r in ca.store_rows([sym]) + ca.remembered_rows(sym) + ca.window_rows(sym, today):
        if ca.iso_date(r.get("exDate") or r.get("ex_date")) in near:
            text = str(r.get("subject") or "")
            if ca.parse_subject(text).get("ratio") or OTHER_EVENT.search(text):
                return True
    return False


def run(where: str, now: datetime | None = None, client=None) -> dict:
    """{symbol: ratio} found, or {}. Never raises."""
    now = now or clock.ist_now()
    if not _LOCK.acquire(blocking=False):
        return {}
    try:
        return _run(where, now, client)
    except Exception:                                       # noqa: BLE001
        log.exception("[%s] splits from Upstox's history", where)
        return {}
    finally:
        _LOCK.release()


def _run(where: str, now: datetime, client) -> dict:
    from trading import corporate_actions as ca
    from trading.brokers.upstox_instruments import to_instrument_keys
    from trading.calendars import is_trading_day
    from trading.data import history_broker
    from . import state
    today = now.date()
    if not is_trading_day(today) or (now.hour, now.minute) >= (15, 30):
        return {}
    client = client or history_broker()
    if client is None:
        return {}
    p, iso = state.portfolio(), today.isoformat()
    marks = {}
    for t, pos in list(p.positions.items()):
        m = {d: float(v) for d, v in (getattr(pos, "session_marks", None) or {}).items() if d < iso}
        # a single day is evidence only beside the buy price: one bad price would read as a split
        if m and (len(m) > 1 or abs(math.log(pos.entry_price / next(iter(m.values())))) <= ca.MAX_SESSION_MOVE_LOG):
            marks[t] = m
    keys, until = to_instrument_keys(list(marks)), time.monotonic() + BUDGET_S
    found = dict(ca.from_history(iso))                      # a name that does not answer now keeps what was read earlier today
    asked = 0
    for t, m in marks.items():
        sym = ca.bare(t)
        if time.monotonic() > until:
            log.warning("[%s] splits from Upstox's history: out of time after %d of %d", where, asked, len(marks))
            break
        if t not in keys:
            continue
        try:
            df = client.ask_daily_candles(keys[t], min(m), iso, timeout=TIMEOUT_S)
        except Exception as e:                              # noqa: BLE001
            log.info("Upstox history of %s: %s", sym, e)
            continue
        asked += 1
        closes = {} if df is None else {d.date().isoformat(): float(c) for d, c in df["Close"].items()}
        ratio = ca.ratio_from_history(m, closes, iso)
        if ratio and not _announced(sym, today):
            if sym not in found:
                p.decision_journal.append({"ts": datetime.utcnow().isoformat(), "action": "CORPORATE_ACTION_SEEN_IN_PRICES", "ticker": t, "ratio": ratio,
                                           "marks": m, "upstox": {d: closes[d] for d in m if d in closes},
                                           "why": f"{t}: Upstox now gives its past prices divided by {ratio:g}, and no announcement is on record. If the price opens on "
                                                  f"that basis, the holding is restated before its stop is checked; if not, nothing changes (row S7)."})
            found[sym] = ratio
        else:
            found.pop(sym, None)
    ca.set_from_history(iso, found)
    log.info("[%s] splits from Upstox's history: %d of %d held stocks asked, %s", where, asked, len(marks), found or "none")
    return found
