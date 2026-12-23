"""The formulas the Upgrade Table marks "not in MARS", tested on a list of trades.

One program for two universes: the 12-year panel (run_panel.py) and the owner's own closed
trades (the Colab notebook carries this file as text). The rules, their settings and the way a
result is read were fixed in PLAN.md before the first run. Needs numpy and pandas only.
"""
import math

import numpy as np
import pandas as pd

COST = 0.0025                       # one round trip: charges and slippage, share of the ticket
FLOOR = 62.0
#: live exit numbers per segment (trading/modes.py, trading/targets.py, 24 Dec 2026)
SEG = {
    "nifty200_momentum": dict(stop=.05, target=.20, trail=.15, hold=200, k=8.0, lo=.10, hi=.60, atr_stop=True),
    "short": dict(stop=.03, target=.06, trail=.04, hold=63, k=5.0, lo=.05, hi=.35, atr_stop=False),
    "swing": dict(stop=.05, target=.10, trail=.08, hold=20, k=4.0, lo=.03, hi=.20, atr_stop=False),
    "positional": dict(stop=.10, target=.25, trail=.12, hold=252, k=10.0, lo=.10, hi=.60, atr_stop=False),
}


# ------------------------------------------------------------------ indicators
def _wilder(x, n):
    out = np.full(len(x), np.nan)
    if len(x) < n + 1:
        return out
    out[n] = np.nanmean(x[1:n + 1])
    for i in range(n + 1, len(x)):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def true_range(h, l, c):
    prev = np.r_[np.nan, c[:-1]]
    return np.fmax(h - l, np.fmax(np.abs(h - prev), np.abs(l - prev)))


def supertrend(h, l, c, n, mult):
    """+1 above the line, -1 below, nan while the range is unknown."""
    a = _wilder(true_range(h, l, c), n)
    mid = (h + l) / 2
    up, dn = mid + mult * a, mid - mult * a
    d = np.full(len(c), np.nan)
    fu = fd = np.nan
    for i in range(len(c)):
        if np.isnan(a[i]):
            continue
        if np.isnan(fu):
            fu, fd, d[i] = up[i], dn[i], 1.0 if c[i] >= mid[i] else -1.0
            continue
        fu = up[i] if up[i] < fu or c[i - 1] > fu else fu
        fd = dn[i] if dn[i] > fd or c[i - 1] < fd else fd
        d[i] = (1.0 if c[i] > fu else -1.0) if d[i - 1] < 0 else (-1.0 if c[i] < fd else 1.0)
    return d


def adx(h, l, c, n=14):
    up, dn = np.r_[np.nan, np.diff(h)], np.r_[np.nan, -np.diff(l)]
    plus = np.where((up > dn) & (up > 0), up, 0.0)
    minus = np.where((dn > up) & (dn > 0), dn, 0.0)
    a = _wilder(true_range(h, l, c), n)
    with np.errstate(all="ignore"):
        pdi, mdi = 100 * _wilder(plus, n) / a, 100 * _wilder(minus, n) / a
        dx = 100 * np.abs(pdi - mdi) / (pdi + mdi)
    out = np.full(len(c), np.nan)
    ok = np.where(~np.isnan(dx))[0]
    if len(ok) > n:
        out[ok[0]:] = _wilder(dx[ok[0]:], n)
    return out


def _roll(x, n, how):
    return getattr(pd.Series(x).rolling(n, min_periods=n), how)().to_numpy()


def _shift(x, n):
    return np.r_[np.full(n, np.nan), x[:-n]] if n < len(x) else np.full(len(x), np.nan)


def _ema(x, n):
    out = pd.Series(x).ewm(span=n, adjust=False).mean().to_numpy(copy=True)
    out[:n] = np.nan
    return out


def _period_trend(df, rule):
    """Weekly or monthly Supertrend(20,2) as known at each day's close: completed periods only."""
    how = {"High": "max", "Low": "min", "Close": "last"}
    try:
        g = df.resample(rule).agg(how).dropna()
    except ValueError:                              # pandas before 2.2 calls the month's end "M"
        g = df.resample("M").agg(how).dropna()
    d = pd.Series(supertrend(g.High.to_numpy(), g.Low.to_numpy(), g.Close.to_numpy(), 20, 2.0), index=g.index)
    return d.reindex(df.index, method="ffill").to_numpy()


