"""Rows S40 (XR-056) and S41 (XR-057), owner "OK" / "Buy and record why" (21 Dec).

S40: Ocean's company-health check divided one year's debt by another year's
equity (each series took its own newest date), and a missing number (NaN)
failed none of its tests, so the stock passed. Now debt, equity and cash flow
come from one common year and a missing number fails, named.

S41: Ocean's danger veto on a dip candidate ran only the price tripwires; the
sector-contagion and index-overlay tripwires the held book gets were skipped.
Now they run from the same builder over the scan's history and a fire blocks
the buy. Owner 21 Dec, "Buy and record why": when a check cannot run, the
candidate is judged on the checks that did run and the buy reason names it.
"""
from __future__ import annotations

import math
from datetime import datetime

import pytest

from trading import danger
from trading.engines import ocean
from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine, _frame

NOW = datetime(2026, 12, 16, 5, 0)
REAL_STOCK_GUARD = ocean.crash_guard_stock      # before any fixture stubs it


def _fund(monkeypatch, debt, eq, fcf, sym="ABC"):
    monkeypatch.setattr(ocean, "_fund_cache", {sym: {"annualTotalDebt": debt,
                                                     "annualStockholdersEquity": eq,
                                                     "annualFreeCashFlow": fcf}})
    monkeypatch.setattr(ocean, "is_backtest_mode", lambda: False)


def test_a_healthy_company_still_passes(monkeypatch):
    _fund(monkeypatch, {"2026-03-31": 20.0}, {"2026-03-31": 100.0}, {"2026-03-31": 5.0})
    ok, why = ocean.survival_check("ABC.NS")
    assert ok, why


@pytest.mark.parametrize("bad", ["debt", "eq", "fcf"])
def test_a_missing_number_fails(monkeypatch, bad):
    vals = {"debt": 20.0, "eq": 100.0, "fcf": 5.0}
    vals[bad] = float("nan")
    _fund(monkeypatch, {"2026-03-31": vals["debt"]}, {"2026-03-31": vals["eq"]},
          {"2026-03-31": vals["fcf"]})
    ok, why = ocean.survival_check("ABC.NS")
    assert not ok and "missing" in why[0]


def test_debt_and_equity_come_from_the_same_year(monkeypatch):
    """Debt filed for 2026 (60) but equity only up to 2025 (100): the old
    check divided 60 by 100 = 0.6 and failed; on one common year (2025:
    debt 30, equity 100, D/E 0.3) the company passes on real numbers."""
    _fund(monkeypatch, {"2025-03-31": 30.0, "2026-03-31": 60.0},
          {"2025-03-31": 100.0}, {"2025-03-31": 5.0, "2026-03-31": 6.0})
    ok, why = ocean.survival_check("ABC.NS")
    assert ok and "2025-03-31" in why[-1]
    # and the other way: newest equity tiny, newest debt from an older year
    _fund(monkeypatch, {"2025-03-31": 50.0}, {"2025-03-31": 60.0, "2026-03-31": 1000.0},
          {"2025-03-31": 5.0})
    ok, why = ocean.survival_check("ABC.NS")
    assert not ok and "D/E" in why[0]                    # 50 / 60, not 50 / 1000


def test_no_common_year_fails(monkeypatch):
    _fund(monkeypatch, {"2026-03-31": 20.0}, {"2025-03-31": 100.0}, {"2024-03-31": 5.0})
    ok, why = ocean.survival_check("ABC.NS")
    assert not ok and "one common year" in why[0]


class _Cand:
    def __init__(self, t):
        self.ticker, self.pct_below_200dma, self.weekly_rsi = t, -35.0, 20.0
        self.climax_volume_ratio, self.price = 3.0, 100.0


def _ocean_engine(tmp_path, monkeypatch):
    e = _scan_engine(tmp_path, monkeypatch)
    e.cfg.ocean_enabled = True
    monkeypatch.setattr(ocean, "scan", lambda hist, cfg: [_Cand("UPP.NS")])
    monkeypatch.setattr(ocean, "crash_guard_market", lambda vix, store: (True, "ok"))
    monkeypatch.setattr(ocean, "crash_guard_stock", lambda df, fired: (not fired, "ok" if not fired else ",".join(fired)))
    return e


