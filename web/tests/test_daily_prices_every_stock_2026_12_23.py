"""Row D27 (23 Dec 2026): a daily bar for every listed stock from NSE's evening
file, never mixed across a split - and a morning top-up that calls a stock
refreshed only when the database confirmed it."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from trading import corporate_actions as tca
from trading import data_refresh as dr
from trading.history_store import SHORT_DOC_BARS, top_up_history
from web import db, nse_bars, resource_feed, scheduler, state
from web.tests.test_corporate_actions_jobs_review_2026_10_21 import _pos

DAYS = ["2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"]       # five sessions to Tue 22 Dec
TUE = date(2026, 12, 22)


class Ohlcv:
    """The operations the evening step asks of the store, on plain dicts."""
    def __init__(self, docs): self.docs, self.fail, self.calls = docs, set(), 0

    def find(self, q, proj):
        assert proj["upstox_end"] == 1 and proj["candles"] == {"$slice": -1}
        return [{**d, "candles": d["candles"][-1:]} for d in self.docs.values()]

    def find_one(self, q, proj=None): return self.docs.get(q["_id"])

    def bulk_write(self, ops, ordered):
        assert ordered is False
        self.calls += 1; mod = ups = 0
        for op in ops:
            q, u = op._filter, op._doc; d = self.docs.get(q["_id"])
            if q["_id"] in self.fail:
                continue
            if "$setOnInsert" in u:
                if d is None:
                    self.docs[q["_id"]] = {"_id": q["_id"], **u["$setOnInsert"]}; ups += 1
                continue
            if d is None or d["end"] != q["end"]:
                continue
            d["candles"].append(u["$push"]["candles"]); d["n"] += u["$inc"]["n"]; d.update(u["$set"]); mod += 1
        return SimpleNamespace(modified_count=mod, upserted_count=ups)


def _doc(t, end, close, **kw):
    return {"_id": t, "ticker": t, "candles": [["2026-12-01", 1, 1, 1, 1, 1], [end, close, close, close, close, 5]],
            "n": 2, "start": "2026-12-01", "end": end, **kw}


@pytest.fixture
def world(monkeypatch):
    """Three listed stocks nobody scans, NSE's files for the last sessions."""
    docs = {t: _doc(t, "2026-12-21", c) for t, c in (("AAA.NS", 100.0), ("BBB.NS", 50.0), ("CCC.NS", 10.0))}
    box = SimpleNamespace(col=Ohlcv(docs), docs=docs, files={"2026-12-22": {
        "AAA": [101, 103, 99, 102, 1000, 100.0], "BBB": [50, 51, 49, 50.5, 10, 50.0], "CCC": [10, 11, 9, 10.5, 7, 10.0]}},
        settings={}, asked=[])
    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "_DB", SimpleNamespace(ohlcv=box.col))
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_settings", lambda doc_id="default": dict(box.settings))
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": dict(box.settings))
    monkeypatch.setattr(db, "save_settings", lambda d, doc_id="default": box.settings.update(d) or True)
    monkeypatch.setattr("trading.universes.load_full_universe", lambda *a, **k: ["AAA.NS", "BBB.NS", "CCC.NS", "SCAN.NS"])
    monkeypatch.setattr(tca, "_WINDOW", {})
    p = state.portfolio()
    monkeypatch.setattr(p, "save", lambda *a, **k: None)
    monkeypatch.setattr(p, "positions", {})
    monkeypatch.setattr(state.cfg(), "custom_universe", ("SCAN.NS",))
    monkeypatch.setattr(p, "decision_journal", [])          # nothing leaks into a later test's journal
    box.p, box.n0 = p, 0

    def fetch(day):
        box.asked.append(day.isoformat())
        rows = box.files.get(day.isoformat())
        return rows and {"date": day.isoformat(), "rows": rows}
    box.run = lambda today=TUE: nse_bars.run("19:40", today=today, fetch=fetch)
    return box


def _split(sym, ex):
    tca._WINDOW = {"day": tca._ist_date(datetime.now(timezone.utc)).isoformat(), "at": "", "from": "", "to": "", "rows": [],
                   "by_symbol": {sym: [{"symbol": sym, "exDate": ex, "subject": "Bonus 1:10"}]}}


# ---- the file

HEAD = ("SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, "
        "TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n")


def _line(sym="M&M", series="EQ", day="22-Dec-2026", prev="99", o="100", h="104", l="98", c="103"):
    return f"{sym}, {series}, {day}, {prev}, {o}, {h}, {l}, {c}, {c}, 101, 5000, 1, 2, 3, 4\n"


