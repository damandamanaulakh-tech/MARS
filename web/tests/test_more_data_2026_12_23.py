"""Rows D35, D38, D39: the trigger screens rank a stock in today's market, foreign
money by sector every two weeks, and the 5-minute bars of the Intraday list, kept."""
import re
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from trading import data as tdata, external_panels as XP, fpi_sector as fs
from trading.universes import NIFTY_200_SECTOR_MAP_EXTRAS as SECTORS
from web import auth, db, intraday_store as st, market_panels as mp, resource_feed, scheduler, state

ROOT = Path(__file__).resolve().parents[2]
TABLE = (ROOT / "trading/tests/fixtures/nsdl_fpi_sector_2026-12-15.html").read_text()
NAMES = ["TCS.NS", *(t for t in SECTORS if t != "TCS.NS")][:130]


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    from web.main import app
    c = TestClient(app)
    c.__enter__()
    assert c.post("/login", data={"email": "owner@sourceborn.in", "password": auth._SEEDED_PWD}).status_code == 200
    return c


# ------------------------------------------------------------ D35: today's market
class Prices:
    """The stored prices: every stock to 22 December, 420 days."""
    def __init__(self):
        self.fail_at, self.start, self.gone, self.sunday = 0, {}, {}, None
        self.asked, self.end, self.fail, self.days = [], {}, False, pd.bdate_range(end="2026-12-22", periods=420)

    def __call__(self, names, rows=0, strict=False):
        assert strict                                       # a refused read must be told apart from an empty store
        self.asked.append((len(names), rows))
        if self.fail or len(self.asked) == self.fail_at:
            raise RuntimeError("timeout")
        out = {}
        for t in names:
            if self.end.get(t) == "none":
                continue
            up = 1 + 0.0002 * (NAMES.index(t) if t in NAMES else 0)
            days = [(i, d) for i, d in enumerate(self.days) if d <= pd.Timestamp(self.end.get(t, "2026-12-22"))][-self.start.get(t, 420):]
            bars = [[str(d.date()), 100.0, 101.0, 99.0, 100 * up ** i, 1e5] for i, d in days if str(d.date()) != self.gone.get(t)]
            if t == self.sunday:
                bars = sorted([*bars, ["2026-12-20", 100.0, 101.0, 99.0, 100.0, 1e5]])
            out[t] = {"ticker": t, "candles": bars}
        return out


@pytest.fixture
def prices(monkeypatch):
    p = Prices()
    monkeypatch.setattr(tdata, "_HISTORY_STORE", p); XP._live.clear()
    yield p
    XP._live.clear()


def test_a_stock_is_ranked_in_the_stored_market_of_today(prices):
    frames, info = XP.live_prices([*NAMES, NAMES[0], None])
    assert info == {"day": "2026-12-22", "stocks": 130, "asked": 130, "why": ""} and prices.asked == [(100, 420), (30, 420)]
    got = XP.prepare([NAMES[-1], NAMES[0]], sources=("panel", "index"), prices=frames)
    best, worst = got.for_ticker(NAMES[-1]), got.for_ticker(NAMES[0])
    assert got.asof["panel"] == best.asof == "2026-12-22" and best.rs_rank_now == 100.0 and worst.rs_rank_now < 5
    XP.live_prices(NAMES)
    assert len(prices.asked) == 2                                                             # kept for half an hour
    study = XP.prepare(["TCS.NS"], sources=("panel",))
    assert study.asof["panel"] == "2026-07-17"                                                # research reads its own file, as before


def test_a_few_stocks_a_day_ahead_do_not_make_the_day(prices):
    for t in NAMES[:70]:
        prices.end[t] = "2026-12-21"
    frames, info = XP.live_prices(NAMES)
    assert info["day"] == "2026-12-21" and all(str(f.index[-1].date()) == "2026-12-21" for f in frames.values())


def _sector_readings(frames):
    ps = XP.PanelSet(["TCS.NS"], sources=("panel",), prices=frames)
    return {s: (round(float(c.iloc[-1] / c.iloc[-6]), 9), round(float(c.iloc[-1] / c.iloc[-61]), 9)) for s, c in ps.sector_close.items()}


