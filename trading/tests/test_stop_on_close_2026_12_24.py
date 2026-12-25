"""Row U18 (Shipment set 2, part 8; owner 24 Dec 2026: "build part 8 switched
off and ship it with set 2"): the stop judged on the day's close, behind a
switch that starts OFF.

With the switch off nothing changes. With it on, for a Momentum holding: a dip
under the stop in the day does not sell; the hard stop (one more buy-time stop
distance lower) sells at once; from 15:15 IST the check judges the stop on its
own price; a day that closed under the stop is sold at the next check by row
S5's rule, unchanged; target, trail, score floor and holding limit act in the
day as before.

Every engine test runs on a FIXED clock (Tue 8 Dec 2026; the judged session of
row S5 is Mon 7 Dec), so the answer does not depend on the hour CI runs."""
from __future__ import annotations

import ast
import inspect
import textwrap
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from trading import quote_evidence as qe, stop_on_close as soc, stop_watch as sw
from trading.config import Config
from trading.engine import TradingEngine
from trading.exits import check_exit
from trading.paper import PaperPosition, Portfolio
from trading.tests.test_completed_intraday_2026_11_12 import freeze_engine

IST = sw.IST
DAY = date(2026, 12, 8)                                   # Tuesday
MON = date(2026, 12, 7)
TRADING = lambda d: d.weekday() < 5


def at(hh, mm, ss=0):
    return datetime(DAY.year, DAY.month, DAY.day, hh, mm, ss, tzinfo=IST)


TEN, CLOSE_CHECK = at(10, 0), at(15, 20)


def _utc(now):
    return now.astimezone(timezone.utc).replace(tzinfo=None)


def _frame(last_close, last_day=MON, n=300):
    idx = pd.bdate_range(end=pd.Timestamp(last_day), periods=n)
    close = np.linspace(120.0, last_close, n)
    return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99,
                         "Close": close, "Volume": np.full(n, 5e6)}, index=idx)


def _pos(now=TEN, **kw):
    base = dict(ticker="A.NS", qty=100, entry_price=100.0,
                entry_date=_utc(now) - timedelta(days=10), sector="T", peak_price=100.0,
                entry_score=70.0, reasoning="f", mode="nifty200_momentum",
                stop_price=95.0, target_price=130.0,
                entry_stop_width=0.05, entry_stop_width_source="entry")
    base.update(kw)
    return PaperPosition(**base)


def _cfg(on=True, **kw):
    cfg = Config(mode="nifty200_momentum", **kw)
    cfg.apply_mode_preset()
    cfg.stop_on_close_enabled = on
    return cfg


# ================================================================ the rule

def test_the_switch_ships_off_and_covers_momentum_only():
    assert Config().stop_on_close_enabled is False
    assert Config().stop_on_close_modes == ("nifty200_momentum",)
    assert soc.CLOSE_CHECK_FROM.strftime("%H:%M") == "15:15"
    assert soc.HARD_STOP_MULTIPLE == 2.0                    # the tested rule (X08)


def test_off_it_applies_to_nothing():
    cfg = _cfg(on=False)
    for pos in (_pos(), _pos(mode=""), _pos(mode="swing"), _pos(tags=["ocean"])):
        assert soc.applies(pos, cfg) is False
        seen, info = soc.view(pos, cfg, close_check=False, entry_width=0.05)
        assert seen is pos and info is None


def test_on_it_covers_momentum_and_a_blank_mode_but_not_ocean_or_other_segments():
    cfg = _cfg()
    assert soc.applies(_pos(), cfg) is True
    assert soc.applies(_pos(mode=""), cfg) is True          # a blank mode is Momentum in the book
    assert soc.applies(_pos(tags=["owner_pick"]), cfg) is True
    assert soc.applies(_pos(tags=["ocean"]), cfg) is False  # an Ocean dip buy is its own segment
    assert soc.applies(_pos(mode="", tags=["ocean"]), cfg) is False
    for other in ("swing", "short", "positional", "intraday"):
        assert soc.applies(_pos(mode=other), cfg) is False
    hold = _cfg()
    hold.disable_exits = True                               # buy-and-hold: no stop at all
    assert soc.applies(_pos(), hold) is False


def test_a_stored_text_for_the_segments_is_one_name_never_letters():
    cfg = _cfg()
    cfg.stop_on_close_modes = "nifty200_momentum"
    assert soc.modes(cfg) == ("nifty200_momentum",) and soc.applies(_pos(), cfg) is True
    cfg.stop_on_close_modes = "swing"
    assert soc.applies(_pos(), cfg) is False and soc.applies(_pos(mode="swing"), cfg) is True
    cfg.stop_on_close_modes = ["nifty200_momentum", "swing"]
    assert soc.applies(_pos(mode="swing"), cfg) is True
    cfg.stop_on_close_modes = None
    assert soc.modes(cfg) == () and soc.applies(_pos(), cfg) is False


def test_the_hard_stop_is_twice_the_buy_time_distance_for_an_unmoved_stop():
    cfg = _cfg()
    assert soc.hard_stop(_pos(), cfg, 0.05) == 90.0         # buy 100, stop 95 -> 90
    assert soc.hard_stop(_pos(stop_price=88.0), cfg, 0.12) == 76.0        # a 12% ATR stop -> 24%
    assert soc.hard_stop(_pos(entry_price=2000.0, stop_price=1700.0), cfg, 0.15) == 1400.0   # the 15% cap -> 30%


def test_a_moved_stop_keeps_the_same_extra_distance_below_itself():
    cfg = _cfg()
    assert soc.hard_stop(_pos(stop_price=104.0), cfg, 0.05) == 99.0      # raised by the danger layer
    assert soc.hard_stop(_pos(stop_price=93.0), cfg, 0.05) == 88.0       # lowered by a cash dividend


def test_the_distance_falls_back_to_the_segment_stop_and_no_number_means_no_hard_stop():
    cfg = _cfg()
    assert soc.width(_pos(), cfg, 0.0) == pytest.approx(0.05)            # unknown -> Momentum's 5%
    assert soc.width(_pos(), cfg, None) == pytest.approx(0.05)
    assert soc.width(_pos(), cfg, "x") == pytest.approx(0.05)
    assert soc.width(_pos(), cfg, 1.5) == pytest.approx(0.05)            # not a fraction of the price
    assert soc.hard_stop(_pos(), cfg, 0.0) == 90.0
    assert soc.hard_stop(_pos(stop_price=0.0), cfg, 0.05) == 90.0        # no stored stop: check_exit's own fallback
    none = _cfg()
    none.stop_loss_pct = 0.0
    assert soc.width(_pos(), none, 0.0) is None
    assert soc.hard_stop(_pos(), none, 0.0) is None
    assert soc.hard_stop(_pos(stop_price=4.0), cfg, 0.05) is None        # would not be a price
    assert soc.hard_stop(_pos(entry_price=0.0), cfg, 0.05) is None


def test_the_in_day_view_is_a_copy_and_the_real_holding_is_never_changed():
    cfg, pos = _cfg(), _pos()
    seen, info = soc.view(pos, cfg, close_check=False, entry_width=0.05)
    assert seen is not pos and seen.stop_price == 90.0 and pos.stop_price == 95.0
    assert info == {"rule": "in_day", "stop": 95.0, "hard_stop": 90.0, "width_pct": 5.0,
                    "close_check_from": "15:15", "in_close_check": False}
    assert seen.ticker == pos.ticker and seen.entry_price == pos.entry_price and seen.tags is pos.tags


def test_in_the_close_check_the_holding_itself_is_judged():
    cfg, pos = _cfg(), _pos()
    seen, info = soc.view(pos, cfg, close_check=True, entry_width=0.05)
    assert seen is pos and info["rule"] == "close_check" and info["stop"] == 95.0


def test_without_a_hard_stop_the_stop_acts_in_the_day_as_before_and_says_so():
    cfg, pos = _cfg(), _pos()
    cfg.stop_loss_pct = 0.0
    seen, info = soc.view(pos, cfg, close_check=False, entry_width=0.0)
    assert seen is pos and info["rule"] == "plain_stop" and info["hard_stop"] is None
    assert "as before" in soc.words(info)


def test_the_close_check_is_from_1515_to_the_end_of_the_session():
    assert soc.is_close_check(at(15, 14, 59)) is False
    assert soc.is_close_check(at(15, 15, 0)) is True
    assert soc.is_close_check(at(15, 20)) is True
    assert soc.is_close_check(at(15, 29, 59)) is True
    assert soc.is_close_check(at(15, 30, 0)) is False
    assert soc.is_close_check(at(9, 15)) is False
    assert soc.is_close_check(None) is False


def test_the_highest_price_is_written_back_and_never_lowered():
    pos = _pos(peak_price=110.0)
    seen = soc.view(pos, _cfg(), close_check=False, entry_width=0.05)[0]
    seen.peak_price = 118.0
    soc.sync(pos, seen)
    assert pos.peak_price == 118.0
    seen.peak_price = 101.0
    soc.sync(pos, seen)
    assert pos.peak_price == 118.0
    soc.sync(pos, pos)                                       # the holding itself: nothing to do
    assert pos.peak_price == 118.0 and pos.stop_price == 95.0


def test_waiting_is_under_the_stop_and_above_the_hard_stop_in_the_day_only():
    cfg, pos = _cfg(), _pos()
    in_day = soc.view(pos, cfg, close_check=False, entry_width=0.05)[1]
    assert soc.waits(in_day, 95.0) and soc.waits(in_day, 93.0) and soc.waits(in_day, 90.01)
    assert not soc.waits(in_day, 95.01) and not soc.waits(in_day, 90.0) and not soc.waits(in_day, 80.0)
    close = soc.view(pos, cfg, close_check=True, entry_width=0.05)[1]
    assert not soc.waits(close, 93.0) and not soc.waits(None, 93.0) and not soc.waits(in_day, "x")


def test_check_exit_on_the_view_skips_the_stop_but_judges_every_other_rule():
    """The reason for the copy: check_exit returns at the stop before it looks
    at anything else. On the view a price under the stop goes on to the trail,
    the score floor and the holding limit; under the hard stop it is a stop."""
    cfg, now = _cfg(), _utc(TEN)

    def judge(pos, price, score=80.0, on=cfg):
        seen = soc.view(pos, on, close_check=False, entry_width=0.05)[0]
        return check_exit(seen, price, score, on, now)

    assert judge(_pos(), 93.0) == (False, "")                             # under the stop: not sold
    assert check_exit(_pos(), 93.0, 80.0, cfg, now) == (True, "STOP_LOSS")   # the plain rule sells it
    assert judge(_pos(), 90.0) == (True, "STOP_LOSS")                     # at the hard stop
    assert judge(_pos(), 89.0) == (True, "STOP_LOSS")
    assert judge(_pos(peak_price=120.0), 93.0) == (True, "TRAILING_STOP")  # the trail (102) still acts
    assert judge(_pos(), 93.0, score=10.0) == (True, "SCORE_DECAY")       # so does the score floor
    old = _pos(entry_date=now - timedelta(days=400))
    assert judge(old, 93.0) == (True, "MAX_HOLD")                         # and the holding limit
    assert judge(_pos(), 131.0) == (True, "TAKE_PROFIT")
    assert judge(_pos(), 99.0) == (False, "")


def test_the_view_matches_the_tested_rule_on_a_grid():
    """The tested rule (formula_tests.replay, X08): in the day only the hard
    stop sells among the stops; the stop is judged at the close. Checked
    against check_exit itself: with the switch on, the in-day answer for the
    real stop S is check_exit's answer for a holding whose stop is the hard
    stop H, and the close-check answer is check_exit's own."""
    cfg, now = _cfg(), _utc(TEN)
    for entry, stop, w in ((100.0, 95.0, 0.05), (250.0, 220.0, 0.12), (80.0, 68.0, 0.15)):
        hard = round(stop - w * entry, 2)
        for price in np.round(np.linspace(hard * 0.9, entry * 1.4, 60), 2):
            pos = _pos(entry_price=entry, stop_price=stop, target_price=entry * 1.3, peak_price=entry)
            in_day = check_exit(soc.view(pos, cfg, close_check=False, entry_width=w)[0], float(price), 80.0, cfg, now)
            assert (in_day == (True, "STOP_LOSS")) == (price <= hard)
            pos2 = _pos(entry_price=entry, stop_price=stop, target_price=entry * 1.3, peak_price=entry)
            at_close = check_exit(soc.view(pos2, cfg, close_check=True, entry_width=w)[0], float(price), 80.0, cfg, now)
            assert (at_close == (True, "STOP_LOSS")) == (price <= stop)


def test_the_words_name_both_levels_and_the_clock():
    info = soc.view(_pos(), _cfg(), close_check=False, entry_width=0.05)[1]
    text = soc.words(info)
    assert "₹95.00" in text and "₹90.00" in text and "15:15" in text and "15:20" in text
    assert "this check" in soc.words(soc.view(_pos(), _cfg(), close_check=True, entry_width=0.05)[1])
    assert soc.words(None) == ""


