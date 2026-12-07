"""The saved book document: keep it under the database's 16 MiB limit (row S51).

LIVE FAULT, 7 Dec 2026: from 14:31 IST every book save was refused with
"DocumentTooLarge" - the one Mongo document that holds the whole book had
grown past 16 MiB. New buys paused (no save, no buy), and the 18:36 restart
reloaded the 14:31 copy, so the sales made in between came back as open
positions. Measured the same evening (docs/repairs/releases/
2026-12-07-book-record-size.md): most of the ~14 MiB was trade evidence, and
two parts of it are COPIES of records the database already keeps elsewhere:

* `validation.data_zlib_base64` - the compressed price frames each buy was
  judged on (about 13-26 KB per position). The forward-validation outbox
  exports it, whole, inside the entry event (`validation_events`, written
  `$setOnInsert`); once that event's key is in `validation_state["seen"]`
  the database holds it durably.
* `exit.validation_run` - the full settings manifest of the exit (32-50 KB
  per closed trade). The exit event export stores it in `validation_runs`;
  once the exit event's key is in `seen` it is durable too.

So the SAVED document carries those two parts only until their export is
acknowledged, then a pointer. The running book in memory is never changed:
every reader in this process sees exactly the bytes it saw before. After a
restart the reloaded positions simply lack the copy; the only code that reads
it (forward_validation.stage) reads it only for a key not yet in `seen`, and
is told never to stage a slimmed record (`data_offloaded`).

No money rule reads either part (grep-verified: the money path reads
entry.bar.interval/status, entry.fill.qty and the evidence's trade_id, all
kept).

Also here: the size of every saved document, measured part by part with the
same BSON encoder the driver uses, so /healthz shows how close the book is to
the limit and a refused save names its largest parts.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

LIMIT_BYTES = 16 * 1024 * 1024          # the server's document limit (16 MiB)
WARN_BYTES = 12 * 1024 * 1024           # shown as "near the limit" on /healthz


def _entry_key(trade_id):
    from trading import validation as v
    return v.digest(["entry", trade_id])


def _exit_key(trade_id, exit_id):
    from trading import validation as v
    return v.digest(["exit", trade_id, exit_id])


def slim_evidence(evidence: dict, seen: set) -> tuple[dict, dict]:
    """Return (the evidence as it should be SAVED, what was left out).

    The input is never modified; a part is left out only when its export is
    acknowledged (its event key is in `seen`)."""
    if not isinstance(evidence, dict) or not evidence:
        return evidence, {}
    trade_id = evidence.get("trade_id")
    if not trade_id:
        return evidence, {}
    out = evidence
    dropped: dict = {}
    record = evidence.get("validation")
    if (isinstance(record, dict) and "data_zlib_base64" in record
            and _entry_key(trade_id) in seen):
        slim = {k: v for k, v in record.items() if k != "data_zlib_base64"}
        slim["data_offloaded"] = True
        out = dict(out)
        out["validation"] = slim
        dropped["prices"] = len(record.get("data_zlib_base64") or "")
    exit_ = evidence.get("exit")
    run = exit_.get("validation_run") if isinstance(exit_, dict) else None
    if (isinstance(run, dict) and run.get("settings") and run.get("id")
            and exit_.get("id") and _exit_key(trade_id, exit_["id"]) in seen):
        if out is evidence:
            out = dict(out)
        new_exit = dict(exit_)
        new_exit["validation_run"] = {"id": run["id"], "offloaded": True}
        out["exit"] = new_exit
        dropped["manifest"] = 1
    return out, dropped


def doc_positions(positions: dict, seen: set, tally: dict) -> dict:
    rows = {}
    for key, pos in positions.items():
        row = pos.to_dict()
        ev, dropped = slim_evidence(row.get("trade_evidence") or {}, seen)
        if dropped:
            row["trade_evidence"] = ev
            tally["positions"] = tally.get("positions", 0) + 1
        rows[key] = row
    return rows


def doc_trades(trades: list, seen: set, tally: dict) -> list:
    rows = []
    for trade in trades:
        row = trade.to_dict()
        ev, dropped = slim_evidence(row.get("trade_evidence") or {}, seen)
        if dropped:
            row["trade_evidence"] = ev
            tally["trades"] = tally.get("trades", 0) + 1
        rows.append(row)
    return rows


def measure(doc: dict) -> Optional[dict]:
    """BSON bytes of the document, total and per top-level part. None when
    the encoder is unavailable or refuses a value (the save itself decides
    then); never raises."""
    try:
        import bson
    except Exception:
        return None
    try:
        parts = {k: len(bson.encode({k: v})) for k, v in doc.items()}
    except Exception:
        return None
    total = sum(parts.values()) - 5 * max(len(parts) - 1, 0)
    if "positions" in doc:
        ev = 0
        try:
            for row in (doc.get("positions") or {}).values():
                ev += len(bson.encode({"e": row.get("trade_evidence") or {}}))
        except Exception:
            ev = None
        parts_extra = {"positions_evidence": ev}
    else:
        parts_extra = {}
    top = sorted(parts.items(), key=lambda kv: kv[1], reverse=True)
    return {"bytes": total, "parts": dict(top), **parts_extra}


def summary(size: Optional[dict], tally: dict, now: Optional[datetime] = None) -> dict:
    now = now or datetime.utcnow()
    if not size:
        return {"at": now.isoformat(), "bytes": None, "offloaded": dict(tally)}
    total = size["bytes"]
    top = list(size["parts"].items())[:6]
    return {
        "at": now.isoformat(),
        "bytes": total,
        "mib": round(total / (1024 * 1024), 2),
        "limit_mib": 16,
        "near_limit": total >= WARN_BYTES,
        "largest": [{"part": k, "mib": round(b / (1024 * 1024), 2)} for k, b in top],
        "positions_evidence_mib": (round(size["positions_evidence"] / (1024 * 1024), 2)
                                   if size.get("positions_evidence") is not None else None),
        "offloaded": dict(tally),
    }


def too_large_reason(info: dict) -> Optional[str]:
    """A refused save over the limit names its largest parts."""
    if not info or not info.get("bytes") or info["bytes"] < LIMIT_BYTES:
        return None
    parts = ", ".join(f"{p['part']} {p['mib']} MiB" for p in info.get("largest", [])[:4])
    return (f"DocumentTooLarge: the saved book is {info['mib']} MiB, over the 16 MiB "
            f"database limit; largest parts: {parts}")
