"""Rows D5, D22, D24, D34, D36, D42, D43: job memory, the Den's 10-year yield,
the index-against-stocks card, world prices and inflation, unused data files,
the market-state alert, and the watch list through the weekly rebuild."""
import json
import re
import threading
import time
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from trading import macro_feeds as mf, market_gap as mg, valuation_context as vc
from web import auth, db, job_memory, market_panels as mp, push_ntfy, resource_feed, scheduler, state, valuation_view as vv

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "trading/tests/fixtures"
FRED, CPI = mf.fetch_fred, mf.fetch_cpi                    # the shared setup blocks both in every web test


def _client():
    from fastapi.testclient import TestClient
    from web.main import app
    c = TestClient(app)
    c.__enter__()
    assert c.post("/login", data={"email": "owner@sourceborn.in", "password": auth._SEEDED_PWD}).status_code == 200
    return c


# ------------------------------------------------------------ D34: the feeds
def test_fred_is_asked_without_a_browser_name(monkeypatch):
    import httpx
    asked = {}
    def get(url, **kw):
        asked.update(kw, url=url)
        return SimpleNamespace(text="observation_date,DCOILBRENTEU\n2026-12-15,83.33\n", raise_for_status=lambda: None)
    monkeypatch.setattr(httpx, "get", get)
    assert FRED("fred_brent")[0]["value"] == 83.33
    assert "headers" not in asked and "id=DCOILBRENTEU" in asked["url"]


def test_the_ministrys_answer_gives_one_figure_a_month(monkeypatch):
    import httpx
    raw = json.loads((FIX / "mospi_cpi_2026-12-23.json").read_text())
    raw["data"] += [{**raw["data"][0], "sector": "Rural", "inflation": "99"}, {**raw["data"][0], "division": "Food and beverages", "inflation": "99"},
                    {**raw["data"][0], "state": "Goa", "inflation": "99"}, {**raw["data"][0], "month": "Total"}, {**raw["data"][0], "inflation": None}]
    urls = []
    monkeypatch.setattr(httpx, "get", lambda url, **kw: urls.append(url) or SimpleNamespace(json=lambda: raw, raise_for_status=lambda: None))
    rows = CPI(date(2026, 12, 23))
    assert [r["date"] for r in rows] == [f"2026-{m:02d}-01" for m in range(1, 12)] and (rows[-1]["value"], rows[-1]["index"]) == (6.17, 110.43)
    assert len(urls) == 1 and "year=2026" in urls[0]
    CPI(date(2027, 1, 13))                                       # December's figure comes under the old year
    assert ["year=2026" in urls[1], "year=2027" in urls[2]] == [True, True]
    def get(url, **kw):                                          # January: the new year's file is not there yet
        if "year=2027" in url or down:
            raise OSError("404")
        return SimpleNamespace(json=lambda: raw, raise_for_status=lambda: None)
    down = False
    monkeypatch.setattr(httpx, "get", get)
    assert CPI(date(2027, 1, 13))[-1]["date"] == "2026-11-01"
    down = True
    with pytest.raises(OSError):
        CPI(date(2027, 1, 13))


def test_gold_reads_closed_days_only(monkeypatch):
    idx = pd.to_datetime(["2026-12-21", "2026-12-22", "2026-12-23"])
    asked = []
    client = SimpleNamespace(ask_daily_candles=lambda *a: asked.append(a) or pd.DataFrame({"Close": [102.4, np.nan, 101.0]}, index=idx))
    now = {"t": datetime(2026, 12, 23, 11, 0, tzinfo=mf.IST)}
    monkeypatch.setattr(mf, "datetime", type("D", (datetime,), {"now": classmethod(lambda c, tz=None: now["t"])}))
    assert [(r["date"], r["value"]) for r in mf.fetch_gold(client, "2026-12-18", date(2026, 12, 23))] == [("2026-12-21", 102.4)]
    assert asked[0] == (mf.GOLD_KEY, "2026-12-19", "2026-12-23")
    now["t"] = datetime(2026, 12, 23, 15, 40, tzinfo=mf.IST)
    assert mf.fetch_gold(client, "2026-12-18", date(2026, 12, 23))[-1]["date"] == "2026-12-23"
    assert mf.fetch_gold(client, "2026-12-23", date(2026, 12, 23)) == [] and len(asked) == 2
    client.ask_daily_candles = lambda *a: None                                               # Upstox answered: no candle in that window
    assert mf.fetch_gold(client, "2026-12-18", date(2026, 12, 23)) == []
    client.ask_daily_candles = lambda *a: 1 / 0                                              # a refusal is no "nothing new"
    for c, fault in ((client, ZeroDivisionError), (None, RuntimeError)):
        with pytest.raises(fault):
            mf.fetch_gold(c, "2026-12-18", date(2026, 12, 23))


