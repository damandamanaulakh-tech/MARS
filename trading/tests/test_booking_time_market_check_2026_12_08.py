"""Row S13 (EXR-13 / R07; owner "OK"): every buy and sale re-checks market
hours at the booking itself; nothing books after 15:30:00 IST - it waits for
the next session and is journaled. The live trigger: a DABUR sale booked at
15:30:25 IST (the shared calendar reads the whole 15:30 minute as open).

Owner 8 Dec: rotation "No cutoff"; kill switch "Reset next day"; "Add 15:20
check"; day limit orders "Expire at 15:25".

The booking tests (the `eng` fixture) run on Tue 8 Dec 2026 with the engine
clock frozen and moved by hand, and with SB_IGNORE_MARKET_HOURS unset, so the
real rule is tested. The schedule, day-validity, rotation and scan tests check
their own rule directly (the scan tests stub `_trading_allowed`)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from trading import orders, quote_evidence as qe, stop_watch as sw
from trading.config import Config
from trading.engine import TradingEngine
from trading.paper import PaperPosition, Portfolio
from trading.tests.test_completed_intraday_2026_11_12 import freeze_engine
from trading.tests.test_stop_overdue_2026_12_08 import _frame

IST = sw.IST


def _utc(h, m, s=0, us=0):
    return datetime(2026, 12, 8, h, m, s, us, tzinfo=IST).astimezone(timezone.utc).replace(tzinfo=None)


@pytest.fixture()
def eng(tmp_path, monkeypatch):
    monkeypatch.delenv("SB_IGNORE_MARKET_HOURS", raising=False)
    clock = freeze_engine(monkeypatch, datetime(2026, 12, 8, 15, 0, tzinfo=IST))
    cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum")
    cfg.apply_mode_preset()
    e = TradingEngine(cfg, Portfolio.fresh(cfg))
    monkeypatch.setattr(e.portfolio, "save", lambda *a, **k: True)
    e._clock = clock
    return e


def _hold(e, t="A.NS", mode="swing", qty=10, entry=100.0):
    pos = PaperPosition(ticker=t, qty=qty, entry_price=entry, entry_date=_utc(10, 0) - timedelta(days=5),
                        sector="T", peak_price=entry, entry_score=70.0, reasoning="t", mode=mode,
                        stop_price=entry * 0.95, target_price=entry * 1.3)
    e.portfolio.positions = {**e.portfolio.positions, t: pos}
    return pos


def _lines(e, action="MARKET_CLOSED_AT_BOOKING"):
    return [j for j in e.portfolio.decision_journal if j.get("action") == action]


# ----------------------------------------------------------------- the rule

@pytest.mark.parametrize("hms,open_", [
    ((15, 29, 59), True), ((15, 30, 0), True), ((15, 30, 0, 500000), False),
    ((15, 30, 25), False), ((15, 31, 0), False), ((9, 14, 59), False), ((9, 15, 0), True),
])
def test_the_session_ends_at_15_30_00_to_the_second(eng, hms, open_):
    assert eng._trading_allowed(_utc(*hms)) is open_


def test_the_15_30_minute_after_the_close_reads_after_close(eng):
    assert eng._market_state(_utc(15, 30, 25)) == "after_close"
    assert eng._market_state(_utc(15, 29, 0)) == "open"


def test_market_hours_switch_off_still_allows(eng):
    eng.cfg.market_hours_only = False
    assert eng._trading_allowed(_utc(15, 45))


# --------------------------------------------------------- the booking guard

def test_a_sale_reaching_its_booking_after_the_close_books_nothing(eng):
    _hold(eng)
    cash = eng.portfolio.cash
    eng._clock[0] = _utc(15, 30, 1)
    for _ in range(2):
        with pytest.raises(ValueError, match="market_closed_at_booking"):
            eng._close("A.NS", 101.0, "STOP_LOSS", _utc(15, 29, 58))
    assert "A.NS" in eng.portfolio.positions and eng.portfolio.cash == cash and not eng.portfolio.trades
    lines = _lines(eng)
    assert len(lines) == 1 and lines[0]["side"] == "SELL" and lines[0]["rule"] == "STOP_LOSS"
    assert "15:30:01 IST" in lines[0]["why"] and lines[0]["decided_at"].startswith("2026-12-08T09:59:58")


def test_a_half_exit_after_the_close_books_nothing(eng):
    _hold(eng)
    eng._clock[0] = _utc(15, 30, 1)
    with pytest.raises(ValueError, match="market_closed_at_booking"):
        eng._exit_half("A.NS", 101.0, "DANGER", _utc(15, 29, 58))
    assert eng.portfolio.positions["A.NS"].qty == 10 and not eng.portfolio.trades


def test_intraday_keeps_its_own_refusal(eng):
    _hold(eng, mode="intraday")
    eng._clock[0] = _utc(15, 30, 1)
    with pytest.raises(ValueError, match="intraday_market_closed"):
        eng._close("A.NS", 101.0, "STOP_LOSS", _utc(15, 29, 58))


def test_a_buy_reaching_its_booking_after_the_close_books_nothing(eng):
    cash = eng.portfolio.cash
    eng._clock[0] = _utc(15, 30, 1)
    pick = {"ticker": "B.NS", "score": 80.0, "reasoning": "t", "last_close": 100.0}
    with pytest.raises(ValueError, match="market_closed_at_booking"):
        eng._open(pick, 10, 100.0, _utc(15, 29, 58))
    assert "B.NS" not in eng.portfolio.positions and eng.portfolio.cash == cash
    assert _lines(eng)[0]["side"] == "BUY"


def test_a_sale_inside_the_session_still_books(eng):
    _hold(eng)
    eng._clock[0] = _utc(15, 29, 59)
    eng._close("A.NS", 101.0, "STOP_LOSS", _utc(15, 29, 58))
    assert eng.portfolio.trades[-1].ticker == "A.NS" and not _lines(eng)


# ------------------------------------------------------------ the exit pass

def _quotes(monkeypatch, live):
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: qe.QuoteBatch(
                            {t: live[t] for t in tickers if t in live},
                            evidence={t: qe.make(live[t], "upstox", received=_utc(15, 29, 50)) for t in tickers if t in live}))


def test_an_exit_pass_crossing_15_30_holds_the_rest_and_finishes(eng, monkeypatch):
    for t in ("A.NS", "B.NS"):
        _hold(eng, t)
    frames = {t: _frame(94.0, last_day=datetime(2026, 12, 7).date()) for t in ("A.NS", "B.NS")}
    frames[eng.cfg.benchmark] = _frame(100.0, last_day=datetime(2026, 12, 7).date())
    monkeypatch.setattr("trading.engine.fetch_daily", lambda tickers, period="6mo": {t: frames[t] for t in tickers if t in frames})
    monkeypatch.setattr("trading.engine.fetch_daily_network", lambda *a, **k: {})
    _quotes(monkeypatch, {"A.NS": 97.0, "B.NS": 97.0})
    monkeypatch.setattr(eng, "square_off_intraday", lambda *a, **k: [])
    eng._clock[0] = _utc(15, 29, 50)

    def score(*a, **k):                         # re-scoring A.NS crosses the close
        eng._clock[0] = _utc(15, 30, 1)
        return 80.0, {}
    monkeypatch.setattr("trading.engine.score_for_mode", score)
    saved = []
    monkeypatch.setattr(eng.portfolio, "save", lambda *a, **k: saved.append(1) or True)
    eng.refresh()                                # does not raise
    assert not eng.portfolio.trades              # STOP_OVERDUE due on both, neither booked
    assert {j["ticker"] for j in _lines(eng)} == {"A.NS", "B.NS"} and saved


# -------------------------------------------------------------- limit orders

def _order(placed):
    return {"id": "ORD-T", "ticker": "LIM.NS", "limit_price": 100.0, "qty": 10, "status": "open",
            "mode": "nifty200_momentum", "placed": placed.isoformat()}


def test_a_day_order_never_fills_after_15_25(eng, monkeypatch):
    o = _order(_utc(10, 0))
    eng.portfolio.pending_orders.append(o)
    monkeypatch.setattr("trading.orders.datetime", type("C", (datetime,), {"utcnow": classmethod(lambda c: _utc(15, 26))}))
    orders._fill_locked(eng, o, 99.0, _utc(15, 26))
    assert o["status"] == "expired" and "LIM.NS" not in eng.portfolio.positions
    assert any(j.get("action") == "OWNER_ORDER_EXPIRED" for j in eng.portfolio.decision_journal)


def _at(day, h, m, s=0):
    return datetime(2026, 12, day, h, m, s, tzinfo=IST).astimezone(timezone.utc).replace(tzinfo=None)


def test_the_day_validity_rule():
    """Review of 9 Dec: valid until the first 15:25 IST on a trading day at or
    after placement - an order is never rescued by a missed 15:25 job, and one
    placed after 15:25 or on a closed day belongs to the next trading day."""
    past = orders._past_day_validity
    assert past(_order(_utc(10, 0)), _utc(15, 25))
    assert not past(_order(_utc(10, 0)), _utc(15, 24, 59))
    assert not past(_order(_utc(15, 27)), _utc(15, 28))                     # placed after 15:25
    # a 15:25 expiry that never ran (restart): yesterday's order is past today
    assert past(_order(_at(7, 10, 0)), _at(8, 9, 30))
    # placed Tue 8 Dec after the close, for the next session
    assert not past(_order(_at(8, 20, 0)), _at(9, 15, 24, 59))
    assert past(_order(_at(8, 20, 0)), _at(9, 15, 25))
    # placed Tue 15:27: valid through Wed 15:25
    assert not past(_order(_at(8, 15, 27)), _at(9, 10, 0))
    assert past(_order(_at(8, 15, 27)), _at(9, 15, 25))
    # placed Sat 12 Dec: valid through Mon 14 Dec 15:25
    assert not past(_order(_at(12, 10, 0)), _at(14, 15, 24))
    assert past(_order(_at(12, 10, 0)), _at(14, 15, 25))
    # placed Thu 24 Dec after 15:25, before the Christmas holiday: valid through Mon 28 Dec
    assert not past(_order(_at(24, 15, 40)), _at(28, 15, 24))
    assert past(_order(_at(24, 15, 40)), _at(28, 15, 25))
    assert not past({"placed": "x"}, _utc(15, 26))


def test_no_limit_order_fills_after_15_25_and_a_late_one_waits_for_the_next_session(eng, monkeypatch):
    o = _order(_utc(15, 27))                                  # placed after 15:25
    eng.portfolio.pending_orders.append(o)
    clock = {"now": _utc(15, 28)}
    monkeypatch.setattr("trading.orders.datetime", type("C", (datetime,), {"utcnow": classmethod(lambda c: clock["now"])}))
    orders._fill_locked(eng, o, 99.0, clock["now"])
    assert o["status"] == "open" and "next session" in o["note"]
    assert "LIM.NS" not in eng.portfolio.positions
    clock["now"] = _at(9, 15, 25)                             # Wed 15:25: its validity ends
    orders._fill_locked(eng, o, 99.0, clock["now"])
    assert o["status"] == "expired" and "LIM.NS" not in eng.portfolio.positions


def test_the_15_25_job_expires_only_orders_whose_validity_ended():
    from trading.paper import Portfolio
    from trading.config import Config
    import tempfile
    p = Portfolio.fresh(Config(state_dir=tempfile.mkdtemp()))
    p.save = lambda *a, **k: True
    morning = dict(_order(_utc(10, 0)), id="M")
    late = dict(_order(_utc(15, 25, 30)), id="L")             # the job ran late; this one is tomorrow's
    unreadable = dict(_order(_utc(10, 0)), id="U", placed="x")
    p.pending_orders = [morning, late, unreadable]
    assert orders.expire_day_orders(p, now=_utc(15, 26)) == 2
    assert (morning["status"], late["status"], unreadable["status"]) == ("expired", "open", "expired")


def test_a_fill_waiting_behind_a_scan_gives_up_and_stays_open(eng, monkeypatch):
    import threading
    from trading.modes import MODE_LOCK
    monkeypatch.setattr("trading.modes.MODE_LOCK_WAIT_S", 0.1)
    o = _order(_utc(10, 0))
    held, release = threading.Event(), threading.Event()

    def scan_running():
        with MODE_LOCK:
            held.set()
            release.wait(5)
    th = threading.Thread(target=scan_running)
    th.start()
    held.wait(2)
    try:
        orders._fill(eng, o, 99.0, _utc(11, 0))
    finally:
        release.set()
        th.join()
    assert o["status"] == "open" and "scan is running" in o["note"]


# ------------------------------------------------------------- the schedule

@pytest.mark.parametrize("minutes,added", [(30, True), (15, True), (7, True), (5, False), (10, False), (20, False)])
def test_the_15_20_exit_check_is_registered(monkeypatch, minutes, added):
    """Owner 8 Dec "Add 15:20 check": the real start-up registers a 15:20 run
    of the same exit check (a fake scheduler records the jobs) - unless 15:20
    is already a slot of the regular check (review of 9 Dec: the interval is
    set here, not read from whatever the shared settings hold)."""
    import apscheduler.schedulers.background as bg
    from web import scheduler, state as web_state
    jobs = {}

    class FakeScheduler:
        def __init__(self, *a, **k):
            pass

        def add_job(self, fn, trigger=None, id=None, **kw):
            jobs[id] = (fn, trigger, kw)

        def __getattr__(self, name):
            return lambda *a, **k: None
    cfg = Config()
    cfg.intraday_refresh_minutes = minutes
    monkeypatch.setattr(web_state, "cfg", lambda: cfg)
    monkeypatch.setattr(bg, "BackgroundScheduler", FakeScheduler)
    monkeypatch.setattr(scheduler, "_SCHED", None)
    monkeypatch.setenv("DAILY_SCHEDULER", "1")
    scheduler.start_if_enabled()
    assert jobs["session_refresh"][2]["minute"] == f"*/{minutes}"
    assert ("session_refresh_1520" in jobs) is added
    if added:
        fn, trigger, kw = jobs["session_refresh_1520"]
        assert fn is scheduler._session_refresh and trigger == "cron"
        assert kw["hour"] == 15 and kw["minute"] == 20 and kw["day_of_week"] == "mon-fri"
    monkeypatch.setattr(scheduler, "_SCHED", None)


def test_a_scan_crossing_15_30_books_no_pick_and_is_not_counted_live(tmp_path, monkeypatch):
    """The scan's pass checked the clock once, before quote fetches, rotation and
    sizing. Now the booking loop re-checks it at its top: once the close passes,
    no pick is planned, re-fetched or booked (so no MARKET_CLOSED_AT_BOOKING line
    either - the booking is never reached), each is skipped with the reason, and
    the scan is not stamped as a live (in-hours) scan. The next session's scan
    rescores it. (The boot catch-up reads the rotation report, not that stamp.)"""
    from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine
    e = _scan_engine(tmp_path, monkeypatch, event=None)
    e.cfg.category_budgets_enabled = False
    e.portfolio.cash = 50_00_000.0                 # room for the pick; no rotation needed
    cut = {"t": None}

    def allowed(now=None):                          # the scan's own start time stays "open"
        clock = now or datetime.utcnow()
        return cut["t"] is None or clock < cut["t"]
    monkeypatch.setattr(e, "_trading_allowed", allowed)
    real = e._rotation_exits

    def close_after_rotation(picks, now, **k):
        out = real(picks, now, **k)
        cut["t"] = datetime.utcnow()                # the close passes right before booking
        return out
    monkeypatch.setattr(e, "_rotation_exits", close_after_rotation)
    real_plan = e._plan_entry
    planned_after_close = []

    def plan(pick, *a, **k):
        if cut["t"] is not None:
            planned_after_close.append(pick["ticker"])
        return real_plan(pick, *a, **k)
    monkeypatch.setattr(e, "_plan_entry", plan)
    before_live = e.portfolio.last_scan_live
    n_journal = len(e.portfolio.decision_journal)
    res = e.scan()
    assert res.opened == []
    assert "UPP.NS" not in e.portfolio.positions
    held = [s for s in res.skipped if s.get("ticker") == "UPP.NS"]
    assert held and held[-1]["reason"] == "market_closed_at_booking"
    assert planned_after_close == []                 # the loop-top check stopped it
    assert not [j for j in e.portfolio.decision_journal[n_journal:]
                if j.get("action") == "MARKET_CLOSED_AT_BOOKING"]
    assert e.portfolio.last_scan_live == before_live

    # the same scan inside the session buys the pick (the test is not vacuous)
    cut["t"] = None
    monkeypatch.setattr(e, "_rotation_exits", real)
    res2 = e.scan()
    assert "UPP.NS" in res2.opened


def test_the_once_a_day_market_closed_line_returns_the_next_day(eng):
    _hold(eng)
    eng._clock[0] = _utc(15, 30, 1)
    for _ in range(2):
        with pytest.raises(ValueError, match="market_closed_at_booking"):
            eng._close("A.NS", 101.0, "STOP_LOSS", _utc(15, 29, 58))
    assert len(_lines(eng)) == 1
    eng._clock[0] = _utc(15, 30, 1) + timedelta(days=1)        # Wed 9 Dec, after the close
    with pytest.raises(ValueError, match="market_closed_at_booking"):
        eng._close("A.NS", 101.0, "STOP_LOSS", _utc(15, 29, 58) + timedelta(days=1))
    lines = _lines(eng)
    assert len(lines) == 2 and lines[1]["checked_at"].startswith("2026-12-09")


# ----------------------------------------------- review of 9 Dec: every caller

def _fresh_quotes(monkeypatch, eng, live):
    """Real-time quotes stamped at the engine's own (frozen) clock."""
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: qe.QuoteBatch(
                            {t: live[t] for t in tickers if t in live},
                            evidence={t: qe.make(live[t], "upstox", received=eng._clock[0])
                                      for t in tickers if t in live}))


