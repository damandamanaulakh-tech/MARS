"""Row S53 (owner 22 Dec 2026: "Add a reset row"): the apply step of the
one-time stop reset. The rule is trading/stop_reset.py (pure); the job that
reads the journal, takes the locks and saves the book is
web.scheduler.stop_reset_job. This module changes holdings IN MEMORY and
stamps the order on the book (portfolio.owner_orders), so the changes and the
"done" mark are saved together or not at all - a restart before the save puts
both back as they were and the job runs again."""
from __future__ import annotations

import copy
import logging

from trading import decision_evidence as de
from trading import stop_reset as sr

log = logging.getLogger(__name__)
REASON = "STOP_RESET"
ACTION = "STOP_RESET"
SHOWN = 15                    # names printed in the journal line's words; ALL are in Reports > Stop reset

WORDS = {
    "stop_moved_no_danger_line_on_record": "its stop was moved but no danger line is on record",
    "split_or_bonus_on_record": "a split or bonus was applied to it",
    "dividend_on_record": "a dividend was credited to it",
    "pyramid_add_on_record": "shares were added to it later",
    "no_entry_price_or_stop": "it has no buy price or stop on record",
    "buy_price_changed_since_entry": "its buy price was corrected after the buy",
    "entry_width_not_on_record": "its entry stop width is not on record",
    "tighten_line_unreadable": "a danger line cannot be read",
    "tighten_line_inconsistent": "a danger line does not add up",
    "entry_width_disagrees_with_first_tighten": "the entry width on record does not match its first tighten",
    "tighten_lines_out_of_order": "its danger lines are not in rising order",
    "a_tighten_line_is_missing": "a danger line is missing from its record",
    "stop_moved_by_something_else": "something other than the danger layer moved its stop",
    "record_does_not_reproduce_the_stop": "its danger lines do not add up to today's stop",
    "alert_line_unreadable": "a danger alert line cannot be read",
    "record_and_rule_disagree": "the replay came out above today's stop",
    "stop_changed_meanwhile": "its stop changed while the reset ran",
    "could_not_be_judged": "it could not be judged",
    "could_not_be_applied": "the change could not be applied",
}


def _undo(portfolio, pos, snap, ticker) -> None:
    pos.stop_price, pos.trade_evidence, pos.entry_stop_width, pos.entry_stop_width_source = snap
    # by identity of content, never by position: a save trims the journal from the front
    portfolio.decision_journal[:] = [
        e for e in portfolio.decision_journal
        if not (isinstance(e, dict) and e.get("action") == "TRADE_AMENDMENT" and e.get("ticker") == ticker
                and isinstance(e.get("evidence"), dict) and e["evidence"].get("reason") == REASON)]


def _names(rows, fmt, more=" (every name is in Reports > Stop reset)") -> str:
    shown = ", ".join(fmt(r) for r in rows[:SHOWN])
    return shown + (f" and {len(rows) - SHOWN} more{more}" if len(rows) > SHOWN else "")


