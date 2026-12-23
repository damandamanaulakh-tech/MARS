"""Row S30 (owner 2026-12-21, "10 min scan, 25 min top-up"): one morning
top-up stops after 25 minutes. When it runs inside the 09:20 job it holds
the rotation lock and the 30-minute exit check counts as covered, so an
unbounded run on a bad network kept exits off for as long as it took.

A run that stops still counts as the day's top-up (09:20 does not start
another 25 minutes); held names go first, then the study panel, then the names
the last run left out, and the names not reached are named in the journal next
time. No refused or partial run marks anything it did not do."""
from __future__ import annotations

import time
from datetime import date

import pandas as pd
import pytest

from web import scheduler, state


class _Settings:
    def __init__(self, doc=None):
        self.doc = dict(doc or {})
        self.saves = []

    def load(self, doc_id="default"):
        return dict(self.doc) if doc_id == "data_refresh" else {}

    def save(self, d, doc_id="default"):
        if doc_id == "data_refresh":
            self.saves.append(dict(d))
            self.doc.update(d)


@pytest.fixture()
def wired(monkeypatch):
    from web import db
    from trading import data as trading_data
    st = _Settings()
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_settings", st.load)
    monkeypatch.setattr(db, "save_settings", st.save)
    monkeypatch.setattr(db, "save_portfolio", lambda doc: True)
    monkeypatch.setattr("trading.brokers.upstox_instruments.to_instrument_keys",
                        lambda names: {t: f"KEY|{t}" for t in names})
    monkeypatch.setattr("trading.breadth.study_panel", lambda: ["PANEL.NS"])
    p = state.engine().portfolio
    monkeypatch.setattr(p, "positions", {"ZHELD.NS": object(), "AHELD.NS": object()})
    monkeypatch.setattr(p, "decision_journal", list(p.decision_journal))
    monkeypatch.setattr(p, "save", lambda *a, **k: True)
    old_hist = trading_data.history_broker()
    trading_data.set_history_broker(object())
    cfg = state.cfg()
    old = cfg.custom_universe
    cfg.custom_universe = ("TCS.NS", "INFY.NS", "BEL.NS")
    seen = {}

    def install(result):
        def fake_topup(broker, keys, load_doc, save_doc, today, fresh_within_days=4, **kw):
            seen["keys"] = list(keys)
            seen["kw"] = kw
            return dict(result)
        monkeypatch.setattr("trading.history_store.top_up_history", fake_topup)
    try:
        yield st, seen, install, p
    finally:
        cfg.custom_universe = old
        trading_data.set_history_broker(old_hist)


def _rows(p, action):
    return [r for r in p.decision_journal if r.get("action") == action]


def test_the_top_up_runs_with_the_owners_25_minute_limit(wired):
    st, seen, install, p = wired
    install({"ok": 6, "skipped_fresh": 0, "failed": 0, "total": 6,
             "remaining": 0, "stopped": "", "remaining_tickers": []})
    assert scheduler.DAILY_TOPUP_LIMIT_S == 1500.0
    assert scheduler._daily_universe_topup() is True
    assert seen["kw"]["time_budget_s"] == 1500.0
    assert st.doc[scheduler.DAILY_TOPUP_CARRY_KEY] == []      # nothing carried
    assert _rows(p, "DATA_REFRESH_DAILY") == []                 # a clean run journals nothing


def test_held_names_go_first_then_the_last_runs_leftovers(wired):
    st, seen, install, p = wired
    st.doc[scheduler.DAILY_TOPUP_CARRY_KEY] = ["TCS.NS", "SOLD.NS", "BEL.NS"]
    install({"ok": 0, "skipped_fresh": 0, "failed": 0, "total": 6, "remaining": 0,
             "stopped": "", "remaining_tickers": []})
    scheduler._daily_universe_topup()
    # held (sorted), then the study panel, then the carry still in scope (SOLD.NS
    # has left it), then the rest sorted
    assert seen["keys"] == ["AHELD.NS", "ZHELD.NS", "PANEL.NS", "TCS.NS", "BEL.NS",
                            "INFY.NS"]


def test_a_held_name_cut_one_morning_goes_first_the_next(wired):
    """Review 1: a cut HELD name went back to its alphabetical place among
    the held names and was cut again every morning."""
    st, seen, install, p = wired
    st.doc[scheduler.DAILY_TOPUP_CARRY_KEY] = ["ZHELD.NS", "INFY.NS"]
    install({"ok": 0, "skipped_fresh": 0, "failed": 0, "total": 6, "remaining": 0,
             "stopped": "", "remaining_tickers": []})
    scheduler._daily_universe_topup()
    assert seen["keys"] == ["ZHELD.NS", "AHELD.NS", "PANEL.NS", "INFY.NS", "BEL.NS",
                            "TCS.NS"]


