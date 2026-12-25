"""Run as a script: checks the buy readings (f_entry) on the offline test buys; ends with "OK <formulas> <seconds>"."""
from __future__ import annotations

import sys
import time
import types
from collections import Counter, defaultdict
from dataclasses import replace

import formula_web
from formula_web import core, dev

ctx = dev.ctx()

from formula_web import f_entry as fe  # noqa: E402
from trading import calendars, candles, multi_formula, pre_rise, quality, risk_v2, scoring, timing  # noqa: E402
from trading.signals import futures_oi  # noqa: E402
from trading.strategies.nifty200_momentum import momentum_score  # noqa: E402

KIND = {f.id: f.kind for f in fe.FORMULAS}
RULE = {f.id: f for f in fe.FORMULAS}
MOM = fe.MOM
PANIC = "market state (panic, or a correction with the brake on): no scored buys"
BREADTH = "market breadth: no buying while between 40% and 65% of stocks are above their 200-day average"

# The market family is another file, written by someone else: a stand-in answers for it here, so that this test
# does not hang on that file's state. Every reading below is taken with the stand-in in place.
try:
    from formula_web import f_market as fm  # noqa: E402
    print("market family: its file was loaded; its day_state is", "there" if hasattr(fm, "day_state") else "not there yet", "(a stand-in is used either way)")
except Exception as e:                                      # noqa: BLE001
    fm = types.ModuleType("formula_web.f_market")
    sys.modules["formula_web.f_market"] = formula_web.f_market = fm
    print(f"market family: its file could not be loaded ({type(e).__name__}); a stand-in module is used")
st_end = fe._fii_end
CLEAR = {"breadth": 30.0, "breadth_refuse": False, "panic_refuse": False}
ASKED = []


def clear(c, day):
    ASKED.append(day)
    return dict(CLEAR)


fm.day_state = clear


def with_market(state, trades, settings=None):
    """(the run, its readings of these buys) on a fresh run with the market family answering `state` for every
    day; "absent" = it has no such function, "fails" = the function raises."""
    def failing(c, day):
        raise RuntimeError("no market reading")
    if state == "absent":
        del fm.day_state
    else:
        fm.day_state = failing if state == "fails" else (lambda c, day: dict(state))
    try:
        run = core.Ctx(ctx.bars, ctx.nifty, ctx.vix, ctx.trades, settings or ctx.settings, ctx.panel)
        return run, {tr.key: fe.compute(run, tr) for tr in trades}
    finally:
        fm.day_state = clear


def buy(ticker: str, day: str, seg: str = ""):
    """A made-up buy of this stock on this day."""
    when = core.pd.Timestamp(f"{day} 09:25")
    return replace(ctx.trades[0], ticker=ticker, key=f"{ticker}|{day}|{seg}", seg=seg, when=when, day=when.normalize())


def shaped(row: dict):
    assert set(row) == set(KIND), set(row) ^ set(KIND)
    for key, v in row.items():
        ok = v is None or (type(v) is bool if KIND[key] == "yesno" else type(v) is float if KIND[key] == "number" else type(v) is str and v)
        assert ok, (key, v, type(v))


def changed_from(day, settings=None, by: float = 3.0) -> core.Ctx:
    """The same run with every price, Nifty and VIX from `day` on multiplied: a buy-day reading must not notice."""
    def moved(df):
        df = df.copy()
        df.loc[df.index >= day] *= by
        return df
    return core.Ctx({t: moved(d) for t, d in ctx.bars.items()}, moved(ctx.nifty), moved(ctx.vix), ctx.trades, settings or ctx.settings, ctx.panel)