def test_a_stock_without_the_newest_day_moves_no_sector(prices):
    """A sector's index is its members' mean level: one member missing on the last day
    read as a 7% move of its sector, and trigger verdicts of ten other stocks turned."""
    whole = _sector_readings({t: f for t, f in XP.live_prices(NAMES)[0].items() if t not in NAMES[60:70]})
    XP._live.clear()
    prices.end.update({t: "2026-12-21" for t in NAMES[60:69]}); prices.end[NAMES[69]] = "none"
    frames, info = XP.live_prices(NAMES)
    assert info["day"] == "2026-12-22" and info["stocks"] == 120 and not set(NAMES[60:70]) & set(frames)
    assert _sector_readings(frames) == whole


def test_a_missed_day_in_between_and_a_new_listing_move_no_sector(prices):
    late = NAMES[5]
    whole = _sector_readings(XP.live_prices(NAMES)[0])
    XP._live.clear(); prices.gone[late] = "2026-12-15"
    frames, info = XP.live_prices(NAMES)
    f = frames[late]
    assert info["stocks"] == 130 and f.loc["2026-12-15", "close"] == f.loc["2026-12-14", "close"] and f.loc["2026-12-15", "volume"] == 0
    for sector, moves in _sector_readings(frames).items():
        assert moves == pytest.approx(whole[sector], abs=2e-4), sector                        # one member's one day, not a jump of the level
    XP._live.clear(); prices.gone.clear(); prices.start.update({late: 89, NAMES[6]: 90})
    frames, _ = XP.live_prices(NAMES)
    assert late not in frames and len(frames[NAMES[6]]) == 90


def test_one_stray_day_is_no_session(prices):
    """A Sunday bar in one stock's stored prices emptied the turnover rank of all others for 20 sessions."""
    prices.sunday = NAMES[7]
    frames, _ = XP.live_prices(NAMES)
    assert all(pd.Timestamp("2026-12-20") not in f.index for f in frames.values())
    got = XP.prepare([NAMES[-1]], sources=("panel",), prices=frames).for_ticker(NAMES[-1])
    assert got.turnover_rank_now is not None and got.turnover_rank_prev is not None


def test_a_page_reads_its_own_stock_and_not_the_market_again(prices):
    XP.live_prices(NAMES); prices.asked.clear()
    frames, info = XP.live_prices(NAMES, ["NEW.NS", NAMES[0]])
    assert prices.asked == [(1, 420)] and "NEW.NS" in frames and info["stocks"] == 130 and "NEW.NS" not in XP.live_prices(NAMES)[0]
    prices.asked.clear(); XP.live_prices(NAMES, [NAMES[3]]); assert prices.asked == []


def test_two_requests_at_once_read_the_market_once(prices):
    import threading
    gate, real = threading.Event(), prices.__call__
    class Slow:
        def __call__(self, *a, **k):
            gate.wait(5); return real(*a, **k)
    tdata._HISTORY_STORE = Slow()
    ts = [threading.Thread(target=XP.live_prices, args=(NAMES,)) for _ in range(3)]
    [t.start() for t in ts]; gate.set(); [t.join(20) for t in ts]
    assert prices.asked == [(100, 420), (30, 420)]


def test_the_kept_market_is_handed_back_when_its_time_is_over(prices, monkeypatch):
    from web import memory_relief
    XP.live_prices(NAMES); memory_relief.release("x"); assert XP._live
    monkeypatch.setitem(XP._live, "until", 0.0); memory_relief.release("x"); assert not XP._live


def test_half_a_market_is_never_kept(prices):
    """The second of two reads is refused: no reading, the reason, and nothing kept."""
    prices.fail_at = 2
    assert XP.live_prices(NAMES) == ({}, {"day": "", "stocks": 0, "asked": 130, "why": "the price store could not be read"}) and not XP._live
    prices.asked.clear(); prices.fail_at = 1; XP.live_prices(NAMES)
    assert len(prices.asked) == 1                                                             # stops at the first refusal
    prices.fail_at = 0; prices.asked.clear()
    assert XP.live_prices(NAMES)[1]["stocks"] == 130
    more = [*NAMES, *(f"X{i}.NS" for i in range(140))]
    prices.end.update({f"X{i}.NS": "none" for i in range(140)}); XP._live.clear()
    frames, info = XP.live_prices(more)
    assert frames == {} and info["why"] == "only 130 of the 270 stocks have enough stored days to 2026-12-22"


