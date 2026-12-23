"""Row S7 part 1 (EXR-01): when NSE's market-wide list is asked, what happens
while NSE is silent, and that a split it announces reaches a holding whose own
ask failed - before the stop is checked."""
from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta

import pytest
from freezegun import freeze_time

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
    monkeypatch.setattr(scheduler, "_share_log_refresh", lambda *a, **k: True)     # row S29 has its own tests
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
    nse["window"], nse["name"] = None, [_row(subject="Dividend - Rs 5 Per Share")]
    scheduler.apply_corporate_actions_job("09:20", today=TODAY)
    assert not _mine(p, n0, "CORPORATE_ACTIONS_NOT_READ_TODAY")
    p.positions["NEW.NS"] = _pos(ticker="NEW.NS")                   # bought since: nobody asked about it
    scheduler.apply_corporate_actions_job("session", today=TODAY)
    assert len(_mine(p, n0, "CORPORATE_ACTIONS_NOT_READ_TODAY")) == 1


# ---- the ask on its own

def test_an_ask_under_way_is_not_waited_for(nse):
    assert scheduler._CA_WINDOW_LOCK.acquire(blocking=False)
    try:
        t0 = time.monotonic()
        assert scheduler._ca_window_ask("resume") is False and nse["asked"] == []
        assert time.monotonic() - t0 < 0.5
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
    assert body == {"day": None, "at": None, "from": None, "to": None, "rows": 0, "in_use": False, "read_today": False,
                    "failed_since": None, "share_log": {"day": None, "from": None, "rows": 0}}           # row S29
    scheduler._ca_window_ask("08:50")
    resp = TestClient(app).get("/healthz")
    body = resp.json()["corporate_actions"]
    assert body["day"] == TODAY.isoformat() and body["rows"] == 1 and body["read_today"] is True
    assert "BLSE" not in str(body)


# ---- review of 23 Dec

@pytest.mark.parametrize("first_check", [False, True])
def test_an_exit_check_waits_for_an_ask_already_under_way(held, nse, monkeypatch, first_check):
    """Two jobs start in one second: the second must not check the stop while
    the first is a second away from the answer."""
    go, inside = threading.Event(), threading.Event()
    real = tca._nse_get

    def slow(url, timeout=None):
        if "from_date=" in url:
            inside.set(); go.wait(5)
        return real(url, timeout)
    monkeypatch.setattr(tca, "_nse_get", slow)
    if not first_check:
        scheduler._CA_FETCH_DAY = scheduler._ist_today_iso()
    nse["name"] = None                                              # the holding's own question is refused at once
    first = threading.Thread(target=scheduler._ca_window_ask, args=("resume",)); first.start()
    assert inside.wait(5)
    threading.Timer(0.3, go.set).start()
    p, _ = held; n0 = len(p.decision_journal)
    scheduler.apply_corporate_actions_job("session", today=TODAY)
    first.join(5)
    assert nse["asked"].count("window") == 1 and not _mine(p, n0, "CORPORATE_ACTIONS_NOT_READ_TODAY")


def test_a_slowly_sent_answer_cannot_hold_the_exit_check(nse, monkeypatch):
    monkeypatch.setattr(scheduler, "CA_WINDOW_TIMEOUT_S", 0.2)
    go = threading.Event()
    t0 = time.monotonic()
    assert scheduler._ca_window_ask("session", fetch=lambda day: go.wait(5) and _snap()) is False
    assert time.monotonic() - t0 < 2
    go.set()                                        # the answer lands later: it is still kept
    next(t for t in threading.enumerate() if t.name == "ca-window").join(5)
    assert scheduler.ca_window_today() is True and scheduler.ca_window_status()["failed_since"] is None


def test_a_list_read_at_night_is_asked_again_before_the_open(nse):
    """A restart at 02:20 used up the whole morning's asks."""
    with freeze_time("2026-12-22 20:50:00"):                      # 02:20 IST, 23 Dec
        assert tca.set_window(_snap(day=date(2026, 12, 23)))
        assert scheduler._ca_window_ask("catchup") and nse["asked"] == []
    with freeze_time("2026-12-23 02:29:00"):                      # 07:59
        assert scheduler.ca_window_today()
    with freeze_time("2026-12-23 03:20:00"):                      # 08:50
        assert not scheduler.ca_window_today()
        assert scheduler._ca_window_ask("08:50") and nse["asked"] == ["window"]
        assert scheduler._ca_window_ask("pre-open") and nse["asked"] == ["window"]


def test_the_rotations_own_exit_check_asks_first(held, nse, monkeypatch):
    from types import SimpleNamespace
    p, _ = held; order, eng, cfg = [], state.engine(), state.cfg()
    monkeypatch.setattr("trading.calendars.is_market_open", lambda *a, **k: True)
    monkeypatch.setattr("web.rotation_progress.checkpoint", lambda *a, **k: True)
    monkeypatch.setattr(p, "rotation_report", {})
    monkeypatch.setattr(scheduler, "_exit_pass_due", lambda cfg: True)
    monkeypatch.setattr(scheduler, "_ca_window_ask", lambda where, **k: order.append(("ask", k.get("wait"))) or True)
    monkeypatch.setattr(eng, "refresh", lambda *a, **k: order.append("exit check"))
    monkeypatch.setattr(eng, "scan", lambda *a, **k: order.append("scan") or SimpleNamespace(opened=[], skipped=[]))
    original = cfg.mode
    try:
        scheduler._run_category_rotation(eng, cfg, "09:20")
    finally:
        cfg.mode = original
        cfg.apply_mode_preset()
    assert order == [("ask", True), "exit check", "scan"] * len(scheduler._DAILY_MODE_ORDER)


