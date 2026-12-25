"""The frame's own checks: the trades file, what MARS recorded, prices that did not answer, the tables of a replay.
usage (from the repo root): PYTHONPATH=research/formula_web_2026_12_24:. python3 research/formula_web_2026_12_24/formula_web/test_frame.py"""
import json
import tempfile
from datetime import date
from types import SimpleNamespace

import pandas as pd

from formula_web import core

core.boot()
from formula_web import f_others, f_recorded as R, main, prices, run, tradesfile  # noqa: E402
from trading import decision_evidence as de  # noqa: E402

checks = 0


def ok(what, right):
    global checks
    assert right, what
    checks += 1


# ---- the trades file: which segment, and which it surely is not
def rows(**kw):
    base = dict(ticker="TCS.NS", qty=10, entry_date="2026-10-20T04:00:00", exit_date="2026-10-28T04:00:00", entry_price=100.0, exit_price=110.0, net_pnl=95.0,
                reason="TAKE_PROFIT", reasoning="Score 71.0/100. Top drivers: x=1", tags="")
    return {**base, **kw}


def read(rows_, name="t.csv", **doc):
    with tempfile.TemporaryDirectory() as d:
        if name.endswith("json"):
            open(f"{d}/{name}", "w").write(json.dumps({"closed_trades": rows_, **doc}))
        else:
            pd.DataFrame(rows_).to_csv(f"{d}/{name}", index=False)
        t, settings, said = tradesfile.read(f"{d}/{name}")
        return tradesfile.buys(t), t


got, t = read([rows(), rows(ticker="A.NS", segment="swing"), rows(ticker="B.NS", segment="other", reasoning="old text"), rows(ticker="C.NS", reasoning="MOM 70 + QUALITY 60"),
               rows(ticker="D.NS", reasoning=""), rows(ticker="E.NS", reasoning="OWNER BUY by hand", segment="")])
by = {b.ticker[0] if b.ticker != "TCS.NS" else "T": b for b in got}
ok("segments", [by[k].seg for k in "TABCDE"] == ["", "swing", "", "nifty200_momentum", "", "nifty200_momentum"])
ok("surely not Momentum", [by[k].not_mom for k in "TABCDE"] == [True, False, True, False, False, False])
ctx = core.Ctx({}, None, None, got)
ok("read as", ctx.segs_for(by["T"]) == core.SEGMENTS[1:] and ctx.segs_for(by["D"]) == core.SEGMENTS and ctx.segs_for(by["A"]) == ("swing",))

# ---- what MARS recorded, through the app's own record keeper
NEW = {"stop": 95.0, "target": 120.0}


def held(entry=100.0, stop=95.0, target=120.0, peak=100.0):
    return SimpleNamespace(ticker="TCS.NS", entry_price=entry, stop_price=stop, target_price=target, qty=10, peak_price=peak, mode="swing", custom_levels=False, trade_evidence=None)


def record(pos, gates=None, day="2026-12-14", **more):
    ev = pos.trade_evidence or {}
    r = rows(entry_date=f"{day}T04:00:00", exit_date="2026-12-22T04:00:00", tags=[], record="stored",
             buy={"gates": gates or {"score": {"state": "passed", "value": 71, "threshold": 60}}, "fill": {"price": 100.0, **NEW}},
             sale={"protection": de.protection(pos)}, changes=ev.get("amendments") or [], changes_left_out=ev.get("amendments_omitted") or 0,
             stop_moves=ev.get("stop_moves") or [], stop_moves_since=ev.get("stop_moves_since"), stop_moves_left_out=ev.get("stop_moves_omitted") or 0)
    return R.compute(None, read([{**r, **more}], "t.json")[0][0])


pos = held()
for n, (field, value, why) in enumerate((("target_price", 121, "VALUATION_REMARK"), ("stop_price", 96, "DANGER_TIGHTEN"), ("target_price", 122, "VALUATION_REMARK"),
                                         ("stop_price", 97, "DANGER_TIGHTEN"), ("target_price", 123, "VALUATION_REMARK"))):
    was = de.protection(pos)
    setattr(pos, field, float(value))
    de.amendment(pos, was, why)
