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
    job._READ.clear()
    yield p
    ca.set_from_history("", {})
    job._READ.clear()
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
    assert sorted(a[0] for a in up.asked) == ["BOSCHLTD.NS", "TCS.NS"] and up.asked[0][1:] == ("2026-12-18", TODAY, job.TIMEOUT_S)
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


def _row(monkeypatch, where, row):
    if where == "store":
        monkeypatch.setattr(ca, "store_rows", lambda syms: [row] if syms == ["BOSCHLTD"] else [])
    elif where == "window":
        monkeypatch.setattr(ca, "window_rows", lambda sym, today=None: [row] if sym == "BOSCHLTD" else [])
    else:
        monkeypatch.setattr(ca, "remembered_rows", lambda sym: [row] if sym == "BOSCHLTD" else [])


@pytest.mark.parametrize("subject,found", [
    ("Demerger", False), ("Scheme Of Arrangement", False), ("Rights 1:5 @ Premium Rs 100/-", False),
    ("Special Dividend - Rs 20000 Per Share", False), ("Dividend - Rs 1300 Per Share", False), ("Dividend - Rs 5 Per Share", True)])
@pytest.mark.parametrize("where", ["store", "window", "memory"])
def test_where_something_else_moves_the_price_nothing_is_read(book, monkeypatch, where, subject, found):
    _hold(book, _pos("BOSCHLTD.NS"))
    row = {"symbol": "BOSCHLTD", "exDate": "23-Dec-2026", "subject": subject}
    _row(monkeypatch, where, row)
    assert bool(job.run("08:57", AT, Upstox({"BOSCHLTD.NS": 20.0}))) is found
    row["exDate"] = "23-Oct-2026"                                      # one of two months ago says nothing about today
    assert job.run("08:57", AT, Upstox({"BOSCHLTD.NS": 20.0})) == {"BOSCHLTD": 20.0}


SPLIT = "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share"


@pytest.mark.parametrize("where", ["store", "window", "memory"])
def test_beside_an_announced_ratio_upstoxs_own_is_kept_and_named_where_they_differ(book, monkeypatch, where):
    _hold(book, _pos("BOSCHLTD.NS"))
    row = {"symbol": "BOSCHLTD", "exDate": "23-Dec-2026", "subject": SPLIT}
    _row(monkeypatch, where, row)
    before = len(_seen(book))
    assert job.run("08:57", AT, Upstox({"BOSCHLTD.NS": 5.0})) == {"BOSCHLTD": 5.0} and len(_seen(book)) == before
    assert job.run("08:57", AT, Upstox({})) == {"BOSCHLTD": 1.0} and len(_seen(book)) == before      # Upstox has divided nothing
    ca.set_from_history("", {})
    assert job.run("08:57", AT, Upstox({"BOSCHLTD.NS": 20.0})) == {"BOSCHLTD": 20.0}
    line = _seen(book)[-1]
    assert line["announced"][0] == 5.0 and "the announced ratio is 5" in line["why"] and "divided by 20" in line["why"]
    row["exDate"] = "24-Dec-2026"                                      # tomorrow's split: nothing is read today
    assert job.run("08:57", AT, Upstox({"BOSCHLTD.NS": 5.0})) == {}


def test_an_open_action_keeps_its_ratio_after_nses_row_has_left_the_window(book):
    pos = _pos("BOSCHLTD.NS")
    pos.ca_pending = {"BOSCHLTD|2026-12-04": {"state": "waiting", "ratio": 1.5, "ex_date": "2026-12-04", "beyond": True}}
    _hold(book, pos)
    assert job.run("08:57", AT, Upstox({})) == {"BOSCHLTD": 1.0}
    pos.ca_pending["BOSCHLTD|2026-12-04"]["state"] = "applied"
    assert job.run("08:57", AT, Upstox({})) == {}


def test_one_day_alone_counts_only_beside_the_buy_price(book):
    one = {"2026-12-22": 41000.0}
    _hold(book, _pos("BOSCHLTD.NS", marks=one), _pos("TCS.NS", marks=one, entry=20500.0))    # a price twice what it was bought at the day before
    assert job.run("08:57", AT, Upstox({"BOSCHLTD.NS": 20.0, "TCS.NS": 2.0})) == {"BOSCHLTD": 20.0}


