"""Shipment set 2, part 1 (owner, 24 Dec 2026): the trade report card, rows B1 P1 P2 P3 P6 A2 A3 A6 A17 U16."""
import csv
import threading
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from trading import fees, reports, virtual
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
    assert c["win"] is None and sorted(b["net"] > 0 for b in R.buys(p)[0]) == [False, True]          # +40-5 and -60-5 of one buy are one loss


def test_a_part_sold_while_the_rest_is_held_counts_its_money_but_is_no_finished_trade():
    p = book([sold("A.NS", 100, 110, 0, 5, tid="x", qty=4)], [held("A.NS", 100, 0, qty=6, tid="x")])
    c = of(rep(p, {"A.NS": bars([100, 101, 102, 103, 104, 110, 120])}), "swing")
    assert (c["buys"], c["done"], c["held"]) == (1, 0, 1) and "win" not in c and c["net"] == 35.0
    paid = sum(o["remaining_fee"] for o in fees.basis_for(p.positions["A.NS"])["orders"])
    assert paid > 0 and c["open_net"] == pytest.approx(6 * 20 - paid, abs=0.01)                   # its buying charges are off, as on a sale


def test_one_buy_keeps_its_parts_together_whatever_their_records_say():
    """Review: a half sold before trades had records and the rest later read as two trades."""
    early, late = sold("A.NS", 100, 110, 0, 5, qty=50), sold("A.NS", 100, 80, 0, 9, qty=50, tid="later")
    early.trade_evidence = {}
    rows, _ = R.buys(book([early, late]))
    assert len(rows) == 1 and rows[0]["net"] == 490 - 1010 + 10 and rows[0]["risk"] == pytest.approx(.05)
    early.trade_evidence = {"trade_id": "x", "entry": {"id": "no fill in it"}}
    assert R.buys(book([early, late]))[0][0]["risk"] == pytest.approx(.05)
    rows, _ = R.buys(book([early], [held("A.NS", 100, 0, qty=50)]), older=lambda ids: 1 / 0)          # its record is in the book: nothing is asked
    assert len(rows) == 1 and rows[0]["open"] and rows[0]["spent"] == 10_000


def test_a_split_between_two_sales_moves_no_figure():
    """Half sold at 110, a 1:5 split, the rest (250 at 22): +10% before charges, on Rs 10,000."""
    p = book([sold("A.NS", 100, 110, 0, 2, qty=50, costs=0), sold("A.NS", 20, 22, 0, 4, qty=250, costs=0)] + [sold(f"S{n}.NS", 100, 110, 0, 2, costs=0) for n in range(9)])
    prices = {"A.NS": bars([20, 21, 22, 21, 22]), **{f"S{n}.NS": bars([100, 105, 110]) for n in range(9)}}
    b = next(b for b in R.buys(p)[0] if b["ticker"] == "A.NS")
    assert b["spent"] == 10_000 and b["net"] == 1000 and b["entry"] == 20
    c = of(rep(p, prices), "swing")
    assert c["each_pct"] == pytest.approx(10) and c["r"] == pytest.approx(2) and c["seen"]["n"] == 10 and c["seen"]["got"] == pytest.approx(10)
    s = R.series([b], prices, DAYS[:5])
    assert list(s["used"]) == [10_000, 10_000, 5000, 5000, 0] and s["unmarked"] == 1 and s["pnl"].sum() == pytest.approx(1000)


def test_shares_added_later_are_counted_at_what_they_cost():
    pos = held("A.NS", 110, 0, qty=100)                                             # 50 left of 100 at 100, 50 more at 120
    p = book([sold("A.NS", 100, 105, 0, 1, qty=50)], [pos])
    c = of(rep(p, {"A.NS": bars([105, 112, 115], wide=.1)}), "swing")
    assert c["open_net"] == pytest.approx(500 - R._charged(pos), abs=.01) and c["costs_pct"] == pytest.approx(100 * 5 / 5000)
    s = R.series(R.buys(p)[0], {"A.NS": bars([105, 112, 115], wide=.1)}, DAYS[:3])
    assert s["pnl"][0] == pytest.approx(50 * 5 - 100 * 5 - R._charged(pos)) and s["unmarked"] == 0
    s = R.series(R.buys(p)[0], {"A.NS": bars([100, 105, 115])}, DAYS[:3])
    assert s["unmarked"] == 1 and s["pnl"][1] == pytest.approx(245)                 # the sold half fits that day's price, the averaged one does not


