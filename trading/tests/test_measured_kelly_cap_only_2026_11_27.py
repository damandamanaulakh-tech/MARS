"""OWNER DECISION 2026-11-27, from an options card: "Cap only, never block".

The owner read the live reading on their own Risk page and sent the
screenshot: NO_POSITIVE_EDGE on NINE usable exits (win rate 11%, payoff
0.27, Kelly -1.645), with the momentum engine switched off because of it.
The confidence ramp needs 300 closed trades to carry full weight, yet the
veto fired at nine — so the book could not earn the record that would have
cleared it. Their option, verbatim: "The check shrinks position size when
the edge is weak but never refuses a buy outright."

What that means in code, and what these tests pin:
  * cfg.measured_kelly_block_enabled defaults to False;
  * a NO_POSITIVE_EDGE reading CAPS every new scan entry at the owner's
    minimum ticket instead of refusing it — a cap of zero would be a veto
    wearing a cap's clothes, so the floor is the slab;
  * the OBSERVATION stays FAILED either way. The owner's standing rule is
    that a loss is never rewritten as an edge, so the decision record still
    says the edge test did not pass; only the reason says what was done;
  * the journal action names the policy that ran. A line called
    MEASURED_KELLY_BLOCKED on a day nothing was blocked is the
    lying-screen class, so cap-only writes MEASURED_KELLY_NO_EDGE;
  * setting the switch to 1 restores the 2026-10-02 veto exactly.

Every test here fails on the code before this change, where the refusal was
unconditional.
"""
from __future__ import annotations

import ast
import math
import pathlib
from datetime import datetime

from trading.config import Config
from trading.engine import TradingEngine
from trading.measured_kelly import measure
from trading.paper import ClosedTrade
from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine

MOM = "nifty200_momentum"


def _trade(i, ret, reason="STOP_LOSS"):
    entry = 100.0
    exit_ = entry * (1 + ret)
    return ClosedTrade(
        ticker=f"K{i}.NS", qty=100, entry_date=datetime(2026, 1, 1),
        exit_date=datetime(2026, 2, 1), entry_price=entry, exit_price=exit_,
        gross_pnl=(exit_ - entry) * 100, costs=0.0,
        net_pnl=(exit_ - entry) * 100, reason=reason, sector="IT",
        entry_score=70.0, reasoning="fixture", tags=[], mode=MOM)


def _no_edge():
    """10 small wins against 30 full stops — Kelly negative."""
    return ([_trade(i, 0.02, "TAKE_PROFIT") for i in range(10)]
            + [_trade(100 + i, -0.05) for i in range(30)])


def _nine_like_the_owners_book():
    """The live shape of 2026-11-27: 9 usable exits, 1 win, payoff well
    under 1. The owner's page read win rate 11% and payoff 0.27."""
    return [_trade(0, 0.02, "TAKE_PROFIT")] + [_trade(1 + i, -0.07)
                                               for i in range(8)]


def _fresh(tmp_path, monkeypatch, trades, veto=False):
    e = _scan_engine(tmp_path, monkeypatch, event=None)
    e.portfolio.cash = 5_00_00_000.0
    e.portfolio.positions.clear()
    e.portfolio.trades = list(trades)
    e.cfg.measured_kelly_block_enabled = bool(veto)
    return e


# ------------------------------------------------------------- the switch

def test_the_veto_is_off_by_default():
    """The owner's decision is the default, not an opt-in."""
    assert Config().measured_kelly_block_enabled is False
    # the check itself stays on — it still caps
    assert Config().measured_kelly_enabled is True


# ------------------------------------------------------- the scan behaviour

def test_no_measured_edge_no_longer_refuses_the_entry(tmp_path, monkeypatch):
    e = _fresh(tmp_path, monkeypatch, _no_edge())
    e.scan()
    reasons = {s["ticker"]: s["reason"] for s in e.portfolio.last_scan_skipped}
    assert reasons.get("UPP.NS") != "measured_kelly_no_edge"
    assert "UPP.NS" in e.portfolio.positions, (
        "cap-only must still open the position; reasons=%r" % (reasons,))


