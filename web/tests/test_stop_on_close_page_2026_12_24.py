"""Row U18 (Shipment set 2, part 8) on the screens: the switch in the Den's
algo settings (off as shipped), what the Den, the health page, the Positions
page, the At-risk list, the risk sheet and the trade check say with it off and
on, and the rotation's own exit pass making up a close check."""
from __future__ import annotations

import contextlib
import html as _html
import re
from datetime import datetime, timedelta, timezone

import pytest
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from trading import stop_on_close as soc, stop_watch as sw
from trading.config import Config
from web import at_risk as ar
from web import exit_rule_check as erc
from web import scheduler, state
from web.main import app
from web.routes import den_routes, positions as positions_mod
from web.routes.settings_routes import EDITABLE_FIELDS, RESET_KEEPS
from web.tests.test_at_risk_list_2026_12_07 import _client, _page, _pos, _row
from web.tests.test_new_strategy_2026_12_23 import _many as _ns_many, _owner as _ns_owner, book, store  # noqa: F401
from web.tests.test_volume_gates_page_2026_11_26 import clean_settings

IST = ZoneInfo("Asia/Kolkata")


def _text(html):
    return " ".join(_html.unescape(re.sub(r"<[^>]+>", " ", html)).split())


@contextlib.contextmanager
def switch(on, close_check=False, market_open=True, unjudged=None):
    """The shared settings with the switch set, the clock questions answered
    for the page (the page asks the real clock), the engine's last finished
    stop-watch read set for the screens (`unjudged`: last close not read),
    and everything put back. A close that DECIDED is the holding's own mark
    (`_decided`)."""
    from trading import calendars
    cfg, eng = state.cfg(), state.engine()
    saved = (cfg.stop_on_close_enabled, cfg.stop_on_close_modes, soc.is_close_check)
    open_was = calendars.is_market_open
    had_read = "_stop_close_page" in eng.__dict__
    old_read = eng.__dict__.get("_stop_close_page")
    try:
        cfg.stop_on_close_enabled = on
        cfg.stop_on_close_modes = ("nifty200_momentum",)
        soc.is_close_check = lambda ist_now: close_check
        eng._trading_allowed = lambda now=None: market_open
        calendars.is_market_open = lambda *a, **k: market_open     # the page's own question (read at each call)
        now = datetime.utcnow()
        eng._stop_close_page = (None if unjudged is None else
                                {"session": sw.judged_session(now), "at": now.replace(tzinfo=timezone.utc),
                                 "on": True, "plain": {t: "last_close_not_judged" for t in unjudged}})
        yield cfg
    finally:
        cfg = state.cfg()
        cfg.stop_on_close_enabled, cfg.stop_on_close_modes, soc.is_close_check = saved
        calendars.is_market_open = open_was
        eng.__dict__.pop("_trading_allowed", None)
        if had_read:
            eng._stop_close_page = old_read
        else:
            eng.__dict__.pop("_stop_close_page", None)


def _block(html):
    return html.split("at_risk_marker", 1)[1].split("marker_legend_marker", 1)[0]


def _decided(pos, close=94.0, stop=95.0):
    """Row S5's own mark on the holding, for the session the next check judges
    on the real clock: its last close was at or under its stop."""
    day = sw.next_check_session(datetime.utcnow())
    pos.trade_evidence = {"stop_overdue": {"close_date": day.isoformat(), "close": close, "stop": stop,
                                           "stop_then": stop, "stop_now": stop}}
    return pos


# ------------------------------------------------------------- the switch

def test_the_switch_is_one_plain_row_in_the_risk_group_and_goes_back_to_off_on_a_reset():
    row = [r for r in EDITABLE_FIELDS if r[0] == "stop_on_close_enabled"]
    assert len(row) == 1 and row[0][2] == "Risk" and row[0][3] == "number" and row[0][6] is False
    assert "Stop Judged On The Day's Close On" in row[0][1]
    hint = row[0][5]
    for must in ("0 (as shipped)", "MOMENTUM", "15:20", "hard stop", "one pass of 41", "twice its stop distance",
                 "more on a gap", "danger checks", "11,043 finished trades of 11,055", "in total over each half",
                 "3 of the 12 years", "when that close cannot be read", "still counts each holding at its stop",
                 "starts without reading these settings"):
        assert must in hint
    assert "formula_batch" not in hint
    assert "stop_on_close_enabled" not in RESET_KEEPS          # a factory reset = the code default = off
    assert not [r for r in EDITABLE_FIELDS if r[0] == "stop_on_close_modes"]   # a tuple is never a form box


def _algo_form(client):
    html = client.get("/den").text
    html = html.split("settings_algo_form_marker", 1)[1].split("</form>", 1)[0]
    fields = dict(re.findall(r'name="([a-z_0-9]+)"[^>]*value="([^"]*)"', html))
    assert fields, "the settings form rendered no fields"
    return fields


def test_it_is_off_in_the_den_and_a_save_turns_it_on_for_every_segment_s_settings():
    client = _client()
    with clean_settings(), switch(False):
        fields = _algo_form(client)
        assert fields["stop_on_close_enabled"] == "0"
        assert client.post("/settings", data=fields, follow_redirects=False).status_code == 303
        assert state.cfg().stop_on_close_enabled is False
        fields["stop_on_close_enabled"] = "1"
        assert client.post("/settings", data=fields, follow_redirects=False).status_code == 303
        assert state.cfg().stop_on_close_enabled is True
        eng = state.engine()
        assert eng.mode_cfg("swing").stop_on_close_enabled is True      # carried to a segment's own settings
        assert eng.mode_cfg("swing").stop_on_close_modes == ("nifty200_momentum",)
        assert _algo_form(client)["stop_on_close_enabled"] == "1"


def test_the_health_page_says_whether_it_is_on():
    client = TestClient(app)
    with switch(False):
        assert client.get("/healthz").json()["stop_on_close"] is False
    with switch(True):
        assert client.get("/healthz").json()["stop_on_close"] is True


def test_the_den_states_the_rule_its_state_and_its_test():
    client = _client()
    with clean_settings(), switch(False):
        page = client.get("/den")
        assert page.status_code == 200 and 'data-den-stop-on-close="off"' in page.text
        line = _text(page.text.split("den_stop_on_close_marker", 1)[1].split("Danger layer:", 1)[0])
        assert "Stop judged on the day's close: OFF" in line
        assert "every stop acts at each check, as before" in line and "(Momentum only)" in line
        assert "+0.43 and +0.38 points a trade" in line and "the one pass of 41 tried rules" in line
    with clean_settings(), switch(True):
        page = client.get("/den")
        assert 'data-den-stop-on-close="on"' in page.text
        line = _text(page.text.split("den_stop_on_close_marker", 1)[1].split("Danger layer:", 1)[0])
        assert "Stop judged on the day's close: ON" in line and "for Momentum holdings" in line
        assert "15:20 check (any check from 15:15 IST)" in line and "hard stop" in line
        assert "sold at the next in-session check" in line


def test_the_den_block_reads_the_rule_module():
    block = den_routes._stop_on_close_block(Config())
    assert block == {"enabled": False, "segments": ["Momentum"], "from": "15:15", "multiple": 2.0}
    cfg = Config()
    cfg.stop_on_close_enabled, cfg.stop_on_close_modes = True, ("nifty200_momentum", "swing")
    assert den_routes._stop_on_close_block(cfg)["segments"] == ["Momentum", "Swing"]


# ----------------------------------------------------- the Positions page

def test_off_a_holding_under_its_stop_is_listed_as_due_as_before(monkeypatch):
    with switch(False):
        html = _page(monkeypatch, {"DIP.NS": _pos("DIP.NS", 100.0, 95.0)}, {"DIP.NS": 94.0})
    assert 'data-at-risk-row="DIP.NS" data-advice="stop_due"' in _block(html)
    assert "data-stop-on-close" not in html and "data-stop-waits-close" not in html


def test_on_a_dip_in_the_day_is_listed_as_waiting_for_the_close_check_never_as_due(monkeypatch):
    with switch(True):
        html = _page(monkeypatch, {"DIP.NS": _pos("DIP.NS", 100.0, 95.0)}, {"DIP.NS": 94.0})
    block = _block(html)
    assert 'data-at-risk-row="DIP.NS" data-advice="stop_waits_close"' in block
    assert 'data-advice="stop_due"' not in block
    text = _text(block)
    assert "is NOT sold now" in text and "judged at the 15:20 check" in text
    assert "sold at once at its hard stop (₹90.00)" in text and "You can also sell it now" in text
    assert "day's official close ends at or under the stop" in text
    assert "The next in-session check (every 30 minutes) sells it" not in text
    assert "under it, judged at the close check" in text and "Hard stop ₹90.00" in text
    assert 'data-stop-on-close="in_day"' in html and "hard stop ₹90.00" in html      # the holdings table


def test_on_under_the_hard_stop_it_is_due_and_names_the_hard_stop(monkeypatch):
    with switch(True):
        html = _page(monkeypatch, {"DIP.NS": _pos("DIP.NS", 100.0, 95.0)}, {"DIP.NS": 89.0})
    block = _block(html)
    assert 'data-at-risk-row="DIP.NS" data-advice="stop_due"' in block
    assert "Its hard stop (₹90.00) is already met" in _text(block)


def test_on_in_the_close_check_a_holding_under_its_stop_is_due(monkeypatch):
    with switch(True, close_check=True):
        html = _page(monkeypatch, {"DIP.NS": _pos("DIP.NS", 100.0, 95.0)}, {"DIP.NS": 94.0})
    block = _block(html)
    assert 'data-at-risk-row="DIP.NS" data-advice="stop_due"' in block
    text = _text(block)
    assert "Its stop (₹95.00) is met at its last price" in text
    assert "If today's close check (15:20, any check from 15:15 IST) has not run yet, it sells it" in text
    assert 'data-stop-on-close="close_check"' in html


def test_on_the_other_segments_and_ocean_read_as_before(monkeypatch):
    swing = _pos("SWG.NS", 100.0, 95.0)
    swing.mode = "swing"
    ocean = _pos("OCN.NS", 100.0, 95.0)
    ocean.tags = ["ocean"]
    with switch(True):
        html = _page(monkeypatch, {"SWG.NS": swing, "OCN.NS": ocean}, {"SWG.NS": 94.0, "OCN.NS": 94.0})
    block = _block(html)
    assert 'data-at-risk-row="SWG.NS" data-advice="stop_due"' in block
    assert 'data-at-risk-row="OCN.NS" data-advice="stop_due"' in block
    assert "data-stop-on-close" not in html


