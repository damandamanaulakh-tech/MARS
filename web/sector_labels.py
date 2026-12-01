"""Sector labels for the screens — DISPLAY ONLY.

Owner ask 2026-12-01: "mostly stocks are under unknown, i hope NSE/BSE must
listed it already, app should take the segment from there such as IT, Metal
etc". Asked whether the labels should also count for the 12-per-sector
buying limit, they picked "Show only".

So this module NEVER feeds a buying rule. The sector caps in `trading/risk.py`
read `cfg.sector_map` and nothing else; this module never writes to it, and
neither the engine nor risk imports this file (test-pinned).

Order of a label, first real one wins:
  1. the app's own label (cfg.sector_map, or the label stored on the
     position at its buy) — unchanged wherever it was already shown;
  2. NSE's official industry for the company, from NSE's broad-market list
     (`trading.sector_identity.snapshot()`: the stored copy, else the dated
     file committed in data/sector_identity_snapshot.json), written in the
     app's own words (`NSE_TO_APP`) so one sector reads as one group;
  3. "Unknown" — the company is in neither. Said so, never guessed.

`NSE_TO_APP` is not a judgement made here: each NSE industry maps to the word
the app's own sector map already gives MOST of that industry's companies
(cross-tab of the 253 mapped names against NSE's list, 2026-12-01; a test
recomputes it). Two industries have no clear app word ("Services" is split
across four app words, "Forest Materials" has no mapped company) — they keep
NSE's own word.
"""
from __future__ import annotations

import threading
import time
from typing import Optional

UNKNOWN = "Unknown"

NSE_TO_APP = {
    "Automobile and Auto Components": "Auto",
    "Capital Goods": "Capital Goods",
    "Chemicals": "Chemicals",
    "Construction": "Construction",
    "Construction Materials": "Construction",
    "Consumer Durables": "Consumer",
    "Consumer Services": "Consumer",
    "Diversified": "Diversified",
    "Fast Moving Consumer Goods": "FMCG",
    "Financial Services": "Financial",
    "Healthcare": "Pharma",
    "Information Technology": "IT",
    "Media Entertainment & Publication": "Media",
    "Metals & Mining": "Metal",
    "Oil Gas & Consumable Fuels": "Energy",
    "Power": "Utilities",
    "Realty": "Construction",
    "Telecommunication": "Telecom",
    "Textiles": "Textiles",
    "Utilities": "Utilities",
}

# The NSE list is re-read at most once an hour per process: a page render
# must never read the database (or anything slower) for every row.
CACHE_TTL_S = 3600.0
_LOCK = threading.Lock()
_CACHE: dict = {"at": None, "index": None}


def _real(label) -> Optional[str]:
    lab = str(label or "").strip()
    return lab if lab and lab != UNKNOWN else None


def _build_index() -> dict:
    """{ticker: {"industry", "company"}} plus the list's size and date."""
    rows: dict = {}
    asof = ""
    count = 0
    try:
        from trading import sector_identity
        snap = sector_identity.snapshot() or {}
        sources = snap.get("sources") or {}
        # The broad-market list first; a sector basket adds nothing new in
        # practice but is read so a name in one is never left unlabelled.
        order = ["Total Market"] + sorted(n for n in sources if n != "Total Market")
        for name in order:
            src = sources.get(name) or {}
            for ticker, row in (src.get("rows") or {}).items():
                industry = str((row or {}).get("industry") or "").strip()
                if industry and ticker not in rows:
                    rows[ticker] = {"industry": industry,
                                    "company": str((row or {}).get("company") or "")}
        tm = sources.get("Total Market") or {}
        asof = str(tm.get("observed_at") or "")[:10]
        count = int(tm.get("count") or len(tm.get("rows") or {}))
    except Exception:
        rows = {}
    return {"rows": rows, "asof": asof, "count": count}


def nse_index() -> dict:
    now = time.monotonic()
    with _LOCK:
        at, idx = _CACHE["at"], _CACHE["index"]
        if idx is not None and at is not None and now - at < CACHE_TTL_S:
            return idx
    idx = _build_index()
    with _LOCK:
        _CACHE.update(at=now, index=idx)
    return idx


def clear_cache() -> None:
    with _LOCK:
        _CACHE.update(at=None, index=None)


def label_for(ticker: str, *app_labels, index: Optional[dict] = None) -> dict:
    """{label, source, industry, note} for one company.

    app_labels — the app's own labels in the caller's order (e.g. the label
    stored on the position, then cfg.sector_map); the first real one wins
    and is returned unchanged with source "app".
    """
    for lab in app_labels:
        real = _real(lab)
        if real:
            return {"label": real, "source": "app", "industry": None, "note": ""}
    idx = index if index is not None else nse_index()
    row = (idx.get("rows") or {}).get(ticker)
    if row:
        industry = row["industry"]
        word = NSE_TO_APP.get(industry, industry)
        asof = idx.get("asof") or ""
        return {"label": word, "source": "nse", "industry": industry,
                "note": (f"NSE industry: {industry}"
                         f"{' (NSE list of ' + asof + ')' if asof else ''}"
                         " — shown only, the buying limits do not use it")}
    count = idx.get("count") or 0
    return {"label": UNKNOWN, "source": "none", "industry": None,
            "note": (f"Not in NSE's broad-market list ({count} companies)"
                     if count else "NSE's industry list is not available")
                    + " — no sector source for this company yet"}


def display_map(positions, sector_map: Optional[dict]) -> dict:
    """{ticker: label} for the held names, app label first (cfg.sector_map,
    then the position's stored label), NSE second. For grouping screens."""
    sm = sector_map or {}
    idx = nse_index()
    out = {}
    for ticker, pos in (positions or {}).items():
        out[ticker] = label_for(ticker, sm.get(ticker),
                                getattr(pos, "sector", None), index=idx)["label"]
    return out
