"""Rows A20 / A21 (owner, 2-3 Dec 2026): 'New strategy' - what each stock read when it
was bought or refused, limits on those readings, and the test a limit must pass.

A rule is {"segment", "param", "min", "max"}: a stock whose reading lies outside is not
bought in that segment. Every reading is one number; a yes/no reading is 1 or 0. A
reading that is missing refuses nothing. The engine reads cfg.entry_rules, which is
empty until the owner presses 'Yes, use this'. The lowest score of such a rule is the
segment's floor while it is in use; the size of a buy is still counted from the
segment's own floor in Settings. No network, no database here.
"""
from __future__ import annotations

import math
from typing import Optional

import numpy as np

PARTS = {"momentum": "Momentum", "quality": "Quality", "momentum_1m": "1-month momentum", "volume_expansion": "Volume expansion", "earnings_growth": "Earnings growth",
         "catalyst": "News", "relative_strength": "Strength against the Nifty", "vol_adj_upside": "Month's gain for its volatility", "short_interest": "Futures positions",
         "analyst_revision": "Analyst revisions", "breakout_quality": "Breakout quality", "sector_alignment": "Sector strength"}
#: the timing gate and "up over 6 months" are not here: a scan buys nothing without them, so
#: no closed trade can show what a limit on them would do
FIXED = {"score": "Score", "volume_trend": "Volume, 5 days against 20", "volume_spike": "Latest volume against the 20 before",
         "mom20": "20-session return %", "rank20": "20-session rank", "ash08": "ASH08 score"}
#: the lowest and highest a reading can be: a limit there refuses nothing
RANGE = {"score": (0, 100), "ash08": (0, 100), "part": (0, 100), "volume_trend": (0, math.inf), "volume_spike": (0, math.inf), "rank20": (1, math.inf)}
SEGMENTS = ("nifty200_momentum", "intraday", "short", "swing", "positional")


def number(v) -> Optional[float]:
    if isinstance(v, (bool, np.bool_)):
        return 1.0 if v else 0.0
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return round(x, 4) if math.isfinite(x) else None


def label(param: str) -> str:
    if param in FIXED:
        return FIXED[param]
    kind, _, name = param.partition(":")
    words = name.replace("_", " ")
    return f"{PARTS.get(name, words.capitalize())} (score part)" if kind == "part" else f"Candle: {words}" if kind == "candle" else param


def is_yes_no(param: str) -> bool:
    return param.startswith("candle:")


def readings(row: dict) -> dict:
    """{param: number} of one row of the scan's own record (portfolio.scan_matrix)."""
    row = row or {}
    vol, multi = row.get("vol") or {}, row.get("multi") or {}
    month = number(multi.get("mom20"))                      # kept as a fraction, read in percent
    raw = {"score": row.get("score"), "timing": row.get("timing"), "abs_mom": row.get("abs_mom"), "volume_trend": vol.get("tr"), "volume_spike": vol.get("sr"),
           "mom20": None if month is None else month * 100, "rank20": (multi.get("rank20") or {}).get("rank"), "ash08": ((multi.get("rows") or {}).get("ash08") or {}).get("score")}
    raw.update({f"part:{k}": v for k, v in (row.get("c") or {}).items()})
    raw.update({f"candle:{k}": v for k, v in (row.get("structures") or {}).items()})
    return {k: x for k, x in ((k, number(v)) for k, v in raw.items()) if x is not None}


def readings_of_buy(entry: dict) -> dict:
    """The same from a trade's own buy record, where the scan's row was not kept: the
    score, its parts and the two volume readings; no candles."""
    gates = (entry or {}).get("gates") or {}
    raw = {"score": (gates.get("score") or {}).get("value"), "volume_spike": (gates.get("volume_spike") or {}).get("value"),
           "volume_trend": (gates.get("volume") or {}).get("value")}
    raw.update({f"part:{k}": v for k, v in ((entry or {}).get("components") or {}).items()})
    return {k: x for k, x in ((k, number(v)) for k, v in raw.items() if not isinstance(v, (dict, list))) if x is not None}


