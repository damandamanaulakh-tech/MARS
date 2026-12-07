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


# ------------------------------- review of 3 Dec: three defects, each pinned

def test_the_rest_of_the_book_is_valued_at_the_scans_marks(tmp_path, monkeypatch):
    """REVIEW FINDING 1 (3 Dec). The rehearsal valued the whole book at the
    rotation's fresher quotes while the opening loop sizes with the scan's own
    marks. Here a large holding B is up 2% since the scan marked it: at the
    fresh price the deploy cap had room and A was sold; at the scan's marks
    (what the loop uses) the pick is refused. Nothing may be sold."""
    from trading import decision_evidence as de
    cfg = Config(state_dir=str(tmp_path), mode=MOM)
    cfg.apply_mode_preset()
    cfg.category_budgets_enabled = False
    cfg.cash_reserve_pct = 0.20                     # correction reserve
    cfg.sector_map = {**cfg.sector_map, "NEW.NS": "IT", "A.NS": "Pharma",
                      "B.NS": "Energy", "FILL.NS": "Auto"}
    p = Portfolio.fresh(cfg)
    p.positions["FILL.NS"] = _pos("FILL.NS", 1_00_000, 100.0, sector="Auto", target=200.0,
                                  tags=("owner_pick",))
    p.positions["A.NS"] = _pos("A.NS", 3000, 100.0, sector="Pharma", target=120.0)
    p.positions["B.NS"] = _pos("B.NS", 3_00_000, 100.0, sector="Energy", target=200.0)
    p.cash = 95_18_000.0
    e = TradingEngine(cfg, p)
    live = {"A.NS": 119.0, "B.NS": 102.0, "NEW.NS": 1000.0}
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None:
                        {t: live[t] for t in tickers if t in live})
    marks = {"A.NS": 119.0, "B.NS": 100.0, "FILL.NS": 100.0}     # the scan's marks
    ctx = {"quotes": {"NEW.NS": 1000.0}, "marks": dict(marks), "ifr_snapshot": None,
           "regime": None}
    pick = _pick()
    pick["decision"] = de.new("NEW.NS", MOM, "scan", NOW, None)
    before = (dict(e.portfolio.positions), e.portfolio.cash)
    assert e._rotation_exits([pick], NOW, ctx=ctx) == []
    _nothing_sold(e, *before)
    # and the loop itself, after selling A at its live price, would refuse:
    old = e.portfolio.positions["A.NS"]
    credit = fees.prepare_exit(e.portfolio, old, old.qty,
                               slippage_price(119.0, "SELL", cfg), NOW, cfg)[0]["cash_credit"]
    without_a = {t: x for t, x in e.portfolio.positions.items() if t != "A.NS"}
    pk = _pick()
    pk["decision"] = de.new("NEW.NS", MOM, "scan", NOW, None)
    with de.capture(pk["decision"]):
        plan = e._plan_entry(pk, cfg=cfg, quotes=ctx["quotes"], marks=marks, mk=None,
                             ifr_snapshot=None, regime=None, now=NOW, history={},
                             cash=e.portfolio.cash + credit, positions=without_a,
                             dry_run=True)
    assert not plan["ok"]


def _fully_deployed(tmp_path, monkeypatch, *, cash, n=4):
    """Rs 5 Cr book with the 5% Ocean pool held back, a Rs 4.5 Cr owner
    holding and n near-target holdings of Rs 3 L each."""
    cfg = Config(state_dir=str(tmp_path), mode=MOM)
    cfg.apply_mode_preset()
    cfg.category_budgets_enabled = False
    cfg.ocean_reserve_pct = 0.05
    cfg.sector_map = {**cfg.sector_map, "NEW.NS": "IT", "FILL.NS": "Energy"}
    p = Portfolio.fresh(cfg)
    p.cash = cash
    p.positions["FILL.NS"] = _pos("FILL.NS", 4_50_000, 100.0, sector="Energy", target=200.0,
                                  tags=("owner_pick",))
    table = {"NEW.NS": 1000.0, "FILL.NS": 100.0}
    names = ["A.NS", "B.NS", "C.NS", "D.NS"][:n]
    for t in names:
        cfg.sector_map[t] = "Pharma"
        p.positions[t] = _pos(t, 3000, 100.0, sector="Pharma", target=120.0)
        table[t] = 119.0
    e = TradingEngine(cfg, p)
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None:
                        {t: table[t] for t in tickers if t in table})
    return e