def test_the_page_asks_the_engine_for_the_view_and_survives_a_fault(monkeypatch):
    pos = _pos("DIP.NS", 100.0, 95.0)
    with switch(True):
        view_of = positions_mod._stop_on_close_reader(state.cfg())
        seen, info = positions_mod._stop_on_close_for(pos, state.cfg(), state.engine()._exit_cfg, view_of)
        assert seen is not pos and seen.stop_price == 90.0 and info["rule"] == "in_day"
        assert positions_mod._rule_due(pos, 94.0, 70.0, state.cfg(), state.engine()._exit_cfg, seen=seen) is None
        assert positions_mod._rule_due(pos, 94.0, 70.0, state.cfg(), state.engine()._exit_cfg) == "STOP_LOSS"
        assert positions_mod._rule_due(pos, 89.0, 70.0, state.cfg(), state.engine()._exit_cfg, seen=seen) == "STOP_LOSS"
        assert pos.stop_price == 95.0 and pos.peak_price == 100.0          # display only: nothing moved
        def broken(*a, **k):
            raise RuntimeError("no view")
        assert positions_mod._stop_on_close_for(pos, state.cfg(), None, broken) == (pos, None)
        assert positions_mod._stop_on_close_for(pos, state.cfg(), None, None) == (pos, None)
        monkeypatch.setattr(state, "engine", lambda: 1 / 0)
        assert positions_mod._stop_on_close_reader(state.cfg()) is None     # no engine: nothing to read


# -------------------------------------------------------- the At-risk rule

def _info(**kw):
    """The rule's own info for a Momentum holding bought at 100 with its stop at 95."""
    cfg = Config()
    cfg.stop_on_close_enabled = True
    return soc.view(_pos("X.NS", 100.0, 95.0), cfg, entry_width=0.05, **{"close_check": False, **kw})[1]


IN_DAY = _info()
assert IN_DAY == {"rule": "in_day", "stop": 95.0, "hard_stop": 90.0, "width_pct": 5.0, "close_check_from": "15:15",
                  "in_close_check": False}


def test_assess_words_a_wait_a_hard_stop_and_a_near_miss():
    wait = ar.assess(_row(ltp=94.0, rule_due=None, stop_on_close=IN_DAY))
    assert wait["advice_key"] == "stop_waits_close" and wait["due"] is False and wait["stop_waits_close"] is True
    assert wait["sale_level_name"] == "hard stop" and wait["sale_level"] == 90.0
    assert any("of its two stops only the hard stop (₹90.00) sells in the day" in f for f in wait["facts"])
    assert "sold at once at its hard stop (₹90.00)" in wait["advice"] and wait["stop_close_decides"] is False
    due = ar.assess(_row(ltp=89.0, rule_due="STOP_LOSS", stop_on_close=IN_DAY))
    assert due["advice_key"] == "stop_due" and "hard stop (₹90.00)" in due["advice"]
    near = ar.assess(_row(ltp=91.0, rule_due=None, stop_on_close=IN_DAY))      # 1.1% above the hard stop
    assert near["advice_key"] == "stop_waits_close"                            # still under its stop: the wait is said first
    above = ar.assess(_row(ltp=96.0, rule_due=None, stop_on_close=IN_DAY))     # 1.0% above its stop
    assert above["advice_key"] == "near_stop"
    assert "Only 1.0% above its stop (₹95.00)" in above["advice"] and "judged at the 15:20 check" in above["advice"]
    assert "sold at once at its hard stop (₹90.00)" in above["advice"]
    assert "sells it automatically" not in above["advice"]                     # the stop does not sell in the day
    far = ar.assess(_row(ltp=98.0, rule_due=None, stop_on_close=IN_DAY))       # 3.1% above: losing, not near
    assert far["advice_key"] == "protected"
    assert "3.1% above its stop (₹95.00), which is judged at the 15:20 check" in far["advice"]
    assert "in the day it is sold at once at its hard stop (₹90.00)" in far["advice"]
    plain = ar.assess(_row(ltp=96.0, rule_due=None))                           # no rule: the old wording
    assert plain["advice_key"] == "near_stop" and "the stop sells it automatically at about ₹95.00" in plain["advice"]


def test_assess_without_a_rule_due_key_does_not_call_a_wait_a_stop():
    """Older callers hand no rule_due: the fallback must not read a price
    under the stop as a stop sale while the hard stop is not reached."""
    row = _row(ltp=94.0, stop_on_close=IN_DAY)
    assert "rule_due" not in row
    assert ar.assess(row)["advice_key"] == "stop_waits_close"
    assert ar.assess(_row(ltp=89.0, stop_on_close=IN_DAY))["advice_key"] == "stop_due"
    assert ar.assess(_row(ltp=94.0))["advice_key"] == "stop_due"               # no rule: as before
    close = dict(IN_DAY, rule="close_check")
    assert ar.assess(_row(ltp=94.0, stop_on_close=close))["advice_key"] == "stop_due"


def test_a_waiting_holding_sorts_after_those_with_a_rule_met():
    out = ar.at_risk([_row(ticker="WAIT.NS", ltp=94.0, rule_due=None, stop_on_close=IN_DAY),
                      _row(ticker="DUE.NS", ltp=94.0, rule_due="STOP_LOSS")])
    assert [a["ticker"] for a in out["rows"]] == ["DUE.NS", "WAIT.NS"]


# ---------------------------------------------------------- the risk sheet

def _sheet(monkeypatch):
    """The risk sheet's own figures, fixed, so the page under test is never the error page."""
    from web import risk_sheet
    r = {"rows": [], "picks": [], "segment": "Momentum", "note": "", "equity": 1.0,
         "asof": datetime(2026, 12, 8, 10, 0), "under": 0, "vix": False, "total": 0.0, "gap_total": 0.0,
         "unread": [], "fall": None, "past": 0, "big": 0, "limit": 0.1}
    monkeypatch.setattr(risk_sheet, "view", lambda: r)


def _risk_note(page):
    assert page.status_code == 200 and "data-risk-error" not in page.text and "data-risk-totals" in page.text
    if "data-risk-stop-on-close" not in page.text:
        return None
    return _text(page.text.split("data-risk-stop-on-close", 1)[1].split("</p>", 1)[0])


def test_the_risk_sheet_says_a_day_s_loss_can_pass_the_stop_only_when_it_is_on(monkeypatch):
    _sheet(monkeypatch)
    client = _client()
    swing = _pos("SWG.NS", 100.0, 95.0)
    swing.mode = "swing"
    with switch(False), _book({"DIP.NS": _pos("DIP.NS", 100.0, 95.0)}):
        assert _risk_note(client.get("/positions/risk")) is None
    with switch(True), _book({"DIP.NS": _pos("DIP.NS", 100.0, 95.0), "SWG.NS": swing}):
        one = _risk_note(client.get("/positions/risk"))
    assert "1 Momentum holding is sold in the day only at its hard stop (or at a trailing stop that stands higher)" in one
    assert ("one more buy-time stop distance below the stop (usually 5% to 15% of the buy price; "
            "a stop you typed at the buy can differ)") in one
    assert "for it a day's loss can go further by that distance" in one and "a gap can pass any level" in one
    assert "up to twice" not in one and "₹" not in one       # no rupee total: it was wrong for three kinds of holding
    assert 'The "If Nifty falls" table also counts each at its stop' in one
    with switch(True), _book({"DIP.NS": _pos("DIP.NS", 100.0, 95.0), "TWO.NS": _pos("TWO.NS", 200.0, 190.0)}):
        two = _risk_note(client.get("/positions/risk"))
    assert "2 Momentum holdings are sold in the day only at their hard stop (or at a trailing stop" in two
    assert "for them a day's loss" in two
    with switch(True), _book({}):
        assert "0 Momentum holdings are sold" in _risk_note(client.get("/positions/risk"))


# --------------------------------------------------------- the trade check

class _Trade:
    def __init__(self, on_close, price, level, reason="STOP_LOSS"):
        self.reason, self.reason_before, self.ticker, self.ca_applied = reason, "", "A.NS", []
        self.exit_date = datetime(2026, 12, 8, 4, 35)
        self.trade_evidence = {"exit": {
            "gates": {"stop": {"state": "passed", "value": price, "threshold": level}},
            "protection": {"stop": 95.0, "target": 130.0, "mode": "nifty200_momentum"},
            "fill": {"raw_price": price}, "quote": {"source": "upstox", "receipt_age_seconds": 2.0},
            **({"stop_on_close": on_close} if on_close else {})}}


def test_the_trade_check_names_the_hard_stop_and_the_close_check():
    hard = erc.check_trade(_Trade({"rule": "in_day", "stop": 95.0, "hard_stop": 90.0, "sold_by": "hard_stop",
                                   "close_check_from": "15:15"}, 89.9, 90.0))
    assert hard["verdict"] == erc.MET and "at or below the HARD stop 90.00" in hard["why"]
    assert any("of its two stops only the hard stop sells in the day" in n and "95.00" in n for n in hard["notes"])
    close = erc.check_trade(_Trade({"rule": "close_check", "stop": 95.0, "hard_stop": 90.0,
                                    "sold_by": "close_check", "close_check_from": "15:15"}, 94.0, 95.0))
    assert close["verdict"] == erc.MET and "at or below the stop 95.00" in close["why"]
    assert any("sold at the close check (from 15:15 IST)" in n for n in close["notes"])
    plain = erc.check_trade(_Trade(None, 94.0, 95.0))
    assert plain["verdict"] == erc.MET and not any("Stop judged on the close" in n for n in plain["notes"])
    held = erc.check_trade(_Trade({"rule": "in_day", "stop": 95.0, "hard_stop": 90.0, "sold_by": None}, 94.0, 95.0))
    assert not any("Stop judged on the close" in n for n in held["notes"])     # not sold by a stop under the rule


# ---------------------------------------------- the rotation's own exit pass

def _ist(hh, mm, day=8):
    return datetime(2026, 12, day, hh, mm, tzinfo=IST)


def test_off_the_close_check_is_never_owed(monkeypatch):
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", None)
    assert scheduler._close_check_owed(Config(), _ist(15, 20)) is False


class _Eng:
    """The engine's answer to "which covered stops did a close check judge today"."""

    def __init__(self, judged=1, left=()):
        self.judged, self.left, self.asked = judged, list(left), 0

    def close_check_state(self, clock=None):
        self.asked += 1
        return {"judged": self.judged, "left": list(self.left)}


