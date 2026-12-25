"""Row S57 (owner, 25 Dec 2026: "keep 90 days"): old scan refusals go into a file,
the file is checked, and only then they leave the journal. Everything else stays.

The database here is a small stand-in that keeps bytes, as a server does. With
SB_TEST_MONGO=mongodb://... the same tests run on a real server (release record)."""
from __future__ import annotations

import ast
import json
import lzma
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import bson
import pytest
from bson.raw_bson import RawBSONDocument
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError

from web import db, journal_files as jf, journal_storage, state, storage_care

DAY, DUE = "2026-11-12", "2027-02-11"           # the first day of such lines, and the first evening it may go


# ------------------------------------------------------------------ the stand-in

def _fits(doc, q):
    for k, want in (q or {}).items():
        have = doc.get(k)
        if isinstance(want, dict):
            for op, v in want.items():
                ok = {"$gte": lambda: isinstance(have, type(v)) and have >= v, "$lt": lambda: isinstance(have, type(v)) and have < v,
                      "$in": lambda: have in v}[op]()
                if not ok:
                    return False
        elif have != want:
            return False
    return True


class Cur:
    def __init__(self, rows): self.rows = rows
    def sort(self, keys):
        for k, d in reversed(keys):
            self.rows.sort(key=lambda r: str(r[1].get(k)), reverse=d < 0)
        return self
    def limit(self, n): self.rows = self.rows[:n]; return self
    def batch_size(self, n): return self
    def max_time_ms(self, n): return self
    def __iter__(self): return iter([r[0] for r in self.rows])


class Coll:
    def __init__(self, data=None, raw=False): self.data, self.raw = {} if data is None else data, raw
    def with_options(self, codec_options=None, **k):
        return Coll(self.data, bool(codec_options and codec_options.document_class is RawBSONDocument))
    def find(self, q=None, proj=None):
        return Cur([(RawBSONDocument(b) if self.raw else bson.decode(b), bson.decode(b)) for b in list(self.data.values()) if _fits(bson.decode(b), q)])
    def find_one(self, q=None, proj=None): return next(iter(self.find(q)), None)
    def insert_one(self, d):
        if d["_id"] in self.data: raise DuplicateKeyError("taken")
        self.data[d["_id"]] = bson.encode(d)
    def insert_many(self, docs, ordered=True):
        for d in docs: self.data[d["_id"]] = bytes(d.raw) if isinstance(d, RawBSONDocument) else bson.encode(d)
    def replace_one(self, q, d, upsert=False):
        if upsert or q["_id"] in self.data: self.data[q["_id"]] = bson.encode(d)
    def update_one(self, q, u, upsert=False):
        row = self.find_one(q)
        if row is None and upsert:
            self.insert_one({"_id": q["_id"], **u["$set"]})
        elif row is not None:
            self.data[row["_id"]] = bson.encode({**row, **u["$set"]})
        return SimpleNamespace(matched_count=int(row is not None))
    def delete_many(self, q):
        ids = [k for k, b in self.data.items() if _fits(bson.decode(b), q)]
        for k in ids: del self.data[k]
        return SimpleNamespace(deleted_count=len(ids))
    def delete_one(self, q): return self.delete_many(q)
    def count_documents(self, q): return len(list(self.find(q)))
    def bulk_write(self, ops, ordered=False):
        for op in ops: self.data.setdefault(op._filter["_id"], bson.encode(op._doc["$setOnInsert"]))
        return SimpleNamespace(acknowledged=True)


class DB:
    def __init__(self): self.colls = {}
    def __getitem__(self, n): return self.colls.setdefault(n, Coll())


@pytest.fixture
def source():
    url = os.environ.get("SB_TEST_MONGO")
    if not url:
        yield DB()
        return
    import pymongo
    client, name = pymongo.MongoClient(url), "s57_" + uuid.uuid4().hex[:8]
    yield client[name]
    client.drop_database(name)


# ------------------------------------------------------------------ lines