def test_two_sales_are_made_together_when_one_is_not_enough(tmp_path, monkeypatch):
    """REVIEW FINDING 2 (3 Dec). Cash under the unspent Ocean pool: no single
    sale lets the pick open, two together do. The old one-at-a-time plan sold
    nothing and journaled that no sale would help. Now the fewest holdings
    that together let the pick buy are sold - and no more."""
    e = _fully_deployed(tmp_path, monkeypatch, cash=20_00_000.0)
    sold = e._rotation_exits([_pick()], NOW)
    assert len(sold) == 2 and set(sold) <= {"A.NS", "B.NS", "C.NS", "D.NS"}
    lines = _rows(e, "ROTATION_EXIT")[-2:]
    assert all(r["enables"] == ["NEW.NS"] for r in lines)
    assert lines[0]["together_with"] == [lines[1]["ticker"]]
    assert lines[1]["together_with"] == [lines[0]["ticker"]]
    assert "together with the sale of" in lines[0]["why"]
    # the pick really opens on the book the sales left
    from trading import decision_evidence as de
    pk = _pick()
    pk["decision"] = de.new("NEW.NS", MOM, "scan", NOW, None)
    with de.capture(pk["decision"]):
        plan = e._plan_entry(pk, cfg=e.cfg, quotes={"NEW.NS": 1000.0}, marks={}, mk=None,
                             ifr_snapshot=None, regime=None, now=NOW, history={},
                             dry_run=True)
    assert plan["ok"]


def test_a_group_is_not_started_when_one_of_its_sales_cannot_be_made(tmp_path, monkeypatch):
    """The two sales were rehearsed as one: if the second one's quote is no
    longer executable when selling begins, the first is not sold either."""
    e = _fully_deployed(tmp_path, monkeypatch, cash=20_00_000.0)
    from trading import engine as E
    real = E.qe.executable
    seen: dict = {}

    def executable(batch, t, when):
        seen[t] = seen.get(t, 0) + 1
        # B's quote is read by the quote filter, then by the planner; from the
        # third read on (the check just before selling) it has expired.
        if t == "B.NS" and seen[t] > 2:
            return False
        return real(batch, t, when)
    monkeypatch.setattr(E.qe, "executable", executable)
    before = (dict(e.portfolio.positions), e.portfolio.cash)
    assert e._rotation_exits([_pick()], NOW) == []
    _nothing_sold(e, *before)


def test_a_sale_line_gives_the_reason_just_before_that_sale(tmp_path, monkeypatch):
    """REVIEW FINDING 3 (3 Dec). Sector cap 1: Y (IT) was first refused for the
    full IT sector, which A's sale cleared; B's later sale only paid for Y.
    B's line used to blame the sector cap (the reason before ANY sale)."""
    cfg = Config(state_dir=str(tmp_path), mode=MOM)
    cfg.apply_mode_preset()
    cfg.category_budgets_enabled = False
    cfg.max_sector_positions = 1
    cfg.sector_map = {**cfg.sector_map, "X.NS": "Pharma", "Y.NS": "IT", "A.NS": "IT",
                      "B.NS": "Auto", "FILL.NS": "Energy"}
    p = Portfolio.fresh(cfg)
    p.cash = 50_000.0
    p.positions["FILL.NS"] = _pos("FILL.NS", 4_90_000, 100.0, sector="Energy", target=200.0,
                                  tags=("owner_pick",))
    p.positions["A.NS"] = _pos("A.NS", 1500, 100.0, sector="IT", target=120.0)
    p.positions["B.NS"] = _pos("B.NS", 1500, 100.0, sector="Auto", target=120.0)
    e = TradingEngine(cfg, p)
    live = {"A.NS": 119.5, "B.NS": 119.0, "X.NS": 1000.0, "Y.NS": 1000.0}
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None:
                        {t: live[t] for t in tickers if t in live})
    picks = [_pick(ticker="X.NS"), _pick(score=84.0, ticker="Y.NS")]
    assert e._rotation_exits(picks, NOW) == ["A.NS", "B.NS"]
    by = {r["ticker"]: r for r in _rows(e, "ROTATION_EXIT")}
    assert by["A.NS"]["enables"] == ["X.NS"]
    assert by["B.NS"]["enables"] == ["Y.NS"]
    assert by["B.NS"]["refused_before"]["Y.NS"] != "sector_cap_reached"
    assert by["B.NS"]["short_of"] == "cash"


