"""Checks of f_triggers on the 159 made-up buys (offline). Run as a script; it ends with "OK <formulas> <seconds>"."""
from __future__ import annotations

import csv
import dataclasses
import time

import numpy as np
import pandas as pd

from formula_web import core, dev, prices

ctx = dev.ctx()
from formula_web import f_triggers as ft                                                                # noqa: E402
from trading import danger, external_panels as ep, lens_v2, quality, register_v4 as rv, sizing, stock_profile as sp  # noqa: E402
from trading import targets, triggers as T                                                              # noqa: E402
from trading.calendars import is_trading_day                                                            # noqa: E402
from trading.strategies.nifty200_momentum import momentum_score                                         # noqa: E402

KIND = {"yesno": bool, "number": float, "label": str}
near = lambda a, b: a is not None and abs(a - b) < 1e-9                                                 # noqa: E731
BY = {f.id: f for f in ft.FORMULAS}
SMAP = ep._sector_map()
# made-up buys, found by a search of the test prices, on which a reading the 159 buys never show as "yes" says yes
RARE = {("M&MFIN.NS", "2020-03-24"): ("T.T12W_0091", "D.T12W_0091", "G.sector_rout"),
        ("DIVISLAB.NS", "2020-03-13"): ("T.T12W_0089", "D.T12W_0089", "T.T12W_0096", "D.T12W_0096", "T.GATE_COLLAPSE_BLOCK_01"),
        ("INDUSINDBK.NS", "2020-03-13"): ("R.E-01",), ("CUMMINSIND.NS", "2020-06-24"): ("T.T12W_0079", "D.T12W_0079", "R.E-04"),
        ("BHEL.NS", "2021-08-23"): ("T.T12W_0093", "D.T12W_0093"), ("TIINDIA.NS", "2020-03-19"): ("T.T12W_0005",),
        ("CGCL.NS", "2021-02-10"): ("T.T12W_0085", "D.T12W_0085"), ("HONAUT.NS", "2020-03-20"): ("R.E-02",), ("ACC.NS", "2022-09-05"): ("T.T12W_0111",),
        ("ESCORTS.NS", "2019-12-04"): ("T.T12W_0112",), ("SOLARINDS.NS", "2026-03-04"): ("T.T12W_0056",)}
# yes/no readings that are blank by design offline (no old headlines, option chains or earnings dates; two gates MARS has no formula for)
BLANK = {"T." + k for k, v in ft.HOW.items() if v.startswith("blank offline")} | {"T." + g for g, (good, _) in ft.GATE.items() if not good}


def made(tk: str, day, run=None) -> core.Trade:
    """A made-up buy of Rs 1.5 lakh of `tk` at the open of `day`."""
    day, bars = pd.Timestamp(day), (run or ctx).bars[tk]
    px = float(bars["Open"].get(day, bars["Close"].loc[:day].iloc[-1]))
    return dataclasses.replace(ctx.trades[0], key=f"{tk}|{day:%Y-%m-%d} made up", ticker=tk, seg="nifty200_momentum", day=day,
                               when=day + pd.Timedelta(hours=9, minutes=22), raw_px=px, px=px, qty=150000 / px, ticket=150000.0)


def tampered(day) -> core.Ctx:
    """The same run with every price from `day` on three times as high: no reading before the buy may notice."""
    def up(x):
        x = x.copy()
        x.loc[x.index >= day] *= 3
        return x
    return core.Ctx({t: up(d) for t, d in ctx.bars.items()}, up(ctx.nifty), None if ctx.vix is None else up(ctx.vix), ctx.trades, ctx.settings, panel=ctx.panel)


