"""The owner's six allocations constrain every real engine entry boundary."""
from copy import deepcopy
from datetime import datetime

import pytest

from trading import category_budget as cb
from trading.config import Config
from trading.engine import TradingEngine
from trading.paper import PaperPosition, Portfolio
from trading.portfolio_marks import remember
from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine

MOM = "nifty200_momentum"
NOW = datetime(2026, 11, 20, 6)
BOOK = 50_000_000.


def _config(tmp_path):
    cfg = Config(state_dir=str(tmp_path), mode=MOM)
    cfg.apply_mode_preset()
    cfg.cash_reserve_pct = 0.
    cfg.budget_share_momentum = .30
    cfg.budget_share_intraday = .10
    cfg.budget_share_short = .24
    cfg.budget_share_swing = .24
    cfg.budget_share_positional = .10
    cfg.budget_share_ocean = .02
    # 2026-11-30: the owner freed Momentum, Short, Swing and Positional from
    # the total-capital bar. This file's subject is the segment-budget
    # MECHANISM, so every bar is restored for it; the live default is pinned
    # in test_owner_bars_and_intraday_switch_2026_11_30.py.
    cfg.budget_capped_segments = tuple(cb.SHARE_FIELDS)
    return cfg


def _position(ticker, cost, mode=MOM, tags=()):
    pos = PaperPosition(ticker=ticker, qty=int(cost / 100.), entry_price=100.,
        entry_date=NOW, sector="Test", peak_price=100., entry_score=80.,
        reasoning="isolated allocation fixture", mode=mode, tags=list(tags),
        stop_price=90., target_price=120.)
    remember(pos, 100., "quote_response", NOW)
    return pos


def _engine(tmp_path, monkeypatch, positions, cash):
    cfg = _config(tmp_path)
    p = Portfolio.fresh(cfg)
    p.positions = {pos.ticker: pos for pos in positions}
    p.cash = cash
    e = TradingEngine(cfg, p)
    monkeypatch.setattr(e, "_trading_allowed", lambda now=None: True)
    return e


def _quotes(monkeypatch, values):
    monkeypatch.setattr("trading.engine.routed_fetch_quotes", lambda tickers, **k:
        {t: values[t] for t in tickers if t in values})


@pytest.mark.parametrize("spent,expected_buy", [(1_000_000., False), (800_000., True)])
def test_normal_scan_applies_the_ocean_share_and_explains_its_own_category(
        tmp_path, monkeypatch, spent, expected_buy):
    e = _scan_engine(tmp_path, monkeypatch, event=None)
    e.cfg.budget_share_ocean = .02
    e.cfg.rotation_auto_enabled = False
    e.portfolio.positions = {"OC.NS": _position("OC.NS", spent, tags=("ocean",))}
    e.portfolio.cash = BOOK - spent
    monkeypatch.setattr(e, "_breadth_gate_blocks", lambda *a, **k: True)
    def ocean(regime, history, universe, now):
        frame = history["UPP.NS"]
        return [{"ticker": "UPP.NS", "score": 80., "ocean": True,
                 "timing_pass": True, "components": {}, "history": frame,
                 "last_close": float(frame["Close"].iloc[-1]), "reasoning": "Ocean fixture"}]
    monkeypatch.setattr(e, "_ocean_picks", ocean)
    e.scan()
    assert ("UPP.NS" in e.portfolio.positions) == expected_buy
    if expected_buy:
        pos = e.portfolio.positions["UPP.NS"]
        assert "ocean" in pos.tags
        assert pos.qty * pos.entry_price <= e.cfg.ocean_position_value
        assert cb.used(e.portfolio.positions.values(), "ocean") <= .02 * BOOK
    else:
        refused = [s for s in e.portfolio.last_scan_skipped
                   if s["ticker"] == "UPP.NS"]
        assert refused == [{"ticker": "UPP.NS", "reason": "category_budget_full", "category": "ocean"}]
        record = next(row for row in e.portfolio.decision_journal
                      if row.get("action") == "CATEGORY_BUDGET_FULL")
        assert record["category"] == "ocean"
        assert record["share"] == .02
        assert not e.portfolio.trades