def test_the_price_file_is_read_by_column_name_and_only_for_its_own_day(monkeypatch):
    text = HEAD + _line() + _line(series="BE", c="1", h="2", l="1") + _line("GSEC", "GS") + _line("OLD", day="21-Dec-2026") + _line("ZERO", c="0", l="0")
    monkeypatch.setattr(dr, "_archive_get", lambda url, timeout=20: text)
    got = dr.fetch_price_day(TUE)
    assert got == {"date": "2026-12-22", "rows": {"M&M": [100, 104, 98, 103, 5000, 99]}}
    monkeypatch.setattr(dr, "_archive_get", lambda url, timeout=20: HEAD + _line(series="BE", c="1", h="2", l="1", o="1") + _line())
    assert dr.fetch_price_day(TUE)["rows"]["M&M"][3] == 103                     # the EQ row, whichever comes first
    for bad in (None, "<html>not published</html>", HEAD, HEAD.replace("PREV_CLOSE", "X") + _line()):
        monkeypatch.setattr(dr, "_archive_get", lambda url, timeout=20, b=bad: b)
        assert dr.fetch_price_day(TUE) is None


# ---- the evening step

def test_every_stock_gets_its_bar_and_the_store_remembers_who_gave_it(world):
    rep = world.run()
    assert rep["added"] == 3 and rep["day"] == "2026-12-22" and rep["behind"] == 0
    d = world.docs["AAA.NS"]
    assert d["candles"][-1] == ["2026-12-22", 101, 103, 99, 102, 1000] and d["n"] == 3 and d["end"] == "2026-12-22"
    assert d["upstox_end"] == "2026-12-21"
    assert world.asked == DAYS and world.p.decision_journal[world.n0:][-1]["action"] == "DATA_REFRESH_NSE_BARS"
    n = len(world.p.decision_journal)
    assert world.run()["added"] == 0 and d["n"] == 3 and len(world.p.decision_journal) == n      # a second run adds nothing


def test_a_missed_evening_is_made_up_day_by_day(world):
    world.docs["AAA.NS"].update(end="2026-12-18", candles=[["2026-12-18", 90, 90, 90, 90, 1]])
    world.files["2026-12-21"] = {"AAA": [95, 101, 95, 100, 9, 90.0]}
    world.run()
    d = world.docs["AAA.NS"]
    assert [c[0] for c in d["candles"]] == ["2026-12-18", "2026-12-21", "2026-12-22"] and d["upstox_end"] == "2026-12-18"


def test_a_gap_is_never_bridged(world):
    world.docs["AAA.NS"].update(end="2026-12-18", candles=[["2026-12-18", 90, 90, 90, 90, 1]])     # Monday's file is missing
    world.docs["BBB.NS"].update(end="2026-12-14", candles=[["2026-12-14", 50, 50, 50, 50, 1]])     # over a week behind
    rep = world.run()
    assert world.docs["AAA.NS"]["end"] == "2026-12-18" and rep["missing"] == DAYS[:4]
    assert world.docs["BBB.NS"]["end"] == "2026-12-14" and rep["behind"] == 2
    world.files["2026-12-21"] = {"AAA": [95, 101, 95, 100, 9, 91.0]}                               # its previous close is not the stored one
    assert "AAA" in world.run()["other"] and world.docs["AAA.NS"]["end"] == "2026-12-18"


def test_a_stock_more_than_a_week_behind_waits_for_the_pull(world):
    """Every file is there and the price did not move, but days before them are missing."""
    world.docs["BBB.NS"] = _doc("BBB.NS", "2026-12-14", 50.0)
    for day in DAYS:
        world.files[day] = {"BBB": [50, 51, 49, 50, 9, 50.0]}
    assert world.run()["added"] == 0 and world.docs["BBB.NS"]["end"] == "2026-12-14"


def test_a_missing_day_is_not_stepped_over_when_the_price_did_not_move(world):
    """Closed at 100 on Friday and again on Monday; Monday's file comes late."""
    world.docs["AAA.NS"].update(end="2026-12-18", candles=[["2026-12-18", 100, 100, 100, 100, 1]])
    assert world.run()["added"] == 2 and world.docs["AAA.NS"]["end"] == "2026-12-18"
    world.files["2026-12-21"] = {"AAA": [100, 104, 97, 100, 9, 100.0]}
    world.run()
    assert [c[0] for c in world.docs["AAA.NS"]["candles"]] == ["2026-12-18", "2026-12-21", "2026-12-22"]


def test_a_holiday_the_app_does_not_know_stops_nothing(world, monkeypatch):
    """Monday 21 Dec has no file because nothing traded: Tuesday's previous
    closes are Friday's closes for every stock."""
    monkeypatch.setattr(nse_bars, "SAME_CLOSES", (3, 0.90))
    for t, c in (("AAA.NS", 100.0), ("BBB.NS", 50.0), ("CCC.NS", 10.0)):
        world.docs[t] = _doc(t, "2026-12-18", c)
    rep = world.run()
    assert rep["added"] == 3 and rep["no_session"] == ["2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"] and rep["missing"] == []
    assert "was no session" in world.p.decision_journal[-1]["why"]