def test_on_it_is_owed_from_1515_until_a_pass_has_begun_inside_the_window(monkeypatch):
    cfg, done = Config(), _Eng()
    cfg.stop_on_close_enabled = True
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", None)
    assert scheduler._close_check_owed(cfg, _ist(15, 14), done) is False      # not yet the window
    assert scheduler._close_check_owed(cfg, _ist(15, 16), done) is True
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", _ist(15, 10))     # a pass that began before it
    assert scheduler._close_check_owed(cfg, _ist(15, 16), done) is True
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", _ist(15, 16, day=7))   # yesterday's close check
    assert scheduler._close_check_owed(cfg, _ist(15, 16), done) is True
    assert done.asked == 0                                   # the engine is not asked before a pass has begun there
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", _ist(15, 16))
    assert scheduler._close_check_owed(cfg, _ist(15, 21), done) is False      # done for today
    assert scheduler._close_check_owed(cfg, _ist(15, 31), done) is False      # after the session
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", "broken")
    assert scheduler._close_check_owed(cfg, _ist(15, 16), done) is False      # never raises


def test_a_pass_that_judged_no_stop_is_not_the_close_check_and_only_the_late_looks_retry_for_one_name(monkeypatch):
    cfg = Config()
    cfg.stop_on_close_enabled = True
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", _ist(15, 20))
    owed = lambda eng, late=False: scheduler._close_check_owed(cfg, _ist(15, 23), eng, late)
    blank = _Eng(judged=0, left=["A.NS"])                    # no quotes came back at 15:20
    assert owed(blank) is True and owed(blank, late=True) is True
    one_left = _Eng(judged=3, left=["A.NS"])                 # one name had no price
    assert owed(one_left) is False and owed(one_left, late=True) is True
    assert owed(_Eng(judged=4, left=[])) is False and owed(_Eng(judged=4, left=[]), late=True) is False
    assert owed(_Eng(judged=0, left=[])) is False            # nothing in the book is covered
    assert owed(object()) is False                           # an engine that cannot answer: never raises
    cfg.stop_on_close_enabled = False
    assert owed(blank) is False and owed(blank, late=True) is False and blank.asked == 2


def test_the_exit_pass_due_question_is_as_it_was_and_the_rotation_asks_about_the_close_check_too(monkeypatch):
    """`_exit_pass_due(cfg)` keeps its one-argument form and its old answer
    (older tests and callers stub it); the rotation asks the close-check
    question beside it, with its own engine and never as a late look."""
    import inspect
    import time as _time
    cfg = Config()
    cfg.stop_on_close_enabled = True
    assert list(inspect.signature(scheduler._exit_pass_due).parameters) == ["cfg"]
    assert list(inspect.signature(scheduler._session_refresh).parameters) == []
    monkeypatch.setattr("web.clock.ist_now", lambda: _ist(15, 20))
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "t", _time.monotonic())    # a pass ended just now
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", None)
    assert scheduler._close_check_owed(cfg) is True and scheduler._exit_pass_due(cfg) is False
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "t", None)
    assert scheduler._exit_pass_due(cfg) is True


def test_marking_a_pass_keeps_the_minute_it_began(monkeypatch):
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "t", None)
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", None)
    scheduler._LAST_EXIT_PASS.pop("begins", None)
    before = datetime.now(IST) - timedelta(seconds=2)
    scheduler._exit_pass_begins()
    scheduler._mark_exit_pass()
    began = scheduler._LAST_EXIT_PASS["began"]
    assert began is not None and before <= began <= datetime.now(IST) + timedelta(seconds=2)
    assert "begins" not in scheduler._LAST_EXIT_PASS and scheduler._LAST_EXIT_PASS["t"] is not None
    scheduler._mark_exit_pass()                                               # a pass that noted no start
    assert scheduler._LAST_EXIT_PASS["began"] is None


def test_both_exit_passes_note_their_start_before_the_refresh():
    import inspect
    for fn in (scheduler._session_refresh, scheduler._rotation_exit_pass):
        src = inspect.getsource(fn)
        assert src.count("_exit_pass_begins()") == 1
        i = src.index("_exit_pass_begins()")
        j = src.index(".refresh()", i)
        assert src[i:j].count("\n") == 1                     # the refresh is the very next line
        assert src.index("_mark_exit_pass()", j) > j
    rot = inspect.getsource(scheduler._run_category_rotation)
    assert rot.count("_rotation_exit_pass(eng, where)") == 2 and "eng.refresh()" not in rot


# ============================================== review of 24 Dec (round 1)

@contextlib.contextmanager
def _book(positions):
    p = state.portfolio()
    saved = dict(p.positions)
    p.positions = positions
    try:
        yield p
    finally:
        p.positions = saved


def test_the_page_asks_for_the_engine_once_however_many_holdings(monkeypatch):
    """The engine getter takes the state lock (and may read the stored token):
    one call a page, never one a holding - with the switch off and on."""
    def calls(n):
        book = {f"H{i}.NS": _pos(f"H{i}.NS", 100.0, 95.0) for i in range(n)}
        seen = []
        real = state.engine
        monkeypatch.setattr(state, "engine", lambda: (seen.append(1), real())[1])
        try:
            _page(monkeypatch, book, {t: 99.0 for t in book})
        finally:
            monkeypatch.setattr(state, "engine", real)
        return len(seen)
    for on in (False, True):
        with switch(on):
            assert calls(1) == calls(4)


def test_off_the_page_reads_nothing_of_the_rule_and_needs_no_engine_for_it(monkeypatch):
    with switch(False):
        cfg, real = state.cfg(), state.engine
        monkeypatch.setattr(state, "engine", lambda: 1 / 0)
        try:
            assert positions_mod._stop_on_close_reader(cfg) is None
            assert positions_mod._hard_stop_gap() is None
        finally:
            monkeypatch.setattr(state, "engine", real)
        assert positions_mod._stop_on_close_segments() == []


def test_on_with_the_market_closed_the_day_s_close_decides_and_the_page_says_so(monkeypatch):
    with switch(True, market_open=False):
        html = _page(monkeypatch, {"DIP.NS": _pos("DIP.NS", 100.0, 95.0)}, {"DIP.NS": 94.0})
    block = _block(html)
    assert 'data-at-risk-row="DIP.NS" data-advice="stop_close_decides"' in block
    assert 'data-advice="stop_due"' not in block and "data-stop-waits-close" not in block
    text = _text(block)
    assert "markets are closed" in text and "under it, the day's close decides" in text
    assert "if the last session's official close was at or under the stop, the first in-session check (from 09:15 IST) sells it" in text
    assert "otherwise the stop is judged at the next 15:20 check" in text
    assert "If that close cannot be read, its stop acts at that check as before" in text
    assert "is NOT sold now" not in text and "You can also sell it now" not in text
    assert 'data-stop-on-close="out_of_session"' in html and "judged on the close · hard stop ₹90.00" in _text(html)


def test_on_a_holding_whose_last_close_was_not_read_shows_its_stop_as_acting(monkeypatch):
    with switch(True, unjudged={"DIP.NS"}):
        html = _page(monkeypatch, {"DIP.NS": _pos("DIP.NS", 100.0, 95.0),
                                   "OK.NS": _pos("OK.NS", 100.0, 95.0)}, {"DIP.NS": 94.0, "OK.NS": 94.0})
    block = _block(html)
    assert 'data-at-risk-row="DIP.NS" data-advice="stop_due"' in block
    assert 'data-at-risk-row="OK.NS" data-advice="stop_waits_close"' in block
    assert html.count('data-stop-on-close="plain_stop"') == 1
    text = _text(html)
    assert "last close not read: the next check judges it on that close if it can read it, else on its stop" in text
    assert "a split or bonus not yet applied" in html and "or a failed read" in html     # the cell's title
    assert html.count('data-stop-on-close="in_day"') == 1
    # the promise is conditional: the next check may read the close, and then the stop waits
    row = _text(_block(html).split('data-at-risk-row="DIP.NS"', 1)[1].split("data-at-risk-row=", 1)[0])
    assert "Its last close could not be read: if the next in-session check cannot read it either, it sells on this stop." in row
    assert ("If it reads that close: at or under the stop, it is sold then whatever the price; above it, "
            "the stop waits for the 15:20 check") in row
    assert "at or under the stop, the holding is sold then whatever the price" in html          # the cell's title
    assert "is already met. The next in-session check (every 30 minutes) sells it" not in row


OUT = _info(in_session=False)
assert OUT["rule"] == "out_of_session"


def test_assess_with_the_market_closed_promises_no_15_20_check_for_today():
    a = ar.assess(_row(ltp=94.0, rule_due=None, stop_on_close=OUT), market_open=False)
    assert a["advice_key"] == "stop_close_decides" and a["stop_close_decides"] is True
    assert a["stop_waits_close"] is False and a["due"] is False
    assert "sold at once at its hard stop (₹90.00)" in a["advice"] and "sell it now" not in a["advice"]
    # the engine's reading decides, not the page's own clock
    assert ar.assess(_row(ltp=94.0, rule_due=None, stop_on_close=IN_DAY),
                     market_open=False)["advice_key"] == "stop_waits_close"
    assert ar.assess(_row(ltp=94.0, rule_due=None, stop_on_close=OUT))["advice_key"] == "stop_close_decides"
    # under the hard stop the sale is due at the first check, as any met rule
    due = ar.assess(_row(ltp=89.0, rule_due="STOP_LOSS", stop_on_close=OUT), market_open=False)
    assert due["advice_key"] == "stop_due" and "Its hard stop (₹90.00) is met" in due["advice"]
    assert ar.assess(_row(ltp=89.0, stop_on_close=OUT), market_open=False)["advice_key"] == "stop_due"


