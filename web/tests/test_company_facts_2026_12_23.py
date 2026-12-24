"""Rows D17, D30, D33: company figures with their origin, who owns a company, pledges,
results days, brokers' ratings, and the rupee rate after the old file's last day."""
import json
import re
from datetime import date, datetime
from html import unescape
from pathlib import Path
from types import SimpleNamespace

import pytest

from trading import analyst_feed as af, company_facts as cf, external_panels as xp, macro_feeds, register_v4, shareholding_filing as sf
from trading.valuation import snapshot
from web import auth, clock, company_facts_job as job, company_news as cn, db, state

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "trading/tests/fixtures"
XML = {s: (FIX / f"nse_shareholding_{s.replace('&', '_')}_2026-09-30.xml").read_text() for s in ("ITC", "M&M", "KEC")}
PLEDGE = json.loads((FIX / "nse_pledge_2026-12-23.json").read_text())
COMPANIES = [("M&M", "Mahindra & Mahindra Limited"), ("JSWSTEEL", "JSW Steel Limited"), ("ZEEL", "Zee Entertainment Enterprises Limited"),
             ("KEC", "KEC International Limited"), ("20MICRONS", "20 Microns Limited")]


# ------------------------------------------------------------------ the filing
def test_three_real_filings():
    kec, itc, mm = (sf.read(XML[s]) for s in ("KEC", "ITC", "M&M"))
    assert (kec["promoter_pct"], kec["fii_pct"], kec["dii_pct"], kec["mf_pct"], kec["shares"]) == (50.1, 8.69, 20.76, 18.32, 266200000.0)
    assert itc["promoter_pct"] == 0.0 and itc["public_pct"] == 100.0 and itc["pct"] == 0.55             # no promoter: the group is left out
    assert (mm["promoter_pct"], mm["public_pct"], mm["trust_pct"], mm["pledged_pct"], mm["promoter_pledged"]) == (18.39, 78.16, 3.45, 0.02, "true")


def test_a_missing_promoter_group_is_no_zero_unless_nothing_is_left():
    gone = re.sub(r"<[^>]*ShareholdingOfPromoterAndPromoterGroup_ContextI[^>]*>[^<]*</[^>]+>", "", XML["M&M"])
    assert sf.read(gone)["promoter_pct"] is None                                            # 78% public and 3% trust: a promoter must be there (XR-100)
    assert sf.read(gone.replace(">0.7816<", ">0.9655<"))["promoter_pct"] == 0.0             # public and trust are all of it
    assert sf.read(re.sub(r"<[^>]*NumberOfFullyPaidUpEquityShares[^>]*>[^<]*</[^>]+>", "", XML["KEC"])) is None


def test_one_row_a_quarter_newest_first():
    rows = [("31-DEC-2015", ""), ("30-DEC-2024", "a"), ("31-DEC-2024", "b"), ("30-SEP-2026", "2026-10-14"), ("30-SEP-2026", "2026-11-02"), ("31-JUL-2026", "z"), ("?", "")]
    assert sf.one_a_quarter(rows, lambda r: sf.day_of(r[0]), lambda r: r[1]) == [("30-SEP-2026", "2026-11-02"), ("31-DEC-2024", "b"), ("31-DEC-2015", "")]


def test_the_old_files_are_read_in_order(monkeypatch):
    cf.set_reader(None)
    try:
        q = xp.shareholding_quarters("NMDC.NS")
        days = [sf.day_of(r["date"]) for r in q]
        assert days == sorted(days, reverse=True) and len({sf.quarter_of(d) for d in days}) == len(days)
        assert days[0] == date(2026, 6, 30) and date(2015, 12, 31) == days[-1]
        h = xp.institutional_holdings("360ONE.NS")
        assert h["quarter"] == "30-JUN-2026" and h["fii_delta"] == pytest.approx(58.55 - 63.33) and xp.institutional_holdings("NOSUCH.NS") is None
    finally:
        cf.set_reader(None)


# ------------------------------------------------------------------ stored in front of the file
def _row(quarter, fii=10.0, **k):
    return {**sf.read(XML["KEC"]), "quarter": quarter, "submitted": "2026-10-16", "fii_pct": fii, "source": "x", **k}


def test_a_stored_quarter_comes_first_and_a_change_is_of_one_quarter():
    stored = {"360ONE": {"quarters": [_row("2026-09-30", 50.0)]}, "KEC": {"quarters": [_row("2026-09-30", 9.0), _row("2026-03-31", 5.0)]}}
    asked = []
    cf.set_reader(lambda names: asked.append(list(names)) or {s: stored[s] for s in names if s in stored})
    try:
        h = xp.institutional_holdings("360ONE.NS")
        assert h["quarter"] == "2026-09-30" and h["prior_quarter"] == "30-JUN-2026" and h["fii_delta"] == pytest.approx(50.0 - 58.55)
        gap = xp.institutional_holdings("KEC.NS")
        assert gap["fii_pct"] == 9.0 and gap["prior_quarter"] is None and gap["fii_delta"] is None               # March is two quarters back
        stored["360ONE"]["quarters"].append(_row("2026-06-30", 58.0)); cf._kept.clear()
        assert xp.institutional_holdings("360ONE.NS")["fii_delta"] == pytest.approx(50.0 - 58.0)                 # the app's own reading of June beats the file's
        assert xp.shareholding_quarters("360ONE.NS")[0]["promoter_pct"] == 50.1
        asked.clear(); cf._kept.clear(); cf.warm(["KEC.NS", "360ONE.NS", "KEC.NS", None]); xp.institutional_holdings("KEC.NS")
        assert asked == [["KEC", "360ONE"]]                                                                       # one read a page
        cf.set_reader(lambda names: 1 / 0)
        assert xp.institutional_holdings("360ONE.NS")["quarter"] == "30-JUN-2026"                                 # a fault: the file alone
    finally:
        cf.set_reader(None)