def score_parts(c, v):
    """The live Momentum score: 65% return over volatility, 35% quality."""
    r = np.r_[np.nan, c[1:] / c[:-1] - 1]
    y = math.sqrt(252)
    s6 = (c / _shift(c, 126) - 1) / (_roll(r, 125, "std") * y)
    s12 = (c / _shift(c, 252) - 1) / (_roll(r, 251, "std") * y)
    mom = np.clip(50 + (s6 + s12) / 2 * 25, 0, 100)
    vol63 = _roll(r, 63, "std") * y * 100
    adv = _roll(v, 20, "mean")
    liq = np.select([adv > 1e6, adv > 3e5, adv > 1e5], [90.0, 70.0, 55.0], 30.0)
    q = np.round((np.clip(100 - (vol63 - 10) * 1.7, 0, 100) + liq) / 2, 2)
    return r, mom, q


class Stock:
    """One stock's daily bars and everything the rules read from them."""

    def __init__(self, df, delivery=None):
        df = df[["Open", "High", "Low", "Close", "Volume"]].astype(float)
        df = df[(df[["Open", "High", "Low", "Close"]] > 0).all(axis=1)]
        self.index = df.index
        o, h, l, c, v = (df[k].to_numpy() for k in df.columns)
        self.o, self.h, self.l, self.c, self.v = o, h, l, c, v
        self.days = df.index.to_numpy().astype("datetime64[D]")
        r, mom, q = score_parts(c, v)
        y = math.sqrt(252)
        self.r = r
        blend = lambda m: np.round(.65 * m + .35 * q, 2)            # noqa: E731
        self.score = blend(mom)
        tr = true_range(h, l, c)
        self.atr14, self.atr22 = _roll(tr, 14, "mean"), _roll(tr, 22, "mean")
        self.vol12 = _roll(r, 251, "std") * y
        s20, s50, s200 = (_roll(c, n, "mean") for n in (20, 50, 200))
        self.t = t = {}
        nan = lambda cond, *need: np.where(np.any([np.isnan(x) for x in need], axis=0), np.nan, cond)   # noqa: E731
        # E01: returns to 21 sessions ago
        r21 = _shift(r, 21)
        a6 = (_shift(c, 21) / _shift(c, 126) - 1) / (_roll(r21, 105, "std") * y)
        a12 = (_shift(c, 21) / _shift(c, 252) - 1) / (_roll(r21, 231, "std") * y)
        m01 = blend(np.clip(50 + (a6 + a12) / 2 * 25, 0, 100))
        t["E01"] = nan(m01 >= FLOOR, m01)
        down = np.where(r < 0, r, 0.0) ** 2
        down[0] = np.nan
        b6 = (c / _shift(c, 126) - 1) / (np.sqrt(2 * _roll(down, 125, "mean")) * y)
        b12 = (c / _shift(c, 252) - 1) / (np.sqrt(2 * _roll(down, 251, "mean")) * y)
        m02 = blend(np.clip(50 + (b6 + b12) / 2 * 25, 0, 100))
        t["E02"] = nan(m02 >= FLOOR, m02)
        low5 = _roll(_shift(self.score, 1), 5, "min")
        t["E03"] = nan((self.score >= FLOOR) & (low5 < FLOOR), self.score, low5)
        above = (c > s200).astype(float)
        t["E04"] = nan(_roll(above, 10, "sum") == 10, s200, _shift(s200, 9))
        w, m = _period_trend(df, "W-FRI"), _period_trend(df, "ME")
        t["E05"] = nan((w > 0) & (m > 0), w, m)
        t["E06"] = nan(self.vol12 <= .60, self.vol12)
        prev = _shift(c, 1)
        downvol = np.where(c < prev, v, 0.0)
        pivot = (c > prev) & (v > _shift(_roll(downvol, 10, "max"), 1)) & (c > s50)
        t["E08"] = nan(_roll(pivot.astype(float), 5, "max") > 0, s50)
        e = {n: _ema(c, n) for n in (12, 20, 26, 50, 100, 300)}
        t["E09"] = nan(e[100] > e[300], e[300])
        t["E10"] = nan(e[12] > e[26], e[26])
        macd = e[12] - e[26]
        sig = pd.Series(macd).ewm(span=9, adjust=False).mean().to_numpy()
        t["E11"] = nan(macd > sig, macd, sig)
        a20 = _roll(tr, 20, "mean")
        t["E12"] = nan(a20 > _shift(a20, 40), _shift(a20, 40))
        hc = (o + h + l + c) / 4
        ho = np.empty(len(c))
        for i in range(len(c)):
            ho[i] = (o[i] + c[i]) / 2 if i == 0 else (ho[i - 1] + hc[i - 1]) / 2
        hh, hl = np.maximum(h, np.maximum(ho, hc)), np.minimum(l, np.minimum(ho, hc))
        ax = adx(hh, hl, hc)
        h20, h50 = _ema(hc, 20), _ema(hc, 50)
        t["E13"] = nan((h20 > h50) & (ax >= 25) & (hc > ho), h50, ax)
        s5 = _roll(c, 5, "mean")
        up = (s5 > s50).astype(float)
        t["E15"] = nan((up == 1) & (_roll(_shift(up, 1), 5, "min") == 0), _shift(s50, 5))
        t["E16"] = nan((c <= 1.08 * s20) & (c / _shift(c, 5) - 1 <= .15), s20)
        t["E17"] = (c >= 50).astype(float)
        adv5 = _roll(c * v, 5, "mean")
        t["E18"] = nan(150000 <= .02 * adv5, adv5)
        t["E20"] = nan((c / _shift(c, 20) - 1 > 0) & (c > s50), s50)
        self.s50 = s50
        self.st10 = supertrend(h, l, c, 10, 3.0)
        if delivery is not None:
            d = delivery.reindex(df.index).to_numpy(dtype=float)
            avg = pd.Series(d).rolling(20, min_periods=15).mean().to_numpy()
            t["E19"] = nan(avg >= 25, avg)

    def at(self, day):
        """Index of the last bar on or before a day, or -1."""
        return int(np.searchsorted(self.days, np.datetime64(day, "D"), side="right")) - 1

    def pullback(self, i):
        if i < 60 or np.isnan(self.s50[i]):
            return np.nan
        h, l = self.h[i - 59:i + 1], self.l[i - 59:i + 1]
        top = int(np.argmax(h))
        low = float(l[:top + 1].min())
        return float((h[top] - self.c[i]) >= .25 * (h[top] - low) and self.c[i] > self.s50[i])