def test_it_asks_nothing_on_a_holiday_or_after_the_close(book):
    _hold(book, _pos("BOSCHLTD.NS"), _pos("TCS.NS"))
    up = Upstox({"BOSCHLTD.NS": 20.0})
    assert job.run("x", datetime(2026, 12, 25, 9, 0), up) == {} == job.run("x", AT.replace(hour=15, minute=30), up) and not up.asked


def _unread(book):
    return [e for e in book.decision_journal if e.get("action") == "CORPORATE_ACTION_PRICES_UNREAD"]


def test_the_stocks_not_reached_come_first_next_time_and_are_named_once(book, monkeypatch):
    monkeypatch.setattr(job, "AT_ONCE", 1)
    names = [f"S{i}.NS" for i in range(6)]
    _hold(book, *[_pos(t) for t in names])
    clock = [0.0]
    monkeypatch.setattr(job.time, "monotonic", lambda: clock[0])

    class Slow(Upstox):
        def ask_daily_candles(self, *a, **kw):
            clock[0] += 40.0
            return super().ask_daily_candles(*a, **kw)

    before, up = len(_unread(book)), Slow({"S5.NS": 20.0})
    assert job.run("08:57", AT, up) == {} and [a[0] for a in up.asked] == names[:3] and len(_unread(book)) == before
    up.asked.clear()
    assert job.run("09:06", AT.replace(hour=9, minute=6), up) == {"S5": 20.0} and [a[0] for a in up.asked] == names[3:]
    assert job._READ["left"] == [] and len(_unread(book)) == before
    bad = Upstox({t: "refused" for t in names[:2]})
    job._READ.clear()
    job.run("09:06", AT, bad)
    job.run("09:06", AT, bad)
    assert len(_unread(book)) == before + 1 and _unread(book)[-1]["tickers"] == names[:2] and _unread(book)[-1]["count"] == 2


def test_a_ratio_is_there_as_soon_as_its_stock_has_answered(book, monkeypatch):
    monkeypatch.setattr(job, "AT_ONCE", 1)
    _hold(book, _pos("BOSCHLTD.NS"), _pos("TCS.NS"))
    seen = []

    class Watch(Upstox):
        def ask_daily_candles(self, key, *a, **kw):
            import time
            if key == "TCS.NS":
                for _ in range(100):
                    if ca.from_history(TODAY):
                        break
                    time.sleep(0.01)
                seen.append(dict(ca.from_history(TODAY)))
            return super().ask_daily_candles(key, *a, **kw)

    job.run("x", AT, Watch({"BOSCHLTD.NS": 20.0}))
    assert seen == [{"BOSCHLTD": 20.0}]


def test_the_first_exit_check_after_a_restart_reads_first_and_later_ones_only_the_unread(book):
    _hold(book, _pos("BOSCHLTD.NS"), _pos("TCS.NS"))
    at = datetime(2026, 12, 23, 10, 0)
    up = Upstox({"BOSCHLTD.NS": 20.0, "TCS.NS": "refused"})
    job.first_of_day("session", at, up)
    assert ca.from_history(TODAY) == {"BOSCHLTD": 20.0} and len(up.asked) == 2
    job.first_of_day("session", at.replace(minute=9), up)
    assert len(up.asked) == 2                                          # not within ten minutes
    job.first_of_day("session", at.replace(minute=30), up)
    assert [a[0] for a in up.asked[2:]] == ["TCS.NS"]
    up.divide["TCS.NS"] = 1.0
    job.first_of_day("session", at.replace(minute=45), up)
    job.first_of_day("session", at.replace(hour=11), up)
    assert len(up.asked) == 4 and ca.from_history(TODAY) == {"BOSCHLTD": 20.0}                   # all read: nothing more is asked
    job.first_of_day("session", at.replace(day=24), up)
    assert len(up.asked) == 6                                          # a new day


