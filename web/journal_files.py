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
doubt leaves that day as it is, says so, and goes on with the next day.

The app never removes a file. Every file is read again to its end about once a
month, and Reports names one that is no longer whole. A file is JSON text, one line per decision,
compressed with xz; the days of a month are one download, because xz files can
simply follow each other. `put_back` is the way back.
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

from .journal_archive_codec import OPTIONS, RAW_OPTIONS, ArchiveFormatError, pack_raw, unpack_raw

log = logging.getLogger(__name__)
KEEP_DAYS = 90
FIRST_DAY = "2026-11-12"                # the first day the app wrote such lines (row SEQ-03)
FILES, PARTS, STATUS_DOC = "journal_files", "journal_file_parts", "journal_files"
ACTION = "SCAN_DECISION"
NO_BUY = ("blocked", "unavailable", "not_selected")
SCANS = ("scan", "ocean")               # not: owner_market, owner_limit, owner_strategy_batch, owner_buy_desk, owner_import, direct
PIECE = 4_000_000                       # bytes of a file in one record (the server's limit is 16 MB)
BATCH = 500                             # lines removed in one call
READ_MS = 180_000
RUN_MINUTES = 10                        # no new day is started after this
REREAD_DAYS = 30                        # every stored file is read again within about this many evenings,
REREAD_MINUTES = 2                      # with this much time of its own each evening
FILED, STAY = "OLD_REFUSALS_FILED", "OLD_REFUSALS_STAY"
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


def _raw(text: bytes):
    """The bytes a line of a file stands for; None when it is no line at all."""
    try:
        return bytes(BSON.encode(_doc(text)))
    except Exception:                                           # noqa: BLE001 - harmed text: many kinds of fault, one answer
        return None


def _text(doc, raw: bytes):
    """The line as JSON that gives back exactly the same bytes; None when no form
    does (such a line stays in the journal). Plain JSON first; the second form
    differs only where JSON has no word for a value (the ids of the lines of 12
    to 20 Nov 2026); the third names the type of every number."""
    for make in (lambda: json.dumps(doc, ensure_ascii=False, allow_nan=False),
                 lambda: json_util.dumps(doc, ensure_ascii=False, json_options=json_util.RELAXED_JSON_OPTIONS),
                 lambda: json_util.dumps(doc, ensure_ascii=False, json_options=json_util.CANONICAL_JSON_OPTIONS)):
        try:
            text = make().encode()
            if _raw(text) == raw:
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

def _part(head: dict, n: int) -> str:
    return f"{head['_id']}#{head['file']}#{n:05d}"


def pieces(parts, head: dict):
    """The file as stored, piece by piece. The last piece is given out only when
    the whole matches the size and the fingerprint taken while writing."""
    sha, size = hashlib.sha256(), 0
    for n in range(head["pieces"]):
        data = (parts.find_one({"_id": _part(head, n)}) or {}).get("data")
        if not isinstance(data, bytes):
            raise Stop(f"piece {n + 1} of {head['pieces']} of the file of {head['_id']} is missing")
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
            try:
                rest += unpack.decompress(data, max_length=1_000_000)
            except (lzma.LZMAError, EOFError):
                raise Stop(f"the file of {head['_id']} cannot be unpacked") from None
            *whole, rest = rest.split(b"\n")
            yield from whole
            if unpack.eof or unpack.needs_input:
                break
            data = b""
    if not unpack.eof or unpack.unused_data or rest:
        raise Stop(f"the file of {head['_id']} does not end where it should")


def _begin(files, parts, day: str, old: dict | None) -> dict:
    """Take the day for a new file. Only a record that is still "writing" can be
    replaced, and only the pieces of the file it names are cleared away: every
    file has its own id, so a copy of the app that slept through another's turn
    can never clear what the other one wrote."""
    from pymongo.errors import DuplicateKeyError
    head = {"_id": day, "state": "writing", "at": datetime.utcnow().isoformat(), "file": uuid.uuid4().hex, "lines": 0, "bytes": 0,
            "pieces": 0, "kept": {}}
    if old is None:
        try:
            files.insert_one(head)
        except DuplicateKeyError:
            raise Busy("another copy of the app took over") from None
    else:
        if files.replace_one({"_id": day, "state": "writing", "file": old["file"]}, head).matched_count != 1:
            raise Busy("another copy of the app took over")
        parts.delete_many({"_id": {"$gte": f"{day}#{old['file']}#", "$lt": f"{day}#{old['file']}$"}})
    return head


