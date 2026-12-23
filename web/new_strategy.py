"""Rows A20 / A21: 'New strategy' under Closed Trades (owner, 2-3 Dec 2026).

After every pass that could buy, the scan's own row of each stock (score, its parts,
volume, candles: up to 51 readings) is stored. The owner changes a floor or a limit and
presses Run: every closed trade is read again, in rupees after charges - which it would
have left out, and what the stocks it would have added made on the stored daily bars.
Each evening the same test is run on every limit the closed trades suggest. A change
that passes can be put to use with one click, and undone. Nothing changes by itself.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
import zlib
from dataclasses import fields
from datetime import date, datetime, timedelta

from trading import entry_rules as er
from trading.category_budget import LABELS as SEGMENT_NAMES

from . import clock, db, state

log = logging.getLogger(__name__)
DOC = "new_strategy"
MAX_ADDED = 400                         # stocks one Run follows on the stored bars


# ---------------------------------------------------------------- the record --
def capture(engine) -> bool:
    """Keep the readings of the pass that has just ended (engine.pass_readings: a pass that
    could buy; a 5-minute pass keeps the stocks it bought). Never raises: a fault costs the
    record of one pass, never the scan."""
    try:
        m, engine.pass_readings = getattr(engine, "pass_readings", None), None
        if not m or not m["rows"]:
            return False
        at = m["ts"] + timedelta(hours=5, minutes=30)                                    # the scan's clock is UTC
        params = sorted({k for r in m["rows"].values() for k in r})
        body = {"params": params, "rows": {t: [r.get(k) for k in params] for t, r in m["rows"].items()}, "out": m["out"]}
        return db.save_scan_readings({"_id": f"{at:%Y-%m-%d}|{m['segment']}|{at:%H%M}{'s' if m['side'] else ''}", "day": f"{at:%Y-%m-%d}", "segment": m["segment"],
                                      "at": f"{at:%H:%M}", "side": m["side"], "floor": m["floor"], "n": len(m["rows"]),
                                      "z": zlib.compress(json.dumps(body, separators=(",", ":")).encode(), 6)})
    except Exception:                                       # noqa: BLE001
        log.exception("readings of the pass not kept")
        return False


def _open(doc) -> dict:
    """{ticker: readings} and {ticker: outcome} of one stored pass."""
    b = json.loads(zlib.decompress(bytes(doc["z"])))
    return {t: {k: v for k, v in zip(b["params"], vals) if v is not None} for t, vals in b["rows"].items()}, b["out"]


# ---------------------------------------------------------------- closed trades --
_BUYS: dict = {}                        # {trade id: readings of the buy} read from the database; a buy's record never changes


def closed_trades(portfolio) -> tuple:
    """({segment: [trade]}, left out). One row per buy, its partial sales together, from
    the record of the buy. Left out: your own buys and sales, book-wide sales, Ocean, a
    buy still partly held, and a trade with no buy record. The book keeps the newest
    records only; the older ones are read from the database, once each."""
    from trading.measured_kelly import classify, trade_category
    groups, why = {}, {"yours or book-wide": 0, "from Ocean": 0, "with no segment on record": 0, "with no buy record": 0, "still partly held": 0}
    held = {(getattr(x, "trade_evidence", None) or {}).get("trade_id") for x in portfolio.positions.values()}
    for t in list(portfolio.trades):
        ev = getattr(t, "trade_evidence", None) or {}
        groups.setdefault(ev.get("trade_id") or uuid.uuid4().hex, []).append(t)
    out = {s: [] for s in er.SEGMENTS}
    away = [k for k, parts in groups.items() if k not in _BUYS and all((t.trade_evidence or {}).get("archived") for t in parts)]
    _BUYS.update((k, er.readings_of_buy(v)) for k, v in db.buy_records(away).items())
    for key, parts in groups.items():
        segment = trade_category(parts[0])
        tags = set(getattr(parts[0], "tags", None) or [])
        if segment not in out:
            why["from Ocean" if segment == "ocean" else "with no segment on record"] += 1
            continue
        if tags & {"owner_pick", "buy_desk"} or any(classify(t.reason) == "excluded" and t.reason != "SQUARE_OFF" for t in parts):
            why["yours or book-wide"] += 1
            continue
        if key in held:
            why["still partly held"] += 1
            continue
        entry = next((e for e in ((t.trade_evidence or {}).get("entry") for t in parts) if e), None)
        read = er.readings_of_buy(entry) if entry else _BUYS.get(key, {})
        if "score" not in read:
            why["with no buy record"] += 1
            continue
        out[segment].append({"ticker": parts[0].ticker, "day": _ist(parts[0].entry_date), "at": _hm(parts[0].entry_date), "out": max(_ist(t.exit_date) for t in parts),
                             "net": round(sum(float(t.net_pnl) for t in parts), 2), "read": read})
    return out, why


def _ist(d) -> str:
    return (d + timedelta(hours=5, minutes=30)).date().isoformat()          # stored in UTC


def _hm(d) -> str:
    return f"{d + timedelta(hours=5, minutes=30):%H:%M}"


def add_readings(trades: list, segment: str) -> int:
    """Give each trade the full row of the pass that bought it, where that was stored: the
    last pass of that day that began before the buy and opened this stock. The buy's own
    record wins."""
    if not trades:
        return 0
    days, n = {}, 0
    for t in trades:
        days.setdefault(t["day"], []).append(t)
    for doc in db.load_scan_readings(segment, min(days)):
        near = [t for t in days.get(doc["day"], ()) if doc["at"] <= t["at"]]
        read, out = _open(doc) if near else ({}, {})
        for t in near:
            if out.get(t["ticker"]) == "opened":
                t["row"] = read[t["ticker"]]
    for t in trades:
        if "row" in t:
            t["read"], n = {**t.pop("row"), **t["read"]}, n + 1
    return n


def let_in_today(trades: list, cfg) -> list:
    """The closed trades that today's floor and the limits in use would still buy. A
    change is judged on these: a loser refused already is not saved a second time."""
    floor, rules = er.floor_of(cfg), er.rules_of(cfg, cfg.mode)
    return [t for t in trades if t["read"]["score"] >= floor and not er.refused_by(rules, cfg.mode, t["read"])]


# ------------------------------------------------- stocks a change would have added --
def follow(frame, day: str, cfg, ticker: str) -> dict | None:
    """One stock bought at that day's opening price for the smallest trade size, followed
    on daily bars under the segment's own stop, target, trail and holding limit, with
    slippage and charges. The stop is assumed first when a day touches both. Not for
    Intraday: its readings come from bars after that opening."""
    import math

    from trading import fees
    from trading.costs import slippage_price
    from trading.targets import stop_price_for, target_price_for
    days = [d.date().isoformat() for d in frame.index]
    if day not in days:
        return None
    i = days.index(day)
    first = float(frame["Open"].iloc[i])
    if not math.isfinite(first) or first <= 0 or i < 20:
        return None
    buy = slippage_price(first, "BUY", cfg)
    qty = int(math.ceil(float(getattr(cfg, "position_slab_value", 150000)) / buy))
    before = frame.iloc[:i]
    stop, _ = stop_price_for(cfg.mode, buy, before, cfg.stop_loss_pct, enabled=bool(getattr(cfg, "atr_stop_enabled", True)))
    target, _ = target_price_for(cfg.mode, buy, before, cfg.take_profit_pct)
    peak, last, price = buy, None, None
    for j in range(i, len(days)):
        o, h, low, c = (float(frame[k].iloc[j]) for k in ("Open", "High", "Low", "Close"))
        if not all(map(math.isfinite, (o, h, low, c))):
            continue
        trail = peak * (1 + cfg.trailing_stop_pct) if peak > buy else 0.0
        floor = max(stop, trail)
        if low <= floor:
            price, last = min(o, floor), j
        elif h >= target:
            price, last = max(o, target), j
        elif (date.fromisoformat(days[j]) - date.fromisoformat(day)).days >= cfg.max_hold_days:
            price, last = c, j
        if price is not None:
            break
        peak = max(peak, h)
    if price is None:
        return {"ticker": ticker, "day": day, "open": True}
    sell, kind = slippage_price(price, "SELL", cfg), fees.product(cfg.mode)
    try:
        costs = (fees.charge(qty, buy, "BUY", kind, date.fromisoformat(day), ticker)["total"]
                 + fees.charge(qty, sell, "SELL", kind, date.fromisoformat(days[last]), ticker, dp=kind == "delivery")["total"])
    except ValueError:
        return None
    return {"ticker": ticker, "day": day, "out": days[last], "net": round(qty * (sell - buy) - costs, 2)}


def added(segment: str, floor: float, live_floor: float, rules: list, cfg, since: str, real: dict) -> dict:
    """Stocks refused by the score alone that the lower floor lets in: not held, and past
    every check on the stock itself that comes after the score. One stock is held once.
    `real` = {ticker: [trade]} the app did make: one bought while the added one would have
    been held could not have happened, so its result is taken off."""
    from trading import multi_formula as mf
    from trading.history_store import records_to_df
    from trading.risk_v2 import passes_liquidity
    from trading.timing import gate2_blocks
    wanted, seen, spike = {}, set(), float(cfg.volume_gate2_ratio) if gate2_blocks(cfg) else None
    three = bool(getattr(cfg, "multi_formula_gate", False))         # your three-formula filter, when it is on
    for doc in db.load_scan_readings(segment, since):
        if doc.get("side") or doc["day"] in seen:
            continue                                        # the first full pass of the day
        seen.add(doc["day"])
        read, out = _open(doc)
        for t, r in read.items():
            if (floor <= r.get("score", -1) < live_floor and r.get("timing") == 1 and r.get("abs_mom", 1) == 1 and not out.get(t)
                    and not (three and (r["score"] < mf.ASHSTOCKS_FLOOR or r.get("ash08", mf.ASH08_FLOOR) < mf.ASH08_FLOOR))
                    and (spike is None or r.get("volume_spike", 0) >= spike) and not er.refused_by(rules, segment, r)):
                wanted.setdefault(t, []).append(doc["day"])
    names = sorted(wanted, key=lambda t: wanted[t][0])
    docs = db.history_docs(names[:MAX_ADDED], rows=420, strict=True) if names else {}
    rows, still, nobars, thin, instead = [], 0, 0, 0, 0
    for t in names[:MAX_ADDED]:
        frame, free = records_to_df(docs.get(t)), ""
        if frame is None or frame.empty:
            nobars += 1
            continue
        for day in wanted[t]:
            if day <= free:
                continue
            before = frame[frame.index < day]
            if len(before) and not passes_liquidity(before["Close"], before["Volume"])[0]:
                thin += 1                                   # under the scan's turnover rule that day
                continue
            one = follow(frame, day, cfg, t)
            if one is None:
                nobars += 1
            elif one.get("open"):
                still += 1
                break
            else:
                free = one["out"]
                gone = [x for x in real.get(t, ()) if day <= x["day"] <= free]
                instead += len(gone)
                rows.append({**one, "net": round(one["net"] - sum(x["net"] for x in gone), 2)})
    return {"rows": rows, "still_open": still, "no_bars": nobars, "thin": thin, "instead": instead, "passes": len(seen), "cut": max(0, len(names) - MAX_ADDED)}


# ---------------------------------------------------------------------- the Run --
def parse(q) -> tuple:
    """(spec, error) of the form: a segment, a score range and up to three more limits."""
    segment = str(q.get("ns_segment") or "")
    if segment not in er.SEGMENTS:
        return None, "Choose a segment."
    rules = []
    for i in range(4):
        param = "score" if i == 0 else str(q.get(f"ns_param{i}") or "")
        lo, hi = (str(q.get(f"ns_{side}{i}") or "").strip() for side in ("min", "max"))
        if not param or not (lo or hi):
            continue
        if (lo and er.number(lo) is None) or (hi and er.number(hi) is None):
            return None, f"{er.label(param)}: a limit must be a number."
        rule = er.clean_rule({"segment": segment, "param": param, "min": lo or None, "max": hi or None})
        if rule is None:
            return None, f"{er.label(param)}: these limits cannot be used."
        rules.append(rule)
    if not rules:
        return None, "Change the floor or at least one limit, then press Run."
    return {"segment": segment, "rules": rules}, ""


def choices() -> list:
    """[(param, label)] of every reading a limit can be set on."""
    from trading.candles import BEARISH_PATTERNS, BULLISH_PATTERNS, NEUTRAL_PATTERNS
    names = ["breakout", "urr", *BULLISH_PATTERNS, *BEARISH_PATTERNS, *NEUTRAL_PATTERNS]
    keys = [k for k in er.FIXED if k != "score"] + [f"part:{k}" for k in er.PARTS] + [f"candle:{k}" for k in dict.fromkeys(names)]
    return [(k, er.label(k)) for k in keys]


def _good(segments) -> dict:
    """The segments of a stored evening, each with its whole finds. What is damaged is left
    out, so it stops neither the page nor the next evening, which writes a good one."""
    def find(f):
        return (isinstance(f, dict) and bool(er.clean_rule(f.get("rule"))) and isinstance(f.get("since"), str)
                and (f.get("state") in ("waiting", "dropped") or f.get("state") == "passed" and {"wins", "losses", "days", "left_out", "passed_on"} <= set(f)))
    return {k: {**v, "finds": [{**f, "rule": er.clean_rule(f["rule"])} for f in v["finds"] if find(f)] if isinstance(v.get("finds"), list) else []}
            for k, v in (segments.items() if isinstance(segments, dict) else ()) if k in SEGMENT_NAMES and isinstance(v, dict)}


def _drawn(v: dict) -> bool:
    """Has the page all it draws of this segment?"""
    return "tried" in v and all(isinstance(v.get(h), dict) and {"wins", "losses", "days"} <= set(v[h]) for h in ("older", "newer"))


def page(q) -> dict:
    """What the section under Closed Trades shows the owner; no other login gets it. A
    fault shows as a message, never as a page that does not open."""
    out = {"segments": [(s, SEGMENT_NAMES[s]) for s in er.SEGMENTS], "labels": SEGMENT_NAMES, "choices": choices(), "asked": dict(q), "need": er.NEED, "left": er.LEFT, "in_use": in_use(),
           "result": None, "error": "", "evening": {}, "floors": {}, "unsaved": UNSAVED["on"], "unread": not state.SETTINGS_READ["ok"]}
    try:
        found = latest()
        out["evening"] = {**found, "segments": {k: {**v, "off": not _buys(segment_cfg(k)), "finds": _finds(v.get("finds"), segment_cfg(k))} for k, v in _good(found.get("segments")).items() if _drawn(v)}}
        out["floors"] = {s: er.floor_of(segment_cfg(s)) for s in er.SEGMENTS}
        if q.get("ns_run") == "1":
            spec, out["error"] = parse(q)
            if spec and not state.settings_ready():
                spec, out["error"] = None, "Your stored settings are not read yet, so this would be tested on the app's own floors. The app asks for them every minute; press Run again then."
            out["result"] = run(spec) if spec else None
    except Exception as e:                                  # noqa: BLE001
        log.exception("New strategy page")
        out["error"] = f"This could not be worked out just now ({type(e).__name__})."
    return out


def segment_cfg(segment: str):
    import copy
    cfg = copy.copy(state.cfg())
    cfg.mode = segment
    cfg.apply_mode_preset()
    return cfg


def run(spec: dict) -> dict:
    """The effect of the change on every closed trade of the segment, and its verdict."""
    segment = spec["segment"]
    cfg = segment_cfg(segment)
    rules = er.what_changes(spec["rules"], cfg)
    live = er.floor_of(cfg)
    book, why = closed_trades(state.portfolio())
    every = book[segment]
    add_readings(every, segment)
    trades = let_in_today(every, cfg)
    known = [t for t in trades if all(er.meets(r, t["read"]) is not None for r in rules)]
    hit = [any(er.meets(r, t["read"]) is False for r in rules) for t in known]
    skip = er.judge_skip(known, hit)
    floor = next((r["min"] for r in rules if r["param"] == "score" and r["min"] is not None), None)
    out = {"segment": segment, "rules": rules, "words": [er.words(r) for r in rules or spec["rules"]], "live_floor": live, "trades": len(trades), "already": len(every) - len(trades), "without": len(trades) - len(known),
           "left_out_why": {k: v for k, v in why.items() if v}, "skip": skip, "skipped": sorted((t for t, h in zip(known, hit) if h), key=lambda t: t["net"]), "added": None, "cannot": "",
           "floor": floor, "own_floor": float(cfg.min_score_to_enter), "sells_under": float(cfg.score_decay_exit), "waits": []}
    checks, ends = [skip] if any(hit) else [], er.new_ends(rules, cfg)
    if floor is not None and floor < live and (segment == "intraday" or floor < cfg.score_decay_exit):
        out.update(changes=True, passed=False, enough=False, cannot="sells" if floor < cfg.score_decay_exit else "intraday")
        return out
    if floor is not None and floor < live:
        since = (clock.ist_now().date() - timedelta(days=400)).isoformat()
        # the real buys that would still be made: not those today's limits refuse, nor
        # those this change leaves out already (they are counted as saved above)
        real, dropped = {}, {id(t) for t, h in zip(known, hit) if h}
        for other, made in book.items():
            theirs = segment_cfg(other)
            if not _buys(theirs):
                continue
            if other != segment and er.rules_of(theirs, other):
                add_readings(made, other)
            for t in let_in_today(made, theirs):
                if id(t) not in dropped:
                    real.setdefault(t["ticker"], []).append(t)
        more = added(segment, floor, live, er.rules_of(cfg, segment) + rules, cfg, since, real)
        out["added"] = {**more, "test": er.judge_added(more["rows"])}
        checks.append(out["added"]["test"])
        if not any(hit) and ends:
            checks.append(skip)             # another limit holds for the ordinary buys too, and no closed trade has judged it
    out["changes"] = bool(checks)
    out["passed"] = bool(checks) and all(c["passed"] for c in checks)
    out["enough"] = bool(checks) and all(c["enough"] for c in checks)
    # what does not pass here only for want of trades it would leave out: a limit that was
    # in use kept them away itself
    short = [h for h in skip["halves"] if not h["better"]]
    known_bad = any(h["tells"] for h in short) or bool(out["added"] and not out["added"]["test"]["passed"])
    out["blind"] = short[0] if short and not known_bad else None
    if out["passed"]:
        # The trades the evening search drew a limit from never prove it, nor another one on
        # that end of the reading: each new end needs the trades bought since every find
        # there, unless it is the very limit of a find that passed on them already.
        finds, held = _finds(_good(latest(strict=True).get("segments")).get(segment, {}).get("finds"), cfg), []
        for e in ends:
            there = [f for f in finds if er.same_side(f["rule"], e)]
            if any(f["state"] == "passed" and er.same(f["rule"], e) for f in there):
                continue
            open_ = [(f, now) for f in there if (now := er.judge_since(trades, e, f["since"]))["state"] != "passed"]
            if open_:
                f, now = max(open_, key=lambda x: x[0]["since"])       # the newest suggestion asks for the most
                held.append({"words": f["words"], "end": er.words(e), "since": f["since"], "now": now})
        out["waits"], out["passed"] = held, not held
    return out


def _finds(finds, cfg) -> list:
    """The stored finds of cfg's segment; `used` = what is in force now covers it."""
    rules = er.in_force(cfg)
    return [{**f, "words": er.words(f["rule"]), "used": any(er.covers(r, f["rule"]) for r in rules)} for f in finds or []]


