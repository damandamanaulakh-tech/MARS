"""VAL-17 measurement, part 2 (read-only): what the app's OWN valuation
record reads for the affected names, at the latest public price, and what it
would read if the statements were on the post-action per-share basis.

The record is built by the production row builder with the tested rule
(web.valuation_chain_view.row_for(..., tested_rule=True)) - the same call the
16:50 precompute makes. Prices: Upstox public daily candles, fetched now.
Counterfactual: the SAME builder, with the statements' per-share rows
restated for the action (EPS / ratio, share counts x ratio) wherever a figure
is still on the pre-action count. Never connects to the app's database
(MONGO_URL is removed at start). It loads the app's settings layer
(web.state), which keeps a scratch book in the default temporary folder
/tmp/sourceborn_paper: do not run it while the test suite runs. It overwrites
its own JSON output with today's prices."""
import os
# Never connect to the app's database: with MONGO_URL set, importing web.db
# connects at import and the settings layer would read and save LIVE records.
os.environ.pop("MONGO_URL", None)
import json, pathlib, sys, tempfile
from datetime import date, timedelta
from urllib.parse import quote
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import httpx, pandas as pd
from trading.config import Config
from trading.paper import Portfolio
from trading import valuation_exit as VE
from trading.valuation import snapshot as SN
from trading.brokers.upstox_instruments import to_instrument_key
from web import valuation_chain_view as cv
from web import valuation_exit_feed as feed

HERE = pathlib.Path(__file__).resolve().parent
cfg = Config(state_dir=tempfile.mkdtemp(prefix="val17_"))
cfg.apply_mode_preset()
book = Portfolio.fresh(cfg)

def closes_now(ticker):
    key = to_instrument_key(ticker)
    to = date.today(); frm = to - timedelta(days=900)
    url = f"https://api.upstox.com/v2/historical-candle/{quote(key, safe='')}/day/{to.isoformat()}/{frm.isoformat()}"
    r = httpx.get(url, headers={"Accept": "application/json"}, timeout=30)
    cs = (r.json().get("data") or {}).get("candles") or []
    s = pd.Series({pd.Timestamp(c[0][:10]): float(c[4]) for c in cs}).sort_index()
    return s

def record(ticker, closes):
    row = cv.row_for(ticker, cfg, book, closes=closes, price_source="measure", tested_rule=True)
    rng = row.get("range") or {}; vd = row.get("verdict") or {}
    return {"price": row.get("price"), "price_date": str(row.get("price_date"))[:10],
            "base": rng.get("base"), "low": rng.get("low"), "high": rng.get("high"),
            "range_status": rng.get("status"), "verdict": vd.get("verdict"),
            "family": rng.get("family"), "method": (row.get("route") or {}).get("method")}

affected = json.loads((HERE / "affected.json").read_text())
out = []
for a in affected:
    t = a["symbol"] + ".NS"
    ratio = 1.0
    for x in a["actions"]:
        ratio *= float(x["ratio"])
    ex = max(x["ex_date"] for x in a["actions"])
    cl = closes_now(t)
    if cl.index[-1] < pd.Timestamp(date.today()) and ex <= date.today().isoformat():
        key = to_instrument_key(t)
        r = httpx.get(f"https://api.upstox.com/v2/historical-candle/intraday/{quote(key, safe='')}/30minute",
                      headers={"Accept": "application/json"}, timeout=30)
        ic = (r.json().get("data") or {}).get("candles") or []
        if ic:
            last = max(ic, key=lambda c: c[0])
            print("   intraday last candle for", t, last[0], "close", last[4])
            if last[0][:10] == date.today().isoformat():
                cl = cl.copy(); cl[pd.Timestamp(date.today())] = float(last[4]); cl = cl.sort_index()
    before = cl[cl.index < ex].tail(1); after = cl[cl.index >= ex].head(1)
    as_is = record(t, cl)
    # ---- the engine's own rule on that record, for a buy at the latest close
    fill = float(cl.iloc[-1])
    rec_shape = {"ticker": t, "asof": as_is["price_date"], "verdict": as_is["verdict"] or "insufficient",
                 "range_status": as_is["range_status"] or "", "base_target": as_is["base"],
                 "low": as_is["low"], "high": as_is["high"], "drafted": False}
    tgt, diag = VE.target_from_record(rec_shape, fill, date.fromisoformat(as_is["price_date"]))
    # ---- counterfactual: statements restated for the action ---------------------
    real = SN.snapshot
    PER_SHARE = ("basic_eps", "diluted_eps", "dps")
    COUNTS = ("basic_shares_avg", "diluted_shares_avg", "shares_outstanding")
    def restated(ticker, *args, **kw):
        sn = real(ticker, *args, **kw)
        if str(ticker).upper().replace(".NS", "") != a["symbol"].upper():
            return sn
        import copy
        sn = copy.deepcopy(sn)
        def num(v):
            v = v.get("value") if isinstance(v, dict) else v
            return v if isinstance(v, (int, float)) else None
        def put(box, k, new):
            if isinstance(box[k], dict): box[k]["value"] = new
            else: box[k] = new
        f = sn.get("fields") or {}
        pe = str(sn.get("period_end") or "")[:10]
        if pe and pe < ex:
            avg_v = num(f.get("basic_shares_avg"))
            for k in list(f):
                cur = num(f[k])
                if cur is None: continue
                if k in PER_SHARE: put(f, k, cur / ratio)
                elif k in ("basic_shares_avg", "diluted_shares_avg"): put(f, k, cur * ratio)
                elif k == "shares_outstanding":
                    already = bool(avg_v) and abs(cur / avg_v - ratio) < 0.05 * ratio
                    put(f, k, cur if already else cur * ratio)
        h = sn.get("history") or {}
        avg_h = h.get("basic_shares_avg") if isinstance(h.get("basic_shares_avg"), dict) else {}
        for k, series in list(h.items()):
            if not isinstance(series, dict): continue
            for period, v in list(series.items()):
                if not isinstance(v, (int, float)) or str(period)[:10] >= ex: continue
                if k in PER_SHARE: series[period] = v / ratio
                elif k in ("basic_shares_avg", "diluted_shares_avg"): series[period] = v * ratio
                elif k == "shares_outstanding":
                    av = avg_h.get(period)
                    already = isinstance(av, (int, float)) and av and abs(v / av - ratio) < 0.05 * ratio
                    series[period] = v if already else v * ratio
        return sn
    SN.snapshot = restated
    try:
        fixed = record(t, cl)
    except Exception as e:                          # noqa: BLE001
        fixed = {"error": repr(e)[:200]}
    finally:
        SN.snapshot = real
    row = {"symbol": a["symbol"], "action": a["actions"], "ratio": ratio, "ex_date": ex,
           "close_before_ex": None if before.empty else [str(before.index[-1])[:10], float(before.iloc[-1])],
           "close_on_or_after_ex": None if after.empty else [str(after.index[0])[:10], float(after.iloc[0])],
           "latest_close": [str(cl.index[-1])[:10], fill],
           "statements": {k: a[k] for k in ("period_end", "basic_eps", "basic_shares_avg", "shares_outstanding")},
           "record_as_is": as_is, "engine_target_for_a_buy_now": tgt, "engine_reason": diag.get("reason"),
           "upside_pct": diag.get("upside_pct"), "record_if_statements_restated": fixed}
    out.append(row)
    print(json.dumps(row, default=str, indent=1))
(HERE / "records.json").write_text(json.dumps(out, default=str, indent=1))
