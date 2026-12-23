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
     morning after (Rs 980 on a Rs 100 share) - a position that has been
     through a split is not re-targeted from a valuation at all now;
  5. "the valuation anchor moved" was claimed for k x ATR and hand-set
     records, which have none;
  6. a late-applied action divided a history close that was already on the
     new basis;
  7. the month was judged against whatever bar stood in for a missing
     month-end bar, which can predate an ex-date inside the month;
  8. two more places between the price fields and the stamp could raise.

A SECOND PASS (three readers on the fix-up, and a read of the code that writes
the evening records) found two faults IN THE REVIEW FIXES, pinned at the end:

  9. dating "already affected" positions by their record would have frozen a
     HEALTHY target for good - a record's `asof` is the date of the price it
     was valued at, and after the history re-fetch that bar is back-adjusted.
     Two classes now: certain (skipped) and suspect (re-marked, flagged);
 10. a late-applied action divided an anchor that was ALREADY on the new
     basis - permanently low by the ratio, where the old code self-healed at
     the next re-mark. Only what is still on the old basis is divided.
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
    # row S29: the market's splits since 2024 are known, none for these names
    monkeypatch.setattr(ca, "_SHARE_LOG", {"schema": 1, "day": "2099-01-01", "from": "2024-01-01", "rows": []})
    monkeypatch.setattr(ca, "_WINDOW", {})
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


def _split(e, ex: str, now: datetime = None, subject: str = SPLIT_1_TO_10, quotes=None, asked=None) -> list:
    """Apply through the ENGINE's adjuster - the route production uses."""
    return e.apply_corporate_actions(
        today=date.fromisoformat(ex), actions_for=lambda s: _row(ex, subject),
        now=now or datetime.fromisoformat(ex + "T05:00:00"), quotes=quotes, asked=asked)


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
        {"key": "TCS|2026-10-21", "ex_date": "2026-10-21", "ratio": 10.0,
         "anchors_restated": True}]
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
    assert "has already written a wrong one" in j[0]["why"]


def test_a_target_set_AFTER_the_action_is_still_remarked(tmp_path, levels):
    """Bought 1 Sep, split 21 Sep, re-targeted on valuation 5 Oct (by the old
    code). That target was set AFTER the split: it is not in the certain
    class, so its re-mark is not stopped - it is flagged for a look."""
    e = _engine(tmp_path)
    pos = _legacy_stale_pos()
    pos.entry_date = datetime(2026, 9, 1)
    pos.ca_applied = ["TCS|2026-09-21"]
    pos.val_target.update({"source": "retarget", "retargeted": True,
                           "retarget_date": "2026-10-05", "t_entry": 120.0,
                           "base": 120.0, "asof": "2026-10-02",
                           "anchor_date": "2026-10-05",
                           "entry_fill_date": "2026-09-01"})
    e.portfolio.positions["TCS.NS"] = pos
    assert ca.val_target_unrestated(pos) == []
    assert ca.val_target_suspect(pos) == ["TCS|2026-09-21"]
    e._valuation_pass({"TCS.NS": 101.0}, _hist("2026-11-02", 100.0), NOW_REMARK)
    assert pos.target_price == pytest.approx(141.12)
    line = _journal(e, "VALUATION_REMARK")[-1]
    assert not line.get("skipped")
    assert line["check"] == "target_set_right_after_corporate_action"


def test_a_split_after_the_month_end_with_no_stored_bar_waits_then_uses_the_live_price(
        tmp_path, levels):
    """Only a STORED bar can be on the old basis. With none reaching the
    month-end the month waits for one, exactly as a position with no split
    does; after the wait the pass's own live price is used - that one is on
    the current basis, so the comparison is valid and it IS made."""
    levels.series[("sensex", None)] = _ser({"2026-10-05": 1000, "2026-10-30": 800,
                                            "2026-11-02": 790, "2026-11-09": 792})
    levels.series[("sector", "IT")] = _ser({"2026-10-05": 500, "2026-10-30": 400,
                                            "2026-11-02": 398, "2026-11-09": 399})
    e = _engine(tmp_path)
    pos = _pre_split_pos()
    e.portfolio.positions["TCS.NS"] = pos
    _split(e, "2026-11-02", now=NOW_REMARK)
    short = _hist("2026-10-29", 1000.0)                 # the store stops a day early
    assert e._month_end_bar("TCS.NS", short, date(2026, 10, 30), {"TCS.NS": 96.0}) == \
        (96.0, "live_mark", None)
    e._valuation_pass({"TCS.NS": 96.0}, short, NOW_REMARK)
    assert pos.target_price == pytest.approx(120.0)                 # waits, untouched
    assert pos.val_target["last_remark_month"] is None
    assert len(_journal(e, "VALUATION_REMARK_WAITING")) == 1
    assert not _journal(e, "VALUATION_REMARK")
    late = NOW_REMARK + timedelta(days=VE.REMARK_CLOSE_WAIT_DAYS + 2)
    e._valuation_pass({"TCS.NS": 96.0}, short, late)
    line = _journal(e, "VALUATION_REMARK")[-1]
    assert pos.target_price == pytest.approx(91.2)                  # 120 x 0.76
    assert line["close_source"] == "live_mark" and line["close"] == pytest.approx(96.0)
    assert "judgement" not in line                                  # judged
    assert pos.val_target["exit_due"] is True                       # 91.20 <= 96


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


