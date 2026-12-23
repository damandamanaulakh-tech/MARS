"""Row S6 (owner "OK", 14 Dec 2026): a trade restated for a split/bonus reads
CORPORATE_ACTION_RESTATED, keeps the reason it was sold under, and leaves the
strategy statistics (measured Kelly).

The owner's own book showed it: BLSE read STOP_LOSS at +1.86% (12,424 shares,
159.65 -> 162.62) once the audit tap had restated it for its 06-Oct-2026 split
- a stop-loss that made money, because the stop fired on the unadjusted price.

The build before S6 had these faults; the tests pin each fix:
- the Correct tap restated a closed trade's prices and kept STOP_LOSS, so the
  measured-Kelly sample counted a stop-loss verdict the strategy never made;
- the archived-row update could not write the reason at all;
- nothing relabelled a trade restated before this build (BLSE);
- the exit-rule check read a restated label as "not one of the engine's exit
  rules" (NOT MET) instead of judging the rule the trade was sold under;
- Closed Trades, the trade check and the CSV could not show the booked reason.
"""
from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

import pytest

from trading import measured_kelly as mk
from trading.paper import ClosedTrade
from trading.reports import write_trades_csv
from web import db, exit_rule_check as erc, scheduler, state, trade_audit as ta
from web.tests.test_trade_audit_fixes_2026_10_21 import (
    BLSE_CA, _blse_daily, _fake_archive, _minute, _owner, _plain_daily, _q, _trade, book,  # noqa: F401
)

RESTATED = "CORPORATE_ACTION_RESTATED"
SPLIT_LABEL = ["Face value split 10 -> 5, ex 2026-10-06 (x2)"]


@pytest.fixture(autouse=True)
def _clean():
    ta.clear_caches()
    yield
    ta.clear_caches()


def _blse_fetchers(monkeypatch, mins=None):
    mins = mins or {}
    monkeypatch.setattr(ta, "upstox_fetchers", lambda: (
        lambda *a: _blse_daily(), lambda tk, d, i: mins.get(d) if i == 1 else None,
        lambda s: BLSE_CA if s == "BLSE" else [], lambda tk: ""))


def _restated_blse():
    """The owner's BLSE row as it reads today: restated, still STOP_LOSS."""
    gross = (162.62 - 159.65) * 12424
    return ClosedTrade(ticker="BLSE.NS", qty=12424, entry_date=datetime(2026, 10, 1, 4, 5),
                       exit_date=datetime(2026, 10, 7, 5, 0), entry_price=159.65,
                       exit_price=162.62, gross_pnl=gross, costs=900.0, net_pnl=gross - 900.0,
                       reason="STOP_LOSS", sector="Capital Goods", entry_score=70.0,
                       reasoning="fixture", mode="nifty200_momentum",
                       ca_applied=["BLSE|2026-10-06"])


def _correction_line(t, old_id=None, where="book", corporate_action=SPLIT_LABEL, kind="closed"):
    return {"ts": "2026-10-21T10:00:00", "action": "TRADE_PRICE_CORRECTED",
            "id": old_id or ta.trade_id(t), "new_id": ta.trade_id(t), "ticker": t.ticker,
            "kind": kind, "where": where, "corporate_action": corporate_action}


class _Book:
    def __init__(self, trades=()):
        self.trades, self.positions = list(trades), {}
        self.cash, self.decision_journal = 1_000_000.0, []


# ------------------------------------------------------- the Correct tap --
def test_a_closed_restatement_reads_restated_and_keeps_the_booked_reason(book, monkeypatch):
    t = _trade(ticker="BLSE.NS", qty=100, entry=320.16, exit_=157.47, reason="STOP_LOSS")
    book.trades = [t]
    _blse_fetchers(monkeypatch)
    old_id = ta.trade_id(t)
    c = _owner()
    assert _q(c.post("/trades/correct", data={"id": old_id}, follow_redirects=False))[
        "corrected"] == ["1"]
    assert t.qty == 200 and abs(t.entry_price - 160.08) < 1e-6
    assert t.reason == RESTATED and t.reason_before == "STOP_LOSS"
    assert mk.classify(t.reason) == "excluded"
    line = [e for e in book.decision_journal if e["action"] == "TRADE_PRICE_CORRECTED"][-1]
    assert line["reason_before"] == "STOP_LOSS" and line["reason_after"] == RESTATED
    assert RESTATED in line["why"] and "STOP_LOSS" in line["why"]
    # the id moved with qty AND reason, the journal names the new one, a re-tap is refused
    assert line["new_id"] == ta.trade_id(t) != old_id and ta.trade_id(t).endswith(RESTATED)
    q = _q(c.post("/trades/correct", data={"id": ta.trade_id(t)}, follow_redirects=False))
    assert q["corrected"] == ["0"] and "already corrected" in q["refused"][0]


