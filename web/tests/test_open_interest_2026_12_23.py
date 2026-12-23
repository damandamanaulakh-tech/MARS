"""Rows D2 and D45 part 1: open futures from NSE's daily file (shown, and in the
score only when switched on) and the day's FII and DII cash figures."""
import io
import zipfile
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from trading import data, external_panels as XP, nse_daily as ND, options_chain, scoring
from trading.config import Config
from trading.signals import flows as FL, futures_oi as FO
from web import db, nse_files, state

DAY = date(2026, 12, 22)
COLS = "TradDt,FinInstrmTp,TckrSymb,OptnTp,OpnIntrst\n"


def _file(rows, name="f.csv"):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(name, COLS + "".join(",".join(map(str, r)) + "\n" for r in rows))
    return b.getvalue()


def _rows(day="2026-12-22", n=100):
    return [*((day, "STF", f"S{i}", "", 10) for i in range(n)), (day, "STF", "S1", "", 5), (day, "STO", "S1", "CE", 7), (day, "STO", "S1", "PE", 9),
            (day, "STO", "S1", "PE", 1), (day, "IDF", "NIFTY", "", 99), (day, "STF", "S2", "", "")]


def test_every_expiry_of_a_stock_is_summed_and_indices_are_left_out():
    got = ND.open_interest(DAY, lambda url: _file(_rows()) if url.endswith("BhavCopy_NSE_FO_0_0_0_20261222_F_0000.csv.zip") else None)
    assert got["day"] == "2026-12-22" and got["oi"]["S1"] == [15, 7, 10] and got["oi"]["S2"] == [10, 0, 0] and "NIFTY" not in got["oi"]


@pytest.mark.parametrize("raw", [None, b"x", _file(_rows("2026-12-21")), _file(_rows(n=50)), _file(_rows(), "f.txt")])
def test_a_wrong_file_is_no_reading(raw):
    assert ND.open_interest(DAY, lambda url: raw) is None


def _flow(d=DAY, fii=(100.0, 30.0), dii=(50.0, 60.0)):
    return FL.FlowReading(trade_date=d, fii_buy=fii[0], fii_sell=fii[1], fii_net=fii[0] - fii[1], dii_buy=dii[0], dii_sell=dii[1], dii_net=dii[0] - dii[1])


def test_the_days_cash_needs_both_groups():
    assert ND.cash_flows(lambda: [_flow(), _flow(DAY - timedelta(days=1))]) == {"day": "2026-12-22", "fii": [100.0, 30.0, 70.0], "dii": [50.0, 60.0, -10.0]}
    assert ND.cash_flows(lambda: [_flow(dii=(0.0, 0.0))]) is None and ND.cash_flows(lambda: [_flow(fii=(0.0, 0.0))]) is None and ND.cash_flows(lambda: None) is None


# ---------------------------------------------------------------- the reading
@pytest.fixture
def oi(monkeypatch):
    """Ten sessions to 22 Dec; TCS futures and its price move as each test sets them."""
    from trading.corporate_actions import recent_sessions
    days = sorted(recent_sessions(DAY, 10))
    w = SimpleNamespace(days=days, stored={d: {"TCS": [100, 1, 1]} for d in days})
    monkeypatch.setattr(FO, "_READER", lambda: w.stored)
    monkeypatch.setattr(FO, "_SWITCH", None)
    FO.forget()
    w.close = pd.Series(100.0, index=pd.to_datetime(days))
    w.set = lambda futures, price: (w.stored[days[-1]].update(TCS=[futures, 1, 1]), w.close.__setitem__(w.close.index[-1], price), FO.forget())
    w.read = lambda today=DAY: FO.reading("TCS.NS", w.close, today)
    yield w
    FO.forget()


@pytest.mark.parametrize("futures,price,score,what", [
    (110, 95, 25.0, "shorts building"), (90, 95, 41.7, "longs leaving"), (90, 105, 75.0, "shorts covering"), (110, 105, 58.3, "longs building"),
    (105, 95, 37.5, "shorts building"), (300, 95, 25.0, "shorts building"), (100, 105, 50.0, "longs building")])
def test_the_four_cases(oi, futures, price, score, what):
    oi.set(futures, price)
    got = oi.read()
    assert (got["score"], got["what"], got["day"], got["since"]) == (score, what, oi.days[-1], oi.days[-6])
    assert FO.score_short_interest("TCS.NS", oi.close, DAY) == score and got["oi_pct"] == futures - 100 and got["price_pct"] == price - 100


def test_both_legs_are_read_on_the_same_two_days(oi):
    oi.set(110, 95)
    longer = pd.concat([oi.close, pd.Series([200.0, 300.0], index=pd.to_datetime(["2026-12-23", "2026-12-24"]))])       # prices run two days on
    assert FO.reading("TCS.NS", longer, date(2026, 12, 24))["price_pct"] == -5.0
    assert FO.reading("TCS.NS", oi.close.drop(oi.close.index[-6]), DAY) is None                                       # no price on the first day