@pytest.mark.parametrize("need,moved", [((4, 0.90), False), ((3, 0.90), True)])
def test_too_few_or_moved_closes_do_not_prove_a_holiday(world, monkeypatch, need, moved):
    monkeypatch.setattr(nse_bars, "SAME_CLOSES", need)
    for t, c in (("AAA.NS", 100.0), ("BBB.NS", 49.0 if moved else 50.0), ("CCC.NS", 10.0)):
        world.docs[t] = _doc(t, "2026-12-18", c)
    world.docs["ZZZ.NS"] = _doc("ZZZ.NS", "2026-12-17", 7.0)                                       # stopped a day earlier: no witness
    world.files["2026-12-22"]["ZZZ"] = [7, 7, 7, 7, 1, 7.0]
    rep = world.run()
    assert rep["added"] == 0 and "2026-12-21" in rep["missing"] and nse_bars.SAME_CLOSES == need


def test_the_page_names_the_day_the_stocks_reach_not_the_file_read(world, monkeypatch):
    """Tuesday's file is missing, Wednesday's is there: every stock stays at Monday."""
    world.files = {"2026-12-23": {k: [*v[:5], v[3]] for k, v in world.files["2026-12-22"].items()}}
    rep = world.run(date(2026, 12, 23))
    assert (rep["added"], rep["read"], rep["day"], rep["behind"]) == (0, "2026-12-23", "2026-12-21", 3)
    row = _rows(world, monkeypatch, datetime(2026, 12, 23, 16, 0, tzinfo=timezone.utc))["nse_daily_bars"]
    assert row["status"] == "STALE" and row["as_of"] == "2026-12-21" and "3 stock(s) wait for the missing file" in row["reason"]


def test_a_partial_answer_later_the_same_evening_moves_nothing_back(world, monkeypatch):
    world.files["2026-12-21"] = {k: [*v[:5], 1.0] for k, v in world.files["2026-12-22"].items()}
    world.docs["CCC.NS"] = _doc("CCC.NS", "2026-06-01", 10.0)
    first = world.run()
    assert first["behind"] == 1
    del world.files["2026-12-22"]                                                                  # 21:10: the newest one is refused
    world.run()
    rep = world.settings[nse_bars.REPORT_KEY]
    assert (rep["day"], rep["read"], rep["behind"]) == ("2026-12-22", "2026-12-22", 1)
    assert _rows(world, monkeypatch)["nse_daily_bars"]["status"] == "STORED"


def test_only_listed_stocks_that_traded_count_as_waiting(world):
    world.docs["OLD.NS"] = _doc("OLD.NS", "2026-03-02", 9.0)                                       # delisted: no pull will ever fill it
    world.docs["BBB.NS"], world.docs["CCC.NS"] = _doc("BBB.NS", "2026-03-02", 9.0), _doc("CCC.NS", "2026-03-02", 9.0)
    del world.files["2026-12-22"]["CCC"]                                                          # did not trade that day
    world.docs["SCAN.NS"] = _doc("SCAN.NS", "2026-03-02", 9.0)                                     # the morning top-up's, not the weekly pull's
    world.files["2026-12-22"]["SCAN"] = world.files["2026-12-22"]["BBB"]
    assert world.run()["behind"] == 1


def test_an_evening_without_an_answer_keeps_what_was_stored(world, monkeypatch):
    world.run()
    ok = world.settings[nse_bars.REPORT_KEY]["last_ok"]
    world.files.clear()
    world.run(date(2026, 12, 23))
    row = _rows(world, monkeypatch, datetime(2026, 12, 23, 14, 30, tzinfo=timezone.utc))["nse_daily_bars"]
    assert row["status"] == "STORED" and row["as_of"] == "2026-12-22" and row["last_success"] == ok
    assert row["last_attempt"] != ok and "NSE gave no file for" in row["error"] and "2026-12-23" in row["error"]


def test_no_bar_across_a_split_or_a_move_only_a_split_makes(world):
    _split("AAA", "22-Dec-2026")                                   # 1:10 - the price alone would not show it
    world.files["2026-12-22"]["BBB"] = [25, 26, 24, 25, 9, 50.0]     # halved, nothing announced
    rep = world.run()
    assert rep["action"] == ["AAA"] and rep["other"] == ["BBB"] and rep["added"] == 1
    assert world.docs["AAA.NS"]["end"] == world.docs["BBB.NS"]["end"] == "2026-12-21"
    _split("AAA", "21-Dec-2026")                                   # already in the stored bars: not between the two
    assert world.run()["added"] == 1 and world.docs["AAA.NS"]["end"] == "2026-12-22"


def test_a_demerger_is_left_alone_too(world):
    _split("AAA", "22-Dec-2026")
    tca._WINDOW["by_symbol"]["AAA"][0]["subject"] = "Demerger"
    assert world.run()["action"] == ["AAA"]


