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


# ------------------------------------------------- the owner's BUY button

def _buy_fixture(monkeypatch, tmp_path, second):
    from trading.config import Config
    from trading.engine import TradingEngine
    from trading.paper import Portfolio
    from web import auth
    cfg = Config(state_dir=str(tmp_path), mode="swing", starting_capital=1_000_000)
    cfg.apply_mode_preset()
    cfg.cash_reserve_pct = 0
    p = Portfolio(cfg=cfg, cash=1_000_000)
    monkeypatch.setattr(p, "save", lambda: None)
    eng = TradingEngine(cfg, portfolio=p)
    monkeypatch.setattr(state, "cfg", lambda: cfg)
    monkeypatch.setattr(state, "portfolio", lambda: p)
    monkeypatch.setattr(state, "engine", lambda: eng)
    monkeypatch.setattr(auth, "current_user", lambda request: {"role": "owner"})
    calls = []

    def quotes(tickers, upstox_client=None):
        calls.append(list(tickers))
        if len(calls) == 1:
            return _batch(tickers[0], 100.0, 90)        # aged by the time the book is free
        return second(tickers[0])
    monkeypatch.setattr("trading.quote_router.fetch_quotes", quotes)
    return TestClient(app), p, calls


def test_owner_buy_re_prices_a_price_that_aged_and_books_on_the_fresh_one(monkeypatch, tmp_path):
    c, p, calls = _buy_fixture(monkeypatch, tmp_path, lambda t: _batch(t, 101.0, 0))
    r = c.post("/scan/buy", data={"ticker": "TEST", "qty": "10", "mode": "swing"}, follow_redirects=False)
    assert r.headers["location"] == "/positions" and len(calls) == 2
    assert p.positions["TEST.NS"].trade_evidence["entry"]["quote"]["price"] == 101.0


def test_owner_buy_with_no_fresh_price_says_so_and_buys_nothing(monkeypatch, tmp_path):
    c, p, calls = _buy_fixture(monkeypatch, tmp_path, lambda t: qe.QuoteBatch())
    r = c.post("/scan/buy", data={"ticker": "TEST", "qty": "10", "mode": "swing"}, follow_redirects=False)
    assert "error=quote_older_than_60s" in r.headers["location"] and "TEST.NS" not in p.positions
    html = c.get(r.headers["location"]).text
    assert 'data-buy-price-too-old="1"' in html and "Scan failed" not in html
