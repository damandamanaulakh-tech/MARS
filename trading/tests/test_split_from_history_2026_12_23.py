"""Row S7 part 2 (EXR-01; owner, 3 Dec: "You can fetch from Upstox the ratio"): a
split or bonus whose announcement never reached the app is recognised from the price
history Upstox itself has divided, and only when the live price stands on that basis."""
from __future__ import annotations

from datetime import date, datetime

import pytest

from trading import corporate_actions as ca
from trading import portfolio_marks as pm
from trading.tests.test_ca_price_check_2026_12_15 import (AT_10, EX, KEY, PRE_OPEN, _act, _journal, _pos, _quotes, _run, eng)  # noqa: F401

DAYS = ("2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23")

MARKS = {"2026-12-10": 316.0, "2026-12-11": 322.0, "2026-12-14": 320.0}
HALF = {d: v / 2 * f for (d, v), f in zip(MARKS.items(), (1.004, 0.99, 1.012))}


@pytest.fixture(autouse=True)
def _nothing_kept():
    ca.set_from_history("", {})
    yield
    ca.set_from_history("", {})


def _held(eng, ratio=2.0, day=EX, **kw):
    pos = _pos(**{"marks": MARKS, **kw})
    eng.portfolio.positions = {pos.ticker: pos}
    ca.set_from_history(day, {"BLSE": ratio} if ratio else {})
    return pos


# ------------------------------------------------------------ the ratio --
def test_the_ratio_is_the_known_one_every_day_stands_off_by():
    assert ca.ratio_from_history(MARKS, HALF, EX) == 2.0
    # BOSCHLTD, 23 Dec 2026: the closes this app stored in July beside Upstox's of the same days
    bosch = {"2026-07-10": 41815.0, "2026-07-13": 41275.0, "2026-07-17": 40855.0}
    assert ca.ratio_from_history(bosch, {"2026-07-10": 2090.0, "2026-07-13": 2064.0, "2026-07-17": 2045.0}, EX) == 20.0
    for r in ca.HISTORY_RATIOS:
        assert ca.ratio_from_history({"a": 100.0 * r}, {"a": 100.0}, "b") == r


def test_nothing_is_read_from_prices_that_do_not_agree():
    assert ca.ratio_from_history(MARKS, MARKS, EX) is None                          # not divided
    assert ca.ratio_from_history(MARKS, {**HALF, "2026-12-14": 320.0}, EX) is None  # only the older days divided
    assert ca.ratio_from_history(MARKS, {**HALF, "2026-12-14": 64.0}, EX) is None   # one day by 5
    assert ca.ratio_from_history(MARKS, {d: v / 1.137 for d, v in MARKS.items()}, EX) is None    # a demerger
    assert ca.ratio_from_history(MARKS, {d: v / 1.5 for d, v in MARKS.items()}, EX) is None      # a bonus the price cannot tell
    assert ca.ratio_from_history(MARKS, {d: v / 2.2 for d, v in MARKS.items()}, EX) is None
    assert ca.ratio_from_history(MARKS, {d: v * 2 for d, v in MARKS.items()}, EX) is None        # a consolidation: left to a person
    assert ca.ratio_from_history(MARKS, {}, EX) is None and ca.ratio_from_history({}, HALF, EX) is None
    # today's own price is never evidence: it may be on either side
    assert ca.ratio_from_history({EX: 320.0}, {EX: 160.0}, EX) is None
    assert ca.ratio_from_history({**MARKS, EX: 160.0}, {**HALF, EX: 160.0}, EX) == 2.0