def test_the_valuation_still_reads_its_august_file():
    from web import valuation_chain_view as chain
    stored = {"360ONE": {"quarters": [_row("2026-09-30", 1.0)]}}
    before = macro_feeds.inst_holding("360ONE", "2026-03-31")
    cf.set_reader(lambda names: stored)
    try:
        assert macro_feeds.inst_holding("360ONE", "2026-03-31") == before and before[3] == "2026-06-30"
        assert "company_facts" not in (ROOT / "web/valuation_chain_view.py").read_text() + (ROOT / "web/valuation_exit_feed.py").read_text() + (ROOT / "trading/engine.py").read_text()
        assert chain._inst_inputs("360ONE.NS", "2026-03-31")
    finally:
        cf.set_reader(None)


def test_the_danger_check_never_waits_for_the_database():
    asked = []
    cf.set_reader(lambda names: asked.append(names) or {})
    try:
        xp.earnings_window("KEC.NS", None, stored=False); xp.analyst_view("ABB.NS", stored=False); xp.revisions_view("ABB.NS", stored=False)
        assert asked == []
        from trading import danger
        assert danger.externals_for(["ABB.NS"]) and asked == []
        ps = xp.panel_set(["ABB.NS"], sources=xp.PROD_SOURCES)
        ps.externals_at("ABB.NS", "2026-06-01"); assert asked == []                          # a past day is a study: the files as they were
        ps.externals_at("ABB.NS"); assert asked == [["ABB"]]
    finally:
        cf.set_reader(None)


# ------------------------------------------------------------------ pledges, results days, ratings
def test_pledges_are_matched_by_nses_own_names():
    got, unmatched = sf.pledges(PLEDGE, COMPANIES)
    assert got["JSWSTEEL"] == ["2026-09-30", 44.44, 12.21, 5.43] and got["ZEEL"][2] == 5.38 and got["KEC"][2] == 0.0
    assert unmatched == ["Gammon India Limited"]
    twin = COMPANIES + [("MMX", "Mahindra and Mahindra Ltd")]
    assert "M&M" not in sf.pledges(PLEDGE, twin)[0]                                          # two companies of one name: neither is guessed
    older = [{**PLEDGE[0], "comName": "KEC International Limited", "shp": "31-Mar-2022", "percPromoterShares": "99"}, *PLEDGE]
    assert sf.pledges(older, COMPANIES)[0]["KEC"][0] == "2026-09-30"
    assert sf.pledges([{**PLEDGE[0], "percPromoterShares": "-"}], COMPANIES)[0] == {}


def test_only_a_coming_board_meeting_about_results():
    rows = [{"bm_symbol": "KEC", "bm_date": "29-Jan-2027", "bm_purpose": "Financial Results", "bm_desc": ""},
            {"bm_symbol": "KEC", "bm_date": "12-May-2027", "bm_purpose": "Financial Results", "bm_desc": ""},
            {"bm_symbol": "TCS", "bm_date": "20-Dec-2026", "bm_purpose": "Financial Results", "bm_desc": ""},
            {"bm_symbol": "SBIN", "bm_date": "05-Jan-2027", "bm_purpose": "Fund Raising", "bm_desc": "to raise funds"},
            {"bm_symbol": "HINDALCO", "bm_date": "12-Feb-2027", "bm_purpose": "Board Meeting Intimation", "bm_desc": "approve the Unaudited Financial results of the Company"}]
    assert job.results_dates(rows, date(2026, 12, 23)) == {"KEC": "2027-01-29", "HINDALCO": "2027-02-12"}


YAHOO = {"recommendationTrend": {"trend": [{"period": "0m", "strongBuy": 2, "buy": 15, "hold": 2, "sell": 3, "strongSell": 2}]},
         "financialData": {"targetMeanPrice": {"raw": 410.875}, "numberOfAnalystOpinions": {"raw": 24}, "recommendationMean": {}},
         "defaultKeyStatistics": {"sharesOutstanding": {"raw": 266200000}, "floatShares": {"raw": 158346912}},
         "earningsTrend": {"trend": [{"period": "0y", "endDate": "2027-03-31", "earningsEstimate": {"avg": {"raw": 17.0}},
                                      "epsTrend": {"7daysAgo": {"raw": 16.9}, "30daysAgo": {"raw": 20.0}}, "epsRevisions": {"upLast30days": {"raw": 0}, "downLast30days": {"raw": 18}}},
                                     {"period": "+5y", "earningsEstimate": {}}]}}