def test_the_rule_module_is_pure_and_the_sealed_exit_code_is_not_its_host():
    src = inspect.getsource(soc)
    tree = ast.parse(src)
    imported = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            imported.add((n.module or "").split(".")[0] or (n.names[0].name))
        elif isinstance(n, ast.Import):
            imported.update(a.name.split(".")[0] for a in n.names)
    assert imported <= {"__future__", "copy", "datetime", "typing", "category_budget", "stop_watch"}
    code = "\n".join(l for l in src.split('"""', 2)[2].splitlines() if not l.strip().startswith("#"))
    for banned in ("decision_journal", "._close(", "portfolio", "utcnow", ".now(", "requests", "httpx"):
        assert banned not in code


# ============================================================== the engine

def _engine(tmp_path, monkeypatch, now, on=True):
    freeze_engine(monkeypatch, now)
    monkeypatch.setattr("trading.stop_watch._default_trading_day", TRADING)
    cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum")
    cfg.apply_mode_preset()
    cfg.stop_on_close_enabled = on
    e = TradingEngine(cfg, Portfolio.fresh(cfg))
    frames, live = {}, {}
    monkeypatch.setattr("trading.engine.fetch_daily",
                        lambda tickers, period="6mo": {t: frames[t].copy() for t in
                                                       ([tickers] if isinstance(tickers, str) else tickers)
                                                       if t in frames})
    monkeypatch.setattr("trading.engine.fetch_daily_network", lambda tickers, period="1mo": {})
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: qe.QuoteBatch(
                            {t: live[t] for t in tickers if t in live},
                            evidence={t: qe.make(live[t], "upstox", received=now) for t in tickers if t in live}))
    monkeypatch.setattr(e, "square_off_intraday", lambda *a, **k: [])
    monkeypatch.setattr("trading.engine.score_for_mode", lambda *a, **k: (80.0, {}))
    e._frames, e._live, e._now = frames, live, now
    frames[cfg.benchmark] = _frame(100.0)
    return e


def _hold(e, ticker="A.NS", last_close=99.0, **kw):
    pos = _pos(now=e._now, ticker=ticker, **kw)
    e.portfolio.positions[ticker] = pos
    e.portfolio.cash -= pos.qty * pos.entry_price
    e._frames[ticker] = _frame(last_close)                   # Monday closed above the stop
    return pos


def _lines(e, action, ticker="A.NS"):
    return [r for r in e.portfolio.decision_journal
            if r.get("action") == action and r.get("ticker") == ticker]


def _sold(e, ticker="A.NS"):
    return [t for t in e.portfolio.trades if t.ticker == ticker]


def _reading(e, name="_stop_close_pass"):
    """A stop-watch reading without the time it was taken."""
    r = getattr(e, name)
    return None if r is None else {"session": r["session"], "plain": r["plain"]}


def _mark(pos, day=None, close=94.0, stop=95.0):
    """Row S5's own mark on the holding: its last close was at or under its stop."""
    pos.trade_evidence = dict(pos.trade_evidence or {})
    pos.trade_evidence["stop_overdue"] = {"close_date": (day or MON).isoformat(), "close": close, "stop": stop,
                                          "stop_then": stop, "stop_now": stop}
    return pos


def test_off_a_dip_under_the_stop_sells_at_once_as_before(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN, on=False)
    _hold(e)
    e._live["A.NS"] = 94.0
    e.refresh()
    t = _sold(e)[-1]
    assert t.reason == "STOP_LOSS"
    ex = t.trade_evidence["exit"]
    assert "stop_on_close" not in ex and "stop_on_close" not in ex["gates"]
    assert ex["gates"]["stop"]["threshold"] == 95.0
    assert not _lines(e, "STOP_WAITS_FOR_CLOSE")


def test_on_a_dip_under_the_stop_in_the_day_is_not_sold(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    pos = _hold(e)
    e._live["A.NS"] = 94.0
    e.refresh()
    assert "A.NS" in e.portfolio.positions and not _sold(e)
    assert e.portfolio.positions["A.NS"] is pos and pos.stop_price == 95.0     # the holding is untouched
    waits = _lines(e, "STOP_WAITS_FOR_CLOSE")
    assert len(waits) == 1 and waits[0]["stop"] == 95.0 and waits[0]["hard_stop"] == 90.0
    assert "not sold now" in waits[0]["why"] and "₹90.00" in waits[0]["why"]
    held = [r for r in _lines(e, "EXIT_DECISION") if r["evidence"]["outcome"] == "held"][-1]
    assert held["why"] == "stop_waits_for_close_check"
    gates = held["evidence"]["gates"]
    assert gates["stop"]["state"] == "failed" and gates["stop"]["threshold"] == 90.0    # judged on the hard stop
    assert gates["stop_on_close"]["state"] == "passed" and gates["stop_on_close"]["threshold"] == 95.0
    assert held["evidence"]["stop_on_close"]["rule"] == "in_day"
    assert held["evidence"]["stop_on_close"]["under_stop"] is True
    hold = _lines(e, "HOLD")[-1]
    assert "Under its stop now, not sold" in hold["why"]
    assert pos.trade_evidence["stop_waits"]["day"] == "2026-12-08"
    # no line says a stop sale is due
    assert not _lines(e, "EXIT_DUE_MARKET_CLOSED")


def test_the_wait_is_journaled_once_a_day_for_a_holding(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)
    e._live["A.NS"] = 94.0
    e.refresh()
    e.portfolio.decision_journal.extend({"ts": "x", "action": "EXIT_DECISION"} for _ in range(900))
    e.refresh()
    assert len(_lines(e, "STOP_WAITS_FOR_CLOSE")) == 1 and not _sold(e)


def test_on_the_hard_stop_sells_at_once_in_the_day(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)
    e._live["A.NS"] = 89.9
    e.refresh()
    t = _sold(e)[-1]
    assert t.reason == "STOP_LOSS"
    ex = t.trade_evidence["exit"]
    assert ex["stop_on_close"]["sold_by"] == "hard_stop" and ex["stop_on_close"]["hard_stop"] == 90.0
    assert ex["gates"]["stop"]["state"] == "passed" and ex["gates"]["stop"]["threshold"] == 90.0
    assert ex["protection"]["stop"] == 95.0                  # the holding's own stop, unchanged
    assert ex.get("stop_checked_before_rescoring") is True   # sold by the early stop check, as any stop
    assert not _lines(e, "STOP_WAITS_FOR_CLOSE")


def test_on_the_hard_stop_is_touched_exactly_at_its_level(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)
    e._live["A.NS"] = 90.0
    e.refresh()
    assert _sold(e)[-1].reason == "STOP_LOSS"
    e2 = _engine(tmp_path, monkeypatch, TEN)
    _hold(e2)
    e2._live["A.NS"] = 90.05
    e2.refresh()
    assert not _sold(e2)


def test_on_the_close_check_judges_the_stop_on_its_own_price(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK)
    _hold(e)
    e._live["A.NS"] = 94.0
    e.refresh()
    t = _sold(e)[-1]
    assert t.reason == "STOP_LOSS"
    ex = t.trade_evidence["exit"]
    assert ex["stop_on_close"]["sold_by"] == "close_check" and ex["stop_on_close"]["rule"] == "close_check"
    assert ex["gates"]["stop"]["threshold"] == 95.0 and ex["protection"]["stop"] == 95.0
    assert not _lines(e, "STOP_WAITS_FOR_CLOSE")


def test_on_a_price_above_the_stop_at_the_close_check_is_kept(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK)
    _hold(e)
    e._live["A.NS"] = 95.5
    e.refresh()
    assert "A.NS" in e.portfolio.positions and not _sold(e) and not _lines(e, "STOP_WAITS_FOR_CLOSE")


@pytest.mark.parametrize("now,sells", [(at(15, 14, 59), False), (at(15, 15, 0), True),
                                       (at(15, 29, 0), True), (at(9, 30), False), (at(14, 59), False)])
def test_on_the_close_check_begins_at_1515(tmp_path, monkeypatch, now, sells):
    e = _engine(tmp_path, monkeypatch, now)
    _hold(e)
    e._live["A.NS"] = 94.0
    e.refresh()
    assert bool(_sold(e)) is sells


def test_on_the_trail_still_sells_in_the_day_under_the_stop(tmp_path, monkeypatch):
    """Off, check_exit stops at the stop. On, a price under the stop reaches
    the trailing stop (peak 120, trail 15% = 102) and is sold by it."""
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e, peak_price=120.0)
    e._live["A.NS"] = 94.0
    e.refresh()
    assert _sold(e)[-1].reason == "TRAILING_STOP"
    off = _engine(tmp_path, monkeypatch, TEN, on=False)
    _hold(off, peak_price=120.0)
    off._live["A.NS"] = 94.0
    off.refresh()
    assert _sold(off)[-1].reason == "STOP_LOSS"


