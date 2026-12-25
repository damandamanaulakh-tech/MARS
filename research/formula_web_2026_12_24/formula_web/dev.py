"""An offline run for building and testing: the 191 stocks that come with the app and made-up buys in the app's
own Trades format, January to May 2026. usage: from formula_web import dev; ctx = dev.ctx()"""
from __future__ import annotations

import tempfile

import numpy as np
import pandas as pd

from . import core, prices, tradesfile


def sample(bars: dict, n: int = 160, seed: int = 5) -> pd.DataFrame:
    rng, names, rows = np.random.default_rng(seed), sorted(bars), []
    days = bars["TCS.NS"].loc["2026-01-05":"2026-05-29"].index
    segs = ["nifty200_momentum", "short", "swing", "positional", "intraday", ""]
    for i in range(n):
        t = names[rng.integers(len(names))]
        d = bars[t]
        day = days[rng.integers(len(days))]
        if day not in d.index:
            continue
        seg = segs[rng.integers(len(segs))]
        e = d.index.get_loc(day)
        hold = 0 if seg == "intraday" else int(rng.integers(1, 30))
        x = min(e + hold, len(d) - 1)
        px, out = float(d.Open.iloc[e]) * 1.0005, float(d.Close.iloc[x])
        qty = int(150000 / px) + 1
        net = (out - px) * qty - .0025 * px * qty
        why = "SQUARE_OFF" if seg == "intraday" else ["STOP_LOSS", "TAKE_PROFIT", "TRAILING_STOP", "MAX_HOLD", "SCORE_DECAY"][rng.integers(5)]
        text = "MOM 70 + QUALITY 60 (blend 35%) = 66" if seg == "nifty200_momentum" else "Score 71.0/100. Top drivers: momentum_1m=80"
        row = dict(ticker=t, qty=qty, entry_date=f"{day:%Y-%m-%d}T03:52:00", exit_date=f"{d.index[x]:%Y-%m-%d}T09:30:00", entry_price=round(px, 2),
                   exit_price=round(out, 2), gross_pnl=0, costs=0, net_pnl=round(net, 2), net_pct=0, hold_days=hold, reason=why, sector="", entry_score=66.0,
                   reasoning=text, entry_notes="", tags="", reason_before="")
        rows.append(row if i % 3 else {**row, "segment": seg})          # some rows say their segment, as the newer file does
    half = dict(rows[0], qty=rows[0]["qty"] // 2, exit_date=rows[0]["exit_date"].replace("T09:30", "T05:30"), reason="DANGER_EXIT_HALF")
    return pd.DataFrame([half, *rows])


def ctx(n: int = 160, seed: int = 5) -> core.Ctx:
    root = core.boot()
    bars, nifty, vix = prices.offline(root)
    with tempfile.TemporaryDirectory() as d:                    # its own folder: the family tests are run at the same time
        path = f"{d}/trades.csv"
        sample(bars, n, seed).to_csv(path, index=False)
        t, settings, _ = tradesfile.read(path)
    c = core.Ctx(bars, nifty, vix, tradesfile.buys(t), settings, panel=tuple(sorted(bars)))
    prices.place(c)
    return c