def _frames(monkeypatch, eng, tickers, close=100.0):
    frames = {t: _frame(close, last_day=datetime(2026, 12, 7).date()) for t in tickers}
    frames[eng.cfg.benchmark] = _frame(100.0, last_day=datetime(2026, 12, 7).date())
    monkeypatch.setattr("trading.engine.fetch_daily", lambda tickers, period="6mo": {t: frames[t] for t in tickers if t in frames})
    monkeypatch.setattr("trading.engine.fetch_daily_network", lambda *a, **k: {})


def _intraday(eng, t="DAY.NS"):
    pos = _hold(eng, t, mode="intraday")
    pos.entry_date = _utc(10, 0)                     # bought this morning: due at 15:25 today
    return pos


def test_a_long_exit_check_squares_off_at_15_25_inside_its_own_loop(eng, monkeypatch):
    """The 15:20 check holds the mode lock, so the 15:25 job waits for it. Once
    the earliest intraday deadline passes, the check squares off at the top of
    whichever holding it is on - not only when it reaches the intraday name."""
    _intraday(eng)                                   # first in the book
    for t in ("B.NS", "C.NS"):
        _hold(eng, t)
    _frames(monkeypatch, eng, ["DAY.NS", "B.NS", "C.NS"])
    _fresh_quotes(monkeypatch, eng, {"DAY.NS": 101.0, "B.NS": 100.0, "C.NS": 100.0})
    eng._clock[0] = _utc(15, 20)
    held_when_c = {}

    def score(mode, ticker, *a, **k):
        if ticker == "B.NS":
            eng._clock[0] = _utc(15, 25, 30)         # re-scoring B crosses 15:25
        if ticker == "C.NS":
            held_when_c["DAY"] = "DAY.NS" in eng.portfolio.positions
        return 80.0, {}
    monkeypatch.setattr("trading.engine.score_for_mode", score)
    monkeypatch.setattr(eng.portfolio, "save", lambda *a, **k: True)
    eng.refresh()
    assert held_when_c == {"DAY": False}             # squared off before C was judged
    assert [t.reason for t in eng.portfolio.trades if t.ticker == "DAY.NS"] == ["SQUARE_OFF"]


