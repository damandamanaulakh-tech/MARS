"""Row D38: foreign investors' money by sector, every two weeks (NSDL).

Display only. NSDL publishes a table for the 1st to the 15th and the 16th to the
month's end, some days later: what foreign portfolio investors held in shares of
each sector, and what they bought less what they sold. No feed has it per stock.
"""
from __future__ import annotations

import calendar
import html
import logging
import re
from datetime import date, datetime, timedelta

import httpx

log = logging.getLogger(__name__)
BASE = "https://www.fpi.nsdl.co.in/web/"
LIST_URL = BASE + "Reports/FPI_Fortnightly_Selection.aspx"
FILE_URL = BASE + "StaticReports/Fortnightly_Sector_wise_FII_Investment_Data/"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
FEED = "fpi_sector"
#: the app's sector strip -> NSDL's sector, only where both mean the same companies
STRIP = {"IT": "Information Technology", "Auto": "Automobile and Auto Components", "Fin Service": "Financial Services",
         "FMCG": "Fast Moving Consumer Goods", "Metal": "Metals & Mining", "Realty": "Realty",
         "Media": "Media, Entertainment & Publication", "Healthcare": "Healthcare", "Consumer Durables": "Consumer Durables",
         "Oil & Gas": "Oil, Gas & Consumable Fuels", "Chemicals": "Chemicals", "Cement": "Construction Materials"}


def last_end(today: date) -> date:
    """The newest fortnight that is over: the 15th, or the end of a month."""
    return today.replace(day=15) if today.day > 15 else today.replace(day=1) - timedelta(days=1)


def _rows(text: str) -> list:
    return [[html.unescape(re.sub(r"<[^>]+>|\s+", " ", c)).strip() for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", r, re.S)]
            for r in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S)]


def _crore(text: str) -> float:
    return float(text.replace(",", ""))


def _period(text: str) -> tuple:
    """"Net Investment December 01-15, 2026" -> (first day, last day)."""
    m = re.fullmatch(r"Net Investment (\w+) (\d+)\s*-\s*(\d+), (\d{4})", text)
    month = datetime.strptime(m[1][:3], "%b").month
    return date(int(m[4]), month, int(m[2])), date(int(m[4]), month, int(m[3]))


def _as_on(text: str) -> date:
    """"AUC as on December 15, 2026" -> that day."""
    return datetime.strptime(text.removeprefix("AUC as on "), "%B %d, %Y").date()


def parse(text: str, today: date | None = None) -> dict | None:
    """{day, start, sectors: {name: [net bought, held at the end]}, before: {name:
    net bought the fortnight before}}, crore rupees of shares; None for a table that
    is not the one expected (its heads, its width, or its own total). The heads are typed
    by hand and name the period twice: both must agree, and it must be over by `today`."""
    try:
        rows = _rows(text)
        heads = [c for c in rows[0] if c]
        if len(heads) != 4 or not heads[0].startswith("AUC") or not heads[3].startswith("AUC"):
            return None
        (_a, before), (start, end) = _period(heads[1]), _period(heads[2])
        if (_as_on(heads[0]), _as_on(heads[3])) != (before, end) or before != start - timedelta(days=1) or end > (today or date.today()):
            log.warning("NSDL's sector table names its days %s", heads)
            return None
        body = [r for r in rows if len(r) == 98]
        head, body = body[0], body[1:]
        # eight blocks of twelve: the four heads, each in rupees and then in dollars
        if head[:3] != ["Sr. No.", "Sectors", "Equity"] or any(head[2 + 24 * k] != "Equity" for k in range(4)):
            return None
        got = {r[1]: [_crore(r[50]), _crore(r[74]), _crore(r[26])] for r in body}
        total = got.pop("Grand Total")
        if len(got) < 20 or any(abs(sum(v[k] for v in got.values()) - total[k]) > 50 for k in range(3)):
            return None
        if end.day not in (15, calendar.monthrange(end.year, end.month)[1]) or start > end:
            return None
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as e:
        log.warning("NSDL's sector table is not the expected one: %s", e)
        return None
    return {"day": end.isoformat(), "start": start.isoformat(), "total": total[0],
            "sectors": {n: v[:2] for n, v in got.items() if any(v)}, "before": {n: v[2] for n, v in got.items() if any(v)}}


def fetch(get=None) -> dict | None:
    """NSDL's newest table. The files are named by hand ("Dec152026", "June302026"),
    so the name is read from NSDL's own list, newest first."""
    get = get or (lambda url: httpx.get(url, headers=HEADERS, timeout=40.0, follow_redirects=True))
    page = get(LIST_URL)
    page.raise_for_status()
    names = re.findall(r"FIIInvestSector_\w+\.html", page.text)
    if not names:
        raise ValueError("NSDL's list names no file")
    table = get(FILE_URL + names[0])
    table.raise_for_status()
    got = parse(table.text)
    if got is None:
        raise ValueError(f"{names[0]} is not the table expected")
    return got


def for_strip(doc: dict | None) -> dict:
    """{strip sector: crore bought less sold} for the sectors both name."""
    have = (doc or {}).get("sectors") or {}
    return {k: have[n][0] for k, n in STRIP.items() if n in have}