def _buys(cfg) -> bool:
    """Does this segment buy at all? With Intraday buying switched off no later trade can
    prove a find, so none is made there, and one from before stands still."""
    return cfg.mode != "intraday" or bool(getattr(cfg, "intraday_entries_enabled", True))


def nightly(now=None) -> dict:
    """18:52: the search over each segment's closed trades, and the finds of earlier
    evenings on the trades bought since (entry_rules.evening)."""
    now = now or clock.ist_now()
    if db.mongo_expected() and not db.is_connected():
        raise RuntimeError("no database: the finds that wait cannot be read, so nothing is searched")
    if not state.settings_ready():
        raise RuntimeError("the owner's settings are not read yet: the trades would be judged on the app's own floors")
    restore()
    p = state.portfolio()
    trades, why = closed_trades(p)
    before, found = _good(latest(strict=True).get("segments")), {"day": now.date().isoformat(), "at": f"{now:%H:%M}", "segments": {}, "left_out": why}
    news = []
    for segment, rows in trades.items():
        add_readings(rows, segment)
        cfg = segment_cfg(segment)
        rows = let_in_today(rows, cfg)
        old = _finds((before.get(segment) or {}).get("finds"), cfg)
        was = {(f["since"], er.words(f["rule"])): f["state"] for f in old}
        got, finds = er.evening(rows, segment, old, found["day"]) if _buys(cfg) else (er.search(rows, segment), old)
        finds = [{**f, "words": er.words(f["rule"]), "used": bool(f.get("used"))} for f in finds]
        news += [(segment, f) for f in finds if was.get((f["since"], f["words"])) != f["state"]]
        older, newer, _ = er.halves(rows)
        found["segments"][segment] = {"tried": got["tried"], "tested": got["tested"], "finds": finds,
                                      "older": er.counts(older), "newer": er.counts(newer), "all": er.counts(rows)}
    saved = db.save_settings(found, doc_id=DOC)
    LAST.clear()
    if not saved and db.mongo_expected():
        log.warning("New strategy: the evening's record was not saved; the stored one stands")
        return found
    LAST.update(found)
    say = {"waiting": ("NEW_STRATEGY_SUGGESTED", "found by the evening search; it waits for trades bought from tomorrow on"),
           "passed": ("NEW_STRATEGY_FOUND", "also passes on the trades bought since it was found: see New strategy under Closed Trades")}
    for segment, f in news:
        if f["state"] == "dropped":
            say["dropped"] = ("NEW_STRATEGY_DROPPED", {"later": "does not hold on the trades bought since it was found",
                                                       "run": "today's closed trades have turned against it"}[f["why"]])
        p.decision_journal.append({"ts": datetime.utcnow().isoformat(), "action": say[f["state"]][0], "segment": segment, "find": f, "why": f"{SEGMENT_NAMES[segment]}: {f['words']} - {say[f['state']][1]}. Nothing changed."})
    if news:
        p.save()
    return found


