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
        self.docs, self.hand_back, self.refuse, self.fail_read = {}, hand_back, False, False

    def save(self, overrides, doc_id="default"):
        if self.refuse:                         # a database that reads but refuses writes (quota)
            return False
        self.docs.setdefault(doc_id, {}).update(overrides)
        return True

    def load(self, doc_id="default"):
        import json                             # as Mongo hands it back: tuples become lists
        return json.loads(json.dumps(self.docs.get(doc_id, {}))) if self.hand_back else {}

    def load_strict(self, doc_id="default"):
        if self.fail_read:                      # the read itself fails (link down, not authorised)
            raise RuntimeError("settings_unavailable")
        return self.load(doc_id)


@pytest.fixture()
def live(monkeypatch):
    """The live app's shape: a database is configured. The book's own save is
    stubbed (a refused book save would pause buying for later tests)."""
    st = _Store()
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "save_settings", st.save)
    monkeypatch.setattr(db, "load_settings", st.load)
    monkeypatch.setattr(db, "load_settings_strict", st.load_strict)
    monkeypatch.setattr(state.portfolio(), "save", lambda *a, **k: True)
    from web import valuation_chain_view as cv
    from web import valuation_view as vv
    mode, universe = state.cfg().mode, state.cfg().custom_universe
    unsaved = state.UNIVERSE_UNSAVED["on"]
    state.UNIVERSE_UNSAVED["on"] = False
    yield st
    state.UNIVERSE_UNSAVED["on"] = unsaved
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
    assert "settings_unsaved_marker" in page and "NOT confirmed as stored" in page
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


# ---- second review, 22 Dec (a reviewer, a skeptic) ----

