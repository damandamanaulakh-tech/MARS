"""Row S53 (owner 22 Dec 2026: "Add a reset row"): the one-time stop reset's
apply step and job - real book, real holdings, the engine's own entry-width
reader. The database and the scheduler are stand-ins."""
import copy
import json
from contextlib import contextmanager
from datetime import datetime, timedelta

import pytest

from trading import stop_reset as sr
from trading.config import Config
from trading.paper import PaperPosition, Portfolio
from web import db, scheduler, state, stop_reset_apply

BUY = datetime(2026, 12, 1, 4, 0, 0)
NOW = datetime(2026, 12, 22, 16, 0, 0)


def _pos(ticker="AAA.NS", **kw):
    base = dict(ticker=ticker, qty=100, entry_price=100.0, entry_date=BUY, sector="IT", peak_price=121.0,
                entry_score=70.0, reasoning="MOM + QUALITY", mode="swing", stop_price=114.0,
                target_price=140.0, custom_levels=True)
    base.update(kw)
    pos = PaperPosition(**base)
    pos.trade_evidence = {"schema": 1, "trade_id": "t-" + ticker, "amendments": [], "amendments_omitted": 0,
                          "entry": {"at": "2026-12-01T04:00:00+00:00", "fill": {"price": 100.0, "stop": 88.0}}}
    return pos


def _t(day, price, pct, new_stop, ticker="AAA.NS"):
    return {"ts": (BUY + timedelta(days=day)).isoformat(), "ticker": ticker, "action": "DANGER_TIGHTEN",
            "price": price, "leash_pct": pct, "new_stop": new_stop, "why": "x"}


def _old(ticker="AAA.NS"):
    return [_t(4, 110.0, 12.0, 96.8, ticker), _t(9, 120.0, 5.0, 114.0, ticker)]


def _book(tmp_path, *positions):
    book = Portfolio(cfg=Config(state_dir=str(tmp_path)))
    for pos in positions:
        book.positions[pos.ticker] = pos
    book._durable_book_loaded = True
    return book


class _Sched:
    def __init__(self):
        self.jobs = []

    def add_job(self, func, trigger, **kw):
        self.jobs.append((func, trigger, kw))


def _wire(monkeypatch, book, archive=(), save_ok=True, archive_error=None, connected=True, expected=True):
    seen = {"since": [], "saves": 0}
    monkeypatch.setattr(db, "mongo_expected", lambda: expected)
    monkeypatch.setattr(db, "is_connected", lambda: connected)
    monkeypatch.setattr(db, "recovered_pending", lambda: False)

    def find(actions, limit=20000, max_time_ms=180000, since=""):
        assert set(actions) == {"DANGER_TIGHTEN", "DANGER_ALERT", "TRADE_PRICE_CORRECTED"}
        seen["since"].append(since)
        if archive_error:
            raise archive_error
        return [copy.deepcopy(r) for r in archive]
    monkeypatch.setattr(db, "find_journal_archive_lines", find)
    monkeypatch.setattr(state, "portfolio", lambda: book)
    monkeypatch.setattr(state, "_overflow_path", lambda p: str(p.cfg.state_dir) + "/journal_overflow.jsonl")
    sched = _Sched()
    monkeypatch.setattr(scheduler, "_SCHED", sched)

    def save():
        seen["saves"] += 1
        return save_ok
    book.save = save
    return sched, seen


