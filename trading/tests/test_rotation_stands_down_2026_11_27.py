"""XR-052 / EXR-10: rotation never sells a winner for a buy that cannot happen.

Owner's choice 2026-11-27, from an options card: "Only sell when the new buy can
actually go through." Re-confirmed 2026-12-02 (MARS Upgrade Table row S11):
"check the buy first, ... in today's picks if there is anything to buy, only
then it should".

HISTORY. The 27 Nov version added a read-only pre-check,
risk.blocked_regardless_of_cash, that rotation called before selling. In
production it could catch only the kill switch: it read a price key real picks
never carry (every pick priced at Rs 1), an owner flag positions never carry
(every holding counted as sold for the sector gates), and the flat Rs 1.25 L
ticket instead of the slab/Kelly one. Its unit tests passed because they fed it
the shapes it expected, not the ones the engine produces. It is removed.

NOW (2026-12-03). Rotation rehearses the opening loop - the very same
_plan_entry the loop books with - on a copy of the book, with each candidate
sale applied at its live price less selling costs, and sells only when that
lets today's picks buy more. Every scenario the old file pinned is kept here,
driven through the real rotation with picks shaped as scan() builds them.
"""
from datetime import datetime

import pytest

from trading import fees
from trading import risk as R
from trading.config import Config
from trading.costs import slippage_price
from trading.engine import TradingEngine
from trading.paper import PaperPosition, Portfolio

NOW = datetime(2026, 11, 27, 10, 30)
MOM = "nifty200_momentum"


def _pos(ticker, qty, price, *, sector, target, tags=()):
    return PaperPosition(ticker=ticker, qty=qty, entry_price=price, entry_date=NOW,
                         sector=sector, peak_price=price, entry_score=80.0,
                         reasoning="fixture", mode=MOM, target_price=target,
                         tags=list(tags))


def _book(tmp_path, monkeypatch, *, cash=50_000.0, old_sector="IT", sector_cap=None,
          quotes=None, extra=()):
    """A Rs 5 Cr book like the live one: a Rs 4.9 Cr holding of the owner's own
    (never rotated), OLD.NS near its target (Rs 1 L at cost, 95% of the way),
    little cash, and one strong pick NEW.NS in IT."""
    cfg = Config(state_dir=str(tmp_path), mode=MOM)
    cfg.apply_mode_preset()
    cfg.category_budgets_enabled = False        # the share rule has its own tests
    cfg.sector_map = {**cfg.sector_map, "NEW.NS": "IT", "OLD.NS": old_sector,
                      "FILL.NS": "Energy"}
    if sector_cap is not None:
        cfg.max_sector_positions = sector_cap
    p = Portfolio.fresh(cfg)
    p.cash = cash
    p.positions["FILL.NS"] = _pos("FILL.NS", 4_90_000, 100.0, sector="Energy",
                                  target=200.0, tags=("owner_pick",))
    p.positions["OLD.NS"] = _pos("OLD.NS", 1_000, 100.0, sector=old_sector, target=120.0)
    for pos in extra:
        cfg.sector_map[pos.ticker] = pos.sector
        p.positions[pos.ticker] = pos
    e = TradingEngine(cfg, p)
    table = {"OLD.NS": 119.0, "NEW.NS": 1000.0, **(quotes or {})}
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None:
                        {t: table[t] for t in tickers if t in table})
    return e


def _pick(score=85.0, price=1000.0, ticker="NEW.NS"):
    """A pick as scan() builds it: ticker, score, its last close."""
    return {"ticker": ticker, "score": score, "last_close": price,
            "reasoning": "fixture pick"}


def _rows(e, action):
    return [r for r in e.portfolio.decision_journal if r.get("action") == action]


def _nothing_sold(e, before_positions, before_cash):
    assert dict(e.portfolio.positions) == before_positions, "nothing may be sold"
    assert e.portfolio.cash == before_cash
    assert not e.portfolio.trades, "no round trip of costs may be booked"


# ------------------------------------------------------- the rule itself