def hand(tr, got) -> int:
    """Readings against direct calls of the app's functions on the bars before the buy. Returns how many were made."""
    d, long, nifty = ctx.cut(tr.ticker, tr.day, 420), ctx.cut(tr.ticker, tr.day, 2600), ctx.cut("^NSEI", tr.day)["Close"]
    c, prev = d["Close"], d.index[-1]
    hits = T.evaluate(d)                                                # no panel: the 79 price triggers alone
    assert all(got["T." + t.id] == hits[t.id] for t in T.COMPUTABLE), tr.key
    assert all(got["T.score." + key] == T.side_scores(hits).get(side) for side, (key, _, _) in ft.SCORE.items()), tr.key
    assert set(danger.evaluate_stock(d)) == {t for t, v in danger.VERIFIED.items() if not v["needs_panels"] and got["D." + t]}, tr.key
    fired, alone = sum(bool(got["D." + t]) for t in danger.VERIFIED), sum(v == SMAP.get(tr.ticker) for v in SMAP.values() if v) < 2
    unread = [t for t in danger.VERIFIED if got["D." + t] is None and not (alone and t == "T12W_0094")]
    assert got["D.count"] == (None if unread else fired) and (got["D.action"] is None) == bool(unread and fired < 2), tr.key
    assert got["D.action"] in (None, ("nothing", "tighten the stop", "sell half")[min(fired, 2)]), tr.key
    # wording and units, worked out here and not by the app's function
    assert near(got["R.B-03"], 100 * (c.iloc[-1] / c.iloc[-21] - 1)) and got["R.H-14"] == bool(c.iloc[-1] > c.iloc[-100:].mean()), tr.key
    assert abs(got["L.breakeven"] - 100 / (1 + got["L.payoff"])) < 0.5 and (got["R.H-16"] is None or 0 <= got["R.H-16"] <= 1), tr.key      # the app rounds both
    if got["R.H-22"] is not None:                                       # the month of the last session, every year read, the unfinished month too
        m = long["Close"].resample("ME").last().pct_change().dropna()
        assert near(got["R.H-22"], 100 * m[m.index.month == m.index[-1].month].mean()), tr.key
    n = 8
    m = momentum_score(c)
    if m is not None:
        score = quality.blend_scores(m, quality.quality_score(c, d["Volume"]), 0.35)
        assert near(got["L.edge"], round(100 * sizing.edge_estimate(score, c, ic=0.05, floor=62.0)[0], 2)), tr.key
        n += 1
    assert near(got["L.vol"], round(100 * sizing.annual_vol(c), 1)) and got["L.payoff"] == lens_v2.convexity(d, 0.05)["payoff_R"], tr.key
    assert got["S.shape"] == (sp.shape(ctx.cut(tr.ticker, tr.day, 1500)) or {}).get("label"), tr.key
    assert near(got["K.atr"], 100 * targets.atr(ctx.cut(tr.ticker, tr.day, 520)) / c.iloc[-1]), tr.key
    reg = rv.stock_view(long, "", bench_close=nifty)
    assert got["R.X-04"] == reg["X-04"].value and got["R.B-03"] == reg["B-03"].value and got["R.H-14"] == (reg["H-14"].state == "FIRED"), tr.key
    n += 5
    if got["C.stock"] is not None:                                      # 21 sessions of the app's calendar back (a special Sunday session is none)
        a, b = (x[[is_trading_day(day.date()) for day in x.index]] for x in (c, nifty.tail(60)))
        assert near(got["C.stock"], 100 * (a.iloc[-1] / a.iloc[-22] - 1)) and near(got["C.nifty"], 100 * (b.iloc[-1] / b.iloc[-22] - 1)), tr.key
        n += 1
    broke = c.iloc[-1] <= d["Low"].iloc[-21:-1].min()
    if got["T.T12W_0095"] is not None:                                  # Nifty under its 20-day average and the stock at or under its 20-day low
        assert nifty.index[-1] == prev and got["T.T12W_0095"] == bool(nifty.iloc[-1] < nifty.iloc[-20:].mean() and broke), tr.key
        n += 1
    if got["T.T12W_0094"] is not None:                                  # 30% of its sector's stocks at a 20-day closing low, the stock itself not
        smap, pool = ep._sector_map(), ctx.pool(tr.day, 420)
        peers = [p for p in pool if p != tr.ticker and smap.get(p) == smap[tr.ticker] and pool[p].index[-1] == prev and len(pool[p]) >= ep.LIVE_MIN_BARS]
        low = sum(pool[p]["Close"].iloc[-1] <= pool[p]["Close"].iloc[-21:-1].min() for p in peers)
        assert got["T.T12W_0094"] == bool(low / len(peers) >= 0.30 and not broke) and got["D.T12W_0094"] == got["T.T12W_0094"], tr.key
        n += 1
    if got["T.T12W_0100"] is not None:                                  # price down and open interest up over 5 sessions, from the app's file
        oi = ep._load_fo_oi()[ep._base_symbol(tr.ticker)]["fut_oi"].loc[:prev]
        assert oi.index[-1] == prev and got["T.T12W_0100"] == bool(c.iloc[-1] < c.iloc[-6] and oi.iloc[-1] > oi.iloc[-6]), tr.key
        n += 1
    return n