def test_the_stocks_the_app_uses_are_not_touched(world, monkeypatch):
    world.p.positions["AAA.NS"] = _pos(ticker="AAA.NS")
    monkeypatch.setattr(state.cfg(), "custom_universe", ("BBB.NS",))
    monkeypatch.setattr("trading.breadth.study_panel", lambda: ["CCC.NS"])
    assert world.run()["added"] == 0 and {d["end"] for d in world.docs.values()} == {"2026-12-21"}


def test_a_new_listing_gets_its_first_bar_and_the_weekly_pull_still_asks_for_it(world):
    del world.docs["CCC.NS"]
    rep = world.run()
    d = world.docs["CCC.NS"]
    assert rep["new"] == 1 and d["candles"] == [["2026-12-22", 10, 11, 9, 10.5, 7]] and d["upstox_end"] == ""
    out = top_up_history(None, {"CCC.NS": "k"}, load_doc=world.docs.get, save_doc=lambda x: None, today=TUE)
    assert out["skipped_fresh"] == 0


def test_a_bar_the_database_did_not_take_is_said_and_tried_again(world):
    world.col.fail = {"AAA.NS"}
    rep = world.run()
    assert rep["refused"] == 1 and "1 not confirmed by the database" in world.p.decision_journal[world.n0:][-1]["why"]
    world.col.fail = set()
    assert world.run()["added"] == 1


def test_a_pull_that_landed_in_between_is_not_overwritten(world, monkeypatch):
    stream = db.history_tails

    def tails(n):
        out = [dict(d) for d in stream(n)]
        world.docs["AAA.NS"].update(end="2026-12-22", candles=[["2026-12-22", 1, 1, 1, 1, 1]])
        return out
    monkeypatch.setattr(db, "history_tails", tails)
    assert world.run()["refused"] == 1 and len(world.docs["AAA.NS"]["candles"]) == 1


def test_it_never_raises_and_says_nothing_without_a_file_or_a_database(world, monkeypatch):
    world.files.clear()
    rep = world.run()
    assert rep["read"] == rep["last_ok"] == "" and rep["day"] == "2026-12-21" and len(world.p.decision_journal) == world.n0
    monkeypatch.setattr(db, "history_tails", lambda n: 1 / 0)
    assert world.run() == {}
    monkeypatch.setattr(db, "is_connected", lambda: False)
    assert world.run() == {}


def test_the_job_keeps_to_trading_days(monkeypatch):
    ran = []
    monkeypatch.setattr(nse_bars, "run", ran.append)
    for open_day in (False, True):
        monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a, o=open_day: o)
        scheduler._nse_evening_bars("19:40")
    assert ran == ["19:40"]


# ---- Upstox's bars stay the ones a pull judges freshness by

