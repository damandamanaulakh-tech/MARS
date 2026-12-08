"""Row S13 (EXR-13 / R07; owner "OK"): every buy and sale re-checks market
hours at the booking itself; nothing books after 15:30:00 IST - it waits for
the next session and is journaled. The live trigger: a DABUR sale booked at
15:30:25 IST (the shared calendar reads the whole 15:30 minute as open).

Owner 8 Dec: rotation "No cutoff"; kill switch "Reset next day"; "Add 15:20
check"; day limit orders "Expire at 15:25".

Every test runs on Tue 8 Dec 2026 with the engine clock frozen and moved by
hand, and with SB_IGNORE_MARKET_HOURS unset, so the real rule is tested."""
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


def test_the_day_validity_rule():
    assert orders._past_day_validity(_order(_utc(10, 0)), _utc(15, 25))
    assert not orders._past_day_validity(_order(_utc(10, 0)), _utc(15, 24, 59))
    assert not orders._past_day_validity(_order(_utc(15, 27)), _utc(15, 28))      # placed after 15:25
    assert not orders._past_day_validity(_order(_utc(10, 0) - timedelta(days=1)), _utc(9, 30))
    assert not orders._past_day_validity({"placed": "x"}, _utc(15, 26))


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

def test_the_15_20_exit_check_is_registered(monkeypatch):
    """Owner 8 Dec "Add 15:20 check": the real start-up registers a 15:20 run
    of the same exit check (a fake scheduler records the jobs)."""
    import apscheduler.schedulers.background as bg
    from web import scheduler
    jobs = {}

    class FakeScheduler:
        def __init__(self, *a, **k):
            pass

        def add_job(self, fn, trigger=None, id=None, **kw):
            jobs[id] = (fn, trigger, kw)

        def __getattr__(self, name):
            return lambda *a, **k: None
    monkeypatch.setattr(bg, "BackgroundScheduler", FakeScheduler)
    monkeypatch.setattr(scheduler, "_SCHED", None)
    monkeypatch.setenv("DAILY_SCHEDULER", "1")
    scheduler.start_if_enabled()
    fn, trigger, kw = jobs["session_refresh_1520"]
    assert fn is scheduler._session_refresh and trigger == "cron"
    assert kw["hour"] == 15 and kw["minute"] == 20 and kw["day_of_week"] == "mon-fri"
    assert jobs["session_refresh"][2]["minute"] == "*/30"
    monkeypatch.setattr(scheduler, "_SCHED", None)


def test_a_scan_crossing_15_30_books_no_pick_and_is_not_counted_live(tmp_path, monkeypatch):
    """The scan's pass checked the clock once, before quote fetches, rotation and
    sizing. Now the booking loop re-checks it at its top: once the close passes,
    no pick is re-fetched, sized or booked, each is skipped with the reason, and
    the scan does not count as an in-hours (live) scan - so the boot catch-up
    and the next session rescore it."""
    from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine
    e = _scan_engine(tmp_path, monkeypatch, event=None)
    e.cfg.category_budgets_enabled = False
    e.portfolio.cash = 50_00_000.0                 # room for the pick; no rotation needed
    open_ = {"v": True}
    monkeypatch.setattr(e, "_trading_allowed", lambda now=None: open_["v"])
    real = e._rotation_exits

    def close_after_rotation(picks, now, **k):
        out = real(picks, now, **k)
        open_["v"] = False                          # the close passes right before booking
        return out
    monkeypatch.setattr(e, "_rotation_exits", close_after_rotation)
    before_live = e.portfolio.last_scan_live
    res = e.scan()
    assert res.opened == []
    assert "UPP.NS" not in e.portfolio.positions
    held = [s for s in res.skipped if s.get("ticker") == "UPP.NS"]
    assert held and held[-1]["reason"] == "market_closed_at_booking"
    assert e.portfolio.last_scan_live == before_live

    # the same scan inside the session buys the pick (the test is not vacuous)
    open_["v"] = True
    monkeypatch.setattr(e, "_rotation_exits", real)
    res2 = e.scan()
    assert "UPP.NS" in res2.opened