# ---------------------------------------------------------------- apply --
def test_apply_lowers_the_stop_records_it_and_stamps_the_order(tmp_path):
    a, b = _pos(), _pos("BBB.NS", stop_price=105.6)
    c = _pos("CCC.NS", custom_levels=False, stop_price=88.0)
    d = _pos("DDD.NS", dividends_applied=[{"key": "k", "amount": 1.0}])
    book = _book(tmp_path, a, b, c, d)
    lines = _old() + [_t(4, 110.0, 12.0, 96.8, "BBB.NS"), _t(9, 120.0, 12.0, 105.6, "BBB.NS")] + _old("DDD.NS")
    out = stop_reset_apply.apply(book, lines, NOW)
    assert out["reset"] == [{"ticker": "AAA.NS", "old_stop": 114.0, "new_stop": 105.6, "entry_width_pct": 12.0}]
    assert out["listed"] == [{"ticker": "DDD.NS", "reason": "dividend_on_record"}]
    assert (out["unaffected"], out["skipped"]) == (1, 1)
    # the holding: stop down, still marked as moved, target / peak / quantity untouched
    assert a.stop_price == 105.6 and a.custom_levels is True
    assert (a.target_price, a.peak_price, a.qty, a.entry_price) == (140.0, 121.0, 100, 100.0)
    assert (a.entry_stop_width, a.entry_stop_width_source) == (pytest.approx(0.12), "entry_record")
    row = a.trade_evidence["amendments"][-1]
    assert row["reason"] == "STOP_RESET" and row["before"]["stop"] == 114.0 and row["after"]["stop"] == 105.6
    assert row["details"]["order"] == sr.ORDER_ID
    assert a.trade_evidence["stop_moves"][-1]["after"]["stop"] == 105.6
    # the others are exactly as they were
    assert (b.stop_price, c.stop_price, d.stop_price) == (105.6, 88.0, 114.0)
    assert not b.trade_evidence["amendments"] and not d.trade_evidence["amendments"]
    # one journal line that says it in words, one amendment line, the stamp on the book
    acts = [e["action"] for e in book.decision_journal]
    assert acts == ["TRADE_AMENDMENT", "STOP_RESET"]
    line = book.decision_journal[-1]
    assert "AAA.NS 114.00 -> 105.60" in line["why"] and "DDD.NS (a dividend was credited to it)" in line["why"]
    assert "No stop was raised and nothing was sold" in line["why"]
    assert book.owner_orders[sr.ORDER_ID] == {
        "state": "done", "at": NOW.isoformat(), "reset": [["AAA.NS", 114.0, 105.6]],
        "listed": [["DDD.NS", "dividend_on_record"]], "unaffected": 1}
    # the stamp is plain data: it is saved with the book (owner_orders, both stores)
    assert json.loads(json.dumps(book.owner_orders)) == book.owner_orders


def test_every_listed_reason_has_plain_words():
    import inspect
    import re
    reasons = set(re.findall(r'_listed\(position, "([a-z_]+)"', inspect.getsource(sr)))
    assert reasons and reasons <= set(stop_reset_apply.WORDS), reasons - set(stop_reset_apply.WORDS)
    for extra in ("stop_changed_meanwhile", "could_not_be_judged", "could_not_be_applied"):
        assert extra in stop_reset_apply.WORDS


def test_a_holding_that_cannot_be_judged_or_applied_is_listed_and_left_whole(tmp_path, monkeypatch):
    a, b = _pos(), _pos("BBB.NS")
    book = _book(tmp_path, a, b)
    before = copy.deepcopy(b.trade_evidence)

    def width(pos):
        if pos.ticker == "AAA.NS":
            raise RuntimeError("damaged record")
        return 0.12, "entry_record"

    def boom(pos, *a_, **k):                       # the record write fails after the stop moved
        pos.trade_evidence["amendments"].append({"reason": "STOP_RESET"})
        k["portfolio"].decision_journal.append({"action": "TRADE_AMENDMENT", "ticker": pos.ticker,
                                                "evidence": {"reason": "STOP_RESET"}})
        raise RuntimeError("no room")
    monkeypatch.setattr(stop_reset_apply.de, "amendment", boom)
    book.decision_journal.append({"action": "TRADE_AMENDMENT", "ticker": "BBB.NS", "evidence": {"reason": "DANGER_TIGHTEN"}})
    out = stop_reset_apply.apply(book, _old() + _old("BBB.NS"), NOW, width_of=width)
    assert out["reset"] == []
    assert out["listed"] == [{"ticker": "AAA.NS", "reason": "could_not_be_judged"},
                             {"ticker": "BBB.NS", "reason": "could_not_be_applied"}]
    assert (a.stop_price, b.stop_price) == (114.0, 114.0)
    assert b.trade_evidence == before and b.entry_stop_width == 0.0 and b.entry_stop_width_source == ""
    # its half-written line is gone, the older line of the same holding stays
    assert [(e["action"], (e.get("evidence") or {}).get("reason")) for e in book.decision_journal] == [
        ("TRADE_AMENDMENT", "DANGER_TIGHTEN"), ("STOP_RESET", None)]


