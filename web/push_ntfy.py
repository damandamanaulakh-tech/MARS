"""Phone alerts via ntfy.sh (owner-approved 2026-07-27: "ok u can make the
phone alerts").

Why ntfy and not Web Push: pywebpush's native deps (http-ece/cryptography)
fail to build in this environment and would put Render's `pip install` — and
therefore the LIVE app deploy — at risk for a convenience feature. ntfy.sh is
plain HTTP POST over httpx (already a dependency), no accounts, no keys.

How it works for the owner:
  1. Install the free "ntfy" app (Play Store / App Store).
  2. Open AM07 Settings -> Phone alerts -> Enable. The card shows a private
     topic name (random 24-hex, unguessable — treat it like a password).
  3. In the ntfy app: Subscribe to topic -> paste the topic name. Done.

What gets pushed: BUY / SELL journal events, SCAN_FAILED, DATA_STALE, and
CORRECTION_VIX_REENTRY (the re-entry signal the owner is waiting on).
OCEAN_BLOCKED and HOLD lines are deliberately excluded — daily noise.

Persistence: topic + enabled flag + last-push cursor live in the Mongo
settings collection (doc_id="push"). Without Mongo the feature reports
itself unavailable rather than generating a topic that dies on restart.
NTFY_TOPIC env overrides the stored topic (escape hatch).
"""

from __future__ import annotations

import logging
import os
from collections import deque
import secrets
from typing import Optional

import httpx

from . import db

log = logging.getLogger(__name__)

NTFY_URL = "https://ntfy.sh"
DOC_ID = "push"

# Journal actions worth a phone buzz. Everything else is dashboard material.
PUSH_ACTIONS = {
    "BUY": "🟢",
    # Owner 2026-10-21 ("how do i know its blocked"): one line per rotation
    # saying what each category did and what stopped it.
    "ROTATION_SUMMARY": "📋",
    "SELL": "🔴",
    "DANGER_ALERT": "🚨",
    "DANGER_TIGHTEN": "🚨",
    # Row S5 (owner 2 Dec): a day closed under its stop with no sale.
    "STOP_OVERDUE": "⏰",

    "SCAN_FAILED": "⚠️",
    "DATA_STALE": "⚠️",
    "CORRECTION_VIX_REENTRY": "🚀",
    # AUDIT FIX B5 (2026-08-09): the -2% halt used to fire SILENTLY — the
    # alerts page promised a kill-switch alert whose notifier had zero
    # callers. The halt and the crash-brake now reach the phone.
    "KILL_SWITCH_SCAN": "🛑",
    "EXIT_HELD_NO_QUOTE": "⚠️",
    "SQUARE_OFF_HELD_NO_QUOTE": "⚠️",
    # AUDIT FIX C9 (2026-08-09): five FAILED job actions were journal-only —
    # a universe refresh failing every day for a week was invisible unless
    # the owner read the journal. "Is the machine alive" events buzz now.
    "UNIVERSE_REFRESH_FAILED": "⚠️",
    "FILINGS_FAILED": "⚠️",
    "DATA_REFRESH_FAILED": "⚠️",
    "TRIGGER_LAYER_FAILED": "⚠️",
    "SERIES_WATCH_FAILED": "⚠️",
    "MONGO_OFFLINE_HALT": "🛑",
    "SETTINGS_UNREAD": "🛑",
    "SETTINGS_READ": "✅",
    "PORTFOLIO_SAVE_ENTRY_HALT": "🛑",
    "MONGO_RECOVERED": "✅",
    "MONGO_RECOVERED_CONFLICT": "🛑",
    "CORRUPT_STATE_RESET": "🛑",
    # Owner one-time order of 16 Dec (sell every holding up 5% or more): the
    # arming and the summary of what it sold reach the phone.
    "OWNER_ORDER_ARMED": "💰",
    "OWNER_PROFIT_EXIT": "💰",
    # Row S53 (owner 22 Dec, "Add a reset row"): the one-time stop reset says
    # what it moved and what it left alone.
    "STOP_RESET": "🧭",
    # Row D42: one buzz when the market state changes (bull extension, neutral,
    # correction, panic).
    "MARKET_STATE_CHANGE": "🌡️",
}


def _load() -> dict:
    return db.load_settings(doc_id=DOC_ID)


def _load_to_change() -> dict:
    """The document a change is built on; raises when an empty answer was a failed read."""
    return _load() or db.load_settings_to_change(DOC_ID)


def _save(doc: dict) -> None:
    db.save_settings(doc, doc_id=DOC_ID)


def get_state() -> dict:
    """Current push config for the Settings card.

    available=False means Mongo is offline — a generated topic could not
    survive a restart, so the feature declines to pretend it works.
    """
    env_topic = os.environ.get("NTFY_TOPIC", "").strip()
    doc = _load()
    topic = env_topic or doc.get("topic", "")
    return {
        "available": bool(env_topic) or db.is_connected(),
        "enabled": bool(doc.get("enabled", False)),
        "topic": topic,
    }