def test_ratings_replace_the_august_file_and_say_their_day():
    got = af.parse(YAHOO)
    assert got["rating"]["target_mean"] == 410.875 and len(got["estimates"]) == 1 and got["shares"]["float_shares"] == 158346912
    cf.set_reader(lambda names: {"KEC": {"analysts": {**got, "read": "2026-12-23", "asked": "2027-01-25"}, "results": "2027-01-29"}, "ABB": {"analysts": {"asked": "2026-12-23"}}})
    try:
        a, r, s = xp.analyst_view("KEC.NS"), xp.revisions_view("KEC.NS"), xp.shares_view("KEC.NS")
        assert a["asof"] == r["asof"] == s["asof"] == "2026-12-23" and r["net_revisions_30d"] == -18 and s["free_float_pct"] == 59.48
        assert xp.analyst_view("ABB.NS")["asof"] == "2026-08-13"                                # unknown to Yahoo now: the old file, with its day
        assert xp.earnings_window("KEC.NS", "2026-12-23") == {"earnings_date": "2027-01-29", "days_away": 37, "is_estimate": False}
        out = {}
        register_v4._wire_fetched_feeds(out, "KEC", xp)
        assert "read 2026-12-23" in out["H-07"].note and "read 2026-12-23" in out["W-020"].note and "read 2026-12-23" in out["W-011"].note
    finally:
        cf.set_reader(None)


def test_yahoos_refusal_is_told_apart(monkeypatch):
    class Client:
        status, text, body = 200, "abc", {"quoteSummary": {"result": None, "error": {"code": "Not Found"}}}
        def __init__(self, **k): self.closed = False
        def get(self, url, **k): return SimpleNamespace(status_code=Client.status, text=Client.text, json=lambda: Client.body)
        def close(self): self.closed = True
    monkeypatch.setattr(af.httpx, "Client", Client)
    client, key = af.session(); assert key == "abc" and af.ask(client, key, "X") is None
    Client.status = 429
    for call in (lambda: af.session(), lambda: af.ask(client, key, "X")):
        with pytest.raises(af.Refused):
            call()
    Client.status, Client.text = 200, "<html>too many requests</html>"
    with pytest.raises(af.Refused):
        af.session()
    Client.status = 404; Client.body = {"quoteSummary": {"result": None, "error": None}}
    assert af.ask(client, key, "X") is None
    for Client.status, Client.body in ((500, {"quoteSummary": {"result": None, "error": {"code": "Internal Server Error"}}}), (500, {"finance": {"error": "x"}}), (200, {})):
        with pytest.raises(ValueError):                                                      # an error page says nothing about the company
            af.ask(client, key, "X")


def test_a_rating_without_a_target_keeps_the_register_whole():
    cf.set_reader(lambda names: {"KEC": {"quarters": [_row("2026-09-30")], "analysts": {"rating": {"buy": 1}, "read": "2026-12-23"}}})
    try:
        out = {}; register_v4._wire_fetched_feeds(out, "KEC", xp)
        assert out["H-07"].note.startswith("1 ratings, no consensus target, read 2026-12-23") and out["H-07"].value == 75.0
    finally:
        cf.set_reader(None)


# ------------------------------------------------------------------ the evening job
class Store:
    def __init__(self):
        self.docs, self.days, self.refuse, self.saves = {}, {}, False, 0

    def save(self, symbol, doc):
        self.saves += 1
        if self.refuse:
            return False
        self.docs[symbol] = {"_id": symbol, **json.loads(json.dumps(doc))}
        return True

    def load(self, symbols, strict=False):
        return {s: self.docs[s] for s in symbols if s in self.docs}

    def save_day(self, feed, doc):
        self.days.setdefault(feed, {})[doc["day"]] = json.loads(json.dumps(doc)); return True

    def load_days(self, feed, limit, strict=False):
        return [v for _k, v in sorted(self.days.get(feed, {}).items(), reverse=True)][:limit]


@pytest.fixture
def store(monkeypatch):
    s = Store()
    for name, fn in (("save_company_facts", s.save), ("load_company_facts", s.load), ("save_nse_day", s.save_day), ("load_nse_days", s.load_days), ("is_connected", lambda: True)):
        monkeypatch.setattr(db, name, fn)
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    monkeypatch.setattr("trading.results_dates.fetch", lambda start, end, timeout=0: {})
    monkeypatch.setattr(state, "portfolio", lambda: SimpleNamespace(positions={"KEC.NS": 1}))
    monkeypatch.setattr(state, "cfg", lambda: SimpleNamespace(custom_universe=("ITC.NS", "KEC.NS", "M&M.NS")))
    job._LISTS.clear()
    yield s
    job._LISTS.clear(); cf.set_reader(None)


@pytest.mark.parametrize("today, due", [("2026-10-20", "2026-06-30"), ("2026-10-22", "2026-09-30"), ("2026-12-23", "2026-09-30"), ("2027-01-21", "2026-09-30"), ("2027-01-22", "2026-12-31")])
def test_which_quarter_is_due(today, due):
    assert job.due_quarter(date.fromisoformat(today)).isoformat() == due


