"""Shipment set 2, part 4 (owner, 24 Dec 2026): what a fall of Nifty would do, today's best profit, what each check left out. Rows P5 R4 U25."""
import json
import math
from datetime import datetime, time
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from trading.engine import TradingEngine
from web import market_whatif as M
from web import risk_sheet as K
from web import why_no_buy as W
from web.tests.test_risk_sheet_2026_12_24 import frame
from web.tests.test_trade_report_2026_12_24 import book, held, owner  # noqa: F401


def line(t, value, risk, under=False):
    return {"ticker": t, "value": float(value), "risk": risk, "under": under}


# ---------------------------------------------------------------- P5: a fall of Nifty --
def test_the_fall_by_hand():
    rows = [line("A", 1000, .05), line("B", 2000, .20), line("C", 500, None), line("U", 100, None, under=True)]
    got = M.book_fall(rows, {"A": 2.0, "B": .5, "U": 1.0})                          # C's movement is not known: one to one
    assert got["moves_with"] == 2000 + 1000 + 500 + 100 and got["value"] == 3600 and got["unread"] == 1 and got["beta"] == pytest.approx(1)
    five, ten = got["falls"]
    assert five["loss"] == pytest.approx(180) and ten["loss"] == pytest.approx(360)
    # with stops: A 10% down stops at 5% (50); B 2.5% (50); C 25; U goes at once
    assert five["with_stops"] == pytest.approx(50 + 50 + 25) and five["stopped"] == 2
    assert ten["with_stops"] == pytest.approx(50 + 100 + 50) and ten["stopped"] == 2
    assert M.book_fall([line("A", 100, None)], {"A": 30.0})["falls"][0]["loss"] == 100      # never more than all of it
    assert M.book_fall([], {}) is None and M.book_fall([line("A", 100, .05)], {"A": -1.0})["falls"][0]["loss"] == pytest.approx(-5)


def test_a_loss_with_stops_is_never_larger_than_without():
    rng = np.random.default_rng(2)
    for _ in range(200):
        rows = [line(f"S{n}", rng.uniform(1e5, 1e6), rng.uniform(0, .3)) for n in range(8)]
        for x in M.book_fall(rows, {f"S{n}": rng.uniform(0, 3) for n in range(8)})["falls"]:
            assert x["with_stops"] <= x["loss"] + 1e-6


def test_the_put_is_the_option_formula():
    """Against numbers worked out from the formula by hand for a 14% volatility."""
    got = M.put_cost(1_000_000.0, 14.0)
    t, s = 30 / 365, .14
    up = s * math.sqrt(t)
    d1 = (.065 + s * s / 2) * t / up
    from statistics import NormalDist
    n = NormalDist().cdf
    assert got["share"] == pytest.approx(math.exp(-.065 * t) * n(-(d1 - up)) - n(-d1)) and .012 < got["share"] < .015
    assert got["cost"] == pytest.approx(1e6 * got["share"]) and got["pays"] == {.05: 50_000, .10: 100_000}
    assert M.put_cost(1e6, 28.0)["share"] > 2 * got["share"]
    assert M.put_cost(1e6, None) is None and M.put_cost(0.0, 14.0) is None and M.put_cost(1e6, 0.0) is None and M.put_cost(1e6, float("nan")) is None