def test_the_first_stop_of_a_trade_whose_record_left_the_book_is_read_back():
    """Review: 164 of 200 trades fell out of 'Per rupee risked' as the book moved their records away."""
    trades = [sold(f"S{n}.NS", 100, 90, 0, 5, tid=f"id{n}", costs=0) for n in range(12)]
    for t in trades[:11]:
        t.trade_evidence = {"schema": 1, "trade_id": t.trade_evidence["trade_id"], "archived": True}
    asked = []
    older = lambda ids: asked.append(ids) or {i: {"fill": {"price": 100, "stop": 95, "target": 110}} for i in ids if i != "id3"}
    c = of(rep(book(trades), {}, older=older), "swing")
    assert (c["r_n"], c["r"]) == (11, pytest.approx(-2)) and asked == [sorted(f"id{n}" for n in range(11))]
    assert of(rep(book(trades), {}), "swing")["r"] is None                          # nothing to read them with
    whole = book([sold("A.NS", 100, 90, 0, 5)])
    assert rep(whole, {}, older=lambda ids: 1 / 0)["cards"]                         # nothing is asked when nothing left
    # the first part's record away, the second's whole
    a, b = sold("A.NS", 100, 110, 0, 3, qty=5), sold("A.NS", 100, 90, 0, 5, qty=5)
    a.trade_evidence = {"trade_id": "x", "archived": True}
    assert R.buys(book([a, b]), older=lambda ids: 1 / 0)[0][0]["risk"] == pytest.approx(.05)


def test_an_idle_segment_keeps_its_return():
    """Review: -10% became -60% in sixty days without one new trade."""
    trades = [sold("A.NS", 100, 99, n, n + 1, qty=1000, costs=0) for n in range(10)]
    for days in (12, 60):
        c = of(rep(book(trades), {"A.NS": bars([100, 99] * 5 + [99] * (days - 10))}), "swing")
        assert c["days"] == days and c["on_money"] == pytest.approx(-10) and c["money"] == 100_000


def test_a_figure_from_a_handful_of_trades_is_not_shown():
    few, prices = ten(105, [100, 109, 108, 105])
    del few.trades[9]
    c = of(rep(few, prices), "swing")
    assert c["win"] is c["avg_win"] is None and c["each_pct"] > 0
    few.trades.append(sold("L.NS", 100, 97, 0, 3)); prices["L.NS"] = bars([100, 108, 99, 97])
    c = of(rep(few, prices), "swing")
    assert c["win"] == 90 and c["avg_win"] is c["avg_loss"] is None and c["seen"]["n"] == 10 and c["seen"]["kept"] is c["seen"]["losers_up"] is None


