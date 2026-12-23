"""Rows D12, D13, D16 and D28 (23 Dec 2026): which stocks exist, whose keys
prices are asked with, and who is read first when a list is cut."""
from __future__ import annotations

import csv
import os
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from trading.brokers import upstox_instruments as ui
from trading import options_chain, universe_refresh, universe_select as us, universes
from web import db, scheduler, state, universe_store as store
from web.tests.test_corporate_actions_jobs_review_2026_10_21 import _pos


def _file(path, n=1600, extra=()):
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(store.FIELDS)
        for t in [*(f"S{i:04d}" for i in range(n)), *extra]:
            w.writerow([f"{t}.NS", t, t, f"INE{t}", f"NSE_EQ|INE{t}", "0"])
    return str(path)


# ---- D28: the list survives a restart

@pytest.fixture
def box(monkeypatch, tmp_path):
    docs: dict = {}
    monkeypatch.setattr(db, "load_settings", lambda doc_id="default": dict(docs.get(doc_id) or {}))
    monkeypatch.setattr(db, "save_settings", lambda d, doc_id="default": docs.setdefault(doc_id, {}).update(d) or True)
    monkeypatch.setattr(store, "STATUS", {"day": "", "source": "shipped with the app", "kept": None})
    monkeypatch.setattr(store, "_today", lambda: "2026-12-23")
    return SimpleNamespace(docs=docs, path=_file(tmp_path / "list.csv", extra=["NEWCO"]), shipped=_file(tmp_path / "shipped.csv"), tmp=tmp_path)


def _names(path): return {r["ticker"] for r in csv.DictReader(open(path))}


def test_the_fetched_list_comes_back_after_a_restart_with_its_day(box, monkeypatch):
    assert store.keep(box.path) is True and store.fetched_today()
    store.STATUS.update(day="", source="shipped with the app")                      # a restart: the shipped file is on disk
    assert not store.fetched_today() and "NEWCO.NS" not in _names(box.shipped)
    assert store.restore(box.shipped) is True
    assert open(box.shipped).read() == open(box.path).read() and store.fetched_today() and store.STATUS["source"] == "database copy"
    monkeypatch.setattr(store, "_today", lambda: "2026-12-24")
    assert not store.fetched_today()                                                # yesterday's copy is used, and fetched again
    assert store.restore(box.shipped) is True and store.STATUS["day"] == "2026-12-23"


def test_a_short_old_or_unreadable_copy_leaves_the_file_alone(box, monkeypatch):
    before = open(box.shipped).read()
    assert store.restore(box.shipped) is False                                      # nothing stored
    assert store.keep(_file(box.tmp / "short.csv", n=900)) is False and "z" not in box.docs.get(store.DOC, {})
    cut = box.tmp / "columns.csv"
    cut.write_text(open(box.path).read().replace("isin", "x", 1))                   # without the ISIN, fund units pass as companies
    assert store.keep(str(cut)) is False
    store.keep(box.path)
    good = dict(box.docs[store.DOC])
    for bad in ({"z": "not zlib"}, {"day": "2026-11-01"}, {"day": "2026-12-25"}, {"day": "soon"}):
        box.docs[store.DOC] = {**good, **bad}
        assert store.restore(box.shipped) is False, bad
    monkeypatch.setattr(db, "load_settings", lambda doc_id="default": 1 / 0)
    assert store.restore(box.shipped) is False
    assert open(box.shipped).read() == before and not [f for f in os.listdir(box.tmp) if f.endswith(".tmp")]


def test_a_restart_restores_before_anything_reads_the_list(monkeypatch):
    import inspect
    src = inspect.getsource(state._bootstrap)
    assert src.index("universe_store.restore()") < src.index("db.load_settings()")