def test_the_risk_page_shows_the_fall(owner, monkeypatch):  # noqa: F811
    from web import db, state, valuation_view
    rng = np.random.default_rng(4)
    r = rng.normal(0, .01, 300)
    nifty = pd.Series(100 * np.exp(np.cumsum(r)), index=pd.bdate_range(end="2026-12-23", periods=300))
    twice = frame(100 * np.exp(np.cumsum(2 * r)))
    p = book([], [held("A.NS", float(twice["Close"].iloc[-1]), 0, qty=100), held("NONE.NS", 100, 0)])
    docs = {"A.NS": {"_id": "A.NS", "candles": [[str(d.date()), *map(float, x)] for d, x in zip(twice.index, twice.to_numpy())]}}
    monkeypatch.setattr(db, "history_docs", lambda names, rows=0, strict=False: {n: docs[n] for n in names if n in docs})
    seen = pd.Timestamp.today().normalize() - pd.Timedelta(days=2)                   # a reading over 7 days old is called old: never a fixed date
    monkeypatch.setattr(valuation_view, "_index_field", lambda f: nifty if f == "nifty_close" else pd.Series([13.5], index=[seen]))
    monkeypatch.setattr(state, "engine", lambda e=TradingEngine(state.cfg(), p): e)
    K._KEPT.clear()
    got = K.view()
    a = 100 * float(twice["Close"].iloc[-1])
    assert got["fall"]["unread"] == 1 and got["fall"]["moves_with"] == pytest.approx(2 * a + 1000, rel=.01) and got["put"] == M.put_cost(got["fall"]["moves_with"], 13.5)
    html = owner.get("/positions/risk").text
    assert "data-risk-fall" in html and "data-risk-put" in html and f"India VIX 13.5 ({seen:%d %b %Y})" in html and "already under their stop count" not in html and "1 without enough days count one to one" in html and ">-5%<" in html and "A real sale can be below the stop" in html
    monkeypatch.setattr(valuation_view, "_index_field", lambda f: None)
    K._KEPT.clear()
    html = owner.get("/positions/risk").text
    assert "data-risk-fall" in html and "data-risk-put" not in html and "data-risk-error" not in html and "every holding counts one to one" in html and "without enough days" not in html
    monkeypatch.setattr(valuation_view, "_index_field", lambda f: nifty if f == "nifty_close" else pd.Series([12.2], index=[pd.Timestamp("2026-08-07")]))
    p.positions["A.NS"].stop_price = 1e6
    K._KEPT.clear()
    html = owner.get("/positions/risk").text
    assert "India VIX 12.2 (07 Aug 2026, an old reading)" in html and "already under their stop count as sold at the stored price" in html
    p.positions.clear()
    K._KEPT.clear()
    assert "data-risk-fall" not in owner.get("/positions/risk").text
    K._KEPT.clear()


# ---------------------------------------------------------------- R4: today's best --
NOW = datetime(2026, 12, 24, 9, 0)                                                  # 14:30 IST


def test_todays_profit_now_best_and_worst():
    p = book()
    p.equity_history = [("2026-12-23T04:05:00", 700.0), ("2026-12-23T10:05:00", 1000.0), ("2026-12-24T03:50:00", 990.0), ("2026-12-24T06:00:00", 1060.0), ("bad", "x"), ("2026-12-24T07:30:00", float("nan")), ("2026-12-24T09:00:00", 1020.0), ("2026-12-24T09:00:01", float("nan"))]
    got = M.day_profit(p, NOW)
    assert (got["now"], got["best"], got["best_at"], got["worst"], got["worst_at"], got["at"]) == (20, 60, "11:30", -10, "09:20", "14:30") and got["base"] == 1000 and got["base_at"] == "Wed 23 Dec, 15:35"
    p.equity_history = p.equity_history[:1]
    assert M.day_profit(p, NOW) is None                                             # no mark today yet
    p.equity_history = [("2026-12-24T03:50:00", 990.0)]
    assert M.day_profit(p, NOW) is None                                             # nothing to compare with


def test_the_day_turns_at_midnight_in_india():
    p = book()
    p.equity_history = [("2026-12-23T18:00:00", 1000.0), ("2026-12-23T18:45:00", 1010.0)]                 # 23:30 and 00:15 IST
    assert M.day_profit(p, datetime(2026, 12, 24, 4)) is None                       # before 09:15 nothing of today has traded
    p.equity_history.append(("2026-12-24T03:45:00", 1030.0))
    assert M.day_profit(p, datetime(2026, 12, 24, 4))["now"] == 30 and M.day_profit(p, datetime(2026, 12, 24, 4))["base"] == 1000
    p.equity_history = [("2026-12-24T10:05:00", 1000.0), ("2026-12-25T05:30:00", 900.0)]
    assert M.day_profit(p, datetime(2026, 12, 25, 6)) is None                       # a holiday: Refresh stores a mark all the same


def test_money_put_in_is_no_profit(monkeypatch):
    """Through the book's own way of taking a changed capital."""
    from trading.config import Config
    p = book()
    p.sync_capital(Config())
    p.equity_history = [("2026-12-23T10:05:00", p.cash)]
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a: True)
    monkeypatch.setattr(M, "OPENS", time(0))
    now = datetime.utcnow()
    yesterday = (now - pd.Timedelta(days=2)).isoformat()
    p.equity_history = [(yesterday, p.cash), (now.replace(microsecond=1).isoformat(), p.cash + 500)]
    more = Config(); more.starting_capital += 1_000_000
    assert p.sync_capital(more) and p.decision_journal[-1]["action"] == "CAPITAL_ADJUST"
    p.equity_history.append((datetime.utcnow().isoformat(), p.equity_history[-1][1] + 200))
    got = M.day_profit(p)
    assert got["now"] == pytest.approx(700) and got["best"] == pytest.approx(700) and got["worst"] == pytest.approx(500)