def test_on_the_score_floor_and_the_holding_limit_still_act_under_the_stop(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    monkeypatch.setattr("trading.engine.score_for_mode", lambda *a, **k: (5.0, {}))
    _hold(e)
    e._live["A.NS"] = 94.0
    e.refresh()
    assert _sold(e)[-1].reason == "SCORE_DECAY"
    e2 = _engine(tmp_path, monkeypatch, TEN)
    _hold(e2, entry_date=_utc(TEN) - timedelta(days=400))
    e2._live["A.NS"] = 94.0
    e2.refresh()
    assert _sold(e2)[-1].reason == "MAX_HOLD"


def test_on_the_target_still_sells_in_the_day(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)
    e._live["A.NS"] = 131.0
    e.refresh()
    assert _sold(e)[-1].reason == "TAKE_PROFIT"


def test_on_ocean_and_the_other_segments_keep_the_plain_stop(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e, "OCN.NS", tags=["ocean"])
    _hold(e, "SWG.NS", mode="swing")
    _hold(e, "MOM.NS")
    for t in ("OCN.NS", "SWG.NS", "MOM.NS"):
        e._live[t] = 94.0
    e.refresh()
    assert _sold(e, "OCN.NS")[-1].reason == "STOP_LOSS"
    assert _sold(e, "SWG.NS")[-1].reason == "STOP_LOSS"
    assert not _sold(e, "MOM.NS") and "MOM.NS" in e.portfolio.positions
    for t in ("OCN.NS", "SWG.NS"):
        assert "stop_on_close" not in _sold(e, t)[-1].trade_evidence["exit"]


def test_on_a_blank_mode_and_an_owner_buy_are_momentum_holdings(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e, "BLK.NS", mode="")
    _hold(e, "OWN.NS", tags=["owner_pick"])
    e._live["BLK.NS"] = e._live["OWN.NS"] = 94.0
    e.refresh()
    assert not e.portfolio.trades and len(e.portfolio.positions) == 2


def test_on_a_day_that_closed_under_the_stop_is_sold_at_the_next_check_as_before(tmp_path, monkeypatch):
    """Row S5's rule is the day's-close judgement itself and is not changed:
    Monday closed at 94 under the stop 95 with no sale, so Tuesday's first
    check sells it, whether the price has recovered (97) or not (93) - with
    the same sale reason as with the switch off (the close has decided, so
    the holding's plain stop acts again)."""
    def run(sub, on, live):
        e = _engine(tmp_path / sub, monkeypatch, TEN, on=on)
        _hold(e, last_close=94.0)
        e._live["A.NS"] = live
        e.refresh()
        assert not _lines(e, "STOP_WAITS_FOR_CLOSE")
        return e, _sold(e)[-1]
    for on in (True, False):
        e, t = run(f"up{on}", on, 97.0)
        assert t.reason == "STOP_OVERDUE"
        assert t.trade_evidence["exit"]["gates"]["stop_close"]["state"] == "passed"
        e, t = run(f"down{on}", on, 93.0)
        assert t.reason == "STOP_LOSS" and t.trade_evidence["exit"]["gates"]["stop"]["threshold"] == 95.0
        assert t.trade_evidence["exit"]["stop_checked_before_rescoring"] is True
    e, t = run("rec", True, 93.0)
    rec = t.trade_evidence["exit"]["stop_on_close"]
    assert (rec["rule"], rec["why"], rec["sold_by"]) == ("plain_stop", "last_close_under_stop", "plain_stop")
    assert _reading(e) == {"session": MON, "plain": {"A.NS": "last_close_under_stop"}}


def test_on_a_raised_stop_waits_too_and_its_hard_stop_follows_it(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    # danger-tightened above the buy price; Monday closed above it (110), so row S5 has nothing to sell
    pos = _hold(e, stop_price=104.0, peak_price=100.0, custom_levels=True, last_close=110.0)
    e._live["A.NS"] = 101.0
    e.refresh()
    assert not _sold(e) and pos.stop_price == 104.0
    assert _lines(e, "STOP_WAITS_FOR_CLOSE")[0]["hard_stop"] == 99.0
    e2 = _engine(tmp_path, monkeypatch, TEN)
    _hold(e2, stop_price=104.0, peak_price=100.0, custom_levels=True, last_close=110.0)
    e2._live["A.NS"] = 98.9
    e2.refresh()
    assert _sold(e2)[-1].trade_evidence["exit"]["stop_on_close"]["sold_by"] == "hard_stop"


def test_on_the_highest_price_still_moves_up_through_the_copy(tmp_path, monkeypatch):
    """check_exit notes the peak on the object it is handed. Without the
    write-back a covered holding's trailing stop could never arm."""
    e = _engine(tmp_path, monkeypatch, TEN)
    pos = _hold(e)
    e._live["A.NS"] = 112.0
    e.refresh()
    assert "A.NS" in e.portfolio.positions and pos.peak_price == 112.0 and pos.stop_price == 95.0


def test_on_outside_market_hours_nothing_is_sold_and_no_stop_sale_is_called_due(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, at(15, 40))
    monkeypatch.setattr(e, "_trading_allowed", lambda now=None: False)
    _hold(e)
    e._live["A.NS"] = 94.0
    e.refresh()
    assert not _sold(e)
    # whether it is sold at the next check depends on the day's official close
    # (row S5), which no price after 15:30 can tell: no "stop sale is due" line
    assert not _lines(e, "EXIT_DUE_MARKET_CLOSED")
    assert not _lines(e, "STOP_WAITS_FOR_CLOSE")             # written in the session only
    held = [r for r in _lines(e, "EXIT_DECISION") if r["evidence"]["outcome"] == "held"][-1]
    assert held["why"] == "under_stop_market_closed_the_close_decides"
    assert held["evidence"]["stop_on_close"]["rule"] == "out_of_session"
    hold = _lines(e, "HOLD")[-1]["why"]
    assert "market is closed" in hold and "first in-session check" in hold
    assert "15:15 IST" not in hold                           # today's close check is over: not promised
    # under the hard stop the sale IS due at the next in-session check
    e2 = _engine(tmp_path, monkeypatch, at(15, 40))
    monkeypatch.setattr(e2, "_trading_allowed", lambda now=None: False)
    _hold(e2)
    e2._live["A.NS"] = 89.0
    e2.refresh()
    due = _lines(e2, "EXIT_DUE_MARKET_CLOSED")
    assert due and due[0]["rule"] == "STOP_LOSS" and not _sold(e2)


def test_on_a_check_that_cannot_sell_is_not_a_close_check(tmp_path, monkeypatch):
    """15:20 on the clock but no sale possible (a closed market): the stop is
    not judged on that price, so nothing is called due."""
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK)
    monkeypatch.setattr(e, "_trading_allowed", lambda now=None: False)
    pos = _hold(e)
    e._live["A.NS"] = 94.0
    seen, info = e._stop_on_close_view(pos, e.cfg, _utc(CLOSE_CHECK))
    assert seen is not pos and seen.stop_price == 90.0 and info["rule"] == "out_of_session"


def test_a_fault_in_the_view_leaves_the_plain_stop(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)
    e._live["A.NS"] = 94.0

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(soc, "view", boom)
    e.refresh()
    assert _sold(e)[-1].reason == "STOP_LOSS"


def test_switched_off_again_the_next_check_sells_a_holding_under_its_stop(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)
    e._live["A.NS"] = 94.0
    e.refresh()
    assert not _sold(e)
    e.cfg.stop_on_close_enabled = False
    e.refresh()
    assert _sold(e)[-1].reason == "STOP_LOSS"


def test_on_a_holding_above_its_stop_gets_no_wait_line_and_a_quiet_record(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)
    e._live["A.NS"] = 99.0
    e.refresh()
    assert not _sold(e) and not _lines(e, "STOP_WAITS_FOR_CLOSE")
    held = [r for r in _lines(e, "EXIT_DECISION") if r["evidence"]["outcome"] == "held"][-1]
    assert held["why"] == "No exit trigger"
    assert held["evidence"]["gates"]["stop_on_close"]["state"] == "failed"
    assert held["evidence"]["stop_on_close"]["under_stop"] is False


def test_the_engine_view_passes_the_holding_s_own_buy_time_distance(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    pos = _hold(e, entry_price=200.0, stop_price=176.0, entry_stop_width=0.12, peak_price=200.0)
    seen, info = e._stop_on_close_view(pos, e.cfg, _utc(TEN))
    assert info["hard_stop"] == 152.0 and info["width_pct"] == 12.0 and seen.stop_price == 152.0
    off = _engine(tmp_path, monkeypatch, TEN, on=False)
    pos2 = _hold(off)
    assert off._stop_on_close_view(pos2, off.cfg, _utc(TEN)) == (pos2, None)


def test_both_stop_sellers_of_the_exit_pass_go_through_the_view():
    """The early stop check and the main loop both sell on the stop. Each must
    hand check_exit (and stop_hit) the view, never the holding directly."""
    src = textwrap.dedent(inspect.getsource(TradingEngine))
    tree = ast.parse(src)
    calls = {"refresh": [], "_stop_sweep": []}
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef) and fn.name in calls:
            for n in ast.walk(fn):
                if isinstance(n, ast.Call) and getattr(n.func, "id", "") in ("check_exit", "stop_hit"):
                    calls[fn.name].append((n.func.id, getattr(n.args[0], "id", "?")))
    assert calls["refresh"] == [("check_exit", "seen")]
    assert sorted(calls["_stop_sweep"]) == [("check_exit", "seen"), ("stop_hit", "seen")]


def test_the_backtest_says_what_it_does_not_model_only_when_the_switch_is_on():
    from trading import backtest
    tree = ast.parse(textwrap.dedent(inspect.getsource(backtest.run_backtest)))
    hits = [n for n in ast.walk(tree) if isinstance(n, ast.IfExp)
            and isinstance(n.body, ast.Constant) and "Stop judged on the close is ON" in str(n.body.value)]
    assert len(hits) == 1
    assert "stop_on_close_enabled" in ast.unparse(hits[0].test)
    assert isinstance(hits[0].orelse, ast.Constant) and hits[0].orelse.value == ""


def test_the_sealed_exit_code_is_unchanged_by_this_row():
    """trading/exits.py is hashed by three frozen studies; the rule lives
    beside it. Its stop rule is still the first one and returns at once."""
    src = inspect.getsource(check_exit)
    assert src.index('return True, "STOP_LOSS"') < src.index('return True, "TAKE_PROFIT"')
    assert "stop_on_close" not in inspect.getsource(inspect.getmodule(check_exit))


# ============================================== review of 24 Dec (round 1)

def test_the_view_with_the_market_closed_is_its_own_state_with_its_own_words():
    seen, info = soc.view(_pos(), _cfg(), close_check=False, entry_width=0.05, in_session=False)
    assert seen.stop_price == 90.0 and info["rule"] == soc.OUT_OF_SESSION
    text = soc.words(info)
    assert "market is closed" in text and "₹95.00" in text and "₹90.00" in text
    assert "official close" in text and "first in-session check" in text
    assert soc.under_stop(info, 94.0) and not soc.waits(info, 94.0)          # under, but not "waiting for 15:20"
    assert not soc.under_stop(info, 96.0) and not soc.under_stop(info, 90.0)
    day = soc.view(_pos(), _cfg(), close_check=False, entry_width=0.05)[1]
    assert soc.under_stop(day, 94.0) and soc.waits(day, 94.0)
    assert not soc.under_stop(None, 94.0)
    assert not soc.under_stop({**day, "hard_stop": None}, 94.0)


def test_the_in_day_words_say_the_trail_and_the_other_rules_still_act():
    text = soc.words(soc.view(_pos(), _cfg(), close_check=False, entry_width=0.05)[1])
    assert "Of its two stops only the hard stop ₹90.00 sells in the day" in text
    assert "trailing stop" in text and "danger" in text


def test_a_close_that_could_not_be_judged_keeps_the_plain_stop_and_says_why():
    pos, cfg = _pos(), _cfg()
    seen, info = soc.view(pos, cfg, close_check=False, entry_width=0.05,
                          plain_why=soc.LAST_CLOSE_NOT_JUDGED)
    assert seen is pos and info["rule"] == soc.PLAIN and info["why"] == soc.LAST_CLOSE_NOT_JUDGED
    assert info["hard_stop"] == 90.0
    assert "could not be judged" in soc.words(info) and "as before" in soc.words(info)
    assert not soc.waits(info, 94.0) and not soc.under_stop(info, 94.0)
    assert check_exit(seen, 94.0, 80.0, cfg, _utc(TEN)) == (True, "STOP_LOSS")
    # it wins over the close check too: the holding itself is judged either way
    assert soc.view(pos, cfg, close_check=True, entry_width=0.05,
                    plain_why=soc.LAST_CLOSE_NOT_JUDGED)[1]["rule"] == soc.PLAIN
    # no hard stop: its own reason
    flat = _cfg()
    flat.stop_loss_pct = 0.0
    none = soc.view(pos, flat, close_check=False, entry_width=0.0)[1]
    assert none["rule"] == soc.PLAIN and none["why"] == soc.NO_HARD_STOP
    assert "cannot be worked out" in soc.words(none)


def test_close_unjudged_follows_what_the_close_rule_can_read(monkeypatch):
    monkeypatch.setattr("trading.stop_watch._default_trading_day", TRADING)
    cfg, now = _cfg(), _utc(TEN)
    pos = _pos()
    assert soc.close_unjudged(pos, _frame(99.0), now, cfg) is False            # Monday's bar is there
    assert soc.close_unjudged(pos, _frame(99.0).iloc[:-1], now, cfg) is True   # Monday's bar is missing
    assert soc.close_unjudged(pos, None, now, cfg) is True
    bad = _frame(99.0)
    bad.iloc[-1, bad.columns.get_loc("Close")] = float("nan")
    assert soc.close_unjudged(pos, bad, now, cfg) is True                      # not a price
    # bought after that close: nothing to judge, so nothing is missing
    today = _pos(entry_date=now - timedelta(minutes=30))
    assert soc.close_unjudged(today, None, now, cfg) is False
    # the stop of that close is not on record: the close cannot be judged
    monkeypatch.setattr("trading.stop_watch.stop_at", lambda position, when, cfg: None)
    assert soc.close_unjudged(pos, _frame(99.0), now, cfg) is True


def _held(e, ticker="A.NS"):
    return [r for r in _lines(e, "EXIT_DECISION", ticker) if r["evidence"]["outcome"] == "held"]


def test_off_the_main_exit_loop_writes_what_it_wrote_before(tmp_path, monkeypatch):
    """The early stop check sells a dip with the switch off, so these three
    cases go through the main loop's changed lines with the switch OFF."""
    e = _engine(tmp_path, monkeypatch, TEN, on=False)
    pos = _hold(e)
    e._live["A.NS"] = 99.0
    e.refresh()
    assert "A.NS" in e.portfolio.positions and not _sold(e)
    held = _held(e)[-1]
    assert held["why"] == "No exit trigger"
    assert "stop_on_close" not in held["evidence"] and "stop_on_close" not in held["evidence"]["gates"]
    assert held["evidence"]["gates"]["stop"]["threshold"] == 95.0
    assert _lines(e, "HOLD")[-1]["why"].startswith("No exit rule hit;")
    assert not _lines(e, "STOP_WAITS_FOR_CLOSE") and "stop_waits" not in (pos.trade_evidence or {})
    # the highest price moves on the holding itself
    e._live["A.NS"] = 112.0
    e.refresh()
    assert pos.peak_price == 112.0 and pos.stop_price == 95.0


def test_off_after_the_close_a_stop_sale_is_called_due_as_before(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, at(15, 40), on=False)
    monkeypatch.setattr(e, "_trading_allowed", lambda now=None: False)
    _hold(e)
    e._live["A.NS"] = 94.0
    e.refresh()
    due = _lines(e, "EXIT_DUE_MARKET_CLOSED")
    assert due and due[0]["rule"] == "STOP_LOSS" and not _sold(e)
    assert not [r for r in e.portfolio.decision_journal if "stop_on_close" in str(r)]


def test_off_the_stop_watch_read_marks_nothing(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN, on=False)
    _hold(e, last_close=96.0)
    e._frames["A.NS"] = e._frames["A.NS"].iloc[:-1]          # Monday's bar is missing
    e._live["A.NS"] = 96.0
    e.refresh()
    assert _reading(e) == {"session": MON, "plain": {}} and e._stop_close_page is e._stop_close_pass


def test_on_a_holding_whose_last_close_could_not_be_read_is_sold_on_its_stop_as_before(tmp_path, monkeypatch):
    """Row S5 sells a day that closed under the stop - when it can read that
    close. Monday's bar is missing here (and cannot be fetched), so the rule's
    safety net is gone for this holding: its stop acts at this check."""
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e, last_close=93.0)
    e._frames["A.NS"] = e._frames["A.NS"].iloc[:-1]
    _hold(e, ticker="B.NS", last_close=99.0)                 # its Monday close is on record
    e._live.update({"A.NS": 93.0, "B.NS": 94.0})
    e.refresh()
    t = _sold(e)[-1]
    assert t.reason == "STOP_LOSS" and "A.NS" not in e.portfolio.positions
    rec = t.trade_evidence["exit"]["stop_on_close"]
    assert rec["rule"] == "plain_stop" and rec["why"] == "last_close_not_judged"
    assert rec["sold_by"] == "plain_stop"
    assert t.trade_evidence["exit"]["gates"]["stop"]["threshold"] == 95.0      # its own stop
    # sold by the second stop check, right after the stop-watch read (before the slow loop);
    # its record says so and carries the context that check had ALREADY loaded
    ex = t.trade_evidence["exit"]
    assert ex["stop_checked_before_rescoring"] is True and ex["stop_checked_after_stop_watch_read"] is True
    assert ex["market_context"].get("reason") != "stop_sold_before_context_load"
    assert "market_context_after_sale" not in ex and not _lines(e, "EXIT_CONTEXT")
    assert _reading(e) == {"session": MON, "plain": {"A.NS": "last_close_not_judged"}}
    assert "B.NS" in e.portfolio.positions and len(_lines(e, "STOP_WAITS_FOR_CLOSE", "B.NS")) == 1
    assert not _lines(e, "STOP_WAITS_FOR_CLOSE")


