"""OWNER REQUESTS 2026-11-30, both verbatim.

(1) "next i want to add a switch on intraday / it can show me the trade but if
    i switch it off it will not add position in that"
(2) "also i had given the fund %, but i feel its stopping the new positons /
    apart from the Intrday & Ocean there will be no bar for fixed capital use
    in total, per trade rule will remain same"

Their diagnosis was right and was measured before building: the six shares
cannot lend to each other, so with momentum capped at 30% of a Rs 5 crore book
(Rs 1.5 Cr) and the other segments short of picks, up to Rs 2.9 Cr sat idle -
the same shape as the 2024 replay that ran ~50% deployed. The cost of removing
the bar was also measured and shown to them first: with no shares a month ran
Momentum 158 trades, Short 1, Swing 0, Positional 0; with shares 65/27/30/32/1.
They chose "exactly as I said - no bar on the four", and separately chose to
KEEP the regime crash reserve.
"""
from __future__ import annotations

from datetime import datetime

from trading import category_budget as cb
from trading.config import Config
from trading.paper import PaperPosition
from trading.risk import RiskState, can_open

MOM = "nifty200_momentum"
FREED = (MOM, "short", "swing", "positional")
BARRED = ("intraday", cb.OCEAN)
EQ = 5_00_00_000.0


def _cfg(mode=MOM):
    c = Config(state_dir="/tmp/sb_bars", mode=mode)
    c.apply_mode_preset()
    return c


def _pos(ticker, mode, qty=100, price=1000.0, tags=None):
    return PaperPosition(
        ticker=ticker, qty=qty, entry_price=price,
        entry_date=datetime(2026, 11, 20), mode=mode, sector="IT",
        stop_price=price * 0.95, target_price=price * 1.2,
        peak_price=price, entry_score=70.0, reasoning="fixture",
        tags=list(tags or []))


# ------------------------------------------------- the bar, segment by segment

def test_only_intraday_and_ocean_still_carry_a_total_capital_bar():
    c = _cfg()
    assert cb.capped_segments(c) == ("intraday", cb.OCEAN)
    for seg in FREED:
        assert cb.share(c, seg) is None, seg
        assert cb.limit(c, seg, EQ) is None, seg
        assert cb.room(c, {}, seg, EQ) is None, seg
        assert cb.is_capped(c, seg) is False, seg
    for seg in BARRED:
        assert cb.share(c, seg) is not None, seg
        assert cb.limit(c, seg, EQ) > 0, seg
        assert cb.is_capped(c, seg) is True, seg
    # the owner's own numbers for the two that remain
    assert cb.limit(c, "intraday", EQ) == 0.10 * EQ
    assert cb.limit(c, cb.OCEAN, EQ) == 0.02 * EQ


def test_a_freed_segment_can_spend_past_its_old_share():
    """THE POINT OF THE CHANGE. Momentum's old bar was 30% = Rs 1.5 Cr. A book
    already holding Rs 2 Cr of momentum would have read category_budget_full;
    now the only limits are cash and the per-trade rules."""
    c = _cfg()
    held = {f"M{i}.NS": _pos(f"M{i}.NS", MOM, qty=200, price=10_000.0)
            for i in range(10)}            # 10 x 200 x Rs 10,000 = Rs 2 crore
    assert cb.used(held.values(), MOM) == 2_00_00_000.0
    # over the OLD 30% bar, yet no bar applies now
    assert cb.room(c, held, MOM, EQ) is None
    # with the bar restored it reads full
    c.budget_capped_segments = (MOM, "intraday", cb.OCEAN)
    assert cb.room(c, held, MOM, EQ) == 0.0


def test_can_open_never_says_budget_full_for_a_freed_segment():
    c = _cfg()
    # Rs 2 crore of momentum held - past its old 30% (Rs 1.5 Cr) bar - with
    # Rs 3 crore still in cash, so equity is a coherent Rs 5 crore.
    held = {f"M{i}.NS": _pos(f"M{i}.NS", MOM, qty=200, price=10_000.0)
            for i in range(10)}
    risk = RiskState(cfg=c, starting_capital=EQ)
    ok, reason, qty = can_open(
        risk, 3_00_00_000.0, EQ, held, "NEW.NS", 1_000.0, c,
        notional_override=1_50_000.0, category=MOM)
    assert reason != "category_budget_full", reason
    assert ok and qty > 0, (ok, reason, qty)


def test_intraday_keeps_its_bar_and_still_reads_full():
    c = _cfg(mode="intraday")
    # Rs 50 lakh of intraday held = its entire 10% share, Rs 4.5 crore cash
    held = {f"I{i}.NS": _pos(f"I{i}.NS", "intraday", qty=50, price=10_000.0)
            for i in range(10)}
    assert cb.used(held.values(), "intraday") == 50_00_000.0
    assert cb.room(c, held, "intraday", EQ) == 0.0
    risk = RiskState(cfg=c, starting_capital=EQ)
    ok, reason, _ = can_open(
        risk, 4_50_00_000.0, EQ, held, "NEW.NS", 1_000.0, c,
        notional_override=1_50_000.0, category="intraday")
    assert not ok and reason == "category_budget_full", (ok, reason)


def test_a_config_from_before_the_change_keeps_every_bar():
    """A stored config without the new field must not silently lose its bars."""
    c = _cfg()
    c.budget_capped_segments = None
    assert cb.capped_segments(c) == tuple(cb.SHARE_FIELDS)
    for seg in FREED:
        assert cb.share(c, seg) is not None, seg


