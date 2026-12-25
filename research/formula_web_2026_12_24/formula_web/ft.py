"""The earlier test program (research/formula_batch_2026_12_24/formula_tests.py: the same code that gave the
12-year verdicts) run once on the buys of this file, shared by the families that read it."""
from __future__ import annotations

import sys

import pandas as pd

from . import core

HERE = "research/formula_batch_2026_12_24"


def mod():
    path = str(core.root() / HERE)
    if path not in sys.path:
        sys.path.insert(0, path)
    import formula_tests
    import own_trades
    return formula_tests, own_trades


def table(ctx) -> pd.DataFrame:
    """One row a buy (index = trade key): its answers to the other apps' buy rules, read on the session before
    the buy, and the result of each other sale rule. A segment those tests do not know (Intraday, Ocean, not on
    file) is run as Swing and marked `standin`: only its buy-day answers are to be used."""
    if "ft" not in ctx.extra:
        F, _ = mod()
        deliv = ctx.extra.get("delivery")
        names = {t.ticker for t in ctx.trades}
        stocks = {n: F.Stock(ctx.bars[n], delivery=None if deliv is None or n not in deliv else deliv[n]) for n in names if n in ctx.bars}
        rows = pd.DataFrame([dict(key=t.key, ticker=t.ticker, seg=t.seg if t.seg in F.SEG else "swing", standin=t.seg not in F.SEG, day=t.day,
                                  px=t.px, ticket=t.ticket, actual=t.actual) for t in ctx.trades])
        d = F.run_trades(stocks, rows.drop(columns=["key", "standin"]), nifty=F.Stock(ctx.nifty), at_close=False) if len(rows) else pd.DataFrame()
        if len(d):
            same = ["ticker", "day", "px"]
            d = d.drop_duplicates(same).merge(rows[["key", "standin", *same]], on=same, how="right").set_index("key")
        ctx.extra["ft"], ctx.extra["ft_stocks"] = d, stocks
    return ctx.extra["ft"]