def test_on_an_unread_close_above_the_stop_sells_nothing(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e, last_close=96.0)
    e._frames["A.NS"] = e._frames["A.NS"].iloc[:-1]
    e._live["A.NS"] = 96.0
    e.refresh()
    assert "A.NS" in e.portfolio.positions and not _sold(e)
    held = _held(e)[-1]
    assert held["evidence"]["stop_on_close"]["why"] == "last_close_not_judged"
    assert held["why"] == "No exit trigger" and not _lines(e, "STOP_WAITS_FOR_CLOSE")


def test_on_a_holding_bought_today_has_no_close_to_read_and_waits(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e, entry_date=_utc(TEN) - timedelta(minutes=30))
    e._frames["A.NS"] = e._frames["A.NS"].iloc[:-1]
    e._live["A.NS"] = 94.0
    e.refresh()
    assert "A.NS" in e.portfolio.positions and not _sold(e)
    assert len(_lines(e, "STOP_WAITS_FOR_CLOSE")) == 1
    assert e._stop_close_pass["plain"] == {}


def test_on_a_failed_stop_watch_read_leaves_every_covered_stop_acting_as_before(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)

    def broken(*a, **k):
        raise RuntimeError("corporate-action read failed")
    monkeypatch.setattr(e, "_ca_due_not_applied", broken)
    e._live["A.NS"] = 94.0
    e.refresh()
    assert e._stop_close_pass is None
    t = _sold(e)[-1]
    assert t.reason == "STOP_LOSS"
    assert t.trade_evidence["exit"]["stop_on_close"]["why"] == "last_close_not_judged"
    # by the second stop check (every covered holding is its business when the read failed)
    assert t.trade_evidence["exit"]["stop_checked_after_stop_watch_read"] is True


def test_who_asks_decides_which_reading_of_the_last_close_counts(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    pos = _hold(e)
    now = _utc(TEN)
    rule = lambda by: e._stop_on_close_view(pos, e.cfg, now, judged_by=by)[1]["rule"]
    why = lambda by: e._stop_on_close_view(pos, e.cfg, now, judged_by=by)[1].get("why")

    def reads(of_pass, of_page):
        e._stop_close_pass, e._stop_close_page = of_pass, of_page
        return rule("sweep"), rule("page"), rule("pass")
    unread = {"session": MON, "plain": {"A.NS": "last_close_not_judged"}, "on": True}
    clean = {"session": MON, "plain": {}, "on": True}
    assert reads(None, None) == ("in_day", "in_day", "plain_stop")          # no read yet (a fresh start)
    assert reads(unread, unread) == ("in_day", "plain_stop", "plain_stop")
    assert reads(clean, clean) == ("in_day", "in_day", "in_day")
    # each asker has its own reading: the pass its own, the screens the last finished one
    assert reads(None, unread) == ("in_day", "plain_stop", "plain_stop")    # this pass's read failed
    assert reads(clean, unread) == ("in_day", "plain_stop", "in_day")
    assert reads(unread, clean) == ("in_day", "in_day", "plain_stop")
    # a close that DECIDED: the pass reads its own reading; the early check and the
    # screens read the holding's own mark, never a reading kept by ticker
    under = {"session": MON, "plain": {"A.NS": "last_close_under_stop"}, "on": True}
    assert reads(under, under) == ("in_day", "in_day", "plain_stop") and why("pass") == "last_close_under_stop"
    _mark(pos)
    assert reads(clean, clean) == ("plain_stop", "plain_stop", "in_day")
    assert (why("sweep"), why("page")) == ("last_close_under_stop", "last_close_under_stop")
    pos.trade_evidence.pop("stop_overdue")
    # a read of an OLDER session says nothing about the session judged now
    old = {"session": date(2026, 12, 4), "plain": {"A.NS": "last_close_not_judged"}, "on": True}
    assert reads(old, old) == ("in_day", "in_day", "plain_stop")
    stale_clean = {"session": date(2026, 12, 4), "plain": {}, "on": True}
    assert reads(stale_clean, stale_clean) == ("in_day", "in_day", "plain_stop")    # for the pass: as if not read
    assert e._stop_on_close_view(pos, e.cfg, now)[1]["rule"] == "in_day"     # the default is the page's
    # out of session no reading counts: the next check that can sell judges a newer close
    monkeypatch.setattr(e, "_trading_allowed", lambda now=None: False)
    _mark(pos)
    for read in (None, unread, under):
        assert set(reads(read, read)) == {"out_of_session"}


def test_the_early_stop_check_never_sells_on_an_old_reading(tmp_path, monkeypatch):
    """The early stop check runs before this pass's stop-watch read. A reading
    left by an earlier pass (the bar was missing then, and is here now) must
    not make it sell a holding the main loop would keep."""
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)
    e._stop_close_pass = e._stop_close_page = {"session": MON, "plain": {"A.NS": "last_close_not_judged"}, "on": True}
    e._live["A.NS"] = 94.0
    e.refresh()
    assert "A.NS" in e.portfolio.positions and not _sold(e)
    assert _reading(e) == {"session": MON, "plain": {}} and e._stop_close_page is e._stop_close_pass
    assert len(_lines(e, "STOP_WAITS_FOR_CLOSE")) == 1


def test_the_screens_reading_is_of_a_pass_that_could_sell_and_stays_while_the_next_read_runs(tmp_path, monkeypatch):
    """Review 3: a pass that cannot sell fetches no missing bar, so its
    reading ("not read") was shown from 09:15 for a close the 08:30 top-up had
    stored meanwhile; and during a read the screens had no reading at all."""
    e = _engine(tmp_path, monkeypatch, TEN)
    pos = _hold(e)
    e._frames["A.NS"] = e._frames["A.NS"].iloc[:-1]          # Monday's bar is missing
    e._live["A.NS"] = 96.0
    monkeypatch.setattr(e, "_trading_allowed", lambda now=None: False)
    e.refresh()                                              # a pass that cannot sell
    assert e._stop_close_pass["plain"] == {"A.NS": "last_close_not_judged"}
    assert not hasattr(e, "_stop_close_page")                # nothing for the screens
    monkeypatch.undo()
    e2 = _engine(tmp_path / "b", monkeypatch, TEN)
    pos = _hold(e2)
    e2._live["A.NS"] = 96.0
    e2.refresh()
    kept = e2._stop_close_page
    assert _reading(e2, "_stop_close_page") == {"session": MON, "plain": {}} and kept["at"].tzinfo is not None
    seen_during = []
    real = e2._ca_due_not_applied

    def during(*a, **k):                                     # its last call is inside the stop-watch read
        seen_during.append((e2._stop_close_pass, e2._stop_close_page))
        return real(*a, **k)
    monkeypatch.setattr(e2, "_ca_due_not_applied", during)
    e2.refresh()
    assert seen_during[-1][0] is None and seen_during[-1][1] is kept
    assert e2._stop_close_page is not kept                    # replaced when the read ended
    assert _reading(e2, "_stop_close_page") == {"session": MON, "plain": {}}



def test_on_no_add_is_bought_for_a_holding_left_under_its_stop(tmp_path, monkeypatch):
    def run(price):
        e = _engine(tmp_path / str(price), monkeypatch, TEN)
        e.cfg.pyramid_enabled = True
        pos = _hold(e, stop_price=115.0, peak_price=121.0, last_close=119.0, target_price=140.0)
        e._live["A.NS"] = price
        e.refresh()
        return e, pos
    e, pos = run(116.0)                                      # above its stop: the add is bought
    assert _lines(e, "PYRAMID_ADD") and pos.qty > 100
    e, pos = run(114.0)                                      # under its stop, waiting: no add
    assert not _lines(e, "PYRAMID_ADD") and pos.qty == 100 and pos.entry_price == 100.0
    assert len(_lines(e, "STOP_WAITS_FOR_CLOSE")) == 1 and not _sold(e)


def test_on_the_danger_layer_s_half_sale_still_acts_on_a_waiting_holding(tmp_path, monkeypatch):
    """Stated to the owner: the danger layer is its own protection. Two alarms
    on a holding that waits under its stop still sell half in the day."""
    from trading import danger
    e = _engine(tmp_path, monkeypatch, TEN)
    pos = _hold(e)
    e.portfolio.danger_alerts_start = "2026-10-01"
    names = list(danger.VERIFIED)[:2]
    monkeypatch.setattr(danger, "evaluate_stock", lambda *a, **k: names)
    monkeypatch.setattr(danger, "externals_for", lambda *a, **k: {})
    e._live["A.NS"] = 94.0
    e.refresh()
    sold = _sold(e)
    assert len(sold) == 1 and sold[0].qty == 50 and sold[0].reason.startswith("DANGER")
    assert pos.qty == 50 and "A.NS" in e.portfolio.positions
    assert len(_lines(e, "STOP_WAITS_FOR_CLOSE")) == 1       # the rest waits for the close check


def test_the_wait_line_is_not_written_once_the_session_has_ended(tmp_path, monkeypatch):
    """A pass can cross 15:30 between judging a holding and writing its line."""
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)
    state = {"open": True}
    monkeypatch.setattr(e, "_trading_allowed", lambda now=None: state["open"])
    gate = e._stop_on_close_gate

    def gate_then_close(decision, on_close, price, reason):
        gate(decision, on_close, price, reason)
        if on_close and on_close.get("rule") == "in_day" and "stop_checked_before_rescoring" not in decision:
            state["open"] = False                            # 15:30 passes right after the main loop judged it
    monkeypatch.setattr(e, "_stop_on_close_gate", gate_then_close)
    e._live["A.NS"] = 94.0
    e.refresh()
    assert not _sold(e) and not _lines(e, "STOP_WAITS_FOR_CLOSE")
    assert _held(e)[-1]["evidence"]["stop_on_close"]["rule"] == "in_day"


def test_the_wait_line_promises_only_what_the_close_rule_can_keep(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)
    e._live["A.NS"] = 94.0
    e.refresh()
    why = _lines(e, "STOP_WAITS_FOR_CLOSE")[0]["why"]
    assert "official close ends at or under the stop" in why
    assert "if that close cannot be read, its stop acts at that check as before" in why


def test_the_hold_record_of_a_waiting_holding_names_no_sale(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)
    e._live["A.NS"] = 94.0
    e.refresh()
    rec = _held(e)[-1]["evidence"]["stop_on_close"]
    assert rec["sold_by"] is None and rec["under_stop"] is True


# ============================================== review of 24 Dec (round 2)

def _delayed(tmp_path, monkeypatch, on, slow_seconds, drop_monday=True, now=TEN, price=93.0):
    """Monday's bar missing (or there), Monday closed 93, stop 95, a 1-minute
    DELAYED quote (of 93 unless told) whose life ends while the 2-year history
    load runs. A quote fetched again is a new candle, received at the clock of
    that moment. `e._test_clock[0]` is the engine's clock."""
    e = _engine(tmp_path, monkeypatch, now, on=on)
    clock = e._test_clock = freeze_engine(monkeypatch, now)   # a clock this test can move
    _hold(e, last_close=93.0)
    if drop_monday:
        e._frames["A.NS"] = e._frames["A.NS"].iloc[:-1]
    fetched = []

    e._quotes_ok = lambda call: True                          # a test may refuse later calls

    def quotes(tickers, upstox_client=None):
        got = clock[0].replace(tzinfo=timezone.utc)
        fetched.append(got)
        if not e._quotes_ok(len(fetched)):
            return qe.QuoteBatch({}, evidence={})
        candle = (got - timedelta(minutes=1)).astimezone(IST).replace(second=0, microsecond=0).isoformat()
        return qe.QuoteBatch({"A.NS": price}, evidence={"A.NS": qe.make(price, "upstox_1min_delayed", got, candle, "1m")})
    monkeypatch.setattr("trading.engine.routed_fetch_quotes", quotes)
    frames, n = e._frames, [0]

    def slow_daily(tickers, period="6mo"):
        n[0] += 1
        if n[0] == 1:                                        # the 2y history load
            clock[0] = clock[0] + timedelta(seconds=slow_seconds)
        ts = [tickers] if isinstance(tickers, str) else tickers
        return {t: frames[t].copy() for t in ts if t in frames}
    monkeypatch.setattr("trading.engine.fetch_daily", slow_daily)
    return e, fetched


def test_on_an_unread_close_is_judged_on_a_fresh_price_when_the_first_one_has_expired(tmp_path, monkeypatch):
    """Review 2: a delayed quote dies in the history load. The plain stop of a
    holding whose close was not read was then judged only by the slow loop,
    which could not price it: not sold, check after check, and row S5 blind."""
    e, fetched = _delayed(tmp_path / "on", monkeypatch, True, slow_seconds=240)
    e.refresh()
    t = _sold(e)[-1]
    assert t.reason == "STOP_LOSS" and "A.NS" not in e.portfolio.positions
    assert t.trade_evidence["exit"]["stop_on_close"]["why"] == "last_close_not_judged"
    assert len(fetched) == 2                                 # the pass's quotes, and ONE more for this name
    # the switch off: the early stop check sells it at once, with one fetch
    e, fetched = _delayed(tmp_path / "off", monkeypatch, False, slow_seconds=240)
    e.refresh()
    assert _sold(e)[-1].reason == "STOP_LOSS" and len(fetched) == 1


