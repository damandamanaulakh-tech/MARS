"""Run every family on every buy and write the results: the page, the tables, the notes."""
from __future__ import annotations

import importlib
import json
import pkgutil
import time
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

from . import core

ORDER = ("f_market", "f_entry", "f_sale", "f_triggers", "f_company", "f_others", "f_recorded")
FEW = 20            # fewer buys than this on one side: said as "too few to judge"
FEW_DAYS = 10       # and fewer different buy days than this: every buy of one day has the same market reading
AFTER = ("Sale rules",)       # a stage that is no reading before the buy
FAILED: dict = {}             # families that could not be loaded, with why


def families() -> list:
    import formula_web
    names = [m.name for m in pkgutil.iter_modules(formula_web.__path__) if m.name.startswith("f_")]
    out = []
    for n in sorted(names, key=lambda n: (ORDER.index(n) if n in ORDER else 99, n)):
        try:
            out.append(importlib.import_module(f"formula_web.{n}"))
        except Exception as e:                                           # noqa: BLE001  one family must not take the others along
            FAILED[n] = f"{type(e).__name__}: {e}"
    return out


def read_all(ctx: core.Ctx, say=print) -> tuple:
    """(formulas in page order, DataFrame of readings: one row a buy, one column a formula id)."""
    mods, formulas, seen = families(), [], set()
    for n, why in FAILED.items():
        ctx.say(f"A whole family of formulas is missing from this run ({n[2:]}): {why}")
    for m in mods:
        for f in m.FORMULAS:
            if f.id in seen:
                raise SystemExit(f"two formulas share the id {f.id}")
            seen.add(f.id)
            formulas.append(f)
        if hasattr(m, "prepare"):
            try:
                m.prepare(ctx)
            except Exception as e:                                       # noqa: BLE001
                ctx.say(f"{m.__name__[12:]}: could not prepare ({e}); its readings may be missing")
    rows, t0 = [], time.time()
    for n, tr in enumerate(ctx.trades):
        row = {}
        for m in mods:
            try:
                got = m.compute(ctx, tr) or {}
            except Exception as e:                                       # noqa: BLE001  a family must not stop the run
                ctx.say(f"{m.__name__[12:]} failed on a buy ({type(e).__name__}: {e}); its readings are missing there")
                got = {}
            row.update({k: v for k, v in got.items() if k in seen})
            for k in got.keys() - seen:
                ctx.say(f"{m.__name__[12:]} returned a reading it does not list ({k}); left out")
        rows.append(row)
        if say and (n + 1) % 25 == 0:
            say(f"  {n + 1} of {len(ctx.trades)} buys read ({time.time() - t0:.0f} s)")
    order = sorted(formulas, key=lambda f: core.STAGES.index(f.stage))            # stable: a family's own order is kept
    d = pd.DataFrame(rows, index=[t.key for t in ctx.trades]).reindex(columns=[f.id for f in order])
    return order, d


def trades_frame(ctx: core.Ctx) -> pd.DataFrame:
    return pd.DataFrame([dict(key=t.key, ticker=t.ticker, segment=core.LABELS.get(t.seg, t.seg), bought=t.when, sold=t.out, days_held=t.held,
                              buy_price=t.raw_px, quantity=t.qty, paid=round(t.ticket), result_rupees=round(t.net), result_pct=round(100 * t.actual, 2),
                              reason=t.reason) for t in ctx.trades]).set_index("key")


def judge(v: pd.Series, kind: str, t: pd.DataFrame, own: pd.Series | None = None) -> dict:
    """What one formula's answers say of a set of buys. Averages are per buy (each buy counts once). `own` = a replay's own
    results, for a label that says how the replay ended."""
    pct, net, day = t.result_pct, t.result_rupees, t.bought.dt.normalize()
    known = v.notna()
    out = {"buys": int(len(v)), "known": int(known.sum())}
    side = lambda m: {"n": int(m.sum()), "days": int(day[m].nunique()), "avg_pct": round(float(pct[m].mean()), 2) if m.any() else None,          # noqa: E731
                      "won_pct": round(100 * float((net[m] > 0).mean()), 1) if m.any() else None, "rupees": int(net[m].sum())}
    enough = lambda a, b: min(a["n"], b["n"]) >= FEW and min(a["days"], b["days"]) >= FEW_DAYS                    # noqa: E731
    if kind == "yesno":
        yes, no = known & (v == True), known & (v == False)                # noqa: E712
        out["yes"], out["no"] = side(yes), side(no)
        both = min(out["yes"]["n"], out["no"]["n"])
        out["difference_pts"] = round(out["yes"]["avg_pct"] - out["no"]["avg_pct"], 2) if both else None
        out["enough"] = enough(out["yes"], out["no"])
    elif kind == "number":
        x = pd.to_numeric(v[known], errors="coerce").dropna()
        if x.nunique() >= 3 and len(x) >= 3 * FEW // 2:
            a, b = (float(q) for q in x.quantile([1 / 3, 2 / 3]))
            lo, hi = x.index[x <= a], x.index[x > b]
            mid = x.index.difference(lo).difference(hi)
            out["cuts"] = [round(a, 3), round(b, 3)]
            out["low"], out["middle"], out["high"] = (side(t.index.isin(i)) for i in (lo, mid, hi))
            out["difference_pts"] = round(out["high"]["avg_pct"] - out["low"]["avg_pct"], 2) if len(lo) and len(hi) else None
            out["enough"] = enough(out["high"], out["low"])
        out["average"] = round(float(x.mean()), 3) if len(x) else None
    else:
        out["values"] = {str(k): side(known & (v == k)) for k in v[known].value_counts().index[:8]}
        if own is not None:
            for k, x in out["values"].items():
                got = pd.to_numeric(own[known & (v.astype(str) == k)], errors="coerce").dropna()
                x["replay_pct"] = round(float(got.mean()), 2) if len(got) else None
    return out


