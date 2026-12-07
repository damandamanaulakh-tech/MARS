"""Row X8 on the owner's own sale buttons (owner 7 Dec: "60 seconds"; no fresh
price at a sale = wait). The buttons read a price at most 30 s old (the
screen's cache keeps 120 s), and the booking refuses one older than 60 s."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from trading import quote_evidence as qe
from web import auth as auth_mod, state
from web.main import app
from web.tests.test_sell_not_vanish import _cleanup, _seed


def _client() -> TestClient:
    c = TestClient(app)
    c.post("/login", data={"email": "owner@sourceborn.in", "password": auth_mod._SEEDED_PWD})
    return c


def _batch(t, px, age):
    rec = datetime.now(timezone.utc) - timedelta(seconds=age)
    return qe.QuoteBatch({t: px}, evidence={t: qe.make(px, "upstox", received=rec)})


def test_owner_sell_reads_a_fresh_price_and_never_books_an_old_one(monkeypatch):
    asked = []

    def marks(tickers, max_age=120):
        asked.append(max_age)
        return _batch(tickers[0], 120.0, 90), True     # a price 90 s old
    monkeypatch.setattr(state, "marks", marks)
    p = _seed()
    try:
        r = _client().post("/positions/SELLME.NS/sell", data={"price": ""}, follow_redirects=False)
        assert asked and asked[-1] <= 30
        assert r.status_code == 303 and "price_too_old" in r.headers["location"]
        assert "SELLME.NS" in p.positions and not [t for t in p.trades if t.ticker == "SELLME.NS"]
        html = _client().get("/positions?error=price_too_old&t=SELLME.NS").text
        assert 'data-price-too-old="1"' in html
    finally:
        _cleanup(p)


def test_owner_sell_on_a_fresh_price_books(monkeypatch):
    monkeypatch.setattr(state, "marks", lambda tickers, max_age=120: (_batch(tickers[0], 120.0, 5), True))
    p = _seed()
    try:
        r = _client().post("/positions/SELLME.NS/sell", data={"price": ""}, follow_redirects=False)
        assert "sold=SELLME.NS" in r.headers["location"]
        assert [t.reason for t in p.trades if t.ticker == "SELLME.NS"] == ["OWNER_SELL"]
    finally:
        _cleanup(p)


def test_a_typed_price_is_the_owner_s_own_and_is_not_age_checked(monkeypatch):
    p = _seed()
    try:
        r = _client().post("/positions/SELLME.NS/sell", data={"price": "120"}, follow_redirects=False)
        assert "sold=SELLME.NS" in r.headers["location"]
    finally:
        _cleanup(p)


def test_close_all_leaves_a_name_whose_price_is_too_old(monkeypatch):
    asked = []

    def marks(tickers, max_age=120):
        asked.append(max_age)
        return _batch(tickers[0], 120.0, 90), True
    monkeypatch.setattr(state, "marks", marks)
    monkeypatch.setattr("web.market_gate.trading_blocked", lambda cfg: None)
    p = _seed()
    saved = dict(p.positions)
    p.positions = {"SELLME.NS": saved["SELLME.NS"]}
    try:
        r = _client().post("/positions/close-all", follow_redirects=False)
        assert asked and asked[-1] <= 30
        assert "SELLME.NS" in p.positions and "no_price=1" in r.headers["location"]
    finally:
        p.positions = {k: v for k, v in saved.items()}
        _cleanup(p)
