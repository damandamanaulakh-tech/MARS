"""Row S22 (EXR-04, audit U12; owner S7 "stored history is adjusted with the
company's own ratio"; owner 15 Dec "Also rewrite stored history"): one share
basis inside a held stock's stored daily history.

After a real split/bonus, Upstox can serve the first post-split day while its
older days are still on the old share price, never adjust at all (VRLLOG 2025),
or adjust only part of a series (DHARAN, FISCHER, MONEYBOXX, SUMEETINDS) - all
measured on public candles 15 Dec 2026. The merged stored chart then shows a
fake one-day crash, and the score check / danger tripwires sold on it. These
tests pin the pure rule (trading/history_basis.py): which stored days are on
the old basis (same-day evidence first), restating them with the company's
ratio, never dividing a day twice, pausing when it cannot tell, and leaving a
real crash after the ex-date visible.
"""
from __future__ import annotations

import math
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from trading import history_basis as hb
from trading.paper import PaperPosition

T = "2026-12-14"                      # ex-date (a Monday)
KEY = "BLSE|" + T


def _clean(n=520, end="2026-12-16", seed=0, p0=300.0):
    """A new-basis (fully adjusted) daily frame ending two sessions after T."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(end=end, periods=n)
    c = p0 * np.exp(np.cumsum(rng.normal(0, 0.015, n)))
    o = c * (1 + rng.normal(0, 0.004, n))
    h, l = np.maximum(o, c) * 1.01, np.minimum(o, c) * 0.99
    v = rng.integers(100_000, 500_000, n).astype(float)
    return pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c, "Volume": v}, index=idx).astype("float32")


def _raw(clean, r, rows=None, before=T):
    """Put rows (default: every day before `before`) back on the OLD basis."""
    out = clean.copy()
    mask = (out.index < pd.Timestamp(before)) if rows is None else np.isin(np.arange(len(out)), rows)
    out.loc[mask, ["Open", "High", "Low", "Close"]] *= r
    out.loc[mask, "Volume"] /= r
    return out


def _copy(raw_frame, depth=400, before=T, label="raw"):
    pre = raw_frame.index < pd.Timestamp(before)
    return {d.strftime("%Y-%m-%d"): (float(raw_frame.loc[d, "Close"]), label)
            for d in raw_frame.index[pre][-depth:]}


def _act(r=2.0, refs=(), **kw):
    return hb.Action(KEY, T, r, refs=list(refs), **kw)


def _err(a, b):
    return float(np.max(np.abs(np.log(a["Close"].to_numpy(float) / b["Close"].to_numpy(float)))))


# ------------------------------------------------------------------ shapes --
def test_u12_raw_days_before_the_split_are_restated_with_the_company_ratio():
    clean = _clean()
    out = hb.classify(_raw(clean, 2.0), [_act(2.0)])
    assert out.actions[0]["state"] == "restated" and out.changed
    assert _err(out.frame, clean) < 1e-5
    assert out.paused(hb.WINDOW_MOMENTUM) == {"score": None, "danger": None}


def test_the_same_with_the_apps_own_copy_as_evidence():
    clean = _clean()
    raw = _raw(clean, 2.0)
    out = hb.classify(raw, [_act(2.0, [hb.Ref("copy", _copy(raw))])])
    assert out.actions[0]["evidence"]["copy"] == 400 and _err(out.frame, clean) < 1e-5


def test_history_upstox_already_adjusted_is_never_divided_twice():
    clean = _clean()
    raw_copy = _copy(_raw(clean, 2.0))
    for refs in ([], [hb.Ref("copy", raw_copy)]):
        out = hb.classify(clean, [_act(2.0, refs)])
        assert not out.changed and out.frame is clean
        assert out.actions[0]["restated"] == 0


def test_a_rebased_year_merged_over_old_days_leaves_no_step():
    """The opposite mixture: the 1-year top-up merged an adjusted window over
    raw older days, a step about a year back. The copy repairs it; without
    evidence the stretch behind the step is undecided and the score pauses -
    a step deep in the old days is never taken as a seam to divide across
    (review of 15 Dec: a real crash of that size was divided away)."""
    clean = _clean()
    pre = np.flatnonzero(clean.index < pd.Timestamp(T))
    mixed = _raw(clean, 2.0, rows=pre[:-250])
    out = hb.classify(mixed, [_act(2.0, [hb.Ref("copy", _copy(_raw(clean, 2.0), depth=520))])])
    assert _err(out.frame, clean) < 1e-5 and out.actions[0]["restated"] == len(pre) - 250
    out = hb.classify(mixed, [_act(2.0)])
    assert out.actions[0]["state"] == "undecided" and not out.changed
    assert out.paused(hb.WINDOW_MOMENTUM) == {"score": "no_evidence", "danger": None}


def test_an_upstox_patch_of_raw_days_inside_an_adjusted_stretch():
    """DHARAN (r 2, ex 2025-04-04): three raw days inside adjusted ones. The
    copy restates exactly those three; with no evidence they pause."""
    clean = _clean()
    pre = np.flatnonzero(clean.index < pd.Timestamp(T))
    patched = _raw(clean, 2.0, rows=pre[-30:-27])
    out = hb.classify(patched, [_act(2.0, [hb.Ref("copy", _copy(_raw(clean, 2.0)))])])
    assert out.actions[0]["restated"] == 3 and _err(out.frame, clean) < 1e-5
    out = hb.classify(patched, [_act(2.0)])
    assert out.actions[0]["state"] == "undecided" and out.paused(hb.WINDOW_MOMENTUM)["danger"]


def test_a_copy_taken_after_an_early_rebase_is_never_divided_twice():
    clean = _clean()
    adj_copy = _copy(clean, label="adj")          # copied after Upstox re-based early
    out = hb.classify(clean, [_act(2.0, [hb.Ref("copy", adj_copy)])])
    assert not out.changed
    out = hb.classify(_raw(clean, 2.0), [_act(2.0, [hb.Ref("copy", adj_copy)])])
    assert _err(out.frame, clean) < 1e-5


def test_volume_is_multiplied_and_prices_divided_on_restated_days_only():
    clean = _clean()
    raw = _raw(clean, 2.0)
    out = hb.classify(raw, [_act(2.0)]).frame
    pre = clean.index < pd.Timestamp(T)
    assert np.allclose(out["Volume"][pre], raw["Volume"][pre] * 2.0)
    assert np.allclose(out["High"][pre], raw["High"][pre] / 2.0, rtol=1e-6)
    assert (out[~pre].to_numpy() == raw[~pre].to_numpy()).all()


def test_idempotent():
    clean = _clean()
    once = hb.classify(_raw(clean, 2.0), [_act(2.0)]).frame
    twice = hb.classify(once, [_act(2.0)])
    assert not twice.changed and twice.frame is once


def test_days_on_or_after_the_ex_date_never_change_and_a_real_crash_stays_visible():
    clean = _clean()
    crash = clean.copy()
    crash.iloc[-1, :4] *= 0.5                     # a real -50% day after the split
    out = hb.classify(_raw(crash, 2.0), [_act(2.0)])
    post = crash.index >= pd.Timestamp(T)
    assert (out.frame[post].to_numpy() == crash[post].to_numpy()).all()
    assert _err(out.frame, crash) < 1e-5
    real = float(crash["Close"].iloc[-1] / crash["Close"].iloc[-2])
    assert real < 0.55
    assert out.frame["Close"].iloc[-1] / out.frame["Close"].iloc[-2] == pytest.approx(real, rel=1e-5)


# ------------------------------------------------------- small ratios ---
def test_a_small_bonus_is_decided_by_the_copy_and_paused_without_it():
    clean = _clean()
    raw = _raw(clean, 1.1)
    out = hb.classify(raw, [_act(1.1, [hb.Ref("copy", _copy(raw, depth=520))])])
    assert out.actions[0]["state"] == "restated" and _err(out.frame, clean) < 1e-5
    out = hb.classify(raw, [_act(1.1)])
    assert out.actions[0]["state"] == "undecided" and out.actions[0]["reason"] == "ratio_too_small"
    assert not out.changed
    assert out.paused(hb.WINDOW_MOMENTUM) == {"score": "ratio_too_small", "danger": "ratio_too_small"}


def test_a_small_bonus_seen_only_by_a_few_marks_still_pauses():
    clean = _clean()
    raw = _raw(clean, 1.1)
    marks = {d: (p, "raw") for d, (p, _) in list(_copy(raw).items())[-5:]}
    out = hb.classify(raw, [_act(1.1, [hb.Ref("marks", marks, "mark")])])
    assert out.actions[0]["evidence"] == {"marks": 5}
    assert out.actions[0]["state"] == "undecided" and out.paused(hb.WINDOW_MOMENTUM)["danger"]


def test_ratios_the_step_cannot_tell_need_evidence_and_others_are_read_at_the_ex_date():
    clean = _clean()
    assert hb.classify(_raw(clean, 1.5), [_act(1.5)]).actions[0]["state"] == "restated"
    out = hb.classify(_raw(clean, 1.2), [_act(1.2)])
    assert out.actions[0]["state"] == "undecided"


def test_a_late_first_day_after_the_ex_date_is_not_read_as_a_step():
    """The first post-ex bar 8 days late with a real +12% drift in between: the
    step is no longer ratio-sized and must not join the old days to the new
    basis (it used to leave the fake step in place with nothing paused)."""
    clean = _clean(end="2026-12-24")
    clean = clean[(clean.index < pd.Timestamp(T)) | (clean.index >= pd.Timestamp("2026-12-22"))].copy()
    clean.loc[clean.index >= pd.Timestamp("2026-12-22"), ["Open", "High", "Low", "Close"]] *= 1.12
    raw = _raw(clean, 2.0)
    out = hb.classify(raw, [_act(2.0)])
    assert out.actions[0]["state"] == "undecided" and out.paused(hb.WINDOW_MOMENTUM)["danger"]
    out = hb.classify(raw, [_act(2.0, [hb.Ref("copy", _copy(raw, depth=520))])])
    assert out.actions[0]["state"] == "restated"


# ---------------------------------------------------- disagreement ---
def test_the_copy_and_a_mark_disagreeing_on_a_day_decides_nothing_for_it():
    clean = _clean()
    raw = _raw(clean, 1.1)
    copy = _copy(raw, depth=520)
    d = sorted(copy)[-1]
    marks = {d: (copy[d][0] * 1.1, "raw")}         # says the stored day is already adjusted
    out = hb.classify(raw, [_act(1.1, [hb.Ref("copy", copy), hb.Ref("marks", marks, "mark")])])
    assert out.actions[0]["state"] == "undecided" and out.actions[0]["reason"] == "evidence_conflict"


def test_old_days_said_raw_that_run_straight_into_the_days_after_the_ex_date():
    """The days after the ex-date still trade on the old price (not carried
    out in the stored days): no division, paused."""
    clean = _clean()
    raw_all = clean * 2.0                         # every day on the old basis
    raw_all["Volume"] = clean["Volume"]
    out = hb.classify(raw_all, [_act(2.0, [hb.Ref("copy", _copy(raw_all))])])
    assert not out.changed
    assert out.actions[0]["reason"] == "not_seen_at_open"
    # without the day-before close the step itself says the same
    out = hb.classify(raw_all, [_act(2.0, [hb.Ref("copy", dict(list(_copy(raw_all).items())[:-1]))])])
    assert not out.changed and out.actions[0]["reason"] == "boundary_inconsistent"


def test_an_undecided_day_outside_the_danger_window_pauses_the_score_only():
    clean = _clean(n=520)
    pre = np.flatnonzero(clean.index < pd.Timestamp(T))
    raw = _raw(clean, 1.1, rows=pre[:-100])        # old raw days 100+ sessions back
    copy = {d: v for d, v in _copy(raw, depth=520).items() if d >= clean.index[pre[-100]].strftime("%Y-%m-%d")}
    out = hb.classify(raw, [_act(1.1, [hb.Ref("copy", copy)])])
    assert out.paused(hb.WINDOW_MOMENTUM) == {"score": "no_evidence", "danger": None}
    assert out.paused(hb.WINDOW_COMPOSITE) == {"score": None, "danger": None}


# -------------------------------------------------- several actions ---
def test_two_actions_in_one_frame_restate_cumulatively():
    clean = _clean()
    t1, t2 = "2026-06-15", T
    raw = _raw(clean, 5.0, before=t2)
    raw = _raw(raw, 2.0, before=t1)
    a1 = hb.Action("BLSE|" + t1, t1, 2.0)
    a2 = hb.Action(KEY, t2, 5.0)
    out = hb.classify(raw, [a1, a2])
    assert _err(out.frame, clean) < 1e-5


def test_an_action_not_carried_out_puts_rebased_days_back_on_the_old_price():
    """A row the market did not carry out (S20 expired) that Upstox re-based
    anyway: the copy shows the stored days are one ratio low - restored."""
    clean = _clean()
    raw_truth = clean * 1.0
    rebased = _raw(raw_truth, 1 / 2.0)              # Upstox divided the old days by 2
    a = hb.Action(KEY, T, 2.0, carried=False, refs=[hb.Ref("copy", _copy(raw_truth))])
    out = hb.classify(rebased, [a])
    assert _err(out.frame, raw_truth) < 1e-5
    quiet = hb.classify(raw_truth, [hb.Action(KEY, T, 2.0, carried=False)])
    assert not quiet.changed and quiet.actions[0]["state"] == "consistent"


def test_a_late_executed_split_divides_the_old_days_after_the_row_date():
    """Critic hole 1: the row said Monday, the market executed on Wednesday
    (S20: unconfirmed Mon/Tue, confirmed Wed). Mon and Tue are old-basis days
    too - not 'untouched after the ex-date' (that was a fake rally + U12)."""
    clean = _clean(end="2026-12-17")
    wed = "2026-12-16"
    raw = _raw(clean, 2.0, before=wed)
    a = hb.Action(KEY, T, 2.0, boundary=wed, refs=[hb.Ref("copy", _copy(raw, before=T))])
    out = hb.classify(raw, [a])
    assert _err(out.frame, clean) < 1e-5


def test_a_hold_reason_from_the_records_pauses_only_once_a_post_ex_day_exists():
    clean = _clean()
    a = _act(2.0, hold_reason="action_unresolved")
    out = hb.classify(_raw(clean, 2.0), [a])
    assert out.actions[0]["state"] == "undecided" and out.paused(70)["danger"] == "action_unresolved"
    before = clean[clean.index < pd.Timestamp(T)]
    out = hb.classify(before, [_act(2.0, hold_reason="action_unresolved")])
    assert out.actions[0]["state"] == "consistent" and out.paused(70)["danger"] is None


# --------------------------------------------- tolerance at low prices ---
def test_a_low_priced_stock_rounded_to_the_tick_still_reads_its_basis():
    """DHARAN 1.03 / 2 = 0.515, served 0.52: within the tick tolerance."""
    assert hb._tol("source", 0.52) > math.log(0.52 / 0.515)
    assert hb._tol("source", 500.0) == hb.SAME_SOURCE_TOL


# ---------------------------------------------- the holding's records ---
def _pos(**kw):
    d = dict(ticker="BLSE.NS", qty=200, entry_price=160.0, entry_date=datetime(2026, 12, 1, 4, 0),
             sector="IT", peak_price=165.0, entry_score=70.0, reasoning="fixture",
             stop_price=152.0, target_price=192.0, mode="nifty200_momentum")
    d.update(kw)
    return PaperPosition(**d)


def test_actions_from_the_s20_records():
    pos = _pos()
    pos.ca_applied = [KEY]
    pos.ca_pending = {KEY: {"state": "applied", "ratio": 2.0, "ex_date": T, "check": "confirmed",
                            "applied_day": T, "ref_price": 320.0, "ref_day": "2026-12-11",
                            "old_marks": {"2026-12-10": 318.0, "2026-12-11": 320.0}}}
    a, = hb.actions_for_position(pos, [], {})
    assert (a.ratio, a.boundary, a.carried, a.hold_reason) == (2.0, T, True, None)
    marks = next(r for r in a.refs if r.name == "marks")
    assert marks.closes == {"2026-12-10": (318.0, "raw"), "2026-12-11": (320.0, "raw")}


def test_a_late_confirmed_action_draws_its_boundary_on_the_day_it_was_applied():
    """Only when the record shows trading on the old basis after the ex-date
    (S20 'unconfirmed'); an action the app applied late because it was down
    keeps the ex-date (review of 15 Dec: the stretch in between paused for
    nothing)."""
    pos = _pos()
    pos.ca_applied = [KEY]
    pos.ca_pending = {KEY: {"state": "applied", "ratio": 2.0, "ex_date": T, "check": "confirmed",
                            "applied_day": "2026-12-16", "first_unconfirmed": "2026-12-14T04:00:00"}}
    a, = hb.actions_for_position(pos, [], {})
    assert a.boundary == "2026-12-16"
    pos.ca_pending[KEY].pop("first_unconfirmed")
    a, = hb.actions_for_position(pos, [], {})
    assert a.boundary == T


@pytest.mark.parametrize("rec,expect", [
    ({"state": "waiting"}, "action_unresolved"),
    ({"state": "unconfirmed"}, "action_unresolved"),
    ({"state": "applied", "check": "not_decisive", "suspect_at": "x"}, "action_looks_not_carried_out"),
])
def test_records_that_pause(rec, expect):
    pos = _pos()
    pos.ca_pending = {KEY: {"ratio": 2.0, "ex_date": T, **rec}}
    a, = hb.actions_for_position(pos, [], {})
    assert a.hold_reason == expect


def test_an_action_not_carried_out_is_an_old_basis_target():
    pos = _pos()
    pos.ca_pending = {KEY: {"ratio": 2.0, "ex_date": T, "state": "expired"}}
    a, = hb.actions_for_position(pos, [], {})
    assert a.carried is False


def test_a_legacy_apply_takes_its_ratio_from_what_was_applied_first():
    pos = _pos()
    pos.ca_applied = [KEY]
    pos.trade_evidence = {"amendments": [{"reason": "CORPORATE_ACTION",
                                          "details": {"ex_date": T, "ratio": 2.0}}]}
    rows = [{"symbol": "BLSE", "ex_date": T, "kind": "bonus", "ratio": 3.0}]
    a, = hb.actions_for_position(pos, rows, {})
    assert a.ratio == 2.0 and a.hold_reason is None
    pos.trade_evidence = {}
    a, = hb.actions_for_position(pos, rows, {})
    assert a.ratio == 3.0
    a, = hb.actions_for_position(pos, rows + [{"symbol": "BLSE", "ex_date": T, "kind": "split", "ratio": 2.0}], {})
    assert a.hold_reason == "ratio_unknown"


def test_a_holding_bought_after_the_ex_date_is_judged_but_never_paused():
    pos = _pos(entry_date=datetime(2026, 12, 15, 4, 0))
    rows = [{"symbol": "BLSE", "ex_date": T, "kind": "bonus", "ratio": 1.1}]
    a, = hb.actions_for_position(pos, rows, {})
    assert a.hold_if_unknown is False
    out = hb.classify(_raw(_clean(), 1.1), [a])
    assert out.paused(hb.WINDOW_MOMENTUM) == {"score": None, "danger": None}
    b, = hb.actions_for_position(pos, [{"symbol": "BLSE", "ex_date": T, "kind": "bonus", "ratio": 2.0}], {})
    assert hb.classify(_raw(_clean(), 2.0), [b]).actions[0]["state"] == "restated"


def test_a_row_the_holding_should_have_absorbed_is_not_this_rule():
    """Bought before the ex-date but never restated (audit U2): no action."""
    pos = _pos()
    assert hb.actions_for_position(pos, [{"symbol": "BLSE", "ex_date": T, "kind": "bonus", "ratio": 2.0}], {}) == []


# ---------------------------------------------------- the pre-ex copy ---
def test_update_copy_keeps_the_first_value_and_notices_an_early_rebase():
    clean = _clean(end="2026-12-10")
    raw = clean * 2.0
    cp, ev = hb.update_copy(None, "BLSE.NS", T, 2.0, raw)
    assert ev == ["copied"] and cp["basis"] == "assumed_raw" and len(cp["closes"]) == hb.COPY_DEPTH
    assert all(v[1] == "raw" for v in cp["closes"].values())
    later = _clean(end="2026-12-11")              # Upstox re-based the next evening
    cp2, ev2 = hb.update_copy(cp, "BLSE.NS", T, 2.0, later)
    assert ev2 == ["adjusted_early"] and cp2["adjusted_early"]
    d_old = sorted(cp["closes"])[-1]
    assert cp2["closes"][d_old] == cp["closes"][d_old]          # first value kept
    d_new = sorted(cp2["closes"])[-1]
    assert d_new > d_old and cp2["closes"][d_new][1] == "adj"


def test_update_copy_never_takes_a_day_on_or_after_the_ex_date():
    cp, _ = hb.update_copy(None, "BLSE.NS", T, 2.0, _clean())
    assert max(cp["closes"]) < T


def test_update_copy_reads_its_first_basis_from_the_marks():
    clean = _clean(end="2026-12-10")
    marks = {d.strftime("%Y-%m-%d"): float(clean.loc[d, "Close"]) * 2.0 for d in clean.index[-3:]}
    cp, _ = hb.update_copy(None, "BLSE.NS", T, 2.0, clean, marks=marks)
    assert cp["basis"] == "adj_verified" and all(v[1] == "adj" for v in cp["closes"].values())


# ------------------------------------------------------ the doc stamp ---
def test_stamp_for_records_the_decided_range():
    clean = _clean()
    out = hb.classify(_raw(clean, 2.0), [_act(2.0)], cross_seam=False)
    st = hb.stamp_for(out, "now")
    # same-day evidence only: no copy, so the old days are not decided for a write
    assert "from" not in st["keys"][KEY]
    raw = _raw(clean, 2.0)
    out = hb.classify(raw, [_act(2.0, [hb.Ref("copy", _copy(raw, depth=520))])], cross_seam=False)
    st = hb.stamp_for(out, "now")
    assert st["keys"][KEY]["state"] == "restated" and st["keys"][KEY]["from"] == clean.index[0].strftime("%Y-%m-%d")


def test_stamp_merge_keeps_rows_already_on_the_new_basis():
    clean = _clean()
    stamp = {"keys": {KEY: {"ratio": 2.0, "ex_date": T, "boundary": T, "state": "restated",
                            "from": clean.index[0].strftime("%Y-%m-%d")}}}
    raw_download = _raw(clean, 2.0)                # a raw window over the restated doc
    out, counts = hb.stamp_merge(clean, stamp, raw_download)
    assert _err(out, clean) < 1e-5 and counts["divided"] == int((clean.index < pd.Timestamp(T)).sum())
    same, counts = hb.stamp_merge(clean, stamp, clean.copy())
    assert (counts["divided"], counts["kept"]) == (0, 0) and _err(same, clean) < 1e-9
    odd = clean.copy()
    odd.iloc[5, :4] *= 1.3                         # a revised print: matches neither
    kept, counts = hb.stamp_merge(clean, stamp, odd)
    assert counts["kept"] == 1 and kept.iloc[5]["Close"] == clean.iloc[5]["Close"]


def test_a_stamp_is_evidence_on_the_read_side():
    clean = _clean()
    pos = _pos()
    pos.ca_applied = [KEY]
    pos.ca_pending = {KEY: {"state": "applied", "ratio": 1.1, "ex_date": T, "check": "not_decisive",
                            "applied_day": T}}
    stamp = {"keys": {KEY: {"ratio": 1.1, "ex_date": T, "boundary": T, "state": "restated",
                            "from": clean.index[0].strftime("%Y-%m-%d")}}}
    a, = hb.actions_for_position(pos, [], {}, stamp, list(hb._days(clean)))
    out = hb.classify(clean, [a])
    assert not out.changed and out.actions[0]["state"] == "consistent"
    assert out.paused(hb.WINDOW_MOMENTUM) == {"score": None, "danger": None}


# ------------------------------------------- mutation-check additions ---
def test_the_step_into_the_ex_date_carries_its_own_real_move():
    """The first post-split day also moved +15% for real: the step is no
    longer within the seam band, and only the midpoint test reads it."""
    clean = _clean()
    moved = clean.copy()
    post = moved.index >= pd.Timestamp(T)
    moved.loc[post, ["Open", "High", "Low", "Close"]] *= 1.15
    out = hb.classify(_raw(moved, 2.0), [_act(2.0)])
    assert out.actions[0]["state"] == "restated" and _err(out.frame, moved) < 1e-5


def test_a_stored_day_matching_neither_price_is_a_conflict():
    """A revised print (x1.3) on one copied day: not the copy's basis, not one
    ratio off it - the day is undecided for that reason, not merely unseen."""
    clean = _clean()
    raw = _raw(clean, 1.1)
    copy = _copy(raw, depth=520)
    odd = raw.copy()
    i = len(odd[odd.index < pd.Timestamp(T)]) - 3
    odd.iloc[i, :4] *= 1.3
    out = hb.classify(odd, [_act(1.1, [hb.Ref("copy", copy)])])
    assert out.actions[0]["reason"] == "evidence_conflict" and out.unknown.sum() == 1


def test_a_seamless_history_with_no_post_split_day_yet_pauses_nothing():
    """Applied this morning, no post-split day stored yet, no evidence: one
    seamless stretch is consistent whatever its basis - nothing paused."""
    clean = _clean()
    before = _raw(clean, 2.0)[clean.index < pd.Timestamp(T)]
    out = hb.classify(before, [_act(2.0)])
    assert out.actions[0]["state"] == "consistent" and not out.changed
    assert out.paused(hb.WINDOW_MOMENTUM) == {"score": None, "danger": None}


def test_unknown_days_of_an_action_with_no_record_never_pause_through_another():
    """Two actions: one held across (paused, unknown days far back) and one
    from a row only (bought after it, unknown days recent). The recent days
    must not pause the danger layer under the first action's reason."""
    clean = _clean()
    t_old, t_new = clean.index[-150].strftime("%Y-%m-%d"), T    # old days 150+ sessions back
    pre_old = np.flatnonzero(clean.index < pd.Timestamp(t_old))
    raw = _raw(clean, 1.1, before=t_new)
    raw = _raw(raw, 1.1, rows=pre_old)
    held_across = hb.Action("BLSE|" + t_old, t_old, 1.1)               # no evidence, held
    row_only = hb.Action(KEY, t_new, 1.1, hold_if_unknown=False)       # bought after it
    out = hb.classify(raw, [held_across, row_only])
    assert out.paused(hb.WINDOW_MOMENTUM)["danger"] is None
    assert out.paused(hb.WINDOW_MOMENTUM)["score"] is not None


