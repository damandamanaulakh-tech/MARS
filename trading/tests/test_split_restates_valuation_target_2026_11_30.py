"""VAL-16 — a split or bonus must restate the VALUATION target's own
anchors, not only the position's (found 2026-11-27, owner 2026-11-30: "Its
own PR, after this one").

THE FAULT. The ex-date adjuster (corporate_actions.apply_to_position)
restated qty, entry, stop, target, peak and the last mark. It never touched
pos.val_target. The monthly re-mark computes

    T_m = val_target["t_entry"] x (1 + beta x Sensex move) x (1 + ...)

and ASSIGNS it to pos.target_price. So one month after a 1:10 split a held
position's target went back to ~10x the right level: its take-profit could no
longer be reached, and VAL_TARGET_DOWN - which compares that same number with
the month-end close - could no longer fire. Only the stop, the trail and
max-hold were left.

THREE THINGS ARE PINNED HERE, each through the real engine path
(apply_corporate_actions -> _valuation_pass):

  1. the anchors and the re-mark history are restated with the shares, and
     the next re-mark stays on the new basis (the fault itself);
  2. a split that takes effect AFTER a month-end does not let that month be
     JUDGED against a stored close that may still be on the old basis - the
     restatement alone would have turned the fault into a wrong SALE;
  3. a position the OLD adjuster already restated (anchors left behind) is
     named and left alone, never re-marked by the ratio again.

Index levels (Sensex / sector at entry) and beta are NOT per-share numbers
and must not move.

AN INDEPENDENT REVIEW OF THE FIRST CUT (same day) found a SECOND DOOR to the
same damage and four smaller faults; each is pinned in the last section:

  4. the stored valuation RECORD of the evening before a split is on the old
     per-share basis, so a held k x ATR position was re-targeted from it the
     morning after (Rs 980 on a Rs 100 share) - refused now, until a record
     valued on or after the ex-date exists;
  5. "the valuation anchor moved" was claimed for k x ATR and hand-set
     records, which have none;
  6. a late-applied action divided a history close that was already on the
     new basis;
  7. the month was judged against whatever bar stood in for a missing
     month-end bar, which can predate an ex-date inside the month;
  8. two more places between the price fields and the stamp could raise.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from trading import corporate_actions as ca
from trading import valuation_exit as VE
from trading.paper import PaperPosition
from trading.tests.test_valuation_exit_2026_10_21 import (
    MOM, NOW_REMARK, _engine, _journal, _Levels, _month_levels, _ser)

SPLIT_1_TO_10 = ("Face Value Split (Sub-Division) - From Rs 10/- Per Share "
                 "To Rs 1/- Per Share")


@pytest.fixture
def levels(monkeypatch):
    """Index levels + (empty by default) stored valuation records."""
    lv = _Levels(_month_levels())
    lv.records = {}
    monkeypatch.setattr(VE, "_RECORD_READER",
                        lambda tickers: {t: lv.records[t] for t in tickers
                                         if t in lv.records})
    monkeypatch.setattr(VE, "_LEVEL_READER", lv)
    return lv


def _row(ex: str, subject: str = SPLIT_1_TO_10) -> list:
    """One action as the NSE feed words it; parsed by the production parser."""
    return ca.parse_rows([{"symbol": "TCS", "subject": subject, "source": "nse_api",
                           "exDate": date.fromisoformat(ex).strftime("%d-%b-%Y")}])


def _pre_split_pos(anchor="2026-10-05", entry_date="2026-10-05", remarks=None,
                   source="valuation"):
    """A held valuation-target position BEFORE the split: Rs 1,000 a share,
    target 1,200. After a 1:10 split it must read Rs 100 / target 120."""
    pos = PaperPosition.from_dict({
        "ticker": "TCS.NS", "qty": 100, "entry_price": 1000.0,
        "entry_date": entry_date, "sector": "IT", "peak_price": 1050.0,
        "entry_score": 70.0, "reasoning": "fixture", "mode": MOM,
        "stop_price": 950.0, "target_price": 1200.0})
    pos.val_target = {
        "source": source, "base": 1200.0, "asof": "2026-10-02",
        "verdict": "attractive", "family": "earnings",
        "t_entry": 1200.0, "k_atr_target": 1250.0,
        "sensex_entry": 990.0, "sector_entry": 490.0,
        "sector_index": "IT", "beta": 1.2,
        "entry_fill_date": entry_date, "anchor_date": anchor,
        "last_remark_month": None, "remarks": list(remarks or []),
        "exit_due": False}
    return pos


def _hist(end: str, level: float, closes: dict = None) -> dict:
    idx = pd.bdate_range(end=end, periods=45)
    c = pd.Series(float(level), index=idx)
    for d, v in (closes or {}).items():
        c[pd.Timestamp(d)] = float(v)
    return {"TCS.NS": pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c,
                                    "Volume": 1e6})}


def _split(e, ex: str, now: datetime = None, subject: str = SPLIT_1_TO_10) -> list:
    """Apply through the ENGINE's adjuster - the route production uses."""
    return e.apply_corporate_actions(
        today=date.fromisoformat(ex), actions_for=lambda s: _row(ex, subject),
        now=now or datetime.fromisoformat(ex + "T05:00:00"))


# ------------------------------------------------- 1. the fault itself