def _spy_quotes(e, monkeypatch, table):
    calls: list = []

    def fetch(tickers, upstox_client=None):
        calls.append(sorted(tickers))
        return {t: table[t] for t in tickers if t in table}
    monkeypatch.setattr("trading.engine.routed_fetch_quotes", fetch)
    return calls


def test_a_pick_no_sale_can_help_costs_no_holding_quote(tmp_path, monkeypatch):
    """Review of 3 Dec: on a kill-switch day with plenty of cash the rotation
    used to fetch every holding's quote, write ROTATION_HELD_NO_QUOTE ('cannot
    be bought from cash' - false) and rehearse every sale. A refusal no sale
    can change now stands the rotation down at once, with the reason."""
    e = _book(tmp_path, monkeypatch, cash=2_00_00_000.0)
    calls = _spy_quotes(e, monkeypatch, {"OLD.NS": 119.0, "NEW.NS": 1000.0})
    e.risk.kill_switch = True
    assert e._rotation_exits([_pick()], NOW) == []
    assert not any("OLD.NS" in c for c in calls)       # no holding quote fetched
    assert not _rows(e, "ROTATION_HELD_NO_QUOTE")
    assert _rows(e, "ROTATION_STOOD_DOWN")[-1]["waiting"] == {"NEW.NS": "kill_switch_active"}


def test_a_throttled_pick_is_not_short_of_money(tmp_path, monkeypatch):
    """Review of 3 Dec: the IFR/drawdown throttle halves a ticket on most
    days, and the rehearsal read that half as 'short of money', so rotation
    fetched every holding's quote and re-ran the rehearsal for nothing. The
    rehearsal now books the throttled size (as the loop does) and calls a pick
    short only by what cash or its share held back."""
    from types import SimpleNamespace
    e = _book(tmp_path, monkeypatch, cash=2_00_00_000.0)
    monkeypatch.setattr("trading.sizing.position_notional_for",
                        lambda cfg, eq, score=None, close=None: (6_00_000.0, {"mode": "slab"}))
    ctx = {"quotes": {"NEW.NS": 1000.0}, "marks": {}, "regime": None,
           "ifr_snapshot": SimpleNamespace(sizing_multiplier=0.5)}
    opened, refused, invested, short = e._simulate_opens(
        [_pick()], cash=e.portfolio.cash, positions=dict(e.portfolio.positions),
        ctx=ctx, mk=None, history={}, now=NOW)
    assert opened == ["NEW.NS"] and invested["NEW.NS"] < 3_10_000      # throttled ~Rs 3 L
    assert short["NEW.NS"] == 0.0
    calls = _spy_quotes(e, monkeypatch, {"OLD.NS": 119.0, "NEW.NS": 1000.0})
    assert e._rotation_exits([_pick()], NOW, ctx=ctx) == []
    assert not any("OLD.NS" in c for c in calls)


def test_the_rehearsal_counts_the_intraday_cap_on_its_copy(tmp_path, monkeypatch):
    """The 10-position Intraday cap is counted on the rehearsal's copy of the
    book: a pick the rehearsal opens takes a slot for the next one."""
    from trading import engine as E
    e = _book(tmp_path, monkeypatch, cash=2_00_00_000.0)
    e.cfg.mode = "intraday"
    e.cfg.apply_mode_preset()
    e.cfg.category_budgets_enabled = False
    e.cfg.intraday_max_positions = 2
    monkeypatch.setattr(E.ir, "auto_entry_allowed", lambda *a, **k: True)
    held = dict(e.portfolio.positions)
    held["IDAY.NS"] = PaperPosition(ticker="IDAY.NS", qty=100, entry_price=1000.0,
                                    entry_date=NOW, sector="IT", peak_price=1000.0,
                                    entry_score=80.0, reasoning="fixture", mode="intraday")
    picks = [_pick(score=90.0, ticker="X.NS"), _pick(score=89.0, ticker="Y.NS")]
    ctx = {"quotes": {"X.NS": 1000.0, "Y.NS": 1000.0}, "marks": {}, "regime": None,
           "ifr_snapshot": None}
    opened, refused, _inv, _short = e._simulate_opens(
        picks, cash=e.portfolio.cash, positions=held, ctx=ctx, mk=None,
        history={}, now=NOW)
    assert opened == ["X.NS"]
    assert refused == {"Y.NS": "intraday_position_cap"}
    assert "X.NS" not in e.portfolio.positions          # the real book is untouched