def test_the_real_reader_tells_a_refusal(monkeypatch):
    class Dead:
        def find(self, *a, **k): raise TimeoutError("x")
    monkeypatch.setattr(db, "_CONNECTED", True); monkeypatch.setattr(db, "_DB", SimpleNamespace(ohlcv=Dead()))
    assert db.history_docs(["A.NS"]) == {}
    with pytest.raises(TimeoutError):
        db.history_docs(["A.NS"], 5, strict=True)
    monkeypatch.setattr(db, "_CONNECTED", False)
    with pytest.raises(RuntimeError):
        db.history_docs(["A.NS"], 5, strict=True)


@pytest.mark.parametrize("how,why", [("fail", "the price store could not be read"), ("few", "the price store holds 99 of the 130 stocks asked for"),
                                     ("none", "the price store holds 0 of the 130 stocks asked for")])
def test_without_the_store_there_is_no_reading_and_no_july(prices, monkeypatch, how, why):
    if how == "fail":
        prices.fail = True
    elif how == "few":
        prices.end.update({t: "none" for t in NAMES[99:]})
    else:
        monkeypatch.setattr(tdata, "_HISTORY_STORE", None)
    frames, info = XP.live_prices(NAMES)
    assert frames == {} and info["why"] == why and info["day"] == ""
    sx = XP.prepare(["TCS.NS"], sources=("panel", "index"), prices=frames).for_ticker("TCS.NS")
    assert sx.rs_rank_now is None and sx.sector is None or not sx.sector
    if how != "none":
        prices.fail, prices.end = False, {}
        assert XP.live_prices(NAMES)[1]["stocks"] == 130                                      # a failure is not kept


def test_the_daily_pass_and_the_page_say_which_day(prices, client, monkeypatch):
    p, cfg = state.portfolio(), state.cfg()
    monkeypatch.setattr(cfg, "custom_universe", tuple(NAMES)); monkeypatch.setattr(p, "trigger_watch", {})
    monkeypatch.setattr(scheduler, "run_news_feed", lambda *a, **k: None); monkeypatch.setattr(p, "save", lambda *a, **k: None)
    seen = {}
    real = XP.prepare
    monkeypatch.setattr(XP, "prepare", lambda t, **k: seen.update(prices=k.get("prices")) or real(t, **{**k, "sources": ("panel", "index")}))
    monkeypatch.setattr(p, "last_scan_picks", [{"ticker": "TCS.NS", "score": 70.0, "close": 100.0}])
    scheduler.run_trigger_layer("test")
    assert len(seen["prices"]) == 130 and p.trigger_watch["prices"]["day"] == "2026-12-22"
    said = "compare 130 stocks of the scan list, closing prices to 2026-12-22"
    page = lambda url: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", client.get(url).text))     # noqa: E731
    assert said in page("/triggers") and said in page("/triggers/TCS.NS") and "ends before today" not in page("/triggers")
    seen.clear(); client.get("/triggers/TCS.NS")
    assert len(seen["prices"]) == 130
    XP._live.clear(); prices.fail = True
    assert "DATA_NEEDED, the price store could not be read" in page("/triggers/TCS.NS")
    assert client.get("/triggers/NOSUCH.NS").status_code == 200                                # no history: the page still opens


# ------------------------------------------------------------ D38: foreign money by sector
def test_nsdls_table_is_read_to_the_crore():
    got = fs.parse(TABLE)
    assert (got["day"], got["start"], got["total"], len(got["sectors"])) == ("2026-12-15", "2026-12-01", 22001.0, 23)
    assert got["sectors"]["Power"] == [-18414.0, 215616.0] and got["before"]["Power"] == 1210.0 and got["sectors"]["Financial Services"][0] == 24332.0
    assert fs.for_strip(got)["IT"] == 6500.0 and "Bank" not in fs.for_strip(got) and set(fs.STRIP.values()) <= set(got["sectors"])
    from trading.data_refresh import SECTOR_INDEX_KEYS
    assert set(fs.STRIP) <= set(SECTOR_INDEX_KEYS)


