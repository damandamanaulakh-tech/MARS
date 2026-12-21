"""Danger layer — the first of the owner's triggers to touch the money path.

OWNER ORDER 2026-08-11: "danger layer, go with c then auto with B".
  Mode C (first {ALERT_DAYS} days): every danger fire on a HELD stock is
  journaled DANGER_ALERT + pushed to the phone with exactly what auto mode
  WOULD have done. No position is touched.
  Mode B (automatic after the alert window): per-stock defence only —
    1 danger trigger fired on a held name  -> stop tightens to
      current price x (1 {TIGHTEN_PCT:+.1%}), never loosened;
    2+ fired                               -> exit HALF the position at the
      live price (full close if qty == 1).
  The layer NEVER opens, sizes, or blocks a new position — sell side only,
  the owner's own F-006 rule.

EVIDENCE (why exactly these triggers): the BT01-BT08 calibration. Only
triggers tagged VERIFIED on a FALL/COLLAPSE side qualify, and the list is
loaded from the committed calibration CSVs at import so the money path can
never drift from the evidence files (guard-tested). Two sources now feed it:

  1. OHLCV tripwires — research/bt_calibration/run_2026-08-09_strict15/,
     VERIFIED at the STRICT labels (+/-15%): 10 triggers, lifts 1.6-4.1x,
     leads 1-9 days.
  2. PANEL-FED tripwires — research/bt_calibration_external/run_2026-08-13/,
     added on owner order 2026-08-13 "wire 0095 and 0094 both": Index Risk
     Overlay (lift 2.28) and Sector Contagion Count (1.55).

*** THE TWO EVIDENCE BARS ARE NOT THE SAME AND THE DIFFERENCE IS DELIBERATELY
VISIBLE. *** The 10 OHLCV tripwires cleared VERIFIED at STRICT labels
(+/-15% moves). The external run was only ever produced at the MAIN labels
(+/-10%), so the two panel-fed tripwires cleared the LOWER bar. Each entry
carries its `labels` field, `describe()` prints it, and a guard test asserts
the field exists — so nobody, including a future session, can mistake a
main-label verdict for a strict-label one. Re-running the external
calibration at strict labels would settle it; until then this is stated, not
smoothed over.

Boundary: this module may import trading.triggers and trading.external_panels
(to reuse the exact production trigger functions and panels), but consults NO
entry gate of any kind — guard-tested by source inspection here and in
engine.py. engine.py reaches the panels ONLY through this module.
"""
from __future__ import annotations

import csv
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from trading.triggers import _Ctx, TRIGGERS, _MIN_BARS, _MIN_BARS_DEFAULT
from trading import decision_evidence as de

log = logging.getLogger(__name__)

ALERT_DAYS = 7                 # mode C duration before auto (owner order)
TIGHTEN_PCT = -0.025           # mode B: stop tightens to -2.5% off current
_ROOT = Path(__file__).resolve().parents[1]
_STRICT_CSV = (_ROOT / "research" / "bt_calibration" /
               "run_2026-08-09_strict15" / "trigger_calibration.csv")
_EXTERNAL_CSV = (_ROOT / "research" / "bt_calibration_external" /
                 "run_2026-08-13" / "external_trigger_calibration.csv")
_DANGER_SIDES = ("FALL", "COLLAPSE")

# Panel-fed tripwires the owner ordered wired (2026-08-13). Naming them here
# keeps the admission explicit: a future external run cannot silently promote
# a new trigger into the money path just by scoring well.
_EXTERNAL_ALLOWED = ("T12W_0095", "T12W_0094")


