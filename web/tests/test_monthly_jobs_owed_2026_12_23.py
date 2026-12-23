"""Rows D7 and D10 (23 Dec 2026): a monthly data job is done only when what it
fetched was saved, and a weekly step that was given up on stops at its next
checkpoint and records nothing."""
from __future__ import annotations

import threading
import time
from datetime import date

import pytest

from trading import data_refresh as dr
from trading.history_store import top_up_history
from web import db, scheduler, state
from web.tests.test_fundamentals_budget_2026_10_12 import _expected_symbols, _ledger_store

MONTH = date.today().isoformat()[:7]


@pytest.fixture
def ledger(monkeypatch):
    docs, _unset = _ledger_store(monkeypatch)
    monkeypatch.setattr(db, "is_connected", lambda: True)
    return docs.setdefault("data_refresh", {})


# ---- D7: the Nifty lists

@pytest.fixture
def lists(ledger, monkeypatch):
    box = {"fetched": {n: [{"Symbol": "A"}] * 50 for n in dr.CONSTITUENT_LISTS}, "refuse": set(), "saved": []}
    monkeypatch.setattr(dr, "fetch_constituents", lambda: dict(box["fetched"]))
    monkeypatch.setattr(db, "save_constituent_snapshot",
                        lambda month, name, rows: False if name in box["refuse"] else box["saved"].append(name) or True)
    return box


def _run_lists():
    p = state.portfolio(); n0 = len(p.decision_journal)
    scheduler._monthly_constituents_snapshot()
    return p.decision_journal[n0:]


def test_all_three_lists_saved_ends_the_month(ledger, lists):
    line = _run_lists()[-1]
    assert ledger["constituents_month"] == MONTH and "OWED" not in line["why"]
    assert _run_lists() == [] and len(lists["saved"]) == 3


@pytest.mark.parametrize("how", ["not received", "not saved"])
def test_a_missing_list_keeps_the_month_open_and_only_it_is_saved_next_time(ledger, lists, how):
    last = dr.CONSTITUENT_LISTS[-1]
    if how == "not received":
        lists["fetched"].pop(last)
    else:
        lists["refuse"].add(last)
    line = _run_lists()[-1]
    assert "constituents_month" not in ledger
    assert ledger["constituents_saved"] == {"month": MONTH, "lists": sorted(dr.CONSTITUENT_LISTS[:-1])}
    assert "STILL OWED this month: " + last.replace("ind_", "").replace("list", "") in line["why"]
    lists["fetched"][last] = [{"Symbol": "A"}] * 50
    lists["refuse"].clear(); lists["saved"].clear()
    _run_lists()
    assert lists["saved"] == [last] and ledger["constituents_month"] == MONTH


def test_last_months_saved_lists_do_not_count(ledger, lists):
    ledger["constituents_saved"] = {"month": "2020-01", "lists": list(dr.CONSTITUENT_LISTS)}
    _run_lists()
    assert len(lists["saved"]) == 3 and ledger["constituents_month"] == MONTH


# ---- D7: the company figures

def _answer(syms, **k):
    return {"rows": [{"symbol": s, "field": "annualNetIncome", "as_of": "2026-03-31", "value": 1.0} for s in syms],
            "n_ok": len(syms), "attempted": list(syms), "remaining": [], "elapsed_s": 1.0, "stopped": None}


@pytest.fixture
def figures(ledger, monkeypatch):
    box = {"take": lambda rows: len(rows), "asked": []}

    def ask(syms, **k):
        box["asked"].append(list(syms))
        if len(box["asked"]) > 40:
            pytest.fail("it goes on asking for ever")
        return _answer(syms)
    monkeypatch.setattr(dr, "fetch_fundamentals_budgeted", ask)
    monkeypatch.setattr(db, "save_fundamentals_rows", lambda rows: box["take"](rows))
    monkeypatch.setattr(scheduler, "FUNDAMENTALS_BATCH", 20)
    return box