def test_a_reading_from_before_upstox_divides_is_taken_again(book):
    _hold(book, _pos("BOSCHLTD.NS"))
    job.first_of_day("catchup", AT.replace(hour=6), Upstox({}))
    up = Upstox({"BOSCHLTD.NS": 20.0})
    job.first_of_day("catchup", AT.replace(hour=7), up)
    assert not up.asked
    job.first_of_day("09:20", AT.replace(hour=9, minute=20), up)
    assert ca.from_history(TODAY) == {"BOSCHLTD": 20.0}


def test_every_stock_not_answered_since_0850_is_named_once(book):
    """Third review: a restart at night used up the day's one line."""
    _hold(book, *[_pos(t) for t in ("A.NS", "B.NS", "C.NS")])
    before = len(_unread(book))
    say = lambda h, m, *bad: job.run("x", AT.replace(hour=h, minute=m), Upstox({t: "refused" for t in bad}))
    say(2, 22, "A.NS")
    assert len(_unread(book)) == before                                # at night Upstox has nothing to say yet
    say(9, 6, "B.NS", "C.NS")
    say(9, 20, "B.NS", "C.NS")
    say(10, 0, "A.NS", "B.NS")
    assert [e["tickers"] for e in _unread(book)[before:]] == [["B.NS", "C.NS"], ["A.NS"]]


def test_an_undivided_answer_before_the_open_is_asked_again_where_the_next_one_fails(book):
    _hold(book, _pos("BOSCHLTD.NS"))
    up = Upstox({})
    job.run("08:57", AT, up)                                           # not divided yet
    up.divide["BOSCHLTD.NS"] = "refused"
    job.run("09:06", AT.replace(hour=9, minute=6), up)
    assert job._READ["left"] == ["BOSCHLTD.NS"]
    up.divide["BOSCHLTD.NS"] = 20.0
    job.first_of_day("session", AT.replace(hour=9, minute=20), up)
    assert ca.from_history(TODAY) == {"BOSCHLTD": 20.0}


def test_a_stock_read_this_morning_and_not_reached_later_is_not_unread(book, monkeypatch):
    monkeypatch.setattr(job, "AT_ONCE", 1)
    _hold(book, _pos("BOSCHLTD.NS"), _pos("TCS.NS"))
    job.run("08:57", AT, Upstox({}))
    job.run("09:06", AT.replace(hour=9, minute=6), Upstox({}), budget_s=-1.0)
    assert job._READ["left"] == []
    job._READ["read"]["TCS.NS"] = AT.replace(hour=6)                   # last read at night: that says nothing about today
    job.run("09:06", AT.replace(hour=9, minute=7), Upstox({}), budget_s=-1.0)
    assert job._READ["left"] == ["TCS.NS"]


def test_an_exit_check_waits_for_a_reading_that_is_running(book):
    import threading
    _hold(book, _pos("BOSCHLTD.NS"), _pos("TCS.NS"))
    at, inside, go = AT.replace(hour=10), threading.Event(), threading.Event()

    class Slow(Upstox):
        def ask_daily_candles(self, *a, **kw):
            inside.set()
            assert go.wait(10)
            return super().ask_daily_candles(*a, **kw)

    first, seen = Slow({"BOSCHLTD.NS": 20.0}), []
    one = threading.Thread(target=job.first_of_day, args=("a", at, first))
    one.start()
    assert inside.wait(10)
    second = Upstox({})
    two = threading.Thread(target=lambda: (job.first_of_day("b", at, second), seen.append(ca.from_history(TODAY))))
    two.start()
    two.join(0.3)
    assert two.is_alive() and not seen                                 # it has not gone on to the stops
    go.set()
    one.join(10), two.join(10)
    assert seen == [{"BOSCHLTD": 20.0}] and not second.asked           # and asks nothing a second time