# ------------------------------------------------------------------ one trade, replayed
def levels(s, i, px, seg):
    """(stop distance, target distance, ATR in rupees) a buy gets at bar i."""
    p, a = SEG[seg], s.atr14[i]
    if np.isnan(a) or a <= 0:
        return p["stop"], p["target"], p["target"] / p["k"] * px
    stop = min(max(p["stop"], 2 * a / px), .15) if p["atr_stop"] else p["stop"]
    return stop, min(max(p["k"] * a / px, p["lo"]), p["hi"]), a


def replay(s, e, px, seg, lev, x=None):
    """Net result of one buy at bar e for px as a share of the money put in; how it ended; sessions; tickets put in.

    Bars after e only. A gap through a level fills at the open; stop before target on one day;
    the highest price counts from the day after it was made. x = the changed exit rule."""
    p, (sd, td, a) = SEG[seg], lev
    x = x or {}
    stop, tgt, peak = px * (1 - sd), px * (1 + td), px
    trail, arm = p["trail"], x.get("arm", 0.0)
    left, got, put = 1.0, 0.0, 1.0           # shares left, money back, money in (tickets of 1 = px)
    parts = list(x.get("parts", ()))         # [(gain, share of the ticket)]
    adds = list(x.get("adds", ()))           # [(gain, share)]
    avg = x.get("avg_down", False)
    hard = px * (1 - 2 * sd)
    last, eps = len(s.c) - 1, 1e-9 * px
    for j in range(e + 1, last + 1):
        o, h, l, c = s.o[j], s.h[j] + eps, s.l[j] - eps, s.c[j]      # a level exactly touched is touched
        floor, why = stop, "stop"
        if x.get("on_close"):
            floor = hard
        if trail and peak > px * (1 + arm):
            lv = peak * (1 - trail)
            if x.get("chandelier"):
                lv = s.h[max(0, j - 22):j].max() - 3 * s.atr22[j - 1]
            if lv > floor:
                floor, why = lv, "trail"
        if avg and o > floor and l <= px * (1 - sd / 2):
            p2 = min(o, px * (1 - sd / 2))
            half = .5 * px / p2                         # shares bought with half a ticket
            stop = (left * px + half * p2 - sd * px) / (left + half)
            left, put, avg = left + half, put + .5, False
            if stop > floor:                            # on the way down the closer stop comes next, the same day too
                floor, why = min(stop, p2), "stop"
        if o <= floor or l <= floor:
            got += left * (o if o <= floor else floor) / px
            return got / put - 1 - COST, why, j - e, put
        while adds and h >= px * (1 + adds[0][0]):
            p2 = max(o, px * (1 + adds[0][0]))
            left, put = left + adds[0][1] * px / p2, put + adds[0][1]
            adds.pop(0)
        while parts and h >= px * (1 + parts[0][0]):
            got += parts[0][1] * max(o, px * (1 + parts[0][0])) / px
            left -= parts[0][1]
            parts.pop(0)
        if h >= tgt:
            if x.get("run_on"):
                stop, tgt = max(stop, tgt - a), math.inf
            elif not x.get("no_target"):
                got += left * max(o, tgt) / px
                return got / put - 1 - COST, "target", j - e, put
        peak = max(peak, h)
        if x.get("even") is not None and peak >= px * (1 + x["even"]):
            stop = max(stop, px * (1 + COST))
        if x.get("even_atr") and peak >= px + x["even_atr"] * a:
            stop = max(stop, px * (1 + COST))
        if x.get("lock") and peak >= px * 1.10:
            stop = max(stop, px * (1.05 + .05 * math.floor((peak / px - 1.10) / .05 + 1e-9)))
        n = j - e
        if (x.get("on_close") and c <= stop) or (x.get("st") and peak > px and s.st10[j] < 0) \
                or (x.get("slow") == n and c < px * (1 + sd)) or x.get("days") == n \
                or (s.days[j] - s.days[e]).astype(int) >= p["hold"]:
            got += left * c / px
            return got / put - 1 - COST, "close", n, put
    got += left * s.c[last] / px
    return got / put - 1 - COST, "open", last - e, put