# 2026-12-03 (row S11): rotation now rehearses the real buy, and can_open
# measures a share against MARKED equity. With SWING.NS quoted 19.5% up the
# book is worth ~Rs 5.95 Cr, so a Rs 10 L Ocean holding left ~Rs 1.9 L of Ocean
# share - not full - and only cash was short (a sale of SWING.NS would really
# let the pick open). Rs 12 L makes Ocean genuinely full at marked value, which
# is what these two tests are about.
OCEAN_FULL = 1_200_000.


def test_ocean_full_cannot_rotate_an_unrelated_holding(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, [
        _position("OCEAN.NS", OCEAN_FULL, tags=("ocean", "owner_pick")),
        _position("SWING.NS", 48_950_000., mode="swing")], 50_000.)
    _quotes(monkeypatch, {"SWING.NS": 119.5, "OCEAN.NS": 119.})
    assert e._rotation_exits([{"ticker": "NEW.NS", "score": 80., "ocean": True, "last_close": 100.}], NOW) == []
    assert set(e.portfolio.positions) == {"OCEAN.NS", "SWING.NS"}
    assert not e.portfolio.trades


def test_ocean_rotation_can_free_its_own_share(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, [
        _position("OCEAN.NS", OCEAN_FULL, tags=("ocean",)),
        _position("SWING.NS", 48_950_000., mode="swing")], 50_000.)
    _quotes(monkeypatch, {"SWING.NS": 119.5, "OCEAN.NS": 119.})
    assert e._rotation_exits([{"ticker": "NEW.NS", "score": 80., "ocean": True, "last_close": 100.}], NOW) == ["OCEAN.NS"]
    assert "SWING.NS" in e.portfolio.positions
    assert e.portfolio.trades[-1].reason == "ROTATION_EXIT"
    line = next(row for row in e.portfolio.decision_journal if row.get("action") == "ROTATION_EXIT")
    assert line["short_of"] == "category_share" and line["fund_ticker"] == "NEW.NS"


@pytest.mark.parametrize("ocean_first", [False, True])
def test_mixed_scan_cannot_use_a_blocked_ocean_pick_to_sell_an_extra_name(tmp_path, monkeypatch, ocean_first):
    # Momentum has room for its 1.5L ticket; Ocean is full. Cash covers the
    # Momentum ticket already. The extra Ocean ticket must not create a sale.
    # 2026-12-03 (review of row S11): the picks carry their last close, as
    # scan() builds them - without it the rehearsal could not price them and
    # the test passed for that reason, not because Ocean is full - and the
    # Ocean holding is OCEAN_FULL, full at MARKED equity (see above).
    e = _engine(tmp_path, monkeypatch, [
        _position("OCEAN.NS", OCEAN_FULL, tags=("ocean", "owner_pick")),
        _position("SWING.NS", 48_640_000., mode="swing")], 160_000.)
    e.cfg.rotation_cash_trigger_pct = 0.
    _quotes(monkeypatch, {"SWING.NS": 119.5, "OCEAN.NS": 119.})
    picks = [{"ticker": "MOMNEW.NS", "score": 63., "last_close": 100.},
             {"ticker": "OCNEW.NS", "score": 80., "ocean": True, "last_close": 100.}]
    if ocean_first:
        picks.reverse()
    seen = []
    real = e._simulate_opens
    def spy(*a, **k):
        out = real(*a, **k)
        seen.append(out)
        return out
    monkeypatch.setattr(e, "_simulate_opens", spy)
    assert e._rotation_exits(picks, NOW) == []
    assert not e.portfolio.trades
    opened, refused = seen[0][0], seen[0][1]
    assert opened == ["MOMNEW.NS"]                       # cash already covers Momentum
    assert refused == {"OCNEW.NS": "category_budget_full"}   # Ocean is full, not unpriced


def test_locked_booking_rechecks_room_consumed_after_eligibility(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, [
        _position("OC.NS", 800_000., tags=("ocean",))], BOOK-800_000.)
    from trading.risk import can_open
    ok, why, qty = can_open(e.risk, e.portfolio.cash, BOOK, e.portfolio.positions,
        "NEW.NS", 100., e.cfg, notional_override=168_750., category="ocean")
    assert ok, why
    # Another entry consumes the approved room before this one acquires lock.
    e.portfolio.positions["OTHER.NS"] = _position("OTHER.NS", 200_000., tags=("ocean",))
    e.portfolio.cash -= 200_000.
    before = (e.portfolio.cash, deepcopy(e.portfolio.positions), len(e.portfolio.decision_journal))
    with pytest.raises(ValueError, match="^category_budget_full$"):
        e._open({"ticker": "NEW.NS", "score": 80., "ocean": True}, qty, 100., NOW)
    assert e.portfolio.cash == before[0]
    assert e.portfolio.positions == before[1]
    assert len(e.portfolio.decision_journal) == before[2]
    assert not e.portfolio.trades