def enable() -> dict:
    """Owner pressed Enable: create the private topic if needed, switch on.

    Seeds the push cursor to the newest existing journal entry so the first
    batch contains only events AFTER enabling — without this, the first push
    blasted up to 300 historical BUY/SELL lines at the owner's phone
    (recheck fix, 2026-07-27)."""
    try:
        doc = _load_to_change()
    except Exception:                                       # noqa: BLE001
        log.exception("push settings not read; nothing changed")
        return get_state()                                  # a new topic would silence the owner's phone
    if not doc.get("topic") and not os.environ.get("NTFY_TOPIC", "").strip():
        doc["topic"] = f"am07-{secrets.token_hex(12)}"
    doc["enabled"] = True
    if not doc.get("last_push_ts"):
        try:
            from . import state
            journal = state.portfolio().decision_journal
            if journal:
                doc["last_push_ts"] = max(str(e.get("ts", "")) for e in journal[-300:])
        except Exception:
            pass
    _save(doc)
    return get_state()


def disable() -> dict:
    doc = _load()
    doc["enabled"] = False
    _save(doc)
    return get_state()


def send(title: str, message: str, priority: str = "default") -> bool:
    """One push. Never raises — a dead notification service must not be able
    to break a scan pass. Returns False (and logs) on any failure."""
    st = get_state()
    if not (st["enabled"] and st["topic"]):
        return False
    try:
        r = httpx.post(
            f"{NTFY_URL}/{st['topic']}",
            content=message.encode(),
            headers={"Title": title, "Priority": priority},
            timeout=10,
        )
        ok = r.status_code < 300
        if not ok:
            log.warning("ntfy push failed: HTTP %s %s", r.status_code, r.text[:120])
        return ok
    except Exception as e:
        log.warning("ntfy push failed: %s", e)
        return False


#: How many of the newest journal lines a push looks through for new events.
PUSH_SCAN_LINES = 5000


def push_journal_events() -> int:
    """Batch new push-worthy journal entries into one notification.

    Called by the scheduler after every scan / refresh / square-off pass.
    A timestamp cursor (persisted) guarantees each entry pushes at most once,
    across restarts. Returns how many entries were included.
    """
    st = get_state()
    if not (st["enabled"] and st["topic"]):
        return 0

    from . import state
    try:
        doc = _load_to_change()
    except Exception:                                       # noqa: BLE001
        return 0                                            # without the cursor old lines would be sent again
    cursor = doc.get("last_push_ts", "")
    journal = state.portfolio().decision_journal

    # Row S5 review (8 Dec): one exit pass over a ~200-holding book writes
    # ~400 lines (a decision per holding), so a 300-line window lost a line
    # written early in the pass before any push ran. The cursor still decides
    # what is new; this only bounds how far back it looks.
    # Lines a save moved out of memory since the last push come first (one
    # exit pass over a large book writes more than the 2 MiB kept in RAM).
    seen, rows = set(), []
    for e in list(_TRIMMED) + list(journal[-PUSH_SCAN_LINES:]):
        if id(e) not in seen:
            seen.add(id(e))
            rows.append(e)
    fresh = [
        e for e in rows
        if e.get("action") in PUSH_ACTIONS and str(e.get("ts", "")) > cursor
    ]
    if not fresh:
        return 0

    lines = []
    for e in fresh[:12]:
        icon = PUSH_ACTIONS[e["action"]]
        label = e["action"]
        tic = e.get("ticker", "")
        # External review on PR#40: kill-switch and crash-brake force-closes are
        # journaled as SELL with the cause in exit_reason — an action-name
        # match alone pushed an unexplained SELL. Name the brake.
        if label == "SELL" and e.get("exit_reason") in (
                "KILL_SWITCH", "DRAWDOWN_LADDER", "SQUARE_OFF"):
            icon, label = "🛑", f"SELL ({e['exit_reason']})"
        elif label == "SELL" and e.get("exit_reason") == "OWNER_EXIT_5PCT":
            icon, label = "💰", "SELL (your one-time +5% order)"
        extra, cut = e.get("reason") or e.get("why") or "", 60
        if label == "STOP_RESET":
            # row S53: the reset's own short text (counts, then what moved);
            # the 60-character cut would stop before the first holding
            label, extra, cut = "Stop reset (one time):", e.get("phone") or extra, 400
        elif label == "MARKET_STATE_CHANGE":
            label, cut = "Market state:", 160
        lines.append(f"{icon} {label} {tic} {str(extra)[:cut]}".strip())
    if len(fresh) > 12:
        lines.append(f"…and {len(fresh) - 12} more (see journal)")

    urgent = any(e["action"] in ("SCAN_FAILED", "DATA_STALE") for e in fresh)
    sent = send(
        title=f"AM07: {len(fresh)} event{'s' if len(fresh) > 1 else ''}",
        message="\n".join(lines),
        priority="high" if urgent else "default",
    )
    if sent:
        doc["last_push_ts"] = max(str(e.get("ts", "")) for e in fresh)
        _save(doc)
        kept = [e for e in _TRIMMED if str(e.get("ts", "")) > doc["last_push_ts"]]
        _TRIMMED.clear()
        _TRIMMED.extend(kept)
    return len(fresh) if sent else 0


#: Row S5 review (8 Dec): push-worthy journal rows a save moved out of memory
#: before a push read them (bounded; cleared as they are pushed).
_TRIMMED: deque = deque(maxlen=2000)


def remember_trimmed(rows) -> None:
    for e in rows or []:
        if isinstance(e, dict) and e.get("action") in PUSH_ACTIONS:
            _TRIMMED.append(e)


def _register_trim_hook() -> None:
    from trading import paper
    if remember_trimmed not in paper.JOURNAL_TRIM_HOOKS:
        paper.JOURNAL_TRIM_HOOKS.append(remember_trimmed)


_register_trim_hook()
