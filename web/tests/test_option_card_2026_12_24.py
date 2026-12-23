"""Shipment set 2, part 5 (owner, 24 Dec 2026): option levels from NSE's evening file. Rows P9 P10."""
import importlib.util
import io
import json
import re
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from trading import nse_daily as ND, option_levels as O
from web import db, nse_files, option_card as C
from web.tests.test_open_interest_2026_12_23 import job  # noqa: F401
from web.tests.test_trade_report_2026_12_24 import book, owner  # noqa: F401

DAY, SOON, NEXT, FAR = date(2026, 12, 22), date(2026, 12, 24), date(2027, 1, 28), date(2027, 2, 25)
ROOT = Path(C.__file__).resolve().parents[1]


# ---------------------------------------------------------------- the levels --
def test_the_formula_gives_back_the_volatility_it_was_priced_at():
    for kind, strike in (("CE", 105.0), ("PE", 95.0), ("CE", 100.0), ("PE", 100.0)):
        paid = O.price(kind, 100.0, strike, .1, .32)
        assert O.implied(kind, 100.0, strike, .1, paid) == pytest.approx(.32, abs=1e-4)
    assert O.price("CE", 100, 100, 1, .2, .05) == pytest.approx(10.4506, abs=1e-4) and O.price("PE", 100, 100, 1, .2, .05) == pytest.approx(5.5735, abs=1e-4)     # the textbook's example
    # a call less a put = the price less the discounted strike
    assert O.price("CE", 100, 95, .5, .3) - O.price("PE", 100, 95, .5, .3) == pytest.approx(100 - 95 * np.exp(-O.RATE * .5))
    assert O.implied("CE", 100, 90, .1, 5.0) is None and O.implied("CE", 100, 90, .1, 0) is None and O.implied("PE", 100, 90, 0, 1) is None    # under its own worth, unpaid, over


def test_max_pain_is_where_the_holders_get_least():
    calls, puts = {90: 10, 100: 50, 110: 100}, {90: 100, 100: 50, 110: 10}
    by_hand = {s: sum(n * max(0, s - k) for k, n in calls.items()) + sum(n * max(0, k - s) for k, n in puts.items()) for s in (90, 100, 110)}
    assert O.max_pain(calls, puts) == min(by_hand, key=by_hand.get) == 100
    assert O.max_pain({100: 5}, {}) == 100 and O.max_pain({}, {}) is None and O.max_pain({100: 0}, {90: 0}) is None


def chain(expiry=NEXT, spot=100.0, vol=.30, day=DAY):
    t, rows = (expiry - day).days / 365, []
    for k, c, p in ((90, 5, 900), (95, 10, 400), (100, 300, 300), (105, 700, 20), (110, 800, 10), (115, 100, 5)):
        rows += [(expiry, "CE", float(k), float(c), O.price("CE", spot, k, t, vol), 10.0, spot), (expiry, "PE", float(k), float(p), O.price("PE", spot, k, t, vol), 10.0, spot)]
    return rows


def test_one_stock_reads_the_expiry_at_least_a_week_away():
    other = [(SOON, "CE", 200.0, 9e9, 1.0, 1.0, 100.0), (FAR, "PE", 50.0, 9e9, 1.0, 1.0, 100.0)]
    got = O.one_stock(chain() + other, DAY)
    assert got["expiry"] == "2027-01-28" and got["spot"] == 100 and [k for k, _ in got["calls"]] == [110, 105, 115] and [k for k, _ in got["puts"]] == [90, 95]
    assert got["iv"] == pytest.approx(.30, abs=1e-3) and got["pain"] == 100 and got["pcr"] == pytest.approx(1635 / 1915, abs=1e-3)
    assert O.one_stock([(DAY + timedelta(days=7), *r[1:]) for r in chain()], DAY) and O.one_stock([(DAY + timedelta(days=6), *r[1:]) for r in chain()], DAY) is None