@pytest.mark.parametrize("builder", ["returns_none", "raises"])
def test_a_candidate_whose_panels_cannot_be_built_is_bought_and_the_reason_named(tmp_path, monkeypatch, builder):
    """Owner 21 Dec, "Buy and record why" (replaces "Block with label", which
    the review showed would stop nearly every Ocean buy): with no readings the
    candidate is judged on the price tripwires that did run, bought, and its
    buy reason names both panel checks as not run."""
    e = _ocean_engine(tmp_path, monkeypatch)
    if builder == "raises":
        def boom(*a, **k):
            raise RuntimeError("builder down")
        monkeypatch.setattr(danger, "externals_for", boom)
    else:
        monkeypatch.setattr(danger, "externals_for", lambda *a, **k: None)
    picks = e._ocean_picks(None, {"UPP.NS": _frame()}, ["UPP.NS"], NOW)
    assert [p["ticker"] for p in picks] == ["UPP.NS"]
    why = picks[0]["reasoning"]
    assert "sector check not run (External panel unavailable)" in why
    assert "index check not run (External panel unavailable)" in why
    assert not [j for j in e.portfolio.decision_journal if j.get("action") == "OCEAN_STOCK_BLOCKED"]


def test_a_price_tripwire_still_blocks_when_the_panels_are_missing(tmp_path, monkeypatch):
    e = _ocean_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(danger, "externals_for", lambda *a, **k: None)
    monkeypatch.setattr(danger, "evaluate_stock", lambda df, ext=None: ["T12W_0091"])
    assert e._ocean_picks(None, {"UPP.NS": _frame()}, ["UPP.NS"], NOW) == []


def test_the_panel_fed_tripwires_see_the_candidates_readings(tmp_path, monkeypatch):
    e = _ocean_engine(tmp_path, monkeypatch)
    seen = {}
    monkeypatch.setattr(danger, "externals_for", lambda tickers, history, now: {"UPP.NS": "EXT"})

    def evaluate(df, ext=None):
        seen["ext"] = ext
        return []
    monkeypatch.setattr(danger, "evaluate_stock", evaluate)
    picks = e._ocean_picks(None, {"UPP.NS": _frame()}, ["UPP.NS"], NOW)
    assert seen["ext"] == "EXT" and [p["ticker"] for p in picks] == ["UPP.NS"]
    # a panel-fed fire blocks the dip buy as any tripwire does
    monkeypatch.setattr(danger, "evaluate_stock", lambda df, ext=None: ["T12W_0094"] if ext else [])
    assert e._ocean_picks(None, {"UPP.NS": _frame()}, ["UPP.NS"], NOW) == []


def test_the_newest_common_year_is_the_one_judged(monkeypatch):
    _fund(monkeypatch, {"2025-03-31": 80.0, "2026-03-31": 20.0},
          {"2025-03-31": 100.0, "2026-03-31": 100.0}, {"2025-03-31": 5.0, "2026-03-31": 5.0})
    ok, why = ocean.survival_check("ABC.NS")
    assert ok and "2026-03-31" in why[-1]


def test_an_accepted_picks_record_names_each_tripwire_and_why_a_panel_abstained(tmp_path, monkeypatch):
    """Review of S41 (finding 3): the real panel builder and the real tripwire
    check run on a dip candidate. The accepted pick's decision record must
    carry each panel-fed tripwire's own verdict and the readings' context, so
    a sector or index check that abstained is recorded as abstaining, never
    as a plain "passed" danger veto."""
    e = _ocean_engine(tmp_path, monkeypatch)
    picks = e._ocean_picks(None, {"UPP.NS": _frame()}, ["UPP.NS"], NOW)
    assert [p["ticker"] for p in picks] == ["UPP.NS"]
    gates = picks[0]["decision"]["gates"]
    for tid in danger.VERIFIED:                       # all twelve, each with its own state
        assert "danger:" + tid in gates, tid
    for tid in ("T12W_0094", "T12W_0095"):
        g = gates["danger:" + tid]
        assert g["state"] in ("passed", "failed", "unavailable")
        if g["state"] == "unavailable":               # an abstention names its reason
            assert g["reason"]
    ctx = picks[0]["decision"].get("external_context")
    assert isinstance(ctx, dict) and "peer_reason" in ctx and "index_reason" in ctx
    # "Buy and record why": an abstaining check is named in the buy reason,
    # with the builder's own reason; a check that ran is not.
    why = picks[0]["reasoning"]
    for tid, what in (("T12W_0094", "sector check"), ("T12W_0095", "index check")):
        g = gates["danger:" + tid]
        if g["state"] == "unavailable":
            assert f"{what} not run ({g['reason']})" in why
        else:
            assert f"{what} not run" not in why


