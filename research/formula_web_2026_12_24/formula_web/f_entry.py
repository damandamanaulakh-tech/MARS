"""The formulas of a buy: the score, timing and volume, the checks before a buy, the candle shapes.

Each reading is the app's own function on the bars a scan of the buy day could have loaded (two years for
Momentum, six months for the other segments, the last bar being the session before the buy). Intraday scores
on 5-minute bars, which daily prices cannot rebuild: its score, timing and volume spike stay empty."""
from __future__ import annotations

import json

import pandas as pd

from . import core
from .core import F, LABELS, SEGMENTS, num

ROOT = core.boot()                                          # before the app is imported: no Yahoo, no news feed

from trading import calendars, candles, decision_evidence as de, entry_rules as er, multi_formula, pre_rise, quality, risk_v2, scoring, timing  # noqa: E402
from trading.config import Config  # noqa: E402
from trading.engine import TradingEngine  # noqa: E402
from trading.modes import PRESETS, WEIGHTS  # noqa: E402
from trading.signals import flows, futures_oi  # noqa: E402
from trading.strategies.nifty200_momentum import momentum_score  # noqa: E402

MOM, DAILY = "nifty200_momentum", ("short", "swing", "positional")
LOADED = {MOM: 2 * 366 + 5}                                 # calendar days a scan loads: "2y", else "6mo" = 6 x 31 (data._period_to_from_date)
NO_PAST = ("catalyst", "earnings_growth", "analyst_revision", "short_interest")
PARTS = tuple(WEIGHTS["swing"])
FII_REACH = 5                                               # the file "covers" a buy when its newest day is this close before it
SHAPES = {**{k: "yes" for k in candles.BULLISH_PATTERNS}, **{k: "no" for k in candles.BEARISH_PATTERNS}, **{k: "" for k in candles.NEUTRAL_PATTERNS}}
LIQUIDITY = {"insufficient_history": "under 20 sessions of prices", "volume_missing": "volume missing in the last 5 sessions",
             "rupee_vol": "traded value under Rs 5 crore a day", "stuck_at_circuit": "last session stuck at one price"}
INTRADAY = "Intraday reads its score, timing and volume spike on 5-minute bars, which daily prices cannot rebuild: these are left empty for Intraday."
NO_FII = ("The FII file that comes with the app has gaps and ends on {end}: for buys with no FII day close before them the Short, Swing and "
          "Positional scores carry no FII tide, as the app scores without that feed.")
NOT_IN_IT = ("whatever needs the book is not in it (cash and reserves, a stock already held, the sector limits, risk at the stops, Intraday's 10-buy "
             "limit, the drawdown brake, the day's losses, likeness to held stocks), nor is the quote")
TYPED = ("most days on that list are off: of the 21 companies whose real day is on file 20 were typed on another day, 10 of them by 4 days or more, so this "
         "says what MARS's list held, not whether results were near")
RESULTS_REACH = 30                                          # days: a company's results days lie months apart, so this near a listed day the list has an answer
NO_RESULTS = ("The app's hand-typed list of results days holds {n} companies, July and August 2026 only, and most of its days are wrong by days: for any "
              "other stock or month 'MARS's typed list shows no results day' is left empty, not counted as clear. MARS itself lets such a buy through, and the summary counts it that way.")
NO_MARKET = ("For some buy days the market readings gave no answer on the market state or market breadth: 'Would today's rules have let it through' "
             "leaves that check out for those buys, and its 'why' says which one was not known.")
OCEAN = ("Ocean dip buys go through none of the Momentum checks (score floor, timing, absolute momentum, your limits) and are exempt from the market-state "
         "and breadth stops: those yes/no readings are left empty for them; the numbers are still read.")


def _tested(key: str) -> str:
    """What the study of 24 Dec 2026 found for one score input, from its own result file."""
    try:
        r = json.loads((ROOT / "research" / "score_inputs_2026_12_24" / "result.json").read_text())
        x, word = r["inputs"][key], {"earned": "earned its place", "against": "worked against the score", "none": "no clear record"}
        side = "beat" if x["before"] >= 0 else "trailed"
        return (f"On {r['stocks']} stocks, 2015 to 2026: over the next 3 months the fifth with the highest values {side} the lowest fifth by "
                f"{abs(x['before']):g} points before July 2020 and {abs(x['after']):g} after: {word[x['verdict']]}.")
    except Exception:                                       # noqa: BLE001
        return ""


def _share(key: str) -> str:
    got = [f"{WEIGHTS[s][key]:.0%} of the {LABELS[s]} score" for s in DAILY if WEIGHTS[s][key]]
    return "no mark of its own: " + ", ".join(got)