def test_a_split_restates_the_valuation_anchors_with_the_shares(tmp_path, levels):
    e = _engine(tmp_path)
    old_row = {"month": "2026-09", "month_end": "2026-09-30", "sensex_move": 0.02,
               "sector_move": 0.03, "beta": 1.2, "target": 1180.0, "close": 990.0,
               "sector_leg": "IT"}
    pos = _pre_split_pos(anchor="2026-09-01", entry_date="2026-09-01",
                         remarks=[old_row])
    e.portfolio.positions["TCS.NS"] = pos
    applied = _split(e, "2026-10-21")
    assert len(applied) == 1 and applied[0]["ratio"] == 10.0
    # the position, as before this repair
    assert pos.qty == 1000 and pos.entry_price == pytest.approx(100.0)
    assert pos.target_price == pytest.approx(120.0)
    assert pos.stop_price == pytest.approx(95.0)
    # the valuation target's own per-share numbers - the repair
    vt = pos.val_target
    assert vt["t_entry"] == pytest.approx(120.0)
    assert vt["base"] == pytest.approx(120.0)
    assert vt["k_atr_target"] == pytest.approx(125.0)
    # the re-mark history: prices restated, the observation itself untouched
    r = vt["remarks"][0]
    assert r["target"] == pytest.approx(118.0) and r["close"] == pytest.approx(99.0)
    assert r["month"] == "2026-09" and r["month_end"] == "2026-09-30"
    assert r["sensex_move"] == 0.02 and r["sector_move"] == 0.03 and r["beta"] == 1.2
    # index levels and beta are not per-share numbers
    assert vt["sensex_entry"] == 990.0 and vt["sector_entry"] == 490.0
    assert vt["beta"] == 1.2 and vt["anchor_date"] == "2026-09-01"
    # the action is recorded on the target, with its date and ratio
    assert vt["corporate_actions"] == [
        {"key": "TCS|2026-10-21", "ex_date": "2026-10-21", "ratio": 10.0}]
    assert pos.ca_applied == ["TCS|2026-10-21"]
    assert ca.val_target_unrestated(pos) == []
    # and it survives the JSON text the book is saved as - serialised, not
    # just copied
    text = json.dumps(pos.to_dict(), default=str)
    back = PaperPosition.from_dict(json.loads(text))
    assert back.val_target == vt and back.ca_applied == ["TCS|2026-10-21"]
    assert ca.val_target_unrestated(back) == []


def test_the_monthly_remark_after_a_split_stays_on_the_new_basis(tmp_path, levels):
    """THE BUG. Sensex +10%, IT +15%, beta 1.2: 120 x 1.12 x 1.05 = 141.12.
    Before the repair the re-mark read the un-restated 1,200 and wrote
    1,411.20 over a correctly restated 120 - ten times away."""
    e = _engine(tmp_path)
    pos = _pre_split_pos()
    e.portfolio.positions["TCS.NS"] = pos
    _split(e, "2026-10-21")
    assert pos.target_price == pytest.approx(120.0)
    e._valuation_pass({"TCS.NS": 101.0}, _hist("2026-11-02", 100.0), NOW_REMARK)
    assert pos.target_price == pytest.approx(141.12)
    vt = pos.val_target
    assert vt["last_remark_month"] == "2026-10" and vt["exit_due"] is False
    assert vt["remarks"][-1]["target"] == pytest.approx(141.12)
    assert vt["remarks"][-1]["close"] == pytest.approx(100.0)
    j = _journal(e, "VALUATION_REMARK")
    assert len(j) == 1 and j[0]["old_target"] == pytest.approx(120.0)
    assert j[0]["new_target"] == pytest.approx(141.12)
    assert j[0]["close_source"] == "history" and "judgement" not in j[0]
    # reachable again: the target sits 41% above the price, not 1,311%
    assert pos.target_price / 100.0 < 2.0


def test_val_target_down_can_fire_again_after_a_split(tmp_path, levels):
    """The other half of the fault: indices -20% put the re-marked target at
    91.20, below the 95 month-end close - an exit. Un-restated it read 912
    against 95 and the exit could never fire."""
    levels.series[("sensex", None)] = _ser({"2026-10-05": 1000, "2026-10-30": 800,
                                            "2026-11-02": 790})
    levels.series[("sector", "IT")] = _ser({"2026-10-05": 500, "2026-10-30": 400,
                                            "2026-11-02": 398})
    e = _engine(tmp_path)
    pos = _pre_split_pos()
    e.portfolio.positions["TCS.NS"] = pos
    _split(e, "2026-10-21")
    e._valuation_pass({"TCS.NS": 96.0}, _hist("2026-11-02", 100.0, {"2026-10-30": 95.0}),
                      NOW_REMARK)
    assert pos.target_price == pytest.approx(91.2)
    assert pos.val_target["exit_due"] is True
    j = _journal(e, "VALUATION_REMARK")[-1]
    assert j["exit_due"] is True and j["close"] == pytest.approx(95.0)