def clean_rule(rule) -> Optional[dict]:
    """A stored or typed rule in its one form, or None. An end that can refuse nothing
    ('score 80 to 100') is left out."""
    if not isinstance(rule, dict) or rule.get("segment") not in SEGMENTS:
        return None
    param, lo, hi = str(rule.get("param") or ""), number(rule.get("min")), number(rule.get("max"))
    if not (param in FIXED or param.partition(":")[0] in ("part", "candle") and param.partition(":")[2]):
        return None
    if lo is not None and hi is not None and lo > hi:
        return None
    low, high = RANGE.get(param.partition(":")[0], (-math.inf, math.inf))
    lo, hi = None if lo is None or lo <= low else lo, None if hi is None or hi >= high else hi
    if lo is None and hi is None:
        return None
    if is_yes_no(param):
        yes, no = lo is not None and 0 < lo <= 1, hi is not None and 0 <= hi < 1
        if yes == no:
            return None                             # 'at most 1' or '0 to 1' would let every stock in
        lo, hi = (1.0, None) if yes else (None, 0.0)
    return {**{k: rule[k] for k in ("id", "at", "from") if rule.get(k)}, "segment": rule["segment"], "param": param, "min": lo, "max": hi}


def meets(rule: dict, read: dict) -> Optional[bool]:
    """Is the reading inside the rule's limits? None = no such reading."""
    x = read.get(rule["param"])
    if x is None:
        return None
    return not ((rule.get("min") is not None and x < rule["min"]) or (rule.get("max") is not None and x > rule["max"]))


def rules_of(cfg, segment: str) -> list:
    """The limits in use in one segment, in the order they were put to use."""
    rules = getattr(cfg, "entry_rules", None)
    return [r for r in map(clean_rule, rules if isinstance(rules, (list, tuple)) else ()) if r and r["segment"] == segment]


def new_floor(cfg, segment: str) -> Optional[float]:
    """The lowest score put to use last in this segment, or None: its own floor counts."""
    return next((r["min"] for r in reversed(rules_of(cfg, segment)) if r["param"] == "score" and r["min"] is not None), None)


def floor_of(cfg) -> float:
    """The lowest score cfg's segment buys at now."""
    low = new_floor(cfg, getattr(cfg, "mode", ""))
    return float(getattr(cfg, "min_score_to_enter", 0.0) or 0.0) if low is None else low


def new_ends(rules: list, cfg) -> list:
    """The single ends of these limits that what is in force does not cover already. A
    lower score floor is none: it refuses nothing, it lets more in."""
    ends = [{**r, other: None} for r in rules for end, other in (("min", "max"), ("max", "min")) if r[end] is not None]
    return [e for e in ends if not any(covers(q, e) for q in in_force(cfg))]


def what_changes(rules: list, cfg) -> list:
    """These limits without the ends that are in force already: what is tested, shown and
    put to use. A looser limit typed beside a tighter one in use would otherwise be stored
    untested, and hold when the tighter one is undone."""
    new, floor, out = new_ends(rules, cfg), floor_of(cfg), []
    for r in rules:
        kept = {end: r[end] if r[end] is not None and (any(e["param"] == r["param"] and e[end] == r[end] for e in new) or (end == "min" and r["param"] == "score" and r[end] < floor))
                else None for end in ("min", "max")}
        if kept["min"] is not None or kept["max"] is not None:
            out.append({**r, **kept})
    return out


def in_force(cfg) -> list:
    """What cfg's segment really buys under now: its floor and the limits in use. The lower
    score end of an older limit does not count: a later one took its place."""
    rules = [{**r, "min": None} if r["param"] == "score" else r for r in rules_of(cfg, cfg.mode)]
    return [{"param": "score", "min": floor_of(cfg), "max": None}, *rules]


