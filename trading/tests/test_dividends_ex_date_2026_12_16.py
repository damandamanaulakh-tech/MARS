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
    eng, _pos, _quotes, _journal, EX, TODAY, AT_10, PRE_OPEN, NO_PRICE)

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
    ("Special Dividend Rs -10 Per Share/Interim Dividend Rs - 26 Per Share", 36.0),
    ("Interim Divdend - Rs 7.60 Per Share", 7.6),
    ("Interim Dividned - Rs 135 Per Share", 135.0),
])
def test_the_rupees_per_share_are_read_from_the_announcement(subject, amount):
    assert ca.parse_dividend(subject) == pytest.approx(amount)


@pytest.mark.parametrize("subject", ["Dividend - Nil", "Dividend 50%", "Bonus 1:1",
                                     "Annual General Meeting", "Face Value Split From Rs 10 To Rs 5", ""])
def test_no_rupee_amount_means_no_dividend(subject):
    assert ca.parse_dividend(subject) is None


def test_rows_are_one_per_ex_date_and_a_repeated_or_reworded_row_counts_once():
    """Review 16 Dec: NSE lists one dividend under several rows (PIONEEREMB
    04-Jul-2022 'AGM/Dividend - Rs 0.3' and 'Dividend - Rs 0.30'); a row
    reworded in place stays in the store beside the old one. The amount is
    the largest single row, never a sum of rows."""
    rows = [{"symbol": "BLSE", "exDate": "15-Dec-2026", "subject": "Annual General Meeting/Dividend - Rs 0.3 Per Share"},
            {"symbol": "BLSE", "exDate": "15-Dec-2026", "subject": "Dividend - Rs 0.30 Per Share"},
            {"symbol": "BLSE", "exDate": "15-Dec-2026", "subject": "Bonus 1:1"}]
    out = ca.parse_dividends(rows)
    assert len(out) == 1 and out[0]["ex_date"] == EX and out[0]["amount"] == 0.3
    rows = [{"symbol": "BLSE", "exDate": "15-Dec-2026", "subject": "Interim Dividend - Rs 10 Per Share"},
            {"symbol": "BLSE", "exDate": "15-Dec-2026",
             "subject": "Interim Dividend - Rs 10 Per Share/ Special Dividend - Rs 30 Per Share"}]
    assert ca.parse_dividends(rows)[0]["amount"] == 40.0


def test_on_the_ex_date_the_cash_is_credited_and_the_levels_move_by_the_dividend(eng):
    eng.portfolio.positions["BLSE.NS"] = pos = _pos()      # 100 sh, stop 304, target 384, peak 330
    cash0 = eng.portfolio.cash
    _run(eng, _div(20.0))
    assert eng.portfolio.cash == pytest.approx(cash0 + 2000.0)
    assert (pos.stop_price, pos.target_price, pos.peak_price) == (284.0, 364.0, 310.0)
    assert pos.entry_price == 320.0 and pos.qty == 100       # the cost and the shares are unchanged
    assert [d["key"] for d in pos.dividends_applied] == [DIV_KEY]
    assert DIV_KEY not in (pos.ca_applied or [])             # never read as a share action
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



def test_the_dividend_never_looks_like_a_split_to_the_valuation_or_history_checks(eng):
    """Review 16 Dec: a DIV key in ca_applied read as a split of unknown ratio
    paused the score and danger checks for months and froze a valuation target."""
    eng.portfolio.positions["BLSE.NS"] = pos = _pos(
        val_target={"source": "valuation", "anchor_date": "2026-10-01", "t_entry": 380.0})
    _run(eng, _div(20.0))
    assert pos.ca_applied == []
    assert ca.val_target_unrestated(pos) == [] and ca.absorbed_actions(pos) == []


def _bonus(ratio=1.5, subject="Bonus 1:2"):
    return {"symbol": "BLSE", "ex_date": EX, "kind": "bonus", "ratio": ratio,
            "subject": subject, "isin": "", "source": "test"}


