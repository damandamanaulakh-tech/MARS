"""Row S44 (owner "OK"): a Settings or Den save says "saved" only when the
database hands the values back.

db.save_settings returned nothing and only logged a failure, so the Settings
save, the reset, the Den 13 draft and the Den 11 target all said "saved" while
the database had refused the change - and after a restart the change was gone.
Now each one reads its values back; on the live app a change the database did
not store is in use for this run and the screen says it is NOT stored. A run
with no database configured (dev, tests) is unchanged.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from web import auth as auth_mod
from web import db, state
from web.main import app
from web.routes import settings_routes as sr


def _owner() -> TestClient:
    c = TestClient(app)
    r = c.post("/login", data={"email": "owner@sourceborn.in", "password": auth_mod._SEEDED_PWD},
               follow_redirects=False)
    assert r.status_code == 303
    return c


class _Store:
    def __init__(self, hand_back=True):
        self.docs, self.hand_back, self.refuse = {}, hand_back, False

    def save(self, overrides, doc_id="default"):
        if self.refuse:                         # a database that reads but refuses writes (quota)
            return False
        self.docs.setdefault(doc_id, {}).update(overrides)
        return True

    def load(self, doc_id="default"):
        import json                             # as Mongo hands it back: tuples become lists
        return json.loads(json.dumps(self.docs.get(doc_id, {}))) if self.hand_back else {}


@pytest.fixture()
def live(monkeypatch):
    """The live app's shape: a database is configured. The book's own save is
    stubbed (a refused book save would pause buying for later tests)."""
    st = _Store()
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "save_settings", st.save)
    monkeypatch.setattr(db, "load_settings", st.load)
    monkeypatch.setattr(state.portfolio(), "save", lambda *a, **k: True)
    from web import valuation_chain_view as cv
    from web import valuation_view as vv
    mode, universe = state.cfg().mode, state.cfg().custom_universe
    yield st
    # review 22 Dec: the in-process Den copies and the scan list are put back,
    # so nothing a test stored here is read by a later test
    vv.LAST["targets"], vv.LAST["assumptions"] = {}, {}
    cv.LAST_ASSUMPTIONS.clear()
    state.cfg().mode = mode
    state.cfg().custom_universe = universe
    state.reload_config()


def test_save_settings_says_whether_the_write_landed(monkeypatch):
    monkeypatch.setattr(db, "_CONNECTED", False)
    assert db.save_settings({"x": 1}) is False

    class _R:
        acknowledged = True

    class _Coll:
        def update_one(self, *a, **k):
            return _R()

    class _Refusing:
        def update_one(self, *a, **k):
            raise RuntimeError("quota exceeded")

    class _DB:
        settings = _Coll()
    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "_DB", _DB())
    assert db.save_settings({"x": 1}) is True
    _DB.settings = _Refusing()
    assert db.save_settings({"x": 1}) is False


def test_stored_means_handed_back(monkeypatch, live):
    assert sr._settings_stored({"a": 1, "u": ("A.NS", "B.NS")}) is True     # tuples come back as lists
    live.hand_back = False
    assert sr._settings_stored({"a": 1}) is False
    live.hand_back = True
    monkeypatch.setattr(db, "load_settings", lambda doc_id="default": {"a": 2})
    assert sr._settings_stored({"a": 1}) is False                            # a different value
    monkeypatch.setattr(db, "is_connected", lambda: False)
    assert sr._settings_stored({"a": 1}) is False                            # database down
    assert sr._settings_stored({}) is True                                   # nothing to store


def test_with_no_database_configured_the_old_saved_stays(monkeypatch):
    monkeypatch.setattr(db, "mongo_expected", lambda: False)
    calls = []
    monkeypatch.setattr(db, "save_settings", lambda o, doc_id="default": calls.append(o))
    assert sr._settings_stored({"a": 1}) is True and calls == [{"a": 1}]


def test_a_settings_save_the_database_did_not_store_says_so(live):
    cfg = state.cfg()
    other = "swing" if cfg.mode != "swing" else "positional"
    c = _owner()
    live.hand_back = False
    r = c.post("/settings", data={"mode": other}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("saved=unsaved")
    page = c.get("/settings?saved=unsaved").text
    assert "settings_unsaved_marker" in page and "NOT stored" in page
    live.hand_back = True
    r = c.post("/settings", data={"mode": other}, follow_redirects=False)
    assert r.headers["location"].endswith("saved=ok")


def test_a_reset_the_database_did_not_store_says_so(live):
    c = _owner()
    live.hand_back = False
    r = c.post("/settings/reset", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("saved=reset_unsaved")
    assert "settings_unsaved_marker" in c.get("/settings?saved=reset_unsaved").text
    live.hand_back = True
    r = c.post("/settings/reset", follow_redirects=False)
    assert r.headers["location"].endswith("saved=reset")


def test_the_den_13_draft_says_stored_only_when_handed_back(live):
    from web import valuation_chain_view as cv
    assert cv.save_assumptions({}) is True
    live.hand_back = False
    assert cv.save_assumptions({}) is False
    o = _owner()
    r = o.post("/den/valuation/assumptions", data={}, follow_redirects=False)
    assert r.status_code == 303 and "fa=memory" in r.headers["location"]
    live.hand_back = True
    r = o.post("/den/valuation/assumptions", data={}, follow_redirects=False)
    assert "fa=saved" in r.headers["location"]
    page = o.get("/den?fa=memory#formulas").text
    assert "den_formulas_memory_marker" in page


def test_the_den_11_target_says_stored_only_when_handed_back(live):
    from datetime import date
    from web import valuation_view as vv
    entry = {"ticker": "TCS.NS", "target": 4200.0, "asof": date(2026, 5, 1).isoformat(),
             "basis": "typed", "ts": "x"}
    assert vv.save_target(entry, {}) == (True, "")
    live.hand_back = False
    assert vv.save_target(entry, {}) == (True, "memory")
    o = _owner()
    page = o.get("/den?val=memory#valuation").text
    assert "den_valuation_memory_marker" in page
    # review 22 Dec: the ROUTE says so too (the notice is the point of the row)
    live.hand_back = True
    from web.routes import den_routes  # noqa: F401  (the route under test)
    form = {"ticker": "tcs", "target": "4000", "asof": "2025-06-02", "basis": "typed",
            "rate_now": "7.2", "erp": "5", "growth": "8", "infl_shift": "0"}
    import web.valuation_view as _vv
    orig = _vv.ensure_sector_depth
    _vv.ensure_sector_depth = lambda asof: {}          # no store read, no network
    try:
        live.hand_back = False
        r = o.post("/den/valuation", data=form, follow_redirects=False)
        assert r.status_code == 303 and "val=memory" in r.headers["location"]
        live.hand_back = True
        r = o.post("/den/valuation", data=form, follow_redirects=False)
        assert r.status_code == 303 and "val=saved" in r.headers["location"]
    finally:
        _vv.ensure_sector_depth = orig


def test_the_fixture_leaves_no_den_copy_behind():
    """Runs right after the Den 11 test above, which stores a TCS.NS target in
    the process-wide copy: the fixture must have emptied it (review 22 Dec)."""
    from web import valuation_chain_view as cv
    from web import valuation_view as vv
    assert vv.LAST["targets"] == {} and vv.LAST["assumptions"] == {} and cv.LAST_ASSUMPTIONS == {}


# ---- review 22 Dec (two lenses, a skeptic per lens, a critic) ----

def test_saving_again_after_an_unstored_universe_edit_writes_the_list(live):
    """The red notice says "save again once the database is back". The box then
    shows the list in use, unchanged - and that branch wrote every field but the
    list, answered "saved", and the next restart put the older list back."""
    cfg = state.cfg()
    before = list(cfg.custom_universe)
    assert len(before) > 3
    edited = before[:-1]                                  # one name fewer, all known names
    box = " ".join(n.replace(".NS", "") for n in edited)
    c = _owner()
    live.hand_back = False                                # the database does not store the edit
    r = c.post("/settings", data={"custom_universe": box}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("saved=unsaved")
    assert list(state.cfg().custom_universe) == edited    # in use for this run
    live.docs.clear()                                     # nothing landed
    live.hand_back = True                                 # the database is back: save again
    r = c.post("/settings", data={"custom_universe": box}, follow_redirects=False)
    assert r.headers["location"].endswith("saved=ok")
    assert live.docs["default"]["custom_universe"] == edited


def test_a_stored_nan_reads_back_as_stored(monkeypatch, live):
    nan = float("nan")
    assert sr._settings_stored({"a": nan, "po": {"swing": {"x": nan}}, "u": [nan, 1.0]}) is True
    monkeypatch.setattr(db, "load_settings", lambda doc_id="default": {"a": 2.0})
    assert sr._settings_stored({"a": nan}) is False       # NaN does not match another number
    monkeypatch.setattr(db, "load_settings", lambda doc_id="default": {})
    assert sr._settings_stored({"a": nan}) is False       # nor a key that is not there


def test_a_den_13_clear_the_database_refused_says_so(live):
    from web import valuation_chain_view as cv
    o = _owner()
    live.docs[cv.ASSUMPTIONS_DOC_ID] = {"values": {"range.long_run_growth_pct": 7.0}}
    live.refuse = True                                    # reads, refuses the write
    assert cv.clear_assumptions() is False
    r = o.post("/den/valuation/assumptions/clear", follow_redirects=False)
    assert r.status_code == 303 and "fa=clear_memory" in r.headers["location"]
    assert "den_formulas_clear_memory_marker" in o.get("/den?fa=clear_memory#formulas").text
    live.refuse = False
    r = o.post("/den/valuation/assumptions/clear", follow_redirects=False)
    assert "fa=cleared" in r.headers["location"]
    assert live.docs[cv.ASSUMPTIONS_DOC_ID]["values"] == {}
    assert "den_formulas_clear_memory_marker" not in o.get("/den?fa=cleared#formulas").text


def test_a_den_11_removal_the_database_refused_says_so(live):
    from web import valuation_view as vv
    o = _owner()
    card = {"TCS.NS": {"ticker": "TCS.NS", "target": 4200.0, "asof": "2026-05-01",
                       "basis": "typed", "ts": "x"}}
    live.docs[vv.DOC_ID] = {"targets": dict(card), "assumptions": {}}
    live.refuse = True
    assert vv.clear_target("TCS.NS") is False
    r = o.post("/den/valuation/clear", data={"ticker": "TCS.NS"}, follow_redirects=False)
    assert r.status_code == 303 and "val=clear_memory" in r.headers["location"]
    assert "den_valuation_clear_memory_marker" in o.get("/den?val=clear_memory#valuation").text
    assert "TCS.NS" in live.docs[vv.DOC_ID]["targets"]    # still stored
    live.refuse = False
    r = o.post("/den/valuation/clear", data={"ticker": "TCS.NS"}, follow_redirects=False)
    assert "val=cleared" in r.headers["location"]
    assert live.docs[vv.DOC_ID]["targets"] == {}
    # a card that was never stored and an empty card are the same state
    live.docs.pop(vv.DOC_ID)
    live.refuse = True
    assert vv.clear_target("TCS.NS") is True


def test_a_refused_den_write_with_an_older_copy_stored_is_not_stored(live):
    """The fault's real shape (the September quota): the database reads fine and
    refuses the write, so the read-back hands back the OLDER draft / card."""
    from web import valuation_chain_view as cv
    from web import valuation_view as vv
    o = _owner()
    key = "range.long_run_growth_pct"
    live.docs[cv.ASSUMPTIONS_DOC_ID] = {"values": {key: 7.5}}
    live.refuse = True
    assert cv.save_assumptions({key: 9.0}) is False       # 7.5 came back, not 9.0
    r = o.post("/den/valuation/assumptions", data={key: "9"}, follow_redirects=False)
    assert r.status_code == 303 and "fa=memory" in r.headers["location"]
    older = {"INFY.NS": {"ticker": "INFY.NS", "target": 1500.0, "asof": "2026-05-01",
                         "basis": "typed", "ts": "x"}}
    live.docs[vv.DOC_ID] = {"targets": dict(older), "assumptions": {}}
    entry = {"ticker": "TCS.NS", "target": 4200.0, "asof": "2026-05-01", "basis": "typed", "ts": "y"}
    assert vv.save_target(entry, {}) == (True, "memory")  # the card came back without TCS
    assert list(live.docs[vv.DOC_ID]["targets"]) == ["INFY.NS"]
    live.refuse = False
    assert vv.save_target(entry, {}) == (True, "")
    assert cv.save_assumptions({key: 9.0}) is True


def test_a_nan_or_inf_target_is_refused(live):
    from web import valuation_view as vv
    for bad in ("nan", "inf", "-inf", "NaN"):
        entry, _assumptions, err = vv.parse_form({"ticker": "tcs", "target": bad, "asof": "2026-05-01"})
        assert entry is None and "number above zero" in err, bad
    entry, assumptions, err = vv.parse_form({"ticker": "tcs", "target": "4,200", "asof": "2026-05-01",
                                             "rate_now": "nan", "erp": "5"})
    assert err == "" and entry["target"] == 4200.0
    assert "rate_now" not in assumptions and assumptions.get("erp") == 5.0   # a NaN box reads as blank
    o = _owner()
    r = o.post("/den/valuation", data={"ticker": "tcs", "target": "nan", "asof": "2026-05-01"},
               follow_redirects=False)
    assert r.status_code == 303 and "val=invalid" in r.headers["location"]
    assert vv.DOC_ID not in live.docs

