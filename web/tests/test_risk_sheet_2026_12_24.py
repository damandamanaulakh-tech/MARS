"""Shipment set 2, part 2 (owner, 24 Dec 2026): the risk of each holding and pick, rows U1 U13 U24 Z3 F8 U30 B4 A10."""
from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from trading import fees
from web import risk_sheet as K
from web import trade_report as R
from web import why_no_buy as W
from web.tests.test_trade_report_2026_12_24 import DAYS, bars, book, held, of, owner, rep, sold  # noqa: F401

TODAY = date(2026, 12, 24)


def frame(closes, opens=None, vol=1000.0, end="2026-12-23"):
    c = np.asarray(closes, dtype=float)
    o = c if opens is None else np.asarray(opens, dtype=float)
    return pd.DataFrame({"Open": o, "High": np.maximum(o, c) + 1, "Low": np.minimum(o, c) - 1, "Close": c, "Volume": float(vol)}, index=pd.bdate_range(end=end, periods=len(c)))


# ---------------------------------------------------------------- one stock's stored days --
def test_the_worst_morning_is_the_deepest_open_under_the_close_before_it():
    f = frame([100, 100, 100, 100], opens=[100, 97, 101, 92])
    r = K.reading(f)
    assert r["gap"] == pytest.approx(-0.08) and r["gap_day"] == "2026-12-23" and r["close"] == 100 and r["usual"] is None


def test_a_split_is_no_gap_and_a_stock_that_never_gapped_down_has_none():
    r = K.reading(frame([100, 50, 50, 50], opens=[100, 50, 49, 50]))
    assert r["gap"] == pytest.approx(-0.02) and r["jumps"] == 1
    assert "gap" not in K.reading(frame([100, 101, 102], opens=[100, 100, 101])) and K.reading(None) == {}


def test_a_usual_days_trading_is_the_middle_of_twenty_days():
    f = frame([100.0] * 25)
    f.iloc[-1, 4] = 9e9
    assert K.reading(f)["usual"] == 100_000
    f.iloc[-3, 4] = float("nan")
    assert K.reading(f)["usual"] is None


# ---------------------------------------------------------------- the arithmetic --
def test_rupees_at_the_stop_reward_and_the_win_rate_it_needs():
    x = K.line("A.NS", 100.0, 1000, 95.0, 120.0, {"atr": 2.5, "gap": -0.08, "gap_day": "d", "usual": 2_000_000, "day": "d"}, 0.004, 5_000_000)
    assert x["rupees"] == pytest.approx(5000) and x["book"] == pytest.approx(0.001) and x["atrs"] == pytest.approx(2)
    assert x["r"] == pytest.approx(4) and x["needs"] == pytest.approx((0.05 + 0.004) / 0.25) and x["times"] == pytest.approx(50)
    p = x["needs"]
    assert p * (0.20 - 0.004) == pytest.approx((1 - p) * (0.05 + 0.004))                    # that share of winners comes out even
    assert x["gap_rupees"] == pytest.approx(8000) and x["gap_past_stop"] and x["of_day"] == pytest.approx(0.05)


def test_a_holding_under_its_stop_a_missing_target_and_no_prices_never_make_up_a_figure():
    under = K.line("A.NS", 90.0, 10, 95.0, 120.0, {}, None, 1e6)
    assert under["under"] and under["risk"] is None and under["rupees"] is None and under["needs"] is None and under["of_day"] is None
    past = K.line("A.NS", 130.0, 10, 95.0, 120.0, {}, None, 1e6)
    assert past["reward"] is None and past["needs"] is None and past["rupees"] == pytest.approx(350)
    assert not K.line("A.NS", 100.0, 10, 95.0, 120.0, {"gap": -0.04}, None, 1e6)["gap_past_stop"]


def test_charges_count_both_sides_for_a_pick_one_for_a_holding_and_none_for_a_fund():
    one, two = (K.charges(100.0, 1500, "swing", "TCS.NS", TODAY, 5, both=b) for b in (False, True))
    sell = fees.charge(1500, 100.0, "SELL", "delivery", TODAY, "TCS.NS", dp=True)["total"]
    buy = fees.charge(1500, 100.0, "BUY", "delivery", TODAY, "TCS.NS")["total"]
    assert one == pytest.approx(sell / 150_000 + 0.0005) and two == pytest.approx((sell + buy) / 150_000 + 0.001)
    assert K.charges(100.0, 1500, "swing", "LIQUIDBEES.NS", TODAY, 5, both=True) is None


