"""Row S10 part 1b (OWN-DDHOLD-01), owner 21 Dec 2026 "Hold both steps off":
the drawdown ladder's -15% and -20% sell steps are held off ONCE, at start-up,
on the live app - the same pattern as the daily -2% order (row S10 part 1).

Pinned: stored and read back before the marker; never again after the marker
(the owner's own Settings edit governs); a run with no database configured is
untouched; on the live app with the database down or not handing the value
back the order holds for the run and is retried; only that one field changes;
the real start-up calls it; a factory reset keeps it; /healthz, the Den and
the Risk page say the steps are held off; the Den's algo settings show the switch.
"""
from __future__ import annotations

from dataclasses import asdict

import pytest
from fastapi.testclient import TestClient

from trading.config import Config
from trading.paper import Portfolio
from web import auth as auth_mod
from web import db, state
from web.main import app

ACTION = "DRAWDOWN_DEEP_STEPS_HELD"
FIELD = "drawdown_deep_steps_enabled"


class _Store:
    def __init__(self, hand_back=True):
        self.docs = {"default": {}, "migrations": {}}
        self.hand_back = hand_back

    def save(self, overrides, doc_id="default"):
        self.docs.setdefault(doc_id, {}).update(overrides)

    def load(self, doc_id="default"):
        if doc_id == "default" and not self.hand_back:
            return {}
        return dict(self.docs.get(doc_id, {}))


def _boot_store(monkeypatch, **kw):
    st = _Store(**kw)
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "save_settings", st.save)
    monkeypatch.setattr(db, "load_settings", st.load)
    monkeypatch.setattr(db, "load_settings_strict", st.load)
    return st


def _owner() -> TestClient:
    c = TestClient(app)
    r = c.post("/login", data={"email": "owner@sourceborn.in",
                               "password": auth_mod._SEEDED_PWD},
               follow_redirects=False)
    assert r.status_code == 303
    return c


@pytest.fixture(autouse=True)
def _back_on():
    yield
    setattr(state.cfg(), FIELD, True)


def test_the_order_holds_the_steps_off_once_and_never_again(monkeypatch):
    st = _boot_store(monkeypatch)
    cfg = Config()
    book = Portfolio.fresh(cfg)
    assert state._migrate_drawdown_deep_steps_off(cfg, book) is True
    assert getattr(cfg, FIELD) is False
    assert st.docs["default"] == {FIELD: False}
    assert st.docs["migrations"] == {state.DRAWDOWN_DEEP_OFF_MARKER: True}
    line = book.decision_journal[-1]
    assert line["action"] == ACTION and (line["from"], line["to"]) == (True, False)
    assert "applied once at start-up" in line["source"]
    setattr(cfg, FIELD, True)                        # the owner switches them back
    st.save({FIELD: True})
    n = len(book.decision_journal)
    assert state._migrate_drawdown_deep_steps_off(cfg, book) is False
    assert getattr(cfg, FIELD) is True and st.docs["default"][FIELD] is True
    assert len(book.decision_journal) == n


def test_the_order_changes_only_that_one_field(monkeypatch):
    _boot_store(monkeypatch)
    cfg = Config()
    before = asdict(cfg)
    state._migrate_drawdown_deep_steps_off(cfg, Portfolio.fresh(cfg))
    after = asdict(cfg)
    assert {k for k in before if before[k] != after[k]} == {FIELD}


def test_already_off_stores_the_marker_and_writes_no_line(monkeypatch):
    st = _boot_store(monkeypatch)
    cfg = Config()
    setattr(cfg, FIELD, False)
    book = Portfolio.fresh(cfg)
    assert state._migrate_drawdown_deep_steps_off(cfg, book) is False
    assert st.docs["migrations"] == {state.DRAWDOWN_DEEP_OFF_MARKER: True}
    assert book.decision_journal == []


def test_a_run_with_no_database_configured_is_untouched(monkeypatch):
    cfg = Config()
    book = Portfolio.fresh(cfg)
    monkeypatch.setattr(db, "is_connected", lambda: False)
    monkeypatch.setattr(db, "mongo_expected", lambda: False)
    assert state._migrate_drawdown_deep_steps_off(cfg, book) is False
    assert getattr(cfg, FIELD) is True and book.decision_journal == []