def _fii_end() -> str:
    rows = core.fii_rows()
    return f"{rows[0].trade_date:%d %b %Y}" if rows else "the start"


def _formulas() -> list:
    out, floor = [], {s: PRESETS[s].min_score_to_enter for s in SEGMENTS}
    add = lambda *a, **k: out.append(F(*a, **k))            # noqa: E731
    yours = " (or the floor of your settings, when the trades file brings them)"
    split = "approx: a split or bonus since the buy changes the shares-traded half of quality; exact otherwise"
    pool = "approx: measured over the stocks of this run, not that day's scan list"
    five = "approx: cannot be read offline: Intraday scores on 5-minute bars"
    blend = ("approx: news, earnings growth, analyst revisions and futures positions have no past and count as the neutral 50, as in the app without "
             f"a feed; sector parts and the FII tide are rebuilt from the files of this run, with no FII tide for buys more than {FII_REACH} days after "
             f"{_fii_end()} (up to 1.6 points either way); today's rule: each segment's own weights since 4 Oct 2026")
    three = "On 11,055 Momentum picks, 2015 to 2026: the ASH08 floor passed 97 in 100 and moved the result by under 0.1 points in both halves."
    marks = " (or the marks of your settings, when the trades file brings them)"
    top = ("On 11,055 Momentum picks, 2015 to 2026: buying only the top tenth by 20-session return (the nearest test) made the result worse in both "
           "halves (by 0.8 and 0.5 points).")

    add("M.mom", "Momentum score: 6 and 12-month return for its volatility", "Score", "number", "refuses a buy", "Momentum",
        "no mark of its own: 65% of the Momentum buy score", "high", _tested("momentum"), "strategies.nifty200_momentum.momentum_score")
    add("M.quality", "Quality: calm price and many shares traded (not company quality)", "Score", "number", "refuses a buy", "Momentum",
        "no mark of its own: 35% of the Momentum buy score", "high", _tested("quality"), "quality.quality_score", split)
    add("M.score", "Momentum buy score (65% momentum score, 35% quality)", "Score", "number", "refuses a buy", "Momentum",
        f"{floor[MOM]:g} or more for Momentum{yours}", "high", _tested("score"), "quality.blend_scores", split)
    add("M.pass", "Momentum buy score clears the Momentum floor", "Score", "yesno", "refuses a buy", "Momentum", f"{floor[MOM]:g} or more{yours}", "yes",
        _tested("score"), "entry_rules.floor_of", f"today's rule: floor {floor[MOM]:g} since 30 Jul 2026; {split}")
    for s in scoring.COMPOSITE_MODES:
        name, how = LABELS[s], five if s == "intraday" else blend
        add(f"C.{s}.score", f"{name} score (ten parts with {name}'s weights)", "Score", "number", "refuses a buy", name, f"{floor[s]:g} or more for {name}{yours}",
            "high", "", "scoring.compute_score", how)
        add(f"C.{s}.pass", f"{name} score clears the {name} floor", "Score", "yesno", "refuses a buy", name, f"{floor[s]:g} or more{yours}", "yes", "",
            "entry_rules.floor_of", how)
    for k in PARTS:
        how = ("approx: cannot be read offline: no dated history of it" if k in NO_PAST[:3] else pool if k == "sector_alignment" else "exact")
        record = _tested(k)
        if k == "short_interest":
            how = ("today's rule: off since 23 Dec 2026 (the app scores a flat 50); read only when 'Futures Open Interest in Score' is on in your "
                   "settings and the futures file has the days")
            record = "On 76,807 readings, July 2024 to July 2026: no link with the return of the next 5, 20 or 60 sessions."
        add(f"P.{k}", f"{er.PARTS[k]} (score part, daily bars)", "Score", "number", "refuses a buy", ", ".join(LABELS[s] for s in DAILY if WEIGHTS[s][k]),
            _share(k), "high", record, f"scoring.score_{k}" if k not in NO_PAST else "scoring.compute_score", how)
    add("P.hot", "Its sector was one of the three strongest of the month (adds 15 to the sector part)", "Score", "yesno", "refuses a buy",
        "Short, Swing, Positional", "among the three sectors with the best average 21-session return", "yes", "", "scoring.compute_hot_sectors", pool)
    add("F3.ash08", "ASH08 score (another app's formula: 6-month return)", "Score", "number", "shown only", "all", "68 or more", "high", three,
        "multi_formula.ash08_score", "approx: as a Momentum scan reads it; a scan of another segment loads six months of bars, which can lower it by half a point")
    add("F3.ash08ok", "ASH08 score clears its floor of 68", "Score", "yesno", "shown only", "all", "68 or more", "yes", three, "multi_formula.evaluate",
        "approx: as a Momentum scan reads it")
    add("F3.mom20", "Return of the last 20 sessions, %", "Score", "number", "shown only", "all", "", "", top, "multi_formula.mom20")
    add("F3.rank20", "Rank of that 20-session return among the stocks of this run (1 = best)", "Score", "number", "shown only", "all", "", "", top,
        "multi_formula.rank_mom20", pool)
    add("F3.top10", "Among the ten best 20-session returns", "Score", "yesno", "shown only", "all", "rank 1 to 10", "", top, "multi_formula.rank_mom20", pool)

    add("TM.dist", "Last close against the highest close of 20 sessions, %", "Timing and volume", "number", "refuses a buy", "Short, Swing, Positional",
        "not more than 1.5% below for Short, 3% for Swing and Positional (any distance for Momentum)" + marks, "high", _tested("breakout_quality"), "timing.timing_ok")
    add("TM.vol1", "Volume Gate 1: average volume of 5 sessions against 20", "Timing and volume", "number", "refuses a buy", "Short, Swing, Positional",
        "1.3 or more for Short, 1.2 for Swing and Positional (no mark for Momentum)" + marks, "high", "", "timing.volume_gates")
    for s in SEGMENTS:
        name = LABELS[s]
        near = f"within {PRESETS[s].breakout_threshold_pct:.1%} of the 20-session high"
        vol = f"Volume Gate 1 at {PRESETS[s].volume_confirm_ratio:g} or more"
        if s == MOM:
            near, vol = "any distance (off for Momentum)", "any volume (off for Momentum)"
        if s == "intraday":
            near, vol = near.replace("20-session high", "highest close of 20 five-minute bars"), vol + ", on five-minute bars"
        how = five if s == "intraday" else "exact"
        add(f"TM.{s}.ok", f"{name} timing check: near the high and Volume Gate 1", "Timing and volume", "yesno", "refuses a buy", name, f"{near}; {vol}{marks}",
            "yes", "", "timing.timing_ok", how)
        add(f"TM.{s}.near", f"{name} timing: close enough to the 20-session high", "Timing and volume", "yesno", "refuses a buy", name, near + marks, "yes", "",
            "timing.passes_breakout", how)
        add(f"TM.{s}.vol", f"{name} timing: Volume Gate 1 passes", "Timing and volume", "yesno", "refuses a buy", name, vol + marks, "yes", "",
            "timing.passes_volume_confirm", how)
    gate2 = ("On 11,055 Momentum picks, 2015 to 2026: a buy that passed did worse than a refused one before July 2020 (by 0.7 points) and better after "
             "(by 0.6): not supported; it would refuse 3 buys in 4.")
    daily = "today's rule: since 26 Nov 2026; on daily bars it refuses nothing (Intraday alone is refused by it, on 5-minute bars)"
    add("TM.vol2", "Volume Gate 2: last session's volume against the average of the 20 before", "Timing and volume", "number", "shown only",
        "Momentum, Short, Swing, Positional", "1.5 or more" + marks, "high", gate2, "timing.volume_gates", daily)
    add("TM.vol2ok", "Volume Gate 2 passes (a volume spike on the last session)", "Timing and volume", "yesno", "shown only",
        "Momentum, Short, Swing, Positional", "1.5 or more" + marks, "yes", gate2, "timing.passes_volume_spike", daily)
    add("PR.on", "Pre-rise label on: a tight range, then a volume jump within 5 sessions", "Timing and volume", "yesno", "shown only", "all",
        "five or more inside bars among ten, then quiet volume and a bar above 1.5 times the 20-session average", "yes", pre_rise.record_text(),
        "pre_rise.reading")

    check = "Checks before a buy"
    add("M.ret126", "Own return over 126 sessions, %", check, "number", "refuses a buy", "Momentum", "above 0 for Momentum", "high", "",
        "engine.scan")
    add("M.abs", "Above its own price of 126 sessions earlier (absolute momentum)", check, "yesno", "refuses a buy", "Momentum",
        "last close above the close 126 sessions earlier", "yes",
        "In the walk-forward search of 2019 to 2026 the best setting of each of the four test periods had this rule on.",
        "engine.scan._abs_mom_ok")
    for s in SEGMENTS:
        name, how = LABELS[s], five if s == "intraday" else "approx: its score part is approximate" if s != MOM else "exact"
        add(f"F3.{s}.ok", f"Three-formula filter would let it through on its {name} score (switched off in MARS)", check, "yesno", "tested, not used",
            name, "ASH08 68 or more and this segment's own score 70 or more; a score that cannot be read refuses nothing", "yes", three,
            "multi_formula.gate_blocks", how)
    add("LQ.ok", "Liquidity check passes", check, "yesno", "refuses a buy", "all",
        "20 sessions of prices, real volume on each of the last 5, Rs 5 crore a day traded on average over them, last session not stuck at one price",
        "yes", "", "risk_v2.passes_liquidity", "approx: the bid-ask spread of that morning (0.1% at most) cannot be read; today's rule: since 27 Nov 2026")
    add("LQ.turnover", "Traded value a day over the last 5 sessions, Rs crore", check, "number", "refuses a buy", "all", "5 or more", "high", "",
        "risk_v2.passes_liquidity")
    add("LQ.why", "What the liquidity check found", check, "label", "refuses a buy", "all", "", "", "", "risk_v2.passes_liquidity")
    old = "approx: counted on today's candles; the bars the app held that morning may have ended on another day"
    add("AGE.days", "Days from the last price bar to the buy", check, "number", "refuses a buy", "all", "7 or fewer", "low", "", "engine.scan", old)
    add("AGE.ok", "Prices fresh enough (last bar 7 days old or newer)", check, "yesno", "refuses a buy", "all", "7 days or fewer", "yes", "",
        "engine.scan", old)
    add("H.sys", "Clear of a Budget or an election result in the next 3 days", check, "yesno", "refuses a buy", "all",
        "no Union Budget or election result within 3 days (Reserve Bank and expiry days do not count)", "yes", "", "calendars.is_system_event_within",
        "today's rule: since 30 Sep 2026 (Reserve Bank days no longer stop buying)")
    add("H.own", "MARS's typed list shows no results day in the next 3 days", check, "yesno", "refuses a buy", "all",
        f"no results day within 3 days in the app's hand-typed list ({len(calendars.INDIA_EARNINGS_DATES_2026)} companies, July and August 2026 only); "
        "MARS lets every buy the list says nothing about through", "yes", "", "calendars.is_ticker_event_within",
        f"approx: read only for a stock on that list and a buy within {RESULTS_REACH} days of a results day it holds, left empty otherwise; {TYPED}")
    add("H.what", "The event that would stop the buy", check, "label", "refuses a buy", "all", "", "", "", "calendars.upcoming_events",
        f"approx: 'none listed' where the stock's own results day is not known; a results day is the one on MARS's typed list, and {TYPED}")
    for s in SEGMENTS:
        name = LABELS[s]
        how = five if s == "intraday" else ("approx: limits on the score, the rank or the sector part use this run's approximations; a limit on news, "
                                            "earnings growth, analysts or futures positions cannot be read")
        add(f"OWN.{s}.ok", f"Inside your own limits for {name} ('New strategy')", check, "yesno", "refuses a buy", name,
            "every limit in use in this segment; read only when the trades file brings your settings and the segment has a limit", "yes", "",
            "entry_rules.refused_by", how)
        add(f"OWN.{s}.rule", f"The first of your {name} limits it breaks", check, "label", "refuses a buy", name, "", "", "", "entry_rules.words", how)
    for s in SEGMENTS:
        name = LABELS[s]
        market = ("the market state and market breadth are the market readings of the buy day; a results day counts only when the app's short list holds "
                  "it, as in MARS")
        how = (f"approx: a no is certain only from a daily check (buying switched off, the market state, market breadth, calendar, stale prices, liquidity); "
               f"a yes needs 5-minute bars; {market}; {NOT_IN_IT}" if s == "intraday" else
               f"approx: only the checks that can be read offline; {market}; {NOT_IN_IT}")
        rule = ("Intraday buying switched on, a market state that allows buying, market breadth outside the no-buying band, calendar, fresh prices and liquidity (its "
                "score, timing and volume spike need 5-minute bars)" if s == "intraday" else
                "price history, score floor, timing, " + ("absolute momentum, " if s == MOM else "") + "your limits, a market state that allows buying, market breadth "
                "outside the no-buying band, calendar, fresh prices, liquidity: all say yes")
        rule += "; where the market readings gave no answer on the state or the breadth that check is left out and the 'why' says it was not known"
        add(f"B.{s}.buy", f"Would today's {name} rules have let it through (the checks that can be read)", check, "yesno", "refuses a buy", name, rule, "yes", "",
            "engine.scan", how)
        add(f"B.{s}.why", f"The first {name} check that says no", check, "label", "refuses a buy", name, "", "", "", "engine.scan", how)

    for k, good in SHAPES.items():
        add(f"CD.{k}", er.label(f"candle:{k}") + (" (rising shape)" if good == "yes" else " (falling shape)" if good == "no" else " (neither way)"),
            "Candles", "yesno", "shown only", "all", "", good, "", "candles.scan_all_patterns")
    add("CD.confirm", "A supporting candle shape on the last bar (advice only)", "Candles", "yesno", "shown only", "all",
        f"one of {len(Config().candle_patterns)} rising shapes: advice, never a refusal", "yes", "", "candles.candle_assessment")
    add("CD.pattern", "Which supporting candle shape", "Candles", "label", "shown only", "all", "", "", "", "candles.candle_assessment")
    return out


