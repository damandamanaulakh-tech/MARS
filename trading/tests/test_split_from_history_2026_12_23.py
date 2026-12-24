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


def _by(ratio, off=(1.0, 1.0, 1.0)):
    return {d: v / ratio * f for (d, v), f in zip(MARKS.items(), off)}


def test_with_an_announcement_undivided_prices_and_a_missing_part_are_told_too():
    read = lambda ratio, told, **kw: ca.ratio_from_history(MARKS, _by(ratio, **kw), EX, told)
    assert read(1.0, [5.0]) == 1.0 and read(1.5, [1.5]) == 1.5 and read(1.0, [1.1]) == 1.0 and read(1.1, [1.1]) == 1.1
    assert read(7.0, [2.0]) == 7.0 and read(3.0, [1.5]) == 3.0 and read(20.0, [5.0]) == 20.0 and read(2.5, [1.25, 2.0]) == 2.5 and read(6.6, [6.0]) == 6.0      # within 10%: the announced one
    # the announced ratio is right unless the prices clearly say another; a measured number is never used
    assert read(3.0, [3.0], off=(1.0, 0.935, 1.0)) == 3.0 and read(2.0, [2.0], off=(0.95, 0.94, 0.95)) == 2.0 and read(1.0, [5.0], off=(0.96, 0.96, 0.95)) == 1.0
    assert read(5.0 * 1.4, [5.0]) is None and read(2.23, [2.0]) is None                              # between two: neither
    assert read(0.1, [0.1]) == 0.1
    assert read(10.6, [5.0, 2.0]) == 10.0 and read(10.6, [5.0]) == 11.0                               # two announced: their product comes first


def test_one_day_may_be_off_by_a_days_move_but_not_by_a_split():
    odd = lambda f, ratio=20.0: ca.ratio_from_history(MARKS, _by(ratio, off=(1.0, f, 1.0)), EX)
    assert odd(1.06) == 20.0 == odd(0.87) and odd(1.3) is None and odd(0.5) is None
    assert ca.ratio_from_history(MARKS, _by(20.0, off=(1.06, 1.0, 0.94)), EX) is None                 # two of three
    two = dict(list(MARKS.items())[:2])
    assert ca.ratio_from_history(two, _by(20.0, off=(1.12, 1.0, 1.0)), EX) is None                    # one of two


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
    assert ca.reading_of(pos, EX) is None                                # the reading was laid beside the old prices
    assert ca.ratio_from_history(pos.session_marks, HALF, "2026-12-16") is None      # read again: nothing left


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


def test_a_holding_bought_today_or_with_an_action_open_is_left_alone(eng):
    pos = _held(eng, entry_date=datetime(2026, 12, 15, 4, 0))
    assert _run(eng, [], _quotes(161.0)) == [] and pos.qty == 100
    pos = _held(eng)
    pos.ca_applied = ["BLSE|2026-12-08"]                                 # an earlier one: its prices are restated, so this is a second split
    assert ca.action_from_history(pos, EX, 161.0)["ratio"] == 2.0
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
    merge = _act(ratio=0.5, subject="Consolidation", kind="consolidation")
    small = _act(ratio=1.1, subject="Bonus 1:10")
    ca.set_from_history(EX, {"BLSE": 1.65})
    assert ca.whole_action(pos, small, EX, 255.0) is small and ca.whole_action(pos, small, EX, 200.0)["ratio"] == 1.65      # 255 is nearer the old basis
    ca.set_from_history(EX, {"BLSE": 1.25})
    assert ca.whole_action(pos, merge, EX, 256.0) is merge                # a small ratio is no proof against a larger one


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


