"""OWNER ORDER 2026-12-03 (MARS Upgrade Table row S1): the Buy Desk is removed.

"buy desk ... is no more needed, u should remove it entirely, as we allocated
the fund now, so no big or after hour buy is need to feed the app, remobve it
fully". The desk was the Scan page's one-tap shortlist buy up to a rupee
budget (default Rs 2.5 Cr) with an optional one-time market-hours bypass
(owner order 2026-09-24). Positions it bought stay in the book, with their
'buy_desk' tag, history and segment.
"""
from __future__ import annotations

import importlib
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from trading import category_budget as cb
from trading.paper import PaperPosition
from web import auth as auth_mod
from web import state
from web.main import app


def _client():
    c = TestClient(app)
    r = c.post("/login", data={"email": "owner@sourceborn.in",
                               "password": auth_mod._SEEDED_PWD})
    assert r.status_code == 200
    return c


def _desk_position():
    return PaperPosition(
        ticker="DESK.NS", qty=1000, entry_price=100.0, entry_date=datetime(2026, 9, 24),
        sector="IT", peak_price=100.0, entry_score=70.0, reasoning="OWNER BUY DESK",
        mode="nifty200_momentum", stop_price=95.0, target_price=120.0,
        tags=["owner_pick", "buy_desk"])


def test_the_buy_desk_route_is_gone():
    paths = {getattr(r, "path", "") for r in app.routes}
    assert "/scan/buy-desk" not in paths
    r = _client().post("/scan/buy-desk", data={"budget": "250000"}, follow_redirects=False)
    assert r.status_code in (404, 405)


def test_the_module_is_gone():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("web.buy_desk")


def test_the_scan_page_has_no_desk_card_and_keeps_the_owner_ticket():
    html = _client().get("/scan").text
    assert "buy_desk_marker" not in html and "Buy Desk" not in html
    assert "/scan/buy-desk" not in html
    assert 'name="mode"' in html                 # the owner's own BUY ticket stays


def test_a_position_the_desk_bought_stays_and_keeps_its_tag_and_segment():
    pos = _desk_position()
    assert cb.category_of(pos) == "nifty200_momentum" and cb.is_owner(pos)
    p = state.portfolio()
    saved = dict(p.positions)
    p.positions = {"DESK.NS": pos}
    try:
        html = _client().get("/positions").text
    finally:
        p.positions = saved
    # The row itself carries the desk marker (the legend prints "BUY DESK"
    # whenever any row exists, so the page text alone proves nothing).
    row = next(ch for ch in html.split('<tr class="border-b')[1:] if "DESK.NS" in ch)
    assert 'data-marker="buy_desk"' in row and 'data-marker="owner_pick"' in row