def test_an_archived_restatement_writes_the_relabel_into_the_archive(book, monkeypatch):
    t = _trade(ticker="BLSE.NS", qty=100, entry=320.16, exit_=157.47, reason="STOP_LOSS")
    aid = db._trade_key(t.to_dict())
    docs = {aid: {**t.to_dict(), "_id": aid, "pre_mars": False}}
    calls = _fake_archive(monkeypatch, docs)
    _blse_fetchers(monkeypatch, {"2026-10-01": _minute("2026-10-01", {"09:35": 160.5}),
                                 "2026-10-07": _minute("2026-10-07", {"10:30": 157.6})})
    c = _owner()
    assert _q(c.post("/trades/correct", data={"id": aid}, follow_redirects=False))[
        "corrected"] == ["1"]
    rid, fields = calls[-1]
    assert rid == aid and fields["reason"] == RESTATED and fields["reason_before"] == "STOP_LOSS"
    # the archive keeps its id; the re-read row shows the relabel
    res = ta.run_audit(book, list(docs.values()), cfg=state.cfg())
    row = next(r for r in res["rows"] if r["ticker"] == "BLSE.NS")
    assert row["id"] == aid and row["reason"] == RESTATED and row["reason_before"] == "STOP_LOSS"
    # a forced re-price of the restated row is a plain price fix: it sends no reason
    assert _q(c.post("/trades/correct", data={"id": aid, "force": "1"},
                     follow_redirects=False))["corrected"] == ["1"]
    assert calls[-1][0] == aid and "reason" not in calls[-1][1]
    assert docs[aid]["reason"] == RESTATED and docs[aid]["reason_before"] == "STOP_LOSS"


def test_an_archived_row_restated_again_keeps_its_booked_reason(book, monkeypatch):
    """An archived row already relabelled (a first action) that a later action
    restates again: the kept reason is read from the archived row itself."""
    t = _trade(ticker="BLSE.NS", qty=100, entry=320.16, exit_=157.47, reason=RESTATED)
    t.reason_before = "STOP_LOSS"
    aid = db._trade_key(t.to_dict())
    docs = {aid: {**t.to_dict(), "_id": aid, "pre_mars": False}}
    calls = _fake_archive(monkeypatch, docs)
    _blse_fetchers(monkeypatch)
    assert _q(_owner().post("/trades/correct", data={"id": aid},
                            follow_redirects=False))["corrected"] == ["1"]
    rid, fields = calls[-1]
    assert rid == aid and fields["reason"] == RESTATED and fields["reason_before"] == "STOP_LOSS"


def test_a_second_restatement_keeps_the_reason_it_was_sold_under(book, monkeypatch):
    """A trade already relabelled (a first action restated) that a later
    action restates again keeps STOP_LOSS as its booked reason."""
    t = _trade(ticker="BLSE.NS", qty=100, entry=320.16, exit_=157.47, reason=RESTATED)
    t.reason_before = "STOP_LOSS"
    book.trades = [t]
    _blse_fetchers(monkeypatch)
    assert _q(_owner().post("/trades/correct", data={"id": ta.trade_id(t)},
                            follow_redirects=False))["corrected"] == ["1"]
    assert t.qty == 200 and t.reason == RESTATED and t.reason_before == "STOP_LOSS"
    line = [e for e in book.decision_journal if e["action"] == "TRADE_PRICE_CORRECTED"][-1]
    assert line["reason_before"] == "STOP_LOSS"


def test_a_plain_price_correction_keeps_its_reason(book, monkeypatch):
    t = _trade(entry=250.0, reason="TAKE_PROFIT")        # no corporate action: a fill fix
    book.trades = [t]
    monkeypatch.setattr(ta, "upstox_fetchers", lambda: (
        lambda *a: _plain_daily(), lambda *a: None, lambda s: [], lambda tk: ""))
    c = _owner()
    assert _q(c.post("/trades/correct", data={"id": ta.trade_id(t)},
                     follow_redirects=False))["corrected"] == ["1"]
    assert t.reason == "TAKE_PROFIT" and t.reason_before == ""
    line = [e for e in book.decision_journal if e["action"] == "TRADE_PRICE_CORRECTED"][-1]
    assert "reason_before" not in line and RESTATED not in line["why"]


def test_the_archive_update_writes_only_the_restated_reason(monkeypatch):
    seen = []

    class _Trades:
        def update_one(self, flt, upd):
            seen.append((flt, upd))
            return type("R", (), {"matched_count": 1})()

    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "_DB", type("D", (), {"trades": _Trades()})())
    assert db.update_trade_prices("k", {"reason": RESTATED, "reason_before": "STOP_LOSS",
                                        "qty": 200})
    assert seen[-1][1]["$set"] == {"qty": 200, "reason": RESTATED, "reason_before": "STOP_LOSS"}
    # any other reason is never written through this helper
    assert db.update_trade_prices("k", {"reason": "TAKE_PROFIT", "qty": 300})
    assert seen[-1][1]["$set"] == {"qty": 300}


