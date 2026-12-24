"""Editable strategy settings."""

from __future__ import annotations

import logging
from dataclasses import fields
from datetime import datetime

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import auth, db, state
from ..templating import templates


router = APIRouter()
log = logging.getLogger(__name__)


def _mode_choices() -> list[tuple[str, str, str]]:
    """The mode cards, built from the live presets (truth pass 2026-10-15).

    The old literal cards had drifted from the 2026-09-10 horizon remap and
    named bar sizes no scan uses. Momentum reads 2 years of daily bars and
    short / swing / positional 6 months (engine.scan_universe); Intraday picks
    its list from daily bars and scores today's completed 5-minute bars (row
    S2, 2026-12-01). The hold is the preset's max_hold_days in calendar days,
    and the default mode is momentum (config.Config.mode)."""
    from trading.modes import PRESETS
    from ..market_panels import hold_words

    def _hold(m: str) -> str:
        pr = PRESETS[m]
        return hold_words(pr.max_hold_days, pr.square_off_time)

    return [
        ("intraday", "Intraday",
         f"Same-day trades, squared off at "
         f"{PRESETS['intraday'].square_off_time or '15:25'} IST. "
         f"Picks its list from daily bars (the most-traded names), then "
         f"scores completed 5-minute bars - the newest from today, the window "
         f"reaching back into earlier sessions."),
        ("short", "Short-term",
         f"Holds {_hold('short')}. Daily bars (6 months). Target k×ATR."),
        ("swing", "Swing",
         f"Holds {_hold('swing')}. Daily bars (6 months). Target k×ATR."),
        ("positional", "Positional",
         f"Holds {_hold('positional')}. Daily bars (6 months), "
         f"fundamentals weighted higher. Target k×ATR."),
        ("nifty200_momentum", "Nifty 200 Momentum 30",
         f"Default. 6m+12m vol-adjusted momentum blended with quality. Holds "
         f"{_hold('nifty200_momentum')}. Daily bars (2 years). Target k×ATR. "
         f"Evidence: docs/ folder."),
    ]


MODE_CHOICES = _mode_choices()


def _reserve_hint() -> str:
    """Cash Reserve hint, read from the regime table the engine applies
    (risk_v2.DYNAMIC_CASH_RESERVE). engine.scan overwrites
    cfg.cash_reserve_pct from that table at every scan, so a typed value
    only lasts until the next scan (truth pass 2026-10-15)."""
    try:
        from trading.risk_v2 import DYNAMIC_CASH_RESERVE as R
        ladder = ", ".join(f"{k.replace('_extension', '')} {v * 100:g}%"
                           for k, v in R.items())
    except Exception:
        ladder = "see the regime table on the Risk page"
    return ("Set by the MARKET REGIME at every scan (" + ladder + "). "
            "A number typed here is replaced at the next scan")


_RESERVE_HINT = _reserve_hint()


