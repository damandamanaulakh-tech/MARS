"""Shipment set 2, part 1 (owner, 24 Dec 2026): the trade report card, rows B1 P1 P2 P3 P6 A2 A3 A6 A17 U16."""
import csv
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from trading import reports, virtual
from trading.config import Config
from trading.paper import ClosedTrade, PaperPosition, Portfolio, net_return_pct
from web import trade_report as R

DAYS = [d.date().isoformat() for d in pd.bdate_range("2026-10-01", periods=70)]


def bars(closes, wide=0.01, days=DAYS):
    c = np.asarray(closes, dtype=float)
    return (list(days[:len(c)]), c * (1 + wide), c * (1 - wide), c)


def at(day, hour=4):
    return datetime.fromisoformat(day) + timedelta(hours=hour)                     # stored in UTC


def sold(ticker, buy, sell, i, j, mode="swing", qty=10, costs=5.0, reason="STOP_LOSS", tid=None, stop=0.95, target=1.1, **kw):
    gross = qty * (sell - buy)
    ev = {"trade_id": tid or f"{ticker}{i}{j}", "entry": {"fill": {"price": buy, "stop": buy * stop, "target": buy * target}}}
    return ClosedTrade(ticker=ticker, qty=qty, entry_date=at(DAYS[i]), exit_date=at(DAYS[j], 8), entry_price=buy, exit_price=sell, gross_pnl=gross, costs=costs,
                       net_pnl=gross - costs, reason=reason, sector="IT", entry_score=70.0, reasoning="", mode=mode, trade_evidence=ev, **kw)


def held(ticker, buy, i, mode="swing", qty=10, tid=None):
    return PaperPosition(ticker=ticker, qty=qty, entry_price=buy, entry_date=at(DAYS[i]), sector="IT", stop_price=buy * .95, target_price=buy * 1.1, peak_price=buy,
                         entry_score=70.0, reasoning="", mode=mode, trade_evidence={"trade_id": tid or f"held{ticker}"})


def book(trades=(), positions=()):
    p = Portfolio.fresh(Config())
    p.trades, p.positions = list(trades), {x.ticker: x for x in positions}
    return p


def of(report, key):
    return next(c for c in report["cards"] if c["key"] == key)


def rep(p, prices, **kw):
    return R.report(p, prices_of=lambda names, since: {n: prices[n] for n in names if n in prices}, **kw)


# ---------------------------------------------------------------- one buy, one trade --
def test_partial_sales_of_one_buy_are_one_trade_and_the_money_still_adds_up():
    p = book([sold("A.NS", 100, 110, 0, 5, tid="x", qty=4), sold("A.NS", 100, 90, 0, 9, tid="x", qty=6), sold("B.NS", 50, 60, 1, 4)])
    c = of(rep(p, {}), "swing")
    assert (c["buys"], c["done"], c["held"]) == (2, 2, 0)
    assert c["net"] == pytest.approx(sum(t.net_pnl for t in p.trades)) and c["costs"] == 15.0
    assert c["win"] == 50.0                                        # +40-5 and -60-5 of one buy are one loss


def test_a_part_sold_while_the_rest_is_held_counts_its_money_but_is_no_finished_trade():
    p = book([sold("A.NS", 100, 110, 0, 5, tid="x", qty=4)], [held("A.NS", 100, 0, qty=6, tid="x")])
    c = of(rep(p, {"A.NS": bars([100, 101, 102, 103, 104, 110, 120])}), "swing")
    assert (c["buys"], c["done"], c["held"]) == (1, 0, 1) and "win" not in c and c["net"] == 35.0
    assert c["open_net"] == pytest.approx(6 * 20)


