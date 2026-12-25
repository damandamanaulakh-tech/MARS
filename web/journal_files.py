"""Row S57 (owner, 25 Dec 2026: "keep 90 days"): the lines a scan writes for a
stock it looked at and did not buy leave the journal after 90 days, for a file
the owner can download.

THIS IS THE ONLY PLACE THAT REMOVES JOURNAL LINES. A line can go only when
  - it is a scan's or Ocean's own decision that ended in no buy (`refusal`). A
    trade, an exit, a moved stop, anything the owner did, and every other kind
    of line is something else and stays for good;
  - its day (India time) ended more than 90 days ago;
  - it is in a file kept in this database, and that file was read back and
    matched, byte for byte, with the line still in the journal.

One India day at a time: write the file, check it, then remove. The state of the
day is stored between the steps, so a run that dies goes on from there: a file
that was never checked is written again, a checked one is only ever read. Any
doubt stops the run with nothing removed.

The app never removes a file. A file is JSON text, one line per decision,
compressed with xz; the days of a month are one download, because xz files can
simply follow each other. To put a day back: `journal_storage.append(archive,
[_doc(t) for t in read_day(parts, head)])`, which adds only what is missing.
"""
from __future__ import annotations

import hashlib
import json
import logging
import lzma
import time
import uuid
from datetime import date, datetime, timedelta
from itertools import zip_longest

from bson import BSON, Binary, json_util

from .journal_archive_codec import OPTIONS, RAW_OPTIONS, ArchiveFormatError, unpack_raw

log = logging.getLogger(__name__)
KEEP_DAYS = 90
FIRST_DAY = "2026-11-12"                # the first day the app wrote such lines (row SEQ-03)
FILES, PARTS, STATUS_DOC = "journal_files", "journal_file_parts", "journal_files"
ACTION = "SCAN_DECISION"
NO_BUY = ("blocked", "unavailable", "not_selected")
SCANS = ("scan", "ocean")               # not: owner_strategy_batch, owner_market, owner_limit, owner_import, direct
PIECE = 4_000_000                       # bytes of a file in one record (the server's limit is 16 MB)
BATCH = 500                             # lines removed in one call
READ_MS = 180_000
RUN_MINUTES = 10                        # no new day is started after this
LEASE_MINUTES = 30                      # a run that has not reported for this long died
LAST: dict = {}                         # this process's last run, for /healthz


class Stop(RuntimeError):
    """Something is not as it must be: nothing (more) is removed."""


class Busy(RuntimeError):
    """Another copy of the app is at it."""


# ------------------------------------------------------------------ which lines

def refusal(line) -> bool:
    """A scan looked at a stock and did not buy it. Anything unclear is not one."""
    ev = line.get("evidence")
    return bool(line.get("action") == ACTION and isinstance(ev, dict)
                and ev.get("path") in SCANS and ev.get("outcome") in NO_BUY
                and not ev.get("strategy_batch") and not line.get("trade_id")
                and str(line.get("ts") or "").endswith("+00:00"))


def _span(day: str) -> dict:
    """The India day as the journal's own UTC text."""
    start = datetime.fromisoformat(day) - timedelta(hours=5, minutes=30)
    return {"$gte": start.isoformat(), "$lt": (start + timedelta(days=1)).isoformat()}


def due_days(today: str) -> list:
    """Every day that ended more than KEEP_DAYS full days ago, oldest first."""
    first, last = date.fromisoformat(FIRST_DAY), date.fromisoformat(today) - timedelta(days=KEEP_DAYS + 1)
    return [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]


# ------------------------------------------------------------------ a line as text, and back

def _doc(text: bytes):
    return json_util.loads(text) if b'"$' in text else json.loads(text)


def _text(doc, raw: bytes):
    """The line as JSON that gives back exactly the same bytes; None when neither
    form does (such a line stays in the journal)."""
    for make in (lambda: json.dumps(doc, ensure_ascii=False, allow_nan=False),
                 lambda: json_util.dumps(doc, ensure_ascii=False, json_options=json_util.CANONICAL_JSON_OPTIONS)):
        try:
            text = make().encode()
            if bytes(BSON.encode(_doc(text))) == raw:
                return text
        except Exception:                                       # noqa: BLE001 - the other form, or it stays
            continue
    return None


# ------------------------------------------------------------------ the database, asked strictly