def test_a_sale_is_made_when_it_lets_the_pick_open(tmp_path, monkeypatch):
    e = _book(tmp_path, monkeypatch)
    assert e._rotation_exits([_pick()], NOW) == ["OLD.NS"]
    line = _rows(e, "ROTATION_EXIT")[-1]
    assert line["enables"] == ["NEW.NS"] and line["fund_ticker"] == "NEW.NS"
    assert line["refused_before"]["NEW.NS"]                  # why it could not buy before
    assert e.portfolio.cash >= 1_50_000                      # the ticket is now there


def test_nothing_is_sold_when_the_pick_opens_without_a_sale(tmp_path, monkeypatch):
    e = _book(tmp_path, monkeypatch, cash=30_00_000.0)       # above the 5% floor too
    before = (dict(e.portfolio.positions), e.portfolio.cash)
    assert e._rotation_exits([_pick()], NOW) == []
    _nothing_sold(e, *before)


# ------------------------------------- what cash cannot fix: nothing sold

@pytest.mark.parametrize("case,expect", [
    ("kill_switch", "kill_switch_active"),
    ("no_edge", "no_estimated_edge"),
])
def test_a_buy_cash_cannot_fix_sells_nothing_and_says_why(tmp_path, monkeypatch, case, expect):
    e = _book(tmp_path, monkeypatch)
    pick = _pick()
    if case == "kill_switch":
        e.risk.kill_switch = True
    else:
        pick["score"] = e.cfg.min_score_to_enter              # at the floor: no edge
    before = (dict(e.portfolio.positions), e.portfolio.cash)
    assert e._rotation_exits([pick], NOW) == []
    _nothing_sold(e, *before)
    row = _rows(e, "ROTATION_STOOD_DOWN")[-1]
    assert row["waiting"]["NEW.NS"] == expect


def test_a_share_dearer_than_the_cash_the_sale_frees_sells_nothing(tmp_path, monkeypatch):
    """PRE-CHECK DEFECT A: the old check priced every pick at Rs 1, so a
    Rs 2 L share passed it and the holding was sold for a buy that could not
    fill. The rehearsal prices the pick at its real live price."""
    e = _book(tmp_path, monkeypatch, quotes={"NEW.NS": 2_00_000.0})
    before = (dict(e.portfolio.positions), e.portfolio.cash)
    assert e._rotation_exits([_pick(price=2_00_000.0)], NOW) == []
    _nothing_sold(e, *before)


def test_selling_another_sector_does_not_free_a_full_one(tmp_path, monkeypatch):
    held_it = _pos("ITX.NS", 1_000, 100.0, sector="IT", target=300.0)   # not near target
    e = _book(tmp_path, monkeypatch, old_sector="Pharma", sector_cap=1, extra=(held_it,),
              quotes={"ITX.NS": 100.0})
    before = (dict(e.portfolio.positions), e.portfolio.cash)
    assert e._rotation_exits([_pick()], NOW) == []
    _nothing_sold(e, *before)
    assert _rows(e, "ROTATION_STOOD_DOWN")[-1]["waiting"]["NEW.NS"] == "sector_cap_reached"


def test_a_sector_slot_freed_by_the_sale_counts(tmp_path, monkeypatch):
    """Selling a same-sector holding really does free the slot - the one case
    where the sale genuinely helps the sector gate."""
    e = _book(tmp_path, monkeypatch, old_sector="IT", sector_cap=1)
    assert e._rotation_exits([_pick()], NOW) == ["OLD.NS"]


def test_the_owners_own_holdings_are_never_counted_as_sold(tmp_path, monkeypatch):
    """PRE-CHECK DEFECT B: the old check looked for an owner flag positions do
    not carry (owner picks are a TAG), so it treated the owner's holdings as
    sold and a full sector read as free."""
    mine = _pos("MINE.NS", 1_000, 100.0, sector="IT", target=120.0, tags=("owner_pick",))
    e = _book(tmp_path, monkeypatch, old_sector="Pharma", sector_cap=1, extra=(mine,),
              quotes={"MINE.NS": 119.0})
    before = (dict(e.portfolio.positions), e.portfolio.cash)
    assert e._rotation_exits([_pick()], NOW) == []
    _nothing_sold(e, *before)


