"""Rows D14, D15, D18, D29: impossible bars, holes in the sector store, the FII
flow's own day, and prices a scan had to download."""
from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from trading import data
from trading.history_store import clean_bars, df_to_records, fits_store, records_to_df, top_up_history
from trading.signals import fii_nsdl
from web import db, scheduler, state

TODAY = date(2026, 12, 23)


def _bars(rows, start="2026-12-14"):
    idx = pd.bdate_range(start, periods=len(rows))
    return pd.DataFrame(rows, index=idx, columns=["Open", "High", "Low", "Close", "Volume"], dtype=float)


GOOD = [100, 102, 99, 101, 5000]


# ---------------- D14
@pytest.mark.parametrize("bar,why", [
    ([100, 98, 99.5, 99, 1], "high below low"),
    ([100, 102, 99, 110, 1], "outside the day's range"),
    ([90, 102, 99, 101, 1], "outside the day's range"),
    ([100, 102, 99, 0, 1], "not above zero"),
    ([100, 102, -1, 101, 1], "not above zero"),
    ([100, np.nan, 99, 101, 1], "missing"),
    ([100, np.inf, 99, 101, 1], "missing"),
])
def test_an_impossible_bar_is_refused_with_its_reason(bar, why):
    out, refused = clean_bars(_bars([GOOD, bar, GOOD]), TODAY)
    assert len(out) == 2 and [d for d, _w in refused] == ["2026-12-15"] and why in refused[0][1]


def test_a_bar_dated_after_today_is_refused():
    out, refused = clean_bars(_bars([GOOD] * 3, start="2026-12-22"), TODAY)
    assert [d.date() for d in out.index] == [date(2026, 12, 22), TODAY] and refused == [("2026-12-24", "dated in the future")]


def test_rounding_and_a_bad_volume_do_not_cost_a_day():
    df = _bars([[100, 102, 99, 102.4, 5], [100, 102, 99, 101, np.nan], [100, 102, 99, 101, -7], [5, 5, 5, 5, 0]])
    df.attrs["complete"] = False
    out, refused = clean_bars(df, TODAY)
    assert refused == [] and list(out["Volume"]) == [5, 0, 0, 0] and out.attrs["complete"] is False
    assert clean_bars(None) == (None, []) and clean_bars(df.iloc[:0])[1] == []


def test_every_writer_of_the_store_passes_the_check():
    doc = df_to_records("A.NS", _bars([GOOD, [100, 102, 99, 0, 1], GOOD]))
    assert [c[0] for c in doc["candles"]] == ["2026-12-14", "2026-12-16"]


def test_the_top_up_keeps_the_good_stored_day(monkeypatch):
    stored = df_to_records("A.NS", _bars([GOOD] * 400, start="2025-06-02"))
    last = stored["end"]
    new = _bars([[100, 102, 99, 0, 1], [100, 103, 99, 102, 9]], start=last)
    monkeypatch.setattr("trading.history_store.download_ticker_history", lambda b, k, years, today, top_up: new if k == "a" else new.iloc[:1])
    saved = []
    out = top_up_history(None, {"A.NS": "a", "B.NS": "b"}, load_doc=lambda t: stored, save_doc=saved.append, today=TODAY)
    got = records_to_df(saved[0])
    assert got["Close"].loc[last] == 101.0 and got["Close"].iloc[-1] == 102.0 and len(got) == 401
    assert (out["ok"], out["failed"], out["failed_tickers"]) == (1, 1, ["B.NS"]) and len(saved) == 1
    assert out["refused_bars"] == {"A.NS": [(last, "price missing or not above zero")], "B.NS": [(last, "price missing or not above zero")]}


def test_the_journal_names_a_refused_bar(monkeypatch):
    lines = []
    monkeypatch.setattr(scheduler, "_refresh_journal", lambda a, w: lines.append(w))
    p = state.portfolio()
    n = len(p.decision_journal)
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr("trading.history_store.top_up_history", lambda *a, **k: {
        "ok": 1, "failed": 0, "skipped_fresh": 0, "total": 1, "elapsed_s": 1, "stopped": "", "failed_tickers": [], "remaining_tickers": [],
        "prices_to": "2026-12-22", "refused_bars": {"A.NS": [("2026-12-22", "high below low")]}})
    monkeypatch.setattr("trading.brokers.upstox_instruments.to_instrument_keys", lambda names: dict.fromkeys(names, "k"))
    monkeypatch.setattr("trading.corporate_actions.recent_sessions", lambda d, n: [d.isoformat(), "2026-12-22"][:n])
    monkeypatch.setattr(data, "_HISTORY_BROKER", SimpleNamespace())
    monkeypatch.setattr(state.cfg(), "custom_universe", ("A.NS",))
    scheduler._daily_universe_topup()
    why = " ".join([*lines, *(str(r.get("why") or "") for r in p.decision_journal[n:])])
    assert "1 impossible bar(s) refused, the stored ones kept: A 2026-12-22 (high below low)" in why and "no Upstox key" not in why


