"""Rows D6, D40, D41: order values read from real NSE filings, the news families, the
market headlines, the option pool and the risk-premium range."""
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from trading import company_filings as cf, news_feed as nf, shareholding_filing as sf, valuation_context as vc, world_news as wn

ROOT = Path(__file__).resolve().parents[2]
REAL = json.loads((ROOT / "trading/tests/fixtures/nse_announcements_2026-12-22.json").read_text())
#: read by hand from each filing's own summary, in crore; None = the filing gives no value
VALUES = {"KEC": 2135.0, "OMPOWER": 229.74, "LCCPROJECT": 565.07, "INNOVISION": 7.04, "SHALPAINTS": 50.3, "AARON": 0.22, "PTCIL": None, "ZAGGLE": None,
          "SKIPPER": 1520.0, "PARIN": 1.57, "AVANTEL": 2.18, "AZAD": 1481.0, "WELCORP": 2200.0, "ALPHAGEO": 0.43, "VOLTAMP": 341.46, "BEML": 284.17}


@pytest.mark.parametrize("symbol", sorted(VALUES))
def test_the_order_value_of_a_real_filing(symbol):
    row = next(r for r in cf.parse(REAL) if r["symbol"] == symbol and r["kind"] == cf.ORDER)
    assert row["crore"] == VALUES[symbol] and row["summary"]