def _row(series, day, value):
    return {"series": series, "date": day, "value": value, "fetched": "f"}


def test_the_strip_shows_all_eleven_with_their_dates_and_never_a_zero():
    today = date(2026, 12, 23)
    cards = {c["series"]: c for c in mp.global_market_panel([
        _row("fred_brent", "2026-12-15", 83.33), _row("fred_copper", "2026-11-01", 13108.6), _row("india_cpi", "2026-11-01", -0.4),
        _row("gold_etf", "2026-12-01", 101.3), _row("fred_us10y", "2026-12-21", 0)], today)}
    assert list(cards) == [*mf.FRED_SERIES, *mf.OTHER_SERIES] and len(cards) == 11
    show = lambda k: (cards[k]["value"], cards[k]["as_of"], cards[k]["status"])                              # noqa: E731
    assert show("fred_brent") == (83.33, "2026-12-15", "STORED") and show("fred_copper") == (13108.6, "Nov 2026", "STORED")
    assert show("india_cpi") == (-0.4, "Nov 2026", "STORED") and show("gold_etf") == (101.3, "2026-12-01", "STALE")
    assert show("fred_us10y") == show("fred_dollar") == (None, "", "DATA_NEEDED")
    late = {c["series"]: c["status"] for c in mp.global_market_panel([_row("india_cpi", "2026-11-01", 6.0)], date(2027, 1, 26))}
    assert late["india_cpi"] == "STALE"                                       # December's figure is two weeks late


def test_the_job_stores_every_series_and_one_failure_stops_only_itself(monkeypatch):
    stored, tried, said = [], {}, []
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_macro_rows", lambda s=None: [])
    monkeypatch.setattr(db, "save_macro_rows", lambda rows: stored.extend(rows) or len(rows))
    monkeypatch.setattr(resource_feed, "record_attempt", lambda s, st, e="": tried.__setitem__(s, (st, e)))
    monkeypatch.setattr(scheduler, "_refresh_journal", lambda a, why, **k: said.append((a, why)))
    monkeypatch.setattr(mf, "fetch_nse_all_indices", lambda: {})
    monkeypatch.setattr(mf, "parse_nse_all_indices", lambda *a, **k: [])
    monkeypatch.setattr(mf, "fetch_fred", lambda s, last="": [_row(s, "2026-12-22", 5.0)] if s != "fred_brent" else 1 / 0)
    monkeypatch.setattr(mf, "fetch_gold", lambda c, last="": [_row("gold_etf", "2026-12-22", 101.3)])
    monkeypatch.setattr(mf, "fetch_cpi", lambda: 1 / 0)
    scheduler._market_feeds_refresh(0)
    assert {r["series"] for r in stored} == ({*mf.FRED_SERIES} - {"fred_brent"}) | {"gold_etf"}
    assert tried["gold_etf"] == ("OK", "") and tried["fred_brent"] == ("FAILED", "FRED request failed (ZeroDivisionError).") and tried["india_cpi"][0] == "FAILED"
    text = dict(said)
    assert "Gold (GOLDBEES fund, Rs a unit) 101.3 (2026-12-22, Gold (GOLDBEES); 1 day(s))" in text["MARKET_FEEDS"] and "India CPI fetch failed" in text["MARKET_FEEDS_FAILED"]


def test_no_rule_reads_the_new_series():
    names = ("fred_brent", "fred_us10y", "fred_dollar", "fred_copper", "gold_etf", "india_cpi")
    readers = {str(p.relative_to(ROOT)) for d in ("trading", "web") for p in (ROOT / d).rglob("*.py")
               if "tests" not in p.parts and any(n in p.read_text() for n in names)}
    assert readers == {"trading/macro_feeds.py", "web/market_panels.py", "web/resource_feed.py", "web/scheduler.py"}
    assert all(resource_feed.USED_BY[n] == "Dashboard strip: display only" for n in names)


