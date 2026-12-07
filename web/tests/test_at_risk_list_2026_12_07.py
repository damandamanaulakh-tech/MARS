"""Row X2 part 2 (owner 2 Dec, "Ship it"): open trades below their buy price or
near their stop are listed under Event watch on /positions, with full details
and what the app's own rules will do next. Display only."""
from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from trading import quote_evidence as qe
from trading.paper import PaperPosition
from web import at_risk as ar
from web import auth as auth_mod
from web import state
from web.main import app


def _row(**kw):
    base = {"ticker": "X.NS", "category": "Momentum", "sector": "IT", "qty": 10,
            "entry_price": 100.0, "entry_date": "2026-11-02", "ltp": 100.0,
            "ltp_available": True, "ltp_live": True, "pnl": 0.0,
            "stop_price": 95.0, "target_price": 120.0, "to_target_pct": 20.0,
            "days_held": 10, "max_hold_days": 200, "current_score": 70.0,
            "decay_floor": 40.0, "decay_exempt": False, "markers": []}
    base.update(kw)
    return base


def test_a_winner_far_from_its_stop_is_not_listed():
    assert ar.assess(_row(ltp=110.0)) is None


def test_a_loser_far_from_its_stop_is_listed_as_protected():
    a = ar.assess(_row(ltp=98.0))
    assert a and a["below_buy"] and not a["near_stop"]
    assert a["advice_key"] == "protected"
    assert any("below its buy price" in f for f in a["facts"])


def test_near_the_stop_comes_from_the_two_percent_setting():
    a = ar.assess(_row(ltp=96.5))                    # 1.55% above 95
    assert a["near_stop"] and a["advice_key"] == "near_stop"
    assert ar.assess(_row(ltp=97.5))["advice_key"] == "protected"   # 2.56% above


def test_a_winner_whose_raised_stop_is_close_is_listed():
    a = ar.assess(_row(ltp=110.0, stop_price=108.5))  # stop raised above the buy price
    assert a and not a["below_buy"] and a["near_stop"]


def test_at_or_under_the_stop_says_the_stop_is_due():
    a = ar.assess(_row(ltp=94.0))
    assert a["advice_key"] == "stop_due" and a["gap_to_stop_pct"] < 0


def test_score_and_time_recommendations_follow_the_holding_s_own_rules():
    assert ar.assess(_row(ltp=98.0, current_score=43.0))["advice_key"] == "score_decay_soon"
    # an owner pick or Ocean holding is never sold on score: no score advice
    assert ar.assess(_row(ltp=98.0, current_score=43.0, decay_exempt=True))["advice_key"] == "protected"
    assert ar.assess(_row(ltp=98.0, days_held=197, max_hold_days=200))["advice_key"] == "time_exit_soon"


def test_no_live_price_is_not_judged_and_named():
    out = ar.at_risk([_row(ticker="A.NS", ltp=98.0), _row(ticker="B.NS", ltp_available=False)])
    assert [a["ticker"] for a in out["rows"]] == ["A.NS"]
    assert out["not_judged"] == ["B.NS"]


def test_rows_are_ordered_closest_to_the_stop_first():
    out = ar.at_risk([_row(ticker="FAR.NS", ltp=98.0), _row(ticker="NEAR.NS", ltp=95.5),
                      _row(ticker="DUE.NS", ltp=94.0)])
    assert [a["ticker"] for a in out["rows"]] == ["DUE.NS", "NEAR.NS", "FAR.NS"]


# ------------------------------------------------------------------ the page

def _client():
    c = TestClient(app)
    r = c.post("/login", data={"email": "owner@sourceborn.in", "password": auth_mod._SEEDED_PWD})
    assert r.status_code == 200
    return c


def _pos(ticker, entry, stop):
    return PaperPosition(ticker=ticker, qty=100, entry_price=entry, entry_date=datetime(2026, 11, 2),
                         sector="IT", peak_price=entry, entry_score=70.0, reasoning="fixture",
                         mode="nifty200_momentum", stop_price=stop, target_price=entry * 1.2)


def test_the_positions_page_lists_them_under_event_watch(monkeypatch):
    live = {"LOSE.NS": 98.0, "NEAR.NS": 96.0, "WIN.NS": 130.0}
    batch = qe.QuoteBatch(live, evidence={t: qe.make(px, "upstox") for t, px in live.items()})
    monkeypatch.setattr(state, "marks", lambda tickers: (qe.select(batch, lambda t, px: t in tickers), True))
    p = state.portfolio()
    saved = dict(p.positions)
    p.positions = {"LOSE.NS": _pos("LOSE.NS", 100.0, 90.0), "NEAR.NS": _pos("NEAR.NS", 100.0, 95.0),
                   "WIN.NS": _pos("WIN.NS", 100.0, 95.0), "NOQ.NS": _pos("NOQ.NS", 100.0, 95.0)}
    try:
        html = _client().get("/positions").text
    finally:
        p.positions = saved
    assert "at_risk_marker" in html
    block = html.split("at_risk_marker", 1)[1].split("marker_legend_marker", 1)[0]
    assert 'data-at-risk-row="NEAR.NS" data-advice="near_stop"' in block
    assert 'data-at-risk-row="LOSE.NS" data-advice="protected"' in block
    assert "WIN.NS" not in block
    assert block.index("NEAR.NS") < block.index("LOSE.NS")          # closest to the stop first
    assert "Not judged (no live price right now): NOQ.NS" in block
    assert "Nothing here sells by itself" in block
    assert "day 0 of" not in block and "of 200" in block             # momentum's own time limit
    assert "(−₹200)" in block and "₹-" not in block                  # LOSE.NS: 100 x -2


def test_no_card_when_nothing_is_at_risk(monkeypatch):
    live = {"WIN.NS": 130.0}
    batch = qe.QuoteBatch(live, evidence={t: qe.make(px, "upstox") for t, px in live.items()})
    monkeypatch.setattr(state, "marks", lambda tickers: (batch, True))
    p = state.portfolio()
    saved = dict(p.positions)
    p.positions = {"WIN.NS": _pos("WIN.NS", 100.0, 95.0)}
    try:
        html = _client().get("/positions").text
    finally:
        p.positions = saved
    assert "at_risk_marker" not in html
