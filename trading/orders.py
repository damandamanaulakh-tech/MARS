"""Owner order ticket — manual paper orders with qty, market/limit,
custom stop and target (user ask 2026-07-21: "let it decide but when i
want to do, then it must have that too").

Market orders fill immediately through the engine's normal entry path.
Limit orders rest here (portfolio.pending_orders) and are checked
after the 09:20 scan passes, on every 30-minute in-session pass, at
14:30 (whether or not the top-up scan itself runs), and after any manual
scan run. (Audit S-14, 2026-10-02: this used to name a "5-min intraday
tick" — that job only exists when the intraday scheduler is switched on,
which it is not on the live app.) Day
validity like a real broker: whatever is still open at the 15:25
square-off expires. Every placement, fill, cancel and expiry is
journaled — append-only, as ever. Paper book only, always.
"""

from __future__ import annotations

import logging
from datetime import datetime
from . import decision_evidence as de
from . import quote_evidence as qe

log = logging.getLogger(__name__)


def _journal(p, entry: dict) -> None:
    p.decision_journal.append(entry)


def place_limit(p, *, ticker: str, limit_price: float, qty: int = None,
                stop_pct: float = None, target_pct: float = None,
                now: datetime = None, mode: str = "nifty200_momentum") -> dict:
    """Rest a day-validity limit BUY. qty None = engine auto-size at fill.
    stop_pct/target_pct are positive percents (8 -> stop 8% below fill)."""
    from .owner_allocation import segment
    mode = segment(mode)
    now = now or datetime.utcnow()
    order = {
        "id": f"ORD-{now.strftime('%Y%m%d%H%M%S')}-{len(p.pending_orders) + 1}",
        "ticker": ticker,
        "mode": mode,
        "qty": int(qty) if qty else None,
        "limit_price": round(float(limit_price), 2),
        "stop_pct": float(stop_pct) if stop_pct else None,
        "target_pct": float(target_pct) if target_pct else None,
        "placed": now.isoformat(),
        "status": "open",
        "note": "",
    }
    p.pending_orders.append(order)
    _journal(p, {
        "ts": now.isoformat(), "action": "OWNER_ORDER_PLACED",
        "ticker": ticker, "order_id": order["id"], "mode": mode,
        "limit_price": order["limit_price"], "qty": order["qty"] or "auto",
        "why": (f"Owner limit order: BUY {order['qty'] or 'auto-size'} "
                f"@ ₹{order['limit_price']} or better, valid until 15:25 of its trading day "
                f"(the next trading day when placed after 15:25 or on a closed day)."),
    })
    p.save()
    return order


def cancel(p, order_id: str, why: str = "owner cancelled",
           now: datetime = None, timeout: float = None) -> bool:
    """Row S12 (owner 8 Dec, "Cancel waits its turn"): under the mode lock, so
    a fill already under way finishes first and the cancel then finds the
    order filled - an order is never both filled and cancelled. Raises
    modes.ModeBusy when a pass still holds the lock after `timeout` seconds
    (default MODE_LOCK_WAIT_S)."""
    from .modes import MODE_LOCK_WAIT_S, holding_mode_lock
    with holding_mode_lock(timeout=MODE_LOCK_WAIT_S if timeout is None else timeout):
        return _cancel_locked(p, order_id, why, now)


def _cancel_locked(p, order_id: str, why: str, now: datetime = None) -> bool:
    now = now or datetime.utcnow()
    for o in p.pending_orders:
        if o["id"] == order_id and o["status"] == "open":
            o["status"] = "cancelled"
            o["note"] = why
            _journal(p, {
                "ts": now.isoformat(), "action": "OWNER_ORDER_CANCELLED",
                "ticker": o["ticker"], "order_id": order_id, "why": why,
            })
            p.save()
            return True
    return False