def test_on_the_live_app_the_order_holds_for_the_run_and_is_retried(monkeypatch):
    cfg = Config()
    book = Portfolio.fresh(cfg)
    monkeypatch.setattr(db, "is_connected", lambda: False)
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    assert state._migrate_drawdown_deep_steps_off(cfg, book) is False
    assert getattr(cfg, FIELD) is False and book.decision_journal == []
    setattr(cfg, FIELD, True)
    st = _boot_store(monkeypatch, hand_back=False)
    assert state._migrate_drawdown_deep_steps_off(cfg, book) is False
    assert getattr(cfg, FIELD) is False and st.docs["migrations"] == {}
    setattr(cfg, FIELD, True)
    st.hand_back = True
    assert state._migrate_drawdown_deep_steps_off(cfg, book) is True
    assert st.docs["migrations"] == {state.DRAWDOWN_DEEP_OFF_MARKER: True}
    assert book.decision_journal[-1]["action"] == ACTION


def test_a_failed_marker_read_holds_off_for_the_run_and_writes_nothing(monkeypatch):
    st = _boot_store(monkeypatch)
    st.docs["migrations"] = {state.DRAWDOWN_DEEP_OFF_MARKER: True}
    st.docs["default"] = {FIELD: True}               # the owner's later choice

    def boom(doc_id="default"):
        raise RuntimeError("settings read timed out")
    monkeypatch.setattr(db, "load_settings_strict", boom)
    cfg = Config()
    book = Portfolio.fresh(cfg)
    assert state._migrate_drawdown_deep_steps_off(cfg, book) is False
    assert getattr(cfg, FIELD) is False              # off for this run only
    assert st.docs["default"] == {FIELD: True}       # nothing stored over it
    assert book.decision_journal == []


def test_after_the_marker_only_a_stored_true_brings_the_steps_back(monkeypatch):
    st = _boot_store(monkeypatch)
    st.docs["migrations"] = {state.DRAWDOWN_DEEP_OFF_MARKER: True}
    cfg = Config()
    book = Portfolio.fresh(cfg)
    st.docs["default"] = {FIELD: False}
    state._migrate_drawdown_deep_steps_off(cfg, book)
    assert getattr(cfg, FIELD) is False
    setattr(cfg, FIELD, True)
    st.docs["default"] = {}                          # key missing
    state._migrate_drawdown_deep_steps_off(cfg, book)
    assert getattr(cfg, FIELD) is False
    setattr(cfg, FIELD, True)
    st.docs["default"] = {FIELD: True}               # the owner switched them back
    state._migrate_drawdown_deep_steps_off(cfg, book)
    assert getattr(cfg, FIELD) is True
    real_strict = db.load_settings_strict

    def strict(doc_id="default"):
        if doc_id == "default":
            raise RuntimeError("settings read timed out")
        return real_strict(doc_id)
    monkeypatch.setattr(db, "load_settings_strict", strict)
    state._migrate_drawdown_deep_steps_off(cfg, book)
    assert getattr(cfg, FIELD) is False
    assert book.decision_journal == []


def test_the_real_start_up_runs_the_step(monkeypatch):
    calls = []
    real = state._migrate_drawdown_deep_steps_off

    def spy(cfg, p):
        calls.append(cfg)
        return real(cfg, p)
    monkeypatch.setattr(state, "_migrate_drawdown_deep_steps_off", spy)
    monkeypatch.setattr(state, "_CFG", None)
    monkeypatch.setattr(state, "_PORTFOLIO", None)
    monkeypatch.setattr(state, "_ENGINE", None)
    state._bootstrap()
    assert len(calls) == 1


def test_reset_to_defaults_leaves_the_switch_as_it_is():
    from web.routes import settings_routes as sr
    assert FIELD in sr.RESET_KEEPS
    setattr(state.cfg(), FIELD, False)
    o = _owner()
    r = o.post("/settings/reset", follow_redirects=False)
    assert r.status_code == 303
    assert getattr(state.cfg(), FIELD) is False


def test_the_den_algo_settings_show_the_switch():
    """The Risk switches live in MARS Den section 9 (algo settings), beside
    'Daily Kill Switch On'."""
    from web.routes import settings_routes as sr
    assert FIELD in [row[0] for row in sr.EDITABLE_FIELDS]
    page = _owner().get("/den").text
    assert "Drawdown -15/-20% Sell Steps On" in page and "Daily Kill Switch On" in page


