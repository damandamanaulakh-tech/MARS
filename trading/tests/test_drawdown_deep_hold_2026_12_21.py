"""Row S10 part 1b (OWN-DDHOLD-01), owner 21 Dec 2026: "Hold both steps off",
then "Keep the -10% step".

The drawdown ladder's -15% step (sells 80% of the holdings) and -20% step
(sells all of them) are held off while cfg.drawdown_deep_steps_enabled is
False: the ladder acts at most at its -10% step (cut half, once; no new buys).
The -5%, -8% and -10% steps are unchanged, and so is everything with the
switch on. An unfinished deeper cut finishes only what the -10% step still
owes, from counts stored with the plan (review rounds 1 and 2).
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
    set_dd(p, drawdown)
    return TradingEngine(cfg, p)


def set_dd(p, drawdown):
    p.dd_peak_equity = p.equity({t: 100. for t in p.positions}) / (1 - drawdown)


def run(e, allowed=True, marks=True, quoted=None):
    names = list(e.portfolio.positions) if quoted is None else quoted
    quotes = {t: 100. for t in names}
    mk = {t: 100. for t in e.portfolio.positions}
    return e._update_drawdown(quotes, NOW, cut_allowed=allowed, marks=mk if marks else {})


def _plan(e, remaining, level="mostly_cash", **extra):
    e.portfolio.dd_cut_pending = {
        "level": level, "cut_fraction": 0.8 if level == "mostly_cash" else 1.0,
        "started_at": NOW.isoformat(), "remaining_count": remaining,
        "eligible": {t: pos.entry_date.isoformat() for t, pos in e.portfolio.positions.items()},
        **extra}


def _held_lines(e):
    return [j for j in e.portfolio.decision_journal if j.get("action") == "DRAWDOWN_LADDER_STEP_HELD"]


def test_the_default_keeps_every_step():
    assert Config().drawdown_deep_steps_enabled is True
    assert DEEP_SELL_STEPS == frozenset({"mostly_cash", "full_halt"})


@pytest.mark.parametrize("dd,level,cut", [(-0.16, "mostly_cash", 0.8), (-0.25, "full_halt", 1.0)])
def test_the_governor_itself_is_unchanged(dd, level, cut):
    g = DrawdownGovernor()
    g.update(100.0)
    g.update(100.0 * (1 + dd))
    assert g.active_level == level and g.forced_cut == cut


@pytest.mark.parametrize("dd,level", [(.06, "watchful"), (.09, "stop_adding"), (.11, "cut_half")])
def test_the_milder_steps_are_untouched_when_held(tmp_path, dd, level):
    e = book(tmp_path, drawdown=dd, held=True)
    run(e, allowed=False)
    assert e.drawdown_gov.active_level == level and "held off" not in e.drawdown_gov.reason


def test_held_at_minus_17_sells_only_the_cut_half_share(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    assert len(run(e)) == 5                      # half, not 80%
    assert e.portfolio.dd_cut_level == "cut_half" and not e.portfolio.dd_cut_pending
    gov = e.drawdown_gov
    assert gov.active_level == "cut_half" and gov.halt_new_entries and gov.sizing_multiplier == 0.0
    assert "-15% step is held off by your order" in gov.reason     # the /risk card says why


def test_with_the_steps_on_minus_17_still_sells_80_percent(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=False)
    assert len(run(e)) == 8
    assert e.portfolio.dd_cut_level == "mostly_cash"


def test_held_after_the_half_cut_a_deeper_fall_sells_nothing_more(tmp_path):
    e = book(tmp_path, count=10, drawdown=.25, held=True)
    e.portfolio.dd_cut_level = "cut_half"        # the -10% cut already done
    assert run(e) == []
    assert len(e.portfolio.positions) == 10 and not e.portfolio.dd_cut_pending
    assert "-20% step is held off" in e.drawdown_gov.reason


def test_a_held_pass_never_rewrites_a_finished_deep_cut(tmp_path):
    """Review round 2: the 'already cut' level stays mostly_cash, so switching
    the steps back on at the same depth does not cut the -15% step again."""
    e = book(tmp_path, count=5, drawdown=.17, held=True)
    e.portfolio.dd_cut_level = "mostly_cash"
    assert run(e) == [] and e.portfolio.dd_cut_level == "mostly_cash"
    e.cfg.drawdown_deep_steps_enabled = True
    assert run(e) == [] and len(e.portfolio.positions) == 5


def test_a_deep_cut_made_by_this_build_finishes_only_the_minus_10_half(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    _plan(e, 8, planned_count=8, half_owed=5)    # gapped past -10%: nothing sold yet
    assert len(run(e)) == 5
    assert e.portfolio.dd_cut_level == "cut_half" and not e.portfolio.dd_cut_pending
    line = _held_lines(e)[-1]
    assert line["half_owed"] == 5 and line["basis"] == "stored with the plan"
    assert run(e) == []


def test_reductions_under_the_deep_cut_count_against_the_half(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    _plan(e, 5, planned_count=8, half_owed=5)    # 3 of its 8 already done
    assert len(run(e)) == 2


def test_stop_exits_under_the_deep_cut_count_too(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    _plan(e, 8, planned_count=8, half_owed=5)
    for t in ("H5.NS", "H6.NS", "H7.NS", "H8.NS", "H9.NS"):
        e.portfolio.positions.pop(t)             # five left on their stops
    set_dd(e.portfolio, .17)
    assert run(e) == []                          # 5 reductions >= the 5 owed
    assert e.portfolio.dd_cut_level == "cut_half"


def test_an_older_deep_cut_without_counts_sells_nothing_more_and_says_so(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    _plan(e, 8)                                  # made before this build
    assert run(e) == []
    assert e.portfolio.dd_cut_level == "cut_half" and not e.portfolio.dd_cut_pending
    line = _held_lines(e)[-1]
    assert line["half_owed"] == 0 and "made before this build" in line["basis"]


def test_the_held_line_names_only_holdings_still_held(tmp_path):
    e = book(tmp_path, count=7, drawdown=.17, held=True)
    _plan(e, 5)
    for t in ("H2.NS", "H3.NS", "H4.NS", "H5.NS", "H6.NS"):
        e.portfolio.positions.pop(t)
    run(e, allowed=False)
    line = _held_lines(e)[-1]
    assert line["still_held"] == ["H0.NS", "H1.NS"] and line["remaining_count"] == 0


def test_a_deep_cut_that_replaced_a_part_done_half_cut_owes_only_its_rest(tmp_path):
    """Review round 2, through the real code path: steps on, -11% with 3 of 10
    quoted sells 3 (2 of the half still owed); at -16% with no quotes a -15%
    plan begins; held, it sells the 2 the -10% step still owes - 5 in all."""
    e = book(tmp_path, count=10, drawdown=.11, held=False)
    assert len(run(e, quoted=["H0.NS", "H1.NS", "H2.NS"])) == 3
    assert e.portfolio.dd_cut_pending["remaining_count"] == 2
    set_dd(e.portfolio, .16)
    assert run(e, quoted=[]) == []
    plan = e.portfolio.dd_cut_pending
    assert plan["level"] == "mostly_cash" and plan["half_owed"] == 2
    e.cfg.drawdown_deep_steps_enabled = False
    assert len(run(e)) == 2
    assert len(e.portfolio.positions) == 5


def test_after_the_minus_10_cut_and_a_recovery_a_held_deep_cut_sells_nothing(tmp_path):
    """Review round 2: the -10% half was done before the -15% plan began; a
    recovery to -3% must not make the held conversion sell another half."""
    e = book(tmp_path, count=10, drawdown=.12, held=False)
    assert len(run(e)) == 5 and e.portfolio.dd_cut_level == "cut_half"
    set_dd(e.portfolio, .16)
    assert run(e, quoted=[]) == []
    assert e.portfolio.dd_cut_pending["half_owed"] == 0
    set_dd(e.portfolio, .03)
    e.cfg.drawdown_deep_steps_enabled = False
    assert run(e) == [] and len(e.portfolio.positions) == 5


def test_an_unfinished_cut_half_plan_still_finishes_when_held(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    _plan(e, 3, level="cut_half", planned_count=5, half_owed=5)
    assert len(run(e)) == 3                      # the -10% step is not held


def test_switched_off_mid_session_without_fresh_marks_plans_no_deep_cut(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    e.drawdown_gov.active_level, e.drawdown_gov.forced_cut = "mostly_cash", 0.8
    e.portfolio.dd_cut_level = "cut_half"
    assert run(e, marks=False) == []
    assert not e.portfolio.dd_cut_pending
    assert e.drawdown_gov.active_level == "cut_half" and e.drawdown_gov.halt_new_entries


@pytest.mark.parametrize("dd,level,owed", [(.12, "cut_half", 5), (.17, "mostly_cash", 5)])
def test_a_new_plan_stores_what_the_minus_10_step_owes(tmp_path, dd, level, owed):
    e = book(tmp_path, count=10, drawdown=dd, held=False)
    assert run(e, quoted=[]) == []               # no quotes: plan made, nothing sold
    plan = e.portfolio.dd_cut_pending
    assert plan["level"] == level and plan["half_owed"] == owed
    assert plan["planned_count"] == plan["remaining_count"]


def _on_then(e, first_quoted):
    """Steps on: the -15% plan begins (32 of 40) and sells the quoted names."""
    return len(run(e, quoted=list(e.portfolio.positions)[:first_quoted]))


@pytest.mark.parametrize("sold_first", [10, 30])
def test_held_then_back_on_at_the_same_depth_resumes_the_deep_cut_as_it_stood(tmp_path, sold_first):
    """Review round 3: a held pass must not re-size an unfinished -15% cut. Held
    for one scan pass, then back on at -16%: the book loses 32 of 40 in all,
    exactly as with the steps on throughout - not 34, and not 38."""
    e = book(tmp_path, count=40, drawdown=.16, held=False)
    assert _on_then(e, sold_first) == sold_first
    e.cfg.drawdown_deep_steps_enabled = False
    assert run(e, allowed=False) == []           # a scan pass: nothing sold, the plan set aside
    assert e.portfolio.dd_cut_dormant["level"] == "mostly_cash"
    e.cfg.drawdown_deep_steps_enabled = True
    assert len(run(e)) == 32 - sold_first
    assert len(e.portfolio.positions) == 8 and not e.portfolio.dd_cut_dormant
    resumed = [j for j in e.portfolio.decision_journal if j.get("action") == "DRAWDOWN_LADDER_STEP_RESUMED"]
    assert len(resumed) == 1
    assert run(e) == []


def test_sales_made_while_held_count_when_the_deep_cut_resumes(tmp_path):
    e = book(tmp_path, count=40, drawdown=.16, held=False)
    assert _on_then(e, 10) == 10                 # 20 of the half owed, 10 done
    e.cfg.drawdown_deep_steps_enabled = False
    assert len(run(e)) == 10                     # held: only the -10% step's rest
    e.cfg.drawdown_deep_steps_enabled = True
    assert len(run(e)) == 12                     # the -15% cut's rest: 32 in all
    assert len(e.portfolio.positions) == 8


def test_back_on_after_a_recovery_still_resumes_the_unfinished_cut(tmp_path):
    """As with the steps on throughout (an unfinished cut is never weakened by
    a recovery), the set-aside cut resumes."""
    e = book(tmp_path, count=40, drawdown=.16, held=False)
    assert _on_then(e, 10) == 10
    e.cfg.drawdown_deep_steps_enabled = False
    run(e, allowed=False)
    set_dd(e.portfolio, .12)
    e.cfg.drawdown_deep_steps_enabled = True
    assert len(run(e)) == 22 and len(e.portfolio.positions) == 8


def test_the_set_aside_cut_is_saved_with_the_book(tmp_path):
    e = book(tmp_path, count=40, drawdown=.16, held=False)
    _on_then(e, 10)
    e.cfg.drawdown_deep_steps_enabled = False
    run(e, allowed=False)
    e.portfolio.save()
    restored = Portfolio.load_or_fresh(e.cfg)
    assert restored.dd_cut_dormant["level"] == "mostly_cash"
    assert restored.dd_cut_dormant["remaining_count"] == e.portfolio.dd_cut_dormant["remaining_count"]


def test_a_resumed_deep_cut_never_owes_less_than_a_plan_still_open(tmp_path):
    """A -10% plan begun while held (after a recovery and a new fall) is still
    open when the steps come back on: the resumed cut keeps the larger count,
    as a deeper plan replacing an unfinished one always has."""
    e = book(tmp_path, count=10, drawdown=.16, held=False)
    names = {t: pos.entry_date.isoformat() for t, pos in e.portfolio.positions.items()}
    e.portfolio.dd_cut_dormant = {"level": "mostly_cash", "cut_fraction": 0.8, "started_at": NOW.isoformat(),
                                  "remaining_count": 2, "eligible": dict(names), "planned_count": 8, "half_owed": 0}
    e.portfolio.dd_cut_pending = {"level": "cut_half", "cut_fraction": 0.5, "started_at": NOW.isoformat(),
                                  "remaining_count": 5, "eligible": dict(names), "planned_count": 5, "half_owed": 5}
    assert len(run(e)) == 5
    assert e.portfolio.dd_cut_level == "mostly_cash"
