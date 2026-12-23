"""Shipment set 2, part 2 (owner, 24 Dec 2026): what each holding and pick risks.
Rows U1 (rupees and stop width), U13 (reward and the win rate it needs), U24 (overnight
gaps), Z3 (size against a day's trading), F8 step 1 (charges against the target).

Read only: stored daily prices, the book and the last scan's picks. No buy, size or stop
reads it."""
from __future__ import annotations

import logging
import math
import threading
import time
from datetime import datetime, timedelta

import numpy as np

from trading import category_budget as cb
from trading import fees
from trading import targets as T
from trading.corporate_actions import applied_after
from trading.exit_levels import trail_level
from trading.history_store import records_to_df
from trading.portfolio_marks import valuation_price

from .trade_report import _num

log = logging.getLogger("sourceborn.web")

YEARS = 2
ROWS = 520                      # about two years of trading days
JUMP = -0.30                    # a deeper overnight move is a split or a demerger, not a gap
BUSY = 20                       # trading days a usual day's trading is read from
BIG = 0.02                      # a trade over 2% of a usual day's trading is marked
KEEP_S = 1800


def reading(frame) -> dict:
    """What the stored days say of one stock."""
    if frame is None or frame.empty:
        return {}
    f = frame[["Open", "High", "Low", "Close", "Volume"]].tail(ROWS)
    f = f[np.isfinite(f[["Open", "High", "Low", "Close"]].to_numpy(dtype=float)).all(axis=1) & (f[["Open", "Close"]].to_numpy(dtype=float) > 0).all(axis=1)]
    if f.empty:
        return {}
    o, c = f["Open"].to_numpy(dtype=float), f["Close"].to_numpy(dtype=float)
    out = {"close": float(c[-1]), "day": f.index[-1].date().isoformat(), "atr": T.atr(f), "days": len(f)}
    gaps = o[1:] / c[:-1] - 1 if len(f) > 1 else np.array([])
    real = np.where(gaps > JUMP, gaps, 0.0)
    if len(real) and real.min() < 0:
        n = int(real.argmin())
        out.update(gap=float(real[n]), gap_day=f.index[n + 1].date().isoformat())
    out["jumps"] = int((gaps <= JUMP).sum())
    money = (f["Close"].astype(float) * f["Volume"].astype(float)).tail(BUSY)
    out["usual"] = float(money.median()) if len(money) == BUSY and money.notna().all() and money.median() > 0 else None
    return out


def charges(price: float, qty: int, mode: str, ticker: str, day, bps: float, both: bool) -> float | None:
    """Charges and slippage of the sale, and of the buy too for a pick, as a share of the price."""
    kind = fees.product(mode)
    try:
        cost = fees.charge(qty, price, "SELL", kind, day, ticker, dp=kind == "delivery")["total"]
        if both:
            cost += fees.charge(qty, price, "BUY", kind, day, ticker)["total"]
    except ValueError:                                      # a fund, an unknown share group: no charge table
        return None
    return cost / (qty * price) + bps / 1e4 * (2 if both else 1)


def line(ticker: str, price: float, qty: int, stop, target, read: dict, cost, equity: float) -> dict:
    """One stock's risk, from `price` on. Shares of the price unless it says rupees."""
    out = {"ticker": ticker, "price": price, "qty": qty, "value": qty * price, "stop": stop, "target": target, "cost": cost, "day": read.get("day"),
           "risk": None, "rupees": None, "book": None, "atrs": None, "reward": None, "needs": None, "times": None, "gap": read.get("gap"), "gap_day": read.get("gap_day"),
           "gap_rupees": None, "gap_past_stop": False, "of_day": None, "under": False, "jumps": read.get("jumps", 0)}
    if stop and stop >= price:
        out["under"] = True
    elif stop and stop > 0:
        out["risk"] = 1 - stop / price
        out["rupees"], out["book"] = out["risk"] * out["value"], out["risk"] * out["value"] / equity if equity > 0 else None
        out["atrs"] = (price - stop) / read["atr"] if read.get("atr") else None
    if target and target > price:
        out["reward"] = target / price - 1
        if cost:
            out["times"] = out["reward"] / cost
        if out["risk"]:
            # p x (reward - cost) = (1 - p) x (risk + cost)
            out["r"], out["needs"] = out["reward"] / out["risk"], (out["risk"] + (cost or 0.0)) / (out["risk"] + out["reward"])
    if out["gap"]:
        out["gap_rupees"] = -out["gap"] * out["value"]
        out["gap_past_stop"] = out["risk"] is not None and -out["gap"] > out["risk"]
    if read.get("usual"):
        out["of_day"] = out["value"] / read["usual"]
    return out


def joined(closes):
    """The closes with a move beyond 30% in a day taken out: prices before a demerger, or
    before a wrong stored day, are brought to the level after it."""
    step = closes / closes.shift(1)
    jump = step.where((step - 1).abs() > -JUMP, 1.0).fillna(1.0)
    return closes * jump[::-1].cumprod()[::-1].shift(-1, fill_value=1.0)