def _frame(n, end=TUE):
    return pd.DataFrame({"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 1.0, "Volume": 1}, index=pd.bdate_range(end=end, periods=n))


def _pull(doc, monkeypatch, frame=None, save=None):
    asked = []
    monkeypatch.setattr("trading.history_store.download_ticker_history",
                        lambda b, k, years, today, top_up: asked.append(years) or (_frame(5) if frame is None else frame))
    saved = []
    out = top_up_history(None, {"A.NS": "k"}, load_doc=lambda t: doc, save_doc=save or saved.append, today=TUE)
    return out, asked, saved


def _long(n=SHORT_DOC_BARS, **kw):
    return {"_id": "A.NS", "candles": [["2026-12-22", 1, 1, 1, 1, 1]] * n, "end": "2026-12-22", **kw}


def test_a_history_kept_up_by_nses_file_is_still_pulled_from_upstox(monkeypatch):
    assert _pull(_long(), monkeypatch)[1] == []
    out, asked, saved = _pull(_long(upstox_end="2026-12-11"), monkeypatch)
    assert asked == [1] and out["ok"] == 1 and "upstox_end" not in saved[0]          # the pull replaces NSE's bars
    # Upstox's answer stops before NSE's bars: those stay marked, and are asked for again
    for mark, want in (("2026-12-11", "2026-12-15"), ("", "2026-12-15"), ("2026-12-17", "2026-12-17")):
        saved = _pull(_long(upstox_end=mark), monkeypatch, frame=_frame(5, date(2026, 12, 15)))[2]
        assert saved[0]["end"] == "2026-12-22" and saved[0]["upstox_end"] == want
        assert _pull({**saved[0], "candles": _long()["candles"]}, monkeypatch)[1] == [1]
    assert "upstox_end" not in _pull(_long(end="2026-12-01"), monkeypatch, frame=_frame(5, date(2026, 12, 15)))[2][0]


def _client(answers):
    """The real Upstox client over canned replies, newest year first."""
    import httpx
    from trading.brokers.upstox import UpstoxClient
    c = UpstoxClient.__new__(UpstoxClient)
    c.access_token = None
    asked = []

    def get(url, headers=None, timeout=0):
        a = answers[len(asked)] if len(asked) < len(answers) else []
        asked.append(url)
        if a == "timeout":
            raise httpx.ReadTimeout("slow")
        code = a if isinstance(a, int) else 200
        rows = [] if isinstance(a, int) else [[f"{d}T00:00:00+05:30", 1, 1, 1, 1, 1, 0] for d in a]
        return httpx.Response(code, json={"data": {"candles": rows}}, request=httpx.Request("GET", url))
    return c, asked, get


YEAR1, YEAR0 = ["2026-12-22", "2026-12-21"], ["2025-12-18"]


@pytest.mark.parametrize("answers,ok,bars,asked_2y", [
    ([YEAR1, YEAR0], 1, 3, True), ([YEAR1, []], 1, 2, True),                        # answered, or nothing before the listing
    ([YEAR1, "timeout"], 1, 2, None), ([YEAR1, 429], 1, 2, None),                   # refused: asked for again next time
    (["timeout", YEAR0], 0, 0, None), ([503, YEAR0], 0, 0, None)])                  # no newest year: a failed name, not an old one
def test_a_refused_year_is_not_an_empty_one(monkeypatch, answers, ok, bars, asked_2y):
    c, asked, get = _client(answers)
    monkeypatch.setattr("trading.brokers.upstox.httpx.get", get)
    saved = []
    out = top_up_history(c, {"A.NS": "k"}, load_doc=lambda t: None, save_doc=saved.append, today=TUE)
    assert out["ok"] == ok and out["failed_tickers"] == ([] if ok else ["A.NS"])
    assert [d["n"] for d in saved] == ([bars] if ok else []) and (not ok or saved[0].get("asked_2y") == asked_2y)
    assert len(asked) == (2 if ok else 1)                                           # nothing is repeated on the spot


def test_a_full_download_repeats_a_refused_year_and_never_saves_a_hole(monkeypatch):
    from trading.history_store import download_ticker_history
    c, asked, get = _client([YEAR1, "timeout", YEAR0, []])
    monkeypatch.setattr("trading.brokers.upstox.httpx.get", get)
    assert len(download_ticker_history(c, "k", 5, TUE)) == 3 and len(asked) == 4
    c, asked, get = _client([YEAR1, "timeout", 503])
    monkeypatch.setattr("trading.brokers.upstox.httpx.get", get)
    with pytest.raises(Exception):
        download_ticker_history(c, "k", 5, TUE)
    c, asked, get = _client(["timeout"])
    monkeypatch.setattr("trading.brokers.upstox.httpx.get", get)
    assert c.get_daily_candles("k", "a", "b") is None                               # every other caller still reads None


def test_a_split_replacement_takes_the_recent_years_when_an_old_one_is_refused(monkeypatch):
    """The days a rule reads must be on the new price at once (row D27, second review)."""
    from trading.history_store import download_ticker_history
    y = [["2026-12-22"], ["2025-12-19"], ["2024-12-18"]]
    c, asked, get = _client([*y, "timeout", 503])
    monkeypatch.setattr("trading.brokers.upstox.httpx.get", get)
    got = download_ticker_history(c, "k", 12, TUE, enough=3)
    assert len(got) == 3 and got.attrs["complete"] is False and len(asked) == 5
    c, asked, get = _client([*y[:2], "timeout", 503])                                # a recent year is refused: nothing is replaced
    monkeypatch.setattr("trading.brokers.upstox.httpx.get", get)
    with pytest.raises(Exception):
        download_ticker_history(c, "k", 12, TUE, enough=3)
    import inspect
    assert "HISTORY_REFETCH_YEARS, today or date.today(), enough=3)" in inspect.getsource(scheduler._refetch_history)


def test_the_top_up_says_how_far_upstoxs_prices_reach(monkeypatch):
    docs = {"A.NS": None, "B.NS": None, "C.NS": _long(), "D.NS": None, "E.NS": None}
    frames = iter([_frame(5, date(2026, 12, 21)), _frame(5, date(2026, 12, 21)), _frame(5, date(2026, 12, 21)), None])
    monkeypatch.setattr("trading.history_store.download_ticker_history", lambda b, k, years, today, top_up: next(frames))
    out = top_up_history(None, dict.fromkeys(docs, "k"), load_doc=docs.get, save_doc=lambda d: None, today=TUE)
    assert out["ok"] == 3 and out["skipped_fresh"] == 1 and out["prices_to"] == "2026-12-21"
    monkeypatch.setattr("trading.history_store.download_ticker_history", lambda *a, **k: None)
    assert top_up_history(None, {"A.NS": "k"}, load_doc=docs.get, save_doc=lambda d: None, today=TUE)["prices_to"] == ""


def test_the_entry_gate_reads_only_upstoxs_days(monkeypatch):
    """The study stocks stopped at 14 Dec; evening bars keep the rest going."""
    from trading import breadth
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end="2026-12-14", periods=210)]
    late = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-12-15", "2026-12-22")]
    panel = [f"P{i}.NS" for i in range(breadth.PANEL_MIN_SAMPLE)]
    falling = lambda t: {"ticker": t, "end": days[-1], "candles": [[d, 1, 1, 1, 300.0 - i, 1] for i, d in enumerate(days)]}      # noqa: E731
    def other(t):                                              # falling on Upstox's days, far above its average on NSE's
        d = falling(t)
        return {**d, "end": late[-1], "upstox_end": days[-1], "candles": d["candles"] + [[x, 1, 1, 1, 900.0, 1] for x in late]}
    docs = [*map(falling, panel), *(other(f"O{i}.NS") for i in range(1000))]
    got = breadth.gate_breadth(docs, panel=panel)
    assert got["population"] == "study_panel" and got["pct"] == 0.0 and got["asof"] == "2026-12-14"
    assert got["full_pct"] == round(1000 / 1150, 4)                             # the screens' number reads every day
    got = breadth.gate_breadth(docs[150:], panel=panel)                                                    # no study stocks: the fallback decides buys too
    assert got["population"] == "full_store" and got["pct"] == 0.0 and got["asof"] == "2026-12-14"
    seen = []
    monkeypatch.setattr(db, "history_tails", lambda n: seen.append(n) or iter(()))
    scheduler.refresh_breadth_store("test")
    assert seen == [215]


