"""Shipment set 2, part 3 (owner, 24 Dec 2026): grades, levels, ranks and formula checks, rows P7 P8 B3 B2 P4 A24 U7 U19."""
import re
from datetime import date

import numpy as np
import pandas as pd
import pytest

from trading import stock_profile as P
from web import stock_checks as K
from web import trade_report as R
from web.tests.test_risk_sheet_2026_12_24 import frame
from web.tests.test_trade_report_2026_12_24 import book, held, owner, rep, sold  # noqa: F401


def ohlc(rows, end="2026-12-23"):
    """Bars from (low, high, close) or (low, high, close, volume); the open is the close."""
    r = [(*x, 1000.0)[:4] for x in rows]
    return pd.DataFrame({"Open": [x[2] for x in r], "High": [x[1] for x in r], "Low": [x[0] for x in r], "Close": [x[2] for x in r], "Volume": [float(x[3]) for x in r]},
                        index=pd.bdate_range(end=end, periods=len(r))).astype(float)


def row(got, name, n=0):
    return [x for x in got["rows"] if x["name"] == name][n]


# ---------------------------------------------------------------- words and standing --
@pytest.mark.parametrize("v,word", [(100, "excellent"), (80, "excellent"), (79.9, "good"), (65, "good"), (45, "average"), (44, "weak"), (30, "weak"), (0, "poor"), (None, ""), ("x", ""), (float("nan"), "")])
def test_a_grade_is_one_word(v, word):
    assert P.grade(v) == word


def test_the_inputs_that_say_nothing_get_no_word():
    c = {"momentum": 91.0, "short_interest": 50.0, "earnings_growth": 50.0, "breakout_quality": 85.0, "catalyst": 42.0, "bad": None}
    every = {n: w for n, _, w in P.words(c, None)}
    assert every == {"momentum": "excellent", "short interest": "no reading", "earnings growth": "no reading", "breakout quality": "excellent", "news and FII flow": "weak"}
    from trading.scoring import weights_for
    w = weights_for("positional")
    assert not w.get("breakout_quality") and {n for n, _, _ in P.words(c, "positional")} == {n for n in every if w.get({"news and FII flow": "catalyst"}.get(n, n.replace(" ", "_")))}
    assert P.words({"momentum": 70.0, "quality": 30.0}, "nifty200_momentum") == [("momentum", 70.0, "good"), ("quality", 30.0, "weak")] and P.words(None, "swing") == []


def test_the_inputs_come_from_the_last_pass_or_the_buy():
    p = book([], [held("H.NS", 100, 0, mode="swing")])
    p.scan_matrix = {"mode": "swing", "rows": {"A.NS": {"score": 70.0, "c": {"volume_expansion": 82.0}}}}
    p.decision_journal = [{"ticker": "H.NS", "action": "BUY", "components": {"volume_expansion": 99.0}}, {"ticker": "H.NS", "action": "BUY", "components": {"volume_expansion": 20.0}}, {"ticker": "H.NS", "action": "HOLD"}, {"ticker": "GONE.NS", "action": "BUY", "components": {"volume_expansion": 20.0}}]
    assert K.parts(p, "A.NS") == {"words": [("volume expansion", 82.0, "excellent")], "when": "at the last scan"}
    assert K.parts(p, "H.NS") == {"words": [("volume expansion", 20.0, "poor")], "when": "when it was bought"}
    assert K.parts(p, "GONE.NS")["words"] == [] and K.parts(p, "X.NS")["words"] == []


def test_the_standing_counts_the_other_stocks_below():
    scores = list(range(1, 101))
    assert P.standing(100, scores) == {"beats": 100, "n": 100} and P.standing(1, scores)["beats"] == 0
    assert P.standing(50, [*scores, None, float("nan"), "x"])["beats"] == pytest.approx(100 * 49 / 99)
    assert P.standing(50, scores[:19]) is None and P.standing(None, scores) is None and P.standing(float("nan"), scores) is None


def test_the_scan_page_and_the_stock_page_give_the_same_standing():
    p = book()
    p.scan_matrix = {"mode": "swing", "ts": "t", "rows": {f"S{n}.NS": {"score": float(n)} for n in range(40)} | {"N.NS": {"score": None}, "D.NS": None}}
    every = K.beats(p)
    assert set(every) == {f"S{n}.NS" for n in range(40)}
    for t in ("S0.NS", "S17.NS", "S39.NS"):
        got = K.scan_standing(p, t)
        assert got["beats"] == pytest.approx(every[t]) and got["n"] == 40 and got["segment"] == "Swing" and got["score"] == float(t[1:-3])
    assert K.scan_standing(p, "N.NS") is None and K.scan_standing(p, "GONE.NS") is None
    p.scan_matrix = {"rows": {"A.NS": {"score": 5.0}}}
    assert K.beats(p) == {}


