"""Row S7 part 2 (EXR-01; owner, 3 Dec: "You can fetch from Upstox the ratio"): a
split or bonus whose announcement never reached the app is recognised from the price
history Upstox itself has divided, and only when the live price stands on that basis."""
from __future__ import annotations

from datetime import date, datetime

import pytest

from trading import corporate_actions as ca
from trading import portfolio_marks as pm
from trading.tests.test_ca_price_check_2026_12_15 import (AT_10, EX, KEY, PRE_OPEN, _act, _journal, _pos, _quotes, _run, eng)  # noqa: F401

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


def test_a_price_on_the_old_basis_changes_nothing_and_the_stop_still_works(eng):
    pos = _held(eng)
    for px in (321.0, 300.0, 240.0, 226.0):                              # up to a fall of 29%
        assert _run(eng, [], _quotes(px)) == []
        assert (pos.qty, pos.entry_price, pos.stop_price, pos.ca_pending) == (100, 320.0, 304.0, {})
        assert ca.price_conflict(pos, px, EX) is None
        eng._guard_corporate_action_basis("BLSE.NS", px, AT_10)          # the sale is allowed
    # ... nor does a price far below the divided one, which is no ordinary first price
    assert ca.action_from_history(pos, EX, 117.0) is None and ca.action_from_history(pos, EX, 119.0)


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


def test_an_announcement_on_record_decides_alone(eng):
    pos = _held(eng, ratio=2.0)
    _run(eng, _act(ratio=5.0, subject="Face Value Split From Rs 10/- To Rs 2/-", kind="split"), _quotes(64.5))
    assert pos.qty == 500 and "read from Upstox" not in _journal(eng, "CORPORATE_ACTION_APPLIED")[0]["why"]


def test_a_holding_with_no_price_from_before_today_is_left_alone(eng):
    pos = _held(eng, marks={})
    assert ca.reference_mark(pos, _act(), EX) is None and ca.action_from_history(pos, EX, 161.0) is None


# ------------------------------------------------ an announcement in part --
SPLIT5 = dict(ratio=5.0, subject="Face Value Split From Rs 10/- To Rs 2/-", kind="split")


def test_a_price_far_beyond_the_announced_ratio_is_not_restated_and_not_used(eng):
    """BOSCHLTD's two actions of 23 Dec with only the split on record: 40,855 -> 2,045."""
    pos = _held(eng, ratio=None, marks={"2026-12-14": 40855.0}, qty=10, entry=40000.0, stop_price=38000.0, target_price=48000.0, peak_price=41000.0)
    act = _act(**SPLIT5)
    assert _run(eng, act, _quotes(2045.0)) == [] and (pos.qty, pos.stop_price) == (10, 38000.0)
    assert ca.price_conflict(pos, 2045.0, EX) == "pending"               # no exit and no sale at this price
    with pytest.raises(ValueError, match="pending"):
        eng._guard_corporate_action_basis("BLSE.NS", 2045.0, AT_10)
    lines = _journal(eng, "CORPORATE_ACTION_UNCONFIRMED")
    assert len(lines) == 1 and "moved by about 20" in lines[0]["why"] and "check the holding by hand" in lines[0]["why"]
    _run(eng, act, _quotes(2060.0))
    assert len(_journal(eng, "CORPORATE_ACTION_UNCONFIRMED")) == 1       # named once a day
    # a pass without its price, at the end of the five sessions, does not fall back on the ratio
    late = datetime(2026, 12, 22, 4, 30)
    assert _run(eng, act, _quotes(0.0, now=late, ticker="OTHER.NS"), now=late, today=date(2026, 12, 22), asked=["BLSE.NS"]) == []
    assert pos.qty == 10 and pos.ca_pending[KEY]["state"] == "waiting"
    # NSE's list then carries both: applied, once
    whole = _act(ratio=20.0, subject="Face Value Split From Rs 10/- To Rs 2/- + Bonus 3:1", kind="split+bonus")
    assert len(_run(eng, whole, _quotes(2045.0))) == 1 and (pos.qty, pos.stop_price) == (200, 1900.0)


def test_a_real_fall_or_rise_on_the_day_is_still_the_split(eng):
    for px, held in ((86.0, False), (47.5, False), (46.5, True), (87.0, True)):        # 320 / 5 = 64: a rise of 34%, falls of 26% and 27%, a rise of 36%
        pos = _held(eng, ratio=None)
        out = _run(eng, _act(**SPLIT5), _quotes(px))
        assert (out == []) is held and pos.qty == (100 if held else 500), px


def test_an_older_reference_allows_more(eng):
    assert not ca.near_new_basis(5.0, 320.0, 45.0) and ca.near_new_basis(5.0, 320.0, 45.0, 2)
    assert ca.near_new_basis(5.0, 320.0, 27.0, 3) and not ca.near_new_basis(5.0, 320.0, 25.0, 9)      # three sessions at most
    assert not ca.near_new_basis(5.0, 320.0, None) and not ca.near_new_basis(0, 320.0, 64.0)


def test_before_the_open_nothing_is_written(eng):
    pos = _held(eng, ratio=None)
    assert _run(eng, _act(**SPLIT5), _quotes(16.0, now=PRE_OPEN), now=PRE_OPEN) == [] and not pos.ca_pending