def test_a_rule_reads_only_the_days_upstox_gave(monkeypatch):
    from trading import data
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=6)]
    doc = lambda **k: {"ticker": "A.NS", "candles": [[d, 1, 1, 1, 1, 1] for d in days], "end": days[-1], **k}      # noqa: E731
    box = {}
    monkeypatch.setattr(data, "_HISTORY_STORE", lambda names, rows: {"A.NS": box["doc"]})
    for k, n in (({}, 6), ({"upstox_end": days[-1]}, 6), ({"upstox_end": days[3]}, 4), ({"upstox_end": ""}, None), ({"upstox_end": "2020-01-01"}, None)):
        box["doc"] = doc(**k)
        got = data._from_store(["A.NS"], "2y")
        assert (len(got["A.NS"]) if got else None) == n, k
    seen = {}
    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "_DB", SimpleNamespace(ohlcv=SimpleNamespace(find=lambda q, proj: seen.update(proj) or [])))
    db.history_docs(["A.NS"], 5)
    assert seen.get("upstox_end") == 1                                              # the mark reaches that reader


def test_a_short_history_is_asked_for_two_years_once_even_when_it_is_recent(monkeypatch):
    out, asked, saved = _pull(_long(SHORT_DOC_BARS - 1), monkeypatch)
    assert asked == [2] and saved[0]["asked_2y"] is True
    assert _pull(_long(20, asked_2y=True), monkeypatch)[1] == []                       # a new listing has no older bars
    _, asked, saved = _pull(_long(20, asked_2y=True, end="2026-12-01"), monkeypatch)
    assert asked == [1] and saved[0]["asked_2y"] is True
    assert "asked_2y" not in _pull(_long(end="2026-12-01"), monkeypatch)[2][0]


def test_a_save_the_database_did_not_confirm_is_a_failed_name(monkeypatch):
    out, _, _ = _pull(None, monkeypatch, save=lambda d: False)
    assert (out["ok"], out["failed"], out["failed_tickers"]) == (0, 1, ["A.NS"])
    out, _, _ = _pull(None, monkeypatch, frame=pd.DataFrame())
    assert out["failed_tickers"] == ["A.NS"]
    monkeypatch.setattr(db, "save_history_doc", lambda doc: False)
    landed = set()
    assert scheduler._landing_save(landed)({"_id": "A.NS"}) is False and not landed


# ---- the morning top-up

@pytest.fixture
def morning(world, monkeypatch):
    """The real top-up over four names: one holding fails, one has no key."""
    world.p.positions["HELD.NS"] = _pos(ticker="HELD.NS")
    monkeypatch.setattr(state.cfg(), "custom_universe", ("GOOD.NS", "GONE.NS", "BAD.NS"))
    monkeypatch.setattr("trading.breadth.study_panel", lambda: [])
    monkeypatch.setattr("trading.data.history_broker", lambda: object())
    monkeypatch.setattr("trading.brokers.upstox_instruments.to_instrument_keys", lambda names: {t: t for t in names if t != "GONE.NS"})
    monkeypatch.setattr("trading.corporate_actions.recent_sessions", lambda d, n: [d.isoformat(), "2026-12-22"][:n])
    box = SimpleNamespace(bad={"HELD.NS", "BAD.NS"}, left=set(), runs=[], w=world, limit=[], to="2026-12-22")

    def pull(broker, keys, **k):
        box.runs.append(list(keys)); box.limit.append(k["time_budget_s"])
        left = [t for t in keys if t in box.left]
        failed = [t for t in keys if t in box.bad and t not in left]
        return {"ok": len(keys) - len(failed) - len(left), "skipped_fresh": 0, "failed": len(failed), "total": len(keys), "remaining": len(left),
                "stopped": "time_budget" if left else "", "failed_tickers": failed, "remaining_tickers": left, "elapsed_s": 1,
                "prices_to": box.to if len(keys) > len(failed) + len(left) else ""}
    monkeypatch.setattr("trading.history_store.top_up_history", pull)
    return box