# ------------------------------------------------ review of 15 Dec ---
def test_a_revised_ex_date_twin_is_that_action_not_a_second_one():
    """rule-3 (HIGH): one real 1:1 bonus listed twice. The applied row plus its
    S20 'duplicate_closed' twin, both with copies, Upstox re-based: the frame
    is left exactly as it is and nothing pauses (it used to double every day)."""
    clean = _clean()
    t1, t2 = T, "2026-12-15"
    pos = _pos()
    k1, k2 = "BLSE|" + t1, "BLSE|" + t2
    pos.ca_applied = [k1]
    pos.ca_pending = {k1: {"state": "applied", "ratio": 2.0, "ex_date": t1, "check": "confirmed", "applied_day": t1},
                      k2: {"state": "duplicate_closed", "ratio": 2.0, "ex_date": t2, "duplicate_of": [k1]}}
    raw = _raw(clean, 2.0)
    copies = {k1: {"closes": {d: [v[0], v[1]] for d, v in _copy(raw).items()}},
              k2: {"closes": {d: [v[0], v[1]] for d, v in _copy(raw, before=t2).items()}}}
    acts = hb.actions_for_position(pos, [], copies)
    assert [a.key for a in acts] == [k1]
    out = hb.classify(clean, acts)
    assert not out.changed and out.paused(hb.WINDOW_MOMENTUM) == {"score": None, "danger": None}