# ------------------------------------------------- the strategy record --
def test_a_restated_trade_leaves_the_measured_kelly_sample():
    loss = _trade(ticker="A.NS", entry=100.0, exit_=95.0, reason="STOP_LOSS")
    loss.mode = "nifty200_momentum"
    blse = _restated_blse()
    before = mk.measure([loss, blse], category="nifty200_momentum")
    blse.reason, blse.reason_before = RESTATED, "STOP_LOSS"
    after = mk.measure([loss, blse], category="nifty200_momentum")
    assert (before.usable, before.excluded) == (2, 0)
    assert (after.usable, after.excluded) == (1, 1)
    assert RESTATED in mk.EXCLUDED_REASONS


def test_the_booked_reason_survives_a_save_and_an_old_record_reads_blank():
    t = _restated_blse()
    t.reason, t.reason_before = RESTATED, "STOP_LOSS"
    back = ClosedTrade.from_dict(t.to_dict())
    assert back.reason == RESTATED and back.reason_before == "STOP_LOSS"
    old = t.to_dict()
    old.pop("reason_before")
    assert ClosedTrade.from_dict(old).reason_before == ""


# ------------------------------------------------- the exit-rule check --
def _with_stop_evidence(t, value, level):
    t.trade_evidence = {"exit": {"gates": {"stop": {"state": "passed", "value": value,
                                                     "threshold": level}},
                                 "protection": {"stop": level}, "fill": {},
                                 "quote": {"source": "upstox"}}}
    return t


def test_the_exit_check_judges_the_rule_the_trade_was_sold_under():
    t = _with_stop_evidence(_restated_blse(), 150.0, 152.0)
    t.reason, t.reason_before = RESTATED, "STOP_LOSS"
    r = erc.check_trade(t)
    # the stop fired; a restated trade always carries ca_applied, so CHECK, never MET
    assert r["verdict"] == erc.CHECK and r["gate"] == "stop" and "stop-loss fired" in r["why"]
    assert r["reason"] == RESTATED and r["booked_reason"] == "STOP_LOSS"
    assert any("Relabelled" in n and "STOP_LOSS" in n for n in r["notes"])
    # the same record sold above its stop is still caught, under its booked rule
    bad = _with_stop_evidence(_restated_blse(), 160.0, 152.0)
    bad.reason, bad.reason_before = RESTATED, "STOP_LOSS"
    assert erc.check_trade(bad)["verdict"] == erc.NOT_MET


def test_a_restated_label_with_no_booked_reason_is_a_check_not_a_fault():
    t = _with_stop_evidence(_restated_blse(), 150.0, 152.0)
    t.reason = RESTATED
    r = erc.check_trade(t)
    assert r["verdict"] == erc.CHECK and "not kept" in r["why"]


# ------------------------------------------- the one-time relabel step --
def test_the_start_up_step_relabels_a_trade_restated_before_s6():
    blse = _restated_blse()
    old_id = "BLSE.NS|2026-10-01T04:05:00|2026-10-07T05:00:00|6212|STOP_LOSS"
    book_ = _Book([blse])
    cash, prices = book_.cash, (blse.entry_price, blse.exit_price, blse.qty, blse.net_pnl)
    corrected = _correction_line(blse, old_id=old_id)      # written by the tap in October
    out = ta.relabel_restated_trades(book_, [corrected], None)
    assert [x["ticker"] for x in out["relabelled"]] == ["BLSE.NS"] and out["live_changed"]
    assert blse.reason == RESTATED and blse.reason_before == "STOP_LOSS"
    assert (blse.entry_price, blse.exit_price, blse.qty, blse.net_pnl) == prices
    assert book_.cash == cash
    line = book_.decision_journal[-1]
    assert line["action"] == ta.RELABEL_ACTION and line["reason_before"] == "STOP_LOSS"
    assert line["new_id"] == ta.trade_id(blse) and line["id"].endswith("|STOP_LOSS")
    # a second run (the same October line; the trade's id has moved with its
    # reason) finds it already relabelled and writes nothing
    again = ta.relabel_restated_trades(book_, [corrected], None)
    assert again["already"] and not again["relabelled"] and len(book_.decision_journal) == 1