def test_an_evening_reads_who_is_behind_held_first(store, monkeypatch):
    asked, there = [], {s: ["2026-09-30", "2026-06-30"] for s in ("KEC", "ITC", "M&M")}
    monkeypatch.setattr(sf, "filings", lambda s, timeout=0: asked.append(s) or [{"day": d, "told": "2026-10-16", "link": d} for d in there[s]])
    monkeypatch.setattr(sf, "fetch", lambda f, timeout=0: _row(f["day"]))
    day = date(2026, 12, 23)
    assert job._filings(day) == "3 to ask for 2026-09-30; 3 new, 0 with nothing new, 0 failed, 0 refused by the database" and asked == ["KEC", "ITC", "M&M"]
    assert [q["quarter"] for q in store.docs["M&M"]["quarters"]] == ["2026-09-30", "2026-06-30"] and store.docs["KEC"]["asked"] == "2026-12-23"
    asked.clear(); assert job._filings(day).startswith("0 to ask") and asked == []
    assert job._filings(date(2026, 12, 30)).startswith("0 to ask") and asked == []           # a week on: what is stored is still the newest due
    later = date(2027, 1, 25)                                                                # December is due and not there yet
    assert "3 to ask for 2026-12-31; 0 new, 3 with nothing new" in job._filings(later) and len(store.docs["KEC"]["quarters"]) == 2
    asked.clear(); job._filings(date(2027, 1, 28)); assert asked == []                       # asked again after five days, not every evening
    there["KEC"].insert(0, "2026-12-31"); job._filings(date(2027, 1, 30))
    assert [q["quarter"] for q in store.docs["KEC"]["quarters"]] == ["2026-12-31", "2026-09-30", "2026-06-30"]


def test_a_failure_is_not_an_answer(store, monkeypatch):
    """NSE answers one company and then refuses: the run stops, and nobody it could not read counts as asked."""
    monkeypatch.setattr(state, "cfg", lambda: SimpleNamespace(custom_universe=tuple(f"S{i}.NS" for i in range(150))))
    asked, bad = [], lambda s: s != "KEC"

    def filings(s, timeout=0):
        asked.append(s)
        if bad(s):
            raise RuntimeError("403")
        return [{"day": "2026-09-30", "told": "2026-10-16", "link": "x"}]
    monkeypatch.setattr(sf, "filings", filings); monkeypatch.setattr(sf, "fetch", lambda f, timeout=0: _row(f["day"]))
    day = date(2026, 12, 23)
    assert "1 new, 0 with nothing new, 10 failed" in job._filings(day) and len(asked) == 11
    asked.clear(); bad = lambda s: False                                                     # noqa: E731
    assert "150 new" in job._filings(date(2026, 12, 24)) and asked[-10:] == [f"S{i}" for i in range(10)]                # asked again, after those not tried yet
    # one company in eleven cannot be read for good: the others are not held up
    store.docs.clear(); asked.clear(); bad = lambda s: s[-1] == "7"                          # noqa: E731
    assert "15 failed" in job._filings(day) and len(asked) == job.PER_RUN


def test_a_corrected_filing_and_a_missed_quarter_are_read_later(store, monkeypatch):
    told, foreign = {"2026-09-30": "2026-10-16", "2026-06-30": "2026-07-16"}, {"2026-09-30": 9.0, "2026-06-30": 8.0}
    monkeypatch.setattr(state, "cfg", lambda: SimpleNamespace(custom_universe=()))
    monkeypatch.setattr(sf, "filings", lambda s, timeout=0: [{"day": d, "told": t, "link": d} for d, t in told.items()])
    reads, slow = [], {"2026-06-30"}

    def fetch(f, timeout=0):
        reads.append(f["day"])
        if f["day"] in slow:
            raise TimeoutError
        return {**_row(f["day"], foreign[f["day"]]), "submitted": f["told"]}
    monkeypatch.setattr(sf, "fetch", fetch)
    fii = lambda: {q["quarter"]: q["fii_pct"] for q in store.docs["KEC"]["quarters"]}        # noqa: E731
    job._filings(date(2026, 12, 23)); assert fii() == {"2026-09-30": 9.0}                    # what was read is kept
    slow.clear(); reads.clear(); job._filings(date(2026, 12, 24))
    assert reads == ["2026-06-30"] and fii() == {"2026-09-30": 9.0, "2026-06-30": 8.0}       # the missed one the next evening
    told["2026-09-30"], foreign["2026-09-30"] = "2026-12-28", 4.0; reads.clear()
    assert job._filings(date(2027, 1, 20)).startswith("0 to ask") and reads == []            # stored: left alone for a while ...
    monkeypatch.setattr(job, "due_quarter", lambda today: date(2026, 9, 30))
    job._filings(date(2027, 2, 8)); assert reads == ["2026-09-30"] and fii()["2026-09-30"] == 4.0      # ... then looked at once more