def test_a_real_ratio_sized_crash_in_the_old_days_is_never_divided_away():
    """rule-1: an adjusted 1:2-bonus series with a real -32% day months before
    the ex-date and no copy: the stretch before the crash is NOT divided (it
    used to read +92 momentum on a stock down 13%); it pauses instead."""
    clean = _clean()
    i = int(np.flatnonzero(clean.index < pd.Timestamp(T))[-120])
    crash = clean.copy()
    crash.iloc[i:, :4] *= 0.68                       # a real -32% day, nothing after recovers it
    out = hb.classify(crash, [_act(1.5)])
    assert not out.changed and out.actions[0]["state"] == "undecided"
    assert out.paused(hb.WINDOW_MOMENTUM)["score"]


def test_an_action_not_carried_out_never_touches_days_after_its_ex_date():
    """rule-2: an expired 1:2 bonus with its copy, and a real ratio-sized crash
    on the last day: the crash bar stays as it traded."""
    clean = _clean()
    crash = clean.copy()
    crash.iloc[-1, :4] *= 0.68
    a = hb.Action(KEY, T, 1.5, carried=False, hold_if_unknown=False,
                  refs=[hb.Ref("copy", _copy(crash))])
    out = hb.classify(crash, [a])
    post = crash.index >= pd.Timestamp(T)
    assert (out.frame[post].to_numpy() == crash[post].to_numpy()).all()


