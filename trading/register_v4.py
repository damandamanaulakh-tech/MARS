"""Selection Register v4 — the owner's 279-item register, wired READ-ONLY.

Source of truth: research/external/selection_register_v4_279.csv (extracted
verbatim from the owner's Selection_Register_v4_279_OwnBuild.xlsx, uploaded
2026-08-09). The registry metadata is parsed FROM that CSV at import so code
can never drift from the sheet — same discipline as trading/triggers.py.

SCOPE (owner order 2026-08-09 "discuss and wire the rest"): this module
computes the ~128 register items AM07 did not already have, as a DISPLAY /
RESEARCH layer only. The register's own rules apply: REQUIRES_15Y_BACKTEST
before anything touches money, aggressive variants never production, fail
closed on missing data. HARD BOUNDARY: engine.py / risk.py / orders.py must
never import this module (test-enforced), and this module must never place
orders, mutate config, or call the network.

Honesty rules carried from the trigger layer:
- A formula is implemented ONLY as written in the register. Where the
  register leaves a constant or input undefined, the value used here is in
  ASSUMED_CONSTANTS and the reading is labelled.
- Insufficient data -> state NA or DATA_NEEDED with the reason, never a
  silent default.
- Items the register defines against external data we don't hold stay
  DATA_NEEDED with what unlocks them.
"""
from __future__ import annotations

import csv
import io
import logging
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from trading.triggers import _Ctx, _normalize_ohlcv  # display-layer sibling

log = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parents[1]
_REG_CSV = _ROOT / "research" / "external" / "selection_register_v4_279.csv"
_FUND_CSV = _ROOT / "data" / "fundamentals_n200_2026-08-09.csv"
_STMT_ZIP = _ROOT / "data" / "fundamentals_yf_statements_2026-08-09.zip"
_PWOI_CSV = _ROOT / "data" / "fo_participant_oi_2024_2026.csv"
_FII_CSV = _ROOT / "data" / "fii_dii_cash.csv"
_INDEX_CSV = _ROOT / "data" / "index_daily_15y.csv"
_BOND_CSV = _ROOT / "data" / "india_10y_bond_yield.csv"

# ---------------------------------------------------------------------------
# Registry: parsed from the owner's sheet, never hand-copied
# ---------------------------------------------------------------------------