def test_the_start_up_step_never_relabels_a_trade_the_journal_does_not_name():
    absorbed = _restated_blse()            # split absorbed while held: a real stop
    fixed = _trade(ticker="FIX.NS", reason="STOP_LOSS")
    opened = _trade(ticker="OPN.NS", reason="STOP_LOSS")
    book_ = _Book([absorbed, fixed, opened])
    lines = [_correction_line(fixed, corporate_action=None),        # a plain price fix
             _correction_line(opened, kind="open")]                # an open-position line
    out = ta.relabel_restated_trades(book_, lines, None)
    assert out["lines"] == 0 and not out["relabelled"]
    assert [t.reason for t in book_.trades] == ["STOP_LOSS"] * 3


def test_the_start_up_step_relabels_an_archived_row_and_reports_failures():
    a = _trade(ticker="ARC.NS", reason="STOP_LOSS")
    b = _trade(ticker="BAD.NS", reason="TRAILING_STOP")
    gone = _trade(ticker="GONE.NS", reason="STOP_LOSS")
    asked = []

    def relabel(key):
        asked.append(key)
        if key.startswith("BAD.NS"):
            raise RuntimeError("archive down")
        if key.startswith("ARC.NS"):
            return {"state": "relabelled", "reason_before": "STOP_LOSS"}
        return {"state": "missing", "reason_before": ""}

    book_ = _Book([])
    lines = [_correction_line(a, where="archive"), _correction_line(b, where="archive"),
             _correction_line(gone)]
    lines.append(dict(lines[0]))                         # the same line, RAM and archive
    out = ta.relabel_restated_trades(book_, lines, relabel)
    assert [x["ticker"] for x in out["relabelled"]] == ["ARC.NS"]
    assert [x["ticker"] for x in out["failed"]] == ["BAD.NS"]
    assert [x["ticker"] for x in out["missing"]] == ["GONE.NS"]
    assert asked.count(ta.trade_id(a)) == 1 and not out["live_changed"]
    arc = [e for e in book_.decision_journal if e["ticker"] == "ARC.NS"]
    assert len(arc) == 1 and arc[0]["where"] == "archive" and arc[0]["id"] == ta.trade_id(a)


def test_a_relabelled_trade_is_still_refused_as_already_corrected(book, monkeypatch):
    t = _trade(ticker="BLSE.NS", qty=200, entry=160.08, exit_=157.47, reason="STOP_LOSS")
    t.ca_applied = ["BLSE|2026-10-06"]
    book.trades = [t]
    ta.relabel_restated_trades(book, [_correction_line(t)], None)
    assert t.reason == RESTATED
    _blse_fetchers(monkeypatch)
    q = _q(_owner().post("/trades/correct", data={"id": ta.trade_id(t)},
                         follow_redirects=False))
    assert q["corrected"] == ["0"] and "already corrected" in q["refused"][0]


class _Settings:
    def __init__(self, stored=None):
        self.stored = dict(stored or {})

    def load(self, doc_id="default"):
        return dict(self.stored) if doc_id == "migrations" else {}

    def save(self, values, doc_id="default"):
        assert doc_id == "migrations"
        self.stored.update(values)


class _Sched:
    def __init__(self):
        self.jobs = []

    def add_job(self, func, trigger, **kw):
        self.jobs.append((func, trigger, kw))


def _wire(monkeypatch, book_, settings, archive=(), save_ok=True, archive_error=None,
          tmp_path=None, on_read=None, relabel=None):
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "recovered_pending", lambda: False)
    monkeypatch.setattr(db, "load_settings", settings.load)
    monkeypatch.setattr(db, "load_settings_strict", settings.load)
    monkeypatch.setattr(db, "save_settings", settings.save)

    def find(actions, limit=20000, max_time_ms=180000):
        assert set(actions) == {"TRADE_PRICE_CORRECTED", ta.RELABEL_ACTION}
        if on_read:
            on_read()
        if archive_error:
            raise archive_error
        return list(archive)
    monkeypatch.setattr(db, "find_journal_archive_lines", find)
    monkeypatch.setattr(db, "relabel_archived_trade",
                        relabel or (lambda key: {"state": "missing", "reason_before": ""}))
    monkeypatch.setattr(state, "portfolio", lambda: book_)
    spill_dir = tmp_path or Path("/nonexistent-s6-test")
    monkeypatch.setattr(state, "_overflow_path", lambda p: str(spill_dir / "journal_overflow.jsonl"))
    sched = _Sched()
    monkeypatch.setattr(scheduler, "_SCHED", sched)
    book_._durable_book_loaded = True
    book_.save = lambda: save_ok
    return sched