def test_a_stop_that_moved_since_it_was_judged_is_not_written(tmp_path, monkeypatch):
    a = _pos()
    book = _book(tmp_path, a)
    real = sr.plan

    def plan(pos, lines, width, source):
        res = real(pos, lines, width, source)
        pos.stop_price = 118.0                     # a tighten landed in between
        return res
    monkeypatch.setattr(stop_reset_apply.sr, "plan", plan)
    out = stop_reset_apply.apply(book, _old(), NOW)
    assert out["reset"] == [] and out["listed"] == [{"ticker": "AAA.NS", "reason": "stop_changed_meanwhile"}]
    assert a.stop_price == 118.0


# ------------------------------------------------------------------ job --
def test_the_job_reads_the_three_journal_copies_applies_once_and_saves(tmp_path, monkeypatch):
    a, b = _pos(), _pos("BBB.NS", entry_date=BUY + timedelta(days=2))
    b.trade_evidence["entry"]["at"] = (BUY + timedelta(days=2)).isoformat()
    book = _book(tmp_path, a, b)
    # AAA: first tighten in the archive, second in the overflow file; BBB: both still in memory
    (tmp_path / "journal_overflow.jsonl").write_text(json.dumps(_t(9, 120.0, 5.0, 114.0)) + "\n")
    book.decision_journal.extend(_old("BBB.NS"))
    sched, seen = _wire(monkeypatch, book, archive=[_t(4, 110.0, 12.0, 96.8)])
    res = scheduler.stop_reset_job()
    assert res["status"] == "done" and [r["ticker"] for r in res["reset"]] == ["AAA.NS", "BBB.NS"]
    assert seen["since"] == ["2026-11-30"] and seen["saves"] == 1          # the day before the oldest buy
    assert (a.stop_price, b.stop_price) == (105.6, 105.6)
    assert sched.jobs == []
    # a second run changes nothing and reads nothing
    n = len(book.decision_journal)
    assert scheduler.stop_reset_job() == {"status": "done_before"}
    assert len(book.decision_journal) == n and seen["since"] == ["2026-11-30"] and seen["saves"] == 1


def test_a_book_with_no_tightened_holding_is_stamped_without_reading_the_archive(tmp_path, monkeypatch):
    book = _book(tmp_path, _pos(custom_levels=False, stop_price=88.0))
    sched, seen = _wire(monkeypatch, book, archive_error=RuntimeError("must not be read"))
    res = scheduler.stop_reset_job()
    assert res["status"] == "done" and res["reset"] == [] and res["skipped"] == 1 and seen["since"] == []
    assert book.owner_orders[sr.ORDER_ID]["state"] == "done"


@pytest.mark.parametrize("case", ["journal_unread", "no_database", "book_not_durable", "recovery_pending", "busy"])
def test_a_run_that_cannot_prove_its_inputs_changes_nothing_and_tries_again(tmp_path, monkeypatch, case):
    import trading.modes as modes
    a = _pos()
    book = _book(tmp_path, a)
    sched, seen = _wire(monkeypatch, book, archive=_old(),
                        archive_error=RuntimeError("timeout") if case == "journal_unread" else None,
                        connected=case != "no_database")
    if case == "book_not_durable":
        book._durable_book_loaded = False
    if case == "recovery_pending":                 # two books still to be reconciled
        monkeypatch.setattr(db, "recovered_pending", lambda: True)
    if case == "busy":
        @contextmanager
        def busy(timeout=None):
            raise modes.ModeBusy("a scan holds the book")
            yield
        monkeypatch.setattr(modes, "holding_mode_lock", busy)
    res = scheduler.stop_reset_job()
    assert res["status"] == {"recovery_pending": "book_not_durable"}.get(case, case) and res["retry"] is True
    assert a.stop_price == 114.0 and not book.owner_orders and not book.decision_journal and seen["saves"] == 0
    assert len(sched.jobs) == 1 and sched.jobs[0][2]["kwargs"] == {"attempt": 2}
    assert sched.jobs[0][2]["id"] == "stop_reset" and sched.jobs[0][2]["replace_existing"] is True
    # the last try does not book another
    sched.jobs.clear()
    assert scheduler.stop_reset_job(attempt=scheduler.STOP_RESET_TRIES)["retry"] is False and sched.jobs == []