# ------------------------------------------------------------ D22: the yield
def test_the_dens_yield_goes_on_where_the_file_stops(monkeypatch):
    base = vv._read_bond_series()
    assert base.index[-1].date() == date(2026, 6, 8)
    rows = [_row("gsec10y_yield", "2026-06-05", 9.9), _row("gsec10y_yield", "2026-06-09", 6.96), _row("gsec10y_yield", "2026-12-22", 7.11), _row("gsec10y_yield", "2026-12-21", None)]
    monkeypatch.setattr(db, "load_macro_rows", lambda s=None: rows if s == "gsec10y_yield" else [])
    got, said = vv._yield_series()
    assert got.index.is_monotonic_increasing and float(got.loc["2026-06-05"]) == float(base.loc["2026-06-05"]) and got.iloc[-2:].tolist() == [6.96, 7.11]
    assert said == "committed file to 2026-06-08, then stored daily yields from 2026-06-09"
    den = vv.section(state.cfg(), state.portfolio())                                                     # what the Den prints
    assert den["bond_last"] == ("2026-12-22", 7.11) and den["bond_src"] == said
    vv.clear_series_cache()
    monkeypatch.setattr(db, "load_macro_rows", lambda s=None: 1 / 0)
    got, said = vv._yield_series()
    assert len(got) == len(base) and said == "committed file to 2026-06-08"


def test_a_yield_weeks_away_is_not_that_days_yield():
    idx = pd.bdate_range("2025-01-01", "2026-12-22")
    px = pd.Series(np.linspace(100, 120, len(idx)), index=idx)
    bond = pd.Series([7.0, 7.2], index=pd.to_datetime(["2026-06-08", "2026-12-20"]))
    run = lambda asof, b=bond: vc.context("X.NS", 100.0, asof, px, px, "Nifty", bond=b, rate_now_pct=None, erp_pct=5.0, growth_pct=8.0,      # noqa: E731
                                          inflation_shift_pp=0.0, sentiment={}, today=date(2026, 12, 23))["legs"]["rates"]
    assert run("2026-06-20")["rate_then_date"] == "2026-06-08"
    assert run("2026-06-20")["rate_now_source"] == "reading of 2026-12-20"                               # stored after the file's end: not "file"
    late = run("2026-06-24")
    assert late["rate_then_date"] is None and late["why"] == "no 10-year yield within 15 days before the valuation date"
    assert run("2026-06-10", bond.iloc[:1])["rate_now_source"] is None                                     # nor is June's yield today's


# ------------------------------------------------------------ D24: the same two days
def _px(days, start, end):
    return pd.DataFrame({"Close": np.linspace(start, end, len(days))}, index=days)


def test_stocks_and_index_are_read_on_the_same_two_days():
    days = pd.bdate_range("2026-08-03", periods=90)
    bench = pd.DataFrame({"Close": np.full(90, 100.0)}, index=days)
    bench.iloc[-1] = 90.0                                                                   # the index has today, the stocks do not yet
    whole = _px(days[:-1], 100, 200)
    hole = whole.drop(whole.index[40])                                                     # a missing day used to shift its first day
    tz = whole.copy(); tz.index = tz.index.tz_localize("Asia/Kolkata")
    late = whole.iloc[:-1]                                                                  # no close on the last day
    young = whole.iloc[-10:]
    hist = {f"S{i}.NS": whole for i in range(120)} | {"HOLE.NS": hole, "TZ.NS": tz, "LATE.NS": late, "NEW.NS": young, "FUND.NS": whole}
    got = mg.reading(hist, bench, exclude={"FUND.NS"}, windows=(20, 60))
    last, first = days[-2].date(), days[-22].date()
    want = round((float(whole.loc[days[-2], "Close"]) / float(whole.loc[days[-22], "Close"]) - 1) * 100, 2)
    w = got["windows"]["20"]
    assert got["asof"] == last.isoformat() and (w["from"], w["to"]) == (first.isoformat(), last.isoformat())
    assert (w["index_pct"], w["median_pct"], w["sample"], w["left_out"]) == (0.0, want, 122, 2)
    assert mg.reading(hist, bench.iloc[:15]) is None and mg.reading({"A.NS": whole}, bench) is None
    old = {k: v.iloc[:-9] for k, v in hist.items()}
    assert mg.reading(old, bench) is None                                                   # prices two weeks behind are no reading