def test_the_failures_are_named_holdings_first_and_asked_once_more(morning):
    scheduler._topup_once_today("08:30")
    why = morning.w.p.decision_journal[-1]["why"]
    assert "Not refreshed or not saved: HELD: HELD; BAD." in why and "asked once more" in why
    assert "1 name(s) have no Upstox key today" in why and "GONE" in why
    morning.bad = {"BAD.NS"}
    scheduler._topup_once_today("09:20")
    assert morning.runs[1] == ["HELD.NS", "BAD.NS"] and morning.limit == [scheduler.DAILY_TOPUP_LIMIT_S, 300.0]
    assert "second try" in morning.w.p.decision_journal[-1]["why"]
    scheduler._topup_once_today("09:20")
    assert len(morning.runs) == 2                                                  # once, not at every call


def test_the_second_try_adds_to_the_mornings_report(morning, monkeypatch):
    """What the 08:30 run never reached is still not reached after it."""
    monkeypatch.setattr(state.cfg(), "custom_universe", ("GOOD.NS", "GONE.NS", "BAD.NS", "LATE.NS"))
    morning.left = {"LATE.NS"}
    scheduler._topup_once_today("08:30")
    morning.bad = set()
    scheduler._topup_once_today("09:20")
    rep = morning.w.settings[scheduler.TOPUP_REPORT_KEY]
    assert (rep["asked"], rep["refreshed"], rep["not_reached"], rep["failed"]) == (5, 3, 1, []) and rep["no_key"] == ["GONE.NS"]
    rep["day"] = "2026-12-23"
    row = _rows(morning.w, monkeypatch)["daily_prices"]
    assert row["status"] == "PARTIAL" and "1 name(s) not reached" in row["error"] and "2 of them at the second try" in row["reason"]
    assert "2 refreshed" in morning.w.p.decision_journal[-1]["why"]                 # a second try that worked is said too


def test_every_failed_stock_is_asked_again_and_the_limit_is_the_real_one(morning, monkeypatch):
    many = tuple(f"N{i:04d}.NS" for i in range(1000))
    monkeypatch.setattr(state.cfg(), "custom_universe", many)
    morning.bad = set(many) | {"HELD.NS"}
    scheduler._topup_once_today("08:30")
    assert "and 980 more" in morning.w.p.decision_journal[-1]["why"]
    morning.bad, morning.left = set(), set(many[950:])
    scheduler._topup_once_today("09:20")
    assert len(morning.runs[1]) == 1001
    why = morning.w.p.decision_journal[-1]["why"]
    assert "STOPPED at the 5-minute limit with 50 name(s)" in why
    assert set(morning.w.settings[scheduler.DAILY_TOPUP_CARRY_KEY]) == set(many[950:])                   # tomorrow they go early, as it says
    rep = morning.w.settings[scheduler.TOPUP_REPORT_KEY]
    assert len(rep["failed"]) == 50 and rep["not_reached"] == 0                                          # counted once
    morning.w.settings.pop(scheduler.TOPUP_REPORT_KEY)                                                    # the morning's report was lost
    scheduler._daily_universe_topup(only=list(many[940:]))
    rep = morning.w.settings[scheduler.TOPUP_REPORT_KEY]
    assert len(rep["failed"]) == 50 and rep["not_reached"] == 0


def test_prices_that_stop_a_day_early_are_said(morning, monkeypatch):
    monkeypatch.setattr(state.cfg(), "custom_universe", ("GOOD.NS",))
    morning.bad, morning.to = set(), "2026-12-21"
    scheduler._topup_once_today("08:30")
    assert "Upstox's prices stop at 2026-12-21: the day 2026-12-22 is not there yet" in morning.w.p.decision_journal[-1]["why"]
    morning.w.settings[scheduler.TOPUP_REPORT_KEY]["day"] = "2026-12-23"
    row = _rows(morning.w, monkeypatch)["daily_prices"]
    assert row["status"] == "PARTIAL" and row["as_of"] == "2026-12-21" and "2026-12-22 is not there yet" in row["error"]


def test_nothing_received_shows_no_day(morning, monkeypatch):
    morning.bad = {"GOOD.NS", "BAD.NS", "HELD.NS"}
    scheduler._topup_once_today("08:30")
    morning.w.settings[scheduler.TOPUP_REPORT_KEY]["day"] = "2026-12-23"
    row = _rows(morning.w, monkeypatch)["daily_prices"]
    assert row["status"] == "FAILED" and row["as_of"] == ""


def test_no_second_try_is_promised_when_none_follows(morning):
    scheduler._topup_once_today("09:20")                                             # the app slept through 08:30
    assert len(morning.runs) == 1 and "asked once more" not in morning.w.p.decision_journal[-1]["why"]