def test_with_an_announcement_undivided_prices_and_a_rare_ratio_are_told_too():
    assert ca.ratio_from_history(MARKS, MARKS, EX, [5.0]) == 1.0
    assert ca.ratio_from_history(MARKS, {d: v / 1.5 for d, v in MARKS.items()}, EX, [1.5]) == 1.5
    assert ca.ratio_from_history(MARKS, {d: v / 7.0 for d, v in MARKS.items()}, EX, [2.0]) == 7.0      # measured: a split of 2 and a bonus of 5:2
    one = {"2026-12-14": 320.0}
    assert ca.ratio_from_history(one, {"2026-12-14": 320 / 7}, EX, [2.0]) is None                      # one day alone only as a known ratio
    assert ca.ratio_from_history(one, {"2026-12-14": 64.0}, EX, [2.0]) == 5.0
    assert ca.ratio_from_history(one, one, EX, [5.0]) == 1.0 and ca.ratio_from_history(one, one, EX) is None
    assert ca.ratio_from_history(one, {"2026-12-14": 320 / 1.5}, EX, [1.5]) == 1.5


def test_the_known_ratios_cover_what_nse_companies_announce():
    seen = {}
    for sym, rows in ca._file_index().items():
        for r in ca.parse_rows(rows, "csv"):
            if r.get("ratio") and r["ratio"] > 1 and ca.decisive(r["ratio"]):
                seen[round(r["ratio"], 4)] = seen.get(round(r["ratio"], 4), 0) + 1
    assert {r for r, n in seen.items() if n > 1} == set(ca.HISTORY_RATIOS)
    near = sorted(ca.HISTORY_RATIOS)
    # no price can be within the tolerance of two of them
    assert all(b * (1 - ca.HISTORY_TOLERANCE) > a * (1 + ca.HISTORY_TOLERANCE) for a, b in zip(near, near[1:]))


# ------------------------------------------------------------ the holding --
def test_the_unannounced_split_is_applied_before_the_stop_can_read_it(eng):
    pos = _held(eng)
    out = _run(eng, [], _quotes(161.0))
    assert [b["ticker"] for b in out] == ["BLSE.NS"]
    assert (pos.qty, pos.entry_price, pos.stop_price, pos.target_price) == (200, 160.0, 152.0, 192.0)
    assert pos.ca_applied == [KEY] and pos.ca_pending[KEY]["check"] == "confirmed"
    line = _journal(eng, "CORPORATE_ACTION_APPLIED")[0]
    assert "read from Upstox's price history; no announcement on record" in line["why"] and "1 share becomes 2" in line["why"]
    # once only, today and on the days after
    assert _run(eng, [], _quotes(161.0)) == [] and pos.qty == 200
    ca.set_from_history("2026-12-16", {"BLSE": 2.0})
    assert ca.action_from_history(pos, "2026-12-16", 80.0) is None


def test_a_late_announcement_is_not_a_second_split(eng):
    pos = _held(eng)
    _run(eng, [], _quotes(161.0))
    assert _run(eng, _act(), _quotes(161.0)) == []                      # the same date
    assert _run(eng, _act(ex="2026-12-14"), _quotes(161.0)) == []       # the true ex-date was the day before
    assert pos.qty == 200


@pytest.mark.parametrize("late", [dict(ratio=1.5, subject="Bonus 1:2"), dict(ratio=2.0, subject="Bonus 1:1"), dict(ratio=3.0, subject="Split + Bonus")])
def test_a_late_row_for_a_day_the_reading_covers_is_a_part_of_it(eng, late):
    """The true ex-date was the 14th, a day the app did not price the stock; the whole
    ratio 3 was applied on the 15th. NSE's list then names a part of it, or all."""
    pos = _held(eng, ratio=3.0, marks={"2026-12-10": 316.0, "2026-12-11": 322.0})
    _run(eng, [], _quotes(107.0))
    assert (pos.qty, pos.stop_price, pos.ca_applied) == (300, pytest.approx(304 / 3), [KEY])
    for day, now in ((date(2026, 12, 15), AT_10), (date(2026, 12, 18), datetime(2026, 12, 18, 4, 30))):
        assert _run(eng, _act(ex="2026-12-14", **late), _quotes(107.5, now=now), now=now, today=day) == [] and pos.qty == 300
    assert pos.ca_pending["BLSE|2026-12-14"]["state"] == "duplicate_closed" and "BLSE|2026-12-11" not in pos.ca_pending
    # ... a later one is a new action
    now = datetime(2026, 12, 18, 4, 30)
    _run(eng, _act(ex="2026-12-18", ratio=5.0, subject="Split"), _quotes(21.0, now=now), now=now, today=date(2026, 12, 18))
    assert pos.qty == 1500


