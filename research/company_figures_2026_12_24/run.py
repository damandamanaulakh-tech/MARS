"""PLAN.md of this folder. usage: python run.py   (about a minute; writes result.csv, verdict.json, judged.csv.gz)"""
import io
import json
import re
import sys
import zipfile
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(HERE.parent / "formula_batch_2026_12_24")]
import formula_tests as F                                            # noqa: E402
from trading.valuation import num, shares as SH, snapshot as SN, terms as T        # noqa: E402

LAG = 60                                                             # days from a year's end until its figures count
START = {"C01": "2023-06-01", "C01L": "2023-06-01", "C02": "2023-06-01", "C03": "2023-06-01", "C04": "2023-06-01", "C05": "2015-04-01", "C06": "2021-10-01"}
DISTRESS = 1.81
DIVIDEND = re.compile(r"\bdiv(?:idend|ided)?s?\b[^\d]*?\b(?:rs|re)\.?[\s\-]*(\d+(?:\.\d+)?)")


def closes(names):
    with zipfile.ZipFile(ROOT / "data/history_upstox_export_2026-07-19.zip") as z:
        return {n: pd.read_csv(io.BytesIO(z.read(n + ".csv")), parse_dates=["Date"], index_col="Date").sort_index()["Close"] for n in names}


def years(n, close):
    """[(first day it counts, net profit, the four price-free parts of Z, total liabilities, shares)], oldest first. The price of that day
    goes in only for a company that also reports in dollars, to tell which currency its figures are in."""
    out = []
    for y in range(2021, 2027):
        for end in (date(y, 3, 31), date(y, 6, 30), date(y, 9, 30), date(y, 12, 31)):
            day = end + timedelta(days=LAG)
            price = float(close.asof(pd.Timestamp(day))) if n[:-3] in SN.USD_SUSPECTS else None
            s = SN.snapshot(n, asof=day.isoformat(), publication_lag_days=LAG, price=price)
            if s.get("period_end") != end.isoformat():
                continue
            z = T._t_altman(s, price, {})
            parts = [num(z.get(k)) for k in "ABCE"]
            assets, equity = T._f(s, "total_assets"), T._f(s, "equity")
            debt = assets - equity if num(assets) is not None and num(equity) is not None and assets > equity else None
            profit = num(T._f(s, "net_income_common")) or num(T._f(s, "net_income"))
            out.append((pd.Timestamp(day), profit, None if None in parts else parts, debt, num(T._f(s, "shares_outstanding"))))
    return out


def regular(subject):
    """The dividends a share of one line of NSE's list, without those it calls special; one line can hold several.
    "Dividend Rs 8.50 (Including Special Dividend Of Rs 2)" is a regular 6.50."""
    s, out, at = subject.lower(), [], 0
    for m in DIVIDEND.finditer(s):
        before, amount = s[at:m.start()], float(m.group(1))
        if not re.search("special|spl", before):
            out.append(amount)
        elif "including" in before and out:
            out[-1] = round(out[-1] - amount, 4)
        at = m.end()
    return out


def dividends(n):
    """{financial year (its March): regular dividends a share on today's share basis}, and the pay days."""
    rows = [(pd.to_datetime(r.get("exDate"), format="%d-%b-%Y", errors="coerce"), r.get("subject") or "") for r in SH.load_corporate_actions(n)]
    rows = [(d, s, SH.parse_corporate_action(s)) for d, s in rows if pd.notna(d)]
    seen, later = set(), []
    for d, s, p in rows:                                             # the list repeats some rows
        f = SH.share_factor(p)
        if f != 1 and (d, round(f, 4)) not in seen:
            seen.add((d, round(f, 4)))
            later.append((d, f))
    out, paid = {}, set()
    for d, s, p in rows:
        for amount in regular(s):
            if (d, amount) not in paid:                              # a revised line repeats the first one
                paid.add((d, amount))
                y = d.year + (d.month > 3)
                out[y] = out.get(y, 0.0) + amount / np.prod([f for x, f in later if x > d] or [1.0])
    return out


def outside(n):
    """[(day filed, percent of shares outside the promoters' hands)], oldest first."""
    p = ROOT / "data/shareholding" / f"{n[:-3]}.json"
    if not p.exists():
        return []
    got = [(pd.to_datetime(r.get("submissionDate"), format="%d-%b-%Y", errors="coerce"), pd.to_numeric(r.get("pr_and_prgrp"), errors="coerce")) for r in json.loads(p.read_text())]
    return sorted((d, 100 - v) for d, v in got if pd.notna(d) and pd.notna(v))


def last(rows, day):
    got = None
    for r in rows:
        if r[0] <= day:
            got = r
    return got