LAST: dict = {}


def latest(strict: bool = False) -> dict:
    """The last evening's record. `strict` = a failed read raises: the evening run would
    take 'nothing' for the truth and write over the finds that wait."""
    if not LAST:
        read = db.load_settings_strict if strict and (db.is_connected() or db.mongo_expected()) else db.load_settings
        LAST.update({k: v for k, v in (read(doc_id=DOC) or {}).items() if k != "_id"})
    return LAST


# ------------------------------------------------------- 'Yes, use this' and Undo --
LATE_S = 240                            # so long after a save was given up its write may still land, over a newer one
UNSAVED = {"on": False, "watch": 0.0, "n": 0}           # on: the database did not confirm the limits in use. watch: until when to look again. n: the changes counted


def in_use() -> list:
    """The limits in use; `replaced` = the floor of this one, when a later one is used
    instead (its upper score still holds and is what the words then say); `takes` = what
    Undo here would end too: the other limits of the same click, and a lower floor."""
    rules = [r for r in map(er.clean_rule, _dicts(state.cfg())) if r]
    floor = {r["segment"]: r for r in rules if r["param"] == "score" and r["min"] is not None}
    out = []
    for r in rules:
        old = r["param"] == "score" and r["min"] is not None and floor[r["segment"]] is not r
        out.append({**r, "replaced": r["min"] if old else None, "words": er.words({**r, "min": None} if old and r["max"] is not None else r),
                    "takes": [er.words(o) for o in rules if o is not r and r.get("id") and o.get("id") == r["id"]] + [er.words(f) for f in _without(rules, r.get("id"), r["segment"])[1]]})
    return out