FORMULAS = _formulas()
IDS = tuple(f.id for f in FORMULAS)


def prepare(ctx):
    """Once a run: the FII file, the futures file when its switch is on, and what must be said about Intraday."""
    st = {"fii": core.fii_rows(), "oi": None, "day": (None, None)}
    if ctx.cfg(MOM).futures_oi_score_enabled:
        try:                                                # every day of the file: futures_oi._load keeps the last ten only
            t = pd.read_csv(ROOT / "data" / "fo_oi_daily_2024_2026.csv", usecols=["date", "symbol", "fut_oi"])
            t = t[t.fut_oi > 0].sort_values("date")
            st["oi"] = {s: list(zip(g["date"], g["fut_oi"].astype(float))) for s, g in t.groupby("symbol")}
        except Exception as e:                              # noqa: BLE001
            ctx.say(f"The futures file could not be read ({e}): the futures part of the score is left empty.")
    ctx.extra["entry"] = st
    ctx.say(INTRADAY)
    return st


def _fii(rows: list, day):
    """The scan's FII score (engine.py:776-785; the window rule of flows.get_flows) from the committed file, or
    None when the file has no day close before the buy."""
    seen = [f for f in rows if f.trade_date < day]
    if not seen or (day - seen[0].trade_date).days > FII_REACH:
        return None
    win = [f for f in seen if (seen[0].trade_date - f.trade_date).days <= flows.WINDOW_REACH_DAYS]
    return flows.fii_flow_score(flows.fii_net_last_n_days(win, n=5), days=min(len(win), 5) or 5)