def apply(portfolio, lines, now, width_of=None) -> dict:
    """Judge every holding, lower the stops the rule resets, journal ONE line
    and stamp the order. Caller holds the audit, mode and share-action locks.
    Returns {"reset": [...], "listed": [...], "unaffected": n, "skipped": n}."""
    if width_of is None:
        from trading.engine import TradingEngine
        width_of = TradingEngine._entry_stop_width
    reset, listed, unaffected, skipped = [], [], 0, 0
    for ticker, pos in list(portfolio.positions.items()):
        try:
            width, source = width_of(pos)
            res = sr.plan(pos, lines, width, source)
        except Exception as exc:                          # noqa: BLE001
            log.warning("row S53: %s could not be judged: %s", ticker, exc)
            listed.append({"ticker": ticker, "reason": "could_not_be_judged"})
            continue
        status = res.get("status")
        if status == "skip":
            skipped += 1
        elif status == "unaffected":
            unaffected += 1
        elif status == "listed":
            listed.append({"ticker": ticker, "reason": res.get("reason", "")})
        elif not sr.may_write(res, getattr(pos, "stop_price", None)):
            listed.append({"ticker": ticker, "reason": "stop_changed_meanwhile"})
        else:
            snap = (pos.stop_price, copy.deepcopy(getattr(pos, "trade_evidence", None)),
                    getattr(pos, "entry_stop_width", 0.0), getattr(pos, "entry_stop_width_source", ""))
            try:
                before = de.protection(pos)
                pos.stop_price = float(res["new_stop"])
                if not float(getattr(pos, "entry_stop_width", 0) or 0) > 0:
                    pos.entry_stop_width = float(width)
                    pos.entry_stop_width_source = str(source)
                de.amendment(pos, before, REASON, now, portfolio=portfolio,
                             details={"order": sr.ORDER_ID, "entry_width_pct": res["entry_width_pct"],
                                      "width_source": res["width_source"], "tightens": res["tightens"]})
                reset.append({"ticker": ticker, "old_stop": res["old_stop"], "new_stop": res["new_stop"],
                              "entry_width_pct": res["entry_width_pct"]})
            except Exception as exc:                      # noqa: BLE001
                log.warning("row S53: %s could not be applied: %s", ticker, exc)
                _undo(portfolio, pos, snap, ticker)
                listed.append({"ticker": ticker, "reason": "could_not_be_applied"})
    why = (f"One-time stop reset (your order of 22 Dec). {len(reset)} holding(s) had a stop the old danger "
           "rule had set narrower than the stop width accepted at the buy"
           + (": each was moved DOWN to the entry-width leash - "
              + _names(reset, lambda r: f"{r['ticker']} {r['old_stop']:.2f} -> {r['new_stop']:.2f}") + "."
              if reset else ".")
           + (f" {len(listed)} holding(s) could not be proven from the record and were left as they are - "
              + _names(listed, lambda r: f"{r['ticker']} ({WORDS.get(r['reason'], r['reason'])})") + "."
              if listed else "")
           + f" {unaffected} tightened holding(s) needed no change. No stop was raised and nothing was sold.")
    # the phone shows a short line: counts first, then as many names as fit
    phone = (f"{len(reset)} stop(s) moved down, {len(listed)} left alone, {unaffected} unchanged."
             + " Nothing sold."
             + (" Moved: " + _names(reset[:6], lambda r: f"{r['ticker']} {r['old_stop']:.2f}->{r['new_stop']:.2f}", "")
                + (" and more" if len(reset) > 6 else "") + "." if reset else "")
             + " Full list: Reports > Stop reset.")
    # Review 4: the words above print 15 names; the journal download has no
    # column for the "reset" / "listed" fields, so the rest could be read
    # nowhere. EVERY name goes into "detail", a column of the download - and,
    # review 5, into Reports > Stop reset (write_csv below), because a journal
    # line leaves the download once 20,000 newer lines are archived.
    detail = ("Moved down: "
              + ("; ".join(f"{r['ticker']} {r['old_stop']:.2f} -> {r['new_stop']:.2f}" for r in reset) or "none")
              + ". Left as they are: "
              + ("; ".join(f"{r['ticker']} ({WORDS.get(r['reason'], r['reason'])})" for r in listed) or "none")
              + ".")
    stamp = now.isoformat()
    portfolio.decision_journal.append({
        "ts": stamp, "action": ACTION, "order": sr.ORDER_ID, "reset": reset, "listed": listed,
        "unaffected": unaffected, "why": why, "phone": phone, "detail": detail})
    orders = dict(getattr(portfolio, "owner_orders", None) or {})
    orders[sr.ORDER_ID] = {"state": "done", "at": stamp,
                           "reset": [[r["ticker"], r["old_stop"], r["new_stop"]] for r in reset],
                           "listed": [[r["ticker"], r["reason"]] for r in listed],
                           "unaffected": unaffected}
    portfolio.owner_orders = orders
    return {"reset": reset, "listed": listed, "unaffected": unaffected, "skipped": skipped}


def write_csv(portfolio):
    """Reports > Stop reset: every holding the one-time reset moved or left
    alone, from the stamp saved with the book (review 5: the journal line
    drops out of the journal download within a day or two; the stamp does
    not). Returns the file's path, or None while the reset has not run."""
    import csv
    import os

    from trading.reports import _ensure_dir
    rec = (getattr(portfolio, "owner_orders", None) or {}).get(sr.ORDER_ID)
    if not isinstance(rec, dict):
        return None
    path = os.path.join(_ensure_dir(portfolio), "stop_reset.csv")
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ticker", "result", "old_stop", "new_stop", "reason", "done_at_utc"])
        for row in rec.get("reset") or []:
            w.writerow([row[0], "stop moved down", f"{float(row[1]):.2f}", f"{float(row[2]):.2f}",
                        "the old danger rule had set it narrower than the stop width accepted at the buy",
                        rec.get("at", "")])
        for row in rec.get("listed") or []:
            w.writerow([row[0], "left as it is", "", "", WORDS.get(row[1], row[1]), rec.get("at", "")])
    return path