def test_the_card_prints_the_days_and_who_was_left_out():
    w = {"index_pct": 1.0, "median_pct": -1.0, "gap_points": 2.0, "beat_share": .4, "up_share": .4, "sample": 1100, "state": "broad"}
    row = mp.market_gap_panel(SimpleNamespace(market_gap={"asof": "2026-12-22", "windows": {"20": {**w, "from": "2026-11-24", "to": "2026-12-22", "left_out": 9}, "60": w}}), "2026-12-23")["rows"]
    assert (row[0]["from"], row[0]["to"], row[0]["left_out"]) == ("2026-11-24", "2026-12-22", 9) and (row[1]["from"], row[1]["left_out"]) == ("", None)


# ------------------------------------------------------------ D42: the alert
from trading.tests.test_engine_direct import eng  # noqa: E402,F401


def test_one_line_and_one_buzz_per_change(eng, monkeypatch):                              # noqa: F811
    from trading import regime as E
    now = {"r": "neutral"}
    real = E.fetch_regime
    def reading(*a, **k):
        got = real(*a, **k)
        got.regime, got.reasoning, got.vix = now["r"], "Nifty under its 200-day average", now.get("vix", 14.0)
        got.feed_ok = True
        return got
    monkeypatch.setattr(E, "fetch_regime", reading)
    slack = []
    monkeypatch.setattr("trading.alerts.notify_regime_switch", lambda *a: slack.append(a[:2]))
    lines = lambda: [e for e in eng.portfolio.decision_journal if e["action"] == "MARKET_STATE_CHANGE"]      # noqa: E731
    eng.portfolio.last_regime = None
    eng.scan()
    assert eng.portfolio.last_regime == "neutral" and lines() == []                       # the first reading of a book is no change
    now["r"] = "correction"
    eng.scan(); eng.scan()
    assert [(e["prev"], e["new"]) for e in lines()] == [("neutral", "correction")] and slack == [("unknown", "neutral"), ("neutral", "correction")]
    assert lines()[0]["why"] == "neutral -> correction. Nifty under its 200-day average"
    def step(state_, vix, side=False):
        now.update(r=state_, vix=vix)
        cfg_mode = eng.cfg.mode
        if side:
            eng.cfg.mode = "intraday"
        eng.scan(side_pass=side)
        eng.cfg.mode = cfg_mode
        return [(e["prev"], e["new"]) for e in lines()][1:]
    assert step("panic", 30.0) == [("correction", "panic")]
    # the VIX request fails in two passes: the stored state flips, nobody is told a change that is none
    assert step("correction", None) == step("panic", 31.0) == step("correction", None) == [("correction", "panic")] and eng.portfolio.last_regime == "correction"
    assert step("neutral", 15.0, side=True) == [("correction", "panic")]                              # the 5-minute pass may read old numbers
    assert step("correction", 20.0) == [("correction", "panic"), ("panic", "correction")]             # a full reading ends it
    del eng.portfolio.decision_journal[-1:]
    eng.portfolio.decision_journal[:] = [e for e in eng.portfolio.decision_journal if e.get("action") != "MARKET_STATE_CHANGE" or e["prev"] == "neutral"]
    sent = []
    monkeypatch.setattr(push_ntfy, "send", lambda **k: sent.append(k["message"]) or True)
    monkeypatch.setattr(push_ntfy, "_load", lambda: {"enabled": True, "topic": "t", "last_push_ts": "2000"})
    monkeypatch.setattr(push_ntfy, "_save", lambda d: None)
    monkeypatch.setattr(push_ntfy, "_TRIMMED", type(push_ntfy._TRIMMED)(maxlen=5))
    monkeypatch.setattr(state, "portfolio", lambda: SimpleNamespace(decision_journal=lines()))
    push_ntfy.push_journal_events()
    assert sent == ["🌡️ Market state:  neutral -> correction. Nifty under its 200-day average"]