def line(ts=f"{DAY}T05:00:00.000001+00:00", action="SCAN_DECISION", path="scan", outcome="blocked", **more):
    ident = uuid.uuid4().hex
    gates = {f"gate_{i}": {"state": "skipped", "value": None, "threshold": 0.4 + i, "reason": "Not reached on this path – ₹", "role": "gate"} for i in range(12)}
    return {"ts": ts, "action": action, "ticker": "TCS.NS", "mode": "swing", "decision_id": ident, "why": outcome,
            "evidence": {"schema": 1, "id": ident, "path": path, "outcome": outcome, "at": ts, "gates": gates, "n": 3, "x": 1e-7}, **more}


def put(source, *rows):
    assert journal_storage.append(source["journal_archive"], list(rows))
    return [r["_id"] for r in rows]


def ids(source): return {r["_id"] for r in source["journal_archive"].find({}, {"_id": 1})}
def book(source): return {r["_id"]: r for r in source["journal_archive"].find({})}
def head(source, day=DAY): return source[jf.FILES].find_one({"_id": day})


STAY = {
    "a buy": dict(outcome="bought"), "an order that waits": dict(path="owner_limit", outcome="waiting"),
    "the owner's buy, refused": dict(path="owner_market"), "the owner's limit order": dict(path="owner_limit"),
    "the owner's strategy batch": dict(path="owner_strategy_batch"), "an import": dict(path="owner_import", outcome="imported"),
    "a direct buy": dict(path="direct"), "an exit check": dict(action="EXIT_DECISION", path="exit", outcome="held"),
    "a sale": dict(action="SELL"), "a stop change": dict(action="TRADE_AMENDMENT"), "a line of a trade": dict(trade_id="t1"),
    "an outcome not known": dict(outcome="something new"), "a clock not known": dict(ts=f"{DAY}T05:00:00"),
}


@pytest.mark.parametrize("what", STAY)
def test_everything_that_is_not_a_scan_refusal_stays(source, what):
    stays, goes = put(source, line(**STAY[what])), put(source, line())
    assert jf.file_old_lines(source, DUE)["lines"] == 1
    assert ids(source) == set(stays) and goes[0] not in ids(source)


def test_the_batch_mark_alone_keeps_a_line_and_so_does_a_line_without_its_record():
    ok = line()
    assert jf.refusal(ok)
    ok["evidence"]["strategy_batch"] = {"id": 1}
    assert not jf.refusal(ok)
    assert not jf.refusal({**line(), "evidence": None}) and not jf.refusal({"action": "SCAN_DECISION"})


@pytest.mark.parametrize("path", ["scan", "ocean"])
@pytest.mark.parametrize("outcome", ["blocked", "unavailable", "not_selected"])
def test_the_six_kinds_that_go(source, path, outcome):
    put(source, line(path=path, outcome=outcome))
    assert jf.file_old_lines(source, DUE)["lines"] == 1 and not ids(source)


# ------------------------------------------------------------------ which days

def test_a_day_goes_only_after_ninety_full_days():
    assert jf.KEEP_DAYS == 90 and jf.FIRST_DAY == DAY
    assert jf.due_days("2026-12-25") == [] and jf.due_days("2027-02-10") == []
    assert jf.due_days(DUE) == [DAY] and jf.due_days("2027-02-13") == [DAY, "2026-11-13", "2026-11-14"]


def test_the_day_is_the_day_in_india(source):
    before, first, last, after = (put(source, line(ts=t))[0] for t in (
        "2026-11-11T18:29:59.999999+00:00", "2026-11-11T18:30:00+00:00", "2026-11-12T18:29:59.999999+00:00", "2026-11-12T18:30:00+00:00"))
    out = jf.file_old_lines(source, DUE)
    assert out["days"] == [DAY] and out["lines"] == 2 and ids(source) == {before, after}


def test_a_day_that_is_not_old_enough_cannot_be_asked_for(source):
    one = put(source, line())
    with pytest.raises(jf.Stop, match="not older than 90 days"):
        jf.file_day(source, DAY, "2027-02-10")
    assert ids(source) == set(one) and head(source) is None


# ------------------------------------------------------------------ the file