def thin_check(tr) -> None:
    """A stock with 40 sessions of prices: blanks, never a "no" that nothing was read for, and no failure."""
    at = ctx.bars[tr.ticker].index.searchsorted(tr.day)
    run = core.Ctx({**ctx.bars, tr.ticker: ctx.bars[tr.ticker].iloc[at - 40:]}, ctx.nifty, ctx.vix, ctx.trades, ctx.settings, panel=ctx.panel)
    got = ft.compute(run, tr)
    blank = [f.id for f in ft.FORMULAS if f.id[0] in "TDL" and f.id[2:] not in ("T12W_0100", "T12W_0101", "T12W_0111", "T12W_0112")]
    assert all(got[k] is None for k in blank) and got["K.atr"] is not None and got["R.B-03"] is not None and not run.notes, run.notes
    run = core.Ctx({**ctx.bars, tr.ticker: ctx.bars[tr.ticker].iloc[at - 1:]}, ctx.nifty, ctx.vix, ctx.trades, ctx.settings, panel=ctx.panel)
    assert set(ft.compute(run, tr).values()) == {None} and len(run.notes) == 1


def panel_check(tr) -> None:
    """The day's price panel is the one the app's own shaping gives for the same stocks, and it ends on the session before the buy."""
    pool = ctx.pool(tr.day, 420)
    wide = pd.concat({"close": pd.DataFrame({t: d["Close"] for t, d in pool.items()}), "volume": pd.DataFrame({t: d["Volume"] for t, d in pool.items()})},
                     axis=1).sort_index()                               # the frame external_panels._stored_closes hands to _frames
    have = wide["close"].notna()
    days = wide.index[have.sum(axis=1) * 2 >= have.cummax().sum(axis=1)]
    app, ps = ep._frames(wide, days, days[-1]), ft._panel(ctx, ctx.extra[ft.NAME], tr.day)
    assert set(app) == set(ps.panel) and all(app[t].equals(ps.panel[t]) for t in app)
    assert ps.close.index[-1] == ctx.cut(tr.ticker, tr.day).index[-1] < tr.day


def delivery_check(tr) -> list:
    """NSE's delivery files are not part of the offline data: made-up series check the path (a yes, a no, and one as drawn), and that
    later days do not count."""
    days, out = ctx.bars[tr.ticker].index, []
    at = days.searchsorted(tr.day)
    pct = pd.Series(np.random.default_rng(3).uniform(10, 80, 160), index=days[at - 150:at + 10])
    run = core.Ctx(ctx.bars, ctx.nifty, ctx.vix, ctx.trades, ctx.settings, panel=ctx.panel, extra={"delivery": pd.DataFrame({tr.ticker: pct})})
    for last in (None, 99.0, 1.0):                                      # the last day read: as drawn, the highest of its 120, the lowest
        if last:                                                        # the series the family handed the panel, changed in place
            pct = pct.copy()
            pct.iloc[149] = last
            run.extra[ft.NAME]["delivery"][ep._base_symbol(tr.ticker)] = pct / 100
        seen = pct.iloc[:150].to_numpy()[-120:] / 100
        out.append(ft.compute(run, tr))
        assert out[-1]["T.T12W_0060"] == bool(seen[-1] >= np.percentile(seen, T._ext_const("delivery_pctile"))), tr.key
        assert last is None or out[-1]["T.T12W_0060"] is (last > 50), tr.key
    assert ft.compute(ctx, tr)["T.T12W_0060"] is None
    return out