def test_assess_names_the_trailing_stop_when_it_sells_before_the_hard_stop():
    wide = {"rule": "in_day", "stop": 90.0, "hard_stop": 80.0, "width_pct": 10.0, "close_check_from": "15:15"}
    a = ar.assess(_row(ltp=89.0, stop_price=90.0, trail_level=87.55, peak_price=103.0,
                       rule_due=None, stop_on_close=wide))
    assert a["advice_key"] == "stop_waits_close"
    assert a["sale_level_name"] == "trailing stop" and a["sale_level"] == 87.55
    assert "sold at once at its trailing stop (₹87.55), which stands above its hard stop (₹80.00)" in a["advice"]
    assert "only at the hard stop" not in a["advice"]
    # a trail near the price is named first, as with the switch off; the stop's own clock is added
    b = ar.assess(_row(ltp=96.0, trail_level=95.62, peak_price=112.5, rule_due=None, stop_on_close=IN_DAY))
    off = ar.assess(_row(ltp=96.0, trail_level=95.62, peak_price=112.5, rule_due=None))
    assert b["advice_key"] == off["advice_key"] == "near_trail"
    assert "Only 0.4% above its trailing stop" in b["advice"]
    assert b["advice"] == off["advice"] + " Its stop (₹95.00) is judged on the close (the 15:20 check)."
    # losing, nothing near: the level that sells in the day is still the trail
    c = ar.assess(_row(ltp=99.0, stop_price=90.0, trail_level=87.55, rule_due=None, stop_on_close=wide))
    assert c["advice_key"] == "protected" and "at its trailing stop (₹87.55)" in c["advice"]


def test_the_risk_sheet_counts_the_holdings_that_hold_to_their_hard_stop_in_the_day():
    swing = _pos("SWG.NS", 100.0, 95.0)
    swing.mode = "swing"
    book = {"DIP.NS": _pos("DIP.NS", 100.0, 95.0), "SWG.NS": swing, "WIDE.NS": _pos("WIDE.NS", 200.0, 180.0)}
    with switch(True), _book(book):
        assert positions_mod._hard_stop_gap() == {"n": 2}
    with switch(True, market_open=False), _book(book):
        assert positions_mod._hard_stop_gap() == {"n": 2}    # after hours the same holdings
    with switch(True, close_check=True), _book(book):
        assert positions_mod._hard_stop_gap() == {"n": 2}    # and from 15:15 to 15:30 (review 4: it read 0)
    with switch(True, unjudged={"DIP.NS"}), _book(book):
        assert positions_mod._hard_stop_gap() == {"n": 1}    # its plain stop acts now
    with switch(True), _book({"DIP.NS": _decided(_pos("DIP.NS", 100.0, 95.0)), "WIDE.NS": book["WIDE.NS"]}):
        assert positions_mod._hard_stop_gap() == {"n": 1}    # its close decided: sold at the next check
    with switch(True), _book({}):
        assert positions_mod._hard_stop_gap() == {"n": 0}


def test_the_risk_sheet_note_survives_a_fault_in_the_reading(monkeypatch):
    _sheet(monkeypatch)
    with switch(True):
        monkeypatch.setattr(positions_mod, "_stop_on_close_for", lambda *a, **k: 1 / 0)
        with _book({"DIP.NS": _pos("DIP.NS", 100.0, 95.0)}):
            assert positions_mod._hard_stop_gap() == {"n": None}
            note = _risk_note(_client().get("/positions/risk"))
    assert ("how many holdings it covers could not be read just now; each of them is sold in the day only "
            "at its hard stop (or at a trailing stop that stands higher)") in note
    assert "for them a day's loss can go further" in note


def test_the_settings_trail_notes_say_the_trail_can_fire_under_the_stop_only_when_it_is_on(monkeypatch):
    from web.routes import settings_routes as sr
    monkeypatch.setattr(sr, "_trail_warning", lambda: {"stop": 5, "target": 6, "trail": 15, "need": 17.6, "window": 0})
    monkeypatch.setattr(sr, "_dead_trail_positions",
                        lambda: [{"ticker": "A.NS", "target_pct": 6, "trail_pct": 15, "need_pct": 17.6}])
    client = _client()
    with switch(False):
        off = client.get("/den").text
        assert "Your trailing stop cannot fire" in off and "trail_dead_marker" in off
        assert "data-trail-stop-on-close" not in off
    with switch(True):
        on = client.get("/den").text
        assert on.count("data-trail-stop-on-close") == 2
        assert "can still fire in the day below its stop, down to its hard stop" in _text(on)


def test_the_new_strategy_page_says_its_replay_sells_at_the_stop_for_a_covered_segment(store, book, monkeypatch):
    from trading import entry_rules as er
    from web import new_strategy as ns
    said = "is on for this segment and is not counted here"
    with switch(True):
        assert positions_mod._stop_on_close_segments() == ["nifty200_momentum"]
        assert set(positions_mod._stop_on_close_segments()) <= set(er.SEGMENTS)   # the page's own segment names
    with switch(False):
        assert positions_mod._stop_on_close_segments() == []

    def page(segment, floor, on):
        book.trades[:] = _ns_many(score=75.0, mode=segment)
        good = [{"ticker": "A", "day": t.entry_date.date().isoformat(), "out": t.entry_date.date().isoformat(),
                 "net": t.net_pnl + 1500} for t in _ns_many(edge=0, mode=segment)]
        monkeypatch.setattr(ns, "added", lambda *a: {"rows": good, "still_open": 0, "no_bars": 0, "thin": 0,
                                                       "instead": 0, "passes": 9, "cut": 0})
        with switch(on):
            text = _text(_ns_owner().get("/trades", params={"ns_run": "1", "ns_segment": segment, "ns_min0": floor}).text)
        assert "under this segment's own stop, target, trail and holding limit." in text      # the block rendered
        return text
    assert said in page("nifty200_momentum", "57", True)
    assert said not in page("nifty200_momentum", "57", False)
    assert said not in page("swing", "57", True)             # a segment the rule does not cover


def test_the_trade_check_says_why_a_covered_stop_acted_in_the_day():
    unread = erc.check_trade(_Trade({"rule": "plain_stop", "why": "last_close_not_judged", "stop": 95.0,
                                     "hard_stop": 90.0, "sold_by": "plain_stop"}, 94.0, 95.0))
    assert unread["verdict"] == erc.MET
    assert any("last session's close could not be judged" in n for n in unread["notes"])
    none = erc.check_trade(_Trade({"rule": "plain_stop", "why": "no_hard_stop", "stop": 95.0,
                                   "hard_stop": None, "sold_by": "plain_stop"}, 94.0, 95.0))
    assert any("hard stop could not be worked out" in n for n in none["notes"])
    assert not any("could not be judged" in n for n in none["notes"])


def test_a_stored_value_of_the_switch_is_read_back_as_on_or_off():
    cfg = Config()
    assert state._coerce_override(cfg, "stop_on_close_enabled", "1") is True
    assert state._coerce_override(cfg, "stop_on_close_enabled", 1) in (True, 1)
    for off in ("0", "false", "off", ""):
        assert bool(state._coerce_override(cfg, "stop_on_close_enabled", off)) is False
    assert state._coerce_override(cfg, "stop_on_close_modes", ["nifty200_momentum"]) == ("nifty200_momentum",)


def test_a_factory_reset_switches_it_off():
    client = _client()
    with clean_settings(), switch(True):
        assert state.SETTINGS_READ["ok"]                     # a reset is refused before the settings are read
        r = client.post("/settings/reset", follow_redirects=False)
        assert r.status_code == 303
        assert state.cfg().stop_on_close_enabled is False


# ------------------------------------------- the owed close check, in full

def test_off_no_extra_pass_is_due_at_1520_inside_the_30_minutes(monkeypatch):
    import time as _time
    monkeypatch.setattr("web.clock.ist_now", lambda: _ist(15, 20))
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "t", _time.monotonic())
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", None)
    cfg = Config()
    assert scheduler._close_check_owed(cfg) is False and scheduler._exit_pass_due(cfg) is False
    cfg.stop_on_close_enabled = True
    assert scheduler._close_check_owed(cfg) is True


def _rotation(tmp_path, monkeypatch, on, ends_at, modes=None):
    """The real rotation with five scans that fail at once; the clock jumps to
    `ends_at` when the LAST one ends. Returns the IST times of its exit passes
    (`modes` collects the settings' mode at each)."""
    import time as _time
    from trading.tests.test_stop_on_close_2026_12_24 import _engine, at
    from web import rotation_progress as rp
    clock = {"n": at(15, 5)}
    monkeypatch.setattr("web.clock.ist_now", lambda: clock["n"])
    monkeypatch.setattr(scheduler, "ask_nse_before_exit_check", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "_capture_watchlist", lambda *a, **k: None)
    monkeypatch.setattr(rp, "checkpoint", lambda *a, **k: True)
    e = _engine(tmp_path, monkeypatch, at(15, 5), on=on)
    passes = []
    e.cfg.mode = "swing"                                     # the owner's own mode, which the rotation flips and restores

    def refresh():
        passes.append(clock["n"].strftime("%H:%M"))
        if modes is not None:
            modes.append(e.cfg.mode)
    monkeypatch.setattr(e, "refresh", refresh)
    order, n = list(scheduler._DAILY_MODE_ORDER), [0]

    def scan():
        n[0] += 1
        if n[0] == len(order):
            clock["n"] = ends_at
        raise RuntimeError("scan")
    monkeypatch.setattr(e, "scan", scan)
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "t", _time.monotonic())    # a pass ended just now
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", None)
    scheduler._LAST_EXIT_PASS.pop("begins", None)
    scheduler._run_category_rotation(e, e.cfg, "14:30")
    assert n[0] == len(order) and e.cfg.mode == "swing"
    return passes, scheduler._close_check_owed(e.cfg, eng=e)


def test_a_rotation_whose_last_category_ends_inside_the_window_runs_the_owed_check(tmp_path, monkeypatch):
    from trading.tests.test_stop_on_close_2026_12_24 import at
    passes, owed = _rotation(tmp_path / "on", monkeypatch, True, at(15, 23))
    assert passes == ["15:23"] and owed is False             # run once, after the last category
    passes, owed = _rotation(tmp_path / "off", monkeypatch, False, at(15, 23))
    assert passes == [] and owed is False                    # the switch off: as before
    passes, owed = _rotation(tmp_path / "early", monkeypatch, True, at(15, 12))
    assert passes == []                                      # not yet the window: nothing owed
    # the owed check runs once the owner's mode is back (it reads each holding's own rules)
    modes = []
    passes, owed = _rotation(tmp_path / "mode", monkeypatch, True, at(15, 23), modes=modes)
    assert passes == ["15:23"] and modes == ["swing"]
    # and only while the market is open
    monkeypatch.setattr("trading.calendars.is_market_open", lambda *a, **k: False)
    passes, owed = _rotation(tmp_path / "shut", monkeypatch, True, at(15, 23))
    assert passes == []