@pytest.mark.parametrize("old,new", [(">AUC as on December 15, 2026<", ">Net Investment December 16-31, 2026<"), ("Net Investment December 01-15, 2026", "AUC as on December 15, 2026"), ("Net Investment December 01-15, 2026", "Net Investment December 01-14, 2026"),
                                     ("AUC as on December 15, 2026", "AUC as on December 31, 2026"), ("AUC as on November 30, 2026", "AUC as on October 31, 2026"),
                                     ("November 16-30, 2026", "October 16-31, 2026"), (">-18,414<", ">-8,414<"), (">Sr. No.<", ">No.<"), ("Grand Total", "Total"), (">2,15,616<", ">-<")])
def test_a_changed_table_is_no_reading(old, new):
    assert old in TABLE and fs.parse(TABLE.replace(old, new)) is None


def test_a_wrongly_typed_year_is_no_reading():
    """Stored, a table "to 15 December 2027" would have stopped the feed for a year."""
    slip = TABLE.replace("Net Investment December 01-15, 2026", "Net Investment December 01-15, 2027")
    assert fs.parse(slip, date(2026, 12, 18)) is None
    assert fs.parse(slip.replace("AUC as on December 15, 2026", "AUC as on December 15, 2027"), date(2028, 1, 1)) is None     # not the fortnight after
    odd = TABLE.replace("December 01-15, 2026", "December 01-14, 2026").replace("AUC as on December 15, 2026", "AUC as on December 14, 2026")
    assert fs.parse(odd, date(2026, 12, 20)) is None                                         # no fortnight ends on the 14th
    assert fs.parse(TABLE, date(2026, 12, 14)) is None and fs.parse(TABLE, date(2026, 12, 15))["day"] == "2026-12-15"


def test_the_newest_fortnight_over():
    got = [fs.last_end(date(2026, *d)).isoformat() for d in ((12, 15), (12, 16), (12, 31), (12, 1), (3, 10))]
    assert got == ["2026-11-30", "2026-12-15", "2026-12-15", "2026-11-30", "2026-02-28"]


def test_the_file_is_the_first_on_nsdls_own_list():
    asked = []
    def get(url):
        asked.append(url)
        return SimpleNamespace(raise_for_status=lambda: None, text='href="x/FIIInvestSector_Dec152026.html" "FIIInvestSector_Nov302026.html"' if "Selection" in url else TABLE)
    assert fs.fetch(get)["day"] == "2026-12-15" and asked[1].endswith("/FIIInvestSector_Dec152026.html")
    with pytest.raises(ValueError):
        fs.fetch(lambda url: SimpleNamespace(raise_for_status=lambda: None, text="maintenance"))


@pytest.fixture
def sectors(monkeypatch):
    kept, said = {}, []
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_nse_days", lambda feed, limit, strict=False: sorted(kept.values(), key=lambda d: d["day"], reverse=True)[:limit] if feed == fs.FEED else [])
    monkeypatch.setattr(db, "save_nse_day", lambda feed, doc: not kept.get("refuse") and bool(kept.update({doc["day"]: doc}) or True) if "refuse" not in said else False)
    monkeypatch.setattr(resource_feed, "record_attempt", lambda *a: said.append(a))
    return SimpleNamespace(kept=kept, said=said)