def _dicts(of) -> list:
    """The limits held by the settings in memory, or by the stored document; anything else
    in the list is no limit and must not stop a page or an Undo."""
    rules = of.get("entry_rules") if isinstance(of, dict) else getattr(of, "entry_rules", None)
    return [r for r in rules if isinstance(r, dict)] if isinstance(rules, (list, tuple)) else []


def _without(rules: list, key, segment: str) -> tuple:
    return er.without(rules, key, float(segment_cfg(segment).min_score_to_enter))


def _stored_rules(cfg) -> list:
    """The limits a change starts from: the database's own list, unless ours is ahead of
    it. A start-up that could not read the settings has none in memory, and writing that
    back would erase the stored ones. Raises when the database cannot be read."""
    if not UNSAVED["on"] and not UNSAVED["watch"] and db.is_connected():
        stored = db.load_settings_strict()
        if isinstance(stored.get("entry_rules"), list):
            return _dicts(stored)
    return _dicts(cfg)


def restore() -> None:
    """Every evening: the stored limits into use, or ours stored once more when the database
    did not take them. It waits for the lock a click on 'Yes, use this' or Undo holds: read
    beside one, it would bring back the list from before the click. A start-up that could
    not read them is state.settings_ready's. Never raises."""
    from trading.modes import ModeBusy, holding_mode_lock
    try:
        with holding_mode_lock(timeout=20):
            store_again()
            cfg = state.cfg()
            cfg.entry_rules = _stored_rules(cfg)
    except ModeBusy:
        log.warning("New strategy limits not read again: a pass is running")
    except Exception:                                       # noqa: BLE001
        log.exception("stored New strategy limits not read")