def test_on_a_live_price_is_not_fetched_again_for_the_second_stop_check(tmp_path, monkeypatch):
    e, fetched = _delayed(tmp_path, monkeypatch, True, slow_seconds=0)
    e.refresh()
    assert _sold(e)[-1].reason == "STOP_LOSS" and len(fetched) == 1


def _missing_bars(tmp_path, monkeypatch, on, under, modes=None):
    """Twelve holdings whose Monday bar the store lacks but Upstox has (Monday
    closed 99, above the stop of 95); those in `under` trade at 94 now."""
    e = _engine(tmp_path, monkeypatch, TEN, on=on)
    names = [f"H{i:02d}.NS" for i in range(12)]
    for t in names:
        _hold(e, ticker=t, last_close=99.0, **({"mode": modes[t]} if modes and t in modes else {}))
        e._frames[t] = e._frames[t].iloc[:-1]
        e._live[t] = 94.0 if t in under else 99.0
    asked = []

    def net(tickers, period="1mo"):
        asked.append(list(tickers))
        return {t: _frame(99.0) for t in tickers}
    monkeypatch.setattr("trading.engine.fetch_daily_network", net)
    return e, names, asked


def test_on_the_bounded_bar_fetch_asks_first_for_covered_holdings_under_their_stop(tmp_path, monkeypatch):
    """Review 2: the fetch is bounded (10 names a pass). In book order the last
    two were never asked for, counted as "close not read" and sold on their
    plain stop though Monday closed at 99."""
    e, names, asked = _missing_bars(tmp_path / "on", monkeypatch, True, under=("H10.NS", "H11.NS"))
    e.refresh()
    assert len(asked[0]) == TradingEngine.STOP_WATCH_FETCH_MAX == 10
    assert asked[0][:2] == ["H10.NS", "H11.NS"] and asked[0][2:] == names[:8]
    assert not e.portfolio.trades and sorted(e.portfolio.positions) == names
    assert len(_lines(e, "STOP_WAITS_FOR_CLOSE", "H10.NS")) == 1 and len(_lines(e, "STOP_WAITS_FOR_CLOSE", "H11.NS")) == 1
    assert set(e._stop_close_pass["plain"]) == {"H08.NS", "H09.NS"}      # asked for at the next pass


def test_the_bar_fetch_keeps_its_order_unless_a_covered_holding_is_under_its_stop(tmp_path, monkeypatch):
    e, names, asked = _missing_bars(tmp_path / "off", monkeypatch, False, under=())
    e.refresh()
    assert asked[0] == names[:10]                            # book order, as before
    swing = {t: "swing" for t in names[:4]}                  # four holdings the rule does not cover
    e, names, asked = _missing_bars(tmp_path / "on", monkeypatch, True, under=(), modes=swing)
    e.refresh()
    assert asked[0] == names[:10]                            # nobody is under a stop: book order
    e, names, asked = _missing_bars(tmp_path / "off2", monkeypatch, False, under=("H10.NS",), modes=swing)
    e.refresh()
    assert asked[0] == names[:10]                            # the switch off: a price under the stop moves nobody
    e, names, asked = _missing_bars(tmp_path / "on2", monkeypatch, True, under=("H01.NS", "H10.NS"), modes=swing)
    e.refresh()
    # H01 is Swing: its plain stop sold it in the early check; H10 is covered and under its stop
    assert [t.ticker for t in e.portfolio.trades] == ["H01.NS"]
    assert asked[0] == ["H10.NS", "H00.NS"] + names[2:10]


def test_no_segment_waits_for_ever_behind_covered_holdings_whose_bar_cannot_be_fetched(tmp_path, monkeypatch):
    """Review 3: with covered holdings ranked before every other name, three
    Swing holdings whose Monday close WAS under their stop waited up to 13
    passes for their bar (row S5 could not sell them). Fewest tries first:
    the holding under its stop goes first once, then takes its turn."""
    def run(sub, on):
        e = _engine(tmp_path / sub, monkeypatch, TEN, on=on)
        names = [f"M{i:02d}.NS" for i in range(12)] + ["S00.NS"]
        for t in names:
            swing = t.startswith("S")
            _hold(e, ticker=t, last_close=93.0 if swing else 99.0, **({"mode": "swing"} if swing else {}))
            e._frames[t] = e._frames[t].iloc[:-1]
            e._live[t] = 97.0 if swing else (94.0 if t in ("M10.NS", "M11.NS") else 99.0)
        asked = []

        def net(tickers, period="1mo"):                      # only the Swing name's bar can be fetched
            asked.append(list(tickers))
            return {t: _frame(93.0) for t in tickers if t.startswith("S")}
        monkeypatch.setattr("trading.engine.fetch_daily_network", net)
        e.refresh()
        e.refresh()
        return [(t.ticker, t.reason) for t in e.portfolio.trades], asked
    sold, asked = run("off", False)
    # the switch off: the two names under their stop are sold at once; 11 names, 10 a pass
    assert sold[:2] == [("M10.NS", "STOP_LOSS"), ("M11.NS", "STOP_LOSS")]
    assert "S00.NS" not in asked[0] and asked[1][0] == "S00.NS" and sold[2:] == [("S00.NS", "STOP_OVERDUE")]
    sold, asked = run("on", True)
    assert asked[0][:2] == ["M10.NS", "M11.NS"]              # covered and under their stop: first, once
    assert sold[:2] == [("M10.NS", "STOP_LOSS"), ("M11.NS", "STOP_LOSS")]    # close not read: the plain stop
    # then the names not yet asked, the Swing holding among them: sold at the same pass as with the switch off
    assert asked[1][:3] == ["M08.NS", "M09.NS", "S00.NS"] and sold[2:] == [("S00.NS", "STOP_OVERDUE")]


def test_on_more_holdings_under_their_stop_than_one_fetch_reaches_keep_the_plain_stop(tmp_path, monkeypatch):
    """The stated limit: beyond ten missing bars at or under their stop, the
    rest are "close not read" this pass and their stop acts as before."""
    e, names, asked = _missing_bars(tmp_path, monkeypatch, True, under=tuple(f"H{i:02d}.NS" for i in range(12)))
    e.refresh()
    assert sorted(t.ticker for t in e.portfolio.trades) == names[10:]
    assert all(t.reason == "STOP_LOSS" for t in e.portfolio.trades)
    assert sorted(e.portfolio.positions) == names[:10]


def _closed_market(tmp_path, monkeypatch, now, drop_monday):
    e = _engine(tmp_path, monkeypatch, now)
    monkeypatch.setattr(e, "_trading_allowed", lambda now=None: False)
    pos = _hold(e)                                           # Monday closed 99
    if drop_monday:
        e._frames["A.NS"] = e._frames["A.NS"].iloc[:-1]
    e._live["A.NS"] = 94.0
    return e, pos


@pytest.mark.parametrize("now,drop_monday", [
    (at(15, 40), True),                                              # after the close, Monday's bar missing
    (datetime(2026, 12, 9, 8, 0, tzinfo=IST), False),                # Wednesday before the top-up: Tuesday's bar not stored yet
    (datetime(2026, 12, 12, 11, 0, tzinfo=IST), False),              # a Saturday
])
def test_on_out_of_session_an_unread_close_is_not_called_a_stop_sale_that_is_due(tmp_path, monkeypatch, now, drop_monday):
    """Review 2: a pass that cannot sell fetches no bar, so before the top-up
    and at weekends every covered holding read as "close not read" and got the
    old "STOP_LOSS is due ... next in-session pass" line, which the next
    session's close may not bear out."""
    e, pos = _closed_market(tmp_path, monkeypatch, now, drop_monday)
    e.refresh()
    assert not _lines(e, "EXIT_DUE_MARKET_CLOSED") and not _sold(e)
    held = _held(e)[-1]
    assert held["why"] == "under_stop_market_closed_the_close_decides"
    assert held["evidence"]["stop_on_close"]["rule"] == "out_of_session"
    assert e._stop_on_close_view(pos, e.cfg, _utc(now))[1]["rule"] == "out_of_session"     # the page's reading
    assert "its stop acts at that check as before" in _lines(e, "HOLD")[-1]["why"]         # the clause the rule can keep
    # under the hard stop the sale IS due at the first check, as before
    e._live["A.NS"] = 89.0
    e.refresh()
    assert _lines(e, "EXIT_DUE_MARKET_CLOSED")[-1]["rule"] == "STOP_LOSS"


def test_the_engine_notes_which_stops_a_close_check_judged(tmp_path, monkeypatch):
    e = _engine(tmp_path / "a", monkeypatch, CLOSE_CHECK)
    _hold(e)
    _hold(e, ticker="B.NS")
    _hold(e, ticker="S.NS", mode="swing")                    # not covered: never counted
    assert e.close_check_state() == {"judged": 0, "left": ["A.NS", "B.NS"]}
    e._live.update({"B.NS": 96.0, "S.NS": 96.0})             # A.NS has no price at 15:20
    e.refresh()
    assert e.close_check_state() == {"judged": 1, "left": ["A.NS"]}
    e._live["A.NS"] = 94.0                                   # its price is back: judged, and sold
    e.refresh()
    assert _sold(e)[-1].ticker == "A.NS" and e.close_check_state() == {"judged": 2, "left": []}
    # a screen that asks is not a check
    e2 = _engine(tmp_path / "b", monkeypatch, CLOSE_CHECK)
    pos = _hold(e2)
    assert e2._stop_on_close_view(pos, e2.cfg, _utc(CLOSE_CHECK))[1]["rule"] == "close_check"
    assert e2.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    # a check in the day (not in the window) is not the close check
    e3 = _engine(tmp_path / "c", monkeypatch, TEN)
    _hold(e3)
    e3._live["A.NS"] = 96.0
    e3.refresh()
    assert e3.close_check_state() == {"judged": 0, "left": ["A.NS"]}


def test_the_close_check_note_is_of_one_day_and_empty_with_the_switch_off(tmp_path, monkeypatch):
    e = _engine(tmp_path / "on", monkeypatch, CLOSE_CHECK)
    _hold(e)
    e._live["A.NS"] = 96.0
    e.refresh()
    assert e.close_check_state() == {"judged": 1, "left": []}
    tomorrow = _utc(CLOSE_CHECK) + timedelta(days=1)
    assert e.close_check_state(tomorrow) == {"judged": 0, "left": ["A.NS"]}
    off = _engine(tmp_path / "off", monkeypatch, CLOSE_CHECK, on=False)
    _hold(off)
    off._live["A.NS"] = 96.0
    off.refresh()
    assert off.close_check_state() == {"judged": 0, "left": []} and not hasattr(off, "_close_check_judged")


def test_a_pass_with_no_quotes_judges_no_stop_in_the_close_check(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK)
    _hold(e)
    e.refresh()                                              # no live quote at all
    assert [r for r in e.portfolio.decision_journal if r.get("action") == "DATA_STALE"]
    assert e.close_check_state() == {"judged": 0, "left": ["A.NS"]}


def test_on_no_add_is_bought_under_the_stop_even_when_the_loop_could_not_price_the_holding(tmp_path, monkeypatch):
    """Review 2: the add loop fetches a price of its own. A holding the main
    loop skipped for want of a fresh price was added to under its stop."""
    def run(sub, on):
        e = _engine(tmp_path / sub, monkeypatch, TEN, on=on)
        e.cfg.pyramid_enabled = True
        pos = _hold(e, stop_price=115.0, peak_price=121.0, last_close=119.0, target_price=140.0)
        e._live["A.NS"] = 114.0
        real, calls = e._fresh_fill_price, [0]

        def flaky(ticker, prices, *, also=()):
            calls[0] += 1
            return None if calls[0] == 1 else real(ticker, prices, also=also)   # the loop's own fetch fails
        monkeypatch.setattr(e, "_fresh_fill_price", flaky)
        e.refresh()
        return e, pos, calls[0]
    e, pos, calls = run("on", True)
    assert calls >= 2 and pos.qty == 100 and not _lines(e, "PYRAMID_ADD") and not _sold(e)
    e, pos, calls = run("off", False)
    assert _sold(e)[-1].reason == "STOP_LOSS" and not _lines(e, "PYRAMID_ADD")