@pytest.mark.parametrize("text, crore", [
    ("The contract value is ₹17,73,86,513. The execution period is two years.", 17.74),
    ("The total value of the order is 7,03,79,910 rupees.", 7.04),
    ("The order is valued at INR 106.15 crore. The transformers are 66/11.55 kV.", 106.15),
    ("The company received an order for 38,699 units of 160 MVA.", None),                               # a count is no money
    ("The aggregate value is approximately €10.62 million.", None),                                     # no rupee value: not guessed
    ("The outstanding order book has crossed Rs. 12,000 crore. New orders are worth Rs. 20 crore.", 20.0),
    ("This adds to a previous order of Rs. 900 crore. The new one is Rs. 64.78 Crore.", 64.78),
    ("The contract, valued at Rs. 1,395.99 Lakhs, was surrendered and terminated.", None),              # the order has ended
    ("A performance guarantee of Rs. 5 crore is due.", None),
    ("supply of 2.5 lakh smart meters valued at Rs 180 crore", 180.0), ("5 lakh tonnes of coal, worth Rs. 212.40 crore", 212.4),     # a quantity is no money
    ("1.2 crore litres of ethanol, aggregating to approximately INR 72 crore", 72.0), ("13Cr L80 tubing worth Rs 330 crore", 330.0),
    ("1,200 CR coils worth Rs 8 crore", 8.0), ("USD 5 lakh (approximately Rs 4.5 crore)", 4.5), ("worth USD 23.5 lakhs", None),
    ("The aggregate cumulative maximum contract value is 194.49 Crore, inclusive of GST.", 194.49),
    ("a Letter of Award worth Rs 1.2 lakh crore", 120000.0), ("Rs 0.85 lakh crore", 85000.0), ("worth Rs 2,500 million", 250.0), ("Rs 45.5 Mn", 4.55),
    ("Rs 1.5 billion", 150.0), ("an order worth Rs 120 crore from NTPC, taking its order book to Rs 1,500 crore", 120.0),
    ("Its order book of Rs 1,500 crore grew by an order worth Rs 120 crore", 120.0),
    ("worth Rs 75 crore from NHPC. The agreement can be terminated with 30 days' notice.", 75.0), ("The Rs 75 crore order has been cancelled.", None),
    ("worth Rs 1,000 crore. The share of X Limited is Rs 260 crore", None), ("a joint venture won an order of Rs 1,000 crore", None),     # not all of it is the company's
    ("reduced from Rs 500 crore to Rs 350 crore", None), ("increasing the value by Rs 30 crore", None), ("between Rs 1,000 crore and Rs 2,500 crore", None),
    ("Rs 1,000 crore to Rs 2,500 crore", None), ("Rs 2.5 crore per month for 36 months, for a total of Rs 90 crore", 90.0), ("Rs 2.5 crore per month", None),
    ("Two orders of Rs 40 crore and Rs 60 crore, in total Rs 100 crore", 100.0), ("A revised order for 5,000 units from APEPDCL, valued at Rs. 58.89 Crore", 58.89),
    # second review, 23 Dec: "total" is the order's only when the words say so
    ("secured new orders worth Rs. 1,012 Crores. With these orders, the total year to date order intake stands at Rs. 17,000 Crores.", 1012.0),
    ("an order worth Rs 120 crore, taking the total order inflow this year to Rs 2,000 crore", 120.0), ("The total unexecuted orders stand at Rs 2,000 crore", None),
    ("worth Rs 120 crore. The total cost of the project is Rs 5,000 crore.", 120.0), ("worth Rs 120 crore. Its total income in FY26 was Rs 5,000 crore.", 120.0),
    ("Two orders of Rs 40 crore and Rs 60 crore, totalling Rs 100 crore", 100.0), ("orders for Rs 40 crore and Rs 60 crore; the combined order value is Rs 100 crore", 100.0),
    ("an order worth Rs. 85,00,00,000/- from BHEL", 85.0), ("₹17,73,86,513/-", 17.74), ("Rs. 85 crore/-", 85.0), ("Rs. 85 Crs.", 85.0), ("an order of Rs 120 crore (a domestic contract)", 120.0),
    ("Rs 2.5 crore/month", None), ("Rs 2.5 crore a year", None), ("Rs 2 lakh (each)", None), ("Rs 30 crore annually for three years", None), ("The annual contract value is Rs 30 crore for 3 years", None),
    ("The unit price is Rs 3 crore; the order is worth Rs 90 crore", 90.0),
    ("Rs 1,000 crore to 2,500 crore", None), ("Rs 1,000 crore - 2,500 crore", None), ("a significant order (Rs 1,000-2,500 crore)", None), ("The value is 1,000 crore to 2,500 crore", None),
    ("valued at 2.5 crore US dollars (approximately Rs 210 crore)", 210.0), ("valued at 25 lakh euros", None), ("worth 1.5 crore dollars", None), ("worth 30 crore Bangladeshi taka", None),
    ("Under the Rs 5,000 crore Jal Jeevan Mission, the company has secured an order for Rs 120 crore", 120.0),
    ("received an order under the Rs 5,000 crore Jal Jeevan Mission, worth Rs 120 crore", 120.0),
    ("Including GST of Rs 36 crore, the order is worth Rs 236 crore", 236.0), ("an order worth Rs 236 crore including GST", 236.0),
    ("The project has a total outlay of Rs 5,000 crore. The company's order is worth Rs 120 crore.", 120.0),
    ("excludes customer supplied material worth Rs 40 crore and is worth Rs 120 crore", 120.0),
    ("It holds a Rs 1,500 crore order book", None), ("a plan for Rs 5,000 crore and a package of Rs 120 crore", None), ("a fee of Rs 2 crore/- per month", None),
    ("an order worth Rs 120 crore and another order worth Rs 80 crore", 120.0),
    ("The Rs 5,000 crore plant and the Rs 120 crore package were awarded", None), ("The Rs 120 crore package was awarded", 120.0),      # two amounts, neither tied to the order
    ("", None), (None, None)])
def test_which_amount_is_the_order(text, crore):
    assert cf.order_crore(text) == crore