EDITABLE_FIELDS = [
    ("candle_confirm_enabled", "Candle Assistance On (1/0)", "Strategy", "number", 1,
     "Show supporting candle evidence. Neither ON nor OFF blocks an eligible buy or a protective exit; the setting is saved with each evaluated decision.", False),
    # (field_name, label, group, input_type, step, hint, is_pct)
    # F13: is_pct=True fields are stored as fractions (0.025) but SHOWN and
    # ENTERED as percentages (2.5) — no more "0.01 means 1%" confusion.
    ("starting_capital",        "Starting Capital (Rs)",  "Capital", "number", 1000, "Total paper capital to simulate", False),
    ("cash_reserve_pct",        "Cash Reserve %",          "Capital", "number", 0.5,  _RESERVE_HINT, True),
    ("position_size_value",     "Position Size (Rs)",      "Capital", "number", 1000, "Fixed Rs per new trade — used when Sizing Mode is 'fixed'", False),
    ("sizing_mode",             "Sizing Mode",             "Capital", "text",   None, "slab = LIVE (owner order 2026-09-10): score-driven size on a Rs 1.5 lakh floor · fixed = flat Position Size · half_kelly = Kelly with no slab", False),
    ("kelly_fraction",          "Kelly Fraction",          "Capital", "number", 0.05, "The share of full Kelly that sizing uses — now {kelly_fraction}: if the assumed edge is right, it keeps {kelly_growth}% of the maximum growth with a {kelly_halving}% chance of ever halving the book. In slab sizing it sets the size above the {slab} minimum ticket. 0.5 would be half-Kelly. NEVER above 1.0", False),
    ("kelly_ic",                "Kelly IC (assumed edge)", "Capital", "number", 0.01, "Assumed information coefficient. Higher = bigger bets. 0.05 is realistic", False),
    ("kelly_max_pct",           "Kelly Max % per Position","Capital", "number", 0.5,  "Hard ceiling per name under Kelly sizing", True),
    ("max_position_pct",        "Max % per Position",      "Capital", "number", 0.5,  "Fallback sizing when Position Size (Rs) is 0", True),
    ("max_sector_positions",    "Max Positions per Sector","Capital", "number", 1,    "Diversification cap", False),
    ("category_budgets_enabled","Category Cash Shares On (1/0)","Capital","number", 1,  "OWNER ORDER 2026-11-21, narrowed 2026-11-30: 1 = only {capped_segments} carry a cash bar — each spends only its own share of deployable capital; every other segment has no bar and uses the cash that is left. Unused shares stay as cash. 0 = no bar for any segment (one shared pot). Ocean keeps its ticket and slot limits. Usage on the Risk page", False),
    ("budget_share_momentum",   "Momentum Cash Share %",   "Capital", "number", 1,    "INACTIVE since the owner's 2026-11-30 decision — this segment has NO total-capital bar and draws on whatever the book has left, so this number changes nothing. The number is kept so a bar can be put back — that is one code setting, not a field on this form, so ask for it. Was: share of deployable capital momentum may spend (owner pick: 30)", True),
    ("budget_share_intraday",   "Intraday Cash Share %",   "Capital", "number", 1,    "Owner pick: 10. ACTIVE — Intraday and Ocean are the only segments with a total-capital bar left (owner 2026-11-30). Returns to cash every day at the 15:25 square-off", True),
    ("budget_share_short",      "Short Cash Share %",      "Capital", "number", 1,    "INACTIVE since the owner's 2026-11-30 decision — this segment has NO total-capital bar and draws on whatever the book has left, so this number changes nothing. The number is kept so a bar can be put back — that is one code setting, not a field on this form, so ask for it. Was owner pick: 24", True),
    ("budget_share_swing",      "Swing Cash Share %",      "Capital", "number", 1,    "INACTIVE since the owner's 2026-11-30 decision — this segment has NO total-capital bar and draws on whatever the book has left, so this number changes nothing. The number is kept so a bar can be put back — that is one code setting, not a field on this form, so ask for it. Was owner pick: 24", True),
    ("budget_share_positional", "Positional Cash Share %", "Capital", "number", 1,    "INACTIVE since the owner's 2026-11-30 decision — this segment has NO total-capital bar and draws on whatever the book has left, so this number changes nothing. The number is kept so a bar can be put back — that is one code setting, not a field on this form, so ask for it. Was owner pick: 10", True),
    ("budget_share_ocean",      "Ocean Cash Share %",      "Capital", "number", 1,    "Owner pick: 2. ACTIVE — Ocean and Intraday are the only segments the owner left a total-capital bar on (2026-11-30). Ocean uses this share as well as its ticket and slot limits. While Ocean Reserve % (Strategy) is above 0 that reserve REPLACES this share (owner order 2026-12-02)", True),
    ("stop_loss_pct",           "Stop Loss %",             "Risk",    "number", 0.5,  "The category's stop (negative % e.g. -5). For momentum it is the FLOOR: the ATR stop below can only widen it. Applies to new trades; held positions keep the stop they were opened with", True),
    ("atr_stop_enabled",        "ATR Stop On (1/0)",       "Risk",    "number", 1,    "OWNER ORDER 2026-10-05 ('Go for A'). 1 = a new MOMENTUM buy's stop is the wider of the category stop (-5%) and 2 x its own 14-day ATR, capped at -15%. MEASURED (research/stop_cooldown_study): beat the fixed -5% in train (+2.82 vs +0.88) and in the holdout (+21.14 vs +19.33), 30% fewer stop-outs. Cost: trade size is unchanged, so a losing trade on a jumpy name can lose more than 5% (6.8% on average, 15% at most). 0 = fixed stop. Other categories always use their fixed stop", False),
    ("stop_on_close_enabled",   "Stop Judged On The Day's Close On (1/0)", "Risk", "number", 1, "YOUR ORDER (row U18, 24 Dec: 'build part 8 switched off'). 0 (as shipped) = every stop acts at each 30-minute check, as before. 1 = for MOMENTUM holdings a dip under the stop in the day does not sell: the stop is judged at the 15:20 check on its own price, and a hard stop one more stop distance below it (twice the distance below the buy price for a stop not moved since the buy) still sells at once. A day whose official close ends under the stop without a sale is sold at the next check, as today; when that close cannot be read the stop acts at that check as before. Target, trail, score floor, holding limit and the danger checks (their half sale on two alarms too) act in the day as before. TESTED on 12 years: +0.43 and +0.38 points a trade before and after July 2020 (11,043 finished trades of 11,055 Momentum buys), about +4 points of return on the whole book in total over each half's three test periods; the one pass of 41 tried rules, worse in two of the three losing periods and for buys of 3 of the 12 years. A loss on one stock in a day can reach about twice its stop distance, more on a gap; the limit on total risk still counts each holding at its stop. The test sold at the day's own close; the app sells at the 15:20 price or next morning. If the app starts without reading these settings, this switch is off (stops act at once) until they are read.", False),
    ("take_profit_pct",         "Take Profit %",           "Risk",    "number", 0.5,  "FALLBACK target only. A new trade's target is k x its own 14-day ATR, kept inside the category's band (Den section 2); this % is used only when the ATR cannot be computed. Held positions keep the target they were opened with", True),
    ("valuation_exit_enabled",  "Valuation exit target (1/0)", "Risk", "number", 1,   "OWNER ORDER 2026-10-21 (item 19, 'Wire A3' + 'Exit as tested'). 1 = a new buy (not intraday) whose stored valuation record is attractive/watch, range OK, at most 35 days old and with a base above fill x 1.05 takes that BASE as its target instead of k x ATR; a held k x ATR position is re-targeted once when its record qualifies; every valuation target is re-marked each closed month with the Sensex and its sector index, and one re-marked at or below the month-end close is sold at the next in-session pass (VAL_TARGET_DOWN). MEASURED before wiring: TEST +5.68% vs +5.46% on k x ATR, max DD -4.18 vs -4.11, 33% of entries covered (docs/VALUATION_EXIT_2026-10-21.md). 0 = no new valuation targets, re-targets, re-marks or VAL_TARGET_DOWN exits; positions already on a valuation target KEEP the target they have (nothing on a held name changes silently)", False),
    ("trailing_stop_pct",       "Trailing Stop %",         "Risk",    "number", 0.5,  "From peak price (negative %)", True),
    ("score_decay_exit",        "Score Decay Exit",        "Risk",    "number", 1,    "Exit if score drops below this", False),
    ("max_hold_days",           "Max Hold (days)",         "Risk",    "number", 1,    "Safety cap on holding period", False),
    ("daily_loss_halt_pct",     "Daily Loss Kill Switch %","Risk",    "number", 0.5,  "Negative %. If the book falls this much in one day, the engine (1) blocks new entries for the rest of the day AND (2) sells every open position that has a live quote at the next exit check in market hours; a name with no quote stays open. Applies only while 'Daily Kill Switch On' is 1", True),
    ("daily_kill_switch_enabled", "Daily Kill Switch On (1/0)", "Risk", "number", 1, "YOUR ORDER (row S10): 0 = the daily loss rule is OFF - a day's loss sells nothing and stops no buy (the live setting since your order; the drawdown ladder, stops and targets are separate and unchanged). 1 = the old rule: at the % above the engine blocks new buys for the day and sells every holding with a live quote.", False),
    ("drawdown_deep_steps_enabled", "Drawdown -15/-20% Sell Steps On (1/0)", "Risk", "number", 1, "YOUR ORDER (row S10 part 1b, 21 Dec): 0 = the drawdown ladder stops at its -10% step - a fall of 15% or 20% from the peak sells nothing more (the live setting since your order; the -5% smaller-buys, -8% no-new-buys and -10% cut-half steps still apply). Note: with 0, a deep fall keeps new buys stopped until the book is back above -8% of its peak or the remaining holdings leave on their own exits (the old -20% step emptied the book and restarted buying). 1 = the old ladder: -15% sells 80% of the holdings, -20% sells all of them; switched back to 1 during a deep fall, those steps start afresh on what is held then (80% or all of it, at the next exit check).", False),
    ("min_score_to_enter",      "Min Score to Enter",      "Strategy","number", 1,    "Entry floor for the category selected above. Momentum: applies to the momentum + quality blend. Intraday, short, swing, positional: applies to the AM07 composite on that category's own weights. A floor put to use in New strategy (Closed Trades) is used instead while it is in use; the size of a buy is still counted from this one", False),
    ("ocean_enabled",           "Ocean Engine On (1/0)",   "Strategy","number", 1,    "1 = ON (default): Ocean dip buys run in every market regime, beside momentum, but only when all four safety rails pass (VIX knife, damage cluster, stock reclaim, danger veto). 0 = parked. Ocean picks skip the score floor, the momentum gate and the breadth gate", False),
    ("ocean_reserve_pct",       "Ocean Reserve %",         "Strategy","number", 0.5,  "OWNER ORDER 2026-12-02 ('Kept for Ocean dips', '25 lac yes'): this % of the book is held back for Ocean's dip buys only. No other segment may spend it; Ocean may use all of it in any market state (it replaces Ocean's 2% share). The market-state reserve (correction 20%, panic 40%) still binds every other segment. 0 = no Ocean reserve. Capped at 50%", True),
    ("ocean_max_positions",     "Ocean Max Positions",     "Strategy","number", 1,    "Most Ocean dip positions held at once, each at the fixed Ocean ticket. 14 x Rs 1,68,750 = Rs 23.6 L uses the 5% reserve in full (owner order 2026-12-02); 8 stopped at Rs 13.5 L", False),
    ("breadth_gate_enabled",    "Breadth Gate On (1/0)",   "Strategy","number", 1,    "1 = (default) block new buys in EVERY category pass (momentum, intraday, short, swing, positional) while the share of stocks above their 200DMA sits INSIDE the band below (measured 40-65%). Below the low edge (washed out) and above the high edge (healthy) buying is allowed. Ocean and VIX-crush re-entry buys are exempt. The band was measured on momentum picks only; applying it to the other four is your order, not a measurement", False),
    ("breadth_block_low",       "Breadth Band Low",        "Strategy","number", 0.01, "Low edge of the no-buy band, share of stocks above their own 200DMA (measured 0.40). BELOW this the tape is washed out and entries are allowed", False),
    ("breadth_block_high",      "Breadth Band High",       "Strategy","number", 0.01, "High edge of the no-buy band (measured 0.65). Above this breadth is healthy and entries are allowed", False),
    ("correction_brake_enabled","Correction Brake On (1/0)","Strategy","number", 1,   "0 = OWNER ORDER 2026-08-09: engine buys even when Nifty is below its 200DMA (correction). 1 = restore the old brake. Panic always blocks", False),
    ("rotation_auto_enabled",  "Auto Rotation On (1/0)",  "Strategy","number", 1,    "OWNER ORDER 2026-09-04: a position >=90% of the way to its target is SOLD at the scan to fund a pick THIS scan is buying. OWNER ORDER 2026-12-02 (check the buy first): the buy is rehearsed before any sale, and a holding is sold only when that lets a pick open or buy at least one minimum ticket more - or, when cash is under 5% of the book, on a day a pick passes every check. Only as many as needed; owner picks never rotated; no live quote = skipped", False),
    ("danger_layer_enabled",   "Danger Layer On (1/0)",   "Strategy","number", 1,    "OWNER ORDER 2026-08-11: {danger_n} tripwires that passed calibration guard held names ({danger_price} price ones on the strict ±15% run, {danger_panel} sector/index panel ones on the ±10% run; the Triggers page chips show the ±10% run). 1 fire = the stop is raised to a leash below the live price, the WIDER of 2.5%, the position's own category stop and its own entry stop width (never loosened); 2+ fires = exit half. Sell side only. XR-060 REPAIRED 2026-11-27: all 10 price tripwires and both panel ones now count — before that only T12W_0079 and T12W_0096 could, because the other eight answer with a NumPy boolean the checker tested by identity. A tripwire whose own minimum history (70 bars) is not met abstains, and a name is acted on once a day", False),
    ("loss_halt_scope",         "Loss halt scope",         "Strategy", "text",   None, "OWNER ORDER 2026-10-21 ('Halt only the category that lost'). category = (default) the daily loss halt counts losing strategy exits PER CATEGORY: two losing momentum exits halt momentum for the day, the other four keep buying; limit per category = max(2, 10% of that category's open + lost today). book = the old rule, every category halted once the whole book's losers reach max(2, 10% of the book). Only these two words are accepted", False),
    ("measured_kelly_enabled", "Measured Kelly Check On (1/0)", "Strategy","number", 1, "AUDIT F-9, owner order 2026-10-02 ('write it'). 1 = the scan reads Kelly from your OWN closed strategy exits (never your sells, square-offs, kill switch or ladder): no measured edge = each new scan entry CAPPED at the Rs 1.5L minimum ticket, never refused (owner decision 2026-11-27, 'cap only, never block'); measured edge = each new trade capped at that size (never below the slab, never raised). Your BUY button is never blocked. 0 = off. Reading on the Risk page. OWNER ORDER 2026-10-05 ('make it momentum only'): it counts MOMENTUM exits only and gates MOMENTUM buys only — intraday, short, swing, positional and Ocean are neither counted nor blocked.", False),
    ("measured_kelly_block_enabled", "Measured Kelly Veto On (1/0)", "Strategy","number", 1, "OWNER DECISION 2026-11-27, from an options card: 'Cap only, never block'. 0 = a reading with NO measured edge caps every new scan entry at the Rs 1.5L minimum ticket and the scan keeps buying, so the book can go on recording the exits the check needs. 1 = restores the 2026-10-02 veto: no measured edge means NO new scan entries in that pass. The veto had switched momentum off on a sample of NINE closed trades while the confidence ramp needs 300, so the book could not earn the record that would clear it. Either way your own BUY button is untouched, and the check can only cut a size, never raise one.", False),
    ("intraday_entries_enabled", "Intraday Entries On (1/0)", "Strategy", "number", 1, "OWNER REQUEST 2026-11-30. 1 = the Intraday segment scans and BUYS as usual. 0 = it still scans, scores and shows every intraday pick on the scan page, but opens NO position — each pick is listed as skipped for 'intraday entries switched off' and one INTRADAY_ENTRIES_OFF line a day is journaled. Intraday positions you already hold keep their stops, targets and the 15:25 square-off either way, and your own BUY button is never gated by this switch. The same switch is ONE TAP on the Dashboard (the 'Intraday buying' button).", False),
    ("multi_formula_gate",     "Three-Formula Filter On (1/0)", "Strategy","number", 1, "OWNER ORDER 2026-09-11. 0 = show the ASH08 (68) and AshStocks (70) verdicts on every stock but let AM07 decide (default). 1 = a pick must clear those floors too. MEASURED before you switch it on: ASH08's floor removes only 3% of our candidates (its quality leg is data coverage, so 68 means '6m return above +0.385%'), and AshStocks' live 20-day rule scored -0.77 train / -0.45 test. See research/ash_formula_study/", False),
    ("breakout_threshold_pct",  "Breakout Threshold %",    "Strategy","number", 0.5,  "Within N% of 20-day high", True),
    ("volume_confirm_ratio",    "Volume Gate 1 mark (trend)", "Strategy","number", 0.1,  "Volume Gate 1: the average volume of the last 5 bars must be at least this many times the average of the last 20 (5-minute bars in Intraday, daily bars elsewhere). 0 = off for the category selected above (Momentum's own setting)", False),
    ("vix_sizing_enabled",      "VIX Size Multiplier On (1/0)", "Strategy","number", 1, "OWNER DECISION 2026-11-26. 0 = (default) off. 1 = the size of each new AUTOMATIC score-sized buy is multiplied by the India VIX band: x1.15 under 12, x1.00 for 12-16, x0.80 for 16-20, x0.65 for 20-25, x0.50 at 25 and above; never below the minimum ticket, never above the 5% cap or the measured-Kelly cap; not applied to Ocean or to your own BUY button. TESTED BEFORE BUILDING, NOT SUPPORTED (research/vix_sizing_study): per rupee +3.42% with it against +3.43% without; buys at VIX 25+ were the best band; the worst six months had VIX 12.8-15.6, where the multiplier is 1.00", False),
    ("volume_gate1_enabled",    "Volume Gate 1 On (1/0)",  "Strategy","number", 1,    "OWNER DECISION 2026-11-26 (two volume gates shown separately). 1 = (default, as before) a stock below the Gate 1 mark fails the timing check and is not bought. 0 = Gate 1 is still measured and shown, but timing rests on the breakout check alone", False),
    ("futures_oi_score_enabled", "Futures Open Interest in Score (1/0)", "Strategy","number", 1, "Row D2, 23 Dec 2026. 0 = (default) off: this part of the Swing and Positional score stays at the neutral 50, as since August. 1 = the futures open-interest reading counts with its 5% weight, at most 1.25 points up or down. TESTED BEFORE SWITCHING, NO INFORMATION FOUND (research/futures_oi_2026-12-23): over 76,807 readings its rank correlation with the next 5, 20 and 60 sessions is between -0.015 and +0.014. The reading is shown on the stock card either way", False),
    ("volume_gate2_enabled",    "Volume Gate 2 On (1/0)",  "Strategy","number", 1,    "OWNER DECISION 2026-11-26. Volume Gate 2 = the latest bar's volume is at least 1.5x the average of the 20 bars before it. 1 = (default) it refuses a buy in INTRADAY only; in the other four categories it is a reading on the Scan page. 0 = a reading everywhere. Not tested against returns in any category", False),
    # F15 pyramiding — opt-in add-to-winners
    ("pyramid_enabled",         "Pyramiding On (1/0)",     "Pyramiding (F15)", "number", 1,   "1 = add to winners in tranches, 0 = off", False),
    ("pyramid_trigger_pct",     "Pyramid Step %",          "Pyramiding (F15)", "number", 0.5, "Add a tranche each +N% above entry", True),
    ("pyramid_add_pct",         "Pyramid Add Size %",      "Pyramiding (F15)", "number", 5,   "% of the original size per tranche", True),
    ("max_pyramid_adds",        "Max Pyramid Adds",        "Pyramiding (F15)", "number", 1,   "Cap on number of tranches", False),
]