def test_the_start_up_job_stores_its_marker_only_after_the_relabel_is_saved(monkeypatch):
    blse = _restated_blse()
    book_ = _Book([blse])
    settings = _Settings()
    _wire(monkeypatch, book_, settings, archive=[_correction_line(blse)])
    res = scheduler.restated_reason_relabel()
    assert res["status"] == "done" and blse.reason == RESTATED
    key = "BLSE.NS|2026-10-01T04:05:00|2026-10-07T05:00:00|12424"
    assert settings.stored == {scheduler.RESTATED_RELABEL_MARKER: True,
                               scheduler.RESTATED_RELABEL_LIVE: [
                                   {"key": key, "reason_before": "STOP_LOSS"}]}
    assert scheduler.restated_reason_relabel()["status"] == "done_before"


def test_a_book_an_older_build_saved_over_is_relabelled_again(monkeypatch):
    """Review of 15 Dec (critic C1): a new deploy relabels and stores the
    marker, then fails its health check; the old build still serving saves its
    own copy of the book (BLSE: STOP_LOSS again). The next start-up of the new
    build relabels it again instead of trusting the marker."""
    blse = _restated_blse()                          # the book as the old build saved it
    book_ = _Book([blse])
    key = "BLSE.NS|2026-10-01T04:05:00|2026-10-07T05:00:00|12424"
    settings = _Settings({scheduler.RESTATED_RELABEL_MARKER: True,
                          scheduler.RESTATED_RELABEL_LIVE: [{"key": key, "reason_before": "STOP_LOSS"}]})
    saves = []
    _wire(monkeypatch, book_, settings, archive_error=AssertionError("no archive read"))
    book_.save = lambda: saves.append(1) or True
    res = scheduler.restated_reason_relabel()
    assert res["status"] == "reapplied" and blse.reason == RESTATED and blse.reason_before == "STOP_LOSS"
    line = book_.decision_journal[-1]
    assert line["action"] == ta.RELABEL_ACTION and line["reapplied"] == "relabel" and saves == [1]
    # once it reads relabelled again, later start-ups change nothing
    assert scheduler.restated_reason_relabel()["status"] == "done_before" and saves == [1]


def test_a_reapply_whose_save_is_refused_tries_again(monkeypatch):
    blse = _restated_blse()
    book_ = _Book([blse])
    key = "BLSE.NS|2026-10-01T04:05:00|2026-10-07T05:00:00|12424"
    settings = _Settings({scheduler.RESTATED_RELABEL_MARKER: True,
                          scheduler.RESTATED_RELABEL_LIVE: [{"key": key, "reason_before": "STOP_LOSS"}]})
    sched = _wire(monkeypatch, book_, settings, save_ok=False)
    assert scheduler.restated_reason_relabel()["status"] == "reapply_unsaved"
    assert len(sched.jobs) == 1


def test_a_failed_archive_relabel_stores_no_marker(monkeypatch):
    t = _trade(ticker="ARC.NS", reason="STOP_LOSS")
    book_ = _Book([])
    settings = _Settings()

    def down(key):
        raise RuntimeError("archive write timed out")
    sched = _wire(monkeypatch, book_, settings, archive=[_correction_line(t, where="archive")],
                  relabel=down)
    res = scheduler.restated_reason_relabel()
    assert res["status"] == "incomplete" and res["failed"] and settings.stored == {}
    assert len(sched.jobs) == 1


def test_a_busy_book_makes_the_job_try_again(monkeypatch):
    from contextlib import contextmanager

    import trading.modes as modes
    blse = _restated_blse()
    book_ = _Book([blse])
    settings = _Settings()
    sched = _wire(monkeypatch, book_, settings, archive=[_correction_line(blse)])

    @contextmanager
    def busy(timeout=None):
        raise modes.ModeBusy("a scan holds the book")
        yield
    monkeypatch.setattr(modes, "holding_mode_lock", busy)
    res = scheduler.restated_reason_relabel()
    assert res["status"] == "busy" and settings.stored == {} and blse.reason == "STOP_LOSS"
    assert len(sched.jobs) == 1 and sched.jobs[0][2]["kwargs"] == {"attempt": 2}


@pytest.mark.parametrize("case", ["journal_unread", "save_refused", "book_not_durable"])
def test_the_start_up_job_retries_when_it_could_not_finish(monkeypatch, case):
    blse = _restated_blse()
    book_ = _Book([blse])
    settings = _Settings()
    sched = _wire(monkeypatch, book_, settings, archive=[_correction_line(blse)],
                  save_ok=(case != "save_refused"),
                  archive_error=RuntimeError("timeout") if case == "journal_unread" else None)
    if case == "book_not_durable":
        # a start-up whose first book read was refused runs on a fallback book
        # with none of the live trades - every line would read "not found"
        book_._durable_book_loaded = False
    res = scheduler.restated_reason_relabel()
    assert res["status"] == ("incomplete" if case == "save_refused" else case)
    assert settings.stored == {}
    # it tries again in 15 minutes, as the next attempt
    assert len(sched.jobs) == 1 and sched.jobs[0][2]["kwargs"] == {"attempt": 2}
    if case != "save_refused":
        assert blse.reason == "STOP_LOSS" and book_.decision_journal == []