def test_a_bonus_on_the_same_ex_date_is_settled_first_and_the_dividend_paid_on_the_old_shares(eng):
    """100 shares at 320, a 1:2 bonus and a Rs 20 dividend on one ex-date: the
    bonus makes 150 shares; the dividend belongs to the 100 held at the record
    date (Rs 2,000) and moves the new-basis levels by 20 / 1.5."""
    eng.portfolio.positions["BLSE.NS"] = pos = _pos()
    cash0 = eng.portfolio.cash
    eng.apply_corporate_actions(today=TODAY, actions_for=lambda s: [_bonus()], now=AT_10, quotes=NO_PRICE, asked=["BLSE.NS"],
                                dividends_for=lambda syms: {"BLSE": [_div(20.0)]})
    assert pos.qty == 150
    assert eng.portfolio.cash == pytest.approx(cash0 + 2000.0)
    assert pos.stop_price == pytest.approx(round(304.0 / 1.5 - 20.0 / 1.5, 2), abs=0.02)
    assert pos.target_price == pytest.approx(round(384.0 / 1.5 - 20.0 / 1.5, 2), abs=0.02)


def test_while_a_same_day_share_action_waits_the_dividend_waits_too(eng):
    eng.portfolio.positions["BLSE.NS"] = pos = _pos()
    pos.ca_pending = {"BLSE|" + EX: {"state": "waiting", "ex_date": EX, "ratio": 2.0}}
    cash0 = eng.portfolio.cash
    eng._apply_dividends(TODAY, ca.recent_sessions(TODAY), AT_10,
                         AT_10.replace(hour=10), lambda syms: {"BLSE": [_div(20.0)]},
                         share_acts={"BLSE": [_bonus(2.0, "Bonus 1:1")]})
    assert eng.portfolio.cash == cash0 and pos.dividends_applied == []


def test_a_revised_ex_date_with_the_same_amount_is_not_credited_twice(eng):
    eng.portfolio.positions["BLSE.NS"] = pos = _pos(entry_date=datetime(2026, 11, 2, 4, 0))
    cash0 = eng.portfolio.cash
    _run(eng, _div(20.0, ex="2026-12-11"))
    _run(eng, _div(20.0, ex="2026-12-15"))
    assert eng.portfolio.cash == pytest.approx(cash0 + 2000.0)
    assert len(_journal(eng, "DIVIDEND_NOT_CREDITED_TWICE")) == 1
    _run(eng, _div(20.0, ex="2026-12-15"))                   # and that line once only
    assert len(_journal(eng, "DIVIDEND_NOT_CREDITED_TWICE")) == 1


def test_a_mark_from_before_the_ex_date_moves_with_the_dividend(eng):
    """Review 16 Dec: with the cash booked, a holding without a fresh quote
    must not be marked at its cum-dividend price (equity and the saved
    drawdown peak would read the dividend twice)."""
    from trading import portfolio_marks as pm
    eng.portfolio.positions["BLSE.NS"] = pos = _pos()
    pm.remember(pos, 320.0, "upstox", datetime(2026, 12, 12, 9, 0), asof="2026-12-12")
    _run(eng, _div(20.0))
    assert pos.last_mark["price"] == 300.0
    pos2 = _pos()
    pm.remember(pos2, 301.0, "upstox", AT_10, asof=EX)        # already an ex-date price
    eng.portfolio.positions = {"BLSE.NS": pos2}
    _run(eng, _div(20.0))
    assert pos2.last_mark["price"] == 301.0


def test_a_stored_close_from_before_the_ex_date_is_not_used_as_the_mark(eng):
    import pandas as pd
    from trading import portfolio_marks as pm
    eng.portfolio.positions["BLSE.NS"] = pos = _pos()
    pm.remember(pos, 320.0, "stored_close", datetime(2026, 12, 12, 12, 0), asof="2026-12-12")
    _run(eng, _div(20.0))
    frame = pd.DataFrame({"Close": [320.0]}, index=pd.DatetimeIndex([pd.Timestamp("2026-12-14")]))
    marks = pm.collect(eng.portfolio, {}, {"BLSE.NS": frame}, {}, AT_10)
    assert marks.get("BLSE.NS") == 300.0                     # the adjusted mark, not the old close


