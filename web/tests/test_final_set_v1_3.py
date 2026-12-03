"""Owner order 2026-10-04: "also make these things as finale set V 1.1";
2026-10-05 "Go for A" (the ATR stop) made it V1.2; 2026-10-05 "make it
momentum only" (the measured-Kelly check) made it V1.3.

docs/FINAL_SET_V1_3.md records the live recipe. These pins check its key
numbers against the code, so a later change cannot leave the record saying
something the app no longer does. Changing a pinned number means the owner
ordered a change — and the page then becomes V1.4.
"""

from pathlib import Path

from trading.config import Config
from trading.modes import get_preset
from trading.risk_v2 import DRAWDOWN_LEVELS, DYNAMIC_CASH_RESERVE
from trading import targets
from trading.targets import ATR_TARGET_K

DOC = Path("docs/FINAL_SET_V1_3.md")


def _doc() -> str:
    return DOC.read_text()


def test_the_record_exists_and_names_itself():
    d = _doc()
    assert d.startswith("# FINAL SET V1.3")
    assert "finale set V 1.1" in d          # the owner's own words (V1.1)
    assert '"Go for A"' in d                # the V1.2 order
    assert '"make it momentum only"' in d   # the V1.3 order


def test_the_measured_kelly_check_is_momentum_only():
    """V1.3's one change. The check reads momentum's exits and gates the
    momentum pass only; the page must say so."""
    c, d = Config(), _doc()
    assert c.measured_kelly_enabled is True
    assert c.measured_kelly_modes == ("nifty200_momentum",)
    assert "| Measured-Kelly check | On, **momentum only**." in d
    flat = " ".join(d.split())
    assert "neither counted in the reading nor blocked by it" in flat


def test_money_lines_match_the_config():
    c, d = Config(), _doc()
    assert c.starting_capital == 5_00_00_000 and "₹5,00,00,000" in d
    assert c.sizing_mode == "slab" and c.kelly_fraction == 0.29
    assert "0.29 × Kelly" in d
    assert c.position_slab_value == 150_000 == c.min_position_value
    assert "**₹1,50,000**" in d
    assert c.kelly_max_pct == 0.05 and "5% of the book (₹25 lakh)" in d
    # 2026-12-02 (row Z14): no open-positions ceiling; the page says so.
    assert not hasattr(c, "max_positions") and "| No limit. Buying stops only" in d
    assert c.ocean_position_value == 168_750 and c.ocean_max_positions == 8
    assert "₹1,68,750, up to 8" in d
    assert c.measured_kelly_enabled is True


def test_category_shares_match_the_config():
    c, d = Config(), _doc()
    assert c.category_budgets_enabled is True
    from trading import category_budget as cb
    # every STORED share is still printed on the page...
    for category, field in cb.SHARE_FIELDS.items():
        assert f"**{cb.LABELS[category]} {getattr(c, field) * 100:.0f}%**" in d
    assert cb.configured_total(c) == 1.0
    # ...but since the owner's 2026-11-30 order only two of them BAR anything,
    # and the page must say which. Pinned on the config AND the page, so
    # neither can drift from the other.
    assert cb.capped_segments(c) == ("intraday", cb.OCEAN)
    flat = " ".join(d.split())
    assert ("Only **Intraday 10%** and **Ocean 2%** of deployable equity "
            "after reserve still cap a segment") in flat
    assert ("**Momentum, Short, Swing and Positional have NO total-capital "
            "bar**") in flat
    for category in cb.SHARE_FIELDS:
        barred = category in cb.capped_segments(c)
        assert (cb.share(c, category) is not None) is barred, category
    assert abs(cb.share_total(c) - 0.12) < 1e-9   # the ring-fenced part only


def test_reserve_ladder_matches_risk_v2():
    d = _doc()
    assert DYNAMIC_CASH_RESERVE["correction"] == 0.20
    assert DYNAMIC_CASH_RESERVE["panic"] == 0.40
    assert Config().cash_reserve_pct == 0.0
    assert "0% normally, 20% in a correction, 40% in a panic" in d