def test_the_late_looks_run_the_exit_check_only_when_the_close_check_is_owed(monkeypatch):
    ran = []
    monkeypatch.setattr(scheduler, "_session_refresh",
                        lambda: ran.append(1 if getattr(scheduler._LATE_LOOK, "on", False) else "plain"))
    monkeypatch.setattr("web.clock.ist_now", lambda: _ist(15, 23))
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", None)
    monkeypatch.setattr(state.engine(), "close_check_state", lambda clock=None: {"judged": 1, "left": []},
                        raising=False)                       # whatever other tests left in the shared book
    with switch(False):
        scheduler._close_check_catchup()
        assert ran == []
    with switch(True, close_check=True):                     # the page helper answers the window question
        scheduler._close_check_catchup()
        assert ran == [1]
        monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", _ist(15, 20))   # the 15:20 check ran
        scheduler._close_check_catchup()
        assert ran == [1]
        monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", None)
        real = state.cfg
        monkeypatch.setattr(state, "cfg", lambda: 1 / 0)
        try:
            scheduler._close_check_catchup()                 # never raises, runs nothing
        finally:
            monkeypatch.setattr(state, "cfg", real)
        assert ran == [1]


def test_the_late_looks_are_placed_at_1523_and_1527(monkeypatch):
    class Sched:
        def __init__(self):
            self.jobs = {}

        def add_job(self, fn, kind, **kw):
            self.jobs[kw["id"]] = (fn, kind, kw)

        def get_job(self, job_id):
            return self.jobs.get(job_id)

        def remove_job(self, job_id):
            self.jobs.pop(job_id, None)
    s = Sched()
    monkeypatch.setattr(scheduler, "_SCHED", s)
    monkeypatch.setattr(scheduler, "daily_enabled", lambda: True)
    scheduler.place_exit_checks()
    fn, kind, kw = s.jobs["close_check_catchup"]
    assert fn is scheduler._close_check_catchup and kind == "cron"
    assert (kw["day_of_week"], kw["hour"], kw["minute"]) == ("mon-fri", 15, "23,27")
    assert kw["replace_existing"] is True
    assert set(s.jobs) == {"session_refresh", "session_refresh_1520", "close_check_catchup"}


# ============================================== review of 24 Dec (round 2)

def _wire(monkeypatch, e, clock):
    """The real 30-minute check and late looks on a test engine and a clock the test moves."""
    monkeypatch.setattr("web.clock.ist_now", lambda: clock["n"])
    monkeypatch.setattr(state, "engine", lambda: e)
    monkeypatch.setattr(state, "cfg", lambda: e.cfg)
    monkeypatch.setattr(scheduler, "apply_corporate_actions_job", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "_check_pending_orders", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "_push_phone_alerts", lambda *a, **k: None)
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "t", None)
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", None)
    scheduler._LAST_EXIT_PASS.pop("begins", None)


def test_a_1520_check_with_no_quotes_stays_owed_and_the_late_look_judges_the_stop(tmp_path, monkeypatch):
    """Review 2: at 15:20 no quote came back; the pass was marked as the close
    check, the late looks did nothing and the holding went unjudged that day."""
    from trading import quote_evidence as qe
    from trading.tests.test_completed_intraday_2026_11_12 import freeze_engine
    from trading.tests.test_stop_on_close_2026_12_24 import _engine, _hold, _sold, _utc, at
    e = _engine(tmp_path, monkeypatch, at(15, 20))
    eng_clock = freeze_engine(monkeypatch, at(15, 20))
    clock = {"n": at(15, 20)}
    _wire(monkeypatch, e, clock)
    _hold(e)                                                 # stop 95; no live quote at 15:20
    scheduler._session_refresh()                             # the real 15:20 check
    assert [r for r in e.portfolio.decision_journal if r.get("action") == "DATA_STALE"]
    clock["n"], eng_clock[0] = at(15, 23), _utc(at(15, 23))  # quotes are back, under the stop
    e._live["A.NS"] = 94.0
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: qe.QuoteBatch(
                            {t: e._live[t] for t in tickers if t in e._live},
                            evidence={t: qe.make(e._live[t], "upstox", received=clock["n"])
                                      for t in tickers if t in e._live}))
    assert scheduler._close_check_owed(e.cfg) is True        # the rotation would make it up too
    scheduler._close_check_catchup()                         # the real 15:23 look
    assert _sold(e) and _sold(e)[-1].reason == "STOP_LOSS"
    assert _sold(e)[-1].trade_evidence["exit"]["stop_on_close"]["sold_by"] == "close_check"
    assert scheduler._close_check_owed(e.cfg, late=True) is False


def test_one_holding_without_a_price_at_1520_is_looked_at_again_by_the_late_looks_only(tmp_path, monkeypatch):
    from trading.tests.test_stop_on_close_2026_12_24 import _engine, _hold, at
    e = _engine(tmp_path, monkeypatch, at(15, 20))
    clock = {"n": at(15, 20)}
    _wire(monkeypatch, e, clock)
    _hold(e)
    _hold(e, ticker="B.NS")
    e._live["B.NS"] = 96.0                                   # A.NS has no price at 15:20
    scheduler._session_refresh()
    clock["n"] = at(15, 23)
    assert scheduler._close_check_owed(e.cfg) is False       # the rotation does not run a pass for one name
    assert scheduler._close_check_owed(e.cfg, late=True) is True
    passes = []
    real = e.refresh
    monkeypatch.setattr(e, "refresh", lambda: passes.append(clock["n"].strftime("%H:%M")) or real())
    scheduler._close_check_catchup()
    assert passes == ["15:23"]


def test_a_late_look_that_waited_behind_the_1520_check_does_not_run_it_again(monkeypatch):
    """Review 2: "owed" was read before the wait for the lock only."""
    import threading
    import time as _time
    cfg = Config()
    cfg.stop_on_close_enabled = True
    clock = {"n": _ist(15, 20)}
    started, go, log = threading.Event(), threading.Event(), []

    class Eng(_Eng):
        def __init__(self):
            super().__init__(judged=2, left=[])
            self.cfg = cfg

        def refresh(self):
            log.append(clock["n"].strftime("%H:%M"))
            if len(log) == 1:
                started.set()
                go.wait(20)                                  # the 15:20 pass is still running
    e = Eng()
    _wire(monkeypatch, e, clock)
    monkeypatch.setattr(scheduler, "SESSION_EXIT_POLL_S", 0.05)
    a = threading.Thread(target=scheduler._session_refresh)
    a.start()
    assert started.wait(10)
    clock["n"] = _ist(15, 23)
    assert scheduler._close_check_owed(cfg, late=True) is True    # the 15:20 pass has begun but not ended
    b = threading.Thread(target=scheduler._close_check_catchup)
    b.start()
    _time.sleep(0.3)
    clock["n"] = _ist(15, 24)
    go.set()
    a.join(20)
    b.join(20)
    assert not a.is_alive() and not b.is_alive() and log == ["15:20"]


def test_the_exit_check_of_a_late_look_runs_only_when_owed_and_any_other_runs_as_before(monkeypatch):
    cfg = Config()
    cfg.stop_on_close_enabled = True
    clock = {"n": _ist(15, 23)}
    log = []

    class Eng(_Eng):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.cfg = cfg

        def refresh(self):
            log.append("pass")
    e = Eng(judged=0, left=["A.NS"])
    _wire(monkeypatch, e, clock)
    scheduler._close_check_catchup()                         # owed: no pass has begun in the window
    assert log == ["pass"]
    e.judged, e.left = 1, []
    scheduler._LATE_LOOK.on = True                           # a late look that got past its first question
    try:
        scheduler._session_refresh()                         # asks again under the lock: not owed any more
    finally:
        scheduler._LATE_LOOK.on = False
    assert log == ["pass"]
    scheduler._session_refresh()                             # the ordinary 30-minute check never asks
    assert log == ["pass", "pass"]
    # the mark is of the late look's own thread: a check on another thread is not a late look
    import threading
    scheduler._LATE_LOOK.on = True
    try:
        other = threading.Thread(target=scheduler._session_refresh)
        other.start()
        other.join(20)
    finally:
        scheduler._LATE_LOOK.on = False
    assert log == ["pass", "pass", "pass"]


def test_a_rotation_that_stops_early_still_runs_the_owed_check(tmp_path, monkeypatch):
    import time as _time
    from trading.tests.test_stop_on_close_2026_12_24 import _engine, at
    from web import rotation_progress as rp

    def run(sub, on):
        clock = {"n": at(15, 5)}
        monkeypatch.setattr("web.clock.ist_now", lambda: clock["n"])
        monkeypatch.setattr(scheduler, "ask_nse_before_exit_check", lambda *a, **k: None)
        monkeypatch.setattr(scheduler, "_capture_watchlist", lambda *a, **k: None)
        saves = [0]

        def checkpoint(*a, **k):
            saves[0] += 1
            return saves[0] == 1                             # taken at the start, refused after the first category
        monkeypatch.setattr(rp, "checkpoint", checkpoint)
        e = _engine(tmp_path / sub, monkeypatch, at(15, 5), on=on)
        passes = []
        monkeypatch.setattr(e, "refresh", lambda: passes.append(clock["n"].strftime("%H:%M")))

        def scan():
            clock["n"] = at(15, 28)                          # the first category ends at 15:28
            raise RuntimeError("scan")
        monkeypatch.setattr(e, "scan", scan)
        monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "t", _time.monotonic())
        monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", None)
        scheduler._LAST_EXIT_PASS.pop("begins", None)
        summary = scheduler._run_category_rotation(e, e.cfg, "14:30")
        assert summary[-1].startswith("rotation stopped")
        return passes
    assert run("on", True) == ["15:28"]
    assert run("off", False) == []


def test_a_rotation_s_owed_check_that_judged_nothing_is_tried_again_before_its_next_category(tmp_path, monkeypatch):
    """With no quotes the rotation's pass in the window judges nothing: it stays
    owed, and the pass before the next category tries again."""
    import time as _time
    from trading.tests.test_stop_on_close_2026_12_24 import _engine, _hold, at
    from web import rotation_progress as rp
    clock = {"n": at(15, 16)}
    monkeypatch.setattr("web.clock.ist_now", lambda: clock["n"])
    monkeypatch.setattr(scheduler, "ask_nse_before_exit_check", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "_capture_watchlist", lambda *a, **k: None)
    monkeypatch.setattr(rp, "checkpoint", lambda *a, **k: True)
    e = _engine(tmp_path, monkeypatch, at(15, 16))
    _hold(e)
    passes = []

    def refresh():                                           # the third pass has quotes and judges the stop
        passes.append(1)
        if len(passes) == 3:
            e._close_check_judged = {"day": at(15, 16).date(), "tickers": {"A.NS"}}
    monkeypatch.setattr(e, "refresh", refresh)
    monkeypatch.setattr(e, "scan", lambda: 1 / 0)
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "t", _time.monotonic())
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", None)
    scheduler._LAST_EXIT_PASS.pop("begins", None)
    scheduler._run_category_rotation(e, e.cfg, "14:30")
    assert len(passes) == 3                                  # before categories 1, 2 and 3; then it is done
    assert scheduler._close_check_owed(e.cfg, eng=e) is False