def test_a_close_under_the_stop_the_day_before_the_ex_date_is_still_sold(eng):
    """Critic 16 Dec: Tue closes at 303 under the 304 stop and is not sold; Wed
    is a Rs 2 ex-dividend date, so the stop is now 302. The overdue check
    judges Tue's cum-dividend close against the stop on the same basis (304),
    so the sale owed at the next pass still happens."""
    import pandas as pd
    from trading import stop_watch as sw
    pos = _pos(entry_date=datetime(2026, 12, 1, 4, 0))
    eng.portfolio.positions["BLSE.NS"] = pos
    _run(eng, _div(2.0, ex="2026-12-16"), now=datetime(2026, 12, 16, 4, 30), today=date(2026, 12, 16))
    assert pos.stop_price == 302.0
    frame = pd.DataFrame({"Close": [310.0, 303.0]},
                         index=pd.DatetimeIndex([pd.Timestamp("2026-12-14"), pd.Timestamp("2026-12-15")]))
    cfg = eng._exit_cfg(pos, eng.cfg)
    flag = sw.overdue(pos, frame, datetime(2026, 12, 16, 4, 30), cfg)
    assert flag is not None and flag["close"] == 303.0 and flag["stop"] == 304.0
    line = {"close_date": "2026-12-15", "close": 303.0, "stop": 304.0}
    assert sw.still_due(pos, line, datetime(2026, 12, 16, 4, 30), cfg) is True
    assert sw.dividend_drop_after(pos, date(2026, 12, 15)) == 2.0
    assert sw.dividend_drop_after(pos, date(2026, 12, 16)) == 0.0



def test_an_interim_and_a_final_of_the_same_amount_are_two_dividends(eng):
    """Second review 16 Dec: GRANULES 2020 - Interim Rs 0.25 ex 28-Jul and
    AGM/Dividend Rs 0.25 ex 05-Aug are two payouts, not a revised date."""
    eng.portfolio.positions["BLSE.NS"] = pos = _pos(entry_date=datetime(2026, 11, 2, 4, 0))
    cash0 = eng.portfolio.cash
    _run(eng, _div(5.0, ex="2026-12-11", subject="Interim Dividend - Rs 5 Per Share"))
    _run(eng, _div(5.0, ex="2026-12-15", subject="Annual General Meeting/Final Dividend - Rs 5 Per Share"))
    assert eng.portfolio.cash == pytest.approx(cash0 + 1000.0)
    assert not _journal(eng, "DIVIDEND_NOT_CREDITED_TWICE")


def test_same_day_rows_of_different_types_are_added_and_a_revised_rate_wins():
    rows = [{"symbol": "NESTLEIND", "exDate": "21-Apr-2023", "subject": "Final Dividend - Rs 75 Per Share"},
            {"symbol": "NESTLEIND", "exDate": "21-Apr-2023", "subject": "Interim Dividend - Rs 27 Per Share"}]
    assert ca.parse_dividends(rows)[0]["amount"] == 102.0
    rows = [{"symbol": "X", "exDate": "15-Dec-2026", "subject": "Dividend - Rs 50 Per Share"},
            {"symbol": "X", "exDate": "15-Dec-2026", "subject": "Dividend - Rs 5 Per Share (Rate Revised)"}]
    assert ca.parse_dividends(rows)[0]["amount"] == 5.0
    rows = [{"symbol": "X", "exDate": "15-Dec-2026", "subject": "Dividend - Rs 5 Per Share (Date Revised)"},
            {"symbol": "X", "exDate": "15-Dec-2026", "subject": "Dividend - Rs 5.00 Per Share"}]
    assert ca.parse_dividends(rows)[0]["amount"] == 5.0


def test_a_mark_received_before_the_open_on_the_ex_date_moves_with_the_dividend(eng):
    """Second review 16 Dec: a refresh at 08:40 IST on the ex-date stores
    yesterday's cum-dividend price with a receipt date equal to the ex-date."""
    from trading import portfolio_marks as pm
    eng.portfolio.positions["BLSE.NS"] = pos = _pos()
    pm.remember(pos, 320.0, "upstox", datetime(2026, 12, 15, 3, 10))       # 08:40 IST
    _run(eng, _div(20.0))
    assert pos.last_mark["price"] == 300.0