def test_the_file_holds_the_same_lines_and_they_can_be_put_back(source, monkeypatch):
    monkeypatch.setattr(jf, "PIECE", 150)                                          # several pieces, cut inside lines
    monkeypatch.setattr(jf, "BATCH", 7)
    old = [line(ts=f"{DAY}T05:{i:02d}:00.{i:06d}+00:00") for i in range(40)]
    old[3]["evidence"]["n"] = 2 ** 40
    old[4]["evidence"]["gates"]["gate_1"]["reason"] = "two\nlines \u2028 and ₹"
    put(source, *old, line(outcome="bought"))
    before = book(source)
    out = jf.file_old_lines(source, DUE)
    h = head(source)
    assert out["lines"] == h["lines"] == h["removed"] == 40 and h["state"] == "done" and h["pieces"] > 3 and not out["error"]
    assert len(ids(source)) == 1
    plain = [json.loads(t) for t in lzma.decompress(b"".join(jf.pieces(source[jf.PARTS], h))).decode().split("\n")[:-1]]
    assert [p["_id"] for p in plain] == [r["_id"] for r in old] and plain[0]["evidence"]["gates"] == old[0]["evidence"]["gates"]
    journal_storage.append(source["journal_archive"], [jf._doc(t) for t in jf.read_day(source[jf.PARTS], h)])
    assert book(source) == before                                                  # byte for byte the same records


def test_a_large_file_is_unpacked_a_little_at_a_time(source):
    big = line()
    big["evidence"]["gates"]["gate_1"]["reason"] = "the same words again and again " * 100_000       # 3 MB of text in a few KB
    put(source, big, line())
    assert jf.file_old_lines(source, DUE)["lines"] == 2 and not ids(source)


def test_a_day_without_refusals_needs_no_file(source):
    one = put(source, line(outcome="bought"))
    out = jf.file_old_lines(source, DUE)
    assert out == {"days": [], "lines": 0, "bytes": 0, "error": "", "busy": False, "left": 0}
    assert head(source)["state"] == "empty" and not list(source[jf.PARTS].find({})) and ids(source) == set(one)


def test_a_line_that_cannot_be_read_or_kept_exactly_stays(source, monkeypatch):
    good, odd, broken = put(source, line(), line(ticker="ODD.NS"), line(ticker="BAD.NS"))
    row = source["journal_archive"].find_one({"_id": broken})
    row["_mars_journal_bson"]["sha256"] = "0" * 64
    source["journal_archive"].replace_one({"_id": broken}, row)
    real = jf._text
    monkeypatch.setattr(jf, "_text", lambda doc, raw: None if doc["ticker"] == "ODD.NS" else real(doc, raw))
    assert jf.file_old_lines(source, DUE)["lines"] == 1
    assert ids(source) == {odd, broken} and head(source)["kept"] == {"unreadable": 1, "not_exact": 1}


def test_a_form_that_changes_a_value_is_not_used():
    doc = {"_id": "a", "when": datetime(2026, 11, 12, 5), "big": bson.Int64(5), "f": 5.0, "b": b"\x01"}
    raw = bson.encode(doc)
    text = jf._text(bson.decode(raw), raw)
    assert text and bson.encode(jf._doc(text)) == raw
    assert jf._text({"_id": "a", "n": 1}, bson.encode({"_id": "a", "n": 2})) is None


# ------------------------------------------------------------------ any doubt: nothing goes

def test_a_file_that_is_not_the_same_removes_nothing_and_is_written_again(source, monkeypatch):
    rows = put(source, line(), line(ts=f"{DAY}T06:00:00+00:00"))
    real, left = jf._text, [1]

    def once_wrong(doc, raw):
        text = real(doc, raw)
        return text.replace(b'"swing"', b'"short"') if left and left.pop() else text
    monkeypatch.setattr(jf, "_text", once_wrong)
    out = jf.file_old_lines(source, DUE)
    assert "line 1" in out["error"] and "not the same as in the journal" in out["error"] and out["days"] == []
    assert ids(source) == set(rows) and head(source)["state"] == "writing"
    out = jf.file_old_lines(source, DUE)
    assert out["days"] == [DAY] and not ids(source) and len(list(source[jf.PARTS].find({}))) == 1


