"""Rows D6, D41: what a company told the exchange, and how big a new order is.

NSE serves every announcement with its subject, the first lines, the document and,
since about 17 December 2026, a short summary written by NSE. The value of an order
is read from that summary; the document itself (a scanned PDF as a rule) is linked,
not read. Display only: nothing buys, sells or scores on it.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime

import httpx

from .online_resources import safe_url

log = logging.getLogger(__name__)
URL = "https://www.nseindia.com/api/corporate-announcements"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
           "Accept": "application/json", "Referer": "https://www.nseindia.com/"}
ORDER = "Bagging/Receiving of orders/contracts"
#: filed by every company every quarter, or copies of what was filed before
ROUTINE = frozenset({"Trading Window", "Copy of Newspaper Publication", "Loss of Share Certificates", "Loss/Duplicate-Share Certificate-XBRL",
                     "Certificate under SEBI (Depositories and Participants) Regulations, 2018"})
TEXT_CAP = 420
_UNITS = {"crore": 1.0, "crores": 1.0, "cr": 1.0, "lakh": 0.01, "lakhs": 0.01, "lac": 0.01, "lacs": 0.01}
_AMOUNT = re.compile(r"(?P<rs>₹|\brs\b\.?|\binr\b|\brupees\b)?\s*(?P<n>\d[\d,]*(?:\.\d+)?)\s*(?P<u>crores?|cr|lakhs?|lacs?)?\b(?P<after>\s*rupees)?", re.I)
#: sentences whose amount is not the new order
_OTHER = re.compile(r"order ?book|outstanding|previous|earlier|penalt|guarantee|terminat|cancel|surrender|net worth|turnover", re.I)
_ENDED = re.compile(r"terminat|cancel|surrender|withdraw", re.I)


def order_crore(text: str) -> float | None:
    """The rupee value of the order an announcement tells of, in crore: the first
    rupee amount in a sentence that is not about something else. None when there is
    none (kept secret, only a foreign currency), or when the order has ended."""
    if not text or _ENDED.search(text):
        return None
    for part in re.split(r"(?<=[A-Za-z0-9)])\.\s+(?=[A-Z])", text):
        if _OTHER.search(part):
            continue
        for m in _AMOUNT.finditer(part):
            unit = (m["u"] or "").lower()
            if not (m["rs"] or m["after"] or unit):
                continue                                    # a count, a voltage, a date
            value = float(m["n"].replace(",", ""))
            value = value * _UNITS[unit] if unit else value / 1e7
            if value >= 0.01:
                return round(value, 2)
    return None


def parse(rows) -> list:
    """[{symbol, at, kind, text, summary, url, crore}], newest first; routine filings left out."""
    out = []
    for r in rows or []:
        kind, sym = str(r.get("desc") or "").strip(), str(r.get("symbol") or "").strip()
        try:
            at = datetime.strptime(str(r.get("sort_date")), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if not sym or not kind or kind in ROUTINE:
            continue
        said = " ".join(str(r.get("voiceSummary") or "").split())
        out.append({"symbol": sym, "at": at.isoformat(sep=" ", timespec="minutes"), "kind": kind, "summary": bool(said),
                    "text": (said or " ".join(str(r.get("attchmntText") or "").split()))[:TEXT_CAP],
                    "url": safe_url(str(r.get("attchmntFile") or "")), "crore": order_crore(said) if kind == ORDER else None})
    return sorted(out, key=lambda x: x["at"], reverse=True)


def fetch(start: date, end: date, symbol: str = "", timeout: float = 40.0) -> list:
    """The announcements of a window, one company or all. Raises when NSE refuses."""
    asked = {"index": "equities", "from_date": start.strftime("%d-%m-%Y"), "to_date": end.strftime("%d-%m-%Y")}
    r = httpx.get(URL, params={**asked, **({"symbol": symbol} if symbol else {})}, headers=HEADERS, timeout=timeout, follow_redirects=True)
    r.raise_for_status()
    rows = r.json()
    if not isinstance(rows, list):
        raise ValueError("NSE's answer is not a list of announcements")
    return parse(rows)