def test_money_put_in_stays_out_when_the_journal_is_cut():
    """The journal holds 2 MB: two passes later the capital line was gone and Rs 10 lakh put
    in read as the day's profit. The book keeps its own short list."""
    p = book()
    p.equity_history = [("2026-12-23T05:00:00", 400.0)]
    p.add_flow_point(550.0, "2026-12-23T06:00:00")                                  # yesterday's: already in the mark compared with
    p.equity_history += [("2026-12-23T10:05:00", 1000.0), ("2026-12-24T04:00:00", 1010.0)]
    assert p.add_flow_point(500.0, "2026-12-24T05:00:00") and p.add_flow_point(-100.0, "2026-12-24T05:00:00")          # two in one tap
    p.equity_history.append(("2026-12-24T06:00:00", 1430.0))
    p.decision_journal.clear()
    got = M.day_profit(p, NOW)
    assert (got["now"], got["best"], got["worst"]) == (30, 30, 10)
    for n in range(80):
        p.add_flow_point(1.0, f"2026-12-24T07:{n % 60:02d}:{n // 60:02d}")
    assert len(p.cash_moves) == 50
    p.add_flow_point(float("nan"), "2026-12-24T08:00:00")
    assert len(p.cash_moves) == 50 and p.cash_moves[-1][0] != "2026-12-24T08:00:00"


def test_a_fill_corrected_on_its_own_day_counts_from_its_start():
    """Bought Rs 10 too dear at 10:00, read at 10:30, corrected at 11:00: no loss, not then
    and not later. An older trade's correction is in yesterday's mark as well."""
    from web.trade_audit import shift_baselines
    p = book()
    start = [("2026-12-23T10:05:00", 1000.0), ("2026-12-24T04:00:00", 1000.0), ("2026-12-24T05:00:00", 990.0)]
    p.equity_history = list(start)
    shift_baselines(p, 10.0, datetime(2026, 12, 24, 5, 30), booked_at=datetime(2026, 12, 24, 4, 30))
    p.equity_history.append(("2026-12-24T06:00:00", 1000.0))
    got = M.day_profit(p, NOW)
    assert (got["now"], got["best"], got["worst"]) == (0, 0, 0)
    p.cash_moves, p.equity_history = [], list(start)
    shift_baselines(p, 10.0, datetime(2026, 12, 24, 5, 30), booked_at=datetime(2026, 12, 20, 4, 30))
    p.equity_history.append(("2026-12-24T06:00:00", 1000.0))
    got = M.day_profit(p, NOW)
    assert (got["now"], got["worst"]) == (-10, -10)


def test_the_book_keeps_the_moves_and_an_old_book_opens(tmp_path):
    from trading.config import Config
    from trading.paper import Portfolio
    from web import state
    cfg = Config(state_dir=str(tmp_path))
    p = Portfolio.fresh(cfg)
    p.equity_history = [("2026-12-23T10:05:00", 1000.0)]
    p.add_flow_point(5.0, "2026-12-24T05:00:00", datetime(2026, 12, 24, 4))
    p.save()
    want = [["2026-12-24T05:00:00", 5.0, "2026-12-24 04:00:00"]]
    assert Portfolio.load_or_fresh(cfg).cash_moves == want
    import inspect
    assert '"cash_moves": getattr(self, "cash_moves", None) or []' in inspect.getsource(state) and 'p.cash_moves = list(doc.get("cash_moves") or [])' in inspect.getsource(state)
    old = json.loads((tmp_path / "portfolio.json").read_text())
    del old["cash_moves"]
    old["cash"] = 123.0
    (tmp_path / "portfolio.json").write_text(json.dumps(old))
    p = Portfolio.load_or_fresh(cfg)
    assert p.cash_moves == [] and p.cash == 123.0


def test_the_risk_dashboard_shows_it(owner, monkeypatch):  # noqa: F811
    from web import state
    p = state.portfolio()
    now = datetime.utcnow()
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a: True)
    monkeypatch.setattr(M, "OPENS", time(0))
    monkeypatch.setattr(p, "equity_history", [((now - pd.Timedelta(days=2)).isoformat(), 5e7), (now.isoformat(), 5e7 + 40_000)])
    html = owner.get("/risk").text
    assert "data-day-profit" in html and "₹40,000" in html
    monkeypatch.setattr(p, "equity_history", [])
    assert "data-day-profit" not in owner.get("/risk").text