# Which config fields are stored as fractions but shown as % (F13)
_PCT_FIELDS = {name for name, *_rest, is_pct in EDITABLE_FIELDS if is_pct}


# Fields apply_mode_preset() overwrites on every boot — editing them in
# Settings looks like it works and then silently reverts (surfaced 2026-07-31).
PRESET_OWNED_FIELDS = [
    "stop_loss_pct", "take_profit_pct", "trailing_stop_pct", "score_decay_exit",
    "max_hold_days", "min_score_to_enter", "breakout_threshold_pct",
    "volume_confirm_ratio",
]


def _universe_paste_cap(cfg) -> int:
    """How many names the Settings universe box will accept.

    DERIVED from the app's own universe target so the guard can never refuse
    the list the engine is already scanning. Floors at 100 so a small
    configured target still leaves the owner room to paste a bigger list.
    """
    target = int(getattr(cfg, "universe_target_size", 0) or 0)
    return max(100, target)


def _dead_trail_positions() -> list[dict]:
    """AUDIT F-18 (2026-10-02): held positions whose OWN stop and target
    (k x ATR since 2026-09-10) leave the trail no room to fire, each judged
    on its own mode's trail. Display only."""
    from trading.exits import trail_reach
    out: list[dict] = []
    try:
        eng = state.engine()
        for pos in list(state.portfolio().positions.values()):
            mode = getattr(pos, "mode", "") or "nifty200_momentum"
            r = trail_reach(pos, eng.mode_cfg(mode))
            if not r["live"]:
                out.append(r)
    except Exception:
        log.exception("per-position trail check failed")
    return out