# ---------------------------------------------------------------- price levels --
def test_the_plain_levels():
    f = ohlc([(98, 103, 100)] * 5 + [(91, 110, 100)] * 4 + [(90, 111, 100), (97, 104, 100), (99, 105, 102)])            # ends on a Wednesday
    got = P.levels(f)
    assert got["last"] == 102 and got["day"] == "2026-12-23"
    assert (row(got, "Last day's high")["price"], row(got, "Last day's low")["price"]) == (105, 99)
    days = f.index.isocalendar()
    before = f[(days["week"] == days["week"].iloc[-1] - 1).to_numpy()]
    assert (row(got, "Last week's high")["price"], row(got, "Last week's low")["price"]) == (before["High"].max(), before["Low"].min())
    assert row(got, "12-day high")["price"] == 111 and row(got, "12-day low")["price"] == 90
    assert {x["price"] for x in got["rows"] if x["name"] == "Round number"} == {100, 105}
    assert [x["to"] or x["price"] for x in got["rows"]] == sorted((x["to"] or x["price"] for x in got["rows"]), reverse=True)
    assert row(got, "Last day's high")["away"] == pytest.approx(105 / 102 - 1)
    assert P.levels(None) is None and P.levels(f.head(1)) is None


def test_the_year_is_365_days_and_the_week_is_the_newest_finished_one():
    f = frame(np.r_[np.full(10, 500.0), np.linspace(80, 100, 262)])                                    # the 500 is over a year old
    got = {x["name"]: x["price"] for x in P.levels(f)["rows"]}
    assert got["52-week high"] < 110 and len(f[f.index > f.index[-1] - pd.Timedelta(days=365)]) < len(f)
    f = ohlc([(200, 210, 205)] * 5 + [(230, 250, 240)] * 4, end="2026-12-24")                          # bars to Thursday 24 December
    week = lambda today: {(x["price"], x["note"]) for x in P.levels(f, today)["rows"] if x["name"].startswith("Last week")}
    before = {(210, "14 Dec to 18 Dec"), (200, "14 Dec to 18 Dec")}
    assert week(date(2026, 12, 24)) == week(date(2026, 12, 25)) == week(None) == before
    assert week(date(2026, 12, 26)) == week(date(2026, 12, 28)) == {(250, "21 Dec to 24 Dec"), (230, "21 Dec to 24 Dec")}


@pytest.mark.parametrize("price,step", [(57, 2), (102, 5), (163, 10), (2269, 100), (130_695, 10_000), (0.9, 0.05)])
def test_round_numbers_stand_a_few_percent_apart(price, step):
    assert P._step(price) == pytest.approx(step)


def test_a_round_number_is_never_the_price_itself():
    got = P.levels(frame([99.0, 100.0]))
    assert {x["price"] for x in got["rows"] if x["name"] == "Round number"} == {95, 105}


def test_an_open_gap_is_what_later_prices_have_not_filled():
    up = [(98, 100, 99), (110, 114, 112), (106, 113, 111)]
    (a, b, day), = P.gaps(ohlc(up))
    assert (a, b) == (100, 106) and day == ohlc(up).index[1]                        # filled down to 106
    assert P.gaps(ohlc([*up, (99, 111, 105)])) == []                                # filled
    (a, b, _), = P.gaps(ohlc([(98, 100, 99), (88, 90, 89), (87, 93, 92)]))
    assert (a, b) == (93, 98)
    assert P.gaps(ohlc([(98, 100, 99), (88, 90, 89), (87, 99, 92)])) == []          # a fall filled later
    assert P.gaps(ohlc([(98, 100, 99)] + [(110, 114, 112)] * (P.GAP_DAYS + 1))) == []