# ---------------------------------------------------------------- U25: the funnel --
def with_passes(p):
    old = {"label": "Swing", "ts": "2026-12-23T04:00:00", "scanned": 1012, "floor": 60.0, "above_floor": 34, "picks": 20, "opened": 6, "skipped": [["liquidity_rupee_vol", 5], ["liquidity_rupee_volx", 1], ["sector_cap_12", 4], ["odd_new_reason", 1]]}
    p.rotation_report = {"active": None, "rotations": [{"passes": {"short": {"label": "Short", "ts": "2026-12-24T04:00:00", "error": "ValueError"}}}, {"passes": {"swing": old, "short": {"label": "Short", "scanned": 9}}}]}


def test_the_funnel_reads_each_segments_newest_pass():
    p = book()
    with_passes(p)
    rows = {x["label"]: x for x in M.funnel(p)}
    assert set(rows) == {"Swing", "Short"} and rows["Short"]["error"] == "ValueError"
    s = rows["Swing"]
    assert (s["scanned"], s["above"], s["picks"], s["opened"], s["floor"]) == (1012, 34, 20, 6, 60.0)
    assert s["left"] == [("turnover under the ₹5 Cr bar", 6), ("sector cap", 4), ("odd new reason", 1)]
    p.rotation_report["active"] = {"passes": {"swing": {"label": "Swing", "scanned": 5}}}
    assert {x["label"]: x["scanned"] for x in M.funnel(p)}["Swing"] == 5             # a running rotation's pass is the newest
    p.rotation_report = None
    assert M.funnel(p) == [] and W.latest_passes(p) == []


def res(ranked, picks=(), skipped=(), opened=()):
    return SimpleNamespace(ranked=[{"ticker": t, "score": s} for t, s in ranked], picks=list(picks), skipped=[{"ticker": t, "reason": r} for t, r in skipped], opened=list(opened))


def test_what_a_pass_did_not_say_is_counted_too():
    """Timing, a stock's own momentum, the breadth band and the panic brake name no stock."""
    ranked = [(f"S{n}.NS", 70.0) for n in range(10)] + [("LOW.NS", 50.0)]
    picks = [{"ticker": f"S{n}.NS"} for n in range(5)] + [{"ticker": "OCEAN.NS", "ocean": True}]
    rec = W.pass_record("swing", res(ranked, picks, [("S0.NS", "sector_cap_reached"), ("S9.NS", "volume_spike")]), [], 60.0, None)
    assert rec["quiet"] == 4 and rec["refused"] == 2                                # S5 to S8: the Ocean pick is no floor stock
    p = book()
    p.rotation_report = {"active": {"passes": {"swing": rec}}}
    assert M.funnel(p)[0]["left"][0] == ("did not pass timing, their own momentum or a market check", 4)
    band = [{"action": "BREADTH_BLOCKED", "category": "swing", "why": "x"}]
    p.rotation_report = {"active": {"passes": {"swing": W.pass_record("swing", res(ranked), band, 60.0, None)}}}
    assert M.funnel(p)[0]["left"] == [("held back by the breadth band, timing or their own momentum", 10)]
    p.rotation_report["active"]["passes"]["swing"]["blocks"][0]["category"] = "ocean"
    assert "breadth" not in M.funnel(p)[0]["left"][0][0]


def test_reasons_with_a_name_or_a_date_are_one_kind():
    skipped = [(f"S{n}.NS", f"correlated_T{n}.NS_1.00") for n in range(9)] + [("A.NS", "blackout_earnings_2026-12-25"), ("B.NS", "halt_pre_budget_2027-02-01")] + [(f"D{n}.NS", f"odd{n}") for n in range(12)]
    rec = W.pass_record("swing", res([], [], skipped), [], 60.0, None)
    assert rec["skipped"][0] == ["correlated", 9] and rec["refused"] == 23 and len(rec["skipped"]) == 8
    p = book()
    p.rotation_report = {"active": {"passes": {"swing": rec}}}
    row = M.funnel(p)[0]
    assert row["left"][0] == ("too correlated with a held name", 9) and row["more"] == 23 - sum(n for _, n in rec["skipped"]) > 0
    for code, words in (("market_after_hours", "market closed"), ("sector_exposure_cap", "sector capital cap"), ("costs_cash_short", "not enough cash with the charges"), ("below_min_value_150000", "under the smallest size of a trade"),
                        ("blackout", "results or another event of its own near"), ("halt_pre", "an event for the whole market near"), ("liquidity_rupee_vol", "turnover under the ₹5 Cr bar"), ("liquidity_stuck_at_circuit", "stuck at its price limit")):
        assert W.reason_words(code) == words