def _market(ctx, day) -> dict:
    """Does the market state or market breadth refuse every scored buy of this day, as the market family reads it (it
    runs before this one)? None for each it could not say, or when that family is not there."""
    try:
        from . import f_market
        got = f_market.day_state(ctx, day)
        return {key: None if got.get(key) is None else bool(got[key]) for key in ("panic_refuse", "breadth_refuse")}
    except Exception:                                       # noqa: BLE001
        return {"panic_refuse": None, "breadth_refuse": None}


def _of_day(ctx, st: dict, day) -> dict:
    """What every buy of one day shares: the other stocks, hot sectors, the FII score, 20-session returns, the calendar."""
    if st["day"][0] != day:
        cfg, today = ctx.cfg("swing"), day.date()
        pool = {t: df for t, df in ctx.pool(day).items() if (day - df.index[-1]).days <= cfg.max_stale_days}     # a stock that stopped trading is in no scan
        d = {"pool": pool, "hot": scoring.compute_hot_sectors(pool, cfg.sector_map, cfg), "fii": _fii(st["fii"], today),
             "m20": {t: multi_formula.mom20(df["Close"]) for t, df in pool.items()},
             "sys": calendars.is_system_event_within(3, today=today), "market": _market(ctx, day)}
        if d["fii"] is None and st["fii"]:
            ctx.say(NO_FII.format(end=f"{st['fii'][0].trade_date:%d %b %Y}"))
        st["day"] = (day, d)
    return st["day"][1]