def labels_check() -> None:
    """What MARS does with a reading, its test record and its units, against the app's own files (not against this family's code)."""
    assert all(f.role == ("sells" if f.id.startswith("D.") else "shown only") for f in ft.FORMULAS)       # the danger alarms move stops and sell
    ext = {r["trigger_id"]: r for r in csv.DictReader(open(core.root() / "research" / "bt_calibration_external" / "run_2026-08-13"
                                                           / "external_trigger_calibration.csv"))}
    short = {t for t, r in ext.items() if (r["first_eval"], r["last_eval"]) != ("2015-09-18", "2026-06-17")}
    assert short == {"T12W_0060", "T12W_0100", "T12W_0101", "T12W_0111", "T12W_0112"}, short
    for t, r in ext.items():                                            # a trigger tested on a part of the 12 years says which part
        rec, part = BY["T." + t].record, f"{pd.Timestamp(r['first_eval']):%B %Y} to {pd.Timestamp(r['last_eval']):%B %Y} only"
        assert rec.startswith(part) and "12 years" not in rec if t in short else rec.startswith("12 years, 191 stocks"), rec
    size = {"main +/-10%": {"COLLAPSE": "a fall of 20% in 20", "FALL": "a fall of 10% in 20"},
            "strict +/-15%": {"COLLAPSE": "a fall deeper than 20% in 20", "FALL": "a fall of 15% in 20"}}        # scripts/bt_calibration_v1.py, danger.py
    for t, v in danger.VERIFIED.items():
        rec = BY["D." + t].record
        assert size[v["labels"]][v["side"]] in rec and "held up at the" not in rec and f"came {v['lift']:.2f} times" in rec, rec
        assert f"fall began {v['lead']:g} session" in rec and ("stricter test:" in rec) == v["labels"].startswith("strict"), rec
    assert "a fall of 20% in 20" in BY["T.T12W_0095"].record            # the same test of the same trigger: the same size of fall
    assert all("0 to 1" in BY["R." + r].rule for r in ("H-16", "H-17")) and "unfinished" in BY["R.H-22"].rule
    assert all(BY["R." + r].exact.startswith("approx") for r in ("H-21", "H-22")) and BY["R.X-04"].exact == "exact"
    assert all("Rs 5 crore" in BY[k].exact for k in ("L.edge", "L.kelly", "K.of_day"))
    odd = [f.name for f in ft.FORMULAS if f.id.startswith("R.") and any(w in f.name for w in (
        "ROC", "BAB", "Amihud", "Jensen", "CAGR", "RVOL", "Chaikin", "Idiosyncratic", "DMA", "Supertrend", "Cross Sectional", "Residual"))]
    assert not odd and len({f.name for f in ft.FORMULAS}) == len(ft.FORMULAS), odd
    assert all("not counted" in BY[k].exact for k in ("T.stage", "T.stage_warn")) and all("blank when" in BY[k].exact for k in ("D.count", "D.action"))


def window_check(rows) -> None:
    """Prices cut as a real run fetches them (prices.window: the longer stretch for a traded stock, the shorter for a stock that only
    stands for the market). A buy with its 2,600 sessions reads everything as on the full prices. A traded stock that got the shorter
    stretch (about 1,560 sessions, all that every stock got until 24 Dec 2026) differs only in the two readings of the whole history, and
    those two are blank, with one note: not numbers the register page would not show."""
    long, short = (pd.Timestamp(d) for d in prices.window(ctx.trades))
    old = [i for i, tr in enumerate(ctx.trades) if ctx.bars[tr.ticker].index[0] < long and rows[i]["R.H-22"] is not None]
    a, b = old[0], next(i for i in old if ctx.trades[i].ticker != ctx.trades[old[0]].ticker)
    traded = {tr.ticker for tr in ctx.trades} - {ctx.trades[b].ticker}
    run = core.Ctx({t: d[d.index >= (long if t in traded else short)] for t, d in ctx.bars.items()}, ctx.nifty[ctx.nifty.index >= long], ctx.vix,
                   ctx.trades, ctx.settings, panel=ctx.panel)
    for i, bars in ((a, 2600), (b, 0)):
        tr, got = ctx.trades[i], ft.compute(run, ctx.trades[i])
        odd, n = {k for k in got if got[k] != rows[i][k]}, len(run.cut(tr.ticker, tr.day))
        if n >= 2600:
            assert bars and not odd and not any("H-21" in x for x in run.notes), (tr.key, odd)
        else:
            assert (bars or n < 1700) and odd == {k for k in ("R.H-21", "R.H-22") if rows[i][k] is not None}, (tr.key, n, odd)
            assert got["R.H-21"] is None and got["R.H-22"] is None and sum("H-21" in x for x in run.notes) == 1, (tr.key, run.notes)
    # a stock listed well after the run's first day keeps both: its whole history is read, as the register page would
    start = min(d.index[0] for d in ctx.bars.values())
    assert sum("H-21" in x for x in run.notes) == 1                     # the second buy was of the kind that is cut
    young = next(t for t in sorted(ctx.bars) if ctx.bars[t].index[0] > start + pd.Timedelta(days=400) and 1700 <= len(ctx.cut(t, "2026-03-04")) < 2600)
    tr = made(young, "2026-03-04")
    reg = rv.stock_view(ctx.cut(young, tr.day, 2600), "", bench_close=ctx.cut("^NSEI", tr.day)["Close"])
    assert reg["H-22"].state == "VALUE" and ft.compute(ctx, tr)["R.H-22"] == reg["H-22"].value, young