def test_a_valuation_record_with_no_usable_anchor_says_no_anchor_moved():
    """Its source alone is not enough: nothing was divided."""
    pos = _pre_split_pos()
    pos.val_target.update({"t_entry": None, "base": 0})
    assert ca.restate_val_target(pos, _action()) is False
    assert pos.val_target["t_entry"] is None and pos.val_target["base"] == 0
    assert pos.val_target["k_atr_target"] == pytest.approx(125.0)   # still restated
    assert pos.val_target["corporate_actions"][0]["key"] == "TCS|2026-10-21"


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
    # a k x ATR record is never "stale" or "suspect" - even dated, with an
    # absorbed action after that date: it has no valuation target to be wrong
    pos.ca_applied = ["TCS|2026-10-21"]
    pos.val_target.update({"anchor_date": "2026-10-05", "asof": "2026-10-02"})
    assert ca.applied_after(pos, "2026-10-05") == ["TCS|2026-10-21"]
    assert ca.val_target_unrestated(pos) == []
    assert ca.val_target_suspect(pos) == []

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
        {"key": "TCS|2026-10-23", "ex_date": "2026-10-23", "ratio": 10.0,
         "anchors_restated": True}]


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
                     "exit_due_month",   # row S28 (23 Dec 2026): the month that set the mark - not a price
                     "retargeted", "retarget_date", "reason", "replaced"}
    assert keys - not_per_share == set(ca.VAL_TARGET_PRICE_FIELDS)
    row = VE.remark_entry("2026-10", date(2026, 10, 30), 0.1, 0.15, 1.2, 141.12,
                          100.0, "IT")
    assert set(row) - {"month", "month_end", "sensex_move", "sector_move", "beta",
                       "sector_leg"} == set(ca.VAL_REMARK_PRICE_FIELDS)
    # this module may not import the valuation chain, so the two lists of
    # "what is a valuation target" are pinned equal here instead
    assert tuple(ca.VAL_TARGET_SOURCES) == tuple(VE.SOURCE_SET)
    # the row-field list is what restate_val_target loops over - a field in it
    # that the function does not divide would make this pin toothless
    probe = _pre_split_pos(remarks=[{"month": "2026-09", "month_end": "2026-09-30",
                                     **{f: 1000.0 for f in ca.VAL_REMARK_PRICE_FIELDS}}])
    ca.restate_val_target(probe, _action())
    assert all(probe.val_target["remarks"][0][f] == pytest.approx(100.0)
               for f in ca.VAL_REMARK_PRICE_FIELDS)
    # the two bases partition the price fields, and nothing sits in both
    assert set(ca.VAL_RECORD_BASIS_FIELDS) == {"base", "t_entry"}
    assert set(ca.VAL_POSITION_BASIS_FIELDS) == {"k_atr_target", "old_target"}
    assert (set(ca.VAL_RECORD_BASIS_FIELDS) | set(ca.VAL_POSITION_BASIS_FIELDS)
            == set(ca.VAL_TARGET_PRICE_FIELDS))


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
         "version": "2026-10-14", "drafted": False, "note": "fixture",
         "statement_period_end": "2026-03-31"}
    r.update(kw)
    return r


