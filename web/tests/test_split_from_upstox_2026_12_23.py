"""Row S7 part 2: the job that asks Upstox before the open whether it has divided a held
stock's past prices. It keeps the ratio in memory and never touches a holding."""
from __future__ import annotations

from datetime import datetime

import pandas as pd
import pytest

from trading import corporate_actions as ca
from trading.paper import PaperPosition
from web import split_from_upstox as job
from web import state

AT = datetime(2026, 12, 23, 8, 57)
TODAY = "2026-12-23"
MARKS = {"2026-12-18": 40000.0, "2026-12-21": 40500.0, "2026-12-22": 41000.0}


class Upstox:
    def __init__(self, divide):
        self.divide, self.asked = divide, []

    def ask_daily_candles(self, key, start, end, timeout):
        self.asked.append((key, start, end, timeout))
        by = self.divide.get(key, 1.0)
        if by == "refused":
            raise ValueError("429")
        if by is None:
            return None
        return pd.DataFrame({"Close": [v / by for v in MARKS.values()]}, index=pd.to_datetime(list(MARKS)))


def _pos(t, marks=MARKS, entry=40200.0):
    p = PaperPosition(ticker=t, qty=5, entry_price=entry, entry_date=datetime(2026, 12, 1, 4, 0), sector="Auto", peak_price=41000.0,
                      entry_score=70.0, reasoning="fixture", stop_price=38000.0, target_price=48000.0, mode="nifty200_momentum")
    p.session_marks = dict(marks)
    return p


@pytest.fixture()
def book(monkeypatch):
    p = state.portfolio()
    held, lines = dict(p.positions), list(p.decision_journal)
    p.positions = {}
    monkeypatch.setattr("trading.brokers.upstox_instruments.to_instrument_keys", lambda ts: {t: t for t in ts if t != "NOKEY.NS"})
    monkeypatch.setattr(ca, "store_rows", lambda syms: [])
    monkeypatch.setattr(ca, "window_rows", lambda sym, today=None: [])
    ca.set_from_history("", {})
    yield p
    ca.set_from_history("", {})
    p.positions, p.decision_journal[:] = held, lines


def _hold(book, *pos):
    book.positions = {x.ticker: x for x in pos}


def _seen(book):
    return [e for e in book.decision_journal if e.get("action") == "CORPORATE_ACTION_SEEN_IN_PRICES"]


def test_a_divided_history_is_found_kept_for_today_and_named_once(book):
    _hold(book, _pos("BOSCHLTD.NS"), _pos("TCS.NS"), _pos("NOKEY.NS"), _pos("NEW.NS", marks={}))
    up = Upstox({"BOSCHLTD.NS": 20.0})
    before = len(_seen(book))
    assert job.run("08:57", AT, up) == {"BOSCHLTD": 20.0} == ca.from_history(TODAY)
    assert [a[0] for a in up.asked] == ["BOSCHLTD.NS", "TCS.NS"] and up.asked[0][1:] == ("2026-12-18", TODAY, job.TIMEOUT_S)
    assert job.run("09:06", AT.replace(hour=9, minute=6), up) == {"BOSCHLTD": 20.0}
    line = _seen(book)[before:]
    assert len(line) == 1 and line[0]["ratio"] == 20.0 and line[0]["marks"] == MARKS and line[0]["upstox"]["2026-12-22"] == 2050.0
    assert "divided by 20" in line[0]["why"] and "if not, nothing changes" in line[0]["why"]
    pos = book.positions["BOSCHLTD.NS"]
    assert (pos.qty, pos.stop_price, pos.ca_applied) == (5, 38000.0, [])          # nothing is changed here


def test_a_stock_that_does_not_answer_keeps_what_was_read_and_one_that_answers_differently_loses_it(book):
    _hold(book, _pos("BOSCHLTD.NS"), _pos("TCS.NS"))
    job.run("08:57", AT, Upstox({"BOSCHLTD.NS": 20.0, "TCS.NS": 2.0}))
    assert job.run("09:06", AT, Upstox({"BOSCHLTD.NS": "refused", "TCS.NS": 1.0})) == {"BOSCHLTD": 20.0}
    assert job.run("09:06", AT, Upstox({"BOSCHLTD.NS": None})) == {}


@pytest.mark.parametrize("subject,found", [
    ("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share", False), ("Bonus 3:1", False), ("Demerger", False),
    ("Scheme Of Arrangement", False), ("Rights 1:5 @ Premium Rs 100/-", False), ("Dividend - Rs 5 Per Share", True)])
@pytest.mark.parametrize("where", ["store", "window", "memory"])
def test_an_announcement_on_record_is_left_to_the_announcement(book, monkeypatch, where, subject, found):
    _hold(book, _pos("BOSCHLTD.NS"))
    row = {"symbol": "BOSCHLTD", "exDate": "23-Dec-2026", "subject": subject}
    if where == "store":
        monkeypatch.setattr(ca, "store_rows", lambda syms: [row] if syms == ["BOSCHLTD"] else [])
    elif where == "window":
        monkeypatch.setattr(ca, "window_rows", lambda sym, today=None: [row] if sym == "BOSCHLTD" else [])
    else:
        monkeypatch.setattr(ca, "remembered_rows", lambda sym: [row] if sym == "BOSCHLTD" else [])
    assert bool(job.run("08:57", AT, Upstox({"BOSCHLTD.NS": 20.0}))) is found
    row["exDate"] = "23-Oct-2026"                                      # one of two months ago says nothing about today
    assert job.run("08:57", AT, Upstox({"BOSCHLTD.NS": 20.0})) == {"BOSCHLTD": 20.0}


def test_one_day_alone_counts_only_beside_the_buy_price(book):
    one = {"2026-12-22": 41000.0}
    _hold(book, _pos("BOSCHLTD.NS", marks=one), _pos("TCS.NS", marks=one, entry=20500.0))    # a price twice what it was bought at the day before
    assert job.run("08:57", AT, Upstox({"BOSCHLTD.NS": 20.0, "TCS.NS": 2.0})) == {"BOSCHLTD": 20.0}


def test_it_asks_nothing_on_a_holiday_or_after_the_close_and_stops_in_time(book, monkeypatch):
    _hold(book, _pos("BOSCHLTD.NS"), _pos("TCS.NS"))
    up = Upstox({"BOSCHLTD.NS": 20.0})
    assert job.run("start-up", datetime(2026, 12, 25, 9, 0), up) == {} == job.run("start-up", AT.replace(hour=15, minute=30), up) and not up.asked
    monkeypatch.setattr(job, "BUDGET_S", -1.0)
    assert job.run("08:57", AT, up) == {} and not up.asked


def test_a_fault_never_reaches_the_scheduler(book, monkeypatch):
    _hold(book, _pos("BOSCHLTD.NS"))
    monkeypatch.setattr("trading.brokers.upstox_instruments.to_instrument_keys", lambda ts: 1 / 0)
    assert job.run("08:57", AT, Upstox({})) == {} and not job._LOCK.locked()
    monkeypatch.setattr("trading.data.history_broker", lambda: None)
    assert job.run("08:57", AT) == {}


def test_it_is_scheduled_twice_before_the_open_and_after_a_restart():
    import inspect
    from web import scheduler
    src = inspect.getsource(scheduler.start_if_enabled)
    assert "((8, 57), (9, 6))" in src and 'id="split_prices_startup"' in src and "split_from_upstox" in src