def test_everything_is_read_from_the_last_split_on():
    old = [(780, 800, 790, 9000)] * 60
    f = ohlc([*old, *[(270, 290, 280, 100)] * 30, (300, 360, 310, 100), *[(250, 300, 260, 100)] * 9])
    got = P.levels(f)
    assert got["since"] == f.index[60].date() and {x["price"] for x in got["rows"] if "day high" in x["name"]} == {360}
    assert row(got, "40-day high")["price"] == 360 and not [x for x in got["rows"] if x["price"] > 400]
    assert "of 40 days' shares" in row(got, "Heavy trading")["note"]
    assert P.levels(ohlc(old))["since"] is None and P.one_basis(ohlc([*old, (270, 290, 280)]))[1] is not None
    assert len(P.one_basis(ohlc([*old, (270, 290, 280)]))[0]) == 1 and P.levels(ohlc([*old, (270, 290, 280)]))["rows"]
    assert len(P.one_basis(ohlc([*old, *[(270, 290, 280)] * 7, *[(50, 56, 54)] * 4]))[0]) == 4          # the last of two
    up = P.one_basis(ohlc([(10, 11, 10.5)] * 5 + [(100, 110, 105)] * 5))
    assert len(up[0]) == 5 and P.one_basis(ohlc([(98, 100, 99), (126, 130, 128)]))[1] is None           # 29% up is trading


def test_heavy_trading_is_where_the_shares_changed_hands():
    f = ohlc([(100, 101, 100.5, 100)] * 30 + [(120, 121, 120.5, 9000)] * 5 + [(110, 112, 111, 0)])
    z = P.zones(f)
    assert len(z) == P.ZONES and sum(x["share"] for x in z) == pytest.approx(1)
    best = max(z, key=lambda x: x["share"])
    assert best["low"] <= 121 and best["high"] >= 120 and best["share"] > .8
    top = row(P.levels(f), "Heavy trading")
    assert (top["price"], top["to"]) == (best["low"], best["high"]) and top["away"] > 0
    assert "of 36 days' shares" in top["note"]
    unknown = ohlc([(100, 101, 100.5, float("nan"))] + [(100, 101, 100.5, 5)] * 9)
    assert sum(x["share"] for x in P.zones(unknown)) == pytest.approx(1)            # a day without a share count is left out
    assert P.zones(ohlc([(100, 101, 100, 0)] * 5)) == [] and P.zones(ohlc([(100, 100, 100, 5)] * 5)) == []
    inside = P.levels(ohlc([(100, 110, 105.2, 1)] * 5 + [(104, 106, 105.2, 1000)] * 30))
    assert min(abs(x["away"]) for x in inside["rows"] if x["name"] == "Heavy trading") == 0        # the price is in it


# ---------------------------------------------------------------- the trend's shape --
def zigzag(*turns, last=None):
    """Closes going straight from turn to turn, ten days each."""
    c = np.concatenate([np.linspace(a, b, 10, endpoint=False) for a, b in zip(turns, turns[1:])] + [[turns[-1]]])
    return frame(c if last is None else np.append(c, last))


@pytest.mark.parametrize("turns,last,label,above,below,at", [
    ((90, 110, 100, 120, 108, 125), None, "uptrend", None, 107, []), ((90, 110, 100, 120, 108, 112), 100, "turning", None, None, [107]),
    ((130, 110, 120, 100, 112, 95), None, "downtrend", 113, None, []), ((130, 110, 120, 100, 112, 108), 125, "turning", None, None, [113]),
    ((100, 120, 100, 118, 101, 110), None, "range", 121, 99, []), ((100, 120, 100, 118, 101, 110), 130, "turning", None, None, [99, 121])])
def test_the_shape_and_the_price_that_proves_it_wrong(turns, last, label, above, below, at):
    got = P.shape(zigzag(*turns, last=last))
    assert (got["label"], got["above"], got["below"], got["at"]) == (label, above, below, at) and got["why"]


def test_no_shape_from_too_few_turns_or_across_a_split():
    assert P.shape(frame(np.linspace(80, 100, 60))) is None and P.shape(frame([100.0] * 10)) is None and P.shape(None) is None
    assert P.shape(zigzag(100, 120, 100)) is None                                   # one top is no trend
    f = zigzag(90, 110, 100, 120, 108, 125)
    assert P.shape(f.iloc[:19]) is None
    f.iloc[30:] = f.iloc[30:] / 2
    assert P.shape(f) is None                                                       # two turns only since the split
    longer = pd.concat([zigzag(400, 500, 400), zigzag(90, 110, 100, 120, 108, 125)])
    longer.index = pd.bdate_range(end="2026-12-23", periods=len(longer))
    assert P.shape(longer)["label"] == "uptrend"


# ---------------------------------------------------------------- company figures --
def firm(sales, profit, equity, debt=0.0, prev=None, end="2026-03-31"):
    return {"annualTotalRevenue": {end: sales, **({"2025-03-31": prev} if prev else {})}, "annualNetIncome": {end: profit}, "annualStockholdersEquity": {end: equity}, "annualTotalDebt": {end: debt}}


