"""Row S24 (EXR-07 / XR-058, 23 Dec 2026): cash the owner puts in or takes out
is neither a gain nor a loss. The drawdown ladder and the daily loss rule read
percentages of remembered totals, so those totals are scaled with the book when
Starting Capital changes, and the last equity point is restated so the next day
starts from the right number. A price correction keeps its same-rupee rule and
gains the restated point."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest

from trading import forward_validation as fv
from trading.config import Config
from trading.paper import Portfolio
from trading.tests.test_exit_ruler_ocean_ladder_2026_10_02 import _hold, eng  # noqa: F401  (eng is a fixture)
from web import trade_audit as ta

CR = 1_00_00_000.0
NAMES = ("AA.NS", "BB.NS", "CC.NS", "DD.NS")


def _book(eng, drawdown):
    """Four holdings plus cash, `drawdown` below the peak on today's prices."""
    p = eng.portfolio
    prices = {t: float(eng._frames[t]["Close"].iloc[-1]) for t in NAMES}
    for t in NAMES:
        _hold(p, t, prices[t], tags=["owner_pick"])
    p.dd_peak_equity = p.equity(prices) / (1 + drawdown)
    return p, prices


def _change_capital(eng, delta):
    eng.cfg.starting_capital = eng.portfolio.capital_base + delta
    return eng.portfolio.sync_capital(eng.cfg)


def _cuts(p):
    return [e for e in p.decision_journal if e.get("action") == "DRAWDOWN_LADDER_CUT"]


# ---- the drawdown ladder (live today)

def test_taking_cash_out_sells_nothing(eng):
    """-9.1% under the peak is above the -10% step. The old rule moved the peak
    by the same rupees: with 60% of the cash gone it read far below -10%."""
    p, prices = _book(eng, -0.091)
    out = -0.6 * p.cash
    rupees = (p.equity(prices) + out) / (p.dd_peak_equity + out) - 1
    assert rupees < -0.10                                      # what the old rule would read
    _change_capital(eng, out)
    assert p.equity(prices) / p.dd_peak_equity - 1 == pytest.approx(-0.091)
    eng.refresh()
    assert len(p.positions) == 4 and not _cuts(p)


def test_putting_cash_in_does_not_hide_a_real_fall(eng):
    p, prices = _book(eng, -0.12)
    _change_capital(eng, +5 * CR)
    assert p.equity(prices) / p.dd_peak_equity - 1 == pytest.approx(-0.12)
    eng.refresh()
    assert len(p.positions) == 2 and len(_cuts(p)) == 1        # the -10% step still sells its half


def test_a_deposit_after_the_half_sale_does_not_arm_it_again(eng):
    p, _prices = _book(eng, -0.12)
    eng.refresh()
    assert len(p.positions) == 2 and p.dd_cut_level == "cut_half"
    level = eng.drawdown_gov.active_level
    _change_capital(eng, +5 * CR)
    eng.refresh()
    assert eng.drawdown_gov.active_level == level              # the same reading, so the same step
    _change_capital(eng, -5 * CR)
    eng.refresh()
    assert len(p.positions) == 2 and len(_cuts(p)) == 1


def test_the_buy_stop_at_minus_8_reads_the_same_before_and_after(eng):
    p, prices = _book(eng, -0.09)
    eng._update_drawdown(prices, datetime.utcnow(), cut_allowed=False)
    assert eng.drawdown_gov.halt_new_entries is True
    _change_capital(eng, +5 * CR)
    eng._update_drawdown(prices, datetime.utcnow(), cut_allowed=False)
    assert eng.drawdown_gov.halt_new_entries is True


# ---- the daily loss rule (switched off by the owner; right when it is on)

