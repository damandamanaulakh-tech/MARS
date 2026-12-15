"""Row S22 (EXR-04, audit U12): one share basis inside a held stock's stored
daily history.

THE FAULT. After a real split or bonus, Upstox can serve the first post-split
day while its older days are still on the old share price (or never adjust
them at all: VRLLOG 2025, measured 15 Dec 2026; or adjust only part of a
series: DHARAN, FISCHER, MONEYBOXX, SUMEETINDS). The app merges that into the
stored chart, which then shows a fake one-day crash. The score check, the
score-tightened trail and the danger tripwires read that chart and sell
(half, then the rest). The opposite mixture also happens: a re-based year
merged over old days leaves a fake step about a year back.

THE RULE (owner S7, "stored history is adjusted with the company's own
ratio"). Every stored day before the action is put on the new share basis
with the company's ratio - but only where the app's OWN evidence says that day
is still on the old basis; a day already on the new basis is never divided
twice. Where the app cannot tell, nothing is divided and the consumers whose
look-back holds such a day pause for that one stock (`paused`); its stop,
target, trailing stop and holding limit keep selling it on a real fall.

EVIDENCE (same-day comparisons only, no market noise):
  * the pre-ex copy - the stock's stored closes the app copied BEFORE the
    ex-date (`copy`, per-day basis labels);
  * the holding's own old-basis marks (`marks`: the session marks the app
    recorded before the action was applied, and the record's reference);
  * a stored doc stamped as already restated (`stamp`).
Upstox candles fetched after the ex-date are never evidence on their own
(the CA-01 lesson). Where the ratio is large enough that no real one-day move
reaches it (|ln r| >= `DETECT_LOG`, the S21 line), a ratio-sized one-day step
is a basis seam: days between seams share one basis, so evidence for one day
decides its whole run, and the step tells the basis of a run with no evidence.

What the consumers need is CONSISTENCY (scores and tripwires read returns,
ATR ratios and volume ratios); the marks, the stop watch and the valuation
re-mark already read only days on or after the ex-date or carry their own
guard. So a frame that is consistent but whose absolute basis is unknown is
not held.

PURE: numpy/pandas only, no network, no config, nothing from web/. The engine
builds the `Action`s from the position's records; the scheduler uses the same
rule before it saves a stored doc.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd

from .corporate_actions import HOLD_RATIO_LOG

# A same-source comparison (the app's copy of the store vs the store) differs
# only by Upstox's rounding of an adjusted price to the tick: measured max
# 0.164%, median 0.006% over 169 adjusted bars (15 Dec 2026, s22map/data.md);
# DHARAN 1.03 / 2 = 0.515 served 0.52 (half a tick on a Re 1 price). ASSUMED:
# 0.5%, widened to 0.6 tick of the price for low-priced stocks.
SAME_SOURCE_TOL = math.log(1.005)
TICK = 0.05
# A session mark (the last executable quote of the day) vs the official close
# of that day. ASSUMED 2% (one measured pair: CHOICEIN 15 Dec 775.95 vs 778.10
# = 0.28%); a mark decides only ratios beyond twice this.
MARK_TOL = math.log(1.02)
# A one-day step within this of +/- ln(ratio) is read as a basis seam.
# ASSUMED 10%.
SEAM_BAND = math.log(1.10)
# The open of the first post-ex day tells a carried-out action from one that
# was not when the two answers are more than twice the largest ex-date opening
# gap apart. ASSUMED 2 x ln 1.1 (ratio 1.21 and up): measured opening gaps on 17
# ex-dates Oct-Dec 2026 were at most 6.1% (s22map/data.md table b).
OPEN_TEST_LOG = 2 * math.log(1.1)
# Seams are read only for ratios whose step no real one-day move reaches: the
# S21 line (no real ex-date moved more than 20% beyond its ratio in 737
# back-adjusted ex-dates; 170 in 2025-26 by NSE bhavcopy, max 14%).
DETECT_LOG = HOLD_RATIO_LOG
# Look-backs of the consumers (bars from the frame's end). Momentum score: 253
# bars (12-month return); composite scores: <= 64 (63-day RS); danger
# tripwires: <= 60 bars, layer floor 70. ASSUMED margins: 260 / 70 / 70.
WINDOW_MOMENTUM = 260
WINDOW_COMPOSITE = 70
WINDOW_DANGER = 70
# the peer readings of OTHER holdings (T12W_0094's 21-session basket; the
# composite sector leg's 21-day return): 22 closes (review round 2, 15 Dec)
WINDOW_PEER = 22
OHLC = ("Open", "High", "Low", "Close")

REASON_TEXT = {
    "no_evidence": "the app has no price of its own from before the split for these days",
    "evidence_conflict": "the app's own prices disagree with the stored days beyond rounding",
    "ratio_too_small": "the ratio is too small to tell the two share prices apart without the app's own copy",
    "boundary_inconsistent": "the days after the ex-date still trade on the old share price",
    "action_unresolved": "the split itself is not settled yet (S20 is still checking it)",
    "action_looks_not_carried_out": "the split looks not carried out (S21)",
    "ratio_unknown": "the ratio of the applied action is not on record",
    "not_seen_at_open": "the first day after the ex-date opened on the old share price - the split/bonus did not show",
}


@dataclass
class Ref:
    """Same-day reference prices for one action: {iso_day: (price, label)},
    label 'raw' (old basis of this action) or 'adj' (its new basis)."""
    name: str                       # copy | marks | stamp
    closes: dict
    kind: str = "source"            # source (same provider) | mark (a quote)


@dataclass
class Action:
    key: str                        # SYMBOL|ex_date
    ex_date: str
    ratio: float
    boundary: str = ""              # first day certainly on the new basis (>= ex_date)
    carried: bool = True            # False: not carried out - every day belongs on the OLD basis
    hold_reason: Optional[str] = None   # the records say: do not decide, pause
    refs: list = field(default_factory=list)
    hold_if_unknown: bool = True    # False: an unknown day pauses nothing (no record to judge by)

    def __post_init__(self):
        # an action not carried out is anchored at its ex-date: the days from
        # it on traded as they are and never change (review of 15 Dec)
        self.boundary = (self.boundary or self.ex_date) if self.carried else self.ex_date


@dataclass
class Outcome:
    frame: pd.DataFrame
    actions: list                   # one dict per action
    unknown: np.ndarray             # bool per row: basis undecided and may differ
    changed: bool

    def paused(self, mode_window: int) -> dict:
        """Which consumers pause: {'score': reason|None, 'danger': reason|None}."""
        n = len(self.frame)
        reason = next((a["reason"] for a in self.actions if a.get("undecided")), None)
        out = {"score": None, "danger": None}
        if not reason or n == 0:
            return out
        pos = np.flatnonzero(self.unknown)
        if not len(pos):
            return out
        from_end = n - 1 - pos
        if (from_end < mode_window).any():
            out["score"] = reason
        if (from_end < WINDOW_DANGER).any():
            out["danger"] = reason
        return out

    def peer_paused(self) -> bool:
        """An undecided day inside the 22 closes another holding's peer or
        sector reading takes from this stock."""
        n = len(self.frame)
        if n == 0 or not any(a.get("undecided") for a in self.actions):
            return False
        pos = np.flatnonzero(self.unknown)
        return bool(len(pos)) and bool((n - 1 - pos < WINDOW_PEER).any())


def _days(frame: pd.DataFrame) -> np.ndarray:
    return np.array([pd.Timestamp(t).strftime("%Y-%m-%d") for t in frame.index], dtype=object)


def _tol(kind: str, price: float) -> float:
    if kind == "mark":
        return MARK_TOL
    if price and price > 0:
        return max(SAME_SOURCE_TOL, math.log1p(0.6 * TICK / price))
    return SAME_SOURCE_TOL


def detectable(ratio: float) -> bool:
    return ratio > 0 and abs(math.log(ratio)) >= DETECT_LOG - 1e-12


BREAK = 2                   # a run boundary that tells no direction


def _seams(close: np.ndarray, lr: float) -> np.ndarray:
    """seam[i] = +1 a drop of the ratio from bar i-1 to i (older bar raw vs
    newer adjusted), -1 a rise of the ratio, 0 none."""
    out = np.zeros(len(close), dtype=int)
    if len(close) < 2:
        return out
    with np.errstate(divide="ignore", invalid="ignore"):
        d = np.log(close[1:] / close[:-1])
    ok = np.isfinite(d)
    out[1:][ok & (np.abs(d + lr) <= SEAM_BAND)] = 1
    out[1:][ok & (np.abs(d - lr) <= SEAM_BAND)] = -1
    return out


def _restate(frame: pd.DataFrame, mask: np.ndarray, factor: float) -> pd.DataFrame:
    """Prices / factor and volume x factor on the masked rows (what Upstox does
    itself on the days it adjusts: 169 of 169 volumes x the ratio)."""
    if not mask.any():
        return frame
    out = frame.copy()
    for c in OHLC:
        if c in out.columns:
            col = np.array(out[c], dtype=float, copy=True)
            col[mask] = col[mask] / factor
            out[c] = col.astype(frame[c].dtype, copy=False)
    if "Volume" in out.columns:
        col = np.array(out["Volume"], dtype=float, copy=True)
        col[mask] = col[mask] * factor
        out["Volume"] = col.astype(frame["Volume"].dtype, copy=False)
    out.attrs.update(frame.attrs)
    return out


def _one(frame, a: Action, divisor: np.ndarray, days: np.ndarray, cross_seam: bool = True):
    """Classify and restate one action. Returns (frame, info, unknown_mask).

    Days on or after the boundary are the anchor (level 0): never changed. A
    carried action puts the old days on its new basis (level 1 = old price,
    divided); an action not carried out keeps the old basis (level -1 = a day
    Upstox re-based anyway, multiplied back). `cross_seam` False (a write to
    the store): a run's basis is never read from the step at its edge - only
    same-day evidence and the days that share its run decide it. On the read
    side only the step INTO the first post-ex day is read (the midpoint test);
    a ratio-sized step deeper in the old days is never taken as a seam to
    divide across (review of 15 Dec: a real crash of that size was divided
    away), so a stretch behind it with no evidence of its own is undecided."""
    r = float(a.ratio)
    lr = math.log(r)
    close = frame["Close"].to_numpy(dtype=float)
    n = len(close)
    post = days >= a.boundary
    region = ~post
    info = {"key": a.key, "ex_date": a.ex_date, "boundary": a.boundary, "ratio": r,
            "carried": a.carried, "state": "none", "reason": None, "undecided": False,
            "restated": 0, "first": None, "last": None, "decided_from": None,
            "evidence": {}, "unknown_days": 0}
    unknown = np.zeros(n, dtype=bool)
    if not region.any():
        return frame, info, unknown
    # level per row: carried target new basis -> 0 new, 1 raw (divide);
    # not carried target old basis -> 0 raw, -1 adjusted (multiply).
    lo, hi = (0, 1) if a.carried else (-1, 0)

    def _undecided(reason):
        unknown[region] = True
        info.update(state="undecided", reason=reason, undecided=a.hold_if_unknown,
                    unknown_days=int(region.sum()),
                    unknown_age=(n - 1 - int(np.flatnonzero(region)[-1])) if a.hold_if_unknown else None)
        if not a.hold_if_unknown:
            unknown[:] = False
        return frame, info, unknown

    if a.hold_reason:
        if not post.any():
            info["state"] = "consistent"        # nothing after the ex-date yet
            return frame, info, unknown
        return _undecided(a.hold_reason)
    level = np.full(n, np.nan)
    conflict = np.zeros(n, dtype=bool)
    level[post] = 0
    small_marks = abs(lr) <= 2 * MARK_TOL
    raw_ref = {}                                # day -> (raw price on this action's old basis, tol kind)
    for ref in a.refs:
        if ref.kind == "mark" and small_marks:
            continue
        used = 0
        for i in np.flatnonzero(region):
            hit = ref.closes.get(days[i])
            if not hit:
                continue
            price, label = hit
            if close[i] <= 0:
                continue
            if ref.kind == "stamp":
                # the stored doc says this day is already on the target basis
                got = [0]
            else:
                if not price or price <= 0:
                    continue
                raw = float(price) * (r if label == "adj" else 1.0)
                raw_ref.setdefault(i, (raw / divisor[i], ref.kind))
                hi_lv, lo_lv = (1, 0) if a.carried else (0, -1)
                want = {hi_lv: raw / divisor[i], lo_lv: raw / (r * divisor[i])}
                tol = _tol(ref.kind, close[i])
                got = [lv for lv, w in want.items() if abs(math.log(close[i] / w)) <= tol]
                if len(got) == 2:
                    continue                    # ratio inside the tolerance: no evidence
            if len(got) != 1:
                if ref.kind == "source":
                    conflict[i] = True
                continue
            used += 1
            if np.isnan(level[i]):
                level[i] = got[0]
            elif level[i] != got[0]:
                conflict[i] = True
        if used:
            info["evidence"][ref.name] = used
    level[conflict] = np.nan
    if a.carried and not post.any():
        # nothing after the ex-date in this frame yet (the ex-date's own
        # re-fetch: Upstox's series ends the day before) and the stored days
        # on one basis: nothing to restate - whether the market carried the
        # action out shows only from the first day after it (critic, review
        # round 2: a write here divided and stamped a split the market then
        # did not carry out). A mixed frame is still put on one basis.
        ev = level[region & ~np.isnan(level)]
        seamless = not detectable(r) or not (_seams(close, lr)[1:] != 0).any()
        if seamless and not conflict[region].any() and (len(ev) == 0 or (ev == ev[0]).all()):
            info["state"] = "consistent"
            return frame, info, unknown
    # the first day after the ex-date, when it is the next session
    j = int(np.flatnonzero(post)[0]) if post.any() else -1
    adjacent = (j > 0 and region[j - 1] and close[j - 1] > 0 and close[j] > 0
                and (pd.Timestamp(str(days[j])) - pd.Timestamp(str(days[j - 1]))).days <= 5)
    if a.carried and adjacent and abs(lr) >= OPEN_TEST_LOG - 1e-12 and (j - 1) in raw_ref:
        # Review of 15 Dec (critic hole 6): did the action show at the open?
        # The first post-ex open against the app's own old-basis close of the
        # day before: nearer that close than the close / ratio = the market
        # did not carry it out on that day - never divide (a fake rally that
        # fired the danger layer), pause.
        opn = float(frame["Open"].iloc[j]) if "Open" in frame.columns else float(close[j])
        c_old = raw_ref[j - 1][0]
        if opn > 0 and abs(math.log(opn / c_old)) < abs(math.log(opn * r / c_old)):
            return _undecided("not_seen_at_open")
    if detectable(r):
        seam = _seams(close, lr)
        if adjacent:
            # the step INTO the first day after the ex-date carries that day's
            # real move too: read it by the midpoint (S20/S21's basis test),
            # valid because no real ex-date moved past it
            d = math.log(close[j] / close[j - 1])
            seam[j] = 1 if abs(d + lr) < abs(d) else (-1 if abs(d - lr) < abs(d) else 0)
        elif j > 0:
            # the first day after the ex-date came late (no trade, or posted
            # late): the step carries several days' moves - a break, read
            # neither way; the days before it need their own evidence
            seam[j] = BREAK
        # the first day a write of this rule put on the new basis is a run
        # boundary (review round 2): the days before it were NOT decided by
        # that write; once divided, a real ratio-sized move there no longer
        # looks like a step, so without this break they would take the
        # stamped days' level with no evidence of their own
        for ref in a.refs:
            if ref.kind == "stamp" and ref.closes:
                i0 = int(np.searchsorted(days.astype(str), min(ref.closes)))
                if 0 < i0 < n and region[i0] and days[i0 - 1] not in ref.closes:
                    seam[i0] = BREAK
        # runs: maximal stretches with no seam inside
        run_id = np.cumsum(seam != 0)
        runs = np.unique(run_id)
        run_level = {}
        bad = set()
        for rid in runs:
            rows = run_id == rid
            vals = level[rows & ~np.isnan(level)]
            if (rows & conflict).any() or (len(vals) and (vals != vals[0]).any()):
                bad.add(int(rid))
            elif len(vals):
                run_level[int(rid)] = int(vals[0])
        # a pre-ex day said raw (carried) / re-based (not carried) sits in one
        # run with the days after the ex-date (no step between them): the
        # stored days after it are on the other basis than the records say
        boundary_bad = False
        for rid in bad:
            rows = run_id == rid
            if (rows & post).any() and (rows & region & ~np.isnan(level) & (level != 0)).any():
                boundary_bad = True
        # only the step into the first post-ex day is read across (review of
        # 15 Dec: a real ratio-sized crash in the old days is not a seam)
        if cross_seam and adjacent and seam[j] in (1, -1):
            older, newer = int(run_id[j - 1]), int(run_id[j])
            if newer in run_level and older not in run_level and older not in bad:
                lv = run_level[newer] + int(seam[j])
                if lo <= lv <= hi:
                    run_level[older] = lv
        for rid in runs:
            rows = run_id == int(rid)
            if int(rid) in run_level:
                level[rows & region] = run_level[int(rid)]
            else:
                level[rows & region] = np.nan
        undecided_region = region & np.isnan(level)
        if undecided_region.any() and len(runs) == 1 and not bad and not post.any():
            # one seamless stretch with no day after the ex-date: consistent,
            # whatever its basis; nothing to restate, nothing to pause
            info["state"] = "consistent"
            return frame, info, unknown
        if boundary_bad:
            info["reason"] = "boundary_inconsistent"
    undecided_region = region & np.isnan(level)
    if undecided_region.any():
        unknown[undecided_region] = True
        if info["reason"] is None:
            if conflict[region].any():
                info["reason"] = "evidence_conflict"
            elif not detectable(r) and not info["evidence"]:
                info["reason"] = "ratio_too_small" if not a.refs else "no_evidence"
            else:
                info["reason"] = "no_evidence"
        info.update(state="undecided", undecided=a.hold_if_unknown,
                    unknown_days=int(undecided_region.sum()),
                    unknown_age=((n - 1 - int(np.flatnonzero(undecided_region)[-1]))
                                 if a.hold_if_unknown else None))
        if not a.hold_if_unknown:
            unknown[:] = False
    if a.carried:
        mask = region & (level == 1)
        factor = r
    else:
        mask = region & (level == -1)
        factor = 1.0 / r
    if mask.any():
        frame = _restate(frame, mask, factor)
        idx = np.flatnonzero(mask)
        info.update(restated=int(mask.sum()), first=str(days[idx[0]]), last=str(days[idx[-1]]))
        if info["state"] == "none":
            info["state"] = "restated"
    elif info["state"] == "none":
        info["state"] = "consistent"
    # the oldest day from which every day up to the boundary has a decided
    # basis (what a write may stamp as on the target basis: the new one for a
    # carried action, the old one for an action not carried out - critic,
    # review round 2: an unstamped put-back was undone by the next download
    # once the holding was sold)
    undec = np.flatnonzero(region & np.isnan(level))
    reg = np.flatnonzero(region)
    start = int(undec[-1]) + 1 if len(undec) else int(reg[0])
    if start < n and region[start]:
        info["decided_from"] = str(days[start])
    return frame, info, unknown


def classify(frame: Optional[pd.DataFrame], actions: list, cross_seam: bool = True) -> Optional[Outcome]:
    """Put `frame` on one basis per the actions (newest boundary first).
    Returns None for an empty frame or no actions; never raises on data."""
    if frame is None or len(frame) == 0 or not actions or "Close" not in frame.columns:
        return None
    days = _days(frame)
    # carried actions newest first; then the ones not carried out, compared
    # with every carried ratio already applied (review of 15 Dec: a revised
    # ex-date's twin, judged first, doubled every stored day)
    valid = [a for a in actions if a.ratio and a.ratio > 0 and a.ratio != 1]
    acts = (sorted((a for a in valid if a.carried), key=lambda a: a.boundary, reverse=True)
            + sorted((a for a in valid if not a.carried), key=lambda a: a.boundary, reverse=True))
    if not acts:
        return None
    divisor = np.ones(len(frame))
    unknown = np.zeros(len(frame), dtype=bool)
    infos = []
    out = frame
    for a in acts:
        out, info, unk = _one(out, a, divisor, days, cross_seam)
        infos.append(info)
        unknown |= unk
        # the days before a carried action are on its new basis only once the
        # frame holds a day on or after it (review round 2: a split held back
        # on the morning of its ex-date divided nothing, so it must not move
        # an older action's evidence)
        if a.carried and (days >= a.boundary).any():
            divisor[days < a.boundary] *= float(a.ratio)
    changed = out is not frame
    return Outcome(frame=out, actions=infos, unknown=unknown, changed=changed)


# ---------------------------------------------------------------------------
# the actions of one holding, from the app's own records
# ---------------------------------------------------------------------------
STAMP_NEW = ("restated", "new")


def _day(value) -> str:
    return str(value or "")[:10]


def stamp_ref(stamp, key: str):
    """The stored doc's own stamp as evidence: rows from `from` up to the
    boundary were already put on the new basis by a write of this rule."""
    rec = ((stamp or {}).get("keys") or {}).get(key) or {}
    if rec.get("state") not in STAMP_NEW or not rec.get("from"):
        return None
    return {"from": _day(rec["from"]), "until": _day(rec.get("boundary") or rec.get("ex_date"))}


def _refs(key: str, boundary: str, copies, rec, pos, stamp, frame_days=None) -> list:
    refs = []
    cp = (copies or {}).get(key) or {}
    closes = {}
    for d, v in (cp.get("closes") or {}).items():
        try:
            p, label = v
            if p and float(p) > 0 and d < boundary:
                closes[d] = (float(p), "adj" if label == "adj" else "raw")
        except (TypeError, ValueError):
            continue
    if closes:
        refs.append(Ref("copy", closes, "source"))
    marks = {}
    rec = rec or {}
    for d, p in (rec.get("old_marks") or {}).items():
        try:
            if float(p) > 0 and _day(d) < boundary:
                marks[_day(d)] = (float(p), "raw")
        except (TypeError, ValueError):
            continue
    ref_day, ref_price = _day(rec.get("ref_day")), rec.get("ref_price")
    try:
        if ref_day and ref_day < boundary and ref_price and float(ref_price) > 0:
            marks.setdefault(ref_day, (float(ref_price), "raw"))
    except (TypeError, ValueError):
        pass
    if not rec.get("old_marks") and rec.get("state") == "applied":
        # applied before this build: the session marks were divided at the
        # apply, so a day before it carries the new-basis price
        applied = _day(rec.get("applied_day")) or boundary
        for d, p in (getattr(pos, "session_marks", None) or {}).items():
            try:
                if _day(d) < min(applied, boundary) and float(p) > 0:
                    marks.setdefault(_day(d), (float(p), "adj"))
            except (TypeError, ValueError):
                continue
    if marks:
        refs.append(Ref("marks", marks, "mark"))
    st = stamp_ref(stamp, key)
    if st:
        days = {d: (None, "adj") for d in (frame_days or []) if st["from"] <= d < min(st["until"] or boundary, boundary)}
        if days:
            refs.append(Ref("stamp", days, "stamp"))
    return refs


def _ist_day(stamp) -> str:
    """The IST calendar day of an ISO UTC timestamp (engine stamps are naive
    UTC)."""
    try:
        t = pd.Timestamp(str(stamp))
    except (TypeError, ValueError):
        return ""
    if t.tzinfo is None:
        t = t.tz_localize("UTC")
    return (t + pd.Timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")


def _legacy_ratio(pos, key: str, rows) -> Optional[float]:
    """The ratio a position absorbed with no S20 record: the amendment the
    apply wrote first (what was really applied), else the rows; two
    different ratios = unknown."""
    ex = key.rsplit("|", 1)[-1][:10]
    found = set()
    for row in ((getattr(pos, "trade_evidence", None) or {}).get("amendments") or []):
        if not isinstance(row, dict) or row.get("reason") != "CORPORATE_ACTION":
            continue
        det = row.get("details") or {}
        if _day(det.get("ex_date")) == ex and det.get("ratio"):
            try:
                found.add(round(float(det["ratio"]), 6))
            except (TypeError, ValueError):
                pass
    if not found:
        for ca in rows or []:
            if _day(ca.get("ex_date")) == ex and ca.get("ratio") and str(ca.get("kind", "")).split("+")[0] in ("split", "consolidation", "bonus"):
                found.add(round(float(ca["ratio"]), 6))
    return found.pop() if len(found) == 1 else None


def actions_for_position(pos, rows, copies=None, stamp=None, frame_days=None) -> list:
    """Every split/bonus/consolidation that can sit inside this holding's
    stored history, with the evidence the app owns for each (row S22)."""
    from .corporate_actions import UNRESOLVED, UNPRICED_CHECKS, _ex_day
    out, seen = [], set()
    pend = getattr(pos, "ca_pending", None) or {}
    applied = [str(k) for k in (getattr(pos, "ca_applied", None) or [])]
    for key in list(dict.fromkeys(applied + list(pend.keys()))):
        ex = _ex_day(key)
        if not ex:
            continue
        seen.add(key)
        rec = pend.get(key) if isinstance(pend.get(key), dict) else None
        if rec is None:
            r = _legacy_ratio(pos, key, rows)
            if not r:
                out.append(Action(key, ex, 2.0, hold_reason="ratio_unknown"))
                continue
            out.append(Action(key, ex, r, refs=_refs(key, ex, copies, None, pos, stamp, frame_days)))
            continue
        try:
            r = float(rec.get("ratio") or 0)
        except (TypeError, ValueError):
            r = 0.0
        if r <= 0 or r == 1:
            continue
        state = rec.get("state")
        if state in UNRESOLVED:
            out.append(Action(key, ex, r, hold_reason="action_unresolved"))
            continue
        if state == "duplicate_closed":
            # the same action as one already applied (a revised ex-date): it is
            # that action, judged on its own record - never a second one
            continue
        if state == "expired":
            # not carried out: the stored days belong on the old price; only
            # evidence that Upstox re-based them anyway changes anything
            out.append(Action(key, ex, r, carried=False, hold_if_unknown=False,
                              refs=_refs(key, ex, copies, rec, pos, stamp, frame_days)))
            continue
        if state != "applied":
            continue
        if rec.get("suspect_at") and not rec.get("proven_at"):
            out.append(Action(key, ex, r, hold_reason="action_looks_not_carried_out"))
            continue
        # the boundary is the ex-date, unless the record shows trading on the
        # old basis after it (S20 'unconfirmed' / 'duplicate', S21 'suspect'):
        # then the days up to the apply (or the first new-basis price) are old
        # days too (review of 15 Dec: an app that was down on the ex-date
        # moved the boundary for nothing)
        boundary = ex
        if rec.get("first_unconfirmed"):
            boundary = max(ex, _day(rec.get("applied_day")) or ex)
        if rec.get("suspect_at") and rec.get("proven_at"):
            boundary = max(boundary, _ist_day(rec.get("proven_at")) or boundary)
        out.append(Action(key, ex, r, boundary=boundary,
                          refs=_refs(key, boundary, copies, rec, pos, stamp, frame_days)))
    # a row the holding never absorbed because it was bought on or after the
    # ex-date: its stored history can still carry the old basis. Nothing on
    # record to judge an unknown day by, so an unknown day pauses nothing.
    entry = _day(getattr(getattr(pos, "entry_date", None), "isoformat", lambda: "")())
    for ca in rows or []:
        kind = str(ca.get("kind", "")).split("+")[0]
        if kind not in ("split", "consolidation", "bonus") or not ca.get("ratio"):
            continue
        ex = _day(ca.get("ex_date"))
        key = f"{str(ca.get('symbol') or '').upper()}|{ex}"
        if not ex or key in seen or not entry or ex > entry:
            continue
        seen.add(key)
        out.append(Action(key, ex, float(ca["ratio"]), hold_if_unknown=False,
                          refs=_refs(key, ex, copies, None, pos, stamp, frame_days)))
    # two actions close together (review of 15 Dec): an action's own copy and
    # marks were taken on the basis of the actions BEFORE it, so they are
    # evidence only for the days after the latest earlier action's ex-date
    exes = sorted({a.ex_date for a in out if a.carried})
    for a in out:
        earlier = [e for e in exes if e < a.ex_date]
        if not earlier:
            continue
        cut = earlier[-1]
        for ref in a.refs:
            if ref.kind in ("source", "mark"):
                ref.closes = {d: v for d, v in ref.closes.items() if d >= cut}
        a.refs = [ref for ref in a.refs if ref.closes]
    return out


# ---------------------------------------------------------------------------
# the write side: what a stored doc records about itself
# ---------------------------------------------------------------------------
def stamp_for(outcome: "Outcome", at: str, old=None) -> dict:
    """The doc stamp after a write: per action, whether its days before the
    boundary are on the new basis and from which day."""
    keys = dict(((old or {}).get("keys") or {}))
    if outcome is None:
        return {"keys": keys} if keys else {}
    days = _days(outcome.frame)
    for info in outcome.actions:
        rec = {"ratio": info["ratio"], "ex_date": info["ex_date"], "boundary": info["boundary"],
               "at": at, "state": info["state"], "carried": bool(info["carried"])}
        prev = keys.get(info["key"]) or {}
        if info.get("decided_from"):
            # every row from this day up to the boundary is on the new basis
            rec["from"] = info["decided_from"]
            rec["state"] = "restated" if (info["restated"] or prev.get("state") == "restated") else "new"
            if prev.get("from") and prev["from"] < rec["from"] and prev.get("state") in STAMP_NEW:
                rec["from"] = prev["from"]
        elif prev.get("from") and prev.get("state") in STAMP_NEW:
            # never downgrade (review of 15 Dec): a write that cannot decide
            # again keeps the record of the rows already put on the new basis
            rec = {**prev, "last_check": info["state"], "last_reason": info.get("reason"),
                   "last_check_at": at}
        keys[info["key"]] = rec
    return {"keys": keys}


REBASE_MIN_ROWS = 5         # ASSUMED: fewer differing rows are revisions, not a re-base
REBASE_SHARE = 0.6          # ASSUMED: the shift explains this share of the odd rows


def _rebase_shift(rows, oc) -> float:
    """The provider's shift for a later action among (i, j, factor, f) rows,
    or 0.0. A row is odd when the stamp alone does not explain it."""
    odd_f, odd_lf, odd_tol = [], [], []
    for i, j, factor, f in rows:
        tol = _tol("source", oc[j])
        lf = math.log(factor) if factor != 1.0 else None
        if abs(f) <= tol or (lf is not None and abs(f - lf) <= tol):
            continue
        odd_f.append(f)
        odd_lf.append(lf if lf is not None else np.nan)
        odd_tol.append(tol)
    if len(odd_f) < REBASE_MIN_ROWS:
        return 0.0
    F, LF, TOL = np.array(odd_f), np.array(odd_lf), np.array(odd_tol)
    cands = np.concatenate([F, (F - LF)[~np.isnan(LF)]])
    vals, cnt = np.unique(np.round(cands, 3), return_counts=True)
    best, best_n, best_mask = 0.0, 0, None
    for c in vals[np.argsort(-cnt)][:20]:
        direct = np.abs(F - c) <= TOL
        via = np.abs(F - LF - c) <= TOL
        n = int((direct | via).sum())
        if n > best_n:
            best, best_n, best_mask = float(c), n, (direct, via)
    if best_n < REBASE_MIN_ROWS or best_n < REBASE_SHARE * len(F) or abs(best) <= SAME_SOURCE_TOL:
        return 0.0
    direct, via = best_mask
    implied = np.concatenate([F[direct], (F - LF)[via & ~direct]])
    return float(np.median(implied))


def stamp_merge(old: Optional[pd.DataFrame], stamp, merged: pd.DataFrame):
    """Before a new download replaces stamped rows: on each day the stamp says
    is already on the new basis, the new row must agree with the stored one
    (same source, same day). A raw row (stored x ratio) is divided; a row that
    matches neither keeps the stored one. Returns (frame, counts)."""
    keys = (stamp or {}).get("keys") or {}
    # the factor a raw row of the download stands above the stored one: the
    # ratio for a carried action; for one not carried out, the stored rows are
    # on the old basis and a re-based download stands 1/ratio below them
    covered = []
    for k, v in keys.items():
        r = float(v.get("ratio") or 0)
        if r > 0 and r != 1:
            covered.append((stamp_ref(stamp, k), r if v.get("carried", True) is not False else 1.0 / r))
    covered = [(c, r) for c, r in covered if c]
    counts = {"divided": 0, "kept": 0}
    if old is None or old.empty or merged is None or merged.empty or not covered:
        return merged, counts
    out = merged.copy()
    od, md = _days(old), _days(out)
    pos_old = {d: i for i, d in enumerate(od)}
    oc = old["Close"].to_numpy(dtype=float)
    mc = out["Close"].to_numpy(dtype=float)
    div_rows, keep_rows = [], []
    rows = []
    for i, d in enumerate(md):
        j = pos_old.get(d)
        if j is None or oc[j] <= 0 or mc[i] <= 0:
            continue
        factor = 1.0
        for c, r in covered:
            if c["from"] <= d < (c["until"] or "9999"):
                factor *= r
        rows.append((i, j, factor, math.log(mc[i] / oc[j])))
    # a later split/bonus the provider re-based the history by (review of 15
    # Dec; round 2): ONE shift c explains the rows the stamp alone does not -
    # an unstamped row moved by c, a stamped row by c (the download is on the
    # stamp's basis) or by c + ln(factor) (the download is raw for the stamp).
    # It must explain a share of the ODD rows (a top-up's untouched rows are
    # never odd, so they no longer dilute it), from at least REBASE_MIN_ROWS
    # of them; a row outside every stamp always takes the download.
    rebase = _rebase_shift(rows, oc)
    for i, j, factor, f in rows:
        if factor == 1.0:
            continue
        tol = _tol("source", oc[j])
        lf = math.log(factor)
        if abs(f) <= tol:
            continue                                # the download agrees with the stamp
        if abs(f - lf) <= tol:
            div_rows.append((i, factor))            # raw again: divided
        elif rebase and abs(f - rebase) <= tol:
            continue                                # re-based for a later action, on the stamp's basis
        elif rebase and abs(f - rebase - lf) <= tol:
            div_rows.append((i, factor))            # re-based for the later one, raw for the stamp
        else:
            keep_rows.append((i, j))                # a revised print: the stored row stays
    for i, factor in div_rows:
        for c in OHLC:
            if c in out.columns:
                out.iat[i, out.columns.get_loc(c)] = out.iat[i, out.columns.get_loc(c)] / factor
        if "Volume" in out.columns:
            out.iat[i, out.columns.get_loc("Volume")] = out.iat[i, out.columns.get_loc("Volume")] * factor
    scale = math.exp(rebase)
    for i, j in keep_rows:
        for c in out.columns:
            if c in old.columns:
                v = old.iat[j, old.columns.get_loc(c)]
                if c in OHLC:
                    v = v * scale
                elif c == "Volume":
                    v = v / scale
                out.iat[i, out.columns.get_loc(c)] = v
    counts.update(divided=len(div_rows), kept=len(keep_rows), rebase=round(math.exp(rebase), 6))
    return out, counts


# ---------------------------------------------------------------------------
# the pre-ex copy: the app's own record of a held stock's stored closes, taken
# before the ex-date (the evidence that decides every ratio, small ones too)
# ---------------------------------------------------------------------------
COPY_DEPTH = 520            # bars (the 2-year frame the exit pass reads)
COPY_AHEAD_DAYS = 14        # calendar days before the ex-date the copy starts


def update_copy(copy: Optional[dict], ticker: str, ex_date: str, ratio: float,
                frame: Optional[pd.DataFrame], marks: Optional[dict] = None, since: str = ""):
    """Add the stored closes dated before the ex-date (and from `since`, the
    latest earlier action's ex-date) to the copy. A day already copied keeps
    its FIRST value; a later value about one ratio below it means the provider
    re-based early (journaled once). Each new day is labelled by its OWN
    evidence (review of 15 Dec: one label was written on all 520 days): its
    overlap with the copy or a mark of the holding, else - for ratios a step
    can show - the stretch it shares with such a day, else 'raw' (the days
    before an ex-date), unless an early re-base was seen and nothing tells
    the day's basis: then it is left out. Returns (copy, events)."""
    events = []
    if frame is None or len(frame) == 0 or not ratio or ratio <= 0 or ratio == 1:
        return copy, events
    r = float(ratio)
    lr = math.log(r)
    days = _days(frame)
    close = frame["Close"].to_numpy(dtype=float)
    keep = days < ex_date
    if since:
        keep &= days >= since
    days, close = days[keep][-COPY_DEPTH:], close[keep][-COPY_DEPTH:]
    if not len(days):
        return copy, events
    cp = dict(copy or {})
    closes = {d: list(v)[:2] for d, v in (cp.get("closes") or {}).items()}
    first = not closes
    verdict = {}
    overlap_adj = False
    for d, c in zip(days, close):
        if c <= 0 or d not in closes:
            continue
        p, label = closes[d]
        raw = float(p) * (r if label == "adj" else 1.0)
        tol = _tol("source", c)
        if abs(math.log(c / raw)) <= tol:
            verdict[d] = "raw"
        elif abs(math.log(c * r / raw)) <= tol:
            verdict[d] = "adj"
            overlap_adj = True
    if marks and abs(lr) > 2 * MARK_TOL:
        for d, c in zip(days, close):
            try:
                m = float(marks.get(d)) if marks.get(d) else None
            except (TypeError, ValueError):
                m = None
            if not m or c <= 0 or d in verdict:
                continue
            if abs(math.log(c / m)) <= MARK_TOL:
                verdict[d] = "raw"
            elif abs(math.log(c * r / m)) <= MARK_TOL:
                verdict[d] = "adj"
    any_adj = "adj" in verdict.values()
    label_of = {}
    if detectable(r):
        seam = _seams(close, lr)
        run_id = np.cumsum(seam != 0)
        for rid in np.unique(run_id):
            idx = np.flatnonzero(run_id == rid)
            vals = {verdict[days[i]] for i in idx if days[i] in verdict}
            if len(vals) == 1:
                lab = vals.pop()
            elif len(vals) > 1 or any_adj:
                # conflicting, or nothing tells this stretch's basis while an
                # early re-base was seen (critic, review round 2: labelled
                # 'raw', a real ratio-sized fall was divided away): left out
                continue
            else:
                lab = "raw"
            for i in idx:
                label_of[days[i]] = lab
    else:
        for d in days:
            if d in verdict:
                label_of[d] = verdict[d]
            elif not any_adj:
                label_of[d] = "raw"
    if overlap_adj and not cp.get("adjusted_early") and not first:
        cp["adjusted_early"] = True
        events.append("adjusted_early")
    added = 0
    for d, c in zip(days, close):
        if d not in closes and c > 0 and d in label_of:
            closes[d] = [round(float(c), 4), label_of[d]]
            added += 1
    if not closes:
        return copy, events
    labels = {v[1] for v in closes.values()}
    basis = cp.get("basis") or ("assumed_raw" if not verdict else
                                ("mixed_verified" if len(labels) > 1 else f"{labels.pop()}_verified"))
    items = sorted(closes.items())[-COPY_DEPTH:]
    cp.update({"ticker": ticker, "ex_date": ex_date, "ratio": r,
               "first": items[0][0], "last": items[-1][0], "basis": basis,
               "closes": dict(items)})
    if first:
        events.append("copied")
    return cp, events


def paused_text(paused) -> str:
    """What a pause stops, in the owner's words (review of 15 Dec: a
    score-only pause was shown as 'score and danger')."""
    p = set(paused or [])
    if p >= {"score", "danger"}:
        return "The score check, the score-tightened trail and the danger alarms are paused for this stock"
    if "score" in p:
        return "The score check and the score-tightened trail are paused for this stock (the danger alarms run)"
    if "danger" in p:
        return "The danger alarms are paused for this stock (the score check runs)"
    return "Nothing it reads is affected"


def resume_text(paused) -> str:
    """What runs again when a pause lifts (review round 2)."""
    p = set(paused or [])
    if p >= {"score", "danger"}:
        return "the score check, the score-tightened trail and the danger alarms run again"
    if "score" in p:
        return "the score check and the score-tightened trail run again"
    if "danger" in p:
        return "the danger alarms run again"
    return "nothing was paused"