def _loaded(df, day, seg: str):
    return df[df.index >= day - pd.Timedelta(days=LOADED.get(seg, 6 * 31))]


def _rank(view: dict, m20: dict, ticker: str):
    """The app's 20-session rank of this stock among the pool, written on its own view."""
    multi_formula.rank_mom20([{"multi": view if t == ticker else {"mom20": m}} for t, m in m20.items()])
    return view.get("rank20")


def _composite(ctx, st, tr, seg, frame, bench, d):
    """(score, parts, the futures reading if its switch is on) of one segment as the scan scores it: the day's own
    scoring context is set for the call and nothing of it is left behind."""
    was, short = dict(scoring._SCORING_CONTEXT), scoring._short_interest_score
    held = futures_oi._cache, futures_oi._cache_until
    try:
        scoring.set_scoring_context(fii_score=d["fii"], hot_sectors=d["hot"])
        if st["oi"] is not None:                            # the switch is on: the app's reading, with the day passed and no later day in sight
            sym, today = tr.ticker.rsplit(".", 1)[0].upper(), tr.day.date()
            futures_oi._cache = {sym: [r for r in st["oi"].get(sym, ()) if r[0] < today.isoformat()]}
            futures_oi._cache_until = None
            scoring._short_interest_score = lambda t, close: futures_oi.score_short_interest(t, close, today)
            d = {**d, "oi": futures_oi.reading(tr.ticker, frame["Close"], today)}
        total, parts = scoring.compute_score(tr.ticker, frame, bench, d["pool"], ctx.cfg(seg), mode=seg)
        return total, parts, d.get("oi")
    finally:
        scoring.set_scoring_context(**was)
        scoring._short_interest_score = short
        futures_oi._cache, futures_oi._cache_until = held