def test_prices_that_did_not_trade_give_no_volatility_and_a_dead_chain_nothing():
    still = [(*r[:5], 0.0, r[6]) for r in chain()]
    assert O.one_stock(still, DAY)["iv"] is None and O.one_stock(still, DAY)["pain"] == 100
    far = [(*r[:5], 10.0 if r[2] == 90 else 0.0, r[6]) for r in chain()]
    assert O.one_stock(far, DAY)["iv"] is None                                      # the nearest traded strike is 10% off
    assert O.one_stock([(*r[:3], 0.0 if r[1] == "CE" else r[3], *r[4:]) for r in chain()], DAY) is None and O.one_stock([(*r[:3], 0.0, *r[4:]) for r in chain()], DAY) is None and O.one_stock([], DAY) is None


# ---------------------------------------------------------------- NSE's file and the store --
HEAD = "TradDt,FinInstrmTp,TckrSymb,OptnTp,OpnIntrst," + ",".join(k for k in ND.OPTION_COLUMNS if k not in ("OptnTp", "OpnIntrst"))


def bhavcopy(head=HEAD, broken=""):
    rows = [dict(TradDt="2026-12-22", FinInstrmTp="STF", TckrSymb=f"S{i}", OpnIntrst=10) for i in range(100)]
    for name, (x, kind, k, oi, close, traded, spot) in [*((("S0", r) for r in chain()) if broken else ()), *(("S1", r) for r in chain())]:
        rows.append(dict(TradDt="2026-12-22", FinInstrmTp="STO", TckrSymb=name, XpryDt=x, OptnTp=kind, StrkPric=broken if broken and name == "S1" else k, OpnIntrst=int(oi), ClsPric=close, TtlTradgVol=traded, UndrlygPric=spot))
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("f.csv", "\n".join([head, *(",".join(str(r.get(k, "")) for k in head.split(",")) for r in rows)]))
    return b.getvalue()


def test_the_evening_file_gives_open_interest_and_levels_from_one_read():
    asked = []
    got = ND.open_interest(DAY, lambda url: asked.append(url) or bhavcopy())
    assert asked == ["https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_20261222_F_0000.csv.zip"]
    assert got["oi"]["S1"] == [10, 1915, 1635] and set(got["options"]) == {"S1"} and got["options"]["S1"]["calls"][0] == [110, 800]


@pytest.mark.parametrize("raw, left", [(bhavcopy(HEAD.replace("StrkPric", "Strike")), set()), (bhavcopy(broken="n/a"), {"S0"})])
def test_a_changed_column_costs_the_levels_and_a_damaged_row_its_own_stock(raw, left):
    got = ND.open_interest(DAY, lambda url: raw)
    assert got["oi"]["S1"] == [10, 1915, 1635] and set(got["options"]) == left


WHOLE = {f"S{n}": {"iv": .2} for n in range(100)}


@pytest.fixture
def evening(job, monkeypatch):  # noqa: F811
    from trading.corporate_actions import recent_sessions
    days = recent_sessions(DAY, nse_files.OI_SESSIONS)
    monkeypatch.setattr(db, "option_day_tries", lambda n: {d: doc["tries"] for (f, d), doc in job.store.items() if f == "options"})
    monkeypatch.setattr(C, "last_seed_day", lambda: "2026-12-18")
    for d in days:
        job.store["oi", d] = {"day": d, "oi": {"TCS": [1, 1, 1]}, "_id": 1, "feed": "oi"}
    job.days, job.options = days, WHOLE
    job.src.open_interest = lambda d: job.asked.append(d.isoformat()) or {"day": d.isoformat(), "oi": {"TCS": [5, 1, 1]}, "options": job.options}
    return job


def test_the_job_stores_both_and_asks_again_only_for_what_is_missing(evening):
    evening.store.pop(("oi", evening.days[5]))
    evening.run()
    assert evening.asked == [evening.days[5], "2026-12-22", "2026-12-21"]            # the missing open interest first; levels from after the app's own file
    assert evening.store["options", "2026-12-22"]["options"] == WHOLE and evening.store["oi", "2026-12-22"]["oi"] == {"TCS": [1, 1, 1]}
    assert "options" not in evening.store["oi", evening.days[5]]
    evening.run()
    assert len(evening.asked) == 3


