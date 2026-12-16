"""Row S10 part 1: the daily -2% rule is switched off ONCE, at start-up, on
the live app (owner answers of 1-3 Dec 2026: "not for whole book ever",
"New buy will not stop: remove this rule too, as well as the whole sell").

Pinned: stored and read back before the marker; never again after the
marker (the owner's own Settings edit governs); a run with no database
configured is untouched; on the live app with the database down or not
handing the value back the order holds for the run and is retried; the
step changes only that one field; the real start-up calls it; /healthz,
the Den and the Risk page say the rule is off.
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

ACTION = "DAILY_KILL_SWITCH_OFF"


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
    state.cfg().daily_kill_switch_enabled = True


def test_the_order_switches_the_rule_off_once_and_never_again(monkeypatch):
    st = _boot_store(monkeypatch)
    cfg = Config()
    book = Portfolio.fresh(cfg)
    assert state._migrate_daily_kill_off(cfg, book) is True
    assert cfg.daily_kill_switch_enabled is False
    assert st.docs["default"] == {"daily_kill_switch_enabled": False}
    assert st.docs["migrations"] == {state.DAILY_KILL_OFF_MARKER: True}
    line = book.decision_journal[-1]
    assert line["action"] == ACTION and (line["from"], line["to"]) == (True, False)
    assert "applied once at start-up" in line["source"]
    # the owner switches it back in Settings; the next boot leaves it alone
    cfg.daily_kill_switch_enabled = True
    st.save({"daily_kill_switch_enabled": True})
    n = len(book.decision_journal)
    assert state._migrate_daily_kill_off(cfg, book) is False
    assert cfg.daily_kill_switch_enabled is True
    assert st.docs["default"]["daily_kill_switch_enabled"] is True
    assert len(book.decision_journal) == n


def test_the_order_changes_only_that_one_field(monkeypatch):
    _boot_store(monkeypatch)
    cfg = Config()
    before = asdict(cfg)
    state._migrate_daily_kill_off(cfg, Portfolio.fresh(cfg))
    after = asdict(cfg)
    assert {k for k in before if before[k] != after[k]} == {"daily_kill_switch_enabled"}
    assert cfg.daily_loss_halt_pct == -0.02


def test_already_off_stores_the_marker_and_writes_no_line(monkeypatch):
    st = _boot_store(monkeypatch)
    cfg = Config()
    cfg.daily_kill_switch_enabled = False
    book = Portfolio.fresh(cfg)
    assert state._migrate_daily_kill_off(cfg, book) is False
    assert st.docs["migrations"] == {state.DAILY_KILL_OFF_MARKER: True}
    assert book.decision_journal == []


def test_a_run_with_no_database_configured_is_untouched(monkeypatch):
    cfg = Config()
    book = Portfolio.fresh(cfg)
    monkeypatch.setattr(db, "is_connected", lambda: False)
    monkeypatch.setattr(db, "mongo_expected", lambda: False)
    assert state._migrate_daily_kill_off(cfg, book) is False
    assert cfg.daily_kill_switch_enabled is True and book.decision_journal == []


def test_on_the_live_app_the_order_holds_for_the_run_and_is_retried(monkeypatch):
    cfg = Config()
    book = Portfolio.fresh(cfg)
    monkeypatch.setattr(db, "is_connected", lambda: False)
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    assert state._migrate_daily_kill_off(cfg, book) is False
    assert cfg.daily_kill_switch_enabled is False and book.decision_journal == []
    cfg.daily_kill_switch_enabled = True
    st = _boot_store(monkeypatch, hand_back=False)
    assert state._migrate_daily_kill_off(cfg, book) is False
    assert cfg.daily_kill_switch_enabled is False
    assert st.docs["migrations"] == {}
    cfg.daily_kill_switch_enabled = True
    st.hand_back = True
    assert state._migrate_daily_kill_off(cfg, book) is True
    assert st.docs["migrations"] == {state.DAILY_KILL_OFF_MARKER: True}
    assert book.decision_journal[-1]["action"] == ACTION


def test_the_real_start_up_runs_the_step(monkeypatch):
    calls = []
    real = state._migrate_daily_kill_off

    def spy(cfg, p):
        calls.append(cfg)
        return real(cfg, p)
    monkeypatch.setattr(state, "_migrate_daily_kill_off", spy)
    monkeypatch.setattr(state, "_CFG", None)
    monkeypatch.setattr(state, "_PORTFOLIO", None)
    monkeypatch.setattr(state, "_ENGINE", None)
    state._bootstrap()
    assert len(calls) == 1


def test_health_den_and_risk_page_say_the_rule_is_off():
    c = TestClient(app)
    assert c.get("/healthz").json()["daily_kill_switch"] is True
    o = _owner()
    assert "den_kill_switch_marker" in o.get("/den").text
    state.cfg().daily_kill_switch_enabled = False
    assert c.get("/healthz").json()["daily_kill_switch"] is False
    den = o.get("/den").text
    i = den.index("den_kill_switch_marker")
    assert "OFF" in den[i:i + 300]
    risk = o.get("/risk").text
    j = risk.index("risk_kill_switch_marker")
    assert "OFF" in risk[j:j + 200]
    state.cfg().daily_kill_switch_enabled = True
    risk = o.get("/risk").text
    j = risk.index("risk_kill_switch_marker")
    assert "OFF" not in risk[j:j + 200] and "-2.0%" in risk[j:j + 200]


def test_a_failed_marker_read_holds_off_for_the_run_and_writes_nothing(monkeypatch):
    """Review 16 Dec: the marker is read strictly. After the owner switched the
    rule back on, one failed read must not store OFF over that choice."""
    st = _boot_store(monkeypatch)
    st.docs["migrations"] = {state.DAILY_KILL_OFF_MARKER: True}
    st.docs["default"] = {"daily_kill_switch_enabled": True}     # the owner's later choice
    def boom(doc_id="default"):
        raise RuntimeError("settings read timed out")
    monkeypatch.setattr(db, "load_settings_strict", boom)
    cfg = Config()
    book = Portfolio.fresh(cfg)
    assert state._migrate_daily_kill_off(cfg, book) is False
    assert cfg.daily_kill_switch_enabled is False                 # off for this run only
    assert st.docs["default"] == {"daily_kill_switch_enabled": True}   # nothing stored over it
    assert book.decision_journal == []


def test_the_step_clears_a_latch_stored_earlier_today(monkeypatch):
    _boot_store(monkeypatch)
    cfg = Config()
    book = Portfolio.fresh(cfg)
    book.risk_day_killed = True
    assert state._migrate_daily_kill_off(cfg, book) is True
    assert book.risk_day_killed is False


def test_reset_to_defaults_leaves_the_switch_as_it_is():
    """Review 16 Dec: the code default is ON only for tests and replays; a
    factory reset must not bring the retired rule back."""
    from web.routes import settings_routes as sr
    assert "daily_kill_switch_enabled" in sr.RESET_KEEPS
    state.cfg().daily_kill_switch_enabled = False
    o = _owner()
    r = o.post("/settings/reset", follow_redirects=False)
    assert r.status_code == 303
    assert state.cfg().daily_kill_switch_enabled is False


def test_why_no_buy_does_not_say_tripped_while_the_rule_is_off():
    from web import why_no_buy
    cfg = Config()
    book = Portfolio.fresh(cfg)
    book.risk_day_killed = True
    today = "2026-12-16"
    on = why_no_buy.card(book, cfg, today)
    assert any("Kill switch tripped" in x for x in on.get("book", []))
    cfg.daily_kill_switch_enabled = False
    off = why_no_buy.card(book, cfg, today)
    assert not any("Kill switch tripped" in x for x in off.get("book", []))


def test_after_the_marker_a_failed_settings_read_keeps_the_rule_off(monkeypatch):
    """Critic, 16 Dec: a restart whose first settings read fails keeps the code
    default (ON) in the config; the step must not leave it there. Only a store
    that says True outright (the owner switched it back) keeps the rule on."""
    st = _boot_store(monkeypatch)
    st.docs["migrations"] = {state.DAILY_KILL_OFF_MARKER: True}
    cfg = Config()                                   # default ON, as after a failed read
    book = Portfolio.fresh(cfg)
    st.docs["default"] = {"daily_kill_switch_enabled": False}
    assert state._migrate_daily_kill_off(cfg, book) is False
    assert cfg.daily_kill_switch_enabled is False
    cfg.daily_kill_switch_enabled = True
    st.docs["default"] = {}                          # key missing
    state._migrate_daily_kill_off(cfg, book)
    assert cfg.daily_kill_switch_enabled is False
    cfg.daily_kill_switch_enabled = True
    st.docs["default"] = {"daily_kill_switch_enabled": True}   # the owner switched it back
    state._migrate_daily_kill_off(cfg, book)
    assert cfg.daily_kill_switch_enabled is True
    real_strict = db.load_settings_strict
    def strict(doc_id="default"):
        if doc_id == "default":
            raise RuntimeError("settings read timed out")
        return real_strict(doc_id)
    monkeypatch.setattr(db, "load_settings_strict", strict)
    state._migrate_daily_kill_off(cfg, book)         # a failed read: off for the run
    assert cfg.daily_kill_switch_enabled is False
    assert book.decision_journal == []