# ------------------------------------------------------------ D43: the watch list
def _book(**k):
    return SimpleNamespace(scan_matrix={"score_floor": 62.0}, last_scan_picks=[
        {"ticker": "WATCH.NS", "score": 57.0}, {"ticker": "CLEAR.NS", "score": 70.0}, {"ticker": "LOW.NS", "score": 54.9}, {"ticker": "NONE.NS"}, "junk", {"score": 90}], **k)


def test_the_dashboards_watch_list_is_read_in_one_place():
    cfg = SimpleNamespace(min_score_to_enter=60.0, watch_floor=55.0)
    assert mp.dashboard_watch_names(_book(), cfg) == {"WATCH.NS", "CLEAR.NS"}
    assert mp.watch_marks(SimpleNamespace(scan_matrix={"score_floor": "x"}), cfg) == (60.0, 55.0)
    assert mp.dashboard_watch_names(SimpleNamespace(), cfg) == set()
    src = (ROOT / "web/routes/dashboard.py").read_text()
    assert "mp.watch_marks(p, cfg)" in src and 'get("score_floor", cfg.min_score_to_enter)' not in src


@pytest.fixture
def rebuilt(monkeypatch):
    """One weekly rebuild: BIG.NS earns its place, the rest are far below the cut."""
    doc = lambda t, close, vol: {"ticker": t, "candles": [["2026-12-21", close, close, close, close, vol]] * 20}        # noqa: E731
    small = ("WATCH.NS", "CLEAR.NS", "LOW.NS", "TRIG.NS", "HELD.NS", "FUND.NS")
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "save_settings", lambda *a, **k: True)
    monkeypatch.setattr(db, "history_tails", lambda n: [doc("BIG.NS", 500.0, 1e6), *(doc(t, 2.0, 1e3) for t in small)])
    monkeypatch.setattr(scheduler, "_listed_now", lambda: set())
    monkeypatch.setattr("trading.universes.fund_unit_tickers", lambda *a: frozenset({"FUND.NS"}))
    cfg, p = state.cfg(), state.portfolio()
    keys = ("trigger_watch", "news_watch", "last_scan_picks", "scan_matrix", "universe_batch", "universe_ledger", "positions")
    old, old_u = {k: getattr(p, k) for k in keys}, cfg.custom_universe
    monkeypatch.setattr(cfg, "min_score_to_enter", 62.0); monkeypatch.setattr(cfg, "watch_floor", 55.0)
    p.trigger_watch, p.news_watch = {"watchlist": ["TRIG.NS", "FUND.NS"]}, {}
    p.scan_matrix, p.positions = {"score_floor": 62.0}, {"HELD.NS": SimpleNamespace(ticker="HELD.NS")}
    p.last_scan_picks = _book().last_scan_picks[:3] + [{"ticker": "FUND.NS", "score": 90.0}, {"ticker": "HELD.NS", "score": 80.0}, {"ticker": "TRIG.NS", "score": 58.0}]
    monkeypatch.setattr(p, "save", lambda *a, **k: None)
    scheduler.refresh_liquid_universe("test")
    yield SimpleNamespace(cfg=cfg, p=p, batch=p.universe_batch)
    cfg.custom_universe = old_u
    for k, v in old.items():
        setattr(p, k, v)


def test_the_weekly_rebuild_carries_the_dashboards_watch_list(rebuilt):
    names, b = set(rebuilt.cfg.custom_universe), rebuilt.batch
    assert {"BIG.NS", "WATCH.NS", "CLEAR.NS", "TRIG.NS", "HELD.NS"} <= names and not names & {"LOW.NS", "FUND.NS"}
    assert b["dashboard_carried"] == ["CLEAR.NS", "TRIG.NS", "WATCH.NS"] and b["held_carried"] == ["HELD.NS"] and b["dashboard_kept"] == 3
    why = {r["ticker"]: r["reason"] for r in rebuilt.p.universe_ledger if r["move"] == "in"}
    assert why["WATCH.NS"] == "carried in by rule: Dashboard watch list" and why["TRIG.NS"] == "carried in by rule: watchlist" and why["HELD.NS"] == "carried in by rule: held"