def test_the_morning_job_keeps_a_copy_and_says_when_it_could_not(box, monkeypatch):
    p = state.portfolio()
    monkeypatch.setattr(p, "decision_journal", []); monkeypatch.setattr(p, "save", lambda *a, **k: True)
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a: True)
    monkeypatch.setattr("trading.universe_refresh.refresh_universe",
                        lambda: {"total": 2678, "added": 1, "removed": 0, "added_names": ["NEWCO.NS"], "removed_names": []})
    monkeypatch.setattr("trading.universe_refresh.refresh_series_watch", lambda: {"total": 1, "scored": 1})
    monkeypatch.setattr("trading.universe_refresh.default_universe_path", lambda: box.path)
    for name in ("_held_instrument_keys", "_note_isin_changes", "_corporate_actions_fetch_job", "_warn_isin_change_without_record", "_push_phone_alerts"):
        monkeypatch.setattr(scheduler, name, lambda *a, **k: {})
    monkeypatch.setattr(db, "is_connected", lambda: True)
    scheduler._universe_refresh_job()
    assert store.fetched_today() and "z" in box.docs[store.DOC] and "did not take a copy" not in p.decision_journal[0]["why"]
    monkeypatch.setattr(db, "save_settings", lambda d, doc_id="default": False)
    p.decision_journal.clear()
    scheduler._universe_refresh_job()
    assert "did not take a copy" in p.decision_journal[0]["why"] and store.fetched_today()


@pytest.mark.parametrize("day,runs", [("2026-12-23", 0), ("2026-12-22", 1), ("", 1)])
def test_the_restart_catch_up_goes_by_the_lists_day_not_the_files_time(box, monkeypatch, day, runs):
    ran = []
    store.STATUS["day"] = day
    monkeypatch.setattr(scheduler, "_universe_refresh_job", lambda: ran.append(1))
    monkeypatch.setattr(universe_refresh, "refreshed_today", lambda *a: True)       # what a fresh checkout answers
    monkeypatch.setattr(scheduler, "apply_corporate_actions_job", lambda *a, **k: None)
    monkeypatch.setattr(scheduler, "_daily_multi_mode_scan", lambda *a, **k: None)
    monkeypatch.setattr("threading.Thread", lambda target, **k: SimpleNamespace(start=target))
    monkeypatch.setattr(scheduler, "daily_enabled", lambda: True)
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a: True)
    monkeypatch.delenv("SB_DISABLE_CATCHUP", raising=False)
    monkeypatch.setattr(state.portfolio(), "rotation_report", {}); monkeypatch.setattr(state.portfolio(), "last_scan", None)
    monkeypatch.setattr(state.portfolio(), "decision_journal", []); monkeypatch.setattr(state.portfolio(), "save", lambda *a, **k: True)
    assert scheduler.catchup_scan_if_missed("test") is True
    assert len(ran) == runs


# ---- D12: an old key list is called old

@pytest.fixture
def keys(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "CACHE_DIR", tmp_path); monkeypatch.setattr(ui, "CACHE_FILE", tmp_path / "keys.csv")
    for name, v in (("_LOOKUP", None), ("_LOOKUP_BUILT_AT", 0.0), ("_LOOKUP_SOURCE", "none"), ("_COPY", {"at": None, "stale": False}), ("_OVERRIDES", {})):
        monkeypatch.setattr(ui, name, v)
    return SimpleNamespace(file=tmp_path / "keys.csv", text=b"instrument_key,tradingsymbol,instrument_type\nNSE_EQ|INE1,TCS,EQUITY\n")


def test_a_failed_download_names_the_day_of_the_copy_in_use(keys, monkeypatch):
    keys.file.write_bytes(keys.text)
    old = datetime(2026, 12, 20, 20, 0).timestamp()                                 # 21 Dec, 01:30 IST
    os.utime(keys.file, (old, old))
    monkeypatch.setattr(ui, "_download_csv", lambda: None)
    assert ui.get_lookup() == {"TCS.NS": "NSE_EQ|INE1"}
    assert ui.status()["lookup_source"] == "stale copy from 2026-12-21" and ui.status()["lookup_day"] == "2026-12-21"
    monkeypatch.setattr(ui, "_download_csv", lambda: keys.text)
    ui.get_lookup(force_refresh=True)
    assert ui.status()["lookup_source"] == "upstox_master" and ui.status()["lookup_day"] == ui._ist_day(time.time())


