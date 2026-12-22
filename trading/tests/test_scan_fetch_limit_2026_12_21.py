"""Row S30 (owner 2026-12-21, "10 min scan, 25 min top-up"): one scan pass
may spend at most 10 minutes fetching, over the network, the prices it does
not have stored. Before, a network drop held a pass for up to ~60 minutes
(120 names x a 30-second timeout, then Yahoo) while the 30-minute exit check
waited for the mode lock.

The limit is a per-thread deadline (`data.network_time_limit`) read before
each Upstox name and each small Yahoo batch; the names not reached are left
out of that fetch, listed in LAST_FETCH_STATS, and named in the journal by
the engine (SCAN_FETCH_TIME_LIMIT). No deadline = exactly the old fetch.
"""
from __future__ import annotations

import threading
import time
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from trading import data as d
from trading.tests.test_engine_direct import _frame
from trading.tests.test_completed_intraday_2026_11_12 import neutral_context  # noqa: F401


class _Clock:
    """A monotonic clock the test moves by hand."""
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture()
def clean_data(monkeypatch):
    monkeypatch.setattr(d, "_HISTORY_STORE", None)
    monkeypatch.setattr(d, "_HISTORY_BROKER", None)
    monkeypatch.setattr(d, "LAST_FETCH_STATS", {})
    monkeypatch.setattr(d, "_instrument_key", lambda t: f"KEY|{t}")
    yield
    d._NET_LIMIT.deadline = None


def _bars():
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=5)
    return pd.DataFrame({"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 1.0,
                         "Volume": 1.0}, index=idx)


class _SlowBroker:
    """Each candle request costs `cost` seconds on the test clock."""
    def __init__(self, clock, cost):
        self.clock, self.cost, self.asked = clock, cost, []

    def get_daily_candles(self, ik, f, t):
        self.asked.append(ik.split("|", 1)[1])
        self.clock.t += self.cost
        return _bars()


def _yf_recorder(monkeypatch, clock=None, cost=0.0):
    calls = []

    def fake_download(tickers, **kw):
        calls.append(list(tickers))
        if clock is not None:
            clock.t += cost
        frames = {t: _bars() for t in tickers}
        return pd.concat(frames, axis=1)
    monkeypatch.setattr(d.yf, "download", fake_download)
    return calls