@pytest.mark.parametrize("late", ["one more line", "one line less"])
def test_a_line_that_comes_or_goes_while_it_is_written_stops_it(source, monkeypatch, late):
    rows = put(source, line(), line(ts=f"{DAY}T06:00:00+00:00"))
    real = jf._write

    def write(*a):
        h = real(*a)
        put(source, line(ts=f"{DAY}T07:00:00+00:00")) if late == "one more line" else source["journal_archive"].delete_one({"_id": rows[1]})
        return h
    monkeypatch.setattr(jf, "_write", write)
    assert "not the same" in jf.file_old_lines(source, DUE)["error"]
    assert len(ids(source)) == (3 if late == "one more line" else 1)


def _stopped_before_removal(source, monkeypatch, n=6):
    rows = put(source, *[line(ts=f"{DAY}T05:0{i}:00+00:00") for i in range(n)])
    with monkeypatch.context() as m:
        m.setattr(jf, "_remove", lambda *a: (_ for _ in ()).throw(OSError("the app was restarted")))
        assert "restarted" in jf.file_old_lines(source, DUE)["error"]
    assert head(source)["state"] == "checked" and ids(source) == set(rows)
    return rows


def test_a_checked_file_is_never_written_again(source, monkeypatch):
    _stopped_before_removal(source, monkeypatch)
    kept = list(source[jf.PARTS].find({}))
    monkeypatch.setattr(jf, "_write", lambda *a: pytest.fail("the only copy may already be in there"))
    monkeypatch.setattr(jf, "BATCH", 2)
    real, calls = jf._lease, [0]

    def dies_after_two(files, run):
        hold = real(files, run)

        def count():
            calls[0] += 1
            if calls[0] == 3: raise OSError("the app was restarted")
            hold()
        return count
    with monkeypatch.context() as m:
        m.setattr(jf, "_lease", dies_after_two)
        assert "restarted" in jf.file_old_lines(source, DUE)["error"]
    assert len(ids(source)) == 2 and head(source)["state"] == "checked"            # four gone, all of them in the file
    out = jf.file_old_lines(source, DUE)
    assert out["days"] == [DAY] and out["lines"] == 6 and not ids(source) and head(source)["removed"] == 2
    assert list(source[jf.PARTS].find({})) == kept and len(list(jf.read_day(source[jf.PARTS], head(source)))) == 6


@pytest.mark.parametrize("harm", ["missing", "changed", "cut", "record"])
def test_a_harmed_file_removes_nothing(source, monkeypatch, harm):
    rows = _stopped_before_removal(source, monkeypatch)
    part = source[jf.PARTS].find_one({})
    data = bytes(part["data"])
    if harm == "missing":
        source[jf.PARTS].delete_one({"_id": part["_id"]})
    elif harm == "record":
        source[jf.FILES].replace_one({"_id": DAY}, {**head(source), "lines": 5})
    else:
        source[jf.PARTS].replace_one({"_id": part["_id"]}, {**part, "data": data[:-20] if harm == "cut" else data[:40] + bytes([data[40] ^ 1]) + data[41:]})
    assert jf.file_old_lines(source, DUE)["error"] and ids(source) == set(rows) and head(source)["state"] == "checked"


def test_the_fingerprint_is_checked_before_the_last_piece_is_given_out(source, monkeypatch):
    monkeypatch.setattr(jf, "PIECE", 60)
    put(source, *[line(ts=f"{DAY}T05:0{i}:00+00:00") for i in range(5)])
    jf.file_old_lines(source, DUE)
    h, got = head(source), []
    with pytest.raises(jf.Stop, match="not the one that was written"):
        for piece in jf.pieces(source[jf.PARTS], {**h, "sha256": "0" * 64}): got.append(piece)
    assert len(got) == h["pieces"] - 1