def _limits(cfg, seg, row: dict, abs_ok, shapes: dict, blind: set):
    """(inside the owner's limits, the first one broken) as engine._entry_rule_refusing reads them; (None, None)
    when the segment has no limit, or the only doubt is a limit on a part with no past."""
    rules = er.rules_of(cfg, seg)
    if not rules:
        return None, None
    low = er.new_floor(cfg, seg)                            # his own lowest score: refused_by leaves it to the scan's floor, which comes first
    if low is not None and row["score"] < low:
        return False, er.words({"param": "score", "min": low, "max": None})
    read = {k: v for k, v in er.readings(TradingEngine._row_readings(row, abs_ok, shapes, exact=True)).items() if k not in blind}
    hit = er.refused_by(rules, seg, read)
    if hit:
        return False, er.words(hit)
    return (None, None) if any(r["param"] in blind for r in rules) else (True, "none")


def _verdict(checks: list):
    """(let through, the first no) from [(words, True / False / None)] in the scan's order: a no settles it,
    else one unknown leaves it open."""
    said_no = next((words for words, ok in checks if ok is False), None)
    if said_no:
        return False, said_no
    return (None, None) if any(ok is None for _, ok in checks) else (True, "none")


def compute(ctx, tr) -> dict:
    out = dict.fromkeys(IDS)
    st = ctx.extra.get("entry") or prepare(ctx)

    def block(what, fn):
        try:
            fn()
        except Exception as e:                              # noqa: BLE001
            ctx.say(f"Buy readings, {what}: could not be read for some buys ({type(e).__name__}: {str(e)[:60]}).")

    full = ctx.cut(tr.ticker, tr.day)
    if full is None or full.empty:
        ctx.say("Some stocks have no prices before their buy day: their buy readings are empty.")
        return out
    try:
        segs, d = ctx.segs_for(tr), _of_day(ctx, st, tr.day)
        if tr.seg == "ocean":                               # a dip buy passes none of Momentum's checks: no Momentum verdict is its own
            segs = ()
            ctx.say(OCEAN)
        long, half = _loaded(full, tr.day, MOM), _loaded(full, tr.day, "swing")
        bench = _loaded(ctx.cut("^NSEI", tr.day), tr.day, "swing")
        cm, cs = ctx.cfg(MOM), ctx.cfg("swing")
    except Exception as e:                                  # noqa: BLE001
        ctx.say(f"Buy readings: the day's prices could not be set up for some buys ({type(e).__name__}: {str(e)[:60]}).")
        return out
    k = {"score": {}, "parts": {}, "timing": {}, "gates": {}, "view": {}, "abs": None, "shapes": {}, "oi": None, "own": None}

    def momentum():
        close = long["Close"].dropna()
        ms, q = momentum_score(long["Close"]), quality.quality_score(long["Close"], long.get("Volume"))
        k["score"][MOM] = None if ms is None else quality.blend_scores(ms, q, cm.quality_blend_pct)
        k["parts"][MOM] = None if ms is None else {"momentum": round(ms, 1), "quality": round(q, 1)}     # as the scan keeps them
        out.update({"M.mom": num(ms), "M.quality": num(q) if len(close) >= 64 else None, "M.score": num(k["score"][MOM])})
        k["abs"] = len(close) > 127 and float(close.iloc[-1]) > float(close.iloc[-127])                  # engine.scan._abs_mom_ok, word for word
        if len(close) > 127:
            out["M.ret126"] = num((close.iloc[-1] / close.iloc[-127] - 1) * 100)
        if MOM in segs:
            out["M.abs"] = bool(k["abs"])
            out["M.pass"] = None if ms is None else bool(k["score"][MOM] >= er.floor_of(cm))

    def composite():
        nifty = len(bench) > cs.medium_lookback_days and (tr.day - bench.index[-1]).days <= cs.max_stale_days
        if not nifty:
            ctx.say("The Nifty prices of this run do not reach some buys: the Short, Swing and Positional scores of those buys are left empty.")
        for s in [s for s in DAILY if s in segs] or ["swing"]:          # the parts are the same under every segment's weights
            total, parts, k["oi"] = _composite(ctx, st, tr, s, half, bench, d)
            if s in segs and nifty and len(half) > cs.medium_lookback_days:     # on fewer bars the app's total is part neutral 50s
                k["score"][s], k["parts"][s] = total, parts
                out[f"C.{s}.score"], out[f"C.{s}.pass"] = num(total), bool(total >= er.floor_of(ctx.cfg(s)))
        need = {"momentum_1m": cs.momentum_lookback_days + 1, "volume_expansion": cs.volume_long_days, "vol_adj_upside": cs.volatility_days + 1,
                "breakout_quality": cs.breakout_lookback_days + 1, "relative_strength": cs.medium_lookback_days + 1 if nifty else float("inf")}
        out.update({f"P.{p}": num(parts[p]) for p, bars in need.items() if len(half) >= bars})
        sector = cs.sector_map.get(tr.ticker)
        if sector and any(t in d["pool"] and len(d["pool"][t]) > cs.momentum_lookback_days for t, x in cs.sector_map.items() if x == sector):
            out["P.sector_alignment"], out["P.hot"] = num(parts["sector_alignment"]), sector in d["hot"]
        if k["oi"]:
            out["P.short_interest"] = num(k["oi"]["score"])

    def timing_volume():
        bars = len(half)
        for s in segs:
            if s == "intraday":
                continue
            frame, cfg = long if s == MOM else half, ctx.cfg(s)
            ok, diag = timing.timing_ok(frame, cfg)
            k["timing"][s], k["gates"][s] = (ok, diag), timing.volume_gates(frame, cfg)
            if bars > cfg.breakout_lookback_days:
                out[f"TM.{s}.ok"], out[f"TM.{s}.near"] = bool(ok), bool(diag["breakout_ok"])
                out[f"TM.{s}.vol"] = k["gates"][s]["gate1"]["ok"]
        _, diag = timing.timing_ok(half, cs)
        gates = timing.volume_gates(half, cs)
        out.update({"TM.dist": num(diag["pct_from_high"] * 100) if bars > cs.breakout_lookback_days else None, "TM.vol1": num(gates["gate1"]["ratio"]),
                    "TM.vol2": num(gates["gate2"]["ratio"]), "TM.vol2ok": gates["gate2"]["ok"]})
        got = pre_rise.reading(ctx.cut(tr.ticker, tr.day, pre_rise.TAIL + 20))
        out["PR.on"] = None if got is None else bool(got["on"])

    def candle_shapes():
        k["shapes"] = TradingEngine._structures(long, cm)
        out.update({f"CD.{name}": seen for name, seen in k["shapes"].items() if f"CD.{name}" in out})
        advice = candles.candle_assessment(long, cm)
        if advice["state"] in ("passed", "failed"):
            out["CD.confirm"], out["CD.pattern"] = advice["state"] == "passed", advice["pattern"] or "none"

    def three_formulas():
        base = multi_formula.evaluate(long["Close"], k["score"].get(MOM), er.floor_of(cm))
        rank = _rank(base, d["m20"], tr.ticker)
        out.update({"F3.ash08": num(base["rows"]["ash08"]["score"]), "F3.ash08ok": base["rows"]["ash08"]["pass"],
                    "F3.mom20": None if base["mom20"] is None else num(base["mom20"] * 100)})
        if rank:
            out["F3.rank20"], out["F3.top10"] = float(rank["rank"]), bool(rank["top"])
        for s in segs:
            if s != "intraday" and k["score"].get(s) is not None:
                view = base if s == MOM else {**multi_formula.evaluate(half["Close"], k["score"][s], er.floor_of(ctx.cfg(s))), "rank20": rank}
                k["view"][s], out[f"F3.{s}.ok"] = view, multi_formula.gate_blocks(view) is None

    def checks():
        today = tr.day.date()
        days = (today - full.index[-1].date()).days                                                     # engine.scan's own count
        own = calendars.is_ticker_event_within(tr.ticker, 3, today=today)
        k["own"] = own is None                              # what MARS does: a stock its list says nothing about is let through
        told = own is not None or any(abs((x - today).days) <= RESULTS_REACH for x in calendars.INDIA_EARNINGS_DATES_2026.get(tr.ticker, ()))
        if not told:
            ctx.say(NO_RESULTS.format(n=len(calendars.INDIA_EARNINGS_DATES_2026)))
        event = d["sys"] or own
        out.update({"AGE.days": float(days), "AGE.ok": days <= cs.max_stale_days, "H.sys": d["sys"] is None, "H.own": (own is None) if told else None,
                    "H.what": f"{event.description} on {event.event_date:%d %b %Y}" if event else "none" if told else "none listed (results day not known)"})
        if half.empty:                                      # no bar in six months: a scan would not have loaded the stock at all
            return
        seen, last = {}, half.iloc[-1]
        with de.capture(seen):                              # the check's own turnover figure, not a second sum
            ok, why = risk_v2.passes_liquidity(half["Close"], half["Volume"], last_high=float(last["High"]), last_low=float(last["Low"]),
                                               last_open=float(last["Open"]), last_close=float(last["Close"]))
        out.update({"LQ.ok": bool(ok), "LQ.why": "passes" if ok else next((v for key, v in LIQUIDITY.items() if why.startswith(key)), why),
                    "LQ.turnover": num(((seen.get("gates") or {}).get("turnover") or {}).get("value"))})

    def own_limits():
        if not ctx.settings.get("entry_rules"):
            return
        blind = {f"part:{p}" for p in NO_PAST if not (p == "short_interest" and k["oi"])}
        for s in segs:
            if s == "intraday" or k["score"].get(s) is None or s not in k["timing"]:
                continue
            row = {"score": k["score"][s], "components": k["parts"][s], "timing_pass": k["timing"][s][0], "volume_gates": k["gates"][s], "multi": k["view"].get(s)}
            out[f"OWN.{s}.ok"], out[f"OWN.{s}.rule"] = _limits(ctx.cfg(s), s, row, k["abs"] if s == MOM else True, k["shapes"], blind)

    def summary():
        band = f"{cs.breadth_block_low:.0%} and {cs.breadth_block_high:.0%}"
        stops = (("the market state", "market state (panic, or a correction with the brake on): no scored buys", d["market"]["panic_refuse"]),
                 ("market breadth", f"market breadth: no buying while between {band} of stocks are above their 200-day average", d["market"]["breadth_refuse"]))
        blank = [name for name, _, refuses in stops if refuses is None]
        if blank and segs:
            ctx.say(NO_MARKET)
        state, late = ([(words, not refuses)] if refuses is not None else [] for _, words, refuses in stops)       # the state closes the scan's whole pick loop: it comes
        late += [("a Budget or an election result within 3 days", out["H.sys"]),                                    # before the floor; the breadth after the timing
                 ("a results day within 3 days on MARS's typed list", k["own"]),
                 ("prices older than 7 days", out["AGE.ok"]), (f"liquidity: {out['LQ.why']}", out["LQ.ok"])]
        for s in segs:
            cfg = ctx.cfg(s)
            if s == "intraday":
                first = [("Intraday buying is switched off", bool(cfg.intraday_entries_enabled)), *state, ("needs 5-minute bars", None)]
            else:
                near, vol = out[f"TM.{s}.near"], out[f"TM.{s}.vol"] or not cfg.volume_gate1_enabled
                why = "timing: " + " and ".join(w for w, ok in (("far from the 20-session high", near), ("volume too thin", vol)) if not ok)
                scored = k["score"].get(s) is not None or (False if s == MOM and MOM in k["score"] else None)       # Momentum leaves out a stock it cannot score
                first = [("too little price history", scored), *state,
                         ("score under the floor", out["M.pass"] if s == MOM else out[f"C.{s}.pass"]), (why, out[f"TM.{s}.ok"])]
                if s == MOM:
                    first.append(("below its price of 126 sessions earlier", out["M.abs"]))
                if er.rules_of(cfg, s):
                    first.append((f"your limit: {out[f'OWN.{s}.rule']}", out[f"OWN.{s}.ok"]))
                if cfg.multi_formula_gate:
                    first.append(("the three-formula filter", out[f"F3.{s}.ok"]))
            ok, why = _verdict(first + late)
            out[f"B.{s}.buy"], out[f"B.{s}.why"] = ok, f"none ({' and '.join(blank)} not known)" if ok and blank else why

    for what, fn in (("the Momentum score", momentum), ("the score of the other segments", composite), ("timing and volume", timing_volume),
                     ("candle shapes", candle_shapes), ("the three-formula view", three_formulas), ("the checks before a buy", checks),
                     ("your own limits", own_limits), ("the summary", summary)):
        block(what, fn)
    return out