def test_a_stopped_run_names_who_it_left_and_counts_as_done(wired):
    st, seen, install, p = wired
    left = [f"N{i}.NS" for i in range(35)]
    install({"ok": 900, "skipped_fresh": 0, "failed": 2, "total": 937,
             "remaining": 35, "stopped": "time_budget", "remaining_tickers": left})
    assert scheduler._daily_universe_topup() is True             # the day's top-up is done
    assert st.doc[scheduler.DAILY_TOPUP_CARRY_KEY] == left       # they go first next time
    rows = _rows(p, "DATA_REFRESH_DAILY")
    assert len(rows) == 1
    r = rows[0]
    assert r["stopped"] == "time_limit" and r["not_refreshed"] == 35
    assert r["names"] == [f"N{i}" for i in range(30)]
    assert "25-minute limit" in r["why"] and "and 5 more" in r["why"]
    assert "2 FAILED of 937" in r["why"]
    # review 2: a cut name that is not held comes after the held names and the
    # study panel - the line no longer says it goes first
    assert "the held ones among them go first" in r["why"]                    # review 3
    assert "the rest come right after the held names and the breadth gate's study panel" in r["why"]
    assert "They go first at the next top-up" not in r["why"]               # the old blanket claim
    # critic: a name cut twice, or one just added, is not 'a day older'
    assert "a day or more older, or nothing for a name just added" in r["why"]


def test_a_stop_with_no_failures_is_still_journaled(wired):
    st, seen, install, p = wired
    install({"ok": 5, "skipped_fresh": 0, "failed": 0, "total": 7,
             "remaining": 2, "stopped": "time_budget", "remaining_tickers": ["X.NS", "Y.NS"]})
    scheduler._daily_universe_topup()
    rows = _rows(p, "DATA_REFRESH_DAILY")
    assert len(rows) == 1 and rows[0]["names"] == ["X", "Y"]
    assert "0 FAILED of 7" in rows[0]["why"] and "STOPPED" in rows[0]["why"]


def test_a_fetch_cap_stop_is_not_called_a_time_limit(wired):
    st, seen, install, p = wired
    install({"ok": 1, "skipped_fresh": 0, "failed": 0, "total": 3,
             "remaining": 2, "stopped": "fetch_cap", "remaining_tickers": ["A.NS", "B.NS"]})
    scheduler._daily_universe_topup()
    assert st.doc[scheduler.DAILY_TOPUP_CARRY_KEY] == ["A.NS", "B.NS"]
    assert _rows(p, "DATA_REFRESH_DAILY") == []


def test_an_older_summary_without_the_new_keys_still_works(wired):
    st, seen, install, p = wired
    install({"ok": 3, "skipped_fresh": 0, "failed": 1, "total": 4})
    assert scheduler._daily_universe_topup() is True
    assert st.doc[scheduler.DAILY_TOPUP_CARRY_KEY] == []
    assert "1 FAILED of 4" in _rows(p, "DATA_REFRESH_DAILY")[0]["why"]


def test_an_unreadable_carry_never_stops_the_run(wired, monkeypatch):
    st, seen, install, p = wired
    from web import db

    def boom(doc_id="default"):
        raise RuntimeError("settings read refused")
    monkeypatch.setattr(db, "load_settings", boom)
    install({"ok": 6, "skipped_fresh": 0, "failed": 0, "total": 6, "remaining": 0,
             "stopped": "", "remaining_tickers": []})
    assert scheduler._daily_universe_topup() is True
    assert seen["keys"][:2] == ["AHELD.NS", "ZHELD.NS"]


def test_0920_does_not_start_a_second_25_minutes_after_a_stopped_0830(wired, monkeypatch):
    st, seen, install, p = wired
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a: True)
    install({"ok": 9, "skipped_fresh": 0, "failed": 0, "total": 20, "remaining": 11,
             "stopped": "time_budget", "remaining_tickers": [f"L{i}.NS" for i in range(11)]})
    calls = []
    real = scheduler._daily_universe_topup
    monkeypatch.setattr(scheduler, "_daily_universe_topup", lambda **k: calls.append(1) or real())
    scheduler._morning_topup_job()                                # 08:30 stops at the limit
    assert st.doc[scheduler.DAILY_TOPUP_KEY] == date.today().isoformat()
    scheduler._topup_once_today("09:20")
    assert calls == [1]


# ---------- top_up_history names the tickers a bounded run did not reach ----------

class _Broker:
    def __init__(self, clock):
        self.clock = clock


def test_top_up_history_lists_the_names_it_did_not_reach(monkeypatch):
    from trading import history_store as hs
    clock = {"t": 0.0}
    monkeypatch.setattr(time, "monotonic", lambda: clock["t"])

    def fake_download(broker, key, years, today, **kw):
        clock["t"] += 400.0                                       # 400 s a name
        idx = pd.bdate_range(end=pd.Timestamp(today), periods=3)
        return pd.DataFrame({"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 1.0,
                             "Volume": 1.0}, index=idx)
    monkeypatch.setattr(hs, "download_ticker_history", fake_download)
    saved = []
    keys = {f"T{i}.NS": f"KEY|T{i}" for i in range(6)}
    out = hs.top_up_history(object(), keys, load_doc=lambda t: None,
                            save_doc=lambda doc: saved.append(doc["ticker"]),
                            today=date.today(), fresh_within_days=1, time_budget_s=1500)
    # names start at t=0, 400, 800, 1200; the 5th would start at 1600
    assert out["stopped"] == "time_budget" and out["remaining"] == 2
    assert out["remaining_tickers"] == ["T4.NS", "T5.NS"]
    assert saved == ["T0.NS", "T1.NS", "T2.NS", "T3.NS"]
    unbounded = hs.top_up_history(object(), keys, load_doc=lambda t: None,
                                  save_doc=lambda doc: None, today=date.today(),
                                  fresh_within_days=1)
    assert unbounded["remaining_tickers"] == [] and unbounded["stopped"] == ""