def test_it_is_asked_for_only_until_it_is_there(sectors):
    calls = []
    def fetch():
        calls.append(1)
        return fs.parse(TABLE)
    assert scheduler._fpi_sector_refresh(date(2026, 12, 23), fetch) == {"day": "2026-12-15", "saved": True, "why": ""}
    assert scheduler._fpi_sector_refresh(date(2026, 12, 24), fetch) == {"have": "2026-12-15"} and len(calls) == 1
    assert scheduler._fpi_sector_refresh(date(2027, 1, 4), fetch) == {"day": "2026-12-15", "saved": False, "why": ""}      # the next one is not out yet
    assert sectors.said == [(fs.FEED, "OK", "")] * 2
    assert "TimeoutError" in scheduler._fpi_sector_refresh(date(2027, 1, 4), lambda: (_ for _ in ()).throw(TimeoutError("x")))["why"]
    assert sectors.said[-1][1] == "FAILED"
    sectors.kept.clear(); sectors.said.append("refuse")
    assert scheduler._fpi_sector_refresh(date(2026, 12, 23), fetch)["why"] == "the database did not confirm it"


def test_scan_shows_it_beside_each_sector(sectors, client, monkeypatch):
    rows = [{"date": d, "sector": s, "close": c} for s in ("IT", "Bank", "Metal") for d, c in (("2026-12-21", 100.0), ("2026-12-22", 101.0))]
    monkeypatch.setattr(db, "load_sector_rows", lambda *a, **k: rows)
    html = client.get("/scan").text
    assert "sector_strip_marker" in html and "data-fpi" not in html                            # nothing stored: nothing shown
    sectors.kept["x"] = fs.parse(TABLE)
    html = client.get("/scan").text
    tiles = [re.sub(r"\s+", " ", x) for x in re.findall(r"data-fpi-tile>([^<]+)<", html)]
    assert sorted(tiles) == ["Foreign bought ₹6,500 Cr", "Foreign sold ₹1,241 Cr"]               # Bank has no line of its own
    flat = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    assert "Foreign money by sector, 1 to 15 Dec 2026: bought ₹22,001 Cr of shares in all" in flat and "Power -18,414 +1,210 215,616" in flat
    assert [r["sector"] for r in mp.fpi_sector_panel()["rows"]][::22] == ["Financial Services", "Power"]


# ------------------------------------------------------------ D39: the 5-minute bars
DAY = date(2026, 12, 22)


def _bars(day=DAY, n=77, price=100.0):
    idx = pd.date_range(f"{day} 09:15", periods=n, freq="5min", tz="Asia/Kolkata")
    f = pd.DataFrame({"Open": price, "High": price + 1, "Low": price - 1, "Close": price, "Volume": 500}, index=[t.isoformat() for t in idx][::-1])
    return f


def test_only_the_days_own_whole_bars_are_kept():
    got, refused = st.clean(_bars(), DAY)
    assert len(got) == 75 and refused == 0 and got[0] == [0, 100.0, 101.0, 99.0, 100.0, 500] and got[-1][0] == 370
    f = _bars(n=6)
    f.iloc[0, 3] = np.nan; f.iloc[1, 1] = 50.0; f.iloc[2, 4] = -1
    f.index = [*f.index[:3], f.index[4], f.index[4], f.index[5].replace("09:15:00", "09:16:00")]
    got, refused = st.clean(f, DAY)
    assert [b[0] for b in got] == [5] and refused == 5                                          # blank, impossible, negative, twice, off the grid
    assert st.clean(_bars(date(2026, 12, 23), 3), DAY) == ([], 3)                               # another day's
    naive = _bars(n=2); naive.index = ["2026-12-22T09:15:00", "2026-12-22T09:20:00"]
    assert st.clean(naive, DAY) == ([], 2)


@pytest.fixture
def store(monkeypatch):
    s = SimpleNamespace(heads={}, bars={}, refuse=False, said=[], calls=[], bad=set(), lists=[])
    def save(head, docs):
        if s.refuse:
            return -1
        s.bars.update({d["_id"]: d for d in docs}); s.heads[head["day"]] = head
        return len(docs)
    monkeypatch.setattr(db, "is_connected", lambda: True); monkeypatch.setattr(db, "save_intraday_day", save)
    monkeypatch.setattr(db, "load_intraday_days", lambda limit, strict=False: sorted(s.heads.values(), key=lambda h: h["day"], reverse=True)[:limit])
    monkeypatch.setattr(db, "count_intraday_days", lambda: len(s.heads))
    monkeypatch.setattr(resource_feed, "record_attempt", lambda *a: s.said.append(a))
    monkeypatch.setattr("trading.brokers.upstox_instruments.to_instrument_keys", lambda names: {t: t for t in names if t != "NOKEY.NS"})
    monkeypatch.setattr(st, "day_list", lambda day: s.lists.append(day) or ["A.NS", "B.NS"])
    def frame(key, interval_minutes, timeout, from_date=None, to_date=None):
        s.calls.append((key, from_date, to_date))
        if key in s.bad:
            raise TimeoutError("x")
        return _bars(date.fromisoformat(from_date) if from_date else s.today)
    s.client, s.today = SimpleNamespace(get_intraday_frame=frame), date(2026, 12, 23)
    return s