def _read_verified(path: Path, labels: str, needs_panels: bool,
                   allow: Optional[tuple[str, ...]] = None) -> dict[str, dict]:
    """VERIFIED danger-side rows from one committed calibration CSV.

    `allow` restricts admission to explicitly ordered ids, so a future run
    cannot promote a trigger into the money path on its own.
    Missing file -> nothing from that source, logged, layer degrades quietly
    to whatever the other source provides.
    """
    out: dict[str, dict] = {}
    try:
        with open(path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row["proof_tag"] != "VERIFIED":
                    continue
                if row["side"] not in _DANGER_SIDES:
                    continue
                if allow is not None and row["trigger_id"] not in allow:
                    continue
                out[row["trigger_id"]] = {
                    "name": row["name"], "side": row["side"],
                    "lift": float(row["lift"]),
                    "lead": (float(row["median_lead_days"])
                             if row["median_lead_days"] else None),
                    "labels": labels,
                    "needs_panels": needs_panels,
                }
    except OSError:
        log.error("danger layer: calibration CSV missing (%s)", path.name)
    return out


def _load_verified() -> dict[str, dict]:
    out = _read_verified(_STRICT_CSV, "strict +/-15%", needs_panels=False)
    if not out:
        log.error("danger layer: strict calibration CSV missing — OHLCV "
                  "tripwires inert")
    out.update(_read_verified(_EXTERNAL_CSV, "main +/-10%", needs_panels=True,
                              allow=_EXTERNAL_ALLOWED))
    return out


VERIFIED: dict[str, dict] = _load_verified()
_FNS = {t.id: t.fn for t in TRIGGERS if t.id in VERIFIED and t.fn is not None}
#: panel-fed tripwires: id -> ext_fn, evaluated only when panels are supplied
_EXT_FNS = {t.id: t.ext_fn for t in TRIGGERS
            if t.id in VERIFIED and t.ext_fn is not None}
PANEL_FED = tuple(sorted(_EXT_FNS))


@dataclass
class DangerReading:
    ticker: str
    fired: list[str]                    # trigger ids
    names: list[str]                    # human names for the journal/push
    action: str                         # ALERT | TIGHTEN | EXIT_HALF | NONE


def _verdict(result):
    """A tripwire's answer, read by VALUE rather than by identity (XR-060).

    Eight of the ten price tripwires return `numpy.bool`, which is never
    `True` by identity, so `result is True` threw their fires away. Under
    NumPy 2 that type is named "bool" and prints as "True", which is why the
    fault survived every reading of this file.

    Only the two boolean kinds are a verdict. Anything else -- an int, a
    float, a string, an array -- is unknown and abstains, because a stop must
    never tighten on a value nobody meant as an answer.
    """
    if isinstance(result, (bool, np.bool_)):
        return bool(result)
    return None


def evaluate_stock(df: pd.DataFrame, ext=None) -> list[str]:
    """Which VERIFIED danger triggers fire on this stock's daily history.

    Insufficient bars for a trigger -> that trigger abstains (None), never a
    guessed fire. `ext` is an external_panels.StockExternals; without it the
    panel-fed tripwires simply do not run, so the layer degrades to the 10
    OHLCV ones rather than inventing a reading.
    """
    def observed(tid, result, reason=""):
        verdict = _verdict(result)
        de.record("danger:" + tid, verdict, True,
                  state="passed" if verdict is True else "failed" if verdict is False else "unavailable",
                  role="exit_trigger", reason=reason or (VERIFIED.get(tid) or {}).get("name", tid))
    try:
        x = _Ctx(df)
    except (KeyError, ValueError):
        for tid in VERIFIED:
            observed(tid, None, "Unusable daily history")
        return []
    fired = []
    for tid, fn in _FNS.items():
        # XR-060 follow-up: honour each tripwire's own minimum history, the
        # way triggers.evaluate does (triggers.py, _MIN_BARS). This module
        # called the functions directly and relied on them to return None on
        # thin data, which they do not: every danger tripwire needs 70 bars,
        # and engine._danger_pass admits a position with 60. Before the
        # verdict repair that gap was inert because the answers were thrown
        # away; counting them made it live, so a name with 60-69 stored bars
        # would have been half-sold on four answers the registry itself marks
        # not computable. This is what the docstring above always promised.
        need = _MIN_BARS.get(tid, _MIN_BARS_DEFAULT)
        if x.n < need:
            observed(tid, None, f"Needs {need} bars, has {x.n}")
            continue
        try:
            verdict = _verdict(fn(x))
            observed(tid, verdict)
            if verdict:
                fired.append(tid)
        except Exception:                                   # noqa: BLE001
            observed(tid, None, "Trigger evaluation raised")
    for tid, fn in _EXT_FNS.items():
        if ext is None:
            observed(tid, None, "External panel unavailable")
            continue
        try:
            # Live panel checks use the target's SAME completed daily window.
            # OHLCV-only checks above retain their existing policy.
            target = getattr(ext, 'target_frame', None)
            ext_x = _Ctx(target) if target is not None else x
            # The same minimum-history gate as the price loop above, against
            # the frame these two actually score (ext.target_frame, which is
            # not always `x`). Found by the XR-060 review: the gate the repair
            # introduced was applied to the ten price tripwires and not to
            # these two, so a name with 60-69 stored bars could still have its
            # stop tightened on a reading the registry marks not computable.
            # Owner's choice 2026-11-27: 70 bars, the same bar as the other
            # ten, so the danger layer has ONE minimum rather than two.
            need = _MIN_BARS.get(tid, _MIN_BARS_DEFAULT)
            if ext_x.n < need:
                observed(tid, None, f"Needs {need} bars, has {ext_x.n}")
                continue
            verdict = _verdict(fn(ext_x, ext, {}, {}))
            evidence = getattr(ext, 'context', {})
            observed(tid, verdict, str(evidence.get('peer_reason' if tid == 'T12W_0094' else 'index_reason', '')))
            if verdict:
                fired.append(tid)
        except Exception:                                   # noqa: BLE001
            observed(tid, None, "External trigger evaluation raised")
    return fired


def externals_for(tickers: list[str], history=None, now=None):
    """Panels for the held book: peer/sector + index ONLY.

    Deliberately excludes delivery, F&O and deals — this runs inside
    engine.refresh and streaming the 3.5M-row delivery file there would be
    unacceptable. Returns None on any failure, which makes the panel-fed
    tripwires abstain rather than guess. The engine reaches the panels only
    through this function.
    """
    if not _EXT_FNS or not tickers:
        return None
    if history is not None:
        return _live_externals(tickers, history, now)
    try:
        from trading import external_panels
        ps = external_panels.panel_set(tickers, sources=("panel", "index"))
        return {t: ps.externals_at(t) for t in tickers}
    except Exception as e:                                  # noqa: BLE001
        log.warning("danger layer: panels unavailable (%s) — panel-fed "
                    "tripwires abstain this run", e)
        return None


def _live_externals(tickers, history, now):
    """Current stored inputs, exact completed dates, full fixed peer basket.

    The calibrated peer definition and 20-session formula stay unchanged.
    Every original peer must have a verified matching official industry and
    every bar. Partial denominators and July's bundled file cannot fire exits.
    No network and no delivery/F&O/deal panels are read on this live path.
    """
    from . import market_context as mc, sector_identity as si
    from . import data, data_refresh, external_panels as ep
    from .history_store import records_to_df
    from .quote_evidence import utc
    now = utc(now)
    mapping = ep._sector_map()
    needed = {p for t in tickers for p, sec in mapping.items() if sec == mapping.get(t)}
    docs = {}
    reader = data.history_store()
    if reader:
        try:
            docs = reader(sorted(needed), 90) or {}
        except Exception:
            pass
    frames = {}
    for t, doc in docs.items():
        try:
            frame = records_to_df(doc)
            if frame is not None:
                frame.attrs.update(interval='1d', source='ohlcv_store')
                frames[t] = frame
        except (ValueError, TypeError, KeyError):
            pass
    frames.update(history)
    snapshot = si.snapshot()
    from .universe_refresh import read_existing, default_universe_path
    master = read_existing(default_universe_path())
    identities = {t: si.resolve(t, snapshot, now, instrument_isin=(master.get(t) or {}).get('isin'))
                  for t in needed | set(tickers)}
    rows = data_refresh.stored_index_rows()
    index = pd.DataFrame({'Close': [r.get('nifty_close') for r in rows]},
                         index=pd.to_datetime([r.get('date') for r in rows], errors='coerce'))
    index.attrs.update(interval='1d', source='stored_upstox_index_daily')
    idx, idx_info = mc.completed(index, now)
    grid = mc.daily_grid(now, 21)
    out = {}
    for t in tickers:
        sx = ep.StockExternals(ticker=t)
        context = {'at': now.isoformat(), 'interval': '1d', 'source': 'current_stores',
                   'peer_reason': 'target_history_unavailable', 'index_reason': 'target_history_unavailable',
                   'expected_peers': 0, 'covered_peers': 0, 'missing_peers': [],
                   'target_identity': identities.get(t),
                   'start': grid[0].isoformat() if len(grid) else None,
                   'end': grid[-1].isoformat() if len(grid) else None}
        sx.context = context
        out[t] = sx
        stock, sd = mc.completed(history.get(t), now)
        # Review of S41 (21 Dec): name the real cause, which the Ocean buy
        # reason and the held book's danger record both print. A short grid
        # means the NSE session calendar for that year is not in the app
        # (from 1 Jan 2027 until NSE publishes its 2027 holiday list).
        if len(grid) != 21:
            context.update(peer_reason='session_calendar_unverified',
                           index_reason='session_calendar_unverified')
            continue
        if not grid.isin(stock.index).all():
            why = (sd.get('reason') if sd.get('status') != 'ready' else None) or 'target_sessions_missing'
            context.update(peer_reason=why, index_reason=why)
            continue
        day = grid[-1].tz_convert(mc.ib.IST).date().isoformat()
        sx.asof = day
        frame = history[t]
        dates = {v.tz_convert(mc.ib.IST).date() for v in stock.index}
        sx.target_frame = frame.loc[[pd.Timestamp(v).date() in dates for v in frame.index]]
        required = ['Open', 'High', 'Low', 'Close', 'Volume']
        if not set(required).issubset(sx.target_frame.columns) or len(sx.target_frame) < 22:
            context.update(peer_reason='target_ohlcv_incomplete', index_reason='target_ohlcv_incomplete')
            continue
        import numpy as np
        target_values = sx.target_frame[required].tail(22).to_numpy(dtype=float)
        if not np.isfinite(target_values).all() or (target_values[:, :4] <= 0).any():
            context.update(peer_reason='target_ohlcv_invalid', index_reason='target_ohlcv_invalid')
            continue
        if idx_info['status'] == 'ready' and grid.isin(idx.index).all():
            sx.index_close = idx.loc[grid].to_numpy(dtype=float)
            sx.index_asof = day
            context['index_reason'] = 'same_completed_21_sessions'
        else:
            context['index_reason'] = 'missing_exact_index_window'
        own = identities[t]
        peers = sorted(p for p in needed if p != t and mapping.get(p) == mapping.get(t))
        context['expected_peers'] = len(peers)
        if own['status'] != 'verified' or not peers:
            context['peer_reason'] = 'unverified_identity_or_no_calibrated_peers'
            continue
        breaks = 0
        for p in peers:
            ident = identities[p]
            close, _ = mc.completed(frames.get(p), now)
            valid = (ident['status'] == 'verified' and ident['industry'] == own['industry']
                     and grid.isin(close.index).all())
            if not valid:
                context['missing_peers'].append(p)
                continue
            context['covered_peers'] += 1
            values = close.loc[grid]
            breaks += int(values.iloc[-1] <= values.iloc[:-1].min())
        if context['covered_peers'] == len(peers):
            sx.sector, sx.peers, sx.peer_break_20d_low = mapping[t], len(peers), breaks
            context['peer_reason'] = 'full_fixed_peer_basket_same_completed_21_sessions'
        else:
            context['peer_reason'] = 'incomplete_or_unverified_peer_basket'
    return out


def plan(ticker: str, fired: list[str], auto: bool) -> DangerReading:
    names = [VERIFIED[t]["name"] for t in fired]
    if not fired:
        action = "NONE"
    elif not auto:
        action = "ALERT"
    elif len(fired) >= 2:
        action = "EXIT_HALF"
    else:
        action = "TIGHTEN"
    return DangerReading(ticker=ticker, fired=fired, names=names, action=action)


def auto_mode_active(alerts_start_iso: str, today_iso: str) -> bool:
    """Mode C for ALERT_DAYS calendar days from first activation, then B."""
    if not alerts_start_iso:
        return False
    try:
        from datetime import date
        start = date.fromisoformat(alerts_start_iso[:10])
        today = date.fromisoformat(today_iso[:10])
        return (today - start).days >= ALERT_DAYS
    except ValueError:
        return False


def describe(reading: DangerReading, auto: bool,
             leash_pct: float | None = None) -> str:
    """`leash_pct` is the stop width the caller ACTUALLY applied, as a positive
    fraction. Since 2026-09-16 the engine floors the leash at the owner's own
    stop width (TIGHTEN_PCT is an assumed -2.5%; their stop is -5%), so a
    message hardcoding TIGHTEN_PCT would name a stop that was never set — the
    lying-screen class. Omitted (research//triggers callers) = the module's
    own number."""
    used = abs(float(leash_pct)) if leash_pct else abs(TIGHTEN_PCT)
    return _describe(reading, auto, used)


def _describe(reading: DangerReading, auto: bool, used: float) -> str:
    # The label basis rides in every message: the panel-fed tripwires cleared
    # the main +/-10% bar, the OHLCV ones the strict +/-15% bar.
    what = ", ".join(f"{n} (lift {VERIFIED[t]['lift']}x, leads "
                     f"{VERIFIED[t]['lead']:.0f}d, {VERIFIED[t]['labels']})"
                     for t, n in zip(reading.fired, reading.names))
    if reading.action == "ALERT":
        would = ("EXIT HALF" if len(reading.fired) >= 2
                 else f"tighten stop to -{used:.1%} off price")
        return (f"DANGER (alert week): {what} fired on {reading.ticker}. "
                f"Auto mode would {would}. No action taken yet.")
    if reading.action == "TIGHTEN":
        return (f"DANGER: {what} fired on {reading.ticker} — stop tightened "
                f"to -{used:.1%} off the live price (calibrated "
                "tripwire, sell-side only).")
    if reading.action == "EXIT_HALF":
        return (f"DANGER: {len(reading.fired)} verified tripwires fired on "
                f"{reading.ticker} ({what}) — exiting half.")
    return ""