def test_a_small_action_that_did_not_show_at_the_open_is_never_divided():
    """engine-1 (critic hole 6): a false 1:3 bonus (4/3) applied on the company
    ratio; the first post-ex day opened on the old price. The copy says the old
    days are raw - dividing them would invent a +33% rally that fired the
    danger layer. Paused instead."""
    clean = _clean()
    old_all = clean * (4 / 3)                         # every day on the old basis
    old_all["Volume"] = clean["Volume"]
    out = hb.classify(old_all, [_act(4 / 3, [hb.Ref("copy", _copy(old_all))])])
    assert not out.changed and out.actions[0]["reason"] == "not_seen_at_open"
    # the same bonus carried out (opened on the new price) is restated
    out = hb.classify(_raw(clean, 4 / 3), [_act(4 / 3, [hb.Ref("copy", _copy(_raw(clean, 4 / 3), depth=520))])])
    assert out.actions[0]["state"] == "restated" and _err(out.frame, clean) < 1e-5


def test_suspect_then_proven_is_judged_like_any_applied_action():
    """engine-2: S21 marked it suspect, then saw a price on the new basis. The
    pause ends; the days up to that first new-basis price are old days too."""
    pos = _pos()
    pos.ca_applied = [KEY]
    rec = {"state": "applied", "ratio": 2.0, "ex_date": T, "check": "no_reference", "applied_day": T,
           "suspect_at": "2026-12-15T04:00:00"}
    pos.ca_pending = {KEY: dict(rec)}
    a, = hb.actions_for_position(pos, [], {})
    assert a.hold_reason == "action_looks_not_carried_out"
    pos.ca_pending = {KEY: {**rec, "proven_at": "2026-12-16T04:00:00"}}
    a, = hb.actions_for_position(pos, [], {})
    assert a.hold_reason is None and a.boundary == "2026-12-16"
    out = hb.classify(_clean(), [a])
    assert out.paused(hb.WINDOW_MOMENTUM) == {"score": None, "danger": None}