def _write(parts, archive, head: dict, hold) -> None:
    """Write the day's file, piece by piece, and count what is in it."""
    pack, wait, sha = lzma.LZMACompressor(preset=1), bytearray(), hashlib.sha256()

    def store(data: bytes):
        hold()
        parts.insert_one({"_id": _part(head, head["pieces"]), "data": Binary(data)})
        sha.update(data)
        head["bytes"] += len(data)
        head["pieces"] += 1

    for _, text in _old_lines(archive, head["_id"], head["kept"]):
        wait += pack.compress(text + b"\n")
        head["lines"] += 1
        while len(wait) >= PIECE:
            store(bytes(wait[:PIECE]))
            del wait[:PIECE]
    if head["lines"]:
        wait += pack.flush()
        for i in range(0, len(wait), PIECE):
            store(bytes(wait[i:i + PIECE]))
    head["sha256"] = sha.hexdigest()


def _check(parts, archive, head: dict) -> None:
    """The stored file against the journal, both read again from the database."""
    n = 0
    for text, old in zip_longest(read_day(parts, head), _old_lines(archive, head["_id"])):
        if text is None or old is None or _raw(text) != old[0]:
            raise Stop(f"line {n + 1} of the file of {head['_id']} is not the same as in the journal")
        n += 1
    if n != head["lines"]:
        raise Stop(f"the file of {head['_id']} has {n} lines, not {head['lines']}")


def _remove(parts, archive, head: dict, hold) -> int:
    """Take the lines of a checked file out of the journal. The file is read to
    its end, fingerprint included, before the first line goes."""
    if (n := sum(1 for _ in read_day(parts, head))) != head["lines"]:
        raise Stop(f"the file of {head['_id']} has {n} lines, not {head['lines']}")
    ids, gone = [_doc(t)["_id"] for t in read_day(parts, head)], 0
    for i in range(0, len(ids), BATCH):
        hold()
        gone += archive.delete_many({"_id": {"$in": ids[i:i + BATCH]}, "action": ACTION, "ts": _span(head["_id"])}).deleted_count
    return gone


def _next_state(files, head: dict, was: str, **new) -> None:
    """Store the step just finished, but only on the record of this very file: a
    copy of the app that slept through another's turn must not write over it."""
    head.update(new)
    if files.replace_one({"_id": head["_id"], "state": was, "file": head["file"]}, head).matched_count != 1:
        raise Busy("another copy of the app took over")


def file_day(source, day: str, today: str, hold=lambda: None) -> dict:
    """One day, from wherever the last run left it. Returns the day's record."""
    if day not in due_days(today):
        raise Stop(f"{day} is not older than {KEEP_DAYS} days")
    files, parts, archive = (_sure(source[c]) for c in (FILES, PARTS, "journal_archive"))
    head = files.find_one({"_id": day})
    if head is None and parts.find_one({"_id": {"$gte": day + "#", "$lt": day + "$"}}, {"_id": 1}):
        raise Stop(f"pieces of a file of {day} exist without its record")     # could be the only copy: hands off
    if head is None or head["state"] == "writing":
        head = _begin(files, parts, day, head)
        _write(parts, archive, head, hold)
        hold()                                                  # lost meanwhile? then a difference below means nothing
        if head["lines"]:
            _check(parts, archive, head)
        hold()
        _next_state(files, head, "writing", **({"state": "checked"} if head["lines"] else {"state": "empty", "told": not _stay(head)}))
    if head["state"] == "checked":
        try:
            gone = _remove(parts, archive, head, hold)
        except Stop as e:                                       # harmed since its check: a run that died may have removed some lines already
            left = sum(1 for _ in _old_lines(archive, day))
            why = f"{e}; it had {head['lines']:,} lines, and {left:,} scan refusals of that day are in the journal"
            _fault(files, head, why)
            raise Stop(why) from None
        _next_state(files, head, "checked", state="done", removed=gone, removed_at=datetime.utcnow().isoformat(),
                    read_at=datetime.utcnow().isoformat(), told=False, fault="", fault_told=True)
    if head["state"] not in ("done", "empty"):
        raise Stop(f"the record of {day} says {head['state']!r}, which is not known")
    return head