def test_the_nine_trade_reading_that_stopped_the_live_book_now_buys(
        tmp_path, monkeypatch):
    """The exact shape of the owner's 27 Nov screen."""
    trades = _nine_like_the_owners_book()
    r = measure(trades, fraction=0.29, category=MOM)
    assert r.status == "NO_POSITIVE_EDGE" and r.usable == 9
    e = _fresh(tmp_path, monkeypatch, trades)
    e.scan()
    assert "UPP.NS" in e.portfolio.positions


def test_the_capped_entry_opens_at_or_just_above_the_minimum_ticket(
        tmp_path, monkeypatch):
    """CORRECTED 2026-11-30 after an adversarial read. My first version allowed
    a notional BELOW the slab, which cannot happen, and I described the result
    to the owner as "exactly Rs 1,50,000", which is wrong.

    risk.can_open rounds the quantity UP to the minimum ticket in whole shares
    (risk.py:337-344) and tests it against `hard_room`, which is deliberately
    built WITHOUT per_stock_cap (risk.py:209). So the cap is a floor the buy
    meets or exceeds, never a ceiling it respects exactly: the overshoot is
    under one share's price, which is small on a mid-priced name and large on
    an expensive one. See the MRF-scale case below.
    """
    e = _fresh(tmp_path, monkeypatch, _no_edge())
    e.scan()
    pos = e.portfolio.positions["UPP.NS"]
    notional = pos.qty * pos.entry_price
    slab = e.cfg.position_slab_value
    assert notional >= slab, (notional, slab)          # never smaller
    assert notional < slab + pos.entry_price, notional  # under one share over
    assert pos.qty == math.ceil(slab / pos.entry_price)


def test_the_cap_is_a_floor_in_whole_shares_not_an_exact_amount():
    """The arithmetic the owner-facing wording has to respect. On a share
    priced near the minimum ticket the rounded-up quantity is TWO shares, so
    the opened notional is close to twice the cap - MRF trades around this
    level and is in the live universe."""
    slab = 1_50_000.0
    for price, want_qty in ((2_287.0, 66), (12_000.0, 13), (1_45_000.0, 2)):
        qty = math.ceil(slab / price)
        assert qty == want_qty, (price, qty)
        assert qty * price >= slab
    # the expensive case really is ~2x the cap, not a rounding crumb
    assert math.ceil(slab / 1_45_000.0) * 1_45_000.0 == 2_90_000.0


def test_the_veto_switched_on_refuses_exactly_as_before(tmp_path, monkeypatch):
    e = _fresh(tmp_path, monkeypatch, _no_edge(), veto=True)
    e.scan()
    assert "UPP.NS" not in e.portfolio.positions
    reasons = {s["ticker"]: s["reason"] for s in e.portfolio.last_scan_skipped}
    assert reasons.get("UPP.NS") == "measured_kelly_no_edge"


# ----------------------------------------------------------- the honesty

def test_the_edge_test_still_reads_as_failed_when_it_caps(tmp_path, monkeypatch):
    """A cap is not a pass. The owner's rule: never rewrite a loss as an
    edge — so the recorded observation must still say the gate failed."""
    e = _fresh(tmp_path, monkeypatch, _no_edge())
    e.scan()
    buys = [x for x in e.portfolio.decision_journal if x.get("action") == "BUY"]
    assert buys, "expected the capped buy to be journaled"
    ev = buys[-1]["evidence"]
    mk = ev["gates"]["measured_kelly"]
    # the observation stands: the edge test did not pass
    assert mk["state"] == "failed", mk
    # ... and the trade still happened. Both facts in one record.
    assert ev["outcome"] == "bought", ev["outcome"]
    assert "capped" in mk["reason"].lower(), mk["reason"]
    assert "not refused" in mk["reason"].lower(), mk["reason"]

    # with the veto on, the same failed gate blocks instead
    v = _fresh(tmp_path, monkeypatch, _no_edge(), veto=True)
    v.scan()
    rows = [x for x in v.portfolio.decision_journal
            if x.get("evidence", {}).get("ticker") == "UPP.NS"]
    vev = rows[-1]["evidence"]
    assert vev["gates"]["measured_kelly"]["state"] == "failed"
    assert vev["outcome"] == "blocked", vev["outcome"]
    assert "refused" in vev["gates"]["measured_kelly"]["reason"].lower()