AFTER = datetime(2026, 12, 23, 15, 50)


def test_a_week_is_made_up_and_a_day_is_kept_once(store):
    got = st.run("15:50", AFTER, store.client)
    assert list(store.heads) == ["2026-12-23", "2026-12-22", "2026-12-21", "2026-12-18", "2026-12-17"] and got["why"] == ""
    assert store.calls[0] == ("A.NS", None, None) and store.calls[2] == ("A.NS", "2026-12-22", "2026-12-22")      # today, then a past day
    assert store.heads["2026-12-23"]["names"] == ["A.NS", "B.NS"] and store.heads["2026-12-23"]["bars"] == 150 and len(store.bars) == 10
    assert store.bars["2026-12-22|B.NS"]["bars"][0] == [0, 100.0, 101.0, 99.0, 100.0, 500]
    n = len(store.calls)
    assert st.run("18:20", AFTER, store.client) == {"days": [], "why": ""} and len(store.calls) == n
    assert store.said == [(st.FEED, "OK", "")] * 2


def test_an_unfinished_session_waits(store):
    st.run("x", datetime(2026, 12, 23, 15, 39), store.client)
    assert "2026-12-23" not in store.heads and "2026-12-22" in store.heads


def test_only_what_failed_is_asked_again(store):
    store.bad = {"B.NS"}
    got = st.run("15:50", AFTER, store.client)
    assert "2026-12-23: no bars for 1 of 2 stocks" in got["why"] and store.said[-1][1] == "FAILED" and store.heads["2026-12-23"]["failed"] == ["B.NS"]
    assert store.heads["2026-12-23"]["counts"] == {"A.NS": 75}
    store.bad, store.calls[:] = set(), []
    listed = len(store.lists)
    st.run("18:20", AFTER, store.client)
    assert {c[0] for c in store.calls} == {"B.NS"} and len(store.calls) == 5 and len(store.lists) == listed      # the list of the day stands
    h = store.heads["2026-12-23"]
    assert h["failed"] == [] and h["bars"] == 150 and h["names"] == ["A.NS", "B.NS"]


def test_an_empty_or_half_answer_is_asked_again(store):
    """Upstox answers 200 with no bars, or half a day, minutes after the close."""
    real, half = lambda key, **k: _bars(date.fromisoformat(k["from_date"]) if k.get("from_date") else store.today, 75), {"A.NS": 0, "B.NS": 40}
    store.client.get_intraday_frame = lambda key, **k: store.calls.append((key, k.get("from_date"))) or real(key, **k).iloc[:half[key]]
    got = st.run("15:50", AFTER, store.client)
    h = store.heads["2026-12-23"]
    assert h["failed"] == ["A.NS"] and h["short"] == ["B.NS"] and h["bars"] == 40 and "no bars for 1 of 2" in got["why"]
    half["B.NS"] = 10; st.run("18:20", AFTER, store.client)
    assert len(store.bars["2026-12-23|B.NS"]["bars"]) == 40                                 # a poorer answer changes nothing
    half.update({"A.NS": 75, "B.NS": 75}); store.calls.clear(); st.run("next", AFTER, store.client)
    assert {c[0] for c in store.calls} == {"A.NS"} and store.heads["2026-12-23"]["counts"] == {"A.NS": 75, "B.NS": 40}      # short twice: it is short
    store.calls.clear(); st.run("again", AFTER, store.client); assert store.calls == []


