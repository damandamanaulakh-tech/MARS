"""Row S13 (EXR-13 / R07; owner "OK"): the owner's buttons re-check market
hours at the booking itself, and the session ends at 15:30:00 to the second.

- A Sell that passed the page's check at 15:29:59 but reaches its booking after
  15:30:00 books nothing; the owner is told the market closed.
- Close all and Sector exit stop at the first name the close reaches; the rest
  stay open and are reported; the CLOSE_ALL line and the save are still written.
- An owner BUY reaching its booking after the close books nothing.
- The page's own check reads 15:30:20 IST as closed ("after_close")."""
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from web import market_gate, state
from web.tests.test_owner_book_writes_2026_12_08 import _client, _fresh, _hold, book  # noqa: F401


def _close_at_booking(monkeypatch, eng, after=0):
    """The engine's clock reads the market open for the first `after` bookings,
    then closed - the close passes between the page's check and the booking.
    The shared engine's once-a-day memory of MARKET_CLOSED_AT_BOOKING lines is
    cleared so an earlier test cannot hide this test's line."""
    monkeypatch.setattr(eng, "_mcab_seen", None, raising=False)
    calls = {"n": 0}

    def allowed(now=None):
        calls["n"] += 1
        return calls["n"] <= after
    monkeypatch.setattr(eng, "_trading_allowed", allowed)
    return calls


def test_a_sell_reaching_its_booking_after_the_close_books_nothing(book, monkeypatch):
    p, saves = book
    _hold(p, "LATE.NS")
    eng = state.engine()
    monkeypatch.setattr(state, "marks", lambda t, **k: _fresh(t))
    _close_at_booking(monkeypatch, eng)
    c = _client()
    n_trades, n_journal = len(p.trades), len(p.decision_journal)   # the shared book keeps earlier tests' rows
    r = c.post("/positions/LATE.NS/sell", data={"price": ""}, follow_redirects=False)
    assert r.status_code == 303
    assert "error=market_closed" in r.headers["location"] and "state=after_close" in r.headers["location"]
    assert "LATE.NS" in p.positions and len(p.trades) == n_trades
    assert saves                                      # review of 9 Dec: the refusal line survives a restart
    lines = [j for j in p.decision_journal[n_journal:] if j.get("ticker") == "LATE.NS"]
    assert [j["action"] for j in lines] == ["MARKET_CLOSED_AT_BOOKING"]
    assert lines[0]["side"] == "SELL"


def test_close_all_stops_at_the_close_and_still_journals_and_saves(book, monkeypatch):
    p, saves = book
    for t in ("A1.NS", "B2.NS", "C3.NS"):
        _hold(p, t)
    eng = state.engine()
    monkeypatch.setattr(state, "marks", lambda t, **k: _fresh(t))
    _close_at_booking(monkeypatch, eng, after=1)          # A1 books, the close reaches B2
    c = _client()
    n_journal = len(p.decision_journal)
    r = c.post("/positions/close-all", follow_redirects=False)
    assert r.status_code == 303 and "closed_all=1" in r.headers["location"]
    assert "left_open=2" in r.headers["location"]
    assert "A1.NS" not in p.positions and "B2.NS" in p.positions and "C3.NS" in p.positions
    mcab = [j for j in p.decision_journal[n_journal:] if j.get("action") == "MARKET_CLOSED_AT_BOOKING"]
    assert [j["ticker"] for j in mcab] == ["B2.NS"]           # C3 is never attempted
    line = [j for j in p.decision_journal[n_journal:] if j.get("action") == "CLOSE_ALL"][-1]
    assert line["closed"] == 1 and len(line["left_open"]) == 2
    assert all("market closed" in s for s in line["left_open"])
    assert saves