def test_the_figures_known_on_a_day():
    f = firm(110.0, 11.0, 55.0, 60.0, prev=100.0)
    y = P.known_on(f, "2026-12-24")
    assert (y["year"], y["growth"], y["margin"], y["roe"], y["debt"]) == ("2026-03-31", pytest.approx(.1), .1, .2, pytest.approx(60 / 55))
    assert P.known_on(f, "2026-05-14") is None and P.known_on(f, "2026-05-15") is not None               # 45 days after the year's end
    assert P.known_on(f, "2027-12-24") is None                                                         # too old to rank
    assert P.known_on(firm(110.0, 11.0, -5.0), "2026-12-24")["roe"] is None and P.known_on(firm(0.0, 1.0, 5.0), "2026-12-24") is None and P.known_on({}, "2026-12-24") is None
    assert P.known_on(firm(110.0, 11.0, 55.0), "2026-12-24")["growth"] is None


def test_a_profit_beside_an_operating_loss_is_not_ranked():
    f = firm(110.0, 80.0, 100.0, 20.0, prev=100.0)
    y = P.known_on({**f, "annualOperatingIncome": {"2026-03-31": -30.0}}, "2026-12-24")
    assert (y["once"], y["margin"], y["roe"]) == (True, None, None) and y["growth"] == pytest.approx(.1) and P.weak(y, .1, False) is None
    y = P.known_on({**firm(110.0, -5.0, 100.0), "annualOperatingIncome": {"2026-03-31": -30.0}}, "2026-12-24")
    assert y["once"] is False and y["roe"] == -.05                                  # a plain loss is a loss


def test_the_rank_within_the_industry():
    every = {f"C{n}": firm(100.0 + n, 10.0, 50.0, prev=100.0) for n in range(6)} | {"ALONE": firm(100.0, 1.0, 5.0, prev=90.0), "LOSS": firm(100.0, -5.0, 50.0, prev=100.0)}
    ind = {f"C{n}": "IT" for n in range(6)} | {"LOSS": "IT", "ALONE": "Realty"}
    t = P.figures(every, "2026-12-24")
    got = {x["name"]: (x["rank"], x["n"]) for x in P.among_peers("C5", t, ind)["rows"]}
    assert got["Sales growth"] == (1, 7) and got["Profit margin"] == (6, 7) and got["Return on equity"] == (1, 7)      # equal ones share a rank
    assert {x["rank"] for x in P.among_peers("LOSS", t, ind)["rows"] if x["name"] != "Sales growth"} == {7}
    lenders = P.among_peers("C5", t, {s: "Financial Services" for s in every})
    assert [x["name"] for x in lenders["rows"]] == ["Return on equity"]
    assert P.among_peers("ALONE", t, ind)["rows"] == [] and P.among_peers("X", t, ind) is None and P.among_peers("C1", t, {}) is None


def test_weak_is_a_low_return_or_much_debt():
    y = lambda roe, debt: {"roe": roe, "debt": debt}
    assert P.weak(y(.05, 0), .1, False) and P.weak(y(.2, 1.5), .1, False) and not P.weak(y(.2, .5), .1, False)
    assert P.weak(y(.2, 1.5), .1, True) is False and P.weak(y(None, 0), .1, False) is None and P.weak(None, .1, False) is None
    gone = P.known_on(firm(100.0, 5.0, -20.0, 300.0), "2026-12-24")                 # no equity left: the clearest case
    assert P.weak(gone, .1, False) is True and P.weak(gone, .1, True) is None
    assert P.weak(y(.2, None), .1, False) is False


