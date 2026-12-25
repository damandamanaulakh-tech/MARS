"""Checks of f_company.py. Run as a script; it ends with "OK <formulas> <seconds>"."""
import csv
import dataclasses
import functools
import importlib.util
import io
import json
import math
import re
import time
import zipfile
from datetime import date
from types import SimpleNamespace

import pandas as pd

from formula_web import core, dev, f_company as fc

t0 = time.time()
ctx = dev.ctx()
st = fc.prepare(ctx)
from trading import company_facts, macro_feeds, valuation_exit as VE  # noqa: E402  (after core.boot)
from trading.valuation import pipeline, segments as SG, snapshot as S, terms as T  # noqa: E402

kinds = {f.id: f.kind for f in fc.FORMULAS}
assert len(kinds) == len(fc.FORMULAS) and all(f.stage == "Company figures" for f in fc.FORMULAS)
assert all(f.record for f in fc.FORMULAS if f.role == "tested, not used"), "the study's result files were not read"

t1 = time.time()
got = {tr.key: fc.compute(ctx, tr) for tr in ctx.trades}
took = time.time() - t1
ok = {"yesno": lambda v: type(v) is bool, "number": lambda v: isinstance(v, float) and math.isfinite(v), "label": lambda v: isinstance(v, str) and v}
for key, row in got.items():
    assert set(row) == set(kinds), set(row) ^ set(kinds)
    assert all(v is None or ok[kinds[k]](v) for k, v in row.items()), (key, {k: v for k, v in row.items() if v is not None and not ok[kinds[k]](v)})
table = pd.DataFrame(got).T
by = {f.id: f for f in fc.FORMULAS}
VAL = ("C.val", "C.val_gap", "C.val_target", "C.val_why")
same = lambda r: json.dumps(r, sort_keys=True, default=str)                                                  # noqa: E731
for f in fc.FORMULAS:                                   # every yes/no reading shows both answers in the test buys
    assert f.kind != "yesno" or {True, False} <= set(table[f.id].dropna()), f.id


def buy(ticker, day, seg="nifty200_momentum", bars=None):
    """A made-up buy at the day's open."""
    day = pd.Timestamp(day)
    px = float((bars or ctx.bars)[ticker].Open[day])
    return dataclasses.replace(ctx.trades[0], key=f"{ticker}|{day:%Y-%m-%d} made up", ticker=ticker, seg=seg, when=day, day=day, raw_px=px, px=px, record={})


def lab(bars=None):
    """A second run for made-up cases: what it has to say stays out of the notes of the real one."""
    other = core.Ctx(bars or dict(ctx.bars), ctx.nifty, ctx.vix, ctx.trades, ctx.settings, ctx.panel)
    fc.prepare(other).frames = st.frames                # the statements on disk, not prices: read once
    return other


read0, rows0 = SG._read, company_facts._file_rows()


def parts(scale, since, filed=None):
    """The app's lists of segment profits and of stakes, every figure filed on or after `since` multiplied; `filed` = a made-up filing day for the stakes."""
    def read(path):
        rows = read0(path)
        for r in rows:
            if filed and r.get("holdco"):
                r["filed"] = filed
            for k in ("ebit_cr", "revenue_cr", "shares_held"):
                if r.get(k) and str(r.get("filed"))[:10] >= since:
                    r[k] = str(float(r[k]) * scale)
        return rows
    return read


def known(r):
    """The later of the day a filing was submitted and the date in its link, read here apart from the family's own reader."""
    m = re.search(r"_(\d{2})(\d{2})(20\d{2})\d{6}_", r["source"])
    return max(company_facts.day_of(r["submitted"]), date(int(m[3]), int(m[2]), int(m[1])))


def owned(since):
    """The ownership file with every filing that was known on or after `since` turned into another one."""
    return {s: [dict(r, fii_pct="99", dii_pct="1", promoter_pct="77", promoter_pledged="true" if r["promoter_pledged"] != "true" else "false")
                if known(r) >= since else r for r in rr] for s, rr in rows0.items()}


side = lab()

