"""OWNER REQUEST 2026-12-01 - "give me a single click on dashboard".

The Intraday buying switch (cfg.intraday_entries_enabled, 2026-11-30) was a
number box in MARS Den section 9. The owner asked for one tap on the
Dashboard instead. Pinned here, on the real pages and the real route:

  * the Dashboard shows the state and ONE button that asks for the other one;
  * a tap changes the flag on the very config object the engine reads, and
    the next page says what it did;
  * a tap for the state the switch is already in changes nothing;
  * "saved" is said only when the database hands the value back - a switch
    that would be forgotten at a restart says so;
  * it works while a scan holds the mode lock (the mode switch answers
    "busy" there - a stop-buying switch must not);
  * it is not a trade, so the market-hours gate does not apply;
  * a viewer or a stranger cannot use it.

The engine half - an Intraday pass with the flag off opens nothing and lists
each pick as shown-not-bought - is trading/tests/
test_owner_bars_and_intraday_switch_2026_11_30.py.
"""
from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from web import auth as auth_mod
from web import db, state
from web.main import app
from web.routes import dashboard as dash
from web.routes import settings_routes as sr

ACTION = "INTRADAY_ENTRIES_SWITCH"


def _owner() -> TestClient:
    c = TestClient(app)
    r = c.post("/login", data={"email": "owner@sourceborn.in",
                               "password": auth_mod._SEEDED_PWD},
               follow_redirects=False)
    assert r.status_code == 303
    return c


def _lines():
    return [e for e in state.portfolio().decision_journal
            if e.get("action") == ACTION]


@pytest.fixture(autouse=True)
def _switch_back_on():
    """The app book and config are shared by every web test: leave the
    switch ON and take this file's own journal lines back out."""
    state.cfg().intraday_entries_enabled = True
    before = len(_lines())
    yield
    state.cfg().intraday_entries_enabled = True
    p = state.portfolio()
    mine = _lines()[before:]
    if mine:
        ids = {id(e) for e in mine}
        p.decision_journal[:] = [e for e in p.decision_journal
                                 if id(e) not in ids]
        p.save()


def _tap(c, entries):
    r = c.post("/settings/intraday-entries", data={"entries": entries},
               follow_redirects=False)
    assert r.status_code == 303
    return r.headers["location"]


# ------------------------------------------------------------- what is shown
def test_the_dashboard_shows_buying_on_with_one_button_that_asks_for_off():
    r = _owner().get("/")
    assert r.status_code == 200
    html = r.text
    assert html.count('data-intraday-switch-form="1"') == 1
    assert 'data-intraday-switch="on"' in html
    assert "INTRADAY BUYING: ON" in html and "tap to stop" in html
    i = html.index('data-intraday-switch-form="1"')
    form = html[i:html.index("</form>", i)]
    assert 'action="/settings/intraday-entries"' in html[i - 120:i + 40]
    assert 'name="entries" value="off"' in form
    assert 'value="on"' not in form
    # one tap, no confirm box in the way
    assert "confirm(" not in html[i - 200:i + len(form)]
    # the label must be able to wrap on a phone
    assert "whitespace-nowrap" not in form
    # nothing was tapped: no notice, no OFF tag
    assert "data-intraday-notice" not in html
    assert "data-intraday-off-tag" not in html