def read_all(tickers: list, nifty=None) -> dict:
    """{ticker: reading}, a few dozen stocks at a time. With Nifty's closes, each stock's
    movement with Nifty (beta, up to a year of days) too."""
    from trading.valuation_context import beta
    from . import db
    out = {}
    for i in range(0, len(tickers), 60):
        for t, doc in db.history_docs(tickers[i:i + 60], rows=ROWS, strict=db.mongo_expected()).items():
            frame = records_to_df(doc)
            out[t] = reading(frame)
            if nifty is not None and out[t]:
                out[t]["beta"] = beta(joined(frame["Close"].astype(float)), nifty).get("beta")
    return out


def stands_at(pos, read: dict) -> tuple:
    """(price, reading) of a holding: its last stored close, unless that day is before the buy
    or before a split or dividend the holding has taken since - those closes are on the old
    basis. Then the price the app last saw for it, and no daily range."""
    if not read.get("close"):
        return float(pos.entry_price), read
    if read["day"] < (pos.entry_date + timedelta(hours=5, minutes=30)).date().isoformat():
        return float(pos.entry_price), read
    if applied_after(pos, read["day"]) or any(str(d.get("ex_date") or "")[:10] > read["day"] for d in getattr(pos, "dividends_applied", None) or []):
        return valuation_price(pos), {**read, "atr": None}
    return read["close"], read


def sells_at(pos, price: float, cfg) -> tuple:
    """(price, trailing) the app sells this holding at: its stop, or its trailing stop when
    that stands higher. As trading/exits.check_exit, score fall not counted."""
    stop = _num(pos.stop_price) or 0.0
    stop = stop if stop > 0 else float(pos.entry_price) * (1 + float(cfg.stop_loss_pct))
    trail = trail_level(pos, price, None, cfg, score_available=False) or 0.0
    return max(stop, trail), trail > stop


def holdings(portfolio, reads: dict, equity: float, bps: float, today, rules) -> list:
    """`rules(pos)` = the exit settings of the segment the holding was bought under."""
    rows = []
    for ticker, pos in list(portfolio.positions.items()):
        price, read = stands_at(pos, reads.get(ticker) or {})
        mode, (stop, trailing) = getattr(pos, "mode", "") or cb.MOMENTUM, sells_at(pos, price, rules(pos))
        row = line(ticker, price, int(pos.qty), stop, _num(pos.target_price), read, charges(price, int(pos.qty), mode, ticker, today, bps, both=False), equity)
        row.update(segment=cb.LABELS.get(cb.category_of(pos), mode), trailing=trailing, locked=int(pos.qty) * (stop - float(pos.entry_price)))
        rows.append(row)
    return sorted(rows, key=lambda r: (not r["under"], -(r["rupees"] or 0)))


def limits(engine, cfg, mode: str, equity: float, now) -> tuple:
    """(cap, share) the engine puts on the size of a scan buy: the measured-Kelly cap in
    rupees or None, and the crowd-fear / drawdown cut. As engine._plan_entry; reads only."""
    from trading.ifr import held_throttle_snapshot
    from trading.measured_kelly import live_clip_pct, measure
    p, modes, cap = engine.portfolio, tuple(getattr(cfg, "measured_kelly_modes", ()) or ()), None
    if getattr(cfg, "measured_kelly_enabled", False) and (not modes or mode in modes):
        mk = measure(p.trades, fraction=float(cfg.kelly_fraction or 0.29), min_trades=int(cfg.measured_kelly_min_trades or 0),
                     full_confidence=int(cfg.measured_kelly_full_confidence or 300), clip_pct=live_clip_pct(), category=mode if modes else None)
        cap = engine._measured_kelly_cap_for(mk, cfg, equity)
    fear = held_throttle_snapshot(now, last_fire_date=p.last_ifr_fire_date, ratio_last_fire_date=p.last_ifr_ratio_fire_date)
    return cap, min(float(fear.sizing_multiplier), float(getattr(engine.drawdown_gov, "sizing_multiplier", 1.0) or 1.0))