def obvious_stop(s, i, px, sd):
    """X09: a stop just under a level everyone sees goes half a percent under it."""
    stop = px * (1 - sd)
    step = 5 * 10 ** max(0, math.floor(math.log10(px)) - 2)              # 5 under Rs 1,000, 50 under Rs 10,000
    marks = [s.l[max(0, i - 9):i + 1].min(), s.l[i], math.ceil(stop / step) * step]
    near = [m for m in marks if 0 <= m - stop <= .005 * px]
    return 1 - min(near) * .995 / px if near else sd


EXITS = {
    "X01": dict(even_atr=1.0), "X01b": dict(even=.05), "X01c": dict(even=.08), "X02": dict(chandelier=True),
    "X03": dict(st=True, trail_off=True), "X04": "half", "X05": "thirds", "X06": "two_r",
    "X07": dict(slow=10), "X07b": dict(slow=20), "X08": dict(on_close=True), "X09": "obvious", "X10": dict(run_on=True),
    "X11": dict(lock=True), "X12": dict(adds=((.08, .5), (.16, .5))), "X13": dict(avg_down=True), "X14": dict(days=5),
    "X15": "arm", "X16": "atr_stop",
}


def exit_rule(name, s, i, px, seg, lev):
    """(changed levels, changed rule) for one trade, or None when the rule is not for this segment."""
    x, (sd, td, a) = EXITS[name], lev
    if x == "half":
        return lev, dict(parts=((td / 2, .5),))
    if x == "thirds":
        return lev, dict(parts=((td / 3, 1 / 3), (2 * td / 3, 1 / 3)))
    if x == "two_r":
        return lev, dict(parts=((2 * sd, .5),), no_target=True)
    if x == "obvious":
        return (obvious_stop(s, i, px, sd), td, a), {}
    if x == "arm":
        return (lev, dict(arm=COST + .5 * a / px)) if seg in ("short", "swing") else None
    if x == "atr_stop":
        return ((min(max(sd, 2 * a / px), .15), td, a), {}) if seg in ("short", "swing", "positional") else None
    return lev, dict(x)


