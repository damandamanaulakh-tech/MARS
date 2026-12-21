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
    _plan(e, 8, half={"owed": 5, "from": 8})    # gapped past -10%: nothing sold yet
    assert len(run(e)) == 5
    assert e.portfolio.dd_cut_level == "cut_half" and not e.portfolio.dd_cut_pending
    line = _held_lines(e)[-1]
    assert line["half_owed"] == 5 and line["basis"] == "counted with the plan"
    assert run(e) == []


def test_reductions_under_the_deep_cut_count_against_the_half(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    _plan(e, 5, half={"owed": 5, "from": 8})    # 3 of its 8 already done
    assert len(run(e)) == 2


def test_stop_exits_under_the_deep_cut_count_too(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    _plan(e, 8, half={"owed": 5, "from": 8})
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
    assert plan["level"] == "mostly_cash" and plan["half"]["owed"] == 2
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
    assert e.portfolio.dd_cut_pending["half"]["owed"] == 0
    set_dd(e.portfolio, .03)
    e.cfg.drawdown_deep_steps_enabled = False
    assert run(e) == [] and len(e.portfolio.positions) == 5


def test_an_unfinished_cut_half_plan_still_finishes_when_held(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    _plan(e, 3, level="cut_half", half={"owed": 5, "from": 5})
    assert len(run(e)) == 3                      # the -10% step is not held


def test_switched_off_mid_session_without_fresh_marks_plans_no_deep_cut(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    e.drawdown_gov.active_level, e.drawdown_gov.forced_cut = "mostly_cash", 0.8
    e.portfolio.dd_cut_level = "cut_half"
    assert run(e, marks=False) == []
    assert not e.portfolio.dd_cut_pending
    assert e.drawdown_gov.active_level == "cut_half" and e.drawdown_gov.halt_new_entries


def test_a_deeper_plan_keeps_a_tally_of_the_minus_10_step_and_a_half_plan_none(tmp_path):
    e = book(tmp_path, count=10, drawdown=.17, held=False)
    assert run(e, quoted=[]) == []               # no quotes: plan made, nothing sold
    plan = e.portfolio.dd_cut_pending
    assert plan["level"] == "mostly_cash" and plan["half"] == {"owed": 5, "from": 8}
    e2 = book(tmp_path / "b", count=10, drawdown=.12, held=False)
    assert run(e2, quoted=[]) == []
    assert "half" not in e2.portfolio.dd_cut_pending      # a -10% plan is as before


def test_switching_back_on_mid_fall_starts_the_deep_steps_afresh(tmp_path):
    """Review round 4: a held deep plan is not kept aside (that outlived its
    drawdown and could leave a cut that never finishes). Switched back on
    during the fall, the -15% step starts afresh on what is held then - 80% of
    it, as the old ladder does after its -10% half. Steps on, 10 of a 32-name
    plan sold; held for one scan pass; back on: 24 more (80% of the 30 held)."""
    e = book(tmp_path, count=40, drawdown=.16, held=False)
    assert len(run(e, quoted=list(e.portfolio.positions)[:10])) == 10
    e.cfg.drawdown_deep_steps_enabled = False
    assert run(e, allowed=False) == []
    assert e.portfolio.dd_cut_pending["level"] == "cut_half"
    e.cfg.drawdown_deep_steps_enabled = True
    assert len(run(e)) == 24
    assert e.portfolio.dd_cut_level == "mostly_cash" and len(e.portfolio.positions) == 6
    assert not hasattr(e.portfolio, "dd_cut_dormant")


def test_the_held_line_says_how_the_minus_10_half_was_counted(tmp_path):
    e = book(tmp_path, count=4, drawdown=.17, held=True)
    _plan(e, 2, half={"owed": 5, "from": 8})     # 6 done: the half is done
    run(e)
    assert "the -10% step's half is done" in _held_lines(e)[-1]["why"]
    e2 = book(tmp_path / "b", count=10, drawdown=.17, held=True)
    _plan(e2, 8)                                                  # older plan, no counts
    run(e2)
    why = _held_lines(e2)[-1]["why"]
    assert "counts as done" in why and "half is done" not in why
    assert "start afresh on the holdings then" in why


def test_a_deep_cut_whose_count_was_met_while_held_completes_at_its_own_level(tmp_path):
    """Review round 5: stops met the -15% plan's whole count before a held
    pass; it completes as mostly_cash, so switching back on does not cut that
    level again."""
    e = book(tmp_path, count=10, drawdown=.17, held=False)
    assert run(e, quoted=[]) == []                       # plan of 8 begins, nothing sold
    for t in [f"H{i}.NS" for i in range(8)]:
        e.portfolio.positions.pop(t)                     # eight leave on their stops
    set_dd(e.portfolio, .17)
    e.cfg.drawdown_deep_steps_enabled = False
    assert run(e) == [] and e.portfolio.dd_cut_level == "mostly_cash"
    assert _held_lines(e)[-1]["basis"] == "the deeper cut's own count was already met"
    e.cfg.drawdown_deep_steps_enabled = True
    assert run(e) == [] and len(e.portfolio.positions) == 2


def test_after_the_half_and_a_recovery_a_new_fall_gets_its_own_half_when_held(tmp_path):
    """Review round 5: the -10% half was done, the book recovered above -10%
    while a -15% plan was open, then fell again; held, the re-armed -10% step
    cuts half of what is held (as with the steps held from the start)."""
    e = book(tmp_path, count=10, drawdown=.11, held=False)
    assert len(run(e)) == 5
    set_dd(e.portfolio, .16)
    assert run(e, quoted=[]) == []                       # -15% plan, half_owed 0
    set_dd(e.portfolio, .09)
    assert run(e, quoted=[]) == []                       # recovery above -10%
    assert e.portfolio.dd_cut_pending["half"] == {"armed": True}
    set_dd(e.portfolio, .12)
    e.cfg.drawdown_deep_steps_enabled = False
    assert len(run(e)) == 2 and len(e.portfolio.positions) == 3


def test_a_gapped_cut_that_sold_its_half_then_recovered_leaves_the_minus_10_step_armed(tmp_path):
    e = book(tmp_path, count=10, drawdown=.16, held=False)
    assert len(run(e, quoted=list(e.portfolio.positions)[:5])) == 5     # 5 of a plan of 8
    set_dd(e.portfolio, .09)
    e.cfg.drawdown_deep_steps_enabled = False
    assert run(e, quoted=[]) == []                       # converted at -9%: half done, re-armed
    assert e.portfolio.dd_cut_level != "cut_half" and not e.portfolio.dd_cut_pending
    assert "judges a new fall afresh" in _held_lines(e)[-1]["basis"]
    set_dd(e.portfolio, .12)
    assert len(run(e)) == 2 and len(e.portfolio.positions) == 3


def test_held_at_a_recovery_the_conversion_does_not_undo_the_re_arm(tmp_path):
    e = book(tmp_path, count=10, drawdown=.12, held=False)
    assert len(run(e)) == 5
    set_dd(e.portfolio, .16)
    assert run(e, quoted=[]) == []
    set_dd(e.portfolio, .03)
    e.cfg.drawdown_deep_steps_enabled = False
    assert run(e) == [] and e.portfolio.dd_cut_level == "normal"
    set_dd(e.portfolio, .12)
    assert len(run(e)) == 2


def test_an_unfinished_half_still_finishes_after_a_recovery(tmp_path):
    """An unfinished reduction is never weakened by a recovery: the -10% half
    still owed (5 - 2 = 3) is sold even when converted at -9%."""
    e = book(tmp_path, count=10, drawdown=.16, held=False)
    assert len(run(e, quoted=list(e.portfolio.positions)[:2])) == 2
    set_dd(e.portfolio, .09)
    e.cfg.drawdown_deep_steps_enabled = False
    assert len(run(e)) == 3 and len(e.portfolio.positions) == 5
    set_dd(e.portfolio, .12)
    assert run(e) == []


def test_sales_in_a_second_fall_count_against_its_fresh_half(tmp_path):
    """Review round 6: half done (20 of 40), a -15% plan opens, the book
    recovers above -10% and falls again; the plan sells 14 in the second fall
    (more than its fresh half of 10). Switched off then, nothing more is sold."""
    e = book(tmp_path, count=40, drawdown=.11, held=False)
    assert len(run(e)) == 20
    set_dd(e.portfolio, .16)
    assert run(e, quoted=[]) == []
    set_dd(e.portfolio, .09)
    assert run(e, quoted=[]) == []
    assert e.portfolio.dd_cut_pending["half"] == {"armed": True}
    set_dd(e.portfolio, .12)
    assert len(run(e, quoted=list(e.portfolio.positions)[:14])) == 14
    assert e.portfolio.dd_cut_pending["half"]["owed"] == 10
    e.cfg.drawdown_deep_steps_enabled = False
    assert run(e) == [] and run(e) == []
    assert len(e.portfolio.positions) == 6


def test_a_deeper_plan_replacing_a_re_armed_one_owes_the_new_falls_half(tmp_path):
    """Review round 6: half done, a -15% plan, recovery (re-armed), then -21%
    with no quotes - a -20% plan replaces it. Held, it sells the new fall's
    half (2 of 5), as with the steps held from the start."""
    e = book(tmp_path, count=10, drawdown=.11, held=False)
    assert len(run(e)) == 5
    set_dd(e.portfolio, .16)
    run(e, quoted=[])
    set_dd(e.portfolio, .09)
    run(e, quoted=[])
    set_dd(e.portfolio, .21)
    run(e, quoted=[])
    plan = e.portfolio.dd_cut_pending
    assert plan["level"] == "full_halt" and plan["half"] == {"owed": 2, "from": 5}
    e.cfg.drawdown_deep_steps_enabled = False
    assert len(run(e)) == 2 and len(e.portfolio.positions) == 3


def test_with_the_steps_on_the_tally_alone_writes_no_journal_line(tmp_path):
    """Review round 6: steps on must match the old ladder - a recovery pass
    that only re-arms the -10% tally writes no DRAWDOWN_LADDER_PENDING line."""
    e = book(tmp_path, count=10, drawdown=.11, held=False)
    assert len(run(e)) == 5
    set_dd(e.portfolio, .16)
    run(e, quoted=[])
    before = len(e.portfolio.decision_journal)
    set_dd(e.portfolio, .09)
    run(e, quoted=[])
    assert e.portfolio.dd_cut_pending["half"] == {"armed": True}
    assert len(e.portfolio.decision_journal) == before


def test_a_deeper_plan_replacing_one_carries_what_its_tally_still_owes(tmp_path):
    """A -15% plan (gapped: owes the -10% half of 5) sells 2; then -21% with
    no quotes makes a -20% plan. It owes 3 more for the -10% step, not 5."""
    e = book(tmp_path, count=10, drawdown=.16, held=False)
    assert len(run(e, quoted=list(e.portfolio.positions)[:2])) == 2
    set_dd(e.portfolio, .21)
    run(e, quoted=[])
    assert e.portfolio.dd_cut_pending["half"]["owed"] == 3
    e.cfg.drawdown_deep_steps_enabled = False
    assert len(run(e)) == 3 and len(e.portfolio.positions) == 5


def test_an_older_plan_held_above_minus_10_leaves_the_step_armed_and_says_so(tmp_path):
    e = book(tmp_path, count=10, drawdown=.09, held=True)
    e.portfolio.dd_cut_level = "cut_half"
    _plan(e, 4)                                  # older plan, no tally
    run(e, quoted=[])
    why = _held_lines(e)[-1]["why"]
    assert "a new fall is judged afresh" in why and "counts as done" not in why
    set_dd(e.portfolio, .12)
    assert len(run(e)) == 5


def _fall_recover_fall(tmp_path, stops, toggle_at_recovery=False):
    """Review round 7's sequence: 40 holdings, steps on at -16% with 30 quoted
    (30 of a 32-name -15% plan sold, 2 left in it, 10 held), a recovery to -9%,
    `stops` holdings leave on their stops, then -12%."""
    e = book(tmp_path, count=40, drawdown=.16, held=False)
    assert len(run(e, quoted=list(e.portfolio.positions)[:30])) == 30
    assert e.portfolio.dd_cut_pending["remaining_count"] == 2
    set_dd(e.portfolio, .09)
    if not toggle_at_recovery:
        assert run(e, quoted=[]) == []
        assert e.portfolio.dd_cut_pending["half"] == {"armed": True}
    for t in list(e.portfolio.positions)[:stops]:
        e.portfolio.positions.pop(t)
    if toggle_at_recovery:
        set_dd(e.portfolio, .09)
        e.cfg.drawdown_deep_steps_enabled = False
        assert run(e, quoted=[]) == []
        assert e.portfolio.dd_cut_level not in ("cut_half", "mostly_cash")   # above -10%: armed
    set_dd(e.portfolio, .12)
    e.cfg.drawdown_deep_steps_enabled = False
    return e


@pytest.mark.parametrize("stops,sold", [(0, 5), (1, 4), (2, 4)])
def test_stops_that_meet_the_old_plan_never_cancel_a_new_falls_half(tmp_path, stops, sold):
    """Review round 7: once stops met the stale -15% plan's own count, the
    held pass completed it at its own level and threw away the -10% step's
    fresh half for the new fall (2 stops sold 0 of 8). The tally decides
    first now: half of what is held is sold, as held from the start."""
    e = _fall_recover_fall(tmp_path, stops)
    left = 10 - stops
    assert len(run(e)) == sold and len(e.portfolio.positions) == left - sold
    assert _held_lines(e)[-1]["basis"] == "counted with the plan"
    assert e.portfolio.dd_cut_level == "cut_half"
    assert run(e) == []                                  # the half is done once


@pytest.mark.parametrize("stops", [1, 2])
def test_switched_off_at_the_recovery_the_minus_10_step_stays_armed(tmp_path, stops):
    """Review round 7, second form: switched off on the -9% pass where the
    stops land, the plan used to complete at -15% while the book was above
    -10%, so the next fall sold nothing. It stays armed: the next fall cuts
    half of what is held."""
    e = _fall_recover_fall(tmp_path, stops, toggle_at_recovery=True)
    assert "judges a new fall afresh" in _held_lines(e)[-1]["basis"]
    left = 10 - stops
    assert len(run(e)) == max(1, int(left * 0.5))


def test_an_older_plan_whose_count_stops_met_says_so_and_completes(tmp_path):
    """A plan saved before this build (no tally) whose whole count left on
    stops completes at its own level and says why."""
    e = book(tmp_path, count=10, drawdown=.17, held=True)
    _plan(e, 8)                                          # no "half": made before this build
    for t in [f"H{i}.NS" for i in range(8)]:
        e.portfolio.positions.pop(t)
    set_dd(e.portfolio, .17)
    assert run(e) == []
    line = _held_lines(e)[-1]
    assert line["basis"] == "the deeper cut's own count was already met" and line["half_owed"] == 0
    assert e.portfolio.dd_cut_level == "mostly_cash" and not e.portfolio.dd_cut_pending



def test_a_new_falls_half_counts_holdings_bought_after_the_old_plan(tmp_path):
    """Round-7 critic: the old -15% plan covered 3 names, then the owner bought
    7 more; the new fall's half is 5 of the 10 held, not 3."""
    e = book(tmp_path, count=10, drawdown=.16, held=False)
    assert len(run(e, quoted=list(e.portfolio.positions)[:7])) == 7    # 7 of a plan of 8
    set_dd(e.portfolio, .09)
    assert run(e, quoted=[]) == []
    assert e.portfolio.dd_cut_pending["half"] == {"armed": True}
    for i in range(7):                                   # owner buys during the fall
        t = f"N{i}.NS"
        e.portfolio.positions[t] = PaperPosition(
            ticker=t, qty=10, entry_price=100., entry_date=NOW - timedelta(hours=1),
            sector="Test", peak_price=100., entry_score=75., reasoning="fixture")
    set_dd(e.portfolio, .12)
    e.cfg.drawdown_deep_steps_enabled = False
    assert len(run(e)) == 5 and len(e.portfolio.positions) == 5
    assert _held_lines(e)[-1]["half_owed"] == 5
    assert run(e) == []