def test_a_run_with_no_database_configured_never_touches_the_book(tmp_path, monkeypatch):
    a = _pos()
    book = _book(tmp_path, a)
    sched, seen = _wire(monkeypatch, book, archive=_old(), expected=False)
    assert scheduler.stop_reset_job() == {"status": "no_database_configured"}
    assert a.stop_price == 114.0 and not book.owner_orders and sched.jobs == [] and seen["saves"] == 0


def test_a_refused_save_keeps_the_change_and_the_mark_together_in_memory(tmp_path, monkeypatch):
    a = _pos()
    book = _book(tmp_path, a)
    sched, seen = _wire(monkeypatch, book, archive=_old(), save_ok=False)
    res = scheduler.stop_reset_job()
    assert res["status"] == "done_save_pending" and a.stop_price == 105.6
    assert book.owner_orders[sr.ORDER_ID]["state"] == "done" and sched.jobs == []
    assert scheduler.stop_reset_job() == {"status": "done_before"}       # no second reset on the lowered stop


def test_a_tighten_written_while_the_archive_was_read_is_still_seen(tmp_path, monkeypatch):
    a = _pos(stop_price=96.8)
    book = _book(tmp_path, a)
    book.decision_journal.append({"ts": "2026-12-22T03:00:00", "action": "HOLD", "ticker": "ZZZ.NS"})
    sched, seen = _wire(monkeypatch, book, archive=[_t(4, 110.0, 12.0, 96.8)])
    real = db.find_journal_archive_lines

    def find(actions, **kw):
        rows = real(actions, **kw)
        a.stop_price = 114.0                              # the old-style second tighten lands now
        book.decision_journal.append(_t(9, 120.0, 5.0, 114.0))
        return rows
    monkeypatch.setattr(db, "find_journal_archive_lines", find)
    res = scheduler.stop_reset_job()
    assert res["status"] == "done" and a.stop_price == 105.6


def test_lines_moved_out_of_memory_during_the_read_stop_the_run(tmp_path, monkeypatch):
    """First review: a danger line written after the archive was read and then
    moved out of memory by a save is in no copy the job holds. When the newest
    line of the first read has left memory nothing is judged: tried again."""
    a = _pos()
    book = _book(tmp_path, a)
    book.decision_journal.append({"ts": "2026-12-22T03:00:00", "action": "HOLD", "ticker": "ZZZ.NS"})
    sched, seen = _wire(monkeypatch, book, archive=_old())
    real = db.find_journal_archive_lines

    def find(actions, **kw):
        rows = real(actions, **kw)
        book.decision_journal[:] = [{"ts": "2026-12-22T09:00:00", "action": "HOLD", "ticker": "YYY.NS"}]
        return rows
    monkeypatch.setattr(db, "find_journal_archive_lines", find)
    res = scheduler.stop_reset_job()
    assert res["status"] == "journal_moved" and res["retry"] is True
    assert a.stop_price == 114.0 and not book.owner_orders and seen["saves"] == 0
    assert [e["action"] for e in book.decision_journal] == ["HOLD"]
    assert len(sched.jobs) == 1 and sched.jobs[0][2]["kwargs"] == {"attempt": 2}


