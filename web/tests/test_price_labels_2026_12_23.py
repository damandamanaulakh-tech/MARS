"""Row D23: one wording for where a price comes from, and the header's three facts."""
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from trading import quote_evidence as qe, quote_router
from trading.paper import PaperPosition
from web import auth, price_labels as pl, state

FETCH = quote_router.fetch_quotes                                               # the shared setup replaces it in every web test
NOW = datetime(2026, 12, 23, 6, 30, tzinfo=timezone.utc)                        # Wednesday 12:00 in India


def _pos(t="TCS.NS", entry=100.0, mark=None):
    p = PaperPosition(ticker=t, qty=10, entry_price=entry, entry_date=datetime(2026, 12, 1), sector="IT", peak_price=entry, entry_score=70.0, reasoning="t")
    p.last_mark = mark or {}
    return p


def _batch(price, source, provider=None, t="TCS.NS", **k):
    b = qe.QuoteBatch({t: price})
    b.evidence[t] = qe.make(price, source, received=NOW, provider_at=provider, **k)
    return b


KEPT = {"price": 90.0, "source": "quote_response", "received_at": "2026-12-22T09:59:00+00:00", "asof": None}


@pytest.mark.parametrize("batch,mark,want", [
    (_batch(110.0, "upstox"), KEPT, ("live", 110.0, "live price")),
    (_batch(110.0, "upstox_1min_delayed", "2026-12-23T11:58:00+05:30", interval="1m"), KEPT, ("delayed", 110.0, "about 1 min delayed")),
    (_batch(110.0, "upstox_1min_delayed", "2026-12-23T10:02:00+05:30", interval="1m"), KEPT, ("minute", 110.0, "1-minute price, 10:02")),
    (_batch(110.0, "upstox_1min_delayed", "2026-12-22T15:29:00+05:30", interval="1m"), KEPT, ("minute", 110.0, "1-minute price, 22 Dec 15:29")),
    (_batch(110.0, "yf_close"), KEPT, ("daily_close", 110.0, "last daily close")),
    ({}, KEPT, ("kept", 90.0, "last kept price, 22 Dec 15:29")),
    ({}, {**KEPT, "asof": "2026-12-21", "source": "stored_close"}, ("kept", 90.0, "last kept price, close of 2026-12-21")),
    ({}, {**KEPT, "price": 100.0, "source": "entry_fill", "asof": "2026-12-23"}, ("entry", 100.0, "entry price, not the market")),
    ({}, {**KEPT, "asof": "2026-12-22"}, ("kept", 90.0, "last kept price, 22 Dec 15:29")),
    ({}, None, ("entry", 100.0, "entry price, not the market")),
    ({"TCS.NS": float("nan")}, None, ("entry", 100.0, "entry price, not the market")),
])
def test_each_price_says_what_it_is(batch, mark, want, monkeypatch):
    monkeypatch.delenv("SB_IGNORE_MARKET_HOURS", raising=False)
    got = pl.of(_pos(mark=mark), batch, NOW)
    assert (got["kind"], got["price"], got["text"]) == want


@pytest.mark.parametrize("utc,day", [("2026-12-23T16:35", "23 Dec"), ("2026-12-23T03:00", "22 Dec"), ("2026-12-27T05:00", "24 Dec"),
                                     ("2026-12-23T03:29:59", "22 Dec"), ("2026-12-23T03:30", ""), ("2026-12-23T03:44:59", ""), ("2026-12-27T03:40", "24 Dec")])
def test_a_shut_market_repeats_the_last_trade(utc, day, monkeypatch):
    """22:05 on Wednesday, 08:30 before the open, and Sunday after the Christmas holiday. From 09:00
    the pre-open may already have matched today's first price: no day is named until 09:15."""
    monkeypatch.delenv("SB_IGNORE_MARKET_HOURS", raising=False)
    now = datetime.fromisoformat(utc).replace(tzinfo=timezone.utc)
    b = qe.QuoteBatch({"TCS.NS": 110.0}); b.evidence["TCS.NS"] = qe.make(110.0, "upstox", received=now)
    got = pl.of(_pos(mark=KEPT), b, now)
    assert (got["kind"], got["price"], got["text"]) == ("closed", 110.0, "last traded price" + (f", {day}" if day else ""))


def test_the_mark_a_buy_leaves_is_no_market_price(tmp_path):
    """The engine's own mark after a buy, not one written by hand."""
    from trading.portfolio_marks import remember
    p = _pos(); remember(p, 100.0, "entry_fill", NOW, asof="2026-12-23")
    assert pl.of(p, {}, NOW)["text"] == "entry price, not the market"
    src = open(pl.__file__.replace("web/price_labels.py", "trading/engine.py")).read()
    assert '"entry_fill", now' in src