def _store(cfg, rules: list) -> bool:
    from .routes.settings_routes import _settings_stored
    cfg.entry_rules = rules
    stored = _settings_stored({"entry_rules": rules})
    note_saved(stored)
    return stored


def note_saved(stored: bool) -> None:
    """After every write of the limits, a factory reset's included."""
    UNSAVED.update(on=not stored, n=UNSAVED["n"] + 1, watch=UNSAVED["watch"] if stored else time.monotonic() + LATE_S)


def store_again(wait: float = 5) -> tuple:
    """Write the limits in use once more, after a change the database did not confirm. Under
    the lock Undo holds: beside one, the undone limit would stay in the database."""
    from trading.modes import ModeBusy, holding_mode_lock
    if not state.settings_ready():
        return False, "settings"                            # none of yours are in use yet: there is nothing to store
    try:
        with holding_mode_lock(timeout=wait):
            if not UNSAVED["on"]:
                return True, "nothing_waits"                # a page from before a restart: that change is gone, and the page shows what is in use
            return (True, "stored") if _store(state.cfg(), _dicts(state.cfg())) else (False, "not_stored")
    except ModeBusy:
        return False, "busy"


def retry() -> None:
    """Every minute: a change the database did not take is stored as soon as it answers, so that
    a restart does not bring back what was undone; and for a few minutes after a save that was
    given up the stored limits are compared with those in use, because that write may still land.
    Read without the lock: a slow database must not hold an exit check up. Never raises."""
    from trading.modes import ModeBusy, holding_mode_lock
    from .routes.settings_routes import _norm_setting
    if not UNSAVED["on"] and not UNSAVED["watch"]:
        return
    try:
        seen, late = UNSAVED["n"], time.monotonic() >= UNSAVED["watch"]
        stored = _norm_setting(db.load_settings_strict().get("entry_rules") or [])
        with holding_mode_lock(timeout=0):
            if seen != UNSAVED["n"]:
                return                                      # changed while this was read: the next minute looks again
            if stored != _norm_setting(_dicts(state.cfg())):
                _store(state.cfg(), _dicts(state.cfg()))
            else:
                UNSAVED["on"] = False
                if late:
                    UNSAVED["watch"] = 0.0
    except ModeBusy:
        pass
    except Exception:                                       # noqa: BLE001
        log.warning("New strategy limits not stored yet: the database does not answer")