# ---------------- D15
def _sector(rows):
    return [{"sector": s, "date": d, "close": 1.0} for s, days in rows.items() for d in days]


@pytest.fixture
def sectors(monkeypatch):
    names = ["IT", "Auto", "Pharma", "Metal"]
    monkeypatch.setattr("trading.data_refresh.SECTOR_INDEX_KEYS", {n: n for n in names})
    monkeypatch.setattr(scheduler, "_SECTOR_HOLES_TRIED", {})
    today = date.today()
    days = [(today - timedelta(days=n)).isoformat() for n in (6, 5, 4, 3)]
    box = SimpleNamespace(days=days, names=names, asked=[], saved=[], lines=[], answer=lambda s, a, b: [{"sector": s, "date": d, "close": 2.0} for d in days if a <= d <= b])
    monkeypatch.setattr("trading.data_refresh.fetch_sector_history",
                        lambda b, start, end, sectors: box.asked.append((sectors[0], start, end)) or box.answer(sectors[0], start, end))
    monkeypatch.setattr(db, "save_sector_rows", lambda rows: box.saved.extend(rows) or len(rows))
    monkeypatch.setattr(scheduler, "_refresh_journal", lambda a, w: box.lines.append(w))
    return box


def test_a_missed_sector_day_is_asked_for_and_filled(sectors):
    d = sectors.days
    rows = _sector({"IT": d, "Auto": [d[0], d[2], d[3]], "Pharma": d, "Metal": d})
    assert scheduler._fill_sector_holes(None, rows) == 1
    assert sectors.asked == [("Auto", d[1], d[1])] and [(r["sector"], r["date"]) for r in sectors.saved] == [("Auto", d[1])]
    assert "1 missing day(s) filled in." in sectors.lines[0] and "Still missing" not in sectors.lines[0]


def test_the_daily_refresh_looks_for_holes(sectors, monkeypatch):
    d = sectors.days
    rows = _sector({"IT": d, "Auto": [d[0], d[2]], "Pharma": d, "Metal": d})
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_sector_rows", lambda *a: rows)
    monkeypatch.setattr(data, "_HISTORY_BROKER", SimpleNamespace())
    monkeypatch.setattr("trading.data_refresh.fetch_sector_tail", lambda b, last, last_by_sector: [{"sector": "Auto", "date": d[3], "close": 1.0}])
    monkeypatch.setattr(scheduler, "backfill_sector_history", lambda *a, **k: {})
    scheduler._sector_index_refresh()
    assert sectors.asked == [("Auto", d[1], d[1])]


def test_only_the_missing_days_are_written(sectors):
    d = sectors.days
    longer = [(date.today() - timedelta(days=n)).isoformat() for n in (9, 8, 7)] + d
    sectors.answer = lambda s, a, b: [{"sector": s, "date": x, "close": 2.0} for x in longer if a <= x <= b]
    rows = _sector({"IT": longer, "Auto": [x for x in longer if x not in (longer[1], longer[4])], "Pharma": longer, "Metal": longer})
    assert scheduler._fill_sector_holes(None, rows) == 2 and [r["date"] for r in sectors.saved] == [longer[1], longer[4]]


def test_a_day_no_index_has_or_that_ends_the_series_is_not_a_hole(sectors):
    d = sectors.days
    rows = _sector({"IT": [d[0], d[2]], "Auto": [d[0], d[2], d[3]], "Pharma": [d[0], d[2], d[3]], "Metal": [d[2], d[3]]})
    assert scheduler._fill_sector_holes(None, rows) == 0 and sectors.asked == [] and sectors.lines == []


def test_a_day_one_index_alone_has_is_no_session(sectors):
    d = sectors.days
    rows = _sector({"IT": d, "Auto": [d[0], d[2], d[3]], "Pharma": [d[0], d[2], d[3]], "Metal": [d[0], d[2], d[3]]})
    assert scheduler._fill_sector_holes(None, rows) == 0 and sectors.asked == []


