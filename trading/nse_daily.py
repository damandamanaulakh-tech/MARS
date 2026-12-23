"""Rows D1, D31, D32, D45: what NSE publishes once an evening, read and parsed.

Facts for screens. Nothing here is read by a buy, a sell or a score. A file that is
missing, of another day or without the expected columns gives None: never a
quiet "nothing to report".
"""
from __future__ import annotations

import csv
import io
import logging
import zipfile
from datetime import date, datetime
from typing import Callable, Optional

log = logging.getLogger(__name__)
ARCHIVE = "https://nsearchives.nseindia.com"
_HEADERS = {"User-Agent": "Mozilla/5.0"}
ROMAN = {"1": "I", "2": "II", "3": "III", "4": "IV"}
#: column of NSE's surveillance file (as it starts) -> (tag, has stages). 100
#: there means "does not apply"; stages count up from 1 (GSM from 0).
FLAGS = (("Long_Term_Additional", "ASM", True), ("Short_Term_Additional", "ASM short-term", True), ("ESM", "ESM", True),
         ("GSM", "GSM", True), ("Insolvency_Resolution", "insolvency", False), ("Under BZ/SZ", "BZ series", False),
         ("Pledge", "pledge watch", False), ("Derivative contracts in the scrip to be moved", "leaves F&O", False))
#: The filters printed in words, for the tooltip and the stock card.
MEANING = {"ASM": "NSE's extra watch on unusual price or volume; the exchange may ask for the full price up front",
           "ASM short-term": "the same watch, for a move of a few days",
           "ESM": "extra watch on a small company; higher stages trade only in periodic auctions",
           "GSM": "graded watch on a weak company; higher stages limit trading days",
           "insolvency": "the company is in or near insolvency proceedings",
           "BZ series": "the company broke listing rules; delivery trades only",
           "pledge watch": "NSE's watch for a high pledge of promoter shares",
           "leaves F&O": "NSE is ending its futures and options",
           "F&O ban": "open positions passed 95% of the limit: no new futures or options positions that day",
           "band": "the most the price may move in a day"}


def _get(url: str) -> Optional[bytes]:
    import httpx
    try:
        r = httpx.get(url, timeout=25.0, follow_redirects=True, headers=_HEADERS)
    except Exception as e:                                     # noqa: BLE001
        log.info("NSE file %s: %s", url.rsplit("/", 1)[-1], e)
        return None
    return r.content if r.status_code == 200 and r.content else None


def _table(raw: Optional[bytes], *need: str) -> Optional[list]:
    """The rows of a CSV as dicts with trimmed names; None without the columns."""
    if not raw:
        return None
    lines = raw.decode("latin-1").lstrip("\ufeff").splitlines()
    at = next((i for i, ln in enumerate(lines[:5]) if all(n.lower() in ln.lower() for n in need)), None)
    if at is None:
        return None
    rows = [r for r in csv.reader(lines[at:]) if any(c.strip() for c in r)]
    head = [h.strip() for h in rows[0]]
    return [dict(zip(head, (c.strip() for c in r))) for r in rows[1:] if len(r) >= len(need)]


def _iso(text: str) -> str:
    try:
        return datetime.strptime(str(text).strip().title(), "%d-%b-%Y").date().isoformat()
    except ValueError:
        return ""


