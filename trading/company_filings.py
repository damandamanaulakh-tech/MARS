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
_UNITS = {"lakh crore": 1e5, "crore": 1.0, "cr": 1.0, "lakh": 0.01, "lac": 0.01, "million": 0.1, "mn": 0.1, "billion": 100.0, "bn": 100.0}
_NUM = r"(\d[\d,]*(?:\.\d+)?)\s*(?:(lakh\s+(?:crores?|crs?)|crores?|crs?|lakhs?|lacs?|millions?|mn|billions?|bn)\b)?"
_ABOUT = r"(?:(?:is|of|at|approximately|approx\.?|about|around|nearly|over)\s+){0,3}"
#: a number is money only beside its own rupee word, or as "value is 194.49 crore": "13Cr tubes", "5 lakh tonnes" and "USD 5 lakh" are not
_AMOUNT = re.compile(rf"(?:₹|\brs\b\.?|\binr\b|\brupees\b)\s*{_NUM}|(?<![\d.,]){_NUM}\s*rupees\b"
                     rf"|\b(?:values?|valued|worth)\s+{_ABOUT}(?=\d[\d,.]*\s*(?:crore|crs?\b|lakh)){_NUM}", re.I)
_FOREIGN = re.compile(r"\s*(?:\w+\.?\s+){0,2}(?:dollars?|usd|euros?|eur|pounds?|gbp|yen|jpy|taka|dirhams?|aed|riyals?|sar)\b", re.I)
#: what the words just before an amount, or just after it, name instead of the new order
_OTHER = re.compile(r"order ?books?|outstanding|previous|earlier|penalt|guarantee|deposit|net worth|turnover|revenue|\bincome|\bprofit|\bsales\b|in ?flow|intake"
                    r"|year[- ]to[- ]date|\bytd\b|\bso far\b|unexecuted|orders? (?:in|on) hand|pipeline|outlay|supplied material|\b(?:gst|tax(?:es)?) (?:of|at)\s*$", re.I)
_OF_TIME = r"(?:month|year|annum|unit|day|mt|tonnes?|tons?|kg|kwh|mwh|mw|share|piece|vehicle|coach|wagon|bus)\b"
_EACH = re.compile(rf"\s*\(?\s*(?:/\s*{_OF_TIME}|an?\s+{_OF_TIME}|per\b|each\b|every\b|annual(?:ly)?\b|yearly\b|monthly\b|p\.\s?a\b)", re.I)
_YEARLY = re.compile(r"\bannual(?:ised)? (?:\w+ )?(?:value|revenue|rent|amount|fees?)\b|\b(?:unit|monthly) (?:price|rent|value|fees?)\b", re.I)
#: an amount is tied to the order when the words before it name one and end in "for", "worth", "valued at" ...: not "an order under the Rs 5,000 crore mission"
_ORDER = re.compile(r"\b(?:orders?|contracts?|loas?|letters? of \w+|agreements?|awarded|value[ds]?|worth|consideration)\b", re.I)
_TIED = re.compile(r"(?:\b(?:worth|valued?|for|of|at|is|to|as|about|around|approximately|approx|nearly|over|than)\b\.?|[(:=-])\s*$", re.I)
#: the order's own total, never "total order inflow", "total cost of the project"
_TOTAL = re.compile(r"\b(?:total|aggregate|combined|cumulative)\s+(?:(?:order|contract|project|work|basic|estimated|approximate|awarded)s?\s+)*(?:value|worth|amount|consideration|sum|size|price|of)\b"
                    r"|\btotall?ing\b|\baggregating\b|\bin total\b", re.I)
#: the amount told is not this company's, not the change, or not one amount
_UNCLEAR = re.compile(r"\bjoint venture|\bconsortium|\bJVs?\b|\bshare (?:of|in)\b|\b(?:revis|reduc|increas|enhanc|amend)\w*\b[^.;]{0,60}\b(?:from|by)\s+(?:₹|rs|inr)"
                      r"|\bbetween\s+(?:₹|rs|inr)|\brange of\b|(?:crores?|crs?|lakhs?|\d)\s*(?:to|-|–)\s*(?:₹|rs|inr|\d[\d,.]*\s*(?:crore|crs?\b|lakh))", re.I)
_ENDED = re.compile(r"\b(?:terminat|cancell?|surrender|withdraw|withdr[ae]w)\w*", re.I)
_MAY_END = re.compile(r"\b(?:can|may|could|might|right to|subject to|entitled to|unless|if)\b[^.;]{0,40}$", re.I)


def order_crore(text: str) -> float | None:
    """The rupee value of the order an announcement tells of, in crore: the order's own
    total, else the first amount the words tie to the order, else the only amount told.
    None when there is none (kept secret, only a foreign currency), when the order has
    ended, or when it cannot be told whose or how much of it is meant (a joint venture,
    a change from one value to another, a range, two amounts and neither tied to the
    order): then the page sends the reader to the document."""
    text = (text or "").replace("/-", " ")
    if _UNCLEAR.search(text) or any(not _MAY_END.search(text[:m.start()]) for m in _ENDED.finditer(text)):
        return None
    tied, loose = [], []
    for part in re.split(r"(?<=[A-Za-z0-9)])\.\s+(?=[A-Z])", text):
        seen = 0
        for m in _AMOUNT.finditer(part):
            # the third form begins with its own tying word ("value is 194.49 crore")
            before, after = part[seen:m.start(5) if m[5] else m.start()], re.split(r"[,;(]", part[m.end():], maxsplit=1)[0]
            seen = m.end()
            if _OTHER.search(before) or _OTHER.search(after[:40]) or _YEARLY.search(before) or _EACH.match(part[m.end():]) or (m[5] and _FOREIGN.match(part[m.end():])):
                continue
            unit = " ".join((m[2] or m[4] or m[6] or "").lower().split())
            unit = "lakh crore" if unit.startswith("lakh c") else unit.rstrip("s") if unit not in _UNITS else unit
            value = round(float((m[1] or m[3] or m[5]).replace(",", "")) * (_UNITS[unit] if unit else 1e-7), 2)
            if value < 0.01:
                continue
            if _TOTAL.search(before):
                return value
            (tied if _ORDER.search(before) and _TIED.search(before) else loose).append(value)
    return tied[0] if tied else loose[0] if len(set(loose)) == 1 else None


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