# ---- the valuation's own logic holds together
for tr in ctx.trades:
    r = got[tr.key]
    if not r["C.has"]:
        assert all(r[f.id] is None for f in fc.FORMULAS if "valuation" in f.source and f.id not in ("C.has", "C.val_target", "C.val_why")) and r["C.val_target"] is False
    if r["C.val_target"]:
        assert tr.seg != "intraday" and r["C.val"] in VE.JUDGED and r["C.val_gap"] < (1 / VE.VALUATION_EXIT_MARGIN - 1) * 100 + 3, (tr.key, r)
    if r["C.val"] == "attractive":
        assert r["C.val_gap"] <= -10
    assert tr.seg != "intraday" or r["C.val_target"] is False
unnamed = [t for t in ctx.trades if not t.seg]          # no segment on file: it may have been an Intraday buy, which gets no valuation target
assert unnamed and not any(got[t.key]["C.val_target"] is True for t in unnamed)
maybe = [t for t in unnamed if got[t.key]["C.val_why"] == fc.UNNAMED]
assert maybe and all(got[t.key]["C.val_target"] is None for t in maybe) and any(got[t.key]["C.val_target"] is False for t in unnamed)
assert fc.compute(side, dataclasses.replace(maybe[0], seg="swing"))["C.val_target"] is True                  # the same buy with its segment told
assert fc.compute(side, dataclasses.replace(maybe[0], seg="intraday"))["C.val_target"] is False
assert fc.compute(side, dataclasses.replace(next(t for t in unnamed if got[t.key]["C.val_target"] is False), seg="swing"))["C.val_target"] is False

# ---- no look-ahead: bars of the buy day and after three times as high, and every segment profit, stake and ownership
# filing that came on the buy day or after changed, change nothing
def again(tr, since):
    later = lambda d: d.mul(pd.Series(1.0, index=d.index).where(d.index < since, 3.0), axis=0)               # noqa: E731
    other = lab({t: later(d) for t, d in ctx.bars.items()})
    other.nifty, other.vix = later(ctx.nifty), later(ctx.vix)
    with fc._swap(SG, "_read", parts(1.3, since.date().isoformat())), fc._swap(company_facts, "_file_rows", lambda: owned(since.date())):
        return same(fc.compute(other, tr))