def _num(text) -> Optional[float]:
    try:
        v = float(str(text).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def surveillance(day: date, get: Callable = _get) -> Optional[dict]:
    """Row D1: {symbol: [tag, ...]} for the evening of `day` - the watch lists, price
    bands below 20%, the F&O ban of the next session and how much of the
    position limit is used. None without the watch-list file."""
    rows = _table(get(f"{ARCHIVE}/content/cm/REG1_IND{day:%d%m%y}.csv"), "Symbol", "GSM", "ESM")
    if not rows or len(rows) < 1000:
        return None
    out: dict = {}
    columns = [(next((k for k in rows[0] if k == col or (len(col) > 8 and k.startswith(col))), None), tag, staged) for col, tag, staged in FLAGS]
    if any(c is None for c, _t, _s in columns):
        log.warning("NSE's surveillance file of %s lost a column", day)
        return None
    for r in rows:
        tags = []
        for col, tag, staged in columns:
            v = r.get(col, "")
            if v in ("", "100") or not v.isdigit():
                continue
            tags.append(f"{tag} {ROMAN.get(v, v)}" if staged else tag)
        if tags:
            out[r["Symbol"]] = tags
    parts = ["watch lists"]
    bands = _table(get(f"{ARCHIVE}/content/equities/sec_list.csv"), "Symbol", "Series", "Band")
    if bands and len(bands) >= 1000:
        parts.append("price bands")
        for r in bands:
            b = _num(r["Band"])
            if b is not None and b < 20:
                out.setdefault(r["Symbol"], []).append(f"band {b:g}%")
    ban_day, limits = "", {}
    raw = get(f"{ARCHIVE}/content/fo/fo_secban.csv")
    lines = (raw or b"").decode("latin-1").splitlines()
    if lines and "ban for trade date" in lines[0].lower():
        ban_day = _iso(lines[0].rsplit("Date", 1)[-1].strip(" :,"))
        if ban_day > day.isoformat():
            parts.append("F&O ban")
            for ln in lines[1:]:
                sym = ln.split(",")[-1].strip()
                if sym:
                    out.setdefault(sym, []).append("F&O ban")
        else:
            ban_day = ""                                        # yesterday's list: not the next session's
    raw = get(f"{ARCHIVE}/archives/nsccl/mwpl/combineoi_{day:%d%m%Y}.zip")
    try:
        z = zipfile.ZipFile(io.BytesIO(raw)) if raw else None
        name = next((n for n in z.namelist() if n.lower().endswith(".csv")), "") if z else ""
        for r in _table(z.read(name) if name else None, "NSE Symbol", "MWPL", "Future Equivalent") or ():
            cap, used = _num(r["MWPL"]), _num(r["Future Equivalent Open Interest"])
            if cap and used is not None:
                limits[r["NSE Symbol"]] = round(100 * used / cap, 1)
        if limits:
            parts.append("position limits")
    except (zipfile.BadZipFile, KeyError) as e:
        log.warning("NSE's position-limit file of %s: %s", day, e)
    return {"day": day.isoformat(), "tags": out, "ban_day": ban_day, "limits": limits, "parts": parts}


def deals(get: Callable = _get) -> Optional[dict]:
    """Row D31: the day's bulk and block deals, every row. NSE serves only the
    newest day, so a missed evening cannot be asked for later. None when either
    file is unreadable."""
    out, days = [], set()
    for kind in ("bulk", "block"):
        rows = _table(get(f"{ARCHIVE}/content/equities/{kind}.csv"), "Symbol", "Client Name", "Quantity Traded")
        if rows is None:
            return None
        for r in rows:
            iso, qty = _iso(r.get("Date", "")), _num(r.get("Quantity Traded"))
            side = r.get("Buy/Sell", "").upper()
            if not iso or qty is None or side not in ("BUY", "SELL"):
                continue                                        # "NO RECORDS" and the like
            days.add((kind, iso))
            price = next((_num(v) for k, v in r.items() if k.startswith("Trade Price")), None)
            out.append([kind, iso, r["Symbol"], side, qty, price, r.get("Client Name", "")[:80]])
    day = max((d for k, d in days if k == "bulk"), default="")
    if not day:
        return None                                             # bulk deals happen every session
    return {"day": day, "rows": [r for r in out if r[1] == day]}


def short_selling(day: date, get: Callable = _get) -> Optional[dict]:
    """Row D32: shares sold short, as reported on `day` for the session before."""
    rows = _table(get(f"{ARCHIVE}/archives/equities/shortSelling/shortselling_{day:%d%m%Y}.csv"), "Symbol Name", "Quantity")
    if rows is None:
        return None
    qty, days = {}, set()
    for r in rows:
        q, iso = _num(r.get("Quantity")), _iso(r.get("Trade Date", ""))
        if q is not None and iso:
            qty[r["Symbol Name"]] = qty.get(r["Symbol Name"], 0) + q
            days.add(iso)
    if len(days) != 1 or max(days) > day.isoformat():
        return None
    return {"day": days.pop(), "qty": qty}


def participant_trades(day: date, get: Callable = _get) -> Optional[dict]:
    """Row D45: contracts each group bought and sold that day in futures and options."""
    raw = get(f"{ARCHIVE}/content/nsccl/fao_participant_vol_{day:%d%m%Y}.csv")
    rows = _table(raw, "Client Type", "Future Index Long", "Option Index Put Short")
    title = (raw or b"").decode("latin-1").split("\n", 1)[0]
    if not rows or f"{day:%b} {day.day}, {day.year}" not in title.replace(f"{day:%b} 0", f"{day:%b} "):
        return None
    out = {}
    for r in rows:
        v = {k: _num(x) for k, x in r.items() if k != "Client Type"}
        if any(x is None for x in v.values()):
            return None
        g = {k.lower(): x for k, x in v.items()}
        out[r["Client Type"]] = {
            "index futures": [g["future index long"], g["future index short"]],
            "stock futures": [g["future stock long"], g["future stock short"]],
            "index calls": [g["option index call long"], g["option index call short"]],
            "index puts": [g["option index put long"], g["option index put short"]],
            "stock calls": [g["option stock call long"], g["option stock call short"]],
            "stock puts": [g["option stock put long"], g["option stock put short"]]}
    return {"day": day.isoformat(), "groups": out} if "FII" in out else None