def test_the_journal_action_names_the_policy_that_ran(tmp_path, monkeypatch):
    cap = _fresh(tmp_path, monkeypatch, _no_edge())
    cap.scan()
    actions = [x.get("action") for x in cap.portfolio.decision_journal]
    assert "MEASURED_KELLY_NO_EDGE" in actions
    assert "MEASURED_KELLY_BLOCKED" not in actions, (
        "nothing was blocked, so no line may say BLOCKED")
    line = [x for x in cap.portfolio.decision_journal
            if x.get("action") == "MEASURED_KELLY_NO_EDGE"][-1]
    assert line["policy"] == "cap_only"
    assert "NOT refused" in line["why"]

    veto = _fresh(tmp_path, monkeypatch, _no_edge(), veto=True)
    veto.scan()
    vactions = [x.get("action") for x in veto.portfolio.decision_journal]
    assert "MEASURED_KELLY_BLOCKED" in vactions
    assert "MEASURED_KELLY_NO_EDGE" not in vactions
    vline = [x for x in veto.portfolio.decision_journal
             if x.get("action") == "MEASURED_KELLY_BLOCKED"][-1]
    assert vline["policy"] == "block"


def test_the_reading_itself_never_claims_the_entry_was_blocked(tmp_path,
                                                               monkeypatch):
    """measure() is pure and cannot see cfg.measured_kelly_block_enabled, so
    its note must not assert a policy. It said "so new entries are blocked",
    which renders on BOTH the /risk card and the Den engines screen — on a
    cap-only day that sentence is false on the owner's own screen. The
    estimator reports the measurement; the screen reports what was done."""
    r = measure(_no_edge(), fraction=0.29, category=MOM)
    assert r.status == "NO_POSITIVE_EDGE"
    assert "blocked" not in r.note.lower(), r.note
    assert "no measured edge" in r.note.lower() or "NO measured edge" in r.note
    # the machine-readable flag still says the edge is absent
    assert r.block_new_entries is True

    allloss = measure([_trade(i, -0.05) for i in range(12)],
                      fraction=0.29, category=MOM)
    assert "blocked" not in allloss.note.lower(), allloss.note


def test_cap_only_rotation_sale_was_share_driven_and_the_bar_decides_it(
        tmp_path, monkeypatch):
    """THREE STATES, because two owner decisions meet here.

    (1) Morning of 2026-11-30. An adversarial read found that "cap only, never
        block" had an exit-side consequence: under the veto a no-edge reading
        refused every momentum pick, so `_rotation_exits` got an empty list
        and was INERT; cap-only let the picks through, and with Momentum's
        segment share short, rotation SOLD a held near-target winner to make
        room for a buy capped at the minimum ticket. Reproduced against
        e6634c8 at cash Rs 5,00,000, shown to the owner, who chose
        "Allow it, as it works now".

    (2) Afternoon of 2026-11-30. The owner then freed Momentum (with Short,
        Swing and Positional) from the total-capital bar. That sale had been
        driven by the SHARE, not by cash - so with no share to run short of,
        the same scenario now sells NOTHING: the winner is kept and the
        capped buy opens beside it.

    So the consequence the owner accepted in the morning is, for the four
    freed segments, removed by their own afternoon decision. A sale driven by
    a real CASH shortfall remains possible; the share-driven one is gone.
    Each arm below is one of those states, so none can change unnoticed.
    """
    from trading import category_budget as cb
    from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine

    def run(*, bars, veto):
        e = _scan_engine(tmp_path, monkeypatch, event=None)
        e.portfolio.trades = _no_edge()
        e.portfolio.cash = 5_00_000.0
        if bars:
            e.cfg.budget_capped_segments = tuple(cb.SHARE_FIELDS)
        e.cfg.measured_kelly_block_enabled = veto
        e.scan()
        sold = [t.ticker for t in e.portfolio.trades
                if t.reason == 'ROTATION_EXIT']
        return e, sold

    # LIVE DEFAULT: cap-only, Momentum unbarred -> winner kept, capped buy opens
    e, sold = run(bars=False, veto=False)
    assert e.cfg.budget_capped_segments == ("intraday", "ocean"), 'live default'
    assert sold == [], sold
    assert 'OLD.NS' in e.portfolio.positions
    opened = e.portfolio.positions['UPP.NS']
    assert opened.qty * opened.entry_price >= e.cfg.position_slab_value

    # bars restored, cap-only: the morning's measured consequence
    e, sold = run(bars=True, veto=False)
    assert sold == ['OLD.NS'], sold
    assert 'OLD.NS' not in e.portfolio.positions
    assert 'UPP.NS' in e.portfolio.positions

    # bars restored, veto on: the pre-decision behaviour - inert
    e, sold = run(bars=True, veto=True)
    assert sold == []
    assert 'OLD.NS' in e.portfolio.positions
    assert 'UPP.NS' not in e.portfolio.positions


