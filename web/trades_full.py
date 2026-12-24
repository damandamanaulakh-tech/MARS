"""Row S55 (owner, 24 Dec 2026): the closed trades with what the app stored when it bought and sold
each one, as one file for the owner's review of the formulas on his own trades.

The plain Trades download names no segment and carries none of a buy's own readings, so a review
had to guess them. This file adds the segment, the checks a buy went through with their values,
its stop and target, its size record, every change of its levels, what ended it, and the rule
settings of each segment. It reads only: nothing stored is changed and no price series is written.

Most stored records are not in memory: the book keeps the newest ones and moves the rest to the
database, leaving a mark. The file is made when the owner presses download, and the moved records
are read then, a hundred at a time, with strict reads: if the database does not answer there is no
file, never a file that looks whole and is not. Each row says whether its record was found.
"""
from __future__ import annotations

import copy
import dataclasses
import json
import math
import os
import tempfile
from datetime import datetime

SCHEMA = "mars-closed-trades-1"
NAME = "trades_with_buy_record"
#: copies of things stored elsewhere (price bars, the settings manifest, fee tables): not for a review
HEAVY = frozenset({"validation", "validation_run", "validation_error", "data_zlib_base64",
                   "input_zlib_base64", "market_context", "buy_costs", "charge_evidence"})
LONG = 600              # a text longer than this is such a copy too
LIST = 64               # the stop-move log's own limit
SETTING = 4000          # a setting longer than this is a stock list, not a rule
NOT_RULES = ("state_dir", "universe", "custom_universe", "sector_map", "mode")
SECRET = ("secret", "token", "password", "key", "topic", "url", "email")
CHUNK = 100             # trades written, and moved records read, at a time
STORED, SALE_ONLY, NONE, NOT_READ = "stored", "sale only", "none", "not found"


def slim(x):
    """A stored record without its heavy copies. A check the buy never reached ('skipped') is left
    out: its absence says the same. Numbers that are not numbers become nothing."""
    if isinstance(x, dict):
        if {"state", "role"} <= x.keys():                       # one check of a decision
            out = {"state": x.get("state"), "value": slim(x.get("value")), "threshold": slim(x.get("threshold"))}
            if x.get("role") != "gate":                         # a quiet danger alarm reads 'failed': it refuses nothing
                out["role"] = str(x.get("role"))
            if x.get("state") in ("failed", "unavailable") and x.get("reason"):
                out["reason"] = str(x["reason"])[:200]
            return out
        out = {}
        for k, v in x.items():
            if k in HEAVY or (isinstance(v, dict) and v.get("state") == "skipped" and "role" in v):
                continue
            out[str(k)] = str(v)[:LONG] if k == "reason" and isinstance(v, str) else slim(v)
        return out
    if isinstance(x, (list, tuple)):
        return [slim(v) for v in list(x)[-LIST:]]
    if isinstance(x, bool) or x is None or isinstance(x, int):
        return x
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    text = x.isoformat() if isinstance(x, datetime) else str(x)
    return text if len(text) <= LONG else None


def _key(t) -> tuple:
    """A closed trade's identity, as the archive keys it (db._trade_key); a damaged row is only ever itself."""
    try:
        return (t.ticker, t.entry_date.isoformat(), t.exit_date.isoformat(), t.qty, t.reason)
    except Exception:
        return ("unreadable", id(t))


def row(t, moved=None, ev=None) -> dict:
    """One closed trade: the Trades download's own facts, its segment, and its stored record.
    `moved` = the records read back from the database, by sale id. `ev` = the trade's record as it
    stood when the file was begun (a save may move it to the database while the file is made)."""
    from trading.measured_kelly import trade_category
    ev = (getattr(t, "trade_evidence", None) or {}) if ev is None else ev
    state = NONE
    if ev.get("archived"):
        ev = (moved or {}).get(ev.get("exit_id")) or {}
        state = NOT_READ
    buy, sale = ev.get("entry") or {}, ev.get("exit") or {}
    if buy.get("status") == "unavailable":                      # held from before the app kept records: only its sale has one
        buy = {}
    if buy or sale:
        state = STORED if buy else SALE_ONLY
    return {
        "ticker": t.ticker, "qty": t.qty,
        "entry_date": t.entry_date.isoformat(), "exit_date": t.exit_date.isoformat(),
        "entry_price": t.entry_price, "exit_price": t.exit_price,
        "gross_pnl": slim(float(t.gross_pnl)), "costs": slim(float(t.costs)), "net_pnl": slim(float(t.net_pnl)),
        "reason": t.reason, "reason_before": getattr(t, "reason_before", "") or "",
        "sector": t.sector, "entry_score": slim(float(t.entry_score)), "reasoning": str(t.reasoning or "")[:LONG],
        "entry_notes": str(getattr(t, "entry_notes", "") or "")[:LONG],
        "tags": [str(x) for x in (getattr(t, "tags", None) or [])],
        "mode": getattr(t, "mode", "") or "", "segment": trade_category(t),
        "ca_applied": [str(x) for x in (getattr(t, "ca_applied", None) or [])],
        "record": state,
        "buy": slim(buy), "sale": slim(sale),
        "changes": [{k: slim(a.get(k)) for k in ("at", "reason", "before", "after", "details") if a.get(k) not in (None, {}, [])}
                    for a in (ev.get("amendments") or []) if isinstance(a, dict)][-LIST:],
        "changes_left_out": int(ev.get("amendments_omitted") or 0),
        "stop_moves": slim(ev.get("stop_moves") or []), "stop_moves_since": slim(ev.get("stop_moves_since")),
        "stop_moves_left_out": int(ev.get("stop_moves_omitted") or 0),
    }


