"""Row S10 part 1b (OWN-DDHOLD-01), owner 21 Dec 2026: "Hold both steps off".

The drawdown ladder's -15% step (sells 80% of the holdings) and -20% step
(sells all of them) are held off while cfg.drawdown_deep_steps_enabled is
False: the ladder stops at its -10% step (cut half, no new buys). The -5%,
-8% and -10% steps are unchanged, and so is everything with the switch on.
"""
from datetime import datetime, timedelta

import pytest

from trading.config import Config
from trading.engine import TradingEngine
from trading.paper import PaperPosition, Portfolio
from trading.risk_v2 import DEEP_SELL_STEPS, DrawdownGovernor

NOW = datetime(2026, 12, 21, 6)


def book(tmp_path, count=10, drawdown=.17, held=True):
    cfg = Config(state_dir=str(tmp_path), universe=[], sector_map={})
    cfg.drawdown_deep_steps_enabled = not held
    p = Portfolio(cfg=cfg, cash=100_000.)
    for i in range(count):
        t = f"H{i}.NS"
        p.positions[t] = PaperPosition(
            ticker=t, qty=10, entry_price=100., entry_date=NOW - timedelta(days=1),
            sector="Test", peak_price=100., entry_score=75., reasoning="fixture")
    p.dd_peak_equity = p.equity({}) / (1 - drawdown)
    return TradingEngine(cfg, p)


def run(e, allowed=True, marks=True):
    quotes = {t: 100. for t in e.portfolio.positions}
    return e._update_drawdown(quotes, NOW, cut_allowed=allowed,
                              marks=quotes if marks else {})


def test_the_default_keeps_every_step():
    assert Config().drawdown_deep_steps_enabled is True
    assert DEEP_SELL_STEPS == frozenset({"mostly_cash", "full_halt"})


@pytest.mark.parametrize("dd", [-0.16, -0.25])
def test_the_governor_stops_at_the_cut_half_step_when_held(dd):
    g = DrawdownGovernor(held_levels=DEEP_SELL_STEPS)
    g.update(100.0)
    g.update(100.0 * (1 + dd))
    assert g.active_level == "cut_half" and g.forced_cut == 0.5
    assert g.halt_new_entries and g.sizing_multiplier == 0.0
    assert "held off by your order" in g.reason


@pytest.mark.parametrize("dd,level,cut", [(-0.16, "mostly_cash", 0.8), (-0.25, "full_halt", 1.0)])
def test_the_governor_is_unchanged_with_the_steps_on(dd, level, cut):
    g = DrawdownGovernor()
    g.update(100.0)
    g.update(100.0 * (1 + dd))
    assert g.active_level == level and g.forced_cut == cut
    assert "held off" not in g.reason


@pytest.mark.parametrize("dd,level", [(-0.06, "watchful"), (-0.09, "stop_adding"), (-0.11, "cut_half")])
def test_the_milder_steps_are_untouched_when_held(dd, level):
    g = DrawdownGovernor(held_levels=DEEP_SELL_STEPS)
    g.update(100.0)
    g.update(100.0 * (1 + dd))
    assert g.active_level == level and "held off" not in g.reason