@pytest.mark.parametrize("reason,unfixable", [
    ("kill_switch_active", True), ("no_estimated_edge", True),
    ("invalid_proposed_stop", True), ("intraday_entry_deadline", True),
    ("quote_unavailable_or_non_executable", True), ("rehearsal_failed:KeyError", True),
    # a sale can change each of these:
    ("below_min_value_150000", False), ("reserve_breached", False),
    ("ocean_reserve_full", False), ("category_budget_full", False),
    ("sector_cap_reached", False), ("sector_exposure_cap", False),
    ("portfolio_heat_cap", False), ("costs_cash_short", False), ("no_headroom", False),
    ("qty_zero", False), ("intraday_position_cap", False),
    ("throttle_zero_qty (ifr=0.5)", False),   # a ticket held tiny by cash
    (None, False),
])
def test_which_refusals_no_sale_can_change(reason, unfixable):
    assert TradingEngine._sale_cannot_fix(reason) is unfixable


# ------------------------- second review of 3 Dec: the plan stays truthful

def test_a_later_sale_never_drops_the_pick_an_earlier_sale_was_made_for(tmp_path, monkeypatch):
    """Sector cap 1. Selling A lets P2 open. Selling B as well would free the
    IT slot, so P1 (earlier in the order, a big ticket) would take the cash
    and P2 would no longer open - while A's record still said 'the sale let
    P2 open'. A later sale may add buys, never undo one already planned."""
    cfg = Config(state_dir=str(tmp_path), mode=MOM)
    cfg.apply_mode_preset()
    cfg.category_budgets_enabled = False
    cfg.max_sector_positions = 1
    cfg.sector_map = {**cfg.sector_map, "P1.NS": "IT", "P2.NS": "Auto", "A.NS": "Pharma",
                      "B.NS": "IT", "FILL.NS": "Energy"}
    p = Portfolio.fresh(cfg)
    p.cash = 50_000.0
    p.positions["FILL.NS"] = _pos("FILL.NS", 4_90_000, 100.0, sector="Energy", target=200.0,
                                  tags=("owner_pick",))
    p.positions["A.NS"] = _pos("A.NS", 3000, 100.0, sector="Pharma", target=120.0)
    p.positions["B.NS"] = _pos("B.NS", 3000, 100.0, sector="IT", target=120.0)
    e = TradingEngine(cfg, p)
    live = {"A.NS": 119.9, "B.NS": 119.0, "P1.NS": 1000.0, "P2.NS": 1000.0}
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None:
                        {t: live[t] for t in tickers if t in live})
    monkeypatch.setattr("trading.sizing.position_notional_for",
                        lambda cfg, eq, score=None, close=None:
                        ((25_00_000.0 if score == 90.0 else 1_50_000.0), {"mode": "slab"}))
    picks = [_pick(score=90.0, ticker="P1.NS"), _pick(score=85.0, ticker="P2.NS")]
    sold = e._rotation_exits(picks, NOW)
    assert "A.NS" in sold and "B.NS" not in sold
    named = {x for r in _rows(e, "ROTATION_EXIT") for x in r["enables"]}
    assert named == {"P2.NS"}
    # every pick a sale's record names really opens on the book the sales left
    opened, _refused, _inv, _short = e._simulate_opens(
        picks, cash=e.portfolio.cash, positions=dict(e.portfolio.positions),
        ctx={"quotes": {"P1.NS": 1000.0, "P2.NS": 1000.0}, "marks": {},
             "ifr_snapshot": None, "regime": None}, mk=None, history={}, now=NOW)
    assert named <= set(opened)