def test_a_long_exit_check_squares_off_at_its_end_when_15_25_passes_after_the_loop(eng, monkeypatch):
    _hold(eng, "B.NS")
    _intraday(eng)
    _frames(monkeypatch, eng, ["DAY.NS", "B.NS"])
    _fresh_quotes(monkeypatch, eng, {"DAY.NS": 101.0, "B.NS": 100.0})
    eng._clock[0] = _utc(15, 20)
    monkeypatch.setattr("trading.engine.score_for_mode", lambda *a, **k: (80.0, {}))
    real = eng._freshen_for_fill

    def freshen(prices, tickers):                    # the drawdown step's re-fetch crosses 15:25
        eng._clock[0] = _utc(15, 25, 30)
        return real(prices, tickers)
    monkeypatch.setattr(eng, "_freshen_for_fill", freshen)
    monkeypatch.setattr(eng.portfolio, "save", lambda *a, **k: True)
    eng.refresh()
    assert [t.reason for t in eng.portfolio.trades if t.ticker == "DAY.NS"] == ["SQUARE_OFF"]


@pytest.mark.parametrize("crosses", [True, False])
def test_a_pyramid_add_reaching_its_booking_after_the_close_books_nothing(eng, monkeypatch, crosses):
    pos = _hold(eng, "WIN.NS")
    eng.cfg.pyramid_enabled = True
    _frames(monkeypatch, eng, ["WIN.NS"])
    _fresh_quotes(monkeypatch, eng, {"WIN.NS": 110.0})
    eng._clock[0] = _utc(15, 29, 50)
    monkeypatch.setattr("trading.engine.score_for_mode", lambda *a, **k: (80.0, {}))
    monkeypatch.setattr("trading.pyramid.pyramid_plan", lambda *a, **k: (5, 550.0))
    real = eng._fresh_fill_price
    calls = []

    def fresh(ticker, *a, **k):
        calls.append(ticker)
        px = real(ticker, *a, **k) or 110.0
        if crosses and len(calls) == 2:              # the pyramid's own re-fetch (the exit loop's is first)
            eng._clock[0] = _utc(15, 30, 1)          # ... and the book wait cross the close
        return px
    monkeypatch.setattr(eng, "_fresh_fill_price", fresh)
    monkeypatch.setattr(eng.portfolio, "save", lambda *a, **k: True)
    qty, cash = pos.qty, eng.portfolio.cash
    eng.refresh()
    adds = [j for j in eng.portfolio.decision_journal if j.get("action") == "PYRAMID_ADD"]
    assert len(calls) == 2                           # the exit loop's fetch, then the pyramid's
    if crosses:
        assert pos.qty == qty and eng.portfolio.cash == cash and not adds
        assert [(j["ticker"], j["side"], j["rule"]) for j in _lines(eng)] == [("WIN.NS", "BUY", "PYRAMID_ADD")]
    else:                                            # inside the session it books (not vacuous)
        assert pos.qty == qty + 5 and adds


