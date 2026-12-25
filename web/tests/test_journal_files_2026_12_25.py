"""Row S57 (owner, 25 Dec 2026: "keep 90 days"): old scan refusals go into a file,
the file is checked, and only then they leave the journal. Everything else stays.

The database here is a small stand-in that keeps bytes, as a server does. With
SB_TEST_MONGO=mongodb://... the same tests run on a real server (release record)."""
from __future__ import annotations

import ast
import inspect
import json
import lzma
import os
import random
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import bson
import pytest
from bson.raw_bson import RawBSONDocument
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError

from web.journal_archive_codec import unpack_raw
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


ASKED: list = []                                 # how the module asks the database


def _mixed(rows):
    random.shuffle(rows)
    return rows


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
        ASKED.append(k)
        return Coll(self.data, bool(codec_options and codec_options.document_class is RawBSONDocument))
    def find(self, q=None, proj=None):              # in no order unless one is asked for
        return Cur(_mixed([(RawBSONDocument(b) if self.raw else bson.decode(b), bson.decode(b)) for b in list(self.data.values()) if _fits(bson.decode(b), q)]))
    def find_one(self, q=None, proj=None): return next(iter(self.find(q)), None)
    def insert_one(self, d):
        if d["_id"] in self.data: raise DuplicateKeyError("taken")
        self.data[d["_id"]] = bson.encode(d)
    def insert_many(self, docs, ordered=True):
        for d in docs: self.data[d["_id"]] = bytes(d.raw) if isinstance(d, RawBSONDocument) else bson.encode(d)
    def replace_one(self, q, d, upsert=False):
        found = self.find_one(q) is not None
        if upsert or found: self.data[q["_id"]] = bson.encode(d)
        return SimpleNamespace(matched_count=int(found))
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
        had = len(self.data)
        for op in ops: self.data.setdefault(op._filter["_id"], bson.encode(op._doc["$setOnInsert"]))
        return SimpleNamespace(acknowledged=True, upserted_count=len(self.data) - had)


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


def raw_book(source):
    """Every line byte for byte, out of its packed form."""
    from bson.codec_options import CodecOptions
    return {unpack_raw(bytes(r.raw)) for r in source["journal_archive"].with_options(codec_options=CodecOptions(document_class=RawBSONDocument)).find({})}


def ids(source): return {r["_id"] for r in source["journal_archive"].find({}, {"_id": 1})}
def book(source): return {r["_id"]: r for r in source["journal_archive"].find({})}
def head(source, day=DAY): return source[jf.FILES].find_one({"_id": day})


