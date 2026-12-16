"""Row S27 part 1 (EXR-12, owner "OK"; the owner's S7 rule: the company's own
announcement decides): a cash dividend on a held name.

On the ex-date the price drops by about the dividend. The app neither credited
the cash nor moved the levels, so the drop read as a loss and a large special
dividend could fire the stop - a STOP_LOSS on a holding whose owner lost
nothing. Now the cash (qty x rupees per share) is credited and the stop,
target and trail peak are lowered by the same rupees, once per dividend, from
09:15 IST on the ex-date. No sale, ever.
"""
from __future__ import annotations

from datetime import date, datetime

import pytest

from trading import corporate_actions as ca
from trading.tests.test_ca_price_check_2026_12_15 import (   # noqa: F401
    eng, _pos, _quotes, _journal, EX, TODAY, AT_10, PRE_OPEN)

DIV_KEY = "DIV|BLSE|" + EX


def _div(amount=20.0, ex=EX, subject="Special Dividend - Rs 20 Per Share"):
    return {"symbol": "BLSE", "ex_date": ex, "amount": amount, "subject": subject, "source": "test"}


def _run(eng, divs, now=AT_10, today=TODAY):
    divs = divs if isinstance(divs, list) else [divs]
    return eng.apply_corporate_actions(today=today, actions_for=lambda s: [], now=now,
                                       dividends_for=lambda syms: {"BLSE": divs})


@pytest.mark.parametrize("subject,amount", [
    ("Dividend - Rs 10 Per Share", 10.0),
    ("Interim Dividend - Rs 2.50 Per Share", 2.5),
    ("Special Dividend - Rs 50 Per Share", 50.0),
    ("Final Dividend Rs.4.50 Per Share And Special Centenary Dividend Rs.5.50 Per Share", 10.0),
    ("Annual General Meeting / Final Dividend Rs 0.60  And Special Dividend Rs 1.40 Per Share.", 2.0),
    ("Final Dividend Re.0.75 Per Share", 0.75),
    ("Final Dividend Rs.4/- Per Share", 4.0),
    ("Face Value Split From Rs 10 To Rs 5 And Dividend Rs 2 Per Share", 2.0),
])
def test_the_rupees_per_share_are_read_from_the_announcement(subject, amount):
    assert ca.parse_dividend(subject) == pytest.approx(amount)


@pytest.mark.parametrize("subject", ["Dividend - Nil", "Dividend 50%", "Bonus 1:1",
                                     "Annual General Meeting", "Face Value Split From Rs 10 To Rs 5", ""])
def test_no_rupee_amount_means_no_dividend(subject):
    assert ca.parse_dividend(subject) is None


def test_rows_are_one_per_ex_date_and_a_second_copy_counts_once():
    rows = [{"symbol": "BLSE", "exDate": "15-Dec-2026", "subject": "Interim Dividend - Rs 5 Per Share", "source": "nse_api"},
            {"symbol": "BLSE", "exDate": "15-Dec-2026", "subject": "Interim Dividend - Rs 5 Per Share", "source": "store"},
            {"symbol": "BLSE", "exDate": "15-Dec-2026", "subject": "Special Dividend - Rs 20 Per Share", "source": "nse_api"},
            {"symbol": "BLSE", "exDate": "15-Dec-2026", "subject": "Bonus 1:1", "source": "nse_api"}]
    out = ca.parse_dividends(rows)
    assert len(out) == 1 and out[0]["ex_date"] == EX and out[0]["amount"] == 25.0


def test_on_the_ex_date_the_cash_is_credited_and_the_levels_move_by_the_dividend(eng):
    eng.portfolio.positions["BLSE.NS"] = pos = _pos()      # 100 sh, stop 304, target 384, peak 330
    cash0 = eng.portfolio.cash
    _run(eng, _div(20.0))
    assert eng.portfolio.cash == pytest.approx(cash0 + 2000.0)
    assert (pos.stop_price, pos.target_price, pos.peak_price) == (284.0, 364.0, 310.0)
    assert pos.entry_price == 320.0 and pos.qty == 100       # the cost and the shares are unchanged
    assert DIV_KEY in pos.ca_applied
    line = _journal(eng, "DIVIDEND_CREDITED")[-1]
    assert line["credited"] == 2000.0 and line["amount_per_share"] == 20.0
    assert not eng.portfolio.trades                          # nothing sold
    _run(eng, _div(20.0))                                    # once only
    assert eng.portfolio.cash == pytest.approx(cash0 + 2000.0)
    assert pos.stop_price == 284.0 and len(_journal(eng, "DIVIDEND_CREDITED")) == 1