def test_a_recent_copy_is_not_called_stale(keys, monkeypatch):
    keys.file.write_bytes(keys.text)
    monkeypatch.setattr(ui, "_download_csv", lambda: 1 / 0)                         # never asked: the copy is within its day
    ui.get_lookup()
    assert ui.status()["lookup_source"] == "upstox_master" and ui.status()["lookup_day"]


def test_the_health_page_shows_both_lists(keys, monkeypatch):
    from web.main import app
    monkeypatch.setattr(store, "STATUS", {"day": "2026-12-23", "source": "database copy", "kept": True})
    monkeypatch.setattr(ui, "_LOOKUP", {"TCS.NS": "k"}); monkeypatch.setattr(ui, "_LOOKUP_SOURCE", "stale copy from 2026-12-21")
    monkeypatch.setattr(ui, "_COPY", {"at": datetime(2026, 12, 21, 5, 0).timestamp(), "stale": True})
    u = TestClient(app).get("/healthz").json()["universe"]
    assert (u["list_day"], u["list_source"]) == ("2026-12-23", "database copy")
    assert u["price_keys"] == {"source": "stale copy from 2026-12-21", "day": "2026-12-21", "count": 1}


# ---- D13: the weekly rebuild ranks stocks that still trade

def _doc(t, end="2026-12-22", vol=1e7):
    last = date.fromisoformat(end)
    return {"ticker": t, "candles": [[(last - timedelta(days=29 - i)).isoformat(), 100, 100, 100, 100.0, vol] for i in range(30)]}


LISTED = [f"L{i}.NS" for i in range(us.MIN_LISTED)]


def test_a_stock_that_stopped_trading_is_not_ranked():
    """The store reaches 22 Dec: 7 Dec is 15 days behind and still ranks, 6 Dec does not."""
    docs = [_doc("L1.NS"), _doc("L2.NS"), _doc("L3.NS"), _doc("L6.NS"), _doc("OLD.NS", "2026-12-06", 9e9), _doc("GONE.NS", vol=9e9), _doc("L4.NS", "2026-12-07")]
    res = us.select_liquid_universe(docs, target=9, listed=[*LISTED, "OLD.NS"])
    assert res["tickers"] == ["L1.NS", "L2.NS", "L3.NS", "L4.NS", "L6.NS"] and (res["skipped_unlisted"], res["skipped_old"]) == (1, 1)
    assert res["sample"] == 6 and res["judged"] == 5
    kept = us.select_liquid_universe(docs, target=1, listed=LISTED, always_include=["GONE.NS", "OLD.NS"])
    assert {"GONE.NS", "OLD.NS"} <= set(kept["tickers"])                            # a holding is never dropped


def test_a_late_store_a_wrong_date_or_a_broken_list_purges_nothing():
    late = [_doc(f"L{i}.NS", "2026-10-01") for i in range(5)]
    assert us.select_liquid_universe(late, target=9, listed=LISTED)["skipped_old"] == 0
    wrong = [*(_doc(f"L{i}.NS") for i in range(5)), _doc("L9.NS", "2036-12-22")]
    assert us.select_liquid_universe(wrong, target=9, listed=LISTED)["judged"] == 6
    for listed in ((), ["L1.NS"]):
        assert us.select_liquid_universe([_doc("X.NS")], target=9, listed=listed)["tickers"] == ["X.NS"]
    assert us.select_liquid_universe([], target=9, listed=LISTED)["tickers"] == []