def test_pieces_without_their_record_are_left_alone(source):
    rows = put(source, line())
    source[jf.PARTS].insert_one({"_id": f"{DAY}#00000", "data": b"perhaps the only copy"})
    assert "without its record" in jf.file_old_lines(source, DUE)["error"]
    assert ids(source) == set(rows) and source[jf.PARTS].find_one({"_id": f"{DAY}#00000"}) and head(source) is None


def test_a_record_that_says_something_unknown_stops_it(source):
    rows = put(source, line())
    source[jf.FILES].insert_one({"_id": DAY, "state": "odd"})
    assert "not known" in jf.file_old_lines(source, DUE)["error"] and ids(source) == set(rows)


# ------------------------------------------------------------------ one at a time, and in time

def test_two_copies_of_the_app_do_not_work_at_once(source):
    rows = put(source, line())
    hold = jf._lease(source[jf.FILES], "other")
    out = jf.file_old_lines(source, DUE)
    assert out["busy"] and ids(source) == set(rows)
    hold()                                                                          # still the other's
    source[jf.FILES].update_one({"_id": "lease"}, {"$set": {"until": (datetime.utcnow() - timedelta(minutes=1)).isoformat()}})
    assert jf.file_old_lines(source, DUE)["days"] == [DAY]                          # the other one died
    with pytest.raises(jf.Busy):
        hold()
    assert source[jf.FILES].find_one({"_id": "lease"}) is None


def test_a_run_that_lost_its_turn_removes_nothing_more(source, monkeypatch):
    rows = put(source, *[line(ts=f"{DAY}T05:0{i}:00+00:00") for i in range(4)])
    real = jf._check

    def check(*a):
        real(*a)
        source[jf.FILES].update_one({"_id": "lease"}, {"$set": {"run": "another"}})
    monkeypatch.setattr(jf, "_check", check)
    out = jf.file_old_lines(source, DUE)
    assert out["busy"] and "took over" in out["error"] and ids(source) == set(rows)
    assert source[jf.FILES].find_one({"_id": "lease"})["run"] == "another"          # and the other's turn is not given back


def test_oldest_first_and_no_new_day_after_the_time_is_used(source, monkeypatch):
    put(source, line(), line(ts="2026-11-13T05:00:00+00:00"), line(ts="2026-11-14T05:00:00+00:00"))
    clock = [0.0]
    monkeypatch.setattr(jf.time, "monotonic", lambda: clock[0])
    real = jf.file_day

    def slow(*a):
        clock[0] += 400
        return real(*a)
    monkeypatch.setattr(jf, "file_day", slow)
    out = jf.file_old_lines(source, "2027-02-13")
    assert out["days"] == [DAY, "2026-11-13"] and out["left"] == 1 and len(ids(source)) == 1
    assert jf.file_old_lines(source, "2027-02-13")["days"] == ["2026-11-14"] and not ids(source)


# ------------------------------------------------------------------ the evening job

@pytest.fixture
def live(source, monkeypatch):
    from web import clock
    docs, book_ = {}, SimpleNamespace(decision_journal=[], saves=0, positions={}, trades=[], scan_history=[], cfg=state.cfg())
    book_.save = lambda: setattr(book_, "saves", book_.saves + 1)
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "_DB", source)
    monkeypatch.setattr(db, "save_settings", lambda d, doc_id="default": docs.setdefault(doc_id, {}).update(d) or True)
    monkeypatch.setattr(db, "load_settings", lambda doc_id="default": docs.get(doc_id) or {})
    monkeypatch.setattr(state, "portfolio", lambda: book_)
    monkeypatch.setattr(jf, "LAST", {})
    out = SimpleNamespace(source=source, docs=docs, book=book_, day=lambda d: monkeypatch.setattr(clock, "ist_today_iso", lambda: d))
    out.day(DUE)
    return out