# 1. the list itself
assert len(set(fe.IDS)) == len(fe.IDS) and all(f.name and f.source for f in fe.FORMULAS)
assert {f.stage for f in fe.FORMULAS} == {"Score", "Timing and volume", "Checks before a buy", "Candles"}
assert sum(f.stage == "Candles" and f.kind == "yesno" for f in fe.FORMULAS) == 34 + 1 == len(fe.SHAPES) + 1
assert all(f.exact == "exact" or f.exact.startswith(("approx: ", "today's rule: ")) for f in fe.FORMULAS)
# what the owner is told: the summary names breadth and panic as checks, not as things left out (point 1) ...
assert "panic" not in fe.NOT_IN_IT and "breadth" not in fe.NOT_IN_IT
for s in core.SEGMENTS:
    for f in (RULE[f"B.{s}.buy"], RULE[f"B.{s}.why"]):
        assert "the market state" in f.exact and "market breadth" in f.exact and "results day" in f.exact, f.id
    assert "a market state that allows buying" in RULE[f"B.{s}.buy"].rule and "market breadth" in RULE[f"B.{s}.buy"].rule and "not known" in RULE[f"B.{s}.buy"].rule
# ... the results-day reading says how little the app's list holds (point 2), timing marks can be his own (point 4),
# and the Momentum pass rests on quality, which a later split changes (point 6)
assert RULE["H.own"].name.startswith("MARS's typed list") and "wrong" not in RULE["H.own"].name and all("20 were typed on another day" in RULE[k].exact for k in ("H.own", "H.what"))
assert "no FII tide for buys more than 5 days after 07 Aug 2026" in RULE["C.swing.score"].exact and st_end() == "07 Aug 2026"
assert RULE["H.own"].exact.startswith("approx: ") and "left empty" in RULE["H.own"].exact and "23 companies" in RULE["H.own"].rule
assert all("your settings" in f.rule for f in fe.FORMULAS if f.id.startswith("TM.")), [f.id for f in fe.FORMULAS if f.id.startswith("TM.") and "your settings" not in f.rule]
assert RULE["M.pass"].exact.startswith("today's rule: floor 62 since 30 Jul 2026") and "split or bonus" in RULE["M.pass"].exact

# 2. every test buy: shape, time, share of None
fe.prepare(ctx)
t0 = time.time()
rows = {tr.key: fe.compute(ctx, tr) for tr in ctx.trades}
secs = time.time() - t0
for row in rows.values():
    shaped(row)
assert secs < 60, secs
assert ASKED and len(ASKED) == len(set(ASKED)) == len({tr.day for tr in ctx.trades})          # the market family is asked once a day
none = {k: sum(r[k] is None for r in rows.values()) / len(rows) for k in fe.IDS}
by_stage = defaultdict(list)
for f in fe.FORMULAS:
    by_stage[f.stage].append(none[f.id])
print("share of buys with no reading, by formula:")
for f in fe.FORMULAS:
    print(f"  {none[f.id]:5.0%}  {f.id:28s} {f.name}")
print("by stage:", {s: f"{sum(v) / len(v):.0%}" for s, v in by_stage.items()})
never = {k for k, v in none.items() if v == 1}
bound = {i for i in fe.IDS if ".intraday." in i and i[0] != "B" or i.startswith("OWN.")} | {f"P.{p}" for p in fe.NO_PAST}
# empty by design: Intraday's 5-minute readings, parts with no past, no limits in this run; and no test buy is near a results day the app lists
assert never == bound | {"H.own"}, never ^ bound
NO_RESULTS = fe.NO_RESULTS.format(n=len(calendars.INDIA_EARNINGS_DATES_2026))
assert set(ctx.notes) == {fe.INTRADAY, NO_RESULTS} and len(ctx.notes) == 2, ctx.notes

# 3. segment-bound readings: only the buy's own segment, or all five when the file names none
for tr in ctx.trades:
    got = {f.split(".")[1] for f, v in rows[tr.key].items() if v is not None and f.count(".") == 2}
    assert got <= set(ctx.segs_for(tr)), (tr.key, got)
    assert (rows[tr.key]["M.pass"] is not None) <= (MOM in ctx.segs_for(tr))

