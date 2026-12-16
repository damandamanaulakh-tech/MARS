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
        self.docs, self.hand_back = {}, hand_back

    def save(self, overrides, doc_id="default"):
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
    mode = state.cfg().mode
    yield st
    state.cfg().mode = mode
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