def test_health_den_and_risk_page_say_the_steps_are_held_off():
    c = TestClient(app)
    assert c.get("/healthz").json()["drawdown_deep_steps"] is True
    o = _owner()
    den = o.get("/den").text
    assert "den_ladder_marker" in den and "den_ladder_held_marker" not in den
    risk = o.get("/risk").text
    j = risk.index("risk_ladder_marker")
    assert "HELD OFF" not in risk[j:j + 300] and "-15% mostly cash" in risk[j:j + 300]
    setattr(state.cfg(), FIELD, False)
    assert c.get("/healthz").json()["drawdown_deep_steps"] is False
    den = o.get("/den").text
    assert den.count("den_ladder_held_marker") == 2        # -15% and -20%, not the milder steps
    risk = o.get("/risk").text
    j = risk.index("risk_ladder_marker")
    assert "HELD OFF" in risk[j:j + 300]


def test_an_owner_switch_back_stored_before_the_order_could_be_stored_stands(monkeypatch):
    """Critic, 21 Dec: boot 1 had no database (held in memory only); the owner
    then switched the steps back on, stored as True. Boot 2 must not overwrite
    that later choice."""
    st = _boot_store(monkeypatch)
    st.docs["default"] = {FIELD: True}
    cfg = Config()
    book = Portfolio.fresh(cfg)
    assert state._migrate_drawdown_deep_steps_off(cfg, book) is False
    assert getattr(cfg, FIELD) is True and st.docs["default"] == {FIELD: True}
    assert st.docs["migrations"] == {state.DRAWDOWN_DEEP_OFF_MARKER: True}
    assert book.decision_journal == []


def test_the_daily_order_keeps_an_owner_switch_back_the_same_way(monkeypatch):
    st = _boot_store(monkeypatch)
    st.docs["default"] = {"daily_kill_switch_enabled": True}
    cfg = Config()
    book = Portfolio.fresh(cfg)
    assert state._migrate_daily_kill_off(cfg, book) is False
    assert cfg.daily_kill_switch_enabled is True
    assert st.docs["migrations"] == {state.DAILY_KILL_OFF_MARKER: True}
    state.cfg().daily_kill_switch_enabled = True


def test_a_failed_marker_read_alone_never_repeats_the_order(monkeypatch):
    """Only the marker read fails; the settings read works. The order must not
    run again (no second write, no second journal line)."""
    st = _boot_store(monkeypatch)
    st.docs["migrations"] = {state.DRAWDOWN_DEEP_OFF_MARKER: True}
    st.docs["default"] = {FIELD: False}
    real = st.load

    def strict(doc_id="default"):
        if doc_id == "migrations":
            raise RuntimeError("marker read timed out")
        return real(doc_id)
    monkeypatch.setattr(db, "load_settings_strict", strict)
    cfg = Config()
    book = Portfolio.fresh(cfg)
    assert state._migrate_drawdown_deep_steps_off(cfg, book) is False
    assert getattr(cfg, FIELD) is False and book.decision_journal == []


def test_the_set_aside_deep_cut_survives_the_database_round_trip(tmp_path, monkeypatch):
    """Review round 3: the unfinished -15%/-20% cut set aside while the steps
    are held lives in the same Mongo book document, so a restart keeps it."""
    from copy import deepcopy
    from trading.tests.test_drawdown_deep_hold_2026_12_21 import book as deep_book, run as deep_run
    monkeypatch.setattr(db, "closed_history_policy", lambda: {})
    state._patch_portfolio_save_to_mirror_mongo()
    monkeypatch.setattr(db, "is_connected", lambda: True)
    stored = {}

    def save(doc):
        stored.update(deepcopy(doc))
        return True
    monkeypatch.setattr(db, "save_portfolio", save)
    e = deep_book(tmp_path, count=40, drawdown=.16, held=False)
    deep_run(e, quoted=list(e.portfolio.positions)[:10])
    e.cfg.drawdown_deep_steps_enabled = False
    deep_run(e, allowed=False)
    assert e.portfolio.save() is True
    assert stored["dd_cut_dormant"]["level"] == "mostly_cash"
    restored = Portfolio.fresh(e.cfg)
    state._hydrate_portfolio_from_mongo(restored, stored)
    assert restored.dd_cut_dormant == e.portfolio.dd_cut_dormant
    state._hydrate_portfolio_from_mongo(restored, {"cash": 1000.})     # an old document invents nothing
    assert restored.dd_cut_dormant == {}