def stale_check(tr) -> None:
    """A stock that lacks its last sessions before the buy (30, or only the last one): blanks and one note, not old bars read as current."""
    b = ctx.bars[tr.ticker]
    at = b.index.searchsorted(tr.day)
    for gone in (30, 1):
        run = core.Ctx({**ctx.bars, tr.ticker: pd.concat([b.iloc[:at - gone], b.iloc[at:]])}, ctx.nifty, ctx.vix, ctx.trades, ctx.settings, panel=ctx.panel)
        assert set(ft.compute(run, tr).values()) == {None} and len(run.notes) == 1 and "stop before" in run.notes[0], (gone, run.notes)


def gap_check(trs) -> list:
    """Nifty without the session before each buy: the index alarm is blank, so the count of alarms is blank, and the action too unless
    two others fire; the register's items that set the stock beside Nifty are blank. Returns the readings on the whole prices."""
    prevs = [ctx.cut(tr.ticker, tr.day).index[-1] for tr in trs]
    run, out, fires = core.Ctx(ctx.bars, ctx.nifty.drop(prevs), ctx.vix, ctx.trades, ctx.settings, panel=ctx.panel), [], []
    for tr in trs:
        got, full = ft.compute(run, tr), ft.compute(ctx, tr)
        fired = sum(bool(got["D." + t]) for t in danger.VERIFIED)
        assert got["D.T12W_0095"] is None and got["T.T12W_0095"] is None and got["D.count"] is None, tr.key
        assert full["D.count"] == fired + bool(full["D.T12W_0095"]) and full["D.T12W_0095"] is not None, tr.key      # only the index alarm was lost
        assert got["D.action"] == ("sell half" if fired >= 2 else None) and full["D.action"] is not None, (tr.key, fired)
        assert all(got["R." + r] is None for r in ft.NIFTY_FED) and got["R.B-03"] == full["R.B-03"] and full["R.B-07"] is not None, tr.key
        long, nifty = ctx.cut(tr.ticker, tr.day, 2600), ctx.cut("^NSEI", tr.day)["Close"]                # the app's own function, Nifty one session short
        a, b = rv.stock_view(long, "", bench_close=nifty), rv.stock_view(long, "", bench_close=nifty.iloc[:-1])
        moved = {r[0] for r in ft.REGISTER if (a[r[0]].state, a[r[0]].value) != (b[r[0]].state, b[r[0]].value)}
        assert moved and moved <= set(ft.NIFTY_FED), (tr.key, moved)   # no other item of the register reads Nifty
        out, fires = out + [full], fires + [fired]
    assert sum("Nifty" in n for n in run.notes) == 2 and not any("some buys (" in n for n in run.notes), run.notes      # said once each; nothing failed
    assert min(fires) < 2 <= max(fires), fires                         # a buy of each kind: the action lost, the action kept
    return out


def rare_check() -> list:
    """One made-up buy for each yes/no reading the 159 buys never show as yes. Returns the readings."""
    out = []
    for (tk, day), ids in RARE.items():
        tr = made(tk, day)
        out.append(ft.compute(ctx, tr))
        assert all(out[-1][k] is True for k in ids), (tk, day, {k: out[-1][k] for k in ids})
        hits = T.evaluate(ctx.cut(tk, tr.day, 420))                    # the app's own answer for the price triggers and the register's tags
        reg = rv.stock_view(ctx.cut(tk, tr.day, 2600), "", bench_close=ctx.cut("^NSEI", tr.day)["Close"])
        assert all(hits[k[2:]] is True for k in ids if k[:6] == "T.T12W" and BY[k].exact == ft.WIRED), (tk, day)
        assert all(reg[k[2:]].state == "FIRED" for k in ids if k[:2] == "R."), (tk, day)
    lone = ft.compute(ctx, made("INDIGO.NS", "2026-03-04"))             # the one airline of MARS's list: no sector alarm, in MARS either
    assert sum(v == SMAP["INDIGO.NS"] for v in SMAP.values()) == 1 and lone["D.T12W_0094"] is None and lone["D.count"] is not None
    assert lone["D.action"] is not None
    # the trap flag: a made-up stock, TCS's bars and then 22 sessions each 10% up on no more volume
    b = ctx.bars["TCS.NS"].loc[:"2026-03-09"].copy()
    c = b["Close"].iloc[-23] * 1.10 ** np.arange(1, 23)
    b.iloc[-22:, :4] = np.column_stack([c / 1.10, c, c / 1.10, c])      # Open, High, Low, Close
    run = core.Ctx({**ctx.bars, "MADEUP.NS": b}, ctx.nifty, ctx.vix, ctx.trades, ctx.settings, panel=ctx.panel)
    out += [lone, ft.compute(run, made("MADEUP.NS", "2026-03-10", run))]
    assert out[-1]["L.trap"] is True
    # the entry gate passed 8 times in the later half of the long test: a made-up pass checks that a pass is read as yes
    real = T.stock_view

    def passing(d, ext=None):
        view = real(d, ext=ext)
        for g in view["gates"]:
            g["status"] = "PASS" if g["id"] == "GATE_RISE_ENTRY_01" else g["status"]
        return view
    T.stock_view = passing
    try:
        out.append(ft._triggers(ctx.cut("TCS.NS", "2026-03-10", 420), None))
    finally:
        T.stock_view = real
    assert out[-1]["T.GATE_RISE_ENTRY_01"] is True
    return out