def _trail_warning() -> dict | None:
    """None when the trailing stop can actually fire; otherwise the numbers."""
    cfg = state.cfg()
    try:
        live, need = cfg.trail_is_reachable()
    except Exception:
        return None
    if live:
        return None
    return {
        "stop": round(cfg.stop_loss_pct * 100, 1),
        "target": round(cfg.take_profit_pct * 100, 1),
        "trail": round(cfg.trailing_stop_pct * 100, 1),
        "need": round(need * 100, 2),
        "window": round((cfg.take_profit_pct - need) * 100, 2),
    }


def _hint_values(cfg) -> dict:
    """Row S2 (2026-12-01): live numbers some hints print, read from the
    running config at render (each on its own; DATA_NEEDED when unreadable)
    so a hint can never describe last month's setting again."""
    out = {}

    def put(key, fn):
        try:
            out[key] = fn()
        except Exception:
            out[key] = "DATA_NEEDED"

    def growth():
        from trading.measured_kelly import growth_vs_ruin
        return growth_vs_ruin(float(cfg.kelly_fraction))

    def capped():
        from trading import category_budget as cb
        names = [cb.LABELS.get(c, c) for c in cb.capped_segments(cfg)]
        return " and ".join(names) if names else "no segment"

    put("kelly_fraction", lambda: f"{float(cfg.kelly_fraction):g}")
    put("kelly_growth", lambda: f"{growth()['growth_kept_pct']:g}")
    put("kelly_halving", lambda: f"{growth()['halving_risk_pct']:g}")
    def slab():
        from ..templating import inr
        return "₹" + inr(float(cfg.position_slab_value))

    def danger_counts():
        from trading import danger
        panel = sum(1 for v in danger.VERIFIED.values() if v.get("needs_panels"))
        return len(danger.VERIFIED), len(danger.VERIFIED) - panel, panel

    put("slab", slab)
    put("danger_n", lambda: str(danger_counts()[0]))
    put("danger_price", lambda: str(danger_counts()[1]))
    put("danger_panel", lambda: str(danger_counts()[2]))
    put("capped_segments", capped)
    return out