def test_a_sale_is_counted_after_its_costs(tmp_path, monkeypatch):
    """The old arithmetic counted a sale at its GROSS value. Here the gross
    sale would cover the buy and the money that really reaches cash (after
    slippage and charges) would not: nothing is sold."""
    e = _book(tmp_path, monkeypatch)
    cfg = e.cfg
    old = e.portfolio.positions["OLD.NS"]
    credit = fees.prepare_exit(e.portfolio, old, old.qty,
                               slippage_price(119.0, "SELL", cfg), NOW, cfg)[0]["cash_credit"]
    gross = old.qty * 119.0
    fill = slippage_price(1000.0, "BUY", cfg)
    need = fees.entry_total(150, fill, cfg.mode, NOW, "NEW.NS")   # the Rs 1.5 L minimum, rounded up
    e.portfolio.cash = need - (credit + gross) / 2
    assert e.portfolio.cash + gross > need > e.portfolio.cash + credit
    before = (dict(e.portfolio.positions), e.portfolio.cash)
    assert e._rotation_exits([_pick()], NOW) == []
    _nothing_sold(e, *before)


def test_a_rehearsal_that_cannot_run_sells_nothing(tmp_path, monkeypatch):
    """FLIPPED 2026-12-03 (owner order 2026-12-02, row S11). The 27 Nov test
    here was 'a read failure never stops a rotation': the pre-check could fail
    and the winner was sold anyway. Under 'check the buy first' a check that
    cannot run is not a check that passed."""
    e = _book(tmp_path, monkeypatch)
    monkeypatch.setattr(e, "_simulate_opens",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    before = (dict(e.portfolio.positions), e.portfolio.cash)
    assert e._rotation_exits([_pick()], NOW) == []          # and it does not raise
    _nothing_sold(e, *before)
    assert _rows(e, "ROTATION_STOOD_DOWN")[-1]["rehearsal_error"] == "RuntimeError"


def test_the_rehearsal_changes_nothing_on_the_real_book_or_pick(tmp_path, monkeypatch):
    e = _book(tmp_path, monkeypatch)
    e.risk.kill_switch = True                     # so no sale follows the rehearsal
    pick = _pick()
    pick_before = dict(pick)
    positions_before = {t: p.to_dict() for t, p in e.portfolio.positions.items()}
    e._rotation_exits([pick], NOW)
    assert pick == pick_before                    # no quote, size or stop notes added
    assert {t: p.to_dict() for t, p in e.portfolio.positions.items()} == positions_before


# --------------------------------------- the owner's cash-floor rule (b)

def test_the_cash_floor_rule_frees_a_ticket_when_a_pick_passes(tmp_path, monkeypatch):
    """Owner rule 2026-09-10 (b): cash under 5% of the book frees a ticket.
    Kept, gated by row S11: today's pick passes the full rehearsal."""
    e = _book(tmp_path, monkeypatch, cash=20_00_000.0)      # 4% of a Rs 5 Cr book
    assert e._rotation_exits([_pick()], NOW) == ["OLD.NS"]
    line = _rows(e, "ROTATION_EXIT")[-1]
    assert line["short_of"] == "cash_floor" and line["fund_ticker"] == "NEW.NS"
    assert _rows(e, "ROTATION_CASH_TRIGGER")


def test_the_cash_floor_rule_sells_nothing_when_no_pick_passes(tmp_path, monkeypatch):
    e = _book(tmp_path, monkeypatch, cash=20_00_000.0)
    e.risk.kill_switch = True
    before = (dict(e.portfolio.positions), e.portfolio.cash)
    assert e._rotation_exits([_pick()], NOW) == []
    _nothing_sold(e, *before)


# ------------------------------------------------------- dead code is gone

def test_the_old_pre_check_is_gone():
    """A control that cannot fire must not stay in the code looking live (the
    R-10 / F-009 precedent)."""
    assert not hasattr(R, "blocked_regardless_of_cash")