def put_back(source, day: str) -> int:
    """The way back, for a repair by hand (no screen and no job calls it): every
    line of a day's file into the journal again, byte for byte as it was. A line
    that is there is left as it is. Returns how many were missing."""
    from pymongo import UpdateOne
    parts, archive, n, some = _sure(source[PARTS]), _sure(source["journal_archive"]), 0, []
    head = _sure(source[FILES]).find_one({"_id": day})
    if head is None or head["state"] not in ("checked", "done"):
        raise Stop(f"there is no file of {day}")
    todo = sum(1 for _ in read_day(parts, head))                # the whole file is sound before a line is written
    for text in read_day(parts, head):
        line = BSON(pack_raw(bytes(BSON.encode(_doc(text))))).decode(codec_options=OPTIONS)
        some.append(UpdateOne({"_id": line["_id"]}, {"$setOnInsert": line}, upsert=True))
        todo -= 1
        if len(some) == 100 or not todo:
            n, some = n + archive.bulk_write(some, ordered=False).upserted_count, []
    return n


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


def _fault(files, head: dict, why: str) -> None:
    """Keep in the day's record what is wrong with its file ("" when nothing is).
    A new finding waits there until it was told (`run`)."""
    new = {} if why == (head.get("fault") or "") else {"fault": why, "fault_told": not why}
    files.update_one({"_id": head["_id"], "file": head["file"]}, {"$set": {"read_at": datetime.utcnow().isoformat(), **new}})
    if new and why:
        log.error("old scan refusals: %s", why)


