"""Owner order 2026-12-02: keep 5% of the book for Ocean's dip buys.

"consider 5% of capital for this n spilt as mentioned in the app, infect do
in the app too"; then, on the options card, "Kept for Ocean dips" with
"25 lac yes ... at one time only one thing will happen and it can use full
that time".

One pool (cfg.ocean_reserve_pct of the book): no other segment may spend
it; Ocean may use all of it in whatever market state is current, so a
panic's 40% reserve does not shrink it; the market-state reserve still binds
every other segment. The Config default is 0 = the gate before the order.
"""
from __future__ import annotations

import math
from datetime import datetime

import pytest

from trading import category_budget as cb
from trading.config import Config
from trading.paper import PaperPosition
from trading.portfolio_marks import remember
from trading.risk import RiskState, can_open

MOM = "nifty200_momentum"
BOOK = 5_00_00_000.0
POOL = 0.05 * BOOK                       # Rs 25 lakh
TICKET = 1_68_750.0                      # Ocean's fixed ticket


def _pos(ticker, rupees, mode=MOM, tags=None, price=100.0):
    pos = PaperPosition(
        ticker=ticker, qty=int(rupees // price), entry_price=price,
        entry_date=datetime(2026, 9, 1), sector="IT", peak_price=price,
        entry_score=70.0, reasoning="fixture", mode=mode,
        stop_price=price * 0.95, target_price=price * 1.2,
        tags=list(tags or []))
    remember(pos, price, "quote_response", datetime(2026, 10, 1, 10))
    return pos


def _cfg(reserve=0.05, regime=0.0):
    cfg = Config(state_dir="/tmp/sb_ocean_reserve", mode=MOM)
    cfg.apply_mode_preset()
    cfg.cash_reserve_pct = regime
    cfg.ocean_reserve_pct = reserve
    return cfg


def _gate(cfg, positions, cash, category=MOM, want=4_00_000.0, price=100.0):
    risk = RiskState(cfg=cfg, starting_capital=BOOK)
    return can_open(risk, cash, BOOK, positions, "NEW.NS", price, cfg,
                    notional_override=want, category=category)


# ------------------------------------------------------------- the numbers

def test_the_code_default_is_no_reserve_so_replays_and_tests_read_the_old_gate():
    cfg = Config()
    assert cfg.ocean_reserve_pct == 0.0
    assert cb.ocean_reserve_fraction(cfg) == 0.0
    assert cb.ocean_pool(cfg, BOOK) == 0.0
    # Ocean's ceiling is still its 2% share of the deployable capital
    assert cb.limit(cfg, cb.OCEAN, BOOK) == pytest.approx(0.02 * BOOK)


@pytest.mark.parametrize("typed,read", [
    (0.05, 0.05), (0.0, 0.0), (-0.1, 0.0), (0.9, cb.OCEAN_RESERVE_MAX),
    (float("nan"), 0.0), (None, 0.0), ("bad", 0.0)])
def test_a_typo_can_never_hold_back_most_of_the_book(typed, read):
    cfg = Config()
    cfg.ocean_reserve_pct = typed
    assert cb.ocean_reserve_fraction(cfg) == pytest.approx(read)


def test_the_pool_replaces_oceans_share_and_a_panic_does_not_shrink_it():
    """The owner: "when panic happen app need fund for that only". The 2%
    share was of the DEPLOYABLE capital, so a 40% panic reserve cut it to
    1.2%; the pool is of the book."""
    cfg = _cfg(regime=0.40)
    assert cb.limit(cfg, cb.OCEAN, BOOK) == pytest.approx(POOL)
    book = {"O1.NS": _pos("O1.NS", 10_00_000.0, tags=["ocean"])}
    assert cb.ocean_unspent(cfg, book, BOOK) == pytest.approx(POOL - 10_00_000.0)
    row = [r for r in cb.usage(cfg, book, BOOK) if r["category"] == cb.OCEAN][0]
    assert row["reserve"] is True and row["share"] == pytest.approx(0.05)
    assert row["limit"] == pytest.approx(POOL) and row["used"] == pytest.approx(10_00_000.0)


# ---------------------------------------------------------------- the gate

def test_no_other_segment_may_spend_the_pool():
    """Momentum has spent 95% of the book; the last 5% of cash is the pool."""
    cfg = _cfg()
    book = {"M.NS": _pos("M.NS", 0.95 * BOOK)}
    ok, why, _ = _gate(cfg, book, cash=BOOK - 0.95 * BOOK)
    assert not ok and why == "reserve_breached"
    # the same book with no reserve: momentum may buy into that cash
    ok0, _, qty0 = _gate(_cfg(reserve=0.0), book, cash=BOOK - 0.95 * BOOK)
    assert ok0 and qty0 > 0


def test_another_segment_gets_only_what_lies_outside_the_pool():
    """Momentum at 90%: 10% of cash is left, half of it the pool. A Rs 50 L
    want opens at no more than the Rs 25 L outside the pool."""
    cfg = _cfg()
    book = {"M.NS": _pos("M.NS", 0.90 * BOOK)}
    ok, _, qty = _gate(cfg, book, cash=0.10 * BOOK, want=50_00_000.0)
    assert ok
    assert qty * 100.0 <= 0.05 * BOOK + 1


def test_cash_the_pool_has_not_spent_is_held_even_inside_the_deploy_limit():
    """Positions at cost are under the limit, but cash is short (an open
    loss was booked): the unspent pool is still not lent out."""
    cfg = _cfg()
    book = {"M.NS": _pos("M.NS", 0.50 * BOOK)}
    ok, why, _ = _gate(cfg, book, cash=POOL)          # all cash = the pool
    assert not ok and why in ("no_headroom", "qty_zero")


def test_ocean_may_use_the_whole_pool_in_a_panic():
    """Panic: the 40% reserve blocks every other segment (the book is 95%
    deployed from before the panic), but Ocean buys from its pool."""
    cfg = _cfg(regime=0.40)
    book = {"M.NS": _pos("M.NS", 0.95 * BOOK)}
    cash = BOOK - 0.95 * BOOK
    ok_mom, why_mom, _ = _gate(cfg, book, cash=cash)
    assert not ok_mom and why_mom == "reserve_breached"
    ok, why, qty = _gate(cfg, book, cash=cash, category=cb.OCEAN, want=TICKET)
    assert ok, why
    assert qty * 100.0 == pytest.approx(TICKET, rel=0.01)
    # without the pool the same panic refuses Ocean too
    ok0, why0, _ = _gate(_cfg(reserve=0.0, regime=0.40), book, cash=cash,
                         category=cb.OCEAN, want=TICKET)
    assert not ok0 and why0 == "reserve_breached"


def test_ocean_stops_when_its_pool_is_spent():
    cfg = _cfg()
    book = {f"O{i}.NS": _pos(f"O{i}.NS", POOL / 5, tags=["ocean"]) for i in range(5)}
    ok, why, _ = _gate(cfg, book, cash=BOOK - POOL, category=cb.OCEAN, want=TICKET)
    assert not ok and why == "ocean_reserve_full"
    # and a part-spent pool opens no more than what is left of it
    book = {"O1.NS": _pos("O1.NS", POOL - 2_00_000.0, tags=["ocean"])}
    ok, _, qty = _gate(cfg, book, cash=BOOK - POOL, category=cb.OCEAN,
                       want=10_00_000.0)
    assert ok and qty * 100.0 <= 2_00_000.0 + 1


def test_ocean_positions_do_not_eat_the_other_segments_room():
    """Others are measured on their own cost: Ocean spending its pool does
    not shrink momentum's limit (it already left that 5% alone)."""
    cfg = _cfg()
    book = {"M.NS": _pos("M.NS", 0.90 * BOOK),
            "O1.NS": _pos("O1.NS", POOL, tags=["ocean"])}
    # cash left = 100% - 90% - 5% = 5% of the book, all of it outside the pool
    ok, _, qty = _gate(cfg, book, cash=0.05 * BOOK, want=50_00_000.0)
    assert ok and qty * 100.0 == pytest.approx(0.05 * BOOK, rel=0.01)


def test_with_no_reserve_the_gate_is_exactly_the_old_one():
    """Mutation guard both ways: the same books give the same answers as the
    pre-order gate when the reserve is 0."""
    cfg = _cfg(reserve=0.0, regime=0.20)
    for spent, cash in ((0.70, 0.30), (0.79, 0.21), (0.81, 0.19)):
        book = {"M.NS": _pos("M.NS", spent * BOOK)}
        got = _gate(cfg, book, cash=cash * BOOK)
        cap = 0.80 * BOOK
        if spent * BOOK >= cap:
            assert got[:2] == (False, "reserve_breached")
        else:
            assert got[0] and got[2] * 100.0 <= min(4_00_000.0, cap - spent * BOOK) + 1


# ------------------------------------------------------------- rotation

def test_rotation_counts_the_pool_as_cash_other_buys_cannot_spend(tmp_path, monkeypatch):
    """Cash Rs 30 L, a strong momentum pick, a near-target holding. With no
    reserve the pick is funded from cash and nothing is sold. With the 5%
    pool, only about Rs 5 L of that cash is the momentum pass's, so the
    pick's shortfall is real and the near-target holding is rotated - and
    after the scan the pool is still in cash."""
    from trading.tests.test_audit_s4_s9_2026_10_02 import _near_target, _scan_engine

    def run(reserve):
        e = _scan_engine(tmp_path / f"r{reserve}", monkeypatch, event=None)
        e.cfg.ocean_enabled = False
        e.cfg.ocean_reserve_pct = reserve
        e.portfolio.positions.clear()
        old = _near_target("OLD.NS")
        old.qty = 20_000                                     # Rs 20 L at cost
        e.portfolio.positions["OLD.NS"] = old
        e.portfolio.positions["HELD.NS"] = _pos("HELD.NS", 4_50_00_000.0)
        e.portfolio.cash = 30_00_000.0
        e.scan()
        rot = [t.ticker for t in e.portfolio.trades if t.reason == "ROTATION_EXIT"]
        return e, rot

    e0, rot0 = run(0.0)
    assert rot0 == []
    assert "UPP.NS" in e0.portfolio.positions
    e5, rot5 = run(0.05)
    eq = e5.portfolio.cash + sum(p.qty * p.entry_price
                                 for p in e5.portfolio.positions.values())
    # the pool is still cash after the momentum pass...
    assert e5.portfolio.cash >= 0.05 * eq * 0.98
    # ...the pick was bought, and only because rotation freed cash outside it
    # (measured: no reserve -> nothing sold, cash Rs 4.8 L left; 5% reserve ->
    # OLD.NS sold, the same Rs 25 L pick bought, cash Rs 28.5 L left)
    assert rot5 == ["OLD.NS"]
    assert "UPP.NS" in e5.portfolio.positions