def test_a_refused_hole_is_named_and_asked_once_a_day(sectors, monkeypatch):
    d = sectors.days
    sectors.answer = lambda s, a, b: []
    rows = _sector({"IT": d, "Auto": [d[0], d[2], d[3]], "Pharma": d, "Metal": d})
    assert scheduler._fill_sector_holes(None, rows) == 0
    assert f"Still missing, asked again tomorrow: Auto {d[1]}." in sectors.lines[0]
    scheduler._fill_sector_holes(None, rows)
    assert len(sectors.asked) == 1 and len(sectors.lines) == 1
    scheduler._SECTOR_HOLES_TRIED["Auto"] = (date.today() - timedelta(days=1), (d[1],))
    scheduler._fill_sector_holes(None, rows)
    assert len(sectors.asked) == 2


# ---------------- D18
def _reports(*days):
    return [(d, 1.0 * i, 0.0, 1.0 * i) for i, d in enumerate(days, 1)]


def test_a_report_after_a_missing_one_stays_on_the_earlier_day():
    """Reports of 15, 16, 18 and 21 Dec; none on the 17th. Measured: the 18th's
    report carries the 16th's flows, mostly with the 17th's - never those alone."""
    got = fii_nsdl.shift_to_trading_dates(_reports("2026-12-15", "2026-12-16", "2026-12-18", "2026-12-21"))
    assert [(r[0], r[1]) for r in got] == [("2026-12-14", 1.0), ("2026-12-15", 2.0), ("2026-12-16", 3.0), ("2026-12-18", 4.0)]
    from trading.calendars import is_trading_day
    assert fii_nsdl.missing_sessions(got, is_trading_day) == ["2026-12-17"] and fii_nsdl.missing_sessions([], is_trading_day) == []


def test_the_guessed_first_day_is_not_stored(monkeypatch):
    """1 April is a bank holiday NSE trades on: the first report of April belongs
    to 31 March, and that row is stored already."""
    months = {4: {date(2026, 4, 2): (1.0, 0.0, 1.0), date(2026, 4, 6): (2.0, 0.0, 2.0)}, 5: {date(2026, 5, 4): (3.0, 0.0, 3.0)}}
    monkeypatch.setattr(fii_nsdl, "fetch_month", lambda c, y, m: months.get(m, {}))
    monkeypatch.setattr(fii_nsdl, "date", type("D", (date,), {"today": classmethod(lambda cls: date(2026, 5, 5))}))
    assert [(r[0], r[1]) for r in fii_nsdl.recent_rows(months=2)] == [("2026-04-02", 2.0), ("2026-04-06", 3.0)]
    may = months.pop(5)
    months.update({4: {}, 5: {**may, date(2026, 5, 5): (4.0, 0.0, 4.0)}})                        # April did not answer, 1 May was closed: 30 April's flow has no other copy
    assert [(r[0], r[1]) for r in fii_nsdl.recent_rows(months=2)] == [("2026-04-30", 3.0), ("2026-05-04", 4.0)]


def test_the_stored_index_days_decide_which_days_traded(monkeypatch):
    """The app's list may lack a holiday: the index closes do not."""
    monkeypatch.setattr(db, "load_index_rows", lambda *a: [{"date": d} for d in ("2026-12-14", "2026-12-15", "2026-12-17")])
    on = scheduler._session_by_index()
    assert [on(date(2026, 12, d)) for d in (15, 16, 17)] == [True, False, True]
    assert on(date(2026, 12, 18)) and not on(date(2026, 12, 19)) and on(date(2026, 12, 11))
    assert fii_nsdl.missing_sessions(_reports("2026-12-14", "2026-12-17"), on) == ["2026-12-15"]
    monkeypatch.setattr(db, "load_index_rows", lambda *a: 1 / 0)
    assert scheduler._session_by_index()(date(2026, 12, 16))


def test_the_weekly_refresh_says_which_days_nsdl_left_out(monkeypatch):
    lines, saved = [], []
    rows = [("2026-12-14", 1, 0, 1), ("2026-12-16", 1, 0, 1)]
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_index_rows", lambda *a: [])
    monkeypatch.setattr(db, "save_fii_rows", lambda r: saved.extend(r) or len(r))
    monkeypatch.setattr(fii_nsdl, "recent_rows", lambda months: rows)
    p = state.portfolio()
    n = len(p.decision_journal)
    scheduler._weekly_fii_refresh()
    line = next(r for r in p.decision_journal[n:] if r["action"] == "DATA_REFRESH_FII")
    assert "No flow of their own for 2026-12-15: NSDL published no report on a bank holiday" in str(line) and saved == rows


# ---------------- D29
@pytest.fixture
def scan(monkeypatch):
    kept = []
    monkeypatch.setattr(data, "_HISTORY_SAVER", kept.append)
    monkeypatch.setattr(data, "_from_store", lambda asked, period: {})
    monkeypatch.setattr(data, "_fetch_daily_upstox", lambda t, period: {"A.NS": _bars([GOOD] * 5)})
    monkeypatch.setattr(data, "_fetch_daily_yfinance", lambda *a, **k: {"Y.NS": _bars([GOOD] * 5)}, raising=False)
    return kept


