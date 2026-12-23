"""Row S29 (VAL-17): when the two-year list of splits is read, stored and shown."""
from __future__ import annotations

import ast
import inspect
from datetime import date, timedelta
from pathlib import Path

import pytest

from trading import corporate_actions as tca
from web import db, scheduler, state, valuation_exit_feed as feed

TODAY = date.fromisoformat(scheduler._ist_today_iso())


def _snap(day=TODAY, n=1):
    return {"schema": 1, "day": day.isoformat(), "from": "2024-01-01", "at": "", "rows": [
        {"symbol": f"S{i}", "ex_date": "2026-06-04", "kind": "bonus", "ratio": 2.0, "subject": "Bonus 1:1"} for i in range(n)]}


@pytest.fixture
def asks(monkeypatch):
    box = {"n": 0, "answer": _snap(), "saved": []}

    def fetch(day):
        box["n"] += 1
        return box["answer"]
    monkeypatch.setattr(tca, "fetch_share_log", fetch)
    monkeypatch.setattr(db, "save_share_log", lambda s: box["saved"].append(s) or True)
    monkeypatch.setattr(scheduler, "_ca_window_ask", lambda *a, **k: True)
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a, **k: True)
    return box


def test_it_is_read_when_missing_or_old_and_every_evening(asks):
    assert scheduler._share_log_refresh("start-up") is True and asks["n"] == 1 and asks["saved"]
    scheduler._ca_window_tick()
    assert asks["n"] == 1                                             # a day old at most: no second call
    scheduler._ca_window_evening()
    assert asks["n"] == 2
    tca._SHARE_LOG["day"] = (TODAY - timedelta(days=2)).isoformat()
    scheduler._ca_window_tick()
    assert asks["n"] == 3


def test_a_refusal_keeps_what_is_held_and_a_fault_never_escapes(asks, monkeypatch):
    scheduler._share_log_refresh("start-up")
    asks["answer"] = None
    assert scheduler._share_log_refresh("evening", force=True) is False
    assert tca.share_log_info()["rows"] == 1

    def boom(day):
        raise RuntimeError("x")
    assert scheduler._share_log_refresh("evening", fetch=boom, force=True) is False
    assert scheduler._SHARE_LOG_LOCK.acquire(blocking=False)
    try:
        assert scheduler._share_log_refresh("evening", force=True) is False       # one at a time
    finally:
        scheduler._SHARE_LOG_LOCK.release()


def test_it_is_scheduled_after_start_up_and_never_called_by_a_scan_or_exit_pass():
    tree = ast.parse(Path(scheduler.__file__).read_text())
    callers = {fn.name for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)
               for n in ast.walk(fn) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_share_log_refresh"}
    assert callers == {"_ca_window_tick", "_ca_window_evening"}
    ids = [k.value.value for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "add_job"
           for k in n.keywords if k.arg == "id" and isinstance(k.value, ast.Constant)]
    assert "share_log_startup" in ids


class _Settings:
    def __init__(self): self.docs = {}
    def replace_one(self, q, doc, upsert=False):
        self.docs[q["_id"]] = dict(doc)
        return type("R", (), {"acknowledged": True})()
    def find_one(self, q): return dict(self.docs[q["_id"]]) if q["_id"] in self.docs else None


def test_one_document_replaced_whole_and_read_back_at_start_up(monkeypatch):
    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "_DB", type("D", (), {"settings": _Settings()})())
    assert db.load_share_log() is None
    assert db.save_share_log(_snap(n=3)) and db.save_share_log(_snap(n=1))
    back = db.load_share_log()
    assert len(back["rows"]) == 1 and "_id" not in back and tca.set_share_log(back)
    monkeypatch.setattr(db, "_CONNECTED", False)
    assert db.save_share_log(_snap()) is False and db.load_share_log() is None
    calls = [ast.unparse(n) for n in ast.walk(ast.parse(inspect.getsource(state))) if isinstance(n, ast.Call)]
    assert "_tca.set_share_log(db.load_share_log())" in calls


def test_the_health_page_shows_the_day_and_count(asks):
    assert scheduler.ca_window_status()["share_log"] == {"day": None, "from": None, "rows": 0}
    scheduler._share_log_refresh("start-up")
    assert scheduler.ca_window_status()["share_log"] == {"day": TODAY.isoformat(), "from": "2024-01-01", "rows": 1}


@pytest.mark.parametrize("snapshot,year", [({"period_end": "2026-03-31"}, "2026-03-31"), ({"period_end": None}, ""), ({}, ""), (None, "")])
def test_a_record_carries_the_year_its_figures_come_from(snapshot, year):
    rec = feed.record_from_row("TCS.NS", {"snapshot": snapshot, "range": {}, "verdict": {}}, None, None, state.cfg())
    assert rec["statement_period_end"] == year


# ---- review of 23 Dec: peers

@pytest.fixture
def peers(monkeypatch):
    from trading.valuation import pipeline
    from web import valuation_chain_view as cv
    base = [{"ticker": f"P{i}.NS", "method": "ev", "period_end": "2026-03-31", "basic_eps": 1.0, "shares_outstanding": 1.0,
             "ebitda": 1.0, "revenue": 1.0, "total_debt": 0.0, "cash": 0.0, "equity": 1.0} for i in range(3)]
    monkeypatch.setattr(cv, "_PEER_CACHE", {"day": None, "by_method": {}, "base": None, "built": None, "sig": None, "source": ""})
    monkeypatch.setattr(cv, "_peer_prices", lambda: {"P0.NS": 10.0, "P1.NS": 20.0, "P2.NS": 90.0})
    monkeypatch.setattr(cv, "peer_base", lambda prices=None: (base, "2026-12-23", "built"))
    monkeypatch.setattr(tca, "_WINDOW", {})
    monkeypatch.setattr(tca, "_SHARE_LOG", {})
    return cv


def _log_with(*syms):
    return {"schema": 1, "day": TODAY.isoformat(), "from": "2024-01-01", "rows": [
        {"symbol": s, "ex_date": "2026-06-04", "kind": "bonus", "ratio": 2.0, "subject": "Bonus 1:1"} for s in syms]}


def test_a_split_peer_leaves_the_median_as_soon_as_the_list_is_read(peers, monkeypatch):
    got = peers.peer_multiples("ev")
    assert got["n"] == 3 and got["pe_median"] == 20.0 and "left out" not in got["source"]        # list not read: nobody is left out
    monkeypatch.setattr(tca, "_SHARE_LOG", _log_with("P2"))
    got = peers.peer_multiples("ev")
    assert got["n"] == 2 and got["pe_median"] == 15.0 and "left out, split or bonus since their statements: P2" in got["source"]


def test_the_chain_is_handed_the_same_rule():
    from web import valuation_chain_view as cv
    src = inspect.getsource(cv.row_for) if "left_out" in inspect.getsource(cv.row_for) else inspect.getsource(cv)
    assert '"left_out": _shares_changed' in src and "left_out" in cv._evaluate_kwargs()


def test_a_fault_in_the_lookup_leaves_nobody_out(peers, monkeypatch):
    monkeypatch.setattr(tca, "share_actions_between", lambda *a: 1 / 0)
    assert peers._shares_changed("P1.NS", "2026-03-31") == "" and peers._shares_changed("P1.NS", None) == ""
