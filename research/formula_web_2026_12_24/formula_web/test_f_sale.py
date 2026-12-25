"""Checks of f_sale. Run as a script; the last line is "OK <formulas> <seconds for the test buys>"."""
import csv
import time

import numpy as np
import pandas as pd

from formula_web import core, dev

ctx = dev.ctx()
from formula_web import f_sale as S                                          # noqa: E402  (after the boot)
from trading import danger, exits, scoring, targets                          # noqa: E402

FT, TAG, R4 = S.FT, S.TAG, S.R4
BY = {f.id: f for f in S.FORMULAS}
LEVEL = [f.id for f in S.FORMULAS if f.stage == "Stop and target"]
SALE = [f.id for f in S.FORMULAS if f.stage == "Sale rules"]
KINDS = {"yesno": lambda v: isinstance(v, bool), "label": lambda v: isinstance(v, str) and 0 < len(v) < 60,
         "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v)}


def same(a, b, tol=1e-6):
    return a == b or (isinstance(a, (int, float)) and isinstance(b, (int, float)) and abs(a - b) <= tol)


# ---- the whole run: ids, kinds, time
assert len(BY) == len(S.FORMULAS) and FT is not None
t0 = time.time()
run = S.prepare(ctx)
res = [S.compute(ctx, tr) for tr in ctx.trades]
secs = time.time() - t0
for tr, out in zip(ctx.trades, res):
    for k, v in out.items():
        assert k in BY, k
        assert v is None or KINDS[BY[k].kind](v), (k, v)
    assert set(out) >= {"LV.atr", "OUT.best", "OUT.sessions"}, tr.key
    for seg in S._segs(tr):
        assert {f"RP.net.{TAG[seg]}", f"X08.{TAG[seg]}", f"X08.{TAG[seg]}.d", f"S01.{TAG[seg]}"} <= set(out), tr.key
assert secs < 60, secs
assert not [n for n in ctx.notes if "could not" in n], ctx.notes
picked = list(range(0, len(ctx.trades), max(1, len(ctx.trades) // 25)))[:25]



# ---- no look-ahead: every price from the buy day on tripled, the levels of the buy must not notice
def tripled(d, day):
    d = d.copy()
    d.loc[d.index >= day] *= 3
    return d


for n in picked:
    tr = ctx.trades[n]
    c2 = core.Ctx({t: tripled(d, tr.day) for t, d in ctx.bars.items()}, tripled(ctx.nifty, tr.day), tripled(ctx.vix, tr.day), [tr], ctx.settings, ctx.panel)
    out = S.compute(c2, tr)
    assert [k for k in LEVEL if k in res[n]] == [k for k in LEVEL if k in out]
    for k in LEVEL:
        assert out.get(k) == res[n].get(k), (tr.key, k, out.get(k), res[n].get(k))
    assert any(out.get(k) != res[n].get(k) for k in SALE), tr.key          # the outcome readings do notice

# ---- outcomes read nothing older than 800 sessions before the buy
first = {}
for tr in ctx.trades:
    first[tr.ticker] = min(first.get(tr.ticker, tr.day), tr.day)
cut = lambda d, day: d.iloc[max(0, int(d.index.searchsorted(day)) - 800):]  # noqa: E731
c3 = core.Ctx({t: cut(d, first.get(t, min(first.values()))) for t, d in ctx.bars.items()}, cut(ctx.nifty, min(first.values())), ctx.vix, ctx.trades, ctx.settings, ctx.panel)
assert max(len(d) for d in c3.bars.values()) < max(len(d) for d in ctx.bars.values())
S.prepare(c3)
for n in picked:
    out = S.compute(c3, ctx.trades[n])
    for k in SALE + LEVEL:
        assert same(out.get(k), res[n].get(k)), (ctx.trades[n].key, k, out.get(k), res[n].get(k))

# ---- hand checks against the app's own functions on ctx.cut
checks = 0
for n in picked:
    tr = ctx.trades[n]
    hist = ctx.cut(tr.ticker, tr.day)                                       # the whole history before the buy, not a tail
    assert same(res[n]["LV.atr"], 100 * targets.atr(hist) / tr.px, 1e-3)
    for seg in ctx.segs_for(tr):
        cfg, t = ctx.cfg(seg), TAG[seg]
        assert same(res[n][f"LV.stop.{t}"], -100 * targets.stop_pct_for(seg, tr.px, hist, cfg.stop_loss_pct, enabled=cfg.atr_stop_enabled)[0], 1e-3)
        if seg == "intraday":
            assert res[n]["LV.target.intra"] is None and res[n]["LV.stop.intra"] == 1.5 and res[n]["LV.trail.intra"] == 1.0
            continue
        target = targets.target_pct_for(seg, tr.px, hist, cfg.take_profit_pct)[0]
        assert same(res[n][f"LV.target.{t}"], 100 * target, 1e-3)
        pos = S.PaperPosition(tr.ticker, 1, tr.px, tr.when.to_pydatetime(), "", tr.px, 0.0, "", mode=seg, stop_price=round(tr.px * (1 - res[n][f"LV.stop.{t}"] / 100), 2),
                              target_price=round(tr.px * (1 + target), 2))
        reach = exits.trail_reach(pos, cfg)
        assert res[n][f"LV.trail_live.{t}"] is reach["live"] and same(res[n][f"LV.trail_need.{t}"], reach["need_pct"], 0.02)
        checks += 4
    if FT and S._segs(tr):                                                   # the batch's own program, one buy at a time, on the stock's whole history
        seg = S._segs(tr)[0]
        one = FT.run_trades({tr.ticker: FT.Stock(ctx.bars[tr.ticker])}, pd.DataFrame([dict(ticker=tr.ticker, seg=seg, day=tr.day, px=tr.px, ticket=tr.ticket)]), None, at_close=False)
        if len(one) and one.why[0] == "open":                                # today's rule has not sold: no result, but every rule is still compared
            r, t = one.iloc[0], TAG[seg]
            assert res[n][f"X00.{t}"] is None and res[n][f"X00.{t}.why"] == S.OPEN and res[n][f"S01.{t}"] is None
            for name in ("X03", "X08", "X12", "X14"):
                assert same(res[n][f"{name}.{t}.d"], 100 * (r[name] * r.get(name + "_put", 1.0) - r.base), 2e-3), (tr.key, name)
            checks += 4
        if len(one) and one.why[0] != "open":
            r, t = one.iloc[0], TAG[seg]
            assert same(res[n][f"X00.{t}"], 100 * r.base, 1e-3) and res[n][f"X00.{t}.why"] == S.ENDS[r.why]
            assert same(res[n][f"LV.stop.{t}"], 100 * r.stop, 1e-3)          # the batch's stop is the app's
            for name in ("X03", "X08", "X12", "X14"):
                if res[n][f"{name}.{t}"] is not None:
                    assert same(res[n][f"{name}.{t}"], 100 * r[name] * r.get(name + "_put", 1.0), 1e-3), (tr.key, name)
                    assert same(res[n][f"{name}.{t}.d"], res[n][f"{name}.{t}"] - res[n][f"X00.{t}"], 2e-3)
            checks += 5
fired = [k for k, v in run.fired.items() if v][:12] + [k for k, v in run.fired.items() if not v][:12]
assert len(fired) == 24
for ticker, j in fired:                                                      # the alarms: a 260-bar tail against the whole history
    whole = ctx.cut(ticker, ctx.bars[ticker].index[j])
    assert danger.evaluate_stock(whole, ext=S._panels(ctx, ticker, whole)) == run.fired[ticker, j], (ticker, j)
    assert "T12W_0094" not in run.fired[ticker, j]
    checks += 1
for (ticker, seg, j), got in list(run.scores.items())[::max(1, len(run.scores) // 40)]:      # the scores: a 320-bar tail against the whole history
    day = ctx.bars[ticker].index[j]
    whole = ctx.cut(ticker, day)
    want = scoring.score_for_mode(seg, ticker, whole, ctx.cut("^NSEI", day), {ticker: whole}, ctx.cfg(seg), missing=None)[0]
    assert same(got, want, 1e-9), (ticker, seg, j, got, want)
    checks += 1
assert not scoring._SCORING_CONTEXT                                          # left as it was found
def by_hand(tr, seg):
    """(stop price, target price) straight from the app's two functions on the whole history before the buy."""
    cfg, hist = ctx.cfg(seg), ctx.cut(tr.ticker, tr.day)
    stop = targets.stop_pct_for(seg, tr.px, hist, cfg.stop_loss_pct, enabled=bool(cfg.atr_stop_enabled))[0]
    return tr.px * (1 + stop), tr.px * (1 + targets.target_pct_for(seg, tr.px, hist, cfg.take_profit_pct)[0])


seen_kinds = dict.fromkeys(("STOP_LOSS", "TAKE_PROFIT", "MAX_HOLD", "TRAILING_STOP", "SCORE_DECAY", "alarm", "X00 stop", "X14", "X14 against, open"), 0)
for n, tr in enumerate(ctx.trades):                                          # real buys, each kind of sale by hand from the bars
    for seg in S._segs(tr):
        t, df, cfg = TAG[seg], ctx.bars[tr.ticker], ctx.cfg(seg)
        why, k, e, got = res[n][f"RP.why.{t}"], res[n][f"RP.days.{t}"], df.index.get_loc(tr.day), res[n][f"RP.net.{t}"]
        stop, target = by_hand(tr, seg)
        near = .012 / tr.px * 100 + 2e-3                                     # the app keeps its levels to the paisa
        o, h, l, c = (df[x].to_numpy() for x in ("Open", "High", "Low", "Close"))
        quiet = not res[n][f"RP.alarms.{t}"]
        if why in ("STOP_LOSS", "TAKE_PROFIT") and k and quiet:
            fill = min(stop, o[e + k]) if why == "STOP_LOSS" else max(target, o[e + k])
            assert l[e + k] <= stop + .01 if why == "STOP_LOSS" else h[e + k] >= target - .01 and (h[e + 1:e + k] < target).all()
            assert (l[e + 1:e + k] > stop).all() and same(got, 100 * (fill / tr.px - 1 - .0025), near), (tr.key, seg)
            seen_kinds[why] += 1
        elif why == "MAX_HOLD" and quiet:                                    # the first session at or past the limit, at its first price
            assert k == next(m for m in range(1, 400) if (df.index[e + m] - df.index[e]).days >= cfg.max_hold_days)
            assert same(got, 100 * (o[e + k] / tr.px - 1 - .0025), 2e-3), (tr.key, seg)
            seen_kinds[why] += 1
        elif why == "TRAILING_STOP" and quiet:                               # sold at the open, or at the trail under the highest price seen till then
            assert k >= 1
            fill, tr_pct = tr.px * (got / 100 + 1 + .0025), -cfg.trailing_stop_pct
            peak = max(tr.px, c[e], *h[e + 1:e + k], o[e + k])
            levels = [p * (1 - tr_pct * f) for p in (peak, max(peak, h[e + k])) for f in (1, .6)]
            tol = .012 + 1e-5 * tr.px                                        # the result is kept to a thousandth of a percent
            assert any(abs(fill - x) <= tol for x in (o[e + k], *levels)) and l[e + k] <= fill + tol and fill > stop - tol, (tr.key, seg, fill, levels)
            seen_kinds[why] += 1
        elif why == "SCORE_DECAY" and quiet:                                 # at the first price of the day the score is under the floor
            assert same(got, 100 * ((o[e + k] if k else c[e]) / tr.px - 1 - .0025), 2e-3), (tr.key, seg)
            if seen_kinds[why] < 12:
                for day, under in ((df.index[e + k], True), *(((df.index[e + k - 1], False),) if k else ())):
                    whole = ctx.cut(tr.ticker, day)
                    sc = scoring.score_for_mode(seg, tr.ticker, whole, ctx.cut("^NSEI", day), {tr.ticker: whole}, cfg, missing=None)[0]
                    assert (sc is not None and sc < cfg.score_decay_exit) is under, (tr.key, seg, day, sc)
            seen_kinds[why] += 1
        elif why == "STOP_LOSS" and k and k <= 30 and seen_kinds["alarm"] < 8:    # alarms moved the stop: the app's alarms day by day, the stop by hand
            leash, moved, half = max(abs(danger.TIGHTEN_PCT), abs(cfg.stop_loss_pct), (tr.px - stop) / tr.px), 0, False
            stop = round(stop, 2)
            for j in range(e, e + k + 1):
                whole, first = ctx.cut(tr.ticker, df.index[j]), tr.px if j == e else o[j]
                act = danger.plan(tr.ticker, danger.evaluate_stock(whole, ext=S._panels(ctx, tr.ticker, whole)), True).action
                half = half or act == "EXIT_HALF"
                if act == "TIGHTEN" and round(first * (1 - leash), 2) > stop:
                    stop, moved = round(first * (1 - leash), 2), moved + 1
                if j < e + k and not half:
                    assert (c[e] if j == e else l[j]) > stop, (tr.key, seg, j)
            if not half:
                assert moved == res[n][f"RP.alarms.{t}"] and l[e + k] <= stop and same(got, 100 * (min(stop, o[e + k]) / tr.px - 1 - .0025), 2e-3), (tr.key, seg)
                seen_kinds["alarm"] += 1
        if f"X00.{t}" not in res[n] or res[n][f"X00.{t}.why"] is None or not same(100 * (tr.px - stop) / tr.px, res[n][f"LV.stop.{t}"], .02):
            continue                                                         # (after an alarm check `stop` is the moved one: skipped)
        if res[n][f"X00.{t}.why"] == "STOP_LOSS":                            # the yardstick by hand: the first day at or under the stop, at the stop or the open
            j = e + 1 + int(np.argmax(l[e + 1:] <= stop))
            assert same(res[n][f"X00.{t}"], 100 * (min(stop, o[j]) / tr.px - 1 - .0025), near), (tr.key, seg)
            seen_kinds["X00 stop"] += 1
        calm = len(c) > e + 5 and l[e + 1:e + 6].min() > 1.005 * max(stop, h[e + 1:e + 6].max() * (1 + cfg.trailing_stop_pct)) and h[e + 1:e + 6].max() < .995 * target
        if calm and (df.index[e + 5] - df.index[e]).days < cfg.max_hold_days:  # five sessions in which no level is near: sold at the fifth close
            assert same(res[n][f"X14.{t}"], 100 * (c[e + 5] / tr.px - 1 - .0025), 2e-3), (tr.key, seg)
            seen_kinds["X14"] += 1
            if res[n][f"X00.{t}.why"] == S.OPEN:                             # today's rule still holds: both valued at the last price
                assert res[n][f"X00.{t}"] is None and same(res[n][f"X14.{t}.d"], 100 * (c[e + 5] - c[-1]) / tr.px, 2e-3), (tr.key, seg)
                seen_kinds["X14 against, open"] += 1
assert all(seen_kinds.values()), seen_kinds
checks += sum(seen_kinds.values())

# ---- a replay not yet sold: no result, said with its count, and still compared with today's rule
for seg in R4:
    t = TAG[seg]
    rows = [o for o in res if o.get(f"X00.{t}.why") is not None]
    still, rp_rows = sum(o[f"X00.{t}.why"] == S.OPEN for o in rows), [o for o in res if o.get(f"RP.why.{t}") is not None]
    rp_still = sum(o[f"RP.why.{t}"] == S.OPEN for o in rp_rows)
    for o in rows:
        assert (o[f"X00.{t}"] is None) is (o[f"X00.{t}.why"] == S.OPEN)
        for k in S.OTHER[seg]:
            if k.endswith(".d") and k[0] == "X":
                assert o[k] is not None, k                                   # every buy counts in "against today's rule"
    for start, count, total in (("The other sale rules, replayed to the last price", still, len(rows)), ("Today's sale rules replayed: not yet sold", rp_still, len(rp_rows))):
        note = [x for x in ctx.notes if x.startswith(start)]
        assert len(note) == 1 and (f"{core.LABELS[seg]} {count} of {total}" in note[0]) is bool(count), (seg, count, total, note)
# a buy with no segment whose text only the other segments write is never read as Momentum; a score already under the sale mark is left empty and said
none = [(tr, o) for tr, o in zip(ctx.trades, res) if tr.seg == ""]
assert none and all(tr.not_mom and "X00.mom" not in o and "LV.stop.mom" not in o and "X00.swing" in o and "LV.stop.swing" in o for tr, o in none)
unfit = {seg: sum(o.get(f"RP.net.{TAG[seg]}") is None and o.get(f"RP.why.{TAG[seg]}") is None for o in res if f"RP.why.{TAG[seg]}" in o) for seg in R4}
said = [x for x in ctx.notes if "already stood under the segment's sale mark" in x]
assert len(said) == 1 and sum(unfit.values()) > 50 and all((f"{core.LABELS[s]} {n}" in said[0]) is bool(n) for s, n in unfit.items()), (unfit, said)
assert not any(o.get(f"RP.why.{t}") == "SCORE_DECAY" and o[f"RP.days.{t}"] == 0 for o in res for t in TAG.values())
low = {True: 0, False: 0}                                                    # by the score before the buy alone, whatever the replay would have done next
for tr, o in zip(ctx.trades, res):
    for seg in S._segs(tr):
        got, known = ctx.extra["sale"].score(ctx, tr, seg, ctx.bars[tr.ticker].index.get_loc(tr.day))
        under = known and got < ctx.cfg(seg).score_decay_exit and tr.seg != "ocean" and not {"owner_pick", "ocean"} & set(tr.tags.split(","))
        assert (o[f"RP.why.{TAG[seg]}"] is None) is bool(under), (tr.key, seg, got)
        low[bool(under)] += 1
assert min(low.values()) > 50, low
for seg in R4:                                                               # against the real result every replay counts, the unsold at the last price
    t = TAG[seg]
    assert all((o[f"RP.diff.{t}"] is None) is (o[f"RP.why.{t}"] is None) for o in res if f"RP.why.{t}" in o), seg
assert all(BY[f"RP.why.{t}"].pair == f"RP.net.{t}" and BY[f"X00.{t}.why"].pair == f"X00.{t}" for t in ("mom", "short", "swing", "pos"))
assert {f.role for f in S.FORMULAS if f.id.split(".")[0] in ("X08", "X12", "S02")} == {"tested, not used"} and "in MARS as a switch" in BY["X08.mom"].rule
assert {f.role for f in S.FORMULAS if f.id.split(".")[0] in ("X01", "X14", "S01")} == {"not in MARS"}
assert all("on the buy day" in BY[k].exact for k in ("RP.net.short", "X00.short")) and "session after the buy" in BY["X14.short"].exact
assert sum(o.get("X00.mom.why") == S.OPEN for o in res) and sum(o.get("RP.why.mom") == S.OPEN for o in res)
mom = [tr for tr in ctx.trades if R4[0] in S._segs(tr)]                      # the average over every Momentum buy, sold or not, against the batch's own run
d = FT.run_trades(ctx.extra["ft_stocks"], pd.DataFrame([dict(ticker=x.ticker, seg=R4[0], day=x.day, px=x.px, ticket=x.ticket) for x in mom]), None, at_close=False)
shown = [o["X14.mom.d"] for o in res if o.get("X14.mom.d") is not None]
assert len(d) == len(shown) > (d.why != "open").sum() and same(np.mean(shown), 100 * (d.X14 - d.base).mean(), 2e-3)
assert abs(np.mean(shown) - 100 * (d.X14 - d.base)[d.why != "open"].mean()) > .5          # the sold ones alone flatter the early sale: that average is not shown
for f in S.FORMULAS:
    if f.id.startswith("RP.diff"):
        assert "valued at the last price here, so it counts too: only the buys left empty" in f.exact and "every buy" not in f.exact and "has no result" not in f.exact, f.id
    if f.id.startswith("RP.days"):
        assert "the longest holds are missing" in f.exact, f.id
    if f.id.startswith(("RP.", "X")):                                        # what is counted with all buys in view
        assert ("only when nothing rules Momentum out" in f.exact) is (f.where == "Momentum") is ("ones with no segment on file" not in f.exact), f.id
    assert "MARS would not have bought" not in f.exact, f.id
    if (f.id.startswith("RP.net") or f.id[:2] in ("X0", "X1")) and not f.id.endswith(".d"):
        assert "not yet sold at the last price has no result" in f.exact, f.id
    if f.id[0] == "X" and f.id.endswith(".d"):
        assert "valued at the last price, on both sides" in f.exact, f.id
    assert f.after is (f.stage == "Sale rules"), f.id                        # outcomes and replays use prices from the buy day on; levels do not
checks += 3

# ---- the 12-year sentences against the batch's own result file
panel = {(r["rule"], r["half"]): r for r in csv.DictReader(open(S.BATCH / "panel" / "result.csv"))}
for name in (*FT.EXITS, *S.SIZES):
    rec = {f.record for f in S.FORMULAS if f.id.split(".")[0] == name}
    if (name, "first") not in panel:                                         # a rule for Short and Swing only: the 12 years of Momentum buys never tried it
        assert rec == {""} and "nifty200_momentum" not in S._for(name), name
        continue
    assert len(rec) == 1 and all(rec), name
    rec = rec.pop()
    a, b = (float(panel[name, h]["gain_pts"]) for h in ("first", "second"))
    assert f"{a:+.2f} and {b:+.2f} points" in rec, (name, rec)
    if name in S.MORE_MONEY:                                                 # read here in % of the first ticket: the record must give that unit too
        fa, fb = (float(panel[name, h]["per_first_ticket_pct"]) - float(panel[name, h]["all_pct"]) for h in ("first", "second"))
        assert f"in % of the first ticket as here: {fa:+.2f} and {fb:+.2f} points" in rec and "each rupee put in" in rec, (name, rec)
        assert all("% of the first ticket" in f.exact for f in S.FORMULAS if f.id.split(".")[0] == name)
    else:
        assert "first ticket" not in rec and panel[name, "first"].get("per_first_ticket_pct") in ("", panel[name, "first"]["kept_pct"]), name
assert "+0.34 and +1.04" in BY["X12.mom"].record and "-0.16 and -0.03" in BY["X13.mom"].record and "+0.43 and +0.38" in BY["X08.mom"].record
assert "flat +20% target" in BY["LV.target.mom"].record and "once the price has been above the buy price" in BY["X02.mom"].rule and BY["X03.mom"].rule.endswith("buy price")
assert "the yardstick's own" in BY["S02.mom"].exact and all(same(o["S02.mom"], o["X00.mom"]) for o in res if "S02.mom" in o)
for seg, share in (("short", "20%"), ("swing", "30%"), ("positional", "45%")):   # the score parts no offline run can read are said, with their weight
    assert f"{share} of the {core.LABELS[seg]} score is counted as a neutral 50" in BY[f"RP.why.{TAG[seg]}"].exact
    assert same(sum(scoring.weights_for(seg)[x] for x in S.NEUTRAL), float(share[:-1]) / 100, 1e-9)
assert "neutral 50" not in BY["RP.why.mom"].exact and [x for x in ctx.notes if "is counted as a neutral 50" in x and "45% of the Positional score" in x]
checks += 6

# ---- the owner's own numbers: levels and today's-rules replay follow them, the other rules keep the standard ones, and it is said
n = next(i for i, x in enumerate(ctx.trades) if x.seg == "nifty200_momentum" and res[i]["X00.mom"] is not None)
c5 = core.Ctx(ctx.bars, ctx.nifty, ctx.vix, [ctx.trades[n]], {"_segments": {"nifty200_momentum": {"stop_loss_pct": -.08, "trailing_stop_pct": -.10}}}, ctx.panel)
o5 = S.compute(c5, ctx.trades[n])
assert o5["LV.trail.mom"] == 10.0 and o5["LV.stop.mom"] >= 8.0 > res[n]["LV.stop.mom"] and same(o5["X00.mom"], res[n]["X00.mom"]) and same(o5["X14.mom.d"], res[n]["X14.mom.d"])
said = [x for x in c5.notes if x.startswith("Your stored settings differ")]
assert len(said) == 1 and "Momentum: stop 8.0% against 5.0%, trail 10.0% against 15.0%" in said[0] and "X00" in said[0], c5.notes
assert o5["LV.stop_how.mom"] in ("2 x ATR", "the 8% floor (2 x ATR is narrower)") and "5%" not in o5["LV.stop_how.mom"]
half = core.Ctx(ctx.bars, ctx.nifty, ctx.vix, ctx.trades, {"_segments": {"nifty200_momentum": {"stop_loss_pct": -.075}}}, ctx.panel)       # a floor with a half
assert "the 7.5% floor (2 x ATR is narrower)" in {S._levels(half, x)["LV.stop_how.mom"] for x in ctx.trades if x.seg == "nifty200_momentum"}
c7 = core.Ctx(ctx.bars, ctx.nifty, ctx.vix, [ctx.trades[n]], {"stop_on_close_enabled": True, "pyramid_enabled": True}, ctx.panel)       # switches no replay follows are said
S.prepare(c7)
said = [x for x in c7.notes if x.startswith("Your stored settings differ")]
assert len(said) == 1 and said[0].count("NOT followed here") >= 2 and "judged on the day's close is switched on" in said[0] and "Swing: the stop judged" not in said[0], c7.notes
assert not [x for x in ctx.notes if x.startswith("Your stored settings differ")] and "standard numbers" in BY["X00.mom"].name and "standard numbers" in BY["X14.mom.d"].exact
checks += 3

# ---- a sale the session after the buy: a level the two prices did not touch is not known, never a no
blurred = 0
for tr, o in zip(ctx.trades, res):
    for seg in S._segs(tr):
        t = TAG[seg]
        hits = o[f"OUT.stop_hit.{t}"], o[f"OUT.target_hit.{t}"]
        if o["OUT.sessions"] is None or o["OUT.sessions"] < 1:
            assert hits == (None, None)
        elif o["OUT.sessions"] == 1:
            low, high = 100 * (min(tr.px, tr.out_px) / tr.px - 1), 100 * (max(tr.px, tr.out_px) / tr.px - 1)     # all that is known: the buy and the sale price
            assert hits == (True if low <= -o[f"LV.stop.{t}"] else None, True if high >= o[f"LV.target.{t}"] else None), (tr.key, hits)
        else:                                                                # a whole session between: a no, unless only an edge bar reached the level
            d_ = ctx.bars[tr.ticker]
            two = d_.loc[[tr.day, tr.out.normalize()]]
            edge = 100 * (two.Low.min() / tr.px - 1) <= -o[f"LV.stop.{t}"], 100 * (two.High.max() / tr.px - 1) >= o[f"LV.target.{t}"]
            assert all((h is None) <= e_ and (h is not False or not e_) for h, e_ in zip(hits, edge)), (tr.key, hits, edge)
            blurred = blurred + sum(h is None for h in hits)
assert sum(o["OUT.sessions"] == 1 for o in res) >= 5 and blurred >= 1
checks += 1
tr = next(t for t in ctx.trades if t.held > 5)                               # the outcome of one buy, by hand
df, out = ctx.bars[tr.ticker], res[ctx.trades.index(tr)]
i, j = df.index.get_loc(tr.day), df.index.get_loc(tr.out.normalize())
assert out["OUT.sessions"] == j - i and same(out["OUT.after5"], 100 * (df.Close.iloc[j + 5] / tr.out_px - 1), 1e-3)
assert same(out["OUT.best"], 100 * (max(tr.px, tr.out_px, df.High.iloc[i + 1:j].max()) / tr.px - 1), 1e-3)
assert same(out["OUT.worst"], 100 * (min(tr.px, tr.out_px, df.Low.iloc[i + 1:j].min()) / tr.px - 1), 1e-3)
assert out["OUT.back"] is (bool(df.Close.iloc[j + 1:j + 21].max() > tr.px) if tr.out_px < tr.px else None)
assert all((o["OUT.back"] is None) or t.out_px < t.raw_px for t, o in zip(ctx.trades, res)) and sum(o["OUT.back"] is not None for o in res) > 40
told = [(tr, res[n]) for n, tr in enumerate(ctx.trades) if tr.seg in R4 and res[n][f"X00.{TAG[tr.seg]}"] is not None]
base, risk, sized = (np.array([o[f"{k}.{TAG[t.seg]}"] for t, o in told]) for k in ("X00", "LV.stop", "S01"))
assert same(sized.mean(), (base / risk).sum() / (1 / risk).sum(), 2e-3)     # equal rupee risk: the same total money, shared by 1 / stop
assert same(np.mean([o[f"S02.{TAG[t.seg]}.d"] for t, o in told]) + np.mean([o[f"X00.{TAG[t.seg]}"] - o[f"S02.{TAG[t.seg]}.d"] for t, o in told]), base.mean(), 2e-3)
checks += 6

# ---- made-up price paths: each must end the way the rules say
UP, DOWN = np.tile([.006, -.004], 200), np.tile([-.006, .002], 200)


def made(after, seg="nifty200_momentum", before=UP, spread=.004, gap=None, spike=None, alarms=None, tags="", score=66.0, first=0.0, known=True):
    """One stock on made-up prices: daily moves `before` the buy day, `first` on it (bought at its open) and `after` it.
    `gap` opens a later day off the close before it, `spike` lifts a later day's high;
    `alarms` = {days after the buy: alarm ids}, else the danger layer is off. `known` False = the segment is not on file (read as `seg`)."""
    c = 100 * np.cumprod(1 + np.r_[before, first, after])
    o, e = np.r_[c[0], c[:-1]], len(before)
    for k, move in (gap or {}).items():
        o[e + k] = c[e + k - 1] * (1 + move)
    days = pd.bdate_range("2024-01-01", periods=len(c))
    df = pd.DataFrame(dict(Open=o, High=np.maximum(o, c) * (1 + spread), Low=np.minimum(o, c) * (1 - spread), Close=c, Volume=1e6), index=days)
    for k, lift in (spike or {}).items():
        df.iloc[e + k, 1] *= 1 + lift
    level = 2e4 * np.cumprod(1 + np.resize([.003, -.003], len(c)))
    nifty = pd.DataFrame(dict(Open=level, High=level * 1.004, Low=level * .996, Close=level, Volume=0.0), index=days)
    px = float(o[e])
    tr = core.Trade(key="MADE", ticker="MADE.NS", seg=seg if known else "", when=days[e] + pd.Timedelta(hours=9, minutes=22), day=days[e], raw_px=px, px=px, qty=1000, ticket=1000 * px,
                    out=days[e + 1] + pd.Timedelta(hours=15), out_px=float(c[e + 1]), net=0.0, actual=0.0, reason="OWNER_SELL", reasons=("OWNER_SELL",), entry_score=score, tags=tags)
    c4 = core.Ctx({"MADE.NS": df}, nifty, None, [tr], {} if alarms is not None else {"danger_layer_enabled": False})
    S.prepare(c4).fired.update({("MADE.NS", n): (alarms or {}).get(n - e, []) for n in range(len(df) + 1)})
    out, t = S.compute(c4, tr), TAG[seg]
    assert not [n for n in c4.notes if "could not" in n], c4.notes
    pos = S._position(c4, tr, seg, c4.cut("MADE.NS", tr.day))
    return (out[f"RP.why.{t}"], out[f"RP.net.{t}"], out[f"RP.days.{t}"], out[f"RP.alarms.{t}"]), df, e, px, pos, out


net = lambda fill, px: round(100 * (fill / px - 1 - .0025), 3)               # noqa: E731
got, df, e, px, pos, out = made([-.07, 0, 0])                                # a fall through the stop inside a day: sold at the stop
assert got == ("STOP_LOSS", net(pos.stop_price, px), 1, 0) and same(pos.stop_price, .95 * px, .01), got
assert out["X00.mom.why"] == "STOP_LOSS" and same(out["X00.mom"], got[1], .02) and out["OUT.best"] == 0.0 and out["RP.diff.mom"] == got[1]
got, df, e, px, pos, _ = made([0, 0], first=-.07)                            # the buy day itself closes under the stop: sold that day, at the stop
assert got == ("STOP_LOSS", net(pos.stop_price, px), 0, 0), got
got, df, e, px, pos, _ = made([-.10, 0, 0], gap={1: -.10})                   # a gap under the stop: sold at the open
assert got == ("STOP_LOSS", net(df.Open.iloc[e + 1], px), 1, 0) and got[1] < -10, got
got, df, e, px, pos, _ = made([.03] * 5)                                     # a rise through the target: sold at the target
assert got == ("TAKE_PROFIT", net(pos.target_price, px), 4, 0) and df.Open.iloc[e + 4] < pos.target_price <= df.High.iloc[e + 4], got
got, df, e, px, pos, _ = made([.02] * 4 + [-.03] * 4, "swing", spread=.012, tags="owner_pick", score=None)     # up 8%, then down: the trail sells first
level = df.High.iloc[e + 4] * .92
assert got == ("TRAILING_STOP", net(level, px), 6, 0) and pos.stop_price < df.Low.iloc[e + 6] <= level < pos.target_price, got
got, df, e, px, pos, _ = made([.002, -.002] * 15, "swing", tags="owner_pick")                                   # flat: Swing's 20 calendar days run out
k = next(n for n in range(40) if (df.index[e + n] - df.index[e]).days >= 20)
assert got == ("MAX_HOLD", net(df.Open.iloc[e + k], px), k, 0), got
got, df, e, px, pos, _ = made([-.01] * 4 + [0] * 3, "swing")                   # a slow fall that stays above the stop: Swing's score falls under 45
assert got == ("SCORE_DECAY", net(df.Open.iloc[e + 3], px), 3, 0) and df.Low.iloc[e + 1:e + 4].min() > pos.stop_price, got
assert made([-.01] * 4 + [0] * 3, "swing", tags="owner_pick")[0] == (S.OPEN, None, None, 0)       # the owner's own buy is never sold on its score
got, df, e, px, pos, _ = made([0, 0, 0], before=DOWN)                        # a Momentum score under 40 before the buy: the first check would sell it
assert got == (None, None, None, None) and _["RP.diff.mom"] is None, got      # it would never have been bought: no sale rule is judged on it
assert made([0, 0, 0], first=-.07, before=DOWN)[0] == (None,) * 4             # also when that first day closes under the stop: not the losers alone
got, df, e, px, pos, out = made([.001] * 5)                                  # nothing happens before the bars end
assert got == (S.OPEN, None, None, 0) and same(out["RP.diff.mom"], net(df.Close.iloc[-1], px), 2e-3) and out["X00.mom"] is None and out["X00.mom.why"] == S.OPEN, got
assert out["X14.mom"] is not None and same(out["X14.mom.d"], 0.0) and out["S01.mom"] is None      # the 5-session rule has sold, today's rule not: both at the same last close
assert (out["OUT.stop_hit.mom"], out["OUT.target_hit.mom"]) == (None, None) and out["OUT.sessions"] == 1          # sold the next session: no whole day to read
got, df, e, px, pos, out = made([.001] * 5 + [.01] * 3)                      # the same, and the price rises on after session 5
assert got[0] == S.OPEN and out["X00.mom"] is None and same(out["X14.mom"], net(df.Close.iloc[e + 5], px), 2e-3)
assert same(out["X14.mom.d"], 100 * (df.Close.iloc[e + 5] - df.Close.iloc[-1]) / px, 2e-3) and out["X14.mom.d"] < -2       # selling early gave the rise away: it shows
got, df, e, px, pos, out = made([-.07, 0, 0])                                # sold the next session under the stop: the two prices say yes for the stop
assert (out["OUT.stop_hit.mom"], out["OUT.target_hit.mom"]) == (True, None), out
got, df, e, px, pos, out = made([.001] * 5, before=np.tile([.001, -.0005], 200), spread=.0005)                         # a very quiet stock: target at its 10% floor
assert out["LV.target.mom"] == 10.0 and out["LV.stop.mom"] == 5.0 and out["LV.trail_live.mom"] is False and out["LV.trail_need.mom"] > 10, out
out = made([.001] * 5, "swing", before=np.tile([.001, -.0005], 200), spread=.0005)[5]                               # the same for Swing: target at its 3% floor
assert out["LV.target.swing"] == 3.0 and out["LV.trail_live.swing"] is False and out["LV.trail_need.swing"] > 3, out
for seg, own in (("short", -.40), ("positional", -.60)):                     # Short and Positional: only the owner's own, far wider trail can never sell first
    i = next(i for i, x in enumerate(ctx.trades) if seg in ctx.segs_for(x))
    c6 = core.Ctx(ctx.bars, ctx.nifty, ctx.vix, [ctx.trades[i]], {"_segments": {seg: {"trailing_stop_pct": own}}}, ctx.panel)
    assert S._levels(c6, ctx.trades[i])[f"LV.trail_live.{TAG[seg]}"] is False and res[i][f"LV.trail_live.{TAG[seg]}"] is True
tight = made([.02] * 4 + [-.03] * 4, "swing", spread=.012, tags="owner_pick", score=99.0)                             # the score has fallen 15 points since the buy
assert tight[0] == ("TRAILING_STOP", net(tight[1].High.iloc[tight[2] + 4] * (1 - .08 * .6), tight[3]), 5, 0), tight[0]   # on file as Swing: the trail is 0.6 as wide
loose = made([.02] * 4 + [-.03] * 4, "swing", spread=.012, tags="owner_pick", score=99.0, known=False)                # the same buy, its segment not on file
assert loose[0] == ("TRAILING_STOP", net(loose[1].High.iloc[loose[2] + 4] * .92, loose[3]), 6, 0), loose[0]            # an entry score on no known scale tightens nothing
assert loose[0] == made([.02] * 4 + [-.03] * 4, "swing", spread=.012, tags="owner_pick", score=None)[0]
got, df, e, px, pos, _ = made([.03, -.06, 0], alarms={2: ["T12W_0091"]})     # one alarm: the stop moves up to 5% under the day's first price
moved = round(df.Open.iloc[e + 2] * .95, 2)
assert got == ("STOP_LOSS", net(moved, px), 2, 1) and moved > pos.stop_price, got
assert made([.03, -.06, 0], alarms={})[0][0] != "STOP_LOSS"                  # without the alarm the same fall stays above the stop
got, df, e, px, pos, _ = made([.02, -.10, 0], gap={2: -.10}, alarms={1: ["T12W_0091", "T12W_0068"]})          # two alarms: half is sold at the day's first price
assert got == ("STOP_LOSS", net((df.Open.iloc[e + 1] + df.Open.iloc[e + 2]) / 2, px), 2, 1), got
got, df, e, px, pos, _ = made([0, 0], "short", spike={1: .05}, tags="owner_pick", score=None)                 # up 5% and back inside one day: Short's 4% trail
assert got == ("TRAILING_STOP", net(df.High.iloc[e + 1] * .96, px), 1, 0) and df.High.iloc[e + 1] < pos.target_price, got
checks += 24

# ---- how much of each reading is empty
print(f"{'reading':16s} buys empty")
groups = {}
for f in S.FORMULAS:
    have = [o[f.id] for o in res if f.id in o]
    none = sum(v is None for v in have)
    key = f.id.split(".")[0] if f.id[0] in "LOR" else "X00" if f.id.startswith("X00") else "X,S"
    g = groups.setdefault(key, [0, 0])
    g[0], g[1] = g[0] + none, g[1] + len(have)
    print(f"{f.id:16s} {len(have):4d} {100 * none / max(1, len(have)):5.0f}%")
    assert have, f.id
print("by hand on real buys:", seen_kinds)
print({k: f"{100 * a / b:.0f}% empty of {b}" for k, (a, b) in groups.items()}, "| hand checks", checks, "| alarm days read", len(run.fired), "| scores read", len(run.scores))
print(f"{len(ctx.trades)} test buys in {secs:.1f} s")
print(f"OK {len(S.FORMULAS)} {secs:.1f}")
