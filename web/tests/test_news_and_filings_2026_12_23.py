"""Rows D6, D40, D41 on the screens: the stock card's news, filings, option pool and
re-value; the news job; new orders on Scan; the market's headlines on the Den."""
import json
import re
from datetime import datetime
from html import unescape
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from trading import company_filings as cf, external_panels, news_feed as nf, shareholding_filing as sf, world_news as wn
from web import auth, clock, company_news as cn, db, market_panels as mp, news_jobs as nj, resource_feed, revalue, scheduler, state, valuation_view as vv

ROOT = Path(__file__).resolve().parents[2]
SALES = cn.sales_crore                      # the World below replaces it
REAL = json.loads((ROOT / "trading/tests/fixtures/nse_announcements_2026-12-22.json").read_text())


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    from web.main import app
    c = TestClient(app)
    c.__enter__()
    assert c.post("/login", data={"email": "owner@sourceborn.in", "password": auth._SEEDED_PWD}).status_code == 200
    return c


def words(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


class World:
    """The outside world: NSE, Google News and the database, each of which can fail."""
    def __init__(self):
        self.now, self.t, self.asked, self.down, self.days = datetime(2026, 12, 22, 18, 0, tzinfo=clock.IST), 1000.0, [], set(), {}
        self.sales, self.titles = (21000.0, "2026-03-31"), ["KEC wins order <b>today</b>", "KEC shares fall"]

    def ask(self, what):
        self.asked.append(what)
        if what.split()[0] in self.down:
            raise RuntimeError("down")

    def fetch(self, start, end, symbol="", timeout=0):
        self.ask(f"nse {start} {end} {symbol}")
        return cf.parse(REAL)

    def heads(self, ticker, limit=0, attempts=0, timeout=0, newest=False):
        assert newest                                                 # the page shows the newest of all
        self.asked.append(f"google {ticker} {limit} {attempts}")
        return None if "google" in self.down else [nf.Headline(t, "Tue, 22 Dec 2026 20:23:00", "Mint", url="https://news.example/1") for t in self.titles]

    def pool(self, symbol):
        self.ask(f"pool {symbol}")
        return {"shares": 1e9, "options": 1e7, "waiting": 2e7, "pct": 2.0, "day": "2026-09-30"}

    def save(self, feed, doc):
        self.days.setdefault(feed, {})[doc["day"]] = json.loads(json.dumps(doc))
        return "refuse" not in self.down

    def load(self, feed, limit, strict=False):
        if "db" in self.down:
            if strict:
                raise RuntimeError("down")
            return []
        return [self.days.get(feed, {})[d] for d in sorted(self.days.get(feed, {}), reverse=True)][:limit]


@pytest.fixture
def world(monkeypatch):
    w = World()
    monkeypatch.setattr(clock, "ist_now", lambda: w.now); monkeypatch.setattr(cn.time, "monotonic", lambda: w.t)
    monkeypatch.setattr(cf, "fetch", w.fetch); monkeypatch.setattr(nf, "fetch_headlines", w.heads); monkeypatch.setattr(sf, "latest", w.pool)
    monkeypatch.setattr(cn, "sales_crore", lambda t: w.sales)
    monkeypatch.setattr(db, "save_nse_day", w.save); monkeypatch.setattr(db, "load_nse_days", w.load); monkeypatch.setattr(db, "is_connected", lambda: True)
    cn._KEPT.clear()
    yield w
    cn._KEPT.clear()


# ------------------------------------------------------------------ the stock card
def test_the_card_shows_the_order_as_a_share_of_sales(client, world):
    html = client.get("/chart/KEC/news").text
    assert 'data-order-crore="2135.0"' in html and 'data-order-share="10.2"' in html
    said = words(html)
    assert "Order: ₹2,135.00 crore = 10.2% of last year's sales (year to 2026-03-31)" in said and "check the document" in said
    assert "Options and convertibles not yet turned into shares: 2.0 crore, 2.0% of the shares (1.0 crore are employee options), on 2026-09-30." in said
    assert "KEC wins order &lt;b&gt;today" in html and "23 Dec" in said                        # a headline cannot write the page; its Indian day
    assert "nothing is bought, sold or scored on it" in said
    assert world.asked[1] == "nse 2026-11-07 2026-12-22 KEC" and world.asked[0] == "google KEC.NS 30 1"
    assert all(s not in said for s in ("SKIPPER", "Skipper"))                               # only this company's filings


def test_each_source_is_kept_half_an_hour_and_a_failed_one_two_minutes(client, world):
    world.down = {"nse"}
    first = cn.for_card("KEC.NS")
    assert first["filings"]["error"] and len(first["headlines"]["rows"]) == 2 and first["options"]["pct"] == 2.0
    world.t += 119; cn.for_card("KEC.NS"); assert len(world.asked) == 3
    world.down = set(); world.t += 2; got = cn.for_card("KEC.NS")
    assert len(world.asked) == 4 and "error" not in got["filings"]
    world.t += 1799 - 121; cn.for_card("KEC.NS"); assert len(world.asked) == 4
    world.t += 2; cn.for_card("KEC.NS"); assert [a.split()[0] for a in world.asked[4:]] == ["google", "pool"]
    for i in range(cn.MAX_KEPT + 20):
        cn.for_card(f"S{i}.NS")
    assert len(cn._KEPT) == 3 * cn.MAX_KEPT


def test_a_source_that_did_not_answer_is_not_no_news(client, world, monkeypatch):
    world.down = {"nse", "google", "pool"}
    said = words(client.get("/chart/KEC.NS/news").text)
    assert 'NSE did not answer at 18:00. This is not "no filings"' in said and 'Google News did not answer at 18:00. This is not "no news"' in said
    assert "could not be read from the company's shareholding filing" in said and "Nothing since" not in said
    cn._KEPT.clear(); world.down = set()
    monkeypatch.setattr(state, "cfg", lambda real=state.cfg: SimpleNamespace(**{**vars(real()), "custom_universe": ("KEC.NS",)}))
    nj._filings("t"); world.down = {"nse"}
    said = words(client.get("/chart/KEC.NS/news").text)
    assert "What the app read itself at" in said and "Order: ₹2,135.00 crore" in said


def test_an_order_without_a_value_or_without_known_sales(client, world):
    said = words(client.get("/chart/PTCIL/news").text)
    assert "The app could not read one value for this order; see the text and the document." in said
    world.sales = (None, "last year's sales are not stored for this company"); cn._KEPT.clear()
    said = words(client.get("/chart/KEC/news").text)
    assert "₹2,135.00 crore · last year's sales are not stored for this company" in said and "% of last year" not in said


def test_only_a_listed_stock_is_asked_for(client, world):
    said = words(client.get("/chart/NOSUCH/news").text)
    assert "NOSUCH.NS is not on the exchange's list" in said and world.asked == []
    from fastapi.testclient import TestClient
    from web.main import app
    for path in ("/chart/KEC/news", "/chart/KEC/revalue?sales_pct=5"):
        r = TestClient(app).get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
    page = client.get("/chart/M%26M").text
    assert 'data-news-from="/chart/M%26M.NS/news"' in page and 'action="/chart/M%26M.NS/revalue"' in page and world.asked == []


def test_last_years_sales_come_from_the_statements():
    crore, year = SALES("TCS.NS")
    assert 200000 < crore < 400000 and year.endswith("-03-31")
    assert SALES("NOSUCH.NS") == (None, "last year's sales are not stored for this company")


def test_sales_of_two_years_ago_are_not_last_years(monkeypatch):
    monkeypatch.setattr(clock, "ist_now", lambda: datetime(2026, 12, 23, 18, 0, tzinfo=clock.IST))
    assert SALES("NESTLEIND.NS") == (None, "the last stored year's sales are old (year to 2025-03-31)")
    monkeypatch.setattr(clock, "ist_now", lambda: datetime(2026, 9, 1, 18, 0, tzinfo=clock.IST))
    assert SALES("NESTLEIND.NS")[1] == "2025-03-31"                                         # 17 months: still the last one reported


# ------------------------------------------------------------------ the news job
@pytest.fixture
def book(monkeypatch):
    from trading.paper import Portfolio
    p = Portfolio(cfg=state.cfg())                                                           # the real one: a stand-in once hid a missing field
    p.positions, p.saves = {"KEC.NS": 1, "TCS.NS": 1}, 0
    monkeypatch.setattr(p, "save", lambda *a, **k: setattr(p, "saves", p.saves + 1), raising=False)
    monkeypatch.setattr(state, "portfolio", lambda: p)
    monkeypatch.setattr(state, "cfg", lambda: SimpleNamespace(custom_universe=("SKIPPER.NS", "PARIN.NS")))
    return p


def test_held_news_joins_the_morning_and_a_failure_keeps_it(world, book, monkeypatch):
    old = {"verdict": "TRIGGER", "fetch_failed": False, "why": "morning", "tags": []}
    book.news_watch = {"rows": {"KEC.NS": dict(old), "ZZZ.NS": dict(old)}, "triggered": ["KEC.NS", "ZZZ.NS"]}

    def read(names, asof="", limit=0):
        assert names == ["KEC.NS", "TCS.NS"] and limit == 2
        return {"KEC.NS": nf.NewsReading("KEC.NS", "", verdict="UNKNOWN", fetch_failed=True), "TCS.NS": nf.NewsReading("TCS.NS", "", verdict="TRIGGER", why="now")}
    monkeypatch.setattr(nf, "run", read)
    assert nj._held("t") == "2 asked"
    w = book.news_watch
    assert w["rows"]["KEC.NS"]["why"] == "morning" and w["rows"]["TCS.NS"]["why"] == "now" and w["rows"]["ZZZ.NS"]["why"] == "morning"
    assert w["triggered"] == ["KEC.NS", "TCS.NS", "ZZZ.NS"] and w["fetch_failed"] == ["KEC.NS"] and book.saves == 1
    assert [j.get("ticker", j["action"]) for j in book.decision_journal] == ["TCS.NS", "NEWS_FETCH_FAILED"]      # the others were told in the morning
    assert w["ts"] and w["rows"]["KEC.NS"]["reread_failed"] is True and w["rows"]["KEC.NS"]["verdict"] == "TRIGGER" and "reread_failed" not in w["rows"]["ZZZ.NS"]
    # the morning's reading still speaks for the news triggers; a first reading that failed does not
    assert external_panels.attach_news(external_panels.StockExternals("KEC.NS"), w["rows"]["KEC.NS"]).news_verdict == "TRIGGER"
    assert external_panels.attach_news(external_panels.StockExternals("KEC.NS"), {"fetch_failed": True, "verdict": "TRIGGER"}).news_verdict is None
    monkeypatch.setattr(nf, "run", lambda names, asof="", limit=0: {"KEC.NS": nf.NewsReading("KEC.NS", "", verdict="UNKNOWN", fetch_failed=True)})
    scheduler.run_news_feed("t", tickers=["KEC.NS"])
    assert list(book.news_watch["rows"]) == ["KEC.NS"] and book.news_watch["fetch_failed"] == ["KEC.NS"]      # the morning pass itself starts afresh
    book.positions = {}
    assert nj._held("t") == "nothing held"


def test_a_later_reading_never_puts_a_stock_on_the_scan_list(world, book, monkeypatch):
    """The weekly rebuild carries the names a news event named: the morning pass's, as before row D6."""
    say = lambda **v: monkeypatch.setattr(nf, "run", lambda names, asof="", limit=0: {t: nf.NewsReading(t, "", verdict=v.get(t.split(".")[0], "PASS"), why="x") for t in names})
    book.trigger_watch = {}
    say(ZZZ="TRIGGER"); scheduler.run_news_feed("09:20", tickers=["KEC.NS", "ZZZ.NS"])
    assert scheduler._watchlist_names(book) == {"ZZZ.NS"}
    say(KEC="TRIGGER"); nj._held("12:14")
    assert book.news_watch["triggered"] == ["KEC.NS", "ZZZ.NS"] and scheduler._watchlist_names(book) == {"ZZZ.NS"}
    nj._held("17:34"); assert scheduler._watchlist_names(book) == {"ZZZ.NS"}
    say(KEC="TRIGGER"); scheduler.run_news_feed("09:20", tickers=["KEC.NS"]); assert scheduler._watchlist_names(book) == {"KEC.NS"}
    # a book stored before the key existed
    book.news_watch = {"rows": {}, "triggered": ["OLD.NS"]}
    assert scheduler._watchlist_names(book) == {"OLD.NS"}
    nj._held("12:14"); assert scheduler._watchlist_names(book) == {"OLD.NS"}


def test_when_nobody_could_be_read_the_time_does_not_move(client, world, book, monkeypatch):
    book.news_watch = {"ts": "2026-12-22T03:50:00", "triggered": [], "rows": {t: {"verdict": "PASS", "fetch_failed": False, "why": "x", "tags": []} for t in book.positions}}
    monkeypatch.setattr(nf, "run", lambda names, asof="", limit=0: {t: nf.NewsReading(t, "", verdict="UNKNOWN", fetch_failed=True) for t in names})
    nj._held("t"); w = book.news_watch
    assert w["ts"] == "2026-12-22T03:50:00" and w["fetch_failed"] == ["KEC.NS", "TCS.NS"] and book.decision_journal[-1]["action"] == "NEWS_FETCH_FAILED"
    from trading.sector_events import unknown_feeds
    assert unknown_feeds(book.positions, w["rows"]) == ["KEC.NS", "TCS.NS"]
    monkeypatch.setattr(nf, "run", lambda names, asof="", limit=0: {t: nf.NewsReading(t, "", verdict="PASS") for t in names})
    nj._held("t"); assert book.news_watch["ts"] > "2026-12-22T03:50:00" and book.news_watch["fetch_failed"] == []


def test_a_large_books_news_stays_small(world, book, monkeypatch):
    """The readings are part of the book's one document, which the database refuses past 16 MB."""
    book.positions = {f"S{i}.NS": 1 for i in range(200)}
    many = [nf.Headline("S wins an order", "x", "y", url="https://news.google.com/" + "a" * 360) for _ in range(12)]
    monkeypatch.setattr(nf, "run", lambda names, asof="", limit=0: {t: nf.NewsReading(t, "", verdict="PASS", headlines=list(many)) for t in names})
    nj._held("t"); rows = book.news_watch["rows"]
    assert len(rows) == 200 and {len(r["headlines"]) for r in rows.values()} == {3} and len(json.dumps(rows)) < 500_000
    book.positions = {"KEC.NS": 1}; book.news_watch = {}; nj._held("t")
    assert len(book.news_watch["rows"]["KEC.NS"]["headlines"]) == 12


def test_the_scan_lists_filings_are_kept(world, book, monkeypatch):
    assert nj._filings("t") == "3 stored"
    doc = nj.latest(nj.FILINGS)
    assert {r["symbol"] for r in doc["rows"]} == {"KEC", "SKIPPER", "PARIN"}                # held and scanned; TCS told nothing
    kec = next(r for r in doc["rows"] if r["symbol"] == "KEC")
    assert kec["share"] == 10.2 and kec["year"] == "2026-03-31" and max(len(r["text"]) for r in doc["rows"]) <= nj.TEXT
    assert world.asked[-1].startswith("nse 2026-12-21 2026-12-22") and doc["since"] == "2026-12-21"
    world.now = datetime(2026, 12, 28, 8, 24, tzinfo=clock.IST); nj._filings("t")            # after a weekend, from the last day there is
    assert world.asked[-1].startswith("nse 2026-12-23 2026-12-28")                          # five days at most
    world.now = datetime(2026, 12, 30, 8, 24, tzinfo=clock.IST); nj._filings("t")
    assert world.asked[-1].startswith("nse 2026-12-28 2026-12-30")
    before = json.dumps(world.days)
    monkeypatch.setattr(cf, "fetch", lambda *a, **k: [r for r in cf.parse(REAL) if r["symbol"] == "BEML"])
    assert nj._filings("t") == "none of the scan list" and json.dumps(world.days) == before


def test_a_weekends_order_stays_through_monday(world, book):
    """Friday's last run is stored; Monday's first run reads from Friday, and the later ones must not begin on Sunday."""
    for day, h in ((18, 21), (21, 8), (21, 12), (21, 17)):
        world.now = datetime(2026, 12, day, h, 24, tzinfo=clock.IST); nj._filings("t")
    assert [a.split()[1] for a in world.asked[-3:]] == ["2026-12-18"] * 3 and nj.latest(nj.FILINGS)["since"] == "2026-12-18"
    world.now = datetime(2026, 12, 22, 8, 24, tzinfo=clock.IST); nj._filings("t")
    assert world.asked[-1].startswith("nse 2026-12-21 2026-12-22")
    world.down = {"db"}; n = len(world.asked)                                               # an unread store: no guess that would replace a day
    assert nj.run("t", held=False)["filings"] == "failed: RuntimeError" and len(world.asked) == n


def test_an_unanswered_question_keeps_its_last_headlines(world, monkeypatch):
    row = {"title": "Rupee falls - Mint", "source": "Mint", "published": "Tue, 22 Dec 2026 20:23:00", "url": "https://news.example/2"}
    answer = {"rows": {"Rupee and money policy": [row], "Sanctions": [{**row, "title": "old"}]}, "failed": []}
    monkeypatch.setattr(wn, "read", lambda: answer)
    assert nj._world("t") == "stored"
    world.now = datetime(2026, 12, 23, 8, 24, tzinfo=clock.IST)
    answer = {"rows": {"Rupee and money policy": [row]}, "failed": ["Sanctions", "Elections"]}
    nj._world("t"); doc = nj.latest(nj.WORLD)
    assert doc["day"] == "2026-12-23" and doc["rows"]["Sanctions"][0]["title"] == "old" and doc["failed"] == ["Sanctions", "Elections"]
    answer = {"rows": {}, "failed": ["x"]}
    assert nj._world("t") == "no source answered" and nj.latest(nj.WORLD) == doc
    world.down = {"refuse"}; answer = {"rows": {"Sanctions": [row]}, "failed": []}
    assert nj._world("t") == "refused by the database"


def test_one_failing_part_does_not_stop_the_others(world, book, monkeypatch):
    monkeypatch.setattr(nj, "_held", lambda w: 1 / 0); monkeypatch.setattr(nj, "_world", lambda w: "stored")
    assert nj.run("t") == {"held": "failed: ZeroDivisionError", "filings": "3 stored", "world_news": "stored"}
    assert "held" not in nj.run("t", held=False)
    monkeypatch.setattr(db, "is_connected", lambda: False); n = len(world.asked)
    assert nj._filings("t") == "no database" and len(world.asked) == n


def test_the_jobs_run_four_times_on_weekdays_held_stocks_twice():
    text = (ROOT / "web/scheduler.py").read_text()
    block = text[text.index("from .news_jobs import run as _news_run"):][:420]
    assert "((8, 24), (12, 14), (17, 34), (21, 34))" in block and "_nh in (12, 17)" in block and 'day_of_week="mon-fri"' in block


# ------------------------------------------------------------------ Scan, Den, sources
def test_new_orders_on_scan_the_biggest_share_first(client, world, book, monkeypatch):
    nj._filings("t")
    doc = world.days[nj.FILINGS]["2026-12-22"]
    for r in doc["rows"]:
        if r["symbol"] == "SKIPPER":
            r["share"] = 33.0
    monkeypatch.undo()
    monkeypatch.setattr(db, "load_nse_days", world.load)
    panel = mp.filings_panel()
    assert [r["symbol"] for r in panel["orders"]] == ["SKIPPER", "KEC", "PARIN"] and panel["n"] == len(doc["rows"]) == 3
    html = client.get("/scan").text
    assert "data-scan-orders" in html and html.index("SKIPPER.NS") < html.index("/chart/KEC.NS") and "33.0%" in html and "year to 2026-03-31" in html
    assert "nothing is bought, sold or scored on them" in words(html)
    world.days.clear()
    assert mp.filings_panel() == {} and "data-scan-filings" not in client.get("/scan").text


def test_the_den_shows_the_headlines_and_the_premiums_range(client, world, monkeypatch):
    html = client.get("/den").text
    assert "data-world-none" in html
    row = {"title": "Rupee falls <script>", "source": "Mint", "published": "Tue, 22 Dec 2026 20:23:00", "url": "https://news.example/2"}
    monkeypatch.setattr(wn, "read", lambda: {"rows": {"Sanctions": [row], "Elections": []}, "failed": []})
    nj._world("t"); world.days[nj.WORLD]["2026-12-22"]["failed"] = ["Sanctions"]
    monkeypatch.setattr(vv, "sentiment_inputs", lambda cfg, p, vix: {"vix": pd.Series([40.0] * 3000 + [16.0] * 2599 + [12.96], index=pd.bdate_range(end="2026-12-22", periods=5600)),
                                                                     "breadth_pct": None})
    html = client.get("/den").text; said = words(html)
    assert 'data-world-topic="Sanctions"' in html and "Rupee falls &lt;script&gt;" in html and "not answered last time; older" in said
    assert "Elections (no headline)" in said and "War and borders (no headline)" in said
    world.days[nj.WORLD]["2026-12-22"]["failed"] = ["War and borders"]
    assert "War and borders (not answered)" in words(client.get("/den").text)               # first run: nothing older to show
    line = said[said.index("The app uses a fixed"):][:330]
    assert line.startswith("The app uses a fixed 5.0%. By India VIX (13.0 on 2026-12-22, ten-year middle 16.0) it would be 4.1% to 4.5%"), line
    assert "context targets +" in line and "no target uses it" in line, line


def test_the_sources_page_names_both(world, monkeypatch):
    ist = datetime(2026, 12, 23, 10, 0)
    status = lambda: {r["key"]: r["status"] for r in resource_feed._news_job_rows(ist)}
    assert status() == {"filings": "DATA_NEEDED", "world_news": "DATA_NEEDED"}
    world.days = {"filings": {"2026-12-23": {"day": "2026-12-23", "rows": [1, 2]}}, "world_news": {"2026-12-22": {"day": "2026-12-22", "rows": {"a": [1]}}}}
    assert status() == {"filings": "STORED", "world_news": "STALE"}
    assert resource_feed._news_job_rows(datetime(2026, 12, 23, 8, 0))[1]["status"] == "STORED"              # before the morning's reading
    world.days["world_news"] = {"2026-12-25": {"day": "2026-12-25", "rows": {"a": [1]}}}
    assert resource_feed._news_job_rows(datetime(2026, 12, 27, 10, 0))[1]["status"] == "STORED"             # a Sunday
    world.down = {"db"}
    assert status() == {"filings": "UNKNOWN", "world_news": "UNKNOWN"}
    assert {"filings", "world_news"} <= set(resource_feed.USED_BY)


# ------------------------------------------------------------------ re-value
@pytest.mark.parametrize("typed, answer", [
    ({"sales_pct": "8%"}, {"sales_pct": 8.0, "margin_pp": 0.0}), ({"sales_pct": "-5", "margin_pp": "1.5"}, {"sales_pct": -5.0, "margin_pp": 1.5}),
    ({}, "Type a change"), ({"sales_pct": "0"}, "Type a change"), ({"sales_pct": "ten"}, "not a number"), ({"margin_pp": "nan"}, "between -50 and 50"),
    ({"sales_pct": "301"}, "between -90 and 300"), ({"sales_pct": "inf"}, "between -90 and 300")])
def test_what_may_be_typed(typed, answer):
    got, wrong = revalue.parse(typed)
    assert (got == answer and wrong is None) if isinstance(answer, dict) else (got is None and answer in wrong)


@pytest.fixture
def free(monkeypatch):
    from web import valuation_chain_view as chain
    monkeypatch.setattr(chain, "busy_reason", lambda: "")
    return chain


def test_a_typed_change_moves_only_this_answer(client, free, monkeypatch):
    stored = []
    for name in ("save_settings", "save_portfolio", "save_nse_day"):
        monkeypatch.setattr(db, name, lambda *a, **k: stored.append(a) or True)
    more, less = revalue.run("TCS.NS", {"sales_pct": 10.0, "margin_pp": 0.0}), revalue.run("TCS.NS", {"sales_pct": 0.0, "margin_pp": -1.0})
    assert more["before"] == less["before"] and 8 < more["change_pct"] < 11 and less["change_pct"] < 0 and more["low"] < more["after"] < more["high"]
    plain = free.row_for("TCS.NS", state.cfg(), state.portfolio())
    assert plain["range"]["base"] == more["before"]
    tested = free.row_for("TCS.NS", state.cfg(), state.portfolio(), tested_rule=True, typed_change={"sales_pct": 50.0, "margin_pp": 0.0})
    assert tested["range"]["base"] == free.row_for("TCS.NS", state.cfg(), state.portfolio(), tested_rule=True)["range"]["base"]         # the exit's record never hears of it
    said = words(client.get("/chart/TCS/revalue?sales_pct=10").text)
    assert "With sales +10%, fair value is ₹" in said and "no target, stop or trade uses it" in said
    assert not [a for a in stored if "sales_pct" in str(a)]


def test_a_company_whose_sales_do_not_enter(client, free, monkeypatch):
    assert "valued on its book value" in revalue.run("HDFCBANK.NS", {"sales_pct": 10.0, "margin_pp": 0.0})["why"]
    assert "No fair value to change" in revalue.run("NOSUCH.NS", {"sales_pct": 10.0, "margin_pp": 0.0})["why"]
    both = words(client.get("/chart/SAIL/revalue?sales_pct=10&margin_pp=20").text)
    assert "a margin change does not move it" in both and "a margin change does not move it" not in words(client.get("/chart/TCS/revalue?sales_pct=10&margin_pp=2").text)
    steel = client.get("/chart/SAIL/revalue?margin_pp=-1").text
    assert "average margin of the last years" in words(steel) and 'data-revalue="ok"' in steel
    assert "not a number" in words(client.get("/chart/SAIL/revalue?margin_pp=x").text) and "not on the exchange" in words(client.get("/chart/NOSUCH/revalue?margin_pp=1").text)
    monkeypatch.setattr(free, "busy_reason", lambda: "a scan is running")
    assert revalue.run("TCS.NS", {"sales_pct": 1.0, "margin_pp": 0.0}) == {"why": "a scan is running"}
    monkeypatch.setattr(free, "busy_reason", lambda: ""); monkeypatch.setattr(free, "row_for", lambda *a, **k: 1 / 0)
    assert "did not finish (ZeroDivisionError)" in revalue.run("TCS.NS", {"sales_pct": 1.0, "margin_pp": 0.0})["why"]