def test_yahoos_error_page_is_no_answer(store, monkeypatch):
    names = tuple(f"S{i}.NS" for i in range(150)); monkeypatch.setattr(state, "cfg", lambda: SimpleNamespace(custom_universe=names))
    old = {**af.parse(YAHOO), "read": "2026-11-01", "asked": "2026-11-01"}
    store.docs = {"KEC": {"_id": "KEC", "quarters": [], "analysts": dict(old)}}
    asked, slept = [], []
    monkeypatch.setattr(job.time, "sleep", slept.append); monkeypatch.setattr(af, "session", lambda: (SimpleNamespace(close=lambda: None), "k"))
    monkeypatch.setattr(af, "ask", lambda c, k, s: asked.append(s) or (_ for _ in ()).throw(ValueError("502")))
    assert "10 failed in a row" in job._ratings(date(2026, 12, 23)) and len(asked) == 10 and len(slept) >= 10
    assert store.docs == {"KEC": {"_id": "KEC", "quarters": [], "analysts": old}}            # nothing wiped, nobody counted as asked
    monkeypatch.setattr(af, "ask", lambda c, k, s: None); job._ratings(date(2026, 12, 23))   # unknown to Yahoo now: the last rating stays with its day
    assert store.docs["KEC"]["analysts"] == {**old, "asked": "2026-12-23"}


def test_a_refusing_exchange_or_database_ends_the_run(store, monkeypatch):
    names = tuple(f"S{i}.NS" for i in range(300))
    monkeypatch.setattr(state, "cfg", lambda: SimpleNamespace(custom_universe=names))
    asked = []
    def refuse(s, timeout=0): asked.append(s); raise RuntimeError("403")
    monkeypatch.setattr(sf, "filings", refuse)
    assert "10 failed" in job._filings(date(2026, 12, 23)) and len(asked) == 10
    assert all(not d["quarters"] for d in store.docs.values())
    monkeypatch.setattr(sf, "filings", lambda s, timeout=0: asked.append(s) or []); asked.clear(); store.docs.clear()
    job._filings(date(2026, 12, 23)); assert len(asked) == job.PER_RUN
    store.refuse, store.docs = True, {}; asked.clear()
    assert "3 refused by the database" in job._filings(date(2026, 12, 23)) and len(asked) == 3
    monkeypatch.setattr(db, "load_company_facts", lambda names, strict=False: 1 / 0 if strict else {})
    asked.clear(); assert job.run("t", date(2026, 12, 23))["filings"] == "failed: ZeroDivisionError" and asked == []     # an unread store is not an empty one


def test_ratings_once_a_month_and_never_over_the_ownership(store, monkeypatch):
    store.docs = {"KEC": {"_id": "KEC", "quarters": [_row("2026-09-30")], "asked": "2026-12-01"}}
    client, asked = SimpleNamespace(close=lambda: asked.append("closed")), []
    monkeypatch.setattr(af, "session", lambda: (client, "k"))
    monkeypatch.setattr(af, "ask", lambda c, k, s: asked.append(s) or (None if s == "ITC" else af.parse(YAHOO)))
    assert job._ratings(date(2026, 12, 23)) == "3 due; 2 stored, 1 unknown to Yahoo, 0 failed in a row at the end, 0 refused by the database" and asked[-1] == "closed"
    assert store.docs["KEC"]["quarters"] and store.docs["KEC"]["asked"] == "2026-12-01" and store.docs["KEC"]["analysts"]["rating"]["n_analysts"] == 24
    assert job._ratings(date(2027, 1, 21)) == "all asked this month" and job._ratings(date(2027, 1, 22)).startswith("3 due")
    monkeypatch.setattr(sf, "filings", lambda s, timeout=0: []); job._filings(date(2027, 1, 25))
    assert store.docs["KEC"]["analysts"]["rating"]["n_analysts"] == 24                      # and the filing job keeps the ratings
    def no(): raise af.Refused("429")
    monkeypatch.setattr(af, "session", no)
    assert job._ratings(date(2027, 3, 1)) == "Yahoo refused: 429"


def test_the_two_lists_and_a_failing_part(store, monkeypatch):
    monkeypatch.setattr(sf, "fetch_pledges", lambda: sf.pledges(PLEDGE, COMPANIES))
    assert job._pledges(date(2026, 12, 23)) == "5 companies, 1 names not listed"
    job._LISTS.clear(); assert job._pledges(date(2026, 12, 29)) == "a week old at most"
    job._LISTS.clear(); assert job._pledges(date(2026, 12, 30)).startswith("5 companies")
    store.days["results"] = {"2026-12-30": {"day": "2026-12-30", "dates": {"KEC": "2027-01-29"}}}; job._LISTS.clear()
    monkeypatch.setattr(clock, "ist_now", lambda: datetime(2027, 1, 29, 9, 0, tzinfo=clock.IST))
    got = job.read(["KEC", "NOSUCH"])
    assert got["KEC"]["pledge"][2] == 0.0 and got["KEC"]["results"] == "2027-01-29" and got["NOSUCH"] == {"quarters": [], "analysts": {}, "published": {}, "pledge": None, "results": None}
    monkeypatch.setattr(clock, "ist_now", lambda: datetime(2027, 1, 30, 9, 0, tzinfo=clock.IST))
    assert job.read(["KEC"])["KEC"]["results"] is None                                       # that day is over: no coming meeting
    for part in ("_results", "_told", "_filings", "_ratings"):
        monkeypatch.setattr(job, part, lambda d: "ok")
    monkeypatch.setattr(job, "_pledges", lambda d: 1 / 0)
    assert job.run("t", date(2026, 12, 30)) == {"pledges": "failed: ZeroDivisionError", "results": "ok", "told": "ok", "filings": "ok", "ratings": "ok"}