def main() -> None:
    assert (len(T.MEASURED_WEIGHTS), len(T.CALIBRATION), len(danger.VERIFIED)) == (79, 100, 12), "a file of verdicts or weights is missing"
    ids = [f.id for f in ft.FORMULAS]
    assert len(ids) == len(set(ids)) and sum(i.startswith("T.T12W") for i in ids) == 112
    t0, cpu = time.time(), time.process_time()
    ft.prepare(ctx)
    rows = [ft.compute(ctx, tr) for tr in ctx.trades]
    took, cpu = time.time() - t0, time.process_time() - cpu
    for row in rows:
        assert list(row) == ids
        assert all(v is None or type(v) is KIND[f.kind] and (f.kind != "number" or np.isfinite(v)) for f, v in zip(ft.FORMULAS, row.values()))
    checks = sum(hand(tr, row) for tr, row in zip(ctx.trades, rows))
    some = range(0, len(rows), max(1, len(rows) // 25))[:25]
    for i in some:                                                      # look-ahead: a fresh run on tampered prices must read the same
        again = ft.compute(tampered(ctx.trades[i].day), ctx.trades[i])
        odd = [k for k in ids if again[k] != rows[i][k]]
        assert not odd, (ctx.trades[i].key, odd[:5])
    notes = list(ctx.notes)
    labels_check()
    extra = delivery_check(ctx.trades[len(rows) // 2]) + rare_check()
    extra += gap_check([made("TCS.NS", "2026-03-04"), made("DIVISLAB.NS", "2020-03-13")])
    window_check(rows)
    stale_check(ctx.trades[len(rows) // 5])
    panel_check(ctx.trades[len(rows) // 3])
    thin_check(ctx.trades[len(rows) // 4])
    # every yes/no reading that can be read offline has now said yes at least once and no at least once; the others are blank by design
    said = {side: {k for row in rows + extra for k, v in row.items() if v is side} for side in (True, False)}
    yesno = {f.id for f in ft.FORMULAS if f.kind == "yesno"} - BLANK
    assert yesno <= said[True] and yesno <= said[False], (sorted(yesno - said[True]), sorted(yesno - said[False]))
    assert len(BLANK) == 14 and all(row.get(k) is None for row in rows + extra for k in BLANK)
    blank = pd.DataFrame(rows).isna().mean()
    print("share of buys with no answer, by formula (formulas not listed answered every buy):")
    for f in ft.FORMULAS:
        if blank[f.id] > 0:
            print(f"  {f.id:26} {100 * blank[f.id]:5.1f}%   {f.exact.split(':')[0]}")
    groups = blank.groupby([f"{f.id.split('.')[0]} {f.exact.split(':')[0].split(';')[0]}" for f in ft.FORMULAS], sort=False).agg(["size", "mean"])
    print("by group (formulas, share with no answer):")
    for name, g in groups.iterrows():
        print(f"  {name:36} {int(g['size']):4}  {100 * g['mean']:5.1f}%")
    print(f"notes: {notes}")
    print(f"{len(rows)} buys read in {took:.1f} s ({cpu:.1f} s of this program's own work); {checks} hand checks; look-ahead checked on {len(some)} buys; {len(extra)} made-up cases")
    assert cpu <= 60, "slower than the contract allows"                 # its own work: the machine is shared
    print(f"OK {len(ids)} {took:.1f}")


if __name__ == "__main__":
    main()