def test_the_job_says_in_the_journal_what_it_did(live):
    put(live.source, line(), line(ts=f"{DAY}T06:00:00+00:00"), line(outcome="bought"))
    jf.run()
    said = live.book.decision_journal
    assert [r["action"] for r in said] == ["OLD_REFUSALS_FILED"] and said[0]["lines"] == 2 and said[0]["days"] == [DAY]
    assert "2 lines" in said[0]["why"] and "12 Nov 2026" in said[0]["why"] and live.book.saves == 1
    assert live.docs[jf.STATUS_DOC]["last"]["error"] == "" and jf.status()["last_run"]["lines"] == 2
    jf.run()
    assert len(said) == 1 and live.book.saves == 1                                  # nothing left, nothing said


def test_a_run_that_stops_says_why_and_the_next_one_goes_on(live, monkeypatch):
    rows = put(live.source, line())
    with monkeypatch.context() as m:
        m.setattr(jf, "_check", lambda *a: (_ for _ in ()).throw(jf.Stop("line 1 is not the same")))
        jf.run()
    said = live.book.decision_journal
    assert [r["action"] for r in said] == ["OLD_REFUSALS_NOT_FILED"] and "line 1 is not the same" in said[0]["why"]
    assert ids(live.source) == set(rows) and jf.section()["error"] == "line 1 is not the same"
    jf.run()
    assert not ids(live.source) and jf.section()["error"] == ""


def test_before_the_first_day_is_due_the_database_is_not_asked(live, monkeypatch):
    live.day("2027-02-10")
    monkeypatch.setattr(db, "is_connected", lambda: pytest.fail("not needed"))
    assert jf.run()["days"] == [] and jf.status()["last_run"]["at"] and not live.book.decision_journal
    assert jf.status()["first_removal"] == DUE


def test_the_job_never_raises_and_another_copys_turn_is_not_an_error(live, monkeypatch):
    put(live.source, line())
    jf._lease(live.source[jf.FILES], "other")
    assert jf.run()["busy"] and not live.book.decision_journal
    monkeypatch.setattr(db, "is_connected", lambda: False)
    assert "not connected" in jf.run()["error"]
    monkeypatch.setattr(db, "is_connected", lambda: (_ for _ in ()).throw(OSError("gone")))
    assert "OSError" in jf.run()["error"]


def test_it_runs_every_evening_after_the_market(monkeypatch):
    from web import scheduler
    src = Path(scheduler.__file__).read_text()
    call = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "add_job"
                and any(k.arg == "id" and getattr(k.value, "value", None) == "journal_files" for k in n.keywords))
    kw = {k.arg: getattr(k.value, "value", None) for k in call.keywords}
    assert (kw["hour"], kw["minute"], kw["max_instances"]) == (23, 10, 1) and "day_of_week" not in kw


# ------------------------------------------------------------------ Reports, the download, /healthz

@pytest.fixture
def page(live, monkeypatch):
    from web import auth
    from web.main import app
    who = {"email": "o", "role": "owner", "name": "o"}
    monkeypatch.setattr(auth, "current_user", lambda r: dict(who) if who else None)
    monkeypatch.setattr("web.routes.reports_routes._generate_all", dict)
    monkeypatch.setattr("web.routes.reports_routes._watchlist_entries", list)
    live.who, live.web = who, TestClient(app)
    live.text = lambda: " ".join(live.web.get("/reports").text.split())
    return live


def test_reports_says_what_goes_next_and_lists_the_files(page):
    page.day("2026-12-25")
    body = page.text()
    assert "Next: the lines of 12 Nov 2026, on the evening of 11 Feb 2027" in body and "No file yet: nothing is that old." in body
    page.day("2027-03-10")
    put(page.source, line(), line(ts="2026-11-13T05:00:00+00:00"), line(ts="2026-12-01T05:00:00+00:00"))
    jf.run()
    body = page.text()
    assert "November 2026 (12 Nov to 13 Nov 2026): 2 lines" in body and "December 2026 (1 Dec 2026): 1 line," in body
    assert body.index("December 2026") < body.index("November 2026 (") and "/reports/scan-refusals/2026-11.jsonl.xz" in body
    assert "Next: the lines of 10 Dec 2026, on the evening of 11 Mar 2027" in body  # the 9th was due this evening and is done


