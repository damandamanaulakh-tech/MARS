"""Row D40: options and convertibles not yet turned into shares, from the company's
newest quarterly shareholding filing at NSE. Display only.

A company that reports none may still run an option plan through a trust, so "none
reported" is what the page says, never "none".
"""
from __future__ import annotations

import re
from datetime import datetime

import httpx

URL = "https://www.nseindia.com/api/corporate-share-holdings-master"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
           "Accept": "*/*", "Referer": "https://www.nseindia.com/"}
FACTS = {"shares": "NumberOfFullyPaidUpEquityShares", "options": "NumberOfSharesOutstandingESOPGranted",
         "waiting": "NumberOfSharesUnderlyingOutstandingConvertibleSecuritiesWarrantsAndESOP",
         "diluted": "NumberOfSharesOnFullyDilutedBasisIncludingWarrantsESOPAndConvertibleSecurities"}
_HOST = re.compile(r"https://nsearchives\.nseindia\.(?:com|in)/[\w./-]+\.xml", re.I)


def parse(xml: str) -> dict | None:
    """{shares, options, waiting} of the whole company; None when the file has no share count."""
    got = {}
    for name, tag in FACTS.items():
        m = re.search(rf'<[\w-]+:{tag}\s[^>]*contextRef="ShareholdingPattern_ContextI"[^>]*>\s*([\d.]+)\s*<', xml)
        got[name] = float(m[1]) if m else None
    if not got["shares"]:
        return None
    waiting = got["waiting"] if got["waiting"] is not None else got["options"] or 0.0
    return {"shares": got["shares"], "options": got["options"] or 0.0, "waiting": max(waiting, got["options"] or 0.0),
            "pct": round(max(waiting, got["options"] or 0.0) / got["shares"] * 100, 2)}


def latest(symbol: str, timeout: float = 15.0) -> dict:
    """The newest filing's figures with its day. Raises when NSE refuses or the filing cannot be read."""
    r = httpx.get(URL, params={"index": "equities", "symbol": symbol}, headers=HEADERS, timeout=timeout, follow_redirects=True)
    r.raise_for_status()
    rows = []
    for x in r.json():
        try:
            rows.append((datetime.strptime(str(x.get("date")), "%d-%b-%Y").date(), str(x.get("xbrl") or "")))
        except ValueError:
            continue
    for day, link in sorted(rows, reverse=True):
        if _HOST.fullmatch(link):
            f = httpx.get(link, headers=HEADERS, timeout=timeout)
            f.raise_for_status()
            got = parse(f.text)
            if got is None:
                raise ValueError("the filing has no share count")
            return {**got, "day": day.isoformat()}
    raise ValueError("no shareholding filing with figures")
