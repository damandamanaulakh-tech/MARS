"""Dashboard fix, owner order 2026-12-01 ("Lets first fix the dashboad ...
ask me, explain me for each and then ship"), and their later rule: "no rules
for money and buying selling or anything change with dashboard changes".
Display only, each choice pinned here:

  * fund strip: Capital · Invested · Current value · Cash · Reserved (blocked)
    · Free to buy · Total now · Result since start · Open P&L (Reserved + Free
    to buy = Cash, the same arithmetic as the buying gate, which is untouched);
  * segment table: no Share / Free, "Bought today" beside "Released today"
    and a one-line day walk of the common cash, from the book's own records;
  * index cards: the day change is measured from the previous session's
    close (Upstox net_change, else the stored close of EXACTLY the previous
    session) — never from ohlc.close, which after the bell is today's price;
  * an hourly evening re-ask for today's official daily bar (no trading runs
    overnight; the 09:20 refresh still runs before every scan);
  * the Structural flags card moved unchanged to the Scan / Watchlist page;
  * the market state as a small label in the top bar of every page.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi.testclient import TestClient

from trading import category_budget as cb
from trading.config import Config
from trading.flags import compute_flags
from trading.paper import ClosedTrade, PaperPosition, Portfolio
from web import auth as auth_mod, market_panels as mp, state
from web.clock import ist_today_iso
from web.main import app

IST = ZoneInfo("Asia/Kolkata")


def _client() -> TestClient:
    c = TestClient(app)
    r = c.post("/login", data={"email": "owner@sourceborn.in",
                               "password": auth_mod._SEEDED_PWD})
    assert r.status_code == 200
    return c


def _order(oid, qty, price, day_iso, fee=0.0, paid=True):
    return {"id": oid, "qty": qty, "remaining_qty": float(qty), "price": price,
            "date_ist": day_iso, "product": "delivery",
            "fee": {"total": fee}, "remaining_fee": fee, "cash_paid": paid}


def _pos(t, qty, entry, mode, *, orders=None, when=None):
    p = PaperPosition(ticker=t, qty=qty, entry_price=entry,
                      entry_date=when or datetime(2026, 11, 20, 4, 0),
                      sector="IT", peak_price=entry, entry_score=70.0,
                      reasoning="fixture", mode=mode)
    if orders is not None:
        p.cost_basis = {"orders": orders}
    return p


def _closed(t, qty, entry, exit_, mode, *, allocs=(), credit=None):
    now = datetime.utcnow()
    ev = {"entry_allocations": list(allocs)}
    if credit is not None:
        ev["cash_credit"] = credit
    return ClosedTrade(ticker=t, qty=qty, entry_date=now - timedelta(hours=1),
                       exit_date=now, entry_price=entry, exit_price=exit_,
                       gross_pnl=(exit_ - entry) * qty, costs=0.0,
                       net_pnl=(exit_ - entry) * qty, reason="TAKE_PROFIT",
                       sector="IT", entry_score=70.0, reasoning="fixture",
                       mode=mode, cost_evidence=ev)


# ----------------------------------------------------------- the money trail

def test_bought_today_counts_every_buy_once_and_the_day_walk_balances(tmp_path):
    today = ist_today_iso()
    old = "2026-11-02"
    cfg = Config(state_dir=str(tmp_path))
    p = Portfolio.fresh(cfg)
    p.positions = {
        # bought today (fee paid at the buy) plus an older order on the same name
        "A.NS": _pos("A.NS", 15, 100.0, "swing",
                     orders=[_order("a-old", 5, 90.0, old, fee=9.0),
                             _order("a-new", 10, 100.0, today, fee=20.0)]),
        # bought today and partly sold today: the open position still holds the
        # order, so the sold part must not count it a second time
        "B.NS": _pos("B.NS", 15, 50.0, "short",
                     orders=[_order("b-1", 20, 50.0, today, fee=10.0)]),
        # entered by hand today: no order record, its value is what cash paid
        "E.NS": _pos("E.NS", 2, 300.0, "positional", orders=None,
                     when=datetime.utcnow()),
    }
    p.trades = [
        _closed("B.NS", 5, 50.0, 52.0, "short", credit=260.0,
                allocs=[{"order_id": "b-1", "qty": 5, "entry_date_ist": today,
                         "booked_allocation": 2.5, "cash_paid_at_buy": True}]),
        # bought and fully sold today: counted from its own allocation
        _closed("C.NS", 8, 100.0, 112.5, "short", credit=900.0,
                allocs=[{"order_id": "c-1", "qty": 8, "entry_date_ist": today,
                         "booked_allocation": 5.0, "cash_paid_at_buy": True}]),
        # one order bought today, sold today in two parts: one buy, both costs
        _closed("F.NS", 3, 40.0, 41.0, "swing", credit=123.0,
                allocs=[{"order_id": "f-1", "qty": 3, "entry_date_ist": today,
                         "booked_allocation": 0.6, "cash_paid_at_buy": True}]),
        _closed("F.NS", 2, 40.0, 42.0, "swing", credit=84.0,
                allocs=[{"order_id": "f-1", "qty": 2, "entry_date_ist": today,
                         "booked_allocation": 0.4, "cash_paid_at_buy": True}]),
        # bought weeks ago, sold today: cash came back, nothing bought today
        _closed("D.NS", 10, 95.0, 100.0, "nifty200_momentum", credit=1000.0,
                allocs=[{"order_id": "d-1", "qty": 10, "entry_date_ist": old,
                         "booked_allocation": 3.0, "cash_paid_at_buy": True}]),
    ]
    t = mp.money_trail_today(p, today)
    assert t["bought"] == 10 * 100 + 20 * 50 + 8 * 100 + 2 * 300 + 5 * 40
    assert t["bought_n"] == 5
    assert t["spent"] == t["bought"] + 20.0 + 10.0 + 5.0 + 0.6 + 0.4
    assert t["back"] == 260.0 + 900.0 + 123.0 + 84.0 + 1000.0 and t["exact"] is True
    assert t["by_cat"]["swing"] == {"cost": 1200.0, "n": 2}
    assert t["by_cat"]["short"] == {"cost": 1800.0, "n": 2}
    assert t["by_cat"]["positional"] == {"cost": 600.0, "n": 1}
    assert cb.MOMENTUM not in t["by_cat"]
    # the fund rows and the day walk read the same trail
    f = mp.fund_summary(p, cfg, {}, kinds=["live"] * 0)
    rows = {r["category"]: r for r in f["rows"]}
    assert (rows["short"]["bought_today"], rows["short"]["bought_today_n"]) == (1800.0, 2)
    walk = f["trail"]
    assert walk["start_cash"] + walk["back"] - walk["spent"] == f["cash"]


def test_a_close_without_a_stored_cash_credit_marks_the_walk_approximate(tmp_path):
    cfg = Config(state_dir=str(tmp_path))
    p = Portfolio.fresh(cfg)
    p.trades = [_closed("OLD.NS", 10, 100.0, 110.0, "swing")]
    t = mp.money_trail_today(p, ist_today_iso())
    assert t["exact"] is False and t["back"] == 1100.0


# -------------------------------------------------------------- index cards

def test_price_sessions_follow_the_trading_calendar():
    at = lambda s: datetime.fromisoformat(s).replace(tzinfo=IST)  # noqa: E731
    assert mp._price_sessions(at("2026-12-01T20:49")) == (date(2026, 12, 1), date(2026, 11, 30))
    # before the open the card's price is the last session's close
    assert mp._price_sessions(at("2026-12-01T08:00")) == (date(2026, 11, 30), date(2026, 11, 27))
    assert mp._price_sessions(at("2026-12-02T10:00")) == (date(2026, 12, 2), date(2026, 12, 1))
    assert mp._price_sessions(at("2026-12-05T12:00")) == (date(2026, 12, 4), date(2026, 12, 3))


class _Broker:
    def __init__(self, quotes):
        self.quotes = quotes

    def get_quote(self, key):
        return self.quotes.get(key)


def _strip(monkeypatch, quotes, rows, sessions):
    from trading import data_refresh as dr, quote_router
    from trading.brokers.upstox_instruments import INDEX_KEYS
    eng = state.engine()
    monkeypatch.setattr(eng, "broker", _Broker({INDEX_KEYS[s]: q for s, q in quotes.items()}))
    monkeypatch.setattr(state, "quote_source_status", lambda: {"healthy": True})
    monkeypatch.setattr(quote_router, "fetch_quotes", lambda syms: {})
    frame = pd.DataFrame(rows)
    monkeypatch.setattr(dr, "extend_index_df", lambda df, *a, **k: (frame, len(frame)))
    monkeypatch.setattr(mp, "_price_sessions", lambda now=None: sessions)
    return {c["label"]: c for c in mp.index_strip()}


def _row(day, nifty):
    return {"trade_date": pd.Timestamp(day), "nifty_close": nifty,
            "sensex_close": 85000.0, "bank_nifty_close": 64000.0,
            "india_vix_close": 16.0}


def test_after_the_bell_ohlc_close_is_never_the_reference(monkeypatch):
    """The live bug: ohlc.close == last_price after the close, so the card
    printed +0.00 in green on a down day. With no net_change the stored close
    of exactly the previous session is the reference."""
    q = {"^NSEI": {"last_price": 25893.25, "ohlc": {"close": 25893.25}}}
    cards = _strip(monkeypatch, q,
                   [_row("2026-11-27", 26000.0), _row("2026-11-30", 26150.55)],
                   (date(2026, 12, 1), date(2026, 11, 30)))
    n = cards["NIFTY 50"]
    assert round(n["chg"], 2) == -257.30 and n["up"] is False
    assert n["vs"] == "Mon 30 Nov" and n["hist_asof"] == "Mon 30 Nov 2026"


def test_upstox_net_change_is_preferred_when_the_quote_carries_it(monkeypatch):
    q = {"^NSEI": {"last_price": 25893.25, "ohlc": {"close": 25893.25},
                   "net_change": -78.30}}
    cards = _strip(monkeypatch, q, [_row("2026-11-30", 26150.55)],
                   (date(2026, 12, 1), date(2026, 11, 30)))
    assert round(cards["NIFTY 50"]["chg"], 2) == -78.30
    # Upstox's own reference: the card names no date it cannot vouch for
    # (before 09:15 the pre-open quote may already be today's)
    assert cards["NIFTY 50"]["vs"] is None


def test_an_older_stored_close_is_never_passed_off_as_the_day_move(monkeypatch):
    """Only EXACTLY the previous session may serve as the reference: a
    two-day move printed as a day move is the 2026-07-31 error."""
    q = {"^NSEI": {"last_price": 25893.25, "ohlc": {"close": 25893.25}}}
    cards = _strip(monkeypatch, q, [_row("2026-11-27", 26000.0)],
                   (date(2026, 12, 1), date(2026, 11, 30)))
    assert cards["NIFTY 50"]["chg"] is None and cards["NIFTY 50"]["vs"] is None


# ----------------------------------------------------------- evening re-ask

def _evening(monkeypatch, rows, trading_day=True, sectors=None, fresh=None):
    from trading import calendars, data as tdata, data_refresh as dr
    from web import db, scheduler
    calls, saved = [], []
    monkeypatch.setattr(calendars, "is_trading_day", lambda d=None: trading_day)
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(dr, "stored_index_rows", lambda: rows)
    monkeypatch.setattr(db, "load_sector_rows", lambda since_iso="": sectors or [])
    monkeypatch.setattr(db, "save_index_rows", lambda r: saved.extend(r) or len(r))
    monkeypatch.setattr(tdata, "history_broker", lambda: object())
    monkeypatch.setattr(dr, "fetch_index_tail", lambda b, last: fresh or [])
    monkeypatch.setattr(scheduler, "_weekly_index_refresh", lambda: calls.append("index"))
    monkeypatch.setattr(scheduler, "_sector_index_refresh", lambda: calls.append("sector"))
    scheduler._evening_close_refresh()
    return calls, saved


def _full(day):
    return {"date": day, "nifty_close": 1.0, "sensex_close": 1.0,
            "india_vix_close": 1.0, "bank_nifty_close": 1.0}


def test_the_evening_job_asks_until_todays_bars_are_all_stored(monkeypatch):
    from trading import data_refresh as dr
    today = ist_today_iso()
    all_sectors = [{"date": today, "sector": k} for k in dr.SECTOR_INDEX_KEYS]
    # nothing yet: both refreshes
    assert _evening(monkeypatch, [_full("2026-11-27")])[0] == ["index", "sector"]
    # index done, sectors done: nothing
    assert _evening(monkeypatch, [_full(today)], sectors=all_sectors) == ([], [])
    # index done, sectors NOT done: the sectors are still asked for
    assert _evening(monkeypatch, [_full(today)], sectors=all_sectors[:3])[0] == ["sector"]
    # a holiday: nothing
    assert _evening(monkeypatch, [_full("2026-11-27")], trading_day=False)[0] == []


def test_a_partial_index_row_is_completed_and_merged_never_left(monkeypatch):
    from trading import data_refresh as dr
    today = ist_today_iso()
    part = {"date": today, "nifty_close": 26_000.0}
    fresh = [{"date": today, "sensex_close": 85_000.0, "india_vix_close": 15.0,
              "bank_nifty_close": 60_000.0}]
    all_sectors = [{"date": today, "sector": k} for k in dr.SECTOR_INDEX_KEYS]
    calls, saved = _evening(monkeypatch, [_full("2026-11-30"), part],
                            sectors=all_sectors, fresh=fresh)
    assert calls == [] and len(saved) == 1
    row = saved[0]
    assert row["nifty_close"] == 26_000.0 and row["sensex_close"] == 85_000.0
    assert all(row.get(f"{px}_close") for px in dr.INDEX_FIELDS.values())


def test_the_evening_job_is_registered_hourly_after_the_close():
    src = open("web/scheduler.py").read()
    assert ('_evening_close_refresh, "cron",\n'
            '            day_of_week="mon-fri", hour="16-23", minute=40') in src


# ------------------------------------------------- reserved / free to buy

def _hold(cash, invested_cost, value_now, pct):
    cfg = Config()
    cfg.cash_reserve_pct = pct
    cfg.category_budgets_enabled = False
    p = Portfolio.fresh(cfg)
    p.cash = cash
    p.positions = {"A.NS": _pos("A.NS", 1, invested_cost, "swing")}
    f = mp.fund_summary(p, cfg, {"A.NS": value_now}, kinds=["live"] * 1)
    return f, f["hold"]


def test_free_to_buy_is_exactly_what_the_buying_gate_allows():
    """Behaviour, not a formula restated: the gate itself (risk.can_open) is
    asked how much a new buy may take, at a flat mark and at a mark below
    cost (an open loss counts at cost and is blocked too)."""
    from trading.risk import RiskState, can_open
    cfg = Config()
    cfg.cash_reserve_pct = 0.10
    cfg.min_position_value = 10_000.0
    cfg.category_budgets_enabled = False
    p = Portfolio.fresh(cfg)
    p.capital_base = 10_00_000.0
    p.positions = {"A.NS": _pos("A.NS", 8000, 100.0, "swing")}
    p.cash = 2_00_000.0
    for mark, free, loss in ((100.0, 1_00_000, 0), (95.0, 64_000, 40_000)):
        f = mp.fund_summary(p, cfg, {"A.NS": mark}, kinds=["live"] * 1)
        h = f["hold"]
        ok, why, qty = can_open(RiskState(cfg, f["equity"]), p.cash, f["equity"], p.positions,
                                "B.NS", 1.0, cfg, notional_override=5_00_000.0,
                                include_entry_fees=False)
        assert ok and round(h["free"]) == free == qty, (mark, h, why, qty)
        assert round(h["open_loss"]) == loss
        assert abs(h["blocked"] + h["free"] - f["cash"]) < 1e-6


def test_the_reserve_shown_is_the_one_the_next_scan_applies():
    """After a restart the config can hold a left-over number until the first
    scan; the tile reads the market-state rule that scan applies instead."""
    _f, h = _hold(7_673_111.0, 42_014_747.0, 42_301_758.0, 0.20)
    assert h["pct"] == 0.20 and not h["per_state"]          # no state stored
    cfg = Config()
    cfg.cash_reserve_pct = 0.20                              # stale number
    cfg.category_budgets_enabled = False
    p = Portfolio.fresh(cfg)
    p.last_regime = "bull_extension"
    p.cash = 7_673_111.0
    p.positions = {"A.NS": _pos("A.NS", 1, 42_014_747.0, "swing")}
    h = mp.fund_summary(p, cfg, {"A.NS": 42_301_758.0}, kinds=["live"] * 1)["hold"]
    assert h["pct"] == 0.0 and h["per_state"] and h["blocked"] == 0.0
    p.last_regime = "correction"
    cfg.cash_reserve_pct = 0.0
    h = mp.fund_summary(p, cfg, {"A.NS": 42_301_758.0}, kinds=["live"] * 1)["hold"]
    assert h["pct"] == 0.20 and h["free"] == 0.0


def test_the_strip_shows_reserved_and_free_to_buy_and_the_short_warning(monkeypatch):
    cfg = state.cfg()
    p = state.portfolio()
    saved = (dict(p.positions), p.cash, cfg.cash_reserve_pct)
    try:
        p.positions.clear()
        p.positions["A.NS"] = _pos("A.NS", 100, 1000.0, "swing")
        monkeypatch.setattr(state, "marks", lambda ts, **_k: ({t: 1000.0 for t in ts}, True))
        cfg.cash_reserve_pct = 0.0
        page = _client().get("/").text
        assert 'data-fund-tile="reserved"' in page and 'data-fund-tile="free"' in page
        assert "data-fund-short" not in page
        cfg.cash_reserve_pct = 0.40
        p.cash = 10_000.0
        page = _client().get("/").text
        assert "data-fund-short" in page and "no new buys" in page
    finally:
        p.positions, p.cash, cfg.cash_reserve_pct = saved


# ------------------------------------------------- flags card, market state

def test_the_flags_card_moved_to_scan_unchanged_and_left_the_dashboard():
    # the card's own lines, as they stood on the dashboard (7e4572e)
    scan = open("web/templates/scan.html").read()
    for line in (
        "{% if scan_flags and (scan_flags.cascade or scan_flags.compressed_sectors or scan_flags.f1_held) %}",
        "🚩 Structural flags — context only, never a gate",
        'title="fell ≥5% today — check: company news or market-wide day?">⚠ {{ c.ticker | replace(\'.NS\',\'\') }} {{ c.day_pct }}% today</span>',
        'title="{{ sct.n }} scanned names avg {{ sct.avg_off_high_pct }}% below own 252d highs">📉 {{ sct.sector }} rout {{ sct.avg_off_high_pct }}%</span>',
        'title="three rising monthly lows = turn confirmed">{{ \'✓\' if f.confirmed else \'✗\' }} {{ f.ticker | replace(\'.NS\',\'\') }} turn {{ \'confirmed\' if f.confirmed else \'unconfirmed\' }}</span>',
    ):
        assert line in scan, line
    assert "scan_flags" not in open("web/templates/dashboard.html").read()
    # the formula is untouched: compute_flags takes no extra argument
    import inspect
    assert list(inspect.signature(compute_flags).parameters) == ["history", "held", "sector_map"]
    p, saved = _with_flags({"cascade": [{"ticker": "NAM-INDIA.NS", "day_pct": -5.4}],
                            "compressed_sectors": [], "f1_held": [{"ticker": "AAA.NS", "confirmed": True}]})
    try:
        c = _client()
        scan_page, dash = c.get("/scan").text, c.get("/").text
    finally:
        p.positions, p.scan_matrix = saved
    assert "Structural flags" in scan_page and "NAM-INDIA -5.4% today" in scan_page
    assert "AAA turn confirmed" in scan_page
    assert "Structural flags" not in dash


def _with_flags(flags):
    p = state.portfolio()
    saved = (dict(p.positions), p.scan_matrix)
    p.scan_matrix = {"mode": "positional", "ts": "2026-12-01T09:40:00",
                     "rows": {}, "flags": flags}
    return p, saved


def test_every_page_shows_the_market_state_in_the_top_bar():
    p = state.portfolio()
    before = p.last_regime
    try:
        p.last_regime = "bull_extension"
        c = _client()
        for path in ("/", "/positions", "/scan", "/trades"):
            assert 'data-market-state="BULL EXTENSION"' in c.get(path).text, path
        p.last_regime = None
        assert "data-market-state" not in c.get("/positions").text
    finally:
        p.last_regime = before