def test_one_tap_stops_buying_and_the_engine_reads_the_same_flag():
    c = _owner()
    before = len(_lines())
    where = _tap(c, "off")
    # no database in the test run: the switch holds, and says it is unsaved
    assert where == "/?intraday=off_not_saved"
    assert state.cfg().intraday_entries_enabled is False
    # the engine reads this very object - no rebuild, no copy
    assert state.engine().cfg is state.cfg()
    assert state.engine().cfg.intraday_entries_enabled is False
    line = _lines()[-1]
    assert len(_lines()) == before + 1
    assert (line["from"], line["to"], line["source"]) == (True, False, "dashboard")
    assert line["settings_saved"] is False
    assert "opens no position" in line["why"] and "forgotten at a restart" in line["why"]

    html = c.get(where).text
    assert 'data-intraday-notice="off_not_saved"' in html
    assert "Intraday buying is OFF" in html
    assert "did NOT confirm the setting" in html
    assert 'data-intraday-switch="off"' in html
    assert "INTRADAY BUYING: OFF" in html and "tap to resume" in html
    i = html.index('data-intraday-switch-form="1"')
    form = html[i:html.index("</form>", i)]
    assert 'name="entries" value="on"' in form and 'value="off"' not in form
    # the fund table's Intraday row carries the state too, and only that row
    assert html.count('data-intraday-off-tag="1"') == 1
    j = html.index('data-fund-segment="intraday"')
    assert 'data-intraday-off-tag="1"' in html[j:html.index("</tr>", j)]

    # and one tap brings it back
    where = _tap(c, "on")
    assert where == "/?intraday=on_not_saved"
    assert state.cfg().intraday_entries_enabled is True
    assert (_lines()[-1]["from"], _lines()[-1]["to"]) == (False, True)
    html = c.get(where).text
    assert 'data-intraday-switch="on"' in html
    assert "data-intraday-off-tag" not in html


def test_the_den_box_and_the_dashboard_button_are_one_switch():
    c = _owner()
    _tap(c, "off")
    rows = {f["name"]: f for g in sr._grouped().values() for f in g}
    assert rows["intraday_entries_enabled"]["value"] == 0     # the Den box reads 0
    r = c.post("/settings", data={"intraday_entries_enabled": "1"},
               follow_redirects=False)
    assert r.status_code == 303
    assert 'data-intraday-switch="on"' in c.get("/").text
    hint = [f for f in sr.EDITABLE_FIELDS if f[0] == "intraday_entries_enabled"][0][5]
    assert "ONE TAP on the Dashboard" in hint


# ------------------------------------------------------------ harmless taps
@pytest.mark.parametrize("start,entries,code", [
    (True, "on", "already_on"), (False, "off", "already_off")])
def test_a_tap_for_the_state_it_is_in_changes_nothing(start, entries, code):
    c = _owner()
    state.cfg().intraday_entries_enabled = start
    before = len(_lines())
    assert _tap(c, entries) == f"/?intraday={code}"
    assert state.cfg().intraday_entries_enabled is start
    assert len(_lines()) == before, "no change, no journal line"
    assert f'data-intraday-notice="{code}"' in c.get(f"/?intraday={code}").text


@pytest.mark.parametrize("entries", ["toggle", "", "1", "true"])
def test_a_request_that_names_neither_state_changes_nothing(entries):
    c = _owner()
    before = len(_lines())
    assert _tap(c, entries) == "/?intraday=bad_request"
    assert state.cfg().intraday_entries_enabled is True
    assert len(_lines()) == before


def test_an_unknown_notice_code_prints_no_bar():
    html = _owner().get("/?intraday=<b>anything</b>").text
    assert "data-intraday-notice" not in html
    assert "<b>anything</b>" not in html


def test_the_route_states_and_the_dashboard_notices_are_one_list():
    assert set(dash.INTRADAY_SWITCH_NOTICES) == set(sr.INTRADAY_SWITCH_STATES)


# --------------------------------------------------------------- persistence
def _fake_store(monkeypatch, *, hand_back=True, save_raises=False):
    doc = {}

    def save(overrides, doc_id="default"):
        if save_raises:
            raise RuntimeError("refused")
        doc.update(overrides)

    monkeypatch.setattr(db, "is_connected", lambda: True)
    # the route's own book save must not reach for a database that is only
    # pretended here: a refused book save is remembered process-wide and
    # would pause buying in every later test
    monkeypatch.setattr(state.portfolio(), "save", lambda *a, **k: None)
    monkeypatch.setattr(db, "save_settings", save)
    monkeypatch.setattr(db, "load_settings",
                        lambda doc_id="default": dict(doc) if hand_back else {})
    return doc


