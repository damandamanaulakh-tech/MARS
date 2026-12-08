"""Row S35 (goal R05; owner "OK", 3 Dec: "5 minutes"): the Upstox login's
security state must be present on both sides, match, be at most 5 minutes old
and be used once. A refused callback never reaches the token exchange and
leaves the current Upstox connection untouched."""
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from web import auth as auth_mod, state
from web.main import app
from web.routes import upstox as upstox_routes


@pytest.fixture()
def env_set(monkeypatch):
    monkeypatch.setenv("UPSTOX_API_KEY", "k")
    monkeypatch.setenv("UPSTOX_API_SECRET", "s")
    monkeypatch.setenv("UPSTOX_REDIRECT_URI", "http://testserver/upstox/callback")
    eng = state.engine()
    prev = eng.broker
    from datetime import datetime
    from trading.brokers.upstox import UpstoxClient
    sentinel = UpstoxClient(api_key="k", api_secret="s",   # "the current connection"
                            redirect_uri="http://testserver/upstox/callback",
                            access_token="OLD", user_name="Owner",
                            connected_at=datetime.utcnow().isoformat())
    eng.broker = sentinel
    yield sentinel
    eng.broker = prev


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


def _refused(r, why, current, posted):
    assert r.status_code == 303 and f"upstox_error={why}" in r.headers["location"]
    assert state.engine().broker is current   # the connection is untouched
    posted.assert_not_called()                # the code was never exchanged


def test_a_valid_recent_login_connects(env_set):
    c = _client()
    st = _login(c)
    with _exchange_ok() as post:
        r = c.get(f"/upstox/callback?code=A&state={st}", follow_redirects=False)
    assert "upstox_connected=1" in r.headers["location"] and post.called


def test_a_callback_without_state_is_refused(env_set):
    c = _client()
    _login(c)
    with _exchange_ok() as post:
        r = c.get("/upstox/callback?code=A", follow_redirects=False)
    _refused(r, "state_missing", env_set, post)


def test_a_callback_with_no_login_started_is_refused(env_set):
    c = _client()                              # the session holds no state
    with _exchange_ok() as post:
        r = c.get("/upstox/callback?code=A&state=anything", follow_redirects=False)
    _refused(r, "state_missing", env_set, post)


def test_a_wrong_state_is_refused(env_set):
    c = _client()
    _login(c)
    with _exchange_ok() as post:
        r = c.get("/upstox/callback?code=A&state=wrong", follow_redirects=False)
    _refused(r, "state_mismatch", env_set, post)


def test_a_state_older_than_5_minutes_is_refused(env_set, monkeypatch):
    c = _client()
    real = upstox_routes._clock
    monkeypatch.setattr(upstox_routes, "_clock", lambda: real() - 301)   # login 301 s ago
    st = _login(c)
    monkeypatch.setattr(upstox_routes, "_clock", real)
    with _exchange_ok() as post:
        r = c.get(f"/upstox/callback?code=A&state={st}", follow_redirects=False)
    _refused(r, "state_expired", env_set, post)
    assert upstox_routes.OAUTH_STATE_MAX_AGE_S == 300


def test_a_state_just_under_5_minutes_connects(env_set, monkeypatch):
    c = _client()
    real = upstox_routes._clock
    monkeypatch.setattr(upstox_routes, "_clock", lambda: real() - 290)
    st = _login(c)
    monkeypatch.setattr(upstox_routes, "_clock", real)
    with _exchange_ok() as post:
        r = c.get(f"/upstox/callback?code=A&state={st}", follow_redirects=False)
    assert "upstox_connected=1" in r.headers["location"] and post.called


def test_a_state_is_used_once(env_set):
    c = _client()
    st = _login(c)
    with _exchange_ok():
        c.get(f"/upstox/callback?code=A&state={st}", follow_redirects=False)
    current = state.engine().broker
    with _exchange_ok() as post:
        r = c.get(f"/upstox/callback?code=B&state={st}", follow_redirects=False)   # replay
    _refused(r, "state_missing", current, post)


def test_the_dashboard_explains_each_refusal(env_set):
    c = _client()
    for why in ("state_missing", "state_expired"):
        assert why in upstox_routes.CONNECT_NOTICES
        page = c.get(f"/?upstox_error={why}").text
        assert upstox_routes.CONNECT_NOTICES[why][1][:40] in page