def test_an_unchanged_box_is_not_written_unless_the_list_in_use_is_known_unstored(live):
    """A start-up that could not read the stored settings runs on the code
    default list. Saving any other field then must NOT write that default over
    the stored weekly list (the review-1 fix did)."""
    cfg = state.cfg()
    in_use = list(cfg.custom_universe)
    weekly = in_use[:-2] + ["ZZWEEKLYA.NS", "ZZWEEKLYB.NS"]     # what the database holds
    live.docs["default"] = {"custom_universe": list(weekly)}
    box = " ".join(n.replace(".NS", "") for n in in_use)
    c = _owner()
    r = c.post("/settings", data={"custom_universe": box}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("saved=ok")
    assert live.docs["default"]["custom_universe"] == weekly   # the stored list is left alone
    assert state.UNIVERSE_UNSAVED["on"] is False
    # once the list in use IS known to be unstored, the same save writes it
    state.UNIVERSE_UNSAVED["on"] = True
    r = c.post("/settings", data={"custom_universe": box}, follow_redirects=False)
    assert r.headers["location"].endswith("saved=ok")
    assert live.docs["default"]["custom_universe"] == in_use
    assert state.UNIVERSE_UNSAVED["on"] is False                # confirmed stored: cleared


def test_the_unstored_mark_follows_the_scan_list_only(live):
    in_use = list(state.cfg().custom_universe)
    live.hand_back = False
    assert sr._settings_stored({"mode": "swing"}) is False
    assert state.UNIVERSE_UNSAVED["on"] is False                # another key says nothing about the list
    assert sr._settings_stored({"custom_universe": in_use}) is False
    assert state.UNIVERSE_UNSAVED["on"] is True
    live.hand_back = True
    assert sr._settings_stored({"mode": "swing"}) is True
    assert state.UNIVERSE_UNSAVED["on"] is True                 # still unstored
    assert sr._settings_stored({"custom_universe": in_use}) is True
    assert state.UNIVERSE_UNSAVED["on"] is False


def test_a_save_never_stores_a_list_the_weekly_rebuild_has_just_replaced(live):
    """Third review: a Settings save and the weekly rebuild at the same moment.
    The save read list U (box unchanged, list marked unstored); the rebuild then
    put P in use and stored it. The save must not write U over P - the other
    fields are still saved."""
    cfg = state.cfg()
    older = list(cfg.custom_universe)
    rebuilt = older[:-1] + ["ZZREBUILT.NS"]
    cfg.custom_universe = tuple(rebuilt)                        # the rebuild landed in between ...
    live.docs["default"] = {"custom_universe": list(rebuilt)}   # ... and stored its list
    assert sr._settings_stored({"custom_universe": older, "kelly_ic": 0.05}) is True
    assert live.docs["default"] == {"custom_universe": rebuilt, "kelly_ic": 0.05}
    assert state.UNIVERSE_UNSAVED["on"] is False                # the rebuild's own mark is left alone
    assert sr._settings_stored({"custom_universe": older}) is True      # nothing else to write: nothing written
    assert live.docs["default"]["custom_universe"] == rebuilt
    # and a refused write of the other fields is still "not stored"
    live.refuse = True
    assert sr._settings_stored({"custom_universe": older, "kelly_ic": 0.07}) is False


def test_the_list_is_stored_under_the_lock_the_rebuild_holds(live, monkeypatch):
    in_use = list(state.cfg().custom_universe)
    held = []
    real = sr._settings_handed_back
    monkeypatch.setattr(sr, "_settings_handed_back",
                        lambda o: (held.append(state.UNIVERSE_LOCK.locked()), real(o))[1])
    assert sr._settings_stored({"custom_universe": in_use}) is True
    assert sr._settings_stored({"mode": "swing"}) is True
    assert held == [True, False] and not state.UNIVERSE_LOCK.locked()   # only the list needs the lock
    # a rebuild still storing its list (a stalled database): nothing is written, the screen says so
    monkeypatch.setattr(sr, "UNIVERSE_LOCK_WAIT_S", 0.05)
    before = dict(live.docs.get("default", {}))
    with state.UNIVERSE_LOCK:
        assert sr._settings_stored({"custom_universe": in_use, "kelly_ic": 0.09}) is False
    assert live.docs.get("default", {}) == before and state.UNIVERSE_UNSAVED["on"] is True
    assert not state.UNIVERSE_LOCK.locked()


def test_a_weekly_rebuild_the_database_did_not_take_marks_the_list_unstored(monkeypatch):
    from web import scheduler

    def _doc(ticker, close, vol, bars=20):
        return {"ticker": ticker,
                "candles": [["2026-08-01", close, close, close, close, vol] for _ in range(bars)]}
    answer, held = {"ok": False}, []
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    monkeypatch.setattr(db, "save_settings",
                        lambda d, doc_id="default": (held.append(state.UNIVERSE_LOCK.locked()), answer["ok"])[1])
    monkeypatch.setattr("web.scheduler._listed_now", lambda: set())       # made-up tickers: row D13 has its own tests
    monkeypatch.setattr(db, "history_tails", lambda rows: [_doc("BIG.NS", 500.0, 1_000_000),
                                                           _doc("MID.NS", 200.0, 1_000_000)])
    monkeypatch.setattr(state.portfolio(), "save", lambda *a, **k: True)
    cfg, p = state.cfg(), state.portfolio()
    old, batch, ledger, n0 = cfg.custom_universe, p.universe_batch, list(p.universe_ledger), len(p.decision_journal)
    was = state.UNIVERSE_UNSAVED["on"]
    try:
        state.UNIVERSE_UNSAVED["on"] = False
        scheduler.refresh_liquid_universe("test")
        assert state.UNIVERSE_UNSAVED["on"] is True             # refused: the list in use is ahead
        assert held == [True] and not state.UNIVERSE_LOCK.locked()     # stored under the shared lock
        answer["ok"] = True
        scheduler.refresh_liquid_universe("test")
        assert state.UNIVERSE_UNSAVED["on"] is False            # taken: nothing left to write
        # a run with no database configured says nothing either way
        monkeypatch.setattr(db, "mongo_expected", lambda: False)
        answer["ok"] = False                                    # what save_settings answers with no database
        scheduler.refresh_liquid_universe("test")
        assert state.UNIVERSE_UNSAVED["on"] is False            # not marked: there is nothing to be ahead of
        state.UNIVERSE_UNSAVED["on"] = True
        answer["ok"] = True
        scheduler.refresh_liquid_universe("test")
        assert state.UNIVERSE_UNSAVED["on"] is True             # and not cleared either
    finally:
        state.UNIVERSE_UNSAVED["on"] = was
        cfg.custom_universe, p.universe_batch = old, batch
        p.universe_ledger[:] = ledger
        del p.decision_journal[n0:]


def test_a_failed_read_is_never_a_cleared_or_stored_answer(live):
    """load_settings hands back {} for a failed read. An empty hand-back read
    as "cleared" (Den 13, and Den 11 with one target) while nothing was
    written and the database kept the old copy."""
    from web import valuation_chain_view as cv
    from web import valuation_view as vv
    key = "range.long_run_growth_pct"
    live.docs[cv.ASSUMPTIONS_DOC_ID] = {"values": {key: 7.5}}
    live.docs[vv.DOC_ID] = {"targets": {"TCS.NS": {"ticker": "TCS.NS", "target": 4200.0,
                                                   "asof": "2026-05-01", "basis": "typed", "ts": "x"}},
                            "assumptions": {}}
    live.refuse = live.fail_read = True                    # write refused AND the read fails
    live.hand_back = False                                 # the lenient reader hands back {}
    assert cv.clear_assumptions() is False
    vv.LAST["targets"] = dict(live.docs[vv.DOC_ID]["targets"])
    assert vv.clear_target("TCS.NS") is False
    assert cv.save_assumptions({key: 9.0}) is False
    o = _owner()
    r = o.post("/den/valuation/assumptions/clear", follow_redirects=False)
    assert "fa=clear_memory" in r.headers["location"]
    # the Settings read-back: a key that did not come back is not stored, None included
    assert sr._settings_stored({"a": None}) is False
    live.hand_back, live.refuse, live.fail_read = True, False, False
    assert sr._settings_stored({"a": None}) is True