# 4. no look-ahead: prices of the buy day and after do not move one reading
picked = ctx.trades[::max(1, len(ctx.trades) // 25)][:25]
for tr in picked:
    other = changed_from(tr.day)
    assert fe.compute(other, tr) == rows[tr.key], {k: (v, rows[tr.key][k]) for k, v in fe.compute(other, tr).items() if v != rows[tr.key][k]}
assert len(picked) == 25
day = ctx.trades[40].day.date()
st = ctx.extra["entry"]
later = [replace(f, fii_net=f.fii_net + 9e4) if f.trade_date >= day else f for f in st["fii"]]
assert fe._fii(later, day) == fe._fii(st["fii"], day) is not None and fe._fii(st["fii"][-5:], day) is None

# 5. hand checks against the app's own functions on the bars before the buy
checked, of_day = Counter(), {}
for tr in ctx.trades:
    row, full = rows[tr.key], ctx.cut(tr.ticker, tr.day)
    two, six = full[full.index >= tr.day - core.pd.Timedelta(days=737)], full[full.index >= tr.day - core.pd.Timedelta(days=186)]
    assert full.index[-1] < tr.day
    ms = momentum_score(two.Close)
    assert ms is not None and row["M.mom"] == ms and row["M.score"] == quality.blend_scores(ms, quality.quality_score(two.Close, two.Volume), 0.35)
    checked["momentum score and blend"] += 1
    c = two.Close.dropna()
    assert row["M.quality"] == quality.quality_score(two.Close, two.Volume) and 0 <= row["M.quality"] <= 100
    assert len(c) > 127 and abs(row["M.ret126"] - (float(c.iloc[-1]) / float(c.iloc[-127]) - 1) * 100) < 1e-9
    checked["quality and the 126-session return"] += 1
    if MOM in ctx.segs_for(tr):
        assert row["M.pass"] == (row["M.score"] >= 62) and row["M.abs"] == (c.iloc[-1] > c.iloc[-127]) == (row["M.ret126"] > 0)
        checked["floor and absolute momentum"] += 1
    if tr.day not in of_day:                                # my own sums over the stocks still trading: 20-session returns, the three hot sectors
        cfg = ctx.cfg("swing")
        live = {t: df for t, df in ctx.pool(tr.day).items() if (tr.day - df.index[-1]).days <= 7}
        by = defaultdict(list)
        for t, df in live.items():
            if cfg.sector_map.get(t) and len(df) > 21:
                by[cfg.sector_map[t]].append((float(df.Close.iloc[-1]) / float(df.Close.iloc[-22]) - 1) * 100)
        hot = sorted(by, key=lambda s: -sum(by[s]) / len(by[s]))[:3]
        of_day = {tr.day: ([multi_formula.mom20(df.Close) for df in live.values()], hot)}
    m20, hot = of_day[tr.day]
    own20 = multi_formula.mom20(full.Close)
    higher, same = sum(v is not None and v > own20 for v in m20), sum(v == own20 for v in m20)
    assert same >= 1 and higher + 1 <= row["F3.rank20"] <= higher + same and row["F3.top10"] == (row["F3.rank20"] <= 10), (tr.key, row["F3.rank20"], higher, same)
    if row["P.hot"] is not None:
        assert row["P.hot"] == (ctx.cfg("swing").sector_map[tr.ticker] in hot), (tr.key, hot)
        checked["rank of the 20-session return and hot sector"] += 1
    for s in set(ctx.segs_for(tr)) & set(fe.DAILY):
        cfg = ctx.cfg(s)
        ok, diag = timing.timing_ok(six, cfg)
        assert (row[f"TM.{s}.ok"], row[f"TM.{s}.near"], row[f"TM.{s}.vol"]) == (ok, diag["breakout_ok"], diag["volume_ok"])
        assert row["TM.dist"] == diag["pct_from_high"] * 100 and abs(row["TM.vol1"] - diag["vol_ratio"]) < 6e-4
        scoring.set_scoring_context(fii_score=fe._fii(st["fii"], tr.day.date()), hot_sectors=scoring.compute_hot_sectors(ctx.pool(tr.day), cfg.sector_map, cfg))
        total, parts = scoring.compute_score(tr.ticker, six, ctx.cut("^NSEI", tr.day, 120), ctx.pool(tr.day), cfg, mode=s)
        scoring.set_scoring_context()
        assert row[f"C.{s}.score"] == total and row[f"C.{s}.pass"] == (total >= cfg.min_score_to_enter)
        assert all(row[f"P.{p}"] == parts[p] for p in fe.PARTS if p not in fe.NO_PAST) and all(parts[p] == 50 for p in fe.NO_PAST[1:])
        lets = calendars.is_ticker_event_within(tr.ticker, 3, today=tr.day.date()) is None         # MARS passes a stock its list says nothing about
        assert row[f"B.{s}.buy"] == (row[f"C.{s}.pass"] and ok and row["H.sys"] and lets and row["AGE.ok"] and row["LQ.ok"])
        assert row[f"B.{s}.why"] == "none" or row[f"B.{s}.buy"] is False
        checked["timing, composite score and summary"] += 1
    gates = timing.volume_gates(six, ctx.cfg("swing"))["gate2"]
    assert (row["TM.vol2"], row["TM.vol2ok"]) == (gates["ratio"], gates["ok"])
    shapes = candles.scan_all_patterns(full, 20, 1.5)
    assert all(row[f"CD.{name}"] == seen for name, seen in shapes.items()) and len(shapes) == 34
    hit, why = candles.candle_confirmation(full, ctx.cfg(MOM))
    assert (row["CD.confirm"], row["CD.pattern"]) == (hit, why if hit else "none")
    checked["volume gate 2 and candles"] += 1
    last = full.iloc[-1]
    liq = risk_v2.passes_liquidity(full.Close, full.Volume, last_high=last.High, last_low=last.Low, last_open=last.Open, last_close=last.Close)
    assert row["LQ.ok"] == liq[0] and (row["LQ.why"] == "passes") == liq[0]
    assert abs(row["LQ.turnover"] - (full.Close * full.Volume).iloc[-5:].mean() / 1e7) < 1e-6 and (row["LQ.turnover"] >= 5) == liq[0]
    assert row["F3.ash08"] == multi_formula.ash08_score(two.Close) and row["F3.mom20"] == own20 * 100
    assert row["PR.on"] == pre_rise.reading(full)["on"]
    assert row["H.sys"] == (calendars.is_system_event_within(3, today=tr.day.date()) is None)
    # the app's list of results days says nothing of January to May: no answer, and 'none' is not claimed (point 2)
    assert row["H.own"] is None and row["H.what"] == ("none listed (results day not known)" if row["H.sys"] else row["H.what"]) != "none"
    checked["liquidity, ASH08, pre-rise, calendar"] += 1
assert len(checked) == 7 and all(checked.values()) and checked["rank of the 20-session return and hot sector"] > 100, checked
print("hand checks:", dict(checked))

# 6. readings that must show both sides somewhere in the test buys, or they are dead
for key in ("M.pass", "M.abs", "C.swing.pass", "TM.swing.ok", "TM.vol2ok", "F3.ash08ok", "F3.top10", "P.hot", "CD.confirm", "B.nifty200_momentum.buy", "B.swing.buy"):
    assert {r[key] for r in rows.values()} >= {True, False}, key
budget = [tr for tr in ctx.trades if calendars.is_system_event_within(3, today=tr.day.date())]
assert budget and all(rows[tr.key]["H.sys"] is False and "Budget" in rows[tr.key]["H.what"] for tr in budget)
assert all(rows[tr.key][f"B.{s}.buy"] is False for tr in budget for s in ctx.segs_for(tr))
assert all(r["B.intraday.buy"] in (None, False) and (r["B.intraday.buy"] is None) == (r["B.intraday.why"] is None) for r in rows.values())

# 7. with the owner's settings: his limits, the futures switch, Intraday buying off
rules = [{"segment": "swing", "param": "mom20", "max": 5.0}, {"segment": "swing", "param": "candle:hammer", "max": 0},
         {"segment": MOM, "param": "part:quality", "min": 75.0}, {"segment": "short", "param": "part:catalyst", "min": 60.0}]
own = core.Ctx(ctx.bars, ctx.nifty, ctx.vix, ctx.trades, {"entry_rules": rules, "futures_oi_score_enabled": True, "intraday_entries_enabled": False}, ctx.panel)
kept = futures_oi._cache, dict(scoring._SCORING_CONTEXT), scoring._short_interest_score
mine = {tr.key: fe.compute(own, tr) for tr in ctx.trades}
assert kept == (futures_oi._cache, scoring._SCORING_CONTEXT, scoring._short_interest_score)      # nothing of the app left changed
seen = Counter()
for tr in ctx.trades:
    row, base = mine[tr.key], rows[tr.key]
    shaped(row)
    segs = ctx.segs_for(tr)
    if "swing" in segs and base["C.swing.score"] is not None:
        broke = "20-session return % at most 5" if row["F3.mom20"] > 5 else "Candle: hammer: no" if row["CD.hammer"] else None
        assert (row["OWN.swing.ok"], row["OWN.swing.rule"]) == ((False, broke) if broke else (True, "none")), (tr.key, row["OWN.swing.rule"])
        seen[row["OWN.swing.ok"]] += 1
    if MOM in segs and base["M.mom"] is not None:
        assert row[f"OWN.{MOM}.ok"] == (round(row["M.quality"], 1) >= 75)
        if base[f"B.{MOM}.buy"] and not row[f"OWN.{MOM}.ok"]:
            assert row[f"B.{MOM}.why"] == "your limit: Quality (score part) at least 75" and row[f"B.{MOM}.buy"] is False
            seen["summary"] += 1
    if "short" in segs:
        assert row["OWN.short.ok"] is None                    # a limit on news cannot be judged offline
    assert row["OWN.positional.ok"] is None and row["OWN.positional.rule"] is None           # no limit in that segment: nothing to read
    if "intraday" in segs:
        assert (row["B.intraday.buy"], row["B.intraday.why"]) == (False, "Intraday buying is switched off")
    if row["P.short_interest"] is not None:
        d = tr.day.date()
        futures_oi._cache, futures_oi._cache_until = {k: [r for r in v if r[0] < d.isoformat()] for k, v in own.extra["entry"]["oi"].items()}, None
        want = futures_oi.reading(tr.ticker, ctx.cut(tr.ticker, tr.day).Close, d)
        assert row["P.short_interest"] == want["score"] and want["day"] < d.isoformat()
        for s in set(segs) & {"swing", "positional"}:
            assert abs(row[f"C.{s}.score"] - base[f"C.{s}.score"] - fe.WEIGHTS[s]["short_interest"] * (want["score"] - 50)) < 1e-9
        seen["futures"] += 1
futures_oi._cache, futures_oi._cache_until = kept[0], None
assert seen[True] and seen[False] and seen["summary"] and seen["futures"] > 20, seen
tr = next(t for t in picked if mine[t.key]["P.short_interest"] is not None)
later = core.Ctx(ctx.bars, ctx.nifty, ctx.vix, ctx.trades, own.settings, ctx.panel)
fe.prepare(later)
oi = later.extra["entry"]["oi"]
later.extra["entry"]["oi"] = {s: [(d, v * 7 if d >= f"{tr.day:%Y-%m-%d}" else v) for d, v in r] for s, r in oi.items()}
assert fe.compute(later, tr) == mine[tr.key]               # open interest of the buy day and after is not read
for tr in picked[::5]:
    assert fe.compute(changed_from(tr.day, own.settings), tr) == mine[tr.key]

# 7b. his own lowest score is one of his limits (point 3): below it the buy is outside them, and the reading says which limit
rules = [{"segment": "swing", "param": "score", "min": 99.0}, {"segment": "positional", "param": "score", "min": 55.0},
         {"segment": "short", "param": "mom20", "max": 0.0}, {"segment": MOM, "param": "score", "min": 70.0}]
floors = core.Ctx(ctx.bars, ctx.nifty, ctx.vix, ctx.trades, {"entry_rules": rules}, ctx.panel)
his = {tr.key: fe.compute(floors, tr) for tr in ctx.trades[::2]}
seen = Counter()
for tr in ctx.trades[::2]:
    row, base, segs = his[tr.key], rows[tr.key], ctx.segs_for(tr)
    shaped(row)
    if "swing" in segs and base["C.swing.score"] is not None:
        assert base["C.swing.score"] < 99 and (row["OWN.swing.ok"], row["OWN.swing.rule"], row["C.swing.pass"]) == (False, "Score at least 99", False)
        assert (row["B.swing.buy"], row["B.swing.why"]) == (False, "score under the floor")
        seen["swing"] += 1
    if "positional" in segs and base["C.positional.score"] is not None:
        inside = base["C.positional.score"] >= 55               # a floor of his own under the segment's 68 lets more in
        assert (row["OWN.positional.ok"], row["OWN.positional.rule"]) == ((True, "none") if inside else (False, "Score at least 55"))
        assert row["C.positional.pass"] is inside
        seen["positional", inside] += 1
    if "short" in segs and base["C.short.score"] is not None:
        inside = row["F3.mom20"] <= 0
        assert (row["OWN.short.ok"], row["OWN.short.rule"]) == ((True, "none") if inside else (False, "20-session return % at most 0"))
        seen["short", inside] += 1
    if MOM in segs and base["M.score"] is not None:
        inside = base["M.score"] >= 70
        assert (row[f"OWN.{MOM}.ok"], row[f"OWN.{MOM}.rule"], row["M.pass"]) == ((True, "none", True) if inside else (False, "Score at least 70", False))
        seen[MOM, inside] += 1
assert seen["swing"] > 20 and all(seen[s, side] for s in ("positional", "short", MOM) for side in (True, False)), seen

# 7c. market panic and market breadth are in the summary (point 1), read from the market family's day
yes = [tr for tr in ctx.trades if any(rows[tr.key][f"B.{s}.buy"] for s in core.SEGMENTS)]
some = list({tr.key: tr for tr in picked[::2] + yes[:8] + budget[:2]}.values())
assert len(yes) >= 12 and {s for tr in some for s in ctx.segs_for(tr)} == set(core.SEGMENTS), (len(yes), {s for tr in some for s in ctx.segs_for(tr)})
late = ("a Budget", "a results day", "prices older", "liquidity")
early = ("too little price history", "Intraday buying is switched off")        # the only checks before the market state, which closes the scan's whole pick loop


def told(got: dict, words, unknown: str = "") -> int:
    """Every summary of these readings against the plain run: `words` = the market's refusal, or None when it refuses nothing."""
    n = 0
    for tr in [t for t in some if t.key in got]:
        base, row = rows[tr.key], got[tr.key]
        shaped(row)
        assert {k: v for k, v in row.items() if k[0] != "B"} == {k: v for k, v in base.items() if k[0] != "B"}       # no other reading moves
        for s in ctx.segs_for(tr):
            was, why = base[f"B.{s}.buy"], base[f"B.{s}.why"]
            if words is None:
                want = (was, f"none ({unknown} not known)" if was and unknown else why)
            else:                                           # a no of the market settles it, unless an earlier check had said no
                want = (False, why if was is False and (why.startswith(early) if words == PANIC else not why.startswith(late)) else words)
            assert (row[f"B.{s}.buy"], row[f"B.{s}.why"]) == want, (tr.key, s, row[f"B.{s}.why"], want)
            n += was is True
    return n


run, got = with_market({"breadth": 52.0, "breadth_refuse": True, "panic_refuse": False}, some)
assert told(got, BREADTH) >= 8 and fe.NO_MARKET not in run.notes
run, got = with_market({"breadth": 52.0, "breadth_refuse": True, "panic_refuse": True}, yes[:6] + budget[:2])       # panic is checked first
assert told(got, PANIC) >= 6
run, got = with_market({"breadth": None, "breadth_refuse": None, "panic_refuse": None}, picked[::4] + yes[:8] + budget[:2])      # not known: left out, and said
assert told(got, None, "the market state and market breadth") >= 8 and fe.NO_MARKET in run.notes
run, got = with_market({"breadth": None, "breadth_refuse": None, "panic_refuse": False}, yes[:4])
assert told(got, None, "market breadth") >= 4 and fe.NO_MARKET in run.notes
run, got = with_market({"breadth": 70.0, "breadth_refuse": False, "panic_refuse": None}, yes[:4])
assert told(got, None, "the market state") >= 4
for state in ("absent", "fails"):                           # the market family has no such function, or it fails: the same as not known
    run, got = with_market(state, yes[:4] + budget[:1])
    assert told(got, None, "the market state and market breadth") >= 4
    assert fe.NO_MARKET in run.notes and not any("could not be read" in n for n in run.notes), run.notes
assert fm.day_state is clear
ocean = replace(yes[0], seg="ocean", key="ocean")           # a dip buy passes none of Momentum's checks and is exempt from both market stops (point 5)
run, got = with_market({"breadth": 52.0, "breadth_refuse": True, "panic_refuse": True}, [ocean])
row, base = got["ocean"], rows[yes[0].key]
shaped(row)
assert all(v is None for k, v in row.items() if k.count(".") == 2) and row["M.pass"] is None and row["M.abs"] is None
assert all(row[k] == base[k] is not None for k in ("M.score", "M.ret126", "TM.dist", "F3.ash08", "LQ.ok", "AGE.ok", "H.sys", "CD.confirm"))
assert fe.OCEAN in run.notes and fe.NO_MARKET not in run.notes and fe.OCEAN not in ctx.notes

# 8. nothing raises: a stock with no prices, one with a few bars, a file with no FII day near the buy
ghost = replace(ctx.trades[0], ticker="NOPRICES.NS", key="ghost")
thin = core.Ctx({**ctx.bars, "THIN.NS": ctx.bars["TCS.NS"].loc["2025-12-20":]}, ctx.nifty, ctx.vix, ctx.trades, {}, ctx.panel)
new = replace(ctx.trades[3], ticker="THIN.NS", key="thin", seg="", not_mom=False)
row = fe.compute(thin, new)
shaped(row)
shaped(fe.compute(thin, ghost))
assert all(v is None for v in fe.compute(thin, ghost).values()) and row["M.mom"] is None and row["C.swing.score"] is None and row["P.momentum_1m"] is None
assert (row[f"B.{MOM}.buy"], row[f"B.{MOM}.why"]) == (False, "too little price history") and row["LQ.ok"] is False
assert (row["B.swing.buy"], row["B.swing.why"]) == (False, "liquidity: under 20 sessions of prices") and row["TM.swing.ok"] is None
thin.extra["entry"].update(fii=[f for f in thin.extra["entry"]["fii"] if f.trade_date.year < 2025], day=(None, None))
shaped(fe.compute(thin, ctx.trades[7]))
assert any(n.startswith("The FII file") and "31 Dec 2024" in n for n in thin.notes), thin.notes

bare = core.Ctx(ctx.bars, None, None, ctx.trades[:1])        # no Nifty at all: said, never raised
assert set(fe.compute(bare, ctx.trades[0]).values()) == {None} and "could not be set up" in bare.notes[-1]

# 9. made-up buys for every yes/no reading the test buys show one side of only
made = core.Ctx(ctx.bars, ctx.nifty, ctx.vix, ctx.trades, {}, ctx.panel)
more = []
# its own results day (point 2): two days before the day the app's list holds for TCS, four days after it, and a stock the list does not hold
row = fe.compute(made, buy("TCS.NS", "2026-07-09"))
assert row["H.own"] is False and row["H.what"] == "Quarterly results: TCS.NS on 11 Jul 2026" and row["H.sys"] is True
assert not any(row[f"B.{s}.buy"] for s in core.SEGMENTS) and row["B.intraday.why"] == "a results day within 3 days on MARS's typed list"
assert NO_RESULTS not in made.notes
more.append(row)
row = fe.compute(made, buy("TCS.NS", "2026-07-15"))
assert row["H.own"] is True and row["H.what"] == "none" and NO_RESULTS not in made.notes
more.append(row)
row = fe.compute(made, buy("ABB.NS", "2026-07-09"))
assert "ABB.NS" not in calendars.INDIA_EARNINGS_DATES_2026 and row["H.own"] is None and row["H.what"] == "none listed (results day not known)"
assert NO_RESULTS in made.notes and not any(str(row[f"B.{s}.why"]).startswith("a results day") for s in core.SEGMENTS)       # MARS lets it through
# the eight candle shapes no test buy shows, each on the day after a bar of the price history that prints it; and the pre-rise label
SHOWN = {"hammer": ("BHARTIARTL.NS", "2025-09-04"), "three_soldiers": ("LTF.NS", "2024-12-05"), "three_line_strike": ("BAJAJFINSV.NS", "2025-11-10"),
         "dragonfly_doji": ("ABB.NS", "2024-06-06"), "abandoned_baby_bear": ("BANKINDIA.NS", "2022-02-25"), "kicker_bear": ("IRCON.NS", "2024-08-06"),
         "evening_doji_star": ("BAJAJHLDNG.NS", "2026-02-13"), "marubozu": ("PAYTM.NS", "2024-02-22")}
assert set(SHOWN) == {k[3:] for k in fe.IDS if k.startswith("CD.") and KIND[k] == "yesno" and True not in {r[k] for r in rows.values()}}
for name, (ticker, on) in SHOWN.items():
    tr = buy(ticker, on)
    row = fe.compute(made, tr)
    shaped(row)
    assert row[f"CD.{name}"] is True and candles.scan_all_patterns(made.cut(ticker, tr.day), 20, 1.5)[name] is True, name
    more.append(row)
tr = buy("ABB.NS", "2020-01-13")
row = fe.compute(made, tr)
assert not any(r["PR.on"] for r in rows.values()) and row["PR.on"] is True and pre_rise.reading(made.cut("ABB.NS", tr.day))["on"] is True
more.append(row)
# prices that stopped three weeks before the buy
stale = core.Ctx({**ctx.bars, "STALE.NS": ctx.bars["TCS.NS"].loc[:"2026-02-10"]}, ctx.nifty, ctx.vix, ctx.trades, {}, ctx.panel)
tr = buy("STALE.NS", "2026-03-02")
row = fe.compute(stale, tr)
shaped(row)
age = (tr.day.date() - stale.bars["STALE.NS"].index[-1].date()).days
assert age > 7 and (row["AGE.ok"], row["AGE.days"]) == (False, float(age)) and all(r["AGE.ok"] for r in rows.values())
assert all(row[f"B.{s}.buy"] is False for s in core.SEGMENTS) and row["B.intraday.why"] == "prices older than 7 days"
more.append(row)
# Momentum's timing has no mark of its own; with marks in his settings it can say no, and the reading follows them (point 4)
tight = core.Ctx(ctx.bars, ctx.nifty, ctx.vix, ctx.trades, {"_segments": {MOM: {"breakout_threshold_pct": 0.0, "volume_confirm_ratio": 99.0}}}, ctx.panel)
assert all(rows[tr.key][f"TM.{MOM}.{x}"] is True for tr in ctx.trades if MOM in ctx.segs_for(tr) for x in ("ok", "near", "vol"))
for tr in [t for t in ctx.trades if MOM in ctx.segs_for(t)][:12]:
    row, full = fe.compute(tight, tr), ctx.cut(tr.ticker, tr.day)
    ok, diag = timing.timing_ok(full[full.index >= tr.day - core.pd.Timedelta(days=737)], tight.cfg(MOM))
    assert (row[f"TM.{MOM}.ok"], row[f"TM.{MOM}.near"], row[f"TM.{MOM}.vol"]) == (ok, diag["breakout_ok"], diag["volume_ok"]) and ok is False
    assert (row[f"B.{MOM}.buy"], row[f"B.{MOM}.why"].split(":")[0]) in ((False, "timing"), (False, "score under the floor"), (False, "too little price history"))
    more.append(row)
# every yes/no reading now shows both sides, bar those that can have no answer offline; Intraday can never be a certain yes
everything = list(rows.values()) + list(mine.values()) + list(his.values()) + more
for f in fe.FORMULAS:
    sides = {r[f.id] for r in everything} - {None}
    if f.kind != "yesno":
        continue
    if ".intraday." in f.id:
        assert sides == ({False} if f.id == "B.intraday.buy" else set()), (f.id, sides)
    else:
        assert sides == {True, False}, (f.id, sides)

for run in (ctx, own, later, thin, floors, made, stale, tight):
    assert not any("could not be read" in n for n in run.notes), run.notes       # no block fell over
print("notes:", list(dict.fromkeys(own.notes + thin.notes + [fe.NO_MARKET, fe.OCEAN])))
print(f"{len(rows)} buys in {secs:.1f} seconds")
print(f"OK {len(fe.FORMULAS)} {secs:.1f}")