def test_held_at_minus_17_sells_only_the_cut_half_share(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    closed = run(e)
    assert len(closed) == 5                      # half, not 80%
    assert e.portfolio.dd_cut_level == "cut_half" and not e.portfolio.dd_cut_pending
    assert e.drawdown_gov.halt_new_entries       # no new buys either way
    assert "held off by your order" in e.drawdown_gov.reason    # the /risk card says why


def test_with_the_steps_on_minus_17_still_sells_80_percent(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=False)
    assert len(run(e)) == 8
    assert e.portfolio.dd_cut_level == "mostly_cash"


def test_held_after_the_half_cut_a_deeper_fall_sells_nothing_more(tmp_path):
    e = book(tmp_path, count=10, drawdown=.25, held=True)
    e.portfolio.dd_cut_level = "cut_half"        # the -10% cut already done
    assert run(e) == []
    assert len(e.portfolio.positions) == 10 and not e.portfolio.dd_cut_pending


def _deep_plan(e, remaining, level="mostly_cash", **extra):
    e.portfolio.dd_cut_pending = {
        "level": level, "cut_fraction": 0.8 if level == "mostly_cash" else 1.0,
        "started_at": NOW.isoformat(), "remaining_count": remaining,
        "eligible": {t: pos.entry_date.isoformat() for t, pos in e.portfolio.positions.items()},
        **extra}


def test_an_older_unfinished_deep_cut_sells_only_the_minus_10_half_once_held(tmp_path):
    """Review 21 Dec + owner "Keep the -10% step": a -15% cut that sold nothing
    (book gapped past -10%) still owes the -10% step's half, not 0 and not 80%."""
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    _deep_plan(e, 8)                                 # made before this build: no counts
    assert len(run(e)) == 5
    assert not e.portfolio.dd_cut_pending and e.portfolio.dd_cut_level == "cut_half"
    held = [j for j in e.portfolio.decision_journal if j.get("action") == "DRAWDOWN_LADDER_STEP_HELD"]
    assert len(held) == 1 and held[0]["level"] == "mostly_cash" and held[0]["half_owed"] == 5
    assert "estimated" in held[0]["basis"]
    assert run(e) == []                              # and nothing more after that


def test_a_deep_cut_that_already_sold_some_finishes_only_the_rest_of_the_half(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    _deep_plan(e, 5, start_count=10, planned_count=8)    # 3 of its 8 already done
    assert len(run(e)) == 2                          # half of 10 = 5, less the 3 done
    assert e.portfolio.dd_cut_level == "cut_half"


def test_a_deep_cut_past_the_half_sells_nothing_more(tmp_path):
    e = book(tmp_path, count=4, drawdown=.17, held=True)
    _deep_plan(e, 2, start_count=10, planned_count=8)    # 6 already done, half was 5
    assert run(e) == []
    assert not e.portfolio.dd_cut_pending and e.portfolio.dd_cut_level == "cut_half"


def test_after_the_minus_10_cut_a_held_deep_cut_sells_nothing(tmp_path):
    e = book(tmp_path, count=10, drawdown=.25, held=True)
    e.portfolio.dd_cut_level = "cut_half"
    _deep_plan(e, 10, level="full_halt", start_count=10, planned_count=10)
    assert run(e) == [] and len(e.portfolio.positions) == 10


def test_the_held_line_lists_only_holdings_still_held(tmp_path):
    e = book(tmp_path, count=7, drawdown=.17, held=True)
    _deep_plan(e, 5)
    for t in ("H2.NS", "H3.NS", "H4.NS", "H5.NS", "H6.NS"):
        e.portfolio.positions.pop(t)                 # sold by stops meanwhile
    run(e, allowed=False)
    line = [j for j in e.portfolio.decision_journal if j.get("action") == "DRAWDOWN_LADDER_STEP_HELD"][-1]
    assert line["not_sold"] == ["H0.NS", "H1.NS"] and line["remaining_count"] == 0


def test_a_new_plan_stores_the_counts_a_conversion_needs(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=False)
    marks = {t: 100. for t in e.portfolio.positions}
    assert e._update_drawdown({}, NOW, cut_allowed=True, marks=marks) == []   # no quotes: plan made, nothing sold
    plan = e.portfolio.dd_cut_pending
    assert plan["start_count"] == 10 and plan["planned_count"] == plan["remaining_count"] == 8


def test_an_unfinished_cut_half_plan_still_finishes_when_held(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    e.portfolio.dd_cut_pending = {
        "level": "cut_half", "cut_fraction": 0.5, "started_at": NOW.isoformat(),
        "remaining_count": 3,
        "eligible": {t: pos.entry_date.isoformat() for t, pos in e.portfolio.positions.items()}}
    assert len(run(e)) == 3                      # the -10% step is not held


def test_switched_off_mid_session_without_fresh_marks_plans_no_deep_cut(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    e.drawdown_gov.active_level, e.drawdown_gov.forced_cut = "mostly_cash", 0.8
    e.portfolio.dd_cut_level = "cut_half"
    assert run(e, marks=False) == []
    assert not e.portfolio.dd_cut_pending
    assert e.drawdown_gov.active_level == "cut_half" and e.drawdown_gov.halt_new_entries


def test_a_completed_deep_cut_is_read_back_as_the_cut_half_step_when_held(tmp_path):
    e = book(tmp_path, count=4, drawdown=.17, held=True)
    e.portfolio.dd_cut_level = "mostly_cash"
    assert run(e) == []
    assert e.portfolio.dd_cut_level == "cut_half" and len(e.portfolio.positions) == 4


def test_an_older_deep_cut_counts_the_ladders_own_earlier_sales(tmp_path):
    """A plan made before this build has no counts: the half is measured on the
    holdings now plus the ladder's sales since the cut began (3 sold, 7 held =
    10, half 5, 2 still owed). A sale from before the cut began does not count."""
    from trading.paper import ClosedTrade
    e = book(tmp_path, count=7, drawdown=.17, held=True)
    _deep_plan(e, 5)
    for i, when in enumerate([NOW, NOW, NOW, NOW - timedelta(days=5)]):
        e.portfolio.trades.append(ClosedTrade(
            ticker=f"S{i}.NS", qty=10, entry_date=NOW - timedelta(days=9), exit_date=when,
            entry_price=100., exit_price=90., gross_pnl=-100., costs=0., net_pnl=-100.,
            reason="DRAWDOWN_LADDER", sector="Test", entry_score=75., reasoning="fixture"))
    assert len(run(e)) == 2