def _fill_hint(hint: str, values: dict) -> str:
    out = str(hint or "")
    for key, value in values.items():
        out = out.replace("{" + key + "}", str(value))
    return out


def _grouped() -> dict[str, list[dict]]:
    cfg = state.cfg()
    values = _hint_values(cfg)
    groups: dict[str, list[dict]] = {}
    for name, label, group, type_, step, hint, is_pct in EDITABLE_FIELDS:
        raw = getattr(cfg, name, None)
        # 2026-10-15: an on/off flag renders as 1 / 0. It used to render the
        # word "True"/"False" into a type=number box, which a browser shows
        # EMPTY and posts as "" — and the save reads "" as OFF, so one Save
        # of the algo form switched every flag (Ocean, danger layer, breadth
        # gate, ATR stop, category shares, rotation, measured Kelly …) off.
        # Checked first: bool is a subclass of int.
        if isinstance(raw, bool):
            display = int(raw)
        # Show percentages, not fractions
        elif is_pct and isinstance(raw, (int, float)):
            display = round(raw * 100, 4)
        else:
            display = raw
        groups.setdefault(group, []).append({
            "name": name,
            "label": label,
            "value": display,
            "type": type_,
            "step": step,
            "hint": _fill_hint(hint, values),
            "is_pct": is_pct,
        })
    return groups


def algo_context() -> dict:
    """Everything _settings_algo.html needs — the ALGO half of the old
    Settings page. OWNER ORDER 2026-10-12 ("setting will only have the APP
    SETTINGS, NOT THE ALGO, that will move to MARS Den"): the form is now
    rendered inside /den section 9 (web/routes/den_routes.py) with the SAME
    action and field names, so the POST handlers below are untouched."""
    cfg = state.cfg()
    return {
        "groups": _grouped(),
        "settings_read": state.SETTINGS_READ["ok"],
        "trail_warn": _trail_warning(),
        "trail_dead": _dead_trail_positions(),
        "stop_on_close_on": bool(getattr(cfg, "stop_on_close_enabled", False)),
        "preset_fields": PRESET_OWNED_FIELDS,
        "modes": MODE_CHOICES,
        "current_mode": getattr(cfg, "mode", "swing"),
        # OWNER ORDER 2026-08-20: the custom universe, shown for editing.
        # Since 2026-08-30 the weekly liquidity rebuild
        # (scheduler.refresh_liquid_universe) rewrites it; every category
        # reads it (engine.scan_universe). Blank = momentum scans the
        # rotating full-NSE bucket, the other four the base list.
        "custom_universe": list(getattr(cfg, "custom_universe", ()) or ()),
        "universe_target": int(getattr(cfg, "universe_target_size", 0) or 0),
        "base_universe_n": len(getattr(cfg, "universe", ()) or ()),
    }


@router.get("/settings", response_class=HTMLResponse)
def settings_view(request: Request, saved: str | None = None):
    """APP settings only since 2026-10-12 (phone alerts, Upstox, storage,
    purge) plus the result banners every save redirects to. The algo form
    moved to /den#algo-settings — see algo_context()."""
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(
        request, "settings.html",
        {
            "user": auth.current_user(request),
            "active": "settings",
            "saved": saved,
            "db_status": state.db_status(),
            "push": _push_state(),
        },
    )


def _push_state() -> dict:
    from .. import push_ntfy
    try:
        return push_ntfy.get_state()
    except Exception:
        return {"available": False, "enabled": False, "topic": ""}


@router.post("/settings/push/{action}")
def settings_push_toggle(request: Request, action: str):
    """Owner-only: enable/disable phone alerts, or send a test push."""
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/settings?saved=denied", status_code=303)
    from .. import push_ntfy
    if action == "enable":
        push_ntfy.enable()
    elif action == "disable":
        push_ntfy.disable()
    elif action == "test":
        push_ntfy.send("AM07 test", "Phone alerts are working. 🔔")
    return RedirectResponse("/settings", status_code=303)


def _mode_busy() -> bool:
    """AUDIT S-6 (2026-10-02): a Settings save during the 09:20 rotation used
    to change the shared Config underneath a running scan pass — and the
    rotation restores the mode it STARTED with when it ends, so a mode switch
    made mid-rotation was silently undone. True while either a scan pass holds
    the mode lock or the rotation loop is between passes."""
    try:
        from .. import scheduler
        if scheduler._ROTATION_LOCK.locked():
            return True
    except Exception:
        pass
    return False


def _under_mode_lock(body, *args, busy_url: str):
    """Run a Settings change while holding the shared mode lock. Async
    routes run on the event loop, so this never WAITS — a scan in progress
    returns the owner to a 'busy, nothing changed' notice at once."""
    from trading.modes import MODE_LOCK
    if _mode_busy() or not MODE_LOCK.acquire(blocking=False):
        return RedirectResponse(busy_url, status_code=303)
    try:
        return body(*args)
    finally:
        MODE_LOCK.release()


@router.post("/settings/mode")
async def settings_mode_quick_switch(request: Request):
    """One-button mode switch from the Dashboard chip row."""
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/?error=owner_only", status_code=303)
    form = await request.form()
    return _under_mode_lock(_mode_switch_body, form,
                            busy_url="/settings?saved=busy")


def _mode_switch_body(form):
    new_mode = form.get("mode")
    if new_mode in {m[0] for m in MODE_CHOICES}:
        cfg = state.cfg()
        cfg.mode = new_mode
        cfg.apply_mode_preset()
        stored = _settings_stored({"mode": new_mode})       # under the lock an exit check needs: 20 seconds at most, and read back
        state.reload_config()
        if not stored:
            return RedirectResponse("/settings?saved=unsaved", status_code=303)
    return RedirectResponse("/", status_code=303)


# ---------------------------------------------------------------------------
# OWNER REQUEST 2026-12-01 ("give me a single click on dashboard"): the
# Intraday buying switch as ONE tap on the Dashboard. Same flag as the Den's
# "Intraday Entries On (1/0)" box (cfg.intraday_entries_enabled, 2026-11-30).
#
# Why this route does NOT go through _under_mode_lock like the mode switch:
#   * it changes neither the mode nor a preset - one boolean on the config
#     object the scan reads (engine.scan: cfg = self.cfg), so there is nothing
#     for a running pass to restore over it and no engine to rebuild;
#   * the mode lock is held for the whole 09:20 / 14:30 rotation and by every
#     5-minute Intraday pass. A switch whose job is "stop buying" must not
#     answer "busy, nothing changed" at exactly the moments the app is buying.
# It takes effect at the NEXT Intraday pass: a pass reads the flag once,
# before its buy step (engine.py, `intraday_off`); one already in that step
# finishes it.
INTRADAY_SWITCH_STATES = ("on", "off", "already_on", "already_off",
                          "on_not_saved", "off_not_saved", "bad_request")


