"""Row S5 (owner 2 Dec: "Sell at the next pass"; 8 Dec: "day's close only"):
a holding whose last completed session closed at or under its stop, with no
sale, is sold at the next in-session check - even if the price recovered since.

Every test runs on a FIXED date (Tue 8 Dec 2026, 10:00 IST; the judged session
is Mon 7 Dec) with the engine clock frozen, so the suite gives the same answer
on any day of the week (review of 8 Dec: the first cut built its bars from the
real date and failed on Sundays and Mondays)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from trading import decision_evidence as de, quote_evidence as qe, stop_watch as sw
from trading.config import Config
from trading.engine import TradingEngine
from trading.paper import PaperPosition, Portfolio
from trading.tests.test_completed_intraday_2026_11_12 import freeze_engine

IST = sw.IST
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=IST)             # Tue, in session
NOW_UTC = NOW.astimezone(timezone.utc).replace(tzinfo=None)
MON, FRI = date(2026, 12, 7), date(2026, 12, 4)
TRADING = lambda d: d.weekday() < 5                         # no holiday in this week


def _close_utc(d):
    return datetime.combine(d, sw.CLOSE_TIME, IST).astimezone(timezone.utc)


def _frame(last_close, last_day=MON, n=300):
    idx = pd.bdate_range(end=pd.Timestamp(last_day), periods=n)
    close = np.linspace(120.0, last_close, n)
    return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99,
                         "Close": close, "Volume": np.full(n, 5e6)}, index=idx)


def _pos(**kw):
    base = dict(ticker="A.NS", qty=100, entry_price=100.0,
                entry_date=NOW_UTC - timedelta(days=10), sector="T", peak_price=100.0,
                entry_score=70.0, reasoning="f", mode="swing", stop_price=95.0, target_price=130.0)
    base.update(kw)
    return PaperPosition(**base)


def _amend(pos, reason, before_stop, after_stop, at, before_entry=None):
    ev = pos.trade_evidence if isinstance(pos.trade_evidence, dict) and pos.trade_evidence else {
        "schema": 1, "trade_id": "t", "entry": {}, "amendments": [], "amendments_omitted": 0}
    ev["amendments"].append({"at": at.astimezone(timezone.utc).isoformat(), "reason": reason,
                             "before": {"stop": before_stop, "entry": before_entry or pos.entry_price},
                             "after": {"stop": after_stop, "entry": pos.entry_price}})
    pos.trade_evidence = ev
    pos.stop_price = after_stop


def _late(pos, frame, now=NOW, cfg=None):
    return sw.overdue(pos, frame, now, cfg or Config(mode="swing"), TRADING)


# ------------------------------------------------------------- the session

def test_the_session_judged_is_the_last_trading_day_before_today():
    assert sw.judged_session(NOW, TRADING) == MON
    assert sw.judged_session(datetime(2026, 12, 7, 9, 0, tzinfo=IST), TRADING) == FRI   # Monday -> Friday
    assert sw.judged_session(datetime(2026, 12, 8, 16, 0, tzinfo=IST), TRADING) == MON  # today's bar never counts
    holiday = lambda d: TRADING(d) and d != MON
    assert sw.judged_session(NOW, holiday) == FRI


def test_the_next_check_judges_today_once_the_market_has_closed():
    assert sw.next_check_session(NOW, TRADING) == MON
    assert sw.next_check_session(datetime(2026, 12, 8, 15, 35, tzinfo=IST), TRADING) == date(2026, 12, 8)
    assert sw.next_check_session(datetime(2026, 12, 12, 11, 0, tzinfo=IST), TRADING) == date(2026, 12, 11)  # Sat


# ------------------------------------------------------------------ the rule

def test_a_close_under_the_stop_is_overdue_and_one_above_is_not():
    late = _late(_pos(), _frame(94.0))
    assert late and late["date"] == "2026-12-07" and late["close"] == 94.0 and late["stop"] == 95.0
    assert _late(_pos(), _frame(95.0))                       # at the stop counts
    assert _late(_pos(), _frame(95.5)) is None


def test_only_that_session_s_own_bar_counts():
    f = _frame(99.0)
    f.loc[pd.Timestamp(NOW.date())] = f.iloc[-1] * 0 + 90.0   # today's bar under the stop
    assert _late(_pos(), f) is None
    # a store a day behind: Friday's close under the stop is NOT judged on Tuesday
    assert _late(_pos(), _frame(94.0, last_day=FRI)) is None
    assert sw.needs_bar(_pos(), _frame(94.0, last_day=FRI), NOW, Config(mode="swing"), TRADING) == MON
    assert sw.needs_bar(_pos(), _frame(94.0), NOW, Config(mode="swing"), TRADING) is None


def test_a_stop_raised_after_the_close_still_sells_a_close_under_the_old_stop():
    # review of 8 Dec: the danger layer raised the stop at 09:15 and erased the sale
    pos = _pos()
    _amend(pos, "DANGER_TIGHTEN", 95.0, 95.95, NOW - timedelta(minutes=45))
    late = _late(pos, _frame(94.0))
    assert late and late["stop"] == 95.0 and late["stop_then"] == 95.0 and late["stop_now"] == 95.95
    # 95.5: under the new stop but above the one in force at that close - not a close under the stop
    assert _late(pos, _frame(95.5)) is None


def test_a_stop_the_owner_lowered_since_the_close_does_not_sell():
    pos = _pos()
    _amend(pos, "OWNER_LEVELS", 95.0, 90.0, NOW - timedelta(minutes=30))
    assert _late(pos, _frame(94.0)) is None
    assert _late(pos, _frame(89.0))                          # under both still sells


def test_across_a_split_it_can_miss_a_sale_but_never_invents_one():
    # 1:2 split restated the stop 950 -> 475 at 09:15 today; the stored Monday
    # close may be split-adjusted (470 / 480) or not (940 / 960).
    def pos():
        p = _pos(entry_price=1000.0, stop_price=950.0, ca_applied=[f"A.NS|{NOW.date().isoformat()}"])
        _amend(p, "CORPORATE_ACTION", 950.0, 475.0, NOW - timedelta(minutes=45), before_entry=1000.0)
        return p
    assert _late(pos(), _frame(470.0))                       # adjusted, really 940 < 950: sells
    assert _late(pos(), _frame(480.0)) is None               # adjusted, really 960: no
    assert _late(pos(), _frame(960.0)) is None               # unadjusted 960: no
    assert _late(pos(), _frame(940.0)) is None               # unadjusted 940: missed, never wrong
    # a 2:1 consolidation (stop 950 -> 1900): an unadjusted 960 must not sell
    p = _pos(entry_price=1000.0, stop_price=950.0, ca_applied=[f"A.NS|{NOW.date().isoformat()}"])
    _amend(p, "CORPORATE_ACTION", 950.0, 1900.0, NOW - timedelta(minutes=45), before_entry=1000.0)
    assert _late(p, _frame(960.0)) is None
    assert _late(p, _frame(940.0))


def test_a_split_after_the_close_with_no_record_of_the_old_stop_is_not_judged():
    pos = _pos(stop_price=47.5, ca_applied=[f"A.NS|{NOW.date().isoformat()}"])
    assert _late(pos, _frame(40.0)) is None


def test_a_trimmed_amendment_tail_that_may_hide_the_old_stop_is_not_judged():
    pos = _pos()
    _amend(pos, "DANGER_TIGHTEN", 95.0, 95.95, NOW - timedelta(minutes=45))
    pos.trade_evidence["amendments_omitted"] = 3
    assert _late(pos, _frame(94.0)) is None
    # the kept tail reaches back before the close: the walk is complete
    pos.trade_evidence["amendments"].insert(0, {"at": (_close_utc(MON) - timedelta(days=2)).isoformat(),
                                                "reason": "RETAG_EXITS", "before": {"stop": 96.0},
                                                "after": {"stop": 95.0}})
    assert _late(pos, _frame(94.0))


def _real_tighten(pos, new_stop, at, portfolio):
    """A danger tightening recorded the production way: de.amendment with a
    ~5.5 KB decision in its details, so the byte-capped tail trims."""
    before = de.protection(pos)
    pos.stop_price = new_stop
    big = {"decision": {"gates": {f"g{i}": {"state": "passed", "value": "x" * 180} for i in range(26)}}}
    de.amendment(pos, before, "DANGER_TIGHTEN", at, portfolio=portfolio, details=big)


def test_two_real_danger_tightenings_still_read_the_stop_at_the_close():
    # review of 8 Dec (second round): each row is ~5.5 KB against the 8 KB
    # tail, so the second tightening trims the first from the tail.
    p = Portfolio.fresh(Config(mode="swing"))
    pos = _pos()
    _real_tighten(pos, 95.5, _close_utc(date(2026, 12, 3)) + timedelta(hours=1), p)     # Thursday
    _real_tighten(pos, 96.0, NOW - timedelta(minutes=45), p)                             # this morning
    ev = pos.trade_evidence
    assert ev["amendments_omitted"] >= 1 and len(ev["stop_moves"]) == 2
    late = _late(pos, _frame(94.0))
    assert late and late["stop_then"] == 95.5 and late["stop_now"] == 96.0 and late["stop"] == 95.5
    assert _late(pos, _frame(95.7)) is None      # under today's stop, above Monday's


def test_the_log_and_the_older_tail_join_up():
    # A position whose small log began after the close: the change made before
    # the log began (but after the close) is read from the amendment tail.
    p = Portfolio.fresh(Config(mode="swing"))
    pos = _pos()
    _amend(pos, "OWNER_LEVELS", 95.0, 97.0, NOW - timedelta(hours=2))      # tail only (old record)
    pos.trade_evidence.pop("stop_moves", None)
    _real_tighten(pos, 98.0, NOW - timedelta(minutes=30), p)              # log begins here
    late = _late(pos, _frame(94.0))
    assert late and late["stop_then"] == 95.0 and late["stop_now"] == 98.0
    assert _late(pos, _frame(96.0)) is None      # above the 95 in force at Monday's close


def test_a_trimmed_small_log_that_may_hide_the_old_stop_is_not_judged():
    pos = _pos()
    pos.trade_evidence = {"schema": 1, "trade_id": "t", "entry": {}, "amendments": [],
                          "amendments_omitted": 0, "stop_moves_omitted": 5,
                          "stop_moves_since": (NOW - timedelta(days=30)).astimezone(timezone.utc).isoformat(),
                          "stop_moves": [{"at": (NOW - timedelta(minutes=30)).astimezone(timezone.utc).isoformat(),
                                          "reason": "DANGER_TIGHTEN", "before": {"stop": 95.0, "entry": 100.0},
                                          "after": {"stop": 96.0, "entry": 100.0}}]}
    pos.stop_price = 96.0
    assert _late(pos, _frame(94.0)) is None


def test_a_holding_entered_after_that_close_is_not_judged():
    assert _late(_pos(entry_date=NOW_UTC - timedelta(minutes=10)), _frame(90.0)) is None
    # an owner import with a back-dated entry date, booked this morning
    pos = _pos(entry_date=datetime(2026, 11, 23))
    pos.trade_evidence = {"schema": 1, "trade_id": "t", "amendments": [], "amendments_omitted": 0,
                          "entry": {"at": (NOW - timedelta(minutes=20)).astimezone(timezone.utc).isoformat()}}
    assert _late(pos, _frame(90.0)) is None
    pos.trade_evidence["entry"]["at"] = (_close_utc(MON) - timedelta(days=3)).isoformat()
    assert _late(pos, _frame(90.0))


def test_intraday_and_buy_and_hold_are_left_out():
    assert _late(_pos(mode="intraday"), _frame(90.0)) is None
    cfg = Config(mode="swing")
    cfg.disable_exits = True
    assert _late(_pos(), _frame(90.0), cfg=cfg) is None


def test_no_stored_stop_uses_the_segment_percentage_like_check_exit():
    cfg = Config(mode="swing")
    cfg.stop_loss_pct = -0.05
    assert _late(_pos(stop_price=0.0), _frame(94.9), cfg=cfg)
    assert _late(_pos(stop_price=0.0), _frame(95.1), cfg=cfg) is None


def test_missing_or_broken_history_never_flags():
    assert _late(_pos(), None) is None
    f = _frame(90.0)
    f.iloc[-1, f.columns.get_loc("Close")] = float("nan")
    assert _late(_pos(), f) is None


def test_a_recorded_flag_is_still_due_only_while_it_says_what_the_next_check_does():
    cfg = Config(mode="swing")
    line = {"close_date": "2026-12-07", "close": 94.0, "stop": 95.0}
    assert sw.still_due(_pos(), line, NOW, cfg, TRADING)
    # after 15:30 the next check judges today's close, not Monday's
    assert not sw.still_due(_pos(), line, datetime(2026, 12, 8, 15, 40, tzinfo=IST), cfg, TRADING)
    # a stop lowered (or restated by a split) under the close ends it
    assert not sw.still_due(_pos(stop_price=90.0), line, NOW, cfg, TRADING)
    assert not sw.still_due(_pos(entry_date=NOW_UTC - timedelta(minutes=5)), line, NOW, cfg, TRADING)
    assert not sw.still_due(_pos(), {"close_date": "x"}, NOW, cfg, TRADING)


def test_previous_session_skips_weekends_and_holidays():
    assert sw.previous_session(MON, TRADING) == FRI
    assert sw.previous_session(date(2026, 12, 9), lambda d: d != date(2026, 12, 8)) == MON


# --------------------------------------------------------------- the engine

@pytest.fixture()
def eng(tmp_path, monkeypatch):
    freeze_engine(monkeypatch, NOW)
    monkeypatch.setattr("trading.stop_watch._default_trading_day", TRADING)
    cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum")
    cfg.apply_mode_preset()
    e = TradingEngine(cfg, Portfolio.fresh(cfg))
    frames, net, asked = {}, {}, []
    monkeypatch.setattr("trading.engine.fetch_daily",
                        lambda tickers, period="6mo": {t: frames[t].copy() for t in
                                                       ([tickers] if isinstance(tickers, str) else tickers)
                                                       if t in frames})

    def network(tickers, period="1mo"):
        asked.extend(tickers)
        return {t: net[t].copy() for t in tickers if t in net}
    monkeypatch.setattr("trading.engine.fetch_daily_network", network)
    live = {}
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: qe.QuoteBatch(
                            {t: live[t] for t in tickers if t in live},
                            evidence={t: qe.make(live[t], "upstox", received=NOW) for t in tickers if t in live}))
    monkeypatch.setattr(e, "square_off_intraday", lambda *a, **k: [])
    # the score rule is not under test: a healthy score, so only the stop rules decide
    monkeypatch.setattr("trading.engine.score_for_mode", lambda *a, **k: (80.0, {}))
    e._frames, e._live, e._net, e._asked = frames, live, net, asked
    frames[cfg.benchmark] = _frame(100.0)
    return e


def _hold(e, ticker="A.NS", **kw):
    pos = _pos(ticker=ticker, mode="swing", **kw)
    e.portfolio.positions[ticker] = pos
    e.portfolio.cash -= pos.qty * pos.entry_price
    return pos


def _lines(e, ticker="A.NS"):
    return [r for r in e.portfolio.decision_journal
            if r.get("action") == "STOP_OVERDUE" and r.get("ticker") == ticker]


def test_the_exit_pass_sells_a_holding_whose_day_closed_under_its_stop(eng):
    _hold(eng)                                  # stop 95
    eng._frames["A.NS"] = _frame(94.0)          # Monday closed under it
    eng._live["A.NS"] = 97.0                    # recovered today: the stop itself does not fire
    eng.refresh()
    t = eng.portfolio.trades[-1]
    assert t.ticker == "A.NS" and t.reason == "STOP_OVERDUE"
    g = t.trade_evidence["exit"]["gates"]["stop_close"]
    assert g["state"] == "passed" and g["value"] == 94.0 and g["threshold"] == 95.0
    lines = _lines(eng)
    assert len(lines) == 1 and lines[0]["close_date"] == "2026-12-07"
    assert "at this check if a fresh price is available" in lines[0]["why"]
    assert eng._asked == []                     # the stored bar was there: nothing fetched


def test_no_close_under_the_stop_means_no_sale(eng):
    _hold(eng)
    eng._frames["A.NS"] = _frame(96.0)
    eng._live["A.NS"] = 97.0
    eng.refresh()
    assert "A.NS" in eng.portfolio.positions and not eng.portfolio.trades and not _lines(eng)


def test_market_closed_records_it_once_and_sells_nothing(eng, monkeypatch):
    _hold(eng)
    eng._frames["A.NS"] = _frame(94.0)
    eng._live["A.NS"] = 97.0
    monkeypatch.setattr(eng, "_trading_allowed", lambda now=None: False)
    eng.refresh()
    eng.portfolio.decision_journal.extend({"ts": "x", "action": "EXIT_DECISION"} for _ in range(900))
    eng.refresh()                                # a long journal never writes it twice
    assert "A.NS" in eng.portfolio.positions and not eng.portfolio.trades
    lines = _lines(eng)
    assert len(lines) == 1 and "first in-session check" in lines[0]["why"]
    assert any(r.get("action") == "EXIT_DUE_MARKET_CLOSED" and r.get("ticker") == "A.NS"
               for r in eng.portfolio.decision_journal)
    assert eng._asked == []                      # never fetched outside the session


def test_a_holding_with_no_price_is_still_flagged(eng):
    _hold(eng)
    _hold(eng, "B.NS")
    eng._frames["A.NS"] = _frame(94.0)
    eng._frames["B.NS"] = _frame(99.0)
    eng._live["B.NS"] = 99.0                     # no live quote for A.NS only
    eng.refresh()
    assert "A.NS" in eng.portfolio.positions and not eng.portfolio.trades
    assert len(_lines(eng)) == 1


def test_a_full_quote_outage_still_flags(eng):
    _hold(eng)
    eng._frames["A.NS"] = _frame(94.0)
    eng.refresh()                                # no live quote for any name
    assert "A.NS" in eng.portfolio.positions and not eng.portfolio.trades
    assert len(_lines(eng)) == 1


def test_a_store_a_day_behind_fetches_the_missing_session_once(eng):
    _hold(eng)
    eng._frames["A.NS"] = _frame(94.0, last_day=FRI)        # Friday under the stop, Monday missing
    eng._live["A.NS"] = 97.0
    eng._net["A.NS"] = _frame(98.0)                         # Monday really closed above it
    eng.refresh()
    assert eng._asked == ["A.NS"]
    assert "A.NS" in eng.portfolio.positions and not _lines(eng)   # never sold on Friday's close


def test_a_fetched_close_under_the_stop_sells(eng):
    _hold(eng)
    eng._frames["A.NS"] = _frame(99.0, last_day=FRI)
    eng._live["A.NS"] = 97.0
    eng._net["A.NS"] = _frame(94.0)
    eng.refresh()
    assert eng.portfolio.trades[-1].reason == "STOP_OVERDUE"


def test_outside_the_session_nothing_is_fetched(eng, monkeypatch):
    _hold(eng)
    eng._frames["A.NS"] = _frame(94.0, last_day=FRI)
    eng._net["A.NS"] = _frame(94.0)
    monkeypatch.setattr(eng, "_trading_allowed", lambda now=None: False)
    eng.refresh()
    assert eng._asked == [] and not _lines(eng)


def test_a_failed_fetch_judges_nothing(eng):
    _hold(eng)
    eng._frames["A.NS"] = _frame(94.0, last_day=FRI)
    eng._live["A.NS"] = 97.0
    eng.refresh()                                            # Upstox served nothing
    assert eng._asked == ["A.NS"] and "A.NS" in eng.portfolio.positions and not _lines(eng)


def test_the_fetch_is_bounded_per_pass(eng):
    for i in range(TradingEngine.STOP_WATCH_FETCH_MAX + 5):
        t = f"N{i}.NS"
        _hold(eng, t)
        eng._frames[t] = _frame(99.0, last_day=FRI)
    eng.refresh()
    assert len(eng._asked) == TradingEngine.STOP_WATCH_FETCH_MAX


def test_a_gap_wider_than_one_pass_is_worked_through(eng):
    # review of 8 Dec (second round): the same first names were fetched every
    # pass and the rest never judged.
    n = TradingEngine.STOP_WATCH_FETCH_MAX + 5
    for i in range(n):
        t = f"N{i:02d}.NS"
        _hold(eng, t)
        eng._frames[t] = _frame(99.0, last_day=FRI)
        eng._live[t] = 97.0
        eng._net[t] = _frame(94.0 if i == n - 2 else 98.0)
    eng.refresh()
    first = list(eng._asked)
    assert len(first) == TradingEngine.STOP_WATCH_FETCH_MAX
    assert not eng.portfolio.trades
    eng.refresh()                                            # the next names, not the same ones
    second = eng._asked[len(first):]
    assert set(second).isdisjoint(first) and len(second) == 5
    assert eng.portfolio.trades[-1].ticker == f"N{n - 2:02d}.NS"
    assert eng.portfolio.trades[-1].reason == "STOP_OVERDUE"
    eng.refresh()                                            # fetched bars are kept: nothing asked again
    assert len(eng._asked) == len(first) + len(second)


def test_names_never_tried_come_before_names_that_failed(eng):
    # The first ten fetches fail; the next pass asks the five untried names
    # before trying those ten again.
    n = TradingEngine.STOP_WATCH_FETCH_MAX + 5
    for i in range(n):
        t = f"N{i:02d}.NS"
        _hold(eng, t)
        eng._frames[t] = _frame(99.0, last_day=FRI)
        eng._live[t] = 97.0
        if i >= TradingEngine.STOP_WATCH_FETCH_MAX:
            eng._net[t] = _frame(94.0 if i == n - 1 else 98.0)
    eng.refresh()
    eng.refresh()
    second = eng._asked[TradingEngine.STOP_WATCH_FETCH_MAX:]
    assert second[:5] == [f"N{i:02d}.NS" for i in range(TradingEngine.STOP_WATCH_FETCH_MAX, n)]
    assert eng.portfolio.trades[-1].ticker == f"N{n - 1:02d}.NS"


def test_a_name_whose_fetch_keeps_failing_is_asked_a_bounded_number_of_times(eng):
    _hold(eng)
    eng._frames["A.NS"] = _frame(99.0, last_day=FRI)
    eng._live["A.NS"] = 97.0
    for _ in range(TradingEngine.STOP_WATCH_FETCH_TRIES + 2):
        eng.refresh()
    assert eng._asked.count("A.NS") == TradingEngine.STOP_WATCH_FETCH_TRIES


def test_a_holding_the_rule_cannot_judge_is_never_fetched(eng):
    _hold(eng, entry_date=NOW_UTC - timedelta(minutes=5))   # bought after Monday's close
    eng._frames["A.NS"] = _frame(99.0, last_day=FRI)
    eng._live["A.NS"] = 99.0
    eng.refresh()
    assert eng._asked == []


def test_the_flag_is_kept_on_the_holding_for_the_screen(eng):
    pos = _hold(eng)
    eng._frames["A.NS"] = _frame(94.0)
    eng.refresh()                                            # no price: flagged, not sold
    mark = pos.trade_evidence["stop_overdue"]
    assert mark["close_date"] == "2026-12-07" and mark["close"] == 94.0 and mark["stop"] == 95.0


def test_a_danger_tightening_before_the_check_does_not_erase_the_sale(eng):
    pos = _hold(eng)
    _amend(pos, "DANGER_TIGHTEN", 95.0, 95.95, NOW - timedelta(minutes=45))
    eng._frames["A.NS"] = _frame(94.0)
    eng._live["A.NS"] = 97.0
    eng.refresh()
    assert eng.portfolio.trades[-1].reason == "STOP_OVERDUE"


def test_the_trade_check_page_reads_it_as_met():
    from web import exit_rule_check as erc
    assert erc.gate_for("STOP_OVERDUE") == "stop_close"
    assert erc._values_agree("stop_close", {"value": 94.0, "threshold": 95.0}) is True
    assert erc._values_agree("stop_close", {"value": 96.0, "threshold": 95.0}) is False


def test_it_counts_in_the_measured_record():
    from trading import measured_kelly
    assert "STOP_OVERDUE" in measured_kelly.STRATEGY_REASONS