def test_a_stock_that_left_the_market_is_not_carried_for_its_score(monkeypatch):
    """Row D13 took it off the list; a good last score must not put it back every week."""
    from trading.universe_select import select_liquid_universe
    doc = lambda t, vol=1e6, day="2026-12-21": {"ticker": t, "candles": [[day, 500.0, 500.0, 500.0, 500.0, vol]] * 20}      # noqa: E731
    docs = [*(doc(f"B{i}.NS") for i in range(5)), doc("GONE.NS"), doc("HALT.NS", 10, "2026-11-20"), doc("SMALL.NS", 10), doc("OWN.NS", 10, "2026-11-20")]
    listed = {f"X{i}.NS" for i in range(1500)} | {f"B{i}.NS" for i in range(5)} | {"HALT.NS", "SMALL.NS"}
    got = select_liquid_universe(docs, target=9, listed=listed, always_include=["OWN.NS"], also=["GONE.NS", "HALT.NS", "SMALL.NS", "NEVER.NS"])
    assert got["held_added"] == ["OWN.NS", "SMALL.NS"] and len(got["tickers"]) == 7
    seen = {}
    monkeypatch.setattr("trading.universe_select.select_liquid_universe", lambda *a, **k: seen.update(k) or {"tickers": [], "sample": 0})
    monkeypatch.setattr(db, "is_connected", lambda: True); monkeypatch.setattr(db, "history_tails", lambda n: [])
    monkeypatch.setattr(mp, "dashboard_watch_names", lambda p, cfg: {"DASH.NS"})
    scheduler.refresh_liquid_universe("test")
    assert seen["also"] == ["DASH.NS"] and "DASH.NS" not in seen["always_include"]


def test_the_scan_page_names_each_group_once(rebuilt, monkeypatch):
    from fastapi.testclient import TestClient
    from jinja2 import Environment, FileSystemLoader
    html = (ROOT / "web/templates/scan.html").read_text()
    part = html[html.index("    {% if universe_batch.held_added %}"):html.index('    <div class="grid md:grid-cols-2 gap-3 pt-1">')]
    draw = lambda b, held=0: " ".join(re.sub(r"<[^>]+>", " ", Environment(loader=FileSystemLoader("."), autoescape=True).from_string(part).render(universe_batch=b, dashboard_carried_held=held)).split())     # noqa: E731
    text = draw(rebuilt.batch, 1)
    assert "held (1) : HELD" in text and "on the trigger or news watch list (1) : TRIG" in text and "on the Dashboard&#39;s watch list (2) : CLEAR, WATCH" in text
    assert "of the 3 carried in from it, 1 are held now" in text and "still have to pass every buy check" in text
    old = {k: v for k, v in rebuilt.batch.items() if k not in ("dashboard_carried", "dashboard_kept", "held_carried")}
    assert "held, or on one of these lists:" in draw(old) and "Dashboard" not in draw({**old, "held_added": ["HELD.NS"]}) and TestClient


# ------------------------------------------------------------ D5: job memory
@pytest.fixture
def mem(monkeypatch):
    w = SimpleNamespace(rss=300.0, record=400.0, logged=[])
    monkeypatch.setattr(job_memory, "rss_mb", lambda: w.rss)
    monkeypatch.setattr(job_memory, "_record_mb", lambda: w.record)
    monkeypatch.setattr(job_memory, "_RUNNING", {}); monkeypatch.setattr(job_memory, "_RECENT", type(job_memory._RECENT)(maxlen=job_memory.RECENT))
    monkeypatch.setattr(job_memory, "_WORST", {}); job_memory._ENDED_FIRST.clear(); monkeypatch.setattr(job_memory, "_LOOKER", threading.current_thread())        # the test looks, not the thread
    monkeypatch.setattr(job_memory.log, "warning", lambda m, *a: w.logged.append(m % a))
    return w


