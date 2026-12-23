"""Row S7 part 1 (EXR-01): when NSE's market-wide list is asked, what happens
while NSE is silent, and that a split it announces reaches a holding whose own
ask failed - before the stop is checked."""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from trading import corporate_actions as tca
from web import db, health_stats, scheduler, state
from web.tests.test_corporate_actions_jobs_review_2026_10_21 import _mine, _pos, held  # noqa: F401  (fixture)

TODAY = date.fromisoformat(scheduler._ist_today_iso())
SPLIT = "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 5/- Per Share"


def _row(symbol="BLSE", ex=TODAY, subject=SPLIT):
    return {"symbol": symbol, "exDate": ex.strftime("%d-%b-%Y"), "subject": subject, "isin": "INE0NLT01010"}


def _snap(rows=None, day=TODAY):
    return tca.fetch_nse_window(day, get=lambda url: rows if rows is not None else [_row()])


@pytest.fixture
def nse(monkeypatch):
    """What NSE answers, by kind of question; every question is counted."""
    box = {"window": [_row()], "name": [], "asked": []}

    def get(url, timeout=None):
        kind = "window" if "from_date=" in url else "name"
        box["asked"].append(kind)
        return box[kind]
    monkeypatch.setattr(tca, "_nse_get", get)
    monkeypatch.setattr(db, "save_corporate_actions", lambda rows: 0)
    monkeypatch.setattr(db, "save_ca_window", lambda snap: box.setdefault("saved", []).append(snap) or True)
    monkeypatch.setattr(scheduler, "_refetch_history", lambda *a, **k: True)
    monkeypatch.setenv("SB_CA_FETCH_ON_APPLY", "1")
    return box


def _again():
    scheduler._CA_WINDOW_LAST.pop("at", None)       # four minutes have passed


# ---- the fault itself

def test_a_split_reaches_a_holding_whose_own_ask_failed(held, nse, monkeypatch):
    """BLSE, 6 Oct 2026: no row on record, the halved price met the old stop."""
    p, pos = held
    pos.entry_date = datetime.utcnow() - timedelta(days=9)
    nse["name"] = None                              # the per-name ask is refused
    monkeypatch.setattr("trading.corporate_actions.pending_for_position",
                        lambda pos, acts, today, *a, **k: [c for c in acts if c["ex_date"] == TODAY.isoformat()])
    scheduler.apply_corporate_actions_job("09:20", today=TODAY)
    rows = tca.actions_for_many([pos.ticker])["BLSE"]
    assert [(r["ratio"], r["ex_date"]) for r in rows if r["ex_date"] == TODAY.isoformat()] == [(2.0, TODAY.isoformat())]
    assert pos.qty == 200 and pos.entry_price == pytest.approx(160.08) and pos.stop_price == pytest.approx(152.08, abs=0.01)
    assert not p.trades


def test_the_list_is_asked_before_the_names_and_once(held, nse):
    scheduler.apply_corporate_actions_job("09:20", today=TODAY)
    assert nse["asked"] == ["window", "name"]
    _again()
    scheduler.apply_corporate_actions_job("session", today=TODAY)
    assert nse["asked"] == ["window", "name"]                       # today's list is held: nothing more is asked
    assert nse["saved"][0]["day"] == TODAY.isoformat()


def test_a_silent_nse_is_asked_again_before_each_exit_check_with_one_call(held, nse):
    p, _ = held
    n0 = len(p.decision_journal)
    nse["window"] = nse["name"] = None
    scheduler.apply_corporate_actions_job("09:20", today=TODAY)
    assert nse["asked"] == ["window", "name"]
    scheduler.apply_corporate_actions_job("session", today=TODAY)
    assert nse["asked"] == ["window", "name"]                       # not within four minutes
    _again()
    scheduler.apply_corporate_actions_job("session", today=TODAY)
    assert nse["asked"] == ["window", "name", "window"]             # never the per-name loop again
    said = _mine(p, n0, "CORPORATE_ACTIONS_NOT_READ_TODAY")
    assert len(said) == 1 and "no earlier list is held" in said[0]["why"]
    assert scheduler.ca_window_status()["failed_since"] and scheduler.ca_window_status()["read_today"] is False
    nse["window"] = [_row()]
    _again()
    scheduler.apply_corporate_actions_job("session", today=TODAY)
    status = scheduler.ca_window_status()
    assert status["read_today"] is True and status["failed_since"] is None and status["rows"] == 1


def test_yesterdays_list_is_used_and_named_while_nse_is_silent(held, nse):
    p, pos = held
    n0 = len(p.decision_journal)
    assert tca.set_window(_snap(day=TODAY - timedelta(days=1)))
    nse["window"] = nse["name"] = None
    scheduler.apply_corporate_actions_job("09:20", today=TODAY)
    said = _mine(p, n0, "CORPORATE_ACTIONS_NOT_READ_TODAY")
    assert len(said) == 1 and said[0]["last_read"] == (TODAY - timedelta(days=1)).isoformat()
    assert f"the list of {(TODAY - timedelta(days=1)).isoformat()} is used" in said[0]["why"]
    assert any(r["ex_date"] == TODAY.isoformat() for r in tca.actions_for_many([pos.ticker])["BLSE"])


def test_nothing_is_said_when_every_holding_answered_on_its_own(held, nse):
    p, _ = held
    n0 = len(p.decision_journal)
    nse["window"], nse["name"] = None, []
    scheduler.apply_corporate_actions_job("09:20", today=TODAY)
    assert not _mine(p, n0, "CORPORATE_ACTIONS_NOT_READ_TODAY")
    p.positions["NEW.NS"] = _pos(ticker="NEW.NS")                   # bought since: nobody asked about it
    scheduler.apply_corporate_actions_job("session", today=TODAY)
    assert len(_mine(p, n0, "CORPORATE_ACTIONS_NOT_READ_TODAY")) == 1