def _abc_book(tmp_path, monkeypatch):
    cfg = Config(state_dir=str(tmp_path), mode=MOM)
    cfg.apply_mode_preset()
    cfg.category_budgets_enabled = False
    cfg.ocean_reserve_pct = 0.05
    cfg.sector_map = {**cfg.sector_map, "NEW.NS": "IT", "FILL.NS": "Energy",
                      "A.NS": "Pharma", "B.NS": "Pharma", "C.NS": "Pharma"}
    p = Portfolio.fresh(cfg)
    p.cash = 20_00_000.0
    p.positions["FILL.NS"] = _pos("FILL.NS", 4_50_000, 100.0, sector="Energy", target=200.0,
                                  tags=("owner_pick",))
    for t, q in (("A.NS", 1700), ("B.NS", 1700), ("C.NS", 4200)):
        p.positions[t] = _pos(t, q, 100.0, sector="Pharma", target=120.0)
    e = TradingEngine(cfg, p)
    table = {"NEW.NS": 1000.0, "FILL.NS": 100.0, "A.NS": 119.9, "B.NS": 119.5, "C.NS": 119.0}
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None:
                        {t: table[t] for t in tickers if t in table})
    return e


def test_a_group_the_limit_stopped_trimming_is_not_sold(tmp_path, monkeypatch):
    """Third review, 7 Dec: with the limit reached part-way through trimming,
    the untrimmed group [A, B, C] was sold although A and C were enough."""
    e = _abc_book(tmp_path, monkeypatch)
    monkeypatch.setattr(TradingEngine, "ROTATION_MAX_REHEARSALS", 7)
    before = (dict(e.portfolio.positions), e.portfolio.cash)
    assert e._rotation_exits([_pick()], NOW) == []
    _nothing_sold(e, *before)
    assert _rows(e, "ROTATION_PLAN_CAPPED") and not _rows(e, "ROTATION_STOOD_DOWN")


def test_the_cash_floor_rule_has_its_own_rehearsal_budget(tmp_path, monkeypatch):
    """Third review, 7 Dec: a fruitless pass above could use up the whole
    budget, so the owner's 5% cash rule (b) never ran."""
    e = _book(tmp_path, monkeypatch, cash=20_00_000.0)      # 4% of the book
    monkeypatch.setattr(TradingEngine, "ROTATION_MAX_REHEARSALS", 1)
    assert e._rotation_exits([_pick()], NOW) == ["OLD.NS"]
    assert _rows(e, "ROTATION_EXIT")[-1]["short_of"] == "cash_floor"


def test_a_limit_reached_in_the_cash_floor_rule_is_journaled(tmp_path, monkeypatch):
    """With no rehearsal allowed both the search and the 5% rule reach the
    limit; nothing is sold and the line says the 5% rule ran and stopped too."""
    e = _book(tmp_path, monkeypatch, cash=20_00_000.0)
    monkeypatch.setattr(TradingEngine, "ROTATION_MAX_REHEARSALS", 0)
    before = (dict(e.portfolio.positions), e.portfolio.cash)
    assert e._rotation_exits([_pick()], NOW) == []
    _nothing_sold(e, *before)
    row = _rows(e, "ROTATION_PLAN_CAPPED")[-1]
    assert row["cash_floor_rule_ran"] is True
    assert row["cash_floor_rule_capped"] is True
    assert row["planned"] == [] and row["planned_by_cash_floor_rule"] == []
    assert "also reached its limit" in row["why"]


def _cash_floor_book(tmp_path, monkeypatch):
    """Cash 4% of the book (under the 5% floor), NEW.NS opens without any sale,
    and three near-target holdings: only the 5% rule can sell anything."""
    extra = (_pos("X1.NS", 1_000, 100.0, sector="Pharma", target=120.0),
             _pos("X2.NS", 1_000, 100.0, sector="Pharma", target=120.0))
    return _book(tmp_path, monkeypatch, cash=20_00_000.0, extra=extra,
                 quotes={"X1.NS": 118.5, "X2.NS": 118.0})


def test_the_cash_floor_rule_after_the_limit_is_named_in_the_journal(tmp_path, monkeypatch):
    """Fourth review, 7 Dec: when the search reaches the limit and the 5% rule
    then plans sales with its own allowance, the line names those sales as the
    5% rule's, counts its rehearsals, and does not claim no holding was tried."""
    e = _cash_floor_book(tmp_path, monkeypatch)
    monkeypatch.setattr(TradingEngine, "ROTATION_MAX_REHEARSALS", 3)
    sold = e._rotation_exits([_pick()], NOW)
    assert sold == ["OLD.NS", "X1.NS"]
    row = _rows(e, "ROTATION_PLAN_CAPPED")[-1]
    assert row["planned_before_limit"] == []
    assert row["planned_by_cash_floor_rule"] == ["OLD.NS", "X1.NS"]
    assert row["planned"] == ["OLD.NS", "X1.NS"]
    assert row["cash_floor_rule_ran"] is True and row["cash_floor_rule_capped"] is False
    assert row["rehearsals_cash_floor_rule"] >= 2
    assert row["rehearsals"] == row["rehearsals_search"] + row["rehearsals_cash_floor_rule"]
    assert "no further holding was considered" not in row["why"]
    assert "The 5% cash rule then ran" in row["why"] and "planned 2 sale(s)." in row["why"]


