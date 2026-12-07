"""Steps 5 and 6 of the owner's pending list (1 Dec 2026): "fix the 5 & 6
first / no skipping, no changes in others".

Step 6 = Den text that no longer matched the code (rows Q1, Q6, Q10, Q13,
E5, E6, E22, W11, T7, R17, S2, L29). Every change is TEXT ONLY: no rule,
number, score, gate, size, stop, target or exit moves. Where the new text
carries a number it is printed from the code or the running config, never
typed — typed numbers going stale is how these rows arose.

Each test below fails on the code before this change.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path

from fastapi.testclient import TestClient

from trading import decision_evidence as de
from trading import valuation_exit as VE
from web import auth as auth_mod, state
from web.main import app
from web.routes import den_routes as D

REPO = Path(__file__).resolve().parents[2]


def _owner() -> TestClient:
    c = TestClient(app)
    r = c.post("/login", data={"email": "owner@sourceborn.in",
                               "password": auth_mod._SEEDED_PWD},
               follow_redirects=False)
    assert r.status_code == 303, "owner login failed"
    return c


def _rows(cfg=None):
    return {r["code"]: r for r in D._sequence(cfg)["rows"]}


# ------------------------------------------------------- step 6 · Den §1

def test_q1_the_sequence_is_re_dated_and_counts_what_the_code_now_does():
    seq = D._sequence(state.cfg())
    assert D.SEQUENCE_STATUS_ASOF == "2026-12-01"
    assert (seq["n"], seq["exists"], seq["partly"], seq["not_yet"]) == (26, 18, 6, 2)
    rows = _rows(state.cfg())
    assert rows["04"]["status"] == "partly" and "per segment, not per stock" in rows["04"]["where"]
    assert "intraday_bars.validate" in rows["02"]["where"]
    assert "no per-row validation report" not in rows["02"]["where"]
    assert "ROTATION_STOOD_DOWN" in rows["05"]["where"]
    for code in ("01", "07", "13", "14", "23"):   # still right; untouched
        assert rows[code]["status"] in ("partly", "not yet")
    html = _owner().get("/den").text
    sec = html[html.find('id="sequence"'):html.find("den_walk_form_marker")]
    for n, word in ((26, "stages"), (18, "exist"), (6, "partly"), (2, "not yet")):
        assert f"<strong>{n}</strong> {word}" in sec, (n, word)
    for f in ("web/routes/den_routes.py", "web/templates/_den_sequence.html"):
        assert "24-stage" not in (REPO / f).read_text(), f


def test_q6_the_rotation_save_reads_exists_and_says_only_0920_is_resumed():
    from web import scheduler
    row = _rows(state.cfg())["06"]
    assert row["status"] == "exists"
    assert "rotation_progress" in row["where"] and "no rotation ledger" not in row["where"]
    assert f"up to {scheduler.RESUME_MAX_ATTEMPTS_PER_DAY} tries a day" in row["where"]
    assert "The 14:30 rotation is not resumed" in row["where"]


def test_q10_decision_capture_reads_exists_with_the_check_counts_from_code():
    row = _rows(state.cfg())["22"]
    assert row["status"] == "exists"
    assert f"{len(de.ENTRY_GATES)} entry checks" in row["where"]
    assert f"{len(de.EXIT_GATES)} exit checks" in row["where"]
    assert "no decision-conditions record" not in row["where"]
    assert _rows(state.cfg())["24"]["status"] == "exists"
    assert "Historical gates unavailable" in _rows(state.cfg())["24"]["where"]
    # the phrase quoted is the one the Trades page really prints
    assert "Historical gates unavailable" in (REPO / "web/templates/trades.html").read_text()


def test_q13_the_five_reworded_stages_print_their_numbers_from_code():
    cfg = state.cfg()
    rows = _rows(cfg)
    assert "_intraday_side_pass" in rows["03"]["where"]
    assert str(cfg.intraday_last_entry_time) in rows["03"]["where"]
    assert "164 cells" not in rows["15"]["where"]
    assert all(t in rows["15"]["where"] for t in ("TT01", "TT02", "TT03"))
    assert "tax saving" in rows["15"]["where"]
    assert "use as §11 target" in rows["17b"]["where"]
    assert "typed until stages 09-17 produce it" not in rows["17b"]["where"]
    assert f"at most {VE.RECORD_MAX_AGE_DAYS} days old" in rows["21"]["where"]
    margin = f"{round((VE.VALUATION_EXIT_MARGIN - 1) * 100):g}%"
    ceiling = f"{round((VE.RETARGET_PRICE_CEILING - 1) * 100):g}%"
    assert f"more than {margin} above" in rows["21"]["where"]
    assert f"no more than {ceiling} above the base" in rows["21"]["where"]
    assert "Den draft" in rows["21"]["where"] and "split or" in rows["21"]["where"]
    # stage 20 names the capped segments FROM CONFIG
    assert "a cash share only for Intraday and Ocean" in rows["20"]["where"]
    only = copy.copy(cfg)
    only.budget_capped_segments = ("intraday",)
    assert "a cash share only for Intraday —" in _rows(only)["20"]["where"]
    off = copy.copy(cfg)
    off.category_budgets_enabled = False
    assert "a cash share only for no segment" in _rows(off)["20"]["where"]
    for r in _rows(cfg).values():
        assert not re.search(r"\{[a-z_]+\}", r["where"]), r["code"]


def test_q_the_sequence_never_raises_when_a_number_cannot_be_read(monkeypatch):
    monkeypatch.setattr(VE, "RECORD_MAX_AGE_DAYS", "not a number")
    rows = _rows(state.cfg())
    assert "a set number of days old" in rows["21"]["where"]
    # the walk tree calls it with no argument
    assert len(D._sequence()["rows"]) == 26


# ------------------------------------------------------- step 6 · Den §2-3

def _engines_section(html: str) -> str:
    return html[html.find('id="engines"'):html.find('id="weights"')]


def test_e5_the_six_missing_entry_rules_are_printed_from_code(monkeypatch):
    from trading import ifr, intraday_bars
    cfg = state.cfg()
    monkeypatch.setattr(cfg, "intraday_entries_enabled", False)
    monkeypatch.setattr(cfg, "intraday_max_positions", 7)
    er = D._entry_rules_block(cfg, state.portfolio())
    # read out of engine.scan's own source, not typed
    assert er["halt_days"] == 3 and er["blackout_days"] == 3
    assert er["corr_threshold"] == 0.85 and er["corr_window"] == 60
    assert er["corr_min_overlap"] == 20
    assert er["ifr"]["hold_days"] == ifr.ACTIVE_DAYS_AFTER_FIRE
    assert er["intraday"]["required_bars"] == intraday_bars.required_bars(cfg)
    sec = _engines_section(_owner().get("/den").text)
    assert "den_entry_rules_marker" in sec
    assert "Budget / election halt" in sec and "Results blackout" in sec
    assert "correlation above 0.85" in sec
    assert "Market-damage size cut (IFR)" in sec
    assert "Intraday buying: <strong>OFF</strong>" in sec
    assert "at most 7 intraday positions at once" in sec
    assert "up to and including that day" in sec
    assert "your own BUY is not gated" in sec
    assert "Buy Desk" not in sec          # removed 3 Dec 2026 (row S1)
    assert "the 5-minute pass runs all session" in sec


def test_e5_a_rule_the_code_no_longer_has_prints_data_needed(monkeypatch):
    monkeypatch.setattr(D, "_literal", lambda src, pattern: None)
    er = D._entry_rules_block(state.cfg(), state.portfolio())
    assert er["halt_days"] is None and er["corr_threshold"] is None
    sec = _engines_section(_owner().get("/den").text)
    assert "from DATA_NEEDED calendar days before a Budget" in sec


def test_e6_the_exit_bracket_says_a_valuation_target_can_replace_k_atr(monkeypatch):
    cfg = state.cfg()
    monkeypatch.setattr(cfg, "valuation_exit_enabled", True)
    sec = _engines_section(_owner().get("/den").text)
    assert "den_valuation_target_marker" in sec and "VAL_TARGET_DOWN" in sec
    margin = round((VE.VALUATION_EXIT_MARGIN - 1) * 100)
    assert f"more than {margin}% above the buy price" in sec
    assert f"at most {VE.RECORD_MAX_AGE_DAYS} days old" in sec
    assert "keeps the bracket it was opened with" not in sec
    assert "for every new buy except Intraday" in sec
    assert "value range is usable" in sec and "default assumptions" in sec
    monkeypatch.setattr(cfg, "valuation_exit_enabled", False)
    sec = _engines_section(_owner().get("/den").text)
    assert "every target is k × ATR" in sec


def test_e22_no_page_says_the_regime_halves_a_trade(monkeypatch):
    from datetime import datetime
    from trading.regime import RegimeReading, classify
    from web.routes import regime_routes as R
    neutral = classify(nifty_close=100, nifty_200dma=99.5, pct_below_52w_high=-3,
                       vix=14, fii_5d_net=None)
    panic = classify(nifty_close=80, nifty_200dma=99.5, pct_below_52w_high=-11,
                     vix=26, fii_5d_net=None)
    assert neutral[0] == "neutral" and panic[0] == "panic"
    for reading in (neutral, panic):
        assert "half-size" not in reading[5]
        assert "Trade size is not changed by the regime" in reading[5]
    reg = RegimeReading(timestamp=datetime.utcnow(), nifty_close=100.0,
                        nifty_200dma=99.5, pct_below_52w_high=-3.0, vix=14.0,
                        fii_5d_net=None, regime="neutral", everest_active=True,
                        ocean_active=True, sizing_multiplier_everest=0.5,
                        sizing_multiplier_ocean=0.5, reasoning=neutral[5])
    monkeypatch.setattr(R, "_LAST_REGIME", reg)
    monkeypatch.setattr(R, "_LAST_REGIME_AT", datetime.utcnow())
    page = _owner().get("/engine").text
    assert "half-size" not in page and "50% size" not in page
    assert "trade size is not set by the regime" in page
    assert "cash held back: 0%" in page
    assert "Regime allows new buys" in page


def test_w11_the_intraday_score_table_counts_bars_not_days():
    from trading import intraday_bars
    from web.routes.strategy_routes import COMPONENT_DESCRIPTIONS
    cfg = state.cfg()
    tables = {t["mode"]: {r["component"]: r["description"] for r in t["rows"]}
              for t in D._weights(cfg)["tables"]}
    it = tables["intraday"]
    n = cfg.momentum_lookback_days
    assert f"last {n} five-minute bars ({n * intraday_bars.INTERVAL} minutes of trading)" in it["momentum_1m"]
    assert "21-day" not in it["momentum_1m"] and "63-day" not in it["relative_strength"]
    assert "less than one session" in it["relative_strength"]
    assert "75 bars a session" in it["vol_adj_upside"]
    # the daily segments and the shared dict keep their day wording
    assert tables["swing"]["momentum_1m"] == COMPONENT_DESCRIPTIONS["momentum_1m"][0]
    assert COMPONENT_DESCRIPTIONS["momentum_1m"][0].startswith("Last 21-day return")


# ---------------------------------------------- step 6 · Triggers, Register

def _row_html(html: str, trigger_id: str) -> str:
    i = html.find(trigger_id)
    assert i >= 0, trigger_id
    return html[i:html.find("</tr>", i)]


def test_t7_both_calibration_runs_are_named_on_both_pages():
    from trading import danger
    before = dict(danger.VERIFIED)
    c = _owner()
    den = c.get("/den").text
    sec = den[den.find("den_danger_marker"):den.find("den_trigger_counts_marker")]
    assert "data-den-danger-chip" in sec
    row = _row_html(sec, "T12W_0085")     # VERIFIED on the strict run ...
    assert "VERIFIED" in row and "REJECTED" in row   # ... REJECTED on the ±10% run
    assert "calibration-VERIFIED tripwires" not in sec
    page = c.get("/triggers/TATASTEEL.NS").text
    row = _row_html(page, "T12W_0085")
    assert "±10% run: REJECTED" in row and "data-trigger-danger-chip" in row
    assert "danger layer (strict +/-15% run): VERIFIED" in row
    index = c.get("/triggers").text
    assert "the next step when you order it" not in index
    from trading.triggers import CALIBRATION, TRIGGERS
    assert f"has been run for {len(CALIBRATION)} of {len(TRIGGERS)} triggers" in index
    assert f"Only the {len(danger.VERIFIED)} danger tripwires" in index
    assert "also blocks an Ocean dip buy" in index      # R4 veto, not held-only
    assert "only on stocks you already hold" not in index
    assert "danger layer (strict +/-15% run): VERIFIED" in _row_html(page, "T12W_0085")
    counts = den[den.find("den_trigger_counts_marker"):]
    assert "carry a verdict from the ±10% runs" in counts[:4000]
    assert danger.VERIFIED == before          # display only: nothing moved


def test_r17_the_register_notes_print_todays_numbers_from_code():
    from trading import register_v4 as rv
    from trading.risk_v2 import LiquidityRules
    from trading.universes import load_full_universe
    html = _owner().get("/register").text
    cfg = state.cfg()
    for old in ("2,393", "max_positions 80", "Rs 1Cr+", "computed on this page",
                "via rotation", "rank blend", "has no WATCH band", "{"):
        assert old not in html[html.find("U-01"):html.find("U-01") + 20000], old
    assert f"Universe file: {len(load_full_universe()):,} NSE names" in html
    # 2026-12-03 (row Z14): the ceiling is gone, and the note says so.
    assert "AM07 has no limit on the number of open positions" in html
    assert "book ceiling" not in html[html.find("U-02"):html.find("U-02") + 400]
    assert f"at least Rs {LiquidityRules().min_rupee_volume_5d_cr:g} Cr average daily turnover" in html
    items = rv.portfolio_items({}, {})
    assert items["W-030"].state == "NOT_BUILT" and items["W-031"].state == "NOT_BUILT"
    assert rv.fill_note("x {missing}", {"missing": None}) == "x DATA_NEEDED"


def test_s2_the_three_settings_hints_describe_todays_behaviour():
    from trading.measured_kelly import growth_vs_ruin
    from web.routes import settings_routes as SR
    cfg = state.cfg()
    card = dict((m[0], m[2]) for m in SR.MODE_CHOICES)["intraday"]
    assert "5-minute bars" in card and "Daily bars (6 months)" not in card
    hints = {r["name"]: r["hint"] for rows in SR._grouped().values() for r in rows}
    g = growth_vs_ruin(float(cfg.kelly_fraction))
    assert f"now {float(cfg.kelly_fraction):g}" in hints["kelly_fraction"]
    assert f"{g['growth_kept_pct']:g}% of the maximum growth" in hints["kelly_fraction"]
    assert "0.5 = half-Kelly (75%" not in hints["kelly_fraction"]
    assert "only Intraday and Ocean carry a cash bar" in hints["category_budgets_enabled"]
    assert "each of the six segments" not in hints["category_budgets_enabled"]
    assert not any("{" in h and "}" in h for h in hints.values())
    den = _owner().get("/den").text
    assert "only Intraday and Ocean carry a cash bar" in den


def test_l29_section_12_says_the_exit_target_was_tested_and_is_live(monkeypatch):
    cfg = state.cfg()
    monkeypatch.setattr(cfg, "valuation_exit_enabled", True)
    den = _owner().get("/den").text
    assert "pre-registered Phase-4 test, not yet run" not in den
    line = den[den.find("den_chain_tested_marker"):]
    line = line[:line.find("</span>")]
    assert "tested on 21 Oct 2026" in line and "never Intraday" in line
    assert "the EXIT target — ON" in line
    monkeypatch.setattr(cfg, "valuation_exit_enabled", False)
    den = _owner().get("/den").text
    assert "the EXIT target — switched OFF in §9" in den


def test_e22_an_untrusted_regime_reading_never_prints_allowed_or_a_zero_reserve(monkeypatch):
    from datetime import datetime
    from trading.regime import RegimeReading
    from web.routes import regime_routes as R
    reg = RegimeReading(timestamp=datetime.utcnow(), nifty_close=None,
                        nifty_200dma=None, pct_below_52w_high=None, vix=None,
                        fii_5d_net=None, regime="neutral", everest_active=True,
                        ocean_active=True, sizing_multiplier_everest=0.5,
                        sizing_multiplier_ocean=0.5, reasoning="insufficient data",
                        feed_ok=False)
    monkeypatch.setattr(R, "_LAST_REGIME", reg)
    monkeypatch.setattr(R, "_LAST_REGIME_AT", datetime.utcnow())
    monkeypatch.setattr(state.portfolio(), "last_regime", "panic", raising=False)
    page = _owner().get("/engine").text
    assert "Feed not trusted" in page and "Regime allows new buys" not in page
    import html as _html
    assert "keeps the last measured regime's brake (panic)" in _html.unescape(page)
    assert "cash held back: 40%" in page
    # the badge comes from the same reading as the headline
    card = page[page.find("EVEREST"):page.find("data-engine-everest-state")]
    assert "DORMANT" in card and "ACTIVE" not in card


def test_e22_the_everest_card_mirrors_the_engine_in_every_case(monkeypatch):
    from datetime import datetime
    from trading.regime import RegimeReading
    from web.routes import regime_routes as R
    cfg = state.cfg()

    def reading(regime, everest, feed_ok=True):
        return RegimeReading(timestamp=datetime.utcnow(), nifty_close=100.0, nifty_200dma=101.0,
                             pct_below_52w_high=-5.0, vix=15.0, fii_5d_net=None, regime=regime,
                             everest_active=everest, ocean_active=True,
                             sizing_multiplier_everest=0.0, sizing_multiplier_ocean=1.0,
                             reasoning="x", feed_ok=feed_ok)
    p = state.portfolio()
    monkeypatch.setattr(p, "last_regime", "neutral", raising=False)
    v = R._everest_verdict(reading("neutral", True, feed_ok=False), cfg)
    assert v["active"] and "sets no brake" in v["text"]          # engine buys: no sticky brake
    monkeypatch.setattr(p, "last_regime", None, raising=False)
    v = R._everest_verdict(reading("neutral", True, feed_ok=False), cfg)
    assert v["active"] and "no measured regime stored" in v["text"]
    monkeypatch.setattr(cfg, "correction_brake_enabled", False)
    v = R._everest_verdict(reading("correction", False), cfg)
    assert v["active"] and "correction brake is OFF" in v["text"]
    monkeypatch.setattr(cfg, "correction_brake_enabled", True)
    monkeypatch.setattr(cfg, "correction_vix_reentry", False)
    v = R._everest_verdict(reading("correction", False), cfg)
    assert not v["active"] and v["text"] == "Regime stops new scored buys"


def test_t7_the_triggers_footer_says_what_a_fire_does_with_the_switch_as_it_is(monkeypatch):
    from trading import danger
    cfg, p = state.cfg(), state.portfolio()
    monkeypatch.setattr(cfg, "danger_layer_enabled", False)
    assert "the danger layer is switched OFF" in _owner().get("/triggers").text
    monkeypatch.setattr(cfg, "danger_layer_enabled", True)
    monkeypatch.setattr(p, "danger_alerts_start", "2000-01-01", raising=False)
    assert "one firing tightens the stop and two or more sell half" in _owner().get("/triggers").text
    from datetime import date
    monkeypatch.setattr(p, "danger_alerts_start", date.today().isoformat(), raising=False)
    assert "alerts-only week" in _owner().get("/triggers").text


def test_t7_the_danger_hint_counts_its_tripwires_from_code():
    from trading import danger
    from web.routes import settings_routes as SR
    hints = {r["name"]: r["hint"] for rows in SR._grouped().values() for r in rows}
    n = len(danger.VERIFIED)
    panel = sum(1 for v in danger.VERIFIED.values() if v.get("needs_panels"))
    assert f"{n} tripwires that passed calibration" in hints["danger_layer_enabled"]
    assert f"{n - panel} price ones on the strict ±15% run" in hints["danger_layer_enabled"]
    assert "₹1,50,000 minimum ticket" in hints["kelly_fraction"] or "minimum ticket" in hints["kelly_fraction"]