r = record(pos)
ok("two of five changes moved the stop", (r["R.stop_moves"], r["R.changes"]) == (2.0, 5.0))
was = de.protection(pos)                                    # a 1:1 bonus halves every number, a dividend lowers the stop: neither is a move of the stop
pos.entry_price, pos.stop_price, pos.target_price, pos.peak_price = 50.0, 48.5, 61.5, 50.5
de.amendment(pos, was, "CORPORATE_ACTION")
was = de.protection(pos)
pos.stop_price = 48.0
de.amendment(pos, was, "DIVIDEND_EX_DATE")
r = record(pos)
ok("a split or a dividend moves no stop", (r["R.stop_moves"], r["R.changes"]) == (2.0, 7.0))
ok("the highest price and the stop on the sale's own basis", (r["R.peak_pct"], r["R.stop_at_sale_pct"]) == (1.0, -4.0))
ok("changes MARS dropped are counted, the stop's own list then tells its moves", (lambda x: (x["R.changes"], x["R.stop_moves"]))(record(pos, changes_left_out=4)) == (11.0, 2.0))
ok("neither list whole: not known", record(pos, changes_left_out=4, stop_moves_left_out=1)["R.stop_moves"] is None)
ok("bought before MARS kept that list: not known", record(pos, changes_left_out=4, day="2026-12-01")["R.stop_moves"] is None)
ok("no change at all", (lambda x: (x["R.stop_moves"], x["R.changes"]))(record(held())) == (0.0, 0.0))

gates = {"score": {"state": "passed", "value": 71, "threshold": 60}, "absolute_momentum": {"state": "passed", "value": .123}, "breakout": {"state": "passed", "value": -.02},
         "breadth": {"state": "passed", "value": {"fraction": .312, "sample": 191}}, "correlation": {"state": "passed", "value": {"max": .41, "pairs_checked": 9}},
         "cash": {"state": "passed", "value": {"cash": 2.5e6, "headroom": 1e6}}, "sector_count": {"state": "passed", "value": 3}, "market_cap": {"state": "unavailable", "value": None},
         "spread": {"state": "unavailable", "value": None}, "category_budget": {"state": "skipped", "value": None}, "candle": {"state": "passed", "value": {"state": "passed"}},
         "kill_switch": {"state": "passed", "value": False}, "ocean_discount": {"state": "passed", "value": {"pct": -33.1}}, "reserve": {"state": "failed", "value": 4e7}}
r = record(held(), gates)
ok("stored checks in the unit of their names", {k[8:]: v for k, v in r.items() if k.startswith("R.check.") and v is not None} ==
   {"absolute_momentum": 12.3, "breakout": -2.0, "breadth": 31.2, "correlation": .41, "cash": 2.5e6, "sector_count": 3.0, "ocean_discount": -33.1, "reserve": 4e7})
named = [f for f in R.FORMULAS if f.id.startswith("R.check.")]
ok("each stored check is a real check of the app", {f.id[8:] for f in named} <= set(de.ENTRY_GATES) and not any("_" in f.name for f in named))
ok("nothing recorded, nothing said", R.compute(None, by["T"]) == {})

# ---- Upstox did not answer the older part: no prices at all, not a short series taken for a new listing
bar = [["2026-10-20T00:00:00+05:30", 1, 2, 1, 2, 10, 0]]
old = prices._get
try:
    for answer, want in ((None, None), (json.dumps({"data": {"candles": []}}).encode(), 1)):
        prices._get = lambda url, a=answer: json.dumps({"data": {"candles": bar}}).encode() if "/2026-12-25/" in url else a
        d = prices.candles_long("K", date(2010, 1, 1), date(2026, 12, 25))
        ok(f"older part {answer}", d is None if want is None else len(d) == want)
finally:
    prices._get = old

# ---- a replay's label shows the replay's own average
F_ = [core.F("RP.net.x", "result", "Sale rules", "number", "sells", after=True), core.F("RP.why.x", "how", "Sale rules", "label", "sells", after=True, pair="RP.net.x")]
frame = pd.DataFrame(dict(result_pct=[2.0, 4.0, -1.0], result_rupees=[1, 1, -1], bought=pd.to_datetime(["2026-10-01"] * 3), segment="Swing"), index=list("abc"))
d = pd.DataFrame({"RP.net.x": [-3.0, -5.0, None], "RP.why.x": ["STOP", "STOP", "OPEN"]}, index=list("abc"))
v = run.by_formula(F_, d, frame).set_index("id").loc["RP.why.x", "values"]
ok("the replay's own average beside the real one", v == "STOP: 2 buys, the replay made -4.0%, really 3.0%; OPEN: 1 buys, really -1.0%")
page = (run.Path(run.__file__).parent / "page.html").read_text()
ok("the page", "in the replay, ${s.n} buys (they really made" in page and 'f.role === "not in MARS" ? "Rule" : "MARS"' in page)

# ---- the other apps' rules say what they read
o = {f.id: f for f in f_others.FORMULAS}
ok("names", "Rs 1.5 lakh ticket" in o["O.E18"].name and "last close before the buy" in o["O.E22"].name)
ok("records", "June 2019 to December 2022" in o["O.E19"].record and "12 years" not in o["O.E19"].record and "only the second counts" in o["O.E21"].record)

# ---- the notes on buys with no segment
src = run.Path(main.__file__).read_text()
ok("no promise the app cannot keep", "names every one" not in src and "scores on the price" not in src and "no other download will name it" in src)
print(f"OK {checks}")