def test_an_add_above_the_stop_and_an_add_for_another_segment_are_not_touched(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    pos = _hold(e, stop_price=115.0, peak_price=121.0, last_close=119.0, target_price=140.0)
    assert e._under_covered_stop(pos, 114.0) is True and e._under_covered_stop(pos, 115.0) is True
    assert e._under_covered_stop(pos, 115.01) is False
    swing = _pos(now=TEN, ticker="S.NS", mode="swing", stop_price=115.0)
    assert e._under_covered_stop(swing, 100.0) is False      # the rule does not cover it
    e.cfg.stop_on_close_enabled = False
    assert e._under_covered_stop(pos, 100.0) is False        # the switch off: nothing changes
    assert e._under_covered_stop(pos, "x") is False          # never raises


# ============================================== review of 24 Dec (round 3)

def test_on_a_close_under_the_stop_is_sold_on_a_fresh_price_when_the_first_one_has_expired(tmp_path, monkeypatch):
    """Review 3: Monday's close WAS read and was under the stop. With a
    delayed quote that expires in the history load, row S5's own sale waited
    for the slow loop, which could not price it: kept at every check until
    15:20. The second stop check judges it on its plain stop, as with the
    switch off."""
    e, fetched = _delayed(tmp_path / "on", monkeypatch, True, slow_seconds=240, drop_monday=False)
    e.refresh()
    t = _sold(e)[-1]
    assert t.reason == "STOP_LOSS" and "A.NS" not in e.portfolio.positions
    rec = t.trade_evidence["exit"]["stop_on_close"]
    assert (rec["rule"], rec["why"], rec["sold_by"]) == ("plain_stop", "last_close_under_stop", "plain_stop")
    assert t.trade_evidence["exit"]["stop_checked_after_stop_watch_read"] is True
    assert len(fetched) == 2 and len(_lines(e, "STOP_OVERDUE")) == 1
    e, fetched = _delayed(tmp_path / "off", monkeypatch, False, slow_seconds=240, drop_monday=False)
    e.refresh()
    assert _sold(e)[-1].reason == "STOP_LOSS" and len(fetched) == 1


def test_on_a_failed_read_is_judged_on_a_fresh_price_too(tmp_path, monkeypatch):
    """Review 3: the stop-watch read itself fails, so no name was handed to
    the second stop check and a holding with an expired delayed quote was
    kept under its stop."""
    def run(sub, on):
        e, fetched = _delayed(tmp_path / sub, monkeypatch, on, slow_seconds=240, drop_monday=False)

        def broken(*a, **k):
            raise RuntimeError("corporate-action read failed")
        monkeypatch.setattr(e, "_ca_due_not_applied", broken)
        e.refresh()
        return e, fetched
    e, fetched = run("on", True)
    t = _sold(e)[-1]
    assert t.reason == "STOP_LOSS" and len(fetched) == 2
    assert e._stop_close_pass is None
    assert t.trade_evidence["exit"]["stop_on_close"]["why"] == "last_close_not_judged"
    e, fetched = run("off", False)
    assert _sold(e)[-1].reason == "STOP_LOSS"


def test_the_second_stop_check_takes_no_holding_the_rule_says_to_keep(tmp_path, monkeypatch):
    """Monday closed above the stop and was read: under its stop in the day
    the holding waits, and the second check has no name."""
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)                                                 # Monday closed 99
    _hold(e, ticker="S.NS", mode="swing", last_close=99.0)   # not covered: never its business
    e._live.update({"A.NS": 94.0, "S.NS": 99.0})
    took = []
    real = e._stop_sweep
    monkeypatch.setattr(e, "_stop_sweep", lambda prices, only=None, judged_by="sweep", context=None:
                        took.append((only, judged_by)) or real(prices, only=only, judged_by=judged_by, context=context))
    e.refresh()
    assert took == [(None, "sweep")] and "A.NS" in e.portfolio.positions       # the early check only
    assert e._second_stop_check({}, {}, None, None) == []
    # the switch off: no name, whatever a reading says
    off = _engine(tmp_path / "off", monkeypatch, TEN, on=False)
    _hold(off)
    off._stop_close_pass = {"session": MON, "plain": {"A.NS": "last_close_not_judged"}}
    assert off._second_stop_check({"A.NS": 90.0}, {}, None, None) == []
    off._stop_close_pass = None                              # nor with a failed read
    assert off._second_stop_check({"A.NS": 90.0}, {}, None, None) == []
    assert "A.NS" in off.portfolio.positions


def test_a_stop_sale_that_was_refused_in_the_close_check_is_not_a_stop_that_was_judged(tmp_path, monkeypatch):
    """Review 3: the holding was noted as judged when its view was asked for,
    before the sale was booked. A refused sale (an old price) then left it in
    the book under its stop while both late looks stood down."""
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK)
    _hold(e)
    e._live["A.NS"] = 94.0

    def refused(*a, **k):
        raise ValueError("quote_stale_at_booking")
    real = e._close
    monkeypatch.setattr(e, "_close", refused)
    e.refresh()
    assert "A.NS" in e.portfolio.positions
    assert e.close_check_state() == {"judged": 0, "left": ["A.NS"]}           # still owed to a late look
    monkeypatch.setattr(e, "_close", real)
    e.refresh()
    assert _sold(e)[-1].reason == "STOP_LOSS" and e.close_check_state() == {"judged": 1, "left": []}


def test_a_price_above_the_stop_in_the_close_check_is_a_stop_that_was_judged(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK)
    _hold(e)
    _hold(e, ticker="B.NS")
    e._live["A.NS"] = 96.0                                   # B.NS has no price
    assert e.close_check_state() == {"judged": 0, "left": ["A.NS", "B.NS"]}
    e.refresh()
    assert not e.portfolio.trades and e.close_check_state() == {"judged": 1, "left": ["B.NS"]}
    # in the day (not the window) nothing is noted
    e2 = _engine(tmp_path / "b", monkeypatch, TEN)
    _hold(e2)
    e2._live["A.NS"] = 96.0
    e2.refresh()
    assert not hasattr(e2, "_close_check_judged")


def test_the_words_for_a_close_that_decided_and_for_one_that_was_not_read():
    under = dict(stop=95.0, hard_stop=90.0, rule="plain_stop", why="last_close_under_stop", close_check_from="15:15")
    assert "closed at or under this holding's stop of that day" in soc.words(under)
    assert "it is due for sale at this check" in soc.words(under) and "₹" not in soc.words(under)
    unread = dict(under, why="last_close_not_judged")
    for cause in ("no price bar for that day", "a split or bonus not yet applied",
                  "no record of its stop then", "a failed read"):
        assert cause in soc.words(unread)


# ============================================== review of 24 Dec (round 4)

def test_a_close_that_decided_is_read_from_the_holding_s_own_record(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    pos = _hold(e)
    now = _utc(TEN)
    assert e._close_decided(pos, e.cfg, now) is False
    _mark(pos)
    assert e._close_decided(pos, e.cfg, now) is True
    _mark(pos, day=date(2026, 12, 4))                         # a mark of an older session
    assert e._close_decided(pos, e.cfg, now) is False
    _mark(pos, close=94.0)
    pos.stop_price = 93.0                                    # the stop lowered under that close since
    assert e._close_decided(pos, e.cfg, now) is False
    pos.stop_price = 95.0
    again = _hold(e, ticker="B.NS", entry_date=_utc(TEN) - timedelta(minutes=30))    # bought after that close
    assert e._close_decided(_mark(again), e.cfg, now) is False
    pos.trade_evidence = "broken"
    assert e._close_decided(pos, e.cfg, now) is False        # never raises
    # the switch off: the mark changes nothing about the view
    e.cfg.stop_on_close_enabled = False
    _mark(_hold(e, ticker="C.NS"))
    assert e._stop_on_close_view(e.portfolio.positions["C.NS"], e.cfg, now, judged_by="sweep")[1] is None


def test_on_a_decided_close_is_sold_by_the_early_check_from_the_next_pass_on(tmp_path, monkeypatch):
    """Review 4: Monday closed under the stop; the quotes are delayed and the
    re-fetch of the pass that learns of it brings nothing. That pass keeps the
    holding (stated); the next pass's EARLY check sells it on its valid quote,
    as with the switch off. A name sold and bought again is a new holding."""
    e, fetched = _delayed(tmp_path / "on", monkeypatch, True, slow_seconds=240, drop_monday=False)
    e._quotes_ok = lambda call: call == 1                    # every re-fetch of the first pass fails
    e.refresh()
    later = _utc(TEN) + timedelta(seconds=240)               # the engine's clock after the slow load
    assert "A.NS" in e.portfolio.positions and len(_lines(e, "STOP_OVERDUE")) == 1
    e._quotes_ok = lambda call: True
    took = []
    real = e._stop_sweep
    monkeypatch.setattr(e, "_stop_sweep", lambda prices, only=None, judged_by="sweep", context=None:
                        took.append((judged_by, list(real(prices, only=only, judged_by=judged_by, context=context)[0])))
                        or (took[-1][1], []))
    e.refresh()
    assert took[0] == ("sweep", ["A.NS"])                    # the early check, before any history load
    t = _sold(e)[-1]
    assert t.reason == "STOP_LOSS" and t.trade_evidence["exit"]["stop_on_close"]["why"] == "last_close_under_stop"
    # bought again after that close: no mark, so it waits under its stop
    again = _hold(e, entry_date=later - timedelta(minutes=2), stop_price=91.2, last_close=93.0)
    assert e._stop_on_close_view(again, e.cfg, later, judged_by="sweep")[1]["rule"] == "in_day"
    assert e._stop_on_close_view(again, e.cfg, later, judged_by="page")[1]["rule"] == "in_day"


def test_the_screens_reading_does_not_follow_a_name_to_a_holding_bought_after_it(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    pos = _hold(e)
    now = _utc(TEN)
    taken = now.replace(tzinfo=timezone.utc) - timedelta(minutes=30)
    e._stop_close_page = {"session": MON, "plain": {"A.NS": "last_close_not_judged"}, "at": taken, "on": True}
    assert e._stop_on_close_view(pos, e.cfg, now, judged_by="page")[1]["rule"] == "plain_stop"
    again = _hold(e, entry_date=now - timedelta(minutes=5))  # sold and bought again since that reading
    assert e._stop_on_close_view(again, e.cfg, now, judged_by="page")[1]["rule"] == "in_day"


def _refuse_sales(e, monkeypatch, times=None):
    """Every sale (or the first `times`) is refused for an old price."""
    real, calls = e._close, [0]

    def close(*a, **k):
        calls[0] += 1
        if times is None or calls[0] <= times:
            raise ValueError("quote_stale_at_booking")
        return real(*a, **k)
    monkeypatch.setattr(e, "_close", close)
    return calls


def test_a_due_sale_that_is_not_booked_is_never_a_stop_that_was_judged(tmp_path, monkeypatch):
    """Review 4: (a) the close had decided and the price is back above the
    stop: the stop read "above" and was noted, then the STOP_OVERDUE sale was
    refused; (b) the early check noted it at 96, the loop's fresh price was 94
    and that sale was refused. Both stood as judged and the late looks stood
    down."""
    e = _engine(tmp_path / "a", monkeypatch, CLOSE_CHECK)
    _hold(e, last_close=94.0)                                # Monday closed under the stop
    e._live["A.NS"] = 96.0
    _refuse_sales(e, monkeypatch)
    e.refresh()
    assert "A.NS" in e.portfolio.positions and e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    monkeypatch.undo()
    e = _engine(tmp_path / "b", monkeypatch, CLOSE_CHECK)
    _hold(e)
    e._live["A.NS"] = 96.0
    monkeypatch.setattr(e, "_fresh_fill_price", lambda ticker, prices, *, also=(): 94.0)    # the loop's fresh price
    _refuse_sales(e, monkeypatch)
    noted = []
    real = e._note_close_check
    monkeypatch.setattr(e, "_note_close_check", lambda t, c, info: noted.append(t) or real(t, c, info))
    e.refresh()
    assert noted == ["A.NS"]                                 # the early check did note it at 96
    assert "A.NS" in e.portfolio.positions and e.close_check_state() == {"judged": 0, "left": ["A.NS"]}


def test_a_stop_sale_the_main_loop_books_in_the_close_check_is_a_stop_that_was_judged(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK)
    _hold(e)
    _hold(e, ticker="B.NS")                                  # no price: left
    e._live["A.NS"] = 94.0
    _refuse_sales(e, monkeypatch, times=1)                   # the early check's sale is refused, the loop's is booked
    e.refresh()
    assert _sold(e)[-1].reason == "STOP_LOSS"
    assert "stop_checked_before_rescoring" not in _sold(e)[-1].trade_evidence["exit"]      # by the main loop
    assert e.close_check_state() == {"judged": 1, "left": ["B.NS"]}


def test_an_old_real_time_price_above_the_stop_judges_nothing(tmp_path, monkeypatch):
    """Review 4: a real-time price stays "executable" at any age, but a sale
    needs it at most 60 s old. The stop check noted "above the stop" on a
    4-minute-old price."""
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK)
    _hold(e)
    now = _utc(CLOSE_CHECK).replace(tzinfo=timezone.utc)

    def batch(age):
        return qe.QuoteBatch({"A.NS": 96.0}, evidence={"A.NS": qe.make(96.0, "upstox", received=now - timedelta(seconds=age))})
    assert e._stop_sweep(batch(240))[0] == [] and e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    assert e._stop_sweep(batch(5))[0] == [] and e.close_check_state() == {"judged": 1, "left": []}


def test_the_close_check_note_starts_again_each_day(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK)
    _hold(e)
    e._live["A.NS"] = 96.0
    e._close_check_judged = {"day": date(2026, 12, 7), "tickers": {"A.NS", "GONE.NS"}}     # yesterday's
    assert e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    e.refresh()
    assert e._close_check_judged == {"day": date(2026, 12, 8), "tickers": {"A.NS"}}
    e._unnote_close_check("A.NS")
    e._unnote_close_check("NEVER.NS")                        # never raises
    assert e.close_check_state() == {"judged": 0, "left": ["A.NS"]}


def test_a_name_whose_own_close_check_failed_keeps_its_plain_stop(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)
    _hold(e, ticker="B.NS")
    e._live.update({"A.NS": 94.0, "B.NS": 94.0})
    real = sw.overdue

    def overdue(pos, frame, now, cfg, *a, **k):
        if pos.ticker == "A.NS":
            raise RuntimeError("bad bar")
        return real(pos, frame, now, cfg, *a, **k)
    monkeypatch.setattr("trading.engine.sw.overdue", overdue)
    e.refresh()
    assert _reading(e)["plain"] == {"A.NS": "last_close_not_judged"}
    assert _sold(e)[-1].reason == "STOP_LOSS" and "B.NS" in e.portfolio.positions


def test_the_second_stop_check_fetches_nothing_once_no_sale_can_be_booked(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)
    e._stop_close_pass = None                                # a failed read: every covered holding is its business
    asked = []
    monkeypatch.setattr(e, "_refetch_quotes", lambda names, prices: asked.append(list(names)))
    assert e._second_stop_check(qe.QuoteBatch({}, evidence={}), {}, None, None) == [] and asked == [["A.NS"]]
    monkeypatch.setattr(e, "_trading_allowed", lambda now=None: False)
    assert e._second_stop_check(qe.QuoteBatch({}, evidence={}), {}, None, None) == [] and len(asked) == 1


def test_the_bar_fetch_order_over_two_passes_when_no_sale_is_booked(tmp_path, monkeypatch):
    """Fewest tries first, so nobody is asked for ever; and only a COVERED
    holding under its stop is put first among names asked equally often."""
    e = _engine(tmp_path, monkeypatch, TEN)
    names = [f"H{i:02d}.NS" for i in range(14)]
    for t in names:
        _hold(e, ticker=t, last_close=99.0, **({"mode": "swing"} if t == "H12.NS" else {}))
        e._frames[t] = e._frames[t].iloc[:-1]
        e._live[t] = 94.0 if t in ("H12.NS", "H13.NS") else 99.0     # a Swing and a Momentum holding under their stop
    asked = []
    monkeypatch.setattr("trading.engine.fetch_daily_network", lambda tickers, period="1mo": asked.append(list(tickers)) or {})
    _refuse_sales(e, monkeypatch)                            # nothing leaves the book
    e.refresh()
    e.refresh()
    assert sorted(e.portfolio.positions) == names
    assert asked[0] == ["H13.NS"] + names[:9]                # the Swing holding under its stop is not moved up
    assert asked[1] == ["H09.NS", "H10.NS", "H11.NS", "H12.NS", "H13.NS"] + names[:5]


# ============================================== review of 24 Dec (round 5)

def test_a_sale_that_is_due_and_left_for_want_of_a_price_is_not_a_stop_that_was_judged(tmp_path, monkeypatch):
    """Review 5: the early check noted "above the stop" at 96 although the last
    close had decided the sale; the exit loop then found no fresh price and
    left the holding before its note was taken back. Both late looks stood
    down. Three ways into that state."""
    def no_fresh(e, then=None):
        def fresh(ticker, prices, *, also=()):               # the exit loop's own re-fetch brings nothing
            if then is not None:
                then()
            return None
        monkeypatch.setattr(e, "_fresh_fill_price", fresh)
    # (A) Monday closed 93 under the stop; a real-time 96 at 15:20; the loop's re-fetch brings nothing
    e = _engine(tmp_path / "a", monkeypatch, CLOSE_CHECK)
    _hold(e, last_close=93.0)
    e._live["A.NS"] = 96.0
    no_fresh(e)
    e.refresh()
    assert "A.NS" in e.portfolio.positions and len(_lines(e, "STOP_OVERDUE")) == 1
    assert e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    # (B) noted at 96 against a stop of 95; the stop is raised to 97 in the same pass; no fresh price
    e = _engine(tmp_path / "b", monkeypatch, CLOSE_CHECK)
    pos = _hold(e)
    e._live["A.NS"] = 96.0
    no_fresh(e, then=lambda: setattr(pos, "stop_price", 97.0))
    e.refresh()
    assert pos.stop_price == 97.0 and e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    # a holding ABOVE its stop with nothing flagged keeps the early check's note (no late look for it)
    e = _engine(tmp_path / "ok", monkeypatch, CLOSE_CHECK)
    _hold(e)
    e._live["A.NS"] = 96.0
    no_fresh(e)
    e.refresh()
    assert e.close_check_state() == {"judged": 1, "left": []}


def test_a_decided_close_is_not_judged_by_a_price_above_the_stop(tmp_path, monkeypatch):
    """(C) the holding carries row S5's mark, this pass's stop-watch read
    fails (so the sale cannot be raised), and the price is a fresh 96."""
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK)
    _mark(_hold(e, last_close=94.0))

    def broken(*a, **k):
        raise RuntimeError("corporate-action read failed")
    monkeypatch.setattr(e, "_ca_due_not_applied", broken)
    e._live["A.NS"] = 96.0
    e.refresh()
    assert "A.NS" in e.portfolio.positions and e._stop_close_pass is None
    assert e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    # without the mark the same pass judges it (a failed read alone leaves the plain stop, above which it is)
    e2 = _engine(tmp_path / "plain", monkeypatch, CLOSE_CHECK)
    _hold(e2)
    monkeypatch.setattr(e2, "_ca_due_not_applied", broken)
    e2._live["A.NS"] = 96.0
    e2.refresh()
    assert e2.close_check_state() == {"judged": 1, "left": []}