def reread(files, parts) -> None:
    """Read the files that were read longest ago once more, a thirtieth of them
    each evening: is what left the journal still there, whole?"""
    heads, end = list(files.find({"state": "done"})), time.monotonic() + REREAD_MINUTES * 60
    for h in sorted(heads, key=lambda h: str(h.get("read_at") or ""))[:-(-len(heads) // REREAD_DAYS)]:
        if time.monotonic() >= end:
            break
        try:
            n = sum(1 for _ in read_day(parts, h))
            _fault(files, h, "" if n == h["lines"] else f"the file of {h['_id']} has {n} lines, not {h['lines']}")
        except Stop as e:
            _fault(files, h, str(e))


def _plain(e: Exception) -> str:
    """For the owner and the open /healthz page: no server names. The log has the rest."""
    from pymongo.errors import PyMongoError
    return (f"the database did not answer as it should ({type(e).__name__})" if isinstance(e, PyMongoError)
            else f"an unexpected fault ({type(e).__name__}); the server log has the details")


def file_old_lines(source, today: str, minutes: float = RUN_MINUTES) -> dict:
    """Every day that is due, oldest first, until the time is used up. A day that
    cannot be done is left as it is and does not hold up the others."""
    out = dict(NOTHING, days=[], troubles=[])
    files, run, end = _sure(source[FILES]), uuid.uuid4().hex, time.monotonic() + minutes * 60
    try:
        from pymongo.errors import ExecutionTimeout
        hold = _lease(files, run)
        ready = {h["_id"] for h in files.find({"state": {"$in": ["done", "empty"]}}, {"_id": 1})}
        todo = [d for d in due_days(today) if d not in ready]
        out["left"] = len(todo)
        for day in todo:
            if time.monotonic() >= end:
                break
            try:
                head = file_day(source, day, today, hold)
            except (Stop, ExecutionTimeout) as e:
                hold()                                          # lost our turn? then the trouble may be the other copy's work
                out["troubles"].append(str(e) if isinstance(e, Stop) else f"the journal lines of {day} could not be read in time")
                continue
            out["looked"] += 1
            out["left"] -= 1
            if head["state"] == "done":
                out["days"].append(day)
                out["lines"] += head["lines"]
        reread(files, _sure(source[PARTS]))
    except Busy as e:                                           # nothing wrong: the other copy does it
        out.update(error=str(e), busy=True)
    except Exception as e:                                      # noqa: BLE001
        log.exception("filing old scan refusals")
        out["troubles"].append(_plain(e))
        out["cut"] = True
    finally:
        try:
            files.delete_one({"_id": "lease", "run": run})
        except Exception:                                       # noqa: BLE001 - it runs out by itself
            log.warning("the lease of the old-lines job was not given back")
    out["error"] = out["error"] or _few(out["troubles"])
    return out


def _few(troubles: list) -> str:
    return "; ".join(troubles[:3]) + (f"; and {len(troubles) - 3} more" if len(troubles) > 3 else "")


#: days: filed this evening, with so many lines; looked: days gone through, the ones without a refusal too; left: days still
#: due; troubles: what could not be done, a sentence each (error: the first of them); cut: a fault ended the run before its end
NOTHING = {"days": [], "lines": 0, "looked": 0, "left": 0, "troubles": [], "error": "", "cut": False, "busy": False}


def _stay(head: dict) -> int:
    """Refusals of that day a file could not hold exactly: they stay in the journal."""
    kept = head.get("kept") or {}
    return kept.get("unreadable", 0) + kept.get("not_exact", 0)


def _news(source, p) -> tuple:
    """What the journal was not told yet, also from a run that ended before it could:
    (the journal's lines, the marks to set once the book is stored)."""
    files = _sure(source[FILES])
    waits = lambda action: {d for r in p.decision_journal if r.get("action") == action for d in r.get("days") or []}      # noqa: E731 - said, not stored yet
    done, harmed = (list(files.find({mark: False}).sort([("_id", 1)])) for mark in ("told", "fault_told"))
    filed = [h for h in done if h["state"] == "done" and h["_id"] not in waits(FILED)]
    stay = [h for h in done if _stay(h) and h["_id"] not in waits(STAY)]
    lines = []
    if filed:
        n, days = sum(h["lines"] for h in filed), [h["_id"] for h in filed]
        lines.append({"action": FILED, "days": days, "lines": n, "why": (
            f"{n:,} lines of stocks a scan looked at and did not buy, {_dates(days)}, are older than {KEEP_DAYS} days. Each day was "
            f"written to a file ({sum(h['bytes'] for h in filed) / 1048576:.1f} MB in all), the file was compared line by line, and only then "
            "the lines left the journal. Download them on Reports, Stored data.")})
    if stay:
        n, days = sum(_stay(h) for h in stay), [h["_id"] for h in stay]
        lines.append({"action": STAY, "days": days, "lines": n, "why": (
            f"{n:,} lines older than {KEEP_DAYS} days ({_dates(days)}) could not be read or copied exactly, so they stay in the journal.")})
    for h in harmed:
        lines.append({"action": "OLD_REFUSALS_FILE_NOT_WHOLE", "days": [h["_id"]], "why": (
            f"A stored file of old scan refusals is no longer whole: {h['fault']}. "
            "A copy downloaded earlier is still good; the database's own backup is the other way back.")})
    return lines, [(h["_id"], "told") for h in done] + [(h["_id"], "fault_told") for h in harmed]


def _last(out: dict, at: str) -> None:
    LAST.update({k: v for k, v in out.items() if k not in ("troubles", "cut")}, at=at)


def run(where: str = "23:10") -> dict:
    """Every evening. Never raises; says in the journal what is new, once."""
    from . import db, state
    from .clock import ist_today_iso
    today, at = ist_today_iso(), datetime.utcnow().isoformat()
    out = dict(NOTHING, days=[])
    try:
        if not due_days(today):
            _last(out, at)
            return out
        if not db.is_connected():
            out["error"] = "the database is not connected"
            _last(out, at)
            return out
        source = db._DB
        out = file_old_lines(source, today)
        _last(out, at)
        if out["busy"]:
            return out
        p, keep = state.portfolio(), {"doc_id": STATUS_DOC}
        told = (db.load_settings(**keep) or {}).get("told") or []
        db.save_settings({"last": {"error": out["error"], "days": out["days"], "left": out["left"], "at": at, "where": where}}, **keep)
        lines, marks = _news(source, p)
        if new := [x for x in out["troubles"] if x not in told]:      # each trouble is told once; Reports shows it until it is over
            lines.append({"action": "OLD_REFUSALS_NOT_FILED", "why": "Filing the scan refusals older than 90 days did not finish: " + _few(new)
                          + ". Lines that are not in a checked file are still in the journal. It is tried again every evening; Reports, "
                          "Stored data shows this until it is over."})
        there = {r.get("why") for r in p.decision_journal}      # said on an evening the book could not be stored
        p.decision_journal.extend({"ts": at, "where": where, **x} for x in lines if x["why"] not in there)
        if not (lines or marks) or p.save() is True:
            for day, mark in marks:
                _sure(source[FILES]).update_one({"_id": day}, {"$set": {mark: True}})
            now = out["troubles"] + [x for x in told if out["cut"] and x not in out["troubles"]]      # a run cut short did not see them all
            if now != told:
                db.save_settings({"told": now}, **keep)
    except Exception as e:                                      # noqa: BLE001
        log.exception("old scan refusals")
        out["error"] = out["error"] or _plain(e)
        _last(out, at)
    return out


# ------------------------------------------------------------------ Reports, the download, /healthz

def _say(day: str, year=False) -> str:
    d = date.fromisoformat(day)
    return f"{d.day} {d:%b %Y}" if year else f"{d.day} {d:%b}"


def _dates(days: list) -> str:
    if len(days) == 1:
        return _say(days[0], True)
    first, last = _say(days[0], days[0][:4] != days[-1][:4]), _say(days[-1], True)
    whole = len(days) == (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days + 1
    return f"{first} to {last}" if whole else f"{len(days)} days between {first} and {last}"


def _heads(source, when: str = "") -> list:
    """The records of the files there are: all, or those of a month or a day."""
    want = {"state": {"$in": ["checked", "done"]}}
    if when:
        want["_id"] = when if len(when) == 10 else {"$gte": when + "-01", "$lt": when + "-32"}
    return list(source[FILES].find(want).sort([("_id", 1)]).max_time_ms(5000))


def section() -> dict:
    """For Reports: the months there are files of, and which day goes next."""
    from . import db
    from .clock import ist_today_iso
    out = {"months": [], "next": "", "next_on": "", "waits": False, "stay": 0, "error": "", "unread": False}
    try:
        if not db.is_connected():
            return {**out, "unread": True}
        by_month: dict = {}
        for h in _heads(db._DB):
            by_month.setdefault(h["_id"][:7], []).append(h)
        for month in sorted(by_month, reverse=True):
            hs = by_month[month]
            out["months"].append({"month": month, "name": f"{date.fromisoformat(month + '-01'):%B %Y}", "dates": _dates([h["_id"] for h in hs]),
                                  "days": [{"day": h["_id"], "say": _say(h["_id"])} for h in hs],
                                  "lines": sum(h["lines"] for h in hs), "faults": [h["fault"] for h in hs if h.get("fault")], "mb": sum(h["bytes"] for h in hs) / 1048576})
        heads = list(db._DB[FILES].find({"state": {"$in": ["done", "empty"]}}, {"kept": 1}).max_time_ms(5000))
        ready, out["stay"] = {h["_id"] for h in heads}, sum(_stay(h) for h in heads)
        day = date.fromisoformat(FIRST_DAY)
        while day.isoformat() in ready:
            day += timedelta(days=1)
        today = date.fromisoformat(ist_today_iso())
        on = max(day + timedelta(days=KEEP_DAYS + 1), today)
        out.update(waits=on > today, next=_say(day.isoformat(), True), next_on=_say(on.isoformat(), True))
        out["error"] = ((db.load_settings(doc_id=STATUS_DOC) or {}).get("last") or {}).get("error") or ""
    except Exception:                                           # noqa: BLE001
        log.exception("old-lines section")
        out.update(months=[], unread=True)
    return out


def download(when: str):
    """(bytes in all, the pieces) of the file of a month or a day, or None when
    there is none."""
    from . import db
    if not db.is_connected():
        return None
    source = db._DB
    heads = _heads(source, when)
    if not heads:
        return None
    return sum(h["bytes"] for h in heads), (data for h in heads for data in pieces(source[PARTS], h))


def status() -> dict:
    """For /healthz, from memory only: the last run since the app started."""
    return {"keep_days": KEEP_DAYS, "first_removal": (date.fromisoformat(FIRST_DAY) + timedelta(days=KEEP_DAYS + 1)).isoformat(),
            "last_run": dict(LAST) or None}
