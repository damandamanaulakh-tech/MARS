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
FO_URL = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{:%Y%m%d}_F_0000.csv.zip"
OPTION_COLUMNS = ("XpryDt", "OptnTp", "StrkPric", "OpnIntrst", "ClsPric", "TtlTradgVol", "UndrlygPric")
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


PARTS = ("watch lists", "price bands", "F&O ban", "position limits")


def surveillance(day: date, get: Callable = _get, have: tuple = ()) -> Optional[dict]:
    """Row D1, for the evening of `day`: {day, parts, tags: {part: {symbol: [tag]}},
    ban_day, limits}. The watch lists, price bands below 20%, the F&O ban of the
    next session and how much of the position limit is used. Each part is a file
    of its own: one that is late or changed costs only itself. Parts in `have` are
    not asked for. None while the day's watch-list file, the only one that names
    the day, is neither held nor there, or when no part came."""
    doc = {"day": day.isoformat(), "tags": {}, "ban_day": "", "limits": {}, "parts": []}
    readers = {"watch lists": _watch_lists, "price bands": _price_bands, "F&O ban": _ban, "position limits": _limits}
    for part in PARTS:
        if part in have:
            continue
        try:
            got = readers[part](day, get)
        except Exception as e:                                  # noqa: BLE001
            log.warning("NSE's %s of %s: %s: %s", part, day, type(e).__name__, e)
            got = None
        if got is None:
            if part == PARTS[0]:
                return None
            continue
        doc["parts"].append(part)
        if part == "position limits":
            doc["limits"] = got
        else:
            if part == "F&O ban":
                doc["ban_day"], got = got
            doc["tags"][part] = got
    return doc if doc["parts"] else None


def _watch_lists(day, get) -> Optional[dict]:
    rows = _table(get(f"{ARCHIVE}/content/cm/REG1_IND{day:%d%m%y}.csv"), "Symbol", "GSM", "ESM")
    if not rows or len(rows) < 1000:
        return None
    columns = [(next((k for k in rows[0] if k == col or (len(col) > 8 and k.startswith(col))), None), tag, staged) for col, tag, staged in FLAGS]
    if any(c is None for c, _t, _s in columns):
        log.warning("NSE's surveillance file of %s lost a column", day)
        return None
    out: dict = {}
    for r in rows:
        tags = []
        for col, tag, staged in columns:
            v = r.get(col, "")
            if v in ("", "100") or not v.isdigit():
                continue
            tags.append(f"{tag} {ROMAN.get(v, v)}" if staged else tag)
        if tags:
            out[r["Symbol"]] = tags
    return out


def _price_bands(day, get) -> Optional[dict]:
    rows = _table(get(f"{ARCHIVE}/content/equities/sec_list.csv"), "Symbol", "Series", "Band")
    if not rows or len(rows) < 1000:
        return None
    return {r["Symbol"]: [f"band {b:g}%"] for r in rows if (b := _num(r["Band"])) is not None and b < 20}


def _ban(day, get) -> Optional[tuple]:
    lines = (get(f"{ARCHIVE}/content/fo/fo_secban.csv") or b"").decode("latin-1").splitlines()
    if not lines or "ban for trade date" not in lines[0].lower():
        return None
    ban_day = _iso(lines[0].rsplit("Date", 1)[-1].strip(" :,"))
    if ban_day <= day.isoformat():
        return None                                             # yesterday's list: not the next session's
    return ban_day, {sym: ["F&O ban"] for ln in lines[1:] if (sym := ln.split(",")[-1].strip())}


def _limits(day, get) -> Optional[dict]:
    raw = get(f"{ARCHIVE}/archives/nsccl/mwpl/combineoi_{day:%d%m%Y}.zip")
    z = zipfile.ZipFile(io.BytesIO(raw)) if raw else None
    name = next((n for n in z.namelist() if n.lower().endswith(".csv")), "") if z else ""
    out = {}
    for r in _table(z.read(name) if name else None, "NSE Symbol", "MWPL", "Future Equivalent") or ():
        cap, used = _num(r["MWPL"]), _num(r["Future Equivalent Open Interest"])
        if cap and used is not None:
            out[r["NSE Symbol"]] = round(100 * used / cap, 1)
    return out or None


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


def open_interest(day: date, get: Callable = _get) -> Optional[dict]:
    """Row D2: open futures, calls and puts of every stock that day, summed over
    the expiries. Equal to the committed history on 844 of 844 stock-days. Rows P9, P10:
    `options` = each stock's largest strikes, max pain and implied volatility."""
    from .option_levels import one_stock
    raw = get(FO_URL.format(day))
    out: dict = {}
    chain: dict = {}
    try:
        z = zipfile.ZipFile(io.BytesIO(raw)) if raw else None
        if z is None:
            return None
        with z.open(next(n for n in z.namelist() if n.lower().endswith(".csv"))) as fh:
            for r in csv.DictReader(io.TextIOWrapper(fh, encoding="latin-1")):
                if r["TradDt"] != day.isoformat():
                    return None                                 # a file of another day
                at = {"STF": 0, "STO": 1 if r["OptnTp"] == "CE" else 2}.get(r["FinInstrmTp"])
                n = _num(r["OpnIntrst"])
                if at is not None and n is not None:
                    out.setdefault(r["TckrSymb"], [0, 0, 0])[at] += int(n)
                    if at:
                        chain.setdefault(r["TckrSymb"], []).append(tuple(r.get(k) for k in OPTION_COLUMNS))
    except (zipfile.BadZipFile, KeyError, StopIteration) as e:
        log.warning("NSE's F&O file of %s: %r", day, e)
        return None
    if len(out) < 100:
        return None
    options, bad = {}, []
    for symbol, rows in chain.items():
        try:
            got = one_stock([(date.fromisoformat(x), kind, float(k), _num(oi) or 0.0, _num(close) or 0.0, _num(traded) or 0.0, _num(price) or 0.0) for x, kind, k, oi, close, traded, price in rows], day)
        except (TypeError, ValueError):                         # a damaged row costs its own stock, never the open interest above
            bad.append(symbol)
            continue
        if got:
            options[symbol] = got
    if bad:
        log.warning("option rows of %d stocks not readable on %s: %s", len(bad), day, ", ".join(bad[:5]))
    return {"day": day.isoformat(), "oi": out, "options": options}


def cash_flows(fetch: Optional[Callable] = None) -> Optional[dict]:
    """Row D45: what foreign and domestic institutions bought and sold in shares
    that day, in crore, as NSE first publishes it. Both of one day, or nothing."""
    from .signals.flows import fetch_latest_flows
    got = (fetch or fetch_latest_flows)()
    if not got or not (got[0].fii_buy and got[0].dii_buy):
        return None
    f = got[0]
    return {"day": f.trade_date.isoformat(), "fii": [f.fii_buy, f.fii_sell, round(f.fii_net, 2)], "dii": [f.dii_buy, f.dii_sell, round(f.dii_net, 2)]}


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