def test_before_the_open_on_the_ex_date_it_waits(eng):
    eng.portfolio.positions["BLSE.NS"] = pos = _pos()
    cash0 = eng.portfolio.cash
    _run(eng, _div(20.0), now=PRE_OPEN)
    assert eng.portfolio.cash == cash0 and pos.stop_price == 304.0
    _run(eng, _div(20.0), now=AT_10)
    assert eng.portfolio.cash == pytest.approx(cash0 + 2000.0)


def test_a_holding_bought_on_the_ex_date_gets_no_dividend(eng):
    eng.portfolio.positions["BLSE.NS"] = pos = _pos(entry_date=datetime(2026, 12, 15, 4, 0))
    cash0 = eng.portfolio.cash
    _run(eng, _div(20.0))
    assert eng.portfolio.cash == cash0 and pos.stop_price == 304.0


def test_a_dividend_older_than_five_sessions_is_not_credited_late(eng):
    eng.portfolio.positions["BLSE.NS"] = pos = _pos(entry_date=datetime(2026, 11, 2, 4, 0))
    cash0 = eng.portfolio.cash
    _run(eng, _div(20.0, ex="2026-12-01"))
    assert eng.portfolio.cash == cash0 and pos.stop_price == 304.0
    _run(eng, _div(20.0, ex="2026-12-10"))                   # three sessions back: credited
    assert eng.portfolio.cash == pytest.approx(cash0 + 2000.0)


def test_a_future_dividend_is_not_credited(eng):
    eng.portfolio.positions["BLSE.NS"] = pos = _pos()
    cash0 = eng.portfolio.cash
    _run(eng, _div(20.0, ex="2026-12-18"))
    assert eng.portfolio.cash == cash0 and pos.stop_price == 304.0


def test_an_unreadable_lookup_changes_nothing(eng):
    eng.portfolio.positions["BLSE.NS"] = pos = _pos()
    cash0 = eng.portfolio.cash
    def boom(syms):
        raise RuntimeError("store down")
    eng.apply_corporate_actions(today=TODAY, actions_for=lambda s: [], now=AT_10, dividends_for=boom)
    assert eng.portfolio.cash == cash0 and pos.stop_price == 304.0


def test_the_daily_fetch_rows_reach_the_step(eng):
    """The production lookup reads the store and the process's own fetch."""
    ca.clear_remembered()
    try:
        ca.remember_rows("BLSE", [{"symbol": "BLSE", "exDate": "15-Dec-2026",
                                   "subject": "Special Dividend - Rs 20 Per Share", "source": "nse_api"}])
        eng.portfolio.positions["BLSE.NS"] = pos = _pos()
        cash0 = eng.portfolio.cash
        eng.apply_corporate_actions(today=TODAY, actions_for=lambda s: [], now=AT_10)
        assert eng.portfolio.cash == pytest.approx(cash0 + 2000.0) and pos.stop_price == 284.0
    finally:
        ca.clear_remembered()


def test_a_large_special_dividend_no_longer_fires_the_stop(eng):
    """The fault: a Rs 20 special dividend on a Rs 320 holding (6%) opens it
    at 300, under its 304 stop - a STOP_LOSS on a holding whose owner lost
    nothing. With the dividend applied the stop is 284 and nothing is sold."""
    from trading.exits import check_exit
    eng.portfolio.positions["BLSE.NS"] = pos = _pos()
    before = check_exit(pos, 300.0, 70.0, eng._exit_cfg(pos, eng.cfg), now=AT_10)
    assert before is not None and "STOP" in str(before).upper()
    _run(eng, _div(20.0))
    after = check_exit(pos, 300.0, 70.0, eng._exit_cfg(pos, eng.cfg), now=AT_10)
    assert after is None or "STOP" not in str(after).upper()