def test_a_stock_that_first_answers_late_and_half_is_asked_for_its_gap(store):
    """Nothing at 15:50, half the day at 18:20: the counter is each stock's own."""
    n = {"A.NS": 0, "B.NS": 75}
    store.client.get_intraday_frame = lambda key, **k: store.calls.append((key, k.get("from_date"))) or _bars(store.today if not k.get("from_date") else date.fromisoformat(k["from_date"]), 75).iloc[:n[key]]
    st.run("15:50", AFTER, store.client); n["A.NS"] = 40; st.run("18:20", AFTER, store.client)
    assert store.heads["2026-12-23"]["counts"] == {"A.NS": 40, "B.NS": 75}
    n["A.NS"] = 75; store.calls.clear(); st.run("next day", AFTER, store.client)
    assert {c[0] for c in store.calls} == {"A.NS"} and store.heads["2026-12-23"]["counts"] == {"A.NS": 75, "B.NS": 75}


def test_a_whole_day_after_a_half_one_replaces_it(store):
    real, half = lambda key, **k: _bars(date.fromisoformat(k["from_date"]) if k.get("from_date") else store.today, 75), [40]
    store.client.get_intraday_frame = lambda key, **k: real(key, **k).iloc[:half[0]]
    st.run("15:50", AFTER, store.client); half[0] = 75; st.run("18:20", AFTER, store.client)
    h = store.heads["2026-12-23"]
    assert h["short"] == h["failed"] == [] and h["bars"] == 150 and len(store.bars["2026-12-23|A.NS"]["bars"]) == 75


def test_a_refused_save_is_said_and_not_counted(store):
    store.refuse = True
    got = st.run("15:50", AFTER, store.client)
    assert "2026-12-23: the database did not confirm it" in got["why"] and store.heads == {} and store.said[-1][1] == "FAILED"


def test_out_of_time_leaves_the_rest_for_the_next_run(store, monkeypatch):
    monkeypatch.setattr(st, "BUDGET_S", -1)
    got = st.run("15:50", AFTER, store.client)
    assert store.calls == [] and store.bars == {} and "no bars for 2 of 2 stocks" in got["why"]
    monkeypatch.setattr(st, "BUDGET_S", 60); monkeypatch.setattr(st, "day_list", lambda day: 1 / 0)
    st.run("18:20", AFTER, store.client)                                                     # the list was kept without a single bar
    assert store.heads["2026-12-23"]["names"] == ["A.NS", "B.NS"] and store.heads["2026-12-23"]["bars"] == 150


def test_a_stock_without_a_key_or_a_dead_list_is_no_crash(store, monkeypatch):
    monkeypatch.setattr(st, "day_list", lambda day: ["A.NS", "NOKEY.NS"])
    st.run("x", AFTER, store.client)
    assert store.heads["2026-12-23"]["failed"] == ["NOKEY.NS"] and store.heads["2026-12-23"]["bars"] == 75
    store.heads.clear()
    monkeypatch.setattr(st, "day_list", lambda day: 1 / 0)
    assert "ZeroDivisionError" in st.run("x", AFTER, store.client)["why"]


def test_the_list_is_the_scans_own_as_of_the_day_before(monkeypatch):
    eng = state.engine()
    monkeypatch.setattr(eng, "scan_universe", lambda *a, **k: (["BIG.NS", "SMALL.NS", "LATE.NS"], "6mo"))
    monkeypatch.setattr(eng.cfg, "intraday_universe_size", 2)
    days = [str(d.date()) for d in pd.bdate_range("2026-11-20", "2026-12-23")]
    vol = lambda t, d: {"BIG.NS": 9e5, "SMALL.NS": 5e4}.get(t, 1e3)      # noqa: E731
    asked = {}
    real = eng._intraday_universe
    monkeypatch.setattr(eng, "_intraday_universe", lambda pool, frames: asked.update(last=max(f.index[-1] for f in frames.values())) or real(pool, frames))
    monkeypatch.setattr(db, "history_docs", lambda names, rows=0, strict=False: {t: {"candles": [[d, 100.0, 101.0, 99.0, 100.0, vol(t, d)] for d in days]} for t in names})
    assert st.day_list(DAY) == ["BIG.NS", "SMALL.NS"] and str(asked["last"].date()) == "2026-12-21"      # nothing of the day itself
    monkeypatch.setattr(db, "history_docs", lambda names, rows=0, strict=False: {})
    with pytest.raises(RuntimeError):
        st.day_list(DAY)
    monkeypatch.setattr(db, "history_docs", lambda names, rows=0, strict=False: 1 / 0 if strict else {})
    with pytest.raises(ZeroDivisionError):                                                   # one refused read: no list, not a wrong one
        st.day_list(DAY)