def test_routine_filings_are_left_out_and_a_regulators_order_is_not_a_sale():
    got = cf.parse(REAL)
    kinds = {r["kind"] for r in got}
    assert not kinds & cf.ROUTINE and {"Trading Window", "Copy of Newspaper Publication"} <= {r["desc"] for r in REAL}
    assert [r["at"] for r in got] == sorted((r["at"] for r in got), reverse=True)
    assert {r["crore"] for r in got if r["kind"] == "Action(s) taken or orders passed"} == {None}
    silent = next(r for r in got if r["kind"] == cf.ORDER and not r["summary"])
    assert silent["crore"] is None and silent["text"]                                       # no summary: the first lines, no value
    assert all(r["url"].startswith("https://") for r in got if r["url"]) and all(len(r["text"]) <= cf.TEXT_CAP for r in got)
    fine = {"symbol": "X", "sort_date": "2026-12-22 10:00:00", "voiceSummary": "The regulator passed an order for Rs 12 crore."}
    assert [r["crore"] for r in cf.parse([{**fine, "desc": cf.ORDER}, {**fine, "desc": "Action(s) taken or orders passed"}])] == [12.0, None]
    odd = [{"symbol": "X", "desc": "Updates", "sort_date": "not a time"}, {"symbol": "", "desc": "Updates", "sort_date": "2026-12-22 10:00:00"},
           {"symbol": "X", "desc": "Updates", "sort_date": "2026-12-22 10:00:00", "attchmntFile": "javascript:alert(1)"}]
    assert [(r["symbol"], r["url"]) for r in cf.parse(odd)] == [("X", "")]


def test_what_nse_is_asked(monkeypatch):
    asked, answer = [], REAL

    def get(url, params, **kw):
        asked.append((url, params))
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: answer)
    monkeypatch.setattr(cf.httpx, "get", get)
    cf.fetch(date(2026, 12, 21), date(2026, 12, 22))
    cf.fetch(date(2026, 12, 21), date(2026, 12, 22), symbol="M&M")
    assert asked[0] == (cf.URL, {"index": "equities", "from_date": "21-12-2026", "to_date": "22-12-2026"}) and asked[1][1]["symbol"] == "M&M"
    answer = {"error": "blocked"}
    with pytest.raises(ValueError):
        cf.fetch(date(2026, 12, 21), date(2026, 12, 22))


# ------------------------------------------------------------------ the news families
@pytest.mark.parametrize("title, tag", [
    ("GRSE emerges as lowest bidder for 22 interceptor boats", "lowest_bidder"), ("HG Infra declared L-1 bidder by REC", "lowest_bidder"),
    ("Lupin launches Esiflo inhaler range in India", "launch"), ("Kabra Extrusiontechnik schedules plant visit by analysts", "management_meeting"),
    ("Tata Motors MD meets Karnataka chief minister", "management_meeting"), ("Orient Technologies investor day on Monday", "management_meeting")])
def test_the_new_families(title, tag):
    assert tag in nf.classify_headline(title)[0]


def test_the_new_labels_make_no_event_however_often_they_are_told():
    """A stock with a news event stays on the scan list at the weekly rebuild, so a new label must not make one."""
    titles = ["Lupin launches Esiflo inhaler range in India", "Lupin unveils a new product", "Lupin rolls out its app", "Lupin investor day on Monday",
              "Lupin emerges as lowest bidder", "Lupin declared L-1 bidder"]
    got = nf.judge("LUPIN.NS", [nf.Headline(t, "", "") for t in titles * 3], "")
    assert got.verdict == "PASS" and got.opp_score == got.risk_score == 0 and set(got.tags) == {"launch", "management_meeting", "lowest_bidder"}
    assert "launch" not in nf.classify_headline("Lupin launches buyback of shares")[0]
    assert "lowest_bidder" not in nf.classify_headline("KEC at L1 support as shares fall")[0]


def _rss(*rows):
    return "<rss><channel>" + "".join(f"<item><title>{t}</title><link>https://news.example/{i}</link><pubDate>{d} GMT</pubDate><source>S</source></item>"
                                      for i, (t, d) in enumerate(rows)) + "</channel></rss>"


