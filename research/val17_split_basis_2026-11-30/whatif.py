"""VAL-17 what-if (read-only): what decides whether a valuation follows a
split - the statements, or the price history it reads?

For each named stock (any valuation route): a HYPOTHETICAL 1:1 bonus
effective at the last bar (price halves). Statements are left exactly as committed. Two histories:
  A  every earlier bar back-adjusted (what a full re-fetch gives)
  B  earlier bars left as stored, only the last bar on the new price (what a
     bar-by-bar merge gives a name nobody re-fetched)
The record is built by the production row builder with the tested rule.
Never connects to the app's database (MONGO_URL is removed at start). It loads
the app's settings layer (web.state), which keeps a scratch book in the default
temporary folder /tmp/sourceborn_paper: do not run it while the test suite
runs. It overwrites whatif.json."""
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
from trading.brokers.upstox_instruments import to_instrument_key
from web import valuation_chain_view as cv

cfg = Config(state_dir=tempfile.mkdtemp(prefix="val17w_")); cfg.apply_mode_preset()
book = Portfolio.fresh(cfg)

def closes_now(ticker):
    key = to_instrument_key(ticker)
    to = date(2026, 11, 27); frm = to - timedelta(days=2600)
    s = {}
    # one request: about 7 years, inside the public endpoint's ~10-year cap
    for a, b in ((frm, to),):
        url = f"https://api.upstox.com/v2/historical-candle/{quote(key, safe='')}/day/{b.isoformat()}/{a.isoformat()}"
        cs = (httpx.get(url, headers={"Accept": "application/json"}, timeout=40).json().get("data") or {}).get("candles") or []
        s.update({pd.Timestamp(c[0][:10]): float(c[4]) for c in cs})
    return pd.Series(s).sort_index()

def rec(ticker, closes):
    cv._ROW_CACHE.clear()
    row = cv.row_for(ticker, cfg, book, closes=closes, price_source="what-if", tested_rule=True)
    rng = row.get("range") or {}; vd = row.get("verdict") or {}
    return {"price": row.get("price"), "base": rng.get("base"), "low": rng.get("low"),
            "high": rng.get("high"), "status": rng.get("status"), "verdict": vd.get("verdict"),
            "family": rng.get("family")}

out = []
for t in sys.argv[1:]:
    cl = closes_now(t)
    real = rec(t, cl)
    last = cl.index[-1]; half = float(cl.iloc[-1]) / 2.0
    a = cl / 2.0                                   # A: fully back-adjusted
    b = cl.copy(); b.iloc[-1] = half               # B: only the last bar on the new price
    ra, rb = rec(t, a), rec(t, b)
    def engine(r):
        shape = {"ticker": t, "asof": str(last)[:10], "verdict": r["verdict"] or "insufficient",
                 "range_status": r["status"] or "", "base_target": r["base"], "low": r["low"],
                 "high": r["high"], "drafted": False}
        tgt, d = VE.target_from_record(shape, half, last.date())
        return tgt, d.get("reason"), d.get("upside_pct")
    row = {"ticker": t, "bars": len(cl), "last_bar": str(last)[:10], "price": float(cl.iloc[-1]),
           "family": real["family"],
           "no_bonus": real, "A_full_history_adjusted": ra, "A_engine_buy_at_half": engine(ra),
           "B_only_last_bar_adjusted": rb, "B_engine_buy_at_half": engine(rb)}
    out.append(row)
    f = lambda x: None if x is None else round(float(x), 1)
    print(t, real["family"], "| price", f(real["price"]), "base", f(real["base"]), real["verdict"], real["status"])
    print("   A full history adjusted : price", f(ra["price"]), "base", f(ra["base"]), ra["verdict"], ra["status"], "| a buy at", f(half), "->", engine(ra))
    print("   B only last bar adjusted: price", f(rb["price"]), "base", f(rb["base"]), rb["verdict"], rb["status"], "| a buy at", f(half), "->", engine(rb))
pathlib.Path(__file__).with_name("whatif.json").write_text(json.dumps(out, default=str, indent=1))