CLOSE = _info(close_check=True)
assert CLOSE["rule"] == "close_check" and CLOSE["in_close_check"] is True


def test_in_the_close_check_a_met_stop_is_not_promised_a_sale_that_may_not_come_today():
    a = ar.assess(_row(ltp=94.0, rule_due="STOP_LOSS", stop_on_close=CLOSE))
    assert a["advice_key"] == "stop_due" and a["due"] is True
    assert "If today's close check (15:20, any check from 15:15 IST) has not run yet, it sells it" in a["advice"]
    assert "the day's official close decides" in a["advice"] and "first check of the next session" in a["advice"]
    assert "The next in-session check (every 30 minutes) sells it" not in a["advice"]
    # the other met rules keep their own wording in the close check
    trail = ar.assess(_row(ltp=94.0, rule_due="TRAILING_STOP", trail_level=95.0, stop_on_close=CLOSE))
    assert "The next in-session check (every 30 minutes) sells it" in trail["advice"]
    # and a holding the rule does not cover keeps the old stop wording
    plain = ar.assess(_row(ltp=94.0, rule_due="STOP_LOSS"))
    assert "The next in-session check (every 30 minutes) sells it" in plain["advice"]


def test_with_the_market_closed_a_holding_above_its_stop_is_told_what_the_close_can_do():
    near = ar.assess(_row(ltp=96.0, rule_due=None, stop_on_close=OUT), market_open=False)
    far = ar.assess(_row(ltp=98.0, rule_due=None, stop_on_close=OUT), market_open=False)
    assert (near["advice_key"], far["advice_key"]) == ("near_stop", "protected")
    for a in (near, far):
        assert a["advice"].endswith("Markets are closed: if the last session's official close was at or under "
                                    "the stop, the first in-session check sells it (if that close cannot be "
                                    "read, its stop acts at that check as before).")
    # in the session those two texts do not speak of a closed market
    for ltp in (96.0, 98.0):
        assert "Markets are closed" not in ar.assess(_row(ltp=ltp, rule_due=None, stop_on_close=IN_DAY))["advice"]


def test_the_wait_texts_say_what_happens_when_the_close_cannot_be_read_and_name_the_danger_half_sale():
    wait = ar.assess(_row(ltp=94.0, rule_due=None, stop_on_close=IN_DAY))
    decides = ar.assess(_row(ltp=94.0, rule_due=None, stop_on_close=OUT), market_open=False)
    clause = "If that close cannot be read, its stop acts at that check as before."
    assert clause in wait["advice"] and clause in decides["advice"]
    assert "two danger alarms still sell half" in wait["advice"]
    assert "if that close cannot be read, its stop acts at that check as before" in soc.words(OUT)
    brief = " ".join(open("docs/APP_BRIEF.md", encoding="utf-8").read().split())
    assert "(when that close cannot be read, the stop acts at that check as before)" in brief


def test_a_narrow_stop_is_named_before_its_hard_stop_and_never_called_a_trail():
    narrow = {"rule": "in_day", "stop": 98.0, "hard_stop": 96.5, "width_pct": 1.5, "close_check_from": "15:15"}
    a = ar.assess(_row(ltp=98.2, stop_price=98.0, rule_due=None, stop_on_close=narrow))
    assert a["advice_key"] == "near_stop" and a["trail_level"] is None
    assert a["advice"].startswith("Only 0.2% above its stop (₹98.00)")
    assert "sold at once at its hard stop (₹96.50)" in a["advice"]


# ============================================== review of 24 Dec (round 3)

UNREAD_IN_CHECK = _info(close_check=True, plain_why="last_close_not_judged")
UNREAD = _info(plain_why="last_close_not_judged")
UNDER = _info(plain_why="last_close_under_stop")
assert (UNREAD_IN_CHECK["rule"], UNREAD_IN_CHECK["in_close_check"], UNREAD["in_close_check"]) == ("plain_stop", True, False)
PROMISE = "The next in-session check (every 30 minutes) sells it"


def test_an_unread_close_inside_the_close_check_gets_the_close_check_wording():
    """Review 3: after the 15:20 check kept it at 96, a holding whose last
    close was not read fell to 94 at 15:26 and was promised a sale by "the
    next in-session check" - none was left that day."""
    a = ar.assess(_row(ltp=94.0, rule_due="STOP_LOSS", stop_on_close=UNREAD_IN_CHECK))
    assert a["advice_key"] == "stop_due"
    assert "If today's close check (15:20, any check from 15:15 IST) has not run yet, it sells it" in a["advice"]
    assert PROMISE not in a["advice"]
    # a close that had DECIDED is sold at the next check that has a price, in the window too
    under = ar.assess(_row(ltp=94.0, rule_due="STOP_LOSS", stop_on_close=dict(UNDER, in_close_check=True)))
    assert PROMISE in under["advice"]
    # a holding with no hard stop: in the day its stop acts as before (in the window the
    # engine gives it the close-check state, tested with the engine below)
    nohard = dict(IN_DAY, rule="plain_stop", why="no_hard_stop", hard_stop=None, in_close_check=False)
    assert PROMISE in ar.assess(_row(ltp=94.0, rule_due="STOP_LOSS", stop_on_close=nohard))["advice"]


def test_near_its_stop_in_the_close_check_the_sale_is_promised_only_while_the_check_has_not_run():
    for info in (CLOSE, UNREAD_IN_CHECK):
        a = ar.assess(_row(ltp=96.0, rule_due=None, stop_on_close=info))
        assert a["advice_key"] == "near_stop"
        assert "the stop sells it automatically at about ₹95.00" in a["advice"]
        assert ("That is so while today's close check (15:20, any check from 15:15 IST) has not run; once "
                "it has, the day's official close decides") in a["advice"]
    # not said in the day, with the market closed (the engine's state then), or with the switch off
    for kw in (dict(stop_on_close=IN_DAY), dict(stop_on_close=None), dict(stop_on_close=OUT, market_open=False)):
        market_open = kw.pop("market_open", True)
        assert "That is so while" not in ar.assess(_row(ltp=96.0, rule_due=None, **kw), market_open=market_open)["advice"]
    # near its TRAILING stop the clause does not apply: the trail sells at any check
    trail = ar.assess(_row(ltp=110.0, rule_due=None, peak_price=125.0, trail_level=108.0, stop_on_close=CLOSE))
    assert trail["advice_key"] == "near_trail" and "That is so while" not in trail["advice"]


READ_THEN = ("If it reads that close: at or under the stop, it is sold then whatever the price; above it, "
             "the stop waits for the 15:20 check and in the day only its hard stop sells.")


def test_an_unread_close_in_the_day_is_told_both_things_the_next_check_can_find():
    """Review 4: "unless that check reads the close: then the stop waits" was
    half the truth - a close it reads as at or under the stop sells then."""
    met = ar.assess(_row(ltp=94.0, rule_due="STOP_LOSS", stop_on_close=UNREAD))
    assert "if the next in-session check cannot read it either, it sells on this stop. " + READ_THEN in met["advice"]
    assert PROMISE not in met["advice"] and met["advice"].endswith("You can also sell it now.")
    near = ar.assess(_row(ltp=96.0, rule_due=None, stop_on_close=UNREAD))
    assert near["advice_key"] == "near_stop"
    assert "That is so if the next check cannot read its last close either. " + READ_THEN in near["advice"]
    # near its TRAILING stop nothing of this is said: the trail sells at any check
    trail = ar.assess(_row(ltp=110.0, rule_due=None, peak_price=125.0, trail_level=108.0, stop_on_close=UNREAD))
    assert trail["advice_key"] == "near_trail" and "read" not in trail["advice"]


def test_the_engine_does_what_the_unread_text_says_when_the_next_check_reads_the_close(tmp_path, monkeypatch):
    from trading.tests.test_stop_on_close_2026_12_24 import TEN, _engine, _frame, _hold, _sold
    for live, reason in ((94.0, "STOP_LOSS"), (96.0, "STOP_OVERDUE")):       # Monday closed 94, under the stop
        e = _engine(tmp_path / reason, monkeypatch, TEN)
        _hold(e, last_close=94.0)
        full = e._frames["A.NS"]
        e._frames["A.NS"] = full.iloc[:-1]                   # the first check cannot read Monday's close
        e._live["A.NS"] = 96.0
        e.refresh()
        assert "A.NS" in e.portfolio.positions
        assert e._stop_on_close_view(e.portfolio.positions["A.NS"], e.cfg, datetime(2026, 12, 8, 4, 30),
                                     judged_by="page")[1]["why"] == "last_close_not_judged"
        e._frames["A.NS"] = full                             # the next check reads it
        e._live["A.NS"] = live
        e.refresh()
        assert _sold(e)[-1].reason == reason                 # sold then, whatever the price


@pytest.mark.parametrize("kind", ["daily_close", "delayed_expired"])
def test_a_price_that_is_not_live_promises_no_sale_and_offers_none(kind):
    """Review 4: the two new texts dropped "only if a live price also meets the
    rule" and still offered "You can also sell it now"."""
    for info in (CLOSE, UNREAD, UNREAD_IN_CHECK):
        a = ar.assess(_row(ltp=94.0, ltp_live=False, price_kind=kind, rule_due="STOP_LOSS", stop_on_close=info))
        # review 5: "a live price that also meets the rule" was false for a sale on the day's close
        assert ("Every sale needs a live price; a sale on the stop itself also needs that price at or under it."
                in a["advice"])
        assert "that also meets the rule" not in a["advice"] and "You can also sell it now" not in a["advice"]
        live = ar.assess(_row(ltp=94.0, rule_due="STOP_LOSS", stop_on_close=info))
        assert "Every sale needs a live price" not in live["advice"] and "You can also sell it now." in live["advice"]


