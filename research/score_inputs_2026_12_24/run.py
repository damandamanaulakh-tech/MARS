"""PLAN.md of this folder. usage: python run.py <processes>   -> readings.csv.gz (not kept in git), result.json"""
import io
import json
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from trading import scoring as S                                                      # noqa: E402
from trading.config import Config                                                     # noqa: E402
from trading.quality import blend_scores, quality_score                                # noqa: E402
from trading.strategies.nifty200_momentum import momentum_score                       # noqa: E402

SPLIT, EVERY, AHEAD = pd.Timestamp("2020-06-30"), 5, (21, 63, 126, 252)
TECH = ("momentum_1m", "volume_expansion", "relative_strength", "vol_adj_upside", "breakout_quality")


def load(name):
    with zipfile.ZipFile(ROOT / "data/history_upstox_export_2026-07-19.zip") as z:
        return pd.read_csv(io.BytesIO(z.read(name)), parse_dates=["Date"], index_col="Date").sort_index()


def nifty():
    d = pd.read_csv(ROOT / "data/index_daily_15y.csv")
    d.index = pd.to_datetime(d.trade_date, format="%d-%m-%Y")
    return d.sort_index()["nifty_close"].dropna()


def one(job):
    name, days = job
    cfg, df, nf = Config(), load(name), nifty()
    c, v = df["Close"], df["Volume"]
    out = []
    ma = c.rolling(200).mean()
    for d in days:
        i = c.index.searchsorted(d, side="right")
        if i < 253 or c.index[i - 1] != d:
            continue
        cc, vv, nn = c.iloc[max(0, i - 260):i], v.iloc[max(0, i - 260):i], nf[nf.index <= d].iloc[-260:]
        r = {"ticker": name[:-4], "day": d, "above200": bool(c.iloc[i - 1] > ma.iloc[i - 1]),
             "momentum": momentum_score(cc), "quality": quality_score(cc, vv),
             "momentum_1m": S.score_momentum_1m(cc, cfg), "volume_expansion": S.score_volume_expansion(vv, cfg, cc),
             "relative_strength": S.score_relative_strength(cc, nn, cfg), "vol_adj_upside": S.score_vol_adj_upside(cc, cfg),
             "breakout_quality": S.score_breakout_quality(cc, cfg), "month": S._ret_pct(cc, cfg.momentum_lookback_days)}
        for n in AHEAD:
            r[f"f{n}"] = c.iloc[i - 1 + n] / c.iloc[i - 1] - 1 if i - 1 + n < len(c) else np.nan
        out.append(r)
    return pd.DataFrame(out)


INPUTS = ("score", "momentum", "quality", *TECH, "sector_alignment")


def middle(v, w):
    """The value half the weight lies under."""
    at = np.argsort(v)
    return float(v[at][np.searchsorted(np.cumsum(w[at]), w.sum() / 2)])


def judge(o):
    o = o.dropna(subset=["score"]).copy()
    o["day"] = pd.to_datetime(o.day)
    o["half"] = np.where(o.day <= SPLIT, 1, 2)
    out = {"stocks": int(o.ticker.nunique()), "readings": int(len(o)), "days": int(o.day.nunique()), "from": f"{o.day.min():%Y-%m-%d}", "to": f"{o[o.f63.notna()].day.max():%Y-%m-%d}", "inputs": {}, "bands": []}
    f = o[o.f63.notna()].copy()
    f["ex"] = f.f63 - f.groupby("day").f63.transform("mean")
    for k in INPUTS:
        g = f[["day", "half", k, "ex"]].dropna()
        # Many stocks share a value (0 or 100). A group of equal values that lies across the edge
        # of a fifth counts in each by its share, as if the order within it were drawn at random.
        r = g.groupby("day")[k]
        top, n = r.rank(method="max"), r.transform("size")
        low = r.rank(method="min") - 1
        w = pd.DataFrame({q: ((np.minimum(top, n * (q + 1) / 5) - np.maximum(low, n * q / 5)).clip(lower=0) / (top - low)) for q in range(5)})
        day = w.mul(g.ex, axis=0).groupby(g.day).sum() / w.groupby(g.day).sum()
        gap = 100 * (day[4] - day[0])
        block = gap.groupby(np.arange(len(gap)) // 12).mean()                       # 12 readings, 5 sessions apart
        t = block.mean() / (block.std(ddof=1) / np.sqrt(len(block)))
        halves = [float(gap[gap.index <= SPLIT].mean()), float(gap[gap.index > SPLIT].mean())]
        verdict = "earned" if min(halves) > 0 and t >= 2 else "against" if max(halves) < 0 and t <= -2 else "none"
        out["inputs"][k] = {"before": round(halves[0], 2), "after": round(halves[1], 2), "t": round(float(t), 2), "verdict": verdict, "days": len(gap),
                            "beat": {h: [round(100 * float((w[q] * (g.ex > 0))[g.half == h].sum() / w[q][g.half == h].sum()), 1) for q in range(5)] for h in (1, 2)}}
    for lo, hi in ((0, 62), (62, 70), (70, 80), (80, 101)):
        for above in (True, False):
            b = o[(o.score >= lo) & (o.score < hi) & (o.above200 == above)]
            row = {"from": lo, "to": hi, "above200": above, "n": int(len(b)), "ahead": {}}
            for n in AHEAD:
                x = b[b[f"f{n}"].notna()]
                every = o[o[f"f{n}"].notna()]
                same = every.groupby("day")[f"f{n}"].agg(up=lambda s: (s > 0).mean(), size="size")
                # the middle of all stocks, each day counted as often as the band has cases on it
                w = (x.groupby("day").size() / same["size"]).reindex(every.day).fillna(0).to_numpy()
                row["ahead"][n] = {"n": int(len(x)), "up": round(100 * float((x[f"f{n}"] > 0).mean()), 1), "mid": round(100 * float(x[f"f{n}"].median()), 1),
                                   "up_all": round(100 * float(same.up.reindex(x.day).mean()), 1), "mid_all": round(100 * middle(every[f"f{n}"].to_numpy(), w), 1)} if len(x) else None
            out["bands"].append(row)
    (HERE / "result.json").write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out["inputs"], indent=1))


def main(n):
    with zipfile.ZipFile(ROOT / "data/history_upstox_export_2026-07-19.zip") as z:
        names = [x for x in z.namelist() if x.endswith(".csv")]
    cal = nifty().index
    days = [d for d in cal[cal >= "2015-07-01"][::EVERY]]
    with ProcessPoolExecutor(n) as ex:
        o = pd.concat(ex.map(one, [(x, days) for x in names], chunksize=4))
    cfg = Config()
    o["sector"] = o.ticker.map(cfg.sector_map)
    by = o.dropna(subset=["sector"]).groupby(["day", "sector"]).month.mean()
    o["sector_alignment"] = [S._clip(50 + by.get((d, s), 0.0) * 10) if isinstance(s, str) else 50.0 for d, s in zip(o.day, o.sector)]
    o["score"] = [blend_scores(m, q, cfg.quality_blend_pct) if m == m and m is not None else np.nan for m, q in zip(o.momentum, o.quality)]
    o.to_csv(HERE / "readings.csv.gz", index=False)
    judge(o)


if __name__ == "__main__":
    if (HERE / "readings.csv.gz").exists():
        judge(pd.read_csv(HERE / "readings.csv.gz"))
    else:
        main(int(sys.argv[1]) if len(sys.argv) > 1 else 2)
