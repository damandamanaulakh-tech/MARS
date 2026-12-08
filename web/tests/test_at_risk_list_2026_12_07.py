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
    live = {"LOSE.NS": 98.0, "NEAR.NS": 96.0, "WIN.NS": 110.0}
    batch = qe.QuoteBatch(live, evidence={t: qe.make(px, "upstox") for t, px in live.items()})
    monkeypatch.setattr(state, "marks", lambda tickers, **_k: (qe.select(batch, lambda t, px: t in tickers), True))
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
    live = {"WIN.NS": 110.0}
    batch = qe.QuoteBatch(live, evidence={t: qe.make(px, "upstox") for t, px in live.items()})
    monkeypatch.setattr(state, "marks", lambda tickers, **_k: (batch, True))
    p = state.portfolio()
    saved = dict(p.positions)
    p.positions = {"WIN.NS": _pos("WIN.NS", 100.0, 95.0)}
    try:
        html = _client().get("/positions").text
    finally:
        p.positions = saved
    assert "at_risk_marker" not in html


# ----------------------------------------------------------- review of 7 Dec
# Each finding below was upheld by three independent skeptics.

def test_a_reached_trailing_stop_is_due_not_protected():
    # momentum holding: peak 110, trailing stop 100.10 (tightened), price 99.5
    a = ar.assess(_row(ltp=99.5, stop_price=88.0, trail_level=100.10, peak_price=110.0))
    assert a["advice_key"] == "trail_due" and a["due"]
    assert "trailing stop (₹100.10) is already met" in a["advice"]
    assert "no other sale rule is close" not in a["advice"]


def test_near_the_trailing_stop_names_the_trailing_stop_and_its_price():
    # short holding: stop 97, trailing stop 98.88 sits above it; price 99.5
    a = ar.assess(_row(ltp=99.5, stop_price=97.0, trail_level=98.88, peak_price=103.0))
    assert a["advice_key"] == "near_trail"
    assert "about ₹98.88" in a["advice"] and "₹97.00" not in a["advice"]


def test_protected_names_the_nearest_sale_level():
    a = ar.assess(_row(ltp=98.0, stop_price=90.0, trail_level=94.0, peak_price=105.0))
    assert a["advice_key"] == "protected"
    assert "above its trailing stop (₹94.00)" in a["advice"]


def test_a_time_limit_already_passed_is_due():
    a = ar.assess(_row(ltp=98.0, days_held=21, max_hold_days=20))
    assert a["advice_key"] == "time_exit_due" and a["due"]
    assert "no other sale rule is close" not in a["advice"]
    assert ar.assess(_row(ltp=98.0, days_held=20, max_hold_days=20))["advice_key"] == "time_exit_due"


def test_a_score_already_below_its_floor_is_due():
    a = ar.assess(_row(ltp=98.0, current_score=38.0, decay_floor=40.0))
    assert a["advice_key"] == "score_decay_due"


def test_intraday_advice_names_the_square_off():
    close = {"overdue": False, "label": "Closes by 15:25 IST"}
    a = ar.assess(_row(ltp=99.0, stop_price=98.5, mode="intraday", intraday_close=close))
    assert a["advice_key"] == "intraday_square_off"
    assert "squared off by 15:25 IST" in a["advice"]
    late = ar.assess(_row(ltp=99.0, stop_price=98.5, mode="intraday",
                          intraday_close={"overdue": True, "label": "Closing overdue — retry pending"}))
    assert "square-off is overdue" in late["advice"]
    # a reached stop still comes first
    assert ar.assess(_row(ltp=98.0, stop_price=98.5, mode="intraday",
                          intraday_close=close))["advice_key"] == "stop_due"


def test_a_daily_close_is_never_called_a_reached_tradable_price():
    a = ar.assess(_row(ltp=94.0, ltp_live=False, price_kind="daily_close"))
    assert a["advice_key"] == "stop_due"
    assert "last daily close, not a live price" in a["advice"]
    assert "only if a live price also meets the rule" in a["advice"]
    assert "you can also sell it now" not in a["advice"]
    assert ar.assess(_row(ltp=94.0, ltp_live=False, price_kind="delayed"))["price_note"] == " (1-minute delayed)"


def test_rows_sort_by_the_nearest_sale_level():
    out = ar.at_risk([_row(ticker="STOP.NS", ltp=97.0, stop_price=95.0),
                      _row(ticker="TRAIL.NS", ltp=97.0, stop_price=80.0, trail_level=96.5, peak_price=110.0)])
    assert [a["ticker"] for a in out["rows"]] == ["TRAIL.NS", "STOP.NS"]