STAY = {
    "a buy": dict(outcome="bought"), "a scan's line that waits": dict(outcome="waiting"), "an order that waits": dict(path="owner_limit", outcome="waiting"),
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
    assert not jf.refusal({**line(), "action": "EXIT_DECISION"})                    # asked here as well as in the query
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
    before = raw_book(source)
    out = jf.file_old_lines(source, DUE)
    h = head(source)
    assert out["lines"] == h["lines"] == h["removed"] == 40 and h["state"] == "done" and h["pieces"] > 3 and not out["error"]
    assert len(ids(source)) == 1
    plain = [json.loads(t) for t in lzma.decompress(b"".join(jf.pieces(source[jf.PARTS], h))).decode().split("\n")[:-1]]
    assert [p["_id"] for p in plain] == [r["_id"] for r in old] and plain[0]["evidence"]["gates"] == old[0]["evidence"]["gates"]
    assert jf.put_back(source, DAY) == 40 and raw_book(source) == before             # byte for byte the same records
    assert jf.put_back(source, DAY) == 0 and raw_book(source) == before              # what is there is left as it is
    assert jf.file_old_lines(source, DUE)["days"] == [] and raw_book(source) == before      # and the job does not take them again
    source["journal_archive"].replace_one({"_id": old[0]["_id"]}, {"_id": old[0]["_id"], "mine": 1})
    assert jf.put_back(source, DAY) == 0 and source["journal_archive"].find_one({"_id": old[0]["_id"]}) == {"_id": old[0]["_id"], "mine": 1}


def test_the_first_lines_of_november_read_like_all_others(source):
    """12 to 20 Nov 2026: stored with the server's own ids and their own order of fields."""
    old, new = {"_id": bson.ObjectId(), **line()}, line(ts=f"{DAY}T06:00:00+00:00")
    old["evidence"]["big"] = 2 ** 40
    assert list(old) != sorted(old)
    source["journal_archive"].insert_many([old])
    put(source, new)
    before = raw_book(source)
    assert jf.file_old_lines(source, DUE)["lines"] == 2
    first, second = (json.loads(t) for t in jf.read_day(source[jf.PARTS], head(source)))
    assert first["_id"] == {"$oid": str(old["_id"])} and first["evidence"] == old["evidence"]       # only the id is written differently
    assert second["evidence"] == new["evidence"] and jf.put_back(source, DAY) == 2 and raw_book(source) == before


def test_the_database_is_asked_strictly(source, monkeypatch):
    """The lines may go only when most of the cluster holds the file: one server that
    fails in between must not take the only copy with it."""
    used = []
    real = jf._sure

    def watch(collection, raw=False):
        got = real(collection, raw)
        used.append(got)
        return got
    monkeypatch.setattr(jf, "_sure", watch)
    ASKED.clear()
    put(source, line())
    assert jf.file_old_lines(source, DUE)["lines"] == 1
    assert len(used) == 7                                        # the lease; the three of the day; the lines, read twice; the files read again
    if ASKED:
        assert all(k["write_concern"].document == {"w": "majority", "wtimeout": 60_000} and k["read_concern"].level == "majority"
                   and k["read_preference"].name == "Primary" for k in ASKED)
        for name in ("_begin", "_write", "_check", "_remove", "_next_state", "_lease", "file_day", "file_old_lines"):
            assert 'source["journal_archive"]' not in inspect.getsource(getattr(jf, name))          # never past _sure


def test_a_large_file_is_unpacked_a_little_at_a_time(source, monkeypatch):
    real, most = lzma.LZMADecompressor, [0]

    class Watch:
        def __init__(self): self.x = real()
        def decompress(self, data, max_length=-1):
            out = self.x.decompress(data, max_length)
            most[0] = max(most[0], len(out))
            return out
        def __getattr__(self, n): return getattr(self.x, n)
    monkeypatch.setattr(jf.lzma, "LZMADecompressor", Watch)
    big = line()
    big["evidence"]["gates"]["gate_1"]["reason"] = "the same words again and again " * 100_000       # 3 MB of text in a few KB
    put(source, big, line())
    assert jf.file_old_lines(source, DUE)["lines"] == 2 and not ids(source)
    assert 0 < most[0] <= 1_000_000


def test_a_day_without_refusals_needs_no_file(source):
    one = put(source, line(outcome="bought"))
    out = jf.file_old_lines(source, DUE)
    assert out == {**jf.NOTHING, "looked": 1} and head(source)["told"] is True      # nothing to say about it
    assert head(source)["state"] == "empty" and not list(source[jf.PARTS].find({})) and ids(source) == set(one)


def test_a_line_that_cannot_be_read_or_kept_exactly_stays(source, monkeypatch):
    good, odd, broken = put(source, line(), line(ticker="ODD.NS"), line(ticker="BAD.NS"))
    row = source["journal_archive"].find_one({"_id": broken})
    row["_mars_journal_bson"]["sha256"] = "0" * 64
    source["journal_archive"].replace_one({"_id": broken}, row)
    real = jf._text
    monkeypatch.setattr(jf, "_text", lambda doc, raw: None if doc["ticker"] == "ODD.NS" else real(doc, raw))
    assert jf.file_old_lines(source, DUE)["lines"] == 1
    assert ids(source) == {odd, broken} and head(source)["kept"] == {"unreadable": 1, "not_exact": 1} and jf._stay(head(source)) == 2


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
        real(*a)
        put(source, line(ts=f"{DAY}T07:00:00+00:00")) if late == "one more line" else source["journal_archive"].delete_one({"_id": rows[1]})
    monkeypatch.setattr(jf, "_write", write)
    assert "not the same" in jf.file_old_lines(source, DUE)["error"]
    assert len(ids(source)) == (3 if late == "one more line" else 1)


def _stopped_before_removal(source, monkeypatch, n=6):
    rows = put(source, *[line(ts=f"{DAY}T05:0{i}:00+00:00") for i in range(n)])
    with monkeypatch.context() as m:
        m.setattr(jf, "_remove", lambda *a: (_ for _ in ()).throw(OSError("the app was restarted")))
        assert "unexpected fault (OSError)" in jf.file_old_lines(source, DUE)["error"]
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
        assert "OSError" in jf.file_old_lines(source, DUE)["error"]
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


def test_a_file_that_ends_too_early_or_holds_another_number_of_lines_is_refused(source):
    put(source, *[line(ts=f"{DAY}T05:0{i}:00+00:00") for i in range(4)])
    jf.file_old_lines(source, DUE)
    h, parts = head(source), source[jf.PARTS]
    data = bytes(parts.find_one({})["data"])
    assert len(list(jf.read_day(parts, h))) == 4
    short = lzma.LZMACompressor(preset=1)
    key = parts.find_one({})["_id"]
    for name, bad in {"cut": data[:-16], "more behind it": data + b"\0\0\0\0", "half a line": short.compress(b'{"a": 1}\n{"b"') + short.flush()}.items():
        parts.replace_one({"_id": key}, {"_id": key, "data": bad})
        with pytest.raises(jf.Stop, match="does not end where it should"):                          # written wrong, so size and fingerprint agree
            list(jf.read_day(parts, {**h, "bytes": len(bad), "sha256": jf.hashlib.sha256(bad).hexdigest()}))
        assert name
    parts.replace_one({"_id": key}, {"_id": key, "data": data})
    jf.put_back(source, DAY)
    jf._check(parts, source["journal_archive"], h)
    with pytest.raises(jf.Stop, match="has 4 lines, not 5"):
        jf._check(parts, source["journal_archive"], {**h, "lines": 5})
    parts.delete_one({"_id": key})
    with pytest.raises(jf.Stop, match="piece 1 of 1 .* is missing"):
        list(jf.pieces(parts, h))


def test_the_fingerprint_is_checked_before_the_last_piece_is_given_out(source, monkeypatch):
    monkeypatch.setattr(jf, "PIECE", 60)
    put(source, *[line(ts=f"{DAY}T05:0{i}:00+00:00") for i in range(5)])
    jf.file_old_lines(source, DUE)
    h, got = head(source), []
    with pytest.raises(jf.Stop, match="not the one that was written"):
        for piece in jf.pieces(source[jf.PARTS], {**h, "sha256": "0" * 64}): got.append(piece)
    assert len(got) == h["pieces"] - 1


def test_a_harmed_first_piece_of_two_names_the_day(live, monkeypatch):
    """The fingerprint is asked before the last piece only: the unpacker meets the harm first."""
    monkeypatch.setattr(jf, "PIECE", 500)
    rows = _stopped_before_removal(live.source, monkeypatch, 9)
    h = head(live.source)
    assert h["pieces"] > 1
    part = live.source[jf.PARTS].find_one({"_id": jf._part(h, 0)})
    live.source[jf.PARTS].replace_one({"_id": part["_id"]}, {**part, "data": b"\xff" * 40 + bytes(part["data"])[40:]})
    out = jf.run()
    assert "the file of 2026-11-12 cannot be unpacked; it had 9 lines, and 9 scan refusals of that day are in the journal" in out["error"] and ids(live.source) == set(rows)
    assert head(live.source)["fault"] in jf.section()["months"][0]["faults"]


@pytest.mark.parametrize("text", [b'{"_id": ', b"\xff\xfe", b"[1]", b'{"no": "id"}', b'{"_id": {"$oid": "zz"}}'])
def test_harmed_text_never_reaches_the_removal(source, monkeypatch, text):
    """Harm the unpacker does not see at once comes out as text: the whole file is read to its end first."""
    rows = _stopped_before_removal(source, monkeypatch)
    monkeypatch.setattr(jf, "read_day", lambda parts, h: (x for x in _harmed(text)))
    out = jf.file_old_lines(source, DUE)
    assert "is not the one that was written" in out["error"] and ids(source) == set(rows) and head(source)["fault"] and not out["cut"]
    assert jf._raw(text) is None or jf._raw(text) != jf._raw(b'{"_id": "1"}')


def _harmed(text):
    yield text
    raise jf.Stop(f"the file of {DAY} is not the one that was written")


def test_the_whole_file_is_read_before_the_first_line_goes(source, monkeypatch):
    monkeypatch.setattr(jf, "PIECE", 60)
    monkeypatch.setattr(jf, "BATCH", 1)
    rows = _stopped_before_removal(source, monkeypatch)
    last = source[jf.PARTS].find_one({"_id": jf._part(head(source), head(source)["pieces"] - 1)})
    data = bytes(last["data"])
    source[jf.PARTS].replace_one({"_id": last["_id"]}, {**last, "data": data[:-1] + bytes([data[-1] ^ 1])})
    assert "not the one that was written" in jf.file_old_lines(source, DUE)["error"] and ids(source) == set(rows)


def test_pieces_without_their_record_are_left_alone(source):
    rows = put(source, line())
    source[jf.PARTS].insert_one({"_id": f"{DAY}#00000", "data": b"perhaps the only copy"})
    assert "without its record" in jf.file_old_lines(source, DUE)["error"]
    assert ids(source) == set(rows) and source[jf.PARTS].find_one({"_id": f"{DAY}#00000"}) and head(source) is None


def test_a_day_that_cannot_be_done_does_not_hold_up_the_others(live, monkeypatch):
    live.day("2027-02-16")                                                          # 12 to 17 Nov are due
    rows = {d: put(live.source, line(ts=f"2026-11-{d}T05:00:00+00:00"))[0] for d in range(12, 18)}
    live.source[jf.PARTS].insert_one({"_id": "2026-11-14#other#00000", "data": b"perhaps the only copy"})
    live.source[jf.FILES].insert_one({"_id": "2026-11-16", "state": "odd"})
    out = jf.run()
    assert out["days"] == ["2026-11-12", "2026-11-13", "2026-11-15", "2026-11-17"] and out["left"] == 2
    assert "2026-11-14" in out["error"] and "'odd'" in out["error"] and ids(live.source) == {rows[14], rows[16]}
    assert [r["action"] for r in live.book.decision_journal] == ["OLD_REFUSALS_FILED", "OLD_REFUSALS_NOT_FILED"]
    read = {d: head(live.source, f"2026-11-{d}")["read_at"] for d in (12, 13, 15, 17)}
    for _ in range(4):
        jf.run()                                                                    # the same trouble is not told every evening
    assert len(live.book.decision_journal) == 2 and "2026-11-14" in jf.section()["error"]
    assert all(head(live.source, f"2026-11-{d}")["read_at"] > at for d, at in read.items())        # and the files are read again all the same
    live.source[jf.PARTS].delete_one({"_id": "2026-11-14#other#00000"})
    live.source[jf.FILES].delete_one({"_id": "2026-11-16"})
    assert jf.run()["left"] == 0 and jf.section()["error"] == "" and not ids(live.source)


def _stuck(source, day="2026-11-14"):
    source[jf.PARTS].insert_one({"_id": f"{day}#other#00000", "data": b"perhaps the only copy"})


NOT = "OLD_REFUSALS_NOT_FILED"


@pytest.mark.parametrize("ends", ["the book is not stored", "the news cannot be read", "the app ends"])
def test_a_stuck_day_is_told_even_when_the_first_evening_ended_badly(live, monkeypatch, ends):
    live.day("2027-02-13")
    _stuck(live.source)
    with monkeypatch.context() as m:
        if ends == "the news cannot be read":
            m.setattr(jf, "_news", lambda *a: (_ for _ in ()).throw(OSError()))
        else:
            m.setattr(live.book, "save", (lambda: False) if ends == "the book is not stored" else lambda: (_ for _ in ()).throw(OSError()))
        jf.run()
    live.book.decision_journal.clear()                                              # the app restarted; its last lines were not stored
    for _ in range(3):
        jf.run()
    assert [r["action"] for r in live.book.decision_journal] == [NOT] and "2026-11-14" in live.book.decision_journal[0]["why"]


def test_nothing_is_told_every_evening_while_the_book_cannot_be_stored(live, monkeypatch):
    live.day("2027-02-13")
    put(live.source, line(), line(ticker="ODD.NS"), line(ts="2026-11-13T05:00:00+00:00"))
    text = jf._text
    monkeypatch.setattr(jf, "_text", lambda doc, raw: None if doc["ticker"] == "ODD.NS" else text(doc, raw))
    _stuck(live.source)
    jf.file_old_lines(live.source, "2027-02-12")
    live.source[jf.PARTS].delete_one({"_id": jf._part(head(live.source, "2026-11-13"), 0)})
    good, live.book.save = live.book.save, lambda: False
    monkeypatch.setattr(jf, "REREAD_DAYS", 1)
    for _ in range(5):
        jf.run()
    live.book.save = good
    jf.run()
    jf.run()
    assert sorted(r["action"] for r in live.book.decision_journal) == ["OLD_REFUSALS_FILED", "OLD_REFUSALS_FILE_NOT_WHOLE", NOT, "OLD_REFUSALS_STAY"]


def test_a_day_whose_lines_stay_is_said_once_while_it_waits(source):
    for d in (12, 13):
        source[jf.FILES].insert_one({"_id": f"2026-11-{d}", "state": "empty", "told": False, "kept": {"unreadable": 1}})
    waiting = SimpleNamespace(decision_journal=[{"action": "OLD_REFUSALS_STAY", "days": [DAY]}])
    lines, marks = jf._news(source, waiting)
    assert [(x["action"], x["days"], x["lines"]) for x in lines] == [("OLD_REFUSALS_STAY", ["2026-11-13"], 1)] and len(marks) == 2


def test_each_trouble_is_told_once_also_when_others_join_it(live, monkeypatch):
    for n, d in enumerate((14, 15, 16)):                                            # one more stuck day each evening
        live.day(f"2027-02-{13 + n}")
        _stuck(live.source, f"2026-11-{d}")
        jf.run()
        assert f"2026-11-{d}" in jf.section()["error"] and "2026-11-14" in jf.section()["error"]
    with monkeypatch.context() as m:                                                # an evening the database fails after them
        m.setattr(jf, "reread", lambda *a: (_ for _ in ()).throw(OSError()))
        jf.run()
    assert "2026-11-14" in jf.section()["error"]                                    # the page still names it
    with monkeypatch.context() as m:                                                # and one it fails before it came to them
        m.setattr(jf, "file_day", lambda *a: (_ for _ in ()).throw(OSError()))
        jf.run()
    jf.run()
    said = [r["why"] for r in live.book.decision_journal if r["action"] == NOT]
    assert len(said) == 4 and [sum(f"2026-11-{d}" in w for w in said) for d in (14, 15, 16)] == [1, 1, 1] and "OSError" in said[3]
    live.source[jf.PARTS].delete_one({"_id": "2026-11-14#other#00000"})             # solved, and later there again
    jf.run()
    live.source[jf.FILES].delete_one({"_id": "2026-11-14"})
    _stuck(live.source)
    live.book.decision_journal.clear()
    jf.run()
    assert [r["action"] for r in live.book.decision_journal] == [NOT]


def test_a_copy_that_lost_its_turn_in_a_day_does_not_go_on_to_the_next(source, monkeypatch):
    """Its trouble may be the other copy's work: it stops without a word and touches nothing of the next day."""
    put(source, line(), line(ts="2026-11-13T05:00:00+00:00"))
    real, went = jf._check, []

    def check(parts, archive, h):
        if not went:
            went.append(1)
            source[jf.FILES].update_one({"_id": "lease"}, {"$set": {"run": "another"}})
            source[jf.FILES].insert_one({"_id": "2026-11-13", "state": "writing", "file": "theirs"})
            source[jf.PARTS].insert_one({"_id": "2026-11-13#theirs#00000", "data": b"half written"})
            raise jf.Stop("line 1 is not the same")
        real(parts, archive, h)
    monkeypatch.setattr(jf, "_check", check)
    out = jf.file_old_lines(source, "2027-02-12")
    assert out["busy"] and out["troubles"] == [] and head(source, "2026-11-13")["file"] == "theirs"
    assert source[jf.PARTS].find_one({"_id": "2026-11-13#theirs#00000"})


def test_a_day_that_takes_too_long_to_read_is_named_and_passed_over(source, monkeypatch):
    from pymongo.errors import ExecutionTimeout
    put(source, line(), line(ts="2026-11-13T05:00:00+00:00"))
    real = jf._old_lines
    monkeypatch.setattr(jf, "_old_lines", lambda a, day, *k: (_ for _ in ()).throw(ExecutionTimeout("slow")) if day == DAY else real(a, day, *k))
    out = jf.file_old_lines(source, "2027-02-12")
    assert out["days"] == ["2026-11-13"] and out["error"] == f"the journal lines of {DAY} could not be read in time" and out["left"] == 1


def test_many_days_that_cannot_be_done_are_named_shortly(source):
    for d in range(12, 18):
        source[jf.FILES].insert_one({"_id": f"2026-11-{d}", "state": "odd"})
    out = jf.file_old_lines(source, "2027-02-16")
    assert out["left"] == 6 and out["error"].count("odd") == 3 and out["error"].endswith("; and 3 more") and len(out["troubles"]) == 6


def test_a_file_harmed_half_way_through_the_removal_says_what_is_left(page, monkeypatch):
    """The one case in which lines can be in neither place: the owner must be told, not calmed."""
    _stopped_before_removal(page.source, monkeypatch)
    gone = sorted(ids(page.source))[:2]
    for i in gone: page.source["journal_archive"].delete_one({"_id": i})
    part = page.source[jf.PARTS].find_one({})
    page.source[jf.PARTS].delete_one({"_id": part["_id"]})
    for _ in range(3):
        jf.run()
    said = page.book.decision_journal
    assert sorted(r["action"] for r in said) == ["OLD_REFUSALS_FILE_NOT_WHOLE", "OLD_REFUSALS_NOT_FILED"]
    assert all("it had 6 lines, and 4 scan refusals of that day are in the journal" in r["why"] for r in said)
    assert "Not whole any more: piece 1 of 1 of the file of 2026-11-12 is missing; it had 6 lines, and 4 scan refusals of that day are in the journal" in page.text()
    page.source[jf.PARTS].insert_one(part)                                          # the piece comes back from a backup
    assert jf.file_day(page.source, DAY, DUE)["fault"] == "" and head(page.source)["fault"] == ""
    jf.run()
    assert not ids(page.source) and head(page.source)["fault"] == "" and "Not whole any more" not in page.text()
    assert [r["action"] for r in said][2:] == ["OLD_REFUSALS_FILED"]


def test_a_record_that_says_something_unknown_stops_it(source):
    rows = put(source, line())
    source[jf.FILES].insert_one({"_id": DAY, "state": "odd"})
    assert "not known" in jf.file_old_lines(source, DUE)["error"] and ids(source) == set(rows)


# ------------------------------------------------------------------ one at a time, and in time

def test_two_copies_of_the_app_do_not_work_at_once(source):
    rows = put(source, line())
    hold = jf._lease(source[jf.FILES], "other")
    out = jf.file_old_lines(source, DUE)
    assert out["busy"] and ids(source) == set(rows) and head(source) is None        # not even a record was begun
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
    assert out["busy"] and "took over" in out["error"] and ids(source) == set(rows) and head(source)["state"] == "writing"
    assert source[jf.FILES].find_one({"_id": "lease"})["run"] == "another"          # and the other's turn is not given back


class Asleep:
    """A collection whose first `call` waits while the other copy of the app does the whole day."""
    def __init__(self, real, call, other): self.real, self.call, self.other = real, call, other
    def with_options(self, **k): return Asleep(self.real.with_options(**k), self.call, self.other)
    def __getattr__(self, name):
        got = getattr(self.real, name)
        if name != self.call or not self.other: return got

        def late(*a, **k):
            if self.other: self.other.pop()()
            return got(*a, **k)
        return late


@pytest.mark.parametrize("where, call, died", [(jf.FILES, "insert_one", False), (jf.FILES, "replace_one", True), (jf.PARTS, "delete_many", True), (jf.PARTS, "insert_one", False)])
def test_a_copy_that_slept_does_not_clear_the_others_file(source, monkeypatch, where, call, died):
    """The worst case: the lines are gone from the journal, and the file it would clear is the only copy."""
    before = [line(ts=f"{DAY}T05:0{i}:00+00:00") for i in range(3)]
    put(source, *before)
    if died:
        with monkeypatch.context() as m:                                            # a run that died while writing
            m.setattr(jf, "_check", lambda *a: (_ for _ in ()).throw(OSError("restarted")))
            jf.file_old_lines(source, DUE)
        assert head(source)["state"] == "writing"
    kept = []

    def other():
        source[jf.FILES].update_one({"_id": "lease"}, {"$set": {"until": "2026-01-01"}})
        assert jf.file_old_lines(source, DUE)["days"] == [DAY] and not ids(source)
        kept.append(head_and_lines(source))
    slow = {c: source[c] for c in (jf.FILES, jf.PARTS, "journal_archive")}
    slow[where] = Asleep(slow[where], call, [other])
    # the lease is asked of the plain collection first, so the sleep falls inside the day's work
    out = jf.file_old_lines(slow, DUE)
    assert kept and out["busy"] and out["days"] == [] and not ids(source)
    assert head_and_lines(source) == kept[0] and [json.loads(t)["_id"] for t in kept[0][1]] == [r["_id"] for r in before]


@pytest.mark.parametrize("asleep_at", ["checked", "done"])
def test_a_copy_that_slept_does_not_write_over_the_others_record(source, monkeypatch, asleep_at):
    """It stops between "still my turn" and storing the step; the other copy does the whole day meanwhile."""
    put(source, line(), line(ts=f"{DAY}T06:00:00+00:00"))
    real, slept = jf._next_state, []

    def sleeps(files, head, was, **new):
        if not slept and new["state"] == asleep_at:
            slept.append(1)
            source[jf.FILES].update_one({"_id": "lease"}, {"$set": {"until": "2026-01-01"}})
            put(source, line(ts=f"{DAY}T07:00:00+00:00")) if asleep_at == "checked" else None
            assert jf.file_old_lines(source, DUE)["days"] == [DAY]
            slept.append(book_record())
        real(files, head, was, **new)
    book_record = lambda: head_and_lines(source)                                    # noqa: E731
    monkeypatch.setattr(jf, "_next_state", sleeps)
    out = jf.file_old_lines(source, DUE)
    assert out["busy"] and slept[1] == head_and_lines(source) and not ids(source)
    assert slept[1][0]["state"] == "done" and len(slept[1][1]) == (3 if asleep_at == "checked" else 2)


def test_only_the_unfinished_file_it_read_can_be_replaced(source):
    files, parts = source[jf.FILES], source[jf.PARTS]
    old = jf._begin(files, parts, DAY, None)
    parts.insert_one({"_id": jf._part(old, 0), "data": b"x"})
    for now in ({**old, "state": "checked"}, {**old, "file": "another"}):
        files.replace_one({"_id": DAY}, now)
        with pytest.raises(jf.Busy):
            jf._begin(files, parts, DAY, old)
        with pytest.raises(jf.Busy):
            jf._next_state(files, dict(old), "writing", state="checked")
        assert head(source) == now and parts.find_one({"_id": jf._part(old, 0)})
    files.replace_one({"_id": DAY}, old)
    new = jf._begin(files, parts, DAY, old)
    assert head(source) == new and new["file"] != old["file"] and parts.find_one({"_id": jf._part(old, 0)}) is None


def head_and_lines(source):
    return head(source), list(jf.read_day(source[jf.PARTS], head(source)))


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
    book_.save = lambda: setattr(book_, "saves", book_.saves + 1) or True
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
    was = head(live.source)
    live.source[jf.FILES].replace_one({"_id": DAY}, {**was, "bytes": 5 * 1048576, "told": False})
    assert jf.section()["months"][0]["mb"] == 5.0 and "(5.0 MB in all)" in jf._news(live.source, SimpleNamespace(decision_journal=[]))[0][0]["why"]
    live.source[jf.FILES].replace_one({"_id": DAY}, was)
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


def test_a_clean_run_clears_the_old_error_even_when_the_day_had_nothing(live, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(jf, "_begin", lambda *a: (_ for _ in ()).throw(OSError("no answer")))
        jf.run()
    assert "OSError" in jf.section()["error"] and len(live.book.decision_journal) == 1
    assert jf.run()["looked"] == 1 and jf.section()["error"] == "" and len(live.book.decision_journal) == 1


def test_lines_that_stay_are_told_also_after_a_run_that_died(live, monkeypatch):
    monkeypatch.setattr(jf, "_text", lambda doc, raw: None)
    put(live.source, line())
    jf.file_old_lines(live.source, DUE)                                             # and the process ended
    jf.run()
    jf.run()
    assert [(r["action"], r["lines"]) for r in live.book.decision_journal] == [("OLD_REFUSALS_STAY", 1)] and len(ids(live.source)) == 1


def test_a_day_that_was_filed_is_told_even_when_the_turn_is_lost_after_it(live, monkeypatch):
    live.day("2027-02-12")
    put(live.source, line(), line(ticker="ODD.NS"), line(ts="2026-11-13T05:00:00+00:00"))
    real, text = jf.file_day, jf._text
    monkeypatch.setattr(jf, "_text", lambda doc, raw: None if doc["ticker"] == "ODD.NS" else text(doc, raw))

    def second_loses(source, day, *a):
        if day != DAY: raise jf.Busy("another copy of the app took over")
        return real(source, day, *a)
    with monkeypatch.context() as m:
        m.setattr(jf, "file_day", second_loses)
        assert jf.run()["busy"] and live.book.decision_journal == [] and not live.docs      # the copy that took over says it
    jf.run()
    assert [r.get("days") for r in live.book.decision_journal] == [[DAY, "2026-11-13"], [DAY]] and "1 lines older" in live.book.decision_journal[1]["why"]


def test_before_the_first_day_is_due_the_database_is_not_asked(live, monkeypatch):
    live.day("2027-02-10")
    monkeypatch.setattr(db, "is_connected", lambda: pytest.fail("not needed"))
    assert jf.run()["days"] == [] and jf.status()["last_run"]["at"] and not live.book.decision_journal
    assert jf.status()["first_removal"] == DUE


def test_the_job_never_raises_and_another_copys_turn_is_not_an_error(live, monkeypatch):
    put(live.source, line())
    jf._lease(live.source[jf.FILES], "other")
    assert jf.run()["busy"] and not live.book.decision_journal and not live.book.saves and not live.docs
    monkeypatch.setattr(db, "is_connected", lambda: False)
    assert "not connected" in jf.run()["error"]
    monkeypatch.setattr(db, "is_connected", lambda: (_ for _ in ()).throw(OSError("gone")))
    assert "OSError" in jf.run()["error"]


def test_a_removal_is_told_even_when_the_app_ended_before_it_said_so(live, monkeypatch):
    put(live.source, line())
    assert jf.file_old_lines(live.source, DUE)["days"] == [DAY]                    # and then the process ended
    live.day("2027-02-12")
    put(live.source, line(ts="2026-11-13T05:00:00+00:00"))
    good = live.book.save
    live.book.save = lambda: False                                                  # the book was not stored: not told yet
    jf.run()
    assert head(live.source)["told"] is False and head(live.source, "2026-11-13")["told"] is False
    live.book.save = good
    jf.run()
    said = [("OLD_REFUSALS_FILED", [DAY, "2026-11-13"], 2)]
    assert [(r["action"], r["days"], r["lines"]) for r in live.book.decision_journal] == said          # it was waiting in the book: not said twice
    assert head(live.source)["told"] is True and head(live.source, "2026-11-13")["told"] is True
    live.source[jf.FILES].update_one({"_id": DAY}, {"$set": {"told": False}})       # stored, but the mark was not
    jf.run()
    assert len(live.book.decision_journal) == 1 and head(live.source)["told"] is True


def test_a_stored_file_that_is_no_longer_whole_is_found_and_named(page, monkeypatch):
    """Its lines are gone from the journal: nobody would notice until a download."""
    page.day("2027-02-13")
    put(page.source, *[line(ts=f"2026-11-{d}T05:00:00+00:00") for d in (12, 13, 14)])
    jf.run()
    page.book.decision_journal.clear()
    parts = page.source[jf.PARTS]
    was = parts.find_one({"_id": jf._part(head(page.source, "2026-11-13"), 0)})
    parts.delete_one({"_id": was["_id"]})
    monkeypatch.setattr(jf, "REREAD_DAYS", 3)                                       # one of the three each evening, longest ago first
    for _ in range(6):
        jf.run()
    said = page.book.decision_journal
    assert [(r["action"], r["days"]) for r in said] == [("OLD_REFUSALS_FILE_NOT_WHOLE", ["2026-11-13"])]        # once, however often it is read
    keep = said.pop()                                                               # it left the book's own list long ago
    for _ in range(3):
        jf.run()
    assert said == []
    said.append(keep)
    assert "Not whole any more: piece 1 of 1 of the file of 2026-11-13 is missing" in page.text()
    parts.insert_one(was)
    for _ in range(3):
        jf.run()
    assert "Not whole any more" not in page.text() and len(said) == 1


def test_a_thirtieth_of_the_files_each_evening_and_not_for_ever(source, monkeypatch):
    for i in range(61):
        source[jf.FILES].insert_one({"_id": f"2027-{i:03d}", "file": "f", "state": "done", "read_at": f"{i:03d}", "pieces": 0, "lines": 0, "bytes": 0})
    read = []
    monkeypatch.setattr(jf, "read_day", lambda parts, h: read.append(h["_id"]) or iter(()))
    jf.reread(source[jf.FILES], source[jf.PARTS])
    assert read == ["2027-000", "2027-001", "2027-002"]                             # 61 / 30, rounded up; longest ago first
    for _ in range(20):
        jf.reread(source[jf.FILES], source[jf.PARTS])
    assert len(set(read)) == 61
    clock = [0.0]
    monkeypatch.setattr(jf.time, "monotonic", lambda: clock.__setitem__(0, clock[0] + 70) or clock[0])
    read.clear()
    jf.reread(source[jf.FILES], source[jf.PARTS])
    assert len(read) == 1                                                           # two minutes an evening


def test_a_trouble_while_reading_again_is_told_with_what_was_found_before_it(live, monkeypatch):
    live.day("2027-02-13")
    put(live.source, *[line(ts=f"2026-11-{d}T05:00:00+00:00") for d in (12, 13, 14)])
    jf.run()
    live.book.decision_journal.clear()
    live.source[jf.PARTS].delete_one({"_id": jf._part(head(live.source, "2026-11-13"), 0)})        # read next: the 12th was read last
    monkeypatch.setattr(jf, "REREAD_DAYS", 1)
    real = jf.read_day
    monkeypatch.setattr(jf, "read_day", lambda parts, h: (_ for _ in ()).throw(OSError()) if h["_id"] == "2026-11-14" else real(parts, h))
    jf.run()
    assert [r["action"] for r in live.book.decision_journal] == ["OLD_REFUSALS_FILE_NOT_WHOLE", "OLD_REFUSALS_NOT_FILED"]


@pytest.mark.parametrize("harm", ["not xz", "fewer lines"])
def test_other_ways_a_stored_file_can_be_harmed(source, harm):
    put(source, line(), line(ts=f"{DAY}T06:00:00+00:00"))
    jf.file_old_lines(source, DUE)
    h = head(source)
    data = b"nothing of the kind" if harm == "not xz" else lzma.compress(b'{"_id": "1"}\n')
    source[jf.PARTS].replace_one({"_id": jf._part(h, 0)}, {"_id": jf._part(h, 0), "data": data})
    source[jf.FILES].update_one({"_id": DAY}, {"$set": {"bytes": len(data), "sha256": jf.hashlib.sha256(data).hexdigest()}})
    jf.file_old_lines(source, DUE)
    assert head(source)["fault"] and head(source)["fault_told"] is False


def test_put_back_needs_a_whole_file(source, monkeypatch):
    with pytest.raises(jf.Stop, match="there is no file of"):
        jf.put_back(source, DAY)
    monkeypatch.setattr(jf, "PIECE", 60)
    put(source, *[line(ts=f"{DAY}T05:{i // 60:02d}:{i % 60:02d}+00:00") for i in range(130)])        # more than one group of 100
    jf.file_old_lines(source, DUE)
    h = head(source)
    assert jf.put_back(source, DAY) == 130 and jf.file_old_lines(source, DUE)["days"] == []
    source["journal_archive"].delete_many({"action": "SCAN_DECISION"})
    source[jf.PARTS].delete_one({"_id": jf._part(h, h["pieces"] - 1)})
    with pytest.raises(jf.Stop, match="is missing"):
        jf.put_back(source, DAY)
    assert not ids(source)
    source[jf.FILES].replace_one({"_id": DAY}, {**h, "state": "writing"})
    with pytest.raises(jf.Stop, match="there is no file of"):
        jf.put_back(source, DAY)


def test_no_server_name_reaches_the_open_health_page_or_the_owner(live, monkeypatch):
    from pymongo.errors import ServerSelectionTimeoutError
    put(live.source, line())
    monkeypatch.setattr(jf, "file_day", lambda *a: (_ for _ in ()).throw(ServerSelectionTimeoutError("cluster0-shard-00-00.abc.mongodb.net:27017: timed out")))
    jf.run()
    for said in (jf.status()["last_run"]["error"], jf.section()["error"], live.book.decision_journal[0]["why"]):
        assert "mongodb.net" not in said and "the database did not answer as it should (ServerSelectionTimeoutError)" in said


@pytest.mark.parametrize("what", ["save_settings", "load_settings"])
def test_a_status_that_cannot_be_stored_does_not_raise(live, monkeypatch, what):
    put(live.source, line())
    with monkeypatch.context() as m:
        m.setattr(db, what, lambda *a, **k: (_ for _ in ()).throw(RuntimeError("database not connected")))
        out = jf.run()
    assert out["days"] == [DAY] and "RuntimeError" in out["error"] and jf.status()["last_run"]["error"] == out["error"]
    jf.run()
    assert [r["action"] for r in live.book.decision_journal] == ["OLD_REFUSALS_FILED"]             # told the next evening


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
    assert "No file yet." in page.text()                                            # due, only not done yet
    real = jf._text
    jf._text, odd = (lambda doc, raw: None if doc["ticker"] == "ODD.NS" else real(doc, raw)), line(ticker="ODD.NS")
    put(page.source, line(), odd, line(ts="2026-11-13T05:00:00+00:00"), line(ts="2026-12-01T05:00:00+00:00"))
    jf.run()
    jf._text = real
    body = page.text()
    assert jf._dates(["2026-12-31", "2027-01-01"]) == "31 Dec 2026 to 1 Jan 2027"
    assert jf._dates(["2026-12-30", "2027-01-04"]) == "2 days between 30 Dec 2026 and 4 Jan 2027"
    assert "1 old line could not be read or copied exactly, so it stays in the journal." in body
    assert "November 2026 (12 Nov to 13 Nov 2026): 2 lines" in body and "December 2026 (1 Dec 2026): 1 line," in body
    assert body.index("December 2026") < body.index("November 2026 (") and "/reports/scan-refusals/2026-11.jsonl.xz" in body
    assert "Next: the lines of 10 Dec 2026, on the evening of 11 Mar 2027" in body  # the 9th was due this evening and is done


def test_a_list_that_cannot_be_read_is_not_an_empty_list(page, monkeypatch):
    put(page.source, line())
    jf.run()
    monkeypatch.setattr(jf, "_heads", lambda *a: (_ for _ in ()).throw(OSError("slow")))
    body = page.text()
    assert "The list of files could not be read just now" in body and "No file yet" not in body and "The last run could not" not in body
    monkeypatch.setattr(db, "is_connected", lambda: False)
    assert jf.section()["unread"] is True


def test_the_download_is_the_months_lines_and_the_owners_only(page):
    page.day("2027-03-10")
    rows = put(page.source, line(), line(ts="2026-11-13T05:00:00+00:00"), line(ts="2026-12-01T05:00:00+00:00"))
    jf.run()
    r = page.web.get("/reports/scan-refusals/2026-11.jsonl.xz")
    got = [json.loads(t)["_id"] for t in lzma.decompress(r.content).decode().splitlines()]
    assert got == rows[:2] and int(r.headers["content-length"]) == len(r.content)
    assert "mars_scan_refusals_2026-11.jsonl.xz" in r.headers["content-disposition"]
    page.source[jf.FILES].update_one({"_id": "2026-11-13"}, {"$set": {"state": "checked"}})      # checked, its lines not gone yet
    assert page.web.get("/reports/scan-refusals/2026-11.jsonl.xz").content == r.content and "12 Nov to 13 Nov 2026" in page.text()
    one = page.web.get("/reports/scan-refusals/2026-11-13.jsonl.xz")               # one day: a bad day does not hide the others
    assert [json.loads(t)["_id"] for t in lzma.decompress(one.content).decode().splitlines()] == [rows[1]]
    assert "2026-11-13.jsonl.xz" in one.headers["content-disposition"] and "/reports/scan-refusals/2026-11-13.jsonl.xz" in page.text()
    for bad in ("2026-10", "2026-13", "2026-1", "..", "2026-11-14", "2026-11-1", "2026-11-120", "２０２６-11"):
        r = page.web.get(f"/reports/scan-refusals/{bad}.jsonl.xz", follow_redirects=False)
        assert r.status_code in (303, 404) and "refusals_unread" in r.headers.get("location", "refusals_unread"), bad
    assert "or there is none for that date" in " ".join(page.web.get("/reports?generated=refusals_unread").text.split())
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
    assert r.status_code == 404 and "is kept here for 90 days; older ones move to files on Reports" in r.text
    assert "is kept here for 90 days; older ones move to files on" in page.web.get("/decisions").text


def test_healthz_shows_the_last_run(live):
    from web.main import app
    put(live.source, line())
    jf.run()
    got = jf.status()
    assert got["keep_days"] == 90 and got["last_run"]["days"] == [DAY] and "troubles" not in got["last_run"]       # short: the error says it
    import inspect
    from web import main
    assert '"journal_files": journal_files' in inspect.getsource(main.healthz) and app


# ------------------------------------------------------------------ the rest of the app

def test_no_other_code_removes_journal_lines():
    """The calls in the app that take records out of the database, counted by file and
    by what they are called on. One more, anywhere, fails here until it was looked at."""
    root, found = Path(jf.__file__).resolve().parents[1], []
    calls = {"delete_one", "delete_many", "find_one_and_delete", "DeleteOne", "DeleteMany", "drop_collection", "drop_database", "drop_indexes", "drop_index"}
    words = {"$out", "$merge", "$replaceWith", "$replaceRoot", "$unset", "dropDatabase", "drop", "delete", "findAndModify", "renameCollection"}
    for f in [*root.glob("web/**/*.py"), *root.glob("trading/**/*.py"), *root.glob("scripts/**/*.py")]:
        if "tests" in f.parts:
            continue
        text = f.read_text()
        mongo = any(w in text for w in ("pymongo", "_DB", "journal_archive", "collection"))
        for n in ast.walk(ast.parse(text)):
            if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("pymongo"):
                found += [(f.name, a.name, "import") for a in n.names if a.name in calls]
            name = getattr(n, "attr", None) or getattr(n, "id", None)
            if name in calls or name in ("drop", "rename") and mongo and isinstance(n, ast.Attribute):
                found.append((f.name, name, ast.unparse(n.value) if isinstance(n, ast.Attribute) else ""))
            if isinstance(n, ast.keyword) and n.arg == "dropTarget":
                found.append((f.name, "dropTarget", ""))
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in words:
                found.append((f.name, n.value, "text"))
    assert sorted(x for x in found if not x[2].startswith(("df", "d.", "frame", "cal."))) == sorted([
        ("journal_files.py", "delete_many", "archive"), ("journal_files.py", "delete_many", "parts"), ("journal_files.py", "delete_one", "files"),
        ("storage_care.py", "drop_database", "client"), ("storage_care.py", "drop_database", "client"), ("db.py", "$unset", "text"),
        ("db.py", "delete_one", "_DB.upstox_token"), ("db.py", "delete_many", "_DB.watchlist_snapshots"), ("db.py", "delete_many", "_DB.scan_readings")])


def test_the_monthly_restore_test_covers_the_files(source):
    put(source, line(), line(ts="2026-11-13T05:00:00+00:00"))
    jf.file_old_lines(source, "2027-02-12")
    assert storage_care._newest_file(source[jf.PARTS]) == {"_id": {"$gte": "2026-11-13#", "$lt": "2026-11-13$"}}
    assert dict(storage_care.DRILL_SCOPE)[jf.FILES] == "all" and dict(storage_care.DRILL_SCOPE)[jf.PARTS] == "file"
    assert {jf.FILES, jf.PARTS} <= set(storage_care.RULES) and "approved 25 Dec 2026" in storage_care.RULES["journal_archive"][1]
    row = storage_care.growth({"2026-12-23": {"journal_archive": [1316.0, 619450]}, "2026-12-25": {"journal_archive": [1473.4, 695113]}})[0]
    assert row["year_mb"] is None and row["levels"] and row["mb_day"] > 0           # it stops growing at 90 days of lines
