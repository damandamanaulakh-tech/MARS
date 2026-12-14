"""Row S35 (goal R05; owner "OK", 3 Dec: "5 minutes"): the Upstox login's
security state must be present on both sides, match, be at most 5 minutes old
and be used once. A refused callback never reaches the token exchange, journals
UPSTOX_CONNECT_FAILED and leaves the current Upstox connection untouched."""
from datetime import datetime
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from web import auth as auth_mod, db, scheduler, state
from web.main import app
from web.routes import upstox as upstox_routes


@pytest.fixture()
def env_set(monkeypatch):
    from trading import data as trading_data
    from trading.brokers.upstox import UpstoxClient
    monkeypatch.setenv("UPSTOX_API_KEY", "k")
    monkeypatch.setenv("UPSTOX_API_SECRET", "s")
    monkeypatch.setenv("UPSTOX_REDIRECT_URI", "http://testserver/upstox/callback")
    # Review of 9 Dec: a connect starts two background jobs and sets process-wide
    # values; none of it may outlive the test.
    monkeypatch.setattr(scheduler, "run_option_chain_snapshot", lambda *a, **k: {})
    monkeypatch.setattr(scheduler, "run_market_fii_snapshot", lambda *a, **k: False)
    monkeypatch.setattr(db, "LAST_TOKEN_SAVE_ERROR", db.LAST_TOKEN_SAVE_ERROR)
    monkeypatch.setattr(upstox_routes, "_USED_STATES", {})    # the server's used-state memory
    old_history = trading_data.history_broker()
    p = state.portfolio()
    before = list(p.decision_journal)
    eng = state.engine()
    prev = eng.broker
    sentinel = UpstoxClient(api_key="k", api_secret="s",   # "the current connection"
                            redirect_uri="http://testserver/upstox/callback",
                            access_token="OLD", user_name="Owner",
                            connected_at=datetime.utcnow().isoformat())
    eng.broker = sentinel
    yield sentinel
    eng.broker = prev
    trading_data.set_history_broker(old_history)
    added = [e for e in p.decision_journal if not any(e is b for b in before)]
    p.decision_journal[:] = [e for e in p.decision_journal if not any(e is a for a in added)]


def _client():
    c = TestClient(app)
    c.post("/login", data={"email": "owner@sourceborn.in", "password": auth_mod._SEEDED_PWD})
    return c


def _login(c):
    loc = c.get("/upstox/login", follow_redirects=False).headers["location"]
    return parse_qs(urlparse(loc).query)["state"][0]


def _exchange_ok():
    fake = MagicMock()
    fake.status_code = 200
    fake.json.return_value = {"access_token": "T", "user_id": "U", "user_name": "X"}
    return patch("trading.brokers.upstox.httpx.post", return_value=fake)


def _failed_lines():
    return [e for e in state.portfolio().decision_journal if e.get("action") == "UPSTOX_CONNECT_FAILED"]


def _callback(c, query):
    """The callback, with the token exchange patched; returns (response,
    exchange mock, the UPSTOX_CONNECT_FAILED lines it added). New lines are
    found by identity, not position - a save can trim the journal's front."""
    before = {id(e) for e in _failed_lines()}
    with _exchange_ok() as post:
        r = c.get(f"/upstox/callback?{query}", follow_redirects=False)
    return r, post, [e for e in _failed_lines() if id(e) not in before]


def _refused(got, why, current):
    r, posted, lines = got
    assert r.status_code == 303 and r.headers["location"] == f"/?upstox_error={why}"
    assert state.engine().broker is current   # the connection is untouched
    posted.assert_not_called()                # the code was never exchanged
    assert [e["reason"] for e in lines] == [why]


def test_a_valid_recent_login_connects(env_set):
    c = _client()
    st = _login(c)
    r, post, lines = _callback(c, f"code=A&state={st}")
    assert "upstox_connected=1" in r.headers["location"] and post.called and not lines


def test_a_callback_without_state_is_refused(env_set):
    c = _client()
    _login(c)
    _refused(_callback(c, "code=A"), "state_missing", env_set)


def test_a_callback_with_no_login_started_is_refused(env_set):
    c = _client()                              # the session holds no state
    _refused(_callback(c, "code=A&state=anything"), "state_missing", env_set)