def test_the_download_is_the_months_lines_and_the_owners_only(page):
    page.day("2027-03-10")
    rows = put(page.source, line(), line(ts="2026-11-13T05:00:00+00:00"), line(ts="2026-12-01T05:00:00+00:00"))
    jf.run()
    r = page.web.get("/reports/scan-refusals/2026-11.jsonl.xz")
    got = [json.loads(t)["_id"] for t in lzma.decompress(r.content).decode().splitlines()]
    assert got == rows[:2] and int(r.headers["content-length"]) == len(r.content)
    assert "mars_scan_refusals_2026-11.jsonl.xz" in r.headers["content-disposition"]
    for bad in ("2026-10", "2026-13", "2026-1", "..", "2026-11-12"):
        r = page.web.get(f"/reports/scan-refusals/{bad}.jsonl.xz", follow_redirects=False)
        assert r.status_code in (303, 404), bad
    page.who["role"] = "viewer"
    assert page.web.get("/reports/scan-refusals/2026-11.jsonl.xz", follow_redirects=False).headers["location"] == "/reports"
    page.who.clear()
    assert page.web.get("/reports/scan-refusals/2026-11.jsonl.xz", follow_redirects=False).headers["location"] == "/login"


def test_a_harmed_file_is_not_handed_out_as_whole(page):
    put(page.source, line())
    jf.run()
    part = page.source[jf.PARTS].find_one({})
    page.source[jf.PARTS].replace_one({"_id": part["_id"]}, {**part, "data": bytes(part["data"])[:-4]})
    with pytest.raises(Exception):
        page.web.get("/reports/scan-refusals/2026-11.jsonl.xz")


def test_a_saved_decision_that_went_says_where_it_is(page, monkeypatch):
    monkeypatch.setattr(db, "read_decision", lambda i: None)
    r = page.web.get("/decisions/" + "a" * 32)
    assert r.status_code == 404 and "monthly files on Reports" in r.text


def test_healthz_shows_the_last_run(live):
    from web.main import app
    put(live.source, line())
    jf.run()
    got = jf.status()
    assert got["keep_days"] == 90 and got["last_run"]["days"] == [DAY]
    import inspect
    from web import main
    assert '"journal_files": journal_files' in inspect.getsource(main.healthz) and app


# ------------------------------------------------------------------ the rest of the app

def test_no_other_code_removes_journal_lines():
    root, found = Path(jf.__file__).resolve().parents[1], []
    for f in [*root.glob("web/**/*.py"), *root.glob("trading/**/*.py"), *root.glob("scripts/**/*.py")]:
        if "tests" in f.parts:
            continue
        for n in ast.walk(ast.parse(f.read_text())):
            if isinstance(n, ast.Call) and getattr(n.func, "attr", "").startswith(("delete_", "drop_", "find_one_and_delete", "remove_")):
                found.append((f.name, n.func.attr, ast.unparse(n.func.value)))
    ours = [x for x in found if "archive" in x[2] or x[0] == "journal_files.py"]
    assert sorted(ours) == [("journal_files.py", "delete_many", "archive"), ("journal_files.py", "delete_many", "parts"),
                            ("journal_files.py", "delete_one", "files")]


def test_the_monthly_restore_test_covers_the_files(source):
    put(source, line(), line(ts="2026-11-13T05:00:00+00:00"))
    jf.file_old_lines(source, "2027-02-12")
    assert storage_care._newest_file(source[jf.PARTS]) == {"_id": {"$gte": "2026-11-13#", "$lt": "2026-11-13$"}}
    assert dict(storage_care.DRILL_SCOPE)[jf.FILES] == "all" and dict(storage_care.DRILL_SCOPE)[jf.PARTS] == "file"
    assert {jf.FILES, jf.PARTS} <= set(storage_care.RULES) and "approved 25 Dec 2026" in storage_care.RULES["journal_archive"][1]
    row = storage_care.growth({"2026-12-23": {"journal_archive": [1316.0, 619450]}, "2026-12-25": {"journal_archive": [1473.4, 695113]}})[0]
    assert row["year_mb"] is None and row["levels"] and row["mb_day"] > 0           # it stops growing at 90 days of lines