def test_the_record_of_announcements_is_read_once_for_all_stocks(book, monkeypatch):
    calls = []
    rows = [{"symbol": "BOSCHLTD", "exDate": "23-Dec-2026", "subject": SPLIT}, {"symbol": "TCS", "exDate": "23-Dec-2026", "subject": "Demerger"}]
    monkeypatch.setattr(ca, "store_rows", lambda syms: calls.append(list(syms)) or rows)
    _hold(book, _pos("BOSCHLTD.NS"), _pos("TCS.NS"), _pos("INFY.NS"))
    assert job.run("08:57", AT, Upstox({"BOSCHLTD.NS": 5.0, "TCS.NS": 2.0, "INFY.NS": 2.0})) == {"BOSCHLTD": 5.0, "INFY": 2.0}
    assert calls == [["BOSCHLTD", "INFY", "TCS"]]


def test_a_holding_with_only_its_last_price_is_asked_while_an_action_is_open(book):
    pos = _pos("BOSCHLTD.NS", marks={"2026-12-22": 41000.0}, entry=20500.0)
    _hold(book, pos)
    assert job.run("08:57", AT, Upstox({"BOSCHLTD.NS": 20.0})) == {}
    pos.ca_pending = {"BOSCHLTD|2026-12-22": {"state": "waiting", "ratio": 5.0, "ex_date": "2026-12-22", "beyond": True}}
    assert job.run("08:57", AT, Upstox({"BOSCHLTD.NS": 20.0})) == {"BOSCHLTD": 20.0}


def test_the_five_minute_pass_asks_first_too(monkeypatch):
    from trading import intraday_recovery as ir
    from web import scheduler
    order = []
    monkeypatch.setattr("trading.calendars.is_market_open", lambda *a: True)
    monkeypatch.setattr(ir, "first_bar_complete", lambda *a: True)
    monkeypatch.setattr(ir, "auto_entry_allowed", lambda *a: True)
    monkeypatch.setattr(scheduler, "_degraded_halt", lambda *a: False)
    from trading import modes
    real = modes.holding_mode_lock
    monkeypatch.setattr(modes, "holding_mode_lock", lambda **kw: order.append("lock") or real(**kw))
    monkeypatch.setattr(job, "first_of_day", lambda where: order.append(where))
    monkeypatch.setattr(type(state.engine()), "scan", lambda self, **kw: order.append("scan") or type("R", (), {"opened": [], "ranked": [], "picks": []})())
    scheduler._intraday_side_pass()
    assert order == ["intraday-5m", "lock", "scan"]                    # never a slow answer while the book is locked


def test_a_fault_never_reaches_the_scheduler(book, monkeypatch):
    _hold(book, _pos("BOSCHLTD.NS"))
    monkeypatch.setattr("trading.brokers.upstox_instruments.to_instrument_keys", lambda ts: 1 / 0)
    assert job.run("08:57", AT, Upstox({})) == {} and not job._LOCK.locked()
    monkeypatch.setattr("trading.data.history_broker", lambda: None)
    assert job.run("08:57", AT) == {}


def test_it_is_scheduled_twice_before_the_open():
    import inspect
    from web import scheduler
    src = inspect.getsource(scheduler.start_if_enabled)
    assert "((8, 57), (9, 6))" in src and "split_from_upstox" in src


@pytest.mark.parametrize("name", ["apply_corporate_actions_job", "ask_nse_before_exit_check"])
def test_every_exit_check_asks_first(book, monkeypatch, name):
    from web import scheduler
    _hold(book, _pos("BOSCHLTD.NS"))
    monkeypatch.setenv("SB_CA_FETCH_ON_APPLY", "1")
    monkeypatch.setattr(scheduler, "_CA_FETCH_DAY", scheduler._ist_today_iso())
    monkeypatch.setattr(scheduler, "_ca_window_ask", lambda *a, **k: None)
    said, order = [], []
    monkeypatch.setattr(job, "first_of_day", lambda where: (said.append(where), order.append("read")))
    monkeypatch.setattr(type(state.engine()), "apply_corporate_actions", lambda self, **kw: order.append("apply") or [])
    getattr(scheduler, name)("session")
    assert said == ["session"] and order[0] == "read"