def _sure(collection, raw=False):
    """Acknowledged by most of the cluster, read from the primary."""
    from pymongo import ReadPreference, WriteConcern
    from pymongo.read_concern import ReadConcern
    return collection.with_options(codec_options=RAW_OPTIONS if raw else None, read_preference=ReadPreference.PRIMARY,
                                   write_concern=WriteConcern("majority", wtimeout=60_000), read_concern=ReadConcern("majority"))


def _old_lines(archive, day: str, kept: dict | None = None):
    """(the line's own bytes, its text) for every refusal of that day in the journal."""
    kept = {} if kept is None else kept
    rows = _sure(archive, raw=True).find({"ts": _span(day), "action": ACTION})
    for row in rows.sort([("ts", 1), ("_id", 1)]).batch_size(200).max_time_ms(READ_MS):
        try:
            raw = unpack_raw(row.raw)
            doc = BSON(raw).decode(codec_options=OPTIONS)
        except ArchiveFormatError:
            kept["unreadable"] = kept.get("unreadable", 0) + 1
            continue
        text = _text(doc, raw) if refusal(doc) else None
        if text is None:
            why = "not_exact" if refusal(doc) else "not_a_refusal"
            kept[why] = kept.get(why, 0) + 1
            continue
        yield raw, text


# ------------------------------------------------------------------ one day's file

def _part(day: str, n: int) -> str:
    return f"{day}#{n:05d}"


def pieces(parts, head: dict):
    """The file as stored, piece by piece. The last piece is given out only when
    the whole matches the size and the fingerprint taken while writing."""
    sha, size = hashlib.sha256(), 0
    for n in range(head["pieces"]):
        row = parts.find_one({"_id": _part(head["_id"], n)})
        if row is None:
            raise Stop(f"piece {n + 1} of {head['pieces']} of the file of {head['_id']} is missing")
        data = bytes(row["data"])
        sha.update(data)
        size += len(data)
        if n == head["pieces"] - 1 and (size != head["bytes"] or sha.hexdigest() != head["sha256"]):
            raise Stop(f"the file of {head['_id']} is not the one that was written")
        yield data


def read_day(parts, head: dict):
    """Every line of one day's file. Unpacked a little at a time: a 4 MB piece
    holds about 200 MB of text."""
    unpack, rest = lzma.LZMADecompressor(), b""
    for data in pieces(parts, head):
        while True:
            rest += unpack.decompress(data, max_length=1_000_000)
            *whole, rest = rest.split(b"\n")
            yield from whole
            if unpack.eof or unpack.needs_input:
                break
            data = b""
    if not unpack.eof or unpack.unused_data or rest:
        raise Stop(f"the file of {head['_id']} does not end where it should")


def _write(files, parts, archive, day: str, hold) -> dict:
    """Write the day's file and return its record (still "writing")."""
    files.replace_one({"_id": day}, {"_id": day, "state": "writing", "at": datetime.utcnow().isoformat()}, upsert=True)
    parts.delete_many({"_id": {"$gte": day + "#", "$lt": day + "$"}})    # of a run that died before its check
    head = {"_id": day, "state": "writing", "at": datetime.utcnow().isoformat(), "lines": 0, "bytes": 0,
            "text_bytes": 0, "pieces": 0, "kept": {}}
    pack, wait, sha = lzma.LZMACompressor(preset=1), bytearray(), hashlib.sha256()

    def store(data: bytes):
        hold()
        parts.insert_one({"_id": _part(day, head["pieces"]), "data": Binary(data)})
        sha.update(data)
        head["bytes"] += len(data)
        head["pieces"] += 1

    for _, text in _old_lines(archive, day, head["kept"]):
        wait += pack.compress(text + b"\n")
        head["lines"] += 1
        head["text_bytes"] += len(text) + 1
        while len(wait) >= PIECE:
            store(bytes(wait[:PIECE]))
            del wait[:PIECE]
    if head["lines"]:
        wait += pack.flush()
        for i in range(0, len(wait), PIECE):
            store(bytes(wait[i:i + PIECE]))
    head["sha256"] = sha.hexdigest()
    return head


def _check(parts, archive, head: dict) -> None:
    """The stored file against the journal, both read again from the database."""
    n = 0
    for text, old in zip_longest(read_day(parts, head), _old_lines(archive, head["_id"])):
        if text is None or old is None or bytes(BSON.encode(_doc(text))) != old[0]:
            raise Stop(f"line {n + 1} of the file of {head['_id']} is not the same as in the journal")
        n += 1
    if n != head["lines"]:
        raise Stop(f"the file of {head['_id']} has {n} lines, not {head['lines']}")