@pytest.mark.parametrize("options", [{}, {"TCS": {"iv": .2}}, {**WHOLE, "S0": {"iv": None}}, {s: {"iv": None} for s in WHOLE}])
def test_a_poor_file_is_read_three_times_said_on_the_page_and_never_again(evening, options):
    """Review: with a renamed column the app would have fetched 36 files a day for ever and said nothing; one with no
    traded prices would have counted as whole."""
    evening.options = options
    reps = [evening.run() for _ in range(5)]
    assert evening.asked == ["2026-12-22", "2026-12-21"] * 3 and evening.store["options", "2026-12-22"]["tries"] == 3
    assert reps[-1]["options_poor"] == ["2026-12-21", "2026-12-22"]
    line = lambda rep: next(x for x in nse_files.source_rows({nse_files.REPORT_KEY: rep}, datetime(2026, 12, 23, 10, 0)) if x["key"] == "nse_oi")["error"]       # noqa: E731
    assert "option levels of 2026-12-21, 2026-12-22 are missing or incomplete" in line(reps[-1]) and line({"days": {"oi": "2026-12-22"}}) == ""
    assert "did not confirm 2026-12-22" in line({"days": {"oi": "2026-12-22"}, "refused": ["options 2026-12-22"]})
    evening.options = WHOLE
    assert nse_files.run("21:20", date(2026, 12, 31), evening.src)["options_poor"] == []              # a week later it is no longer news


def test_a_poor_file_that_is_whole_at_the_next_look_counts(evening):
    evening.options = {}
    evening.run()
    evening.options = WHOLE
    assert evening.run()["options_poor"] == [] and evening.store["options", "2026-12-22"] == {"day": "2026-12-22", "options": WHOLE, "tries": 0, "_id": 1, "feed": "options"}
    evening.run()
    assert len(evening.asked) == 4


def test_a_refused_write_is_said(evening, monkeypatch):
    save = db.save_nse_day
    monkeypatch.setattr(db, "save_nse_day", lambda feed, doc: feed != "options" and save(feed, doc))
    assert evening.run()["refused"] == ["options 2026-12-22", "options 2026-12-21"]


def test_levels_that_cannot_be_checked_do_not_cost_the_open_interest(job, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db, "option_day_tries", lambda *a: 1 / 0)
    job.run()
    assert len(job.asked) == nse_files.OI_PER_RUN and ("oi", "2026-12-22") in job.store


class Days(list):
    """A stand-in for the stored days that answers a query as MongoDB does."""
    def find(self, where, what, max_time_ms=None):
        lo, hi = where["_id"]["$gte"], where["_id"]["$lt"]
        got = []
        for d in self:
            if lo <= d["_id"] < hi:
                doc = {"_id": d["_id"], **{k: d[k] for k in ("day", "tries") if k in what and k in d}}
                part = {s: v for s, v in (d.get("options") or {}).items() if f"options.{s}" in what}
                got.append({**doc, "options": part} if any(k.startswith("options.") for k in what) else doc)
        assert what and 0 < max_time_ms <= 8000 and all(w == 1 for w in what.values()) and "options" not in what       # never the whole day
        out = Days(got)
        out.sort = lambda key, way: Days(sorted(got, key=lambda d: d[key], reverse=way < 0))
        return out

    def limit(self, n):
        return list(self)[:n]


def test_the_two_reads_ask_for_the_newest_days_and_this_stock_only(monkeypatch):
    days = Days([{"_id": "options|2026-12-21", "day": "2026-12-21", "options": {"TCS": {"iv": .1}, "M&M": {"iv": .3}}}, {"_id": "options|2026-12-23", "day": "2026-12-23", "tries": 2, "options": {}},
                 {"_id": "options|2026-12-22", "day": "2026-12-22", "tries": 0, "options": {"TCS": {"iv": .2}}}, {"_id": "oi|2026-12-24", "day": "2026-12-24"}, {"_id": "options2|2026-12-24", "day": "2026-12-24"}])
    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "_DB", SimpleNamespace(nse_daily=days))
    assert db.option_rows("TCS", 2) == [("2026-12-23", None, False), ("2026-12-22", {"iv": .2}, True)] and db.option_rows("M&M", 9)[2] == ("2026-12-21", {"iv": .3}, True)
    assert db.option_day_tries(9) == {"2026-12-23": 2, "2026-12-22": 0, "2026-12-21": 0} and list(db.option_day_tries(1)) == ["2026-12-23"]
    monkeypatch.setattr(db, "_CONNECTED", False)
    for read in (lambda: db.option_rows("TCS", 2), lambda: db.option_day_tries(2)):
        with pytest.raises(RuntimeError):
            read()


