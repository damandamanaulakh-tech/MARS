"""Test of the market and size family. Run as a script; it ends with "OK <formulas> <seconds for the test buys>"."""
from __future__ import annotations

import dataclasses
import math
import time

import numpy as np
import pandas as pd

from formula_web import core, dev, f_market as m

MOM = "nifty200_momentum"


def kind_ok(kind: str, v) -> bool:
    if v is None:
        return True
    return {"yesno": type(v) is bool, "number": isinstance(v, float) and math.isfinite(v), "label": isinstance(v, str) and 0 < len(v) < 60}[kind]


def tripled(ctx: core.Ctx, day) -> core.Ctx:
    """The same run with every price from `day` on multiplied by 3: a reading that moves has looked ahead."""
    def x3(x):
        x, i = x.copy(), int(x.index.searchsorted(day))
        x.iloc[i:] = x.iloc[i:] * 3
        return x
    return core.Ctx({t: x3(d) for t, d in ctx.bars.items()}, x3(ctx.nifty), x3(ctx.vix), ctx.trades, ctx.settings, ctx.panel)


def near(a, b, tol=1e-9) -> bool:
    return a is not None and b is not None and abs(a - b) <= tol * max(1.0, abs(b))


def applies(f: core.F, tr: core.Trade) -> bool:
    if f.where == "Ocean":
        return tr.seg == "ocean"
    if f.where in core.LABELS.values():                     # read under one segment: its own buys and those with none on file
        return tr.seg != "ocean" and core.LABELS.get(tr.seg) in (f.where, "not on file")
    return True


def buy(ctx: core.Ctx, ticker: str, seg: str, day, sec: int = 0, **kw) -> core.Trade:
    """A made-up buy at 09:16 and `sec` seconds, sold at a small gain at 15:00 the same day unless told otherwise."""
    base = dict(ticker=ticker, seg=seg, day=day, when=day + pd.Timedelta(minutes=556, seconds=sec), out=day + pd.Timedelta(hours=15),
                key=f"{ticker}|{seg or 'no segment'}|{day:%Y-%m-%d}|{sec}", reason="SQUARE_OFF", reasons=("SQUARE_OFF",), tags="", reasoning="", net=500.0)
    return dataclasses.replace(ctx.trades[0], **{**base, **kw})


def stopped(day, minute: int = 600) -> dict:
    """Sold at a loss by its stop at 10:00, before the later buys of the day."""
    return dict(out=day + pd.Timedelta(minutes=minute), reason="STOP_LOSS", reasons=("STOP_LOSS",), net=-900.0)