def test_a_wrong_state_is_refused(env_set):
    c = _client()
    _login(c)
    _refused(_callback(c, "code=A&state=wrong"), "state_mismatch", env_set)


def test_a_non_ascii_state_is_refused_not_a_server_error(env_set):
    """compare_digest raises on a str with a non-ASCII character; the states
    are compared as bytes (review of 9 Dec)."""
    c = _client()
    _login(c)
    _refused(_callback(c, "code=A&state=%C3%A9"), "state_mismatch", env_set)


def test_a_state_older_than_5_minutes_is_refused(env_set, monkeypatch):
    c = _client()
    real = upstox_routes._clock
    monkeypatch.setattr(upstox_routes, "_clock", lambda: real() - 301)   # login 301 s ago
    st = _login(c)
    monkeypatch.setattr(upstox_routes, "_clock", real)
    _refused(_callback(c, f"code=A&state={st}"), "state_expired", env_set)
    assert upstox_routes.OAUTH_STATE_MAX_AGE_S == 300


@pytest.mark.parametrize("issued", ["missing", "unreadable", "future"])
def test_a_state_of_unknown_or_future_age_is_refused(env_set, monkeypatch, issued):
    """A start time that is missing (a Connect begun before the update that
    added it), cannot be read, or lies in the future (the clock moved) is not
    a valid age."""
    c = _client()
    real = upstox_routes._clock
    monkeypatch.setattr(upstox_routes, "_clock", {"missing": lambda: None,
                                                  "unreadable": lambda: "not-a-time",
                                                  "future": lambda: real() + 60}[issued])
    st = _login(c)
    monkeypatch.setattr(upstox_routes, "_clock", real)
    _refused(_callback(c, f"code=A&state={st}"), "state_expired", env_set)


def test_a_state_just_under_5_minutes_connects(env_set, monkeypatch):
    c = _client()
    real = upstox_routes._clock
    monkeypatch.setattr(upstox_routes, "_clock", lambda: real() - 290)
    st = _login(c)
    monkeypatch.setattr(upstox_routes, "_clock", real)
    r, post, _ = _callback(c, f"code=A&state={st}")
    assert "upstox_connected=1" in r.headers["location"] and post.called


def test_a_state_is_used_once(env_set):
    c = _client()
    st = _login(c)
    _callback(c, f"code=A&state={st}")
    current = state.engine().broker
    upstox_routes._USED_STATES.clear()       # a restart forgets the server's memory: the cookie's own pop refuses
    _refused(_callback(c, f"code=B&state={st}"), "state_missing", current)   # replay


def test_a_declined_return_uses_up_its_state(env_set):
    """Review of 9 Dec: a return carrying error= (the owner cancelled on
    Upstox) consumes the state too - it cannot be replayed with a code."""
    c = _client()
    st = _login(c)
    r, post, lines = _callback(c, f"error=access_denied&state={st}")
    assert r.headers["location"] == "/?upstox_error=access_denied" and not post.called
    assert "upstox_oauth_state" not in _session_keys(c)
    upstox_routes._USED_STATES.clear()       # a restart forgets the server's memory: the cookie's own pop refuses
    _refused(_callback(c, f"code=B&state={st}"), "state_missing", env_set)


def test_a_refused_callback_keeps_this_browsers_upstox_session(env_set):
    c = _client()
    st = _login(c)
    _callback(c, f"code=A&state={st}")                      # connected as "X"
    assert c.get("/upstox/status").json()["user_name"] == "X"
    current = state.engine().broker
    _login(c)
    _refused(_callback(c, "code=B&state=wrong"), "state_mismatch", current)
    status = c.get("/upstox/status").json()
    assert status["connected"] and status["user_name"] == "X"


def test_the_dashboard_explains_each_refusal(env_set):
    c = _client()
    for why in ("state_missing", "state_expired", "state_mismatch"):
        assert why in upstox_routes.CONNECT_NOTICES
        import html
        page = html.unescape(c.get(f"/?upstox_error={why}").text)    # the text carries an apostrophe
        assert upstox_routes.CONNECT_NOTICES[why][1][:60] in page