def _already(rules, wanted: list, segment: str) -> bool:
    """Is every limit of this change the one in use for its reading?"""
    now = {r["param"]: r for r in map(er.clean_rule, rules) if r and r["segment"] == segment}
    return all(w["param"] in now and (now[w["param"]]["min"], now[w["param"]]["max"]) == (w["min"], w["max"]) for w in wanted)


def _tested_with(cfg) -> dict:
    """What a Run reads of each segment: its limits, and its floor, stop, target and the rest. The cash
    kept back changes with every scan and is none of it."""
    skip = ("entry_rules", "custom_universe", "cash_reserve_pct")
    return {s: (er.rules_of(cfg, s), {f.name: getattr(c, f.name) for f in fields(c) if f.name not in skip}) for s in er.SEGMENTS for c in [segment_cfg(s)]}


def use(spec: dict) -> tuple:
    """(done, message). The test is run again here: a page can be old."""
    from trading.modes import ModeBusy, holding_mode_lock
    if not state.settings_ready():
        return False, "settings"                            # it would be tested on the app's own floors
    segment, cfg = spec["segment"], state.cfg()
    tested_with = _tested_with(cfg)
    try:
        result = run(spec)
    except Exception:                                       # noqa: BLE001
        log.exception("New strategy: not used")
        return False, "unread"
    if not result["passed"]:
        return False, "not_passed" if result["rules"] else "already"
    spec = {"segment": segment, "rules": result["rules"]}               # what was tested, and nothing else
    try:
        with holding_mode_lock(timeout=5):
            try:
                rules = _stored_rules(cfg)
            except Exception:                               # noqa: BLE001
                log.exception("New strategy: not used")
                return False, "unread"
            if _already(rules, spec["rules"], segment):
                had = _already(_dicts(cfg), spec["rules"], segment)
                cfg.entry_rules = rules                     # stored, but this run of the app did not know it
                return (False, "already") if had else (True, "used")
            cfg.entry_rules = rules
            # added stocks are weighed against the real buys of every segment, a limit only against its own
            now_with = _tested_with(cfg)
            if any(now_with[s] != tested_with[s] for s in (er.SEGMENTS if result["added"] else [segment])):
                return False, "changed"                     # not the limits or settings this was tested with; the next Run reads these
            key, now = uuid.uuid4().hex[:8], datetime.utcnow().isoformat()
            stored = _store(cfg, rules + [{**r, "id": key, "at": now} for r in spec["rules"]])
            _journal("NEW_STRATEGY_IN_USE", spec, result, stored, id=key, floor_before=result["live_floor"], floor_now=er.new_floor(cfg, segment))
    except ModeBusy:
        return False, "busy"
    return True, "used" if stored else "used_not_stored"


