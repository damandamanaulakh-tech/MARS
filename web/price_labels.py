"""Row D23: one wording for where a holding's price comes from, on every screen,
and the three facts about the Upstox login the page header shows. Display only."""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
WORDS = {"live": "live price", "closed": "last traded price", "delayed": "about 1 min delayed", "minute": "1-minute price", "daily_close": "last daily close",
         "kept": "last kept price", "entry": "entry price"}
QUIET_S = 900                      # with the market open, no live price for this long is worth an amber dot


def _when(stamp, now: datetime) -> str:
    """"12:46", or "22 Dec 15:29" for another day; "" for no readable time."""
    try:
        t = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return ""
    t = (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(IST)
    return t.strftime("%H:%M") if t.date() == now.astimezone(IST).date() else f"{t.day} {t:%b %H:%M}"


def _session(now: datetime) -> str:
    """The trading day whose last trade Upstox repeats while the market is shut: "23 Dec".
    Nothing from 09:00 to 09:15: once the pre-open orders are matched (about 09:08) it is
    today's first price, until then yesterday's last."""
    from trading.calendars import is_trading_day
    t = now.astimezone(IST)
    if time(9, 0) <= t.time() < time(9, 15) and is_trading_day(t.date()):
        return ""
    day = t.date() if t.time() >= time(9, 15) else t.date() - timedelta(days=1)
    for _ in range(15):
        if is_trading_day(day):
            break
        day -= timedelta(days=1)
    return f"{day.day} {day:%b}"


def own_basis(portfolio, prices):
    """The prices the screens may show: a holding whose split or bonus is still open keeps
    its last price on its own basis (rows S20, S23). One step for Dashboard, Positions and the download."""
    from trading.corporate_actions import _ist_date
    from trading.portfolio_marks import book_prices
    from . import state
    today = _ist_date(datetime.now(timezone.utc)).isoformat()
    try:
        due = state.engine()._ca_due_not_applied(list(prices or {}), today)
    except Exception:                                   # noqa: BLE001
        due = set()
    return book_prices(portfolio, prices, today, due=due)


def of(pos, prices, now: datetime | None = None) -> dict:
    """{kind, text, price}: a quote in hand, else the last price the book kept, else
    what was paid: the same order the engine values the book in."""
    from trading import quote_evidence as qe
    from trading.calendars import is_market_open
    from trading.portfolio_marks import last_mark, positive_price, valuation_price
    now = now or datetime.now(timezone.utc)
    price = valuation_price(pos, prices)
    if positive_price((prices or {}).get(pos.ticker)) is not None:
        ev = qe.observation(prices, pos.ticker, now)
        if qe.executable(prices, pos.ticker, now, live_only=True):
            open_now = is_market_open(now.astimezone(IST))
            kind, at = ("live", "") if open_now else ("closed", _session(now))
        elif ev.get("source") == "yf_close":
            kind, at = "daily_close", ""
        elif ev.get("source") == "upstox_1min_delayed":
            fresh = ev.get("execution_eligible")
            kind, at = ("delayed", "") if fresh else ("minute", _when(ev.get("provider_at"), now))
        else:                                                     # a caller's own number, source unknown
            kind, at = "kept", ""
    else:
        mark = last_mark(pos)
        kind = "kept" if mark and mark.get("source") != "entry_fill" else "entry"       # the app's own fill is no market price
        at = "" if kind == "entry" else f"close of {mark['asof']}" if mark.get("source") == "stored_close" and mark.get("asof") else _when(mark.get("received_at"), now)
    return {"kind": kind, "price": price, "text": WORDS[kind] + (f", {at}" if at else "") + (", not the market" if kind == "entry" else "")}


def summary(kinds) -> str:
    """"12 live price, 3 last kept price" for a whole book; one word when all agree."""
    kinds = list(kinds)
    if not kinds:
        return "no open positions"
    if len(set(kinds)) == 1:
        return f"all {len(kinds)}: {WORDS[kinds[0]]}" + (", not the market" if kinds[0] == "entry" else "")
    return ", ".join(f"{kinds.count(k)} {WORDS[k]}" for k in WORDS if k in kinds)


def login(request=None, now: datetime | None = None) -> dict | None:
    """The header's three facts: which account, until when the login works, and when
    the last live price came. None when no account is linked. The engine's own login
    decides, never the browser's cookie; nothing here asks the network or the database."""
    from trading import quote_router
    from trading.calendars import is_market_open
    from . import state
    now = now or datetime.now(timezone.utc)
    broker = getattr(state._ENGINE, "broker", None)               # no start-up from a page header
    session = getattr(request, "session", None) or {}
    connected = broker is not None and broker.is_connected()
    if not connected and not session.get("upstox_token"):
        return None
    left = broker.hours_until_expiry() if connected else 0.0
    refused = getattr(broker, "refused_at", None) if connected else None
    last = quote_router.LAST_LIVE.get("at")
    open_now = is_market_open(now.astimezone(IST))
    quiet = open_now and (last is None or (now - last).total_seconds() > QUIET_S)
    works = connected and left != 0.0 and not refused
    name = (getattr(broker, "user_name", None) if connected else session.get("upstox_user_name")) or "connected"
    if works:                                                     # every Upstox login ends at 03:30, whenever it began
        said = "login works, end time unknown" if left is None else "login works until 03:30"
    else:
        said = f"Upstox refused the login at {_when(refused.isoformat(), now)}, connect again" if refused else "login expired, connect again"
    return {"name": name, "works": works, "good": works and not quiet, "login": said,
            "price": f"last live price {_when(last.isoformat(), now)}" if last else "no live price since the app started"}