def test_saved_is_said_only_when_the_database_hands_the_value_back(monkeypatch):
    c = _owner()
    refused_before = db.LAST_WRITE_ERROR       # another test may have left one
    doc = _fake_store(monkeypatch)
    assert _tap(c, "off") == "/?intraday=off"
    # a real boolean under the app's own key - nothing else written
    assert doc == {"intraday_entries_enabled": False}
    assert doc["intraday_entries_enabled"] is False
    assert _lines()[-1]["settings_saved"] is True
    assert "forgotten at a restart" not in _lines()[-1]["why"]
    html = c.get("/?intraday=off").text
    assert 'data-intraday-notice="off"' in html
    assert "did NOT confirm" not in html
    assert _tap(c, "on") == "/?intraday=on"
    assert doc["intraday_entries_enabled"] is True
    assert db.LAST_WRITE_ERROR == refused_before, "this test must not leave a refused save behind"


@pytest.mark.parametrize("kw", [{"hand_back": False}, {"save_raises": True}])
def test_a_write_the_database_does_not_confirm_is_reported_unsaved(monkeypatch, kw):
    c = _owner()
    _fake_store(monkeypatch, **kw)
    assert _tap(c, "off") == "/?intraday=off_not_saved"
    # the switch still holds for this run - the owner asked to stop buying
    assert state.cfg().intraday_entries_enabled is False
    assert _lines()[-1]["settings_saved"] is False


def test_a_stored_off_is_applied_to_the_config_at_boot():
    """What the tap stores is what the boot door reads back."""
    from trading.config import Config
    cfg = Config()
    # the tap stores a real boolean, and it comes back as one
    assert state._coerce_override(cfg, "intraday_entries_enabled", False) is False
    assert state._coerce_override(cfg, "intraday_entries_enabled", True) is True
    # older shapes of the same switch (the Den box, a poisoned string) read
    # the same way through the engine's own test: bool(flag)
    for stored, want in ((0, False), ("0", False), (1, True), ("1", True)):
        cfg.intraday_entries_enabled = state._coerce_override(
            cfg, "intraday_entries_enabled", stored)
        assert bool(cfg.intraday_entries_enabled) is want
        cfg.intraday_entries_enabled = True


# --------------------------------------------------- when the app is working
def test_the_switch_works_while_a_scan_holds_the_mode_lock(monkeypatch):
    """The 09:20 / 14:30 rotation and every 5-minute Intraday pass hold the
    mode lock. The mode switch answers "busy" there; a stop-buying switch
    that did the same would refuse at exactly the moments the app is buying."""
    from trading.modes import MODE_LOCK
    c = _owner()
    p = state.portfolio()
    saves = []
    monkeypatch.setattr(p, "save", lambda *a, **k: saves.append(1))
    out = {}
    MODE_LOCK.acquire()                      # this thread plays the scan pass
    try:
        t = threading.Thread(target=lambda: out.update(where=_tap(c, "off")))
        t.start()
        t.join(timeout=20)
        assert not t.is_alive(), "the tap waited for the scan"
        # the mode switch, for contrast, stands down while the lock is held
        busy = c.post("/settings/mode", data={"mode": "swing"},
                      follow_redirects=False)
        assert "saved=busy" in busy.headers["location"]
    finally:
        MODE_LOCK.release()
    assert out["where"] == "/?intraday=off_not_saved"
    assert state.cfg().intraday_entries_enabled is False
    assert _lines()[-1]["to"] is False
    # the book is being worked on by the pass: this route did not save it
    assert saves == []
    # with no pass running the route saves the book itself, once
    _tap(c, "on")
    assert saves == [1]


def test_the_switch_is_not_a_trade_so_market_hours_do_not_gate_it(monkeypatch):
    from web import market_gate
    monkeypatch.delenv("SB_IGNORE_MARKET_HOURS", raising=False)
    monkeypatch.setattr(market_gate, "is_market_open", lambda *a, **k: False)
    monkeypatch.setattr(market_gate, "market_state", lambda *a, **k: "closed")
    assert market_gate.trading_blocked(state.cfg()), "the fixture must really close the market"
    c = _owner()
    assert _tap(c, "off").startswith("/?intraday=off")
    assert state.cfg().intraday_entries_enabled is False