def test_the_retries_stop_after_the_last_try(monkeypatch):
    book_ = _Book([])
    sched = _wire(monkeypatch, book_, _Settings(), archive_error=RuntimeError("timeout"))
    res = scheduler.restated_reason_relabel(attempt=scheduler.RESTATED_RELABEL_TRIES)
    assert res["status"] == "journal_unread" and res["retry"] is False and sched.jobs == []


def test_a_line_a_save_moves_out_of_memory_during_the_read_is_not_lost(monkeypatch):
    """The in-memory journal is copied BEFORE the archive is read: a save in
    between moves the front of RAM to the archive, after the archive read."""
    blse = _restated_blse()
    book_ = _Book([blse])
    book_.decision_journal.append(_correction_line(blse))
    settings = _Settings()
    _wire(monkeypatch, book_, settings, archive=[],
          on_read=lambda: book_.decision_journal.clear())      # trimmed meanwhile
    assert scheduler.restated_reason_relabel()["status"] == "done"
    assert blse.reason == RESTATED


def test_lines_waiting_in_the_overflow_file_are_read(monkeypatch, tmp_path):
    import json as _json
    blse = _restated_blse()
    book_ = _Book([blse])
    (tmp_path / "journal_overflow.jsonl").write_text(_json.dumps(_correction_line(blse)) + "\n")
    _wire(monkeypatch, book_, _Settings(), archive=[], tmp_path=tmp_path)
    assert scheduler.restated_reason_relabel()["status"] == "done"
    assert blse.reason == RESTATED


def test_an_archive_relabel_whose_journal_line_was_lost_is_journaled_late(monkeypatch):
    """An earlier start-up relabelled an archived row, then its book save (and
    so its journal line) never landed: the next start-up writes the line."""
    t = _trade(ticker="ARC.NS", reason="STOP_LOSS")
    book_ = _Book([])
    settings = _Settings()
    _wire(monkeypatch, book_, settings, archive=[_correction_line(t, where="archive")],
          relabel=lambda key: {"state": "already", "reason_before": "STOP_LOSS"})
    res = scheduler.restated_reason_relabel()
    assert res["status"] == "done" and settings.stored
    lines = [e for e in book_.decision_journal if e["action"] == ta.RELABEL_ACTION]
    assert len(lines) == 1 and lines[0]["journaled_late"] is True
    assert lines[0]["reason_before"] == "STOP_LOSS" and lines[0]["id"] == ta.trade_id(t)


def test_no_late_line_when_the_archive_already_holds_one(monkeypatch):
    t = _trade(ticker="ARC.NS", reason="STOP_LOSS")
    book_ = _Book([])
    earlier = {"action": ta.RELABEL_ACTION, "id": ta.trade_id(t), "new_id": ta.trade_id(t),
               "ts": "2026-12-15T00:05:00"}
    _wire(monkeypatch, book_, _Settings(), archive=[_correction_line(t, where="archive"), earlier],
          relabel=lambda key: {"state": "already", "reason_before": "STOP_LOSS"})
    assert scheduler.restated_reason_relabel()["status"] == "done"
    assert book_.decision_journal == []


def test_a_line_this_build_wrote_is_left_to_the_tap(monkeypatch):
    t = _trade(ticker="NEW.NS", reason=RESTATED)
    line = {**_correction_line(t), "reason_before": "STOP_LOSS", "reason_after": RESTATED}
    asked = []
    out = ta.relabel_restated_trades(_Book([]), [line],
                                     lambda key: asked.append(key) or {"state": "already"})
    assert out["lines"] == 0 and asked == []


def test_the_start_up_job_reads_the_in_memory_journal_too(monkeypatch):
    blse = _restated_blse()
    book_ = _Book([blse])
    book_.decision_journal.append(_correction_line(blse))
    settings = _Settings()
    _wire(monkeypatch, book_, settings, archive=[])
    assert scheduler.restated_reason_relabel()["status"] == "done"
    assert blse.reason == RESTATED


def test_the_start_up_job_is_scheduled_after_start_up_not_inside_it(monkeypatch):
    monkeypatch.setenv("DAILY_SCHEDULER", "1")
    monkeypatch.delenv("INTRADAY_SCHEDULER", raising=False)
    monkeypatch.setenv("SB_SCHEDULER_NO_START", "1")
    monkeypatch.setattr(scheduler, "_SCHED", None)
    scheduler.start_if_enabled()
    job = scheduler._SCHED.get_job("restated_reason_relabel")
    assert job is not None and job.func is scheduler.restated_reason_relabel
    run = job.trigger.run_date
    assert run.tzinfo is not None
    from datetime import datetime as _dt
    ahead = (run - _dt.now(run.tzinfo)).total_seconds()
    assert 200 < ahead <= scheduler.RESTATED_RELABEL_DELAY_S + 5