def test_the_cash_floor_rule_sells_the_same_with_or_without_the_limit(tmp_path, monkeypatch):
    """The same book at the production limit: the same two sales, and no
    limit line at all (the limit changed nothing that was sold)."""
    e = _cash_floor_book(tmp_path, monkeypatch)
    assert e._rotation_exits([_pick()], NOW) == ["OLD.NS", "X1.NS"]
    assert not _rows(e, "ROTATION_PLAN_CAPPED")


def test_a_group_keeps_the_holdings_nearest_their_target(tmp_path, monkeypatch):
    """No single sale is enough; A, B and C together are. Trimming the group
    drops members from the LOWEST progress up, so A (99.5% of the way) is sold
    with C rather than left held while B (97.5%) goes."""
    cfg = Config(state_dir=str(tmp_path), mode=MOM)
    cfg.apply_mode_preset()
    cfg.category_budgets_enabled = False
    cfg.ocean_reserve_pct = 0.05
    cfg.sector_map = {**cfg.sector_map, "NEW.NS": "IT", "FILL.NS": "Energy",
                      "A.NS": "Pharma", "B.NS": "Pharma", "C.NS": "Pharma"}
    p = Portfolio.fresh(cfg)
    p.cash = 20_00_000.0
    p.positions["FILL.NS"] = _pos("FILL.NS", 4_50_000, 100.0, sector="Energy", target=200.0,
                                  tags=("owner_pick",))
    for t, q in (("A.NS", 1700), ("B.NS", 1700), ("C.NS", 4200)):
        p.positions[t] = _pos(t, q, 100.0, sector="Pharma", target=120.0)
    e = TradingEngine(cfg, p)
    table = {"NEW.NS": 1000.0, "FILL.NS": 100.0, "A.NS": 119.9, "B.NS": 119.5, "C.NS": 119.0}
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None:
                        {t: table[t] for t in tickers if t in table})
    assert sorted(e._rotation_exits([_pick()], NOW)) == ["A.NS", "C.NS"]


def test_planning_stops_at_the_rehearsal_limit_and_says_so(tmp_path, monkeypatch):
    e = _fully_deployed(tmp_path, monkeypatch, cash=20_00_000.0)
    monkeypatch.setattr(TradingEngine, "ROTATION_MAX_REHEARSALS", 2)
    before = (dict(e.portfolio.positions), e.portfolio.cash)
    assert e._rotation_exits([_pick()], NOW) == []          # two sales needed, budget spent
    _nothing_sold(e, *before)
    row = _rows(e, "ROTATION_PLAN_CAPPED")[-1]
    assert row["rehearsals"] == 2 and row["rehearsals_search"] == 2
    assert row["cash_floor_rule_ran"] is False and row["planned_before_limit"] == []
    # and no line claims that no sale would help (third review, 7 Dec)
    assert not _rows(e, "ROTATION_STOOD_DOWN")


@pytest.mark.parametrize("c,expect", [
    ({"cash_floor": True, "refused_before": {}, "enables": []}, "cash_floor"),
    ({"refused_before": {"X": "category_budget_full"}, "enables": ["X"]}, "category_share"),
    ({"refused_before": {"X": "sector_cap_reached"}, "enables": ["X"]}, "sector"),
    ({"refused_before": {"X": "intraday_position_cap"}, "enables": ["X"]}, "intraday_slot"),
    ({"refused_before": {"X": "below_min_value_150000"}, "enables": ["X"]}, "cash"),
    ({"refused_before": {}, "enables": []}, "top_up"),
    # a group member in another sector only freed cash
    ({"refused_before": {"X": "sector_cap_reached"}, "enables": ["X"],
      "sector_freed": False}, "cash"),
])
def test_each_sale_says_what_it_freed(c, expect):
    assert TradingEngine._rotation_short_of(c) == expect