def test_a_book_in_one_line():
    assert pl.summary([]) == "no open positions" and pl.summary(["live"] * 2) == "all 2: live price" and pl.summary(["entry"]) == "all 1: entry price, not the market"
    assert pl.summary(["entry", "live", "kept", "live"]) == "2 live price, 1 last kept price, 1 entry price"


# ------------------------------------------------------------ the header
class Broker:
    def __init__(self, left=15.5, token="t", name=None, refused=None):
        self.left, self.access_token, self.user_name, self.refused_at = left, token, name, refused

    def is_connected(self):
        return bool(self.access_token)

    def hours_until_expiry(self):
        return self.left


@pytest.fixture
def header(monkeypatch):
    eng = SimpleNamespace(broker=None)
    monkeypatch.setattr(state, "_ENGINE", eng); monkeypatch.setattr(quote_router, "LAST_LIVE", {})
    monkeypatch.delenv("SB_IGNORE_MARKET_HOURS", raising=False)
    def ask(broker, cookie=None, last=None, now=NOW):
        eng.broker = broker
        quote_router.LAST_LIVE.clear()
        if last is not None:
            quote_router.LAST_LIVE["at"] = now - timedelta(minutes=last)
        return pl.login(SimpleNamespace(session=cookie or {}), now)
    return ask


COOKIE = {"upstox_token": "x", "upstox_user_name": "A NAME"}


def test_the_three_facts(header):
    got = header(Broker(name="A NAME"), last=2)
    assert got == {"name": "A NAME", "works": True, "good": True, "login": "login works until 03:30", "price": "last live price 11:58"}
    assert header(None) is None and header(Broker(token=None)) is None


def test_a_cookie_is_no_login(header):
    """The old badge was green for as long as the browser kept its cookie."""
    for broker in (None, Broker(left=0.0), Broker(token=None)):
        got = header(broker, COOKIE, last=2)
        assert (got["works"], got["good"], got["login"]) == (False, False, "login expired, connect again")


def test_the_name_is_the_logins_not_the_browsers(header):
    assert header(Broker(name="B NAME"), COOKIE, last=1)["name"] == "B NAME" and header(Broker(), COOKIE, last=1)["name"] == "connected"
    assert header(None, COOKIE)["name"] == "A NAME"                              # no working login: whose it was


def test_a_real_client_ends_at_half_past_three(header):
    from trading.brokers.upstox import UpstoxClient
    c = UpstoxClient("k", "s", "u", access_token="t", connected_at=(datetime.utcnow() - timedelta(minutes=5)).isoformat())
    assert header(c, now=datetime.now(timezone.utc))["login"] == "login works until 03:30"


def test_a_refused_login_says_so_at_any_hour(header, monkeypatch):
    """HTTP 401 with a token the clock still allows (RUN-20261114-02)."""
    import httpx
    from trading.brokers import upstox
    c = upstox.UpstoxClient("k", "s", "u", access_token="t", connected_at=datetime.utcnow().isoformat())
    code = [401]
    monkeypatch.setattr(upstox.httpx, "get", lambda url, **k: httpx.Response(code[0], request=httpx.Request("GET", url), json={"data": {}}))
    assert c.get_ltp(["NSE_EQ|X"]) == {} and c.refused_at is not None
    c.refused_at = datetime(2026, 12, 23, 5, 31, tzinfo=timezone.utc)
    for now in (NOW, datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc)):
        got = header(c, COOKIE, last=1, now=now)
        assert (got["works"], got["good"], got["login"]) == (False, False, "Upstox refused the login at 11:01, connect again")
    code[0] = 500; c.get_ltp(["NSE_EQ|X"]); assert c.refused_at is not None        # a server fault says nothing about the login
    code[0] = 200; c.get_ltp(["NSE_EQ|X"]); assert c.refused_at is None
    code[0] = 500; c.get_ltp(["NSE_EQ|X"]); assert c.refused_at is None


def test_no_live_price_for_a_while_is_not_green(header):
    assert header(Broker(), COOKIE, last=14)["good"] is True
    got = header(Broker(), COOKIE, last=16)
    assert got["works"] is True and got["good"] is False and got["price"] == "last live price 11:44"
    never = header(Broker(), COOKIE)
    assert never["good"] is False and never["price"] == "no live price since the app started"
    evening = header(Broker(), COOKIE, last=200, now=datetime(2026, 12, 23, 14, 0, tzinfo=timezone.utc))
    assert evening["good"] is True                                              # a shut market sends nothing new
    assert header(Broker(left=None), COOKIE, last=1)["login"] == "login works, end time unknown"


def test_the_engines_login_shows_on_any_device(header):
    assert header(Broker(), last=1)["name"] == "connected"