@pytest.mark.parametrize("t,group", [
    (sold("A.NS", 100, 110, 0, 5, tags=["manual_import"]), "own"),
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
    assert c["unmarked"] == 2 and -30 < c["open_net"] < 0 and c["worst"] == c["open_net"] and c["net"] == 35.0 and c["path"] == []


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
    monkeypatch.setattr(R, "CELLS", 800 * 700)
    b = R.bad_luck(nets)
    assert a["orders"] == b["orders"] == 10_000 and a["one_in_20"] < a["middle"] < 0
    assert b["one_in_20"] == pytest.approx(a["one_in_20"], rel=.03) and b["middle"] == pytest.approx(a["middle"], rel=.03)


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


def test_the_path_starts_at_the_price_paid_not_at_that_days_close():
    p = book([sold(f"S{n}.NS", 99, 103, 0, 3) for n in range(10)])
    path = of(rep(p, {f"S{n}.NS": bars([100, 101, 102, 103]) for n in range(10)}), "swing")["path"]
    assert path[0]["mean"] == pytest.approx(100 * (101 / 99 - 1))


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
    limited = []
    monkeypatch.setattr(db, "bounded", lambda label: limited.append(label) or __import__("contextlib").nullcontext())
    assert R.unbought_picks(p) == [("2026-12-02", "J.NS"), ("2026-12-20", "X.NS")] and limited == ["scan readings"]
    monkeypatch.setattr(db, "buy_records", lambda ids: {"asked": ids})
    assert R.older_buys(["a"]) == {"asked": ["a"]} and limited[1:] == ["buy records"]                # a hanging database gives up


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
    monkeypatch.setattr(R.time, "monotonic", lambda real=R.time.monotonic: real() + R.KEEP_S + 1)
    R.view()
    assert len(n) == 3                                                              # and half an hour at most
    monkeypatch.setattr(R, "WAIT_S", 0.01)
    said = []
    with R._LOCK:
        t = threading.Thread(target=lambda: said.append(R.view()), daemon=True)
        t.start(); t.join(5)
    assert said and "another visit" in said[0]["error"]
    assert "error" not in R.view()
    R._KEPT.clear()


def test_the_report_reads_the_moved_records(monkeypatch):
    from web import state
    t = sold("A.NS", 100, 110, 0, 5, tid="gone")
    t.trade_evidence = {"trade_id": "gone", "archived": True}
    asked = []
    monkeypatch.setattr(state, "portfolio", lambda: book([t]))
    monkeypatch.setattr(R, "unbought_picks", lambda _p: [])
    monkeypatch.setattr(R, "load_prices", lambda *a: {})
    monkeypatch.setattr(R, "older_buys", lambda ids: asked.append(ids) or {})
    R._KEPT.clear()
    assert R.view()["cards"] and asked == [["gone"]]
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


def test_every_sale_line_of_the_journal_file_says_the_same_thing(tmp_path, monkeypatch):
    """A line written before this change held the price change under net_pct."""
    p = book()
    line = {"action": "SELL", "ticker": "A.NS", "qty": 10, "entry_price": 100.0, "exit_price": 100.2, "net_pnl": -28.0}
    p.decision_journal = [{**line, "net_pct": 0.2}, {**line, "net_pct": -2.8, "price_change_pct": 0.2}, {**line, "action": "SELL_PARTIAL"}, {**line, "entry_price": None, "net_pct": 5}, {"action": "HOLD", "net_pct": 7}]
    monkeypatch.setattr(reports, "_ensure_dir", lambda _p: str(tmp_path))
    rows = list(csv.DictReader(open(reports.write_journal_csv(p))))
    assert [(r["net_pct"], r["price_change_pct"]) for r in rows] == [("-2.8", "0.2")] * 3 + [("5", ""), ("7", "")] and list(rows[0])[-1] == "price_change_pct"


def test_the_sale_line_and_the_list_of_losing_intraday_trades_are_after_charges(tmp_path, monkeypatch):
    from trading.tests.test_multi_formula_gate import _engine
    from web import exit_rule_check
    e = _engine(tmp_path, monkeypatch, gate=False)
    e.scan()
    pos = e.portfolio.positions["UPP.NS"]
    e._close("UPP.NS", pos.entry_price * 0.99, "OWNER_SELL", datetime.utcnow())
    t, line = e.portfolio.trades[-1], next(x for x in reversed(e.portfolio.decision_journal) if x["action"] == "SELL")
    assert line["net_pct"] == pytest.approx(net_return_pct(t), abs=.01) and line["price_change_pct"] == pytest.approx(100 * (t.exit_price / t.entry_price - 1), abs=.01) and line["net_pct"] < line["price_change_pct"]
    x = sold("I.NS", 100, 99, 0, 1, mode="intraday", costs=30.0)
    assert exit_rule_check.losing_intraday([x])["rows"][0]["net_pct"] == pytest.approx(-4.0)


def test_a_skipped_pick_still_followed_is_never_dropped_to_keep_a_finished_one(tmp_path, monkeypatch):
    """Review: 587 followed picks were dropped in 120 days, mostly the ones on their way to a target."""
    from trading.tests.test_multi_formula_gate import _engine
    e = _engine(tmp_path, monkeypatch, gate=False)
    shape = {"entry_px": 100.0, "last_px": 100.0, "target_px": 120.0, "stop_px": 95.0, "pnl_pct": 0.0, "score": 70}
    e.portfolio.virtual_book = {"OLD.NS": {**shape, "ticker": "OLD.NS", "status": "open", "first_seen": "2026-01-01"},
                                **{f"D{n}.NS": {**shape, "ticker": f"D{n}.NS", "status": "stop", "first_seen": f"2026-06-{n % 28 + 1:02d}T{n // 28:02d}"} for n in range(305)}}
    e.scan()
    left = e.portfolio.virtual_book
    assert len(left) == 300 and "OLD.NS" in left and "D0.NS" not in left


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
    assert 'href="/trades/report"' in page and "price +1.00%" in page and "+0.50%<span" in page       # after charges, the price change under it
    assert "Intraday buying is off since 1 December; its picks" not in html and "The picks refused while" in html
    monkeypatch.setattr(state.cfg(), "intraday_entries_enabled", False)
    assert "Intraday buying is off since 1 December; its picks" in owner.get("/trades/report").text and "real ₹" in html


def test_the_scan_page_lists_followed_and_finished_skipped_picks_with_their_day(owner, monkeypatch):
    from web import state
    p = state.portfolio()
    shape = {"entry_px": 100.0, "last_px": 110.0, "score": 70, "skip_reason": "cash"}
    book_ = {f"D{n}.NS": {**shape, "ticker": f"D{n}.NS", "status": "target", "pnl_pct": 20.0, "first_seen": "2026-12-01T04", "exit_at": f"2026-12-{n % 20 + 1:02d}"} for n in range(60)}
    monkeypatch.setattr(p, "virtual_book", {**book_, "O.NS": {**shape, "ticker": "O.NS", "status": "open", "pnl_pct": -3.0, "first_seen": "2026-12-09T04:00:00"}})
    page = owner.get("/scan").text
    table = page[page.index("Skipped on"):]
    assert "O.NS" in table and "2026-12-09<" in table and table.count(">target<") == 15 and "D19.NS" in table and "D0.NS" not in table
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