# --------------------------------------------- the exit check as it runs --
def _refresh(eng, monkeypatch, act, price, day=EX):
    """One real exit check: the step without prices, the prices, the stop."""
    import numpy as np
    import pandas as pd
    from trading import engine as em
    now = _at(day)[1]
    acts = act if isinstance(act, list) else [act]
    close = np.linspace(300.0, 320.0, 300)
    frame = pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99, "Close": close, "Volume": np.full(300, 5e6)},
                         index=pd.bdate_range(end=pd.Timestamp("2026-12-14"), periods=300))
    monkeypatch.setattr(ca, "actions_for_many", lambda syms, *a: {"BLSE": acts})
    monkeypatch.setattr(em, "fetch_daily", lambda tickers, period="6mo": {t: frame.copy() for t in ([tickers] if isinstance(tickers, str) else tickers)})
    monkeypatch.setattr(em, "routed_fetch_quotes", lambda tickers, upstox_client=None: _quotes(price, now) if isinstance(price, float) else price)

    class Clock(datetime):
        @classmethod
        def utcnow(cls):
            return now
    monkeypatch.setattr(em, "datetime", Clock)
    eng.refresh()
    return eng.portfolio.positions.get("BLSE.NS")


@pytest.mark.parametrize("part,whole", [(1.5, 3.0), (1.1, 5.5), (1.1, 11.0), (1.25, 2.5), (0.8, 0.1), (2.0, 4.0)])
def test_the_exit_check_never_sells_a_part_of_an_action(eng, monkeypatch, part, whole):
    """Review of 23 Dec: every check asks once without prices, and that step applied a
    small ratio at once: 1:2 on record, 3 true, sold as a stop loss."""
    act = _act(ratio=part, subject="part")
    pos = _held(eng, ratio=None)
    assert _refresh(eng, monkeypatch, act, 320 / whole) is pos and pos.qty == 100 and pos.ca_pending[KEY]["beyond"]
    pos = _held(eng, ratio=whole)
    assert _refresh(eng, monkeypatch, act, 320 / whole) is pos and pos.qty == int(100 * whole + 1e-9)
    assert not eng.portfolio.trades and not _journal(eng, "SELL")


def test_the_exit_check_applies_a_small_bonus_with_its_price(eng, monkeypatch):
    for ratio, px in ((1.1, 291.0), (1.5, 214.0)):
        pos = _held(eng, ratio=None)
        assert _refresh(eng, monkeypatch, _act(ratio=ratio, subject="Bonus"), px) is pos and pos.qty == int(100 * ratio + 1e-9), ratio
    # ... and with no price for this stock, as before; while none came at all, nothing is
    # decided and nothing is sold, and it is still decided after its five sessions
    from trading import quote_evidence as qe
    other = _pos(ticker="OTHER.NS")
    empty, first = qe.QuoteBatch({}, evidence={}), True
    pos = _held(eng, ratio=None)
    eng.portfolio.positions["OTHER.NS"] = other
    for batch, day, qty in ((empty, EX, 100), (empty, "2026-12-21", 100), (empty, "2026-12-23", 100), (_quotes(325.0, _at("2026-12-24")[1], ticker="OTHER.NS"), "2026-12-24", 150)):
        with monkeypatch.context() as m:
            _refresh(eng, m, _act(ratio=1.5, subject="Bonus"), batch, day=day)
        assert pos.qty == qty and not eng.portfolio.trades and not _journal(eng, "STOP_OVERDUE"), day
        assert (ca.price_conflict(pos, 214.0, day) == "pending") is (qty == 100)      # no screen shows the new price on the old quantity