def test_the_screens_can_tell_barred_from_freed():
    c = _cfg()
    rows = {r["category"]: r for r in cb.usage(c, {}, EQ)}
    for seg in FREED:
        r = rows[seg]
        # None, NOT zero: a zero would render as "no money allowed", the
        # opposite of the truth, which is what the /risk card used to print
        assert r["limit"] is None and r["share"] is None, r
        assert r["left"] is None and r["full"] is False, r
    for seg in BARRED:
        assert rows[seg]["limit"] is not None and rows[seg]["full"] is False
    assert cb.uncapped_labels(c) == ["Momentum", "Short", "Swing", "Positional"]
    # the ring-fenced total is 12%, and share_total must not be read as
    # "the whole book allocated" any more
    assert abs(cb.share_total(c) - 0.12) < 1e-9


# ---------------------------------------------------- per-trade rules unchanged

def test_the_per_trade_rules_are_untouched():
    """Owner: "per trade rule will remain same"."""
    c = _cfg()
    assert c.position_slab_value == 1_50_000.0
    assert c.sizing_mode == "slab"
    assert c.kelly_fraction == 0.29
    # the 5% per-name ceiling is kelly_max_pct; max_position_pct (0.025) is
    # only the fallback used when both sizing values are 0 - checked against
    # the code rather than quoted from memory
    assert c.kelly_max_pct == 0.05
    assert c.max_position_pct == 0.025
    assert not hasattr(c, "max_positions")      # removed 2026-12-02 (row Z14)
    assert c.min_position_value == 1_50_000.0
    # and the crash reserve the owner chose to keep
    from trading.risk_v2 import dynamic_cash_reserve_pct
    assert dynamic_cash_reserve_pct("correction") == 0.20
    assert dynamic_cash_reserve_pct("panic") == 0.40


# ------------------------------------------------------- the intraday switch

def _intraday_engine(tmp_path, monkeypatch):
    """The repo's own intraday harness: it supplies the 5-minute bars the
    intraday pass needs, so the scan really reaches the entry gates instead of
    stopping at intraday_provider_unavailable."""
    from trading.tests.test_completed_intraday_2026_11_12 import intraday_engine
    e, _frame, _clock = intraday_engine(tmp_path, monkeypatch)
    return e


def test_the_switch_is_on_by_default():
    """Default = today's behaviour; the owner switches it OFF, not ON."""
    assert Config().intraday_entries_enabled is True


def test_switched_off_the_intraday_pass_shows_the_trades_and_buys_none(
        tmp_path, monkeypatch):
    """The owner's words: "it can show me the trade but if i switch it off it
    will not add position in that". So the picks must still be SCORED and
    STORED - a silently empty scan page would not be showing them."""
    e = _intraday_engine(tmp_path, monkeypatch)
    e.cfg.intraday_entries_enabled = False
    e.scan()

    assert not e.portfolio.positions, e.portfolio.positions
    reasons = {s["ticker"]: s["reason"] for s in e.portfolio.last_scan_skipped}
    assert "UPP.NS" in reasons, reasons
    assert reasons["UPP.NS"] == "intraday_entries_off", reasons
    # shown: the matrix the scan page reads still carries the pick
    rows = (e.portfolio.scan_matrix or {}).get("rows") or {}
    assert "UPP.NS" in rows, list(rows)[:5]
    assert rows["UPP.NS"].get("score")
    # journaled once, naming the switch - a refusal the owner cannot see is
    # the lying-screen class
    lines = [x for x in e.portfolio.decision_journal
             if x.get("action") == "INTRADAY_ENTRIES_OFF"]
    assert len(lines) == 1, lines
    assert "UPP.NS" in lines[0]["picks"]
    assert "switch is off" in lines[0]["why"]
    # it names where the switch really lives - the algo switches moved
    # from /settings to the Den in October, and /settings shows none
    assert "MARS Den" in lines[0]["why"]


def test_switched_on_the_same_pass_buys(tmp_path, monkeypatch):
    e = _intraday_engine(tmp_path, monkeypatch)
    assert e.cfg.intraday_entries_enabled is True
    e.scan()
    assert "UPP.NS" in e.portfolio.positions
    assert not [x for x in e.portfolio.decision_journal
                if x.get("action") == "INTRADAY_ENTRIES_OFF"]


def test_the_switch_only_gates_intraday(tmp_path, monkeypatch):
    """Switched off, a momentum pass must be completely unaffected."""
    from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine
    e = _scan_engine(tmp_path, monkeypatch, event=None)
    e.portfolio.positions.clear()
    e.portfolio.cash = 5_00_00_000.0
    e.cfg.intraday_entries_enabled = False
    assert e.cfg.mode == MOM
    e.scan()
    assert "UPP.NS" in e.portfolio.positions
    assert not [x for x in e.portfolio.decision_journal
                if x.get("action") == "INTRADAY_ENTRIES_OFF"]


def test_a_held_intraday_position_still_exits_with_the_switch_off(
        tmp_path, monkeypatch):
    """The switch stops NEW positions only. Anything already held keeps its
    stop - a switch that also silenced exits would strand the book."""
    from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine
    e = _scan_engine(tmp_path, monkeypatch, event=None)
    e.portfolio.positions.clear()
    e.cfg.intraday_entries_enabled = False
    e.portfolio.positions["OLD.NS"] = _pos("OLD.NS", "intraday",
                                           qty=100, price=1_000.0)
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda *a, **k: {"OLD.NS": 800.0})   # far below the stop
    e.refresh()
    assert "OLD.NS" not in e.portfolio.positions, "the stop must still fire"
    assert any(t.ticker == "OLD.NS" for t in e.portfolio.trades)