def test_headlines_are_newest_first_and_the_card_asks_once(monkeypatch):
    rows = [("Skipper wins order one", "Mon, 21 Dec 2026 10:00:00"), ("Skipper wins order two", "Wed, 23 Dec 2026 01:00:00"),
            ("Skipper without a day", "soon"), ("Skipper wins order three", "Tue, 22 Dec 2026 23:59:59")]
    calls, fail = [], False

    class Answer:
        __enter__ = lambda s: s
        __exit__ = lambda s, *a: False
        read = lambda s: _rss(*rows).encode()

    def ask(req, timeout):
        calls.append(timeout)
        if fail:
            raise OSError("down")
        return Answer()
    monkeypatch.setattr(nf.urllib.request, "urlopen", ask); monkeypatch.setattr(nf.time, "sleep", lambda s: calls.append(("slept", s)))
    got = nf.fetch_headlines("SKIPPER.NS")
    assert [h.title[-5:] for h in got] == ["r two", "three", "r one", "a day"]
    assert [h.title[-5:] for h in nf.fetch_headlines("SKIPPER.NS", limit=2, newest=True)] == ["r two", "three"]      # a page: the newest of all
    assert [h.title[-5:] for h in nf.fetch_headlines("SKIPPER.NS", limit=2)] == ["r two", "r one"]                   # the verdict: Google's first two, as before
    calls.clear(); fail = True
    assert nf.fetch_headlines("SKIPPER.NS", attempts=1, timeout=10.0) is None and calls == [10.0]
    calls.clear()
    assert nf.fetch_headlines("SKIPPER.NS") is None and [c for c in calls if not isinstance(c, tuple)] == [nf.FETCH_TIMEOUT] * 3


def test_a_page_that_is_no_feed_is_no_answer(monkeypatch):
    class Page:
        __enter__ = lambda s: s
        __exit__ = lambda s, *a: False
        read = lambda s: b"<!doctype html><title>Before you continue to Google</title>"
    asked = []
    monkeypatch.setattr(nf.urllib.request, "urlopen", lambda req, timeout: asked.append(1) or Page()); monkeypatch.setattr(nf.time, "sleep", lambda s: None)
    assert nf.fetch_headlines("SKIPPER.NS") is None and len(asked) == 3
    assert nf.read_stock("SKIPPER.NS").verdict == "UNKNOWN"


# ------------------------------------------------------------------ the market's headlines
def test_market_headlines_must_be_about_the_question(monkeypatch):
    rows = [("Rupee falls to 93 - Reuters", "Tue, 22 Dec 2026 10:00:00"), ("LATEST MOBILE PHONES - ABP", "Wed, 23 Dec 2026 10:00:00"),
            ("Rupee falls to 93 - The Hindu", "Wed, 23 Dec 2026 09:00:00"), ("RBI holds the repo rate - Mint", "Wed, 23 Dec 2026 08:00:00")]
    text = _rss(*rows)
    monkeypatch.setattr(wn.httpx, "get", lambda url, **kw: SimpleNamespace(raise_for_status=lambda: None, text=text))
    got = wn.topic("rupee", dict((n, a) for n, _q, a in wn.TOPICS)["Rupee and money policy"])
    assert [r["title"] for r in got] == ["RBI holds the repo rate - Mint", "Rupee falls to 93 - Reuters"]               # one of each, newest first
    monkeypatch.setattr(wn, "PER_TOPIC", 1)
    assert [r["title"] for r in wn.topic("rupee", "rupee|rbi")] == ["Rupee falls to 93 - Reuters"]                      # Google's best one stays
    text = "<html>are you a robot</html>"
    got = wn.read()
    assert got["rows"] == {} and got["failed"] == [t[0] for t in wn.TOPICS]


# ------------------------------------------------------------------ the option pool
TAGS = {"shares": "NumberOfFullyPaidUpEquityShares", "options": "NumberOfSharesOutstandingESOPGranted",
        "waiting": "NumberOfSharesUnderlyingOutstandingConvertibleSecuritiesWarrantsAndESOP"}


def _xml(**facts):
    return "<x>" + "".join(f'<in-bse-shp:{TAGS[k]} contextRef="{c}" unitRef="shares" decimals="0">{v}</in-bse-shp:{TAGS[k]}>'
                           for k, vals in facts.items() for c, v in vals) + "</x>"