def run_trades(stocks, trades, nifty=None, at_close=True):
    """One row a trade: base result, every entry rule's answer, every exit rule's result.

    trades: ticker, seg, day (bar the buy was made on), px, ticket. at_close: the signal is that
    day's close and the buy is at it (panel); else the signal is the bar before (own trades)."""
    out = []
    for k in trades.itertuples(index=False):
        s = stocks.get(k.ticker)
        if s is None or k.seg not in SEG:
            continue
        e = s.at(k.day)
        i = e if at_close else e - 1
        if i < 30 or s.days[e] != np.datetime64(k.day, "D"):
            continue
        px = float(k.px)
        lev = levels(s, i, px, k.seg)
        base, why, n, _ = replay(s, e, px, k.seg, lev)
        row = dict(ticker=k.ticker, seg=k.seg, day=pd.Timestamp(k.day), px=px, ticket=float(k.ticket), base=base, why=why, sessions=n,
                   stop=lev[0], score=s.score[i], vol=s.vol12[i], actual=getattr(k, "actual", np.nan), signal=s.c[i])
        for name, a in s.t.items():
            row[name] = a[i]
        row["E14"] = s.pullback(i)
        if nifty is not None:
            q = nifty.at(s.days[i])
            row["E07"] = float(nifty.st10[q] > 0) if q >= 0 and not np.isnan(nifty.st10[q]) else np.nan
        if not at_close:
            row["E22"] = float(px <= 1.005 * s.c[i])
        # E24: wait for +1% within three sessions, buy there
        row["E24"], row["E24_y"] = 0.0, np.nan
        want = 1.01 * (px if at_close else s.c[i])
        for j in range(i + 1, min(i + 4, len(s.c))):
            if s.h[j] >= want:
                p2 = max(want, s.o[j])
                row["E24"], row["E24_y"] = 1.0, replay(s, j, p2, k.seg, levels(s, i, p2, k.seg))[0]
                break
        for name in EXITS:
            r = exit_rule(name, s, i, px, k.seg, lev)
            if r is None:
                row[name] = np.nan
                continue
            lv, x = r
            if x.pop("trail_off", False):
                x["arm"] = math.inf
            row[name], _, row[name + "_n"], put = replay(s, e, px, k.seg, lv, x)
            if x.get("adds") or x.get("avg_down"):
                row[name + "_put"] = put
        # what the price did next, for the average path and the best and worst point
        fwd = s.c[e + 1:e + 61] / px - 1
        for d in (1, 5, 10, 20, 40, 60):
            row[f"d{d}"] = fwd[d - 1] if len(fwd) >= d else np.nan
        end = e + n
        row["best"], row["worst"] = s.h[e + 1:end + 1].max() / px - 1 if n else 0.0, s.l[e + 1:end + 1].min() / px - 1 if n else 0.0
        out.append(row)
    d = pd.DataFrame(out)
    if len(d) and not at_close:
        d["E23"] = _twins(stocks, d)
    if len(d):
        live = .29 * .05 * ((d.score - FLOOR) / 30) / d.vol * 5e7
        d["slab"] = np.clip(live, 1.5e5, 2.5e6).where(d.score > FLOOR, 1.5e5).fillna(1.5e5)
    return d


def _twins(stocks, d):
    """E23: 0 when a stock moves like one bought earlier the same day (60 sessions, over 0.85)."""
    ans = pd.Series(1.0, index=d.index)
    for _day, g in d.groupby("day"):
        kept = []
        for r in g.sort_values("score", ascending=False).itertuples():
            s = stocks[r.ticker]
            i = s.at(r.day) - 1
            mine = pd.Series(s.r[i - 59:i + 1], index=s.days[i - 59:i + 1])
            if any(mine.corr(o) > .85 for o in kept):
                ans[r.Index] = 0.0
            else:
                kept.append(mine)
    return ans


# ------------------------------------------------------------------ reading the result
def _agree(diff_of, blocks, draws, seed=20261224):
    """Share of block resamples in which the rule is better."""
    rng, u = np.random.default_rng(seed), np.unique(blocks)
    if len(u) < 4:
        return np.nan
    got = [diff_of(np.bincount(rng.integers(0, len(u), len(u)), minlength=len(u))) for _ in range(draws)]
    got = np.array([g for g in got if not np.isnan(g)])
    return float((got > 0).mean()) if len(got) else np.nan