# ---- the ask on its own

def test_an_ask_under_way_is_not_waited_for(nse):
    assert scheduler._CA_WINDOW_LOCK.acquire(blocking=False)
    try:
        assert scheduler._ca_window_ask("session") is False and nse["asked"] == []
    finally:
        scheduler._CA_WINDOW_LOCK.release()
    assert scheduler._ca_window_ask("session") is True


def test_a_fault_in_the_ask_never_reaches_the_exit_check(nse):
    def boom(day):
        raise RuntimeError("x")
    assert scheduler._ca_window_ask("session", fetch=boom) is False
    assert scheduler._CA_WINDOW_LOCK.acquire(blocking=False)
    scheduler._CA_WINDOW_LOCK.release()


def test_a_list_the_database_refuses_is_still_used(nse, monkeypatch):
    monkeypatch.setattr(db, "save_ca_window", lambda snap: False)
    assert scheduler._ca_window_ask("08:50") is True and tca.window_rows("BLSE")


def test_the_live_ask_waits_ten_seconds_at_most(monkeypatch):
    seen = []
    monkeypatch.setattr(tca, "_nse_get", lambda url, timeout=None: seen.append(timeout))
    scheduler._ca_window_ask("session")
    assert seen == [scheduler.CA_WINDOW_TIMEOUT_S] == [10.0]


@pytest.mark.parametrize("trading_day", [True, False])
def test_the_pre_open_and_evening_asks(nse, monkeypatch, trading_day):
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a, **k: trading_day)
    scheduler._ca_window_tick()
    assert nse["asked"] == (["window"] if trading_day else [])
    _again(); scheduler._ca_window_tick()
    assert nse["asked"].count("window") == int(trading_day)         # held: the later ticks cost nothing
    scheduler._ca_window_evening()
    assert nse["asked"].count("window") == 2 * int(trading_day)     # the evening reads it again


def test_the_jobs_are_scheduled(monkeypatch):
    import ast
    from pathlib import Path
    tree = ast.parse(Path(scheduler.__file__).read_text())
    jobs = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_job":
            kw = {k.arg: k.value.value for k in node.keywords if isinstance(k.value, ast.Constant)}
            jobs[kw.get("id")] = (getattr(node.args[0], "id", ""), kw.get("day_of_week"), kw.get("hour"), kw.get("minute"))
    assert jobs["ca_window_0855"] == ("_ca_window_tick", "mon-fri", 8, 55)
    assert jobs["ca_window_0900"] == ("_ca_window_tick", "mon-fri", 9, "0,5,10")
    assert jobs["ca_window_evening"] == ("_ca_window_evening", "mon-fri", 18, 40)


# ---- kept across a restart, and visible from outside

class _Settings:
    def __init__(self): self.docs = {}
    def replace_one(self, q, doc, upsert=False):
        assert upsert; self.docs[q["_id"]] = dict(doc)
        return type("R", (), {"acknowledged": True})()
    def find_one(self, q): return dict(self.docs[q["_id"]]) if q["_id"] in self.docs else None


def test_the_list_is_one_document_replaced_whole_and_comes_back(monkeypatch):
    store = type("D", (), {"settings": _Settings()})()
    monkeypatch.setattr(db, "_CONNECTED", True); monkeypatch.setattr(db, "_DB", store)
    assert db.load_ca_window() is None
    assert db.save_ca_window(_snap([_row(), _row("TCS", TODAY, "Bonus 1:1")])) is True
    assert db.save_ca_window(_snap([_row()])) is True
    back = db.load_ca_window()
    assert [r["symbol"] for r in back["rows"]] == ["BLSE"] and "_id" not in back
    assert tca.set_window(back) and tca.window_rows("BLSE") and not tca.window_rows("TCS")


def test_a_database_that_is_down_costs_nothing(monkeypatch):
    monkeypatch.setattr(db, "_CONNECTED", False)
    assert db.save_ca_window(_snap()) is False and db.load_ca_window() is None

    class Broken:
        def __getattr__(self, name): raise RuntimeError("refused")
    monkeypatch.setattr(db, "_CONNECTED", True); monkeypatch.setattr(db, "_DB", Broken())
    assert db.save_ca_window(_snap()) is False and db.load_ca_window() is None
    assert tca.set_window(None) is False


def test_start_up_reads_the_stored_list():
    import inspect
    import ast
    tree = ast.parse(inspect.getsource(state))
    calls = [ast.unparse(n) for n in ast.walk(tree) if isinstance(n, ast.Call)]
    assert "_tca.set_window(db.load_ca_window())" in calls


def test_the_health_page_says_when_the_list_was_read_and_names_no_stock(nse, monkeypatch):
    from fastapi.testclient import TestClient
    from web.main import app
    monkeypatch.setattr(health_stats, "snapshot", lambda: {})
    body = TestClient(app).get("/healthz").json()["corporate_actions"]
    assert body == {"day": None, "at": None, "from": None, "to": None, "rows": 0, "read_today": False, "failed_since": None}
    scheduler._ca_window_ask("08:50")
    resp = TestClient(app).get("/healthz")
    body = resp.json()["corporate_actions"]
    assert body["day"] == TODAY.isoformat() and body["rows"] == 1 and body["read_today"] is True
    assert "BLSE" not in str(body)