def test_entry_rules_match_the_config():
    c, d = Config(), _doc()
    assert c.universe_target_size == 1200 and "~1,200" in d
    assert c.ticker_blocklist == ("YESBANK.NS",) and "YESBANK" in d
    assert c.quality_blend_pct == 0.35 and "blended 35% with quality" in d
    assert (c.breadth_gate_enabled, c.breadth_block_low,
            c.breadth_block_high) == (True, 0.40, 0.65)
    assert "40%–65%" in d
    assert c.correction_brake_enabled is False
    assert c.candle_confirm_skip_modes == ("nifty200_momentum",)
    assert c.multi_formula_gate is False
    assert c.max_sector_positions == 12 and c.max_sector_exposure_pct == 0.25
    assert c.daily_loss_halt_pct == -0.02 and "−2% of equity" in d
    assert c.max_portfolio_heat_pct == 0.25


def test_floors_and_scan_order_match_the_code():
    from web.scheduler import _DAILY_MODE_ORDER
    d = _doc()
    assert list(_DAILY_MODE_ORDER) == [
        "nifty200_momentum", "intraday", "short", "swing", "positional"]
    assert "momentum → intraday → short → swing → positional" in d
    floors = {"nifty200_momentum": 62.0, "intraday": 72.0, "short": 70.0,
              "swing": 60.0, "positional": 68.0}
    for mode, floor in floors.items():
        assert get_preset(mode).min_score_to_enter == floor, mode
    assert "momentum **62** · intraday 72 · short 70 · swing 60 · positional 68" in d


def test_exit_table_matches_presets_and_targets():
    d = _doc()
    rows = {
        "nifty200_momentum": ("| Momentum | −5%, or 2 × ATR if wider (cap −15%) |",
                              -0.05, -0.15, 40.0, 200, 8.0),
        "intraday": ("| Intraday | −1.5% |", -0.015, -0.01, 40.0, 1, 1.0),
        "short": ("| Short | −3% |", -0.03, -0.04, 45.0, 63, 5.0),
        "swing": ("| Swing | −5% |", -0.05, -0.08, 45.0, 20, 4.0),
        "positional": ("| Positional | −10% |", -0.10, -0.12, 45.0, 252, 10.0),
    }
    for mode, (line, stop, trail, decay, hold, k) in rows.items():
        p = get_preset(mode)
        assert line in d, mode
        assert p.stop_loss_pct == stop, mode
        assert p.trailing_stop_pct == trail, mode
        assert p.score_decay_exit == decay, mode
        assert p.max_hold_days == hold, mode
        assert ATR_TARGET_K[mode] == k, mode
    assert get_preset("nifty200_momentum").take_profit_pct == 0.20
    assert "+20% (8 × ATR" in d


def test_the_atr_stop_matches_the_measured_constants():
    """V1.2's one change (owner 2026-10-05, "Go for A"). The numbers are the
    ones the study ran — research/stop_cooldown_study — not knobs."""
    c, d = Config(), _doc()
    assert c.atr_stop_enabled is True
    assert targets.ATR_STOP_MODES == ("nifty200_momentum",)
    assert targets.ATR_STOP_K == 2.0
    assert targets.ATR_STOP_CAP == 0.15
    assert "2 × ATR" in d and "cap −15%" in d
    assert "stop_cooldown_study" in d
    flat = " ".join(d.split())                 # the page wraps mid-sentence
    assert "Other categories keep their fixed stops" in flat


def test_drawdown_ladder_matches_risk_v2():
    d = _doc()
    assert [lvl[0] for lvl in DRAWDOWN_LEVELS] == [
        -0.05, -0.08, -0.10, -0.15, -0.20]
    assert DRAWDOWN_LEVELS[0][2] == 0.75
    assert "−5% → new trades 75% size" in d
    assert "−20% → close everything" in d


def test_switches_that_are_on_say_on():
    c, d = Config(), _doc()
    assert c.danger_layer_enabled and "| Danger layer | On." in d
    assert c.rotation_auto_enabled and c.rotation_min_progress == 0.90
    assert "| Rotation | On." in d and "90%+" in d
    assert c.ocean_enabled and "| Ocean | On," in d
    assert c.intraday_refresh_minutes == 30 and "every 30 minutes" in d
