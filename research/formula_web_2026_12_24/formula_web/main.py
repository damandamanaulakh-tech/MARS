"""The whole run: python -m formula_web.main <the app's Trades file> [--out DIR] [--offline]

Reads the closed trades, fetches daily prices from Upstox's public candles (no login), reads every formula for
every buy and writes mars_formula_web_result.zip (the page formula_web.html and the tables)."""
from __future__ import annotations

import argparse
import os
import pickle
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from . import core, prices, run, tradesfile

LEAST = 15          # fewer readable buys than this is not worth a page


def _delivery(ctx, say, limit_s=150):
    """NSE's daily delivery files for one rule of other apps (delivery 25% or more). One day is asked first; if NSE
    does not answer it nothing more is asked. Days are then read newest first until the time is up; what came is kept."""
    got, t0 = [], time.time()
    try:
        from . import ft
        _, own = ft.mod()
        first, last = min(t.day for t in ctx.trades) - timedelta(days=40), max(t.day for t in ctx.trades)
        days, names = [d for d in ctx.nifty.index if first <= d <= last][::-1], {t.ticker for t in ctx.trades}
        step = 1
        while days and time.time() - t0 < limit_s:
            part = own.delivery(days[:step], names)
            if part is None and not got:
                break                                               # the first day did not answer: NSE is not serving this machine
            if part is not None:
                got.append(part)
            days, step = days[step:], 8
        if got:
            ctx.extra["delivery"] = pd.concat(got).sort_index()
            if days:
                ctx.say(f"NSE's delivery files: {len(days)} older days were not read in the time allowed; the rule 'Delivery 25% or more' "
                        "has no answer for buys that need them.")
            return
    except Exception as e:                                           # noqa: BLE001
        say(f"  NSE's delivery files were not read ({type(e).__name__})")
    ctx.say("NSE's daily delivery files did not answer, so the rule 'Delivery 25% or more' has no answer.")


def load_prices(trades, panel, offline: bool, cache: Path, say) -> tuple:
    if offline:
        return prices.offline(core.root())
    long, short = prices.window(trades)
    traded = {t.ticker for t in trades}
    names = sorted(traded | set(panel))
    first = {n: long if n in traded or n.startswith("^") else short for n in (*names, "^NSEI", "^INDIAVIX")}
    got, asked = {}, {}
    if cache.exists():
        try:
            kept = pickle.load(open(cache, "rb"))
            if kept["day"] == date.today():
                got, asked = kept["bars"], kept["asked"]
        except Exception:                                            # noqa: BLE001
            pass
    # asked again: a stock that did not answer, and one whose copy was fetched from a later first day than it needs now
    want = [n for n in first if n not in got or asked.get(n, date.max) > first[n]]
    if want:
        say(f"  fetching daily prices of {len(want)} stocks from Upstox (about 2 minutes) ...")
        new = prices.fetch({n: first[n] for n in want}, date.today())
        got.update(new)
        asked.update({n: first[n] for n in new})
        pickle.dump({"day": date.today(), "bars": got, "asked": asked}, open(cache, "wb"))
    else:
        say("  prices: read from this session's copy")
    got = {n: got[n] for n in (*names, "^NSEI", "^INDIAVIX") if n in got}
    nifty, vix = got.pop("^NSEI", None), got.pop("^INDIAVIX", None)
    if nifty is None:
        raise SystemExit("Nifty's prices did not arrive from Upstox; run again in a minute")
    return got, nifty, None if vix is None else vix.Close


def _score_gap(ctx, d) -> None:
    """With the fuller file: how far the score this program rebuilds is from the score MARS stored at the buy, by
    segment. Both read daily prices to the session before; a large gap says: read the rebuilt score parts of that segment
    with care. Intraday scores on 5-minute bars and is not rebuilt."""
    said = []
    for seg in core.SEGMENTS:
        col = "M.score" if seg == "nifty200_momentum" else f"C.{seg}.score"
        if col not in d.columns or "R.score" not in d.columns:
            continue
        rows = [i for i, t in enumerate(ctx.trades) if t.seg == seg]
        pair = d.iloc[rows][["R.score", col]].apply(pd.to_numeric, errors="coerce").dropna()
        if len(pair) >= 5:
            gap = pair[col] - pair["R.score"]
            said.append(f"{core.LABELS.get(seg, seg)} {gap.abs().mean():.1f} points on average over {len(pair)} buys "
                        f"(rebuilt {'higher' if gap.mean() > 0 else 'lower'} by {abs(gap.mean()):.1f})")
    if said:
        ctx.say("The score rebuilt here against the score MARS stored at the buy: " + "; ".join(said) + ". Short, Swing and Positional scores also "
                "read live news, earnings and analyst feeds, which count as neutral here. The Momentum score reads prices and volume only: a gap there comes from "
                "prices that were corrected or split since, or from a rule of the score that changed since the buy.")