# ----------------------------------------------------------- your own sale --
@pytest.fixture()
def sale(book, monkeypatch):
    """Tuesday 15 December, 09:17: bonus 1:2 on record for BLSE, really 3, at 106.67."""
    from trading import engine as em
    from trading import quote_evidence as qe
    from web.routes import positions as rp

    class Clock(datetime):
        @classmethod
        def utcnow(cls):
            return datetime(2026, 12, 15, 3, 47)

    def at(t, marks):
        p = _pos(t, marks=marks, entry=320.0)
        p.qty, p.stop_price, p.target_price, p.peak_price = 100, 304.0, 384.0, 330.0
        return p

    act = {"symbol": "BLSE", "ex_date": "2026-12-15", "kind": "bonus", "ratio": 1.5, "subject": "Bonus 1:2", "isin": "", "source": "test"}
    monkeypatch.setattr(em, "datetime", Clock)
    monkeypatch.setattr(rp, "datetime", Clock)
    monkeypatch.setattr(ca, "actions_for_many", lambda syms, *a: {"BLSE": [act]})
    monkeypatch.setattr(type(book), "save", lambda self, *a, **k: True)
    asked = []
    monkeypatch.setattr(state, "marks", lambda ts, max_age=0: (asked.append(list(ts)), (qe.QuoteBatch({t: 106.67 for t in ts}, evidence={t: qe.make(106.67, "upstox", Clock.utcnow()) for t in ts}), True))[1])
    old = {"2026-12-10": 316.0, "2026-12-11": 322.0, "2026-12-14": 320.0}
    _hold(book, at("BLSE.NS", old), at("OTHER.NS", {}))
    trades, cash = list(book.trades), book.cash
    yield book, asked, lambda t, px: rp._sell_one(t, px).headers["location"]
    book.trades[:], book.cash = trades, cash


@pytest.mark.parametrize("reading", [None, 3.0])
def test_your_sale_of_one_stock_does_not_restate_another_by_a_part(sale, reading):
    """Third review: it applied the 1.5 to BLSE at once, and the next check sold that as a loss."""
    book, asked, sell = sale
    ca.set_from_history("2026-12-15", {"BLSE": reading} if reading else {})
    assert "sold=OTHER.NS" in sell("OTHER.NS", "330") and asked == []
    pos = book.positions["BLSE.NS"]
    assert pos.qty == 100 and pos.ca_applied == [] and ca.price_conflict(pos, 106.67, "2026-12-15") == "pending"


def test_your_sale_of_the_stock_itself_asks_its_live_price_first(sale):
    book, asked, sell = sale
    assert "error=split_beyond" in sell("BLSE.NS", "106.7") and asked == [["BLSE.NS"]]          # a part only: not sold, and said so
    pos = book.positions["BLSE.NS"]
    assert pos.qty == 100 and pos.ca_pending["BLSE|2026-12-15"]["beyond"]
    ca.set_from_history("2026-12-15", {"BLSE": 3.0})
    assert "error=split_applied" in sell("BLSE.NS", "106.7") and book.positions["BLSE.NS"].qty == 300      # the page shows 300 now
    assert "sold=BLSE.NS" in sell("BLSE.NS", "106.7") and book.trades[-1].qty == 300


# ------------------------------------------------------------ the screens --
def test_the_positions_page_and_a_refused_sale_say_what_is_known(book):
    from web.routes import positions as rp
    pos = _pos("BOSCHLTD.NS")
    rec = {"state": "waiting", "beyond": True, "ratio": 5.0, "ex_date": TODAY, "subject": "Split", "last": {"quote": 2045.0, "ref_price": 41000.0, "ref_day": "2026-12-22"}}
    pos.ca_pending = {"BOSCHLTD|2026-12-23": rec, "BOSCHLTD|2026-12-21": {"state": "duplicate_closed", "ratio": 20.0, "ex_date": "2026-12-21", "covered": True}}
    assert [r["state"] for r in rp._ca_check_rows(pos)] == ["beyond"] and rp._split_waiting(pos) == "split_beyond"
    rec["beyond"] = False
    assert [r["state"] for r in rp._ca_check_rows(pos)] == ["waiting"] and rp._split_waiting(pos) == "split_waiting"
    html = (__import__("pathlib").Path(rp.__file__).parents[1] / "templates" / "positions.html").read_text()
    assert "c.state == 'beyond'" in html and "error == 'split_beyond'" in html and 'data-split-beyond="1"' in html