def _dividend(eng, ex, share_acts=(), amount=10.0):
    row = {"symbol": "BLSE", "ex_date": ex, "amount": amount, "subject": f"Dividend - Rs {amount:g} Per Share", "kind": "dividend"}
    from datetime import timedelta
    return eng._apply_dividends(date(2026, 12, 15), ca.recent_sessions(date(2026, 12, 15)), AT_10, AT_10 + timedelta(hours=5, minutes=30),
                                dividends_for=lambda ts: {"BLSE": [row]}, share_acts={"BLSE": list(share_acts)})


@pytest.mark.parametrize("ex", ["2026-12-14", EX])
@pytest.mark.parametrize("rows", [(), (dict(ratio=2.0, subject="Bonus 1:1"),)])
def test_a_dividend_of_a_covered_day_is_paid_on_the_old_shares(eng, ex, rows):
    pos = _held(eng, ratio=5.0, marks={"2026-12-10": 316.0, "2026-12-11": 322.0})
    _run(eng, [], _quotes(64.5))
    cash, stop = eng.portfolio.cash, pos.stop_price
    _dividend(eng, ex, [_act(ex=ex, **r) for r in rows])
    assert eng.portfolio.cash - cash == pytest.approx(1000.0) and pos.stop_price == pytest.approx(stop - 2.0)


def test_a_dividend_of_an_earlier_day_is_not_scaled_by_it(eng):
    pos = _held(eng, ratio=5.0, marks={"2026-12-10": 316.0, "2026-12-11": 322.0})
    _run(eng, [], _quotes(64.5))
    assert ca.covered_by_history(pos, "2026-12-11") is None and ca.covered_by_history(pos, "2026-12-16") is None
    assert ca.covered_by_history(pos, "2026-12-14")["ratio"] == 5.0 == ca.covered_by_history(pos, EX)["ratio"]


def test_a_price_on_the_old_basis_changes_nothing_and_the_stop_still_works(eng):
    pos = _held(eng)
    for px in (321.0, 300.0, 240.0, 226.0):                              # up to a fall of 29%
        assert _run(eng, [], _quotes(px)) == []
        assert (pos.qty, pos.entry_price, pos.stop_price, pos.ca_pending) == (100, 320.0, 304.0, {})
        assert ca.price_conflict(pos, px, EX) is None
        eng._guard_corporate_action_basis("BLSE.NS", px, AT_10)          # the sale is allowed
    # ... nor does a price far below the divided one, which is no ordinary first price
    assert ca.action_from_history(pos, EX, 117.0) is None and ca.action_from_history(pos, EX, 119.0)


def test_an_undivided_or_a_rare_reading_is_no_split_of_its_own(eng):
    for r, px in ((1.0, 321.0), (7.0, 45.7), (1.5, 213.0)):
        pos = _held(eng, ratio=r)
        assert _run(eng, [], _quotes(px)) == [] and pos.qty == 100 and not pos.ca_applied and ca.price_conflict(pos, px, EX) is None


def test_without_a_reading_a_fall_is_a_fall(eng):
    pos = _held(eng, ratio=None)
    assert _run(eng, [], _quotes(161.0)) == [] and pos.qty == 100
    assert ca.price_conflict(pos, 161.0, EX) is None
    ca.set_from_history("2026-12-14", {"BLSE": 2.0})                     # yesterday's reading is not today's
    assert _run(eng, [], _quotes(161.0)) == [] and pos.qty == 100


def test_nothing_is_applied_before_the_open_and_the_price_is_not_used(eng):
    pos = _held(eng)
    assert _run(eng, [], _quotes(161.0, now=PRE_OPEN), now=PRE_OPEN) == [] and pos.qty == 100
    q = _quotes(161.0, now=PRE_OPEN)
    assert eng._drop_ca_conflicts(q, PRE_OPEN, "test") == {"BLSE.NS": "pending"} and not q