def test_a_jobs_rise_its_highest_and_its_company_are_kept(mem):
    job_memory.started("scan")
    mem.rss = 380.0; job_memory._look()
    job_memory.started("exits")
    mem.rss = 390.0; job_memory._look(); mem.rss = 350.0; job_memory.ended("exits")
    mem.rss = 330.0; job_memory.ended("scan", failed=True)
    scan = job_memory.status()["by_rise"][0]
    assert (scan["job"], scan["start_mb"], scan["peak_mb"], scan["end_mb"], scan["with"], scan["failed"]) == ("scan", 300, 390, 330, ["exits"], True)
    assert [r["job"] for r in job_memory.status()["recent"]] == ["scan", "exits"] and job_memory.status()["running"] == {}
    assert job_memory.status()["recent"][1]["with"] == ["scan"] and mem.logged == ["memory: job scan rose from 300 to 390 MB in 0 s (with exits)"]


def test_a_spike_between_two_looks_is_seen_when_it_is_a_record(mem):
    job_memory.started("a"); mem.record = 520.0; job_memory.ended("a")
    job_memory.started("b"); job_memory.ended("b")                                          # the record is older than b
    assert [(r["job"], r["peak_mb"]) for r in job_memory.status()["by_rise"]] == [("a", 520), ("b", 300)]


def test_a_job_cut_off_leaves_its_warnings(mem):
    job_memory.started("scan")
    for mem.rss in (399.0, 401.0, 450.0, 502.0):
        job_memory._look()
    assert mem.logged == ["memory: 401 MB while job scan runs (it started at 300 MB)", "memory: 502 MB while job scan runs (it started at 300 MB)"]
    assert job_memory.status()["running"]["scan"]["peak_mb"] == 502


def test_it_is_bounded_and_the_biggest_rise_never_drops_out(mem):
    def job(name, rise):
        job_memory.started(name); mem.rss += rise; job_memory._look(); mem.rss -= rise; job_memory.ended(name)
    job("riser", 250)
    mem.rss = 480.0                                                                         # the app holds more for the rest of the day
    for i in range(40):
        job(f"j{i % 20}", 2); job("each minute", 0)
    s = job_memory.status()
    assert s["by_rise"][0]["job"] == "riser" and len(s["by_rise"]) == 22 and [r["job"] for r in s["recent"]] == ["riser"]
    job("riser", 10)                                                                        # a calm run does not replace its worst
    assert [r["peak_mb"] - r["start_mb"] for r in job_memory.status()["by_rise"]][0] == 250
    for _ in range(40):
        job("mid", 20)
    assert len(job_memory.status()["recent"]) == job_memory.RECENT and job_memory.status()["by_rise"][0]["job"] == "riser"
    job_memory.ended("never started")


def test_a_job_that_ends_before_its_start_is_announced_is_not_left_running(mem):
    """The scheduler hands a job over first and announces it after; found by the full suite."""
    job_memory.ended("quick", False, "10:00"); job_memory.started("quick", "10:00")
    assert job_memory.status()["running"] == {} and [r["job"] for r in job_memory.status()["by_rise"]] == ["quick"]
    job_memory.started("quick", "10:05")                                                      # its next run is its own
    assert list(job_memory.status()["running"]) == ["quick"]
    job_memory.ended("quick", False, "10:05")
    assert job_memory.status()["running"] == {} and len(job_memory._ENDED_FIRST) == 0


def test_a_run_that_came_too_late_is_not_left_running(mem):
    job_memory.started("scan", "09:20"); job_memory.ended("scan", False, "09:20", ran=False)
    assert job_memory.status()["running"] == {} and job_memory.status()["by_rise"] == []
    job_memory.ended("scan", False, "09:25", ran=False); job_memory.started("scan", "09:25")   # skipped before its start was announced
    assert job_memory.status()["running"] == {}
    job_memory.started("scan", "09:30"); job_memory.ended("scan", False, "09:35"); job_memory.started("scan", "09:35")
    assert job_memory.status()["running"]["scan"] and job_memory._RUNNING["scan"]["run"] == "09:30"                     # another run's end does not end this one


def test_the_scheduler_skips_a_late_job_and_the_list_says_so(mem):
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.events import EVENT_JOB_MISSED
    s = BackgroundScheduler(timezone="UTC"); done = threading.Event()
    s.add_listener(job_memory.listen, scheduler._job_memory_mask()); s.add_listener(lambda e: done.set(), EVENT_JOB_MISSED)
    from datetime import timedelta, timezone as tz
    s.add_job(lambda: None, "date", run_date=datetime.now(tz.utc) - timedelta(seconds=30), id="late", misfire_grace_time=1); s.start()
    assert done.wait(20)
    s.shutdown()
    assert job_memory.status()["running"] == {}