def test_momentum_trades_are_split_by_what_was_known_when_bought():
    every = {f"G{n}": firm(100.0, 20.0, 50.0) for n in range(12)} | {f"W{n}": firm(100.0, 1.0, 50.0) for n in range(12)} | {f"X{n}": firm(100.0, 20.0, 50.0) for n in range(24)}
    p = book([sold(f"G{n}.NS", 100, 110, 0, 5, mode="nifty200_momentum") for n in range(12)] + [sold(f"W{n}.NS", 100, 95, 0, 5, mode="nifty200_momentum") for n in range(12)]
             + [sold("NONE.NS", 100, 95, 0, 5, mode="nifty200_momentum"), sold("W1.NS", 100, 50, 1, 5, mode="swing")])
    got = rep(p, {}, companies=lambda: (every, {}))["company"]
    assert (got["weak"]["n"], got["rest"]["n"], got["unknown"]) == (12, 12, 1) and got["weak"]["win"] == 0 and got["rest"]["win"] == 100
    assert got["weak"]["each"] == pytest.approx(-5.5) and got["low"] == pytest.approx(40)
    p.trades = p.trades[:14]
    assert rep(p, {}, companies=lambda: (every, {}))["company"]["weak"] == {"n": 2, "win": None, "each": None}
    assert rep(p, {}, companies=lambda: ({}, {}))["company"] is None and rep(p, {})["company"] is None
    traded = lambda s, day="2026-10-01": {"ticker": f"{s}.NS", "day": day, "net": 10.0, "spent": 100.0}
    ladder = {f"L{n}": firm(100.0, float(n), 100.0) for n in range(1, 10)} | {"DEBT": firm(100.0, 9.0, 100.0, 150.0), "NEW": firm(100.0, 9.0, 100.0, end="2026-09-30")}
    got = R.by_company([traded("DEBT"), traded("L3"), traded("L4"), traded("NEW")], ladder, {}, "2026-12-24")
    assert got["low"] == pytest.approx(100 * np.percentile([.01, .02, .03, .04, .05, .06, .07, .08, .09, .09, .09], 100 / 3)) and 4 < got["low"] < 5
    assert (got["weak"]["n"], got["rest"]["n"], got["unknown"]) == (3, 0, 1)        # much debt; two low returns; one not yet published that day
    assert R.by_company([traded("DEBT")], ladder, {"DEBT": "Financial Services"}, "2026-12-24")["rest"]["n"] == 1        # a lender lives on debt
    early = book([sold("G0.NS", 100, 110, 0, 5, mode="nifty200_momentum")])
    late = {"G0": firm(100.0, 20.0, 50.0, end="2026-09-30")}                                               # published after the buy of 1 October
    assert rep(early, {}, companies=lambda: (every | late, {}))["company"]["unknown"] == 1


# ---------------------------------------------------------------- the Graham number --
@pytest.mark.parametrize("ticker,price,value", [("TCS.NS", 1000.0, 952.39), ("ITC.NS", 280.0, 146.66)])
def test_the_graham_number_is_the_one_in_mars_den(ticker, price, value, monkeypatch):
    from trading import corporate_actions as CA
    monkeypatch.setattr(CA, "share_actions_between", lambda *a: [])
    got = K.graham(ticker, price)
    assert got["value"] == pytest.approx(value, abs=.01) and got["year"] == "2026-03-31" and got["times"] == pytest.approx(price / value, abs=.001) and got["unsure"] is False
    asked = []
    monkeypatch.setattr(CA, "share_actions_between", lambda *a: asked.append(a) or None)
    assert K.graham(ticker, price)["unsure"] is True and asked[0][:2] == (ticker, "2026-03-31")         # it cannot know: said
    monkeypatch.setattr(CA, "share_actions_between", lambda *a: [{"ex_date": "2026-06-05"}, {"ex_date": "2026-09-01"}])
    assert "01 Sep 2026" in K.graham(ticker, price)["why"]
    monkeypatch.setattr(CA, "share_actions_between", lambda *a: [])
    assert "30 Apr 2026" in K.graham(ticker, price, date(2026, 4, 30))["why"] and "value" in K.graham(ticker, price, date(2026, 3, 30))


@pytest.mark.parametrize("ticker,price,said", [("NOSUCHNAME", 100.0, "no company figures"), ("OIL", 430.0, "are missing"), ("GRASIM", 3100.0, "are missing"), ("ETERNAL", 280.0, "not certain that the stored figures are in rupees"),
                                               ("INDIGO", 5000.0, "made a loss"), ("IDEA", 14.0, "debts are larger")])
def test_no_graham_number_says_why(ticker, price, said):
    got = K.graham(f"{ticker}.NS", price)
    assert said in got["why"] and "value" not in got


def test_a_lender_has_no_graham_number():
    assert "bank, lender or insurer" in K.graham("HDFCBANK.NS", 800.0, industry="Financial Services")["why"]


def test_a_lenders_return_uses_the_net_worth_it_filed(monkeypatch):
    table, industry = K.company_table("2026-12-24")
    assert industry["HDFCBANK"] == "Financial Services" and table["HDFCBANK"]["roe"] == pytest.approx(.1212, abs=.0005)       # 8.6% on Yahoo's figure
    raw = P.figures(R.companies()[0], "2026-12-24")
    assert raw["HDFCBANK"]["roe"] == pytest.approx(.0863, abs=.0005) and table["ICICIBANK"]["roe"] == raw["ICICIBANK"]["roe"] and table["TCS"] == raw["TCS"]