def test_a_clean_morning_is_not_tried_again(morning, monkeypatch):
    morning.bad = set()
    monkeypatch.setattr(state.cfg(), "custom_universe", ("GOOD.NS",))
    n = len(morning.w.p.decision_journal)
    scheduler._topup_once_today("08:30"); scheduler._topup_once_today("09:20")
    assert len(morning.runs) == 1 and len(morning.w.p.decision_journal) == n
    morning.w.settings[scheduler.TOPUP_REPORT_KEY].update(failed=["GOOD.NS"], day="2020-01-01")
    scheduler._topup_once_today("09:20")
    assert len(morning.runs) == 1                                                  # another day's failures are not today's


# ---- the pages

def _rows(world, monkeypatch, at=datetime(2026, 12, 23, 5, 0, tzinfo=timezone.utc)):
    return {r["key"]: r for r in resource_feed._daily_price_rows(at)}


def test_the_sources_page_says_who_has_no_price(morning, monkeypatch):
    got = _rows(morning.w, monkeypatch)
    assert got["daily_prices"]["status"] == got["nse_daily_bars"]["status"] == "DATA_NEEDED"
    scheduler._topup_once_today("08:30")
    rep = morning.w.settings[scheduler.TOPUP_REPORT_KEY]; rep["day"] = "2026-12-23"
    row = _rows(morning.w, monkeypatch)["daily_prices"]
    assert row["status"] == "PARTIAL" and "HELD: HELD; BAD" in row["error"] and "No Upstox key" in row["error"] and "GONE" in row["error"]
    rep["day"] = "2026-12-22"
    assert _rows(morning.w, monkeypatch)["daily_prices"]["status"] == "STALE"
    assert _rows(morning.w, monkeypatch, datetime(2026, 12, 23, 2, 0, tzinfo=timezone.utc))["daily_prices"]["status"] == "PARTIAL"   # 07:30: not due yet
    rep.update(day="2026-12-23", refreshed=0, fresh=0)
    assert _rows(morning.w, monkeypatch)["daily_prices"]["status"] == "FAILED"
    rep.update(refreshed=3, failed=[], no_key=[], not_reached=0)
    assert _rows(morning.w, monkeypatch)["daily_prices"]["status"] == "STORED"
    rep["prices_to"] = "2026-12-22"
    row = _rows(morning.w, monkeypatch)["daily_prices"]
    assert row["as_of"] == "2026-12-22" and row["last_success"] == rep["at"]         # the day of the prices, not of the run
    rep["day"] = "2026-12-21"
    assert _rows(morning.w, monkeypatch)["daily_prices"]["last_success"] == rep["at"]                    # stale, and still when it last worked
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": 1 / 0)                      # connected, but the read failed
    assert {r["status"] for r in _rows(morning.w, monkeypatch).values()} == {"UNKNOWN"}


def test_the_sources_page_says_how_old_nses_file_is(world, monkeypatch):
    world.run()
    row = _rows(world, monkeypatch)["nse_daily_bars"]
    assert row["status"] == "STORED" and row["as_of"] == "2026-12-22" and "3 bar(s) added" in row["reason"]
    at = lambda d, h, m=0: _rows(world, monkeypatch, datetime(2026, 12, d, h, m, tzinfo=timezone.utc))["nse_daily_bars"]["status"]      # noqa: E731
    assert at(24, 5) == "STALE" and at(23, 15) == "STORED" and at(23, 15, 55) == "STALE"                 # owed once the 21:10 run is over
    world.settings[nse_bars.REPORT_KEY]["day"] = "2026-12-17"                                              # Friday's file never came
    assert at(19, 5) == at(20, 5) == "STALE"                                                              # the weekend does not hide it
    world.settings[nse_bars.REPORT_KEY].update(day="2026-12-22", missing=[])
    world.settings[nse_bars.REPORT_KEY]["refused"] = 2
    row = _rows(world, monkeypatch)["nse_daily_bars"]
    assert row["status"] == "PARTIAL" and "2 bar(s) were not confirmed" in row["error"]


def test_the_chart_says_where_the_last_bars_came_from(monkeypatch):
    from web import auth
    from web.main import app
    from web.routes import chart_routes
    monkeypatch.setattr(auth, "current_user", lambda r: {"email": "o", "role": "owner", "name": "o"})
    monkeypatch.setattr(chart_routes, "load_ohlcv", lambda t, tail=0: _frame(60))
    for ends, want in (({"end": "2026-12-22", "upstox_end": "2026-12-18"}, "Bars after 2026-12-18 come from NSE"),
                       ({"end": "2026-12-22", "upstox_end": ""}, "These bars come from NSE"), ({"end": "2026-12-22"}, None)):
        monkeypatch.setattr(db, "history_ends", lambda t, e=ends: e)
        body = " ".join(TestClient(app).get("/chart/TCS").text.split())
        assert (want in body) if want else ("data-bar-source" not in body)