def test_the_sources_page(store, monkeypatch):
    monkeypatch.setattr(db, "count_company_facts", lambda q: (900, 850) if q == "2026-09-30" else (900, 0))
    ist = datetime(2026, 12, 23, 23, 0)
    rows = {r["key"]: r for r in job.source_rows(ist)}
    assert rows["shareholding"]["status"] == "STORED" and "850 of 900 stored companies have the quarter to 2026-09-30" in rows["shareholding"]["reason"]
    assert rows["pledges"]["status"] == rows["results"]["status"] == "DATA_NEEDED"
    store.days = {"pledges": {"2026-12-13": {"day": "2026-12-13", "rows": {}}}, "results": {"2026-12-19": {"day": "2026-12-19", "dates": {}}}}
    rows = {r["key"]: r["status"] for r in job.source_rows(ist)}
    assert rows == {"shareholding": "STORED", "pledges": "STALE", "results": "STORED"}
    from web.resource_feed import USED_BY
    assert {"shareholding", "pledges", "results"} <= set(USED_BY)


# ------------------------------------------------------------------ the pages
@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    from web.main import app
    c = TestClient(app); c.__enter__()
    assert c.post("/login", data={"email": "owner@sourceborn.in", "password": auth._SEEDED_PWD}).status_code == 200
    return c