def test_a_check_that_ran_and_stayed_quiet_is_not_reported_as_not_run(tmp_path, monkeypatch):
    """The sector check ran and did not fire; the index check had no reading.
    Only the index check is named as not run."""
    from trading import decision_evidence as de
    e = _ocean_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(danger, "externals_for", lambda tickers, history, now: {"UPP.NS": object()})

    def evaluate(df, ext=None):
        de.record("danger:T12W_0094", False, True, state="failed", reason="peers judged")
        de.record("danger:T12W_0095", None, True, state="unavailable", reason="missing_exact_index_window")
        return []
    monkeypatch.setattr(danger, "evaluate_stock", evaluate)
    picks = e._ocean_picks(None, {"UPP.NS": _frame()}, ["UPP.NS"], NOW)
    why = picks[0]["reasoning"]
    assert "index check not run (missing_exact_index_window)" in why
    assert "sector check not run" not in why



def _scan_decision(e, ticker="UPP.NS"):
    rows = [j for j in e.portfolio.decision_journal
            if j.get("action") == "SCAN_DECISION" and j.get("ticker") == ticker]
    return rows[-1]


def test_a_refused_candidates_journal_reason_is_the_real_refusal_not_a_quiet_tripwire(tmp_path, monkeypatch):
    """Second review of S41: the tripwires' own verdicts sit in the candidate's
    record ("failed" = checked and quiet); a fresh-20-day-low refusal must still
    be journaled as ocean_fresh_low."""
    e = _ocean_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(ocean, "crash_guard_stock", REAL_STOCK_GUARD)
    df = _frame()
    df.loc[df.index[-1], "Low"] = float(df["Low"].iloc[-21:-1].min()) * 0.95
    assert e._ocean_picks(None, {"UPP.NS": df}, ["UPP.NS"], NOW) == []
    row = _scan_decision(e)
    assert row["why"] == "ocean_fresh_low", row["why"]
    assert any(k.startswith("danger:") for k in row["evidence"]["gates"])   # verdicts still recorded


def test_a_tripwire_refusal_is_journaled_as_the_danger_veto(tmp_path, monkeypatch):
    from trading import decision_evidence as de
    e = _ocean_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(ocean, "crash_guard_stock", REAL_STOCK_GUARD)

    def evaluate(df, ext=None):
        de.record("danger:T12W_0068", False, True, state="failed", role="exit_trigger", reason="quiet")
        de.record("danger:T12W_0091", True, True, state="passed", role="exit_trigger", reason="fired")
        return ["T12W_0091"]
    monkeypatch.setattr(danger, "evaluate_stock", evaluate)
    assert e._ocean_picks(None, {"UPP.NS": _frame()}, ["UPP.NS"], NOW) == []
    assert _scan_decision(e)["why"] == "ocean_danger"


def test_in_a_year_without_a_list_the_buy_reason_names_the_missing_calendar(tmp_path, monkeypatch):
    """Second review of S41 (critic): with no NSE calendar for the year in the app the
    builder must say so, not 'target_history_unavailable'."""
    e = _ocean_engine(tmp_path, monkeypatch)
    picks = e._ocean_picks(None, {"UPP.NS": _frame()}, ["UPP.NS"], datetime(2028, 1, 5, 5, 0))
    why = picks[0]["reasoning"]
    assert "sector check not run (session_calendar_unverified)" in why
    assert "index check not run (session_calendar_unverified)" in why



def test_refusals_leave_out_the_tripwires_own_verdicts():
    from trading import decision_evidence as de
    d = {"gates": {
        "ocean_slots": {"state": "passed", "role": "gate"},
        "danger:T12W_0068": {"state": "failed", "role": "exit_trigger"},
        "danger:T12W_0094": {"state": "unavailable", "role": "exit_trigger"},
        "liquidity_history": {"state": "unavailable", "role": "gate"},
        "ocean_fresh_low": {"state": "failed", "role": "gate"},
        "ocean_stock": {"state": "failed"}}}
    assert de.refusals(d) == (["ocean_fresh_low", "ocean_stock"], ["liquidity_history"])
    assert de.refusals({}) == ([], [])


def test_every_place_that_names_an_entry_decisions_reason_uses_refusals():
    """The scan's decisions, the side pass and Ocean's refused candidates."""
    import ast
    import inspect
    from trading import engine
    tree = ast.parse(inspect.getsource(engine))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr == "refusals"]
    assert len(calls) == 3
    raw = [n for n in ast.walk(tree) if isinstance(n, ast.Compare)
           and any(isinstance(c, ast.Constant) and c.value in ("failed", "unavailable") for c in n.comparators)
           and isinstance(n.left, ast.Subscript)
           and isinstance(n.left.slice, ast.Constant) and n.left.slice.value == "state"]
    assert raw == [], [ast.unparse(n) for n in raw]