@pytest.mark.parametrize("t,group", [
    (sold("A.NS", 100, 110, 0, 5, reason="OWNER_SELL"), "own"), (sold("A.NS", 100, 110, 0, 5, reason="DRAWDOWN_LADDER"), "own"),
    (sold("A.NS", 100, 110, 0, 5, tags=["buy_desk"]), "own"), (sold("A.NS", 100, 110, 0, 5, mode="intraday", reason="SQUARE_OFF"), "intraday"),
    (sold("A.NS", 100, 110, 0, 5, tags=["ocean"]), "ocean"), (sold("A.NS", 100, 110, 0, 5, mode=""), "unknown")])
def test_your_own_and_book_wide_sales_never_count_as_a_segments_work(t, group):
    assert [c["key"] for c in rep(book([t]), {})["cards"]] == [group]


def test_a_damaged_record_is_counted_and_costs_nothing_else():
    good, bad, worse = sold("A.NS", 100, 110, 0, 5), sold("B.NS", 100, 110, 0, 5), sold("C.NS", 100, 110, 0, 5)
    bad.net_pnl, worse.entry_price = float("nan"), 0.0
    r = rep(book([good, bad, worse]), {})
    assert r["bad"] == 2 and of(r, "swing")["buys"] == 1


# ---------------------------------------------------------------- day by day --
def test_the_days_of_a_closed_trade_add_up_to_its_profit_after_charges():
    p = book([sold("A.NS", 100, 104, 0, 3)])
    b, _ = R.buys(p)
    s = R.series(b, {"A.NS": bars([101, 90, 95, 104])}, DAYS[:5])
    assert list(s["pnl"]) == pytest.approx([10, -110, 50, 85, 0]) and s["pnl"].sum() == pytest.approx(p.trades[0].net_pnl)
    assert list(s["used"]) == [1000, 1000, 1000, 0, 0]


def test_an_open_loss_counts_in_the_worst_fall_before_it_is_sold():
    p = book([sold("A.NS", 100, 104, 0, 3)])
    c = of(rep(p, {"A.NS": bars([101, 90, 95, 104])}), "swing")
    assert c["worst"] == pytest.approx(-110) and c["net"] > 0


def test_prices_on_another_share_basis_are_not_read():
    """A 1:2 split between the buy and today: the stored days read half the price paid."""
    p = book([sold("A.NS", 100, 104, 0, 3)], [held("B.NS", 100, 0)])
    r = rep(p, {"A.NS": bars([50, 45, 47, 52]), "B.NS": bars([50, 45, 47, 52])})
    c = of(r, "swing")
    assert c["unmarked"] == 2 and c["open_net"] == 0 and c["worst"] == 0 and c["net"] == 35.0 and c["path"] == []


def test_falls_reads_the_depth_the_longest_stay_and_the_present_one():
    f = R.falls(np.array([10, -4, -4, 9, -1, 0, 1, -2.0]))
    assert f == {"worst": pytest.approx(-8), "longest": 2, "now": 1}
    assert R.falls(np.array([-5.0, 1])) == {"worst": -5.0, "longest": 2, "now": 2}      # a loss from the first day is a fall
    assert R.falls(np.array([])) == {"worst": 0.0, "longest": 0, "now": 0}


def test_the_ratios_need_forty_days_and_do_not_depend_on_the_size_of_the_money():
    x = np.array([3.0, -1, 2, -2, 1] * 8)
    assert R.ratios(x[:39]) == (None, None)
    a, b = R.ratios(x)
    assert a == pytest.approx(x.mean() / x.std(ddof=1) * 252 ** .5) and b == pytest.approx(x.mean() / ((np.minimum(x, 0) ** 2).mean() ** .5) * 252 ** .5)
    assert R.ratios(x * 1000) == (pytest.approx(a), pytest.approx(b)) and R.ratios(np.zeros(50)) == (None, None)


# ---------------------------------------------------------------- bad luck, streaks --
def test_bad_luck_is_the_same_every_time_and_between_the_best_and_the_worst_order():
    nets = [100, -50] * 20
    a, b = R.bad_luck(nets), R.bad_luck(nets)
    assert a == b and a["n"] == 40 and a["real"] == -50
    assert -1000 <= a["one_in_20"] < a["middle"] <= -50
    assert R.bad_luck(nets[:9]) is None