def test_growth_in_dollars_is_not_shown(monkeypatch):
    from web import candle_chart
    K.in_dollars.cache_clear()
    price = {"INFY.NS": 1500.0, "WIPRO.NS": 250.0, "DRREDDY.NS": 1200.0}
    monkeypatch.setattr(candle_chart, "load_ohlcv", lambda t, tail=0: frame([price[t], price[t]]) if t in price else None)
    assert K.in_dollars("2026-12-24") == {"INFY"}
    table, _ = K.company_table("2026-12-24")
    assert table["INFY"]["growth"] is None and table["INFY"]["margin"] and table["WIPRO"]["growth"] is not None
    K.in_dollars.cache_clear()


# ---------------------------------------------------------------- the tested formulas --
def test_every_formula_carries_its_own_record_and_none_passed():
    rec = K.records()
    assert len(K.FORMULAS) == 18 and all({"before", "after", "verdict"} <= set(rec[r]) for r, _ in K.FORMULAS)
    assert not any(rec[r]["verdict"] == "pass" for r, _ in K.FORMULAS)              # the page says so
    assert (rec["E01"]["before"], rec["E01"]["after"]) == (.1472, .0055) and rec["X08"]["verdict"] == "pass"


def test_the_answers_are_the_tested_programs_last_day():
    from research.formula_batch_2026_12_24.formula_tests import Stock
    rng = np.random.default_rng(5)
    f = frame(100 * np.exp(np.cumsum(rng.normal(.0006, .015, 2400))), vol=5e5)
    for end in range(2360, 2400, 5):                                                # each day's answer, not the day's before
        s, got = Stock(f.head(end)), K.formulas(f.head(end).tail(K.BARS))
        assert [x["today"] for x in got] == [bool(s.pullback(end - 1) if r == "E14" else s.t[r][-1]) for r, _ in K.FORMULAS], end
    s, got = Stock(f), K.formulas(f.tail(K.BARS))                                   # the whole history against the days the page reads
    want = [s.pullback(len(s.c) - 1) if r == "E14" else s.t[r][-1] for r, _ in K.FORMULAS]
    assert [x["today"] for x in got] == [bool(v) for v in want] and {True, False} <= {x["today"] for x in got}
    short = {x["name"]: x["today"] for x in K.formulas(f.tail(120))}
    assert short["Weekly and monthly trend both up (Supertrend 20, 2)"] is None and short["Share price ₹50 or more"] is True
    now = lambda n, name: next(x["today"] for x in K.formulas(f.tail(n)) if x["name"].startswith(name))
    assert now(749, "Weekly and monthly") is None and now(750, "Weekly and monthly") is not None and now(619, "100-day") is None and now(620, "100-day") is not None


def test_the_formulas_start_after_a_split():
    rng = np.random.default_rng(8)
    c = 100 * np.exp(np.cumsum(rng.normal(.0008, .012, 1200)))
    c[:900] *= 5
    got = {x["name"]: x["today"] for x in K.formulas(frame(c, vol=5e5))}
    assert got == {x["name"]: x["today"] for x in K.formulas(frame(c, vol=5e5).tail(300))} and got["Yearly volatility 60% or less"] is True


# ---------------------------------------------------------------- the pages --
def store(monkeypatch, f, p):
    from web import candle_chart, option_card, state
    monkeypatch.setattr(option_card, "view", lambda symbol, day, closes=None: {"why": "nothing under this name"})
    monkeypatch.setattr(candle_chart, "load_ohlcv", lambda ticker, tail=0: f)
    monkeypatch.setattr(state, "portfolio", lambda: p)