@pytest.mark.parametrize("subject, ratio", [
    ("Bonus 1:1", 2.0),
    ("Consolidation Of Shares From Rs 1/- Per Share To Rs 10/- Per Share", 0.1),
])
def test_a_bonus_and_a_consolidation_restate_the_anchors_too(tmp_path, levels,
                                                             subject, ratio):
    e = _engine(tmp_path)
    pos = _pre_split_pos()
    e.portfolio.positions["TCS.NS"] = pos
    applied = _split(e, "2026-10-21", subject=subject)
    assert applied and applied[0]["ratio"] == pytest.approx(ratio)
    vt = pos.val_target
    assert vt["t_entry"] == pytest.approx(1200.0 / ratio)
    assert vt["t_entry"] == pytest.approx(pos.target_price)
    assert vt["corporate_actions"][0]["ratio"] == pytest.approx(ratio)
    e._valuation_pass({"TCS.NS": 1000.0 / ratio},
                      _hist("2026-11-02", 1000.0 / ratio), NOW_REMARK)
    assert pos.target_price == pytest.approx(1411.2 / ratio, abs=0.006)


def test_two_actions_in_a_row_are_both_recorded_and_compound(tmp_path, levels):
    e = _engine(tmp_path)
    pos = _pre_split_pos()
    e.portfolio.positions["TCS.NS"] = pos
    _split(e, "2026-10-21")                        # 1:10
    _split(e, "2026-10-23", subject="Bonus 1:1")   # then x2
    vt = pos.val_target
    assert pos.qty == 2000 and pos.entry_price == pytest.approx(50.0)
    assert vt["t_entry"] == pytest.approx(60.0) and vt["base"] == pytest.approx(60.0)
    assert [c["key"] for c in vt["corporate_actions"]] == ["TCS|2026-10-21",
                                                           "TCS|2026-10-23"]
    assert ca.val_target_unrestated(pos) == []
    e._valuation_pass({"TCS.NS": 50.5}, _hist("2026-11-02", 50.0), NOW_REMARK)
    assert pos.target_price == pytest.approx(70.56)


# --------------------------------- 2. a split after the month-end: no judgement

def test_a_split_after_the_month_end_does_not_judge_that_month(tmp_path, levels):
    """Ex-date 2 Nov, the first session of November. The October re-mark runs
    in the same pass, right after the adjuster. The position is now Rs 100 a
    share; the stored 30 Oct close is still Rs 1,000 (the history re-fetch
    lands later). 141.12 against 1,000 reads as a target far below the price -
    VAL_TARGET_DOWN - and would SELL the name. The target moves; the month is
    not judged."""
    e = _engine(tmp_path)
    pos = _pre_split_pos()
    e.portfolio.positions["TCS.NS"] = pos
    _split(e, "2026-11-02", now=NOW_REMARK)
    assert pos.target_price == pytest.approx(120.0)
    old_basis_history = _hist("2026-10-30", 1000.0)
    e._valuation_pass({"TCS.NS": 101.0}, old_basis_history, NOW_REMARK)
    vt = pos.val_target
    assert pos.target_price == pytest.approx(141.12)        # the target still moves
    assert vt["exit_due"] is False                           # ... nothing is sold
    assert vt["last_remark_month"] == "2026-10"
    row = vt["remarks"][-1]
    assert row["target"] == pytest.approx(141.12) and row["close"] is None
    j = _journal(e, "VALUATION_REMARK")
    assert len(j) == 1
    assert j[0]["judgement"] == "skipped_corporate_action"
    assert j[0]["corporate_actions"] == ["TCS|2026-11-02"]
    assert j[0]["exit_due"] is False and j[0]["close"] is None
    assert j[0]["close_source"] == "corporate_action"
    assert "Not judged against the month-end close" in j[0]["why"]
    assert not _journal(e, "VALUATION_REMARK_WAITING")       # it did not stall either

    # THE NEXT MONTH IS JUDGED AGAIN: November ends after the ex-date, so its
    # month-end bar is on the new basis. Indices -20% from the anchor day:
    # 120 x 0.76 = 91.20, at or below the 95 close of 30 Nov - a real exit.
    assert VE.month_end("2026-11") == date(2026, 11, 30)
    levels.series[("sensex", None)] = _ser({"2026-10-05": 1000, "2026-10-30": 1100,
                                            "2026-11-30": 800, "2026-12-01": 795})
    levels.series[("sector", "IT")] = _ser({"2026-10-05": 500, "2026-10-30": 575,
                                            "2026-11-30": 400, "2026-12-01": 398})
    e._valuation_pass({"TCS.NS": 96.0}, _hist("2026-12-01", 100.0, {"2026-11-30": 95.0}),
                      datetime(2026, 12, 1, 4, 0))
    assert pos.target_price == pytest.approx(91.2)
    assert pos.val_target["exit_due"] is True
    last = _journal(e, "VALUATION_REMARK")[-1]
    assert last["month"] == "2026-11" and "judgement" not in last
    assert last["close"] == pytest.approx(95.0) and last["close_source"] == "history"


def test_a_split_on_the_month_end_itself_is_judged_normally(tmp_path, levels):
    """The guard is for a close read off a bar BEFORE the ex-date only. A
    split on 30 Oct leaves the 30 Oct bar on the new basis (earlier bars, not
    yet re-fetched, still read 1,000): that month is judged, and indices -20%
    put the target at 91.20, at or below the 95 close - a real exit."""
    levels.series[("sensex", None)] = _ser({"2026-10-05": 1000, "2026-10-30": 800,
                                            "2026-11-02": 790})
    levels.series[("sector", "IT")] = _ser({"2026-10-05": 500, "2026-10-30": 400,
                                            "2026-11-02": 398})
    e = _engine(tmp_path)
    pos = _pre_split_pos()
    e.portfolio.positions["TCS.NS"] = pos
    assert _split(e, "2026-10-30")
    stepped = _hist("2026-11-02", 1000.0, {"2026-10-30": 95.0, "2026-11-02": 96.0})
    e._valuation_pass({"TCS.NS": 96.0}, stepped, NOW_REMARK)
    assert pos.target_price == pytest.approx(91.2)
    assert pos.val_target["exit_due"] is True
    j = _journal(e, "VALUATION_REMARK")[-1]
    assert j["close"] == pytest.approx(95.0) and "judgement" not in j


