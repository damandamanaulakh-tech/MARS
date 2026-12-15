"""Row S12 (AUD-003; owner 8 Dec): the owner's buttons that change the book.

- Seed button removed (owner: "Remove it").
- + ADD MANUAL is one operation under the mode and book locks, and refuses
  when cash is short (owner: "Refuse if short").
- Sell / Close all / Sector exit sell anytime (owner: "Sell anytime"): each
  name is re-checked under the book lock; one another check sold first is
  skipped and reported, never an error page; Close all and Sector exit always
  write their journal line and save; the web server's event loop never waits.
- Owner sales apply today's split or bonus first (owner: "Yes, apply first").
- A cancelled limit order never fills; Cancel waits its turn (owner: "Yes").
"""
import threading
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from trading import orders, quote_evidence as qe
from trading.modes import MODE_LOCK, ModeBusy
from trading.paper import PaperPosition
from web import auth as auth_mod, state
from web.main import app
from web.tests.test_sell_not_vanish import _cleanup, _seed


def _client() -> TestClient:
    c = TestClient(app)
    c.post("/login", data={"email": "owner@sourceborn.in", "password": auth_mod._SEEDED_PWD})
    return c


def _fresh(tickers, px=120.0):
    return qe.QuoteBatch({t: px for t in tickers},
                         evidence={t: qe.make(px, "upstox") for t in tickers}), True


@pytest.fixture()
def book(monkeypatch):
    p = state.portfolio()
    saved_pos, saved_trades, saved_cash = dict(p.positions), list(p.trades), p.cash
    saved_journal = len(p.decision_journal)
    saves = []
    real_save = p.save
    monkeypatch.setattr(p, "save", lambda *a, **k: saves.append(1) or True)
    p.positions = {}
    p.cash = 1_000_000.0
    yield p, saves
    p.positions, p.trades[:], p.cash = saved_pos, saved_trades, saved_cash
    del p.decision_journal[saved_journal:]
    monkeypatch.setattr(p, "save", real_save)


def _hold(p, t, qty=10, entry=100.0, mode="nifty200_momentum"):
    p.positions[t] = PaperPosition(ticker=t, qty=qty, entry_price=entry, entry_date=datetime(2026, 7, 1),
                                   sector="IT", peak_price=entry, entry_score=70.0, reasoning="t",
                                   mode=mode, stop_price=entry * 0.95, target_price=entry * 1.2)


# --------------------------------------------------------------- the Seed button

def test_the_seed_button_and_its_route_are_gone(book):
    c = _client()
    r = c.post("/positions/seed-mine", follow_redirects=False)
    assert r.status_code in (404, 405)
    html = c.get("/positions").text
    assert "seed-mine" not in html and "SEED MY HOLDINGS" not in html
    from web.routes import positions as routes
    assert not hasattr(routes, "_SEED_JUNE_2026") and not hasattr(routes, "seed_mine")


# --------------------------------------------------------------- + ADD MANUAL

def _add(c, ticker="ADDME", qty=10, price=100.0):
    return c.post("/positions/new", data={"ticker": ticker, "qty": qty, "entry_price": price,
                                          "entry_date": "2026-11-20", "mode": "nifty200_momentum"},
                  follow_redirects=False)


def test_a_manual_add_records_once_and_a_second_tap_is_refused(book):
    p, saves = book
    c = _client()
    r1, r2 = _add(c), _add(c)
    assert r1.headers["location"] == "/positions"
    assert "already_held" in r2.headers["location"]
    assert p.cash == 1_000_000.0 - 1000.0                   # one debit
    assert p.positions["ADDME.NS"].trade_evidence["entry"]["outcome"] == "imported"


def test_a_manual_add_is_refused_when_cash_is_short(book):
    p, _ = book
    p.cash = 500.0
    r = _add(_client(), qty=10, price=100.0)
    assert "error=cash_short" in r.headers["location"] and "short=500" in r.headers["location"]
    assert "ADDME.NS" not in p.positions and p.cash == 500.0
    assert 'data-cash-short="1"' in _client().get(r.headers["location"]).text


def test_a_manual_add_waits_for_a_running_pass_and_then_says_busy(book, monkeypatch):
    p, _ = book
    monkeypatch.setattr("trading.modes.MODE_LOCK_WAIT_S", 0.2)
    held, release = threading.Event(), threading.Event()

    def pass_running():
        with MODE_LOCK:
            held.set()
            release.wait(5)
    th = threading.Thread(target=pass_running)
    th.start()
    held.wait(2)
    try:
        r = _add(_client())
    finally:
        release.set()
        th.join()
    assert "error=add_busy" in r.headers["location"]
    assert "ADDME.NS" not in p.positions and p.cash == 1_000_000.0