def test_the_database_confirms_every_stock_or_the_day_is_not_there(monkeypatch):
    class Bars:
        def __init__(self):
            self.docs, self.lose = {}, 0
        def bulk_write(self, ops, ordered):
            assert ops, "pymongo refuses an empty batch"
            for op in ops[self.lose:]:
                self.docs[op._filter["_id"]] = op._doc
            return SimpleNamespace(acknowledged=True, matched_count=0, upserted_count=len(ops) - self.lose)
        def replace_one(self, q, doc, upsert):
            self.docs[q["_id"]] = doc
            return SimpleNamespace(acknowledged=True)
    b = Bars()
    monkeypatch.setattr(db, "_CONNECTED", True); monkeypatch.setattr(db, "_DB", SimpleNamespace(intraday_bars=b))
    docs = [{"_id": f"2026-12-22|{t}", "bars": []} for t in "AB"]
    assert db.save_intraday_day({"day": "2026-12-22"}, docs) == 2 and "head|2026-12-22" in b.docs
    assert db.save_intraday_day({"day": "2026-12-21"}, []) == 0 and "head|2026-12-21" in b.docs
    b.docs.clear(); b.lose = 1
    assert db.save_intraday_day({"day": "2026-12-22"}, docs) == -1 and "head|2026-12-22" not in b.docs
    monkeypatch.setattr(db, "_CONNECTED", False)
    assert db.save_intraday_day({"day": "2026-12-22"}, docs) == -1 and db.count_intraday_days() == 0


# ------------------------------------------------------------ both on the data-sources page
def test_the_sources_page_lists_both(store, sectors, client):
    # `sectors` replaced record_attempt last: both fixtures share the fake database
    now = datetime(2026, 12, 23, 16, 30)
    assert st.source_row(now)["status"] == "DATA_NEEDED" and resource_feed._fpi_sector_row(now)["status"] == "DATA_NEEDED"
    st.run("15:50", AFTER, store.client); sectors.kept["x"] = fs.parse(TABLE)
    a, b = st.source_row(now), resource_feed._fpi_sector_row(now)
    assert a["status"] == "STORED" and a["reason"] == "150 bars of 2 of 2 stocks on the last day. 5 session(s) kept."
    assert b["status"] == "STORED" and b["reason"] == "2026-12-01 to 2026-12-15: +22,001 crore of shares over 23 sectors."
    assert st.source_row(datetime(2026, 12, 24, 15, 0))["status"] == "STORED" and st.source_row(datetime(2026, 12, 24, 16, 1))["status"] == "STALE"
    assert resource_feed._fpi_sector_row(datetime(2027, 1, 12))["status"] == "STORED" and resource_feed._fpi_sector_row(datetime(2027, 1, 13))["status"] == "STALE"
    page = client.get("/resources").text
    assert "5-minute bars of the Intraday list" in page and "Foreign money by sector, every two weeks" in page
    assert resource_feed.USED_BY[st.FEED] and resource_feed.USED_BY[fs.FEED]


def test_nothing_that_trades_reads_them():
    for name in ("engine", "risk", "orders", "danger", "scoring", "exits", "targets"):
        text = (ROOT / f"trading/{name}.py").read_text()
        assert "fpi_sector" not in text and "live_prices" not in text and "intraday_store" not in text and "intraday_bars_" not in text
    assert "intraday_bars" not in re.sub(r"def (save|load|count)_intraday_day.*?(?=\ndef )", "", (ROOT / "web/db.py").read_text(), flags=re.S)