def main(path: str, out: str = ".", offline: bool = False, delivery: bool = True, say=print) -> Path:
    t0 = time.time()
    Path(out).mkdir(parents=True, exist_ok=True)
    root = core.boot()
    import numpy as np
    say(f"MARS formula web. pandas {pd.__version__}, numpy {np.__version__}, Python {sys.version.split()[0]}")
    t, settings, said = tradesfile.read(path)
    trades = tradesfile.buys(t)
    say(f"  {len(t)} rows of closed trades = {len(trades)} buys" + "".join(f"; {n} left out ({why})" for why, n in said.items()))
    panel = core.panel_names()
    if not panel:
        raise SystemExit(f"The pack is not whole: the list of 191 market stocks is missing under {root}")
    bars, nifty, vix = load_prices(trades, panel, offline, Path(out) / "prices_of_this_session.pkl", say)
    ctx = core.Ctx(bars, nifty, vix, trades, settings, panel=tuple(n for n in panel if n in bars))
    for why, n in said.items():
        ctx.say(f"{n} rows of the file were left out: {why}.")
    odd = prices.place(ctx)
    if odd:
        ctx.say(f"{len(odd)} buys were left out because no price of that day fits the booked price (no candle from Upstox, a renamed stock, "
                f"or a split that is not a simple ratio): " + ", ".join(sorted({o.ticker.replace('.NS', '') for o in odd})[:40]) + ".")
    if len(ctx.trades) < LEAST:
        raise SystemExit(f"Only {len(ctx.trades)} buys could be read; {LEAST} are needed.")
    blank = sum(1 for x in ctx.trades if not x.seg)
    if blank:
        old = not str(path).lower().endswith(".json") and "segment" not in t.columns
        ctx.say(f"{blank} of {len(ctx.trades)} buys have no segment on file (shown as 'not on file'). " +
                ("This Trades file was made before MARS wrote the segment (25 December 2026): download it again, most buys will then name theirs. " if old else
                 "MARS itself has none on record for them, so no other download will name it. ") +
                "A reading named for one segment also counts these buys while 'All' is chosen at the top (Momentum's only when nothing rules Momentum out); press a segment's button to see its own buys only.")
    if vix is None:
        ctx.say("India VIX did not arrive from Upstox, so readings that need it have no answer.")
    if len(ctx.panel) < len(panel):
        ctx.say(f"{len(panel) - len(ctx.panel)} of the {len(panel)} market stocks had no prices from Upstox; market readings use the rest.")
    if not settings:
        ctx.say("Your own saved settings are not in this file; the app's standard settings of today were used.")
    else:
        with_rec = sum(1 for x in ctx.trades if x.record.get("buy"))
        ctx.say(f"The fuller file was read (made {settings.get('_made', '')}): your own settings were used, and {with_rec} of {len(ctx.trades)} "
                "buys carry what MARS stored at the buy." + (f" For {settings['_record_not_found']} trades the stored record was not found."
                                                              if settings.get("_record_not_found") else ""))
    last = min(nifty.index[-1], max(d.index[-1] for d in bars.values()))
    if delivery and not offline:
        say("  asking NSE for its delivery files (left out if NSE does not answer) ...")
        _delivery(ctx, say)
    say(f"  reading every formula for {len(ctx.trades)} buys ...")
    formulas, d = run.read_all(ctx, say=say)
    _score_gap(ctx, d)
    ist = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
    meta = {"made": f"{ist:%d %b %Y %H:%M} IST", "first": f"{ctx.trades[0].day:%d %b %Y}", "last": f"{ctx.trades[-1].day:%d %b %Y}",
            "buys": len(ctx.trades), "formulas": len(formulas), "prices_to": f"{last:%d %b %Y}", "file": Path(path).name,
            "pandas": pd.__version__, "numpy": np.__version__, "stocks_with_prices": len(bars), "market_stocks": len(ctx.panel)}
    lack = sorted(m for m in core.MISSING if m.startswith(("data/", "research/")))
    if lack:
        ctx.say("These files of the app were asked for and are not in the pack, so what needs them is missing: " + ", ".join(lack[:30]) + ".")
    if os.environ.get("FORMULA_WEB_FILES"):                             # the pack builder asks which files a run reads
        Path(os.environ["FORMULA_WEB_FILES"]).write_text("\n".join(sorted(core.OPENED)))
    z = run.write(ctx, formulas, d, out, meta)
    say(f"Done in {time.time() - t0:.0f} s: {len(formulas)} formulas on {len(ctx.trades)} buys. Result: {z}")
    for n in ctx.notes:
        say("  note: " + n)
    return z


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("trades")
    a.add_argument("--out", default=".")
    a.add_argument("--offline", action="store_true", help="test only: the 191 stocks that come with the app, to 17 July 2026")
    a.add_argument("--no-delivery", action="store_true")
    k = a.parse_args()
    main(k.trades, k.out, k.offline, not k.no_delivery)