def test_the_section_shows_every_part(owner, monkeypatch):  # noqa: F811
    p = book()
    p.scan_matrix = {"mode": "swing", "ts": "t", "rows": {f"S{n}.NS": {"score": float(n)} for n in range(40)} | {"TCS.NS": {"score": 90.0}}}
    p.scan_matrix["rows"]["TCS.NS"]["c"] = {"volume_expansion": 91.0, "catalyst": 50.0}
    c = np.concatenate([np.linspace(a, b, 18, endpoint=False) for a, b in ((2000, 2400), (2400, 2200), (2200, 2600), (2600, 2400), (2400, 2800), (2800, 2700))])
    store(monkeypatch, frame(np.concatenate([np.linspace(1500, 2000, 540), c]), vol=1e6), p)
    r = owner.get("/chart/TCS.NS/checks")
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text))
    assert r.status_code == 200 and "data-checks-failed" not in r.text
    for said in ("Score 90.0 (Swing): higher than 100% of the 41 stocks", "Its inputs at the last scan: volume expansion: excellent (91)", "news and FII flow: no reading (50)", "₹952.39 . The price is", "Information Technology", "Last close", "None passed its test",
                 "Share price ₹50 or more yes", "Uptrend", "would prove it wrong", "could not check whether the shares were split", "buy formulas on 23 Dec 2026", "of 120 days"):
        assert said in text, said
    assert r.text.count("<tr class=\"border-y border-ink\">") == 1                  # the price's own line, once
    assert 'data-checks-from="/chart/TCS.NS/checks"' in owner.get("/chart/TCS.NS").text


def test_a_bank_and_a_weekend_and_a_rank_that_is_not_the_first(owner, monkeypatch):  # noqa: F811
    from freezegun import freeze_time
    p = book()
    p.scan_matrix = {"mode": "swing", "ts": "t", "rows": {f"S{n}.NS": {"score": float(n)} for n in range(40)} | {"HDFCBANK.NS": {"score": 38.5}}}
    store(monkeypatch, frame(np.linspace(80, 100, 300)), p)
    html = owner.get("/chart/HDFCBANK.NS/checks").text
    assert "nothing about a bank, lender or insurer" in html and "higher than 97%" in html                                  # 97.5: rounded down
    with freeze_time("2026-12-26 06:00:00"):                                        # Saturday: the week to Wednesday 23 December is over
        notes = {x["note"] for x in K.view("TCS.NS")["levels"]["rows"] if x["name"].startswith("Last week")}
    assert notes == {"21 Dec to 23 Dec"}


def test_a_band_the_price_is_in_stands_above_it(owner, monkeypatch):  # noqa: F811
    store(monkeypatch, ohlc([(100, 110, 105.2, 1)] * 5 + [(104, 106, 105.2, 1000)] * 30), book())
    html = owner.get("/chart/TCS.NS/checks").text
    assert html.index(">here<") < html.index(">Last close<") and html.count(">Last close<") == 1


def test_the_range_is_said_in_one_sentence(owner, monkeypatch):  # noqa: F811
    store(monkeypatch, zigzag(100000, 120000, 100000, 118000, 101000, 110000), book())
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", owner.get("/chart/TCS.NS/checks").text))
    assert "A close above ₹1,20,001.00 or under ₹99,999.00 would prove it wrong." in text
    store(monkeypatch, zigzag(100, 120, 100, 118, 101, 110, last=130), book())
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", owner.get("/chart/TCS.NS/checks").text))
    assert "it left its range of ₹99.00 to ₹121.00." in text and "would prove" not in text


def test_a_stock_after_a_demerger_says_from_when_it_is_read(owner, monkeypatch):  # noqa: F811
    f = frame(np.r_[np.linspace(700, 780, 300), np.linspace(270, 300, 60)], vol=1e6)
    f.iloc[-5:, 3] = [299, 298, 297, 296, np.nan]                                   # the last day has no close: the day before it counts
    store(monkeypatch, f, book())
    r = owner.get("/chart/TCS.NS/checks")
    assert r.status_code == 200 and f"Read from {f.index[300]:%d %b %Y} on" in r.text and f"on {f.index[-2]:%d %b %Y}</h3>" in r.text and "data-checks-no-graham" in r.text and "780" not in r.text
    f["Close"] = np.nan
    r = owner.get("/chart/TCS.NS/checks")
    assert r.status_code == 200 and "data-checks-no-days" in r.text


def test_a_part_that_fails_is_named_and_the_rest_stays(owner, monkeypatch):  # noqa: F811
    store(monkeypatch, frame(np.linspace(80, 100, 300)), book())
    monkeypatch.setattr(K, "graham", lambda *a: 1 / 0)
    html = owner.get("/chart/TCS.NS/checks").text
    assert "just now: graham." in html and "data-checks-levels" in html and "data-checks-formulas" in html and "data-checks-no-standing" in html


def test_a_stock_without_prices_or_off_the_list_says_so(owner, monkeypatch):  # noqa: F811
    store(monkeypatch, None, book())
    html = owner.get("/chart/TCS.NS/checks").text
    assert "data-checks-no-days" in html and "data-checks-levels" not in html and "data-checks-formulas" not in html
    assert "data-checks-unknown" in owner.get("/chart/NOSUCHNAME/checks").text