def test_the_exit_loop_notes_a_stop_the_early_check_could_not_judge(tmp_path, monkeypatch):
    """The early check saw a real-time price older than 60 seconds (it judges
    nothing); the loop fetched a fresh one, found nothing due and notes it."""
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK)
    _hold(e)
    now = _utc(CLOSE_CHECK).replace(tzinfo=timezone.utc)
    monkeypatch.setattr("trading.engine.routed_fetch_quotes", lambda tickers, upstox_client=None: qe.QuoteBatch(
        {"A.NS": 96.0}, evidence={"A.NS": qe.make(96.0, "upstox", received=now - timedelta(seconds=70))}))
    by_sweep = []
    real = e._stop_sweep
    monkeypatch.setattr(e, "_stop_sweep", lambda prices, only=None, judged_by="sweep", context=None:
                        by_sweep.append(e.close_check_state()["judged"]) or real(prices, only=only, judged_by=judged_by, context=context))
    monkeypatch.setattr(e, "_fresh_fill_price", lambda ticker, prices, *, also=(): 96.0)
    e.refresh()
    assert by_sweep == [0] and e.close_check_state() == {"judged": 1, "left": []}


def test_a_split_that_is_due_leaves_the_close_unjudged(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, TEN)
    _hold(e)
    _hold(e, ticker="B.NS")
    e._live.update({"A.NS": 96.0, "B.NS": 96.0})
    seen = []

    def due(tickers, day):
        seen.append(sorted(tickers))
        return {"A.NS"} if "B.NS" in tickers else set()      # only the stop-watch read asks for the whole book
    monkeypatch.setattr(e, "_ca_due_not_applied", due)
    e.refresh()
    assert ["A.NS", "B.NS"] in seen and _reading(e)["plain"] == {"A.NS": "last_close_not_judged"}


def test_the_screens_are_told_when_no_check_has_read_the_last_close_yet(tmp_path, monkeypatch):
    """Review 5: from 09:15 until the day's first check (and after a restart)
    the screens said "judged at 15:20" for a holding that check then sold."""
    e = _engine(tmp_path, monkeypatch, TEN)
    pos = _hold(e, last_close=94.0)                          # Monday closed under the stop
    now = _utc(TEN)
    info = lambda by: e._stop_on_close_view(pos, e.cfg, now, judged_by=by)[1]
    assert info("page")["rule"] == "in_day" and info("page")["last_close_unread_yet"] is True
    assert "last_close_unread_yet" not in info("sweep") and "last_close_unread_yet" not in info("pass")
    e._stop_close_page = {"session": date(2026, 12, 4), "plain": {}, "on": True}     # a reading of an older session
    assert info("page")["last_close_unread_yet"] is True
    e._live["A.NS"] = 96.0
    e.refresh()                                              # the first check reads it: the close decided
    assert _sold(e)[-1].reason == "STOP_OVERDUE"
    again = _hold(e, ticker="B.NS")
    assert "last_close_unread_yet" not in e._stop_on_close_view(again, e.cfg, now, judged_by="page")[1]
    monkeypatch.setattr(e, "_trading_allowed", lambda now=None: False)
    e._stop_close_page = None
    assert "last_close_unread_yet" not in e._stop_on_close_view(again, e.cfg, now, judged_by="page")[1]


def test_each_way_the_exit_loop_leaves_a_holding_for_want_of_a_price_takes_a_due_note_back(tmp_path, monkeypatch):
    """No close has decided anything here (Monday closed at 99). At 15:20 the
    price is a delayed 96, so the early check notes the holding; then its stop
    is raised to 97 (as the danger layer does) and the loop has no price a
    sale may use: the note is taken back on the price the loop did see."""
    def raised(e):
        e._frames["A.NS"] = _frame(99.0)
        pos = e.portfolio.positions["A.NS"]
        real = e._stop_overdue_flags

        def flags(*a, **k):                                   # after the early check, before the loop
            pos.stop_price = 97.0
            return real(*a, **k)
        monkeypatch.setattr(e, "_stop_overdue_flags", flags)
        return pos
    # the quote dies in the history load and no re-fetch brings one (the loop's first exit)
    e, fetched = _delayed(tmp_path / "first", monkeypatch, True, slow_seconds=240, drop_monday=False,
                          now=CLOSE_CHECK, price=96.0)
    raised(e)
    e._quotes_ok = lambda call: call == 1
    e.refresh()
    assert [r["evidence"]["reason"] for r in _lines(e, "EXIT_DECISION")][-1] == "quote_unavailable_or_non_executable"
    assert not _lines(e, "STOP_OVERDUE") and e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    # the quote is still good when the loop starts and dies while it re-scores (its third exit)
    e, fetched = _delayed(tmp_path / "third", monkeypatch, True, slow_seconds=0, drop_monday=False,
                          now=CLOSE_CHECK, price=96.0)
    raised(e)

    def fresh_then_slow(ticker, prices, *, also=()):
        e._test_clock[0] = e._test_clock[0] + timedelta(seconds=300)
        return 96.0
    monkeypatch.setattr(e, "_fresh_fill_price", fresh_then_slow)
    e.refresh()
    assert [r["evidence"]["reason"] for r in _lines(e, "EXIT_DECISION")][-1] == "quote_expired_during_rescoring"
    assert e.close_check_state() == {"judged": 0, "left": ["A.NS"]}


def test_off_nothing_about_a_decided_close_or_a_close_check_note_is_even_asked(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK, on=False)
    _mark(_hold(e, last_close=99.0))
    _hold(e, ticker="B.NS")
    e._live.update({"A.NS": 96.0, "B.NS": 96.0})
    asked = []
    monkeypatch.setattr(e, "_close_decided", lambda *a, **k: asked.append("decided") or False)
    real = e._note_close_check
    monkeypatch.setattr(e, "_note_close_check", lambda t, c, info: asked.append(("note", info)) or real(t, c, info))
    e.refresh()
    assert "decided" not in asked and all(info is None for _, info in asked)
    assert not hasattr(e, "_close_check_judged") and e.close_check_state() == {"judged": 0, "left": []}


# ============================================== review of 24 Dec (round 6)

def test_a_stop_hit_takes_an_earlier_note_back_even_when_the_pass_then_breaks_off(tmp_path, monkeypatch):
    """Review 6: a first check in the window noted the holding above its stop;
    the next found it under the stop, the sale was refused and the pass broke
    off before the exit loop. The old note stood and no late look came."""
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK)
    _hold(e)
    e._live["A.NS"] = 96.0
    e.refresh()
    assert e.close_check_state() == {"judged": 1, "left": []}
    e._live["A.NS"] = 94.0
    trouble = {"on": True}
    real_close, real_flags = e._close, e._stop_overdue_flags

    def close(*a, **k):
        if trouble["on"]:
            raise ValueError("quote_stale_at_booking")
        return real_close(*a, **k)

    def flags(*a, **k):
        if trouble["on"]:
            raise RuntimeError("the pass broke off after the early stop check")
        return real_flags(*a, **k)
    monkeypatch.setattr(e, "_close", close)
    monkeypatch.setattr(e, "_stop_overdue_flags", flags)
    with pytest.raises(RuntimeError):
        e.refresh()
    assert "A.NS" in e.portfolio.positions and e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    trouble["on"] = False
    e.refresh()                                              # what a late look then does
    assert _sold(e)[-1].reason == "STOP_LOSS" and e.close_check_state() == {"judged": 1, "left": []}