def test_a_second_run_that_arrives_while_the_first_is_working_does_nothing(tmp_path, monkeypatch):
    """The start-up run and the 16:05 slot (or a retry) can overlap: the one
    that gets the locks second must find the order done."""
    a = _pos()
    book = _book(tmp_path, a)
    sched, seen = _wire(monkeypatch, book, archive=_old())
    real = db.find_journal_archive_lines

    def find(actions, **kw):
        rows = real(actions, **kw)
        stop_reset_apply.apply(book, _old(), NOW)            # the other run finishes meanwhile
        return rows
    monkeypatch.setattr(db, "find_journal_archive_lines", find)
    assert scheduler.stop_reset_job() == {"status": "done_before"}
    assert a.stop_price == 105.6 and seen["saves"] == 0
    assert [e["action"] for e in book.decision_journal].count("STOP_RESET") == 1
    assert book.owner_orders[sr.ORDER_ID]["reset"] == [["AAA.NS", 114.0, 105.6]]


def test_the_job_is_booked_at_start_up_and_has_a_standing_slot():
    import inspect
    src = inspect.getsource(scheduler.start_if_enabled)
    code = "\n".join(line for line in src.splitlines() if not line.strip().startswith("#"))
    assert 'id="stop_reset")' in code and 'id="stop_reset_slot")' in code
    assert "STOP_RESET_DELAY_S" in code and scheduler.STOP_RESET_DELAY_S >= 600      # off the start-up path


def test_the_health_page_says_whether_it_ran_in_counts_only(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from web.main import app
    book = _book(tmp_path, _pos())
    monkeypatch.setattr(state, "portfolio", lambda: book)
    c = TestClient(app)
    assert c.get("/healthz").json()["stop_reset"] == {"state": "not_run"}
    stop_reset_apply.apply(book, _old(), NOW)
    got = c.get("/healthz").json()["stop_reset"]
    assert got == {"state": "done", "at": NOW.isoformat(), "reset": 1, "listed": 0, "unaffected": 0}
    assert "AAA" not in json.dumps(got)


def test_the_phone_line_names_what_moved_and_the_trade_check_has_words(tmp_path, monkeypatch):
    from unittest.mock import patch

    from web import exit_rule_check, push_ntfy
    from web.tests.test_push_ntfy import _FakeDB, _wire as _wire_push
    book = _book(tmp_path, _pos(), _pos("DDD.NS", dividends_applied=[{"key": "k", "amount": 1.0}]))
    stop_reset_apply.apply(book, _old() + _old("DDD.NS"), NOW)
    line = book.decision_journal[-1]
    assert line["phone"] == ("1 stop(s) moved down, 1 left alone, 0 unchanged. Nothing sold. "
                             "Moved: AAA.NS 114.00->105.60. Full list: Reports > Stop reset.")
    # the longest line the text can be (six 13-letter names at five-digit prices) fits the phone's cut
    big = [_pos(f"BAJAJHLDNG{i}.NS", entry_price=10000.0, stop_price=11400.0) for i in range(9)]
    for i, pos in enumerate(big):
        pos.trade_evidence["entry"]["fill"] = {"price": 10000.0, "stop": 8800.0}
    wide = _book(tmp_path, *big)
    rows = [r for pos in big for r in (_t(4, 11000.0, 12.0, 9680.0, pos.ticker), _t(9, 12000.0, 5.0, 11400.0, pos.ticker))]
    stop_reset_apply.apply(wide, rows, NOW)
    text = wide.decision_journal[-1]["phone"]
    assert text.endswith(" and more. Full list: Reports > Stop reset.") and len(text) <= 400 and text.count("->") == 6
    fake = _FakeDB()
    _wire_push(monkeypatch, fake)
    push_ntfy.enable()
    fake.doc.pop("last_push_ts", None)
    monkeypatch.setattr(state, "portfolio", lambda: book)
    with patch("web.push_ntfy.httpx.post") as post:
        post.return_value.status_code = 200
        assert push_ntfy.push_journal_events() == 1
        body = post.call_args[1]["content"].decode()
    assert "Stop reset (one time):" in body and "AAA.NS 114.00->105.60" in body and "1 left alone" in body
    assert "Nothing sold" in body
    # once the holding is sold, the Trade check says the change in words
    assert "stop reset" in exit_rule_check.AMENDMENT_WORDS[stop_reset_apply.REASON]


def test_the_archive_read_takes_a_time_bound(monkeypatch):
    asked = {}

    class _Cur(list):
        def sort(self, *a):
            return self

        def limit(self, n):
            return self

        def max_time_ms(self, n):
            return self

    class _Arch:
        def find(self, query):
            asked.update(query)
            return _Cur()
    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "_DB", type("D", (), {"journal_archive": _Arch()})())
    assert db.find_journal_archive_lines(sr.ACTIONS, since="2026-11-30") == []
    assert asked == {"action": {"$in": list(sr.ACTIONS)}, "ts": {"$gte": "2026-11-30"}}
    asked.clear()
    db.find_journal_archive_lines(sr.ACTIONS)
    assert asked == {"action": {"$in": list(sr.ACTIONS)}}                # no bound: the whole archive


