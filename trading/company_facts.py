"""Rows D30, D33: who owns a company and when it next reports, as the screens read them.

Stored rows (web/company_facts_job.py keeps them) in front of the files fetched once
in August 2026, one row a quarter, newest first. The valuation reads the holdings of
foreign and Indian institutions here too (owner, 24 Dec 2026: "Use newest ownership").
"""
from __future__ import annotations

import csv
import logging
import time
from pathlib import Path
from typing import Callable, Optional

from .shareholding_filing import day_of, one_a_quarter

log = logging.getLogger(__name__)
_FILE = Path(__file__).resolve().parents[1] / "data" / "shareholding_institutional.csv"
KEEP_S = 900.0
_reader: Optional[Callable] = None              # fn(symbols) -> {symbol: {"quarters": [...], "pledge": [...], "results": "YYYY-MM-DD"}}
_kept: dict = {}
_file: Optional[dict] = None


def set_reader(fn: Optional[Callable]) -> None:
    global _reader
    _reader = fn
    _kept.clear()


def _bare(ticker: str) -> str:
    t = str(ticker or "").strip().upper()
    return t[:-3] if t.endswith((".NS", ".BO")) else t


def _file_rows() -> dict:
    global _file
    if _file is None:
        got: dict = {}
        try:
            with open(_FILE, newline="", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    got.setdefault((r.get("symbol") or "").strip().upper(), []).append(r)
        except OSError:
            log.warning("company facts: %s is missing", _FILE.name)
        _file = got
    return _file


def warm(tickers) -> None:
    """One read for a whole page's stocks."""
    want = [s for s in dict.fromkeys(_bare(t) for t in tickers) if s and (s not in _kept or _kept[s][0] < time.monotonic())]
    if not want or _reader is None:
        return
    try:
        got = _reader(want) or {}
    except Exception as e:                                  # noqa: BLE001
        log.warning("company facts of %d stocks: %s", len(want), e)
        return
    until = time.monotonic() + KEEP_S
    if len(_kept) > 3000:
        _kept.clear()
    for s in want:
        _kept[s] = (until, got.get(s) or {})


def stored(ticker: str) -> dict:
    warm([ticker])
    return (_kept.get(_bare(ticker)) or (0, {}))[1]


def quarters(ticker: str, ask: bool = True) -> list:
    """Ownership rows, newest quarter first, one a quarter; a stored row beats the file's of the same quarter.
    ask=False: what warm() fetched before, never a read of the database (the valuation, whose reads are guarded)."""
    told = stored(ticker) if ask else (_kept.get(_bare(ticker)) or (0, {}))[1]
    rows = [{**r, "_first": "0"} for r in _file_rows().get(_bare(ticker), [])] + [{**r, "_first": "1"} for r in told.get("quarters") or []]
    # the same last day told twice: the stored one, then the one told last
    return one_a_quarter(rows, lambda r: day_of(r.get("quarter")), lambda r: (r["_first"], (day_of(r.get("submitted")) or "") and day_of(r.get("submitted")).isoformat()))
