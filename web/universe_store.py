"""Row D28: the stock list the 08:50 job fetched survives a restart.

The job rewrites data/upstox_nse_equities.csv on disk, and a deploy or restart
brings back the copy shipped with the app (weeks old). The last fetched list is
therefore kept in the database with its day and put back at start-up, and
"fetched today" is decided by that day, not by the file's own time - a fresh
checkout is dated today whatever it holds.
"""
from __future__ import annotations

import base64
import csv
import io
import logging
import os
import tempfile
import zlib
from datetime import datetime

log = logging.getLogger(__name__)
DOC = "universe_file"           # settings doc
MAX_AGE_DAYS = 45               # an older stored copy is not put back over the shipped one
FIELDS = ("ticker", "trading_symbol", "name", "isin", "instrument_key", "mis_allowed")
#: what this process is using; read by /healthz without touching the database
STATUS: dict = {"day": "", "source": "shipped with the app", "kept": None, "partial": False, "unread": False}
RECENT_DAYS = 7                 # an older list does not say who is still listed today
SHRINK_LIMIT = 0.10             # more of the last list gone in one fetch: a partial answer, not a market


def _today() -> str:
    from .clock import ist_today_iso
    return ist_today_iso()


def _rows(text: str) -> int:
    """Rows of a well-formed list; 0 when it is not one."""
    from trading.universe_refresh import MIN_ROWS
    try:
        r = csv.DictReader(io.StringIO(text))
        if not set(FIELDS) <= set(r.fieldnames or ()):
            return 0
        n = sum(1 for row in r if (row.get("ticker") or "").endswith(".NS") and row.get("instrument_key"))
    except csv.Error:
        return 0
    return n if n >= MIN_ROWS else 0


def keep(path: str | None = None, summary: dict | None = None) -> bool:
    """After a good fetch: store the file. False = the next restart goes back
    to the previous copy (the caller says so). `summary` is what the refresh
    returned: a list that lost over a tenth of the last one is not stored."""
    from . import db
    from trading.universe_refresh import default_universe_path
    gone = (summary or {}).get("removed") or 0
    before = ((summary or {}).get("total") or 0) - ((summary or {}).get("added") or 0) + gone
    STATUS.update(day=_today(), source="fetched", kept=False, partial=gone > SHRINK_LIMIT * before, unread=False)
    if STATUS["partial"]:
        log.warning("stock list not kept: %d of %d names gone in one fetch", gone, before)
        return False
    try:
        with open(path or default_universe_path(), encoding="utf-8", newline="") as fh:
            text = fh.read()
        n = _rows(text)
        if not n:
            return False
        STATUS["kept"] = bool(db.save_settings({
            "day": STATUS["day"], "at": datetime.utcnow().isoformat(), "rows": n,
            "z": base64.b64encode(zlib.compress(text.encode("utf-8"), 9)).decode("ascii")}, doc_id=DOC))
    except Exception:                                       # noqa: BLE001
        log.exception("stock list not kept in the database")
    return STATUS["kept"]


def restore(path: str | None = None) -> bool:
    """At start-up: put the stored list back on disk. Never raises; anything
    unreadable, short or old leaves the shipped file as it is."""
    from . import db
    from trading.universe_refresh import default_universe_path
    path = path or default_universe_path()
    try:
        STATUS["unread"] = db.mongo_expected()              # until the answer is in; the minute job asks again
        doc = db.load_settings_to_change(DOC)
        if db.mongo_expected() and not STATUS["unread"]:
            return False                                    # a new list was fetched while this one was asked for
        STATUS["unread"] = False
        day = str(doc.get("day") or "")
        if not day or not doc.get("z"):
            return False
        age = (datetime.fromisoformat(_today()) - datetime.fromisoformat(day)).days
        text = zlib.decompress(base64.b64decode(doc["z"])).decode("utf-8")
        if not 0 <= age <= MAX_AGE_DAYS or not _rows(text):
            log.warning("stored stock list of %s not used (age %s days)", day, age)
            return False
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), suffix=".csv.tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise
        STATUS.update(day=day, source="database copy", kept=True)
        log.info("stock list of %s put back from the database (%d rows)", day, doc.get("rows") or 0)
        return True
    except Exception:                                       # noqa: BLE001
        log.exception("stored stock list could not be put back")
        return False


def tells_who_is_listed() -> bool:
    """Whether the list in use is recent and whole enough to drop a stock by."""
    try:
        age = (datetime.fromisoformat(_today()) - datetime.fromisoformat(STATUS["day"])).days
    except ValueError:                                      # the copy shipped with the app: weeks old
        return False
    return 0 <= age <= RECENT_DAYS and not STATUS["partial"]


def fetched_today() -> bool:
    """This process fetched it today, or put back a copy fetched today."""
    return STATUS["day"] == _today()