def test_a_scans_own_download_is_kept_and_yahoos_never(scan, monkeypatch):
    out = data.fetch_daily(["A.NS"], "6mo")
    assert list(scan[0]) == ["A.NS"] and scan[0]["A.NS"] is not out["A.NS"]
    monkeypatch.setattr(data, "_HISTORY_SAVER", lambda f: 1 / 0)
    assert "A.NS" in data.fetch_daily(["A.NS"], "6mo")
    scan.clear()
    monkeypatch.setattr(data, "_HISTORY_SAVER", scan.append)
    monkeypatch.setattr(data, "is_backtest_mode", lambda: True)
    data.fetch_daily(["A.NS"], "6mo")
    assert scan == []


def _doc(end="2026-12-18", n=400, **extra):
    return {**df_to_records("A.NS", _bars([GOOD] * n, start=pd.bdate_range(end=end, periods=n)[0])), **extra}


def test_a_download_is_added_only_to_a_long_history_it_touches():
    f = _bars([GOOD] * 10, start="2026-12-10")
    assert fits_store(_doc(), f) and not fits_store(None, f) and not fits_store(_doc(n=299), f) and not fits_store(_doc(), f.iloc[:0])
    assert not fits_store(_doc(end="2026-12-09"), f) and fits_store(_doc(end="2026-12-10"), f)
    assert not fits_store(_doc(upstox_end="2026-12-08"), f)
    halved = f.assign(Close=f["Close"] / 2)                                          # a 1:1 bonus went ex: Upstox re-wrote the past
    assert not fits_store(_doc(), halved) and fits_store(_doc(), f.assign(Close=f["Close"] * 1.004))
    one = f.copy()
    one.loc[one.index[2], "Close"] *= 1.2
    assert not fits_store(_doc(), one)


def test_the_store_gets_the_downloaded_days(monkeypatch):
    docs = {"A.NS": _doc(), "B.NS": None, "C.NS": _doc()}
    new = _bars([[100, 102, 99, 101, 7]] * 2 + [[100, 112, 99, 110, 7]] * 2, start="2026-12-17")
    monkeypatch.setattr(scheduler, "_HISTORY_REFETCH_DUE", {"C.NS"})                 # its full re-fetch is owed: hands off
    order = []
    saved = {}
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_history_doc", lambda t, strict=False: order.append(("read", t)) or docs[t])
    monkeypatch.setattr(db, "save_history_doc", lambda d: order.append(("write", d["ticker"])) or saved.__setitem__(d["ticker"], d) or True)
    monkeypatch.setattr(scheduler, "_history_basis_normalizer", lambda where, lines: None)
    docs["D.NS"], docs["E.NS"] = {**_doc(), "ticker": "D.NS"}, {**_doc(), "ticker": "E.NS"}           # E went ex-bonus since
    out = scheduler._save_scan_downloads({"A.NS": new, "B.NS": new, "C.NS": new, "D.NS": new, "E.NS": new / 2})
    got = records_to_df(saved["A.NS"])
    assert out == {"ok": 2, "asked": 5} and list(saved) == ["A.NS", "D.NS"] and len(got) == 402
    assert list(got["Close"].iloc[-2:]) == [110.0] * 2 and got["Close"].iloc[-3] == 101.0
    assert order == [("read", "A.NS"), ("write", "A.NS"), ("read", "B.NS"), ("read", "D.NS"), ("write", "D.NS"), ("read", "E.NS")]
    monkeypatch.setattr(db, "load_history_doc", lambda t, strict=False: 1 / 0 if strict else docs["A.NS"])
    saved.clear()                                                                   # a read that failed is not an empty store
    assert scheduler._save_scan_downloads({"A.NS": new}) == {} and saved == {}
    monkeypatch.setattr(db, "is_connected", lambda: False)
    assert scheduler._save_scan_downloads({"A.NS": new}) == {}


def test_the_scan_does_not_wait_and_the_boot_wires_it(monkeypatch):
    import inspect
    import threading
    gate, done = threading.Event(), threading.Event()
    monkeypatch.setattr(scheduler, "_save_scan_downloads", lambda f: gate.wait(5) and done.set())
    scheduler.keep_scan_downloads({"A.NS": None})
    assert not done.is_set()
    gate.set()
    assert done.wait(5)
    assert "set_history_saver(keep_scan_downloads)" in inspect.getsource(state._bootstrap)