def test_an_action_the_app_applied_late_keeps_the_ex_date_as_boundary():
    """critic-1: the app was down on the ex-date and applied a 1:4 bonus two
    days later with no sign of old-basis trading: a consistent frame with a full
    copy pauses nothing (it used to pause for a year)."""
    clean = _clean(end="2026-12-17")
    raw_copy = _copy(_raw(clean, 1.25), depth=520)
    pos = _pos()
    pos.ca_applied = [KEY]
    pos.ca_pending = {KEY: {"state": "applied", "ratio": 1.25, "ex_date": T, "check": "not_decisive",
                            "applied_day": "2026-12-16"}}
    a, = hb.actions_for_position(pos, [], {KEY: {"closes": {d: list(v) for d, v in raw_copy.items()}}})
    out = hb.classify(clean, [a])
    assert not out.changed and out.paused(hb.WINDOW_MOMENTUM) == {"score": None, "danger": None}


def test_two_actions_close_together_upstox_perfect_pause_nothing():
    """rule-low-b: two bonuses 6 sessions apart, each copied before its own
    ex-date, Upstox adjusting both: nothing paused, nothing divided."""
    clean = _clean()
    t_a, t_b = "2026-12-04", T
    truth_b_raw = _raw(clean, 2.0, before=t_b)
    truth_raw = _raw(truth_b_raw, 1.5, before=t_a)
    pos = _pos()
    ka, kb = "BLSE|" + t_a, KEY
    pos.ca_applied = [ka, kb]
    pos.ca_pending = {ka: {"state": "applied", "ratio": 1.5, "ex_date": t_a, "check": "not_decisive", "applied_day": t_a},
                      kb: {"state": "applied", "ratio": 2.0, "ex_date": t_b, "check": "confirmed", "applied_day": t_b}}
    copy_a = _copy(truth_raw, before=t_a, depth=520)                       # taken before A, raw for both
    after_a = _raw(clean, 2.0, before=t_b)                                 # Upstox adjusted A by then
    copy_b = {**{d: v for d, v in _copy(truth_raw, before=t_a, depth=520).items()},
              **{d: v for d, v in _copy(after_a, before=t_b).items() if d >= t_a}}
    copies = {ka: {"closes": {d: list(v) for d, v in copy_a.items()}},
              kb: {"closes": {d: list(v) for d, v in copy_b.items()}}}
    acts = hb.actions_for_position(pos, [], copies)
    out = hb.classify(clean, acts)
    assert not out.changed and out.paused(hb.WINDOW_MOMENTUM) == {"score": None, "danger": None}