def test_the_intraday_close_judges_its_own_holdings_with_its_prices(eng, monkeypatch):
    from trading import engine as em
    pos, seen = _held(eng, ratio=None), []
    monkeypatch.setattr(em.ir, "ensure_book", lambda *a: False)
    monkeypatch.setattr(em.ir, "is_due", lambda *a: True)
    monkeypatch.setattr(em.ir, "in_session", lambda *a: True)
    monkeypatch.setattr(eng, "_trading_allowed", lambda *a: True)
    monkeypatch.setattr(eng, "_close", lambda *a, **k: None)
    monkeypatch.setattr(em, "routed_fetch_quotes", lambda *a, **k: _quotes(320.0))
    monkeypatch.setattr(eng, "_absorb_corporate_actions", lambda where, *a, **k: seen.append((where, k.get("asked"))))
    pos.intraday_close = {"deadline": "2026-12-15T09:55:00+00:00"}
    for prices in (_quotes(320.0), None):
        seen.clear()
        eng._recover_intraday_locked(prices)
        assert seen == [("intraday_close", None), ("intraday_close_quotes", ["BLSE.NS"])]


def test_another_holdings_prices_decide_nothing_here(eng):
    """Third review: the Intraday close and the owner's sale ask one stock's price, and
    that step applied the small bonuses of all others."""
    pos = _held(eng, ratio=3.0)
    eng.portfolio.positions["INTRA.NS"] = _pos(ticker="INTRA.NS")
    act = _act(ratio=1.5, subject="Bonus 1:2")
    for quotes in (_quotes(325.0, ticker="INTRA.NS"), _quotes(0.0, ticker="INTRA.NS")):
        assert eng.apply_corporate_actions(today=date(2026, 12, 15), actions_for=lambda s: [act] if s == "BLSE" else [], now=AT_10, quotes=quotes, asked=["INTRA.NS"]) == []
        assert pos.qty == 100 and pos.ca_pending[KEY]["price_not_asked"]
    assert len(_run(eng, act, _quotes(106.7), asked=["BLSE.NS", "INTRA.NS"])) >= 1 and pos.qty == 300


def test_the_job_before_the_check_leaves_the_part_to_it(eng, monkeypatch):
    pos = _held(eng, ratio=3.0)
    act = _act(ratio=1.5, subject="Bonus 1:2")
    assert eng.apply_corporate_actions(today=date(2026, 12, 15), actions_for=lambda s: [act], now=AT_10) == [] and pos.qty == 100
    # until the check has asked, no screen, mark or sale uses its price
    assert ca.price_conflict(pos, 106.7, EX) == "pending" and dict(pm.book_prices(eng.portfolio, {"BLSE.NS": 106.7}, EX)) == {}
    assert _refresh(eng, monkeypatch, act, 106.7) is pos and pos.qty == 300 and not eng.portfolio.trades


def test_once_the_check_has_asked_the_price_is_judged_again(eng):
    """The mark 'its price was not asked' ends with the check that asked: held for a price
    far off, a price that has not moved is used again."""
    pos = _held(eng, ratio=None)
    act = _act(ratio=1.5, subject="Bonus 1:2")
    eng.apply_corporate_actions(today=date(2026, 12, 15), actions_for=lambda s: [act], now=AT_10)
    assert pos.ca_pending[KEY]["price_not_asked"] and ca.price_conflict(pos, 320.0, EX) == "pending"
    assert _run(eng, act, _quotes(64.0), asked=["BLSE.NS"]) == [] and pos.qty == 100
    assert ca.price_conflict(pos, 64.0, EX) == "pending" and ca.price_conflict(pos, 320.0, EX) is None


def test_the_part_is_not_applied_on_its_last_session_either(eng, monkeypatch):
    for reading, qty in ((None, 100), (3.0, 300)):
        pos = _held(eng, ratio=reading, day="2026-12-21")
        assert _refresh(eng, monkeypatch, _act(ratio=1.5, subject="Bonus 1:2"), 106.67, day="2026-12-21") is pos and pos.qty == qty
    assert not eng.portfolio.trades