# ---------------------------------------------------------------- the reading --
@pytest.fixture
def stored(monkeypatch):
    w = SimpleNamespace(rows=[("2026-12-23", O.one_stock(chain(), DAY), True), ("2026-12-22", None, False), ("2026-12-21", {"iv": .5, "expiry": "2027-01-28"}, True)])
    monkeypatch.setattr(db, "option_rows", lambda s, n: w.rows[:n])
    return w


def test_what_the_page_gets(stored):
    got = C.view("TCS", date(2026, 12, 24))
    past = C._seed("TCS")
    past = [v for d, v in sorted({**past, "2026-12-21": .5}.items())][-250:]
    assert got["day"] == date(2026, 12, 23) and got["until"] == NEXT and got["move"] == pytest.approx(100 * .3 * (35 / 365) ** .5, abs=.05)
    assert got["iv_rank"]["n"] == 250 and got["iv_rank"]["below"] == pytest.approx(100 * sum(v < got["iv"] for v in past) / 250) and got["iv_rank"]["high"] == .5
    assert C.view("NEWCO", date(2026, 12, 24))["iv_rank"] is None                   # one past day is no year


@pytest.mark.parametrize("rows, today, why", [
    ([], "2026-12-24", "not stored yet"), ([("2026-12-23", None, True)], "2026-12-24", "file of 23 Dec has nothing under this name"),
    ([("2026-12-23", None, False)], "2026-12-24", "under this name; it could not be read completely"), ([("2026-12-18", {"x": 1}, True)], "2026-12-24", "file of 18 Dec, is too old"),
    ([("2026-12-23", {"expiry": "2026-12-24"}, True)], "2026-12-24", "ended on 24 Dec")])
def test_nothing_old_or_empty_is_shown_as_todays(stored, rows, today, why):
    stored.rows = rows
    assert why in C.view("TCS", date.fromisoformat(today))["why"]


@pytest.mark.parametrize("closes, fits", [
    ({"2026-12-22": 99.0, "2026-12-23": 100.0, "2026-12-24": 86.0}, True), ({"2026-12-23": 100.0, "2026-12-24": 80.0}, False),        # a bonus of 1 for 4, history as it was
    ({"2026-12-23": 80.0, "2026-12-24": 81.0}, False),                                                                                # the same, history already put right
    ({"2026-12-23": 80.0, "2026-12-24": 100.0}, False), ({"2026-12-21": 60.0, "2026-12-24": 100.0}, True), ({"2026-12-21": 60.0}, True), ({}, True)])
def test_levels_far_from_the_price_are_not_shown(stored, closes, fits):
    got = C.view("TCS", date(2026, 12, 24), pd.Series(list(closes.values()), index=pd.to_datetime(list(closes)), dtype=float))
    assert ("why" not in got) == fits and (fits or "far from that now" in got["why"])


def test_levels_from_before_a_split_are_not_shown(stored, monkeypatch):
    """TECHM, 30 Nov 2026: the file of the evening before stood at Rs 1,813.93, the stock at Rs 950.37, and the
    newest stored close was still the old one. The file of the split's own evening is right, whatever is stored."""
    from trading import corporate_actions as CA
    monkeypatch.setattr(CA, "_SHARE_LOG", {"from": "2026-01-01", "day": "2026-12-24", "rows": [{"symbol": "TCS", "ex_date": "2026-12-24", "kind": "bonus", "subject": "Bonus 1:1"}]})
    old = pd.Series([100.0], index=pd.to_datetime(["2026-12-23"]))
    assert "had a split or a bonus after NSE's option file of 23 Dec" in C.view("TCS", date(2026, 12, 24), old)["why"]
    assert "why" not in C.view("INFY", date(2026, 12, 24), old)
    assert "why" not in C.view("TCS", date(2026, 12, 23), old)                      # not yet
    stored.rows[0] = ("2026-12-24", {**stored.rows[0][1], "spot": 50.0}, True)
    assert "why" not in C.view("TCS", date(2026, 12, 24), old)