def test_a_list_that_is_too_old_is_not_called_used(held, nse):
    p, _ = held; n0 = len(p.decision_journal)
    assert tca.set_window(_snap(day=TODAY - timedelta(days=9)))
    nse["window"] = nse["name"] = None
    scheduler.apply_corporate_actions_job("09:20", today=TODAY)
    why = _mine(p, n0, "CORPORATE_ACTIONS_NOT_READ_TODAY")[0]["why"]
    assert "over a week old and is not used" in why and "is used." not in why
    assert scheduler.ca_window_status()["in_use"] is False


def test_one_refused_holding_is_enough_to_say_it(held, nse, monkeypatch):
    p, _ = held; n0 = len(p.decision_journal)
    p.positions["NEW.NS"] = _pos(ticker="NEW.NS")
    real = tca._nse_get
    nse["window"], nse["name"] = None, [_row(subject="Dividend - Rs 5 Per Share")]
    monkeypatch.setattr(tca, "_nse_get", lambda url, timeout=None: None if "symbol=NEW" in url else real(url, timeout))
    scheduler.apply_corporate_actions_job("09:20", today=TODAY)
    assert len(_mine(p, n0, "CORPORATE_ACTIONS_NOT_READ_TODAY")) == 1


def test_empty_answers_to_every_question_are_not_called_answered(held, nse):
    p, _ = held; n0 = len(p.decision_journal)
    nse["window"], nse["name"] = [], []
    scheduler.apply_corporate_actions_job("09:20", today=TODAY)
    assert len(_mine(p, n0, "CORPORATE_ACTIONS_NOT_READ_TODAY")) == 1


def test_the_stored_list_is_picked_up_after_a_start_without_the_database(nse, monkeypatch):
    stored = _snap(day=TODAY - timedelta(days=1))
    monkeypatch.setattr(db, "load_ca_window", lambda: stored)
    nse["window"] = None
    assert scheduler._ca_window_ask("session") is False
    assert tca.window_info()["day"] == (TODAY - timedelta(days=1)).isoformat() and tca.window_rows("BLSE")


def test_the_owners_refresh_asks_first(held, nse, monkeypatch):
    from fastapi.testclient import TestClient
    from web import auth
    from web.main import app
    order = []
    monkeypatch.setattr(auth, "current_user", lambda r: {"email": "o", "role": "owner", "name": "o"})
    monkeypatch.setattr(state.engine(), "refresh", lambda *a, **k: order.append(scheduler.ca_window_today()))
    TestClient(app).post("/refresh", follow_redirects=False)
    assert order == [True] and nse["asked"] == ["window"]


def test_every_caller_of_the_exit_check_asks_first():
    """A new caller of engine.refresh() must not check stops on an ex-date
    without having asked; the 15:35 pass only marks (the market is closed)."""
    import ast
    import pathlib
    web = pathlib.Path(scheduler.__file__).parent
    asks = {"ask_nse_before_exit_check", "apply_corporate_actions_job"}
    missing = []
    for path in [web / "scheduler.py", web / "strategy_batch.py", *(web / "routes").glob("*.py")]:
        for fn in [n for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            calls = [(c.lineno, getattr(c.func, "attr", getattr(c.func, "id", ""))) for c in ast.walk(fn) if isinstance(c, ast.Call)]
            for line, name in calls:
                if name == "refresh" and not any(n in asks and at < line for at, n in calls):
                    missing.append(f"{path.name}:{fn.name}")
    assert sorted(missing) == ["scheduler.py:_eod_refresh",                    # 15:35: marks only, no stop is checked
                               "scheduler.py:_sector_identity_refresh"]        # another refresh()


def test_answers_read_at_night_are_not_this_mornings(held, nse):
    p, pos = held; n0 = len(p.decision_journal)
    nse["name"] = [_row(subject="Dividend - Rs 5 Per Share")]
    with freeze_time("2026-12-22 20:50:00"):                      # 02:20 IST, 23 Dec: list and names answered
        scheduler.apply_corporate_actions_job("catchup", today=date(2026, 12, 23))
        assert not _mine(p, n0, "CORPORATE_ACTIONS_NOT_READ_TODAY")
    nse["window"] = nse["name"] = None
    with freeze_time("2026-12-23 04:00:00"):                      # 09:30, and NSE has been silent since
        _again()
        scheduler.apply_corporate_actions_job("session", today=date(2026, 12, 23))
    said = _mine(p, n0, "CORPORATE_ACTIONS_NOT_READ_TODAY")
    assert len(said) == 1 and "the list read before 08:00 today is used" in said[0]["why"]