def _latched_kill_switch(eng, monkeypatch):
    from datetime import timezone as tz
    eng.portfolio.risk_day = _utc(15, 0).replace(tzinfo=tz.utc).astimezone(IST).date().isoformat()
    eng.portfolio.risk_day_killed = True
    eng.risk.kill_switch = True
    monkeypatch.setattr(eng.risk, "check_kill_switch", lambda eq: True)
    monkeypatch.setattr(eng, "_risk_marks_ready", lambda *a, **k: True)


def test_the_kill_switch_stops_at_the_close_and_the_pass_finishes(eng, monkeypatch):
    for t in ("A.NS", "B.NS"):
        _hold(eng, t)
    _frames(monkeypatch, eng, ["A.NS", "B.NS"])
    _fresh_quotes(monkeypatch, eng, {"A.NS": 99.0, "B.NS": 99.0})
    eng._clock[0] = _utc(15, 29, 50)
    monkeypatch.setattr("trading.engine.score_for_mode", lambda *a, **k: (80.0, {}))
    _latched_kill_switch(eng, monkeypatch)
    real_close = eng._close

    def close(ticker, *a, **k):
        if ticker == "B.NS":
            eng._clock[0] = _utc(15, 30, 1)          # A sold; the close reaches B's booking
        return real_close(ticker, *a, **k)
    monkeypatch.setattr(eng, "_close", close)
    saved = []
    monkeypatch.setattr(eng.portfolio, "save", lambda *a, **k: saved.append(1) or True)
    eng.refresh()                                    # does not raise
    assert [(t.ticker, t.reason) for t in eng.portfolio.trades] == [("A.NS", "KILL_SWITCH")]
    assert "B.NS" in eng.portfolio.positions and saved
    assert [(j["ticker"], j["rule"]) for j in _lines(eng)] == [("B.NS", "KILL_SWITCH")]