# ------------------------------------------------- fourth review (23 Dec) --
def _ticket(ticker="TKT.NS"):
    """An owner ticket bought before entry records at 100 with a -10% stop
    (90); the buy price was corrected to 104 before the first tighten."""
    pos = _pos(ticker, entry_price=104.0, stop_price=115.9,
               reasoning="OWNER BUY. Custom levels: stop -10% (Rs 90.0)")
    pos.trade_evidence = {"schema": 1, "trade_id": "t-" + ticker, "amendments": [], "amendments_omitted": 0,
                          "entry": {"status": "unavailable"}}
    lines = [_t(9, 130.0, 13.46, 112.5, ticker), _t(14, 122.0, 5.0, 115.9, ticker)]
    return pos, lines


@pytest.mark.parametrize("closed_first", [True, False])
def test_a_buy_price_corrected_in_the_same_tap_as_a_closed_trade_reaches_the_rule(tmp_path, monkeypatch, closed_first):
    """Fourth review: the owner's "Correct all flagged" writes the closed
    trade's line and the held one's with one time stamp; the archive hands
    equal times back in either order. The holding is listed both ways - on the
    old fold it was reset Rs 4.50 under the fixed code whenever the closed
    line came first."""
    from trading.engine import TradingEngine
    pos, lines = _ticket()
    assert TradingEngine._entry_stop_width(pos) == (pytest.approx(0.10), "owner_ticket_note")
    at = (BUY + timedelta(days=3, microseconds=123456)).isoformat()
    opened = {"ts": at, "action": "TRADE_PRICE_CORRECTED", "ticker": pos.ticker, "kind": "open", "id": "r2",
              "before": {"entry": 100.0}, "after": {"entry": 104.0}}
    closed = dict(opened, kind="closed", id="r1", where="book")
    book = _book(tmp_path, pos)
    pair = [closed, opened] if closed_first else [opened, closed]
    _wire(monkeypatch, book, archive=pair + lines)
    res = scheduler.stop_reset_job()
    assert res["status"] == "done" and res["reset"] == []
    assert res["listed"] == [{"ticker": pos.ticker, "reason": "buy_price_changed_since_entry"}]
    assert pos.stop_price == 115.9
    # without the correction lines the same holding IS reset: the lines are what stops it
    again, lines2 = _ticket("TK2.NS")
    assert sr.plan(again, lines2, 0.10, "owner_ticket_note")["status"] == "reset"


