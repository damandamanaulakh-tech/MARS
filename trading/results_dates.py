"""Row D21: the day each company's results were first told to the exchange.

The valuation assumed "45 days after the period ends" for every company. The real
day is in NSE's lists of results: the older one (to about March 2025) and the
integrated filings since. The first telling counts; a corrected filing later does
not move it. Shown on the Den and used for the date its own valuation starts from.
The exit targets never read a publication date (web/valuation_chain_view.row_for).
"""
from __future__ import annotations

import csv
import logging
from pathlib import Path

import httpx

from .shareholding_filing import HEADERS, day_of

log = logging.getLogger(__name__)
FILE = Path(__file__).resolve().parents[1] / "data" / "results_dates_2021_2026.csv"
OLD_URL = "https://www.nseindia.com/api/corporates-financial-results"
URL = "https://www.nseindia.com/api/integrated-filing-results"
LATEST = 200                                    # days after the period's end: a later "first" telling is a refiling
_file: dict | None = None


def parse(old, new) -> dict:
    """{period end: the first day its results were told}, both ISO."""
    out: dict = {}
    pairs = [(r.get("toDate"), r.get("broadCastDate") or r.get("filingDate")) for r in old or []] + [(r.get("qe_Date"), r.get("broadcast_Date")) for r in new or []]
    for end, told in pairs:
        end, told = day_of(end), day_of(told)
        if end and told and 0 < (told - end).days <= LATEST:
            key = end.isoformat()
            out[key] = min(out.get(key, "9999"), told.isoformat())
    return out


def fetch(symbol: str, timeout: float = 20.0) -> dict:
    """The integrated filings of one company. Raises when NSE refuses."""
    r = httpx.get(URL, params={"index": "equities", "symbol": symbol, "type": "Integrated Filing- Financials", "page": 1, "size": 50},
                  headers=HEADERS, timeout=timeout, follow_redirects=True)
    r.raise_for_status()
    rows = r.json().get("data")
    if not isinstance(rows, list):
        raise ValueError("NSE's answer is not a list of results")
    return parse([], rows)


def of(symbol: str) -> dict:
    """The committed days of a company (199 of the 200 valued ones, read from NSE on 23 Dec 2026), and those stored since."""
    global _file
    if _file is None:
        got: dict = {}
        try:
            with open(FILE, newline="", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    got.setdefault(r["symbol"], {})[r["period_end"]] = r["published"]
        except OSError:
            log.warning("results dates: %s is missing", FILE.name)
        _file = got
    from . import company_facts
    return {**(company_facts.stored(symbol).get("published") or {}), **_file.get(symbol, {})}
