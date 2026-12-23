"""Row D27 part 1: a daily bar for every listed stock the app does not trade.

The morning top-up asks Upstox for each stock it scans or holds. The other
listed stocks got new bars only from the weekly pull. NSE publishes one file an
evening with the day of every stock; this step adds that day to the stored
history of those stocks, in one read of the store and a handful of writes.

Two kinds of bars must never be mixed across a split. Upstox re-writes the past
on the new share count, NSE's file is as traded. So a bar is added only when
NSE's own previous close is the close already stored, no split, bonus or rights
issue falls between the two, and the move is not one only a split would make.
Anything else waits for the weekly Upstox pull, which also replaces the bars
added here: `upstox_end` on the stored record is the last bar Upstox gave.

Stocks the app scans, holds or measures the market with are left alone. Nothing
here buys, sells or changes a rule. Measured 23 Dec 2026 on 28 random stocks for
22 Dec: open, high, low, close and volume equal Upstox's bar on all 28.
"""
from __future__ import annotations

import logging
from datetime import date, datetime

log = logging.getLogger(__name__)
SESSIONS = 5                    # a missed evening is made up for a week
MAX_MOVE = 0.30                 # beyond this only a split (or a rarity) explains it
SAME_CLOSES = (200, 0.90)       # this many stocks, this share: a day without a file was no session
REPORT_KEY = "nse_bars_report"  # settings doc "data_refresh"


def _same_price(a: float, b: float) -> bool:
    return abs(a - b) <= max(0.011, 0.0002 * abs(b))


def _share_action_between(symbol: str, after: str, upto: str) -> bool:
    """A split, bonus, consolidation, rights issue or demerger with an ex-date
    after the last stored bar and on or before the new one."""
    from trading import corporate_actions as tca
    rows = tca.window_rows(symbol)
    if any(after < c["ex_date"] <= upto for c in tca.parse_rows(rows)):
        return True
    words = ("demerger", "spin off", "spin-off", "scheme of arrangement", "capital reduction")
    return any(after < (tca.iso_date(r.get("exDate")) or "") <= upto
               and any(w in str(r.get("subject") or "").lower() for w in words) for r in rows)


def _was_no_session(gap: str, first: str, held: dict, leave, rows: dict) -> bool:
    """A day whose file never comes may be a holiday the app's list lacks. The
    next file tells: if its previous closes are the closes already stored for
    nearly every stock, nothing traded in between."""
    before = [(end, last, rows[t[:-3]][5]) for t, (end, last, _) in held.items()
              if t not in leave and first <= end < gap and t[:-3] in rows]
    if not before:
        return False
    usual = max(e for e, _, _ in before)
    same = [_same_price(prev, last) for end, last, prev in before if end == usual]
    return len(same) >= SAME_CLOSES[0] and sum(same) >= SAME_CLOSES[1] * len(same)


def run(where: str, today: date | None = None, fetch=None) -> dict:
    """Add the missing days of the last week. Never raises; {} when it did not run."""
    try:
        return _run(where, today, fetch)
    except Exception:                                       # noqa: BLE001
        log.exception("[%s] NSE end-of-day bars", where)
        return {}