def test_bad_luck_does_not_depend_on_how_many_orders_are_drawn_at_once(monkeypatch):
    nets = list(np.random.default_rng(3).normal(5, 60, 800))
    a = R.bad_luck(nets)
    assert a["one_in_20"] < a["middle"] < 0 and R.SHUFFLES == 10_000


def test_streaks_go_by_the_day_of_the_sale():
    rows, _ = R.buys(book([sold(f"S{n}.NS", 100, 110 if win else 90, 0, day) for n, (day, win) in enumerate([(9, True), (1, False), (2, False), (3, True), (4, False), (5, False), (6, False)])]))
    assert R.streaks(rows) == {"longest": 3, "after_two": 3, "won_after_two": 2}


# ---------------------------------------------------------------- while held, after --
def ten(sell, closes, i=0, j=3, **kw):
    return book([sold(f"S{n}.NS", 100, sell, i, j, **kw) for n in range(10)]), {f"S{n}.NS": bars(closes) for n in range(10)}


def test_best_and_worst_leave_out_the_buying_day_and_the_sale_days_own_range():
    p, prices = ten(97, [100, 104, 99, 97])
    for d, h, low, c in prices.values():
        h[0], low[0], h[3], low[3] = 150, 100 * .985, 200, 1
    seen = of(rep(p, prices), "swing")["seen"]
    assert seen["n"] == 10 and seen["best"] == pytest.approx(5.04) and seen["worst"] == pytest.approx(-3.0) and seen["got"] == pytest.approx(-3)
    assert seen["losers_up"] == 100 and seen["kept"] is None


def test_what_a_winner_kept_of_its_best_gain():
    p, prices = ten(105, [100, 109, 108, 105])
    assert of(rep(p, prices), "swing")["seen"]["kept"] == pytest.approx(100 * 5 / (109 * 1.01 - 100))


def test_the_path_counts_from_the_buy_and_goes_on_after_the_sale_and_for_holdings():
    p, prices = ten(101, [100, 101, 102, 103, 104, 105, 106])
    p.positions["H.NS"] = held("H.NS", 100, 0); prices["H.NS"] = bars([100, 112])
    path = {x["h"]: x for x in of(rep(p, prices), "swing")["path"]}
    assert path[1]["n"] == 11 and path[1]["mean"] == pytest.approx(2.0) and path[1]["middle"] == pytest.approx(1.0)
    assert path[5]["n"] == 10 and path[5]["mean"] == pytest.approx(5.0) and 10 not in path       # sold on day 3, followed on


def test_the_chart_holds_the_stop_the_target_and_every_point():
    p, prices = ten(101, np.linspace(100, 130, 65))
    g = of(rep(p, prices), "swing")["drawing"]
    assert g["stop"][1] == pytest.approx(-5) and g["target"][1] == pytest.approx(10) and len(g["dots"]) == len(R.HORIZONS)
    assert R.TOP <= g["dots"][-1]["y"] < g["target"][0] < g["zero"] < g["stop"][0] <= R.BASE and g["dots"][-1]["x"] == g["right"]


def test_after_the_sale_is_measured_from_the_price_you_got():
    p, prices = ten(103, [100, 101, 102, 103] + [103 * 1.1] * 5 + [103 * .8] * 6)
    after = {x["h"]: x for x in of(rep(p, prices), "swing")["after"]}
    assert after[5]["mean"] == pytest.approx(10) and after[5]["up"] == 100 and after[10]["mean"] == pytest.approx(-20) and 20 not in after


def test_intraday_picks_nobody_bought_are_followed_from_that_days_close():
    p = book([sold("A.NS", 100, 104, 0, 3)])
    prices = {f"P{n}.NS": bars([100, 100, 100, 100, 100, 100, 120]) for n in range(10)}
    r = rep(p, prices, picks=[(DAYS[1], f"P{n}.NS") for n in range(10)] + [("2026-01-01", "P0.NS"), (DAYS[1], "NONE.NS")])
    assert r["n_picks"] == 12 and r["picks"] == [{"h": 5, "n": 10, "mean": pytest.approx(20), "up": 100.0}]