def test_work_a_job_hands_to_a_thread_is_listed(mem, monkeypatch):
    seen = []
    def work():
        mem.rss = 480.0; job_memory._look(); seen.append(list(job_memory.status()["running"]))
    job_memory.listed("rotation_catchup", work)()
    assert seen == [["rotation_catchup"]] and job_memory.status()["by_rise"][0]["job"] == "rotation_catchup" and not job_memory.status()["running"]
    with pytest.raises(ZeroDivisionError):
        job_memory.listed("x", lambda: 1 / 0)()
    assert job_memory.status()["recent"][0]["failed"] is True
    monkeypatch.setattr(job_memory, "started", lambda j: 1 / 0); monkeypatch.setattr(job_memory, "ended", lambda j, f: 1 / 0)
    job_memory.listed("x", lambda: seen.append("ran"))()                                      # the listing never stops the work
    assert seen[-1] == "ran" and 'job_memory.listed("rotation_catchup", _catchup_run)' in (ROOT / "web/scheduler.py").read_text()


def test_a_looker_that_could_not_start_is_tried_again(mem, monkeypatch):
    made = []
    class Thread:
        def __init__(self, **k): made.append(self)
        def start(self):
            if len(made) == 1:
                raise RuntimeError("can't start new thread")
        def is_alive(self): return True
    monkeypatch.setattr(job_memory, "_LOOKER", None); monkeypatch.setattr(job_memory, "_Thread", Thread)
    with pytest.raises(RuntimeError):
        job_memory.started("a")
    job_memory.started("b"); job_memory.started("c")
    assert len(made) == 2


def test_the_looker_runs_only_while_a_job_does(monkeypatch):
    monkeypatch.setattr(job_memory, "LOOK_S", 0.01)
    job_memory.started("real")
    assert any(t.name == "job-memory" for t in threading.enumerate())
    job_memory.ended("real")
    for _ in range(200):
        if not any(t.name == "job-memory" for t in threading.enumerate()):
            break
        time.sleep(0.01)
    assert job_memory._LOOKER is None and "real" in {r["job"] for r in job_memory.status()["by_rise"]}


def test_the_scheduler_reports_every_job(mem):
    from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_SUBMITTED
    from apscheduler.schedulers.background import BackgroundScheduler
    s = BackgroundScheduler(timezone="UTC"); done = threading.Event()
    s.add_listener(job_memory.listen, EVENT_JOB_SUBMITTED | EVENT_JOB_EXECUTED | EVENT_JOB_ERROR)
    s.add_listener(lambda e: done.set(), EVENT_JOB_ERROR)
    s.add_job(lambda: 1 / 0, id="breaks"); s.start()
    assert done.wait(20)
    s.shutdown()                                                                            # waits for both announcements
    assert (job_memory.status()["recent"][0]["job"], job_memory.status()["recent"][0]["failed"]) == ("breaks", True)
    src = (ROOT / "web/scheduler.py").read_text()
    assert "_SCHED.add_listener(job_memory.listen, _job_memory_mask())" in src and src.index("add_listener(job_memory.listen") < src.index("add_listener(_release_after_job")
    job_memory.listen(None)


# ------------------------------------------------------------ D36: unused files
def test_every_file_a_frozen_study_reads_is_unchanged():
    """CI's combined-research job refuses a changed one an hour later; here it shows at once."""
    import hashlib
    import json
    files = json.loads((ROOT / "research/combined_2026_11_17/runtime-assets.json").read_text())["files"]
    assert len(files) > 400
    assert [n for n, want in files.items() if hashlib.sha256((ROOT / n).read_bytes()).hexdigest() != want["sha256"]] == []


def test_every_unread_file_is_labelled():
    text = (ROOT / "data/RESEARCH_ONLY.md").read_text()
    names = re.findall(r"^\| `([^`]+)`", text, re.M)
    assert len(names) == 8 and all((ROOT / "data" / n).exists() for n in names)
    code = "".join(p.read_text() for d in ("trading", "web") for p in (ROOT / d).rglob("*.py") if "tests" not in p.parts)
    assert [n for n in names if n in code] == []