def test_the_replay_measures_the_policy_that_actually_runs():
    """trading/backtest.py had its own ungated copy of the veto - a bare
    `return` that abandons a whole simulated day's entries. Live capped while
    the replay still vetoed, so every momentum study would have measured a
    policy the engine no longer runs (the repo's documented "THE BACKTEST IS
    NOT TESTING THE APP" class). It now reads the same switch."""
    import ast as _ast
    src = pathlib.Path('trading/backtest.py').read_text()
    tree = _ast.parse(src)
    found = []
    for node in _ast.walk(tree):
        if not isinstance(node, _ast.If):
            continue
        test = _ast.unparse(node.test)
        if 'block_new_entries' in test:
            found.append(test)
    assert found, 'the replay no longer reads the no-edge verdict at all'
    for test in found:
        assert 'measured_kelly_block_enabled' in test, (
            'the replay vetoes on a switch the live scan does not read: ' + test)


# --------------------------------------------------------------- the cap

def test_the_cap_is_the_floor_when_there_is_no_edge():
    cfg = Config(state_dir="/tmp/sb_mk_caponly", mode=MOM)
    cfg.apply_mode_preset()
    cfg.measured_kelly_block_enabled = False
    r = measure(_no_edge(), fraction=0.29, category=MOM)
    assert r.status == "NO_POSITIVE_EDGE" and r.fraction == 0.0
    cap = TradingEngine._measured_kelly_cap(r, cfg, 5_00_00_000.0)
    assert cap == cfg.position_slab_value, cap
    # a cap of zero would be a veto wearing a cap's clothes
    assert cap > 0


def test_the_cap_is_unused_when_the_veto_refuses_the_pick():
    cfg = Config(state_dir="/tmp/sb_mk_veto", mode=MOM)
    cfg.apply_mode_preset()
    cfg.measured_kelly_block_enabled = True
    r = measure(_no_edge(), fraction=0.29, category=MOM)
    assert TradingEngine._measured_kelly_cap(r, cfg, 5_00_00_000.0) is None


def test_a_measured_edge_still_caps_on_its_own_fraction():
    """Unchanged behaviour: this is the half the owner kept."""
    cfg = Config(state_dir="/tmp/sb_mk_active", mode=MOM)
    cfg.apply_mode_preset()
    strong = measure([_trade(i, 0.20, "TAKE_PROFIT") for i in range(250)]
                     + [_trade(500 + i, -0.05) for i in range(50)],
                     fraction=0.29, category=MOM)
    assert strong.status == "ACTIVE"
    cap = TradingEngine._measured_kelly_cap(strong, cfg, 5_00_00_000.0)
    assert cap == max(strong.fraction * 5_00_00_000.0,
                      cfg.position_slab_value)
    assert TradingEngine._measured_kelly_cap(None, cfg, 1e8) is None


def test_a_broken_estimator_still_never_stops_buying(tmp_path, monkeypatch):
    """Unchanged: a crash reads as no reading, and no reading never cuts."""
    e = _fresh(tmp_path, monkeypatch, _no_edge())

    def boom(*a, **k):
        raise RuntimeError("estimator down")

    monkeypatch.setattr("trading.measured_kelly.measure", boom)
    assert e._measured_kelly(datetime(2026, 11, 27, 4, 0)) is None
