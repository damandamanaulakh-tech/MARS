"""Stage "What MARS recorded": what the app itself stored when it bought and sold each trade. Only the fuller
download (Reports > trades with buy record) carries it; with the plain Trades file every answer here is missing."""
from __future__ import annotations

from . import core
from .core import F

ST = "What MARS recorded"
PARTS = ("momentum_1m", "volume_expansion", "relative_strength", "vol_adj_upside", "breakout_quality", "sector_alignment",
         "earnings_growth", "analyst_revision", "catalyst", "short_interest", "momentum", "quality")
LOG_FROM = "2026-12-09"         # the day MARS began to keep every move of a stop on its own list (row S5)
RESTATED = ("CORPORATE_ACTION", "DIVIDEND")     # a split or a dividend changes the stop's number, not the stop
REFUSES, SIZES, SHOWS = "refuses a buy", "sizes a buy", "shown only"

# the checks MARS stores as a number, in plain words: id, name, what one unit is worth, role, segments, mark, better side, the part of a stored group
CHECKS = (
    ("breakout", "Last close against the highest close of its look-back, %", 100, REFUSES, "all", "the segment's own distance (none for Momentum)", "high", None),
    ("volume", "Volume Gate 1: recent average volume against the longer one (1 = the same)", 1, REFUSES, "all", "the segment's own mark (none for Momentum)", "high", None),
    ("absolute_momentum", "Own return over 126 sessions, %", 100, REFUSES, "Momentum", "above 0", "high", None),
    ("breadth", "Market breadth: stocks above their 200-day average, %", 100, REFUSES, "all", "40 to under 65 refuses", "", ("fraction",)),
    ("benchmark_trend", "Nifty's trend strength (ADX)", 1, SHOWS, "all", "", "", None),
    ("correlation", "Highest 60-day likeness to a stock held then (1 = moves the same)", 1, REFUSES, "all", "above 0.85 refuses", "low", ("max", "correlation")),
    ("data_age", "Days from its last price bar to the buy", 1, REFUSES, "all", "7 or fewer", "low", None),
    ("liquidity_history", "Sessions of prices the liquidity check read", 1, REFUSES, "all", "20 or more", "", None),
    ("turnover", "Traded value a day over 5 sessions, Rs crore", 1, REFUSES, "all", "5 or more", "high", None),
    ("spread", "Gap between the best buy and sell quote, %", 100, REFUSES, "all", "0.1 or less", "low", None),
    ("reserve", "Money already in open buys, Rs", 1, REFUSES, "all", "under the book less the market state's reserve", "", None),
    ("cash", "Cash in hand before the buy, Rs", 1, SIZES, "all", "", "", ("cash",)),
    ("estimated_edge", "Size asked for, after the measured cap (Ocean: its fixed size), Rs", 1, SIZES, "all", "above 0", "", None),
    ("category_budget", "Money left in the segment's share of the book, Rs", 1, REFUSES, "Intraday, Ocean", "enough for the smallest buy", "", None),
    ("quantity", "Shares the size rule came to, before the sector and risk limits", 1, SIZES, "all", "1 or more", "", None),
    ("sector_count", "Stocks held in its sector then", 1, REFUSES, "all", "under 12", "low", None),
    ("sector_cap", "Money left under the 25%-in-one-sector limit, Rs", 1, REFUSES, "all", "enough for one share", "", None),
    ("minimum_value", "Rupees of the buy at the smallest-size check", 1, REFUSES, "all", "Rs 1.5 lakh or more", "", None),
    ("ocean_slots", "Ocean buys open then", 1, REFUSES, "Ocean", "under Ocean's own number of slots", "", None),
    ("ocean_discount", "Ocean: price against its 200-day average, %", 1, REFUSES, "Ocean", "-30 or lower", "low", ("pct",)),
    ("ocean_weekly_rsi", "Ocean: weekly RSI", 1, REFUSES, "Ocean", "under 25", "low", None),
    ("ocean_climax", "Ocean: biggest day's volume of the last five against the 20-day average", 1, REFUSES, "Ocean", "3 or more", "high", None),
    ("ocean_debt_equity", "Ocean: debt against equity", 1, REFUSES, "Ocean", "under 0.5", "low", None),
)


def _words(code: str) -> str:
    return code.replace("_", " ")