def test_only_a_real_time_price_sets_the_time(monkeypatch):
    open_now = [True]; monkeypatch.setattr(quote_router, "is_market_open", lambda: open_now[0])
    monkeypatch.setattr(quote_router, "LAST_LIVE", {}); monkeypatch.setattr(quote_router, "to_instrument_keys", lambda ts: {t: f"K|{t}" for t in ts})
    monkeypatch.setattr(quote_router, "fetch_quotes_yf", lambda ts: {}); monkeypatch.setattr(quote_router, "_intraday_fallback", lambda ts, client=None, cap=120: _batch(9.0, "upstox_1min_delayed", t=ts[0]))
    client = SimpleNamespace(is_connected=lambda: True, get_ltp=lambda keys: {})
    FETCH(["TCS.NS"], client)
    assert quote_router.LAST_LIVE == {}
    client.get_ltp = lambda keys: {"K|TCS.NS": 100.0}
    open_now[0] = False; FETCH(["TCS.NS"], client); assert quote_router.LAST_LIVE == {}      # after the close it is the last trade, repeated
    open_now[0] = True; FETCH(["TCS.NS"], client)
    assert abs((datetime.now(timezone.utc) - quote_router.LAST_LIVE["at"]).total_seconds()) < 5


# ------------------------------------------------------------ the pages agree
@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient
    from web.main import app
    c = TestClient(app)
    c.__enter__()
    assert c.post("/login", data={"email": "owner@sourceborn.in", "password": auth._SEEDED_PWD}).status_code == 200
    p = state.portfolio()
    book = {t: _pos(t, mark=m) for t, m in (("TCS.NS", None), ("INFY.NS", KEPT), ("WIPRO.NS", None))}
    monkeypatch.setattr(p, "positions", book); monkeypatch.setattr(p, "save", lambda *a, **k: None)
    batch = qe.QuoteBatch({"TCS.NS": 110.0}); batch.evidence["TCS.NS"] = qe.make(110.0, "upstox")
    monkeypatch.setattr(state, "marks", lambda tickers, *a, **k: (qe.select(batch, lambda t, v: t in tickers), True))
    return c


def _text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).replace("&#39;", "'")


def test_dashboard_positions_risk_and_the_download_say_the_same(client):
    kept = "last kept price, 22 Dec 15:29" if datetime.now().date().isoformat() != "2026-12-22" else "last kept price, 15:29"
    assert "1 live price, 1 last kept price, 1 entry price" in _text(client.get("/").text)
    html = client.get("/positions").text
    assert sorted(re.findall(r'data-price-kind="(\w+)">([^<]+)<', html)) == [("entry", "entry price, not the market"), ("kept", kept), ("live", "live price")]
    risk = _text(client.get("/risk").text)
    assert kept in risk and "entry price, not the market" in risk
    from web.routes.reports_routes import _generate_all
    rows = open(_generate_all(only="positions")["positions"]).read()
    assert kept in rows and "live price" in rows and ",90.0" in rows


def test_a_split_day_reads_the_same_in_the_download(client, monkeypatch):
    """A 1:1 bonus due today and not applied: 45 is the new basis, the holding is on the old one."""
    batch = qe.QuoteBatch({"INFY.NS": 45.0}); batch.evidence["INFY.NS"] = qe.make(45.0, "upstox")
    monkeypatch.setattr(state, "marks", lambda tickers, *a, **k: (qe.select(batch, lambda t, v: t in tickers), True))
    monkeypatch.setattr(state.engine(), "_ca_due_not_applied", lambda names, day: {"INFY.NS"})
    from web.routes.reports_routes import _generate_all
    row = next(x for x in open(_generate_all(only="positions")["positions"]).read().splitlines() if x.startswith("INFY"))
    assert ",90.0" in row and "last kept price" in row and ",45.0" not in row
    kinds = re.findall(r'data-price-kind="(\w+)">', client.get("/positions").text)
    assert sorted(kinds) == ["entry", "entry", "kept"] and "2 entry price" in _text(client.get("/").text)


def test_the_dashboard_values_a_holding_at_its_last_kept_price(client, monkeypatch):
    from web import market_panels
    seen = {}
    real = market_panels.fund_summary
    monkeypatch.setattr(market_panels, "fund_summary", lambda p, cfg, prices, kinds: seen.update(prices=prices, kinds=kinds) or real(p, cfg, prices, kinds))
    client.get("/")
    assert seen["prices"] == {"TCS.NS": 110.0, "INFY.NS": 90.0, "WIPRO.NS": 100.0} and seen["kinds"] == ["live", "kept", "entry"]


def test_the_header_on_a_page(client, monkeypatch):
    eng = state.engine()
    monkeypatch.setattr(eng, "broker", Broker())
    monkeypatch.setattr(quote_router, "LAST_LIVE", {"at": datetime.now(timezone.utc)})
    html = client.get("/risk").text
    assert 'data-upstox-login="good"' in html and "login works until" in html and "last live price" in html
    monkeypatch.setattr(eng, "broker", Broker(left=0.0))
    monkeypatch.setattr(state, "_heal_stale_broker", lambda: None)
    html = client.get("/risk").text
    assert 'data-upstox-login="expired"' in html or "Connect Upstox" in html