def test_a_file_that_could_not_be_read_does_not_hide_the_one_before_it(stored):
    stored.rows.insert(0, ("2026-12-24", None, False))
    assert C.view("TCS", date(2026, 12, 24))["day"] == date(2026, 12, 23)
    stored.rows[0] = ("2026-12-24", None, True)                                     # read, and the stock is not in it
    assert "file of 24 Dec has nothing under this name" in C.view("TCS", date(2026, 12, 24))["why"]
    stored.rows[0] = ("2026-12-24", {**stored.rows[1][1], "pain": 1.0}, False)      # not complete, but this stock is
    assert C.view("TCS", date(2026, 12, 24))["pain"] == 1.0


def test_the_history_file_and_the_test_behind_the_sentence():
    assert C.last_seed_day() == "2026-12-22" and len(C._seed_days()) == 608 and C._seed("NOPE") == C._seed("BAJAJ") == {} and .05 < C._seed("TCS")["2026-12-22"] < 1
    r = json.loads(C.RESULT.read_text())
    assert r["walls_hold"] is False and r["pain_pulls"] is False                    # the page says "neither held nor pulled the price"
    assert not any(x["chance"] - x["beyond"] >= 2 for x in r["last_days"]["walls"].values()) and not any(x["nearer"] >= 53 for x in r["last_days"]["pain"].values())
    early, late = C.tested(False), C.tested(True)
    assert (early["cases"], late["cases"]) == (5930, 5957) and early["expiries"] == 29 and r["last_days"]["days_left"] == 7
    assert [round(t[k]) for t in (early, late) for k in ("call", "put")] == [27, 30, 14, 23]
    assert all(abs(t[k] - t[k + "_chance"]) < 2 for t in (early, late) for k in ("call", "put")) and all(t["nearer"] < 53 and t["moved"] < t["priced"] for t in (early, late))


def test_the_test_shown_is_the_one_for_as_many_days_before_the_expiry(stored):
    assert C.view("TCS", NEXT - timedelta(days=21))["why"] and C.OLD == 5
    stored.rows[0] = ("2027-01-07", stored.rows[0][1], True)
    assert C.view("TCS", NEXT - timedelta(days=21))["test"]["when"] == "a month" and C.view("TCS", NEXT - timedelta(days=20))["test"]["when"] == "a week"


