"""Last observed prices for valuation only; never executable quotes."""
from __future__ import annotations

from datetime import datetime, timezone
import math


def positive_price(value):
    if isinstance(value, bool):
        return None
    try:
        price = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def last_mark(position):
    record = getattr(position, "last_mark", None)
    if not isinstance(record, dict) or positive_price(record.get("price")) is None:
        return {}
    return record


def valuation_price(position, prices=None):
    """Pure read: offered valid price, retained observation, then cost basis."""
    offered = positive_price((prices or {}).get(position.ticker))
    if offered is not None:
        return offered
    retained = positive_price(last_mark(position).get("price"))
    return retained if retained is not None else float(position.entry_price)


def missing_marks(portfolio, prices=None):
    return [t for t, pos in portfolio.positions.items()
            if positive_price((prices or {}).get(t)) is None and not last_mark(pos)]


def remember(position, price, source, now, *, asof=None):
    """Record receipt time separately from provider time (not supplied yet)."""
    price = positive_price(price)
    if price is None:
        return
    when = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now
    position.last_mark = {
        "price": price, "source": source,
        "received_at": when.astimezone(timezone.utc).isoformat(),
        "asof": asof, "provider_time": None,
    }


def _date(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except (TypeError, ValueError):
        return None


def collect(portfolio, quotes, history, fallback, now):
    """Retain prices across partial responses without advancing carried dates.

    A daily row has only session precision. It cannot supersede a quote/fill
    received in the same session, and an undated scan fallback cannot replace
    an existing observation. Receipt of a quote is not proof of provider age.
    """
    result, evidence = {}, {}
    for ticker, pos in portfolio.positions.items():
        previous = last_mark(pos)
        source_this_pass = "carried" if previous else "entry_only"
        quote = positive_price((quotes or {}).get(ticker))
        # Row S20 (review of 15 Dec): a price on the other basis than the
        # holding (a split/bonus not settled yet, or an old price on the
        # day it was confirmed) is never remembered - it would mark the
        # unadjusted quantity at the new price and could trip the kill
        # switch. The last observed mark is carried instead.
        from .corporate_actions import price_conflict, split_in_history, unresolved, _ist_date
        today = _ist_date(now).isoformat()
        # ... nor a stored close while Upstox's divided history shows a split not
        # applied yet (row S7 part 2): that close is divided too
        open_action = unresolved(pos) or bool(split_in_history(pos, today))
        if quote is not None and price_conflict(pos, quote, today):
            quote = None
        if quote is not None:
            remember(pos, quote, "quote_response", now)
            source_this_pass = "quote_response"
        else:
            frame = (history or {}).get(ticker)
            close, bar_day = None, None
            if frame is not None:
                try:
                    series = frame["Close"].dropna()
                    bar_day = series.index[-1].date()
                    close = positive_price(series.iloc[-1])
                except (KeyError, IndexError, TypeError, ValueError, AttributeError):
                    pass
            entry_day = pos.entry_date.date()
            # Stored history can still contain pre-split per-share units while
            # its refresh is pending. It must not undo the adjusted mark.
            for action in getattr(pos, "ca_applied", []) or []:
                action_day = _date(str(action).partition("|")[2])
                if action_day is not None:
                    entry_day = max(entry_day, action_day)
            # Row S27: the same for a credited dividend - a close from before
            # its ex-date is on the cum-dividend price while the cash is booked
            for div in getattr(pos, "dividends_applied", []) or []:
                div_day = _date((div or {}).get("ex_date")) if isinstance(div, dict) else None
                if div_day is not None:
                    entry_day = max(entry_day, div_day)
            old_day = _date(previous.get("asof") or previous.get("received_at"))
            # Row S20: while a split/bonus is neither applied nor ruled out,
            # stored history is on an unknown basis (a top-up can merge
            # back-adjusted bars): the last observed mark is carried instead.
            history_newer = (not open_action) and (not previous or old_day is None or
                             (bar_day is not None and
                              (bar_day > old_day or
                               (bar_day == old_day and
                                previous.get("source") == "stored_close"))))
            if (close is not None and bar_day is not None
                    and entry_day <= bar_day <= now.date() and history_newer):
                # Identical history read again keeps its first receipt time.
                if not (previous.get("source") == "stored_close"
                        and previous.get("asof") == bar_day.isoformat()
                        and previous.get("price") == close):
                    remember(pos, close, "stored_close", now, asof=bar_day.isoformat())
                source_this_pass = "stored_close"
            elif not previous and frame is None:
                price = positive_price((fallback or {}).get(ticker))
                if price is not None:
                    remember(pos, price, "scan_close_undated", now)
                    source_this_pass = "scan_close_undated"
        record = last_mark(pos)
        if record:
            result[ticker] = float(record["price"])
        evidence[ticker] = {
            "price": valuation_price(pos),
            "basis": source_this_pass,
            "source": record.get("source", "entry_only"),
            "received_at": record.get("received_at"),
            "asof": record.get("asof"),
            "provider_time": record.get("provider_time"),
        }
    portfolio.mark_snapshot = {
        "at": now.isoformat(), "positions": evidence,
        "missing": missing_marks(portfolio, result),
        "quote_count": sum(r["basis"] == "quote_response" for r in evidence.values()),
        "carried_count": sum(r["basis"] == "carried" for r in evidence.values()),
        "complete": not missing_marks(portfolio, result),
        "provider_freshness_verified": False,
    }
    return result


def book_prices(portfolio, prices, today_iso: str, due=None):
    """A copy of `prices` without any held name's price on the other basis than
    its holding (price_conflict) - for the screens that value the book (review
    of 15 Dec, round 2: the dashboard and Positions showed a split that is
    still open as a false loss). Keeps a QuoteBatch's evidence. Never changes
    the caller's mapping (a shared cache may own it)."""
    from . import quote_evidence as qe
    from .corporate_actions import price_conflict
    if not prices:
        return prices
    drop = set()
    for t, pos in list(getattr(portfolio, "positions", {}).items()):
        if t in prices and price_conflict(pos, prices.get(t), today_iso):
            drop.add(t)
        elif t in prices and due and t in due:
            # row S23 (review): its split/bonus is due today and not applied to
            # the holding yet - a quote may already be on the new basis
            drop.add(t)
    if not drop:
        return prices
    return qe.select(prices, lambda t, v: t not in drop)
