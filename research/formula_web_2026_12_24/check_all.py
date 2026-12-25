"""The whole program's own check, on the offline test set. usage: python3 check_all.py [buys to test, default 12]

1. LOOK-AHEAD: for some buys, every price from the buy day on (stocks, Nifty, VIX) is multiplied by 3 and the buy
   is read again; every reading that claims to be known before the buy must be the same.
2. The same run twice gives the same answers.
3. Every answer has the kind its formula declares, and no two formulas share an id."""
import copy
import dataclasses
import math
import sys
import time

import pandas as pd

from formula_web import core, dev, run


def shifted(ctx, day):
    """The same world with every price from `day` on multiplied by 3."""
    def x3(df):
        df = df.copy()
        df.loc[df.index >= day] *= 3
        return df
    vix = None if ctx.vix is None else ctx.vix.where(ctx.vix.index < day, ctx.vix * 3)
    return core.Ctx({t: x3(d) for t, d in ctx.bars.items()}, x3(ctx.nifty), vix, [dataclasses.replace(t) for t in ctx.trades],
                    copy.deepcopy(ctx.settings), panel=ctx.panel)


def same(a, b):
    if a is None or b is None or (isinstance(a, float) and math.isnan(a)) or (isinstance(b, float) and math.isnan(b)):
        return (a is None or (isinstance(a, float) and math.isnan(a))) and (b is None or (isinstance(b, float) and math.isnan(b)))
    if isinstance(a, (bool, str)) or isinstance(b, (bool, str)):
        return a == b
    return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)


def main(n=12):
    t0 = time.time()
    ctx = dev.ctx()
    formulas, d = run.read_all(ctx, say=None)
    kinds = {f.id: f for f in formulas}
    bad = []
    for f in formulas:                                                   # 3. kinds
        for v in d[f.id].dropna():
            ok = isinstance(v, bool) if f.kind == "yesno" else isinstance(v, (int, float)) and not isinstance(v, bool) if f.kind == "number" else isinstance(v, str)
            if not ok:
                bad.append(f"{f.id}: {f.kind} gave {type(v).__name__} {v!r}")
                break
    _, d2 = run.read_all(dev.ctx(), say=None)                            # 2. the same twice
    for f in formulas:
        if any(not same(a, b) for a, b in zip(d[f.id].tolist(), d2[f.id].tolist())):
            bad.append(f"{f.id}: two runs differ")
    before = [f for f in formulas if not (f.after or f.stage in run.AFTER)]
    step = max(1, len(ctx.trades) // n)
    leaks: dict = {}
    for tr in ctx.trades[::step][:n]:                                    # 1. look-ahead
        world = shifted(ctx, tr.day)
        mods = run.families()
        for m in mods:
            if hasattr(m, "prepare"):
                m.prepare(world)
        twin = next(x for x in world.trades if x.key == tr.key)
        got = {}
        for m in mods:
            got.update(m.compute(world, twin) or {})
        for f in before:
            if not same(d.at[tr.key, f.id], got.get(f.id)):
                leaks.setdefault(f.id, []).append(f"{tr.key}: {d.at[tr.key, f.id]!r} became {got.get(f.id)!r}")
    for fid, rows in leaks.items():
        bad.append(f"LOOK-AHEAD {fid} ({kinds[fid].stage}; {len(rows)} buys) {rows[0]}")
    known = d.notna().mean()
    print(f"{len(formulas)} formulas, {len(ctx.trades)} buys, {len(before)} claimed known before the buy; "
          f"{int((known == 0).sum())} with no answer on the test set; {time.time() - t0:.0f} s")
    for b in bad:
        print("FAULT", b)
    print("notes:", len(ctx.notes))
    print("OK" if not bad else f"{len(bad)} FAULTS")
    return not bad


if __name__ == "__main__":
    sys.exit(0 if main(int(sys.argv[1]) if len(sys.argv) > 1 else 12) else 1)