def test_the_kill_switch_holds_an_expired_one_minute_candle_and_goes_on(eng, monkeypatch):
    for t in ("A.NS", "B.NS"):
        _hold(eng, t)
    _frames(monkeypatch, eng, ["A.NS", "B.NS"])
    _fresh_quotes(monkeypatch, eng, {"A.NS": 99.0, "B.NS": 99.0})
    eng._clock[0] = _utc(13, 59, 58)
    monkeypatch.setattr("trading.engine.score_for_mode", lambda *a, **k: (80.0, {}))
    _latched_kill_switch(eng, monkeypatch)
    real_close = eng._close

    def close(ticker, *a, **k):
        if ticker == "A.NS" and k.get("_kill", True) and a and a[1] == "KILL_SWITCH":
            raise ValueError("intraday_quote_expired_before_exit")
        return real_close(ticker, *a, **k)
    monkeypatch.setattr(eng, "_close", close)
    saved = []
    monkeypatch.setattr(eng.portfolio, "save", lambda *a, **k: saved.append(1) or True)
    eng.refresh()                                    # did raise before the review of 9 Dec
    assert [(t.ticker, t.reason) for t in eng.portfolio.trades] == [("B.NS", "KILL_SWITCH")]
    assert "A.NS" in eng.portfolio.positions and saved


def test_a_rotation_group_cut_by_the_close_says_which_half_sold(tmp_path, monkeypatch):
    """Two sales were rehearsed together to fund one pick; the close reaches the
    second sale's booking. The first sold (owner: "No cutoff"); the record now
    says the group was cut and the buy will not open on these proceeds."""
    from trading.tests.test_rotation_stands_down_2026_11_27 import _fully_deployed, _pick, NOW as RNOW
    monkeypatch.setenv("SB_IGNORE_MARKET_HOURS", "1")
    e = _fully_deployed(tmp_path, monkeypatch, cash=20_00_000.0)
    real_close = e._close
    calls = []

    def close(ticker, *a, **k):
        calls.append(ticker)
        if len(calls) == 2:
            raise ValueError("market_closed_at_booking")
        return real_close(ticker, *a, **k)
    monkeypatch.setattr(e, "_close", close)
    sold = e._rotation_exits([_pick()], RNOW)
    assert sold == calls[:1]
    cut = [r for r in e.portfolio.decision_journal if r.get("action") == "ROTATION_GROUP_CUT"]
    assert len(cut) == 1 and cut[0]["sold"] == calls[:1] and cut[0]["held"] == calls[1:2]
    assert cut[0]["picks"] == ["NEW.NS"] and cut[0]["reason"] == "market_closed_at_booking"


def test_a_rotation_whose_funded_buy_is_then_refused_says_so(tmp_path, monkeypatch):
    from trading.tests.test_rotation_stands_down_2026_11_27 import _fully_deployed, _pick, NOW as RNOW
    from web import exit_rule_check as erc
    monkeypatch.setenv("SB_IGNORE_MARKET_HOURS", "1")
    e = _fully_deployed(tmp_path, monkeypatch, cash=20_00_000.0)
    sold = e._rotation_exits([_pick()], RNOW)
    assert len(sold) == 2
    # the opening loop then refuses the pick at its booking (the close)
    e._journal_rotation_buys([], [{"ticker": "NEW.NS", "reason": "market_closed_at_booking"}])
    lines = [r for r in e.portfolio.decision_journal if r.get("action") == "ROTATION_BUY_NOT_MADE"]
    assert sorted(r["sold"] for r in lines) == sorted(sold)
    assert all(r["picks"] == ["NEW.NS"] and r["reasons"] == {"NEW.NS": "market_closed_at_booking"} for r in lines)
    tr = [t for t in e.portfolio.trades if t.ticker == sold[0]][-1]
    value = tr.trade_evidence["exit"]["gates"]["rotation"]["value"]
    assert value["buy_opened"] is False and value["buy_refused"] == {"NEW.NS": "market_closed_at_booking"}
    text = erc._rule_text("rotation", tr.trade_evidence["exit"]["gates"]["rotation"])
    assert "the buy was then not made (NEW.NS: market_closed_at_booking)" in text, text
    assert e._rotation_funded == []


def test_a_rotation_whose_funded_buy_opens_records_it(tmp_path, monkeypatch):
    from trading.tests.test_rotation_stands_down_2026_11_27 import _fully_deployed, _pick, NOW as RNOW
    monkeypatch.setenv("SB_IGNORE_MARKET_HOURS", "1")
    e = _fully_deployed(tmp_path, monkeypatch, cash=20_00_000.0)
    sold = e._rotation_exits([_pick()], RNOW)
    e._journal_rotation_buys(["NEW.NS"], [])
    assert not [r for r in e.portfolio.decision_journal if r.get("action") == "ROTATION_BUY_NOT_MADE"]
    tr = [t for t in e.portfolio.trades if t.ticker == sold[0]][-1]
    assert tr.trade_evidence["exit"]["gates"]["rotation"]["value"]["buy_opened"] is True


