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
from datetime import date
from pathlib import Path

import httpx

from .shareholding_filing import HEADERS, day_of

log = logging.getLogger(__name__)
FILE = Path(__file__).resolve().parents[1] / "data" / "results_dates_2021_2026.csv"
OLD_URL = "https://www.nseindia.com/api/corporates-financial-results"
URL = "https://www.nseindia.com/api/integrated-filing-results"
FILE_READ = "2026-12-23"                        # the evening job goes on from there
PAGE = 1000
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


def fetch(start: date, end: date, timeout: float = 40.0) -> dict:
    """{symbol: {period end: day told}} of every company that told results from `start` to
    `end` (about 1,200 filings in the busiest week). Raises when NSE refuses."""
    out: dict = {}
    for page in range(1, 13):
        r = httpx.get(URL, params={"index": "equities", "type": "Integrated Filing- Financials", "from_date": f"{start:%d-%m-%Y}",
                                   "to_date": f"{end:%d-%m-%Y}", "page": page, "size": PAGE}, headers=HEADERS, timeout=timeout, follow_redirects=True)
        r.raise_for_status()
        said = r.json()
        rows = said.get("data") if isinstance(said, dict) else None
        if not isinstance(rows, list):
            raise ValueError("NSE's answer is not a list of results")
        by: dict = {}
        for x in rows:
            by.setdefault(str(x.get("symbol") or "").strip(), []).append(x)
        for sym, theirs in by.items():
            out[sym] = first_of(out.get(sym), parse([], theirs))
        if len(rows) < PAGE:
            return out
    raise ValueError("more pages of results than expected")


def first_of(a, b) -> dict:
    """Both, the earlier day of a period told twice."""
    a, b = a or {}, b or {}
    return {k: min(a.get(k, "9999"), b.get(k, "9999")) for k in {**a, **b}}


def known() -> set:
    """The companies of the committed file: those with full statements, which the Den values."""
    of("", stored=False)
    return set(_file or {})


def warm(tickers) -> None:
    """One database read for a page's stocks."""
    from . import company_facts
    company_facts.warm(tickers)


def of(symbol: str, stored: bool = True) -> dict:
    """The committed days of a company (199 of the 200 valued ones, read from NSE on 23 Dec 2026), and those stored since
    (`stored` False: a page whose database does not answer)."""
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
    return first_of(company_facts.stored(symbol).get("published") if stored else None, _file.get(symbol))