def flag(d, C, count):
    """The six rules of every buy: 1 keeps it, 0 refuses it, empty = not known."""
    out = {k: [] for k in ("C01", "C01L", "C03", "C05")}
    d["pe"], d["free"] = np.nan, np.nan
    for n, g in d.groupby("ticker", sort=False):
        c = C[n]
        Y, D, O = years(n, c), dividends(n), outside(n)
        shares = count.get(n[:-3]) or next((y[4] for y in reversed(Y) if y[4]), None)    # a dozen companies are not in the share-count file
        profit = pd.Series(np.nan, index=c.index)
        for day, p, *_ in Y:
            profit[c.index >= day] = np.nan if p is None else p
        pe = (c / profit).where(profit > 0)                          # up to a constant: today's share count
        for i, day in g.day.items():
            now = profit.asof(day)
            past = pe[(pe.index < day) & (pe.index >= day - pd.DateOffset(years=5))].dropna()
            known = profit[(profit.index < day) & (profit.index >= day - pd.DateOffset(years=5))].notna().sum()
            if now > 0 and len(past) >= 250:
                out["C01"].append((i, float(pe.asof(day) <= past.median())))
            elif now <= 0 and known >= 250:
                out["C01"].append((i, 0.0))
            if now <= 0 or now > 0 and len(past) >= 250:                # the other reading of the plan: every loss is refused
                out["C01L"].append((i, float(now > 0 and pe.asof(day) <= past.median())))
            if np.isfinite(now) and shares:
                d.loc[i, "pe"] = pe.asof(day) * shares if now > 0 else np.inf
            y = last(Y, day)
            if y and y[2] and y[3] and shares:
                a, b, e, s = y[2]
                out["C03"].append((i, float(T.altman_z(a, b, e, c.asof(day) * shares / y[3], s) >= DISTRESS)))
            fy = day.year + (day.month > 3) - 1                      # the last completed financial year
            five = [D.get(k, 0.0) for k in range(fy - 4, fy + 1)]
            before = c[:day]
            if before.index[0] <= day - pd.DateOffset(months=6):
                out["C05"].append((i, float(min(five) > 0 and all(b >= a * .999 for a, b in zip(five, five[1:])) and np.mean(five) / c.asof(day) >= .02)))
            o = last(O, day)
            if o:
                d.loc[i, "free"] = o[1]
    for k, v in out.items():
        d["E_" + k] = pd.Series(dict(v), dtype=float)
    dear = d.pe.replace(np.inf, 1e18).groupby(d.day).rank(pct=True)
    d["E_C02"] = (dear <= 2 / 3).astype(float).where(d.pe.notna())
    d["E_C06"] = (d.free.groupby(d.day).rank(pct=True) <= 1 / 3).astype(float).where(d.free.notna())
    n = pd.read_csv(ROOT / "data/index_daily_15y.csv")
    n = pd.Series(pd.to_numeric(n.nifty_close, errors="coerce").to_numpy(), index=pd.to_datetime(n.trade_date, format="%d-%m-%Y")).dropna().sort_index()
    up = (n > n.rolling(200).mean()).astype(float)
    d["E_C04"] = np.maximum(d.E_C01, [up.asof(x) for x in d.day]).where(d.E_C01.notna())
    return d


def main():
    d = pd.read_csv(HERE.parent / "formula_batch_2026_12_24/panel/trades.csv.gz", parse_dates=["day"], usecols=["ticker", "day", "base", "why"])
    d = d[d.why != "open"].reset_index(drop=True)
    count = pd.read_csv(ROOT / "data/shares_outstanding.csv").set_index("symbol").shares_outstanding.dropna().to_dict()
    d = flag(d, closes(sorted(d.ticker.unique())), count)
    d.drop(columns="why").to_csv(HERE / "judged.csv.gz", index=False)
    rows, said = [], {}
    for k in START:
        g = d[(d.day >= START[k]) & d["E_" + k].notna()].reset_index(drop=True)
        mid = g.day.drop_duplicates().sort_values().iloc[g.day.nunique() // 2 - 1]
        r = F.judge(g, "E_" + k, "base", np.where(g.day <= mid, "first", "second"), (g.day.dt.year * 4 + g.day.dt.quarter).to_numpy())
        said[k] = F.verdict(r)
        rows += [dict(x, rule=k, stocks=g.ticker.nunique(), start=str(g.day.min().date()), middle=str(mid.date()), end=str(g.day.max().date())) for x in r]
    pd.DataFrame(rows).round(3).to_csv(HERE / "result.csv", index=False)
    (HERE / "verdict.json").write_text(json.dumps(said, indent=1))
    print(pd.DataFrame(rows).round(3).to_string())
    print(said)


if __name__ == "__main__":
    main()