AT_CHECKS = "exact: as MARS saw it, the highest price at its own checks (every 30 minutes), not the highest price of the day"
FORMULAS = [
    F("R.score", "Score MARS stored at the buy", ST, "number", REFUSES, "all", "the segment's floor or more", "high", "", "engine._open"),
    F("R.floor", "Floor the score was held against", ST, "number", REFUSES, "all", "", "", "", "engine._open"),
    F("R.stop_pct", "Stop the buy really got, % below the buy price", ST, "number", "sets a level", "all", "", "", "", "engine._stop_for"),
    F("R.target_pct", "Target the buy really got, % above the buy price", ST, "number", "sets a level", "all", "", "", "", "engine._target_for"),
    F("R.target_how", "How the target was set", ST, "label", "sets a level", "all", "", "", "", "engine._target_for"),
    F("R.stop_how", "How the stop was set", ST, "label", "sets a level", "all", "", "", "", "engine._stop_for"),
    F("R.size_how", "How the size was set", ST, "label", SIZES, "all", "", "", "", "sizing.position_notional_for"),
    F("R.size_cut", "Size cut by the market-damage throttle", ST, "yesno", SIZES, "all", "", "no", "", "engine._throttled_qty"),
    F("R.unread", "Checks that could not be read at the buy (count)", ST, "number", SHOWS, "all", "", "low", "", "decision_evidence.finish"),
    F("R.stop_moves", "Times the stop was moved while it was held", ST, "number", "sells", "all", "", "", "", "decision_evidence.amendment",
      f"exact: moves of the stop itself, not a split's or a dividend's new number; empty when MARS no longer holds the whole list (its own list of stop moves "
      f"began on {LOG_FROM})", after=True),
    F("R.changes", "Changes of stop, target or quantity while it was held", ST, "number", "sells", "all", "", "", "", "decision_evidence.amendment",
      "exact: the changes MARS dropped from a long list are counted too", after=True),
    F("R.peak_pct", "Highest price MARS saw at its checks while held, % above the buy price", ST, "number", "sells", "all", "", "", "",
      "decision_evidence.protection", AT_CHECKS, after=True),
    F("R.stop_at_sale_pct", "Stop at the sale, % from the buy price", ST, "number", "sells", "all", "", "", "", "decision_evidence.protection", after=True),
]
FORMULAS += [F(f"R.part.{p}", f"Stored part of the score: {_words(p)}", ST, "number", REFUSES,
               "Momentum" if p in ("momentum", "quality") else "Intraday, Short, Swing, Positional", "", "high", "", "scoring.compute_score") for p in PARTS]
FORMULAS += [F(f"R.check.{g}", f"Stored at the buy: {name}", ST, "number", role, where, mark, good, "", "engine.scan, risk.can_open",
               "exact: as MARS stored it; its mark was the one in force that day") for g, name, _x, role, where, mark, good, _part in CHECKS]
_IDS = {f.id for f in FORMULAS}


def _check(gate: dict, times: float, part):
    """A stored check as a number in the unit its name says; None when it was skipped, not read, or holds no number."""
    if gate.get("state") not in ("passed", "failed"):
        return None
    v = gate.get("value")
    if part and isinstance(v, dict):
        v = next((v[k] for k in part if v.get(k) is not None), None)
    v = None if isinstance(v, (bool, dict, list)) else core.num(v)
    return None if v is None else round(v * times, 4)


def _stop_moves(tr) -> float | None:
    """How often the stop itself moved: from the whole list of changes when none was dropped, else from MARS's own list of
    stop moves when it covers the whole time held. None when neither is whole."""
    rec = tr.record
    whole = not core.num(rec.get("changes_left_out"))
    log = not core.num(rec.get("stop_moves_left_out")) and rec.get("stop_moves") and f"{tr.day:%Y-%m-%d}" >= LOG_FROM
    if not whole and not log:
        return None
    rows = (rec.get("changes") if whole else rec["stop_moves"]) or []
    stop = lambda r, side: core.num((r.get(side) or {}).get("stop")) if isinstance(r.get(side), dict) else None        # noqa: E731
    return float(sum(1 for r in rows if stop(r, "before") != stop(r, "after") and not str(r.get("reason") or "").upper().startswith(RESTATED)))


def compute(ctx: core.Ctx, tr: core.Trade) -> dict:
    buy, sale = tr.record.get("buy") or {}, tr.record.get("sale") or {}
    if not buy and not sale:
        return {}
    gates, fill, out = buy.get("gates") or {}, buy.get("fill") or {}, {}
    num = core.num
    out["R.score"], out["R.floor"] = num((gates.get("score") or {}).get("value")), num((gates.get("score") or {}).get("threshold"))
    px = num(fill.get("price"))
    if px:
        stop, target = num(fill.get("stop")), num(fill.get("target"))
        out["R.stop_pct"] = None if not stop else round(100 * (1 - stop / px), 2)
        out["R.target_pct"] = None if not target else round(100 * (target / px - 1), 2)
    prot = sale.get("protection") or {}
    entry, peak, last = num(prot.get("entry")), num(prot.get("peak")), num(prot.get("stop"))      # the sale's own basis: a split moves all three
    if entry:
        out["R.peak_pct"] = None if not peak else round(100 * (peak / entry - 1), 2)
        out["R.stop_at_sale_pct"] = None if not last else round(100 * (last / entry - 1), 2)
    for key, where in (("R.target_how", "target_method"), ("R.stop_how", "stop_method")):
        how = fill.get(where) or {}
        out[key] = str(how.get("source")) if isinstance(how, dict) and how.get("source") else None
    sizing = buy.get("sizing") or {}
    out["R.size_how"] = str(sizing.get("mode")) if sizing.get("mode") else None
    mult = num(buy.get("ifr_multiplier"))
    out["R.size_cut"] = None if mult is None else mult < 1
    out["R.unread"] = float(sum(1 for g in gates.values() if isinstance(g, dict) and g.get("state") == "unavailable")) if gates else None
    if buy:
        out["R.stop_moves"] = _stop_moves(tr)
        out["R.changes"] = float(len(tr.record.get("changes") or [])) + (num(tr.record.get("changes_left_out")) or 0.0)
    for p, v in (buy.get("components") or {}).items():
        if f"R.part.{p}" in _IDS:
            out[f"R.part.{p}"] = num(v)
    for g, _name, times, _role, _where, _mark, _good, part in CHECKS:
        if isinstance(gates.get(g), dict):
            out[f"R.check.{g}"] = _check(gates[g], times, part)
    return out