def test_a_look_only_pass_and_stocks_that_were_never_scored():
    rec = W.pass_record("intraday", res([("A.NS", 80.0)], [], [("A.NS", "market_pre_open")] + [(f"S{n}.NS", "intraday_data_missing") for n in range(30)]), [], 72.0, None)
    p = book()
    p.rotation_report = {"active": {"passes": {"intraday": rec}}}
    row = M.funnel(p)[0]
    assert row["picks"] == 1 and row["opened"] == 0 and row["left"] == [("market closed", 1)] and row["unscored"] == 30 and row["more"] == 0 and rec["quiet"] == 0
    assert W.stopped_by(rec) == "1 picks, none bought: the market was closed"


def test_a_damaged_pass_costs_the_card_only(owner, monkeypatch):  # noqa: F811
    from web import state
    p = state.portfolio()
    monkeypatch.setattr(p, "rotation_report", {"active": {"passes": {"swing": {"skipped": 5}}}})
    r = owner.get("/scan")
    assert r.status_code == 200 and "data-scan-funnel" not in r.text


def test_a_held_pick_keeps_its_own_movement_and_a_demerger_is_no_movement(owner, monkeypatch):  # noqa: F811
    from web import db, state, valuation_view
    rng = np.random.default_rng(4)
    r = rng.normal(0, .01, 300)
    nifty = pd.Series(100 * np.exp(np.cumsum(r)), index=pd.bdate_range(end="2026-12-23", periods=300))
    twice = 100 * np.exp(np.cumsum(2 * r))
    split = frame(np.where(np.arange(300) < 200, twice, twice * .35))               # a demerger 100 days ago
    p = book([], [held("A.NS", float(twice[-1]), 0, qty=100), held("D.NS", float(twice[-1] * .35), 0, qty=100)])
    p.last_scan_picks = [{"ticker": "A.NS", "score": 80.0}]
    docs = {t: {"_id": t, "candles": [[str(d.date()), *map(float, x)] for d, x in zip(f.index, f.to_numpy())]} for t, f in (("A.NS", frame(twice)), ("D.NS", split))}
    monkeypatch.setattr(db, "history_docs", lambda names, rows=0, strict=False: {n: docs[n] for n in names if n in docs})
    monkeypatch.setattr(valuation_view, "_index_field", lambda f: nifty if f == "nifty_close" else None)
    monkeypatch.setattr(state, "engine", lambda e=TradingEngine(state.cfg(), p): e)
    K._KEPT.clear()
    fall = K.view()["fall"]
    K._KEPT.clear()
    assert fall["unread"] == 0 and fall["beta"] == pytest.approx(2, abs=.05)
    c = K.joined(pd.Series([100.0, 110.0, 40.0, 44.0]))
    assert list(c) == pytest.approx([100 * 40 / 110, 40, 40, 44]) and list(K.joined(pd.Series([100.0, 125.0]))) == [100.0, 125.0]


def test_the_scan_page_shows_the_funnel(owner, monkeypatch):  # noqa: F811
    from web import state
    p = state.portfolio()
    monkeypatch.setattr(p, "rotation_report", None)
    assert "data-scan-funnel" not in owner.get("/scan").text
    monkeypatch.setattr(p, "rotation_report", {"active": {"passes": {"intraday": {"label": "Intraday", "scanned": 5, "skipped": [["intraday_data_missing", 1300], ["qty_zero", 2]], "refused": 1310}, "short": {"label": "Short", "scanned": 5}}}})
    html = owner.get("/scan").text
    assert "Left out: 2 size came out zero · 8 for other reasons. 1,300 more were not scored: no usable 5-minute prices." in html and "Nothing was left out by a check." in html
    with_passes(p)
    html = owner.get("/scan").text
    assert 'data-scan-funnel-row="Swing"' in html and "1,012" in html and "6 turnover under the ₹5 Cr bar · 4 sector cap" in html and "The pass failed: ValueError" in html


def test_no_buy_sale_or_size_reads_any_of_it():
    from pathlib import Path
    root = Path(M.__file__).parents[1]
    assert not [f.name for f in (root / "trading").glob("*.py") if "market_whatif" in f.read_text()] and "market_whatif" not in (root / "web" / "scheduler.py").read_text()