def test_the_first_copy_labels_each_stretch_by_its_own_evidence():
    """rule-low-a: Upstox re-based early and the 1-year top-up merged it over
    raw older days; the first copy's marks see only the recent (re-based)
    stretch, which is labelled 'adj'. The older stretch is never given the
    marks' label - and, with an early re-base seen and nothing telling its own
    basis, it is left out (critic, review round 2: the same shape arises from
    a real ratio-sized fall inside a fully re-based history)."""
    clean = _clean(end="2026-12-10")
    mixed = clean.copy()
    pre_old = np.arange(len(mixed)) < len(mixed) - 250
    mixed.loc[pre_old, ["Open", "High", "Low", "Close"]] *= 2.0
    marks = {d.strftime("%Y-%m-%d"): float(clean.loc[d, "Close"]) * 2.0 for d in clean.index[-3:]}
    cp, _ = hb.update_copy(None, "BLSE.NS", T, 2.0, mixed, marks=marks)
    days = list(cp["closes"])
    assert all(cp["closes"][d][1] == "adj" for d in days)
    assert min(days) == clean.index[-250].strftime("%Y-%m-%d")
    assert cp["basis"] == "adj_verified"


def test_a_real_fall_inside_an_early_rebased_history_is_never_divided_away():
    """Critic, round 2: Upstox re-based the whole history early, the first copy
    sees it through the marks, and a real -50% day sits in the old days. The
    stretch behind the fall has no evidence: left out of the copy, it pauses -
    the fall is never divided away, read or stored."""
    truth = _clean(end="2026-12-24")
    k = len(truth) - 60
    truth.iloc[:k, :4] *= 2.0                              # a real -50% day at k
    pre = truth.index < pd.Timestamp(T)
    upx = truth.copy()
    upx.loc[~pre, ["Open", "High", "Low", "Close"]] = truth.loc[~pre, ["Open", "High", "Low", "Close"]] / 2
    upx.loc[pre, ["Open", "High", "Low", "Close"]] /= 2    # re-based early (before the copy)
    marks = {d.strftime("%Y-%m-%d"): float(truth.loc[d, "Close"]) for d in truth.index[pre][-7:]}
    cp, _ = hb.update_copy(None, "BLSE.NS", T, 2.0, upx[pre], marks=marks)
    act = hb.Action(KEY, T, 2.0, refs=[hb.Ref("copy", {d: tuple(v) for d, v in cp["closes"].items()}, "source")])
    for cross in (True, False):
        res = hb.classify(upx, [act], cross_seam=cross)
        c = res.frame["Close"].to_numpy(float)
        tc = truth["Close"].to_numpy(float)
        assert c[k] / c[k - 1] == pytest.approx(tc[k] / tc[k - 1], rel=1e-4)   # the real fall, as it traded
        assert res.actions[0]["state"] == "undecided" and res.unknown[:k].all()


def test_nothing_is_restated_or_stamped_before_the_first_day_after_the_ex_date():
    """Critic, round 2 (C0): the ex-date's re-fetch ends the day before; the
    copy says raw. Nothing is divided or stamped - the next day shows whether
    the market carried it out (here it did not: the open test pauses it)."""
    mkt = _clean(end="2026-12-16")
    pre = mkt.index < pd.Timestamp(T)
    cp = {d: (float(mkt.loc[pd.Timestamp(d), "Close"]), "raw") for d in hb._days(mkt[pre])}
    act = hb.Action(KEY, T, 1.5, refs=[hb.Ref("copy", cp, "source")])
    w1 = hb.classify(mkt[pre], [act], cross_seam=False)
    assert w1.actions[0]["state"] == "consistent" and not w1.changed
    assert "from" not in hb.stamp_for(w1, "t1")["keys"][KEY]
    w2 = hb.classify(mkt, [act], cross_seam=False)
    assert w2.actions[0]["reason"] == "not_seen_at_open" and not w2.changed
    # a carried split: divided once the first day after it exists
    real = _raw(mkt, 1.5)
    w3 = hb.classify(real, [hb.Action(KEY, T, 1.5, refs=[hb.Ref("copy", {d: (v[0] * 1.5, "raw") for d, v in cp.items()}, "source")])],
                     cross_seam=False)
    assert w3.actions[0]["state"] == "restated" and _err(w3.frame, mkt) < 1e-4


def test_a_put_back_is_stamped_so_a_later_download_cannot_undo_it():
    """Critic, round 2 (C2): an action not carried out that Upstox re-based
    anyway: the write puts the days back and stamps them, so after the sale
    the next re-based download is put back too - no step at its edge."""
    mkt = _clean(end="2026-12-16")
    pre = mkt.index < pd.Timestamp(T)
    rebased = mkt.copy()
    rebased.loc[pre, ["Open", "High", "Low", "Close"]] /= 2.0
    cp = {d: (float(mkt.loc[pd.Timestamp(d), "Close"]), "raw") for d in hb._days(mkt[pre])}
    act = hb.Action(KEY, T, 2.0, carried=False, refs=[hb.Ref("copy", cp, "source")])
    w1 = hb.classify(rebased, [act], cross_seam=False)
    assert _err(w1.frame, mkt) < 1e-4
    stamp = hb.stamp_for(w1, "t1")
    assert stamp["keys"][KEY]["carried"] is False and stamp["keys"][KEY]["from"]
    merged = w1.frame.copy()
    merged.iloc[-250:] = rebased.iloc[-250:].to_numpy()      # the 1-year top-up after the sale
    out, counts = hb.stamp_merge(w1.frame, stamp, merged)
    assert counts["divided"] > 0 and _err(out, mkt) < 1e-4


def test_a_copy_starts_after_an_earlier_action():
    clean = _clean(end="2026-12-10")
    cp, _ = hb.update_copy(None, "BLSE.NS", T, 2.0, clean, since="2026-11-20")
    assert min(cp["closes"]) >= "2026-11-20"


def test_a_stamp_is_never_downgraded_by_a_write_that_cannot_decide():
    """store-4: the doc's record of rows already put on the new basis stays."""
    clean = _clean()
    old = {"keys": {KEY: {"ratio": 2.0, "ex_date": T, "boundary": T, "state": "restated",
                          "from": "2024-12-17"}}}
    out = hb.classify(_raw(clean, 2.0), [_act(2.0, hold_reason="action_looks_not_carried_out")])
    st = hb.stamp_for(out, "now", old=old)
    assert st["keys"][KEY]["state"] == "restated" and st["keys"][KEY]["from"] == "2024-12-17"
    assert st["keys"][KEY]["last_check"] == "undecided"