def test_one_tap_moves_one_switch_and_leaves_the_mode_alone():
    c = _owner()
    cfg = state.cfg()
    before = (cfg.mode, cfg.ocean_enabled, cfg.measured_kelly_enabled,
              cfg.category_budgets_enabled, cfg.min_score_to_enter,
              cfg.stop_loss_pct, cfg.take_profit_pct)
    eng = state.engine()
    _tap(c, "off")
    assert state.engine() is eng, "no engine rebuild for one flag"
    assert (cfg.mode, cfg.ocean_enabled, cfg.measured_kelly_enabled,
            cfg.category_budgets_enabled, cfg.min_score_to_enter,
            cfg.stop_loss_pct, cfg.take_profit_pct) == before


# -------------------------------------------------------------- who may tap
def test_a_stranger_cannot_switch():
    c = TestClient(app)
    r = c.post("/settings/intraday-entries", data={"entries": "off"},
               follow_redirects=False)
    assert r.status_code in (303, 401, 403)
    assert state.cfg().intraday_entries_enabled is True
    assert "intraday=" not in r.headers.get("location", "")


def test_a_viewer_cannot_switch_and_sees_no_button(monkeypatch):
    monkeypatch.setitem(auth_mod.SEEDED_USERS, "viewer@sourceborn.in",
                        {"role": "viewer", "password": "v-test", "name": "Friend"})
    c = TestClient(app)
    c.post("/login", data={"email": "viewer@sourceborn.in", "password": "v-test"})
    r = c.post("/settings/intraday-entries", data={"entries": "off"},
               follow_redirects=False)
    assert r.status_code == 403
    assert state.cfg().intraday_entries_enabled is True
    assert "data-intraday-switch-form" not in c.get("/").text


# ------------------------------------------- owner order: OFF once at start-up
class _Store:
    """A settings store that remembers both documents, like the real one."""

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


def test_the_owner_order_switches_buying_off_once_and_never_again(monkeypatch):
    """1 Dec: "nothing need to change, just stop buying intraday, but scan
    the stock for that". The first boot with a database switches buying OFF;
    after that the owner's own tap governs and no later boot undoes it."""
    from trading.config import Config
    from trading.paper import Portfolio
    st = _boot_store(monkeypatch)
    cfg = Config()
    book = Portfolio.fresh(cfg)
    assert cfg.intraday_entries_enabled is True
    assert state._migrate_intraday_buying_off(cfg, book) is True
    assert cfg.intraday_entries_enabled is False
    assert st.docs["default"] == {"intraday_entries_enabled": False}
    assert st.docs["migrations"] == {state.INTRADAY_OFF_MARKER: True}
    line = book.decision_journal[-1]
    assert line["action"] == ACTION and (line["from"], line["to"]) == (True, False)
    assert "applied once at start-up" in line["source"]
    # the owner taps it back on; the next boot leaves it alone
    cfg.intraday_entries_enabled = True
    st.save({"intraday_entries_enabled": True})
    n = len(book.decision_journal)
    assert state._migrate_intraday_buying_off(cfg, book) is False
    assert cfg.intraday_entries_enabled is True
    assert st.docs["default"]["intraday_entries_enabled"] is True
    assert len(book.decision_journal) == n


def test_the_order_changes_nothing_but_the_one_switch():
    """"no formula n rules which change": the default every test, replay and
    study reads is still ON, and the step touches no other field."""
    from dataclasses import asdict
    from trading.config import Config
    from trading.paper import Portfolio
    assert Config().intraday_entries_enabled is True
    cfg = Config()
    before = asdict(cfg)

    class _Mem(_Store):
        pass
    st = _Mem()
    import pytest as _pt
    mp = _pt.MonkeyPatch()
    try:
        mp.setattr(db, "is_connected", lambda: True)
        mp.setattr(db, "save_settings", st.save)
        mp.setattr(db, "load_settings", st.load)
        mp.setattr(db, "load_settings_strict", st.load)
        state._migrate_intraday_buying_off(cfg, Portfolio.fresh(cfg))
    finally:
        mp.undo()
    after = asdict(cfg)
    changed = {k for k in before if before[k] != after[k]}
    assert changed == {"intraday_entries_enabled"}


