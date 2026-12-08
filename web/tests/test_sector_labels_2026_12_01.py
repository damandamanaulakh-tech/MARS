"""NSE industry labels on the Positions page — DISPLAY ONLY (owner pick
2026-12-01, "Show only").

Owner: "mostly stocks are under unknown, i hope NSE/BSE must listed it
already, app should take the segment from there such as IT, Metal etc".
Asked whether the labels should also count for the 12-per-sector buying
limit, they chose "Show only".

Pinned here:
  * a label the app already had is shown unchanged;
  * a name the app leaves "Unknown" shows NSE's industry in the app's words,
    tagged NSE, and a name in neither list stays "Unknown" with the reason;
  * the NSE -> app word table is the app's own map read back (recomputed);
  * the Event watch groups by cfg.sector_map, then the stored label, then
    NSE, and its square-off button acts on exactly the names listed under the
    sector; a hand-typed sector with a quote cannot break its confirmation;
  * the buying limits never see the labels: cfg.sector_map is untouched and
    the money path never imports the module.
"""
from __future__ import annotations

import collections
import json
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from trading.config import Config
from trading.paper import PaperPosition
from web import auth as auth_mod, sector_labels as sl, state
from web.main import app

ROOT = Path(__file__).resolve().parents[2]
NSE_IT = "AFFLE.NS"          # NSE: Information Technology; not in the app's map
NSE_METAL = "HINDZINC.NS"    # NSE: Metals & Mining; not in the app's map
APP_IT = "MPHASIS.NS"        # the app's own map: IT
NOWHERE = "ZZQNOTLISTED.NS"  # in neither list


def _nse_rows() -> dict:
    snap = json.loads((ROOT / "data" / "sector_identity_snapshot.json").read_text())
    return snap["sources"]["Total Market"]["rows"]


def test_fixture_names_are_what_the_tests_assume():
    rows, sm = _nse_rows(), Config().sector_map
    assert rows[NSE_IT]["industry"] == "Information Technology" and NSE_IT not in sm
    assert rows[NSE_METAL]["industry"] == "Metals & Mining" and NSE_METAL not in sm
    assert sm[APP_IT] == "IT"
    assert NOWHERE not in rows and NOWHERE not in sm


def test_the_word_table_is_the_apps_own_map_read_back():
    """Each NSE industry maps to the word the app's own sector map gives the
    most companies of that industry. Recomputed here, so a change to the
    app's map that moves a winner fails this test instead of drifting."""
    rows, sm = _nse_rows(), Config().sector_map
    cross = collections.defaultdict(collections.Counter)
    for ticker, label in sm.items():
        if label != "Unknown" and ticker in rows:
            cross[rows[ticker]["industry"]][label] += 1
    for industry, counts in cross.items():
        (top, n), *rest = counts.most_common()
        if rest and rest[0][1] == n:
            # a tie has no clear app word — NSE's own word is kept
            assert industry not in sl.NSE_TO_APP, industry
        else:
            assert sl.NSE_TO_APP.get(industry) == top, (industry, counts)
    # an industry no mapped company belongs to may only keep its own name
    for industry, word in sl.NSE_TO_APP.items():
        if industry not in cross:
            assert word == industry, industry


def test_an_app_label_wins_unchanged_and_unknown_falls_to_nse():
    sl.clear_cache()
    got = sl.label_for(APP_IT, "IT", None)
    assert got == {"label": "IT", "source": "app", "industry": None, "note": ""}
    # the first REAL label wins — "Unknown" and blank are not labels
    assert sl.label_for(NSE_IT, "Unknown", "")["label"] == "IT"
    assert sl.label_for(NSE_IT, "Unknown", "")["source"] == "nse"
    assert sl.label_for(NSE_IT, "Defence")["label"] == "Defence"
    metal = sl.label_for(NSE_METAL, None)
    assert metal["label"] == "Metal" and metal["industry"] == "Metals & Mining"
    assert "buying limits do not use it" in metal["note"]
    none = sl.label_for(NOWHERE, "Unknown")
    assert none["label"] == "Unknown" and none["source"] == "none"
    assert "Not in NSE's broad-market list (749 companies)" in none["note"]