def test_a_stamped_doc_follows_a_later_rebase():
    """store-3 / rule-low-c: a later 1:5 split Upstox re-based everything by:
    the stored rows follow it instead of keeping the old basis (a fake -80%
    step at the first ex-date used to be written)."""
    clean = _clean()
    stamp = {"keys": {KEY: {"ratio": 2.0, "ex_date": T, "boundary": T, "state": "restated",
                            "from": clean.index[0].strftime("%Y-%m-%d")}}}
    rebased = clean.copy()
    rebased[["Open", "High", "Low", "Close"]] /= 5.0
    rebased["Volume"] *= 5.0
    out, counts = hb.stamp_merge(clean, stamp, rebased)
    assert counts["kept"] == 0 and counts["rebase"] == pytest.approx(0.2, rel=1e-3)
    assert _err(out, rebased) < 1e-5


def test_an_action_not_carried_out_is_always_anchored_at_its_ex_date():
    """Whatever boundary a caller passes, a not-carried action's days from its
    ex-date on are the anchor (rule-2, review of 15 Dec)."""
    a = hb.Action("X|2026-12-14", "2026-12-14", 2.0, boundary="2026-12-17", carried=False)
    assert a.boundary == "2026-12-14"
    assert hb.Action("X|2026-12-14", "2026-12-14", 2.0, boundary="2026-12-17").boundary == "2026-12-17"


def test_a_small_ratio_copy_leaves_out_new_days_once_an_early_rebase_is_seen():
    """A 1:10 bonus (too small for a step): the first copy is raw; the next
    read shows every overlapping day re-based early. The days it adds have no
    evidence of their own, so they are left out, never labelled raw."""
    idx = pd.bdate_range(end="2026-12-10", periods=12)
    c = 100.0 * np.exp(np.cumsum(np.full(12, 0.002)))
    frame = pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": 1e6}, index=idx)
    cp, ev = hb.update_copy(None, "X.NS", "2026-12-14", 1.1, frame.iloc[:10])
    assert ev == ["copied"] and len(cp["closes"]) == 10
    rebased = frame / 1.1
    cp2, ev2 = hb.update_copy(cp, "X.NS", "2026-12-14", 1.1, rebased)
    assert "adjusted_early" in ev2
    assert len(cp2["closes"]) == 10                           # the 2 new days are left out
    assert all(v[1] == "raw" for v in cp2["closes"].values())  # first values kept


# ------------------------------------------------- review round 2 (rule) ---
def test_a_write_across_a_real_crash_never_lends_its_stamp_to_older_days():
    """E0: marks only, a real -50% day F in the old days. The first write
    divides the mark run [F..ex) and stamps from F. On the next read the days
    before F share no step with F any more (divided, the crash is r^2), but
    they still have no evidence of their own: they stay undecided."""
    clean = _clean()
    truth = clean.copy()
    f = len(truth) - 40                                   # 38 sessions before T
    truth.iloc[:f, :4] *= 2.0                             # a real -50% day at F
    raw = _raw(truth, 2.0)
    pre = np.flatnonzero(raw.index < pd.Timestamp(T))
    marks = {raw.index[i].strftime("%Y-%m-%d"): (float(raw["Close"].iloc[i]), "raw") for i in pre[-7:]}
    act = lambda refs: hb.Action(KEY, T, 2.0, refs=refs)            # noqa: E731
    w1 = hb.classify(raw, [act([hb.Ref("marks", marks, "mark")])], cross_seam=False)
    stamp = hb.stamp_for(w1, "t1")
    frm = stamp["keys"][KEY]["from"]
    assert frm == raw.index[f].strftime("%Y-%m-%d")
    days = list(hb._days(w1.frame))
    st = {d: (None, "adj") for d in days if frm <= d < T}
    r2 = hb.classify(w1.frame, [act([hb.Ref("marks", marks, "mark"), hb.Ref("stamp", st, "stamp")])])
    a, = r2.actions
    assert a["state"] == "undecided" and r2.unknown[:f].all() and not r2.unknown[f:].any()
    assert r2.paused(hb.WINDOW_MOMENTUM)["score"]
    # the second write does not move the stamp back either
    w2 = hb.classify(w1.frame, [act([hb.Ref("marks", marks, "mark"), hb.Ref("stamp", st, "stamp")])],
                     cross_seam=False)
    assert hb.stamp_for(w2, "t2", old=stamp)["keys"][KEY]["from"] == frm


def test_a_newer_split_with_no_day_after_it_does_not_move_an_older_ones_evidence():
    """E2: split A (1:1, ex 2026-06-15) carried and adjusted by Upstox, its own
    old-basis marks on record; split B (1:4) due today, held back, no bar on or
    after its ex-date yet. A stays consistent."""
    clean = _clean(end="2026-12-11")
    ea = "2026-06-15"
    pre = np.flatnonzero(clean.index < pd.Timestamp(ea))
    marks = {clean.index[i].strftime("%Y-%m-%d"): (float(clean["Close"].iloc[i]) * 2.0, "raw")
             for i in pre[-5:]}
    a = hb.Action("BLSE|" + ea, ea, 2.0, refs=[hb.Ref("marks", marks, "mark")])
    b = hb.Action(KEY, T, 5.0, hold_reason="action_unresolved")
    res = hb.classify(clean, [a, b])
    by = {x["key"]: x for x in res.actions}
    assert by["BLSE|" + ea]["state"] == "consistent" and not by["BLSE|" + ea]["undecided"]
    assert not res.unknown.any() and res.paused(hb.WINDOW_MOMENTUM) == {"score": None, "danger": None}


def test_each_undecided_action_carries_the_age_of_its_own_newest_unknown_day():
    """E5(d): the pause of an action is its own, not the holding's."""
    clean = _clean()
    old_ex = clean.index[-300].strftime("%Y-%m-%d")
    a_old = hb.Action("BLSE|" + old_ex, old_ex, 1.1)
    a_new = _act(1.1)
    res = hb.classify(_raw(_raw(clean, 1.1), 1.1, before=old_ex), [a_new, a_old])
    by = {x["key"]: x for x in res.actions}
    assert by["BLSE|" + old_ex]["unknown_age"] >= 260
    assert by[KEY]["unknown_age"] < 22


def _stamp(frm, ratio=2.0, ex=T):
    return {"keys": {KEY: {"ratio": ratio, "ex_date": ex, "boundary": ex, "state": "restated", "from": frm}}}