replayed = [tr for tr in ctx.trades[::len(ctx.trades) // 25][:25]]
for tr in replayed:
    assert again(tr, tr.day) == json.dumps(got[tr.key], sort_keys=True, default=str), tr.key
tr = next(t for t in replayed if got[t.key]["C.pe"] and got[t.key]["C.val_gap"])                             # and the check can see: the session before does count
assert again(tr, ctx.cut(tr.ticker, tr.day).index[-1]) != json.dumps(got[tr.key], sort_keys=True, default=str)

# a company valued by its parts: the parts filed after the buy are not read, and then there is no valuation at all
assert all(r["filed"] == "2026-04-24" for r in read0(SG.SEGMENT_CSV) if r["symbol"] == "RELIANCE") and all(r["filed"] > "2026-10" for r in read0(SG.HOLDCO_CSV))
early, after, hold = buy("RELIANCE.NS", "2026-03-10"), buy("RELIANCE.NS", "2026-05-05"), buy("BAJAJHLDNG.NS", "2026-05-05")
for tr in (early, hold):
    r = fc.compute(side, tr)
    assert all(r[k] is None for k in VAL) and r["C.pe"] is not None and again(tr, tr.day) == same(r), tr.key
assert fc.compute(side, dataclasses.replace(early, seg="intraday"))["C.val_target"] is False                 # that "no" needs no valuation
r = fc.compute(side, after)                             # filed before the buy: read, and the check can see it
assert r["C.val"] is not None and again(after, after.day) == same(r)
with fc._swap(SG, "_read", parts(1.3, "2026-01-01")):
    assert fc.compute(side, after)["C.val_gap"] != r["C.val_gap"]
with fc._swap(SG, "_read", parts(1.0, "2026-01-01", filed="2026-01-05")):                                    # made up: the stakes as if filed in January
    r = fc.compute(side, hold)
with fc._swap(SG, "_read", parts(1.3, "2026-01-01", filed="2026-01-05")):
    assert r["C.val"] is not None and fc.compute(side, hold)["C.val_gap"] != r["C.val_gap"]
assert SG._read is read0

# an ownership filing revised later counts from its revision: before that MARS held another version
assert all(fc._told(r) == known(r) for rr in rows0.values() for r in rr)
revised = [t for t in ctx.trades if any(company_facts.day_of(r["submitted"]) < t.day.date() <= known(r) for r in rows0.get(t.ticker[:-3], []))]
assert revised and sum((known(r) - company_facts.day_of(r["submitted"])).days > 1 for rr in rows0.values() for r in rr) == 16
for tr in revised + [t for t in ctx.trades if got[t.key]["C.own_fii"] is not None][:3]:
    assert again(tr, tr.day) == same(got[tr.key]), tr.key
tr = next(t for t in ctx.trades if got[t.key]["C.own_fii"] is not None)
with fc._swap(company_facts, "_file_rows", lambda: owned(date.min)):                                         # and the check can see
    assert fc.compute(side, tr)["C.own_fii"] == 99.0 != got[tr.key]["C.own_fii"]

# ---- hand checks against the app's own functions on ctx.cut
checked = 0
for tr in ctx.trades:                                   # 1: the terms, straight from the snapshot of the session before
    r, bars, sym = got[tr.key], ctx.cut(tr.ticker, tr.day), tr.ticker[:-3]
    if r["C.pe"] is None or fc._basis(ctx, st, tr.ticker, tr) != 1:
        continue
    px, iso = float(bars.Close.iloc[-1]), bars.index[-1].date().isoformat()
    snap = S.snapshot(sym, asof=iso, price=px, result_dates={sym: st.rd[sym]})
    assert snap["publication_date"] <= iso and f"{pd.Timestamp(snap['period_end']):%d %b %Y}" == r["C.year_end"]
    assert math.isclose(r["C.pe"], T.compute("P/E (trailing, forward)", snap, price=px)) and math.isclose(r["C.roe"], 100 * T.compute("ROE", snap, price=px))
    assert math.isclose(r["C.graham"], px / T.compute("Graham number", snap, price=px))
    checked += 1
assert checked > 60, checked

spec = importlib.util.spec_from_file_location("study_again", st.root / fc.STUDY / "run.py")     # 2: the study's flags, its program loaded afresh
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)
for tr in ctx.trades[::9]:
    bars = ctx.cut(tr.ticker, tr.day)
    f = run.flag(pd.DataFrame({"ticker": [tr.ticker], "day": [bars.index[-1]]}), {tr.ticker: bars.Close}, st.count).iloc[0]
    for k, col in (("C.r_pe", "E_C01"), ("C.r_z", "E_C03"), ("C.r_div", "E_C05")):
        blank = pd.isna(f[col]) or k == "C.r_div" and not run.SH.load_corporate_actions(tr.ticker)
        assert got[tr.key][k] == (None if blank else bool(f[col])), (tr.key, k)
    def on_list(x):                                       # the later of the day it was submitted and the date in its link
        m_, day_ = fc.LINK_DAY.search(str(x.get("xbrl") or "")), pd.to_datetime(x["submissionDate"], format="%d-%b-%Y")
        return max(day_, pd.Timestamp(f"{m_[3]}-{m_[2]}-{m_[1]}")) if m_ else day_
    filed = [x for x in json.loads((st.root / "data/shareholding" / f"{tr.ticker[:-3]}.json").read_text())
             if on_list(x) <= bars.index[-1]] if got[tr.key]["C.r_free"] is not None else []
    if filed:                                           # 3: the share outside the promoters, from NSE's list itself
        newest = max(filed, key=lambda x: pd.to_datetime(x["date"], format="%d-%b-%Y"))
        assert math.isclose(got[tr.key]["C.r_free"], 100 - float(newest["pr_and_prgrp"])), tr.key

spec = importlib.util.spec_from_file_location("option_card_file", st.root / "web/option_card.py")     # 4: the page's own two functions (the file, not the web package)
card = importlib.util.module_from_spec(spec)
spec.loader.exec_module(card)
assert (card.YEAR, card.NEED, card.OLD) == (fc.IV_YEAR, fc.IV_NEED, fc.IV_OLD)
seen = 0
for tr in ctx.trades[::7]:
    past = sorted((d, v) for d, v in card._seed(tr.ticker[:-3]).items() if d < tr.day.date().isoformat())
    if past and got[tr.key]["C.iv"] is not None:
        ranked = card.rank(past[-1][1], [v for _d, v in past[:-1]])
        assert math.isclose(got[tr.key]["C.iv"], 100 * past[-1][1]) and got[tr.key]["C.iv_rank"] == (ranked and ranked["below"]), tr.key
        seen += 1
assert seen >= 10, seen

seen = 0
for tr in ctx.trades:                                   # 5: the ownership filing, newest told before the buy
    rows = company_facts.quarters(tr.ticker, fit=lambda r: known(r) < tr.day.date())
    assert (got[tr.key]["C.own_fii"] is None) == (not rows)
    if rows:
        assert got[tr.key]["C.own_fii"] == float(rows[0]["fii_pct"]) and company_facts.day_of(rows[0]["submitted"]) < tr.day.date()
        seen += 1
assert seen >= 20, seen

tr = ctx.trades[-1]                                     # 6: the peer table of the last buy day, every company read afresh
iso = ctx.cut(tr.ticker, tr.day).index[-1].date().isoformat()
mine = fc._peers(ctx, st, tr.day, iso)
with fc._swap(S, "snapshot", functools.partial(S.snapshot, asof=iso, result_dates=st.rd)):
    fresh = pipeline.peer_rows_from_base(pipeline.peer_base(st.price, st.sector_map, st.names), st.price, lambda t, since: fc._split_since(st, t, since, iso))
assert S.snapshot.__module__ == "trading.valuation.snapshot" and json.dumps(fresh, sort_keys=True) == json.dumps(mine, sort_keys=True)
assert sum(len(v) for v in mine.values()) > 150

for tr in ctx.trades:                                   # 8: the engine's own rule for a new buy, on the base the reading shows
    r, bars = got[tr.key], ctx.cut(tr.ticker, tr.day)
    if r["C.val_gap"] is not None and r["C.val"] in VE.JUDGED and tr.seg != "intraday":
        px = float(bars.Close.iloc[-1])
        record = {"asof": bars.index[-1].date().isoformat(), "verdict": r["C.val"], "range_status": "OK", "base_target": px / (1 + r["C.val_gap"] / 100)}
        yes = VE.target_from_record(record, tr.px, tr.day.date())[0] is not None
        assert (None if yes and not tr.seg else yes) is r["C.val_target"], tr.key

# 7: a split or bonus the app's list does not hold (it was read in August 2026) is seen from the prices
quiet = next(t for t in ctx.trades if not fc._acts(st, t.ticker) and got[t.key]["C.val_target"] and got[t.key]["C.r_z"] is not None)
r, half = got[quiet.key], lab({**ctx.bars, quiet.ticker: ctx.bars[quiet.ticker] / 2})                        # every candle restated 1:2, as Upstox does after a bonus
assert fc._shares(ctx, st, quiet.ticker, quiet) == (1, 1) and r["C.pe"] and r["C.pb"] and r["C.graham"] and r["C.val"]
late = fc.compute(half, dataclasses.replace(quiet, raw_px=quiet.raw_px / 2, px=quiet.px / 2))                # bought after it: the fill is on the new basis
assert all(late[k] is None for k in ("C.pe", "C.pb", "C.ey", "C.graham", "C.val", "C.val_gap")), late        # the old code halved P/E and P/B and kept the target
assert late["C.val_target"] is False and late["C.val_why"] == fc._why("share_action_after") and any("restated since July 2026" in n for n in half.notes)
assert all(late[k] == r[k] for k in ("C.roe", "C.de", "C.year_end", "C.r_pe", "C.r_z", "C.r_div", "C.r_free"))   # no price of a share in them, or the study's own basis
sold = dataclasses.replace(quiet, px=quiet.px / 2)      # bought before it: booked on the old basis, and MARS judged on the old figures
assert same(fc.compute(half, sold)) == same(r) and fc._shares(half, half.extra["company"], quiet.ticker, sold) == (2, 1)
assert fc._shares(ctx, st, quiet.ticker, dataclasses.replace(quiet, raw_px=quiet.px * 2))[1] == .5           # a fill off by a ratio the candles do not show: not explained
assert by["C.pe"].exact != by["C.roe"].exact and "July 2026 copy" in by["C.pe"].exact and "July 2026 copy" in by["C.val"].exact

# 9: a stock outside the July 2026 copy, bought after August 2026, cannot be checked for a later split: said; and it has no line of dividends
days = pd.bdate_range("2026-07-20", "2026-09-15")
far = lab({**ctx.bars, "MADEUP.NS": pd.concat([ctx.bars["TCS.NS"], pd.DataFrame([ctx.bars["TCS.NS"].iloc[-1]] * len(days), index=days)])})
r = fc.compute(far, buy("MADEUP.NS", "2026-09-10", bars=far.bars))
assert r["C.r_div"] is None and r["C.has"] is False and r["C.val_target"] is False, r                         # the old code said "no steady dividends"
assert any("outside that copy" in n for n in far.notes) and not any("outside that copy" in n for n in ctx.notes + side.notes)
part, name = fc.OLD_PRICES[1]                           # a stock outside the 191 of the studies is checked against the app's wider copy
wide = pd.read_csv(io.BytesIO(zipfile.ZipFile(st.root / part).read(name.format("SWIGGY.NS"))), index_col=0, parse_dates=True)
assert "SWIGGY.NS" not in ctx.bars and fc._old_closes(str(st.root), "MADEUP.NS") is None
for ratio in (1, 2):
    out = lab({**ctx.bars, "SWIGGY.NS": wide / ratio})
    assert fc._shares(out, out.extra["company"], "SWIGGY.NS") == (ratio, ratio) == fc._shares(out, out.extra["company"], "SWIGGY.NS", day=wide.index[-3])
nameless = [t for t in ctx.trades if not run.SH.load_corporate_actions(t.ticker)]
assert nameless and all(got[t.key]["C.r_div"] is None for t in nameless) and any("list of dividends" in n for n in ctx.notes)

# 9b: a filing revised later counts from its revision in the older list too (Dr Reddy's June form of its March filing is not shown in April)
r = fc.compute(side, buy("DRREDDY.NS", "2026-04-24"))
assert r["C.own_prom"] is not None and not math.isclose(r["C.own_prom"], 26.63) and r["C.own_fii"] is None, r["C.own_prom"]
assert by["C.r_free"].exact.startswith("approx") and "4 August 2026" in by["C.own_prom"].exact and "last four quarters" in by["C.pe"].exact and "last four quarters" in by["C.ey"].exact
by_day = [x for x in st.study.outside("ADANIPOWER.NS") if x[0] <= pd.Timestamp("2024-10-01")]        # its December 2023 filing was revised on 5 Sept 2024, after June 2024's was out
assert math.isclose(by_day[-1][1], 100 - 72.71) and [d for d, _ in by_day] == sorted(d for d, _ in by_day)
# 9c: the yield of the pack ends on 8 June 2026: a lender bought in July has no valuation, a maker of medicines does; in May both do
assert fc.YIELD_OLD == __import__("trading.valuation_context", fromlist=["x"]).YIELD_MAX_AGE_DAYS and st.bond.index[-1] == pd.Timestamp("2026-06-08")
lender, other = (fc.compute(side, buy(n, "2026-07-14")) for n in ("BAJFINANCE.NS", "SUNPHARMA.NS"))
assert all(lender[k] is None for k in ("C.val", "C.val_gap", "C.val_target", "C.val_why")) and lender["C.pe"] and other["C.val"] and any("10-year yield of the pack ends" in n for n in side.notes)
assert fc.compute(side, buy("BAJFINANCE.NS", "2026-05-20"))["C.val"]
power = [fc.compute(side, buy("POWERGRID.NS", d))["C.val"] for d in ("2026-05-20", "2026-07-14")]            # a power company is valued on its book too, and the note says so
assert power[0] and power[1] is None and any("power companies" in n for n in side.notes) and all("power companies" in by_id.exact for by_id in fc.FORMULAS if by_id.id == "C.val")
assert next(f for f in fc.FORMULAS if f.id == "C.peg").exact == fc.EARN
# 9e: a buy after mid-October 2026 is told that ownership and quarterly profit are June's
for iso, told in (("2026-10-14", False), ("2026-11-10", True)):
    fc._owners(side, st, SimpleNamespace(ticker="TCS.NS", day=pd.Timestamp(iso)), SimpleNamespace(iso=iso))
    assert any("can be a quarter old" in n for n in side.notes) is told, iso
# 9d: a lender's own filed net worth counts only once it was filed
from trading.valuation import filings as FL  # noqa: E402
real, tr = FL.rows, buy("PFC.NS", "2026-05-29")
late_rows = [{**r, "filed": "2026-08-21", "net_worth_cr": str(float(r["net_worth_cr"]) * 1.3)} if r["symbol"] == "PFC" else r for r in real()]
base = fc.compute(side, tr)
side.extra["company"].base.clear(); side.extra["company"].peer_day = None                    # noqa: E702
with fc._swap(FL, "rows", lambda path=None: late_rows):
    moved = fc.compute(side, tr)
side.extra["company"].base.clear(); side.extra["company"].peer_day = None                    # noqa: E702
assert same(moved) == same(base) and FL.rows is real and any(r["filed"] == "2026-08-21" for r in late_rows)

# 10: a block that fails leaves its readings empty, says so, and puts back what it had swapped in the app
tr = next(t for t in ctx.trades if got[t.key]["C.val_target"] and got[t.key]["C.own_fii"] is not None)
kept = lambda: (S.snapshot, SG._read, company_facts.quarters, pipeline.statement_symbols, json.dumps(st.ca._SHARE_LOG, sort_keys=True, default=str))   # noqa: E731
was = kept()


def boom(*a, **k):
    raise RuntimeError("made-up failure")


for mod, name in ((pipeline, "peer_base"), (pipeline, "evaluate"), (VE, "share_basis"), (macro_feeds, "inst_holding"), (company_facts, "one_a_quarter")):
    with fc._swap(mod, name, boom):
        r = fc.compute(side, tr)
    assert kept() == was and r["C.pe"] == got[tr.key]["C.pe"] and r["C.iv"] == got[tr.key]["C.iv"], name
    assert name == "inst_holding" or (all(r[k] is None for k in VAL) if name != "one_a_quarter" else r["C.own_fii"] is None), (name, r)
assert sum("made-up failure" in n for n in side.notes) >= 2 and same(fc.compute(side, tr)) == same(got[tr.key])

# 11: a company that reports in dollars is read in rupees (Infosys), one on the same list that reports in rupees is left as it is (Wipro)
for name, dollars in (("INFY", True), ("WIPRO", False)):
    tr = buy(name + ".NS", "2026-03-10")
    r, bars = fc.compute(side, tr), ctx.cut(tr.ticker, tr.day)
    px, iso = float(bars.Close.iloc[-1]), bars.index[-1].date().isoformat()
    snap = S.snapshot(name, asof=iso, price=px, result_dates={name: st.rd[name]})
    assert name in S.USD_SUSPECTS and snap["currency_check"]["signature"] is dollars and ("converted" in str(snap["currency"])) is dollars
    assert math.isclose(r["C.pe"], T.compute("P/E (trailing, forward)", snap, price=px)) and 8 < r["C.pe"] < 40 and 1 < r["C.pb"] < 15, (name, r["C.pe"], r["C.pb"])

# 12: what the longer tests are said to have found, against their own files
study = {r["rule"] + r["half"]: r for r in csv.DictReader(open(st.root / fc.STUDY / "result.csv"))}
for k, rule in (("C.r_pe", "C01"), ("C.pe", "C02"), ("C.r_z", "C03"), ("C.altman", "C03"), ("C.r_div", "C05"), ("C.r_free", "C06")):
    assert f"({int(study[rule + 'first']['kept']):,} buys in the first half, {int(study[rule + 'second']['kept']):,} in the second)" in by[k].record, k
assert "(68 buys in the first half, 33 in the second)" in by["C.r_div"].record
paper = (st.root / "docs/VALUATION_EXIT_2026-10-21.md").read_text()
assert "| A1 | judged valuation base at entry, fixed | +8.95% | +5.63% |" in paper and "on the Rs 5 Cr book over 2.5 years" in paper
assert all(x in by["C.val_target"].record for x in ("+5.46%", "+5.63%", "+5.68%", "Rs 5 crore book", "re-marking", "not a trade"))
assert all(by[k].exact.startswith("approx") and "link" in by[k].exact for k in ("C.own_prom", "C.own_fii", "C.own_dii", "C.own_pledge"))
assert all("60 days" in by[k].exact and "results day" in by[k].exact for k in ("C.r_pe", "C.r_z"))

print((table.isna().mean() * 100).round(0).astype(int).rename("% empty").to_string())
print("\n".join(ctx.notes))
print(f"{len(ctx.trades)} buys in {took:.1f} s; with stored statements {int(table['C.has'].sum())}; valuation target for {int((table['C.val_target'] == True).sum())}")   # noqa: E712
assert took < 60
print("OK", len(fc.FORMULAS), round(time.time() - t0, 1))
