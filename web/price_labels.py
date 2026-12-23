"""Row D23: one wording for where a holding's price comes from, on every screen,
and the three facts about the Upstox login the page header shows. Display only."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
WORDS = {"live": "live price", "delayed": "about 1 min delayed", "minute": "1-minute price", "daily_close": "last daily close",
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


def of(pos, prices, now: datetime | None = None) -> dict:
    """{kind, text, price}: a quote in hand, else the last price the book kept, else
    what was paid: the same order the engine values the book in."""
    from trading import quote_evidence as qe
    from trading.portfolio_marks import last_mark, positive_price, valuation_price
    now = now or datetime.now(timezone.utc)
    price = valuation_price(pos, prices)
    if positive_price((prices or {}).get(pos.ticker)) is not None:
        ev = qe.observation(prices, pos.ticker, now)
        if qe.executable(prices, pos.ticker, now, live_only=True):
            kind, at = "live", ""
        elif ev.get("source") == "yf_close":
            kind, at = "daily_close", ""
        elif ev.get("source") == "upstox_1min_delayed":
            fresh = ev.get("execution_eligible")
            kind, at = ("delayed", "") if fresh else ("minute", _when(ev.get("provider_at"), now))
        else:                                                     # a caller's own number, source unknown
            kind, at = "kept", ""
    else:
        mark = last_mark(pos)
        kind = "kept" if mark else "entry"
        at = "" if not mark else f"close of {mark['asof']}" if mark.get("asof") else _when(mark.get("received_at"), now)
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
    until = "" if not left else f"{(now + timedelta(hours=left)).astimezone(IST):%H:%M}"
    last = quote_router.LAST_LIVE.get("at")
    open_now = is_market_open(now.astimezone(IST))
    quiet = open_now and (last is None or (now - last).total_seconds() > QUIET_S)
    works = connected and left != 0.0
    return {"name": session.get("upstox_user_name") or "connected", "works": works, "good": works and not quiet,
            "login": ("login works, end time unknown" if left is None else f"login works until {until}") if works else "login expired, connect again",
            "price": f"last live price {_when(last.isoformat(), now)}" if last else "no live price since the app started"}