def apply_custom_levels(pos, stop_pct: float = None,
                        target_pct: float = None, *, portfolio=None, now=None) -> str:
    """Overwrite the position's snapshot stop/target with the owner's own
    percents (positive numbers, measured from fill). Returns a note."""
    notes = []
    before = de.protection(pos)
    if stop_pct:
        pos.stop_price = round(pos.entry_price * (1 - abs(stop_pct) / 100), 2)
        pos.custom_levels = True
        # Row S25: both callers apply the ticket right after the buy, so the
        # owner's own stop is the width accepted at entry (the danger floor).
        if 0 < abs(stop_pct) < 100:
            pos.entry_stop_width = abs(stop_pct) / 100
            pos.entry_stop_width_source = "owner_ticket"
        notes.append(f"stop −{abs(stop_pct):g}% (₹{pos.stop_price})")
    if target_pct:
        pos.target_price = round(pos.entry_price * (1 + abs(target_pct) / 100), 2)
        pos.custom_levels = True
        notes.append(f"target +{abs(target_pct):g}% (₹{pos.target_price})")
        # Item 19: a hand-typed target always wins over the valuation /
        # k x ATR target and is never re-marked or re-targeted.
        if hasattr(pos, "val_target"):
            prev = (getattr(pos, "val_target", None) or {}).get("source")
            pos.val_target = {"source": "owner", "replaced": prev or "",
                              "reason": "hand-typed target on the order ticket"}
    de.amendment(pos, before, "OWNER_LEVELS", now, portfolio=portfolio,
                 details={"stop_pct": stop_pct, "target_pct": target_pct})
    return ", ".join(notes)


def _fill(engine, o: dict, price: float, now: datetime) -> None:
    """Open the position for a touched limit order via the engine's own
    entry path — the segment saved on the owner ticket."""
    p = engine.portfolio
    cfg = engine.cfg
    if o.get("status", "open") != "open":
        return      # row S12 review: another check filled, cancelled or expired it
    # Row S12 review: the "already held" check runs only inside the lock
    # (_fill_locked), after the status check - before the lock it could
    # cancel an order another check had just filled.

    # AUDIT S-6: held under the shared mode lock so a fill never interleaves
    # with a scan pass (it reads cash and the book the pass is changing).
    # Since F-17 the fill itself no longer flips cfg.mode.
    from .modes import MODE_LOCK_WAIT_S, ModeBusy, holding_mode_lock
    try:
        # Row S13 review of the map (M3): bounded, so a check that waits behind
        # a whole rotation never stalls its scheduler job (the next 30-minute
        # check would be skipped); the order stays open for the next check.
        with holding_mode_lock(timeout=MODE_LOCK_WAIT_S):
            _fill_locked(engine, o, price, now)
    except ModeBusy:
        o["note"] = "a scan is running; tried again at the next check"