def test_the_page_shows_it_with_the_answer_beside_it(owner, stored, monkeypatch):  # noqa: F811
    from web.tests.test_risk_sheet_2026_12_24 import frame
    flat = frame(np.full(300, 101.0))
    stored.rows[0] = ("2026-12-23", {**stored.rows[0][1], "spot": 100.5}, True)
    monkeypatch.setattr("web.candle_chart.load_ohlcv", lambda t, tail=0: flat)
    real = C.view
    monkeypatch.setattr(C, "view", lambda s, day, closes=None: real(s, date(2026, 12, 24), closes))
    page = lambda: owner.get("/chart/TCS.NS/checks").text                           # noqa: E731
    html = page()
    table = [" ".join(re.sub("<[^>]+>", " ", row).split()) for row in html[html.index("data-checks-options>"):].split("</table>")[0].split("</tr>")][:4]
    assert table == ["data-checks-options> Most open calls above the price ₹110.00, ₹105.00, ₹115.00", "Most open puts below the price ₹90.00, ₹95.00",
                     "Max pain where option holders get least ₹100.00", "Move priced in by 28 Jan the price ended inside it in 69 of 100 cases up or down 9.3%"]
    below = C.view("TCS", None)["iv_rank"]["below"]
    text = " ".join(re.sub("<[^>]+>", " ", html).split())
    assert f"From NSE&#39;s file of 23 Dec, with the stock at ₹100.50. Implied volatility 30% a year, higher than on {int(below)} of 100 of its past 250 days." in text or \
        f"From NSE's file of 23 Dec, with the stock at ₹100.50. Implied volatility 30% a year, higher than on {int(below)} of 100 of its past 250 days." in text
    assert ("neither held nor pulled the price in 5,930 cases on 29 expiry days of 2024 to 2026, read about a month before the expiry. It ended above the call strike with the most "
            "open contracts in 27 of 100 cases (by chance 27) and below the put strike with the most in 30 (by chance 31). It ended nearer to max pain in 49 of 100, by chance 50. With volatility in the highest fifth of its year, options priced in 36% a year and 33% followed.") in text
    with monkeypatch.context() as m:
        m.setattr(C, "view", lambda s, day, closes=None: real(s, date(2027, 1, 13), closes))
        m.setattr(db, "option_rows", lambda s, n: [("2027-01-12", stored.rows[0][1], True)])
        text = " ".join(re.sub("<[^>]+>", " ", page()).split())
        assert ("5,957 cases on 29 expiry days of 2024 to 2026, read about a week before the expiry. It ended above the call strike with the most open contracts in 14 of 100 cases "
                "(by chance 13) and below the put strike with the most in 23 (by chance 22). It ended nearer to max pain in 44 of 100") in text
    stored.rows[0] = ("2026-12-23", {**stored.rows[0][1], "iv": None}, True)
    html = page()
    assert "up or down" not in html and "of 100 cases</span>" not in html and "Implied volatility" not in html
    for iv, words in ((.01, "lower than on almost every one of its past 250 days"), (5.0, "higher than on almost every one of its past 250 days")):
        stored.rows[0] = ("2026-12-23", {**stored.rows[0][1], "iv": iv}, True)
        assert words in " ".join(page().split())
    flat["Close"] = 60.0
    assert "far from that now" in page()
    stored.rows = []
    html = page()
    assert "data-checks-no-options" in html and "evening file is not stored yet." in html and "data-checks-options-test" not in html
    monkeypatch.setattr(C, "view", lambda *a: 1 / 0)
    html = page()
    assert "Could not be worked out just now: " in html and "options" in html and "Price levels" in html


# ---------------------------------------------------------------- the study --
def test_the_study_knows_a_wall_that_holds_and_one_that_does_not(tmp_path):
    spec = importlib.util.spec_from_file_location("option_levels_run", C.RESULT.parent / "run.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    def cases(holds, side=1, n=6000):
        rng = np.random.default_rng(1)
        wall = 100 * np.exp(side * rng.uniform(.03, .12, n))
        S1 = 100 * np.exp(rng.normal(0, .08, n))
        stops = (side * (S1 - wall) > 0) & (rng.random(n) < (.5 if holds else 0))  # half of what would pass the wall ends at it
        S1 = np.where(stops, wall, S1)
        o = pd.DataFrame(dict(e=[f"202{5 + k % 2}-{1 + k % 9:02d}-28" for k in range(n)], S0=100.0, S1=S1, iv=.08 / np.sqrt(35 / 365), t=35 / 365, call=wall, put=wall, pain=103.0))
        return o.assign(m=np.log(o.S1 / o.S0), half=np.where(o.e <= m.HALF, 1, 2))
    for side, name in ((1, "call"), (-1, "put")):
        for h in "12":
            free, held = m.walls(cases(False, side))[name + h], m.walls(cases(True, side))[name + h]
            assert abs(free["chance"] - free["beyond"]) < 1.5 and held["chance"] - held["beyond"] > 5 and free["n"] > 2500
    assert 60 < m.inside(cases(False)) < 76                                         # two in three, as for any bell curve
    near = m.pain(cases(False).assign(S1=lambda o: 100 + np.where(np.arange(len(o)) // 18 % 10 < 7, 1.0, -1.0)))
    assert near["1"]["nearer"] == pytest.approx(70, abs=1) and near["2"]["nearer"] == pytest.approx(70, abs=1)


def test_nothing_that_buys_or_sells_reads_it():
    names = ("option_card", "option_levels")
    assert not [f.name for f in (ROOT / "trading").rglob("*.py") if f.name not in ("option_levels.py", "nse_daily.py") and any(n in f.read_text() for n in names) and "tests" not in f.parts]
    assert not any(n in (ROOT / "web" / "scheduler.py").read_text() for n in names)
