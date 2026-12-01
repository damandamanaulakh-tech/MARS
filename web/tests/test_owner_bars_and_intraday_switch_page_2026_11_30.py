"""OWNER REQUESTS 2026-11-30 - the screens and the switch, end to end.

The engine half is in trading/tests/test_owner_bars_and_intraday_switch_
2026_11_30.py. This file pins what the owner can SEE and DO: the switch is
reachable where the algo switches really live, saving it changes the config
the engine reads, and no screen prints a freed segment as 0% / Rs 0 / None%.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from web import auth as auth_mod
from web import state
from web.main import app


def _client():
    c = TestClient(app)
    r = c.post("/login", data={"email": "owner@sourceborn.in",
                               "password": auth_mod._SEEDED_PWD})
    assert r.status_code == 200
    return c


def test_the_intraday_switch_is_on_the_den_where_the_algo_switches_live():
    """The algo switches moved from /settings to MARS Den section 9 in
    October. A switch that is built but not on the screen is not a switch -
    and my first note to the owner said "Settings", which shows none of them."""
    c = _client()
    den = c.get("/den")
    assert den.status_code == 200
    assert 'name="intraday_entries_enabled"' in den.text
    assert "Intraday Entries On (1/0)" in den.text
    # rendered as 1/0, never "True": a "True" in a number box shows EMPTY and
    # posts "", which the save would read as OFF (the 2026-10-15 fault)
    i = den.text.index('name="intraday_entries_enabled"')
    tag = den.text[i:i + 160]
    assert 'value="1"' in tag, tag


def test_saving_the_switch_changes_what_the_engine_reads_and_nothing_else():
    c = _client()
    cfg = state.cfg()
    before = (cfg.ocean_enabled, cfg.measured_kelly_enabled,
              cfg.measured_kelly_block_enabled, cfg.category_budgets_enabled)
    assert cfg.intraday_entries_enabled is True
    try:
        r = c.post("/settings", data={"intraday_entries_enabled": "0"},
                   follow_redirects=False)
        assert r.status_code == 303 and "saved=ok" in r.headers["location"]
        assert state.cfg().intraday_entries_enabled is False
        assert state.engine().cfg.intraday_entries_enabled is False
        after = (state.cfg().ocean_enabled, state.cfg().measured_kelly_enabled,
                 state.cfg().measured_kelly_block_enabled,
                 state.cfg().category_budgets_enabled)
        assert after == before, "one switch saved must move one switch"
    finally:
        c.post("/settings", data={"intraday_entries_enabled": "1"},
               follow_redirects=False)
    assert state.cfg().intraday_entries_enabled is True


def test_no_screen_prints_a_freed_segment_as_zero_or_none():
    """Every page that shows the segment shares, rendered for real. Left
    alone, a freed segment read 0% share and Rs 0 limit on /risk and "None%"
    in the Den sandbox - "no money allowed", the opposite of the truth."""
    c = _client()
    for path in ("/", "/risk", "/scan", "/den"):
        r = c.get(path)
        assert r.status_code == 200, path
        assert "None%" not in r.text, path
        assert "never lent to another category" not in r.text, path
        assert "never lent to another segment" not in r.text, path
    den = c.get("/den").text
    assert "data-den-no-bar" in den            # the sandbox says "no bar"
    assert ">no bar<" in den
    dash = c.get("/").text
    # Owner order 2026-12-01: the Share and Free columns left the Dashboard's
    # segment table, so there is no share dash to explain there any more -
    # pin that neither column (nor a "0% / Rs 0" share reading) comes back.
    seg = dash.split('data-fund-segments="1"')[1].split("</thead>")[0]
    assert ">Share<" not in seg and ">Free<" not in seg
    risk = c.get("/risk").text
    card = risk.split("category_budget_marker")[1].split("IFR OVERLAY")[0]
    assert card.count("data-no-bar=") == 4
    assert "Momentum is scanned first" in " ".join(card.split())


def test_the_inactive_share_fields_say_so():
    """Four share numbers no longer bar anything. A field that silently does
    nothing is the lying-screen class, so each one says it is inactive."""
    from web.routes import settings_routes
    rows = {r[0]: r for r in settings_routes.EDITABLE_FIELDS}
    for f in ("budget_share_momentum", "budget_share_short",
              "budget_share_swing", "budget_share_positional"):
        assert "INACTIVE" in rows[f][5], f
    for f in ("budget_share_intraday", "budget_share_ocean"):
        assert "ACTIVE" in rows[f][5] and "INACTIVE" not in rows[f][5], f
    assert "intraday_entries_enabled" in rows