def by_formula(formulas, d: pd.DataFrame, t: pd.DataFrame) -> pd.DataFrame:
    """One row a formula and a set of buys (all, then each segment with 10 buys or more)."""
    sets = {"All": t.index} | {s: g.index for s, g in t.groupby("segment") if len(g) >= 10}
    rows = []
    for f in formulas:
        for name, idx in sets.items():
            j = judge(d.loc[idx, f.id], f.kind, t.loc[idx], d.loc[idx, f.pair] if f.pair in d.columns else None)
            flat = {"id": f.id, "formula": f.name, "stage": f.stage, "uses_later_prices": bool(f.after or f.stage in AFTER), "buys_of": name,
                    "buys": j["buys"], "known": j["known"],
                    "difference_pts": j.get("difference_pts"), "enough_to_judge": j.get("enough")}
            for part in ("yes", "no", "low", "middle", "high"):
                for k, x in (j.get(part) or {}).items():
                    flat[f"{part}_{k}"] = x
            if "cuts" in j:
                flat["low_up_to"], flat["high_above"] = j["cuts"]
            if "values" in j:
                flat["values"] = "; ".join(f"{k}: {x['n']} buys, " + (f"the replay made {x['replay_pct']}%, " if x.get("replay_pct") is not None else "") +
                                           ("really " if f.after else "") + f"{x['avg_pct']}%" for k, x in j["values"].items())
            rows.append(flat)
    return pd.DataFrame(rows)


def _cell(v, kind):
    if v is None or (isinstance(v, float) and not np.isfinite(v)) or v is pd.NA:
        return None
    if kind == "yesno":
        return 1 if v else 0
    if kind == "number":
        v = float(v)
        return round(v, 4 - int(np.floor(np.log10(abs(v)))) - 1) if v else 0.0
    return str(v)


def page_data(ctx, formulas, d, t, meta: dict) -> dict:
    vals = {}
    for f in formulas:
        col = [_cell(v, f.kind) for v in d[f.id].tolist()]
        if f.kind == "label":                                           # labels as numbers into a short list
            names = sorted({v for v in col if v is not None})
            col = [None if v is None else names.index(v) for v in col]
            vals[f.id] = {"labels": names, "v": col}
        else:
            vals[f.id] = col
    return {"meta": meta, "stages": list(core.STAGES), "few": FEW, "few_days": FEW_DAYS,
            "formulas": [dict(id=f.id, name=f.name, stage=f.stage, kind=f.kind, role=f.role, where=f.where, rule=f.rule, good=f.good,
                              record=f.record, exact=f.exact, pair=f.pair, after=bool(f.after or f.stage in AFTER)) for f in formulas],
            "trades": [dict(k=k, t=r.ticker.replace(".NS", ""), s=r.segment, b=f"{r.bought:%Y-%m-%d}", o=f"{r.sold:%Y-%m-%d}", h=int(r.days_held),
                            p=float(r.result_pct), n=int(r.result_rupees), m=int(r.paid), y=r.reason) for k, r in t.iterrows()],
            "values": vals, "notes": list(ctx.notes)}


def write(ctx, formulas, d, out_dir, meta: dict, zip_name="mars_formula_web_result.zip") -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    t = trades_frame(ctx)
    t.to_csv(out / "buys.csv")
    names = {f.id: f.name for f in formulas}
    d.rename_axis("key").to_csv(out / "readings_by_buy.csv")
    pd.DataFrame([dict(id=f.id, formula=f.name, stage=f.stage, answer=f.kind, what_mars_does_with_it=f.role, applies_to=f.where, mars_mark=f.rule,
                       twelve_year_record=f.record, how_exact=f.exact, uses_later_prices=bool(f.after or f.stage in AFTER), app_function=f.source)
                  for f in formulas]).to_csv(out / "formulas.csv", index=False)
    data = page_data(ctx, formulas, d, t, meta)
    shown = pd.DataFrame({f.id: (data["values"][f.id]["v"] if f.kind == "label" else data["values"][f.id]) for f in formulas}, index=d.index)
    for f in formulas:                                               # the tables are judged on the numbers the page shows, so the two agree
        if f.kind == "yesno":
            shown[f.id] = shown[f.id].map({1: True, 0: False})
        elif f.kind == "label":
            shown[f.id] = d[f.id]
    by_formula(formulas, shown, t).to_csv(out / "by_formula.csv", index=False)
    html = (Path(__file__).parent / "page.html").read_text().replace("/*DATA*/null", json.dumps(data, separators=(",", ":"), allow_nan=False).replace("</", "<\\/"))
    (out / "formula_web.html").write_text(html)
    (out / "notes.txt").write_text("\n".join([f"{k}: {v}" for k, v in meta.items()] + ["", *ctx.notes]) + "\n")
    with zipfile.ZipFile(out / zip_name, "w", zipfile.ZIP_DEFLATED) as z:
        for n in ("formula_web.html", "by_formula.csv", "readings_by_buy.csv", "formulas.csv", "buys.csv", "notes.txt"):
            z.write(out / n, n)
    assert names
    return out / zip_name