def test_a_day_ahead_a_stale_record_or_a_gap_is_no_reading(oi):
    oi.set(110, 95)
    oi.stored["2030-01-01"] = {"TCS": [999, 1, 1]}
    FO.forget()
    assert oi.read()["day"] == oi.days[-1]
    assert oi.read(DAY + timedelta(days=10)) and oi.read(DAY + timedelta(days=11)) is None
    for d in oi.days[3:-1]:
        oi.stored.pop(d)
    oi.stored["2026-11-02"] = oi.stored["2026-11-03"] = oi.stored["2026-11-04"] = {"TCS": [100, 1, 1]}
    FO.forget()
    oi.close = pd.concat([pd.Series(100.0, index=pd.to_datetime(["2026-11-02", "2026-11-03", "2026-11-04"])), oi.close])       # prices are there, the positions between are not
    assert oi.read() is None and FO.score_short_interest("TCS.NS", oi.close, DAY) == 50.0


def test_the_committed_days_and_the_stored_ones_join(monkeypatch):
    monkeypatch.setattr(FO, "_READER", lambda: {"2026-08-11": {"RELIANCE": [7, 1, 1]}, "2026-08-12": {"RELIANCE": [8, 1, 1], "NEWCO": [0, 1, 1]}})
    FO.forget()
    try:
        rows = FO._load()["RELIANCE"]
        assert rows[-2:] == [("2026-08-11", 7.0), ("2026-08-12", 8.0)] and rows[-3][0] == "2026-08-10" and FO.panel_asof() == "2026-08-12" and "NEWCO" not in FO._load()
        monkeypatch.setattr(FO, "_READER", lambda: 1 / 0)
        FO.forget()
        assert FO.panel_asof() == "2026-08-11"
    finally:
        FO.forget()


# ---------------------------------------------------------------- the score
def test_the_score_uses_it_only_when_switched_on(oi, monkeypatch):
    oi.set(110, 95)
    monkeypatch.setattr(FO, "date", type("D", (date,), {"today": classmethod(lambda c: DAY)}))
    assert Config().futures_oi_score_enabled is False and scoring._short_interest_score("TCS.NS", oi.close) == 50.0
    monkeypatch.setattr(FO, "_SWITCH", lambda: True)
    assert scoring._short_interest_score("TCS.NS", oi.close) == 25.0
    monkeypatch.setattr(data._BT_LOCAL, "on", True, raising=False)                  # a past day must not see today's positions
    assert scoring._short_interest_score("TCS.NS", oi.close) == 50.0


def test_the_owners_switch_reaches_it(monkeypatch):
    import inspect
    from web.routes import settings_routes
    assert "futures_oi_score_enabled" in inspect.getsource(settings_routes)
    state.portfolio()                                                                  # the start-up wiring
    assert FO.in_score() is False
    monkeypatch.setattr(state.cfg(), "futures_oi_score_enabled", True)
    assert FO.in_score() is True and FO._READER is nse_files.stored_oi and XP._FO_READER is nse_files.stored_oi and FL._DAILY_READER is nse_files.stored_cash


def test_a_chain_dated_ahead_is_not_fresh():
    assert options_chain.is_fresh("2026-12-22", DAY) and options_chain.is_fresh("2026-12-20", DAY)
    assert not options_chain.is_fresh("2026-12-23", DAY) and not options_chain.is_fresh("2026-12-19", DAY)


def test_the_register_and_triggers_read_the_stored_days(monkeypatch):
    monkeypatch.setattr(XP, "_FO_READER", lambda: {"2026-08-11": {"RELIANCE": [7, 1, 1]}, "2026-08-12": {"RELIANCE": [8, 10, 20]}})
    XP.forget_fo_oi()
    try:
        got = XP._load_fo_oi()["RELIANCE"]
        assert list(got["fut_oi"].iloc[-2:]) == [7, 8] and got["fut_oi"].index[-3].date() == date(2026, 8, 10) and XP.pcr_oi("RELIANCE")
        monkeypatch.setattr(XP, "_FO_READER", lambda: 1 / 0)
        XP.forget_fo_oi()
        assert XP._load_fo_oi()["RELIANCE"].index[-1].date() == date(2026, 8, 11)
    finally:
        XP.forget_fo_oi()


# ---------------------------------------------------------------- the flow window
def test_nses_figure_of_the_day_stands_and_nsdl_fills_the_rest(monkeypatch):
    monkeypatch.setattr(FL, "fetch_flows_from_csv", lambda: None)
    monkeypatch.setattr(FL, "fetch_latest_flows", lambda: None)                       # NSE does not answer
    monkeypatch.setattr(FL, "_STORE_READER", lambda s: [{"date": d, "fii_buy": 1, "fii_sell": 2, "fii_net": -1.0} for d in ("2026-12-15", "2026-12-16", "2026-12-17")])
    monkeypatch.setattr(FL, "_DAILY_READER", lambda s: [{"date": d, "fii_buy": 9, "fii_sell": 2, "fii_net": 7.0, "dii_net": 3.0} for d in ("2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22")])
    got = FL.get_flows(max_age_days=0)
    assert [(f.trade_date.day, f.fii_net) for f in got] == [(22, 7.0), (21, 7.0), (18, 7.0), (17, 7.0), (16, -1.0), (15, -1.0)] and FL.fii_net_last_n_days(got, 5) == 27.0
    monkeypatch.setattr(FL, "fetch_latest_flows", lambda: [_flow(fii=(5.0, 1.0))])
    assert FL.get_flows(max_age_days=0)[0].fii_net == 4.0                              # NSE's own answer now wins
    monkeypatch.setattr(FL, "_DAILY_READER", lambda s: 1 / 0)
    assert len(FL.get_flows(max_age_days=0)) == 4
    monkeypatch.setattr(FL, "_DAILY_READER", None)
    assert FL.fetch_flows_from_daily() is None