def test_every_name_can_be_read_in_the_journal_download_however_many_there_are(tmp_path, monkeypatch):
    """Fourth review (critic): the journal words print 15 names and said
    "and N more"; the download has no column for the line's lists, so the
    rest could be read nowhere while the phone said "Full list: Reports >
    Journal". Every name is now in the line's detail, a column of the download."""
    import csv

    from trading import reports
    moved = [_pos(f"MOV{i:02d}.NS") for i in range(17)]
    left = [_pos(f"DIV{i:02d}.NS", dividends_applied=[{"key": "k", "amount": 1.0}]) for i in range(18)]
    book = _book(tmp_path, *moved, *left)
    rows = [r for pos in moved + left for r in _old(pos.ticker)]
    out = stop_reset_apply.apply(book, rows, NOW)
    assert (len(out["reset"]), len(out["listed"])) == (17, 18)
    line = book.decision_journal[-1]
    assert "MOV14.NS 114.00 -> 105.60 and 2 more (every name is in Reports > Stop reset)" in line["why"]
    assert "MOV16.NS" not in line["why"] and "DIV17.NS" not in line["why"]
    assert "and 3 more (every name is in Reports > Stop reset)" in line["why"]
    for pos in moved:
        assert f"{pos.ticker} 114.00 -> 105.60" in line["detail"]
    for pos in left:
        assert f"{pos.ticker} (a dividend was credited to it)" in line["detail"]
    assert line["phone"].endswith(" and more. Full list: Reports > Stop reset.") and "every name" not in line["phone"]
    # the download: the detail column of the STOP_RESET row holds them all
    with open(reports.write_journal_csv(book), newline="") as f:
        got = [r for r in csv.DictReader(f) if r["action"] == "STOP_RESET"]
    assert len(got) == 1 and "MOV16.NS 114.00 -> 105.60" in got[0]["detail"] and "DIV17.NS (" in got[0]["detail"]
    # nothing to name: the text says so, in words
    quiet = _book(tmp_path, _pos(custom_levels=False, stop_price=88.0))
    stop_reset_apply.apply(quiet, [], NOW)
    assert quiet.decision_journal[-1]["detail"] == "Moved down: none. Left as they are: none."


def test_the_full_list_stays_on_the_reports_page_after_the_journal_line_is_gone(tmp_path, monkeypatch):
    """Fifth review: the journal download holds memory plus the newest 20,000
    archived lines - at about 12,800 lines a trading day the STOP_RESET line
    is out of it within two days, and the list of holdings "left as they are
    until the owner decides" was then on no screen. It is written from the
    stamp saved with the book: Reports > Stop reset."""
    import csv

    from fastapi.testclient import TestClient

    from web import auth, main
    from web.routes import reports_routes
    moved = [_pos(f"MOV{i:02d}.NS") for i in range(17)]
    left = [_pos(f"DIV{i:02d}.NS", dividends_applied=[{"key": "k", "amount": 1.0}]) for i in range(18)]
    book = _book(tmp_path, *moved, *left)
    assert stop_reset_apply.write_csv(book) is None                        # not run yet: no file, no row
    monkeypatch.setattr(state, "portfolio", lambda: book)
    monkeypatch.setattr(db, "iter_journal_archive", lambda *a, **k: iter(()))
    monkeypatch.setattr(db, "list_trades", lambda *a, **k: [])
    assert "stop_reset" not in reports_routes._generate_all(only="stop_reset")
    stop_reset_apply.apply(book, [r for pos in moved + left for r in _old(pos.ticker)], NOW)
    book.decision_journal.clear()                                          # the journal line has moved on
    path = reports_routes._generate_all(only="stop_reset")["stop_reset"]
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 35
    assert rows[16] == {"ticker": "MOV16.NS", "result": "stop moved down", "old_stop": "114.00", "new_stop": "105.60",
                        "reason": "the old danger rule had set it narrower than the stop width accepted at the buy",
                        "done_at_utc": NOW.isoformat()}
    assert rows[-1] == {"ticker": "DIV17.NS", "result": "left as it is", "old_stop": "", "new_stop": "",
                        "reason": "a dividend was credited to it", "done_at_utc": NOW.isoformat()}
    # the owner's Reports page lists it and serves it (login required like every other download)
    client = TestClient(main.app)
    assert client.get("/reports/download/stop_reset", follow_redirects=False).status_code == 303
    monkeypatch.setattr(auth, "current_user", lambda request: {"email": "owner@sourceborn.in", "role": "owner"})
    got = client.get("/reports/download/stop_reset")
    assert got.status_code == 200 and "MOV16.NS,stop moved down,114.00,105.60" in got.text
    assert "DIV17.NS,left as it is,,,a dividend was credited to it" in got.text