def test_an_old_copy_of_the_browser_cookie_cannot_reuse_a_state(env_set):
    """Round 3 (9 Dec): "used once" is held by the server too - a copy of the
    cookie taken before the callback still carries the state, and is refused."""
    c = _client()
    st = _login(c)
    old_cookies = dict(c.cookies)                    # the session as it was before the return
    r, post, _ = _callback(c, f"code=A&state={st}")
    assert "upstox_connected=1" in r.headers["location"] and post.called
    current = state.engine().broker
    c.cookies.clear()
    for k, v in old_cookies.items():
        c.cookies.set(k, v)
    _refused(_callback(c, f"code=B&state={st}"), "state_missing", current)



def _restore(c, cookies):
    c.cookies.clear()
    for k, v in cookies.items():
        c.cookies.set(k, v)


def test_an_old_copy_of_the_cookie_cannot_follow_a_declined_return_with_a_code(env_set):
    """Round 3: a declined return uses the state up on the server too, so a
    copy of the cookie taken before it cannot bring the same state back with a
    login code."""
    c = _client()
    st = _login(c)
    old_cookies = dict(c.cookies)
    r, post, _ = _callback(c, f"error=access_denied&state={st}")
    assert r.headers["location"] == "/?upstox_error=access_denied" and not post.called
    _restore(c, old_cookies)
    _refused(_callback(c, f"code=B&state={st}"), "state_missing", env_set)


def _session_keys(c):
    """The keys stored in the signed session cookie (Starlette: base64 JSON,
    then a timestamp and a signature)."""
    import base64
    import json
    raw = c.cookies.get("session")
    data = raw.split(".")[0]
    return set(json.loads(base64.b64decode(data + "=" * (-len(data) % 4))))


def test_disconnect_forgets_the_login_start_and_its_time(env_set):
    c = _client()
    _login(c)
    assert {"upstox_oauth_state", "upstox_oauth_state_at"} <= _session_keys(c)
    c.post("/upstox/disconnect", follow_redirects=False)
    assert not {"upstox_oauth_state", "upstox_oauth_state_at"} & _session_keys(c)


@pytest.mark.parametrize("outcome", ["refused", "connected"])
def test_the_login_journal_line_waits_for_the_book(env_set, outcome):
    """Round 3: the UPSTOX_CONNECT_FAILED / UPSTOX_CONNECTED line is added under
    the book's lock, never between a save's journal trim and its write."""
    import threading
    import time as _t
    c = _client()
    st = _login(c)
    p = state.portfolio()
    action = "UPSTOX_CONNECT_FAILED" if outcome == "refused" else "UPSTOX_CONNECTED"
    before = {id(e) for e in p.decision_journal}

    def new_lines():
        return [e for e in list(p.decision_journal) if id(e) not in before and e.get("action") == action]
    held, release = threading.Event(), threading.Event()

    def hold_the_book():
        with p._lock:
            held.set()
            release.wait(10)
    holder = threading.Thread(target=hold_the_book)
    holder.start()
    held.wait(5)
    query = "code=A&state=wrong" if outcome == "refused" else f"code=A&state={st}"
    caller = threading.Thread(target=lambda: _callback(c, query))
    caller.start()
    _t.sleep(0.5)
    try:
        assert new_lines() == []                   # waits while another step holds the book
    finally:
        release.set()
        holder.join(10)
        caller.join(30)
    assert len(new_lines()) == 1


def test_the_server_remembers_a_used_state_for_as_long_as_a_state_can_be_accepted(env_set, monkeypatch):
    """Review of 14 Dec: the server's used-state memory must outlast the 5-minute
    life of a state. A copy of the cookie replayed 299 s later (the state still
    young enough to pass the age check) is refused by that memory alone."""
    c = _client()
    t0 = [1_000_000.0]
    monkeypatch.setattr(upstox_routes, "_clock", lambda: t0[0])
    st = _login(c)
    old_cookies = dict(c.cookies)
    r, post, _ = _callback(c, f"code=A&state={st}")
    assert "upstox_connected=1" in r.headers["location"] and post.called
    current = state.engine().broker
    t0[0] += upstox_routes.OAUTH_STATE_MAX_AGE_S - 1
    _restore(c, old_cookies)
    _refused(_callback(c, f"code=B&state={st}"), "state_missing", current)