def test_the_rebuild_passes_the_list_in_use(monkeypatch):
    monkeypatch.setattr(universes, "load_full_universe", lambda *a, **k: ["A.NS"])
    assert scheduler._listed_now() == {"A.NS"}
    monkeypatch.setattr(universes, "load_full_universe", lambda *a, **k: 1 / 0)
    assert scheduler._listed_now() == set()
    got = {}
    monkeypatch.setattr(scheduler, "_listed_now", lambda: {"A.NS"})
    monkeypatch.setattr(us, "select_liquid_universe", lambda docs, **k: got.update(k) or {"tickers": [], "sample": 0})
    monkeypatch.setattr(db, "is_connected", lambda: True); monkeypatch.setattr(db, "history_tails", lambda n: iter(()))
    monkeypatch.setattr(state.portfolio(), "save", lambda *a, **k: True); monkeypatch.setattr(state.portfolio(), "decision_journal", [])
    scheduler.refresh_liquid_universe("test")
    assert got["listed"] == {"A.NS"}


# ---- D16: holdings first when the option list is cut

def test_holdings_are_read_first_and_the_cut_is_said(monkeypatch):
    p = state.portfolio()
    asked = []
    monkeypatch.setattr(p, "positions", {t: _pos(ticker=t) for t in ("ZHELD.NS", "YNONE.NS", "XHELD.NS")})
    monkeypatch.setattr(p, "last_scan_picks", [{"ticker": "PICK2.NS"}, {"ticker": "PICK1.NS"}, {"ticker": "ZHELD.NS"}])
    monkeypatch.setattr(p, "option_chain", {"asof": "2026-12-22", "history": {"ZHELD.NS": [1]}, "skipped_no_fo": ["YNONE.NS"]})
    monkeypatch.setattr(p, "decision_journal", []); monkeypatch.setattr(p, "save", lambda *a, **k: True)
    monkeypatch.setattr(scheduler, "_watchlist_names", lambda p: {"WATCH.NS"})
    monkeypatch.setattr(universes, "OWNER_UNIVERSE_2026_08_20", ("AOWN.NS", "BOWN.NS"))
    monkeypatch.setattr(options_chain, "OPTION_CHAIN_MAX_TICKERS", 5)
    monkeypatch.setattr(state, "engine", lambda: SimpleNamespace(broker=SimpleNamespace(is_connected=lambda: True)))
    monkeypatch.setattr(ui, "to_instrument_keys", lambda names: {t: t for t in names})

    def snap(broker, tickers, key_of, today, pace_s=0):
        asked.append(tickers)
        return {"asof": today.isoformat(), "ts": "", "rows": {"^NSEI": {}}, "skipped_no_fo": [], "failed": []}
    monkeypatch.setattr(options_chain, "snapshot_universe", snap)
    scheduler.run_option_chain_snapshot("test")
    assert asked == [["ZHELD.NS", "XHELD.NS", "PICK2.NS", "PICK1.NS", "WATCH.NS"]]
    why = p.decision_journal[-1]["why"]
    assert "3 name(s) past the 5-name limit" in why and "holdings among them" not in why      # YNONE has no options to read
    monkeypatch.setattr(options_chain, "OPTION_CHAIN_MAX_TICKERS", 1)
    p.option_chain = {"asof": "2026-12-22", "history": {"ZHELD.NS": [1]}, "skipped_no_fo": []}
    scheduler.run_option_chain_snapshot("test")
    assert "holdings among them: XHELD, YNONE" in p.decision_journal[-1]["why"]


def test_the_scan_page_says_who_was_left_out(monkeypatch):
    from web import auth
    from web.main import app
    monkeypatch.setattr(auth, "current_user", lambda r: {"email": "o", "role": "owner", "name": "o"})
    batch = {"ts": "2026-12-23T11:00:00", "count": 5, "target": 5, "sample": 9, "judged": 5, "short_by": 0, "skipped_thin": 0, "skipped_illiquid": 0,
             "added": [], "dropped": [], "held_added": []}
    for extra, want in (({"skipped_unlisted": 3, "skipped_old": 2}, True), ({}, False)):
        monkeypatch.setattr(state.portfolio(), "universe_batch", {**batch, **extra})
        body = " ".join(TestClient(app).get("/scan").text.split())
        assert ("3 no longer on the tradeable list, 2 with no price for over two weeks" in body) is want