def _run(where, today, fetch) -> dict:
    from trading import data_refresh as dr
    from trading.breadth import study_panel
    from trading.corporate_actions import recent_sessions
    from trading.universes import load_full_universe
    from . import db, state
    from .clock import ist_now
    if not db.is_connected():
        return {}
    today = today or ist_now().date()
    fetch = fetch or dr.fetch_price_day
    first, *days = sorted(recent_sessions(today, SESSIONS + 1))
    p, cfg = state.portfolio(), state.cfg()
    leave = set(getattr(cfg, "custom_universe", ()) or ()) | set(p.positions) | set(study_panel())
    held = {}                                               # ticker -> [last day, last close, last Upstox day]
    for d in db.history_tails(1):
        c = (d.get("candles") or [None])[-1]
        if c and d.get("ticker"):
            held[d["ticker"]] = [str(c[0]), float(c[4]), d.get("upstox_end", str(c[0]))]
    if not held:
        return {}
    listed = {t for t in load_full_universe()} - leave
    rep = {"at": datetime.utcnow().isoformat(), "day": "", "added": 0, "new": 0, "refused": 0,
           "action": set(), "other": set(), "missing": [], "no_session": [], "read": ""}
    shown: set = set()
    for iso in days:
        # a day whose file is missing is never stepped over: a stock that closed
        # unchanged would pass the previous-close test with that day left out
        got = fetch(date.fromisoformat(iso))
        if not got:
            rep["missing"].append(iso)
            continue
        rows, add, new = got["rows"], [], []
        gap = max(rep["missing"], default="")
        if gap and _was_no_session(gap, first, held, leave, rows):
            rep["no_session"], rep["missing"], gap = rep["no_session"] + rep["missing"], [], ""
        want = [t for t, (end, *_) in held.items() if t not in leave and max(first, gap) <= end < iso]
        for t in want:
            sym = t[:-3] if t.endswith(".NS") else t
            row = rows.get(sym)
            if row is None:
                continue                                    # it did not trade that day
            o, h, l, c, v, prev = row
            end, last, up = held[t]
            if _share_action_between(sym, end, iso):
                rep["action"].add(sym)
                continue
            if not _same_price(prev, last) or abs(c / prev - 1) > MAX_MOVE:
                rep["other"].add(sym)
                continue
            add.append((t, end, up, [iso, o, h, l, c, v]))
        for t in listed - set(held):
            row = rows.get(t[:-3])
            if row:
                new.append((t, [iso, *row[:5]]))
        done, made = db.append_daily_bars(add, new)
        rep["added"] += done
        rep["new"] += made
        rep["refused"] += len(add) - done
        for t, _, up, bar in add:
            held[t] = [iso, bar[4], up]
        for t, bar in new:
            held[t] = [iso, bar[4], ""]
        rep["read"], shown = iso, set(rows)
    # the day most of these stocks really reach, whatever was read tonight
    ends = sorted(held[t][0] for t in listed if t in held)
    rep["day"] = ends[len(ends) // 2] if ends else ""
    # listed stocks that traded on the last day read and still lack it
    rep["behind"] = sum(1 for t in listed if t in held and held[t][0] < rep["read"] and t[:-3] in shown)
    rep["last_ok"] = rep["at"] if rep["read"] else ""
    old = (db.load_settings(doc_id="data_refresh") or {}).get(REPORT_KEY) or {}
    if rep["read"] < str(old.get("read") or ""):            # less was read than before: the earlier count still stands
        rep.update({k: old.get(k) or rep[k] for k in ("last_ok", "behind", "read")})
    rep["action"], rep["other"] = sorted(rep["action"]), sorted(rep["other"])
    db.save_settings({REPORT_KEY: {**rep, "action": rep["action"][:60], "other": rep["other"][:60]}},
                     doc_id="data_refresh")
    if rep["added"] or rep["new"] or rep["refused"]:
        p.decision_journal.append({"ts": rep["at"], "action": "DATA_REFRESH_NSE_BARS", "where": where, "why": _line(rep)})
        try:
            p.save()
        except Exception:                                   # noqa: BLE001
            pass
    log.info("[%s] NSE end-of-day bars: %s", where, {k: v for k, v in rep.items() if k not in ("action", "other")})
    return rep


def _line(rep: dict) -> str:
    names = lambda xs: ", ".join(xs[:10]) + (f" and {len(xs) - 10} more" if len(xs) > 10 else "")     # noqa: E731
    return (f"NSE's end-of-day file: {rep['added']} daily bar(s) added for listed stocks outside the scan list, up to "
            f"{rep['read']}"
            + (f"; first bar for {rep['new']} new listing(s)" if rep["new"] else "")
            + (f"; {rep['refused']} not confirmed by the database" if rep["refused"] else "")
            + (f"; left for the weekly Upstox pull because of a split, bonus or rights issue: {names(rep['action'])}"
               if rep["action"] else "")
            + (f"; left because NSE's previous close is not the stored one or the move is too large: {names(rep['other'])}"
               if rep["other"] else "")
            + (f"; no file for {', '.join(rep['missing'])}" if rep["missing"] else "")
            + (f"; {', '.join(rep['no_session'])} was no session (every previous close is the stored one)" if rep["no_session"] else "")
            + ". Screens only: no buy or sell rule reads these bars.")
