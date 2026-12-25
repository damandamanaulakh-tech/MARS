"""A fuller trades file for testing the formula web: the sample trades, bought and sold by the app's own engine (so
each record has the real shape), written by the app's own writer with some records 'moved to the database'.
usage (from the repo root): PYTHONPATH=. python3 research/formula_web_2026_12_24/tools/make_full_sample.py <trades.csv> <out.json>"""
import copy
import csv
import os
import shutil
import sys
import tempfile
from datetime import datetime

os.environ["SB_IGNORE_MARKET_HOURS"] = "1"          # past days are replayed here; the app itself never sets this
from trading import decision_evidence as de
from trading.config import Config
from trading.engine import TradingEngine
from trading.paper import Portfolio
from web import trades_full

MODES = ("nifty200_momentum", "short", "swing", "positional", "intraday")
rows = list(csv.DictReader(open(sys.argv[1])))
tmp = tempfile.mkdtemp()
cfg = Config(state_dir=tmp, mode="swing", starting_capital=5e9)
cfg.apply_mode_preset()
e = TradingEngine(cfg, Portfolio.fresh(cfg))
made, skipped = 0, 0
for i, r in enumerate(rows):
    try:
        px, out_px, qty = float(r["entry_price"]), float(r["exit_price"]), int(float(r["qty"]))
        when, sold = datetime.fromisoformat(r["entry_date"]), datetime.fromisoformat(r["exit_date"])
    except ValueError:
        skipped += 1
        continue
    if r["ticker"] in e.portfolio.positions or qty <= 0 or px <= 0:
        skipped += 1
        continue
    mode = "nifty200_momentum" if r["reasoning"].startswith("MOM") else MODES[1 + i % 4]
    c = e.mode_cfg(mode)
    score = float(r["entry_score"] or 0)
    d = de.new(r["ticker"], mode, "direct" if mode == "intraday" else "scan", when)
    de.put(d, "score", score, c.min_score_to_enter, passed=score >= c.min_score_to_enter)
    parts = {"momentum": 74.0, "quality": 58.0} if mode == "nifty200_momentum" else {"momentum_1m": 62.0, "volume_expansion": 71.5, "breakout_quality": 80.0, "catalyst": 50.0, "short_interest": 50.0}
    d["components"] = de.clean(parts)                                    # as the scan does
    for gate, value, mark in (("breakout", -.012, -.03), ("volume", 1.3, 1.2), ("turnover", 42.0, 5.0), ("liquidity_history", 480, 20), ("data_age", 1, 7),
                              ("breadth", {"fraction": .312, "sample": 191, "source": "study panel"}, {"low": .4, "high": .65}),
                              ("correlation", {"max": .41, "pairs_checked": 9, "held_pairs": 9}, .85), ("sector_count", i % 9, 12), ("reserve", 2.1e7, 5e7)):
        de.put(d, gate, value, mark, passed=True)
    de.put(d, "spread", state="unavailable", reason="No bid/ask; existing policy allows")
    de.put(d, "candle", "bullish_engulfing", None, passed=True, role="advisory")
    try:
        e._open({"ticker": r["ticker"], "score": score, "timing_pass": True, "reasoning": r["reasoning"], "decision": d,
                 "components": parts},
                qty, px, when, cfg=c)
    except Exception as ex:                                              # noqa: BLE001
        print("not opened", r["ticker"], type(ex).__name__, str(ex)[:120])
    pos = e.portfolio.positions.get(r["ticker"])
    if pos is None:
        skipped += 1
        continue
    pos.mode = mode
    if i % 7 == 0:                                                      # a stop an alarm moved
        before = de.protection(pos)
        pos.stop_price = round(px * 0.975, 2)
        de.amendment(pos, before, "DANGER_TIGHTEN", when, details={"fired": ["T12W_0079"], "leash_pct": 2.5})
    if i % 5 == 0:                                                      # a target re-marked: a change, but no move of the stop
        before = de.protection(pos)
        pos.target_price = round(pos.target_price * 1.01, 2)
        de.amendment(pos, before, "VALUATION_REMARK", when)
    try:
        e._close(r["ticker"], out_px, r["reason"] or "OWNER_SELL", sold)
    except ValueError:                                                  # an Intraday sale the engine refuses (outside market hours)
        e.portfolio.positions.pop(r["ticker"], None)
        skipped += 1
        continue
    made += 1
book = e.portfolio
stored = {}
for n, t in enumerate(book.trades):                                     # the book moves older records to the database
    ev = t.trade_evidence or {}
    if n % 3 == 0 and ev.get("exit"):
        sale_id = ev["exit"].get("id") or f"s{n}"
        stored[sale_id] = copy.deepcopy(ev)
        t.trade_evidence = {"schema": 1, "trade_id": ev.get("trade_id"), "archived": True, "entry_id": (ev.get("entry") or {}).get("id"), "exit_id": sale_id}
lost = next(iter(stored))                                               # one the database no longer has
stored.pop(lost)
path = trades_full.write(book, cfg, read_moved=lambda ids: {i: stored[i] for i in ids if i in stored})
shutil.copy(path, sys.argv[2])
shutil.rmtree(tmp, ignore_errors=True)
print("trades made", made, "skipped", skipped, "moved", len(stored) + 1)