def undo(key: str) -> tuple:
    from trading.modes import ModeBusy, holding_mode_lock
    if not state.settings_ready():
        return False, "settings"
    cfg = state.cfg()
    try:
        with holding_mode_lock(timeout=5):
            try:
                rules = _stored_rules(cfg)
            except Exception:                               # noqa: BLE001
                rules = _dicts(cfg)                 # yours to undo, database or not
            gone = [r for r in map(er.clean_rule, rules) if r and r.get("id") == key]
            if not gone:
                had = any(r.get("id") == key for r in _dicts(cfg))
                cfg.entry_rules = rules                     # undone in the database already
                return (True, "undone") if had else (False, "gone")
            left, ended = _without(rules, key, gone[0]["segment"])
            stored = _store(cfg, left)
            _journal("NEW_STRATEGY_UNDONE", {"segment": gone[0]["segment"], "rules": gone + ended}, None, stored, id=key,
                     **({"ended_with_it": [er.words(r) for r in ended]} if ended else {}))
    except ModeBusy:
        return False, "busy"
    return True, "undone_not_stored" if not stored else "undone_both" if len(gone) > 1 and ended else "undone_more" if len(gone) > 1 else "undone_floor" if ended else "undone"


def _journal(action: str, spec: dict, result, stored: bool, **more) -> None:
    p = state.portfolio()
    said = "; ".join(er.words(r) for r in spec["rules"])
    p.decision_journal.append({"ts": datetime.utcnow().isoformat(), "action": action, "segment": spec["segment"], "rules": spec["rules"], "settings_saved": stored, **more,
                               **({"test": {k: result[k] for k in ("skip", "trades", "without")}} if result else {}),
                               "why": f"Owner, New strategy: {said} - " + ("in use from the next scan." if action == "NEW_STRATEGY_IN_USE" else "no longer used.")
                                      + ("" if stored else " The database did not confirm it yet; the app tries again every minute.")})
    p.save()