def words(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def test_the_stocks_page_says_who_owns_it_and_where_figures_come_from(client, monkeypatch):
    monkeypatch.setattr(clock, "ist_now", lambda: datetime(2026, 12, 23, 18, 0, tzinfo=clock.IST))
    monkeypatch.setattr(cn, "_filings", lambda t, d: {"rows": [], "since": "2026-11-08", "more": 0}); monkeypatch.setattr(cn, "_headlines", lambda t: {"rows": [], "days": 7})
    monkeypatch.setattr(db, "load_figures", lambda s: [
        {"symbol": s, "field": "annualNetIncome", "as_of": "2026-03-31", "value": 6.71e9, "currency": "INR", "source": "Yahoo", "fetched": "2026-12-01",
         "was": [{"value": 7.0e9, "currency": "INR", "fetched": "2026-10-01", "until": "2026-11-01"}, {"value": 6.9e9, "currency": "INR", "fetched": "2026-11-01", "until": "2026-12-01"}]},
        {"symbol": s, "field": "quarterlyBasicEPS", "as_of": "2026-09-30", "value": 4.1, "currency": "INR", "source": "Yahoo", "fetched": "2026-12-01", "was": []}])
    net = []
    monkeypatch.setattr(sf, "latest", lambda s, timeout=0: net.append(s) or {**sf.read(XML["KEC"]), "quarter": "2026-09-30", "day": "2026-09-30"})
    cf.set_reader(lambda names: {"KEC": {"quarters": [_row("2026-09-30", 8.69), _row("2026-06-30", 9.0)], "pledge": ["2026-09-30", 50.1, 12.21, 5.43], "results": "2027-01-29"}})
    cn._KEPT.clear()
    try:
        html = client.get("/chart/KEC/news").text; said = words(html)
        assert net == [] and 'data-pledged="12.21"' in html                                 # this quarter is stored: NSE is not asked
        assert "Who owns it (quarter to 2026-09-30): promoters 50.1% · foreign investors 8.7% (-0.3) · Indian institutions 20.8%" in said
        assert "Promoters have pledged 12.21% of their shares (2026-09-30)" in said and "Board meets about results on 2027-01-29" in said
        assert "run to 2026-09-30, from Yahoo, in INR, read 2026-12-01" in said
        assert "Year to 2026-03-31: profit is now 6,710,000,000, was 6,900,000,000 until 2026-12-01." in said
        cf.set_reader(lambda names: {"KEC": {"quarters": [_row("2026-06-30", 9.0), _row("2026-03-31", 9.5)]}}); cn._KEPT.clear()
        assert xp.institutional_holdings("KEC.NS")["fii_delta"] == -0.5
        said = words(client.get("/chart/KEC/news").text)                                    # stored to June only: NSE is asked, and June's change is not September's
        assert net == ["KEC"] and "quarter to 2026-09-30" in said and "foreign investors 8.7% ·" in said
        net.clear(); cf.set_reader(lambda names: {}); cn._KEPT.clear()
        said = words(client.get("/chart/KEC/news").text)
        assert net == ["KEC"] and "foreign investors 8.7% ·" in said and "pledged" not in said                     # nothing stored: NSE's filing, no change shown
        # NSE refuses: what the app has stays on the page, with its quarter
        monkeypatch.setattr(sf, "latest", lambda s, timeout=0: 1 / 0); cn._KEPT.clear()
        june = {"quarters": [{**_row("2026-06-30", 9.0), "fii_pct": None, "mf_pct": None}], "pledge": ["2026-09-30", 50.1, 12.21, 5.43], "results": "2027-01-29"}
        cf.set_reader(lambda names: {"KEC": june})
        said = words(client.get("/chart/KEC/news").text)
        assert "(quarter to 2026-06-30): promoters 50.1% · foreign investors not told · Indian institutions 20.8% , of which funds not told." in said
        assert "pledged 12.21%" in said and "results on 2027-01-29" in said
        cn._KEPT.clear(); cf.set_reader(lambda names: {"KEC": {**june, "quarters": []}}); monkeypatch.setattr(cf, "quarters", lambda t: [])
        said = words(client.get("/chart/KEC/news").text)
        assert "Who owns it : could not be read just now." in said and "pledged 12.21%" in said and "results on 2027-01-29" in said
    finally:
        cf.set_reader(None); cn._KEPT.clear()


def test_scan_shows_the_pledge(monkeypatch):
    from web.routes import scan_routes
    cf.set_reader(lambda names: {"KEC": {"quarters": [_row("2026-09-30")], "pledge": ["2026-09-30", 50.1, 12.21, 5.43]}})
    try:
        assert scan_routes._institutional([{"ticker": "KEC.NS"}, {}, None])["KEC.NS"]["pledge"][2] == 12.21
    finally:
        cf.set_reader(None)


# ------------------------------------------------------------------ the rupee after August
def test_the_rupee_rate_after_the_old_files_last_day(monkeypatch):
    monkeypatch.setattr(macro_feeds, "series_points", lambda s: [("2026-08-01", 1.0), ("2026-09-30", 94.1), ("2026-12-22", 92.79)] if s == "rbi_usdinr" else [])
    assert snapshot.usdinr_at("2026-03-31")[1] <= "2026-03-31" and snapshot.usdinr_at("2026-08-13") == (95.4025, "2026-08-13")
    assert snapshot.usdinr_at("2026-09-30") == (94.1, "2026-09-30") and snapshot.usdinr_at("2026-12-31") == (92.79, "2026-12-22")
    assert snapshot.usdinr_at("2026-09-01") == (95.4025, "2026-08-13")                      # no later rate by that day
    monkeypatch.setattr(macro_feeds, "series_points", lambda s: [])
    assert snapshot.usdinr_at("2026-12-31") == (95.4025, "2026-08-13")
    monkeypatch.setattr(macro_feeds, "series_points", lambda s: 1 / 0)
    assert snapshot.usdinr_at("2026-08-13") == (95.4025, "2026-08-13")                      # a day of the file never waits for the database


# ------------------------------------------------------------------ the figures' store
def test_what_is_asked_of_the_database(monkeypatch):
    sent = []
    figures = SimpleNamespace(bulk_write=lambda ops, ordered: sent.extend(ops) or SimpleNamespace(acknowledged=True, upserted_count=len(ops), matched_count=0),
                              find=lambda where, *a, **k: sent.append((where, a)) or [])
    monkeypatch.setattr(db, "_CONNECTED", True); monkeypatch.setattr(db, "_DB", SimpleNamespace(fundamentals=figures))
    row = {"symbol": "TCS", "field": "annualNetIncome", "as_of": "2026-03-31", "value": 5.0, "currency": "INR", "source": "Yahoo", "fetched": "2026-12-23"}
    assert db.save_fundamentals_rows([row]) == 1
    step = sent[0]._doc[0]["$set"]
    assert {k: step[k]["$literal"] for k in row} == row and step["was"]["$cond"][1]["$slice"][1] == -5          # tried on a real MongoDB 8 too (see the record)
    sent.clear(); db.load_fundamentals_rows(); db.load_figures("M&M")
    assert sent[0][1] == ({"_id": 0, "symbol": 1, "field": 1, "as_of": 1, "value": 1},) and sent[1][0] == {"_id": {"$gte": "M&M|", "$lt": "M&M}"}}


def test_yahoos_currency_is_kept(monkeypatch):
    from trading import data_refresh as dr
    answer = {"timeseries": {"result": [{"meta": {"type": ["annualNetIncome"]}, "annualNetIncome": [
        {"asOfDate": "2026-03-31", "currencyCode": "USD", "reportedValue": {"raw": 3.3e9}}, None, {"asOfDate": "2025-03-31", "reportedValue": {"raw": 3.1e9}}]}]}}
    monkeypatch.setattr(dr.httpx, "get", lambda *a, **k: SimpleNamespace(json=lambda: answer))
    rows = dr.fetch_fundamentals_budgeted(["INFY"], sleep_s=0)["rows"]
    assert [(r["currency"], r["source"]) for r in rows] == [("USD", "Yahoo"), ("", "Yahoo")] and len(rows[0]["fetched"]) == 10


# ------------------------------------------------------------------ D21: when the results were told
def test_the_first_telling_counts():
    from trading import results_dates as rd
    old = [{"toDate": "31-Mar-2024", "broadCastDate": "12-Apr-2024 16:31:06"}, {"toDate": "31-Mar-2024", "broadCastDate": "20-Jun-2024 10:00:00"},
           {"toDate": "31-Mar-2023", "broadCastDate": None, "filingDate": "12-Apr-2023 18:00"}, {"toDate": "31-Mar-2022", "broadCastDate": "12-Apr-2024 16:31:06"}, {"toDate": "x"}]
    new = [{"qe_Date": "30-SEP-2026", "broadcast_Date": "08-Oct-2026 22:07:33"}, {"qe_Date": "30-SEP-2026", "broadcast_Date": "08-Oct-2026 22:07:30"}]
    assert rd.parse(old, new) == {"2024-03-31": "2024-04-12", "2023-03-31": "2023-04-12", "2026-09-30": "2026-10-08"}
    days = rd.of("TCS")
    assert days["2026-03-31"] == "2026-04-09" and rd.of("NOSUCH") == {}
    lags = [(date.fromisoformat(b) - date.fromisoformat(a)).days for s in rd._file for a, b in rd._file[s].items()]
    assert len(rd._file) == 199 and min(lags) > 0 and max(lags) <= rd.LATEST


def test_the_dens_valuation_starts_on_the_real_day_and_the_exits_record_does_not_move(monkeypatch):
    from web import valuation_chain_view as chain
    from trading import results_dates as rd
    row = lambda **k: chain.row_for("TCS.NS", state.cfg(), state.portfolio(), **k)       # noqa: E731
    shown, record = row(), row(tested_rule=True)
    assert (shown["snapshot"]["publication_date"], shown["snapshot"]["publication_assumed"]) == ("2026-04-09", False)
    assert (record["snapshot"]["publication_date"], record["snapshot"]["publication_assumed"]) == ("2026-05-15", True)
    monkeypatch.setattr(rd, "of", lambda s, stored=True: {"2026-03-31": "2026-05-29"})
    moved, still = row(), row(tested_rule=True)
    assert moved["snapshot"]["publication_date"] == "2026-05-29" and moved["range"]["base"] and still["range"] == record["range"]
    monkeypatch.setattr(rd, "of", lambda s, stored=True: {})
    assert row()["snapshot"]["publication_assumed"] is True                                  # a company without a day: the guess, named as one


def test_the_evening_job_reads_what_every_company_told_since(store, monkeypatch):
    from trading import results_dates as rd
    asked, said = [], {"KEC": {"2026-09-30": "2026-11-02", "2026-06-30": "2026-08-10"}, "TCS": {"2026-12-31": "2027-01-11"}, "ELSEWHERE": {"2026-09-30": "2026-11-01"}}
    monkeypatch.setattr(rd, "fetch", lambda start, end, timeout=0: asked.append((start.isoformat(), end.isoformat())) or said)
    assert job._told(date(2027, 1, 12)) == "2 companies told results" and asked == [("2026-12-20", "2027-01-12")]      # on from the committed file
    assert set(store.docs[job.TOLD]["told"]) == {"KEC", "TCS"}                               # held, scanned or valued ones only
    said = {"KEC": {"2026-09-30": "2026-12-01"}, "TCS": {"2027-03-31": "2027-04-10"}}
    assert job._told(date(2027, 4, 12)) == "1 companies told results" and asked[-1] == ("2027-01-09", "2027-04-12")
    assert store.docs[job.TOLD]["told"] == {"KEC": {"2026-09-30": "2026-11-02", "2026-06-30": "2026-08-10"}, "TCS": {"2026-12-31": "2027-01-11", "2027-03-31": "2027-04-10"}}      # the first telling stays
    cf.set_reader(job.read)
    try:
        assert rd.of("KEC")["2026-09-30"] == "2026-11-02" and rd.of("KEC", stored=False) == {} and rd.of("TCS")["2026-03-31"] == "2026-04-09"
        assert rd.of("TCS")["2027-03-31"] == "2027-04-10"
    finally:
        cf.set_reader(None)
    monkeypatch.setattr(db, "load_company_facts", lambda names, strict=False: 1 / 0 if strict else {})
    assert job.run("t", date(2027, 4, 13))["told"] == "failed: ZeroDivisionError"            # an unread store is not an empty one: the list would be lost


def test_nses_list_of_results_page_by_page(monkeypatch):
    from trading import results_dates as rd
    monkeypatch.setattr(rd, "PAGE", 2)
    row = lambda s, d: {"symbol": s, "qe_Date": "30-SEP-2026", "broadcast_Date": d}         # noqa: E731
    pages, asked = [[row("KEC", "02-Nov-2026 10:00"), row("TCS", "08-Oct-2026 22:07:33")], [row("KEC", "01-Nov-2026 10:00"), {"symbol": None}], []], []

    def get(url, params, **k):
        asked.append(params)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": pages[params["page"] - 1]} if pages else ["no"])
    monkeypatch.setattr(rd.httpx, "get", get)
    got = rd.fetch(date(2026, 10, 1), date(2026, 11, 5))
    assert got["KEC"] == {"2026-09-30": "2026-11-01"} and got["TCS"] == {"2026-09-30": "2026-10-08"}
    assert [a["page"] for a in asked] == [1, 2, 3] and (asked[0]["from_date"], asked[0]["to_date"]) == ("01-10-2026", "05-11-2026")
    pages[:] = [[row("KEC", "02-Nov-2026 10:00")] * 2] * 12
    with pytest.raises(ValueError):                                                          # never a cut list told as the whole one
        rd.fetch(date(2026, 1, 1), date(2026, 11, 5))
    pages.clear()
    with pytest.raises(ValueError):
        rd.fetch(date(2026, 1, 1), date(2026, 11, 5))