# ----------------------------------------------------------- the screens --
def test_closed_trades_and_the_csv_show_the_booked_reason(book, tmp_path):
    blse = _restated_blse()
    blse.reason, blse.reason_before = RESTATED, "STOP_LOSS"
    book.trades = [blse]
    page = _owner().get("/trades").text
    assert RESTATED in page and "data-trade-reason-before" in page and "sold as STOP_LOSS" in page
    book.cfg = state.cfg()
    rows = list(csv.reader(open(write_trades_csv(book))))
    assert rows[0][-1] == "reason_before"
    assert rows[1][rows[0].index("reason")] == RESTATED and rows[1][-1] == "STOP_LOSS"


def test_the_trade_check_names_the_reason_it_was_sold_under(book):
    blse = _with_stop_evidence(_restated_blse(), 150.0, 152.0)
    blse.reason, blse.reason_before = RESTATED, "STOP_LOSS"
    book.trades = [blse]
    page = _owner().get("/trades?check=1").text
    assert 'data-exit-rule-flag="BLSE.NS"' in page and "data-exit-rule-booked" in page
    assert "(sold as STOP_LOSS)" in page


# ------------------------------------------------- the database helpers --
class _FakeTrades:
    def __init__(self, rows):
        self.rows = rows

    def find_one(self, flt, proj=None):
        row = self.rows.get(flt["_id"])
        return dict(row) if row else None

    def update_one(self, flt, upd):
        row = self.rows.get(flt["_id"])
        ok = row is not None and row.get("reason") == flt.get("reason")
        if ok:
            row.update(upd["$set"])
        return type("R", (), {"matched_count": int(ok)})()


def test_the_archive_relabel_keeps_the_booked_reason_once(monkeypatch):
    rows = {"a": {"reason": "STOP_LOSS"}, "b": {"reason": RESTATED, "reason_before": "TRAILING_STOP"}}
    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "_DB", type("D", (), {"trades": _FakeTrades(rows)})())
    assert db.relabel_archived_trade("a") == {"state": "relabelled", "reason_before": "STOP_LOSS"}
    assert rows["a"] == {"reason": RESTATED, "reason_before": "STOP_LOSS"}
    assert db.relabel_archived_trade("a")["state"] == "already"     # never overwrites the booked one
    assert rows["a"]["reason_before"] == "STOP_LOSS"
    assert db.relabel_archived_trade("b") == {"state": "already", "reason_before": "TRAILING_STOP"}
    assert db.relabel_archived_trade("zz")["state"] == "missing"


def test_a_cut_off_archive_read_is_refused_not_taken_as_complete(monkeypatch):
    rows = [{"_id": f"j{i}", "action": "TRADE_PRICE_CORRECTED", "ts": f"t{i:03d}"} for i in range(4)]

    class _Cur:
        def __init__(self, rows):
            self.rows = rows

        def sort(self, *a):
            return self

        def limit(self, n):
            return _Cur(self.rows[:n])

        def max_time_ms(self, ms):
            return self

        def __iter__(self):
            return iter(self.rows)

    asked = []

    class _Arch:
        def find(self, flt):
            asked.append(flt)
            return _Cur(rows)

    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "_DB", type("D", (), {"journal_archive": _Arch()})())
    import web.journal_storage as js
    monkeypatch.setattr(js, "decoded", lambda r: dict(r))
    assert len(db.find_journal_archive_lines(("TRADE_PRICE_CORRECTED", "X"), limit=4)) == 4
    assert asked[-1] == {"action": {"$in": ["TRADE_PRICE_CORRECTED", "X"]}}
    with pytest.raises(RuntimeError, match="truncated"):
        db.find_journal_archive_lines(("TRADE_PRICE_CORRECTED",), limit=3)


def test_the_database_helpers_raise_when_they_cannot_read(monkeypatch):
    monkeypatch.setattr(db, "_CONNECTED", False)
    with pytest.raises(RuntimeError):
        db.relabel_archived_trade("a")
    with pytest.raises(RuntimeError):
        db.find_journal_archive_lines(("TRADE_PRICE_CORRECTED",))