def _norm_setting(v):
    """A stored value as the database hands it back (tuples come back as lists)."""
    if isinstance(v, (list, tuple)):
        return [_norm_setting(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _norm_setting(x) for k, x in v.items()}
    if isinstance(v, float) and v != v:
        return "NaN"                             # a stored NaN is handed back as NaN
    return v


#: how long a Settings save waits for a weekly rebuild that is storing its list
UNIVERSE_LOCK_WAIT_S = 5.0


def _settings_stored(overrides: dict) -> bool:
    """Row S44 (owner "OK"): write the keys and report True only when the
    database hands every one of them back. A run with no database configured
    at all (dev, tests) has nothing to confirm and reports True, exactly as
    before; on the live app a database that is down, refuses the write or
    hands back a different value reports False, and the screen says the change
    holds for this run only.

    The scan list (review 3) is stored under state.UNIVERSE_LOCK, the lock the
    weekly rebuild holds while it puts its own list in use and stores it, and
    only while it is STILL the list in use: a rebuild that landed while this
    save was being prepared has replaced it (as the weekly rebuild replaces any
    hand-typed list) and stored its own - writing ours would put the older
    list back for the next restart."""
    if not overrides:
        return True
    if "custom_universe" not in overrides:
        return _settings_handed_back(overrides)
    if not state.UNIVERSE_LOCK.acquire(timeout=UNIVERSE_LOCK_WAIT_S):
        # a rebuild is still storing its list (a stalled database): nothing
        # of this save is written, and the screen says so
        state.UNIVERSE_UNSAVED["on"] = True
        return False
    try:
        in_use = set(getattr(state.cfg(), "custom_universe", ()) or ())
        if set(overrides["custom_universe"] or ()) != in_use:
            rest = {k: v for k, v in overrides.items() if k != "custom_universe"}
            return _settings_handed_back(rest) if rest else True
        ok = _settings_handed_back(overrides)
        # the list in use is ahead of the stored one until a write of it is
        # confirmed (read by the unchanged-box branch of the next save)
        state.UNIVERSE_UNSAVED["on"] = not ok
        return ok
    finally:
        state.UNIVERSE_LOCK.release()


def _settings_handed_back(overrides: dict) -> bool:
    try:
        if not db.mongo_expected():
            db.save_settings(dict(overrides))
            return True
        if not db.is_connected():
            return False
        with db.bounded("settings save"):       # a save holds the lock an exit check needs: 20 seconds at most
            db.save_settings(dict(overrides))
            stored = db.load_settings()
    except Exception as e:                       # noqa: BLE001
        log.warning("settings save not confirmed: %s", e)
        return False
    # `k in stored`: a failed read hands back {} - a key that is not there is
    # not "stored", whatever its value (None included)
    return all(k in stored and _norm_setting(stored[k]) == _norm_setting(v)
               for k, v in overrides.items())


def _setting_confirmed(key: str, value) -> bool:
    """Write ONE settings key and report True only when the database hands
    the same value back. db.save_settings swallows its own failure (and does
    nothing at all while Mongo is offline), so its silence proves nothing -
    and a switch that is forgotten at the next restart must say so."""
    try:
        if not db.is_connected():
            return False
        with db.bounded("one setting"):
            db.save_settings({key: value})
            return db.load_settings().get(key) is value
    except Exception as e:                       # noqa: BLE001
        log.warning("settings key %s not confirmed: %s", key, e)
        return False


def set_intraday_entries(want: bool, source: str) -> str:
    """Set the Intraday buying switch. Returns one of INTRADAY_SWITCH_STATES.
    A tap that asks for the state the switch is already in changes nothing
    and writes no journal line (a stale page or a double tap is harmless)."""
    cfg = state.cfg()
    was = bool(getattr(cfg, "intraday_entries_enabled", True))
    want = bool(want)
    state.INTRADAY_TAP["want"] = want           # a late reading of the stored settings leaves it in place
    if was == want and state.SETTINGS_READ["ok"]:
        return "already_on" if want else "already_off"
    cfg.intraday_entries_enabled = want
    saved = _setting_confirmed("intraday_entries_enabled", want)
    p = state.portfolio()
    p.decision_journal.append({
        "ts": datetime.utcnow().isoformat(),
        "action": "INTRADAY_ENTRIES_SWITCH",
        "from": was, "to": want, "source": source, "settings_saved": saved,
        "why": ("Owner switched Intraday buying "
                + ("ON" if want else "OFF") + f" from the {source}. "
                + ("The Intraday segment scans and buys as usual."
                   if want else
                   "The Intraday segment still scans, scores and shows its "
                   "picks; it opens no position. Held intraday positions keep "
                   "their stops, targets and the 15:25 square-off; the owner's "
                   "own BUY button is not gated.")
                + ("" if saved else
                   " The database did NOT confirm the setting: it holds for "
                   "this run and is forgotten at a restart.")),
    })
    # The journal line rides the book. Save the book here only when no scan
    # pass is working on it; a running pass saves it (and this line) itself.
    from trading.modes import MODE_LOCK
    if MODE_LOCK.acquire(blocking=False):
        try:
            p.save()
        except Exception as e:                   # noqa: BLE001
            log.warning("book save after the intraday switch failed: %s", e)
        finally:
            MODE_LOCK.release()
    word = "on" if want else "off"
    return word if saved else word + "_not_saved"


@router.post("/settings/intraday-entries")
def intraday_entries_switch(request: Request, entries: str = Form("")):
    """One tap on the Dashboard. The form names the state it ASKS for
    (entries=on / entries=off), never "toggle", so a stale page cannot flip
    the switch the wrong way. Owner only; not a trade, so not market-hours
    gated - it can be switched off the night before."""
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/?error=owner_only", status_code=303)
    want = {"on": True, "off": False}.get(str(entries).strip().lower())
    if want is None:
        return RedirectResponse("/?intraday=bad_request", status_code=303)
    return RedirectResponse(
        f"/?intraday={set_intraday_entries(want, source='dashboard')}",
        status_code=303)


@router.post("/settings/reset")
async def settings_reset_to_defaults(request: Request):
    """Restore all editable AM 07 + risk params to their factory defaults."""
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/settings?saved=denied", status_code=303)
    return _under_mode_lock(_reset_body, busy_url="/settings?saved=busy")


# Row S10 part 1 (review, 16 Dec): the owner retired the daily -2% rule ("not
# for whole book ever"). Its code default stays ON only so tests and replays do
# not move, so a factory reset must not bring a retired rule back: the reset
# leaves this switch exactly as it is (the Settings box still changes it).
# Row S10 part 1b (21 Dec): the same for the ladder's held -15%/-20% steps.
RESET_KEEPS = frozenset({"daily_kill_switch_enabled", "drawdown_deep_steps_enabled"})


def _reset_body():
    if not state.SETTINGS_READ["ok"]:           # the mode in use is not the owner's, and would be stored
        return RedirectResponse("/settings?saved=unread", status_code=303)
    # Build a fresh Config to read defaults; copy over editable fields.
    from trading.config import Config as _Config
    defaults = _Config()
    cfg = state.cfg()
    cleared: dict = {}
    for name, *_ in EDITABLE_FIELDS:
        if name in RESET_KEEPS:
            continue
        if hasattr(defaults, name):
            val = getattr(defaults, name)
            setattr(cfg, name, val)
            cleared[name] = val
    # AUDIT FIX A7: factory reset also clears the per-mode overrides, so the
    # presets govern again exactly as shipped.
    cfg.preset_overrides = {}
    cleared["preset_overrides"] = {}
    # rows A20 / A21: the limits put to use in New strategy end with it
    from .. import new_strategy
    ended = new_strategy.in_use()
    cfg.entry_rules = []
    cleared["entry_rules"] = []
    # Re-apply mode preset (mode stays — only AM07 / risk params reset)
    cfg.apply_mode_preset()
    # Push the new defaults into Mongo (so persistence reflects the reset);
    # row S44: read back, and say so when it did not land
    stored = _settings_stored({**cleared, "mode": getattr(cfg, "mode", "swing")})
    new_strategy.note_saved(stored)
    p = state.portfolio()
    if ended:
        p.decision_journal.append({"ts": datetime.utcnow().isoformat(), "action": "NEW_STRATEGY_RESET", "rules": ended, "settings_saved": stored,
                                   "why": "Owner, factory reset: " + "; ".join(f"{new_strategy.SEGMENT_NAMES[r['segment']]}, {r['words']}" for r in ended) + " - no longer used."
                                   + ("" if stored else " The database did not confirm it yet; the app tries again every minute.")})
    if p.sync_capital(cfg) or ended:
        p.save()
    state.reload_config()
    return RedirectResponse("/settings?saved=" + ("reset" if stored else "reset_unsaved"),
                            status_code=303)


@router.post("/settings")
async def settings_save(request: Request):
    user = auth.current_user(request)
    if not user or user.get("role") != "owner":
        return RedirectResponse("/settings?saved=denied", status_code=303)
    form = await request.form()
    return _under_mode_lock(_settings_save_body, form,
                            busy_url="/settings?saved=busy")


def _settings_save_body(form):
    if not state.SETTINGS_READ["ok"] or form.get("settings_read") == "0":
        # the page showed the app's own values: saving it would write them over the owner's
        return RedirectResponse("/settings?saved=unread", status_code=303)
    cfg = state.cfg()
    cfg_fields = {f.name: f.type for f in fields(cfg)}
    overrides: dict = {}
    # Row S46 (ROOT-ROUTE-06): the whole form is checked before anything
    # changes. A refused save (list too long, unknown names, the stock-list
    # file unreadable, a 'nan' or 'inf') returns with the running config
    # exactly as it was - the scan category included, which used to be
    # switched first and left switched by a refusal.
    universe_set = None              # None = leave as is, else the tuple to store

    # Mode selector (applied after every check below)
    new_mode = form.get("mode")
    mode_ok = new_mode in {m[0] for m in MODE_CHOICES}

    # OWNER ORDER 2026-08-20: the custom 50-name universe, editable weekly.
    # Comma/space/newline separated; .NS appended if missing; EVERY name
    # must resolve in the live universe file or the whole edit is REFUSED
    # with the bad names listed — a typo must never silently shrink the
    # scan list ("no fake data" applies to the universe too). Blank = back
    # to the full-NSE rotating bucket.
    if "custom_universe" in form:
        import re as _re
        raw_u = str(form["custom_universe"] or "")
        names = [n.upper() for n in _re.split(r"[,\s]+", raw_u) if n.strip()]
        names = [n if n.endswith(".NS") else n + ".NS" for n in names]
        names = list(dict.fromkeys(names))
        current = list(getattr(cfg, "custom_universe", ()) or ())
        if not names:
            universe_set = ()
        elif current and set(names) == set(current):
            # The box came back exactly as it was shown: nothing to check.
            # The cap and the name check guard an EDIT. Checking the list
            # the app is already running refused EVERY save while the weekly
            # rebuild held 1,205 names (> 1,200) — every other field on the
            # form, the item 19 valuation-exit switch included, could not be
            # changed (review 2026-10-21; upload review ROOT-ROUTE-07).
            #
            # Row S44 review (22 Dec): after an edit (or a weekly rebuild)
            # the database did not store, the box shows the list in use;
            # "save again" used to write every field but this one and answer
            # "saved" while the database kept the older list for the next
            # restart. So while the list in use is known to be unstored it
            # is WRITTEN here and the read-back covers it. Only then (review
            # 2): after a start-up that could not read the stored settings
            # the list in use is the code default, and writing it would
            # replace the stored weekly list.
            if state.UNIVERSE_UNSAVED["on"]:
                overrides["custom_universe"] = list(current)
        elif len(names) > _universe_paste_cap(cfg):
            # The cap exists because an unbounded paste once meant the scan
            # downloaded 2 years x every name daily (PR #68). That premise
            # died on 2026-09-11 when fetch_daily became STORE-FIRST:
            # measured, 1,200 two-year frames cost +15 MB and 2.8 s, 2,648
            # cost +32 MB — the 512 MB box is not the constraint it was.
            #
            # It is now DERIVED from cfg.universe_target_size (1,200) rather
            # than the old hardcoded 60, which the owner's own list would
            # have breached the moment it grew: the 2026-09-16 defence /
            # shipbuilding / pharma order took it to 83, and a 60-cap would
            # have rejected the live list back at the owner as
            # "universe_too_big". A guard must never refuse the state the
            # app is already running.
            return RedirectResponse(
                f"/settings?saved=universe_too_big&n={len(names)}"
                f"&cap={_universe_paste_cap(cfg)}",
                status_code=303)
        else:
            # Row S46 review: only names NOT already in the running list are
            # checked. The weekly rebuild stores held / watched / owner-list
            # names without checking them against the stock-list file, so a
            # name that has since left that file used to refuse every edit of
            # the list (a guard must never refuse the state the app runs).
            new_names = [n for n in names if n not in set(current)]
            try:
                from trading.universes import load_full_universe
                # strict: a missing file used to answer with the built-in
                # Nifty-200 list, so real NSE names read as "not on NSE"
                known = set(load_full_universe(strict=True)) if new_names else set()
            except Exception:
                known = set()
            if new_names and not known:
                # Row S46: the stock-list file could not be read, so no typed
                # name can be checked; every one used to be accepted unchecked.
                return RedirectResponse("/settings?saved=universe_unreadable",
                                        status_code=303)
            bad = [n for n in new_names if n not in known]
            if bad:
                return RedirectResponse(
                    "/settings?saved=universe_unknown&bad=" + ",".join(
                        n.replace(".NS", "") for n in bad[:8]),
                    status_code=303)
            universe_set = tuple(names)

    # Editable scalar fields: parsed first, applied only once all pass
    import math as _math
    parsed: dict = {}
    for name, *_ in EDITABLE_FIELDS:
        if name not in form or name not in cfg_fields:
            continue
        raw = form[name]
        existing = getattr(cfg, name)
        try:
            if isinstance(existing, bool):
                # 1/0 toggles. MUST come before the int branch (bool subclasses
                # int) and before the else, which would store the STRING "0" —
                # truthy, so entering 0 to switch a flag off switched it on.
                val = str(raw).strip().lower() in {"1", "true", "yes", "on"}
            elif isinstance(existing, (int, float)):
                num = float(raw)
                if not _math.isfinite(num):
                    # Row S46: 'nan' was stored as a real number and 'inf'
                    # crashed the save half-way (int(inf) raises OverflowError).
                    return RedirectResponse(
                        f"/settings?saved=invalid_number&field={name}", status_code=303)
                if isinstance(existing, int):
                    val = int(num)
                else:
                    val = num
                    # F13: user enters a %, we store the fraction
                    if name in _PCT_FIELDS:
                        val = val / 100.0
            else:
                val = raw
        except (TypeError, ValueError):
            continue
        parsed[name] = val

    # Every check passed: apply. The category goes first among the changes so
    # the per-category overrides below are filed under the chosen one.
    if mode_ok:
        cfg.mode = new_mode
        overrides["mode"] = new_mode
    if universe_set is not None:
        cfg.custom_universe = universe_set
        overrides["custom_universe"] = list(universe_set)
    preset_submitted: dict = {}
    for name, val in parsed.items():
        setattr(cfg, name, val)
        overrides[name] = val
        if name in PRESET_OWNED_FIELDS:
            preset_submitted[name] = val

    # AUDIT FIX A7 (2026-08-09): a submitted preset-owned value that differs
    # from the mode's PRESET becomes a per-mode override (applied at the end
    # of every apply_mode_preset, persisted below) — "Saved." finally means
    # saved. Submitting the preset's own value clears the override, so a
    # future preset change ordered in code is never shadowed by a stale one.
    try:
        from trading.modes import get_preset
        preset = get_preset(getattr(cfg, "mode", "swing"))
        mode_over = dict((cfg.preset_overrides or {}).get(cfg.mode) or {})
        for k, v in preset_submitted.items():
            base = getattr(preset, k, None)
            same = (abs(v - base) < 1e-9 if isinstance(base, float)
                    and isinstance(v, (int, float)) else v == base)
            if same:
                mode_over.pop(k, None)
            else:
                mode_over[k] = v
        po = dict(cfg.preset_overrides or {})
        if mode_over:
            po[cfg.mode] = mode_over
        else:
            po.pop(cfg.mode, None)
        cfg.preset_overrides = po
        overrides["preset_overrides"] = po
    except Exception:
        pass

    # Guard the sizing knobs: a typo in Sizing Mode must not silently fall back
    # to a size the owner did not choose, and Kelly above 1x is never valid
    # (1.5x earns the same growth as 0.5x with 6x the ruin risk — see
    # docs/ALGO_V1_V2.md section 9).
    # AUDIT FIX A6 (2026-08-09): the fallback used to be "half_kelly" — a
    # fat-finger would silently re-enable edge-based sizing AGAINST the
    # owner's written 2026-08-04 order ("fixed Rs 1.25L each"). A typo now
    # lands on the owner's standing choice, never on mine.
    # FIX 2026-10-04: "slab" — the LIVE mode since the owner's 2026-09-10
    # order ("no flat size to follow") — was missing from this list, so
    # EVERY Settings save, whatever field it changed, rewrote the live
    # sizing to "fixed" (flat Rs 1.25 lakh, and a score just over the floor
    # bought at full size). The owner's standing choice is slab, so slab is
    # also where a typo lands now.
    if str(getattr(cfg, "sizing_mode", "")).lower() not in (
            "slab", "fixed", "kelly", "half_kelly"):
        cfg.sizing_mode = "slab"
        overrides["sizing_mode"] = "slab"
    # Owner order 2026-10-04: a category's cash share is a fraction of the
    # deployable capital — never negative, never more than all of it.
    for _f in ("budget_share_momentum", "budget_share_intraday",
               "budget_share_short", "budget_share_swing",
               "budget_share_positional", "budget_share_ocean"):
        _v = float(getattr(cfg, _f, 0.0) or 0.0)
        _c = min(1.0, max(0.0, _v))
        if _c != _v:
            setattr(cfg, _f, _c)
            overrides[_f] = _c
    # Owner order 2026-12-02: the Ocean reserve is a fraction of the book,
    # never negative and never more than half of it (category_budget caps
    # it there too); Ocean's slot count is at least 0.
    _orv = float(getattr(cfg, "ocean_reserve_pct", 0.0) or 0.0)
    _orc = min(0.5, max(0.0, _orv)) if _orv == _orv else 0.0
    if _orc != _orv:
        cfg.ocean_reserve_pct = _orc
        overrides["ocean_reserve_pct"] = _orc
    _oms = int(getattr(cfg, "ocean_max_positions", 8) or 0)
    if _oms < 0:
        cfg.ocean_max_positions = 0
        overrides["ocean_max_positions"] = 0
    if float(getattr(cfg, "kelly_fraction", 0.5)) > 1.0:
        cfg.kelly_fraction = 1.0
        overrides["kelly_fraction"] = 1.0
    # Owner order 2026-10-21: the loss-halt scope is one of two words; a typo
    # lands on the owner's choice (category), never on the old rule.
    _scope = str(getattr(cfg, "loss_halt_scope", "category") or "").strip().lower()
    if _scope not in ("category", "book"):
        _scope = "category"
    if getattr(cfg, "loss_halt_scope", None) != _scope:
        cfg.loss_halt_scope = _scope
        overrides["loss_halt_scope"] = _scope

    # Re-apply mode preset (overwrites stops/targets per the chosen mode)
    cfg.apply_mode_preset()

    # Mirror to Mongo; row S44: read back, and say so when it did not land
    stored = _settings_stored(overrides)

    # Owner order 2026-07-30: a Starting Capital change really moves the
    # book's cash (delta, journaled CAPITAL_ADJUST) — no more silent no-op.
    p = state.portfolio()
    if p.sync_capital(cfg):
        p.save()

    # Rebuild engine with the new config
    state.reload_config()
    return RedirectResponse("/settings?saved=" + ("ok" if stored else "unsaved"), status_code=303)