def test_a_postponed_action_is_not_counted_twice(eng, monkeypatch):
    """Third review: bonus 1:1 of the 14th, not carried out, moved to the 17th, where a 1:2
    came with it that is not on record. 2 x 2 = 4 looked like the price of 3."""
    pos = _held(eng, ratio=None, marks={"2026-12-10": 316.0, "2026-12-11": 320.0})
    old = _act(ex="2026-12-14")
    for day, px in (("2026-12-14", 319.0), ("2026-12-14", 320.0), (EX, 321.0), ("2026-12-16", 320.0)):
        assert _refresh(eng, monkeypatch, old, px, day=day) is pos and pos.qty == 100
    assert _refresh(eng, monkeypatch, [old, _act(ex="2026-12-17")], 106.67, day="2026-12-17") is pos
    assert pos.qty == 100 and not eng.portfolio.trades


def test_two_announced_actions_with_no_price_between_them_are_applied_in_turn(eng, monkeypatch):
    acts = [_act(ex="2026-12-14", **SPLIT5), _act(ex=EX, ratio=2.0, subject="Bonus 1:1")]
    for reading in (None, 10.0):
        pos = _held(eng, ratio=reading, marks={"2026-12-10": 316.0, "2026-12-11": 322.0})
        assert _refresh(eng, monkeypatch, acts, 32.0) is pos and pos.qty == 1000 and pos.stop_price == pytest.approx(30.4), reading
        assert sorted(pos.ca_applied) == ["BLSE|2026-12-14", KEY] and not eng.portfolio.trades


def test_a_reading_is_dropped_once_a_part_of_it_is_applied(eng):
    """Applied on the announced ratio, the reading of the same morning would be counted again."""
    pos = _held(eng, ratio=2.0)
    assert len(_run(eng, _act(), _quotes(161.0))) == 1 and ca.from_history(EX) == {"BLSE": 2.0} and ca.reading_of(pos, EX) is None
    later = _act(ex=EX, ratio=5.0, subject="Split")
    later["symbol"] = "OTHER"
    assert _run(eng, [], _quotes(81.0)) == [] and pos.qty == 200         # a fall, not a second split


def test_a_hold_ends_on_the_eleventh_session(eng):
    """An Upstox that never answers, or prices that never agree: a real fall must be sold some day."""
    pos, act = _held(eng, ratio=None), _act(ratio=2.0, subject="Bonus 1:1")
    days = [d for d in ("2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24",
                        "2026-12-28", "2026-12-29", "2026-12-30")]
    assert ca.sessions_between(days[0], days[-1]) == 10
    for day in days:
        today, now = _at(day)
        out = _run(eng, act, _quotes(100.0, now=now), now=now, today=today)
        assert (len(out), pos.qty) == ((1, 200) if day == days[-1] else (0, 100)), day
    assert not pos.ca_pending[KEY]["beyond"] and ca.price_conflict(pos, 100.0, days[-1]) is None


def test_the_ten_sessions_start_again_when_the_price_was_back(eng):
    pos, act = _held(eng, ratio=None), _act(**SPLIT5)
    for day, px in ((EX, 20.0), ("2026-12-16", 318.0), ("2026-12-17", 20.0)):
        today, now = _at(day)
        assert _run(eng, act, _quotes(px, now=now), now=now, today=today) == []
    assert pos.ca_pending[KEY]["beyond_since"] == "2026-12-17"


def test_nses_full_row_ends_the_hold_after_the_five_sessions_too(eng):
    pos = _held(eng, ratio=None)
    assert _run(eng, _act(**SPLIT5), _quotes(16.0)) == [] and pos.ca_pending[KEY]["beyond"]
    today, now = _at("2026-12-23")
    assert _run(eng, _act(**SPLIT5), _quotes(16.0, now=now), now=now, today=today) == []
    assert len(_run(eng, _act(ratio=20.0, subject="Split + Bonus 3:1", kind="split+bonus"), _quotes(16.0, now=now), now=now, today=today)) == 1
    assert pos.qty == 2000 and pos.ca_applied == [KEY]
    # a rights issue of the same day is no such row
    pos = _held(eng, ratio=None)
    _run(eng, _act(**SPLIT5), _quotes(16.0))
    _run(eng, _act(ratio=20.0, subject="Rights", kind="rights"), _quotes(16.0, now=now), now=now, today=today)
    assert pos.qty == 100