@pytest.mark.parametrize("delta", [-0.5 * CR, +5 * CR])
def test_the_day_reads_the_same_percentage_after_a_mid_day_change(eng, delta):
    p, prices = _book(eng, 0.0)
    now = datetime.utcnow()
    p.risk_day, p.risk_day_equity = now.date().isoformat(), p.equity(prices) / 0.985     # -1.5% today
    _change_capital(eng, delta)
    assert p.equity(prices) / p.risk_day_equity - 1 == pytest.approx(-0.015)
    eng._roll_risk_day(p.equity(prices), now)
    assert eng.risk.day_start_equity == pytest.approx(p.risk_day_equity)


@pytest.mark.parametrize("delta", [-1 * CR, +1 * CR])
def test_the_next_day_starts_without_the_moved_cash(eng, delta):
    """The next day's start is the last equity point: a change made after the
    day's last pass read as that night's loss (or hid a real one)."""
    p, prices = _book(eng, 0.0)
    evening = datetime.utcnow() - timedelta(days=1)
    last = p.equity(prices)
    p.equity_history = [(evening.isoformat(), last)]
    p.risk_day, p.risk_day_equity = evening.date().isoformat(), last
    _change_capital(eng, delta)
    assert len(p.equity_history) == 2
    assert p.equity_history[0] == (evening.isoformat(), last)               # the real reading is kept
    assert p.equity_history[1][1] == pytest.approx(last + delta)
    morning = p.equity(prices) * 0.99                                       # a real 1% fall overnight
    eng._roll_risk_day(morning, datetime.utcnow())
    assert morning / eng.risk.day_start_equity - 1 == pytest.approx(-0.01)


# ---- the change itself

def test_a_first_capital_change_with_no_history_and_no_peak_is_plain(tmp_path):
    cfg = Config(state_dir=str(tmp_path))
    p = Portfolio.fresh(cfg)
    cfg.starting_capital = p.capital_base + CR
    p.sync_capital(cfg)
    assert p.equity_history == [] and p.dd_peak_equity == 0.0 and p.risk_day_equity == 0.0
    assert p.cash == pytest.approx(cfg.starting_capital)
    assert p.decision_journal[-1]["baselines_moved"] == {}


def test_a_refused_withdrawal_moves_nothing(eng):
    p, _prices = _book(eng, -0.05)
    p.equity_history = [(datetime.utcnow().isoformat(), 5 * CR)]
    before = (p.cash, p.capital_base, p.dd_peak_equity, p.risk_day_equity, list(p.equity_history))
    assert _change_capital(eng, -(p.cash + 1000)) is None
    assert (p.cash, p.capital_base, p.dd_peak_equity, p.risk_day_equity, p.equity_history) == before
    assert p.decision_journal[-1]["action"] == "CAPITAL_ADJUST_BLOCKED"


def test_taking_everything_out_of_an_all_cash_book_does_not_divide_by_zero(tmp_path):
    cfg = Config(state_dir=str(tmp_path))
    p = Portfolio.fresh(cfg)
    p.dd_peak_equity = p.cash * 1.1
    p.equity_history = [("2026-12-22T10:00:00", p.cash)]
    peak = p.dd_peak_equity
    cfg.starting_capital = 0.0
    p.sync_capital(cfg)
    assert p.cash == 0.0 and p.dd_peak_equity == pytest.approx(peak - 5 * CR)
    assert len(p.equity_history) == 1                          # no reading of an empty book is invented