def settings(cfg) -> dict:
    """The rule settings in use now (numbers, switches, short lists); no stock list, no folder,
    nothing that could be a key. The eight numbers each segment has of its own are under
    `segments`, not here: here they would be those of whichever segment the app stands on."""
    from web.routes.settings_routes import PRESET_OWNED_FIELDS
    out = {}
    for f in dataclasses.fields(cfg):
        if f.name in NOT_RULES or f.name in PRESET_OWNED_FIELDS or any(w in f.name.lower() for w in SECRET):
            continue
        try:
            text = json.dumps(getattr(cfg, f.name), allow_nan=False)
        except (TypeError, ValueError):
            continue
        if len(text) <= SETTING:
            out[f.name] = json.loads(text)
    return out


def segments(cfg) -> dict:
    """Each segment's own stop, target, trail, floor, holding limit and timing marks: its preset
    with the owner's stored changes, as the engine reads them for a holding of that segment."""
    from trading.modes import PRESETS
    from web.routes.settings_routes import PRESET_OWNED_FIELDS
    out = {}
    for mode in PRESETS:
        c = copy.copy(cfg)                                      # the shared settings are never touched
        c.mode = mode
        c.apply_mode_preset()
        out[mode] = {k: slim(getattr(c, k)) for k in PRESET_OWNED_FIELDS}
    return out


def write(portfolio, cfg, read_archive=None, read_moved=None) -> str:
    """Write the file: trades already moved to the archive first, then the book's own, one trade a
    line. `read_archive()` gives the archived trades and `read_moved(ids)` the records the book
    moved to the database; both must raise when they cannot read: the error is the caller's, and no
    file is left. Records are read and written a hundred trades at a time, so the size of the book
    does not decide the memory this takes. A row that cannot be read is left out and counted."""
    from trading.paper import ClosedTrade
    from trading.reports import _ensure_dir
    book = list(portfolio.trades)                               # the book first: a trade archived meanwhile is still in this list
    held, older, unread = {_key(t) for t in book}, [], 0
    for d in (read_archive() if read_archive is not None else ()):
        try:
            t = ClosedTrade.from_dict(d)
        except Exception:
            unread += 1
            continue
        if _key(t) not in held:                                 # archived and not yet trimmed from the book: written once
            older.append(t)
    # each record as it stands now: a save replaces a record by its mark, it never edits one
    pairs = [(t, getattr(t, "trade_evidence", None) or {}) for t in older + book]
    head = {"schema": SCHEMA, "made": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "build": os.environ.get("RENDER_GIT_COMMIT") or "", "times": "UTC, as the Trades download",
            "left_out_on_purpose": "trades closed before 15 Sep 2026 (archived as the time before MARS), as in the Trades download",
            "segment_on": getattr(cfg, "mode", ""), "segments": segments(cfg), "settings": settings(cfg)}
    count = {STORED: 0, SALE_ONLY: 0, NONE: 0, NOT_READ: 0}
    folder = _ensure_dir(portfolio)
    path = os.path.join(folder, NAME + ".json")
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=NAME, suffix=".tmp")      # two downloads at once never share a half-made file
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(head, allow_nan=False)[:-1] + ', "closed_trades": [')
            n = 0
            for i in range(0, len(pairs), CHUNK):
                part = pairs[i:i + CHUNK]
                ids = [ev.get("exit_id") for _, ev in part if ev.get("archived")]
                moved = read_moved(ids) if read_moved is not None and ids else {}
                for t, ev in part:
                    try:
                        r = row(t, moved, ev)
                        line = json.dumps(r, allow_nan=False, separators=(",", ":"))
                    except Exception:
                        unread += 1
                        continue
                    f.write("\n" + ("," if n else "") + line)
                    n += 1
                    count[r["record"]] += 1
            tail = {"trades": n, "with_record": count[STORED], "with_sale_record_only": count[SALE_ONLY],
                    "without_record": count[NONE], "record_not_found": count[NOT_READ], "rows_left_out_unreadable": unread}
            f.write("], " + json.dumps(tail)[1:])
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return path