def test_a_dividend_after_an_open_action_waits_for_it_and_is_paid_on_the_new_shares(eng):
    pos = _held(eng, ratio=None, marks={"2026-12-10": 316.0, "2026-12-11": 322.0})
    split = _act(ex="2026-12-14", **SPLIT5)
    cash = eng.portfolio.cash
    _dividend(eng, EX, [split])
    assert eng.portfolio.cash == cash                                    # the split of the 14th is not settled
    ca.set_from_history(EX, {"BLSE": 10.0})
    _run(eng, split, _quotes(32.0))
    assert pos.qty == 1000
    cash = eng.portfolio.cash
    _dividend(eng, EX, [split], amount=1.0)
    assert eng.portfolio.cash - cash == pytest.approx(1000.0) and ca.covered_by_history(pos, EX) is None
    _dividend(eng, "2026-12-14", [split], amount=2.0)                    # of the split's own day: on the old ones
    assert eng.portfolio.cash - cash == pytest.approx(1200.0)


def test_a_dividend_waits_as_long_as_the_hold_lasts(eng, monkeypatch):
    """Third review: the split's date left the five sessions while it was still held."""
    split = _act(**SPLIT5)
    monkeypatch.setattr(ca, "dividends_for_many", lambda syms: {"BLSE": [{"symbol": "BLSE", "ex_date": ex, "amount": amount, "subject": f"Dividend - Rs {amount:g} Per Share", "kind": "dividend"}]})
    for ex, amount, due in (("2026-12-16", 1.0, 1000.0), (EX, 2.0, 200.0)):          # on the new shares; on the old ones of its own day
        pos = _held(eng, ratio=None)
        for day in (EX, "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"):
            cash = eng.portfolio.cash
            assert _refresh(eng, monkeypatch, split, 32.0, day=day) is pos and (eng.portfolio.cash, pos.stop_price) == (cash, 304.0), day
        ca.set_from_history("2026-12-23", {"BLSE": 10.0})
        _refresh(eng, monkeypatch, split, 32.0, day="2026-12-23")
        assert pos.qty == 1000 and eng.portfolio.cash - cash == pytest.approx(due), ex
        _refresh(eng, monkeypatch, split, 32.0, day="2026-12-24")
        assert eng.portfolio.cash - cash == pytest.approx(due)


def test_a_dividend_is_not_lost_when_the_action_never_settles(eng):
    """The action has left the five sessions, the dividend is on its last day."""
    pos = _held(eng, ratio=None)
    oldest = ca.recent_sessions(date(2026, 12, 15))[-1]
    cash = eng.portfolio.cash
    _dividend(eng, oldest, [_act(ex="2026-12-08", **SPLIT5)])
    assert eng.portfolio.cash - cash == pytest.approx(1000.0) and pos.qty == 100


def test_an_already_divided_close_is_not_the_days_close_for_the_stop_watch(eng, monkeypatch):
    import pandas as pd
    from trading import engine as em

    class Clock(datetime):
        @classmethod
        def utcnow(cls):
            return AT_10
    monkeypatch.setattr(em, "datetime", Clock)
    from trading import stop_watch as sw
    pos = _held(eng)
    seen = []
    monkeypatch.setattr(sw, "overdue", lambda p, *a, **k: seen.append(p.ticker))
    monkeypatch.setattr(eng, "_ca_due_not_applied", lambda *a: set())
    frame = {"BLSE.NS": pd.DataFrame({"Close": [160.0]}, index=[pd.Timestamp("2026-12-14")])}
    judge = lambda: eng._stop_overdue_flags(frame, AT_10, marking_only=True)
    judge()
    assert seen == []
    ca.set_from_history("", {})
    judge()
    assert seen == ["BLSE.NS"] and pos.qty == 100