def load_registry() -> list[dict]:
    out = []
    with open(_REG_CSV, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("ID"):
                out.append(row)
    return out


REGISTRY: list[dict] = load_registry()
REGISTRY_BY_ID: dict[str, dict] = {r["ID"]: r for r in REGISTRY}


def _trigger_note(i: int) -> str:
    """PER-TRIGGER truth for the TRG-xxx rows (owner complaint 2026-08-21:
    the old aggregate string — "…1 DATA_NEEDED" — was printed identically on
    ALL 112 rows, so the page READ as data-needed-everywhere when 111 of 112
    actually compute. A label repeated out of context is a lie even when
    each copy is technically true. Each row now states its own status."""
    tid = f"T12W_{i:04d}"
    try:
        from .triggers import NEWS_FED, TRIGGERS
        t = next((x for x in TRIGGERS if x.id == tid), None)
        if t is None:                                       # pragma: no cover
            return "trading/triggers.py"
        if t.ohlcv_ready:
            return "trading/triggers.py — computes daily from stored OHLCV"
        if tid in NEWS_FED:
            return ("trading/triggers.py — computes from the daily news "
                    "feed (wired 2026-08-14; display only, uncalibratable)")
        if tid == "T12W_0102":
            return ("trading/triggers.py — computes from the daily Upstox "
                    "option-chain snapshot (wired 2026-08-23; needs your "
                    "daily login; uncalibrated until the forward archive "
                    "grows)")
        if tid in ("T12W_0111", "T12W_0112"):
            return ("trading/triggers.py — counts NSE's daily deal files, stored every evening since row D31; "
                    "DATA_NEEDED until every session of its 20-day window is stored (the older file "
                    "was cut at 70 rows a month)")
        if t.ext_fn is not None:
            return ("trading/triggers.py — computes from committed panels "
                    "(sector/RS, delivery, F&O OI, deals, analyst/earnings)")
        return f"trading/triggers.py — DATA_NEEDED: {t.needs or 'outside feed'}"
    except Exception:                                       # pragma: no cover
        return "trading/triggers.py"

# Where the ~151 already-present items live in AM07. Shown on the page so a
# register row is never re-implemented twice. Kept as data, not behaviour.
AM07_HAVE: dict[str, str] = {
    # Counts DERIVED, never typed: this line read "79 compute, 33
    # DATA_NEEDED" for months after the external and news triggers were
    # wired. A hand-kept number on a page the owner reads is a lie waiting
    # to happen.
    **{f"TRG-{i:03d}": _trigger_note(i) for i in range(1, 113)},
    **{f"TG-0{i}": "trading/triggers.py gates" for i in range(1, 9)},
    **{f"TC-0{i}": "trading/triggers.py clusters" for i in range(1, 9)},
    "A-01": "momentum/returns core", "A-02": "candles.py gap logic",
    "A-03": "lens_v2.atr / candles", "A-04": "candles.py body logic",
    "A-05": "candles.py wick logic", "A-06": "candles.py wick logic",
    "B-01": "signals/technicals.py sma + ma_stack_score"
            " — library helper only, no screen computes it",
    "B-02": "signals/technicals.py ema"
            " — library helper only, no screen computes it",
    "B-04": "signals/technicals.py rsi"
            " — library helper only, no screen computes it",
    "B-05": "signals/technicals.py macd"
            " — library helper only, no screen computes it",
    "B-06": "signals/technicals.py bollinger/52w-high proximity (partial)"
            " — library helper only, no screen computes it",
    "C-01": "volume-expansion lane / candles volume ratio",
    "C-02": "lens_v2.atr + market_panels.atr_panel",
    "D-01": "risk.py sector caps",
    "F-01": "AM07 composite (exit ruler)",
    "H-08": "signals/technicals.py beta_vs_benchmark"
            " — library helper only, no screen computes it",
    "H-13": "signals/technicals.py adx (live: the engine's Nifty "
             "chop gate)",
    "H-23": "engines Everest/Ocean (Ocean live behind the crash "
             "guard since 2026-08-26)",
    "H-24": "modes.PRESETS nifty200_momentum (LIVE)",
    "H-26": "cfg.blacklisted_sectors mechanism (EMPTY — register's "
            "\"['Metal'] live\" claim is stale, audit removed it)",
    "W-008": "signals/technicals.py beta_vs_benchmark"
            " — library helper only, no screen computes it",
    "W-023": "regime.py India VIX level",
    "W-024": "regime.py vix_crush (120d spike vs current)",
    "VIX-01": "regime panic/correction entry block (variant)",
}

# Every constant or input the register does NOT pin down. On-page, labelled.
ASSUMED_CONSTANTS: dict[str, str] = {
    "E-tags volume ratio": "volume ratio = volume / SMA20(volume) (W-009 form)",
    "B-07 percentile": "percentile computed within the loaded panel, not the "
                       "full eligible universe",
    "H-18 band": "S/R touch = high or low within ±1.5% of level; levels from "
                 "swing highs/lows (wing 2), recency weight = 0.5^(age/125d)",
    "H-21 proxy": "register wants SECTOR INDEX z-score; no sector index "
                  "series in repo — per-stock 24M z vs own 10Y shown as "
                  "PROXY, clearly labelled",
    "H-22 window": "uses full stored history (~12y), not exactly 10Y",
    "PX tails": "tail_down3 = share of panel members whose worst 3-day "
                "return inside the window <= -3% (register never defines "
                "the cut; -3% ASSUMED). tail_up3 mirror at +3%",
    "dbi (VERIFIED, no longer assumed)": "dbi = cross-sectional dispersion "
        "/ |equal-weight return|; dbi_5d = 5-day mean. Recovered from the "
        "owner's market_internals_1996_2024.csv (6,808/7,162 rows exact; "
        "5d-mean 7,158/7,158). The 'static 0.213' damage threshold = the "
        "p90 of tail_down3_5d frozen over 1996-2024 (their thresholds.csv) "
        "— both damage variants were always the same q90 rule",
    "PX percentile refs": "p10/p25/p75/p90 legs computed vs the loaded "
                          "panel-history window (~250d), not 10Y",
    "W-011/W-015/W-016/X-13/X-16 shares": "shares outstanding approximated "
        "as annualNetIncome / annualBasicEPS from the committed "
        "fundamentals (no shares field in repo); market cap = shares x "
        "last close",
    "W-018 EBITDA": "EBITDA row from statements zip when present, else "
                    "operating income as a labelled approximation",
    "FII-07 PCR": "PE_OI/CE_OI from the PWOI TOTAL row (puts long+short / "
                  "calls long+short), index options",
    "X-15 sigma leg": "needs 8 quarters of surprises; repo holds ~5 "
                      "quarters — raw YoY qEPS change shown, sigma leg "
                      "DATA_NEEDED",
}

# BT rows: the register's backtest knobs vs what AM07's backtest actually
# does — documentation, not computation.
# Row R17 (owner's pending list, 2026-12-01): notes that carried typed
# numbers (universe 2,393, max_positions 80, floor Rs 1 Cr) now carry
# {placeholders} that web/routes/register_routes.py fills from code at render
# — fill_note() below. Never type a live number into these notes again.
BT_MAPPING: dict[str, str] = {
    "BT-01": "AM07 uses CA-adjusted candles + the cleaning quarantine "
             "instead of a return clip; era-pinned studies note their own",
    "BT-02": "AM07 momentum needs >=252 bars per name (min-history floor)",
    "BT-03": "AM07 filters by liquidity — a buy needs at least Rs {floor_cr} "
             "Cr average daily turnover over the last 5 days; the weekly list "
             "is ranked on 20-day median turnover with the same floor. Not a "
             "volatility proxy",
    "BT-04": "AM07 scans daily; walk-forward re-forms monthly in studies",
}

# S/U rows: the register audits the ASH08 build. AM07's equivalents, for the
# page — documentation, not computation.
U_S_MAPPING: dict[str, str] = {
    "U-01": "AM07 has no CORE_MIN concept. Universe file: {universe_file} "
            "NSE names, refreshed daily. The daily-bar scans read "
            "{scan_source} plus held names; the Intraday pass reads only the "
            "most-traded names of that list; fund units are never scanned",
    "U-02": "AM07 has no limit on the number of open positions (owner "
            "order 2026-12-02): buying stops only when the money runs out; "
            "the scan reads {scan_source}",
    "U-03": "AM07 discovery = the weekly rebuild ranks the stored names by "
            "turnover (fund units and names under Rs {floor_cr} Cr a day left "
            "out) and keeps the top {scan_target}, plus held, watched and your "
            "own listed names; no 5000 cap needed",
    "U-04": "AM07 liquidity gate fails closed post-audit (A-batch): at "
            "least Rs {floor_cr} Cr average daily turnover over 5 days, and "
            "at least {real_volume_days} of those 5 days must carry a real "
            "volume",
    "U-05": "AM07's buy gate uses the 5-day AVERAGE daily turnover (at "
            "least Rs {floor_cr} Cr); the weekly list is ranked on 20-day "
            "median turnover. Neither is a 5-day sum — same intent",
    "U-06": "AM07 eligibility = liquidity + blocklist + score floor + "
            "abs-momentum + regime gates, all fail-closed",
    "U-07": "AM07 ranks by momentum score, never alphabetical (the "
            "alphabetical-bucket fault was found and fixed 2026-08-04)",
    "S-01": "AM07 momentum = 6m+12m vol-adjusted score (v2.1/v3 tested): "
            "an ABSOLUTE score per stock from its own 6- and 12-month "
            "return-to-volatility, clipped 0-100 — not ranked against other "
            "stocks",
    "S-02": "AM07 quality blend 35% exists; missing-inputs handling differs",
    "S-03": "AM07 blend 65/35 equivalent lives in strategy config",
    "S-04": "AM07 ADV-equivalent gate fails closed (audit A-batch)",
    "S-05": "AM07 turnover gate fails closed",
    "S-06": "AM07 staleness guard: DATA_STALE + HOLD (stale-data guard)",
    "S-07": "AM07 absolute-momentum gate ON (own 6m return > 0)",
    "S-08": "AM07 computes REAL pairwise correlation, cap 0.85 (risk_v2)",
    "S-09": "AM07 hard pass = all gates AND; kill switch on top",
    "S-10": "AM07 momentum floor = {momentum_floor} (owner order "
            "2026-07-30); ASH08 ruling 67 applies to ASH08's different score "
            "scale",
    "S-11": "AM07 WATCH band: a score from {watch_floor} up to the floor is "
            "labelled WATCH on the screens (display only); the trigger layer "
            "keeps its own watchlist",
    "S-12": "AM07 states: scan pick / no-pick / blocked (journaled). The "
            "register's UNKNOWN-vs-REJECT split is written in the code but no "
            "page runs it",
    "S-13": "coverage telemetry — written in the code but not computed: no "
            "page calls it",
    "S-14": "effective score telemetry — written in the code but not "
            "computed: no page calls it",
}



def fill_note(note: str, values: dict) -> str:
    """Fill a mapping note's {placeholders}; a value that could not be read
    prints DATA_NEEDED, never a guess (row R17, 2026-12-01)."""
    out = str(note)
    for key, value in (values or {}).items():
        out = out.replace("{" + key + "}", "DATA_NEEDED" if value is None else str(value))
    return out

@dataclass
class Reading:
    """One register item evaluated. state: VALUE | FIRED | QUIET | NA |
    PARTIAL | DATA_NEEDED | HAVE | NOT_BUILT (the register documents the rule;
    AM07 does not compute it — row R17, 2026-12-01)."""
    id: str
    state: str
    value: Optional[float] = None
    note: str = ""


def _na(rid: str, why: str = "insufficient history") -> Reading:
    return Reading(rid, "NA", None, why)


def _dn(rid: str, why: str) -> Reading:
    return Reading(rid, "DATA_NEEDED", None, why)


# ---------------------------------------------------------------------------
# Fundamentals: curated CSV (fast) + full statements zip (line items)
# ---------------------------------------------------------------------------

_fund_cache: dict[str, dict[str, dict[str, float]]] = {}
_stmt_cache: dict[str, dict[str, pd.DataFrame]] = {}


def load_fundamentals(symbol: str) -> dict[str, dict[str, float]]:
    """{field: {as_of: value}} for one symbol — committed CSV base, then
    the Node 3 monthly-refresh rows overlaid (stored wins on the same
    symbol/field/as_of: it is the fresher fetch of the same reported
    figure). No store = the CSV alone, the pre-Node-3 world."""
    global _fund_cache
    if not _fund_cache:
        table: dict = {}                    # filled aside, put in place at once: no reader sees half of it
        try:
            with open(_FUND_CSV) as f:
                for r in csv.DictReader(f):
                    table.setdefault(r["symbol"], {}).setdefault(
                        r["field"], {})[r["as_of"]] = float(r["value"])
        except OSError:
            log.warning("register_v4: fundamentals CSV missing")
        try:
            from trading import data_refresh as _dr
            for r in _dr.stored_fundamentals_rows():
                table.setdefault(r["symbol"], {}).setdefault(
                    r["field"], {})[r["as_of"]] = float(r["value"])
        except Exception as e:                                # noqa: BLE001
            log.warning("register_v4: fundamentals overlay failed: %s", e)
        _fund_cache.update(table)
        return table.get(symbol, {})
    return _fund_cache.get(symbol, {})


def all_fundamentals() -> dict:
    """{symbol: {field: {as_of: value}}} of every company with stored figures. Read only."""
    load_fundamentals("")
    return _fund_cache


def clear_fundamentals_cache() -> None:
    """Called by the monthly refresh job after storing new rows, so the
    page and the nightly precompute see them without a process restart."""
    _fund_cache.clear()


def load_statements(symbol: str) -> dict[str, pd.DataFrame]:
    """Full yfinance statements for one symbol from the committed zip.
    {'bs'|'is'|'cf'|'qis': DataFrame(index=line item, columns=dates)}."""
    if symbol in _stmt_cache:
        return _stmt_cache[symbol]
    out: dict[str, pd.DataFrame] = {}
    try:
        with zipfile.ZipFile(_STMT_ZIP) as z:
            names = set(z.namelist())
            for kind in ("bs", "is", "cf", "qis"):
                m = f"fundamentals/{symbol}_{kind}.csv"
                if m in names:
                    df = pd.read_csv(io.BytesIO(z.read(m)), index_col=0)
                    out[kind] = df
    except OSError:
        pass
    _stmt_cache[symbol] = out
    if len(_stmt_cache) > 64:          # bound RAM on the 512MB box
        _stmt_cache.pop(next(iter(_stmt_cache)))
    return out


def _latest(series: dict[str, float]) -> Optional[tuple[str, float]]:
    if not series:
        return None
    d = max(series)
    return d, series[d]


def _annual_pair(series: dict[str, float]) -> Optional[tuple[float, float]]:
    """(latest, previous) annual values, or None."""
    if len(series) < 2:
        return None
    ds = sorted(series)
    return series[ds[-1]], series[ds[-2]]


def _stmt_row(stm: dict[str, pd.DataFrame], kind: str, *labels: str
              ) -> Optional[pd.Series]:
    df = stm.get(kind)
    if df is None:
        return None
    for lab in labels:
        if lab in df.index:
            s = pd.to_numeric(df.loc[lab], errors="coerce").dropna()
            if len(s):
                return s
    return None


def _shares_estimate(fund: dict) -> Optional[float]:
    """ASSUMED: shares ~= net income / basic EPS (no shares field in repo)."""
    ni = _latest(fund.get("annualNetIncome", {}))
    eps = _latest(fund.get("annualBasicEPS", {}))
    if not ni or not eps or not eps[1]:
        return None
    return ni[1] / eps[1]


# ---------------------------------------------------------------------------
# Per-stock items
# ---------------------------------------------------------------------------

def stock_view(df: pd.DataFrame, symbol: str = "",
               bench_close: Optional[pd.Series] = None) -> dict[str, Reading]:
    """Evaluate every per-stock register item AM07 lacked. df = daily OHLCV
    (either column case). bench_close = Nifty (or N200) adjusted closes for
    RS items. Fundamentals load from the committed files by symbol."""
    out: dict[str, Reading] = {}
    try:
        x = _Ctx(df)
    except (KeyError, ValueError) as e:
        why = f"bad OHLCV: {e}"
        for rid in _STOCK_IDS:
            out[rid] = _na(rid, why)
        return out

    c, n = x.c, x.n
    vol_ratio = x.v[-1] / x.vol20[-1] if n >= 21 and x.vol20[-1] > 0 else np.nan
    body = (c - x.o)
    rng = np.where(x.rng > 0, x.rng, np.nan)
    prev_c = x.prev_c

    def fired(rid, cond, note=""):
        out[rid] = Reading(rid, "FIRED" if cond else "QUIET", None, note)

    def value(rid, val, note=""):
        if val is None or (isinstance(val, float) and not np.isfinite(val)):
            out[rid] = _na(rid)
        else:
            out[rid] = Reading(rid, "VALUE", float(val), note)

    # ---- E group: pattern tags (register's PROPOSED v1 formulas) ----------
    if n >= 22:
        uw_pct = 100 * (x.h[-1] - max(x.o[-1], c[-1])) / prev_c[-1]
        lw = min(x.o[-1], c[-1]) - x.l[-1]
        uw = x.h[-1] - max(x.o[-1], c[-1])
        body_abs = abs(c[-1] - x.o[-1])
        close_pos = (c[-1] - x.l[-1]) / rng[-1] if np.isfinite(rng[-1]) else 0.5
        fired("E-01", uw_pct >= 2.0 and uw >= 3 * body_abs
              and close_pos <= 0.40 and vol_ratio >= 1.5)
        body_frac = body_abs / rng[-1] if np.isfinite(rng[-1]) else 0.0
        fired("E-02", vol_ratio >= 2.5 and body_frac <= 0.25 and lw >= uw)
        low20 = np.min(x.l[-21:-1])
        body_pct = 100 * (c[-1] - x.o[-1]) / prev_c[-1]
        fired("E-03", c[-1] < low20 and body_pct <= -1.5 and vol_ratio >= 1.5)
        high20 = np.max(x.h[-21:-1])
        fired("E-04", x.h[-1] > high20 and c[-1] < high20 and uw_pct >= 1.5,
              "trap = broke prior-20 high, closed back inside")
        # E-05 needs RS percentile -> bench required
        if bench_close is not None and len(bench_close) >= 64 and n >= 64:
            rs3 = x.ret(63) - (bench_close.iloc[-1] / bench_close.iloc[-64] - 1)
            sma20 = x.ma20[-1]
            pullback = 1 - c[-1] / np.max(x.h[-21:])
            # percentile leg needs a panel; single-stock uses raw RS > 0 as
            # the >=80th-pct stand-in, labelled
            fired("E-05", rs3 > 0 and c[-1] > sma20 and pullback <= 0.05,
                  "panel percentile leg approximated by RS>0 (single-stock)")
        else:
            out["E-05"] = _na("E-05", "needs benchmark closes")
        if n >= 30:
            sma50v = x.ma50[-1] if n >= 50 else np.nan
            downtrend = np.isfinite(sma50v) and c[-1] < sma50v and \
                x.slope(x.ma20, 10) < 0
            ups = 0
            for k in range(1, 5):
                if c[-k] > c[-k - 1]:
                    ups += 1
                else:
                    break
            weak = False
            if 2 <= ups <= 4 and n >= 21 + ups:
                bounce = c[-1] / c[-1 - ups] - 1
                peak_before = np.max(c[-21 - ups:-ups])
                decline = c[-1 - ups] / peak_before - 1
                weak = (downtrend and decline < 0
                        and bounce < 0.5 * abs(decline)
                        and (vol_ratio < 1 if np.isfinite(vol_ratio) else False))
            fired("E-06", bool(weak))
        else:
            out["E-06"] = _na("E-06")
    else:
        for rid in ("E-01", "E-02", "E-03", "E-04", "E-05", "E-06"):
            out[rid] = _na(rid)

    # ---- B-07 relative strength vs benchmark ------------------------------
    if bench_close is not None and n >= 127 and len(bench_close) >= 127:
        rs = {}
        for label, days in (("1M", 21), ("3M", 63), ("6M", 126)):
            rs[label] = x.ret(days) - (bench_close.iloc[-1] /
                                       bench_close.iloc[-1 - days] - 1)
        value("B-07", rs["6M"] * 100,
              f"RS 1M {rs['1M']*100:+.1f}pp / 3M {rs['3M']*100:+.1f}pp / "
              f"6M {rs['6M']*100:+.1f}pp; universe percentile needs panel")
    else:
        out["B-07"] = _na("B-07", "needs benchmark closes + 6M history")

    # ---- H group -----------------------------------------------------------
    for rid, yrs in (("H-11", 3), ("H-11b", 5)):
        pass
    if n >= 756:
        cagr3 = (c[-1] / c[-756]) ** (1 / 3) - 1
        cagr5 = (c[-1] / c[-1260]) ** (1 / 5) - 1 if n >= 1260 else None
        note = f"3Y {cagr3*100:.1f}%" + (f" / 5Y {cagr5*100:.1f}%" if cagr5 else " / 5Y NA")
        value("H-11", cagr3 * 100, note)
        seg = c[-756:]
        peak = np.maximum.accumulate(seg)
        value("H-12", float(np.min(seg / peak - 1)) * 100, "3Y max drawdown %")
    else:
        out["H-11"] = _na("H-11", "needs 3y bars")
        out["H-12"] = _na("H-12", "needs 3y bars")
    if n >= 200:
        sma100 = pd.Series(c).rolling(100).mean().to_numpy()
        state = "above" if c[-1] > sma100[-1] else "below"
        fired("H-14", c[-1] > sma100[-1], f"close {state} SMA100")
    else:
        out["H-14"] = _na("H-14")
    if bench_close is not None and n >= 253 and len(bench_close) >= 253:
        value("H-15", (x.ret(252) - (bench_close.iloc[-1] /
              bench_close.iloc[-253] - 1)) * 100,
              "12M RS pp; percentile needs panel")
    else:
        out["H-15"] = _na("H-15", "needs benchmark + 12M history")
    if n >= 75:
        gaps = 100 * np.abs(x.o[1:] / c[:-1] - 1)
        atrp = 100 * x.atr14 / np.where(prev_c > 0, prev_c, np.nan)
        recent_g, recent_a = gaps[-60:], atrp[-60:]
        ok = np.isfinite(recent_a)
        value("H-16", float(np.sum(recent_g[ok] > recent_a[ok]) / 60),
              "share of last 60 sessions gapping > 1x ATR14%")
    else:
        out["H-16"] = _na("H-16")
    if n >= 111:
        b = t = 0
        for i in range(n - 90, n):
            h20 = np.max(x.h[i - 20:i])
            if x.h[i] > h20:
                if c[i] < h20:
                    t += 1
                else:
                    b += 1
        rate = t / (b + t) if (b + t) else None
        out["H-17"] = Reading("H-17", "VALUE", rate,
                              f"breakouts {b}, traps {t} in 90d"
                              if rate is not None else "no events in 90d")
    else:
        out["H-17"] = _na("H-17")
    if n >= 250:
        piv = [x.l[i] for i in x.swing_lows(250, 2)] + \
              [x.h[i] for i in x.swing_highs(250, 2)]
        level_hits = 0.0
        px = c[-1]
        idx_l, idx_h = x.swing_lows(250, 2), x.swing_highs(250, 2)
        for i in idx_l + idx_h:
            lvl = x.l[i] if i in idx_l else x.h[i]
            if abs(lvl / px - 1) <= 0.015:
                age = n - 1 - i
                level_hits += 0.5 ** (age / 125)
        value("H-18", level_hits,
              "touch-count x recency within +/-1.5% of price (ASSUMED decay)")
    else:
        out["H-18"] = _na("H-18")
    if n >= 2400:
        r24 = pd.Series(c).pct_change(504).dropna()
        z = (r24.iloc[-1] - r24.mean()) / r24.std() if r24.std() else np.nan
        state = "BOOM" if z > 2 else ("BUST" if z < -2 else "neutral")
        value("H-21", float(z), f"{state} — PER-STOCK PROXY, register wants "
                                "sector index (not in repo)")
    else:
        out["H-21"] = _na("H-21", "needs ~10y bars")
    if n >= 1500:
        s = pd.Series(c, index=pd.to_datetime(df.index[-n:]) if not
                      isinstance(df.index, pd.DatetimeIndex) else df.index[-n:])
        mret = s.resample("ME").last().pct_change().dropna()
        if len(mret) >= 60:
            m = mret.index[-1].month
            month_m = mret[mret.index.month == m]
            rest = mret[mret.index.month != m]
            if len(month_m) >= 5 and month_m.std():
                t = (month_m.mean() - rest.mean()) / \
                    (month_m.std() / np.sqrt(len(month_m)))
                sig = abs(t) >= 2
                value("H-22", float(month_m.mean() * 100),
                      f"month-{m} mean vs rest, t={t:.2f} "
                      f"({'significant' if sig else 'NO_EFFECT'})")
            else:
                out["H-22"] = _na("H-22")
        else:
            out["H-22"] = _na("H-22")
    else:
        out["H-22"] = _na("H-22", "needs ~6y+ bars")

    # ---- W group (price/volume) -------------------------------------------
    if n >= 253:
        value("W-003", (x.ret(126) - (c[-64] / c[-190] - 1)) * 100,
              "Mom(6M now) - Mom(6M, 3M ago), pp")
        rets = pd.Series(c).pct_change().dropna()
        neg = rets[rets < 0]
        value("W-006", float(neg.tail(252).std() * np.sqrt(252) * 100),
              "annualized downside vol %")
        value("X-01", (c[-22] / c[-253] - 1) * 100, "12-1 skip-month return %")
        vol252 = float(rets.tail(252).std() * np.sqrt(252) * 100)
        value("X-04", vol252, "annualized vol % (low preferred)")
        lo52 = np.min(x.l[-252:])
        value("X-09", (c[-1] / lo52 - 1) * 100,
              "% above 52w low (rule wants >= 30)")
        sma200 = pd.Series(c).rolling(200).mean().to_numpy()
        run = 0
        for k in range(1, min(n - 200, 120)):
            if sma200[-k] > sma200[-k - 1]:
                run += 1
            else:
                break
        out["X-10"] = Reading("X-10", "FIRED" if run >= 20 else "QUIET",
                              float(run), f"200DMA rising {run} sessions")
    else:
        for rid in ("W-003", "W-006", "X-01", "X-04", "X-09", "X-10"):
            out[rid] = _na(rid, "needs 12M bars")
    if bench_close is not None and n >= 253 and len(bench_close) >= 253:
        sret = pd.Series(c).pct_change().dropna().tail(252).to_numpy()
        bret = bench_close.pct_change().dropna().tail(252).to_numpy()
        m = min(len(sret), len(bret))
        sret, bret = sret[-m:], bret[-m:]
        if m >= 100 and np.var(bret) > 0:
            beta = float(np.cov(sret, bret)[0, 1] / np.var(bret))
            resid = sret - beta * bret
            value("W-004", float(np.sum(resid[-126:]) * 100),
                  "6M residual momentum pp (market regression; sector leg "
                  "not available)")
            value("W-005", float(np.std(resid) * np.sqrt(252) * 100),
                  "idiosyncratic vol % (market factor removed)")
            rf = 0.065 / 252
            alpha = float((np.mean(sret) - rf - beta *
                          (np.mean(bret) - rf)) * 252 * 100)
            value("X-02", alpha, f"Jensen alpha %/yr, beta {beta:.2f} "
                                 "(Rf ASSUMED 6.5%)")
            out["X-20"] = Reading("X-20",
                                  "FIRED" if 0.6 <= beta <= 1.0 else "QUIET",
                                  beta, "preferred band 0.6-1.0")
            fired("W-002", x.ret(126) > 0 and
                  x.ret(126) > (bench_close.iloc[-1] / bench_close.iloc[-127] - 1),
                  "abs mom > 0 AND rel mom > benchmark")
            value("W-001", (x.ret(126) - (bench_close.iloc[-1] /
                  bench_close.iloc[-127] - 1)) * 100,
                  "6M return vs benchmark pp; cross-sectional rank needs panel")
        else:
            for rid in ("W-004", "W-005", "X-02", "X-20", "W-002", "W-001"):
                out[rid] = _na(rid, "aligned return overlap too short")
    else:
        for rid in ("W-004", "W-005", "X-02", "X-20", "W-002", "W-001"):
            out[rid] = _na(rid, "needs benchmark closes")
    if n >= 21:
        value("B-03", x.ret(20) * 100, "ROC20 %")
        value("W-009", vol_ratio, "volume / SMA20(volume)")
        r1 = np.abs(np.diff(c) / c[:-1])
        v1 = x.v[1:]
        ok = v1 > 0
        if ok[-60:].sum() >= 30:
            value("W-010", float(np.mean((r1[-60:][ok[-60:]] /
                  v1[-60:][ok[-60:]])) * 1e9),
                  "Amihud |ret|/volume x1e9, 60d")
        else:
            out["W-010"] = _na("W-010", "volume zero/missing in window")
        mfm = ((c - x.l) - (x.h - c)) / np.where(x.rng > 0, x.rng, np.nan)
        mfv = np.nan_to_num(mfm) * x.v
        vsum = x.v[-20:].sum()
        value("W-012", float(mfv[-20:].sum() / vsum) if vsum > 0 else None,
              "Chaikin Money Flow 20d")
    else:
        for rid in ("W-009", "W-010", "W-012"):
            out[rid] = _na(rid)
    if n >= 12:
        atr10 = pd.Series(x.tr).rolling(10).mean().to_numpy()
        mid = (x.h + x.l) / 2
        upper, lower = mid + 3 * atr10, mid - 3 * atr10
        st_state = "up" if c[-1] > lower[-2] and c[-1] > upper[-2] else \
                   ("down" if c[-1] < lower[-2] else "up" if c[-1] > upper[-2] else "flat")
        # canonical supertrend needs stateful bands; simplified flip shown
        above = c[-1] > upper[-2]
        below = c[-1] < lower[-2]
        out["X-18"] = Reading(
            "X-18", "FIRED" if (above or below) else "QUIET", None,
            f"close vs ATR(10)x3 bands: {'above' if above else 'below' if below else 'inside'}"
            " (simplified band, not stateful supertrend)")
    else:
        out["X-18"] = _na("X-18")

    # ---- fundamentals-based (curated CSV + statements zip) ----------------
    fund = load_fundamentals(symbol) if symbol else {}
    stm = load_statements(symbol) if symbol else {}
    px_last = float(c[-1])
    shares = _shares_estimate(fund)
    mcap = shares * px_last if shares else None

    def frac(rid, num, den, note=""):
        if num is None or den in (None, 0):
            out[rid] = _dn(rid, "fundamentals field missing")
        else:
            value(rid, num / den, note)

    gp = _latest(fund.get("annualGrossProfit", {}))
    ta = _latest(fund.get("annualTotalAssets", {}))
    frac("W-013", gp and gp[1], ta and ta[1], "gross profit / total assets")
    ni = _latest(fund.get("annualNetIncome", {}))
    eq = _latest(fund.get("annualStockholdersEquity", {}))
    frac("W-014", ni and ni[1], eq and eq[1], "ROE")
    eps = _latest(fund.get("annualBasicEPS", {}))
    frac("W-015", eps and eps[1], px_last, "EPS / price")
    fcf = _latest(fund.get("annualFreeCashFlow", {}))
    if fcf and mcap:
        value("W-016", fcf[1] / mcap, "FCF / mcap (shares ASSUMED NI/EPS)")
    else:
        out["W-016"] = _dn("W-016", "needs FCF + shares estimate")
    wc = _stmt_row(stm, "bs", "Working Capital")
    if wc is not None and len(wc) >= 2 and ta:
        value("W-017", float((wc.iloc[0] - wc.iloc[1]) / ta[1]),
              "d(working capital)/assets from statements zip")
    else:
        out["W-017"] = _dn("W-017", "Working Capital rows not in statements")
    debt = _latest(fund.get("annualTotalDebt", {}))
    ebitda = _stmt_row(stm, "is", "EBITDA", "Normalized EBITDA")
    opi = _latest(fund.get("annualOperatingIncome", {}))
    if debt and ebitda is not None and len(ebitda) and ebitda.iloc[0]:
        value("W-018", debt[1] / float(ebitda.iloc[0]), "debt / EBITDA")
    elif debt and opi and opi[1]:
        value("W-018", debt[1] / opi[1],
              "debt / OPERATING INCOME (EBITDA row missing — labelled approx)")
    else:
        out["W-018"] = _dn("W-018", "needs debt + EBITDA")

    epss = fund.get("annualBasicEPS", {})
    if len(epss) >= 3:
        ds = sorted(epss)
        growth = [epss[ds[i + 1]] / epss[ds[i]] - 1
                  for i in range(len(ds) - 1) if epss[ds[i]]]
        if len(growth) >= 2:
            out["X-03"] = Reading("X-03", "PARTIAL", float(np.std(growth)),
                                  f"sigma over {len(growth)} growth points "
                                  "(register wants 5Y; repo holds ~4 years)")
        else:
            out["X-03"] = _dn("X-03", "EPS history too short")
    else:
        out["X-03"] = _dn("X-03", "needs >=3 annual EPS points")

    # Piotroski
    legs, miss = [], []
    ni2 = _annual_pair(fund.get("annualNetIncome", {}))
    ta2 = _annual_pair(fund.get("annualTotalAssets", {}))
    cfo = _latest(fund.get("annualOperatingCashFlow", {}))
    debt2 = _annual_pair(fund.get("annualTotalDebt", {}))
    gp2 = _annual_pair(fund.get("annualGrossProfit", {}))
    rev2 = _annual_pair(fund.get("annualTotalRevenue", {}))
    if ni2 and ta2:
        legs.append(ni2[0] / ta2[0] > 0)                       # ROA>0
        legs.append(ni2[0] / ta2[0] > ni2[1] / ta2[1])         # dROA>0
    else:
        miss += ["ROA", "dROA"]
    if cfo:
        legs.append(cfo[1] > 0)                                # CFO>0
        if ni2:
            legs.append(cfo[1] > ni2[0])                       # CFO>NI
        else:
            miss.append("CFO>NI")
    else:
        miss += ["CFO", "CFO>NI"]
    if debt2 and ta2:
        legs.append(debt2[0] / ta2[0] < debt2[1] / ta2[1])     # dLev<0
    else:
        miss.append("dLeverage")
    ca = _stmt_row(stm, "bs", "Current Assets")
    cl = _stmt_row(stm, "bs", "Current Liabilities")
    if ca is not None and cl is not None and len(ca) >= 2 and len(cl) >= 2 \
            and cl.iloc[0] and cl.iloc[1]:
        legs.append(ca.iloc[0] / cl.iloc[0] > ca.iloc[1] / cl.iloc[1])
    else:
        miss.append("dCurrentRatio")
    sh = _stmt_row(stm, "bs", "Ordinary Shares Number", "Share Issued")
    if sh is not None and len(sh) >= 2:
        legs.append(sh.iloc[0] <= sh.iloc[1] * 1.02)           # no new shares
    else:
        miss.append("shareIssuance")
    if gp2 and rev2 and rev2[0] and rev2[1]:
        legs.append(gp2[0] / rev2[0] > gp2[1] / rev2[1])       # dMargin>0
        if ta2:
            legs.append(rev2[0] / ta2[0] > rev2[1] / ta2[1])   # dTurnover>0
        else:
            miss.append("dTurnover")
    else:
        miss += ["dMargin", "dTurnover"]
    if legs:
        state = "VALUE" if not miss else "PARTIAL"
        out["X-12"] = Reading("X-12", state, float(sum(legs)),
                              f"{sum(legs)}/{len(legs)} legs true"
                              + (f"; missing: {','.join(miss)}" if miss else ""))
    else:
        out["X-12"] = _dn("X-12", "no fundamentals for symbol")

    # Altman Z
    re_ = _stmt_row(stm, "bs", "Retained Earnings")
    tl = None
    if ta and eq:
        tl = ta[1] - eq[1]
    if wc is not None and len(wc) and ta and re_ is not None and len(re_) \
            and opi and mcap and tl:
        z = (1.2 * float(wc.iloc[0]) / ta[1] + 1.4 * float(re_.iloc[0]) / ta[1]
             + 3.3 * opi[1] / ta[1] + 0.6 * mcap / tl
             + 1.0 * (rev2[0] if rev2 else 0) / ta[1])
        out["X-13"] = Reading("X-13", "PARTIAL" if not rev2 else "VALUE",
                              float(z),
                              ("Z; exclude <1.8; MVE uses ASSUMED shares; "
                               "EBIT=operating income"))
    else:
        out["X-13"] = _dn("X-13", "needs WC/RE/EBIT/mcap/liabilities")

    # Beneish — needs many line items; compute what exists, list the rest
    ben_missing = []
    recv = _stmt_row(stm, "bs", "Accounts Receivable", "Receivables")
    if recv is None or len(recv) < 2:
        ben_missing.append("receivables")
    sga = _stmt_row(stm, "is", "Selling General And Administration")
    if sga is None or len(sga) < 2:
        ben_missing.append("SGA")
    dep = _stmt_row(stm, "cf", "Depreciation And Amortization",
                    "Depreciation Amortization Depletion")
    if dep is None or len(dep) < 2:
        ben_missing.append("depreciation")
    if ben_missing:
        out["X-14"] = _dn("X-14", "statement rows missing: "
                          + ",".join(ben_missing))
    else:
        out["X-14"] = Reading("X-14", "PARTIAL", None,
                              "all 8 ratios need 2y aligned rows — "
                              "full M-score deferred to research script")

    qeps = fund.get("quarterlyBasicEPS", {})
    if len(qeps) >= 5:
        ds = sorted(qeps)
        yoy = qeps[ds[-1]] - qeps[ds[-5]]
        out["X-15"] = Reading("X-15", "PARTIAL", float(yoy),
                              "qEPS YoY change; SUE sigma leg needs 8 "
                              "quarters of surprises (repo holds ~5)")
    else:
        out["X-15"] = _dn("X-15", "needs 5+ quarters of EPS")
    if eq and mcap:
        value("X-16", eq[1] / mcap, "book/market (shares ASSUMED NI/EPS)")
    else:
        out["X-16"] = _dn("X-16", "needs equity + shares estimate")
    ta_pair = _annual_pair(fund.get("annualTotalAssets", {}))
    if ta_pair and ta_pair[1]:
        value("X-17", ta_pair[0] / ta_pair[1] - 1,
              "YoY total-asset growth (low preferred)")
    else:
        out["X-17"] = _dn("X-17", "needs 2 annual asset points")

    # ---- items unlocked by the 2026-08-12/13 data intake -----------------
    # Owner order 2026-08-13: "why u r waiting for 28 which u can wire, do
    # that". Each reads a committed file; a file or symbol that is absent
    # falls through to the DATA_NEEDED sweep below, never to a made-up value.
    _wire_intake_items(out, symbol, value)

    # items whose data simply is not in the repo
    for rid, why in _STOCK_DATA_NEEDED.items():
        out.setdefault(rid, _dn(rid, why))
    return out


def _wire_chain_items(out: dict[str, Reading], symbol: str) -> None:
    """W-022 live-chain PCR + W-007 per-stock ATM IV, from the STORED daily
    snapshot (Node 8). Never fetched in a page render; a login-less day
    leaves the pre-existing readings untouched — an upgrade that only
    upgrades."""
    try:
        from web import state
        oc = (state.portfolio().option_chain or {})
    except Exception:                                        # pragma: no cover
        return
    from .options_chain import is_fresh
    asof = str(oc.get("asof") or "")
    row = (oc.get("rows") or {}).get(f"{symbol}.NS") or (
        oc.get("rows") or {}).get(symbol)
    if not row or not is_fresh(asof):
        return
    try:
        out["W-022"] = Reading(
            "W-022", "VALUE", float(row["pcr_oi"]),
            f"TRUE chain PCR-OI (nearest expiry {row.get('expiry')}), live "
            f"snapshot {asof} — supersedes the committed-panel proxy today")
    except (KeyError, TypeError, ValueError):
        pass
    iv_c, iv_p = row.get("iv_call"), row.get("iv_put")
    if iv_c is not None:
        skew = row.get("iv_skew")
        out["W-007"] = Reading(
            "W-007", "VALUE", float(iv_c),
            f"per-stock ATM IV {iv_c:.1f}% (put {iv_p:.1f}%"
            + (f", skew {skew:+.1f} pts" if skew is not None else "")
            + f") — live chain {asof}; index VRP remains on the market page")


def _wire_news_item(out: dict[str, Reading], symbol: str) -> None:
    """W-019 news sentiment, from the stored daily news pass.

    Display only. News can never be calibrated here (no archive), so this
    informs and does not trade — the owner's REQUIRES_15Y_BACKTEST rule.
    """
    try:
        from web import state
        nw = (state.portfolio().news_watch or {})
    except Exception:                                        # pragma: no cover
        return
    rows = nw.get("rows") or {}
    ticker = str(symbol or "").strip().upper()
    row = rows.get(ticker)
    if row is None and not ticker.endswith((".NS", ".BO")):
        row = rows.get(ticker + ".NS")
    if not row:
        return
    if row.get("verdict") == "UNKNOWN":
        out["W-019"] = Reading("W-019", "NA", None,
                               "news fetch failed for this name — unknown, "
                               "not 'no news'")
        return
    if row.get("verdict") == "NO_NEWS":
        out["W-019"] = Reading("W-019", "NA", None,
                               f"no headlines naming this stock in "
                               f"{nw.get('lookback_days', 7)} days")
        return
    tags = ", ".join(row.get("tags") or []) or "no event tags"
    out["W-019"] = Reading(
        "W-019", "VALUE", float(row.get("sentiment") or 0.0),
        f"lexicon sentiment over {len(row.get('headlines') or [])} headlines "
        f"as of {row.get('asof')}; events: {tags}; verdict "
        f"{row.get('verdict')} (display only, blocks nothing)")


def _wire_fetched_feeds(out: dict[str, Reading], symbol: str, XP) -> None:
    """H-02..H-07, W-011, W-020, X-06, X-07, X-11 — the feeds fetched
    2026-08-13 from the shareholding XBRL and Yahoo's raw endpoints.

    Every reading names its source and its as-of quarter/period. Where the
    source is unreliable (see revisions_view) the number is withheld and the
    item says so rather than publishing a wrong figure.
    """
    # --- institutional holdings: FII / DII / MF / pledge / holder counts ---
    h = XP.institutional_holdings(symbol)
    if h:
        q, pq = h.get("quarter"), h.get("prior_quarter")
        asof = f"as of {q}" + (f" vs {pq}" if pq else "")

        def hold(rid, pct, delta, label):
            if pct is None:
                return
            note = f"{label} {asof}"
            if delta is not None:
                note += f", {delta:+.2f}pp QoQ"
            out[rid] = Reading(rid, "VALUE", pct, note)

        hold("H-03", h["fii_pct"], h["fii_delta"], "FII/FPI holding %")
        hold("H-04", h["dii_pct"], h["dii_delta"], "DII holding %")
        hold("H-05", h["mf_pct"], h["mf_delta"], "mutual-fund holding %")

        # H-02 promoter pledge: a yes/no flag in the August files; the filings the
        # app stores carry the pledged percentage too (row D30).
        pl = h.get("promoter_pledged")
        much = h.get("pledged_pct")
        if pl in ("true", "false"):
            out["H-02"] = Reading(
                "H-02", "FIRED" if pl == "true" else "QUIET",
                1.0 if pl == "true" else 0.0,
                f"promoter shares pledged/encumbered: {pl.upper()} {asof} "
                + (f"({much:g}% of the promoters' shares)" if much is not None else "(the filing gives a flag, not a pledged %)"))

        # H-06 institutional activity delta: the three legs together.
        legs = [h.get(k) for k in ("fii_delta", "dii_delta", "mf_delta")]
        if all(v is not None for v in legs):
            out["H-06"] = Reading(
                "H-06", "VALUE", round(h["fii_delta"] + h["dii_delta"], 4),
                f"FII {h['fii_delta']:+.2f}pp + DII {h['dii_delta']:+.2f}pp "
                f"(MF {h['mf_delta']:+.2f}pp of DII) {asof}")

        # X-07 institutional sponsorship trend: holder COUNTS, not percentages
        # — a rising count means more institutions on the register.
        if h.get("fii_holders") is not None:
            d = h.get("fii_holders_delta")
            out["X-07"] = Reading(
                "X-07", "VALUE", h["fii_holders"],
                f"{h['fii_holders']:.0f} foreign institutions on the register"
                + (f", {d:+.0f} QoQ" if d is not None else "")
                + f"; {h.get('mf_holders') or 0:.0f} mutual funds {asof}")

    # --- analyst ratings (H-07) -------------------------------------------
    a = XP.analyst_view(symbol)
    if a:
        out["H-07"] = Reading(
            "H-07", "VALUE", a["score"],
            (f"{a['n_analysts']:.0f} analysts, " if a["n_analysts"] else f"{sum(a['counts'].values()):.0f} ratings, ")
            + (f"consensus target {a['target_mean']:.0f}" if a["target_mean"] else "no consensus target")
            + f", read {a['asof']}; score by {a['formula']}")

    # --- estimate revisions (W-020 momentum, X-11 decomposition) ----------
    r = XP.revisions_view(symbol)
    if r:
        net = r["net_revisions_30d"]
        out["W-020"] = Reading(
            "W-020", "VALUE", net,
            f"net EPS revisions last 30d: {r['up_30d']:.0f} up / "
            f"{r['down_30d']:.0f} down for {r['period']} ({r['end_date']}), read {r['asof']}")
        if r.get("pct_change_30d") is not None:
            out["X-11"] = Reading(
                "X-11", "VALUE", r["pct_change_30d"],
                f"consensus EPS drift over 30d for {r['period']}; "
                f"{r['up_30d']:.0f} up / {r['down_30d']:.0f} down revisions")
        else:
            out["X-11"] = Reading(
                "X-11", "PARTIAL", None,
                "revision COUNTS are sound (see W-020) but this source's "
                "historical estimate values are inconsistent for this symbol "
                "(zero or >50% 30-day jump), so no drift % is published")

    # --- real shares outstanding (W-011) and TRUE free float (X-06) -------
    sh = XP.shares_view(symbol)
    if sh and sh.get("shares_outstanding"):
        so = sh["shares_outstanding"]
        if sh.get("free_float_pct") is not None:
            out["X-06"] = Reading(
                "X-06", "VALUE", sh["free_float_pct"],
                f"TRUE free float % ({sh['float_shares']:,.0f} of {so:,.0f} "
                f"shares), read {sh['asof']} — replaces the public-shareholding proxy")
        # W-011 turnover ratio needs today's volume, which stock_view has; the
        # shares count is the piece that was missing, so publish it here and
        # let the caller's volume finish the ratio.
        out["W-011"] = Reading(
            "W-011", "VALUE", so,
            f"real shares outstanding {so:,.0f}, read {sh['asof']} (source: issuer key "
            "statistics) — retires the ASSUMED NI/EPS share estimate")


def _wire_intake_items(out: dict[str, Reading], symbol: str, value) -> None:
    """H-01, X-06, H-20, H-25, W-022 — the register items whose feeds landed.

    Kept in one function so the provenance of each is readable, and so the
    stock_view above stays about OHLCV maths.
    """
    if not symbol:
        return
    try:
        from . import external_panels as XP
    except Exception as e:                                   # pragma: no cover
        log.warning("register: external panels unavailable: %s", e)
        return

    # H-01 promoter holding % + X-06 free float (NSE shareholding pattern).
    # These JSONs carry ONLY the promoter/public split; the FII/DII/MF
    # breakdown and pledge % live in the XBRL each record links to, which this
    # app cannot fetch — so H-02..H-06 and X-07 stay DATA_NEEDED.
    q = XP.shareholding_quarters(symbol)
    if q:
        latest = q[0]
        prev = q[1] if len(q) > 1 else None
        delta = (None if prev is None else
                 round(latest["promoter_pct"] - prev["promoter_pct"], 2))
        out["H-01"] = Reading(
            "H-01", "VALUE", latest["promoter_pct"],
            f"promoter+group % as of {latest['date']}" +
            (f", {delta:+.2f}pp vs {prev['date']}" if delta is not None else ""))
        if latest.get("public_pct") is not None:
            out["X-06"] = Reading(
                "X-06", "VALUE", latest["public_pct"],
                f"public shareholding % as of {latest['date']} — PROXY for "
                "free float (true free float excludes locked-in public "
                "holdings; NSE's split is all we hold)")

    # H-20 block/bulk deal proxy. The source is truncated (NSE returned at
    # most 70 rows a month), so a nil reading is PARTIAL, never QUIET.
    deals = XP.deal_summary(symbol)
    if deals is not None:
        if deals["bulk_rows"] or deals["block_rows"]:
            out["H-20"] = Reading(
                "H-20", "VALUE", float(deals["bulk_net_qty"]),
                f"net bulk qty over {deals['window_days']}d to "
                f"{deals['asof']} ({deals['bulk_rows']} bulk, "
                f"{deals['block_rows']} block rows); block deals report both "
                "counterparties so only bulk carries direction" + _cover_note(deals))
        elif deals.get("cover") and deals["cover"][0] == deals["cover"][1]:
            out["H-20"] = Reading("H-20", "QUIET", 0.0,
                                  f"no bulk or block deal in the {deals['window_days']} days to {deals['asof']} (NSE's daily files, complete)")
        elif deals.get("cover"):
            out["H-20"] = Reading("H-20", "PARTIAL", None, f"no deal so far, to {deals['asof']}" + _cover_note(deals))
        else:
            out["H-20"] = Reading(
                "H-20", "PARTIAL", None,
                f"no deal rows to {deals['asof']} — but every bulk month in "
                "the file hit NSE's 70-row cap, so absence is not evidence "
                "of no deal")

    # H-25 SEBI PIT insider disclosures.
    ins = XP.insider_events(symbol)
    if ins is not None:
        out["H-25"] = Reading(
            "H-25", "VALUE", float(ins["net_qty"]),
            f"net insider qty over {ins['window_days']}d "
            f"({ins['buys']} buy / {ins['sells']} sell disclosures"
            + (f", last {ins['last']}" if ins['last'] else "") + "). NSE stopped this feed on 2 May 2026: nothing newer is stored")

    # ---- the 13 items whose feeds were fetched 2026-08-13 ----------------
    # Owner: "API keys r there, fetch it" then "wire the 13". Each reads a
    # committed CSV; an absent symbol falls through to the DATA_NEEDED sweep.
    _wire_fetched_feeds(out, symbol, XP)

    # W-019 news sentiment reads the daily news pass's STORED verdict. It is
    # never fetched inside a page render (that would put a network call in the
    # request path) and never invented: no stored reading = DATA_NEEDED.
    _wire_news_item(out, symbol)

    # W-022 put/call ratio — OI basis, not volume (said so in the note).
    pcr = XP.pcr_oi(symbol)
    if pcr is not None:
        out["W-022"] = Reading(
            "W-022", "VALUE", pcr["pcr_oi"],
            f"PCR on {pcr['basis']}, as of {pcr['asof']}" +
            (f"; {pcr['pctile_1y']}th pctile of its own history"
             if pcr.get("pctile_1y") is not None else ""))

    # Apply the dated fresh chain LAST: a committed proxy must never replace
    # an observed live PCR. With no fresh chain the existing proxy survives.
    _wire_chain_items(out, symbol)


_STOCK_DATA_NEEDED = {
    "H-01": "promoter holding % — shareholding pattern feed not in repo",
    "H-02": "promoter pledge flag — this symbol absent from the fetched XBRL set",
    "H-03": "FII holding % — this symbol absent from the fetched XBRL set",
    "H-04": "DII holding % — this symbol absent from the fetched XBRL set",
    "H-05": "MF holding % — this symbol absent from the fetched XBRL set",
    "H-06": "institutional delta — needs two fetched quarters for this symbol",
    "H-07": "analyst ratings — this symbol absent from the fetched rating set",
    "H-09": "R&D intensity — line item not in statements coverage",
    "H-10": "ESG score — no feed",
    "H-19": "macro liquidity — M2/liquidity series not in repo",
    "H-20": "block/bulk deal feed not in repo",
    "H-25": "insider (SAST/PIT) filings feed not in repo",
    "H-27": "infra item: per-trade attribution — build order, not a metric",
    "H-28": "infra item: bootstrap CI — build order, not a metric",
    "W-007": "per-stock implied vol needs options chain (index-level VRP "
             "on market page)",
    "W-011": "shares outstanding — this symbol absent from the fetched key stats",
    "W-019": "no stored news reading for this name (the daily news pass covers the scanned + held list)",
    "W-020": "estimate revisions — this symbol absent from the fetched set",
    "W-021": "short interest — NSE feed not free (register agrees)",
    "W-022": "per-stock put/call volume — options chain not in repo",
    "X-05": "durability composite — filings-based components not in repo",
    "X-06": "free float — this symbol absent from the fetched key stats",
    "X-07": "institutional holder count — this symbol absent from the XBRL set",
    "X-11": "estimate revisions — this symbol absent from the fetched set",
    "X-19": "documented on page (H-24 preset live); exact replication is a "
            "research script order",
}

_STOCK_IDS = [
    "B-03", "E-01", "E-02", "E-03", "E-04", "E-05", "E-06", "B-07",
    "H-11", "H-12", "H-14", "H-15", "H-16", "H-17", "H-18", "H-21", "H-22",
    "W-001", "W-002", "W-003", "W-004", "W-005", "W-006", "W-009", "W-010",
    "W-012", "W-013", "W-014", "W-015", "W-016", "W-017", "W-018",
    "X-01", "X-02", "X-03", "X-04", "X-09", "X-10", "X-12", "X-13", "X-14",
    "X-15", "X-16", "X-17", "X-18", "X-20",
] + list(_STOCK_DATA_NEEDED)


# ---------------------------------------------------------------------------
# Market-level items: PX panic signatures, FII stack, VIX-02, C-03
# ---------------------------------------------------------------------------

def _panel_series(panel: dict[str, pd.DataFrame], tail: int = 280
                  ) -> Optional[pd.DataFrame]:
    """Aligned close-price frame (dates x tickers) from per-stock OHLCV."""
    cols = {}
    for t, df in panel.items():
        try:
            nd = _normalize_ohlcv(df)
        except (KeyError, ValueError):
            continue
        s = nd["close"]
        if not isinstance(s.index, pd.DatetimeIndex):
            continue
        cols[t] = s.tail(tail)
    if len(cols) < 10:
        return None
    return pd.DataFrame(cols).dropna(how="all")


def _cover_note(deals: dict) -> str:
    have, need, first = deals.get("cover") or (0, 0, "")
    return f"; counting from {first}: {have} of {need} sessions stored" if have < need else ""


def market_view(panel: dict[str, pd.DataFrame],
                index_close: Optional[pd.Series] = None,
                vix_close: Optional[pd.Series] = None,
                bond_yield: Optional[pd.Series] = None,
                flows: Optional[pd.DataFrame] = None,
                pwoi: Optional[pd.DataFrame] = None,
                sectors: Optional[dict[str, str]] = None,
                damage_store: Optional[dict] = None
                ) -> dict[str, Reading]:
    """PX-01..12, FII-01..09, VIX-02, C-03, W-007 market VRP.
    panel = {ticker: OHLCV df} (the scan bucket / stored-history sample)."""
    out: dict[str, Reading] = {}

    prices = _panel_series(panel)
    if prices is not None and len(prices) >= 40:
        rets = prices.pct_change()
        # daily breadth / dispersion / tail series over the loaded window
        up_pct5 = (prices.pct_change(5) > 0).mean(axis=1) * 100
        up_pct10 = (prices.pct_change(10) > 0).mean(axis=1) * 100
        disp5 = prices.pct_change(5).std(axis=1) * 100
        disp10 = prices.pct_change(10).std(axis=1) * 100
        r3 = prices.pct_change(3)
        tail_dn3_5 = (r3.rolling(5).min() <= -0.03).mean(axis=1) * 100
        tail_up3_3 = (r3.rolling(3).max() >= 0.03).mean(axis=1) * 100
        tail_dn3_3 = (r3.rolling(3).min() <= -0.03).mean(axis=1) * 100
        ew_ret5 = rets.mean(axis=1).rolling(5).sum() * 100

        def pref(series, q):
            s = series.dropna()
            return float(np.percentile(s, q)) if len(s) >= 60 else None

        ic = index_close.reindex(prices.index).ffill() if index_close is not None else None
        iret5 = (ic.iloc[-1] / ic.iloc[-6] - 1) * 100 if ic is not None and len(ic) > 6 else None
        iret10 = (ic.iloc[-1] / ic.iloc[-11] - 1) * 100 if ic is not None and len(ic) > 11 else None
        iret3 = (ic.iloc[-1] / ic.iloc[-4] - 1) * 100 if ic is not None and len(ic) > 4 else None
        ychg5 = None
        if bond_yield is not None and len(bond_yield) > 6:
            ychg5 = float(bond_yield.iloc[-1] - bond_yield.iloc[-6])

        A = "ASSUMED tail cut -3%/+3%, window-relative percentiles — see ASSUMED_CONSTANTS"
        # dbi RECOVERED 2026-08-11 from the owner's market_internals asset:
        # dbi = cross-sectional dispersion / |equal-weight return| (verified
        # on 6,808/7,162 rows of their 1996-2024 file; dbi_5d = 5d mean,
        # 7,158/7,158 exact). PX-01/05 now compute.
        ew = rets.mean(axis=1)
        disp1 = rets.std(axis=1) * 100
        with np.errstate(divide="ignore", invalid="ignore"):
            dbi = (disp1 / (ew.abs() * 100)).replace([np.inf, -np.inf], np.nan)
        dbi5 = dbi.rolling(5).mean()
        if iret5 is not None and np.isfinite(dbi5.iloc[-1]):
            out["PX-01"] = Reading(
                "PX-01", "FIRED" if dbi5.iloc[-1] >= 15.55 and abs(iret5) <= 1.5
                and disp5.iloc[-1] >= 2.78 else "QUIET",
                float(dbi5.iloc[-1]),
                "dbi = disp/|EW ret| (recovered from owner's internals file)")
        else:
            out["PX-01"] = _na("PX-01", "dbi needs index + panel window")
        if ychg5 is not None and np.isfinite(dbi5.iloc[-1]):
            out["PX-05"] = Reading(
                "PX-05", "FIRED" if ychg5 <= -0.106 and dbi5.iloc[-1] >= 11.21
                and up_pct5.iloc[-1] < 48 else "QUIET",
                float(dbi5.iloc[-1]),
                "dbi recovered; yield leg from committed bond csv")
        else:
            out["PX-05"] = _na("PX-05", "needs bond yield + dbi window")
        if iret5 is not None:
            out["PX-02"] = Reading("PX-02", "FIRED" if
                                   tail_dn3_5.iloc[-1] >= 17.79 and iret5 > -2
                                   else "QUIET", float(tail_dn3_5.iloc[-1]), A)
            out["PX-04"] = Reading(
                "PX-04", "FIRED" if disp10.iloc[-6] and
                disp5.iloc[-1] / disp10.iloc[-6] >= 1.30 and abs(iret5) <= 1.25
                else "QUIET", float(disp5.iloc[-1]), A)
        if iret10 is not None:
            out["PX-03"] = Reading(
                "PX-03", "FIRED" if (up_pct10.iloc[-11] - up_pct10.iloc[-1])
                >= 15 and iret10 > -1 else "QUIET",
                float(up_pct10.iloc[-1]), A)
        if ychg5 is not None and iret5 is not None:
            out["PX-06"] = Reading(
                "PX-06", "FIRED" if ychg5 >= 0.095 and up_pct5.iloc[-1] < 45
                and iret5 < 0 else "QUIET", ychg5, A)
        p75d = pref(disp5, 75)
        if iret5 is not None and p75d is not None:
            out["PX-07"] = Reading(
                "PX-07", "FIRED" if up_pct5.iloc[-1] >= 58 and
                0 <= iret5 <= 1.25 and disp5.iloc[-1] < p75d else "QUIET",
                float(up_pct5.iloc[-1]), A)
        p90t = pref(tail_dn3_5, 90)
        if p90t is not None:
            out["PX-08"] = Reading(
                "PX-08", "FIRED" if tail_dn3_5.iloc[-6] >= p90t and
                up_pct5.iloc[-1] >= 68 and ew_ret5.iloc[-1] >= 1.25
                else "QUIET", float(ew_ret5.iloc[-1]), A)
            p25r = pref(pd.Series(prices.pct_change(10).mean(axis=1) * 100), 25)
            asym = tail_up3_3 - tail_dn3_3
            if iret10 is not None and p25r is not None:
                out["PX-09"] = Reading(
                    "PX-09", "FIRED" if asym.iloc[-2] < 0 <= asym.iloc[-1]
                    and iret10 < p25r else "QUIET", float(asym.iloc[-1]), A)
            out["PX-11"] = Reading(
                "PX-11", "FIRED" if tail_dn3_5.iloc[-1] >= p90t and
                up_pct5.iloc[-1] <= 35 and iret10 is not None and
                iret10 <= (p25r or -1e9) else "QUIET",
                float(tail_dn3_5.iloc[-1]), A)
        p25disp = pref(disp10, 25)
        if p25disp is not None and iret3 is not None:
            out["PX-10"] = Reading(
                "PX-10", "FIRED" if disp10.iloc[-1] <= p25disp and
                up_pct5.iloc[-1] >= 60 and iret3 > 0.75 else "QUIET",
                float(disp10.iloc[-1]), A)
        if ychg5 is not None and bond_yield is not None:
            ych_series = bond_yield.diff(5).dropna()
            p10y = pref(ych_series, 10)
            if p10y is not None:
                out["PX-12"] = Reading(
                    "PX-12", "FIRED" if ychg5 <= p10y and
                    (up_pct5.iloc[-1] - up_pct5.iloc[-6]) >= 12 else "QUIET",
                    float(up_pct5.iloc[-1] - up_pct5.iloc[-6]), A)
        # X-08: industry-group RS rank — rank industries by mean member 6M
        # return; register rule: favour stocks in top-N groups
        if sectors is not None and len(prices) >= 127:
            r6 = prices.pct_change(126).iloc[-1]
            grp = {}
            for t, v in r6.items():
                sec = (sectors.get(t) or sectors.get(t + ".NS")
                       or sectors.get(str(t).replace(".NS", "")))
                if sec and pd.notna(v):
                    grp.setdefault(sec, []).append(float(v))
            ranked = sorted(((np.mean(v), s) for s, v in grp.items()
                             if len(v) >= 3), reverse=True)
            if ranked:
                top = ", ".join(f"{s} {m*100:+.1f}%" for m, s in ranked[:3])
                out["X-08"] = Reading("X-08", "VALUE", float(len(ranked)),
                                      f"top groups: {top} (>=3 members each)")
        # C-03 industry breadth
        if sectors:
            per = {}
            for t in prices.columns:
                sec = (sectors.get(t) or sectors.get(t + ".NS")
                       or sectors.get(str(t).replace(".NS", "")))
                if not sec or len(prices[t].dropna()) < 200:
                    continue
                above = prices[t].iloc[-1] > prices[t].rolling(200).mean().iloc[-1]
                per.setdefault(sec, []).append(bool(above))
            rows = {s: sum(v) / len(v) for s, v in per.items() if len(v) >= 3}
            if rows:
                worst = min(rows, key=rows.get)
                best = max(rows, key=rows.get)
                out["C-03"] = Reading(
                    "C-03", "VALUE", float(np.mean(list(rows.values())) * 100),
                    f"{len(rows)} industries; best {best} "
                    f"{rows[best]*100:.0f}%, worst {worst} "
                    f"{rows[worst]*100:.0f}% (min 3 members each)")
            else:
                out["C-03"] = _na("C-03", "no industry with >=3 covered members")
        else:
            out["C-03"] = _na("C-03", "no sector map supplied")
    else:
        for rid in [f"PX-{i:02d}" for i in range(1, 13)] + ["C-03"]:
            out[rid] = _na(rid, "panel too small (<10 members / <40 bars)")

    # VIX items
    if vix_close is not None and len(vix_close) > 6:
        v = vix_close.dropna()
        spike1d = v.iloc[-1] / v.iloc[-2] - 1 if len(v) >= 2 else np.nan
        rise3d = v.iloc[-1] / v.iloc[-4] - 1 if len(v) >= 4 else np.nan
        frozen = spike1d > 0.20 or (len(v) >= 3 and v.iloc[-2] / v.iloc[-3] - 1 > 0.20)
        out["VIX-02"] = Reading(
            "VIX-02", "FIRED" if frozen else "QUIET", float(spike1d * 100),
            f"1d {spike1d*100:+.1f}% / 3d {rise3d*100:+.1f}%; freeze = 1d "
            ">20% (today or yesterday)")
        if prices is not None and len(prices) >= 40:
            realized = float(prices.pct_change().mean(axis=1)
                             .tail(21).std() * np.sqrt(252) * 100)
            value_ = float(v.iloc[-1] - realized)
            out["W-007"] = Reading(
                "W-007", "VALUE", value_,
                f"index VRP: VIX {v.iloc[-1]:.1f} - realized {realized:.1f} "
                "(panel EW realized vol; per-stock IV not in repo)")
    else:
        out["VIX-02"] = _na("VIX-02", "no VIX series")
        out.setdefault("W-007", _dn("W-007", "needs VIX series"))

    # FII stack
    if flows is not None and len(flows) >= 30:
        fii = pd.to_numeric(flows["fii_cash_net"], errors="coerce").dropna()
        s5 = fii.rolling(5).sum().dropna()
        if len(s5) >= 60:
            q10 = float(np.percentile(s5, 10))
            out["FII-01"] = Reading(
                "FII-01", "FIRED" if s5.iloc[-1] <= q10 else "QUIET",
                float(s5.iloc[-1]), f"5d sum vs q10 {q10:.0f} Cr "
                                    "(window = committed history)")
        neg10 = int((fii.tail(10) < 0).sum())
        out["FII-02"] = Reading("FII-02", "FIRED" if neg10 >= 7 else "QUIET",
                                float(neg10), "negative days in last 10")
        dii = pd.to_numeric(flows.get("dii_cash_net"), errors="coerce")
        dii5 = dii.dropna().tail(5)
        if len(dii5) == 5:
            out["FII-03"] = Reading(
                "FII-03", "FIRED" if fii.tail(5).sum() < 0 < dii5.sum()
                else "QUIET", float(dii5.sum()), "FII 5d < 0 AND DII 5d > 0")
        else:
            out["FII-03"] = _dn("FII-03", "DII empty after 2025-03 (NSDL DII "
                                          "archive is OTP-walled)")
    else:
        for rid in ("FII-01", "FII-02", "FII-03"):
            out[rid] = _na(rid, "flow history missing")

    if pwoi is not None and len(pwoi) >= 60:
        fii_rows = pwoi[pwoi["client_type"] == "FII"].set_index("date")
        cli_rows = pwoi[pwoi["client_type"] == "Client"].set_index("date")
        tot_rows = pwoi[pwoi["client_type"] == "TOTAL"].set_index("date")
        # Owner order 2026-08-24: FII legs may now extend past the committed
        # panel via the daily Upstox market/fii store. Say so when they do —
        # and FII-06/07's client/total legs CANNOT extend (the feed is
        # FII-only), so a mixed frame names each leg's end date.
        src_note = leg_note = ""
        try:
            f_last, c_last = str(fii_rows.index.max()), str(cli_rows.index.max())
            if ("source" in pwoi.columns
                    and str(fii_rows.iloc[-1].get("source") or ""
                            ).startswith("upstox")):
                src_note = f" [upstox market/fii to {f_last}]"
            if c_last < f_last:
                leg_note = (f" (client/total legs end {c_last}, "
                            f"FII legs to {f_last})")
        except Exception:                                     # noqa: BLE001
            pass
        net_if = (fii_rows["fut_idx_long"].astype(float)
                  - fii_rows["fut_idx_short"].astype(float))
        q10 = float(np.percentile(net_if, 10))
        out["FII-04"] = Reading(
            "FII-04", "FIRED" if net_if.iloc[-1] < q10 else "QUIET",
            float(net_if.iloc[-1]),
            f"FII idx-fut net contracts vs rolling q10 {q10:.0f}" + src_note)
        tot_if = (fii_rows["fut_idx_long"].astype(float)
                  + fii_rows["fut_idx_short"].astype(float))
        short_share = fii_rows["fut_idx_short"].astype(float) / tot_if
        q80 = float(np.percentile(short_share.dropna(), 80))
        out["FII-05"] = Reading(
            "FII-05", "FIRED" if short_share.iloc[-1] > q80 else "QUIET",
            float(short_share.iloc[-1] * 100),
            f"short share % vs q80 {q80*100:.1f}%" + src_note)
        cli_tot = (cli_rows["fut_idx_long"].astype(float)
                   + cli_rows["fut_idx_short"].astype(float))
        cli_share = cli_rows["fut_idx_long"].astype(float) / cli_tot
        if len(cli_share) >= 6 and len(net_if) >= 6:
            crowd = (cli_share.iloc[-1] > cli_share.iloc[-6]
                     and net_if.iloc[-1] < net_if.iloc[-6] < 0)
            out["FII-06"] = Reading(
                "FII-06", "FIRED" if crowd else "QUIET",
                float(cli_share.iloc[-1] * 100),
                "client long share rising while FII net short deepens (5d)"
                + leg_note)
        pcr = ((tot_rows["opt_idx_put_long"].astype(float)
                + tot_rows["opt_idx_put_short"].astype(float))
               / (tot_rows["opt_idx_call_long"].astype(float)
                  + tot_rows["opt_idx_call_short"].astype(float)))
        if len(pcr) >= 21:
            avg20 = pcr.rolling(20).mean()
            jump = pcr.iloc[-1] / avg20.iloc[-2] - 1
            out["FII-07"] = Reading(
                "FII-07", "FIRED" if jump > 0.30 else "QUIET",
                float(pcr.iloc[-1]),
                f"PCR-OI {pcr.iloc[-1]:.2f}, {jump*100:+.1f}% vs 20d avg "
                "(TOTAL row, ASSUMED per register gap)" + leg_note)
    else:
        for rid in ("FII-04", "FII-05", "FII-06", "FII-07"):
            out[rid] = _dn(rid, "PWOI panel missing")
    # FII-08/09: owner ruled 2026-08-09 "why not both 0.213 and rolling q90"
    # — BOTH damage variants computed, side by side. Node 9 (owner "go"
    # 2026-08-24): the damage verdicts now PREFER the canonical stored
    # reading the engine computes once per scan over its own panel
    # (trading/internals.py — one computation site, three consumers).
    # A stale or missing store degrades to EXACTLY the old page-panel
    # recompute below, never to something new; the note says which ran.
    dmg_static = dmg_q90 = None
    dmg_src = ""
    try:
        from trading import internals as _itn
        if _itn.is_fresh(damage_store):
            dmg_static = bool(damage_store["static_cluster"])
            dmg_q90 = bool(damage_store["q90_cluster"])
            dmg_src = (f" [canonical store: scan panel of "
                       f"{damage_store.get('sample')} names, asof "
                       f"{damage_store.get('asof')}]")
    except Exception:                                         # noqa: BLE001
        log.exception("register_v4: damage store read failed")
    if dmg_static is None and prices is not None and len(prices) >= 40:
        # one formula, one site (audit F-13): the canonical series
        from trading.internals import tail_down3_5d as _tail
        tail = _tail(prices) * 100
        tail = tail.dropna()
        if len(tail) >= 60:
            q90 = float(np.percentile(tail, 90))
            dmg_static = int((tail.tail(10) > 21.3).sum()) >= 5
            dmg_q90 = int((tail.tail(10) > q90).sum()) >= 5
            dmg_src = " [page panel — no fresh canonical store]"
            try:
                from trading import internals as _itn2
                if _itn2.freshness(damage_store) == "future":     # row S39: say why
                    dmg_src = (" [page panel — the stored reading is dated after today "
                               f"({(damage_store or {}).get('asof')}) and was not used]")
            except Exception:                                     # noqa: BLE001
                pass
    if dmg_static is None:
        out["FII-08"] = _na("FII-08", "panel too small for the damage series")
        out["FII-09"] = _na("FII-09", "panel too small for the damage series")
    else:
        both = (f"damage[static 0.213]: {'YES' if dmg_static else 'no'} · "
                f"damage[rolling q90]: {'YES' if dmg_q90 else 'no'} "
                "(owner: both variants shown)" + dmg_src)
        f01 = out.get("FII-01")
        if f01 is not None and f01.state in ("FIRED", "QUIET"):
            s8 = (dmg_static or dmg_q90) and f01.state == "FIRED"
            out["FII-08"] = Reading("FII-08", "FIRED" if s8 else "QUIET",
                                    None, both + " AND FII-01="
                                    + f01.state)
        else:
            out["FII-08"] = _na("FII-08", both + "; FII-01 unavailable")
        f04, f05 = out.get("FII-04"), out.get("FII-05")
        if f04 is not None and f05 is not None and \
                f04.state in ("FIRED", "QUIET") and f05.state in ("FIRED", "QUIET"):
            s9 = ((dmg_static or dmg_q90) and f04.state == "FIRED"
                  and f05.state == "FIRED")
            out["FII-09"] = Reading("FII-09", "FIRED" if s9 else "QUIET",
                                    None, both + f" AND FII-04={f04.state}"
                                    f" AND FII-05={f05.state}")
        else:
            out["FII-09"] = _na("FII-09", both + "; PWOI legs unavailable")

    # W-025 USDINR momentum (fetched 2026-08-13). A rising USDINR is a
    # weakening rupee — a headwind for importers, a tailwind for exporters.
    try:
        from . import external_panels as _XP
        fx = _XP.usdinr_series()
    except Exception:                                        # pragma: no cover
        fx = None
    if fx is not None and len(fx) >= 21:
        a = float(fx.iloc[-1])
        b = float(fx.iloc[-21])
        if b > 0:
            out["W-025"] = Reading(
                "W-025", "VALUE", round(100.0 * (a / b - 1.0), 3),
                f"USDINR 20-session change ({b:.2f} -> {a:.2f}), as of "
                f"{fx.index[-1].date()}")

    for rid, why in _MARKET_DATA_NEEDED.items():
        out.setdefault(rid, _dn(rid, why))
    return out


_MARKET_DATA_NEEDED = {
    "W-025": "USDINR series unreadable (data/usdinr_daily.csv)",
    "W-026": "short-rate leg (1Y/3M) not in repo; 10Y alone is not a slope",
    "W-027": "credit-spread inputs not in repo",
    "H-19": "macro liquidity series not in repo",
}

# W-028..031 are portfolio-construction rules, not signals: evaluated on the
# page against the CURRENT book weights when supplied.


def portfolio_items(weights: dict[str, float],
                    vols: dict[str, float]) -> dict[str, Reading]:
    out: dict[str, Reading] = {}
    if weights and vols:
        common = [t for t in weights if t in vols and vols[t] > 0]
        if common:
            inv = {t: 1 / vols[t] for t in common}
            tot = sum(inv.values())
            rp = {t: inv[t] / tot for t in common}
            drift = sum(abs(rp[t] - weights.get(t, 0)) for t in common) / 2
            out["W-028"] = Reading("W-028", "VALUE", float(drift * 100),
                                   "distance of book from risk-parity "
                                   "weights, % (0 = at parity)")
        else:
            out["W-028"] = _na("W-028", "no vol data for held names")
    else:
        out["W-028"] = _na("W-028", "no book/vol supplied")
    out["W-029"] = _dn("W-029", "needs covariance matrix — research script "
                                "order, not a page metric")
    out["W-030"] = Reading("W-030", "NOT_BUILT", None,
                           "rule documented: sum|dw|/2 <= threshold; AM07 "
                           "has no rebalance-turnover cap today")
    out["W-031"] = Reading("W-031", "NOT_BUILT", None,
                           "AM07 sector caps = partial neutralization; "
                           "full-neutral not implemented")
    return out


# ---------------------------------------------------------------------------
# S-12/13/14: scan-quality telemetry over one pick row
# ---------------------------------------------------------------------------

_REQUIRED_FEATURES = ("momentum", "quality", "adv", "turnover",
                      "staleness", "correlation")


def scan_quality(components: dict[str, Optional[float]],
                 raw_score: Optional[float]) -> dict[str, Reading]:
    """S-13 coverage, S-14 effective score, S-12 decision state — computed
    from whichever component values the scan actually had. Display only."""
    present = sum(1 for k in _REQUIRED_FEATURES
                  if components.get(k) is not None)
    coverage = present / len(_REQUIRED_FEATURES)
    out = {"S-13": Reading("S-13", "VALUE", coverage * 100,
                           f"{present}/{len(_REQUIRED_FEATURES)} required "
                           "features observed")}
    if raw_score is None:
        out["S-14"] = _na("S-14", "no raw score")
        out["S-12"] = Reading("S-12", "VALUE", None, "UNKNOWN (incomplete)")
    else:
        eff = raw_score * coverage
        out["S-14"] = Reading("S-14", "VALUE", eff,
                              f"raw {raw_score:.1f} x coverage "
                              f"{coverage:.2f} — discounted, never inflated")
        state = ("UNKNOWN" if coverage < 1.0 else
                 "SELECT" if eff >= 62 else "REJECT")
        out["S-12"] = Reading("S-12", "VALUE", None,
                              f"{state} (SELECT floor = live cfg 62)")
    return out


# ---------------------------------------------------------------------------
# Loaders for the page (committed files only — zero network)
# ---------------------------------------------------------------------------

def load_market_inputs() -> dict:
    """Index/VIX/bond/flows/PWOI from the committed CSVs."""
    out: dict = {}
    try:
        idx = pd.read_csv(_INDEX_CSV, usecols=["trade_date", "nifty_close",
                                               "india_vix_close"])
        idx["trade_date"] = pd.to_datetime(idx["trade_date"], dayfirst=True,
                                           format="mixed")
        # Node 3: append the stored weekly tail past the committed file —
        # failure or no store leaves the frame exactly as committed.
        from trading import data_refresh as _dr
        idx, _ = _dr.extend_index_df(idx)
        idx = idx.set_index("trade_date").sort_index()
        out["index"] = idx["nifty_close"].dropna()
        out["vix"] = idx["india_vix_close"].dropna()
    except Exception as e:                                    # noqa: BLE001
        log.warning("register_v4: index csv load failed: %s", e)
    try:
        bond = pd.read_csv(_BOND_CSV)
        bond.columns = [c.strip().strip('"').strip("﻿") for c in bond.columns]
        # investing.com export: US-format MM/DD/YYYY dates, newest first
        bond["Date"] = pd.to_datetime(bond["Date"], format="%m/%d/%Y",
                                      errors="coerce")
        out["bond"] = (bond.dropna(subset=["Date"]).set_index("Date")["Price"]
                       .astype(float).sort_index())
    except Exception as e:                                    # noqa: BLE001
        log.warning("register_v4: bond csv load failed: %s", e)
    try:
        out["flows"] = pd.read_csv(_FII_CSV)
    except OSError:
        pass
    try:
        pw = pd.read_csv(_PWOI_CSV)
        # Owner order 2026-08-24: extend the FII rows with the daily Upstox
        # market/fii store (segment-level; only FII index-fut legs qualify).
        # No store / failure = the committed panel exactly as before.
        from trading import data_refresh as _dr
        pw, _ = _dr.extend_pwoi_df(pw)
        out["pwoi"] = pw
    except OSError:
        pass
    return out