def test_a_missing_month_end_bar_is_not_judged_against_a_pre_split_close(tmp_path, levels):
    """Split on 28 Oct; the store has no bar for 28-30 Oct but does have
    2 Nov. The last bar on or before the month-end is then 27 Oct - Rs 1,000,
    pre-split - standing in for the month-end close. 141.12 against 1,000
    reads as VAL_TARGET_DOWN and would SELL. The guard compares the ex-date
    with the day of the bar actually used, not with the month-end."""
    e = _engine(tmp_path)
    pos = _pre_split_pos()
    e.portfolio.positions["TCS.NS"] = pos
    assert _split(e, "2026-10-28")
    hist = _hist("2026-11-02", 1000.0, {"2026-11-02": 101.0})
    frame = hist["TCS.NS"]
    hist["TCS.NS"] = frame.drop([pd.Timestamp(d) for d in
                                 ("2026-10-28", "2026-10-29", "2026-10-30")])
    close, source, bar_day = e._month_end_bar("TCS.NS", hist, date(2026, 10, 30), {})
    assert (close, source, bar_day) == (1000.0, "history", date(2026, 10, 27))
    e._valuation_pass({"TCS.NS": 101.0}, hist, NOW_REMARK)
    assert pos.target_price == pytest.approx(141.12)
    assert pos.val_target["exit_due"] is False
    j = _journal(e, "VALUATION_REMARK")[-1]
    assert j["judgement"] == "skipped_corporate_action" and j["close"] is None
    assert "2026-10-27" in j["why"]


def test_the_guard_compares_with_the_day_of_the_close_used():
    vt = {"corporate_actions": [{"key": "TCS|2026-10-21", "ex_date": "2026-10-21",
                                 "ratio": 10.0}]}
    assert ca.val_target_straddle(vt, "2026-10-30") == []
    assert ca.val_target_straddle(vt, "2026-10-21") == []     # the ex-date's own bar
    assert ca.val_target_straddle(vt, "2026-10-19") == vt["corporate_actions"]
    assert ca.val_target_straddle({}, "2026-10-30") == []
    assert ca.val_target_straddle(None, "2026-10-30") == []


# -------------------------- 3. positions the OLD adjuster already restated

def _legacy_stale_pos(target=120.0, remarks=None, last_month=None):
    """What the pre-repair adjuster left behind after a 1:10 split on 21 Oct:
    the position restated, the valuation anchors still at 1,200."""
    pos = _pre_split_pos(remarks=remarks)
    pos.qty, pos.entry_price, pos.stop_price, pos.peak_price = 1000, 100.0, 95.0, 105.0
    pos.target_price = target
    pos.ca_applied = ["TCS|2026-10-21"]
    pos.val_target["last_remark_month"] = last_month
    return pos


def test_a_position_restated_before_the_repair_is_named_and_left_alone(tmp_path, levels):
    e = _engine(tmp_path)
    pos = _legacy_stale_pos()
    e.portfolio.positions["TCS.NS"] = pos
    assert ca.val_target_unrestated(pos) == ["TCS|2026-10-21"]
    e._valuation_pass({"TCS.NS": 101.0}, _hist("2026-11-02", 100.0), NOW_REMARK)
    # not re-marked from the 1,200 anchor: 1,411.20 would be ten times away
    assert pos.target_price == pytest.approx(120.0)
    vt = pos.val_target
    assert vt["remarks"] == [] and vt["exit_due"] is False
    assert vt["t_entry"] == 1200.0                 # nothing repaired by guesswork
    assert vt["last_remark_month"] == "2026-10"
    j = _journal(e, "VALUATION_REMARK")
    assert len(j) == 1 and j[0]["skipped"] is True
    assert j[0]["reason"] == "anchors_predate_corporate_action"
    assert j[0]["corporate_actions"] == ["TCS|2026-10-21"]
    assert j[0]["target_price"] == pytest.approx(120.0)
    assert j[0]["entry_price"] == pytest.approx(100.0)
    assert "NOT re-marked" in j[0]["why"] and "SELL" in j[0]["why"]
    # once a month, not once a pass
    e._valuation_pass({"TCS.NS": 101.0}, _hist("2026-11-02", 100.0),
                      NOW_REMARK + timedelta(hours=1))
    assert len(_journal(e, "VALUATION_REMARK")) == 1
    assert pos.target_price == pytest.approx(120.0)