def test_the_recheck_waits_for_the_durable_book(monkeypatch):
    blse = _restated_blse()
    book_ = _Book([blse])
    key = "BLSE.NS|2026-10-01T04:05:00|2026-10-07T05:00:00|12424"
    settings = _Settings({scheduler.RESTATED_RELABEL_MARKER: True,
                          scheduler.RESTATED_RELABEL_LIVE: [{"key": key, "reason_before": "STOP_LOSS"}]})
    sched = _wire(monkeypatch, book_, settings)
    book_._durable_book_loaded = False
    assert scheduler.restated_reason_relabel()["status"] == "book_not_durable"
    assert blse.reason == "STOP_LOSS" and book_.decision_journal == [] and len(sched.jobs) == 1


# ------------------------------------------------- fix review (15 Dec) --
def test_a_retry_after_a_refused_save_stores_no_marker_until_a_save_lands(monkeypatch):
    """Try 1 relabels in memory and its save is refused; try 2 finds its own
    unsaved relabel as 'already' - it must still confirm a save first."""
    blse = _restated_blse()
    book_ = _Book([blse])
    settings = _Settings()
    _wire(monkeypatch, book_, settings, archive=[_correction_line(blse)], save_ok=False)
    assert scheduler.restated_reason_relabel()["status"] == "incomplete"
    res = scheduler.restated_reason_relabel(attempt=2)
    assert res["status"] == "incomplete" and settings.stored == {}
    book_.save = lambda: True
    assert scheduler.restated_reason_relabel(attempt=3)["status"] == "done" and settings.stored


def test_the_recheck_relabels_a_restatement_an_older_build_journaled_meanwhile(monkeypatch):
    """After a failed deploy the old build's tap restates trade Y (no
    reason_after); the next start-up of the new build relabels it and keeps it
    in the record beside the marker."""
    blse = _restated_blse()
    blse.reason, blse.reason_before = RESTATED, "STOP_LOSS"
    y = _trade(ticker="Y.NS", reason="TRAILING_STOP")
    book_ = _Book([blse, y])
    book_.decision_journal.append(_correction_line(y))
    key = ta.restate_key(blse)
    settings = _Settings({scheduler.RESTATED_RELABEL_MARKER: True,
                          scheduler.RESTATED_RELABEL_LIVE: [{"key": key, "reason_before": "STOP_LOSS"}]})
    _wire(monkeypatch, book_, settings, archive_error=AssertionError("no archive read"))
    res = scheduler.restated_reason_relabel()
    assert res["status"] == "reapplied" and y.reason == RESTATED and y.reason_before == "TRAILING_STOP"
    assert [x["key"] for x in settings.stored[scheduler.RESTATED_RELABEL_LIVE]] == [key, ta.restate_key(y)]


def test_the_recheck_restores_a_booked_reason_an_older_build_dropped():
    blse = _restated_blse()
    blse.reason, blse.reason_before = RESTATED, ""          # an older build kept only the label
    book_ = _Book([blse])
    live = [{"key": ta.restate_key(blse), "reason_before": "STOP_LOSS"}]
    assert ta.needs_reapply(book_, live)
    assert ta.reapply_relabels(book_, live) == [ta.restate_key(blse)]
    assert blse.reason == RESTATED and blse.reason_before == "STOP_LOSS"
    assert book_.decision_journal[-1]["reapplied"] == "restore"


def test_the_recheck_leaves_a_twin_with_another_reason_alone():
    """A danger half-sell and the stop on the rest close at the same moment
    with the same quantity: same key, different trades."""
    stop = _restated_blse()
    twin = _restated_blse()
    twin.reason = "DANGER_EXIT_HALF (ATR Shock + Close Low)"
    book_ = _Book([stop, twin])
    live = [{"key": ta.restate_key(stop), "reason_before": "STOP_LOSS"}]
    assert ta.reapply_relabels(book_, live) == [ta.restate_key(stop)]
    assert stop.reason == RESTATED and twin.reason.startswith("DANGER_EXIT_HALF")


def test_no_late_line_for_a_row_this_builds_tap_already_relabelled():
    t = _trade(ticker="ARC.NS", reason="STOP_LOSS")
    old = _correction_line(t, where="archive")
    tapped = {**_correction_line(t, where="archive"), "ts": "2026-12-15T10:00:00",
              "reason_before": "STOP_LOSS", "reason_after": RESTATED}
    book_ = _Book([])
    out = ta.relabel_restated_trades(book_, [old, tapped],
                                     lambda key: {"state": "already", "reason_before": "STOP_LOSS"})
    assert out["already"] and book_.decision_journal == []


def test_a_line_seen_in_memory_and_in_the_archive_counts_once():
    """A saved line carries _id in memory; the archive returns it without."""
    blse = _restated_blse()
    in_ram = {**_correction_line(blse), "_id": "mars-journal:abc"}
    archived = _correction_line(blse)
    out = ta.relabel_restated_trades(_Book([blse]), [in_ram, archived], None)
    assert out["lines"] == 1 and len(out["relabelled"]) == 1 and len(out["live"]) == 1