def test_a_broken_nse_read_leaves_unknown_and_never_raises(monkeypatch):
    from trading import sector_identity
    sl.clear_cache()
    monkeypatch.setattr(sector_identity, "snapshot",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    got = sl.label_for(NSE_IT, "Unknown")
    assert got["label"] == "Unknown" and got["source"] == "none"
    assert "not available" in got["note"]
    sl.clear_cache()


def test_the_money_path_never_reads_the_labels():
    for mod in ("engine", "risk", "orders", "danger", "category_budget"):
        src = (ROOT / "trading" / f"{mod}.py").read_text()
        body = "\n".join(ln for ln in src.splitlines()
                         if not ln.lstrip().startswith("#"))
        assert "sector_labels" not in body, mod
        assert "NSE_TO_APP" not in body, mod


# --------------------------------------------------------------------------
# The page
# --------------------------------------------------------------------------

def _pos(t, sector):
    return PaperPosition(ticker=t, qty=10, entry_price=100.0,
                         entry_date=datetime(2026, 11, 2),
                         mode="nifty200_momentum", sector=sector,
                         peak_price=100.0, entry_score=70.0,
                         reasoning="test fixture")


def _trigger(t):
    return {"ticker": t, "verdict": "TRIGGER", "why": "risk", "tags": ["regulatory"],
            "fetch_failed": False,
            "headlines": [{"title": f"Regulator probes {t}", "side": "RISK",
                           "source": "ET", "published": "2026-12-01"}]}


def _seed():
    sl.clear_cache()
    p = state.portfolio()
    p.positions.clear()
    p.positions[APP_IT] = _pos(APP_IT, "IT")
    p.positions[NSE_IT] = _pos(NSE_IT, "Unknown")
    p.positions[NSE_METAL] = _pos(NSE_METAL, "Unknown")
    p.positions[NOWHERE] = _pos(NOWHERE, "Unknown")
    p.news_watch = {"ts": "2026-12-01T09:30:00",
                    "rows": {APP_IT: _trigger(APP_IT),
                             NOWHERE: _trigger(NOWHERE)}}
    p.save()
    return p


def _client() -> TestClient:
    c = TestClient(app)
    r = c.post("/login", data={"email": "owner@sourceborn.in",
                               "password": auth_mod._SEEDED_PWD})
    assert r.status_code == 200
    return c


def _offline(monkeypatch):
    monkeypatch.setattr(state, "marks",
                        lambda ts, **_k: ({t: 110.0 for t in ts}, True))


def test_positions_rows_show_the_nse_label_and_the_cap_map_is_untouched(monkeypatch):
    cfg = state.cfg()
    before = dict(cfg.sector_map)
    _seed()
    _offline(monkeypatch)
    body = _client().get("/positions").text
    # one row per source: the app's own label, NSE's, and neither
    assert body.count('data-sector-source="app"') == 1
    assert body.count('data-sector-source="nse"') == 2
    assert body.count('data-sector-source="none"') == 1
    assert 'title="NSE industry: Metals &amp; Mining' in body
    assert "Not in NSE&#39;s broad-market list" in body or "Not in NSE's broad-market list" in body
    assert "data-sector-label-note" in body
    # the buying limits read cfg.sector_map — rendering must not change it
    assert cfg.sector_map == before


def test_event_watch_groups_by_the_shown_label(monkeypatch):
    p = _seed()
    _offline(monkeypatch)
    body = _client().get("/positions").text
    # IT holds the app-labelled name AND the NSE-labelled one: 1 of 2 named
    assert "1 of 2 holdings named" in body
    assert f"Also held in IT, not named by news: {NSE_IT}" in body
    # the name in neither list stays in its own Unknown group, said plainly
    assert "1 of 1 holding named" in body
    assert len(p.positions) == 4


def test_the_square_off_button_closes_exactly_what_the_card_lists(monkeypatch):
    p = _seed()
    _offline(monkeypatch)
    r = _client().post("/positions/sector-exit",
                       data={"sector": "IT", "scope": "sector"},
                       follow_redirects=False)
    assert r.status_code == 303
    # both names the card listed under IT are closed; nothing else moves
    assert set(p.positions) == {NSE_METAL, NOWHERE}
    entry = next(e for e in reversed(p.decision_journal)
                 if e.get("action") == "OWNER_SECTOR_EXIT")
    assert sorted(entry["closed"]) == sorted([APP_IT, NSE_IT])


def test_a_typed_sector_with_a_quote_cannot_skip_the_confirmation(monkeypatch):
    """Review finding 2026-12-01: a sector typed on the add-holding form now
    reaches the card's group title. It used to sit inside the inline
    confirm('...') script, where an apostrophe ("Owner's picks") broke the
    script and the browser submitted the sale with no dialog. The text now
    lives in an attribute the script only reads."""
    import re
    p = state.portfolio()
    p.positions.clear()
    p.positions[NOWHERE] = _pos(NOWHERE, "Owner's picks")
    p.news_watch = {"ts": "2026-12-01T09:30:00", "rows": {NOWHERE: _trigger(NOWHERE)}}
    p.save()
    sl.clear_cache()
    _offline(monkeypatch)
    body = _client().get("/positions").text
    assert "Owner&#39;s picks" in body           # the group took the typed label
    handlers = re.findall(r'onsubmit="([^"]*)"', body)
    exits = [h for h in handlers if "dataset.confirm" in h]
    assert len(exits) == 1                       # one named name -> one button
    for h in handlers:
        assert "picks" not in h and "Owner" not in h, h
    assert ('data-confirm="Square off the 1 named Owner&#39;s picks holding(s) '
            'at live prices?"') in body