def test_full_segment_can_still_close_protectively(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, [
        _position("OC.NS", 1_100_000., tags=("ocean",))], BOOK-1_100_000.)
    e._close("OC.NS", 90., "STOP_LOSS", NOW)
    assert not e.portfolio.positions
    assert e.portfolio.trades[-1].reason == "STOP_LOSS"


def test_budget_refusal_journal_separates_regular_and_ocean(tmp_path, monkeypatch):
    e = _engine(tmp_path, monkeypatch, [], BOOK)
    refused = [{"ticker": "M.NS", "reason": "category_budget_full", "category": MOM},
               {"ticker": "O.NS", "reason": "category_budget_full", "category": "ocean"}]
    e._journal_budget_full(refused, NOW)
    e._journal_budget_full(refused, NOW)
    rows = [r for r in e.portfolio.decision_journal if r.get("action") == "CATEGORY_BUDGET_FULL"]
    assert {r["category"]: r["refused"] for r in rows} == {MOM: ["M.NS"], "ocean": ["O.NS"]}
    assert len(rows) == 2


@pytest.mark.parametrize("category,tags,initial_cost", [
    (MOM, (), 15_000_000.), ("swing", ("owner_pick",), 12_000_000.),
    (MOM, ("ocean",), 1_000_000.),
])
def test_refresh_pyramid_cannot_bypass_the_holdings_segment_budget(
        tmp_path, monkeypatch, category, tags, initial_cost):
    pos = _position("WIN.NS", initial_cost, mode=category, tags=tags)
    e = _engine(tmp_path, monkeypatch, [pos], BOOK-initial_cost)
    e.cfg.disable_exits = True
    e.cfg.pyramid_enabled = True
    monkeypatch.setattr(e, "_absorb_corporate_actions", lambda *a, **k: None)
    monkeypatch.setattr(e, "_danger_pass", lambda *a: None)
    monkeypatch.setattr(e, "_valuation_pass", lambda *a, **k: None)
    monkeypatch.setattr("trading.engine.fetch_daily", lambda *a, **k: {})
    _quotes(monkeypatch, {"WIN.NS": 110.})
    before = (pos.qty, pos.entry_price, pos.stop_price, pos.target_price, e.portfolio.cash)
    e.refresh()
    assert (pos.qty, pos.entry_price, pos.stop_price, pos.target_price, e.portfolio.cash) == before
    row = next(r for r in e.portfolio.decision_journal if r.get("action") == "PYRAMID_CATEGORY_BUDGET_FULL")
    assert row["category"] == ("ocean" if "ocean" in tags else category)
    assert row["wanted"] > row["room"]
    assert not e.portfolio.trades


@pytest.mark.parametrize("consume_after_plan", [False, True])
def test_pyramid_room_is_checked_at_booking_and_allows_a_fitting_tranche(
        tmp_path, monkeypatch, consume_after_plan):
    pos = _position("WIN.NS", 500_000., tags=("ocean",))
    e = _engine(tmp_path, monkeypatch, [pos], BOOK-500_000.)
    e.cfg.disable_exits = True
    e.cfg.pyramid_enabled = True
    monkeypatch.setattr(e, "_absorb_corporate_actions", lambda *a, **k: None)
    monkeypatch.setattr(e, "_danger_pass", lambda *a: None)
    monkeypatch.setattr(e, "_valuation_pass", lambda *a, **k: None)
    monkeypatch.setattr("trading.engine.fetch_daily", lambda *a, **k: {})
    _quotes(monkeypatch, {"WIN.NS": 110.})
    if consume_after_plan:
        from trading.pyramid import pyramid_plan
        def intervening_entry(*args):
            plan = pyramid_plan(*args)
            e.portfolio.positions["OTHER.NS"] = _position("OTHER.NS", 500_000., tags=("ocean",))
            e.portfolio.cash -= 500_000.
            return plan
        monkeypatch.setattr("trading.pyramid.pyramid_plan", intervening_entry)
    e.refresh()
    assert pos.qty == (5000 if consume_after_plan else 7500)
    assert pos.pyramid_adds == (0 if consume_after_plan else 1)
    assert (pos.stop_price, pos.target_price) == (90., 120.)
    if consume_after_plan:
        assert any(r.get("action") == "PYRAMID_CATEGORY_BUDGET_FULL"
                   for r in e.portfolio.decision_journal)
    else:
        assert cb.used(e.portfolio.positions.values(), "ocean") <= cb.limit(e.cfg, "ocean", e.portfolio.equity({}))
        assert pos.cost_basis["orders"][-1]["fee"]["total"] > 0