def main():
    ctx = dev.ctx()
    t0 = time.time()
    st = m.prepare(ctx)
    rows = {tr.key: m.compute(ctx, tr) for tr in ctx.trades}
    took = time.time() - t0
    by_key = {tr.key: tr for tr in ctx.trades}
    panel = list(ctx.panel)

    # 1. shape: ids unique, only listed keys, declared kinds
    kinds = {f.id: f.kind for f in m.FORMULAS}
    assert len(kinds) == len(m.FORMULAS), "an id is used twice"
    oceans = [dataclasses.replace(tr, seg="ocean", tags="ocean", key=tr.key + "|as ocean") for tr in ctx.trades[5::16]]
    ocean_rows = {tr.key: m.compute(ctx, tr) for tr in oceans}
    for key, row in {**rows, **ocean_rows}.items():
        assert set(row) <= set(kinds), (key, set(row) - set(kinds))
        for k, v in row.items():
            assert kind_ok(kinds[k], v), (key, k, v)

    # 2. look-ahead: 25 buys (5 of them read as Ocean buys) on prices tripled from the buy day on
    checked = ctx.trades[::max(1, len(ctx.trades) // 20)][:20] + oceans[:5]
    for tr in checked:
        again = m.compute(tripled(ctx, tr.day), tr)
        base = rows.get(tr.key) or ocean_rows[tr.key]
        moved = {k: (base[k], again[k]) for k in base if base[k] != again[k]}
        assert not moved, f"look-ahead in {tr.key}: {moved}"

    # 3. hand checks against the app's own functions on ctx.cut
    from trading import calendars, ifr, internals, market_gap, measured_kelly, regime, risk_v2, sizing
    from trading.engines import ocean
    from trading.quality import blend_scores, quality_score
    from trading.signals import flows
    from trading.strategies.nifty200_momentum import momentum_score
    from trading import danger, data
    some = ctx.trades[3::31]
    cfg = ctx.cfg(MOM)
    everything = [*rows.values(), *ocean_rows.values()]     # every row this test reads: each yes/no must show both answers somewhere

    def two_years(t, day):
        x = ctx.cut(t, day)
        return x[x.index >= day - pd.Timedelta(days=737)]

    def app_state(day, fii5):                               # the app's own market-state reading, fed the bars before the day
        nifty, vix = ctx.cut("^NSEI", day), ctx.vix_before(day)
        since = day - pd.Timedelta(days=434)
        feed = {regime.NIFTY_50: nifty[nifty.index >= since], regime.INDIA_VIX: vix[vix.index >= since].to_frame("Close")}
        with m._swap(data, fetch_daily=lambda *a, **k: feed):
            g = regime.fetch_regime(fii_5d_net_override=fii5)
        off, _ = regime.lead_lag_risk_off(feed[regime.NIFTY_50]["Close"], feed[regime.INDIA_VIX]["Close"])
        back = False
        if not g.everest_active:                            # the scan reads the re-entry only then, on its two years
            n2, v2 = nifty[nifty.index >= day - pd.Timedelta(days=737)]["Close"], vix[vix.index >= day - pd.Timedelta(days=737)]
            start = regime.correction_episode_start(n2)
            back = bool(start is not None and regime.vix_crush_ok(v2, since=start))
        return g, bool(off), back

    def state_check(row, day, what):
        g, off, back = app_state(day, row["MK.fii5"])
        assert row["MK.state"] == m.STATES[g.regime] and near(row["MK.off_high"], g.pct_below_52w_high) and row["MK.vix"] == g.vix, (what, "state")
        assert near(row["MK.nifty_200"], (g.nifty_close / g.nifty_200dma - 1) * 100), (what, "200-day")
        assert row["MK.risk_off"] is off and row["MK.vix_reentry"] is back, (what, "sharp fall, re-entry")
        assert row["MK.refuse"] is (not (g.everest_active or back or (g.regime == "correction" and not cfg.correction_brake_enabled))), (what, "refuse")

    for tr in some:                                         # state, distance from the high, sharp fall and re-entry against the app's own reading
        state_check(rows[tr.key], tr.day, tr.key)
    long = next(t for t in ("TCS.NS", "RELIANCE.NS", *panel) if t in ctx.bars and len(ctx.bars[t]) > 2500)
    old_days = {}
    for ds in ("2020-03-13", "2020-03-24", "2020-04-30", "2022-06-20", "2024-06-05"):     # made-up buys on a crash, its rebound, a slow fall, a one-day fall
        day = pd.Timestamp(ds)
        row = old_days[ds] = m.compute(ctx, buy(ctx, long, MOM, day))
        state_check(row, day, ds)
    everything += old_days.values()
    assert old_days["2020-03-24"]["MK.refuse"] is True and old_days["2020-03-24"]["MK.state"] == "panic", "a panic day must refuse"
    assert old_days["2020-04-30"]["MK.vix_reentry"] is True and old_days["2020-04-30"]["MK.refuse"] is False, "the re-entry must lift the panic stop"
    assert old_days["2024-06-05"]["MK.risk_off"] is True and old_days["2022-06-20"]["MK.risk_off"] is False

    for tr in some:                                         # breadth on the full history of the 191
        frac, n = regime.compute_breadth({t: ctx.cut(t, tr.day) for t in panel})
        assert n == 191 and near(rows[tr.key]["MK.breadth"], frac * 100), ("breadth", tr.key)
        band = 0.40 <= frac < 0.65 and not rows[tr.key]["MK.vix_reentry"]
        assert rows[tr.key]["MK.breadth_refuse"] is band, ("breadth band", tr.key)

    sessions = sorted(st["ifr"])                            # the throttle: the app's check afresh, session after session, dates carried
    fire = ratio = None
    first_buy = sessions.index(ctx.trades[0].day)
    assert first_buy >= m.WARM, "the replay starts too late"
    for s in sessions[:first_buy + 3]:
        snap = ifr.check_damage_cluster({t: ctx.cut(t, s, 300) for t in panel}, now=s.to_pydatetime(), last_fire_date=fire, ratio_last_fire_date=ratio)
        fire, ratio = snap.last_fire_date, snap.ratio_last_fire_date
        assert snap.as_dict() == st["ifr"][s].as_dict(), ("throttle", s)
    for tr in some:                                         # and later, from the replay's own state of the session before
        i = sessions.index(tr.day)
        was = st["ifr"][sessions[i - 1]]
        snap = ifr.check_damage_cluster({t: ctx.cut(t, tr.day, 300) for t in panel}, now=tr.day.to_pydatetime(), last_fire_date=was.last_fire_date,
                                        ratio_last_fire_date=was.ratio_last_fire_date)
        assert snap.as_dict() == st["ifr"][tr.day].as_dict(), ("throttle", tr.key)
        assert rows[tr.key]["MK.ifr_mult"] == snap.sizing_multiplier and rows[tr.key]["MK.ifr_on"] is snap.active

    for tr in some:                                         # damage, the gap, VIX, the state's parts, the calendar, flows
        row, day = rows[tr.key], tr.day
        r = internals.damage_reading({t: two_years(t, day) for t in panel})      # the Momentum scan's own load, not the 420 bars of the pool
        assert near(row["MK.damage"], r["value"] * 100) and row["MK.damage_cluster"] is r["q90_cluster"], ("damage", tr.key)
        g = market_gap.reading({t: ctx.cut(t, day, 420) for t in panel}, ctx.cut("^NSEI", day, 420))["windows"]
        assert row["MK.gap60"] == g["60"]["gap_points"] and near(row["MK.ahead20"], g["20"]["beat_share"] * 100), ("gap", tr.key)
        assert row["MK.narrow60"] is (g["60"]["state"] == "narrow")
        vix, nifty = float(ctx.vix_before(day).iloc[-1]), ctx.cut("^NSEI", day)["Close"]
        assert row["MK.vix"] == vix and row["SZ.vix_mult"] == sizing.vix_size_multiplier(vix), ("vix", tr.key)
        assert near(row["MK.nifty_200"], (nifty.iloc[-1] / nifty.iloc[-200:].mean() - 1) * 100), ("200-day", tr.key)
        assert (row["MK.nifty_200"] < 0) <= (row["MK.state"] in ("correction", "panic")), ("state", tr.key)
        name = {v: k for k, v in m.STATES.items()}[row["MK.state"]]
        assert row["MK.reserve"] == risk_v2.dynamic_cash_reserve_pct(name, floor=0.0) * 100
        assert row["MK.refuse"] is (name == "panic" and not row["MK.vix_reentry"]), ("panic", tr.key)
        nxt = min(e.event_date for e in calendars.upcoming_events(day.date(), lookahead_days=45) if e.impact == "system_wide")
        assert row["MK.event_days"] == (nxt - day.date()).days, ("calendar", tr.key)
        before = [x for x in core.fii_rows() if x.trade_date < day.date()]
        assert near(row["MK.fii5"], flows.fii_net_last_n_days(before, 5)), ("flows", tr.key)
        assert row["MK.fii_score"] == flows.fii_flow_score(row["MK.fii5"], days=5)

    for tr in ctx.trades:                                   # a stored score with no segment is on no known scale: no size; the measured cap is Momentum's alone
        row = rows[tr.key]
        assert {s for s in core.SEGMENTS if row[f"SZ.slab.{s}"] is not None} <= {tr.seg}, tr.key
        assert (row["SZ.kelly"] is not None) <= (tr.seg == MOM) and (row["SZ.kelly_cap"] is not None) <= (tr.seg == MOM), tr.key
    file = flows.fetch_flows_from_csv()                     # the depository's file alone against NSE's own evening figures, as the app lays them over it
    for ds, net, score in (("2026-07-08", 539, 54), ("2026-07-16", -2467, 30), ("2026-07-24", -3666, 21)):
        got = m._fii(core.fii_rows(), pd.Timestamp(ds))
        assert round(got[0]) == net and round(got[1]) == score and abs(m._fii(file, pd.Timestamp(ds))[1] - got[1]) > 20, (ds, got)
    by = {f.id: f for f in m.FORMULAS}
    assert "damage throttle" in by["SZ.paid.swing"].exact and "measured cap" in by["SZ.paid." + MOM].exact and "measured cap" not in by["SZ.paid.swing"].exact
    assert "not in that test" in by["MK.damage_cluster"].record and by["MK.damage_cluster"].record != by["MK.damage"].record and "Correction Brake" in by["MK.refuse"].rule

    sized = [tr for tr in ctx.trades if rows[tr.key]["SZ.slab." + MOM] is not None][::4]
    assert len(sized) >= 5
    for tr in sized:                                        # the size rule on today's Momentum score
        d = ctx.cut(tr.ticker, tr.day)
        score = blend_scores(momentum_score(d["Close"]), quality_score(d["Close"], d["Volume"]), cfg.quality_blend_pct)
        rs, _ = sizing.position_notional_for(cfg, 5e7, score=score, close=d["Close"])
        row = rows[tr.key]
        assert near(row["SZ.slab." + MOM], rs), ("slab", tr.key)
        assert (rs == 0 and row["SZ.paid." + MOM] is None) or near(row["SZ.paid." + MOM], tr.ticket / rs), ("paid", tr.key)

    def record(t):                                          # a closed trade as the app's own record names its fields
        r = dataclasses.replace(t, tags=[x for x in t.tags.split(",") if x])
        r.entry_price, r.net_pnl, r.mode = t.raw_px, t.net, t.seg if t.seg in core.SEGMENTS else ""
        return r
    for tr in sized:                                        # the measured record: only trades sold before the buy
        r = measured_kelly.measure([record(t) for t in ctx.trades if t.out < tr.when], fraction=0.29, clip_pct=measured_kelly.live_clip_pct(), category=MOM)
        row = rows[tr.key]
        assert row["SZ.kelly"] == m.KELLY[r.status], ("kelly", tr.key, r.status)
        assert (r.fraction is None and row["SZ.kelly_share"] is None) or near(row["SZ.kelly_share"], r.fraction * 100), ("kelly share", tr.key)
    assert rows[ctx.trades[0].key]["SZ.kelly"] in (None, m.KELLY["NO_SAMPLE"]) and rows[ctx.trades[0].key]["SZ.open"] == 0.0

    strong_rows = {}
    for seg in ("intraday", "short", "swing", "positional"):    # the other segments are sized from the score on file
        tr = dataclasses.replace(next(t for t in ctx.trades if t.seg == seg), entry_score=80.0)
        row = strong_rows[seg] = m.compute(ctx, tr)
        rs, _ = sizing.position_notional_for(ctx.cfg(seg), 5e7, score=80.0, close=ctx.cut(tr.ticker, tr.day)["Close"])
        assert rs >= 150000 and near(row[f"SZ.slab.{seg}"], rs) and near(row[f"SZ.paid.{seg}"], tr.ticket / rs), ("slab", seg)
        assert all(row[f"SZ.slab.{x}"] is None for x in core.SEGMENTS if x != seg)

    held_checks = 0
    for tr in ctx.trades[20::17]:                           # the book and the 60-day correlation
        held = [t for t in ctx.trades if t.when < tr.when < t.out]
        row = rows[tr.key]
        assert row["SZ.open"] == len(held) and row["CK.held"] is any(t.ticker == tr.ticker for t in held), ("book", tr.key)
        mine = risk_v2.daily_returns(ctx.cut(tr.ticker, tr.day)["Close"])
        corr = [c for t in {t.ticker for t in held} - {tr.ticker}
                if (c := risk_v2.correlation(mine, risk_v2.daily_returns(ctx.cut(t, tr.day)["Close"]))) is not None]
        if corr:
            held_checks += 1
            assert near(row["CK.corr"], max(corr)) and row["CK.corr_refuse"] is (max(corr) > 0.85), ("correlation", tr.key)
        sector = cfg.sector_map.get(tr.ticker, "Unknown")
        if sector != "Unknown":
            assert row["SZ.open_sector"] == sum(cfg.sector_map.get(t.ticker) == sector for t in held), ("sector", tr.key)
    assert held_checks >= 5

    def ocean_check(row, ticker, day, what, bars=ctx):      # Ocean's yes/no readings against the app's own functions
        d = bars.cut(ticker, day)
        d = d[d.index >= day - pd.Timedelta(days=737)]
        with m._swap(ocean, survival_check=lambda t: (True, [])):          # the health rule is read apart (OC.health)
            assert row["OC.selected"] is (ocean.evaluate(ticker, d, cfg) is not None), (what, "the three price rules")
        ok, _ = ocean.crash_guard_stock(d, danger.evaluate_stock(d, ext=None))
        assert row["OC.stock_ok"] is bool(ok), (what, "stock checks")
        vix, today, fresh = ctx.vix_before(day), day.date().isoformat(), internals.freshness
        with m._swap(internals, freshness=lambda r, today_=None: fresh(r, today=today)):       # the app's check asks the clock for today
            ok, why = ocean.crash_guard_market(vix[vix.index >= day - pd.Timedelta(days=371)], internals.damage_reading({t: two_years(t, day) for t in panel}))
        assert row["OC.market_ok"] is (None if why.startswith(("vix_unknown", "damage_reading")) else bool(ok)), (what, "market checks", why)

    for tr in oceans:                                       # Ocean's own readings, on its two years of bars
        row, d = ocean_rows[tr.key], ctx.cut(tr.ticker, tr.day)
        d = d[d.index >= tr.day - pd.Timedelta(days=737)]
        assert near(row["OC.below200"], (d["Close"].iloc[-1] / ocean._sma(d["Close"], 200) - 1) * 100), ("ocean", tr.key)
        assert row["OC.weekly_rsi"] == ocean.weekly_rsi(d["Close"]) and row["OC.climax"] == ocean.climax_volume_ratio(d["Volume"])
        assert row["SZ.ocean"] == 168750.0 and near(row["SZ.ocean_paid"], tr.ticket / 168750.0)
        assert row["MK.refuse"] is False and row["MK.breadth_refuse"] is False and row["SZ.kelly"] is None
        assert all(row[f"SZ.slab.{s}"] is None for s in core.SEGMENTS)
        assert type(row["OC.stock_ok"]) is bool and type(row["OC.market_ok"]) is bool and row["OC.market_why"] and row["OC.stock_why"]
        ocean_check(row, tr.ticker, tr.day, tr.key)
    assert any(r["OC.health"] is not None for r in ocean_rows.values()), "the health rule is never read"

    day = ctx.trades[60].day                                # Intraday's two rules, on a made-up morning: 11 buys, the first stopped out and bought again
    names = [t for t in panel if day in ctx.bars[t].index][:12]
    mk = lambda i, t, **kw: dataclasses.replace(ctx.trades[0], ticker=t, seg="intraday", day=day, when=day + pd.Timedelta(minutes=556 + i),      # noqa: E731
                                                out=day + pd.Timedelta(hours=15), key=f"{t}|made up {i}", reason="SQUARE_OFF", reasons=("SQUARE_OFF",), **kw)
    made = [mk(i, t) for i, t in enumerate(names[:11])]
    made[0] = dataclasses.replace(made[0], out=day + pd.Timedelta(minutes=600), reason="STOP_LOSS", net=-900.0)
    made += [mk(50, names[0]), mk(51, names[11])]
    small = core.Ctx(ctx.bars, ctx.nifty, ctx.vix, made, ctx.settings, ctx.panel)
    got = [m.compute(small, t) for t in made]
    assert [r["CK.intraday_cap"] for r in got] == [False] * 10 + [True] * 3, "the 10-buy limit"
    assert [r["CK.intraday_rebuy"] for r in got] == [False] * 11 + [True, False], "the re-buy rule"
    assert got[11]["CK.losers"] == 1.0 and got[11]["SZ.open"] == 10.0 and got[11]["SZ.open_seg"] == 10.0 and got[12]["SZ.open"] == 11.0
    assert got[11]["CK.loss_halt"] is False and got[5]["MK.state"] == rows[ctx.trades[60].key]["MK.state"]
    # the owner's one-time sale of 16 Dec: MARS counts those holdings as still open that day (15 held, 20 sold by it, 3 losers: 3 is under a tenth of 38)
    many = [t for t in panel if day in ctx.bars[t].index][:39]
    early, noon = day - pd.Timedelta(days=5), day + pd.Timedelta(hours=11)
    def crowd(why, unnamed=False, **own):                   # noqa: E306
        old = [dataclasses.replace(ctx.trades[0], ticker=t, seg="swing", day=early, when=early + pd.Timedelta(minutes=560 + i), key=f"{t}|crowd {i}", net=900.0,
                                   out=day + pd.Timedelta(days=5) if i < 15 else day + pd.Timedelta(minutes=580 + i), reason="STOP_LOSS" if i > 34 else why if i > 14 else "TAKE_PROFIT",
                                   reasons=()) for i, t in enumerate(many[:38])]
        old = [dataclasses.replace(t, net=-900.0) if t.reason == "STOP_LOSS" else dataclasses.replace(t, seg="") if unnamed and t.reason == why else t for t in old]
        last = dataclasses.replace(ctx.trades[0], ticker=many[38], seg="swing", day=day, when=noon, key="after the order", out=day + pd.Timedelta(days=3))
        return m.compute(core.Ctx(ctx.bars, ctx.nifty, ctx.vix, [*old, last], {**ctx.settings, **own}, ctx.panel), last)["CK.loss_halt"]
    assert crowd(m.OWNER_ORDER) is False and crowd("TAKE_PROFIT") is True
    assert crowd(m.OWNER_ORDER, unnamed=True) is None        # those sales of no segment on file: Swing's or not, so not known
    assert crowd(m.OWNER_ORDER, loss_halt_scope="book") is False and crowd("TAKE_PROFIT", loss_halt_scope="book") is True         # and over the whole book

    never = [f.id for f in m.FORMULAS if f.exact.startswith("never offline")]
    assert len(never) == 5 and all(r[k] is None for r in list(rows.values()) + got for k in never)
    everything += got

    # 3b. the damage cluster is read on two years, as the scan loads them: two days on which 420 bars give the other answer
    flips = 0
    for ds in ("2023-11-03", "2025-04-16"):
        day = pd.Timestamp(ds)
        r2 = internals.damage_reading({t: two_years(t, day) for t in panel})["q90_cluster"]
        flips += r2 is not internals.damage_reading({t: ctx.cut(t, day, 420) for t in panel})["q90_cluster"]
        assert m.compute(ctx, buy(ctx, long, MOM, day))["MK.damage_cluster"] is r2, ("damage cluster on two years", ds)
        dip = buy(ctx, long, "ocean", day, tags="ocean")
        row = m.compute(ctx, dip)
        ocean_check(row, long, day, ds)
        everything.append(row)
    assert flips == 2, "these two days no longer tell 420 bars from two years: pick others"

    # 3c. old prices are not read as the day's: a buy long after the last bar, a measured stock whose bars stop a month early, a bought stock likewise
    late = pd.Timestamp("2026-12-01")
    assert all(d.index[-1] < late - pd.Timedelta(days=30) for d in ctx.bars.values()), "the sample's prices now reach December: move this check"
    c_late = core.Ctx(ctx.bars, ctx.nifty, ctx.vix, [buy(ctx, long, MOM, late)], ctx.settings, ctx.panel)
    row = m.compute(c_late, c_late.trades[0])
    blank = [k for k in row if k.startswith("MK.") and k not in ("MK.event", "MK.event_days")] + ["SZ.slab." + MOM, "SZ.paid." + MOM, "CK.corr", "CK.corr_refuse"]
    assert all(row[k] is None for k in blank), ("old prices read as current", {k: row[k] for k in blank if row[k] is not None})
    assert m.day_state(c_late, late) == {"breadth": None, "breadth_refuse": None, "panic_refuse": None}
    assert any("week before" in n for n in c_late.notes) and any("more than a week" in n for n in c_late.notes), "old prices must be said"
    day = ctx.trades[60].day
    names = [t for t in panel if day in ctx.bars[t].index and len(ctx.cut(t, day)) > 300]
    gone, other = names[20], names[21]
    bars = dict(ctx.bars)
    bars[gone] = ctx.bars[gone][ctx.bars[gone].index < day - pd.Timedelta(days=30)]
    c_gone = core.Ctx(bars, ctx.nifty, ctx.vix, [buy(ctx, other, MOM, day), buy(ctx, gone, MOM, day, 5)], ctx.settings, ctx.panel)
    r_other, r_gone = (m.compute(c_gone, t) for t in c_gone.trades)
    frac, n = regime.compute_breadth({t: ctx.cut(t, day) for t in panel if t != gone})
    assert n == 190 and near(r_other["MK.breadth"], frac * 100), "a stock with no price that week must not vote in breadth"
    assert r_other["SZ.slab." + MOM] is not None and r_gone["SZ.slab." + MOM] is None and r_gone["CK.corr"] is None, "a size was read on month-old prices"
    assert r_other["CK.corr"] is None and r_gone["SZ.open"] == 1.0, "a held stock with no price that week cannot be compared"

    # 3d. the book rules on made-up mornings, one case a day: buys with no segment on file, the loss halt, Intraday's limits, the pass, the sector limit
    days = [d for d in sorted({t.day for t in ctx.trades})[2::3] if all(d in ctx.bars[t].index for t in names[:40])][:20]
    assert len(days) == 20, "too few days for the made-up mornings"
    A, B, C, D, E, E2, F, F2, G, G2, H, I, J, K, L, M, N, O, O2, P = days
    x = names
    bars = dict(ctx.bars)
    bars["TWIN.NS"] = ctx.bars[x[0]].copy()                 # moves exactly as x[0]: correlation 1
    dipped = ctx.bars[x[9]].astype(float)
    i = int(dipped.index.searchsorted(P))
    fall = np.ones(len(dipped))
    fall[i - 80:i], fall[i:] = 0.99 ** np.arange(1, 81), 0.99 ** 80         # 80 sessions of -1%: far under the 200-day average, weekly RSI near 0
    dipped[["Open", "High", "Low", "Close"]] = dipped[["Open", "High", "Low", "Close"]].mul(fall, axis=0)
    dipped.iloc[i - 2, dipped.columns.get_loc("Volume")] = 6 * dipped["Volume"].iloc[i - 22:i - 2].mean()      # and one day of six times the usual volume
    bars["DIP.NS"] = dipped
    sector = "Financial"
    fin = [t for t in names if cfg.sector_map.get(t) == sector]
    assert len(fin) >= 13 and cfg.max_sector_positions == 12
    eve = lambda day: ctx.bars[x[0]].index[ctx.bars[x[0]].index.get_loc(day) - 1]      # noqa: E731   (the session before)
    mom = lambda t, day, sec=3000, **kw: buy(ctx, t, MOM, day, sec, **kw)      # noqa: E731   (3000 s: 10:06, after the 10:00 stops)
    plan = {
        "A": [buy(ctx, x[0], "", A, 0, **stopped(A)), buy(ctx, x[1], "", A, 1, **stopped(A)), mom(x[2], A), buy(ctx, x[3], "short", A, 3001)],
        "B": [mom(x[0], B, 0, **stopped(B)), mom(x[1], B, 1, **stopped(B)), mom(x[2], B), buy(ctx, x[3], "short", B, 3001)],
        "C": [buy(ctx, x[0], "short", C, 0, **stopped(C)), buy(ctx, x[1], "short", C, 1, **stopped(C)), mom(x[2], C), buy(ctx, x[3], "short", C, 3001)],
        "D": [buy(ctx, x[0], "short", D, 0, **stopped(D)), buy(ctx, x[1], "", D, 1, **stopped(D)), buy(ctx, x[3], "short", D, 3001)],
        "E": [buy(ctx, x[0], "short", E, 0, **stopped(E)), buy(ctx, x[1], "short", E, 1, **stopped(E)), *(buy(ctx, t, "", E, 9) for t in x[4:9]),
              mom(x[2], E), buy(ctx, x[3], "short", E, 3001)],
        "E2": [buy(ctx, x[0], "short", E2, 0, **stopped(E2)), buy(ctx, x[1], "short", E2, 1, **stopped(E2)), *(buy(ctx, t, "", E2, 9) for t in x[4:29]),
               buy(ctx, x[3], "short", E2, 3001)],
        "F": [buy(ctx, x[0], "", F, 0, **stopped(F)), buy(ctx, x[0], "intraday", F, 3000)],
        "F2": [buy(ctx, x[0], "", eve(F2), 0, **stopped(F2)), buy(ctx, x[1], "", eve(F2), 0, **stopped(F2)), buy(ctx, x[0], "intraday", F2, 3000)],
        "G": [*(buy(ctx, t, "", G, 9) for t in x[:10]), buy(ctx, x[11], "intraday", G, 3000)],
        "G2": [*(buy(ctx, t, "", eve(G2), 9, out=G2 + pd.Timedelta(hours=15)) for t in x[:10]), buy(ctx, x[11], "intraday", G2, 3000)],
        "H": [*(buy(ctx, t, "intraday", H, 0, out=H + pd.Timedelta(minutes=590), net=-500.0) for t in x[:3]), buy(ctx, x[3], "short", H, 1, **stopped(H)),
              mom(x[4], H, 2, out=H + pd.Timedelta(minutes=595), reason="OWNER_SELL", reasons=("OWNER_SELL",), net=-700.0), mom(x[5], H)],
        "I": [mom(x[0], I, 0), mom("TWIN.NS", I, 4)],
        "J": [buy(ctx, x[0], "short", J, 0), mom("TWIN.NS", J, 4)],
        "K": [buy(ctx, x[0], "", K, 0), mom("TWIN.NS", K, 4)],
        "L": [buy(ctx, x[0], "", L, 0), buy(ctx, "TWIN.NS", "short", L, 4)],
        "M": [mom(x[0], eve(M), 0, out=M + pd.Timedelta(hours=15)), mom("TWIN.NS", M, 4)],
        "N": [buy(ctx, x[0], "ocean", N, 0, tags="ocean"), mom("TWIN.NS", N, 4)],
        "O": [*(mom(t, O, 9) for t in fin[:12]), mom(fin[12], O)],
        "O2": [*(mom(t, O2, 9) for t in fin[:11]), mom(fin[12], O2)],
        "P": [buy(ctx, "DIP.NS", "ocean", P, 0, tags="ocean")],
    }
    lab = core.Ctx(bars, ctx.nifty, ctx.vix, sorted((t for v in plan.values() for t in v), key=lambda t: t.when), ctx.settings, ctx.panel)
    m.prepare(lab)
    last = {k: m.compute(lab, v[-1]) for k, v in plan.items()}             # the last buy of each morning
    prev = {k: m.compute(lab, plan[k][-2]) for k in "ABCE"}                 # and the Momentum buy made just before it
    everything += [*last.values(), *prev.values()]
    # no segment on file is not Momentum: two such stop-outs stop no Momentum buy, and leave a Short buy's halt unknown
    assert prev["A"]["CK.loss_halt"] is False and prev["A"]["SZ.open_seg"] == 0.0 and prev["A"]["CK.losers"] == 2.0, "unlabelled losers counted as Momentum"
    assert last["A"]["CK.loss_halt"] is None and last["A"]["SZ.open_seg"] == 0.0, "a Short buy's halt cannot be known from unlabelled losers"
    assert prev["B"]["CK.loss_halt"] is True and last["B"]["CK.loss_halt"] is False, "two Momentum rule losers stop Momentum, not Short"
    assert prev["C"]["CK.loss_halt"] is False and last["C"]["CK.loss_halt"] is True, "two Short rule losers stop Short, not Momentum"
    assert last["D"]["CK.loss_halt"] is None, "one Short loser and one with no segment: not known"
    assert last["E"]["CK.loss_halt"] is True and last["E"]["SZ.open_seg"] is None and last["E"]["SZ.open"] == 6.0, "five open buys of no segment cannot lift the limit of 2"
    assert prev["E"]["SZ.open_seg"] == 0.0 and prev["E"]["SZ.open"] == 5.0, "open buys with no segment were counted as Momentum"
    assert last["E2"]["CK.loss_halt"] is None, "25 open buys that may be Short could lift the limit to 3: not known"
    assert any("no segment on file" in n for n in lab.notes), "buys with no segment on file must be said"
    # Intraday's two rules when the earlier buys carry no segment
    assert last["F"]["CK.intraday_rebuy"] is None and last["F"]["CK.intraday_cap"] is False, "a stop-out with no segment may have been Intraday"
    assert last["G"]["CK.intraday_cap"] is None and last["G"]["SZ.open_seg"] is None and last["G"]["CK.intraday_rebuy"] is False, "10 open buys of no segment"
    # ... but a buy held overnight was never Intraday's: such stop-outs and open buys leave the Intraday readings known
    assert last["F2"]["CK.intraday_rebuy"] is False and last["F2"]["CK.loss_halt"] is False and last["F2"]["CK.losers"] == 2.0, "stopped out, but bought the day before"
    assert last["G2"]["CK.intraday_cap"] is False and last["G2"]["SZ.open_seg"] == 0.0 and last["G2"]["SZ.open"] == 10.0, "10 open buys from the day before"
    # only the sales the halt counts: three losing square-offs and an owner's sale are left out, the stop is counted
    sales = [t.reason for t in plan["H"][:-1]]
    assert last["H"]["CK.losers"] == sum(risk_v2.counts_toward_loss_halt(r) for r in sales) == 1.0 and last["H"]["CK.loss_halt"] is False, "losing sales"
    # correlation: MARS compares with the book as it stood before the pass
    assert all(last[k]["CK.corr"] > 0.99 for k in "IJKLMN"), "the twin must correlate"
    assert last["I"]["CK.corr_refuse"] is None, "a twin bought seconds earlier by the same segment may be of the same pass"
    assert last["J"]["CK.corr_refuse"] is True and last["K"]["CK.corr_refuse"] is True, "another segment's earlier buy was in the book (no segment is never Momentum)"
    assert last["L"]["CK.corr_refuse"] is None and last["N"]["CK.corr_refuse"] is None, "no segment may be Short; Ocean is bought inside the Momentum scan"
    assert last["M"]["CK.corr_refuse"] is True and last["M"]["CK.held"] is False, "a twin held since the day before refuses"
    # the 12-a-sector limit
    assert last["O"]["SZ.sector_refuse"] is True and last["O"]["SZ.open_sector"] == 12.0, "12 open in the sector must refuse the 13th"
    assert last["O2"]["SZ.sector_refuse"] is False and last["O2"]["SZ.open_sector"] == 11.0
    # an Ocean dip that meets all three price rules
    assert last["P"]["OC.selected"] is True and last["P"]["OC.below200"] <= -30 and last["P"]["OC.weekly_rsi"] < 25 and last["P"]["OC.climax"] >= 3
    ocean_check(last["P"], "DIP.NS", P, "the made-up dip", bars=lab)
    assert last["P"]["OC.stock_ok"] is False, "a new 20-day low must not pass the stock checks"

    # 3e. a narrow rally: Nifty made to rise 30% in 20 sessions while the stocks stay as they were
    day = ctx.trades[60].day
    nifty = ctx.nifty.copy()
    i = int(nifty.index.searchsorted(day))
    ramp = np.ones(len(nifty))
    ramp[i - 20:i], ramp[i:] = np.linspace(1.015, 1.30, 20), 1.30
    nifty = nifty.mul(ramp, axis=0)
    c_nar = core.Ctx(ctx.bars, nifty, ctx.vix, [buy(ctx, x[0], MOM, day)], ctx.settings, ctx.panel)
    row = m.compute(c_nar, c_nar.trades[0])
    g = market_gap.reading({t: ctx.cut(t, day, 420) for t in panel}, c_nar.cut("^NSEI", day, 420))["windows"]
    assert g["20"]["state"] == g["60"]["state"] == "narrow" and row["MK.narrow20"] is True and row["MK.narrow60"] is True, "narrow rally"
    assert row["MK.gap20"] == g["20"]["gap_points"] and rows[ctx.trades[60].key]["MK.narrow20"] is False
    everything.append(row)

    # 3f. Ocean's health rule: accounts count 60 days after the year end; on 20 May the year to March is not yet known
    hd = pd.Timestamp("2026-05-20")
    ocean._fundamentals("")

    def health(t, lag):                                     # the app's check on the years ended `lag` days before, or None
        sym, limit = t.replace(".NS", ""), hd - pd.Timedelta(days=lag)
        seen = {f: {a: v for a, v in r.items() if pd.Timestamp(a) < limit} for f, r in ocean._fund_cache.get(sym, {}).items()}
        if not set.intersection(*(set(seen.get(k, ())) for k in ("annualTotalDebt", "annualStockholdersEquity", "annualFreeCashFlow"))):
            return None
        data.set_backtest_mode(False)
        try:
            with m._swap(ocean, _fund_cache={sym: seen}):
                return bool(ocean.survival_check(t)[0])
        finally:
            data.set_backtest_mode(True)
    moved = [t for t in panel if None not in (health(t, 45), health(t, 60)) and health(t, 45) is not health(t, 60)]
    assert len(moved) >= 4, "no stock's verdict turns on the year to March 2026: pick another day"
    for t in moved[:6]:
        row = m.compute(ctx, buy(ctx, t, "ocean", hd, tags="ocean"))
        assert row["OC.health"] is health(t, 60), ("health read on accounts not yet out", t)
    assert all(pd.Timestamp(a) < hd - pd.Timedelta(days=60) for r in m._accounts(st, moved[0], hd).values() for a in r)

    # 3g. day_state, for the other families: the same readings as MK.breadth, MK.breadth_refuse and MK.refuse, before or after prepare
    fresh_ctx = core.Ctx(ctx.bars, ctx.nifty, ctx.vix, ctx.trades, ctx.settings, ctx.panel)
    first = m.day_state(fresh_ctx, ctx.trades[7].day)       # before prepare
    for tr in ctx.trades:
        row, got_day = rows[tr.key], m.day_state(ctx, tr.day)
        assert got_day == {"breadth": row["MK.breadth"], "breadth_refuse": row["MK.breadth_refuse"], "panic_refuse": row["MK.refuse"]}, ("day_state", tr.key)
        assert set(map(type, got_day.values())) <= {float, bool, type(None)}
    assert first == m.day_state(ctx, ctx.trades[7].day) == m.day_state(ctx, str(ctx.trades[7].day.date())) and first["breadth"] is not None
    for ds in ("2020-03-24", "2020-04-30"):                 # and on any other day: a panic day, a day the re-entry had lifted it
        assert m.day_state(ctx, ds) == {"breadth": old_days[ds]["MK.breadth"], "breadth_refuse": old_days[ds]["MK.breadth_refuse"], "panic_refuse": old_days[ds]["MK.refuse"]}
    assert m.day_state(ctx, "2020-03-24")["panic_refuse"] is True and set(m.day_state(ctx, "2026-06-14")) == {"breadth", "breadth_refuse", "panic_refuse"}
    assert any(m.day_state(ctx, t.day)["breadth_refuse"] for t in ctx.trades) and not all(m.day_state(ctx, t.day)["breadth_refuse"] for t in ctx.trades)

    # 3h. every yes/no reading has answered both yes and no somewhere above (made-up cases where the sample never does)
    for f in m.FORMULAS:
        if f.kind == "yesno" and f.id not in never:
            answers = {r[f.id] for r in everything}
            assert {True, False} <= answers, f"{f.id} is only ever {answers - {None}} in this test"

    # 4. the share of empty readings, among the buys each formula applies to (the Ocean rows are the stand-ins)
    shown = [(by_key[k], r) for k, r in rows.items()] + [(tr, ocean_rows[tr.key]) for tr in oceans]
    others = [r for r in everything if all(r is not x for x in [*rows.values(), *ocean_rows.values()])] + list(strong_rows.values())
    print(f"{'formula':28} {'buys':>5} {'empty':>6}")
    for f in m.FORMULAS:
        vals = [r[f.id] for tr, r in shown if applies(f, tr)]
        print(f"{f.id:28} {len(vals):5d} {sum(v is None for v in vals) / max(1, len(vals)):6.0%}")
        assert f.id in never or any(v is not None for v in vals + [r[f.id] for r in others]), f"{f.id} is never read"
    for note in ctx.notes:
        print("note:", note)
    print(f"{len(rows)} test buys in {took:.1f} s")
    print(f"OK {len(m.FORMULAS)} {took:.1f}")


if __name__ == "__main__":
    main()