def test_a_position_that_has_been_through_a_split_is_never_retargeted(tmp_path, levels):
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
    assert not _journal(e, "VALUATION_RETARGET_HELD_BACK")
    _split(e, "2026-11-02", now=NOW_REMARK)
    assert pos.entry_price == pytest.approx(100.0)
    assert pos.target_price == pytest.approx(125.0)
    for hours in (0, 1):                      # two passes the same morning
        e._valuation_pass({"TCS.NS": 100.0}, _hist("2026-11-02", 100.0),
                          NOW_REMARK + timedelta(hours=hours))
    assert pos.val_target["source"] == "k_atr"            # NOT re-targeted
    assert pos.target_price == pytest.approx(125.0)       # not 980
    assert not _journal(e, "VALUATION_RETARGET")
    held = _journal(e, "VALUATION_RETARGET_HELD_BACK")
    assert len(held) == 1 and held[0]["ticker"] == "TCS.NS"
    assert held[0]["record_asof"] == "2026-10-30" and held[0]["record_base"] == 980.0
    assert held[0]["entry_price"] == pytest.approx(100.0)
    assert held[0]["corporate_actions"] == ["TCS|2026-11-02"]
    assert pos.val_target["retarget_held_back"] == ["TCS|2026-11-02"]


def test_a_newer_record_does_not_reopen_the_door(tmp_path, levels):
    """The second pass of this fix waited for "a record valued on or after the
    ex-date". That only DELAYS the fault: a record's date is the date of the
    price it was valued at, while its base comes from per-share figures in the
    company's statements at whatever share count they carried when fetched
    (TRENT's FY26 EPS in the committed statements is still on the pre-bonus
    share count two months after its bonus). The evening after the split the
    record reads a fresh date and the SAME base. So a position that has
    absorbed an action is not re-targeted at all - and it is said once, not
    every day."""
    e = _engine(tmp_path)
    pos = _held_k_atr()
    e.portfolio.positions["TCS.NS"] = pos
    _split(e, "2026-11-02", now=NOW_REMARK)
    # the evening record: valued at the post-split price, base unchanged
    levels.records["TCS.NS"] = _record("2026-11-02", 980.0, price=100.0)
    for day in (3, 4, 5):
        e._valuation_pass({"TCS.NS": 100.0}, _hist(f"2026-11-0{day}", 100.0),
                          datetime(2026, 11, day, 5, 0))
    assert pos.val_target["source"] == "k_atr"
    assert pos.target_price == pytest.approx(125.0)
    assert not _journal(e, "VALUATION_RETARGET")
    assert len(_journal(e, "VALUATION_RETARGET_HELD_BACK")) == 1     # once, not daily
    # even a record that WOULD be right is not used - the app cannot tell
    levels.records["TCS.NS"] = _record("2026-11-05", 112.0, price=100.0)
    e._valuation_pass({"TCS.NS": 100.0}, _hist("2026-11-06", 100.0),
                      datetime(2026, 11, 6, 5, 0))
    assert pos.val_target["source"] == "k_atr"
    assert len(_journal(e, "VALUATION_RETARGET_HELD_BACK")) == 1


def test_a_position_with_no_corporate_action_is_retargeted_exactly_as_before(tmp_path, levels):
    """The guard is specific: the same harness, no split, re-targets."""
    levels.series[("sensex", None)] = _ser({"2026-11-02": 1105, "2026-11-03": 1110})
    levels.series[("sector", "IT")] = _ser({"2026-11-02": 580, "2026-11-03": 582})
    levels.records["TCS.NS"] = _record("2026-11-02", 1120.0, price=1000.0)
    e = _engine(tmp_path)
    pos = _held_k_atr()
    e.portfolio.positions["TCS.NS"] = pos
    e._valuation_pass({"TCS.NS": 1000.0}, _hist("2026-11-03", 1000.0),
                      datetime(2026, 11, 3, 5, 0))
    assert pos.val_target["source"] == "retarget"
    assert pos.target_price == pytest.approx(1120.0)
    assert pos.val_target["t_entry"] == pytest.approx(1120.0)
    assert len(_journal(e, "VALUATION_RETARGET")) == 1
    assert not _journal(e, "VALUATION_RETARGET_HELD_BACK")
    assert "retarget_held_back" not in pos.val_target


def _set_after_split(asof, anchor, t_entry):
    """A position the OLD code re-targeted after a split it had absorbed."""
    pos = _legacy_stale_pos(target=t_entry)
    pos.ca_applied = ["TCS|2026-10-21"]
    pos.val_target.update({"source": "retarget", "retargeted": True,
                           "retarget_date": anchor, "asof": asof, "anchor_date": anchor,
                           "t_entry": t_entry, "base": t_entry})
    return pos