def test_patterns_split_every_plan_trade_once():
    p = book([sold("A.NS", 100, 110, 0, 5), sold("B.NS", 100, 90, 1, 5, qty=30_000), sold("C.NS", 100, 90, 1, 5, reason="OWNER_SELL")])
    r = rep(p, {})
    assert r["n_plan"] == 2 and all(sum(x["n"] for x in t["rows"]) == 2 for t in r["patterns"])
    assert [x["label"] for x in r["patterns"][0]["rows"]] == ["Thursday", "Friday"] and [x["label"] for x in r["patterns"][1]["rows"]] == ["09:15 to 11:00"]
    assert [x["label"] for x in r["patterns"][2]["rows"]] == ["under ₹2 lakh", "₹15 lakh and more"]


# ---------------------------------------------------------------- the picks on record --
def test_unbought_picks_come_from_the_stored_passes_and_the_journals_daily_line(monkeypatch):
    import json
    import zlib
    from web import db
    body = {"params": ["score"], "rows": {"X.NS": [80], "Y.NS": [70], "Z.NS": [75]}, "out": {"X.NS": "intraday_entries_off", "Y.NS": "below_floor", "Z.NS": "opened"}}
    doc = {"day": "2026-12-20", "z": zlib.compress(json.dumps(body).encode())}
    monkeypatch.setattr(db, "load_scan_readings", lambda segment, since: iter([doc]) if segment == "intraday" else iter([]))
    p = book()
    p.decision_journal = [{"action": "INTRADAY_ENTRIES_OFF", "ts": "2026-12-02T03:55:00", "picks": ["J.NS"]}, {"action": "BUY", "ts": "2026-12-02", "picks": ["NO.NS"]}]
    assert R.unbought_picks(p) == [("2026-12-02", "J.NS"), ("2026-12-20", "X.NS")]


