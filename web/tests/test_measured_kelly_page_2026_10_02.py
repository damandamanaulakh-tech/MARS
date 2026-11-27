"""Owner order 2026-10-02 ("F9- write it"): the measured-Kelly reading is on
the Risk page and has a Settings switch, so the owner sees the numbers that
can block or cap the scan before a rupee moves."""
from __future__ import annotations

from datetime import datetime

from fastapi.testclient import TestClient

from trading.paper import ClosedTrade
from web import auth as auth_mod
from web import state
from web.main import app


def _t(i, ret, reason, mode="nifty200_momentum"):
    # 2026-10-05 ("make it momentum only"): the page shows the MOMENTUM
    # reading, so the fixture's trades carry that category.
    return ClosedTrade(
        ticker=f"T{i}.NS", qty=100, entry_date=datetime(2026, 1, 1),
        exit_date=datetime(2026, 2, 1), entry_price=100.0,
        exit_price=100.0 * (1 + ret), gross_pnl=ret * 10_000, costs=0.0,
        net_pnl=ret * 10_000, reason=reason, sector="IT", entry_score=70.0,
        reasoning="fixture", mode=mode)


def test_the_page_counts_other_categories_exits_separately():
    """Thirty losing swing stops beside a healthy momentum record: the card
    reads the momentum edge and names the swing exits as left out."""
    trades = ([_t(i, 0.05, "TAKE_PROFIT") for i in range(40)]
              + [_t(100 + i, -0.05, "STOP_LOSS") for i in range(20)]
              + [_t(200 + i, -0.05, "STOP_LOSS", mode="swing") for i in range(30)])
    html = _page(trades)
    card = html.split("measured_kelly_marker")[1].split("IFR OVERLAY")[0]
    assert "momentum only" in card
    assert "SIZE CAP ₹" in card and "BLOCKED" not in card
    assert "+ 30 other categories" in card


def _page(trades, veto=False):
    """veto=True renders the pre-2026-11-27 policy. The owner's decision of
    that day ("cap only, never block") made the refusal opt-in, so the card's
    headline depends on the switch and both readings need covering."""
    p = state.portfolio()
    cfg = state.cfg()
    saved = list(p.trades)
    saved_veto = getattr(cfg, "measured_kelly_block_enabled", False)
    p.trades = list(trades)
    cfg.measured_kelly_block_enabled = bool(veto)
    try:
        c = TestClient(app)
        r = c.post("/login", data={"email": "owner@sourceborn.in",
                                   "password": auth_mod._SEEDED_PWD})
        assert r.status_code == 200
        r = c.get("/risk")
        assert r.status_code == 200
        return r.text
    finally:
        p.trades = saved
        cfg.measured_kelly_block_enabled = saved_veto


def test_a_no_edge_book_reports_the_policy_that_is_live():
    """Owner 2026-11-27, "cap only, never block": the card must say what will
    actually happen. A headline reading BLOCKED on a day the scan is buying is
    the lying-screen class, so the wording follows the switch."""
    trades = ([_t(i, 0.02, "TAKE_PROFIT") for i in range(10)]
              + [_t(50 + i, -0.05, "STOP_LOSS") for i in range(30)])
    html = _page(trades)
    assert "measured_kelly_marker" in html
    card = html.split("measured_kelly_marker")[1].split("IFR OVERLAY")[0]
    assert "NO MEASURED EDGE" in card
    assert "NOT BLOCKED" in card, card[:400]
    assert "NEW SCAN ENTRIES BLOCKED" not in card

    vetoed = _page(trades, veto=True).split(
        "measured_kelly_marker")[1].split("IFR OVERLAY")[0]
    assert "NEW SCAN ENTRIES BLOCKED" in vetoed


def test_an_edge_book_shows_the_cap():
    html = _page([_t(i, 0.05, "TAKE_PROFIT") for i in range(40)]
                 + [_t(50 + i, -0.05, "STOP_LOSS") for i in range(20)])
    assert "SIZE CAP ₹" in html and "BLOCKED" not in html.split(
        "measured_kelly_marker")[1].split("IFR OVERLAY")[0]


def test_a_thin_book_says_no_cap_no_block():
    html = _page([_t(i, -0.05, "OWNER_SELL") for i in range(40)])
    card = html.split("measured_kelly_marker")[1].split("IFR OVERLAY")[0]
    assert "MEASURED EDGE UNKNOWN" in card and "NEW SCAN ENTRIES BLOCKED" not in card
    assert "All recorded exits in this category" in card and "40 net losses" in card


def test_all_loss_strategy_sample_caps_or_blocks_but_empty_sample_is_unknown():
    losers = [_t(i, -0.05, "STOP_LOSS") for i in range(20)]
    card = _page(losers).split("measured_kelly_marker")[1].split("IFR OVERLAY")[0]
    # live policy since 2026-11-27: capped, not refused - and still honest
    # that there is no measured edge behind it
    assert "NOT BLOCKED" in card and "no net wins" in card
    assert "NEW SCAN ENTRIES BLOCKED" not in card
    assert "NEW SCAN ENTRIES BLOCKED" in _page(losers, veto=True)
    html = _page([])
    card = html.split("measured_kelly_marker")[1].split("IFR OVERLAY")[0]
    assert "MEASURED EDGE UNKNOWN" in card and "NEW SCAN ENTRIES BLOCKED" not in card
    assert "Observed net P&amp;L: unknown" in card and "recorded costs: unknown" in card


def test_settings_carries_the_switch():
    from web.routes import settings_routes
    keys = [row[0] for row in settings_routes.EDITABLE_FIELDS]
    assert "measured_kelly_enabled" in keys
