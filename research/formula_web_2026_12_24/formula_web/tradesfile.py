"""The owner's closed trades: the app's Trades download (trades.csv), or its fuller file for this program (.json)."""
from __future__ import annotations

import json

import pandas as pd

from .core import SEGMENTS, Trade, num

KEPT = ("buy", "sale", "stop_moves", "stop_moves_since", "stop_moves_left_out", "changes", "changes_left_out")       # of the fuller file's record
NEED = ("ticker", "qty", "entry_date", "exit_date", "entry_price", "exit_price", "net_pnl", "reason")


def segment(r: dict) -> str:
    """Which segment bought it; '' when the file does not say."""
    told = str(r.get("segment") or r.get("mode") or "").strip()
    why, tags = str(r.get("reasoning") or "").strip(), str(r.get("tags") or "")
    if "ocean" in tags or why.upper().startswith("OCEAN"):
        return "ocean"
    if told in SEGMENTS or told == "ocean":
        return told
    if why.startswith(("MOM ", "NIFTY200_MOMENTUM")) or why.upper().startswith("OWNER BUY") or "owner_pick" in tags or "buy_desk" in tags:
        return "nifty200_momentum"
    if r.get("reason") == "SQUARE_OFF":                 # only Intraday holdings are closed at 15:25; a same-day stop proves nothing
        return "intraday"
    return ""


def read(path: str):
    """(rows as a DataFrame in Indian time, the owner's settings or {}, {why: count} of rows left out).
    The fuller file is the app's Reports > Trades with buy record (schema mars-closed-trades-1)."""
    settings, records = {}, {}
    if str(path).lower().endswith(".json"):
        doc = json.load(open(path))
        rows = doc.get("closed_trades") or []
        settings = dict(doc.get("settings") or {}, _segments=doc.get("segments") or {}, _made=doc.get("made") or "",
                        _record_not_found=int(doc.get("record_not_found") or 0), _with_record=int(doc.get("with_record") or 0))
        t = pd.DataFrame([{k: v for k, v in r.items() if not isinstance(v, (dict, list))} | {"tags": ",".join(r.get("tags") or [])} for r in rows])
        records = {i: {k: r.get(k) for k in KEPT if r.get(k)} for i, r in enumerate(rows)}
    else:
        t = pd.read_csv(path)
    lack = [c for c in NEED if c not in t.columns]
    if lack:
        raise SystemExit("This is not the app's Trades file: it lacks " + ", ".join(lack))
    for k in ("entry_date", "exit_date"):
        t[k] = pd.to_datetime(t[k], format="ISO8601") + pd.Timedelta(hours=5, minutes=30)       # the app stores UTC
    for k in ("qty", "entry_price", "exit_price", "net_pnl"):
        t[k] = pd.to_numeric(t[k], errors="coerce")
    t["record"] = [records.get(i, {}) for i in range(len(t))]
    said = {}
    for why, bad in (("restated for a split or bonus", t.reason == "CORPORATE_ACTION_RESTATED"), ("no price or quantity", ~(t.entry_price * t.qty > 0)),
                     ("no result on file", t.net_pnl.isna())):
        if bad.any():
            said[why] = int(bad.sum())
            t = t[~bad]
    t["seg"] = [segment(r) for r in t.to_dict("records")]
    return t.reset_index(drop=True), settings, said


def _record(g) -> dict:
    """What the app stored: the buy from the first part that has it, the sale and the stop moves from the last sale."""
    parts = [r or {} for r in g.record]
    buy = next((r["buy"] for r in parts if r.get("buy")), {})
    last = parts[-1]
    return {k: v for k, v in (("buy", buy), *((k, last.get(k)) for k in KEPT[1:])) if v}


def not_momentum(r) -> bool:
    """A buy with no segment on file that cannot be a Momentum buy: MARS itself files it as "other", or its text is the one
    only Short, Swing, Positional and Intraday buys get (engine.scan writes "MOM ..." for Momentum)."""
    told = str(r.get("segment") or r.get("mode") or "").strip()
    return told == "other" or str(r.get("reasoning") or "").strip().startswith("Score ")


def buys(t: pd.DataFrame) -> list:
    """One Trade a buy: a buy sold in parts stands in the file as several rows with one buy time and price."""
    out = []
    for (ticker, when, px), g in t.groupby(["ticker", "entry_date", "entry_price"], sort=False):
        g = g.sort_values("exit_date")
        last, qty = g.iloc[-1], float(g.qty.sum())
        segs = [s for s in g.seg if s]
        out.append(Trade(key=f"{ticker}|{when:%Y-%m-%d %H:%M}", ticker=str(ticker), seg=segs[0] if segs else "", when=when, day=when.normalize(), raw_px=float(px), px=None,
                         qty=qty, ticket=float(px) * qty, out=last.exit_date, out_px=float(last.exit_price), net=float(g.net_pnl.sum()),
                         actual=float(g.net_pnl.sum()) / (float(px) * qty), reason=str(last.reason), reasons=tuple(str(x) for x in g.reason),
                         entry_score=num(last.get("entry_score")), tags=str(last.get("tags") or "").replace("nan", ""),
                         reasoning=str(last.get("reasoning") or "").replace("nan", ""), record=_record(g),
                         not_mom=not segs and any(not_momentum(r) for r in g.to_dict("records"))))
    out.sort(key=lambda x: x.when)
    seen: dict = {}
    for tr in out:                                  # two buys of one stock in the same minute: the key must still be one buy's
        seen[tr.key] = seen.get(tr.key, 0) + 1
        if seen[tr.key] > 1:
            tr.key += f" #{seen[tr.key]}"
    return out