def test_a_scan_whose_rotation_sold_then_met_the_close_records_the_buy_not_made(tmp_path, monkeypatch):
    from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine
    from trading.portfolio_marks import remember
    e = _scan_engine(tmp_path, monkeypatch, event=None)
    e.cfg.category_budgets_enabled = False
    e.portfolio.positions["FILL.NS"] = PaperPosition(
        ticker="FILL.NS", qty=4_90_000, entry_price=100.0, entry_date=datetime(2026, 8, 1),
        sector="Energy", peak_price=100.0, entry_score=70.0, reasoning="fixture book",
        mode="nifty200_momentum", target_price=200.0, tags=["owner_pick"])
    remember(e.portfolio.positions["FILL.NS"], 100.0, "quote_response", datetime(2026, 8, 1, 10))
    e.portfolio.positions["OLD.NS"].qty = 50_000
    open_ = {"v": True}
    monkeypatch.setattr(e, "_trading_allowed", lambda now=None: open_["v"])
    real = e._rotation_exits

    def close_after_rotation(picks, now, **k):
        out = real(picks, now, **k)
        open_["v"] = False                          # the close passes before the funded buy
        return out
    monkeypatch.setattr(e, "_rotation_exits", close_after_rotation)
    res = e.scan()
    assert [t.ticker for t in e.portfolio.trades if t.reason == "ROTATION_EXIT"] == ["OLD.NS"]
    assert "UPP.NS" not in res.opened
    lines = [r for r in e.portfolio.decision_journal if r.get("action") == "ROTATION_BUY_NOT_MADE"]
    assert [(r["sold"], r["picks"], r["reasons"]) for r in lines] == [
        ("OLD.NS", ["UPP.NS"], {"UPP.NS": "market_closed_at_booking"})]


@pytest.mark.parametrize("refusal,sold_rest", [
    ("intraday_quote_expired_before_exit", True),     # held for later; the cut goes on (review of 9 Dec)
    ("intraday_market_closed", False),                # raised only outside the session: the cut waits too
    ("market_closed_at_booking", False),              # the cut waits for the next session
])
def test_the_drawdown_cut_holds_a_refused_name_and_never_raises(tmp_path, monkeypatch, refusal, sold_rest):
    from trading.tests.test_drawdown_recovery_2026_11_02 import book, cut
    monkeypatch.setenv("SB_IGNORE_MARKET_HOURS", "1")
    e = book(tmp_path, count=4, drawdown=.12)        # a cut of 2 names is owed
    real_close = e._close
    tried = []

    def close(ticker, *a, **k):
        tried.append(ticker)
        if len(tried) == 1:
            raise ValueError(refusal)
        return real_close(ticker, *a, **k)
    monkeypatch.setattr(e, "_close", close)
    cut(e, {t: 100. for t in e.portfolio.positions})   # did raise on an expired candle before
    assert tried[0] in e.portfolio.positions            # the refused name is still held
    assert bool(e.portfolio.trades) is sold_rest
    assert e.portfolio.dd_cut_pending["remaining_count"] == (1 if sold_rest else 2)


def test_a_rotation_sale_refused_by_an_intraday_holdings_own_close_waits(tmp_path, monkeypatch):
    """Review of 9 Dec: an intraday holding's after-close refusal is held for
    later like the market-closed one - the rotation stops, never raises."""
    from trading.tests.test_rotation_stands_down_2026_11_27 import _fully_deployed, _pick, NOW as RNOW
    monkeypatch.setenv("SB_IGNORE_MARKET_HOURS", "1")
    e = _fully_deployed(tmp_path, monkeypatch, cash=20_00_000.0)

    def close(ticker, *a, **k):
        raise ValueError("intraday_market_closed")
    monkeypatch.setattr(e, "_close", close)
    assert e._rotation_exits([_pick()], RNOW) == []          # raised before the review
    assert not e.portfolio.trades


# ------------------------------------------------ review of 9 Dec, round 3

def test_the_15_25_fill_cutoff_follows_the_test_switch_like_every_market_hours_gate(monkeypatch):
    """Suites run at whatever hour CI wakes up; the 15:25 cutoff obeys the same
    test-only switch as is_market_open / in_session. Day validity does not."""
    at_1600 = _utc(16, 0)
    monkeypatch.setenv("SB_IGNORE_MARKET_HOURS", "1")
    assert orders._after_day_cutoff(at_1600) is False
    assert orders._past_day_validity(_order(_at(7, 10, 0)), at_1600)      # still expires
    monkeypatch.delenv("SB_IGNORE_MARKET_HOURS")
    assert orders._after_day_cutoff(at_1600) is True


def test_a_deadline_already_past_when_the_loop_starts_is_not_swept_again(eng, monkeypatch):
    """The recovery at the top of the pass handles (or finds unpriced) a holding
    already due; the in-loop and end-of-pass sweeps are only for a deadline
    that passes during the pass (each sweep re-saves and re-fetches)."""
    _intraday(eng)
    _hold(eng, "B.NS")
    _frames(monkeypatch, eng, ["DAY.NS", "B.NS"])
    _fresh_quotes(monkeypatch, eng, {"B.NS": 100.0})        # DAY.NS has no price: cannot be squared off
    eng._clock[0] = _utc(15, 26)                             # already past 15:25 at the start
    monkeypatch.setattr("trading.engine.score_for_mode", lambda *a, **k: (80.0, {}))
    swept = []
    monkeypatch.setattr(eng, "_sweep_due_intraday", lambda: swept.append(1) or [])
    monkeypatch.setattr(eng.portfolio, "save", lambda *a, **k: True)
    eng.refresh()
    assert swept == []


def test_a_cash_floor_rotation_whose_buy_is_refused_says_so(tmp_path, monkeypatch):
    from trading.tests.test_rotation_stands_down_2026_11_27 import _book, _pick, NOW as RNOW
    from web import exit_rule_check as erc
    monkeypatch.setenv("SB_IGNORE_MARKET_HOURS", "1")
    e = _book(tmp_path, monkeypatch, cash=20_00_000.0)      # 4% of the book: the cash-floor rule
    assert e._rotation_exits([_pick()], RNOW) == ["OLD.NS"]
    e._journal_rotation_buys([], [{"ticker": "NEW.NS", "reason": "quote_stale_before_booking"}])
    lines = [r for r in e.portfolio.decision_journal if r.get("action") == "ROTATION_BUY_NOT_MADE"]
    assert [(r["sold"], r["picks"]) for r in lines] == [("OLD.NS", ["NEW.NS"])]
    tr = [t for t in e.portfolio.trades if t.ticker == "OLD.NS"][-1]
    text = erc._rule_text("rotation", tr.trade_evidence["exit"]["gates"]["rotation"])
    assert "freed its ticket" in text and "the buy was then not made (NEW.NS: quote_stale_before_booking)" in text


