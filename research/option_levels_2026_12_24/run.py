"""Answers the three questions of PLAN.md from the days fetch.py stored. usage: python run.py <folder>
python run.py <folder> history   writes data/option_iv_2024_2026.csv.gz, the volatilities the app ranks today's against"""
import gzip
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
HALF = "2025-09-30"


def read(folder):
    docs = {f.stem: json.loads(f.read_text()) for f in sorted(Path(folder).glob("*.json"))}
    return {d: x for d, x in docs.items() if len(x) >= 100}         # a holiday is an empty file


def one_a_expiry(docs, spot, bad, last=False):
    """One line a stock and expiry: the levels of the first day the expiry was the one read (`last`: of the last one), and the price on the expiry day."""
    days, seen, rows = list(docs), set(), []
    at = {d: i for i, d in enumerate(days)}
    for d in reversed(days) if last else days:
        for s, x in docs[d].items():
            e = x["expiry"]
            if (s, e) in seen:
                continue
            seen.add((s, e))
            end = max((y for y in days if y <= e), default=None)
            if end is None or end <= d or e > days[-1]:
                continue
            i, j = at[d], at[end]
            last = spot[s].iloc[j]
            if not last > 0 or bad[s].iloc[i + 1:j + 1].any():
                continue
            rows.append(dict(d=d, s=s, e=e, S0=x["spot"], S1=last, iv=x["iv"], t=(pd.Timestamp(e) - pd.Timestamp(d)).days / 365,
                             call=x["calls"][0][0] if x["calls"] else np.nan, put=x["puts"][0][0] if x["puts"] else np.nan, pain=x["pain"]))
    o = pd.DataFrame(rows)
    o["m"], o["half"] = np.log(o.S1 / o.S0), np.where(o.e <= HALF, 1, 2)
    return o


def walls(o):
    out = {}
    u = o[o.iv.notna()].copy()
    u["z"] = u.m / (u.iv * np.sqrt(u.t))
    for side, sign in (("call", 1), ("put", -1)):
        for h in (1, 2):
            g = u[(u.half == h) & u[side].notna()]
            need = sign * np.log(g[side] / g.S0) / (g.iv * np.sqrt(g.t))
            z = np.sort((sign * u[u.half == h].z).values)
            chance = 1 - np.searchsorted(z, need.values, side="right") / len(z)
            beyond = sign * g.z.values > need.values
            by = pd.Series(beyond - chance).groupby(g.e.values).mean()
            out[f"{side}{h}"] = {"n": len(g), "beyond": round(100 * beyond.mean(), 1), "chance": round(100 * chance.mean(), 1),
                                 "median_away": round(100 * (sign * (g[side] / g.S0 - 1)).median(), 1), "se": round(100 * by.std(ddof=1) / math.sqrt(len(by)), 1)}
    return out


def pain(o):
    out = {}
    for h in (1, 2):
        g = o[(o.half == h) & o.pain.notna() & ((o.pain / o.S0 - 1).abs() > .005)]
        near = (g.S1 - g.pain).abs() < (g.S1 - (2 * g.S0 - g.pain)).abs()
        by = near.groupby(g.e).mean()
        out[str(h)] = {"n": len(g), "nearer": round(100 * near.mean(), 1), "se": round(100 * by.std(ddof=1) / math.sqrt(len(by)), 1)}
    return out


def inside(o):
    """In how many of 100 cases the price ended inside the move the options priced in."""
    u = o[o.iv.notna()]
    return round(100 * float((u.m.abs() <= u.iv * np.sqrt(u.t)).mean()), 1)


def volatility(spot, iv, bad):
    """By fifths of the implied volatility's place in its own past year: what followed in 20 sessions."""
    days, parts, out = list(spot.index), [], {}
    for i in range(120, len(days) - 20, 5):
        past, now = iv.iloc[max(0, i - 250):i], iv.iloc[i]
        n = past.notna().sum()
        ahead = spot.iloc[i:i + 21]
        x = pd.DataFrame({"place": past.lt(now).sum() / n, "n": n, "iv": now, "ret": np.log(ahead.iloc[-1] / ahead.iloc[0]),
                          "moved": np.log(ahead / ahead.shift(1)).iloc[1:].std() * math.sqrt(250), "bad": bad.iloc[i + 1:i + 21].any()})
        x = x[(x.n >= 120) & x.iv.notna() & ~x.bad & x.ret.notna()]
        parts.append(x.assign(d=days[i], over=x.ret - x.ret.mean()))
    t = pd.concat(parts)
    t["half"], t["fifth"] = np.where(t.d <= HALF, 1, 2), np.minimum((t.place * 5).astype(int), 4)
    for (h, f), g in t.groupby(["half", "fifth"]):
        out[f"{h}|{f}"] = {"n": len(g), "iv": round(100 * g.iv.mean(), 1), "moved": round(100 * g.moved.mean(), 1), "over": round(100 * g.over.mean(), 2)}
        gap = (g.iv - g.moved).groupby(g.d.str[:7]).mean()          # a month at a time: the stocks of one day move together
        out[f"{h}|{f}"]["gap_se"] = round(100 * gap.std(ddof=1) / math.sqrt(len(gap)), 1)
    return out


def history(docs):
    lines = []
    for name in sorted({s for x in docs.values() for s in x}):
        row = [x.get(name, {}).get("iv") for x in docs.values()]
        if sum(v is not None for v in row) >= 20:
            lines.append(name + "," + ",".join("" if v is None else f"{v:.4f}".lstrip("0") for v in row))
    with open(HERE.parents[1] / "data" / "option_iv_2024_2026.csv.gz", "wb") as f, gzip.GzipFile(fileobj=f, mode="wb", mtime=0, filename="") as z:
        z.write(("symbol," + ",".join(docs) + "\n" + "\n".join(lines) + "\n").encode())


def main(folder):
    docs = read(folder)
    if sys.argv[2:] == ["history"]:
        return history(docs)
    spot, iv = (pd.DataFrame({d: {s: x[k] for s, x in v.items()} for d, v in docs.items()}).T.astype(float) for k in ("spot", "iv"))
    bad = (spot / spot.shift(1) - 1).abs() > .30                    # a split or a bonus
    o, days = one_a_expiry(docs, spot, bad), list(docs)
    w, p = walls(o), pain(o)
    got = {"from": days[0], "to": days[-1], "days": len(days), "stocks": spot.shape[1], "stock_expiries": len(o), "expiries": int(o.e.nunique()), "walls": w, "pain": p,
           "walls_hold": all(x["chance"] - x["beyond"] >= 2 for x in w.values()), "pain_pulls": all(x["nearer"] >= 53 for x in p.values()), "iv": volatility(spot, iv, bad), "inside": inside(o)}
    late = one_a_expiry(docs, spot, bad, last=True)                 # added after the review of 24 Dec: the page also shows levels a week before the expiry
    got["last_days"] = {"stock_expiries": len(late), "days_left": int(round(late.t.median() * 365)), "walls": walls(late), "pain": pain(late), "inside": inside(late)}
    (HERE / "result.json").write_text(json.dumps(got, indent=1) + "\n")
    print(json.dumps(got, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