def test_a_met_hard_stop_with_the_market_closed_says_what_the_close_can_do():
    a = ar.assess(_row(ltp=89.0, rule_due="STOP_LOSS", stop_on_close=OUT), market_open=False)
    assert "Its hard stop (₹90.00) is met at its last price" in a["advice"]
    assert "sells it if a live price still meets the rule" in a["advice"]
    assert ("If the last session's official close was at or under its stop (₹95.00), the first in-session "
            "check sells it whatever the price. If that close cannot be read, its stop acts at that check "
            "as before.") in a["advice"]
    # the switch off, and any other rule, keep the old sentence alone
    off = ar.assess(_row(ltp=94.0, rule_due="STOP_LOSS"), market_open=False)
    assert off["advice"].endswith("sells it if a live price still meets the rule.")
    target = ar.assess(_row(ltp=121.0, rule_due="TAKE_PROFIT", stop_on_close=OUT), market_open=False)
    assert target["advice"].endswith("sells it if a live price still meets the rule.")
    # review 4: another rule met while the price is at or under the stop - the close can sell it too
    trail = ar.assess(_row(ltp=94.0, rule_due="TRAILING_STOP", peak_price=111.0, trail_level=94.5, stop_on_close=OUT),
                      market_open=False)
    assert "Its trailing stop (₹94.50) is met at its last price" in trail["advice"]
    assert "If the last session's official close was at or under its stop (₹95.00)" in trail["advice"]


def test_near_its_trailing_stop_with_the_market_closed_the_close_is_named_too():
    narrow = dict(OUT, stop=95.0, hard_stop=90.0)
    a = ar.assess(_row(ltp=96.0, rule_due=None, peak_price=112.0, trail_level=95.2, stop_on_close=narrow),
                  market_open=False)
    assert a["advice_key"] == "near_trail"
    assert "Its stop (₹95.00) is judged on the close (the 15:20 check)." in a["advice"]
    assert a["advice"].endswith("the first in-session check sells it (if that close cannot be read, its stop "
                                "acts at that check as before).")


def test_the_table_cell_in_the_close_check_does_not_say_the_stop_is_judged_now(monkeypatch):
    with switch(True, close_check=True, unjudged={"DIP.NS"}):
        html = _page(monkeypatch, {"DIP.NS": _pos("DIP.NS", 100.0, 95.0),
                                   "OK.NS": _pos("OK.NS", 100.0, 95.0)}, {"DIP.NS": 96.0, "OK.NS": 96.0})
    text = _text(html)
    # both the read and the unread holding: one wording for the whole window
    assert html.count('data-stop-on-close="close_check"') == 2 and 'data-stop-on-close="plain_stop"' not in html
    assert text.count("judged at today's close check (15:20), then on the day's close") == 2
    assert "close check: stop judged now" not in text and "judged on the price now" not in html
    assert "Once it has run, the day's official close decides" in html


def test_a_close_that_decided_shows_as_sold_at_the_next_check(monkeypatch):
    """The cell, the row's facts and the row's advice agree, with no reading at
    all (the mark is the holding's own, so a restart changes nothing)."""
    for close_check in (False, True):                        # in the day, and inside 15:15 to 15:30
        with switch(True, close_check=close_check):
            html = _page(monkeypatch, {"DIP.NS": _decided(_pos("DIP.NS", 100.0, 95.0)),
                                       "OK.NS": _pos("OK.NS", 100.0, 95.0)}, {"DIP.NS": 94.0, "OK.NS": 96.0})
        assert html.count('data-stop-on-close="close_decided"') == 1
        assert "last close at or under the stop: sold at the next check" in _text(html)
        row = _text(_block(html).split('data-at-risk-row="DIP.NS"', 1)[1].split("data-at-risk-row=", 1)[0])
        # (the page's own market-hours wording follows the real clock; the claim here is the level)
        assert "at or under its stop" in row and "sells it" in row and "Its stop (₹95.00) is" in row
        assert "only the hard stop" not in row and "hard stop" not in row     # review 4: the facts said the opposite
    # a holding of the same name bought after that close carries no mark
    with switch(True):
        html = _page(monkeypatch, {"DIP.NS": _pos("DIP.NS", 100.0, 95.0)}, {"DIP.NS": 94.0})
    assert 'data-stop-on-close="close_decided"' not in html and html.count('data-stop-on-close="in_day"') == 1


def test_the_trade_check_names_a_close_that_decided_and_the_four_causes_of_an_unread_one():
    decided = erc.check_trade(_Trade({"rule": "plain_stop", "why": "last_close_under_stop", "stop": 95.0,
                                      "hard_stop": 90.0, "sold_by": "plain_stop"}, 94.0, 95.0))
    assert decided["verdict"] == "MET"
    assert any("the session before had closed at or under the holding's stop of that day" in n for n in decided["notes"])
    unread = erc.check_trade(_Trade({"rule": "plain_stop", "why": "last_close_not_judged", "stop": 95.0,
                                     "hard_stop": 90.0, "sold_by": "plain_stop"}, 94.0, 95.0))
    note = " ".join(unread["notes"])
    for cause in ("no price bar for that day", "a split or bonus not yet applied",
                  "no record of its stop then", "or a failed read"):
        assert cause in note


def test_a_sale_by_the_second_stop_check_is_not_shown_as_sold_before_its_context_was_read(tmp_path, monkeypatch):
    """Review 3: the second stop check runs AFTER the history and context are
    loaded, but its sale was recorded and shown as "sold before the context
    read ... the stop did not wait for it"."""
    from trading.tests.test_stop_on_close_2026_12_24 import TEN, _engine, _hold, _sold
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e, last_close=93.0)
    e._frames["A.NS"] = e._frames["A.NS"].iloc[:-1]          # Monday's bar is missing: the plain stop acts
    e._live["A.NS"] = 93.0
    e.refresh()
    ex = _sold(e)[-1].trade_evidence["exit"]
    assert ex["stop_checked_after_stop_watch_read"] is True
    assert (ex.get("market_context") or {}).get("reason") != "stop_sold_before_context_load"
    assert "market_context_after_sale" not in ex
    assert not [r for r in e.portfolio.decision_journal if r.get("action") == "EXIT_CONTEXT"]
    # the decision page: no "read just after this stop sale" block for it
    from web.routes import evidence_routes
    shown = evidence_routes._with_after_sale_context(e.portfolio, dict(ex), ex.get("id"))
    assert "market_context_after_sale" not in shown
    # an EARLY stop sale (a hard stop) keeps its honest marker and its line
    e2 = _engine(tmp_path / "early", monkeypatch, TEN)
    _hold(e2)
    e2._live["A.NS"] = 89.0
    e2.refresh()
    ex2 = _sold(e2)[-1].trade_evidence["exit"]
    assert ex2["market_context"]["reason"] == "stop_sold_before_context_load"
    assert "stop_checked_after_stop_watch_read" not in ex2 and "market_context_after_sale" in ex2
    assert len([r for r in e2.portfolio.decision_journal if r.get("action") == "EXIT_CONTEXT"]) == 1


def test_a_refused_sale_at_1520_leaves_the_close_check_owed_to_the_late_look(tmp_path, monkeypatch):
    """Review 3, with the real 15:20 check and the real 15:23 look."""
    from trading.tests.test_stop_on_close_2026_12_24 import _engine, _hold, _sold, at
    e = _engine(tmp_path, monkeypatch, at(15, 20))
    clock = {"n": at(15, 20)}
    _wire(monkeypatch, e, clock)
    _hold(e)
    e._live["A.NS"] = 94.0
    real = e._close

    def refused(*a, **k):
        raise ValueError("quote_stale_at_booking")
    monkeypatch.setattr(e, "_close", refused)
    scheduler._session_refresh()                             # 15:20: the sale is refused (an old price)
    assert "A.NS" in e.portfolio.positions
    monkeypatch.setattr(e, "_close", real)
    clock["n"] = at(15, 23)
    assert scheduler._close_check_owed(e.cfg, late=True) is True
    scheduler._close_check_catchup()
    assert _sold(e) and _sold(e)[-1].reason == "STOP_LOSS"


def test_the_decision_page_of_a_second_stop_check_sale_shows_its_own_context(tmp_path, monkeypatch):
    """Review 4: the rendered page, not the helper behind it."""
    from trading.tests.test_stop_on_close_2026_12_24 import TEN, _engine, _hold, _sold
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e, last_close=93.0)
    e._frames["A.NS"] = e._frames["A.NS"].iloc[:-1]          # Monday's bar is missing: the plain stop acts
    e._live["A.NS"] = 93.0
    e.refresh()
    sale = next(r for r in e.portfolio.decision_journal if r.get("action") == "SELL" and r.get("ticker") == "A.NS")
    sale_id = sale["decision_id"]
    assert sale["evidence"]["stop_checked_after_stop_watch_read"] is True
    p = state.portfolio()
    before = len(p.decision_journal)
    p.decision_journal.append(sale)
    try:
        c = _client()
        page = c.get(f"/decisions/{sale_id}")
        raw = c.get(f"/decisions/{sale_id}?format=json").json()
    finally:
        del p.decision_journal[before:]
    assert page.status_code == 200 and "A.NS" in page.text
    assert 'data-after-sale-context="1"' not in page.text and "the stop did not wait for it" not in page.text
    assert raw["market_context"].get("reason") != "stop_sold_before_context_load"
    assert "market_context_after_sale" not in raw and _sold(e)[-1].reason == "STOP_LOSS"


# ============================================== review of 24 Dec (round 5)

NOT_READ_YET = ("The next check has still to read the last session's close: if that was at or under the stop, "
                "it sells the holding then; if it cannot read that close, the holding's stop acts at that check "
                "as before.")


def test_before_any_check_has_read_the_last_close_the_in_day_texts_say_so(monkeypatch):
    """Review 5: from 09:15 until the day's first check, and after a restart,
    a holding whose last close had decided its sale read "is NOT sold now ...
    judged at the 15:20 check" - and that check sold it."""
    unread_yet = dict(IN_DAY, last_close_unread_yet=True)
    for ltp, key in ((94.0, "stop_waits_close"), (96.0, "near_stop"), (98.0, "protected")):
        a = ar.assess(_row(ltp=ltp, rule_due=None, stop_on_close=unread_yet))
        assert a["advice_key"] == key and a["advice"].endswith(NOT_READ_YET)
        assert NOT_READ_YET not in ar.assess(_row(ltp=ltp, rule_due=None, stop_on_close=IN_DAY))["advice"]
    # on the page: with no reading the engine's own view carries the flag; with one it does not
    book = {"DIP.NS": _pos("DIP.NS", 100.0, 95.0)}
    with switch(True):
        html = _page(monkeypatch, book, {"DIP.NS": 94.0})
    assert NOT_READ_YET in _text(_block(html)) and "· last close not read yet" in _text(html)
    assert NOT_READ_YET in html.split('data-stop-on-close="in_day"', 1)[1].split(">", 1)[0]    # the cell's title
    with switch(True, unjudged=set()):
        html = _page(monkeypatch, book, {"DIP.NS": 94.0})
    assert NOT_READ_YET not in html and "last close not read yet" not in html
    assert 'data-advice="stop_waits_close"' in html