# ---------------------------------------------------------------- the store --
def test_prices_are_read_a_few_dozen_stocks_at_a_time_and_a_refused_read_is_said(monkeypatch):
    from web import db, state
    asked = []

    def docs(names, rows=0, strict=False):
        asked.append((len(names), rows))
        return {n: {"_id": n, "candles": [["2026-10-01", 1, 2, 1, 1.5, 9], ["2026-10-02", 1, float("nan"), 1, 1.5, 9]]} for n in names}
    monkeypatch.setattr(db, "history_docs", docs)
    got = R.load_prices([f"S{n}.NS" for n in range(130)], "2026-10-01")
    assert [n for n, _ in asked] == [60, 60, 10] and len(got) == 130 and got["S0.NS"][0] == ["2026-10-01"] and asked[0][1] >= 60
    monkeypatch.setattr(db, "history_docs", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    monkeypatch.setattr(state, "portfolio", lambda: book([sold("A.NS", 100, 110, 0, 5)]))
    monkeypatch.setattr(R, "unbought_picks", lambda p: [])
    R._KEPT.clear()
    assert R.view() == {"error": "RuntimeError", "cards": []} and not R._KEPT


def test_the_report_is_kept_until_a_trade_is_added(monkeypatch):
    from web import state
    p, n = book([sold("A.NS", 100, 110, 0, 5)]), []
    monkeypatch.setattr(state, "portfolio", lambda: p)
    monkeypatch.setattr(R, "unbought_picks", lambda _p: n.append(1) or [])
    monkeypatch.setattr(R, "load_prices", lambda *a: {})
    R._KEPT.clear()
    first = R.view()
    assert R.view() is first and len(n) == 1
    p.trades.append(sold("B.NS", 100, 110, 0, 6))
    assert R.view()["cards"][0]["buys"] == 2 and len(n) == 2
    R._KEPT.clear()


# ---------------------------------------------------------------- A17 / B1 --
def test_net_percent_is_after_charges_and_the_file_names_the_segment(tmp_path, monkeypatch):
    t, old = sold("A.NS", 100, 100.2, 0, 5, costs=30.0), sold("B.NS", 100, 110, 0, 5, mode="")
    assert net_return_pct(t) == pytest.approx(-2.8)
    p = book([t, old])
    monkeypatch.setattr(reports, "_ensure_dir", lambda _p: str(tmp_path))
    rows = list(csv.DictReader(open(reports.write_trades_csv(p))))
    assert (rows[0]["net_pct"], rows[0]["price_change_pct"], rows[0]["segment"]) == ("-2.80", "0.20", "swing") and rows[1]["segment"] == ""
    assert list(rows[0])[-2:] == ["price_change_pct", "segment"]                   # older readers find every old column in its place


def test_a_finished_skipped_pick_keeps_its_result_when_the_stock_is_skipped_again():
    shadow = {}
    virtual.record_virtual(shadow, "A.NS", 100, 70, "IT", "cash", .1, -.05, "2026-12-01")
    virtual.mark_virtual(shadow, {"A.NS": 94}, "2026-12-02")
    virtual.record_virtual(shadow, "A.NS", 90, 71, "IT", "cash", .1, -.05, "2026-12-03")
    said = virtual.mark_virtual(shadow, {"A.NS": 91}, "2026-12-04")
    assert (said["stop_hits"], said["open"], said["count"]) == (1, 1, 2) and shadow["A.NS"]["entry_px"] == 90


# ---------------------------------------------------------------- the page --
@pytest.fixture()
def owner():
    from fastapi.testclient import TestClient

    from web import auth
    from web.main import app
    c = TestClient(app)
    assert c.post("/login", data={"email": "owner@sourceborn.in", "password": auth._SEEDED_PWD}, follow_redirects=False).status_code in (302, 303)
    return c


def test_the_page_shows_every_part_and_the_closed_trades_page_links_to_it(owner, monkeypatch):
    from web import state
    p, prices = ten(101, np.linspace(100, 130, 65), i=0, j=6)
    p.trades += [sold("OWN.NS", 100, 90, 0, 5, reason="OWNER_SELL")]
    monkeypatch.setattr(state, "portfolio", lambda: p)
    monkeypatch.setattr(R, "load_prices", lambda names, since: prices)
    monkeypatch.setattr(R, "unbought_picks", lambda _p: [(DAYS[1], n) for n in prices])
    R._KEPT.clear()
    html = owner.get("/trades/report").text
    for mark in ("data-report-cards", 'data-card="swing"', 'data-card="own"', "data-report-paths", 'data-path="swing"', "data-report-after", "Intraday picks nobody bought (10)", "data-report-patterns"):
        assert mark in html, mark
    assert "data-report-error" not in html and "data-report-no-prices" in html
    page = owner.get("/trades").text
    assert 'href="/trades/report"' in page and "price +1.00%" in page
    R._KEPT.clear()


def test_an_empty_book_and_a_fault_each_say_so(owner, monkeypatch):
    from web import state
    monkeypatch.setattr(state, "portfolio", lambda: book())
    monkeypatch.setattr(R, "unbought_picks", lambda _p: [])
    R._KEPT.clear()
    assert "data-report-empty" in owner.get("/trades/report").text
    monkeypatch.setattr(R, "report", lambda *a, **k: 1 / 0)
    R._KEPT.clear()
    r = owner.get("/trades/report")
    assert r.status_code == 200 and "data-report-error" in r.text


def test_only_the_owner_sees_it():
    from fastapi.testclient import TestClient

    from web.main import app, viewer_may_pass
    assert TestClient(app).get("/trades/report", follow_redirects=False).headers["location"] == "/login" and not viewer_may_pass("/trades/report", "GET")