def test_a_target_the_old_remark_already_broke_is_not_moved_again(tmp_path, levels):
    """The October re-mark already ran on the old code and wrote 1,411.20.
    The December pass must not write a second wrong number over it."""
    broken = {"month": "2026-10", "month_end": "2026-10-30", "sensex_move": 0.10,
              "sector_move": 0.15, "beta": 1.2, "target": 1411.2, "close": 100.0,
              "sector_leg": "IT"}
    e = _engine(tmp_path)
    pos = _legacy_stale_pos(target=1411.2, remarks=[broken], last_month="2026-10")
    e.portfolio.positions["TCS.NS"] = pos
    levels.series[("sensex", None)] = _ser({"2026-10-05": 1000, "2026-10-30": 1100,
                                            "2026-11-30": 1200, "2026-12-01": 1205})
    levels.series[("sector", "IT")] = _ser({"2026-10-05": 500, "2026-10-30": 575,
                                            "2026-11-30": 600, "2026-12-01": 602})
    e._valuation_pass({"TCS.NS": 101.0}, _hist("2026-12-01", 100.0),
                      datetime(2026, 12, 1, 4, 0))
    assert pos.target_price == pytest.approx(1411.2)
    assert pos.val_target["remarks"] == [broken]
    j = _journal(e, "VALUATION_REMARK")
    assert len(j) == 1 and j[0]["month"] == "2026-11"
    assert j[0]["reason"] == "anchors_predate_corporate_action"
    assert j[0]["target_price"] == pytest.approx(1411.2)
    assert "may already be wrong" in j[0]["why"]


def test_an_action_before_the_anchor_does_not_stop_the_remark(tmp_path, levels):
    """Bought 1 Sep, split 20 Sep, re-targeted on valuation 5 Oct: that
    target was set AFTER the split, on the new basis. It is re-marked."""
    e = _engine(tmp_path)
    pos = _legacy_stale_pos()
    pos.ca_applied = ["TCS|2026-09-20"]
    pos.val_target.update({"source": "retarget", "retargeted": True,
                           "retarget_date": "2026-10-05", "t_entry": 120.0,
                           "base": 120.0, "anchor_date": "2026-10-05",
                           "entry_fill_date": "2026-09-01"})
    e.portfolio.positions["TCS.NS"] = pos
    assert ca.val_target_unrestated(pos) == []
    e._valuation_pass({"TCS.NS": 101.0}, _hist("2026-11-02", 100.0), NOW_REMARK)
    assert pos.target_price == pytest.approx(141.12)
    assert not _journal(e, "VALUATION_REMARK")[-1].get("skipped")


# ------------------------------------------------------- the pure helper

def _action(ratio=10.0, ex="2026-10-21"):
    return {"symbol": "TCS", "ex_date": ex, "ratio": ratio, "kind": "split",
            "subject": "fixture"}


def test_restate_leaves_a_position_without_a_valuation_target_alone():
    pos = _pre_split_pos()
    for empty in ({}, None):
        pos.val_target = empty
        assert ca.restate_val_target(pos, _action()) is False
        assert pos.val_target == empty


@pytest.mark.parametrize("bad", [0, -2.0, float("nan"), float("inf"), "x", None])
def test_restate_refuses_a_ratio_that_is_not_a_positive_number(bad):
    pos = _pre_split_pos()
    before = dict(pos.val_target)
    assert ca.restate_val_target(pos, {**_action(), "ratio": bad}) is False
    assert pos.val_target == before
    assert ca.restate_val_target(pos, {"symbol": "TCS", "ex_date": "2026-10-21"}) is False
    assert pos.val_target == before


def test_restate_never_invents_a_number_that_was_not_there():
    pos = _pre_split_pos()
    pos.val_target.update({"k_atr_target": None, "base": 0, "old_target": "n/a"})
    pos.val_target["remarks"] = [{"month": "2026-09", "target": 1180.0, "close": None},
                                 "not a row"]
    assert ca.restate_val_target(pos, _action()) is True
    vt = pos.val_target
    assert vt["k_atr_target"] is None and vt["base"] == 0 and vt["old_target"] == "n/a"
    assert vt["t_entry"] == pytest.approx(120.0)
    assert vt["remarks"][0] == {"month": "2026-09", "target": pytest.approx(118.0),
                                "close": None}
    assert vt["remarks"][1] == "not a row"


def test_a_k_atr_and_a_retargeted_position_are_restated_too():
    """source k_atr carries only k_atr_target; a re-targeted one also keeps
    old_target (its k x ATR target before the valuation took over)."""
    pos = _pre_split_pos()
    pos.val_target = {"source": "k_atr", "k_atr_target": 1250.0,
                      "reason": "not_judged:unattractive"}
    # False: its stored target is restated, but it has no valuation ANCHOR
    assert ca.restate_val_target(pos, _action()) is False
    assert pos.val_target["k_atr_target"] == pytest.approx(125.0)
    assert pos.val_target["reason"] == "not_judged:unattractive"
    assert ca.val_target_unrestated(pos) == []          # no anchor: never "stale"

    pos = _pre_split_pos(source="retarget")
    pos.val_target.update({"retargeted": True, "retarget_date": "2026-10-05",
                           "old_target": 1250.0})
    assert ca.restate_val_target(pos, _action()) is True
    assert pos.val_target["old_target"] == pytest.approx(125.0)
    assert pos.val_target["retarget_date"] == "2026-10-05"