def test_without_a_limit_the_fetch_is_exactly_the_old_one(clean_data, monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(time, "monotonic", clock)
    broker = _SlowBroker(clock, cost=30.0)
    monkeypatch.setattr(d, "_HISTORY_BROKER", broker)
    # the broker serves nobody past the 5th name: the rest go to Yahoo in ONE call
    real = broker.get_daily_candles
    broker.get_daily_candles = lambda ik, f, t: real(ik, f, t) if len(broker.asked) < 5 else (
        broker.asked.append(ik.split("|", 1)[1]) or None)
    calls = _yf_recorder(monkeypatch)
    names = [f"N{i}.NS" for i in range(12)]
    out = d.fetch_daily(names, period="6mo")
    assert broker.asked == names                     # every name tried, an hour of timeouts or not
    assert calls == [names[5:]]                      # one Yahoo call for the rest
    assert len(out) == 12
    assert d.LAST_FETCH_STATS["not_fetched_time"] == 0
    assert d.LAST_FETCH_STATS["time_limited"] == []


def test_the_upstox_loop_stops_at_the_deadline_and_lists_who_it_left(clean_data, monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(time, "monotonic", clock)
    broker = _SlowBroker(clock, cost=30.0)            # a black-holed network: 30 s a name
    monkeypatch.setattr(d, "_HISTORY_BROKER", broker)
    calls = _yf_recorder(monkeypatch)
    names = [f"N{i}.NS" for i in range(10)]
    with d.network_time_limit(100):
        out = d.fetch_daily(names, period="6mo")
    # names start at t=0,30,60,90 (all before 100); the 5th would start at 120
    assert broker.asked == names[:4]
    assert sorted(out) == sorted(names[:4])
    assert calls == []                                # Yahoo is not asked for the names left out
    st = d.LAST_FETCH_STATS
    assert st["not_fetched_time"] == 6
    assert st["time_limited"] == names[4:]
    assert st["uncovered"] == names[4:]


def test_the_yahoo_stage_goes_in_small_batches_under_a_limit(clean_data, monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(time, "monotonic", clock)
    monkeypatch.setattr(d, "YF_THREADS", 4)
    calls = _yf_recorder(monkeypatch, clock, cost=20.0)   # no Upstox client: all to Yahoo
    names = [f"Y{i}.NS" for i in range(20)]
    with d.network_time_limit(50):
        out = d.fetch_daily(names, period="6mo")
    # batches start at t=0, 20, 40; the next would start at 60
    assert calls == [names[0:4], names[4:8], names[8:12]]
    assert len(out) == 12
    assert d.LAST_FETCH_STATS["time_limited"] == names[12:]
    assert d.LAST_FETCH_STATS["not_fetched_time"] == 8


def test_store_served_names_are_never_cut(clean_data, monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(time, "monotonic", clock)
    today = pd.Timestamp.today().normalize()

    from trading.tests.test_store_first_history import _doc

    def store(tickers, rows):
        return {t: _doc(t, today) for t in tickers if t.startswith("S")}
    monkeypatch.setattr(d, "_HISTORY_STORE", store)
    broker = _SlowBroker(clock, cost=30.0)
    monkeypatch.setattr(d, "_HISTORY_BROKER", broker)
    _yf_recorder(monkeypatch)
    names = ["S1.NS", "S2.NS", "M1.NS", "M2.NS", "M3.NS"]
    with d.network_time_limit(0.001):
        clock.t += 1                                  # the limit is already spent
        out = d.fetch_daily(names, period="6mo")
    assert set(out) == {"S1.NS", "S2.NS"}             # stored names scanned as usual
    assert broker.asked == []
    assert d.LAST_FETCH_STATS["time_limited"] == ["M1.NS", "M2.NS", "M3.NS"]


def test_the_limit_nests_and_restores(clean_data, monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(time, "monotonic", clock)
    assert d._net_deadline() is None
    with d.network_time_limit(100):
        assert d._net_deadline() == 1100
        with d.network_time_limit(500):               # a later inner deadline keeps the sooner one
            assert d._net_deadline() == 1100
        with d.network_time_limit(10):
            assert d._net_deadline() == 1010
        with d.network_time_limit(0):                 # no limit inside: the outer one stands
            assert d._net_deadline() == 1100
        assert d._net_deadline() == 1100
    assert d._net_deadline() is None


def test_a_limit_in_one_thread_never_reaches_another(clean_data):
    seen = {}
    with d.network_time_limit(600):
        t = threading.Thread(target=lambda: seen.setdefault("other", d._net_deadline()))
        t.start()
        t.join()
        assert d._net_deadline() is not None
    assert seen["other"] is None                      # a page fetch in another thread is unlimited


# ---------- the engine: the scan's fetch carries the limit, and says what it left ----------

@pytest.fixture()
def eng(tmp_path, monkeypatch):
    from trading.config import Config
    from trading.engine import TradingEngine
    from trading.paper import Portfolio
    cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum")
    cfg.apply_mode_preset()
    cfg.custom_universe = ("UPP.NS", "DOWN.NS", "GONE1.NS", "GONE2.NS")
    e = TradingEngine(cfg, Portfolio.fresh(cfg))
    frames = {
        "UPP.NS": _frame(drift=0.60, seed=2),
        "DOWN.NS": _frame(drift=-0.40, seed=3),
        cfg.benchmark: _frame(drift=0.05, seed=4),
        "^INDIAVIX": _frame(n=300, start=12.0, drift=0.0, seed=5),
    }
    seen = []

    def fake_fetch_daily(tickers, period="6mo"):
        if isinstance(tickers, str):
            tickers = [tickers]
        seen.append((list(tickers), d._net_deadline(), time.monotonic()))
        got = {t: frames[t].copy() for t in tickers if t in frames}
        left = [t for t in tickers if t not in frames]
        d.LAST_FETCH_STATS = {"asked": len(tickers), "covered": len(got), "from_store": len(got),
                              "from_upstox": 0, "from_yahoo": 0, "not_fetched_cap": 0,
                              "not_fetched_time": len(left), "time_limited": left,
                              "uncovered": left}
        return got

    monkeypatch.setattr(d, "LAST_FETCH_STATS", {})
    monkeypatch.setattr("trading.engine.fetch_daily", fake_fetch_daily)
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: {
                            t: float(frames[t]["Close"].iloc[-1]) for t in tickers if t in frames})
    e._seen = seen
    return e


def _rows(p, action):
    return [r for r in p.decision_journal if r.get("action") == action]


def test_the_scan_fetches_its_list_under_the_10_minute_limit(eng):
    from trading import engine as module
    assert module.SCAN_FETCH_LIMIT_S == 600.0         # the owner's number
    eng.scan()
    universe_calls = [s for s in eng._seen if "GONE1.NS" in s[0]]
    assert len(universe_calls) == 1
    tickers, deadline, at = universe_calls[0]
    assert deadline is not None and 599 <= deadline - at <= 600.5
    # the benchmark fetch after it is outside the limit (one name, its own timeout)
    bench = [s for s in eng._seen if s[0] == [eng.cfg.benchmark]]
    assert bench and all(s[1] is None for s in bench)
    assert d._net_deadline() is None                  # nothing leaks past the pass


def test_the_names_left_out_are_named_in_the_journal(eng):
    eng.scan()
    rows = _rows(eng.portfolio, "SCAN_FETCH_TIME_LIMIT")
    assert len(rows) == 1
    r = rows[0]
    assert r["mode"] == "nifty200_momentum" and r["side_pass"] is False
    assert r["not_fetched"] == 2 and r["names"] == ["GONE1", "GONE2"]
    assert "10-minute limit" in r["why"] and "GONE1, GONE2" in r["why"]
    cov = _rows(eng.portfolio, "SCAN_COVERAGE_SHORT")
    assert cov and "were not reached within the 10-minute price-fetch limit" in cov[0]["why"]
    assert "The rest had no usable history" not in cov[0]["why"]


def test_no_line_when_nothing_was_cut(eng):
    eng.cfg.custom_universe = ("UPP.NS", "DOWN.NS")
    eng.scan()
    assert _rows(eng.portfolio, "SCAN_FETCH_TIME_LIMIT") == []


def test_a_long_list_is_shown_as_30_names_and_a_count(eng):
    eng._journal_fetch_time_limit({"not_fetched_time": 45,
                                   "time_limited": [f"T{i}.NS" for i in range(45)]}, False)
    r = _rows(eng.portfolio, "SCAN_FETCH_TIME_LIMIT")[-1]
    assert len(r["names"]) == 30 and r["not_fetched"] == 45
    listed = r["why"].split("left out of this pass: ", 1)[1].split(" and 15 more", 1)[0]
    assert listed.split(", ") == [f"T{i}" for i in range(30)]
    assert "The next pass or the morning top-up fetches them" in r["why"]   # a daily pass


def test_the_5_minute_pass_journals_a_cut_once_not_on_every_reuse(tmp_path, monkeypatch, neutral_context):
    from trading import engine as module
    from trading.tests.test_intraday_pipeline_2026_11_26 import _side_ready
    e, clock = _side_ready(tmp_path, monkeypatch)
    inner = module.fetch_daily

    def cutting(tickers, period="6mo"):
        got = inner(tickers, period=period)
        if "UPP.NS" in (tickers if not isinstance(tickers, str) else [tickers]):
            d.LAST_FETCH_STATS = {"asked": len(tickers) + 1, "covered": len(got),
                                  "not_fetched_time": 1, "time_limited": ["LATE.NS"],
                                  "uncovered": ["LATE.NS"]}
        return got
    monkeypatch.setattr(d, "LAST_FETCH_STATS", {})
    monkeypatch.setattr(module, "fetch_daily", cutting)
    monkeypatch.setattr(e, "square_off_intraday", lambda *a, **k: [])
    for _ in range(3):                                # the daily panel is kept for 30 minutes
        e.scan(side_pass=True)
        clock[0] += timedelta(minutes=5)
    rows = _rows(e.portfolio, "SCAN_FETCH_TIME_LIMIT")
    assert len(rows) == 1
    assert rows[0]["side_pass"] is True and rows[0]["names"] == ["LATE"]
    # review 2: the 5-minute pass keeps the cut list for 30 minutes - it says so
    assert "reuses this list for up to 30 minutes" in rows[0]["why"]
    assert "The next pass or the morning top-up" not in rows[0]["why"]