# ---------------------------------------------------------------- the evening job
@pytest.fixture
def job(monkeypatch):
    w = SimpleNamespace(store={}, asked=[], cash={"day": "2026-12-22", "fii": [1.0, 2.0, -1.0], "dii": [3.0, 1.0, 2.0]}, forgot=[])
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "save_nse_day", lambda feed, doc: w.store.__setitem__((feed, doc["day"]), {**doc, "_id": 1, "feed": feed}) or True)
    monkeypatch.setattr(db, "load_nse_days", lambda feed, limit, strict=False: [v for k, v in sorted(w.store.items(), key=lambda x: x[0][1], reverse=True) if k[0] == feed][:limit])
    monkeypatch.setattr(db, "save_settings", lambda *a, **k: True)
    monkeypatch.setattr(state, "portfolio", lambda: SimpleNamespace(decision_journal=[], positions={}))
    monkeypatch.setattr(nse_files, "_CACHE", {}); monkeypatch.setattr(nse_files, "_today", lambda: DAY)
    monkeypatch.setattr(XP, "forget_fo_oi", lambda: w.forgot.append("panel")); monkeypatch.setattr(FO, "forget", lambda: w.forgot.append("reading"))
    none = lambda *a: None                                                              # noqa: E731
    w.src = SimpleNamespace(surveillance=none, deals=none, short_selling=none, participant_trades=none, cash_flows=lambda: w.cash,
                            open_interest=lambda d: w.asked.append(d.isoformat()) or {"day": d.isoformat(), "oi": {"TCS": [5, 1, 1]}})
    w.run = lambda: nse_files.run("21:20", DAY, w.src)
    return w


def test_a_gap_fills_newest_first_nine_days_a_run(job):
    from trading.corporate_actions import recent_sessions
    days = recent_sessions(DAY, nse_files.OI_SESSIONS)
    assert len(days) == nse_files.OI_SESSIONS                                           # the calendar reaches that far
    job.run()
    assert job.asked == days[:9] and job.forgot == ["panel", "reading"]
    for _ in range(3):
        job.run()
    assert job.asked == days
    job.run()
    assert len(job.asked) == len(days) and nse_files.stored_oi()["2026-12-22"] == {"TCS": [5, 1, 1]}


def test_a_revised_cash_figure_replaces_the_first(job):
    assert "cash 2026-12-22" in job.run()["saved"] and "cash 2026-12-22" not in job.run()["saved"]
    job.cash = {**job.cash, "fii": [1.0, 3.0, -2.0]}
    assert "cash 2026-12-22" in job.run()["saved"]
    assert nse_files.stored_cash() == [{"date": "2026-12-22", "fii_buy": 1.0, "fii_sell": 3.0, "fii_net": -2.0, "dii_buy": 3.0, "dii_sell": 1.0, "dii_net": 2.0}]
    assert nse_files.stored_cash("2026-12-23") == []


def test_the_stock_card_shows_the_reading_and_that_it_is_not_scored(oi, monkeypatch):
    from fastapi.testclient import TestClient
    from web import auth, candle_chart
    from web.main import app
    oi.set(110, 95)
    monkeypatch.setattr(FO, "date", type("D", (date,), {"today": classmethod(lambda c: DAY)}))
    idx = pd.bdate_range(end="2026-12-22", periods=300)
    df = pd.DataFrame({k: 100.0 for k in ("Open", "High", "Low", "Close")} | {"Volume": 1000.0}, index=idx)
    df.loc[df.index[-1], ["Low", "Close"]] = 95.0
    from web.routes import chart_routes
    monkeypatch.setattr(chart_routes, "load_ohlcv", lambda t, tail=0: df)
    monkeypatch.setattr(nse_files, "stock_facts", lambda t: {"day": "", "tags": [], "limit_used": None, "shorts": [], "deals": []})
    with TestClient(app) as c:
        FO.set_reader(lambda: oi.stored); FO.forget()
        assert c.post("/login", data={"email": "owner@sourceborn.in", "password": auth._SEEDED_PWD}).status_code == 200
        html = " ".join(c.get("/chart/TCS").text.split())
    assert 'data-stock-card-oi="25.0"' in html and "+10.0%" in html and "shorts building (reading 25.0, 50 is neutral)" in html and "Not in the score: tested" in html and candle_chart and datetime