def test_only_a_target_set_BEFORE_the_action_is_certainly_stale():
    """Two classes. CERTAIN: the target existed when the action was applied
    (ex-date after the day it was set) - its anchors are on the old basis.
    SUSPECT: set on or after the ex-date from a record valued before it - a
    second-door product (980 on a Rs 100 share) OR a healthy target whose
    record was valued at a back-adjusted bar. The dates cannot tell."""
    certain = _legacy_stale_pos()                      # anchor 10-05, ex 10-21
    assert ca.val_target_unrestated(certain) == ["TCS|2026-10-21"]
    assert ca.val_target_suspect(certain) == []

    broken = _set_after_split("2026-10-20", "2026-10-21", 980.0)    # same morning
    healthy = _set_after_split("2026-10-20", "2026-10-22", 112.0)   # next day
    for pos in (broken, healthy):
        assert ca.val_target_unrestated(pos) == []     # NOT frozen
        assert ca.val_target_suspect(pos) == ["TCS|2026-10-21"]

    # a record valued ON or after the ex-date is still only "may be": its date
    # is the date of the price, not of the statements behind the base
    later = _set_after_split("2026-10-21", "2026-10-22", 112.0)
    undated = _set_after_split("", "2026-10-22", 112.0)
    for pos in (later, undated):
        assert ca.val_target_unrestated(pos) == []
        assert ca.val_target_suspect(pos) == ["TCS|2026-10-21"]
    # an action the record names WITH its anchors restated is neither
    restated = _pre_split_pos()
    ca.apply_to_position(restated, _action())
    assert ca.val_target_unrestated(restated) == [] and ca.val_target_suspect(restated) == []
    # a k x ATR or hand-set record has no valuation target to doubt
    for source in ("k_atr", "owner", ""):
        other = _set_after_split("2026-10-20", "2026-10-21", 980.0)
        other.val_target["source"] = source
        assert ca.val_target_suspect(other) == []
    # nothing dated = nothing claimed, and a key that carries no date is not
    # "after" every day
    assert ca.applied_after(certain, "") == [] and ca.applied_after(certain, None) == []
    odd = _legacy_stale_pos()
    odd.ca_applied = ["BADKEY", "TCS|soon", "", "TCS|2026-10-21"]
    assert ca.applied_after(odd, "2026-10-05") == ["TCS|2026-10-21"]
    assert ca.val_target_unrestated(odd) == ["TCS|2026-10-21"]


def test_a_suspect_target_is_still_remarked_and_named_for_a_look(tmp_path, levels):
    """Freezing it would stop a HEALTHY target's re-mark for good. It is
    re-marked exactly as any other, and the journal line asks for a look."""
    e = _engine(tmp_path)
    pos = _set_after_split("2026-10-02", "2026-10-05", 120.0)
    pos.ca_applied = ["TCS|2026-10-05"]                # ex-date == the day it was set
    e.portfolio.positions["TCS.NS"] = pos
    assert ca.val_target_suspect(pos) == ["TCS|2026-10-05"]
    e._valuation_pass({"TCS.NS": 101.0}, _hist("2026-11-02", 100.0), NOW_REMARK)
    assert pos.target_price == pytest.approx(141.12)                  # re-marked
    assert pos.val_target["last_remark_month"] == "2026-10"
    j = _journal(e, "VALUATION_REMARK")
    assert len(j) == 1 and not j[0].get("skipped")
    assert j[0]["check"] == "target_set_right_after_corporate_action"
    assert j[0]["set_after"] == ["TCS|2026-10-05"]
    assert "CHECK THIS TARGET" in j[0]["why"]
    # an ordinary position's line carries no such note
    plain = _engine(tmp_path / "plain")
    other = _pre_split_pos()
    other.entry_price, other.target_price, other.qty = 100.0, 120.0, 1000
    other.val_target.update({"t_entry": 120.0, "base": 120.0})
    plain.portfolio.positions["TCS.NS"] = other
    plain._valuation_pass({"TCS.NS": 101.0}, _hist("2026-11-02", 100.0), NOW_REMARK)
    line = _journal(plain, "VALUATION_REMARK")[0]
    assert "check" not in line and "CHECK THIS TARGET" not in line["why"]