def _fill_locked(engine, o: dict, price: float, now: datetime) -> None:
    """AUDIT F-17 (owner: "go for next", 2026-10-02), two changes:

    1. NO MODE FLIP. The fill used to set the SHARED cfg.mode to momentum and
       put it back afterwards; it now works on a segment COPY
       (`engine.mode_cfg`) and hands that copy to `engine._open`, so the
       live config is never touched.
    2. SAME SLIPPAGE AS EVERY ENGINE FILL, never above the limit. Engine fills
       pay `slippage_price` (5 bps); limit fills paid
       nothing, so they looked slightly better than any other trade. A limit
       order still can never fill above its own limit — the slipped price is
       capped there.
    """
    from .costs import slippage_price
    p = engine.portfolio
    if o.get("status", "open") != "open":
        # Row S12: another check filled, cancelled or expired it while this
        # one waited for the mode lock. Nothing to do; never overwrite it.
        return
    if _day_window_closed(p, o):
        return
    if p.entry_block_reason():
        o["note"] = p.entry_block_reason().replace("settings_not_read", "waits: your stored settings are not read yet")
        return  # keep the owner's instruction open for its normal retry/expiry
    from .owner_allocation import segment, available, refusal
    tkr = o["ticker"]
    try:
        mode = segment(o.get("mode"))
    except ValueError:
        o["status"], o["note"] = "cancelled", "bad_segment"
        _journal(p, {"ts": now.isoformat(), "action": "OWNER_ORDER_CANCELLED",
                     "ticker": tkr, "order_id": o["id"], "why": o["note"]})
        return
    if tkr in p.positions:
        o["status"], o["note"] = "cancelled", "already held when limit touched"
        _journal(p, {"ts": now.isoformat(), "action": "OWNER_ORDER_CANCELLED",
                     "ticker": tkr, "order_id": o["id"], "why": o["note"]})
        return
    cfg = engine.mode_cfg(mode)
    from .intraday_recovery import entry_allowed
    if (not entry_allowed(mode, now)
            or not entry_allowed(mode, datetime.utcnow())):
        # A new resting instruction can wait for the next session. Never
        # turn a late quote into a new same-day intraday holding.
        o["note"] = "intraday_entry_deadline: waiting for the next session"
        return
    quote = float(price)
    fill = min(slippage_price(quote, "BUY", cfg), float(o["limit_price"]))
    qty = o["qty"]
    if not qty:
        marks = {pos.ticker: pos.entry_price for pos in p.positions.values()}
        # AUDIT FIX A11 (2026-08-09): the one shared sizing entry point —
        # with no score/history it resolves to the owner's fixed rupee
        # amount under every sizing mode (a manual order is the owner's
        # own number), and manual fills can never drift from engine sizing.
        from .sizing import position_notional_for
        notional, _diag = position_notional_for(cfg, p.equity(marks))
        funds, _ = available(p, cfg, mode)
        qty = int(min(notional, funds) // fill)
        from . import fees
        try:
            qty = fees.affordable_qty(qty, fill, p.cash, mode, now, tkr)
        except ValueError as exc:
            o["note"] = str(exc)
            return
    why = refusal(p, cfg, mode, qty * fill)
    if qty < 1 or why:
        o["status"] = "cancelled"
        o["note"] = f"{why or 'insufficient_cash'} when limit touched ({mode})"
        _journal(p, {"ts": now.isoformat(), "action": "OWNER_ORDER_CANCELLED",
                     "ticker": tkr, "order_id": o["id"], "why": o["note"]})
        return
    # AUDIT FIX A4 (2026-08-09): carry the real scan score when one
    # exists (score 0.0 made refresh's score-decay auto-sell the owner's
    # deliberate pick), and tag the position owner_pick so the decay
    # exit never judges it. Stop/target/trail/max-hold still apply.
    score = 0.0
    components: dict = {}
    try:
        row = ((p.scan_matrix or {}).get("rows") or {}).get(tkr) or {}
        score = float(row.get("score") or 0.0)
        components = dict(row.get("c") or {})
    except Exception:
        pass
    decision = de.new(tkr, mode, "owner_limit", now)
    decision["selection_reference"] = {"decision_id": (o.get("last_decision") or {}).get("id"), "order_id": o["id"]}
    de.put(decision, "owner", o["id"], "resting owner instruction", passed=True, role="authority")
    de.put(decision, "limit_price", quote, o["limit_price"], passed=quote <= o["limit_price"])
    funds, left = available(p, cfg, mode)
    de.put(decision, "category_budget", qty * fill, left, state="skipped" if left is None else None, passed=left is None or qty * fill <= left)
    de.put(decision, "cash", qty * fill, p.cash, passed=qty * fill <= p.cash)
    pick = {"ticker": tkr, "score": score, "components": components,
            "decision": decision, "entry_path": "owner_limit",
            "quote_evidence": o.get("last_quote") or qe.observation({tkr: quote}, tkr, now),
            "timing_pass": True,
            "fill_source": "limit_order",
            "reasoning": (f"OWNER LIMIT ORDER {o['id']} filled @ ₹{fill:.2f} "
                          f"(quote ₹{quote:.2f}, limit ₹{o['limit_price']:.2f}) "
                          "— owner's call, regime halt overridden by owner.")}
    # Row S12 review (round 2): the open and this order's own record-keeping
    # are one step under the book lock (the owner's sales take only that lock,
    # "Sell anytime"). A sale landing after the open but before the order was
    # marked filled made the next line raise, left the order "open", and the
    # next check bought the same name again.
    with p._lock:
        if _day_window_closed(p, o):
            return      # round 3 (9 Dec): 15:25 passed while the fill waited for the book
        try:
            engine._open(pick, qty, fill, now, cfg=cfg)
        except ValueError as exc:
            if str(exc).startswith("category_budget_"):
                # Eligibility used an earlier allocation reading. Keep the day
                # order pending when the locked booking check finds less room.
                o["note"] = str(exc)
                gate = decision.get("gates", {}).get("category_budget_final", {})
                de.put(decision, "category_budget_final", gate.get("value"),
                       gate.get("threshold"), state="failed", reason=o["note"])
                de.journal_decision(p, decision, "waiting", o["note"])
                return
            if not str(exc).startswith(("intraday_", "costs_", "portfolio_save_", "quote_stale", "market_closed_at_booking")):
                raise
            o["note"] = str(exc)
            if o["note"].startswith("market_closed_at_booking"):
                # Row S13 review (9 Dec): recorded as the market-hours gate it is,
                # not as a missing-data one.
                de.put(decision, "market_session_final", "after_close", "Booked by 15:30:00 IST",
                       state="failed", reason=o["note"])
            else:
                de.put(decision, "portfolio_save" if o["note"].startswith("portfolio_save_") else "entry_data_final",
                       state="unavailable", reason=o["note"])
            de.journal_decision(p, decision, "waiting", o["note"])
            return
        pos = p.positions.get(tkr)
        note = ""
        if pos is not None:
            pos.tags.append("owner_pick")
            note = apply_custom_levels(pos, o["stop_pct"], o["target_pct"], portfolio=p, now=now)
            if note:
                pos.reasoning += f" Custom levels: {note}."
        o["status"] = "filled"
        o["filled_price"] = round(fill, 2)
        o["filled_qty"] = qty
        o["filled_ts"] = now.isoformat()
        _journal(p, {
            "ts": now.isoformat(), "action": "OWNER_ORDER_FILLED",
            "ticker": tkr, "order_id": o["id"], "qty": qty,
            "price": round(fill, 2), "quote": round(quote, 2),
            "why": (f"Limit ₹{o['limit_price']:.2f} touched at ₹{quote:.2f} — "
                    f"bought {qty} @ ₹{fill:.2f} (after the usual slippage, never "
                    f"above the limit)." + (f" {note}." if note else "")),
        })


def process_open_orders(engine, now: datetime = None) -> list:
    """Check every resting limit order against live quotes; fill the
    touched ones. Called wherever the engine already looks at prices."""
    p = engine.portfolio
    open_orders = [o for o in getattr(p, "pending_orders", []) or []
                   if o.get("status") == "open"]
    if not open_orders:
        return []
    # Owner order 2026-09-10: a fill is a trade. A resting order may WAIT
    # outside market hours — that is the point of resting — but it may not
    # execute against a price the market is not making. The 15:25 expiry pass
    # still runs; an unfilled day order still dies on time.
    supplied_now = now
    now = now or datetime.utcnow()
    # Round 3 (9 Dec): an order whose day validity ended (its 15:25 job was
    # missed - a restart across 15:25) is expired here, at the next check,
    # instead of reading "open" until the next day's 15:25 job.
    expired_now = _expire_past_validity(p, datetime.utcnow())
    if expired_now:
        open_orders = [o for o in open_orders if o.get("status") == "open"]
        if not open_orders:
            return expired_now
    if not engine._trading_allowed(now):
        return []
    from .quote_router import fetch_quotes
    tickers = sorted({o["ticker"] for o in open_orders})
    try:
        prices = fetch_quotes(tickers, upstox_client=engine.broker)
    except Exception as e:
        log.warning("Pending-order quote fetch failed: %s", e)
        return []
    actions = list(expired_now)      # "filled or expired" (round 3)
    observed = False
    for o in open_orders:
        fill_now = supplied_now or datetime.utcnow()
        if not engine._trading_allowed(fill_now):
            break
        q = prices.get(o["ticker"])
        o["last_quote"] = qe.observation(prices, o["ticker"], fill_now)
        d = de.new(o["ticker"], o.get("mode") or "nifty200_momentum", "owner_limit", fill_now)
        d["quote"] = o["last_quote"]
        de.put(d, "owner", o["id"], "resting owner instruction", passed=True, role="authority")
        de.put(d, "quote", d["quote"], "Positive routed quote", passed=qe.executable(prices, o["ticker"], fill_now),
               state="unavailable" if d["quote"]["source"] in ("unknown", "unavailable") else None)
        touched = bool(q and q > 0 and q <= o["limit_price"])
        de.put(d, "limit_price", q, {"at_or_below": o["limit_price"]}, passed=touched,
               state="unavailable" if not q else None)
        o["last_decision"] = d
        observed = True
        de.journal_decision(p, d, "touched" if touched else "waiting", "Limit check; fill and allocation recorded separately")
        if touched:
            if not qe.executable(prices, o["ticker"], fill_now):
                o["note"] = "quote_unavailable_or_non_executable"
                continue
            _fill(engine, o, float(q), fill_now)
            if o["status"] != "open":
                actions.append(o["id"])
    if actions or observed:
        p.save()
    return actions


_DAY_ORDER_CUTOFF_IST = (15, 25)


def _day_window_closed(p, o) -> bool:
    """Row S13 (owner 8 Dec, "Expire at 15:25"): True when this order may not
    fill now. A day order never fills after its day's 15:25 - even when the
    15:25 expiry waited behind a running scan, or never ran (a restart across
    15:25): it is expired. One placed after 15:25 waits for the next session
    and expires at that day's 15:25 (review of 9 Dec). Checked before the fill
    and again inside the book lock, right before the booking (round 3)."""
    clock = datetime.utcnow()
    if _past_day_validity(o, clock):
        o["status"], o["note"] = "expired", "day validity over (15:25)"
        _journal(p, {"ts": clock.isoformat(), "action": "OWNER_ORDER_EXPIRED",
                     "ticker": o["ticker"], "order_id": o["id"],
                     "why": f"Limit ₹{o['limit_price']:.2f}: day validity ended at 15:25 before it could fill."})
        return True
    if _after_day_cutoff(clock):
        o["note"] = "placed after 15:25 - waits for the next session"
        return True
    return False


def _placed_ist(o: dict):
    """The order's placement time in IST, or None when it cannot be read."""
    from zoneinfo import ZoneInfo
    from .intraday_recovery import utc
    try:
        return utc(datetime.fromisoformat(str(o.get("placed") or ""))).astimezone(ZoneInfo("Asia/Kolkata"))
    except (TypeError, ValueError):
        return None


def _validity_end(placed_ist):
    """Row S13 review (9 Dec): a day order is valid until the first 15:25 IST on
    a trading day at or after it was placed. One placed at or after 15:25, or on
    a day the market is shut (an evening or weekend "for the next session"),
    belongs to the next trading day. Reads the shared calendar, never changes it."""
    from datetime import time, timedelta
    from .calendars import is_trading_day
    cutoff = time(*_DAY_ORDER_CUTOFF_IST)
    day = placed_ist.date()
    if placed_ist.time() >= cutoff or not is_trading_day(day):
        day += timedelta(days=1)
        for _ in range(31):
            if is_trading_day(day):
                break
            day += timedelta(days=1)
    return datetime.combine(day, cutoff, placed_ist.tzinfo)


def valid_until_ist(o: dict):
    """The moment (IST) this order's day validity ends, or None when its
    placement time cannot be read. For the resting-orders table."""
    placed = _placed_ist(o)
    return None if placed is None else _validity_end(placed)


def _past_day_validity(o: dict, now: datetime) -> bool:
    """Row S13 (owner 8 Dec, "Expire at 15:25"): the order's day validity has
    ended - it is at or after the first 15:25 IST on a trading day at or after
    its placement. Before the 9 Dec review this matched only an order placed the
    same day before 15:25, so an order whose 15:25 expiry was missed (a restart
    across 15:25) or one placed the evening before could fill on a later day."""
    from .intraday_recovery import utc
    placed = _placed_ist(o)
    if placed is None:
        return False
    return utc(now).astimezone(placed.tzinfo) >= _validity_end(placed)


def _after_day_cutoff(now: datetime) -> bool:
    """Row S13 review (9 Dec): no limit order fills at or after 15:25 IST; an
    order placed after 15:25 waits for the next session."""
    import os
    from datetime import time
    from zoneinfo import ZoneInfo
    from .intraday_recovery import utc
    # Tests and backtests only (never set in render.yaml - a guard test pins
    # that), as calendars.is_market_open and intraday_recovery.in_session do:
    # suites run at whatever hour CI wakes up. Day validity is NOT exempt.
    if os.environ.get("SB_IGNORE_MARKET_HOURS") == "1":
        return False
    return utc(now).astimezone(ZoneInfo("Asia/Kolkata")).time() >= time(*_DAY_ORDER_CUTOFF_IST)


def _expire_past_validity(p, now: datetime) -> list:
    """Expire, under the mode lock (never waiting for it), every open order
    whose day validity has ended. Returns their ids; none when a pass holds the
    lock (that pass's own fills expire such an order, and the 15:25 job runs)."""
    from .modes import ModeBusy, holding_mode_lock
    if not any(o.get("status") == "open" and _past_day_validity(o, now)
               for o in getattr(p, "pending_orders", []) or []):
        return []
    try:
        with holding_mode_lock(timeout=0):
            done = []
            for o in getattr(p, "pending_orders", []) or []:
                if o.get("status") == "open" and _past_day_validity(o, now):
                    o["status"], o["note"] = "expired", "day validity over (15:25)"
                    _journal(p, {"ts": now.isoformat(), "action": "OWNER_ORDER_EXPIRED",
                                 "ticker": o["ticker"], "order_id": o["id"],
                                 "why": f"Limit ₹{o['limit_price']:.2f}: day validity ended at 15:25 (its expiry job did not run)."})
                    done.append(o["id"])
            if done:
                p.save()
            return done
    except ModeBusy:
        return []


def expire_day_orders(p, now: datetime = None) -> int:
    """15:25 square-off moment: day validity ends — expire what's left.
    Row S12: under the mode lock, so a fill under way finishes first."""
    from .modes import holding_mode_lock
    with holding_mode_lock():
        return _expire_locked(p, now)


def _expire_locked(p, now: datetime = None) -> int:
    now = now or datetime.utcnow()
    n = 0
    for o in getattr(p, "pending_orders", []) or []:
        # Row S13 review (9 Dec): only an order whose day validity has ended -
        # one placed after today's 15:25 (a late job) belongs to the next
        # session. An order whose placement time cannot be read expires, as
        # every open order did before.
        if o.get("status") == "open" and (_placed_ist(o) is None or _past_day_validity(o, now)):
            o["status"] = "expired"
            o["note"] = "day validity over (15:25)"
            _journal(p, {
                "ts": now.isoformat(), "action": "OWNER_ORDER_EXPIRED",
                "ticker": o["ticker"], "order_id": o["id"],
                "why": f"Limit ₹{o['limit_price']:.2f} never touched today.",
            })
            n += 1
    if n:
        p.save()
    return n