def test_the_option_pool_of_the_whole_company():
    whole, group = "ShareholdingPattern_ContextI", "PublicShareholding_ContextI"
    pool = lambda xml: {k: v for k, v in sf.read(xml).items() if k in ("shares", "options", "waiting", "pct")}      # noqa: E731
    got = pool(_xml(shares=[(group, 10), (whole, 4048841348)], options=[(whole, 13596123)], waiting=[(whole, 23031353)]))
    assert got == {"shares": 4048841348.0, "options": 13596123.0, "waiting": 23031353.0, "pct": 0.57}
    assert pool(_xml(shares=[(whole, 1000)], options=[(whole, 50)]))["pct"] == 5.0
    assert pool(_xml(shares=[(whole, 1000)])) == {"shares": 1000.0, "options": 0.0, "waiting": 0.0, "pct": 0.0}
    assert sf.read(_xml(shares=[(group, 10)])) is None and sf.read("<html/>") is None


def test_the_newest_filing_from_nses_own_archive(monkeypatch):
    link = "https://nsearchives.nseindia.in/corporate/xbrl/SHP_{}_WEB.xml".format
    rows, read = [{"date": "30-JUN-2026", "xbrl": link(1)}, {"date": "31-DEC-2026", "xbrl": "https://evil.example/a.xml"},
                  {"date": "30-SEP-2026", "xbrl": link(2)}, {"date": "?", "xbrl": link(3)}], []

    def get(url, **kw):
        read.append(url)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: rows, text=_xml(shares=[("ShareholdingPattern_ContextI", 1000)]))
    monkeypatch.setattr(sf.httpx, "get", get)
    assert sf.latest("INFY")["day"] == "2026-09-30" and read == [sf.URL, link(2)]
    rows = rows[1:2]
    with pytest.raises(ValueError):
        sf.latest("INFY")


# ------------------------------------------------------------------ the risk premium's range
def _vix(last, middle=16.0, n=2600):
    s = pd.Series(np.full(n, middle), index=pd.bdate_range(end="2026-12-22", periods=n)); s.iloc[-1] = last
    return s


def test_the_premium_range_by_market_stress():
    calm = vc.premium_range(_vix(12.96), 5.0, 6.7, 8.0)
    assert (round(calm["low"], 2), round(calm["high"], 2), calm["middle"], calm["day"]) == (4.05, 4.5, 16.0, "2026-12-22")
    assert calm["at_low"] > calm["at_high"] > 0                                             # a smaller premium is a higher value
    storm = vc.premium_range(_vix(36.0), 5.0, 6.7, 8.0)
    assert (round(storm["low"], 2), round(storm["high"], 2)) == (7.5, 11.25) and storm["at_high"] < storm["at_low"] < 0
    leg = vc.rates_leg(100.0, 6.7, 6.7, 5.0, 8.0, storm["low"] - 5.0)
    assert storm["at_low"] == pytest.approx(leg["multiplier"] * 100 - 100)
    assert vc.premium_range(_vix(16.0), 5.0, 6.7, 8.0)["at_low"] == pytest.approx(0)
    old = _vix(12.96); old.iloc[:80] = 90.0
    assert vc.premium_range(old, 5.0, 6.7, 8.0) == calm                                      # ten years, not all there is
    no_rate = vc.premium_range(_vix(12.96), 5.0, None, 8.0)
    assert no_rate["low"] == calm["low"] and no_rate["at_low"] is None and no_rate["at_high"] is None
    assert vc.premium_range(None, 5.0, 6.7, 8.0) is None and vc.premium_range(_vix(12.96, n=700), 5.0, 6.7, 8.0) is None


def test_no_trading_code_reads_any_of_it():
    names = ("company_filings", "world_news", "shareholding_filing", "premium_range", "typed_change", "company_news", "news_jobs", "revalue")
    for f in ("engine", "risk", "orders", "danger", "scoring", "exits", "sizing", "triggers", "valuation_exit"):
        text = (ROOT / f"trading/{f}.py").read_text()
        assert not [n for n in names if n in text], f
    assert not [n for n in names if n in (ROOT / "web/valuation_exit_feed.py").read_text()]