def test_an_owner_buy_reaching_its_booking_after_the_close_books_nothing(book, monkeypatch):
    p, saves = book
    eng = state.engine()
    from web.tests.test_order_ticket import _mock_quotes
    _mock_quotes(monkeypatch, 500.0)
    calls = _close_at_booking(monkeypatch, eng)
    c = _client()
    n_journal = len(p.decision_journal)
    r = c.post("/scan/buy", data={"ticker": "TCS", "qty": "3"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/scan?error=market_closed&state=after_close"
    assert calls["n"] >= 1                            # the booking itself asked the clock
    assert "TCS.NS" not in p.positions
    lines = [j for j in p.decision_journal[n_journal:] if j.get("action") == "MARKET_CLOSED_AT_BOOKING"]
    assert [(j["ticker"], j["side"]) for j in lines] == [("TCS.NS", "BUY")]
    # review of 9 Dec: the refused BUY's decision is journaled and saved like every refusal
    assert saves
    assert [(j["ticker"], j.get("why")) for j in p.decision_journal[n_journal:]
            if j.get("action") == "SCAN_DECISION"] == [("TCS.NS", "market_closed_at_booking")]

    # inside the session the same buy books (the test is not vacuous)
    monkeypatch.setattr(eng, "_trading_allowed", lambda now=None: True)
    r = c.post("/scan/buy", data={"ticker": "TCS", "qty": "3"}, follow_redirects=False)
    assert "TCS.NS" in p.positions and p.positions["TCS.NS"].qty == 3


def test_the_page_check_ends_the_session_at_15_30_00(monkeypatch):
    """The shared calendar reads the whole 15:30 minute as open; the page's
    check (the owner's buttons) ends the session at 15:30:00 to the second,
    exactly as the engine does. Tue 8 Dec 2026 is a trading day."""
    from freezegun import freeze_time
    monkeypatch.delenv("SB_IGNORE_MARKET_HOURS", raising=False)
    for ist, want in (("15:29:59", None), ("15:30:00", None),
                      ("15:30:20", "after_close"), ("15:31:00", "after_close"),
                      ("09:14:59", "pre_open")):
        h, m, sec = (int(x) for x in ist.split(":"))
        utc = datetime(2026, 12, 8, h, m, sec) - timedelta(hours=5, minutes=30)
        with freeze_time(utc):
            got = market_gate.trading_blocked(None)
        assert got == want, (ist, got)


def test_an_intraday_sale_refused_after_the_close_shows_the_market_closed_notice(book, monkeypatch):
    """Review of 9 Dec: an intraday holding's own after-close refusal reaches the
    owner as the market-closed notice, not as "not sold: intraday_market_closed"."""
    import trading.intraday_recovery as ir
    p, saves = book
    _hold(p, "DAYX.NS", mode="intraday")
    monkeypatch.setattr(state, "marks", lambda t, **k: _fresh(t))
    monkeypatch.setattr(market_gate, "trading_blocked", lambda cfg=None: None)   # the page's check at 15:29:59
    monkeypatch.setattr(ir, "in_session", lambda now: False)   # 15:30:00 passed at the booking
    c = _client()
    n_journal = len(p.decision_journal)
    r = c.post("/positions/DAYX.NS/sell", data={"price": ""}, follow_redirects=False)
    assert r.headers["location"] == "/positions?error=market_closed&state=after_close"
    assert "DAYX.NS" in p.positions and saves
    # round 3: the booking check never ran, so the held decision is the journal line
    held = [j for j in p.decision_journal[n_journal:] if j.get("ticker") == "DAYX.NS"]
    assert [(j["action"], j["why"]) for j in held] == [("EXIT_DECISION", "intraday_market_closed")]



# ------------------------------------- final check, review of 14 Dec

def test_the_order_ticket_states_the_validity_rule_and_the_table_reads_ist():
    """The ticket, the placed banner and the journal state the real rule
    (valid until 15:25 of the trading day; placed after 15:25 or on a closed
    day, until the next trading day's 15:25), not "valid for the day"; the
    resting-orders table shows the placement and the end of validity in IST
    (the rule turns on the IST time - a UTC stamp made a live order look
    expired)."""
    import html
    from web import auth as auth_mod, state
    from fastapi.testclient import TestClient
    from web.main import app
    p = state.portfolio()
    saved_orders, saved_journal = list(p.pending_orders), list(p.decision_journal)
    p.pending_orders[:] = [{"id": "ORD-IST", "ticker": "INFY.NS", "qty": 2, "limit_price": 450.0,
                            "status": "open", "mode": "nifty200_momentum",
                            "placed": "2026-12-08T10:10:00",            # 15:40 IST, Tue 8 Dec
                            "stop_pct": None, "target_pct": None}]
    try:
        c = TestClient(app)
        c.post("/login", data={"email": "owner@sourceborn.in", "password": auth_mod._SEEDED_PWD})
        page = html.unescape(c.get("/scan?error=order_placed").text)
        assert "valid until 15:25 of their trading day" in page
        assert "by 15:25 of its trading day (the next trading day when placed after 15:25" in page
        assert "expire 15:25 ·" not in page and "today, else expires at 15:25" not in page
        assert "2026-12-08 15:40 IST" in page                             # placed, in IST
        assert "Wed 09 Dec, 15:25 IST" in page                            # the next trading day
        from trading import orders
        before = {id(e) for e in p.decision_journal}
        p.pending_orders.clear()
        orders.place_limit(p, ticker="TCS.NS", limit_price=3000.0)
        why = [e["why"] for e in p.decision_journal
               if id(e) not in before and e.get("action") == "OWNER_ORDER_PLACED"]
        assert why and "valid until 15:25 of its trading day" in why[0]
        assert "next trading day when placed after 15:25" in why[0] and "valid for the day" not in why[0]
    finally:
        p.pending_orders[:] = saved_orders
        p.decision_journal[:] = saved_journal