def test_no_sale_and_no_mark_at_the_new_price_with_the_old_quantity(eng):
    pos = _held(eng)
    with pytest.raises(ValueError, match="quote_stale_corporate_action:pending"):
        eng._guard_corporate_action_basis("BLSE.NS", 161.0, AT_10)
    assert dict(pm.book_prices(eng.portfolio, {"BLSE.NS": 161.0}, EX)) == {}
    pm.collect(eng.portfolio, {"BLSE.NS": 161.0}, {}, {}, AT_10)
    assert (getattr(pos, "last_mark", None) or {}).get("price") != 161.0
    pm.collect(eng.portfolio, {"BLSE.NS": 318.0}, {}, {}, AT_10)
    assert pos.last_mark["price"] == 318.0


def test_a_holding_bought_today_or_restated_lately_is_left_alone(eng):
    pos = _held(eng, entry_date=datetime(2026, 12, 15, 4, 0))
    assert _run(eng, [], _quotes(161.0)) == [] and pos.qty == 100
    for key, held in (("BLSE|2026-12-08", True), ("BLSE|2026-11-20", False), ("damaged", True)):
        pos = _held(eng)
        pos.ca_applied = [key]
        assert (ca.action_from_history(pos, EX, 161.0) is None) is held, key
    pos = _held(eng)
    pos.ca_pending = {"BLSE|2026-12-14": {"state": "waiting", "ratio": 5.0, "ex_date": "2026-12-14"}}
    assert ca.action_from_history(pos, EX, 161.0) is None                # an announced one is being judged


def test_the_announced_ratio_is_kept_where_it_explains_the_price(eng):
    pos = _held(eng, ratio=2.0)                                          # Upstox has divided for one of two so far
    _run(eng, _act(ratio=5.0, subject="Face Value Split From Rs 10/- To Rs 2/-", kind="split"), _quotes(64.5))
    assert pos.qty == 500 and "in Upstox's price history" not in _journal(eng, "CORPORATE_ACTION_APPLIED")[0]["why"]


def test_yesterdays_announcement_is_judged_without_a_second_action_beside_it(eng):
    pos = _held(eng, ratio=5.0, marks={"2026-12-10": 316.0, "2026-12-11": 322.0})
    _run(eng, _act(ex="2026-12-14", **SPLIT5), _quotes(64.5))
    assert pos.qty == 500 and list(pos.ca_pending) == ["BLSE|2026-12-14"] == pos.ca_applied


def test_a_holding_with_no_price_from_before_today_is_left_alone(eng):
    pos = _held(eng, marks={})
    assert ca.reference_mark(pos, _act(), EX) is None and ca.action_from_history(pos, EX, 161.0) is None


# ------------------------------------------------ an announcement in part --
SPLIT5 = dict(ratio=5.0, subject="Face Value Split From Rs 10/- To Rs 2/-", kind="split")


def _at(day):
    d = date.fromisoformat(day)
    return d, datetime(d.year, d.month, d.day, 4, 30)