def shares(cfg, wanted: float, price: float, cap, share: float) -> int:
    """Whole shares of one buy: rounded down, up only to reach the smallest trade (risk.can_open)."""
    from trading.engine import TradingEngine
    from trading.risk import min_trade_value
    if wanted <= 0:
        return 0
    wanted = min(wanted, cap) if cap is not None else wanted
    least, qty = min_trade_value(cfg, wanted), int(wanted // price)
    if qty * price < least:
        qty = math.ceil(least / price)
    return TradingEngine._throttled_qty(qty, share, price, float(getattr(cfg, "position_slab_value", 0) or 0))


def picks(engine, reads: dict, cfg, equity: float, now, limit: int = 50) -> tuple:
    """(rows, segment, note). The last pass's picks, each at the size, stop and target the
    engine gives a buy at the stored close, before the limits of cash and sector."""
    from trading.sizing import position_notional_for
    portfolio, today = engine.portfolio, (now + timedelta(hours=5, minutes=30)).date()
    mode = (portfolio.scan_matrix or {}).get("mode") or cb.MOMENTUM
    label = cb.LABELS.get(mode, mode)
    if mode == "intraday":
        return [], label, "Intraday's stop and target come from 5-minute prices at the moment of the buy."
    rows, (cap, share) = [], limits(engine, cfg, mode, equity, now)
    for pk in (portfolio.last_scan_picks or [])[:limit]:
        t, frame = pk.get("ticker"), reads.get("frames", {}).get(pk.get("ticker"))
        read = reads.get(t) or {}
        if not read.get("close") or t in portfolio.positions:
            continue
        price = read["close"]
        size = float(position_notional_for(cfg, equity, score=pk.get("score"), close=frame["Close"].dropna() if frame is not None else None)[0] or 0.0)
        qty = shares(cfg, size, price, cap, share)
        if qty < 1:
            continue
        buy = {"ticker": t, "history": frame}               # a copy of its own: the engine notes its reasons on it
        stop, target = engine._stop_for(buy, price, cfg=cfg), engine._target_for(buy, price, cfg=cfg, now=now)
        row = line(t, price, qty, stop, target, read, charges(price, qty, mode, t, today, cfg.slippage_bps, both=True), equity)
        rows.append({**row, "score": pk.get("score"), "valued": (buy.get("target_diag") or {}).get("source") == "valuation"})
    return rows, label, ""


_LOCK, _KEPT = threading.Lock(), {}


def view() -> dict:
    """Both tables, kept for half an hour or until the book or the picks change."""
    from . import db, market_whatif, state, valuation_view
    engine = state.engine()
    p, cfg = engine.portfolio, engine.cfg
    names, held = [pk.get("ticker") for pk in (p.last_scan_picks or [])[:50] if pk.get("ticker") and pk.get("ticker") not in p.positions], dict(p.positions)
    sig = (tuple(sorted((t, x.qty, x.stop_price or 0, x.target_price or 0, len(getattr(x, "dividends_applied", None) or [])) for t, x in held.items())), tuple(names), str(p.last_scan))
    with _LOCK:
        if _KEPT.get("sig") == sig and time.monotonic() - _KEPT["t"] < KEEP_S:
            return _KEPT["r"]
        try:
            now = datetime.utcnow()
            today = (now + timedelta(hours=5, minutes=30)).date()
            vix, nifty = valuation_view._index_field("india_vix_close"), valuation_view._index_field("nifty_close")
            reads = read_all(sorted(held), nifty)
            frames = {t: records_to_df(d) for t, d in db.history_docs(names, rows=ROWS, strict=db.mongo_expected()).items()}
            reads.update({t: reading(f) for t, f in frames.items()}, frames=frames)
            mode = (p.scan_matrix or {}).get("mode") or cb.MOMENTUM
            equity = float(p.cash) + sum(x.qty * stands_at(x, reads.get(t) or {})[0] for t, x in held.items())
            rows = holdings(p, reads, equity, cfg.slippage_bps, today, lambda pos: engine._exit_cfg(pos, cfg))
            found, label, note = picks(engine, reads, engine.mode_cfg(mode), equity, now)
            r = {"rows": rows, "picks": found, "segment": label, "note": note, "equity": equity, "asof": now + timedelta(hours=5, minutes=30), "under": sum(x["under"] for x in rows), "vix": bool(getattr(cfg, "vix_sizing_enabled", False)),
                 "total": sum(x["rupees"] or 0 for x in rows), "gap_total": sum(x["gap_rupees"] or 0 for x in rows), "unread": [x["ticker"] for x in rows if not x["day"]],
                 "fall": market_whatif.book_fall(rows, {t: (reads.get(t) or {}).get("beta") for t in held}),
                 "past": sum(x["gap_past_stop"] for x in rows), "big": sum((x["of_day"] or 0) > BIG for x in rows), "limit": BIG}
            if r["fall"]:
                r["put"] = market_whatif.put_cost(r["fall"]["moves_with"], float(vix.iloc[-1]) if vix is not None and len(vix) else None)
                r["vix_day"], r["vix_old"] = (f"{vix.index[-1]:%d %b %Y}", (today - vix.index[-1].date()).days > 7) if r["put"] else ("", False)
                r["fall"]["nifty"] = nifty is not None
        except Exception as e:                                  # noqa: BLE001
            log.exception("risk sheet")
            return {"error": type(e).__name__, "rows": [], "picks": []}
        _KEPT.update(sig=sig, t=time.monotonic(), r=r)
        return r
