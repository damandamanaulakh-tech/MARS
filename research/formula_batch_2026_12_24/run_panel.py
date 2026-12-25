"""PLAN.md on the 12-year panel. usage: python run_panel.py <out folder>   (about 3 minutes, 4 processes)"""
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
sys.path.insert(0, str(HERE))
import formula_tests as F                                            # noqa: E402

SPLIT, SPLIT_E19 = pd.Timestamp("2020-06-30"), pd.Timestamp("2022-12-31")


def nifty():
    d = pd.read_csv(ROOT / "data/index_daily_15y.csv")
    d.index = pd.to_datetime(d.trade_date, format="%d-%m-%Y")
    d = d.sort_index()[["nifty_open", "nifty_high", "nifty_low", "nifty_close"]].dropna()
    d.columns = ["Open", "High", "Low", "Close"]
    return F.Stock(d.assign(Volume=0.0))


def picks():
    o = pd.read_csv(ROOT / "research/ash_formula_study/observations.csv.gz", parse_dates=["date"])
    o = o[(o.am07 >= F.FLOOR) & o.abs_ok & o.bracket.notna()]
    return o.rename(columns={"date": "day"})[["ticker", "day", "am07"]]


def one(job):
    names, deliv = job
    p, nf, out, off = picks(), nifty(), [], []
    with zipfile.ZipFile(ROOT / "data/history_upstox_export_2026-07-19.zip") as z:
        for n in names:
            df = pd.read_csv(io.BytesIO(z.read(n + ".csv")), parse_dates=["Date"], index_col="Date").sort_index()
            s = F.Stock(df, deliv.get(n))
            g = p[p.ticker == n]
            i = [s.at(d) for d in g.day]
            off += list(np.abs(s.score[i] - g.am07.to_numpy()))
            t = pd.DataFrame(dict(ticker=n, seg="nifty200_momentum", day=g.day, px=s.c[i], ticket=1.5e5))
            out.append(F.run_trades({n: s}, t, nf))
    return pd.concat(out), off


def delivery(names):
    want = {n[:-3] for n in names}
    out = {}
    for c in pd.read_csv(ROOT / "data/delivery_daily_2019_2026.csv.gz", chunksize=400_000):
        c.columns = [k.strip().lower() for k in c.columns]
        key = "symbol"
        c = c[c[key].isin(want)]
        pct = next(k for k in c.columns if "per" in k or "pct" in k)
        day = next(k for k in c.columns if "date" in k)
        for s, g in c.groupby(key):
            out.setdefault(s + ".NS", []).append(pd.Series(pd.to_numeric(g[pct], errors="coerce").to_numpy(), index=pd.to_datetime(g[day])))
    return {k: pd.concat(v).sort_index().pipe(lambda x: x[~x.index.duplicated(keep="last")]) for k, v in out.items()}


def read(d):
    """Every rule, judged as PLAN.md says."""
    half = np.where(d.day <= SPLIT, "first", "second")
    block = (d.day.dt.year * 2 + (d.day.dt.month > 6)).to_numpy()
    rows, said = [], {}
    month = d[half == "first"].groupby(d.day.dt.month).base.mean().sort_values()
    bad = list(month.index[:3])
    d["E21"] = (~d.day.dt.month.isin(bad)).astype(float)
    names = [f"E{k:02d}" for k in range(1, 25)] + list(F.EXITS) + ["S01", "S02"]
    for n in names:
        if n not in d or d[n].notna().sum() == 0:
            if n[0] != "S":
                continue
        h = np.where(d.day <= SPLIT_E19, "first", "second") if n == "E19" else half
        r = F.judge(d, n, "base", h, block)
        rows += r
        said[n] = F.verdict(r)
    said["E21"] += f" (worst months before July 2020: {bad}; the first half chose them, so only the second counts)"
    return pd.DataFrame(rows), said


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    names = sorted(picks().ticker.unique())
    deliv = delivery(names)
    with ProcessPoolExecutor(4) as ex:
        got = list(ex.map(one, [(names[k::12], {n: deliv[n] for n in names[k::12] if n in deliv}) for k in range(12)]))
    d = pd.concat([g[0] for g in got]).sort_values(["day", "ticker"]).reset_index(drop=True)
    off = np.array(sum((g[1] for g in got), []))
    print(f"score against the committed table: {len(off)} picks, largest difference {off.max():.3f}, {np.mean(off < .02) * 100:.1f}% within 0.02")
    print("delivery for", len(deliv), "stocks; picks", len(d), "; not ended by the last bar and left out:", int((d.why == "open").sum()))
    d.to_csv(out / "trades.csv.gz", index=False)
    d = d[d.why != "open"].reset_index(drop=True)
    r, said = read(d)
    r.round(4).to_csv(out / "result.csv", index=False)
    json.dump(said, open(out / "verdict.json", "w"), indent=1)
    print("base: net % a trade", {h: round(100 * g.base.mean(), 3) for h, g in d.groupby(np.where(d.day <= SPLIT, "first", "second"))}, d.why.value_counts().to_dict())