def _remove(parts, archive, head: dict, hold) -> int:
    """Take the lines of a checked file out of the journal. The file is read to
    its end, fingerprint included, before the first line goes."""
    ids, gone = [_doc(t)["_id"] for t in read_day(parts, head)], 0
    if len(ids) != head["lines"]:
        raise Stop(f"the file of {head['_id']} has {len(ids)} lines, not {head['lines']}")
    for i in range(0, len(ids), BATCH):
        hold()
        gone += archive.delete_many({"_id": {"$in": ids[i:i + BATCH]}, "action": ACTION, "ts": _span(head["_id"])}).deleted_count
    return gone


def file_day(source, day: str, today: str, hold=lambda: None) -> dict:
    """One day, from wherever the last run left it. Returns the day's record."""
    if day not in due_days(today):
        raise Stop(f"{day} is not older than {KEEP_DAYS} days")
    files, parts, archive = (_sure(source[c]) for c in (FILES, PARTS, "journal_archive"))
    head = files.find_one({"_id": day})
    if head is None and parts.find_one({"_id": {"$gte": day + "#", "$lt": day + "$"}}, {"_id": 1}):
        raise Stop(f"pieces of a file of {day} exist without its record")     # could be the only copy: hands off
    if head is None or head["state"] == "writing":
        head = _write(files, parts, archive, day, hold)
        if head["lines"]:
            _check(parts, archive, head)
        head["state"] = "checked" if head["lines"] else "empty"
        hold()
        files.replace_one({"_id": day}, head, upsert=True)
    if head["state"] == "checked":
        gone = _remove(parts, archive, head, hold)
        head.update(state="done", removed=gone, removed_at=datetime.utcnow().isoformat())
        files.replace_one({"_id": day}, head)
    if head["state"] not in ("done", "empty"):
        raise Stop(f"the record of {day} says {head['state']!r}, which is not known")
    return head


# ------------------------------------------------------------------ the evening run

def _lease(files, run: str):
    """One copy of the app at a time. Returns the call that keeps it (and says
    when it was lost)."""
    from pymongo.errors import DuplicateKeyError
    until = lambda: (datetime.utcnow() + timedelta(minutes=LEASE_MINUTES)).isoformat()      # noqa: E731
    try:
        files.update_one({"_id": "lease", "until": {"$lt": datetime.utcnow().isoformat()}},
                         {"$set": {"run": run, "until": until()}}, upsert=True)
    except DuplicateKeyError:
        raise Busy("another copy of the app is filing old lines") from None

    def hold():
        if files.update_one({"_id": "lease", "run": run}, {"$set": {"until": until()}}).matched_count != 1:
            raise Busy("another copy of the app took over")
    return hold


def file_old_lines(source, today: str, minutes: float = RUN_MINUTES) -> dict:
    """Every day that is due, oldest first, until the time is used up."""
    out = {"days": [], "lines": 0, "bytes": 0, "error": "", "busy": False, "left": 0}
    files, run, end = _sure(source[FILES]), uuid.uuid4().hex, time.monotonic() + minutes * 60
    try:
        hold = _lease(files, run)
        ready = {h["_id"] for h in files.find({"state": {"$in": ["done", "empty"]}}, {"_id": 1})}
        todo = [d for d in due_days(today) if d not in ready]
        while todo and time.monotonic() < end:
            head = file_day(source, todo[0], today, hold)
            todo.pop(0)
            if head["state"] == "done":
                out["days"].append(head["_id"])
                out["lines"] += head["lines"]
                out["bytes"] += head["bytes"]
        out["left"] = len(todo)
    except Busy as e:                                           # nothing wrong: the other copy does it
        out.update(error=str(e), busy=True)
    except Stop as e:
        out["error"] = str(e)
    except Exception as e:                                      # noqa: BLE001
        log.exception("filing old scan refusals")
        out["error"] = f"{type(e).__name__}: {e}"[:300]
    finally:
        try:
            files.delete_one({"_id": "lease", "run": run})
        except Exception:                                       # noqa: BLE001 - it runs out by itself
            log.warning("the lease of the old-lines job was not given back")
    return out