def test_a_failed_restatement_never_leaves_the_split_unstamped(tmp_path, levels,
                                                              monkeypatch):
    """A raise between the price fields and the ca_applied stamp would leave
    the position restated but unstamped - and the next pass would restate it
    AGAIN (qty x100 on a 1:10). The split is stamped whatever happens to the
    valuation target; the target is then named and not re-marked."""
    def boom(pos, action):
        raise RuntimeError("damaged valuation target")
    monkeypatch.setattr(ca, "restate_val_target", boom)
    e = _engine(tmp_path)
    pos = _pre_split_pos()
    e.portfolio.positions["TCS.NS"] = pos
    applied = _split(e, "2026-10-21")
    assert len(applied) == 1 and applied[0]["val_target_restated"] is False
    assert pos.qty == 1000 and pos.ca_applied == ["TCS|2026-10-21"]
    assert _split(e, "2026-10-21") == [] and pos.qty == 1000        # never twice
    assert pos.val_target["t_entry"] == 1200.0
    assert ca.val_target_unrestated(pos) == ["TCS|2026-10-21"]
    e._valuation_pass({"TCS.NS": 101.0}, _hist("2026-11-02", 100.0), NOW_REMARK)
    assert pos.target_price == pytest.approx(120.0)                 # not 1,411.20
    assert _journal(e, "VALUATION_REMARK")[-1]["reason"] == \
        "anchors_predate_corporate_action"


def _apply_to(tmp_path, name, val_target):
    """One 1:10 split through the engine on a position carrying `val_target`."""
    pos = _pre_split_pos()
    pos.ticker, pos.val_target = "INFY.NS", val_target
    e = _engine(tmp_path / name)
    e.portfolio.positions["INFY.NS"] = pos
    line = e.apply_corporate_actions(
        today=date(2026, 10, 21), now=datetime(2026, 10, 21, 5, 0),
        actions_for=lambda s: ca.parse_rows([{
            "symbol": "INFY", "exDate": "21-Oct-2026", "subject": SPLIT_1_TO_10,
            "source": "nse_api"}]))[0]
    return pos, line


def test_the_journal_line_says_the_valuation_anchor_moved_only_when_one_did(tmp_path, levels):
    e = _engine(tmp_path)
    pos = _pre_split_pos()
    e.portfolio.positions["TCS.NS"] = pos
    line = _split(e, "2026-10-21")[0]
    assert line["val_target_restated"] is True
    assert "the valuation target's own anchor" in line["why"]
    # THE PRODUCTION SHAPES THAT HAVE NO VALUATION TARGET. Every position
    # opened since item 19 carries a non-empty record, so the first cut's
    # "any non-empty dict" claimed an anchor moved on nearly every split.
    for name, record in [
            ("k_atr", {"source": "k_atr", "reason": "below_margin", "k_atr_target": 1250.0}),
            ("owner", {"source": "owner", "replaced": "valuation",
                       "reason": "hand-typed target on the order ticket"}),
            ("empty", {})]:
        other, line = _apply_to(tmp_path, name, record)
        assert line["val_target_restated"] is False, name
        assert "valuation target" not in line["why"], name
        assert other.qty == 1000 and other.ca_applied == ["INFY|2026-10-21"], name
    # ... while a k x ATR record's own stored target still moves with the shares
    other, _ = _apply_to(tmp_path, "k_atr2", {"source": "k_atr", "k_atr_target": 1250.0})
    assert other.val_target["k_atr_target"] == pytest.approx(125.0)
    assert other.val_target["corporate_actions"][0]["key"] == "INFY|2026-10-21"


@pytest.mark.parametrize("damaged", [5, "x", {"key": "TCS|2026-10-21"}, [1, None, "row"]])
def test_a_damaged_record_list_reads_as_nothing_recorded(damaged):
    """Fails toward "not restated" - the position is named - never a crash in
    the exit pass or on the Positions page."""
    pos = _pre_split_pos()
    pos.ca_applied = ["TCS|2026-10-21"]
    pos.val_target["corporate_actions"] = damaged
    assert ca.val_target_unrestated(pos) == ["TCS|2026-10-21"]
    assert ca.val_target_straddle(pos.val_target, "2026-09-30") == []
    assert ca.restate_val_target(pos, _action(ex="2026-10-23")) is True
    assert pos.val_target["corporate_actions"] == [
        {"key": "TCS|2026-10-23", "ex_date": "2026-10-23", "ratio": 10.0}]