def without(rules: list, key: str, own_floor: float) -> tuple:
    """(what stays in use, the lower floors that end too) when the change `key` is undone.
    A floor lower than the one it replaced lets stocks in, and was tested on what the
    limits of that day let through: without one of them it would let in stocks no test
    ever saw. So it ends with any limit that was in use before it."""
    left, ended, gone, floor = [], [], set(), {}
    for rule in rules:
        r = clean_rule(rule)
        if rule.get("id") == key:
            if r and (r["max"] is not None or r["param"] != "score"):
                gone.add(r["segment"])
            continue
        if r and r["param"] == "score" and r["min"] is not None:
            if r["segment"] in gone and r["min"] < floor.get(r["segment"], own_floor):
                ended.append({**r, "max": None})
                if r["max"] is not None:
                    left.append({**rule, "min": None})
                continue
            floor[r["segment"]] = r["min"]
        left.append(rule)
    return left, ended


def refused_by(rules, segment: str, read: dict) -> Optional[dict]:
    """The first rule of this segment the stock does not meet, or None. The lowest score
    is the segment's floor, checked where the scan checks it (floor_of)."""
    for rule in rules if isinstance(rules, (list, tuple)) else ():
        rule = clean_rule(rule)
        if rule and rule["segment"] == segment and meets({**rule, "min": None} if rule["param"] == "score" else rule, read) is False:
            return rule
    return None


def words(rule: dict) -> str:
    name, lo, hi = label(rule["param"]), rule.get("min"), rule.get("max")
    if is_yes_no(rule["param"]):
        return f"{name}: " + ("yes" if (lo or 0) > 0 else "no")
    return f"{name} " + (f"{lo:g} to {hi:g}" if lo is not None and hi is not None else f"at least {lo:g}" if lo is not None else f"at most {hi:g}")


# ------------------------------------------------------------------ the test --
#: the numbers the owner approved in rows A20 / A21 (3 Dec); each is a choice, not a measurement
NEED = {"trades": 30, "days": 40, "beats": 0.90, "tries": 1000}
KEEP = 3                                    # limits one evening's search tests
LEFT = 10                                   # fewer trades left out than this are no evidence against a limit
PATIENCE = 3 * NEED["days"]                 # buying days without that many, and a find no longer takes one of the three places
STRICT = 1 - (1 - NEED["beats"]) / KEEP     # 97 of 100: three tries give luck three chances


