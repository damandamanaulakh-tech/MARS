"""Stage "Other apps' rules": the buy rules of other apps that MARS does not use, answered for each buy on the
session before it, with the same code that tested them on 12 years of Momentum buys."""
from __future__ import annotations

import json

import pandas as pd

from . import core, ft
from .core import F

WORST_MONTHS = (1, 7, 8)        # research/formula_batch_2026_12_24: chosen on the years before July 2020
LATER = {"E24": "uses the three sessions from the buy day on: another way of buying, not a reading before the buy",
         "E23": "approx: compares only the buys of this file made the same day",
         "E19": "approx: needs NSE's daily delivery files; a day NSE does not serve is left out"}


# named here for what the test really reads (the earlier notebook keeps its own short names)
NAMED = {"E17": "Share price Rs 50 or more", "E18": "A Rs 1.5 lakh ticket is 2% or less of its daily trading",
         "E22": "Bought no more than 0.5% above the last close before the buy"}
SPAN = {"E19": ("June 2019 to June 2026, Momentum buys", "June 2019 to December 2022", "2023 on")}      # PLAN.md: NSE's delivery files begin there
SAID_TOO = {"E21": "; the three months were chosen on the first half, so only the second counts as a test"}


def _records() -> dict:
    """What 12 years of Momentum buys said of each rule, in plain words."""
    root = core.root() / ft.HERE / "panel"
    try:
        said, res = json.load(open(root / "verdict.json")), pd.read_csv(root / "result.csv")
    except (OSError, ValueError):
        return {}
    words = {"PASS": "passed", "worse in both halves": "worse in both halves", "one half only": "better in one half only",
             "NO ANSWER": "could not be judged"}
    out = {}
    for rule, text in said.items():
        g = res[res.rule == rule].set_index("half").gain_pts.dropna()
        what, first, second = SPAN.get(rule, ("12 years of Momentum buys", "before July 2020", "after"))
        gain = f" ({g['first']:+.2f} points a buy {first}, {g['second']:+.2f} {second})" if {"first", "second"} <= set(g.index) else ""
        out[rule] = f"{what}: {words.get(text, text.split(' (')[0])}{gain}{SAID_TOO.get(rule, '')}"
    return out


def _formulas() -> list:
    _, own = ft.mod()
    rec = _records()
    out = [F(f"O.{k}", NAMED.get(k, name), "Other apps' rules", "yesno", "not in MARS", "all", "", "yes", rec.get(k, ""), "formula_tests.Stock",
             LATER.get(k, "exact"), after=k == "E24") for k, name in own.NAMES.items() if k.startswith("E")]
    out.append(F("O.E21", "Not bought in January, July or August", "Other apps' rules", "yesno", "not in MARS", "all", "", "yes",
                 rec.get("E21", ""), "formula_tests.judge", "exact"))
    out.append(F("O.E24.gain", "Waiting for +1%: result against buying at once, same sale rules (points)", "Other apps' rules", "number", "not in MARS",
                 "Momentum, Short, Swing, Positional", "", "", rec.get("E24", ""), "formula_tests.replay", LATER["E24"], after=True))
    return out


FORMULAS = _formulas()
_YESNO = [f.id for f in FORMULAS if f.kind == "yesno" and f.id != "O.E21"]


def compute(ctx: core.Ctx, tr: core.Trade) -> dict:
    out = {"O.E21": tr.day.month not in WORST_MONTHS}
    try:
        d = ft.table(ctx)
        if tr.key not in d.index or pd.isna(d.at[tr.key, "seg"]):
            return out
        r = d.loc[tr.key]
    except Exception as e:                                           # noqa: BLE001
        ctx.say(f"Other apps' buy rules could not be read: {e}")
        return out
    for fid in _YESNO:
        v = r.get(fid[2:])
        out[fid] = None if v is None or pd.isna(v) else bool(v)
    close = ctx.cut(tr.ticker, tr.day, 1)
    out["O.E17"] = None if close is None or not len(close) or not tr.px else bool(float(close.Close.iloc[-1]) * tr.raw_px / tr.px >= 50)       # the price of that day, not after a later split
    if not r.standin:
        v, base = core.num(r.get("E24_y")), core.num(r.get("base"))
        out["O.E24.gain"] = None if v is None or base is None else round(100 * (v - base), 2)
    return out