def test_two_concurrent_adds_debit_once(book):
    p, _ = book
    c1, c2 = _client(), _client()
    out = []
    ts = [threading.Thread(target=lambda c=c: out.append(_add(c).headers["location"])) for c in (c1, c2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(out)[0] == "/positions" and any("already_held" in o for o in out)
    assert p.cash == 1_000_000.0 - 1000.0


# --------------------------------------------------------------- Sell anytime

def test_selling_a_name_another_check_just_sold_says_so(book, monkeypatch):
    p, _ = book
    _hold(p, "GONE.NS")

    c = _client()                                  # log in first (the dashboard reads prices too)

    def marks(tickers, max_age=120):
        p.positions.pop("GONE.NS", None)          # the exit pass sold it while we fetched
        return _fresh(tickers)
    monkeypatch.setattr(state, "marks", marks)
    r = c.post("/positions/GONE.NS/sell", data={"price": ""}, follow_redirects=False)
    assert r.status_code == 303 and "error=already_sold" in r.headers["location"]
    assert 'data-already-sold="1"' in _client().get(r.headers["location"]).text


def test_close_all_skips_a_name_sold_meanwhile_and_always_journals_and_saves(book, monkeypatch):
    p, saves = book
    for t in ("A.NS", "B.NS", "C.NS"):
        _hold(p, t)
    eng = state.engine()
    real_close = eng._close
    calls = []

    def close(ticker, *a, **k):
        calls.append(ticker)
        if ticker == "A.NS":                       # the exit pass took B.NS meanwhile
            p.positions.pop("B.NS", None)
        return real_close(ticker, *a, **k)
    monkeypatch.setattr(eng, "_close", close)
    monkeypatch.setattr(state, "marks", lambda tickers, max_age=120: _fresh(tickers))
    r = _client().post("/positions/close-all", follow_redirects=False)
    assert r.status_code == 303 and "closed_all=2" in r.headers["location"]
    assert "already_sold=1" in r.headers["location"]
    line = [j for j in p.decision_journal if j.get("action") == "CLOSE_ALL"][-1]
    assert line["already_sold"] == ["B.NS"] and line["closed"] == 2
    assert saves and not p.positions
    assert 'data-already-sold-count="1"' in _client().get(r.headers["location"]).text


def test_a_refused_sale_in_close_all_leaves_the_name_open_and_still_journals(book, monkeypatch):
    p, saves = book
    _hold(p, "A.NS")
    _hold(p, "I.NS", mode="intraday")
    eng = state.engine()
    real_close = eng._close

    def close(ticker, *a, **k):
        if ticker == "I.NS":
            # 2026-12-09 (row S13 review): an intraday holding's after-close
            # refusal now counts as the market closing (it stops Close all;
            # pinned in test_owner_booking_after_close). This test keeps its
            # subject - any other refusal - with a cost-data refusal.
            raise ValueError("costs_rate_unavailable")
        return real_close(ticker, *a, **k)
    monkeypatch.setattr(eng, "_close", close)
    monkeypatch.setattr(state, "marks", lambda tickers, max_age=120: _fresh(tickers))
    r = _client().post("/positions/close-all", follow_redirects=False)
    assert r.status_code == 303 and "left_open=1" in r.headers["location"]
    line = [j for j in p.decision_journal if j.get("action") == "CLOSE_ALL"][-1]
    assert line["left_open"] == ["I.NS: costs_rate_unavailable"] and "I.NS" in p.positions
    assert saves


def test_close_all_stops_selling_when_the_market_closes_mid_way(book, monkeypatch):
    p, saves = book
    for t in ("A.NS", "B.NS"):
        _hold(p, t)
    from web import market_gate
    answers = iter([None, None])                           # route gate, A.NS; then closed
    monkeypatch.setattr(state, "marks", lambda tickers, max_age=120: _fresh(tickers))
    c = _client()
    monkeypatch.setattr(market_gate, "trading_blocked", lambda cfg=None: next(answers, "post_market"))
    r = c.post("/positions/close-all", follow_redirects=False)
    line = [j for j in p.decision_journal if j.get("action") == "CLOSE_ALL"][-1]
    assert line["closed"] == 1 and line["left_open"] == ["B.NS: market closed before it was reached"]
    assert "B.NS" in p.positions and saves


def test_the_web_server_answers_while_a_sale_waits_for_the_book(book, monkeypatch):
    # Review round 2 (8 Dec): a client that is not entered gives every request
    # its own event loop, so a sale blocking ITS loop could not delay /healthz
    # and the old inline route passed too. Entered, the client runs both
    # requests on one loop, as the live server does.
    from web import health_stats
    p, _ = book
    _hold(p, "WAIT.NS")
    monkeypatch.setattr(state, "marks", lambda tickers, max_age=120: _fresh(tickers))
    monkeypatch.setattr(health_stats, "start", lambda *a, **k: True)
    got = {}
    holding, release = threading.Event(), threading.Event()

    def save_in_progress():                             # a save holds the book
        with p._lock:
            holding.set()
            release.wait(4)
    holder = threading.Thread(target=save_in_progress)
    with TestClient(app) as c:
        c.post("/login", data={"email": "owner@sourceborn.in", "password": auth_mod._SEEDED_PWD})
        holder.start()
        holding.wait(2)
        th = threading.Thread(target=lambda: got.setdefault(
            "sell", c.post("/positions/WAIT.NS/sell", data={"price": ""}, follow_redirects=False)))
        th.start()
        time.sleep(0.3)
        t0 = time.monotonic()
        assert c.get("/healthz").status_code == 200
        took = time.monotonic() - t0
        assert "sell" not in got                        # still waiting for the book
        release.set()
        th.join(10)
    holder.join(5)
    assert took < 2.0, took
    assert "sold=WAIT.NS" in got["sell"].headers["location"]


def test_a_sale_waiting_for_the_book_never_blocks_the_event_loop(book, monkeypatch):
    # A wait for the book on the event loop would freeze every page and the
    # health check (the 28 Sep outage class). Run the route on one loop and
    # check that loop stays free while the sale waits.
    import asyncio
    from web.routes import positions as routes
    p, _ = book
    _hold(p, "WAIT.NS")
    monkeypatch.setattr(routes.auth, "current_user", lambda r: {"role": "owner"})
    monkeypatch.setattr(state, "marks", lambda tickers, max_age=120: _fresh(tickers))
    holding, release = threading.Event(), threading.Event()

    def save_in_progress():
        with p._lock:
            holding.set()
            release.wait(3)
    th = threading.Thread(target=save_in_progress)
    th.start()
    holding.wait(2)

    class Req:
        async def form(self):
            return {"price": ""}

    async def main():
        loop = asyncio.get_running_loop()
        task = asyncio.ensure_future(routes.sell_position(Req(), "WAIT.NS"))
        t0 = loop.time()
        await asyncio.sleep(0.2)
        free = loop.time() - t0
        release.set()
        return free, await task
    try:
        free, r = asyncio.run(main())
    finally:
        release.set()
        th.join()
    assert free < 1.0
    assert "sold=WAIT.NS" in r.headers["location"]


def test_a_sale_applies_today_s_split_first(book, monkeypatch):
    p, _ = book
    _hold(p, "SPLIT.NS", qty=10, entry=1000.0)
    eng = state.engine()

    def absorb(where, quotes=None, asked=None):
        pos = p.positions["SPLIT.NS"]
        pos.qty, pos.entry_price = 20, 500.0
        pos.ca_applied = ["SPLIT.NS|2026-12-08"]
    monkeypatch.setattr(eng, "_absorb_corporate_actions", absorb)
    # a typed price was typed on the pre-split screen: refused, nothing sold
    r = _client().post("/positions/SPLIT.NS/sell", data={"price": "990"}, follow_redirects=False)
    assert "error=split_applied" in r.headers["location"] and "SPLIT.NS" in p.positions
    # a live price sells the restated holding
    monkeypatch.setattr(eng, "_absorb_corporate_actions", lambda where, quotes=None, asked=None: None)
    monkeypatch.setattr(state, "marks", lambda tickers, max_age=120: _fresh(tickers, 495.0))
    r = _client().post("/positions/SPLIT.NS/sell", data={"price": ""}, follow_redirects=False)
    t = p.trades[-1]
    assert t.ticker == "SPLIT.NS" and t.qty == 20 and t.entry_price == 500.0


def test_close_all_applies_today_s_split_before_selling(book, monkeypatch):
    p, _ = book
    _hold(p, "SPLIT.NS", qty=10, entry=1000.0)
    eng = state.engine()
    seen = []

    def absorb(where, quotes=None, asked=None):
        seen.append(where)
        pos = p.positions["SPLIT.NS"]
        pos.qty, pos.entry_price = 20, 500.0
    monkeypatch.setattr(eng, "_absorb_corporate_actions", absorb)
    monkeypatch.setattr(state, "marks", lambda tickers, max_age=120: _fresh(tickers, 495.0))
    _client().post("/positions/close-all", follow_redirects=False)
    assert seen and p.trades[-1].qty == 20


# --------------------------------------------------------------- limit orders

def _order(p, status="open"):
    o = {"id": "ORD-T-1", "ticker": "LIM.NS", "limit_price": 100.0, "qty": 10, "status": status,
         "mode": "nifty200_momentum", "placed_at": datetime.utcnow().isoformat()}
    p.pending_orders.append(o)
    return o


def test_a_cancelled_order_never_fills(book):
    p, _ = book
    o = _order(p, status="cancelled")
    try:
        orders._fill_locked(state.engine(), o, 99.0, datetime.utcnow())
        assert o["status"] == "cancelled" and "LIM.NS" not in p.positions
    finally:
        p.pending_orders.remove(o)


def test_cancel_waits_its_turn_and_says_busy(book, monkeypatch):
    p, _ = book
    o = _order(p)
    held, release = threading.Event(), threading.Event()

    def pass_running():
        with MODE_LOCK:
            held.set()
            release.wait(5)
    th = threading.Thread(target=pass_running)
    th.start()
    held.wait(2)
    try:
        with pytest.raises(ModeBusy):
            orders.cancel(p, o["id"], timeout=0.1)
        assert o["status"] == "open"
    finally:
        release.set()
        th.join()
        p.pending_orders.remove(o)


def test_cancelling_an_order_that_already_filled_says_so(book):
    p, _ = book
    o = _order(p, status="filled")
    try:
        r = _client().post("/scan/order/cancel", data={"order_id": o["id"]}, follow_redirects=False)
        assert "error=order_not_open" in r.headers["location"] and o["status"] == "filled"
    finally:
        p.pending_orders.remove(o)


def test_a_typed_price_is_refused_when_the_quantity_changed_since_the_page(book, monkeypatch):
    # review of 8 Dec: the split refusal only fired when the button's own call
    # applied the split; a split applied by the 09:20 job first slipped through.
    p, _ = book
    _hold(p, "SPLIT.NS", qty=20, entry=500.0)      # already restated to 20 by another check
    eng = state.engine()
    monkeypatch.setattr(eng, "_absorb_corporate_actions", lambda where, quotes=None, asked=None: None)
    c = _client()
    r = c.post("/positions/SPLIT.NS/sell", data={"price": "990", "shown_qty": "10"}, follow_redirects=False)
    # Review round 2: a split another check applied is one of several reasons
    # the quantity can change, so the message is "quantity changed" (its text
    # names a split as one cause); "split_applied" is kept for the split this
    # button applied itself.
    assert "error=qty_changed" in r.headers["location"] and "SPLIT.NS" in p.positions
    r = c.post("/positions/SPLIT.NS/sell", data={"price": "495", "shown_qty": "20"}, follow_redirects=False)
    assert "sold=SPLIT.NS" in r.headers["location"] and p.trades[-1].qty == 20
    _hold(p, "SHOWN.NS", qty=7)
    assert 'name="shown_qty" value="7"' in c.get("/positions").text


def test_a_filled_order_is_never_flipped_to_cancelled_by_a_second_check(book):
    p, _ = book
    o = _order(p, status="filled")
    _hold(p, "LIM.NS")
    try:
        orders._fill(state.engine(), o, 99.0, datetime.utcnow())
        assert o["status"] == "filled"
        assert not [j for j in p.decision_journal if j.get("action") == "OWNER_ORDER_CANCELLED"
                    and j.get("order_id") == o["id"]]
    finally:
        p.pending_orders.remove(o)


def test_a_typed_sell_after_an_app_half_exit_says_the_quantity_changed_not_a_split(book, monkeypatch):
    """Review round 2 (8 Dec): the quantity can change since the page loaded for
    reasons other than a split - a danger half exit, a pyramid add. The refusal
    stays; the message no longer claims a split."""
    p, _ = book
    _hold(p, "XYZ.NS", qty=800)
    c = _client()
    p.positions["XYZ.NS"].qty = 400                     # the 10:30 pass sold half (danger EXIT_HALF)
    r = c.post("/positions/XYZ.NS/sell", data={"price": "512.50", "shown_qty": "800"},
               follow_redirects=False)
    assert r.headers["location"] == "/positions?error=qty_changed&t=XYZ.NS"
    assert p.positions["XYZ.NS"].qty == 400 and not any(t.ticker == "XYZ.NS" for t in p.trades)
    page = c.get(r.headers["location"]).text
    assert "data-qty-changed" in page and "data-split-applied" not in page


def test_a_refused_sell_of_an_ampersand_ticker_names_it_right(book, monkeypatch):
    """Review round 3 (9 Dec): the ticker in the message link is URL-encoded,
    so M&M.NS is not cut at the '&'."""
    p, _ = book
    _hold(p, "M&M.NS", qty=800)
    c = _client()
    p.positions["M&M.NS"].qty = 400
    r = c.post("/positions/M%26M.NS/sell", data={"price": "512.50", "shown_qty": "800"},
               follow_redirects=False)
    assert r.headers["location"] == "/positions?error=qty_changed&t=M%26M.NS"
    assert "M&amp;M.NS" in c.get(r.headers["location"]).text