def test_a_late_applied_action_never_divides_an_anchor_already_on_the_new_basis(tmp_path, levels):
    """A 1:10 bonus (x1.1), ex-date 10 Nov, that the app learns of late. In
    the gap the position - still un-restated - is re-targeted from a record
    valued on 12 Nov, i.e. at a post-bonus price: t_entry 1,100 is ALREADY on
    the new basis. The action is then applied. Dividing the anchor again
    would leave every later re-mark low by the ratio - an early take-profit
    and a false VAL_TARGET_DOWN - where the old code healed at the next
    re-mark. The position-basis fields still move with the position."""
    pos = _pre_split_pos(source="retarget")
    pos.entry_date = datetime(2026, 9, 1)
    pos.target_price = 1100.0
    pos.val_target.update({"retargeted": True, "retarget_date": "2026-11-13",
                           "asof": "2026-11-12", "anchor_date": "2026-11-13",
                           "t_entry": 1100.0, "base": 1100.0,
                           "old_target": 1250.0, "k_atr_target": 1250.0,
                           "remarks": [{"month": "2026-11", "month_end": "2026-11-30",
                                        "target": 1122.0, "close": 905.0}]})
    body = ca.apply_to_position(pos, _action(ratio=1.1, ex="2026-11-10"))
    vt = pos.val_target
    assert vt["t_entry"] == 1100.0 and vt["base"] == 1100.0          # NOT 1,000
    assert vt["remarks"][0]["target"] == 1122.0                      # derived from t_entry
    assert vt["remarks"][0]["close"] == 905.0                        # a post-ex bar
    assert vt["old_target"] == pytest.approx(1250.0 / 1.1)           # the position's own
    assert vt["k_atr_target"] == pytest.approx(1250.0 / 1.1)
    assert body["val_target_restated"] is False                      # no anchor moved
    assert vt["corporate_actions"] == [
        {"key": "TCS|2026-11-10", "ex_date": "2026-11-10", "ratio": 1.1,
         "anchors_restated": False}]
    assert pos.qty == 110 and pos.entry_price == pytest.approx(1000.0 / 1.1)
    # not frozen - but the app cannot be sure which basis that record was on,
    # so the position is flagged for a look
    assert ca.val_target_unrestated(pos) == []
    assert ca.val_target_suspect(pos) == ["TCS|2026-11-10"]
    # the same action on a record valued BEFORE the ex-date divides it
    early = _pre_split_pos(source="retarget")
    early.val_target.update({"asof": "2026-11-09", "anchor_date": "2026-11-09",
                             "t_entry": 1100.0, "base": 1100.0})
    assert ca.restate_val_target(early, _action(ratio=1.1, ex="2026-11-10")) is True
    assert early.val_target["t_entry"] == pytest.approx(1000.0)
    # ... and one valued ON the ex-date is on the new basis
    same_day = _pre_split_pos(source="retarget")
    same_day.val_target.update({"asof": "2026-11-10", "anchor_date": "2026-11-11",
                                "t_entry": 1100.0, "base": 1100.0})
    assert ca.restate_val_target(same_day, _action(ratio=1.1, ex="2026-11-10")) is False
    assert same_day.val_target["t_entry"] == 1100.0


def test_a_raising_evidence_record_never_costs_the_cash_credit_or_the_journal(
        tmp_path, levels, monkeypatch):
    """engine.apply_corporate_actions: the evidence amendment sat between the
    restatement and `cash +=`. A raise there left the position restated and
    stamped with no fractional credit, no journal line and no history
    re-fetch (which is found from that line)."""
    from trading import engine as engine_mod

    def boom(*a, **k):
        raise KeyError("trade_id")
    monkeypatch.setattr(engine_mod.de, "amendment", boom)
    e = _engine(tmp_path)
    pos = _pre_split_pos()
    pos.qty = 101                                       # x1.1 leaves 0.1 of a share
    e.portfolio.positions["TCS.NS"] = pos
    cash = e.portfolio.cash
    due = set(engine_mod.CA_REFETCH_DUE)
    try:
        applied = _split(e, "2026-10-21", subject="Bonus 1:10", quotes={}, asked=["TCS.NS"])      # asked, no price came
        assert "TCS.NS" in engine_mod.CA_REFETCH_DUE
    finally:
        engine_mod.CA_REFETCH_DUE.clear()
        engine_mod.CA_REFETCH_DUE.update(due)
    assert len(applied) == 1 and pos.qty == 111
    assert applied[0]["cash_credit"] > 0
    assert e.portfolio.cash == pytest.approx(cash + applied[0]["cash_credit"])
    assert len(_journal(e, "CORPORATE_ACTION_APPLIED")) == 1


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
    # Row S20 (15 Dec): a holding with a mark from before the ex-date has an
    # old-basis reference, so a split the price can tell is applied only when a
    # price confirms it - this test hands the pass's confirming quote
    from trading import quote_evidence as qe
    at = datetime(2026, 10, 21, 5, 0)
    confirm = qe.QuoteBatch({"TCS.NS": 101.0}, evidence={"TCS.NS": qe.make(101.0, "upstox", at)})
    applied = _split(e, "2026-10-21", quotes=confirm)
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