def run(where: str = "23:10") -> dict:
    """Every evening. Never raises; says what it did in the journal."""
    from . import db, state
    from .clock import ist_today_iso
    today, at = ist_today_iso(), datetime.utcnow().isoformat()
    out = {"days": [], "lines": 0, "bytes": 0, "error": "", "busy": False, "left": 0}
    try:
        if not due_days(today):
            LAST.update(out, at=at)
            return out
        if not db.is_connected():
            out["error"] = "the database is not connected"
        else:
            out = file_old_lines(db._DB, today)
    except Exception as e:                                      # noqa: BLE001
        log.exception("old scan refusals")
        out["error"] = f"{type(e).__name__}: {e}"[:300]
    LAST.update(out, at=at)
    if not out["days"] and (out["busy"] or not out["error"]):
        return out
    try:
        db.save_settings({"last": {**out, "at": at, "where": where}}, doc_id=STATUS_DOC)
    except Exception:                                           # noqa: BLE001
        pass
    p = state.portfolio()
    if out["days"]:
        p.decision_journal.append({
            "ts": at, "action": "OLD_REFUSALS_FILED", "where": where, "days": out["days"], "lines": out["lines"],
            "why": (f"{out['lines']:,} lines of stocks a scan looked at and did not buy, {_dates(out['days'])}, are older than "
                    f"{KEEP_DAYS} days. They were written to a file ({out['bytes'] / 1048576:.1f} MB), the file was compared line by "
                    "line, and only then they left the journal. Download it on Reports, Stored data.")})
    if out["error"] and not out["busy"]:
        p.decision_journal.append({"ts": at, "action": "OLD_REFUSALS_NOT_FILED", "where": where,
                                   "why": "Filing the scan refusals older than 90 days stopped: " + out["error"]
                                          + ". What was not in a checked file is still in the journal; the next evening tries again."})
    try:
        p.save()
    except Exception:                                           # noqa: BLE001
        pass
    return out


# ------------------------------------------------------------------ Reports, the download, /healthz

def _say(day: str, year=False) -> str:
    d = date.fromisoformat(day)
    return f"{d.day} {d:%b %Y}" if year else f"{d.day} {d:%b}"


def _dates(days: list) -> str:
    return _say(days[0], True) if len(days) == 1 else f"{_say(days[0])} to {_say(days[-1], True)}"


def _heads(source, month: str = "") -> list:
    want = {"state": {"$in": ["checked", "done"]}}
    if month:
        want["_id"] = {"$gte": month + "-01", "$lt": month + "-32"}
    return list(source[FILES].find(want).sort([("_id", 1)]).max_time_ms(5000))


def section() -> dict:
    """For Reports: the months there are files of, and which day goes next."""
    from . import db
    from .clock import ist_today_iso
    out = {"months": [], "next": "", "next_on": "", "error": ""}
    try:
        if not db.is_connected():
            return out
        by_month: dict = {}
        for h in _heads(db._DB):
            by_month.setdefault(h["_id"][:7], []).append(h)
        for month in sorted(by_month, reverse=True):
            hs = by_month[month]
            out["months"].append({"month": month, "name": f"{date.fromisoformat(month + '-01'):%B %Y}", "dates": _dates([h["_id"] for h in hs]),
                                  "lines": sum(h["lines"] for h in hs), "mb": sum(h["bytes"] for h in hs) / 1048576})
        ready = {h["_id"] for h in db._DB[FILES].find({"state": {"$in": ["done", "empty"]}}, {"_id": 1}).max_time_ms(5000)}
        day = date.fromisoformat(FIRST_DAY)
        while day.isoformat() in ready:
            day += timedelta(days=1)
        on = max(day + timedelta(days=KEEP_DAYS + 1), date.fromisoformat(ist_today_iso()))
        out.update(next=_say(day.isoformat(), True), next_on=_say(on.isoformat(), True))
        out["error"] = ((db.load_settings(doc_id=STATUS_DOC) or {}).get("last") or {}).get("error") or ""
    except Exception as e:                                      # noqa: BLE001
        log.exception("old-lines section")
        out["error"] = f"could not be read: {type(e).__name__}"
    return out


def download(month: str):
    """(bytes in all, the pieces) of a month's file, or None when there is none."""
    from . import db
    if not db.is_connected():
        return None
    source = db._DB
    heads = _heads(source, month)
    if not heads:
        return None
    return sum(h["bytes"] for h in heads), (data for h in heads for data in pieces(source[PARTS], h))


def status() -> dict:
    """For /healthz, from memory only."""
    return {"keep_days": KEEP_DAYS, "first_removal": (date.fromisoformat(FIRST_DAY) + timedelta(days=KEEP_DAYS + 1)).isoformat(),
            "last_run": dict(LAST) or None}