def test_the_journal_line_says_what_moved_and_the_book_survives_a_save(eng):
    p, prices = _book(eng, -0.05)
    p.risk_day_equity = p.equity(prices)
    p.equity_history = [(datetime.utcnow().isoformat(), p.equity(prices))]
    peak, day = p.dd_peak_equity, p.risk_day_equity
    _change_capital(eng, -CR)
    line = p.decision_journal[-1]
    assert line["action"] == "CAPITAL_ADJUST"
    moved = line["baselines_moved"]
    assert moved["dd_peak_equity"] == {"from": round(peak, 2), "to": round(p.dd_peak_equity, 2)}
    assert moved["risk_day_equity"] == {"from": round(day, 2), "to": round(p.risk_day_equity, 2)}
    assert moved["equity_point"] == round(p.equity_history[-1][1], 2)
    assert line["ts"] == p.equity_history[-1][0]
    p.save()
    back = Portfolio.load_or_fresh(eng.cfg)
    assert back.dd_peak_equity == pytest.approx(p.dd_peak_equity)
    assert back.risk_day_equity == pytest.approx(p.risk_day_equity)
    assert back.equity_history[-1][1] == pytest.approx(p.equity_history[-1][1])
    assert back.sync_capital(eng.cfg) is None                  # and it is not applied a second time


def test_a_sale_or_its_save_cannot_land_inside_the_change(eng, monkeypatch):
    """An owner sale takes only the book lock. Baselines, cash and base move in
    one block under it, so a sale is never lost and a half-made change is
    never saved."""
    p, prices = _book(eng, -0.05)
    p.equity_history = [(datetime.utcnow().isoformat(), p.equity(prices))]
    seen = []

    class Watched(list):
        def append(self, item):                                # called half way through the change
            t = threading.Thread(target=lambda: seen.append(p._lock.acquire(blocking=False)))
            t.start(); t.join()
            super().append(item)
    p.equity_history = Watched(p.equity_history)

    class Journal(list):
        def append(self, item):                                # and at its very end
            t = threading.Thread(target=lambda: seen.append(p._lock.acquire(blocking=False)))
            t.start(); t.join()
            super().append(item)
    p.decision_journal = Journal(p.decision_journal)
    _change_capital(eng, -CR)
    assert seen == [False, False]
    assert p._lock.acquire(blocking=False)                     # and it is released afterwards
    p._lock.release()


def test_the_validation_report_reads_a_withdrawal_as_no_loss():
    """The report removes the capital change between two points. Re-reading the
    OLD point with the NEW capital made a flat book show a 16.7% fall; the
    added point (last reading + cash moved) reads flat."""
    def point(ts, value, capital):
        return {"kind": "equity", "book_epoch": "e", "run": {"id": "r"}, "point": [ts, value], "capital_base": capital}
    book = {"kind": "book", "book_epoch": "e", "observed_at": "2026-12-23T12:00:00", "open_trade_ids": []}
    flat = [point("2026-12-22T10:00:00+00:00", 6 * CR, 5 * CR), point("2026-12-23T04:00:00+00:00", 5 * CR, 4 * CR)]
    out = fv.report([book, *flat])["shared_book"]
    assert out["max_drawdown_pct"] == pytest.approx(0.0) and out["final_equity"] == pytest.approx(6 * CR)


# ---- /trades/correct: the same-rupee rule stays, the last point is restated

def test_a_correction_keeps_the_same_rupees_and_says_so(eng):
    """The peak was read on a book holding the same wrong rupees, so peak + d is
    the peak the corrected book really had. Scaling would hold back a real cut."""
    p = eng.portfolio
    now = datetime.utcnow()
    p.dd_peak_equity, p.risk_day, p.risk_day_equity = 5.5 * CR, now.date().isoformat(), 5.0 * CR
    p.equity_history = [((now - timedelta(minutes=30)).isoformat(), 4.96 * CR)]
    moved = ta.shift_baselines(p, -30_00_000.0, now)
    assert p.dd_peak_equity == pytest.approx(5.2 * CR) and p.risk_day_equity == pytest.approx(4.7 * CR)
    assert (4.96 * CR - 30_00_000) / p.dd_peak_equity - 1 == pytest.approx(-0.1038, abs=1e-4)
    assert moved["equity_point"] == round(4.66 * CR, 2) == round(p.equity_history[-1][1], 2)


