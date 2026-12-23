"""Row S28 (EXR-11, 23 Dec 2026): the "valuation target down" sale mark
follows the newest monthly judgement.

A month-end re-mark that puts the target at or under the close marks the
holding for sale at the next in-session pass. When that sale could not happen
(no price anyone could trade at, the exit switched off) the mark stayed for
ever, so a later month that judged the target healthy still sold it. A newer
real judgement now removes the mark; a month that compared nothing does not.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd
import pytest

from trading import valuation_exit as VE
from trading.paper import PaperPosition
from trading.tests.test_valuation_exit_2026_10_21 import (  # noqa: F401  (readers is a fixture)
    NOW_REMARK, _engine, _hist, _journal, _month_levels, _refresh_engine, _ser, _val_pos, readers)


def _marked(month="2026-09", **kw):
    """A holding an earlier month marked for sale and nobody could sell."""
    pos = _val_pos(anchor="2026-09-04", **kw)
    pos.val_target["exit_due"] = True
    if month:
        pos.val_target["exit_due_month"] = month
    pos.val_target["last_remark_month"] = "2026-09"
    return pos


@pytest.fixture
def book(tmp_path, readers):
    lv = _month_levels()
    for key, first in ((("sensex", None), 1000), (("sector", "IT"), 500), (("nifty", None), 200)):
        lv[key] = pd.concat([_ser({"2026-09-04": first}), lv[key]]).sort_index()
    readers["levels"].series = lv
    e = _engine(tmp_path)

    def put(pos):
        e.portfolio.positions["TCS.NS"] = pos
        return pos
    return e, lv, put


def _last(e):
    return _journal(e, "VALUATION_REMARK")[-1]


# ---- the approved rule: a newer month that judges the target healthy removes it

def test_a_newer_healthy_judgement_removes_the_old_sale_mark(book):
    e, _lv, put = book
    pos = put(_marked())
    # October: target 141.12 against a month-end close of 100 -> hold
    e._valuation_pass({"TCS.NS": 101.0}, _hist(100.0), NOW_REMARK)
    vt = pos.val_target
    assert pos.target_price == pytest.approx(141.12)
    assert vt["exit_due"] is False and "exit_due_month" not in vt
    line = _last(e)
    assert line["exit_due"] is False
    assert line["exit_due_cleared"] is True and line["exit_due_was_set_for"] == "2026-09"
    assert "Above the 2026-10-30 close 100.00" in line["why"] and line["close_day"] == "2026-10-30"
    assert "sale mark set for 2026-09 is removed" in line["why"]
    amend = [x for x in _journal(e, "TRADE_AMENDMENT")][-1]
    assert "exit_due_cleared" in str(amend)


def test_the_holding_is_kept_at_the_next_pass_once_the_mark_is_gone(tmp_path, monkeypatch, readers):
    """The whole path: marked while the exit switch was off across a month
    end, switched back on, the newer month judges it healthy - no sale."""
    e, pos = _refresh_engine(tmp_path, monkeypatch, readers)
    ist = datetime.utcnow() + timedelta(hours=5, minutes=30)
    month = VE.month_closed(ist.date(), None)
    me = VE.month_end(month)
    before = me - timedelta(days=60)
    readers["levels"].series = {k: _ser({before: a, me: b, ist.date(): b}) for k, a, b in (
        (("sensex", None), 1000, 1100), (("sector", "IT"), 500, 550), (("nifty", None), 200, 220))}
    pos.val_target.update(exit_due=True, exit_due_month="2020-01", last_remark_month="2020-01",
                          anchor_date=before.isoformat(), t_entry=200.0)
    e.cfg.valuation_exit_enabled = False
    e.refresh()
    assert "TCS.NS" in e.portfolio.positions and pos.val_target["exit_due"] is True
    e.cfg.valuation_exit_enabled = True
    e.refresh()
    assert _last(e)["month"] == month and _last(e)["exit_due_cleared"] is True
    assert "TCS.NS" in e.portfolio.positions
    assert not [t for t in e.portfolio.trades if t.reason == "VAL_TARGET_DOWN"]


def test_a_mark_set_before_this_change_carries_no_month_and_still_clears(book):
    e, _lv, put = book
    pos = put(_marked(month=None))
    e._valuation_pass({"TCS.NS": 101.0}, _hist(100.0), NOW_REMARK)
    assert pos.val_target["exit_due"] is False
    line = _last(e)
    assert line["exit_due_cleared"] is True and line["exit_due_was_set_for"] is None
    assert "sale mark set by an earlier month is removed" in line["why"]


# ---- what must NOT remove it

def test_a_newer_month_that_is_down_again_keeps_the_mark_and_dates_it(book):
    e, lv, put = book
    lv[("sensex", None)] = _ser({"2026-09-04": 1000, "2026-10-30": 800, "2026-11-02": 790})
    lv[("sector", "IT")] = _ser({"2026-09-04": 500, "2026-10-30": 400, "2026-11-02": 398})
    pos = put(_marked())
    e._valuation_pass({"TCS.NS": 96.0}, _hist(95.0), NOW_REMARK)          # 91.20 <= 95
    assert pos.val_target["exit_due"] is True and pos.val_target["exit_due_month"] == "2026-10"
    line = _last(e)
    assert line["exit_due"] is True and "exit_due_cleared" not in line


def test_a_month_a_split_straddles_judges_nothing_and_keeps_the_mark(book):
    e, _lv, put = book
    pos = put(_marked())
    # a bonus that took effect after the stored month-end bar
    pos.val_target["corporate_actions"] = [{"key": "TCS|2026-11-02", "ex_date": "2026-11-02", "ratio": 2.0}]
    e._valuation_pass({"TCS.NS": 101.0}, _hist(100.0), NOW_REMARK)
    assert pos.val_target["last_remark_month"] == "2026-10"               # the target did move
    assert pos.val_target["exit_due"] is True and pos.val_target["exit_due_month"] == "2026-09"
    line = _last(e)
    assert line["judgement"] == "skipped_corporate_action"
    assert line["exit_due"] is True and "exit_due_cleared" not in line    # the line says what the position holds
    assert "sale mark set for 2026-09 stays" in line["why"]


def test_a_month_with_no_close_and_no_price_judges_nothing_and_says_so(book):
    e, _lv, put = book
    pos = put(_marked())
    late = datetime(2026, 11, 12, 4, 0)                                     # past the wait for the close
    assert (late.date() - VE.month_end("2026-10")).days > VE.REMARK_CLOSE_WAIT_DAYS
    e._valuation_pass({}, {}, late)
    assert pos.val_target["last_remark_month"] == "2026-10"
    assert pos.val_target["exit_due"] is True and pos.val_target["exit_due_month"] == "2026-09"
    line = _last(e)
    assert line["close"] is None and line["judgement"] == "skipped_no_close"
    assert "Above" not in line["why"]                                      # the old line claimed a check never made
    assert "Not judged this month" in line["why"] and "stays" in line["why"]


@pytest.mark.parametrize("state,goes", [("waiting", False), ("unconfirmed", False), ("duplicate", False),
                                        ("applied", True), ("ruled_out", True)])
def test_a_split_still_being_checked_keeps_the_mark(book, state, goes):
    """The stored close can already be divided while the holding is not: a true
    'down' then reads as 'held' (review of 23 Dec). Only a settled action may
    let the mark go."""
    e, _lv, put = book
    pos = put(_marked())
    pos.ca_pending = {"TCS|2026-11-02": {"state": state, "ratio": 2.0, "ex_date": "2026-11-02"}}
    e._valuation_pass({"TCS.NS": 101.0}, _hist(100.0), NOW_REMARK)
    assert pos.val_target["last_remark_month"] == "2026-10"
    assert pos.val_target["exit_due"] is (not goes)
    line = _last(e)
    assert line["exit_due"] is (not goes) and bool(line.get("exit_due_cleared")) is goes
    assert ("still being checked" in line["why"]) is (not goes)


def test_an_unmarked_holding_with_no_close_is_not_called_held_above_the_close(book):
    e, _lv, put = book
    pos = put(_marked())
    pos.val_target.update(exit_due=False); pos.val_target.pop("exit_due_month")
    e._valuation_pass({}, {}, datetime(2026, 11, 12, 4, 0))
    line = _last(e)
    assert line["exit_due"] is False and "Not judged this month" in line["why"]
    assert "sale mark" not in line["why"]


@pytest.mark.parametrize("case", ["sensex_missing", "own_close_waiting", "leg_missing", "legacy_split", "switch_off"])
def test_a_month_that_could_not_be_marked_leaves_the_sale_mark_alone(book, case):
    e, lv, put = book
    pos = put(_marked())
    prices, hist, when = {"TCS.NS": 101.0}, _hist(100.0), NOW_REMARK
    if case == "sensex_missing":
        lv[("sensex", None)] = _ser({"2026-09-04": 1000, "2026-10-29": 1090})
    elif case == "own_close_waiting":
        hist = {}
    elif case == "leg_missing":
        del lv[("sector", "IT")]; del lv[("nifty", None)]
        pos.val_target["sector_entry"] = None
    elif case == "legacy_split":
        pos.ca_applied = ["TCS|2026-10-20"]                                  # absorbed, target never restated
    elif case == "switch_off":
        e.cfg.valuation_exit_enabled = False
    e._valuation_pass(prices, hist, when)
    assert pos.val_target["exit_due"] is True and pos.val_target["exit_due_month"] == "2026-09"
    assert not [x for x in _journal(e, "VALUATION_REMARK") if x.get("exit_due_cleared")]


# ---- a judgement made on the pass's own price can set the mark, so it can clear it

def test_after_the_wait_the_passes_own_price_may_clear_as_it_may_set(book):
    e, _lv, put = book
    pos = put(_marked())
    e._valuation_pass({"TCS.NS": 101.0}, {}, datetime(2026, 11, 12, 4, 0))
    line = _last(e)
    assert line["close_source"] == "live_mark" and line["exit_due_cleared"] is True
    assert pos.val_target["exit_due"] is False
    assert "Above this pass's price 101.00 (no close of 2026-10-30 is stored)" in line["why"] and line["close_day"] is None


def test_a_down_judgement_on_the_passes_own_price_names_that_price(book):
    e, _lv, put = book
    put(_marked())
    e._valuation_pass({"TCS.NS": 150.0}, {}, datetime(2026, 11, 12, 4, 0))
    assert "At or below this pass's price 150.00 (no close of 2026-10-30 is stored)" in _last(e)["why"]


# ---- the bar must be from the month being judged

def _gap(last_before, then="2026-11-10"):
    """Traded up to `last_before`, nothing until `then` (suspended, or a hole in the store)."""
    idx = pd.DatetimeIndex(list(pd.bdate_range(end=last_before, periods=20)) + [pd.Timestamp(then)])
    c = pd.Series(100.0, index=idx)
    return {"TCS.NS": pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": 1e6})}


def test_a_month_without_a_close_of_its_own_does_not_remove_the_mark(book):
    """Judging October against the 30 September close is judging against the
    very price that set the mark."""
    e, _lv, put = book
    pos = put(_marked())
    e._valuation_pass({"TCS.NS": 101.0}, _gap("2026-09-30"), datetime(2026, 11, 12, 4, 0))
    assert pos.val_target["exit_due"] is True and pos.val_target["exit_due_month"] == "2026-09"
    line = _last(e)
    assert line["close_day"] == "2026-09-30" and "exit_due_cleared" not in line
    assert "(the last one stored on or before 2026-10-30)" in line["why"]
    assert "no stored close in 2026-10" in line["why"] and "stays" in line["why"]


def test_a_close_a_few_days_before_the_month_end_still_counts(book):
    e, _lv, put = book
    pos = put(_marked())
    e._valuation_pass({"TCS.NS": 101.0}, _gap("2026-10-27"), datetime(2026, 11, 12, 4, 0))
    assert pos.val_target["exit_due"] is False and _last(e)["close_day"] == "2026-10-27"


# ---- nothing else moves

def test_a_fresh_mark_still_sells_at_the_next_pass(tmp_path, monkeypatch, readers):
    e, pos = _refresh_engine(tmp_path, monkeypatch, readers)
    pos.val_target.update(exit_due=True, exit_due_month=pos.val_target["last_remark_month"])
    e.refresh()
    assert "TCS.NS" not in e.portfolio.positions
    assert e.portfolio.trades[-1].reason == "VAL_TARGET_DOWN"


def test_a_healthy_month_on_an_unmarked_holding_writes_no_new_words(book):
    e, _lv, put = book
    pos = put(_marked())
    pos.val_target.update(exit_due=False); pos.val_target.pop("exit_due_month")
    e._valuation_pass({"TCS.NS": 101.0}, _hist(100.0), NOW_REMARK)
    line = _last(e)
    assert line["exit_due"] is False and "exit_due_cleared" not in line and "sale mark" not in line["why"]
    assert "judgement" not in line


def test_the_mark_and_its_month_survive_a_save_and_load():
    pos = _marked()
    back = PaperPosition.from_dict(pos.to_dict())
    assert back.val_target["exit_due"] is True and back.val_target["exit_due_month"] == "2026-09"