@pytest.mark.parametrize("ocean_first", [False, True])
@pytest.mark.parametrize("cash,expect_rotation", [(3_100_000., True), (3_200_000., False)])
def test_mixed_rotation_cannot_spend_the_same_cash_for_both_groups(
        tmp_path, monkeypatch, ocean_first, cash, expect_rotation):
    # Both shares have room; each group's need separately fits cash. The
    # combined 20*1.5L + 1.6875L needs one rotation only on the 31L book.
    # 2026-12-03 (review of row S11): the rehearsal counts slippage and buy
    # charges, so 20 regular picks alone no longer fit Rs 30 L; Rs 31 L is
    # where each group fits alone and only both together need the sale
    # (pinned by the test below).
    e = _engine(tmp_path, monkeypatch, [
        _position("HOLD.NS", BOOK-cash-200_000., mode="swing", tags=("owner_pick",)),
        _position("ROT.NS", 200_000., mode="swing")], cash)
    _quotes(monkeypatch, {"ROT.NS": 119.})
    # Picks as scan() builds them carry their last close (2026-12-03, row
    # S11: rotation now rehearses the real buy, which prices each pick).
    regular = [{"ticker": f"NEW{i}.NS", "score": 63., "last_close": 100.} for i in range(20)]
    ocean = [{"ticker": "OCNEW.NS", "score": 80., "ocean": True, "last_close": 100.}]
    picks = ocean + regular if ocean_first else regular + ocean
    rotated = e._rotation_exits(picks, NOW)
    assert rotated == (["ROT.NS"] if expect_rotation else [])
    if expect_rotation:
        # Reservations are estimates only: cash changes solely by the sale.
        assert e.portfolio.cash == pytest.approx(cash + e.portfolio.trades[-1].cost_evidence["cash_credit"])
        assert e.portfolio.cash >= 20 * 150_000. + 168_750.
        line = next(r for r in e.portfolio.decision_journal if r.get("action") == "ROTATION_EXIT")
        # 2026-12-03 (row S11): the per-group cash reservation estimate is
        # gone - one rehearsal of the whole loop, in its own order, decides.
        # The line names the picks the sale let open and why they could not
        # open before it.
        assert line["enables"] and set(line["enables"]) <= {p["ticker"] for p in picks}
        assert all(line["refused_before"][t] for t in line["enables"])
        assert line["short_of"] == "cash"
    else:
        assert e.portfolio.cash == cash
        assert not e.portfolio.trades


@pytest.mark.parametrize("group", ["regular", "ocean"])
def test_at_31_lakh_each_group_alone_needs_no_sale(tmp_path, monkeypatch, group):
    """2026-12-03 (review of row S11): the shared-cash case above is only a
    test of shared cash if either group alone fits the same Rs 31 L."""
    cash = 3_100_000.
    e = _engine(tmp_path, monkeypatch, [
        _position("HOLD.NS", BOOK-cash-200_000., mode="swing", tags=("owner_pick",)),
        _position("ROT.NS", 200_000., mode="swing")], cash)
    _quotes(monkeypatch, {"ROT.NS": 119.})
    regular = [{"ticker": f"NEW{i}.NS", "score": 63., "last_close": 100.} for i in range(20)]
    ocean = [{"ticker": "OCNEW.NS", "score": 80., "ocean": True, "last_close": 100.}]
    assert e._rotation_exits(regular if group == "regular" else ocean, NOW) == []
    assert e.portfolio.cash == cash and not e.portfolio.trades