@pytest.mark.parametrize("kind", ["daily_close", "delayed_expired"])
def test_under_its_stop_on_a_price_that_is_not_live_the_wait_text_names_the_price_and_offers_no_sale(kind):
    a = ar.assess(_row(ltp=94.0, ltp_live=False, price_kind=kind, rule_due=None, stop_on_close=IN_DAY))
    assert a["advice_key"] == "stop_waits_close" and "is NOT sold now" in a["advice"]
    assert "not a live price" in a["advice"] or "not tradable now" in a["advice"]
    assert "You can also sell it now" not in a["advice"]
    live = ar.assess(_row(ltp=94.0, rule_due=None, stop_on_close=IN_DAY))
    assert "You can also sell it now." in live["advice"] and "not a live price" not in live["advice"]


def test_with_the_market_closed_a_decided_close_is_not_contradicted_by_the_row_s_own_facts(monkeypatch):
    """Review 5: the advice said "the first in-session check sells it" and the
    facts beside it "only the hard stop sells in the day"."""
    late = {"date": "2026-12-07", "close": 94.0, "stop": 95.0}
    for ltp in (94.0, 96.0):
        a = ar.assess(_row(ltp=ltp, rule_due=None, stop_overdue=late, stop_on_close=OUT), market_open=False)
        assert a["advice_key"] == "stop_overdue_due"
        assert "the first in-session check (from 09:15 IST) sells it" in a["advice"]
        assert not [f for f in a["facts"] if "hard stop" in f]
    # without that mark the fact is there
    plain = ar.assess(_row(ltp=94.0, rule_due=None, stop_on_close=OUT), market_open=False)
    assert [f for f in plain["facts"] if "only the hard stop" in f]
    # and on a rendered page with the market closed (the page's own clock question is answered here)
    with switch(True, market_open=False):
        html = _page(monkeypatch, {"DIP.NS": _decided(_pos("DIP.NS", 100.0, 95.0))}, {"DIP.NS": 94.0})
    row = _text(_block(html).split('data-at-risk-row="DIP.NS"', 1)[1].split("data-at-risk-row=", 1)[0])
    assert "the first in-session check (from 09:15 IST) sells it" in row and "only the hard stop" not in row
    assert "you can also sell it now" not in row.lower()


def test_the_page_helper_asks_nothing_of_the_engine_s_settings_when_the_rule_is_off():
    asked = []
    pos = _pos("DIP.NS", 100.0, 95.0)
    out = positions_mod._stop_on_close_for(pos, state.cfg(), lambda p, c: asked.append(p) or c, None)
    assert out == (pos, None) and asked == []                # the switch off: no reader, nothing worked out
    info = positions_mod._stop_on_close_for(pos, state.cfg(), lambda p, c: asked.append(p) or c,
                                            lambda p, x, clock: (p, {"rule": "in_day"}))
    assert info[1] == {"rule": "in_day"} and asked == [pos]


def test_a_late_look_s_mark_never_outlives_it(monkeypatch):
    cfg = Config()
    cfg.stop_on_close_enabled = True
    monkeypatch.setattr("web.clock.ist_now", lambda: _ist(15, 23))
    monkeypatch.setitem(scheduler._LAST_EXIT_PASS, "began", None)
    monkeypatch.setattr(state, "cfg", lambda: cfg)
    seen = []

    def check():
        seen.append(getattr(scheduler._LATE_LOOK, "on", False))
        raise RuntimeError("the exit check failed")
    monkeypatch.setattr(scheduler, "_session_refresh", check)
    with pytest.raises(RuntimeError):
        scheduler._close_check_catchup()
    assert seen == [True] and getattr(scheduler._LATE_LOOK, "on", False) is False


# ============================================== review of 24 Dec (round 6)

def test_every_in_day_text_says_when_no_check_has_read_the_last_close_yet():
    """Reviews 6 and 7: every text an in-day row can reach carries the
    sentence while the flag is set, and none without it; the sentence itself
    names both things the first check can do."""
    assert NOT_READ_YET.endswith("if it cannot read that close, the holding's stop acts at that check as before.")
    unread_yet = dict(IN_DAY, last_close_unread_yet=True)
    not_live = dict(ltp_live=False, price_kind="daily_close")
    rows = {
        "stop_waits_close": dict(ltp=94.0, rule_due=None),
        "near_stop": dict(ltp=96.0, rule_due=None),
        "near_trail": dict(ltp=96.0, trail_level=95.62, peak_price=112.5, rule_due=None),
        "score_decay_soon": dict(ltp=98.0, rule_due=None, current_score=43.0),
        "time_exit_soon": dict(ltp=98.0, rule_due=None, days_held=197),
        "protected": dict(ltp=98.0, rule_due=None),
        "stop_due": dict(ltp=89.0, rule_due="STOP_LOSS", **not_live),       # under the hard stop, not a live price
        "trail_due": dict(ltp=97.0, rule_due="TRAILING_STOP", **not_live),
        "target_due": dict(ltp=99.0, rule_due="TAKE_PROFIT", **not_live),
        "score_decay_due": dict(ltp=98.0, rule_due="SCORE_DECAY", **not_live),
        "time_exit_due": dict(ltp=98.0, rule_due="MAX_HOLD", **not_live),
        "valuation_due": dict(ltp=98.0, rule_due="VAL_TARGET_DOWN", **not_live),
    }
    for key, kw in rows.items():
        a = ar.assess(_row(stop_on_close=unread_yet, **kw))
        assert a["advice_key"] == key and a["advice"].endswith(NOT_READ_YET), key
        assert NOT_READ_YET not in ar.assess(_row(stop_on_close=IN_DAY, **kw))["advice"], key
        assert NOT_READ_YET not in ar.assess(_row(**kw))["advice"], key          # the switch off: no info, no sentence
    # a met rule on a price that is not live: the unread close is the one exception to "only"
    b = ar.assess(_row(stop_on_close=unread_yet, **rows["stop_due"]))
    assert b["advice"].endswith(
        "The next in-session check sells it only if a live price also meets the rule, with one exception. "
        + NOT_READ_YET)
    plain = ar.assess(_row(stop_on_close=IN_DAY, **rows["stop_due"]))
    assert plain["advice"].endswith("The next in-session check sells it only if a live price also meets the rule.")
    # for a rule whose name the switch does not change (the target), the unflagged text IS the switch-off text
    assert (ar.assess(_row(stop_on_close=IN_DAY, **rows["target_due"]))["advice"]
            == ar.assess(_row(**rows["target_due"]))["advice"])
    # a met rule on a LIVE price promises the sale anyway and needs no such sentence
    live = ar.assess(_row(stop_on_close=unread_yet, ltp=89.0, rule_due="STOP_LOSS"))
    assert live["advice_key"] == "stop_due" and NOT_READ_YET not in live["advice"]


def test_a_holding_bought_today_is_not_told_its_last_close_is_unread(monkeypatch):
    """Review 6, on a rendered page: no reading yet (a restart), one holding
    bought before the last close and one bought this morning."""
    old = _pos("OLD.NS", 100.0, 95.0)
    new = _pos("NEW.NS", 100.0, 95.0)
    new.entry_date = datetime.utcnow()
    with switch(True):
        html = _page(monkeypatch, {"OLD.NS": old, "NEW.NS": new}, {"OLD.NS": 94.0, "NEW.NS": 94.0})
    rows = _block(html)
    old_row = _text(rows.split('data-at-risk-row="OLD.NS"', 1)[1].split("data-at-risk-row=", 1)[0])
    new_row = _text(rows.split('data-at-risk-row="NEW.NS"', 1)[1].split("data-at-risk-row=", 1)[0])
    assert NOT_READ_YET in old_row and NOT_READ_YET not in new_row
    assert "is NOT sold now" in new_row and _text(html).count("· last close not read yet") == 1


def test_a_close_that_decided_after_a_note_keeps_the_late_look_owed_and_it_sells(tmp_path, monkeypatch):
    """Review 6, the whole chain on the real 30-minute check and the real late
    look: noted above its stop while Monday's bar was missing; then the bar is
    there (93, under the stop) and no quote comes at all; then quotes are back."""
    from trading import quote_evidence as qe
    from trading.tests.test_completed_intraday_2026_11_12 import freeze_engine
    from trading.tests.test_stop_on_close_2026_12_24 import _engine, _hold, _lines, _sold, _utc, at
    e = _engine(tmp_path, monkeypatch, at(15, 16))
    eng_clock = freeze_engine(monkeypatch, at(15, 16))
    clock = {"n": at(15, 16)}
    _wire(monkeypatch, e, clock)
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: qe.QuoteBatch(
                            {t: e._live[t] for t in tickers if t in e._live},
                            evidence={t: qe.make(e._live[t], "upstox", received=clock["n"])
                                      for t in tickers if t in e._live}))
    _hold(e, last_close=93.0)
    monday = e._frames["A.NS"]
    e._frames["A.NS"] = monday.iloc[:-1]
    e._live["A.NS"] = 96.0
    scheduler._session_refresh()                             # a check at 15:16: above its plain stop
    assert "A.NS" in e.portfolio.positions and scheduler._close_check_owed(e.cfg, late=True) is False
    clock["n"], eng_clock[0] = at(15, 20), _utc(at(15, 20))
    e._frames["A.NS"] = monday
    e._live.clear()
    scheduler._session_refresh()                             # 15:20: the bar is there, no quote at all
    assert len(_lines(e, "STOP_OVERDUE")) == 1 and "A.NS" in e.portfolio.positions
    clock["n"], eng_clock[0] = at(15, 23), _utc(at(15, 23))
    e._live["A.NS"] = 96.0                                   # back, and above the stop
    assert scheduler._close_check_owed(e.cfg, late=True) is True
    scheduler._close_check_catchup()                         # the real 15:23 look
    assert _sold(e) and _sold(e)[-1].reason == "STOP_OVERDUE"
    assert scheduler._close_check_owed(e.cfg, late=True) is False