@pytest.mark.parametrize("when", ["after the last pass", "before the first pass"])
def test_a_correction_outside_the_day_is_not_the_next_days_loss(eng, when):
    p = eng.portfolio
    today = datetime.utcnow()
    yesterday = today - timedelta(days=1)
    p.equity_history = [(yesterday.isoformat(), 5.0 * CR)]
    p.risk_day, p.risk_day_equity = yesterday.date().isoformat(), 5.0 * CR
    ta.shift_baselines(p, -15_00_000.0, yesterday + timedelta(hours=1) if when.startswith("after") else today)
    book = 5.0 * CR - 15_00_000                                 # a flat market overnight
    eng._roll_risk_day(book, today)
    assert book / eng.risk.day_start_equity - 1 == pytest.approx(0.0)


def _wrong_import(p, typed_at):
    """What /positions/new books: cash falls by the typed cost, the holding is
    valued at it, and the owner's buy date can be months back."""
    _hold(p, "AA.NS", 250.0)
    pos = p.positions["AA.NS"]
    pos.entry_date = typed_at - timedelta(days=90)
    pos.trade_evidence = {"schema": 1, "entry": {"at": typed_at.replace(tzinfo=timezone.utc).isoformat()}}
    return pos


@pytest.mark.parametrize("read_since,points", [(False, 1), (True, 2)])
def test_a_reading_older_than_the_wrong_fill_is_left_alone(eng, read_since, points):
    """Typed wrong at 18:00, corrected at 18:05, last reading 15:35: that
    reading never held the wrong rupees (review of 23 Dec)."""
    p, now = eng.portfolio, datetime.utcnow()
    pos = _wrong_import(p, now - timedelta(minutes=5))
    p.equity_history = [((now - timedelta(minutes=1 if read_since else 150)).isoformat(), 5.0 * CR)]
    moved = ta.shift_baselines(p, 14_99_500.0, now, ta._booked_at(pos))
    assert len(p.equity_history) == points and ("equity_point" in moved) is read_since


def test_when_a_fill_was_booked():
    at = datetime(2026, 12, 21, 12, 30)
    class T: entry_date, exit_date, trade_evidence = at, at + timedelta(days=1), {}
    assert ta._booked_at(T) == at and ta._booked_at(T, "exit") == at + timedelta(days=1)
    T.trade_evidence = {"entry": {"at": "2026-12-21T18:00:00+05:30"}}
    assert ta._booked_at(T) == at                                             # any clock, one basis
    T.trade_evidence, T.entry_date = {"entry": None}, "junk"
    assert ta._booked_at(T) is None                                           # unknown: restated, as for any old trade


def test_a_settings_save_with_no_change_does_not_wait_for_the_book(eng):
    """It runs on the event loop: a wait there stops every page."""
    p, done = eng.portfolio, []
    p._lock.acquire()
    try:
        t = threading.Thread(target=lambda: done.append(p.sync_capital(eng.cfg)))
        t.start(); t.join(timeout=2)
        assert done == [None]
    finally:
        p._lock.release()


def test_several_corrections_in_one_tap_leave_one_point(eng):
    p, now = eng.portfolio, datetime.utcnow()
    p.equity_history = [((now - timedelta(hours=1)).isoformat(), 5.0 * CR)]
    for d in (-1_00_000.0, +40_000.0, -10_000.0):
        ta.shift_baselines(p, d, now)
    assert len(p.equity_history) == 2
    assert p.equity_history[-1] == (now.isoformat(), pytest.approx(5.0 * CR - 70_000))
    assert ta.shift_baselines(p, 0.0, now) == {} and len(p.equity_history) == 2


@pytest.mark.parametrize("bad", [None, "x", float("nan")])
def test_an_unreadable_last_point_is_left_alone(eng, bad):
    p = eng.portfolio
    p.equity_history = [("2026-12-22T10:00:00", bad)]
    assert p.add_flow_point(1000.0, "2026-12-23T10:00:00") is False
    assert len(p.equity_history) == 1