def test_the_price_fields_named_are_the_ones_the_engine_writes():
    """A per-share field added to the valuation record later must be added to
    the restated set too. Every place that BUILDS or WRITES a key of that
    record is read as code - engine.py's two valuation builders, its k x ATR
    builders, the hand-set record in orders.py, and every `vt[...] = ...`
    assignment - and a key that is not a known non-price field fails here."""
    import ast
    from pathlib import Path
    root = Path(ca.__file__).resolve().parent
    sources = ("valuation", "retarget", "k_atr", "owner")
    keys, builders = set(), 0
    for name in ("engine.py", "orders.py"):
        tree = ast.parse(root.joinpath(name).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                pairs = {k.value: v for k, v in zip(node.keys, node.values)
                         if isinstance(k, ast.Constant)}
                src = pairs.get("source")
                is_record = (isinstance(src, ast.Constant) and src.value in sources
                             and ("reason" in pairs or "t_entry" in pairs))
                if is_record or ("t_entry" in pairs and "anchor_date" in pairs):
                    keys |= set(pairs)
                    builders += 1
            elif isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if (isinstance(tgt, ast.Subscript) and isinstance(tgt.value, ast.Name)
                            and tgt.value.id == "vt"
                            and isinstance(tgt.slice, ast.Constant)):
                        keys.add(tgt.slice.value)
    assert builders >= 5, f"only {builders} record builders found - the reader is broken"
    not_per_share = {"source", "asof", "verdict", "family", "sensex_entry",
                     "sector_entry", "sector_index", "beta", "entry_fill_date",
                     "anchor_date", "last_remark_month", "remarks", "exit_due",
                     "retargeted", "retarget_date", "reason", "replaced"}
    assert keys - not_per_share == set(ca.VAL_TARGET_PRICE_FIELDS)
    row = VE.remark_entry("2026-10", date(2026, 10, 30), 0.1, 0.15, 1.2, 141.12,
                          100.0, "IT")
    assert set(row) - {"month", "month_end", "sensex_move", "sector_move", "beta",
                       "sector_leg"} == set(ca.VAL_REMARK_PRICE_FIELDS)
    # this module may not import the valuation chain, so the two lists of
    # "what is a valuation target" are pinned equal here instead
    assert tuple(ca.VAL_TARGET_SOURCES) == tuple(VE.SOURCE_SET)


# ------------------------------- the review's findings, each pinned (4 - 8)

def _held_k_atr(target=1250.0):
    """Held on k x ATR at Rs 1,000: its record did not qualify at the buy."""
    pos = _pre_split_pos()
    pos.entry_date = datetime(2026, 9, 1)
    pos.target_price = target
    pos.val_target = {"source": "k_atr", "reason": "below_margin",
                      "k_atr_target": target}
    return pos


def _record(asof, base, **kw):
    r = {"ticker": "TCS.NS", "asof": asof, "verdict": "watch", "range_status": "OK",
         "base_target": base, "low": base * 0.8, "high": base * 1.2,
         "family": "earnings", "method": "pe", "sector_index": "IT", "beta": 1.2,
         "version": "2026-10-14", "drafted": False, "note": "fixture"}
    r.update(kw)
    return r


def test_a_record_valued_before_the_split_never_retargets_a_held_position(tmp_path, levels):
    """THE SECOND DOOR. Friday's record: base Rs 980 against an entry of
    Rs 1,000 - below the 5% margin, no valuation target. Monday the stock
    splits 1:10. The adjuster makes the entry Rs 100, and that same record now
    clears the margin ten times over: the position was re-targeted to Rs 980
    on a Rs 100 share, and re-marked from 980 every month after."""
    levels.records["TCS.NS"] = _record("2026-10-30", 980.0)
    e = _engine(tmp_path)
    pos = _held_k_atr()
    e.portfolio.positions["TCS.NS"] = pos
    # before the split the record does not qualify - nothing happens
    e._valuation_pass({"TCS.NS": 1000.0}, _hist("2026-10-30", 1000.0),
                      datetime(2026, 10, 30, 5, 0))
    assert pos.val_target["source"] == "k_atr" and pos.target_price == 1250.0
    _split(e, "2026-11-02", now=NOW_REMARK)
    assert pos.entry_price == pytest.approx(100.0)
    assert pos.target_price == pytest.approx(125.0)
    for hours in (0, 1):                      # two passes the same morning
        e._valuation_pass({"TCS.NS": 100.0}, _hist("2026-11-02", 100.0),
                          NOW_REMARK + timedelta(hours=hours))
    assert pos.val_target["source"] == "k_atr"            # NOT re-targeted
    assert pos.target_price == pytest.approx(125.0)       # not 980
    assert not _journal(e, "VALUATION_RETARGET")
    waiting = _journal(e, "VALUATION_RETARGET_WAITING")
    assert len(waiting) == 1                               # once a day a name
    assert waiting[0]["ticker"] == "TCS.NS"
    assert waiting[0]["record_asof"] == "2026-10-30"
    assert waiting[0]["corporate_actions"] == ["TCS|2026-11-02"]


def test_a_record_valued_on_or_after_the_ex_date_retargets_as_before(tmp_path, levels):
    """The guard waits for a fresh record; it does not switch the re-target
    off. The evening after the split the record is valued at the new price."""
    e = _engine(tmp_path)
    pos = _held_k_atr()
    e.portfolio.positions["TCS.NS"] = pos
    _split(e, "2026-11-02", now=NOW_REMARK)
    # a fresh record still below the margin: no target, and nothing "waiting"
    levels.records["TCS.NS"] = _record("2026-11-02", 98.0)
    e._valuation_pass({"TCS.NS": 100.0}, _hist("2026-11-03", 100.0),
                      datetime(2026, 11, 3, 5, 0))
    assert pos.val_target["source"] == "k_atr"
    assert not _journal(e, "VALUATION_RETARGET_WAITING")
    # a fresh record above it: re-targeted on the NEW basis
    levels.series[("sensex", None)] = _ser({"2026-11-02": 1105, "2026-11-03": 1110})
    levels.series[("sector", "IT")] = _ser({"2026-11-02": 580, "2026-11-03": 582})
    levels.records["TCS.NS"] = _record("2026-11-02", 112.0)
    e._valuation_pass({"TCS.NS": 100.0}, _hist("2026-11-03", 100.0),
                      datetime(2026, 11, 3, 6, 0))
    assert pos.val_target["source"] == "retarget"
    assert pos.target_price == pytest.approx(112.0)
    assert pos.val_target["t_entry"] == pytest.approx(112.0)
    assert ca.val_target_unrestated(pos) == []


def test_the_stale_check_reads_the_day_of_the_record_not_the_day_it_was_used():
    """A position the OLD code re-targeted through that door: split applied
    and target set the SAME morning (anchor = ex-date), from the record of the
    evening before. Dated by its anchor it looks healthy; dated by its record
    it is what it is - a pre-split base on a post-split position."""
    pos = _legacy_stale_pos(target=980.0)
    pos.ca_applied = ["TCS|2026-11-02"]
    pos.val_target.update({"source": "retarget", "retargeted": True,
                           "retarget_date": "2026-11-02", "asof": "2026-10-30",
                           "anchor_date": "2026-11-02", "t_entry": 980.0, "base": 980.0})
    assert ca.val_target_basis_day(pos.val_target) == "2026-10-30"
    assert ca.val_target_unrestated(pos) == ["TCS|2026-11-02"]
    # the same position with a record valued on the ex-date is healthy
    pos.val_target["asof"] = "2026-11-02"
    assert ca.val_target_unrestated(pos) == []
    # a record with no asof falls back to the day the target was set
    pos.val_target.pop("asof")
    assert ca.val_target_basis_day(pos.val_target) == "2026-11-02"
    assert ca.val_target_unrestated(pos) == []
    pos.val_target["anchor_date"] = "2026-10-05"
    assert ca.val_target_unrestated(pos) == ["TCS|2026-11-02"]
    # nothing dated = nothing claimed
    assert ca.applied_after(pos, "") == [] and ca.applied_after(pos, None) == []
    assert ca.val_target_basis_day(None) == ""


def test_a_late_applied_action_does_not_divide_a_close_already_on_the_new_basis():
    """The owner's audit restatement applies an action with no five-session
    limit. By then a re-mark row for a month-end AFTER the ex-date exists: its
    target was computed from the old anchor (old scale - divide it), its close
    was read off a post-split bar (already right - leave it)."""
    before_ex = {"month": "2026-09", "month_end": "2026-09-30", "sensex_move": 0.02,
                 "sector_move": 0.03, "beta": 1.2, "target": 1180.0, "close": 990.0,
                 "sector_leg": "IT"}
    after_ex = {"month": "2026-10", "month_end": "2026-10-30", "sensex_move": 0.10,
                "sector_move": 0.15, "beta": 1.2, "target": 1411.2, "close": 100.0,
                "sector_leg": "IT"}
    undated = {"month": "2026-08", "target": 1150.0, "close": 980.0}
    pos = _pre_split_pos(anchor="2026-09-01", entry_date="2026-09-01",
                         remarks=[undated, before_ex, after_ex])
    pos.target_price = 1411.2
    body = ca.apply_to_position(pos, _action(ex="2026-10-21"))
    assert body["val_target_restated"] is True
    rows = pos.val_target["remarks"]
    assert rows[1]["target"] == pytest.approx(118.0)
    assert rows[1]["close"] == pytest.approx(99.0)          # before the ex-date
    assert rows[2]["target"] == pytest.approx(141.12)
    assert rows[2]["close"] == pytest.approx(100.0)         # NOT 10.0
    assert rows[0]["target"] == pytest.approx(115.0)
    assert rows[0]["close"] == 980.0                        # undated: left alone
    assert pos.target_price == pytest.approx(141.12)
    assert pos.val_target["t_entry"] == pytest.approx(120.0)


@pytest.mark.parametrize("damage", ["last_mark", "orig_qty"])
def test_a_damaged_secondary_record_never_leaves_the_split_unstamped(tmp_path, levels,
                                                                     damage):
    """Two more places sat between the price fields and the stamp. Either
    raising left the position restated but unstamped - restated AGAIN on the
    next pass - and lost the caller its cash credit and its journal line."""
    e = _engine(tmp_path)
    pos = _pre_split_pos()
    if damage == "last_mark":
        # a VALID mark (so it is read) whose action list is not a list
        pos.last_mark = {"price": 1010.0, "source": "upstox_ltp",
                         "received_at": "2026-10-20T10:00:00", "corporate_actions": 5}
    else:
        pos.orig_qty = "not a number"
    e.portfolio.positions["TCS.NS"] = pos
    applied = _split(e, "2026-10-21")
    assert len(applied) == 1                                # the body came back
    assert pos.qty == 1000 and pos.entry_price == pytest.approx(100.0)
    assert pos.ca_applied == ["TCS|2026-10-21"]
    assert pos.val_target["t_entry"] == pytest.approx(120.0)   # the rest still ran
    assert _split(e, "2026-10-21") == [] and pos.qty == 1000   # never twice
    assert len(_journal(e, "CORPORATE_ACTION_APPLIED")) == 1
    if damage == "last_mark":
        # the mark itself is still restated; its damaged list reads as empty
        assert pos.last_mark["price"] == pytest.approx(101.0)
        assert pos.last_mark["corporate_actions"] == ["TCS|2026-10-21"]


@pytest.mark.parametrize("missing", ["symbol", "ex_date", "subject", "kind", "ratio"])
def test_a_malformed_action_raises_before_the_position_is_touched(missing):
    """Everything the stamp and the body need is read first: a malformed
    action must fail with the position UNCHANGED, never half restated."""
    pos = _pre_split_pos()
    before = json.dumps(pos.to_dict(), default=str, sort_keys=True)
    action = _action()
    action.pop(missing)
    with pytest.raises((KeyError, TypeError, ValueError)):
        ca.apply_to_position(pos, action)
    assert json.dumps(pos.to_dict(), default=str, sort_keys=True) == before