def _page(monkeypatch, positions, live):
    batch = qe.QuoteBatch(live, evidence={t: qe.make(px, "upstox") for t, px in live.items()})
    monkeypatch.setattr(state, "marks", lambda tickers, **_k: (qe.select(batch, lambda t, px: t in tickers), True))
    p = state.portfolio()
    saved = dict(p.positions)
    p.positions = positions
    try:
        return _client().get("/positions").text
    finally:
        p.positions = saved


def test_not_judged_holdings_are_named_even_when_nothing_else_is_at_risk(monkeypatch):
    html = _page(monkeypatch, {"WIN.NS": _pos("WIN.NS", 100.0, 95.0),
                               "NOQ.NS": _pos("NOQ.NS", 100.0, 95.0)}, {"WIN.NS": 110.0})
    assert "at_risk_marker" in html
    block = html.split("at_risk_marker", 1)[1].split("marker_legend_marker", 1)[0]
    assert "Not judged (no live price right now): NOQ.NS" in block
    assert "No holding with a price to judge is below its buy price" in block
    # a full quote outage: every holding is named, none is judged
    html = _page(monkeypatch, {"A.NS": _pos("A.NS", 100.0, 95.0), "B.NS": _pos("B.NS", 100.0, 95.0)}, {})
    assert "Not judged (no live price right now): A.NS, B.NS" in html


def test_the_card_sits_between_event_watch_and_the_markers_legend(monkeypatch):
    html = _page(monkeypatch, {"LOSE.NS": _pos("LOSE.NS", 100.0, 90.0)}, {"LOSE.NS": 98.0})
    i_card = html.index("at_risk_marker")
    assert i_card < html.index("marker_legend_marker")
    if "sector_event_marker" in html:
        assert html.index("sector_event_marker") < i_card


def test_each_holding_uses_its_own_time_limit_not_the_live_mode_s(monkeypatch):
    from datetime import timedelta
    from web.routes.positions import _today_ist
    assert state.cfg().mode == "nifty200_momentum"          # live mode: 200 days
    swing = _pos("SW.NS", 100.0, 95.0)
    swing.mode = "swing"                                      # its own limit: 20 days
    day = _today_ist() - timedelta(days=17)
    swing.entry_date = datetime(day.year, day.month, day.day, 4, 0)
    html = _page(monkeypatch, {"SW.NS": swing}, {"SW.NS": 98.0})
    block = html.split("at_risk_marker", 1)[1].split("marker_legend_marker", 1)[0]
    assert "day 17 of 20" in block and "of 200" not in block
    assert 'data-at-risk-row="SW.NS" data-advice="time_exit_soon"' in block


def test_the_page_shows_the_trailing_stop_from_the_holding_s_own_rule(monkeypatch):
    pos = _pos("TR.NS", 100.0, 80.0)       # momentum: trail -15% from the peak
    pos.peak_price = 120.0                  # trailing stop 102.00
    html = _page(monkeypatch, {"TR.NS": pos}, {"TR.NS": 99.0})
    block = html.split("at_risk_marker", 1)[1].split("marker_legend_marker", 1)[0]
    assert 'data-at-risk-row="TR.NS" data-advice="trail_due"' in block
    assert "Trailing stop <strong>₹102.00</strong>" in block


# ---------------------------------------------------- second review, 7 Dec

def test_any_rule_check_exit_meets_is_listed_and_named_winner_or_not():
    a = ar.assess(_row(ltp=125.0, target_price=120.0, rule_due="TAKE_PROFIT"))
    assert a and not a["below_buy"] and a["advice_key"] == "target_due" and a["due"]
    assert "target (₹120.00) is already met" in a["advice"]
    v = ar.assess(_row(ltp=110.0, rule_due="VAL_TARGET_DOWN"))
    assert v and v["advice_key"] == "valuation_due"
    # the row's rule result wins over this module's own fallback
    assert ar.assess(_row(ltp=98.0, current_score=30.0, rule_due=None))["advice_key"] != "score_decay_due"


def test_a_winner_near_its_trailing_stop_is_listed():
    a = ar.assess(_row(ltp=110.0, stop_price=95.0, trail_level=108.5, peak_price=127.6, rule_due=None))
    assert a and not a["below_buy"] and a["near_trail"] and a["advice_key"] == "near_trail"


def test_markets_closed_wording_never_says_sell_it_now():
    a = ar.assess(_row(ltp=94.0, rule_due="STOP_LOSS"), market_open=False)
    assert a["advice_key"] == "stop_due"
    assert "Markets are closed" in a["advice"] and "sell it now" not in a["advice"]
    out = ar.at_risk([_row(ltp=94.0, rule_due="STOP_LOSS")], market_open=False)
    assert out["market_open"] is False and "sell it now" not in out["rows"][0]["advice"]