def test_a_price_far_beyond_the_announced_ratio_is_not_restated_and_not_used(eng):
    """BOSCHLTD's two actions of 23 Dec with only the split on record: 40,855 -> 2,045."""
    pos = _held(eng, ratio=None, marks={"2026-12-14": 40855.0}, qty=10, entry=40000.0, stop_price=38000.0, target_price=48000.0, peak_price=41000.0)
    act = _act(**SPLIT5)
    assert _run(eng, act, _quotes(2045.0)) == [] and (pos.qty, pos.stop_price) == (10, 38000.0)
    assert ca.price_conflict(pos, 2045.0, EX) == "pending"               # no exit and no sale at this price
    with pytest.raises(ValueError, match="pending"):
        eng._guard_corporate_action_basis("BLSE.NS", 2045.0, AT_10)
    lines = _journal(eng, "CORPORATE_ACTION_UNCONFIRMED")
    assert len(lines) == 1 and "went from 40,855.00 (2026-12-14) to 2,045.00" in lines[0]["why"] and "nothing is sold" in lines[0]["why"]
    _run(eng, act, _quotes(2060.0))
    assert len(_journal(eng, "CORPORATE_ACTION_UNCONFIRMED")) == 1       # named once a day
    # a pass without its price, at the end of the five sessions, does not fall back on the ratio
    today, late = _at("2026-12-22")
    assert _run(eng, act, _quotes(0.0, now=late, ticker="OTHER.NS"), now=late, today=today, asked=["BLSE.NS"]) == []
    assert pos.qty == 10 and pos.ca_pending[KEY]["state"] == "waiting" and pos.ca_pending[KEY]["beyond"]
    # NSE's list then carries both: applied, once
    whole = _act(ratio=20.0, subject="Face Value Split From Rs 10/- To Rs 2/- + Bonus 3:1", kind="split+bonus")
    assert len(_run(eng, whole, _quotes(2045.0))) == 1 and (pos.qty, pos.stop_price) == (200, 1900.0)
    assert not pos.ca_pending[KEY].get("beyond")


@pytest.mark.parametrize("on_record,true", [(2.0, 3.0), (5.0, 10.0), (2.0, 4.0), (1.5, 3.0), (1.1, 2.2), (5.0, 20.0)])
def test_a_part_on_record_is_held_on_every_day_until_the_whole_ratio_is_known(eng, on_record, true):
    """Review of 23 Dec: the hold ended on the second or third session, and the holding was
    restated by the part and sold as a stop loss; for a small part it never began."""
    pos = _held(eng, ratio=None)
    act = _act(ratio=on_record, subject="part")
    for day in (EX, *DAYS):
        today, now = _at(day)
        assert _run(eng, act, _quotes(320 / true, now=now), now=now, today=today) == [], day
        assert (pos.qty, pos.stop_price) == (100, 304.0) and ca.price_conflict(pos, 320 / true, day) == "pending", day
    ca.set_from_history(DAYS[-1], {"BLSE": true})                        # read from Upstox the next morning
    line = _run(eng, act, _quotes(320 / true * 1.02, now=now), now=now, today=today)[0]
    assert pos.qty == int(100 * true + 1e-9) and pos.stop_price == pytest.approx(304 / true) and pos.ca_applied == [KEY]
    assert f"1 share becomes {true:g} in Upstox's price history, not {on_record:g}" in line["why"] and not pos.ca_pending[KEY].get("beyond")
    # ... and NSE's full row, when it comes, is not a second one
    assert _run(eng, _act(ratio=true, subject="whole"), _quotes(320 / true, now=now), now=now, today=today) == []


def test_upstoxs_whole_ratio_is_used_on_the_first_pass_of_the_day(eng):
    pos = _held(eng, ratio=3.0)
    _run(eng, _act(ratio=1.5, subject="Bonus 1:2"), _quotes(106.7))
    assert pos.qty == 300 and pos.ca_pending[KEY]["check"] == "confirmed" and pos.ca_pending[KEY]["source"] == "upstox_history"


def test_the_part_is_not_replaced_while_the_price_does_not_show_the_whole(eng):
    pos = _held(eng, ratio=10.0)
    act = _act(**SPLIT5)
    assert ca.whole_action(pos, act, EX, 64.0) is act and ca.whole_action(pos, act, EX, 320.0) is act
    assert ca.whole_action(pos, act, EX, 32.0)["ratio"] == 10.0
    for r in (1.0, 5.1):
        ca.set_from_history(EX, {"BLSE": r})
        assert ca.whole_action(pos, act, EX, 320 / r) is act