def test_a_batch_the_database_did_not_take_whole_is_owed_and_resumed(ledger, figures):
    names = _expected_symbols()
    assert len(names) > 40
    calls = []
    figures["take"] = lambda rows: calls.append(1) or (len(rows) if len(calls) == 1 else len(rows) - 1)
    p = state.portfolio(); n0 = len(p.decision_journal)
    scheduler._monthly_fundamentals_refresh()
    why = p.decision_journal[n0:][-1]["why"]
    assert "did not take the rows of 40 name(s)" in why and "STOPPED with" in why and "time budget" not in why
    assert "fundamentals_month" not in ledger
    assert ledger["fundamentals_done"]["symbols"] == sorted(names[:20])            # only the batch that landed
    assert ledger["fundamentals_remaining"] == len(names) - 20                     # > 0 brings the block back tomorrow
    assert len(figures["asked"]) == 3                                              # two refusals in a row end the run
    figures["take"], figures["asked"][:] = (lambda rows: len(rows)), []
    scheduler._monthly_fundamentals_refresh()
    assert sorted(s for b in figures["asked"] for s in b) == sorted(names[20:])
    assert ledger["fundamentals_month"] == MONTH


def test_one_refused_batch_does_not_hold_up_the_others(ledger, figures):
    names = _expected_symbols(); calls = []
    figures["take"] = lambda rows: calls.append(1) or (0 if len(calls) == 2 else len(rows))
    scheduler._monthly_fundamentals_refresh()
    assert sorted(s for b in figures["asked"] for s in b) == sorted(names)
    assert "fundamentals_month" not in ledger and ledger["fundamentals_remaining"] == 20
    assert sorted(set(names) - set(ledger["fundamentals_done"]["symbols"])) == sorted(names[20:40])


def test_two_refusals_that_are_not_in_a_row_do_not_end_the_run(ledger, figures):
    names = _expected_symbols(); calls = []
    figures["take"] = lambda rows: calls.append(1) or (0 if len(calls) in (2, 4) else len(rows))
    scheduler._monthly_fundamentals_refresh()
    assert sum(len(b) for b in figures["asked"]) == len(names) and ledger["fundamentals_remaining"] == 40


def test_a_row_that_is_never_written_is_not_owed(ledger, figures, monkeypatch):
    """The save skips a row without a date; counting it as refused would keep
    the month open for good."""
    monkeypatch.setattr(dr, "fetch_fundamentals_budgeted", lambda syms, **k: {
        **_answer(syms), "rows": _answer(syms)["rows"] + [{"symbol": "X", "field": "f", "as_of": None}]})
    figures["take"] = lambda rows: sum(bool(r["as_of"]) for r in rows)
    scheduler._monthly_fundamentals_refresh()
    assert ledger["fundamentals_month"] == MONTH


# ---- D10: a step that was given up on

def _abandon(fn, cap=0.05):
    """Run `fn` as a weekly step with a tiny cap; returns (journal, worker)."""
    said, before = [], set(threading.enumerate())
    import os
    os.environ["SB_WEEKLY_STEP_TIMEOUT_S"] = str(cap)
    try:
        ok = scheduler._run_weekly_step("test step", fn, lambda a, w: said.append((a, w)))
    finally:
        os.environ.pop("SB_WEEKLY_STEP_TIMEOUT_S")
    worker = next((t for t in threading.enumerate() if t not in before and t.name == "weekly:test step"), None)
    return ok, said, worker


def test_the_abandoned_step_learns_it_and_nobody_else_does():
    seen, go = [], threading.Event()

    def step():
        seen.append(scheduler.weekly_step_abandoned())
        go.wait(5)
        seen.append(scheduler.weekly_step_abandoned())
    ok, said, worker = _abandon(step)
    assert ok is False and said[0][0] == "DATA_REFRESH_STEP_TIMEOUT"
    assert scheduler.weekly_step_abandoned() is False                               # the block's own thread
    others = []
    assert scheduler._run_weekly_step("next", lambda: others.append(scheduler.weekly_step_abandoned()), lambda *a: None)
    go.set(); worker.join(5)
    assert seen == [False, True] and others == [False]