def _orders_clock(monkeypatch, clock):
    monkeypatch.setattr("trading.orders.datetime",
                        type("C", (datetime,), {"utcnow": classmethod(lambda c: clock["now"])}))


def test_an_order_past_validity_is_expired_at_the_next_order_check(eng, monkeypatch):
    """A 15:25 job missed by a restart left yesterday's order open; the next
    order check expires it even when the price never touches."""
    o = _order(_at(7, 10, 0))                                # Mon 7 Dec, never expired
    eng.portfolio.pending_orders.append(o)
    clock = {"now": _utc(9, 30)}                             # Tue 8 Dec 09:30
    _orders_clock(monkeypatch, clock)
    eng._clock[0] = clock["now"]
    monkeypatch.setattr("trading.quote_router.fetch_quotes", lambda *a, **k: {"LIM.NS": 150.0})
    assert orders.process_open_orders(eng) == ["ORD-T"]         # "filled or expired"
    assert o["status"] == "expired"
    assert [j["order_id"] for j in eng.portfolio.decision_journal if j.get("action") == "OWNER_ORDER_EXPIRED"] == ["ORD-T"]


def test_an_order_check_never_waits_for_a_busy_pass_to_expire_orders(eng, monkeypatch):
    import threading
    from trading.modes import MODE_LOCK
    o = _order(_at(7, 10, 0))
    eng.portfolio.pending_orders.append(o)
    _orders_clock(monkeypatch, {"now": _utc(9, 30)})
    held, release = threading.Event(), threading.Event()

    def pass_running():
        with MODE_LOCK:
            held.set()
            release.wait(3)
    th = threading.Thread(target=pass_running)
    th.start()
    held.wait(2)
    try:
        assert orders._expire_past_validity(eng.portfolio, _utc(9, 30)) == []    # did not wait
        assert o["status"] == "open"
    finally:
        release.set()
        th.join(3)


def test_15_25_passing_while_a_fill_waits_for_the_book_books_nothing(eng, monkeypatch):
    """The day-window checks run again inside the book lock, right before the
    booking: a fill that passed them at 15:24:59 and then waited for the book
    past 15:25 books nothing."""
    import threading, time
    o = _order(_utc(10, 0))
    eng.portfolio.pending_orders.append(o)
    clock = {"now": _utc(15, 24, 59)}
    _orders_clock(monkeypatch, clock)
    eng._clock[0] = _utc(15, 24, 59)
    p = eng.portfolio
    held = threading.Event()

    def save_in_progress():
        with p._lock:
            held.set()
            time.sleep(0.3)                                  # the fill is waiting for the book now
            clock["now"] = _utc(15, 25, 1)
            eng._clock[0] = _utc(15, 25, 1)
    th = threading.Thread(target=save_in_progress)
    th.start()
    held.wait(2)
    orders._fill_locked(eng, o, 99.0, _utc(15, 24, 59))
    th.join(3)
    assert o["status"] == "expired" and "LIM.NS" not in p.positions


# ------------------------------------- review of 9 Dec, round 3: the critic

def test_the_kill_switch_stops_at_an_intraday_holdings_own_after_close_refusal(eng, monkeypatch):
    """An intraday holding's own refusal (`intraday_market_closed`) is raised
    only outside the session - the market has closed for every holding - so
    the kill switch treats it as the close: it journals it and stops. (An
    earlier cut read it as "past 15:25" and went on to the next name.) The
    real path reaches it only when 15:30:00 passes between a holding's price
    check and its booking - the kill switch leaves a due intraday holding to
    the square-off, and no price is usable after the close - so the refusal
    is stubbed here."""
    _intraday(eng, "A.NS")
    _hold(eng, "B.NS")
    _frames(monkeypatch, eng, ["A.NS", "B.NS"])
    _fresh_quotes(monkeypatch, eng, {"A.NS": 99.0, "B.NS": 99.0})
    eng._clock[0] = _utc(15, 20)
    monkeypatch.setattr("trading.engine.score_for_mode", lambda *a, **k: (80.0, {}))
    _latched_kill_switch(eng, monkeypatch)
    monkeypatch.setattr(eng, "_sweep_due_intraday", lambda: [])
    real_close = eng._close
    tried = []

    def close(ticker, *a, **k):
        if a and a[1] == "KILL_SWITCH":
            tried.append(ticker)
            if ticker == "A.NS":
                raise ValueError("intraday_market_closed")
        return real_close(ticker, *a, **k)
    monkeypatch.setattr(eng, "_close", close)
    monkeypatch.setattr(eng.portfolio, "save", lambda *a, **k: True)
    eng.refresh()                                     # does not raise
    assert tried == ["A.NS"]                          # stopped at it, like the close
    assert not [t for t in eng.portfolio.trades if t.reason == "KILL_SWITCH"]
    assert [j for j in eng.portfolio.decision_journal
            if j.get("ticker") == "A.NS" and "intraday_market_closed" in str(j)]


