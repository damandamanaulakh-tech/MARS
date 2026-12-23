"""Shipment set 2, part 6 (owner, 24 Dec 2026): which score inputs earned in 11 years, and past
odds beside a pick. Rows P12, A5. The figures come from research/score_inputs_2026_12_24
(PLAN.md there was written first) and from the two calibration runs of the owner's 112 signals.

Read only: no score, weight, buy, sale or size reads any of it."""
from __future__ import annotations

import csv
import json
from functools import lru_cache
from pathlib import Path

from trading import category_budget as cb

ROOT = Path(__file__).resolve().parents[1] / "research"
FOLDER = ROOT / "score_inputs_2026_12_24"
RUNS = (ROOT / "bt_calibration" / "run_2026-08-09" / "trigger_calibration.csv", ROOT / "bt_calibration_external" / "run_2026-08-13" / "external_trigger_calibration.csv")
#: measured again after a constant of the rule was changed (trading.triggers.RECALIBRATED): hit rate, usual rate
AGAIN = {"T12W_0040": (4.46, 3.84), "T12W_0066": (23.63, 19.49)}
MONTHS = (("21", 1), ("63", 3), ("126", 6), ("252", 12))

#: input -> its name on the page
NAMES = {"momentum": "6 and 12-month return over volatility", "quality": "Quality: low volatility and many shares traded", "momentum_1m": "1-month return",
         "volume_expansion": "Volume growing on a rising day", "relative_strength": "Strength against Nifty over 3 months", "vol_adj_upside": "1-month return over volatility",
         "breakout_quality": "Closeness to the 20-day high", "sector_alignment": "Its sector's 1-month return"}
NO_PAST = {"earnings_growth": "Earnings growth", "catalyst": "News and money flow", "analyst_revision": "Analysts' revisions", "short_interest": "Short selling (from futures)"}
VERDICT = {"earned": "earned", "against": "did the opposite", "none": "no clear record"}
#: side of a signal -> what counted as a hit in the two runs
HITS = {"RISE": "rose 10% or more", "FALL": "fell 10% or more", "COLLAPSE": "fell 20% or more", "REVERSAL_UP": "fell 5% first and was 5% higher after a month"}


@lru_cache(maxsize=1)
def record() -> dict:
    return json.loads((FOLDER / "result.json").read_text())


def inputs(cfg) -> dict:
    """{rows, no_past, ...}: each input's record, with the weight it has in each segment's score."""
    from trading.scoring import COMPOSITE_MODES, weights_for
    blend = float(getattr(cfg, "quality_blend_pct", 0.0) or 0.0)
    weight = {"momentum": [(cb.LABELS[cb.MOMENTUM], 1 - blend)], "quality": [(cb.LABELS[cb.MOMENTUM], blend)]}
    for m in COMPOSITE_MODES:
        for k, w in weights_for(m).items():
            if w > 0:
                weight.setdefault(k, []).append((cb.LABELS.get(m, m), w))
    r = record()
    rows = [{"name": NAMES[k], "before": v["before"], "after": v["after"], "verdict": v["verdict"], "word": VERDICT[v["verdict"]], "weights": weight.get(k, []), "beat": v["beat"]}
            for k, v in r["inputs"].items() if k in NAMES]
    return {"rows": rows, "score": r["inputs"]["score"], "no_past": [{"name": n, "weights": weight.get(k, [])} for k, n in NO_PAST.items()],
            "stocks": r["stocks"], "from": r["from"][:4], "to": r["to"][:4]}


def bands() -> list:
    """What followed a Momentum score in the past, for stocks above their 200-day average."""
    return [_odds(b) for b in record()["bands"] if b["above200"]]


def odds(score, above200) -> dict | None:
    """The band of one stock: how many were higher after 1, 3, 6 and 12 months, and of all stocks on the same days."""
    if score is None or above200 is None:
        return None
    b = next((b for b in record()["bands"] if b["from"] <= score < b["to"] and b["above200"] == bool(above200)), None)
    return _odds(b) if b and b["n"] >= 1000 else None


def _odds(b: dict) -> dict:
    name = f"under {b['to']}" if b["from"] == 0 else f"{b['from']} and over" if b["to"] > 100 else f"{b['from']} to {b['to']}"
    return {"band": name, "above200": b["above200"], "n": b["n"], "ahead": [{"months": m, **b["ahead"][k]} for k, m in MONTHS if b["ahead"].get(k)]}


@lru_cache(maxsize=1)
def _signals() -> dict:
    """{signal id: {name, side, hit, usual, times}} of the signals that came true clearly more often than chance."""
    from trading.triggers import CALIBRATION
    out = {}
    for path in RUNS:
        with open(path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                tid = r["trigger_id"]
                if (CALIBRATION.get(tid) or {}).get("proof_tag") not in ("VERIFIED", "SUPPORTED") or r["side"] not in HITS or tid in out:
                    continue
                hit, usual = AGAIN.get(tid) or (float(r["hit_rate_pct"]), float(r["baseline_rate_pct"]))
                out[tid] = {"id": tid, "name": r["name"], "side": r["side"], "hit": hit, "usual": usual, "times": hit / usual, "what": HITS[r["side"]]}
    return out


def signals(portfolio, ticker: str) -> dict | None:
    """The signals that fired for the stock at the last signal pass: those with a record, the
    strongest first, and how many have none."""
    w = getattr(portfolio, "trigger_watch", None)
    row = ((w or {}).get("rows") or {}).get(ticker) if isinstance(w, dict) else None
    if not isinstance(row, dict):
        return None
    fired, known = row.get("fired") or [], _signals()
    return {"asof": row.get("asof"), "fired": len(fired), "rows": sorted((known[t] for t in fired if t in known), key=lambda x: -x["times"])}


def signals_of(portfolio, tickers) -> dict:
    """{ticker: its strongest signal with a record}, for the scan rows. {} on a damaged record."""
    try:
        got = ((t, signals(portfolio, t)) for t in tickers)
        return {t: s["rows"][0] for t, s in got if s and s["rows"]}
    except Exception:                                       # noqa: BLE001
        import logging
        logging.getLogger("sourceborn.web").exception("signals beside the picks")
        return {}