def test_a_top_up_follows_a_later_rebase_inside_its_own_window():
    """R0: a long stamped doc; Upstox re-based everything for a later 1:5
    split; a 1-year top-up. The rows the download brings follow it - no step
    is written at the earlier ex-date."""
    clean = _clean(n=900, end="2026-12-16")
    e1 = clean.index[-200].strftime("%Y-%m-%d")
    stamp = _stamp(hb._days(clean)[0], ex=e1)
    stamp["keys"] = {"BLSE|" + e1: stamp["keys"][KEY]}
    rebased = clean.copy()
    pre2 = rebased.index < pd.Timestamp(T)
    rebased.loc[pre2, ["Open", "High", "Low", "Close"]] /= 5.0
    merged = clean.copy()
    merged.iloc[-250:] = rebased.iloc[-250:].to_numpy()
    out, counts = hb.stamp_merge(clean, stamp, merged)
    assert counts["rebase"] == pytest.approx(0.2, rel=1e-3) and counts["kept"] == 0
    win = out.iloc[-250:]
    steps = np.abs(np.diff(np.log(win["Close"].to_numpy(float))))
    assert steps[: list(win.index).index(pd.Timestamp(T)) - 1].max() < math.log(1.2)


def test_a_rebase_never_rescales_a_revised_print_outside_every_stamp():
    """R1: a revised print on a day after the re-basing split takes the
    download; it is never replaced by the stored value times the shift."""
    clean = _clean(n=600, end="2026-12-18")
    e1 = clean.index[-200].strftime("%Y-%m-%d")
    stamp = {"keys": {"BLSE|" + e1: {"ratio": 2.0, "ex_date": e1, "boundary": e1, "state": "restated",
                                     "from": hb._days(clean)[0]}}}
    download = clean.copy()
    download.loc[download.index < pd.Timestamp(T), ["Open", "High", "Low", "Close"]] /= 2.0
    revised = download.index[-2]
    download.loc[revised, "Close"] *= 1.01
    out, counts = hb.stamp_merge(clean, stamp, download)
    assert counts["rebase"] == pytest.approx(0.5, rel=1e-3)
    assert float(out.loc[revised, "Close"]) == pytest.approx(float(download.loc[revised, "Close"]), rel=1e-6)


def test_a_stamp_raw_again_and_a_later_rebase_are_both_applied():
    """S2 (VRLLOG type): split A restated by this rule because Upstox never
    adjusted it; Upstox later re-bases a 1:5 split B but still not A. The
    stamped rows are divided by A AND follow B - never put back at 2x."""
    truth = _clean(n=500, end="2026-12-18")
    ea = truth.index[-150].strftime("%Y-%m-%d")
    pre_a = truth.index < pd.Timestamp(ea)
    pre_b = truth.index < pd.Timestamp(T)
    stored = truth.copy()
    stored.loc[pre_b, ["Open", "High", "Low", "Close"]] *= 5.0      # stored before B: A-new, B-old
    stamp = {"keys": {"BLSE|" + ea: {"ratio": 2.0, "ex_date": ea, "boundary": ea, "state": "restated",
                                     "from": hb._days(truth)[0]}}}
    download = truth.copy()
    download.loc[pre_a, ["Open", "High", "Low", "Close"]] *= 2.0     # B re-based, A still raw
    out, counts = hb.stamp_merge(stored, stamp, download)
    assert counts["rebase"] == pytest.approx(0.2, rel=1e-3)
    assert _err(out, truth) < 1e-4
    # the stamped rows are taken from the download (divided), not kept as stored
    assert counts["kept"] == 0 and counts["divided"] == int(pre_a.sum())


def test_a_correct_download_over_a_partly_restated_doc_changes_no_correct_row():
    """E0 (third part): stamp from F; the older days stored raw; a correct full
    download. Stamped rows stay, the older rows take the download."""
    truth = _clean()
    f = len(truth) - 40
    stored = _raw(truth, 2.0)
    restated = (np.arange(len(stored)) >= f) & (stored.index < pd.Timestamp(T))
    stored.loc[restated] = truth.loc[restated].to_numpy()
    stamp = _stamp(truth.index[f].strftime("%Y-%m-%d"))
    out, counts = hb.stamp_merge(stored, stamp, truth.copy())
    assert counts["divided"] == 0 and counts["kept"] == 0
    assert _err(out, truth) < 1e-6


def test_a_few_revised_prints_are_never_read_as_a_rebase():
    """Fewer than REBASE_MIN_ROWS revised stamped rows, even by one shift:
    revisions, kept as stored."""
    clean = _clean()
    stamp = _stamp(hb._days(clean)[0])
    download = clean.copy()
    rows = download.index[100:103]
    download.loc[rows, ["Open", "High", "Low", "Close"]] *= 1.03
    out, counts = hb.stamp_merge(clean, stamp, download)
    assert counts["rebase"] == 1.0 and counts["kept"] == 3
    assert _err(out, clean) < 1e-6


def test_a_shift_explaining_too_few_odd_rows_is_not_a_rebase():
    """Six stamped rows moved by one shift and six by others: the shift
    explains half the odd rows, below REBASE_SHARE - all twelve are revisions."""
    clean = _clean()
    stamp = _stamp(hb._days(clean)[0])
    download = clean.copy()
    same = download.index[100:106]
    download.loc[same, ["Open", "High", "Low", "Close"]] *= 0.8
    for k, d in enumerate(download.index[200:206]):
        download.loc[d, ["Open", "High", "Low", "Close"]] *= 1.05 + 0.04 * k
    out, counts = hb.stamp_merge(clean, stamp, download)
    assert counts["rebase"] == 1.0 and counts["kept"] == 12


def test_a_stamped_put_back_is_read_as_on_the_old_basis():
    """Critic, round 2 (C2): with no copy left, a not-carried 1:10 bonus (too
    small for a step) is judged by its stamp: the stamped days are on the old
    basis - consistent, never 'no evidence'."""
    mkt = _clean(end="2026-12-16")
    pre = mkt.index < pd.Timestamp(T)
    stamp = {"keys": {KEY: {"ratio": 1.1, "ex_date": T, "boundary": T, "state": "restated", "carried": False,
                            "from": hb._days(mkt)[0]}}}
    days = list(hb._days(mkt))
    st = hb.stamp_ref(stamp, KEY)
    ref = hb.Ref("stamp", {d: (None, "adj") for d in days if st["from"] <= d < st["until"]}, "stamp")
    res = hb.classify(mkt, [hb.Action(KEY, T, 1.1, carried=False, refs=[ref])])
    assert res.actions[0]["state"] == "consistent" and not res.unknown.any()
    assert int(pre.sum()) == len(ref.closes)
    bare = hb.classify(mkt, [hb.Action(KEY, T, 1.1, carried=False)])
    assert bare.actions[0]["state"] == "undecided"          # without the stamp it cannot tell