def _crossing_scan(tmp_path, monkeypatch, cross_at):
    """The rotation scan with an intraday holding due at 15:25 today. The
    engine clock starts at 15:20 and moves past 15:25 at `cross_at`
    ("fetch" = the history fetch, "scoring" = right after it, "scoring_loop"
    = while the first name is scored, "gate_loop" = while the first pick is
    gated, "last_gate" = while the last pick is gated, "rotation" = the rotation step, "after_booking" = right after the
    booking loop, None = never). Returns the engine and the order of the steps it took."""
    from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine
    clock = freeze_engine(monkeypatch, datetime(2026, 12, 8, 15, 20, tzinfo=IST))
    e = _scan_engine(tmp_path, monkeypatch, event=None)
    e.cfg.category_budgets_enabled = False
    e.cfg.custom_universe = ("UPP.NS", "UPP2.NS")     # two names: a crossing inside a loop is seen
    e.portfolio.cash = 50_00_000.0
    _intraday(e, "DAY.NS")
    import trading.engine as engine_mod
    real_quotes = engine_mod.routed_fetch_quotes      # the book is marked in full: DAY.NS priced too
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: {
                            **real_quotes(tickers, upstox_client=upstox_client),
                            **({"DAY.NS": 100.0} if "DAY.NS" in tickers else {})})
    steps = []
    real_fetch = engine_mod.fetch_daily

    def fetch(tickers, period="6mo"):
        if isinstance(tickers, str):
            tickers = [tickers]
        out = real_fetch([t for t in tickers if t != "UPP2.NS"], period=period)
        if "UPP2.NS" in tickers:
            out["UPP2.NS"] = real_fetch(["UPP.NS"], period=period)["UPP.NS"].copy()
        if cross_at == "fetch" and "fetch" not in steps:
            clock[0] = _utc(15, 25, 30)
        steps.append("fetch")
        return out
    monkeypatch.setattr("trading.engine.fetch_daily", fetch)
    monkeypatch.setattr(e, "_sweep_due_intraday", lambda: steps.append("sweep") or [])
    real_gap = e._store_market_gap
    def gap(*a, **k):
        out = real_gap(*a, **k)
        if cross_at == "scoring":                       # the clock passes 15:25 while picks are scored
            clock[0] = _utc(15, 25, 30)
        steps.append("gap")
        return out
    monkeypatch.setattr(e, "_store_market_gap", gap)
    real_rot = e._rotation_exits

    def rotation(*a, **k):
        out = real_rot(*a, **k)
        if cross_at == "rotation":
            clock[0] = _utc(15, 25, 30)
        steps.append("rotation")
        return out
    monkeypatch.setattr(e, "_rotation_exits", rotation)
    import trading.quality as quality_mod
    real_quality = quality_mod.quality_score

    def quality(*a, **k):                              # called once per name in the scoring loop
        if cross_at == "scoring_loop" and "q" not in steps:
            clock[0] = _utc(15, 25, 30)
        steps.append("q")
        return real_quality(*a, **k)
    monkeypatch.setattr(quality_mod, "quality_score", quality)
    real_persist = e._check_entry_persistence

    def persist(*a, **k):                              # from scan() itself: once per pick in the gate loop
        import sys
        if sys._getframe(1).f_code.co_name != "scan":
            return real_persist(*a, **k)               # the planning / booking steps' own checks
        if cross_at == "gate_loop" and "persist" not in steps:
            clock[0] = _utc(15, 25, 30)
        if cross_at == "last_gate" and steps.count("persist") == 1:   # the second (last) pick
            clock[0] = _utc(15, 25, 30)
        steps.append("persist")
        return real_persist(*a, **k)
    monkeypatch.setattr(e, "_check_entry_persistence", persist)
    real_buys = e._journal_rotation_buys

    def after_booking(*a, **k):                        # right after the booking loop
        if cross_at == "after_booking":
            clock[0] = _utc(15, 25, 30)
        steps.append("booked")
        return real_buys(*a, **k)
    monkeypatch.setattr(e, "_journal_rotation_buys", after_booking)
    real_open = e._open
    monkeypatch.setattr(e, "_open", lambda pick, *a, **k: steps.append("open:" + pick["ticker"]) or real_open(pick, *a, **k))
    e.scan()
    return e, steps


def test_a_scan_whose_history_fetch_crosses_15_25_squares_off_before_scoring(tmp_path, monkeypatch):
    """A scan holds the mode lock, so the 15:25 square-off job waits behind it.
    When the slow history fetch carries the clock past 15:25 the scan squares
    off the due intraday holding itself, before it scores anything."""
    _, steps = _crossing_scan(tmp_path, monkeypatch, "fetch")
    assert steps.count("sweep") == 1
    assert steps.index("sweep") < steps.index("gap") < steps.index("rotation")


def test_a_scan_crossing_15_25_while_scoring_squares_off_before_rotation(tmp_path, monkeypatch):
    _, steps = _crossing_scan(tmp_path, monkeypatch, "scoring")
    assert steps.count("sweep") == 1
    assert steps.index("gap") < steps.index("sweep") < steps.index("rotation")


def test_a_scan_crossing_15_25_during_rotation_squares_off_before_booking(tmp_path, monkeypatch):
    _, steps = _crossing_scan(tmp_path, monkeypatch, "rotation")
    assert steps.count("sweep") == 1
    assert steps.index("rotation") < steps.index("sweep") < steps.index("open:UPP.NS")


def test_a_scan_that_ends_before_15_25_does_not_square_off(tmp_path, monkeypatch):
    _, steps = _crossing_scan(tmp_path, monkeypatch, None)
    assert "sweep" not in steps and "open:UPP.NS" in steps          # the pick still books
    assert steps.count("q") >= 2 and steps.count("persist") >= 2    # the loop tests below see two names


def test_a_scan_crossing_15_25_inside_the_scoring_loop_squares_off_before_the_next_name(tmp_path, monkeypatch):
    """Review (14 Dec): scoring ~1,200 names is the slowest part of a pass; a
    crossing there is acted on at the next name, not after the whole loop."""
    _, steps = _crossing_scan(tmp_path, monkeypatch, "scoring_loop")
    assert steps.count("sweep") == 1
    first_q = steps.index("q")
    assert first_q < steps.index("sweep") < steps.index("q", first_q + 1)


def test_a_scan_crossing_15_25_inside_the_gate_loop_squares_off_before_the_next_pick(tmp_path, monkeypatch):
    _, steps = _crossing_scan(tmp_path, monkeypatch, "gate_loop")
    assert steps.count("sweep") == 1
    first = steps.index("persist")
    assert first < steps.index("sweep") < steps.index("persist", first + 1)


def test_a_scan_crossing_15_25_on_the_last_pick_gate_squares_off_before_rotation(tmp_path, monkeypatch):
    _, steps = _crossing_scan(tmp_path, monkeypatch, "last_gate")
    assert steps.count("persist") == 2 and steps.count("sweep") == 1
    last = len(steps) - 1 - steps[::-1].index("persist")
    assert last < steps.index("sweep") < steps.index("rotation")


def test_a_scan_crossing_15_25_after_booking_squares_off_in_the_matrix_build(tmp_path, monkeypatch):
    """The work after booking (the scan matrix reads every ranked row) is
    watched too, not only the scan's last line."""
    _, steps = _crossing_scan(tmp_path, monkeypatch, "after_booking")
    assert steps.count("sweep") == 1 and steps.index("booked") < steps.index("sweep")