def judge(d, name, y0, half, block, draws=2000, weight=None):
    """One line a half for one rule. y0 = base result column."""
    kind, out = name[0], []
    for h in ("first", "second"):
        g = d[half == h]
        b = block[half == h]
        w = np.ones(len(g)) if weight is None else g[weight].to_numpy(float)
        base = g[y0].to_numpy(float)
        if kind == "E":
            keep = g[name].to_numpy(float)
            known = ~np.isnan(keep)
            keep, base, b, w = keep[known] > 0, base[known], b[known], w[known]
            new = g["E24_y"].to_numpy(float)[known] if name == "E24" else base
            if not len(base) or not keep.any() or keep.all():
                out.append(dict(rule=name, half=h, trades=len(base), kept=int(keep.sum())))
                continue
            u, bi = np.unique(b, return_inverse=True)
            kw, ky = np.bincount(bi, w * keep, len(u)), np.bincount(bi, w * np.where(keep, np.nan_to_num(new), 0), len(u))
            aw, ay = np.bincount(bi, w, len(u)), np.bincount(bi, w * base, len(u))
            f = lambda n: (n @ ky / (n @ kw) - n @ ay / (n @ aw)) if n @ kw > 0 else np.nan     # noqa: E731
            one = np.ones(len(u))
            ref = ~keep
            out.append(dict(rule=name, half=h, trades=len(base), kept=int(keep.sum()), refused_pct=100 * ref.mean(), all_pct=100 * (one @ ay / (one @ aw)),
                            kept_pct=100 * (one @ ky / (one @ kw)), refused_mean_pct=100 * np.average(base[ref], weights=w[ref]),
                            gain_pts=100 * f(one), agree=_agree(f, b, draws)))
        else:
            if name == "S01":
                new, ww, w0 = base, (1 / g["stop"]).to_numpy(float), np.ones(len(g))
            elif name == "S02":
                new, ww, w0 = base, np.ones(len(g)), g["slab"].to_numpy(float)
            else:
                new, ww, w0 = g[name].to_numpy(float), w, w
                if name + "_put" in g:                  # more money in some trades than in others: a rupee counts, not a trade
                    ww = w * g[name + "_put"].fillna(1).to_numpy(float)
            known = ~np.isnan(new)
            new, bs, ww, w0, b = new[known], base[known], ww[known], w0[known], b[known]
            if not len(new):
                out.append(dict(rule=name, half=h, trades=0))
                continue
            u, bi = np.unique(b, return_inverse=True)
            nw, ny, ow, oy = (np.bincount(bi, z, len(u)) for z in (ww, ww * new, w0, w0 * bs))
            f = lambda n: n @ ny / (n @ nw) - n @ oy / (n @ ow)      # noqa: E731
            one = np.ones(len(u))
            more = {}
            if name + "_n" in g:                        # for information: sessions held, and the first ticket's money result
                held = g[name + "_n"].to_numpy(float)[known]
                more = dict(sessions_base=g["sessions"].to_numpy(float)[known].mean(), sessions_rule=held.mean(), per_first_ticket_pct=100 * (ww * new).sum() / w0.sum())
            out.append(dict(**more, rule=name, half=h, trades=len(new), all_pct=100 * (one @ oy / (one @ ow)), kept_pct=100 * (one @ ny / (one @ nw)),
                            gain_pts=100 * f(one), agree=_agree(f, b, draws), worst_block_base=100 * (oy / ow).min(), worst_block_rule=100 * (ny / nw).min()))
    return out


def verdict(rows):
    """PLAN.md's reading of the two halves."""
    a, b = rows
    if any(np.isnan(r.get("gain_pts", np.nan)) for r in rows):
        return "NO ANSWER"
    better = a["gain_pts"] > 0 and b["gain_pts"] > 0
    sure = min(a["agree"], b["agree"]) >= .90
    if a["rule"][0] == "E":
        if better and sure and min(a["gain_pts"], b["gain_pts"]) >= .10 and max(a["refused_pct"], b["refused_pct"]) <= 70:
            return "PASS, STRONG" if max(a["refused_mean_pct"], b["refused_mean_pct"]) < 0 else "PASS"
    elif better and sure and min(r["worst_block_rule"] - r["worst_block_base"] for r in rows) >= -1:
        return "PASS"
    if better:
        return "better in both halves, not sure"
    if a["gain_pts"] < 0 and b["gain_pts"] < 0:
        return "worse in both halves"
    return "one half only"