def test_an_abandoned_figures_run_records_no_completion(ledger, figures, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(dr, "fetch_fundamentals_budgeted", lambda syms, **k: go.wait(5) and _answer(syms))
    wrote = []
    figures["take"] = lambda rows: wrote.append(1) or len(rows)
    _ok, _said, worker = _abandon(scheduler._monthly_fundamentals_refresh)
    go.set(); worker.join(5)
    assert not wrote and "fundamentals_month" not in ledger and "fundamentals_done" not in ledger


def test_an_abandoned_lists_run_records_no_completion(ledger, lists, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(dr, "fetch_constituents", lambda: go.wait(5) and dict(lists["fetched"]))
    _ok, _said, worker = _abandon(scheduler._monthly_constituents_snapshot)
    go.set(); worker.join(5)
    assert not lists["saved"] and "constituents_month" not in ledger and "constituents_saved" not in ledger


def test_an_abandoned_universe_rebuild_never_replaces_the_list(ledger, monkeypatch):
    cfg, go = state.cfg(), threading.Event()
    before, wrote = tuple(cfg.custom_universe or ()), []
    monkeypatch.setattr("trading.universe_select.select_liquid_universe",
                        lambda *a, **k: go.wait(5) and {"tickers": ["LATE.NS"], "sample": 1, "judged": 1, "short_by": 0,
                                                        "skipped_thin": 0, "skipped_illiquid": 0, "held_added": []})
    monkeypatch.setattr(db, "save_settings", lambda *a, **k: wrote.append(a) or True)
    _ok, _said, worker = _abandon(lambda: scheduler.refresh_liquid_universe("weekly"))
    if worker is not None:
        go.set(); worker.join(5)
    assert tuple(cfg.custom_universe or ()) == before
    assert not [w for w in wrote if "custom_universe" in w[0]]


def test_an_abandoned_archive_run_stops_between_days(ledger, monkeypatch):
    go, asked, stored = threading.Event(), [], []
    monkeypatch.setattr(db, "latest_delivery_day", lambda: None); monkeypatch.setattr(db, "latest_pwoi_day", lambda: None)
    monkeypatch.setattr(scheduler, "_archive_days_to_fetch", lambda last, today=None, cap=0: ["a", "b", "c"])
    monkeypatch.setattr(dr, "fetch_delivery_day", lambda day: asked.append(day) or go.wait(5) and {"date": day, "rows": {"A": [1, 1]}})
    monkeypatch.setattr(dr, "fetch_participant_oi_day", lambda day: asked.append(day))
    monkeypatch.setattr(db, "save_delivery_days", lambda docs: stored.extend(d["date"] for d in docs) or len(docs))
    p = state.portfolio(); n0 = len(p.decision_journal)
    _ok, _said, worker = _abandon(scheduler._weekly_nse_archives_refresh)
    go.set(); worker.join(5)
    assert asked == ["a"] and stored == ["a"]                       # a slow archive still moves on, a day at a time
    assert not [x for x in p.decision_journal[n0:] if x["action"] == "DATA_REFRESH_ARCHIVES"]


def test_the_price_pull_stops_at_the_next_stock_and_keeps_what_it_saved(monkeypatch):
    import pandas as pd
    frame = pd.DataFrame({"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 1.0, "Volume": 1}, index=pd.bdate_range(end="2026-12-22", periods=300))
    monkeypatch.setattr("trading.history_store.download_ticker_history", lambda *a, **k: frame)
    saved = []
    out = top_up_history(None, {"A.NS": "a", "B.NS": "b", "C.NS": "c"}, load_doc=lambda t: None,
                         save_doc=saved.append, today=date(2026, 12, 23), should_stop=lambda: len(saved) >= 1)
    assert len(saved) == 1 and out["remaining"] == 2 and out["stopped"] == "abandoned"
    out = top_up_history(None, {"A.NS": "a"}, load_doc=lambda t: None, save_doc=saved.append, today=date(2026, 12, 23))
    assert out["remaining"] == 0 and len(saved) == 2


def test_an_abandoned_pull_does_not_say_it_is_complete(ledger, monkeypatch):
    go, said = threading.Event(), []
    monkeypatch.setattr("trading.history_store.top_up_history", lambda *a, **k: go.wait(5) and {
        "ok": 1, "skipped_fresh": 0, "failed": 0, "total": 1, "elapsed_s": 1, "remaining": 0, "stopped": ""})
    monkeypatch.setattr("trading.brokers.upstox_instruments.to_instrument_keys", lambda names: {})
    monkeypatch.setattr(db, "list_history_meta", lambda: [])
    _ok, _s, worker = _abandon(lambda: scheduler._do_weekly_pull(state.engine(), None, lambda a, w: said.append(a)))
    go.set(); worker.join(5)
    assert said == []


# ---- review of 23 Dec

def test_an_outage_that_refuses_the_note_too_still_brings_the_block_back(ledger, figures, monkeypatch):
    """The database refuses the figures and, at the same moment, the count of
    the names still owed; it is back when the block ends."""
    real, down = db.save_settings, {"on": True}
    monkeypatch.setattr(db, "save_settings", lambda d, doc_id="default": False if down["on"] else (real(d, doc_id=doc_id), True)[1])
    monkeypatch.setattr(scheduler, "_FUNDAMENTALS_UNSAVED", {})
    figures["take"] = lambda rows: 0
    p = state.portfolio(); n0 = len(p.decision_journal)
    scheduler._monthly_fundamentals_refresh()
    assert "did not take this note either" in p.decision_journal[n0:][-1]["why"] and "fundamentals_remaining" not in ledger
    down["on"] = False
    scheduler._mark_weekly_block_done(0)
    assert ledger["fundamentals_remaining"] == len(_expected_symbols()) and not scheduler._FUNDAMENTALS_UNSAVED
    due, why = scheduler.weekly_block_due(date.today())
    assert due is True and "still owes" in why and "time budget" not in why


def test_an_old_unsaved_count_never_overwrites_a_newer_one(ledger, monkeypatch):
    monkeypatch.setattr(scheduler, "_FUNDAMENTALS_UNSAVED", {"left": 9})
    assert scheduler._save_fundamentals_left(db, 0)
    scheduler._mark_weekly_block_done(0)
    assert ledger["fundamentals_remaining"] == 0


def test_a_name_the_source_had_nothing_for_is_not_owed(ledger, figures, monkeypatch):
    names = _expected_symbols()
    silent = set(names[:20])
    monkeypatch.setattr(dr, "fetch_fundamentals_budgeted", lambda syms, **k: {
        **_answer(syms), "rows": [r for r in _answer(syms)["rows"] if r["symbol"] not in silent]})
    calls = []
    figures["take"] = lambda rows: calls.append(1) or len(rows) - (len(calls) == 1)
    p = state.portfolio(); n0 = len(p.decision_journal)
    scheduler._monthly_fundamentals_refresh()
    assert "did not take the rows of 20 name(s)" in p.decision_journal[n0:][-1]["why"]
    assert ledger["fundamentals_remaining"] == 20 and silent <= set(ledger["fundamentals_done"]["symbols"])


def test_the_owed_list_is_named_when_only_it_is_missing(ledger, lists):
    last = dr.CONSTITUENT_LISTS[-1]
    lists["fetched"].pop(last)
    _run_lists()
    why = _run_lists()[-1]["why"]                                   # the two others answered well again
    assert "Still owed this month: " + last.replace("ind_", "").replace("list", "") in why and "returned nothing usable for what is missing" in why


def test_an_abandoned_rebuild_that_ends_empty_says_nothing(ledger, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr("trading.universe_select.select_liquid_universe", lambda *a, **k: go.wait(5) and {"tickers": [], "sample": 0})
    p = state.portfolio(); n0 = len(p.decision_journal)
    _ok, _said, worker = _abandon(lambda: scheduler.refresh_liquid_universe("weekly"))
    go.set(); worker.join(5)
    assert not [x for x in p.decision_journal[n0:] if x["action"] == "UNIVERSE_BATCH_FAILED"]