def test_a_close_that_decided_is_never_a_judged_stop_by_whatever_route_it_was_noted(tmp_path, monkeypatch):
    """Review 6: noted above the stop while Monday's bar was missing; the next
    check had the bar (93, under the stop) but no quote at all, so row S5
    marked the holding and the pass ended there. The old note stood."""
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK)
    _hold(e, last_close=93.0)
    monday = e._frames["A.NS"]
    e._frames["A.NS"] = monday.iloc[:-1]                     # Monday's bar is not there yet
    e._live["A.NS"] = 96.0
    e.refresh()
    assert "A.NS" in e.portfolio.positions and e.close_check_state() == {"judged": 1, "left": []}
    e._frames["A.NS"] = monday
    e._live.clear()                                          # no quote at all at the next check
    e.refresh()
    assert len(_lines(e, "STOP_OVERDUE")) == 1
    assert [r for r in e.portfolio.decision_journal if r.get("action") == "DATA_STALE"]
    assert e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    e._live["A.NS"] = 96.0                                   # quotes are back, above the stop
    e.refresh()
    assert _sold(e)[-1].reason == "STOP_OVERDUE" and e.close_check_state() == {"judged": 1, "left": []}
    # a mark of an older session decides nothing now; Monday's does
    e2 = _engine(tmp_path / "old", monkeypatch, CLOSE_CHECK)
    pos = _hold(e2)
    _hold(e2, ticker="B.NS")
    e2._live.update({"A.NS": 96.0, "B.NS": 96.0})
    e2.refresh()
    assert e2.close_check_state() == {"judged": 2, "left": []}
    _mark(pos, day=date(2026, 12, 4))
    assert e2.close_check_state() == {"judged": 2, "left": []}
    _mark(pos)
    assert e2.close_check_state() == {"judged": 1, "left": ["A.NS"]}


def test_a_price_under_the_stop_that_no_sale_may_use_takes_the_note_back(tmp_path, monkeypatch):
    """Review 6. Monday closed at 99, so no close has decided anything."""
    # a first check notes the holding at 96; in the next its only quote is an expired candle at 94
    e = _engine(tmp_path / "expired", monkeypatch, CLOSE_CHECK)
    _hold(e)
    e._live["A.NS"] = 96.0
    e.refresh()
    assert e.close_check_state() == {"judged": 1, "left": []}
    got = _utc(CLOSE_CHECK).replace(tzinfo=timezone.utc)
    old = (got - timedelta(minutes=20)).astimezone(IST).replace(second=0, microsecond=0).isoformat()
    monkeypatch.setattr("trading.engine.routed_fetch_quotes", lambda tickers, upstox_client=None: qe.QuoteBatch(
        {"A.NS": 94.0}, evidence={"A.NS": qe.make(94.0, "upstox_1min_delayed", got, old, "1m")}))
    e.refresh()
    assert [r["evidence"]["reason"] for r in _lines(e, "EXIT_DECISION")][-1] == "quote_unavailable_or_non_executable"
    assert "A.NS" in e.portfolio.positions and e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    # noted at a fresh 96; the loop's re-fetch brings 94 on a quote no sale may use
    e = _engine(tmp_path / "refetch", monkeypatch, CLOSE_CHECK)
    _hold(e)
    e._live["A.NS"] = 96.0

    def fresh(ticker, prices, *, also=()):
        prices[ticker] = 94.0
        return None
    monkeypatch.setattr(e, "_fresh_fill_price", fresh)
    e.refresh()
    assert [r["evidence"]["reason"] for r in _lines(e, "EXIT_DECISION")][-1] == "quote_older_than_60s_no_fresh_price"
    assert e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    # the same re-fetch with nothing under the stop leaves the early check's note
    e = _engine(tmp_path / "above", monkeypatch, CLOSE_CHECK)
    _hold(e)
    e._live["A.NS"] = 96.0
    monkeypatch.setattr(e, "_fresh_fill_price", lambda ticker, prices, *, also=(): None)
    e.refresh()
    assert e.close_check_state() == {"judged": 1, "left": []}
    # noted at 96, the stop then raised to 97; the re-fetch leaves an unusable 98 (it can be an older candle
    # than the 96): the price the holding came with is under its stop, so the note does not stand
    e = _engine(tmp_path / "either", monkeypatch, CLOSE_CHECK)
    pos = _hold(e)
    e._live["A.NS"] = 96.0

    def raised_then_98(ticker, prices, *, also=()):
        pos.stop_price = 97.0
        prices[ticker] = 98.0
        return None
    monkeypatch.setattr(e, "_fresh_fill_price", raised_then_98)
    e.refresh()
    assert "A.NS" in e.portfolio.positions and e.close_check_state() == {"judged": 0, "left": ["A.NS"]}


def test_the_not_read_yet_flag_is_only_for_a_holding_that_was_in_the_book_at_that_close(tmp_path, monkeypatch):
    """Review 6: a holding bought after the last close has nothing to judge,
    and a reading taken while the switch was off names no holding."""
    e = _engine(tmp_path, monkeypatch, TEN)
    old = _hold(e)                                           # bought ten days ago
    new = _hold(e, ticker="B.NS", entry_date=_utc(at(9, 40)))  # bought today
    now = _utc(TEN)
    flag = lambda pos: e._stop_on_close_view(pos, e.cfg, now, judged_by="page")[1].get("last_close_unread_yet")
    assert flag(old) is True and flag(new) is None
    at_close = _hold(e, ticker="C.NS", entry_date=datetime(2026, 12, 7, 10, 0))   # 15:30 IST on Monday
    just_before = _hold(e, ticker="D.NS", entry_date=datetime(2026, 12, 7, 9, 59, 59))
    assert flag(at_close) is None and flag(just_before) is True
    undated = _hold(e, ticker="E.NS")
    undated.entry_date = None                               # no date on record: taken as held at that close
    assert sw.entered_at(undated) is None and flag(undated) is True
    # a reading of this session taken with the rule ON: read, no flag; taken with it OFF: not read yet
    taken = now.replace(tzinfo=timezone.utc)
    e._stop_close_page = {"session": MON, "plain": {}, "at": taken, "on": True}
    assert flag(old) is None
    e._stop_close_page = {"session": MON, "plain": {}, "at": taken, "on": False}
    assert flag(old) is True
    # and the engine's own reading says which it was
    for on in (False, True):
        e3 = _engine(tmp_path / str(on), monkeypatch, TEN, on=on)
        _hold(e3)
        e3._live["A.NS"] = 96.0
        e3.refresh()
        assert e3._stop_close_page["on"] is on
    e3.cfg.stop_on_close_enabled = True                       # (the last one was on already)
    assert "last_close_unread_yet" not in e3._stop_on_close_view(e3.portfolio.positions["A.NS"], e3.cfg, now)[1]


# ============================================== review of 24 Dec (round 7)

def test_the_early_check_takes_a_note_back_on_a_price_no_sale_may_use(tmp_path, monkeypatch):
    """Review 7: noted at 96 in a first check; the next brings 94 on an expired
    candle and breaks off before the exit loop. The early check skipped the
    holding (no usable price) and the old note stood."""
    e = _engine(tmp_path, monkeypatch, CLOSE_CHECK)
    _hold(e)
    e._live["A.NS"] = 96.0
    e.refresh()
    assert e.close_check_state() == {"judged": 1, "left": []}
    got = _utc(CLOSE_CHECK).replace(tzinfo=timezone.utc)
    old = (got - timedelta(minutes=20)).astimezone(IST).replace(second=0, microsecond=0).isoformat()
    quote = {"px": 94.0}
    monkeypatch.setattr("trading.engine.routed_fetch_quotes", lambda tickers, upstox_client=None: qe.QuoteBatch(
        {"A.NS": quote["px"]}, evidence={"A.NS": qe.make(quote["px"], "upstox_1min_delayed", got, old, "1m")}))

    def broke(*a, **k):
        raise RuntimeError("the pass broke off after the early stop check")
    monkeypatch.setattr(e, "_stop_overdue_flags", broke)
    with pytest.raises(RuntimeError):
        e.refresh()
    assert "A.NS" in e.portfolio.positions and e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    # the same broken pass with an unusable price ABOVE the stop leaves the note
    e2 = _engine(tmp_path / "above", monkeypatch, CLOSE_CHECK)
    _hold(e2)
    e2._live["A.NS"] = 96.0
    e2.refresh()
    quote["px"] = 96.5
    monkeypatch.setattr("trading.engine.routed_fetch_quotes", lambda tickers, upstox_client=None: qe.QuoteBatch(
        {"A.NS": quote["px"]}, evidence={"A.NS": qe.make(quote["px"], "upstox_1min_delayed", got, old, "1m")}))
    monkeypatch.setattr(e2, "_stop_overdue_flags", broke)
    with pytest.raises(RuntimeError):
        e2.refresh()
    assert e2.close_check_state() == {"judged": 1, "left": []}


def _flagged_but_not_marked_as_decided(e):
    """Row S5 flags the close (94.00 against a stop of 94.50) while the holding's
    older mark of the same session (94.90) no longer says so: the bar was
    revised down and the stop lowered since."""
    pos = e.portfolio.positions["A.NS"]
    pos.stop_price = 94.5
    e._frames["A.NS"] = _frame(94.0)
    _mark(pos, close=94.90, stop=95.0)
    return pos


def test_a_close_row_s5_flags_takes_the_note_back_at_each_exit_even_when_the_mark_no_longer_says_so(tmp_path,
                                                                                                    monkeypatch):
    """Review 7 (a regression of round 6): the read-time check asks the mark;
    the flag of this pass is asked too, at each of the loop's three exits."""
    # second exit: a fresh 96, the loop's re-fetch brings nothing
    e = _engine(tmp_path / "second", monkeypatch, CLOSE_CHECK)
    _hold(e)
    pos = _flagged_but_not_marked_as_decided(e)
    e._live["A.NS"] = 96.0
    monkeypatch.setattr(e, "_fresh_fill_price", lambda ticker, prices, *, also=(): None)
    e.refresh()
    assert e._close_decided(pos, e.cfg, _utc(CLOSE_CHECK)) is False and "A.NS" in e.portfolio.positions
    assert [r["evidence"]["reason"] for r in _lines(e, "EXIT_DECISION")][-1] == "quote_older_than_60s_no_fresh_price"
    assert e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    # first exit: the delayed 96 dies in the history load and no re-fetch brings one
    e, fetched = _delayed(tmp_path / "first", monkeypatch, True, slow_seconds=240, drop_monday=False,
                          now=CLOSE_CHECK, price=96.0)
    _flagged_but_not_marked_as_decided(e)
    e._quotes_ok = lambda call: call == 1
    e.refresh()
    assert [r["evidence"]["reason"] for r in _lines(e, "EXIT_DECISION")][-1] == "quote_unavailable_or_non_executable"
    assert "A.NS" in e.portfolio.positions and e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    # third exit: the delayed 96 is good when the loop starts and dies while it re-scores
    e, fetched = _delayed(tmp_path / "third", monkeypatch, True, slow_seconds=0, drop_monday=False,
                          now=CLOSE_CHECK, price=96.0)
    _flagged_but_not_marked_as_decided(e)

    def fresh_then_slow(ticker, prices, *, also=()):
        e._test_clock[0] = e._test_clock[0] + timedelta(seconds=300)
        return 96.0
    monkeypatch.setattr(e, "_fresh_fill_price", fresh_then_slow)
    e.refresh()
    assert [r["evidence"]["reason"] for r in _lines(e, "EXIT_DECISION")][-1] == "quote_expired_during_rescoring"
    assert "A.NS" in e.portfolio.positions and e.close_check_state() == {"judged": 0, "left": ["A.NS"]}


def test_the_third_exit_judges_the_price_the_re_fetch_brought(tmp_path, monkeypatch):
    """Review 7: noted at 96 against a stop of 95 (never raised); the loop's
    re-fetch brings 94 and that quote then expires while it re-scores."""
    e, fetched = _delayed(tmp_path, monkeypatch, True, slow_seconds=0, drop_monday=False,
                          now=CLOSE_CHECK, price=96.0)
    e._frames["A.NS"] = _frame(99.0)

    def fresh_94_then_slow(ticker, prices, *, also=()):
        e._test_clock[0] = e._test_clock[0] + timedelta(seconds=300)
        return 94.0
    monkeypatch.setattr(e, "_fresh_fill_price", fresh_94_then_slow)
    e.refresh()
    assert [r["evidence"]["reason"] for r in _lines(e, "EXIT_DECISION")][-1] == "quote_expired_during_rescoring"
    assert not _lines(e, "STOP_OVERDUE") and e.close_check_state() == {"judged": 0, "left": ["A.NS"]}
    # the same with a re-fetched 96: nothing under the stop, the early check's note stands
    e, fetched = _delayed(tmp_path / "above", monkeypatch, True, slow_seconds=0, drop_monday=False,
                          now=CLOSE_CHECK, price=96.0)
    e._frames["A.NS"] = _frame(99.0)

    def fresh_96_then_slow(ticker, prices, *, also=()):
        e._test_clock[0] = e._test_clock[0] + timedelta(seconds=300)
        return 96.0
    monkeypatch.setattr(e, "_fresh_fill_price", fresh_96_then_slow)
    e.refresh()
    assert e.close_check_state() == {"judged": 1, "left": []}