def test_a_real_crash_is_sold_once_upstox_says_nothing_was_divided(eng):
    """A row the market did not carry out, and the stock falls by more than the ratio."""
    pos = _held(eng, ratio=1.0)
    act = _act(ratio=1.5, subject="Bonus 1:2")
    assert _run(eng, act, _quotes(130.0)) == [] and ca.price_conflict(pos, 130.0, EX) == "pending"       # the ex-date: Upstox may be late
    today, now = _at("2026-12-17")
    ca.set_from_history("2026-12-17", {"BLSE": 1.0})
    for px in (130.0, 131.0, 132.0):
        assert _run(eng, act, _quotes(px, now=now), now=now, today=today) == []
        assert pos.ca_pending[KEY]["state"] == "expired" and pos.qty == 100 and ca.price_conflict(pos, px, "2026-12-17") is None
    lines = _journal(eng, "CORPORATE_ACTION_NOT_CARRIED_OUT")
    assert len(lines) == 1 and "Upstox has divided no past price" in lines[0]["why"]
    eng._guard_corporate_action_basis("BLSE.NS", 130.0, now)             # the stop may sell


def test_a_fall_far_below_a_ratio_upstox_confirms_is_a_real_fall(eng):
    pos = _held(eng, ratio=5.0)
    assert len(_run(eng, _act(**SPLIT5), _quotes(40.0))) == 1 and pos.qty == 500


def test_a_price_back_on_the_old_basis_ends_the_hold(eng):
    pos = _held(eng, ratio=None)
    _run(eng, _act(**SPLIT5), _quotes(20.0))
    assert pos.ca_pending[KEY]["beyond"]
    _run(eng, _act(**SPLIT5), _quotes(318.0))
    assert not pos.ca_pending[KEY]["beyond"] and ca.price_conflict(pos, 318.0, EX) is None


def test_a_consolidation_in_part_is_held_too(eng):
    pos = _held(eng, ratio=None)
    act = _act(ratio=0.5, subject="Consolidation", kind="consolidation")
    assert _run(eng, act, _quotes(3200.0)) == [] and pos.qty == 100 and pos.ca_pending[KEY]["beyond"]
    assert ca.beyond(0.5, 320.0, 3200.0) and not ca.beyond(0.5, 320.0, 700.0)


def test_a_real_fall_or_rise_on_the_day_is_still_the_split(eng):
    for px, held in ((86.0, False), (47.5, False), (46.5, True), (87.0, True)):        # 320 / 5 = 64: a rise of 34%, falls of 26% and 27%, a rise of 36%
        pos = _held(eng, ratio=None)
        out = _run(eng, _act(**SPLIT5), _quotes(px))
        assert (out == []) is held and pos.qty == (100 if held else 500), px


def test_the_allowance_is_one_sessions_move_whatever_the_age_of_the_old_price():
    assert ca.near_new_basis(5.0, 320.0, 64.0) and ca.near_new_basis(5.0, 320.0, 48.0) and not ca.near_new_basis(5.0, 320.0, 45.0)
    assert not ca.near_new_basis(5.0, 320.0, None) and not ca.near_new_basis(0, 320.0, 64.0)


def test_a_stored_close_upstox_has_divided_is_no_mark_while_the_reading_waits(eng):
    import pandas as pd
    pos = _held(eng, marks={"2026-12-10": 316.0, "2026-12-11": 322.0})
    pm.collect(eng.portfolio, {"BLSE.NS": 318.0}, {}, {}, datetime(2026, 12, 11, 9, 0))
    divided = {"BLSE.NS": pd.DataFrame({"Close": [161.0, 160.0]}, index=pd.to_datetime(["2026-12-11", "2026-12-14"]))}
    pm.collect(eng.portfolio, {}, divided, {}, AT_10)
    assert pos.last_mark["price"] == 318.0
    ca.set_from_history("", {})
    pm.collect(eng.portfolio, {}, divided, {}, AT_10)
    assert pos.last_mark["price"] == 160.0                               # without a reading: as before


def test_before_the_open_nothing_is_written(eng):
    pos = _held(eng, ratio=None)
    assert _run(eng, _act(**SPLIT5), _quotes(16.0, now=PRE_OPEN), now=PRE_OPEN) == [] and not pos.ca_pending