def test_an_expired_delayed_candle_is_not_called_tradable():
    a = ar.assess(_row(ltp=94.0, ltp_live=False, price_kind="delayed_expired", rule_due="STOP_LOSS"))
    assert "expired 1-minute candle" in a["advice"] and "sell it now" not in a["advice"]


def test_an_overdue_square_off_comes_first_and_is_due():
    late = {"overdue": True, "label": "Closing overdue — retry pending"}
    a = ar.assess(_row(ltp=94.0, stop_price=98.5, mode="intraday", intraday_close=late,
                       rule_due="STOP_LOSS"))
    assert a["advice_key"] == "square_off_due" and a["due"]
    # even a winner with nothing else met is listed while its square-off is overdue
    w = ar.assess(_row(ltp=105.0, stop_price=98.5, mode="intraday", intraday_close=late, rule_due=None))
    assert w and w["advice_key"] == "square_off_due"


def test_rule_met_rows_come_first():
    out = ar.at_risk([_row(ticker="NEAR.NS", ltp=95.5), _row(ticker="TGT.NS", ltp=125.0,
                      target_price=120.0, rule_due="TAKE_PROFIT")])
    assert [a["ticker"] for a in out["rows"]] == ["TGT.NS", "NEAR.NS"]


def test_the_page_uses_check_exit_for_the_rule_met(monkeypatch):
    tgt = _pos("TGT.NS", 100.0, 95.0)          # target 120
    html = _page(monkeypatch, {"TGT.NS": tgt}, {"TGT.NS": 125.0})
    block = html.split("at_risk_marker", 1)[1].split("marker_legend_marker", 1)[0]
    assert 'data-at-risk-row="TGT.NS" data-advice="target_due"' in block
    assert tgt.peak_price == 100.0              # the page never moves the real peak


def test_a_score_from_an_earlier_holding_of_the_same_name_is_not_used(monkeypatch):
    p = state.portfolio()
    before = len(p.decision_journal)
    p.decision_journal.append({"ts": "2026-10-01T05:00:00", "action": "HOLD",
                               "ticker": "OLD.NS", "current_score": 20.0})
    try:
        pos = _pos("OLD.NS", 100.0, 90.0)        # bought 2 Nov, after that score
        html = _page(monkeypatch, {"OLD.NS": pos}, {"OLD.NS": 98.0})
    finally:
        del p.decision_journal[before:]
    block = html.split("at_risk_marker", 1)[1].split("marker_legend_marker", 1)[0]
    assert 'data-at-risk-row="OLD.NS" data-advice="protected"' in block
    assert "score 20" not in block


def test_the_page_names_a_valuation_exit_the_engine_would_take(monkeypatch):
    assert state.cfg().valuation_exit_enabled
    pos = _pos("VAL.NS", 100.0, 90.0)
    pos.val_target = {"exit_due": True, "source": "valuation"}
    html = _page(monkeypatch, {"VAL.NS": pos}, {"VAL.NS": 105.0})
    block = html.split("at_risk_marker", 1)[1].split("marker_legend_marker", 1)[0]
    assert 'data-at-risk-row="VAL.NS" data-advice="valuation_due"' in block


def test_the_sale_page_shows_the_context_read_after_an_early_stop_sale():
    import uuid
    p = state.portfolio()
    before = len(p.decision_journal)
    sale_id, line_id = uuid.uuid4().hex, uuid.uuid4().hex
    marker = {"schema": 1, "role": "context_only", "status": "unknown", "ticker": "S.NS",
              "reason": "stop_sold_before_context_load", "observed_at": "2026-12-07T05:00:00+00:00"}
    after = {"schema": 1, "role": "context_only", "status": "partial", "ticker": "S.NS",
             "reason": "fixture_after_sale_context", "observed_at": "2026-12-07T05:00:03+00:00"}
    p.decision_journal.append({"ts": "2026-12-07T05:00:00", "action": "SELL", "ticker": "S.NS",
                               "decision_id": sale_id,
                               "evidence": {"id": sale_id, "ticker": "S.NS", "mode": "swing",
                                            "path": "exit", "at": "2026-12-07T05:00:00+00:00",
                                            "market_context": marker, "gates": {}}})
    p.decision_journal.append({"ts": "2026-12-07T05:00:03", "action": "EXIT_CONTEXT", "ticker": "S.NS",
                               "for_decision_id": sale_id,
                               "evidence": {"id": line_id, "ticker": "S.NS", "path": "exit",
                                            "market_context": after}})
    try:
        c = _client()
        html = c.get(f"/decisions/{sale_id}").text
        raw = c.get(f"/decisions/{sale_id}?format=json").json()
    finally:
        del p.decision_journal[before:]
    assert 'data-after-sale-context="1"' in html and "fixture after sale context" in html.replace("_", " ")
    assert raw["market_context"] == marker and "market_context_after_sale" not in raw   # saved as it was