# ---------------------------------------------------------------- the two tables --
def test_holdings_stand_by_rupees_at_risk_and_a_new_one_uses_its_buy_price():
    a, b = held("A.NS", 100, 0, qty=10), held("B.NS", 100, 0, qty=100)
    new = held("N.NS", 100, 0, qty=1); new.entry_date = datetime(2026, 12, 24, 4)
    p = book([], [a, b, new])
    reads = {"A.NS": K.reading(frame([110, 120])), "B.NS": K.reading(frame([99, 98])), "N.NS": K.reading(frame([50, 50]))}
    rows = {x["ticker"]: x for x in K.holdings(p, reads, 1e6, 5, TODAY)}
    assert list(rows) == ["B.NS", "A.NS", "N.NS"] and rows["A.NS"]["rupees"] == pytest.approx(250) and rows["A.NS"]["locked"] == pytest.approx(-50)
    assert rows["N.NS"]["price"] == 100 and rows["N.NS"]["at_buy"] and rows["A.NS"]["segment"] == "Swing"


def test_picks_get_the_size_stop_and_target_a_buy_would_get(monkeypatch):
    from trading import sizing
    from trading import targets as T
    p = book([], [held("H.NS", 100, 0)])
    p.scan_matrix = {"mode": "swing"}
    p.last_scan_picks = [{"ticker": "A.NS", "score": 80.0}, {"ticker": "H.NS", "score": 90.0}, {"ticker": "GONE.NS", "score": 70.0}]
    f = frame(np.linspace(80, 100, 60)); cfg = p.cfg; cfg.mode = "swing"; cfg.apply_mode_preset()
    monkeypatch.setattr(sizing, "position_notional_for", lambda c, e, score=None, close=None: (200_000.0, {}))
    rows, label, note = K.picks(p, {"A.NS": K.reading(f), "H.NS": K.reading(f), "frames": {"A.NS": f, "H.NS": f}}, cfg, 5e7, TODAY)
    assert [x["ticker"] for x in rows] == ["A.NS"] and label == "Swing" and note == "" and rows[0]["qty"] == 2000
    stop, _ = T.stop_pct_for("swing", 100.0, f, float(cfg.stop_loss_pct), enabled=True)
    aim, _ = T.target_pct_for("swing", 100.0, f, float(cfg.take_profit_pct))
    assert rows[0]["risk"] == pytest.approx(-stop) and rows[0]["reward"] == pytest.approx(aim)
    p.scan_matrix = {"mode": "intraday"}
    assert K.picks(p, {"frames": {}}, cfg, 5e7, TODAY)[0] == [] and K.picks(p, {"frames": {}}, cfg, 5e7, TODAY)[2]


# ---------------------------------------------------------------- how good the fills were --
def with_signal(t, day, interval="1d"):
    t.trade_evidence["entry"]["bar"] = {"interval": interval, "last_bar": day + " 00:00:00"}
    return t


def test_the_gap_to_the_price_the_score_read_and_to_the_middle_of_the_day():
    trades = [with_signal(sold(f"S{n}.NS", 101, 103, 1, 3), DAYS[0]) for n in range(10)] + [with_signal(sold("I.NS", 101, 103, 1, 3, mode="intraday"), DAYS[0], "5m")]
    prices = {t.ticker: bars([100, 101, 102, 103]) for t in trades}
    f = rep(book(trades), prices)["fills"]
    assert [(x["label"], x["n"]) for x in f["signal"]] == [("0.5% to 2% above", 10)] and f["signal"][0]["gap"] == pytest.approx(1.0)
    assert f["signal"][0]["win"] == 100 and f["signal"][0]["each"] == pytest.approx(100 * 15 / 1010)
    assert f["buy"] == {"n": 11, "mean": pytest.approx(0)} and f["sell"]["n"] == 11