def test_a_run_with_no_database_configured_is_left_exactly_as_it_is(monkeypatch):
    """Dev, tests and the committed replays have no database at all: the
    owner's order is about the live app, and must not move what they read."""
    from trading.config import Config
    from trading.paper import Portfolio
    cfg = Config()
    book = Portfolio.fresh(cfg)
    monkeypatch.setattr(db, "is_connected", lambda: False)
    monkeypatch.setattr(db, "mongo_expected", lambda: False)
    assert state._migrate_intraday_buying_off(cfg, book) is False
    assert cfg.intraday_entries_enabled is True and book.decision_journal == []


def test_on_the_live_app_the_order_holds_for_the_run_even_with_the_database_down(monkeypatch):
    """The owner said stop buying. A database that is down at start-up, or
    does not hand the value back, must not leave buying ON: it is off for
    this run, nothing is stored, no marker, and the next start-up retries."""
    from trading.config import Config
    from trading.paper import Portfolio
    cfg = Config()
    book = Portfolio.fresh(cfg)
    monkeypatch.setattr(db, "is_connected", lambda: False)
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    assert state._migrate_intraday_buying_off(cfg, book) is False
    assert cfg.intraday_entries_enabled is False
    assert book.decision_journal == []
    # connected, but the write is not handed back: same - off, no marker
    cfg.intraday_entries_enabled = True
    st = _boot_store(monkeypatch, hand_back=False)
    assert state._migrate_intraday_buying_off(cfg, book) is False
    assert cfg.intraday_entries_enabled is False
    assert st.docs["migrations"] == {}
    # the database is back: it is stored once, with its marker and its line
    cfg.intraday_entries_enabled = True
    st.hand_back = True
    assert state._migrate_intraday_buying_off(cfg, book) is True
    assert cfg.intraday_entries_enabled is False
    assert st.docs["migrations"] == {state.INTRADAY_OFF_MARKER: True}
    assert book.decision_journal[-1]["action"] == ACTION


def test_the_health_page_says_whether_intraday_buying_is_on():
    """So "is it off?" can be answered from outside, with no login."""
    c = TestClient(app)
    assert c.get("/healthz").json()["intraday_buying"] is True
    _tap(_owner(), "off")
    assert c.get("/healthz").json()["intraday_buying"] is False


def test_the_health_page_survives_a_broken_config_read(monkeypatch):
    """This is the health-check path: a fault reading the switch must give
    None, never a 500 that fails the deploy."""
    def broken():
        raise RuntimeError("config unavailable")
    with monkeypatch.context() as m:            # undone before this file's own teardown reads the config
        m.setattr(state, "cfg", broken)
        r = TestClient(app).get("/healthz")
    assert r.status_code == 200
    assert r.json()["intraday_buying"] is None


def test_an_owner_who_already_switched_it_off_gets_no_second_line(monkeypatch):
    from trading.config import Config
    from trading.paper import Portfolio
    st = _boot_store(monkeypatch)
    cfg = Config()
    cfg.intraday_entries_enabled = False
    book = Portfolio.fresh(cfg)
    assert state._migrate_intraday_buying_off(cfg, book) is False
    assert book.decision_journal == []
    assert st.docs["migrations"] == {state.INTRADAY_OFF_MARKER: True}


def test_the_start_up_sequence_runs_the_order_after_the_book_is_loaded():
    import ast
    import inspect
    tree = ast.parse(inspect.getsource(state._bootstrap))
    assert "_migrate_intraday_buying_off(cfg, p)" in inspect.getsource(state._settle_book)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "id", "") == "_settle_book"]
    assert len(calls) == 1
    assert [a.id for a in calls[0].args] == ["_CFG", "_PORTFOLIO"]
    loads = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "attr", "") == "load_or_fresh"]
    assert loads and calls[0].lineno > min(loads)