def halves(rows: list) -> tuple:
    """(older, newer, first day of the newer half): split at the middle buying day. A trade
    bought in the older half and sold in the newer one belongs to neither: both halves
    would share its days."""
    days = sorted({r["day"] for r in rows})
    if len(days) < 2:
        return [], [], None
    cut = days[len(days) // 2]
    return [r for r in rows if r["day"] < cut and r["out"] < cut], [r for r in rows if r["day"] >= cut], cut


def counts(rows: list) -> dict:
    return {"n": len(rows), "wins": sum(r["net"] > 0 for r in rows), "losses": sum(r["net"] < 0 for r in rows), "days": len({r["day"] for r in rows}),
            "net": round(sum(r["net"] for r in rows), 2)}


def beats_random(rows: list, hit: list, tries: int = NEED["tries"]) -> Optional[float]:
    """How often leaving out the hit trades would have saved more than leaving out as many
    trades picked at random (0 to 1). None when nothing or everything is hit."""
    net, k = np.array([r["net"] for r in rows], float), sum(map(bool, hit))
    if not 0 < k < len(rows):
        return None
    saved = -net[np.array(hit, bool)].sum()
    rng = np.random.default_rng(20261223)
    other = np.array([-net[rng.choice(len(net), k, replace=False)].sum() for _ in range(tries)])
    return float(((other < saved).sum() + 0.5 * np.isclose(other, saved).sum()) / tries)


def judge_skip(rows: list, hit: list, beats: float = NEED["beats"]) -> dict:
    """Leaving out the hit trades, in each half on its own. `rows` = closed trades
    {"day", "out", "net"}; pass = in BOTH halves enough trades and days, money saved, and
    more saved than `beats` of all random picks of the same size (90 of 100)."""
    for r, h in zip(rows, hit):
        r["hit"] = bool(h)
    older, newer, cut = halves(rows)
    out = {"cut": cut, "halves": [], "all": counts(rows), "left_out": counts([r for r in rows if r["hit"]])}
    for name, part in (("older", older), ("newer", newer)):
        c = counts(part)
        gone = [r for r in part if r["hit"]]
        saved = -sum(r["net"] for r in gone)
        b = beats_random(part, [r["hit"] for r in part])
        better = bool(saved > 0 and b is not None and b >= beats)
        out["halves"].append({"half": name, **c, "left_out": counts(gone), "saved": round(saved, 2), "beats": b,
                              "enough": c["wins"] >= NEED["trades"] and c["losses"] >= NEED["trades"] and c["days"] >= NEED["days"],
                              "better": better, "tells": better or len(gone) >= LEFT})
    out["enough"] = bool(out["halves"]) and all(h["enough"] for h in out["halves"])
    out["passed"] = out["enough"] and all(h["better"] for h in out["halves"])
    return out


def judge_added(rows: list) -> dict:
    """The stocks a lower floor would have bought: money made after charges in both halves,
    with as many trades and days as above."""
    older, newer, cut = halves(rows)
    out = {"cut": cut, "all": counts(rows), "halves": []}
    for name, part in (("older", older), ("newer", newer)):
        c = counts(part)
        out["halves"].append({"half": name, **c, "enough": c["wins"] >= NEED["trades"] and c["losses"] >= NEED["trades"] and c["days"] >= NEED["days"],
                              "better": c["net"] > 0})
    out["enough"] = all(h["enough"] for h in out["halves"])
    out["passed"] = out["enough"] and all(h["better"] for h in out["halves"])
    return out


def judge_since(rows: list, rule: dict, since: str) -> dict:
    """A limit on the trades bought AFTER the evening the search drew it (or one like it)
    from the trades before, once there are enough of them. The same mark as the search:
    luck gets one more try only. `slow` = PATIENCE buying days and hardly any trade that
    could judge it."""
    known = [r for r in rows if r["day"] > since and meets(rule, r["read"]) is not None]
    hit, c = [meets(rule, r["read"]) is False for r in known], counts(known)
    saved, b = -sum(r["net"] for r, h in zip(known, hit) if h), beats_random(known, hit)
    enough = c["wins"] >= NEED["trades"] and c["losses"] >= NEED["trades"] and c["days"] >= NEED["days"] and sum(hit) >= LEFT
    return {"wins": c["wins"], "losses": c["losses"], "days": c["days"], "left_out": sum(hit), "saved": round(saved, 2),
            "slow": sum(hit) < LEFT and c["days"] >= PATIENCE,
            "state": "waiting" if not enough else "passed" if saved > 0 and b is not None and b >= STRICT else "failed"}


def evening(rows: list, segment: str, finds: list, day: str) -> tuple:
    """(search result, finds). The search meets almost the same trades every evening, so
    sooner or later luck passes it. What it finds is therefore only a suggestion: the
    limit is frozen that day and then judged once, on trades bought later. `state`:
    'waiting'; 'passed', until today's trades turn against it; 'dropped', with the reason
    in `why`. All are kept: the trades that suggested a limit never prove one like it
    (web/new_strategy.run). At most three wait at a time in a segment, not counting a
    `slow` one, nor one marked `used` (what is in force covers it, every trade meets it)."""
    out = []
    for f in finds:
        if not f.get("used") and f["state"] == "waiting":
            f = {**f, **judge_since(rows, f["rule"], f["since"])}
            if f["state"] == "failed":
                f.update(state="dropped", why="later")
            elif f["state"] == "passed":
                f["passed_on"] = day
        if not f.get("used") and f["state"] == "passed" and still_fails(rows, f["rule"]):
            f = {**f, "state": "dropped", "why": "run"}
        out.append(f)
    got = search(rows, segment)
    for x in got["passed"]:
        rule, kept = x["rule"], [f for f in out if f["state"] != "dropped" and not f.get("used")]
        open_ = [f for f in kept if not f.get("slow")]
        if sum(f["state"] == "waiting" for f in open_) < 3 and not any(same_side(f["rule"], rule) for f in open_) and not any(same(f["rule"], rule) for f in kept):
            out.append({"rule": rule, "since": day, **judge_since(rows, rule, day)})
    return got, out


def still_fails(rows: list, rule: dict) -> bool:
    """Have today's trades turned against this limit? A half with next to nothing the limit
    would leave out says nothing: while it was in use, it kept those trades away itself."""
    known = [dict(r) for r in rows if meets(rule, r["read"]) is not None]
    t = judge_skip(known, [meets(rule, r["read"]) is False for r in known])
    return t["enough"] and any(h["tells"] and not h["better"] for h in t["halves"])


def same(a: dict, b: dict) -> bool:
    return all(a[k] == b[k] for k in ("param", "min", "max"))


def same_side(a: dict, b: dict) -> bool:
    """Two limits on the same end of the same reading."""
    return a["param"] == b["param"] and any(a[k] is not None and b[k] is not None for k in ("min", "max"))


def covers(a: dict, b: dict) -> bool:
    """Does limit `a` already refuse everything limit `b` would?"""
    return (a["param"] == b["param"] and (b["min"] is None or (a["min"] is not None and a["min"] >= b["min"]))
            and (b["max"] is None or (a["max"] is not None and a["max"] <= b["max"])))


def candidates(rows: list, param: str) -> list:
    """Every limit on one reading the evening search tries: 'yes' and 'no', or for a number
    the values that cut off the lowest or highest tenth, fifth, third and half."""
    x = np.array([r["read"][param] for r in rows], float)
    if len(x) < 20 or x.min() == x.max():
        return []
    if is_yes_no(param):
        return [{"param": param, "min": 1.0, "max": None}, {"param": param, "min": None, "max": 0.0}]
    cuts = {(side, round(float(np.quantile(x, q if side == "min" else 1 - q)), 2)) for q in (0.1, 0.2, 1 / 3, 0.5) for side in ("min", "max")}
    return [{"param": param, "min": v if side == "min" else None, "max": v if side == "max" else None} for side, v in sorted(cuts)]


def search(rows: list, segment: str) -> dict:
    """The evening search over one segment's closed trades: every candidate is ranked on
    the OLDER half only, one per reading; the best three are then tested on the newer half,
    which they never saw. Three tries give luck three chances, so each must beat 97 of 100
    random picks there, not 90. Each reading is judged on the trades that have it, as a Run
    is: against trades without it, any limit would 'win' when those did better."""
    tried, best = 0, {}
    for param in sorted({k for r in rows for k in r["read"]}):
        known = [r for r in rows if param in r["read"]]
        older, _, _ = halves(known)
        for cand in candidates(older, param):
            rule = {"segment": segment, **cand}
            hit = [meets(rule, r["read"]) is False for r in older]
            saved = -sum(r["net"] for r, h in zip(older, hit) if h)
            tried += 1
            if not any(hit) or all(hit) or saved <= 0:
                continue
            b = beats_random(older, hit, tries=200)
            if b is not None and (param not in best or (b, saved) > best[param][0]):
                best[param] = ((b, saved), rule, known)
    top = sorted(best.values(), key=lambda x: x[0], reverse=True)[:KEEP]
    tested = [{"rule": rule, "test": judge_skip([dict(r) for r in known], [meets(rule, r["read"]) is False for r in known], STRICT)}
              for _, rule, known in top]
    return {"tried": tried, "tested": len(tested), "passed": [t for t in tested if t["test"]["passed"]]}