@pytest.mark.parametrize("paid,label", [(100.0, "at or under the signal price"), (99.0, "at or under the signal price"), (100.4, "up to 0.5% above"), (102.0, "0.5% to 2% above"), (102.5, "more than 2% above")])
def test_every_gap_has_one_place(paid, label):
    t = with_signal(sold("A.NS", paid, 103, 1, 3), DAYS[0])
    got = rep(book([t]), {"A.NS": bars([100, 101, 102, 103], wide=0.02)})["fills"]["signal"]
    assert [(x["label"], x["n"], x["win"]) for x in got] == [(label, 1, None)]


# ---------------------------------------------------------------- A10: refused as too small --
def test_a_pass_keeps_the_names_it_refused_as_too_small():
    from types import SimpleNamespace as N
    res = N(ranked=[], picks=[1, 2, 3], opened=[], skipped=[{"ticker": "A.NS", "reason": "below_min_value_150000", "score": 71.0}, {"ticker": "B.NS", "reason": "already_held"}])
    assert W.pass_record("swing", res, [], 60.0, None)["small"] == [{"ticker": "A.NS", "score": 71.0}]


def test_the_risk_page_card_reads_each_segments_latest_pass():
    p = book()
    old = {"label": "Swing", "ts": "2026-12-23T04:00:00", "skipped": [["below_min_value_150000", 4]], "picks": 9}
    p.rotation_report = {"active": None, "rotations": [
        {"passes": {"short": {"label": "Short", "ts": "2026-12-24T04:00:00", "skipped": [["below_min_value_150000", 3]], "small": [{"ticker": "A.NS"}], "picks": 5}}}, {"passes": {"swing": old, "short": {"label": "Short", "picks": 1}}}]}
    rows = {x["label"]: x for x in W.too_small(p, 150_000)["rows"]}
    assert (rows["Short"]["n"], rows["Swing"]["n"], len(rows)) == (3, 4, 2) and rows["Short"]["names"] == [{"ticker": "A.NS"}] and rows["Swing"]["names"] == []
    p.rotation_report = None
    assert W.too_small(p, 150_000)["rows"] == []


# ---------------------------------------------------------------- the pages --
def test_the_pages_show_it_and_link_to_it(owner, monkeypatch):  # noqa: F811
    from web import db, state
    p = book([], [held("A.NS", 100, 0, qty=100), held("NONE.NS", 100, 0)])
    p.scan_matrix, p.last_scan_picks = {"mode": "swing", "rows": {}}, [{"ticker": "P.NS", "score": 90.0}]
    p.rotation_report = {"rotations": [{"passes": {"swing": {"label": "Swing", "ts": "2026-12-23T04:00:00", "skipped": [["below_min_value_150000", 1]], "small": [{"ticker": "Q.NS"}], "picks": 2}}}]}
    f = frame(np.linspace(80, 100, 60), opens=np.linspace(79, 99, 60))
    docs = {t: {"_id": t, "candles": [[str(d.date()), *map(float, r)] for d, r in zip(f.index, f.to_numpy())]} for t in ("A.NS", "P.NS")}
    monkeypatch.setattr(db, "history_docs", lambda names, rows=0, strict=False: {n: docs[n] for n in names if n in docs})
    monkeypatch.setattr(state, "portfolio", lambda: p)
    K._KEPT.clear()
    html = owner.get("/positions/risk").text
    for mark in ('data-risk-row="A.NS"', 'data-risk-pick="P.NS"', "data-risk-totals", "data-risk-unread", "Must win"):
        assert mark in html, mark
    assert "data-risk-error" not in html and 'href="/positions/risk"' in owner.get("/positions").text
    K._KEPT.clear()


def test_a_fault_is_said_and_only_the_owner_sees_it(owner, monkeypatch):  # noqa: F811
    from fastapi.testclient import TestClient

    from web import db, state
    from web.main import app, viewer_may_pass
    monkeypatch.setattr(state, "portfolio", lambda: book([], [held("A.NS", 100, 0)]))
    monkeypatch.setattr(db, "history_docs", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    K._KEPT.clear()
    r = owner.get("/positions/risk")
    assert r.status_code == 200 and "data-risk-error" in r.text and not K._KEPT
    assert TestClient(app).get("/positions/risk", follow_redirects=False).headers["location"] == "/login" and not viewer_may_pass("/positions/risk", "GET")