def test_the_section_needs_a_login():
    from fastapi.testclient import TestClient

    from web.main import app
    assert TestClient(app).get("/chart/TCS.NS/checks", follow_redirects=False).headers["location"] == "/login"


def test_the_scan_page_and_the_pick_details_show_them(owner, monkeypatch):  # noqa: F811
    from web import state
    from web.templating import templates
    p = state.portfolio()
    monkeypatch.setattr(p, "scan_matrix", {"mode": "swing", "rows": {f"S{n}.NS": {"score": float(n)} for n in range(40)}})
    monkeypatch.setattr(p, "last_scan_picks", [{"ticker": "S30.NS", "score": 30.0, "last_close": 100.0}, {"ticker": "NEW.NS", "score": 77.0, "last_close": 100.0}])
    html = owner.get("/scan").text
    assert html.count("data-beats") == 1 and "above 76%" in html                                # 76.9: rounded down, so nobody beats 100%
    said = templates.env.get_template("_pick_detail.html").render(p={"ticker": "A.NS", "score": 70, "components": {"momentum": 82, "earnings_growth": 20}})
    short = templates.env.get_template("_pick_detail.html").render(p={"ticker": "A.NS", "score": 70, "mode": "short", "components": {"volume_expansion": 82, "short_interest": 60}})
    grades = lambda text: re.sub(r"<[^>]+>", "", re.search(r"data-grades>(.*?)</p>", text, re.S)[1])
    assert "volume expansion excellent" in grades(short) and "short interest" not in grades(short)                          # no weight in Short
    monkeypatch.setattr(p, "scan_matrix", {"mode": "short", "rows": {}})
    monkeypatch.setattr(p, "last_scan_picks", [{"ticker": "S30.NS", "score": 80.0, "last_close": 100.0, "components": {"volume_expansion": 82, "short_interest": 60}}])
    page = grades(owner.get("/").text)
    assert "volume expansion excellent" in page and "short interest" not in page
    assert "data-grades" in said and re.search(r"momentum <b[^>]*>excellent</b>", said) and re.search(r"earnings growth <b[^>]*>poor</b>", said)


def test_the_report_card_shows_the_weak_companies(owner, monkeypatch):  # noqa: F811
    from web import state
    every = {f"G{n}": firm(100.0, 20.0, 50.0) for n in range(12)}
    p = book([sold(f"G{n}.NS", 100, 110, 0, 5, mode="nifty200_momentum") for n in range(12)])
    monkeypatch.setattr(state, "portfolio", lambda: p)
    monkeypatch.setattr(R, "load_prices", lambda *a: {})
    monkeypatch.setattr(R, "unbought_picks", lambda _p: [])
    monkeypatch.setattr(R, "companies", lambda: (every, {}))
    R._KEPT.clear()
    html = owner.get("/trades/report").text
    assert "data-report-companies" in html and "Momentum buys in weak companies" in html
    monkeypatch.setattr(R, "companies", lambda: 1 / 0)
    R._KEPT.clear()
    html = owner.get("/trades/report").text
    assert "data-report-companies-failed" in html and "data-report-patterns" in html            # the cards stay
    R._KEPT.clear()


def test_the_company_figures_are_never_seen_half_loaded(monkeypatch):
    from trading import data_refresh, register_v4
    seen = []

    def stored():
        seen.append(register_v4._fund_cache.get("TCS"))
        return [{"symbol": "TCS", "field": "annualNetIncome", "as_of": "2027-03-31", "value": 1.0}]
    monkeypatch.setattr(register_v4, "_fund_cache", {})
    monkeypatch.setattr(data_refresh, "stored_fundamentals_rows", stored)
    got = register_v4.load_fundamentals("TCS")
    assert seen == [None] and got["annualNetIncome"]["2027-03-31"] == 1.0 and register_v4.all_fundamentals()["TCS"] == got and register_v4.load_fundamentals("X") == {}


def test_no_buy_sale_or_size_reads_any_of_it():
    from pathlib import Path
    root = Path(P.__file__).parent
    for f in [*root.rglob("*.py"), root.parent / "web" / "scheduler.py"]:
        if "tests" not in f.parts and f.name != "stock_profile.py":
            text = f.read_text()
            assert "stock_profile" not in text and "stock_checks" not in text and "formula_batch" not in text, f
