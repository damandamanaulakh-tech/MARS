"""Corporate actions on HELD names — the BLSE lesson (owner order 2026-10-21).

What happened: BLS E-Services split 10 → 5 on 2026-10-06 (ISIN
INE0NLT01010 → INE0NLT01028). The book held it from before the ex-date at
~Rs 320; nothing adjusted the position, the quote halved to ~Rs 158, the
−5% stop fired and a −49% loss was booked on a name that had moved about
−1%. The owner: "Yes — adjust held positions on the ex-date".

This module is PURE (no network client, no config mutation, nothing from
web/): it parses corporate-action rows — the NSE API's and the committed
data/corporate_actions_2010_2026.csv share one shape — into
{symbol, ex_date, kind, ratio}, says which of them a held position still
has to absorb, and restates the position (qty × ratio, entry ÷ ratio,
stop/target/peak ÷ ratio) so the next exit pass compares like with like.
The engine calls `TradingEngine.apply_corporate_actions`; the store rows
reach this module through an injected reader (the flows.set_store_reader
pattern — trading/ never imports web.db). The network fetch lives here as
a plain function the scheduler calls with a throwaway client; nothing in
the money path calls it.

Ratios (share factor, what ONE old share becomes):
  split  "Face Value Split From Rs 10 To Rs 5"      → 10/5 = 2
  consolidation "… From Re 1 To Rs 10"               → 1/10 = 0.1
  bonus  "Bonus 1:1" (a new for every b held)        → 1 + a/b = 2
  rights → ratio None: the price effect depends on the issue price, so a
           rights row is reported (DATA_NEEDED), never applied.
A subject the parser cannot read is "other" with ratio None — never a
guessed number (the fabricated-data rule).
"""
from __future__ import annotations

import csv
import logging
import math
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional

log = logging.getLogger(__name__)

NSE_CA_URL = "https://www.nseindia.com/api/corporates-corporateActions?index=equities&symbol={symbol}"
# Row S7 part 1: the same list for every equity between two ex-dates, in one call.
NSE_CA_WINDOW_URL = ("https://www.nseindia.com/api/corporates-corporateActions?index=equities"
                     "&from_date={start}&to_date={end}")
WINDOW_BACK_DAYS = 14       # five sessions reached back 10 calendar days once in 2026
WINDOW_AHEAD_DAYS = 30      # NSE lists an ex-date about a week ahead
WINDOW_MAX_AGE_DAYS = 7     # an older copy is not read: an ex-date may have been moved since
NSE_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}
NSE_TIMEOUT_S = 15.0
# How many past sessions a missed ex-date is still applied for (the app
# sleeps; a boot days later must still catch an ex-date it slept through).
LOOKBACK_SESSIONS = 5
APPLIED_KINDS = ("split", "consolidation", "bonus")

_CA_CSV = os.path.join(os.path.dirname(__file__), "..", "data",
                       "corporate_actions_2010_2026.csv")
_NUM = r"(\d+(?:\.\d+)?)"


# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------
def _f(x) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _from_to(tail: str) -> Optional[tuple]:
    m = re.search(_NUM + r"[^\d]*?\bto\b[^\d]*?" + _NUM, tail)
    if not m:
        return None
    a, b = _f(m.group(1)), _f(m.group(2))
    if a is None or b is None:
        return None
    return a, b


# Words allowed between "bonus"/"rights" and the a:b (a whitelist, so "Bonus
# Debentures 1:1" or "Bonus NCRPS 1:10" never read as an equity bonus).
_FILLER = r"(?:\s*[-:]?\s*(?:issue|shares?|in the ratio of|at|eq))*"


def _ab(word: str, s: str) -> Optional[tuple]:
    m = re.search(word + _FILLER + r"\s*[-:]?\s*" + _NUM + r"\s*:\s*" + _NUM, s)
    if not m:
        return None
    a, b = _f(m.group(1)), _f(m.group(2))
    if a is None or b is None:
        return None
    return a, b


def parse_subject(subject: str) -> dict:
    """NSE subject text → {kind, ratio, detail}. kind ∈ split | consolidation
    | bonus | rights | other; ratio = the share factor (None for rights /
    other). A row carrying both a bonus and a split multiplies them."""
    detail = re.sub(r"\s+", " ", str(subject or "")).strip()
    s = detail.lower()
    kinds: list = []
    ratio = 1.0
    if "split" in s or "sub-division" in s or "subdivision" in s:
        m = re.search(r"(?:split|sub-division|subdivision)(.*)$", s)
        ft = _from_to(m.group(1)) if m else None
        if ft and ft[0] > ft[1]:
            kinds.append("split")
            ratio *= ft[0] / ft[1]
        else:
            kinds.append("other")
    if "consolidat" in s:
        m = re.search(r"consolidat\w*(.*)$", s)
        ft = _from_to(m.group(1)) if m else None
        if ft and ft[0] < ft[1]:
            kinds.append("consolidation")
            ratio *= ft[0] / ft[1]
        else:
            kinds.append("other")
    if "bonus" in s:
        ab = _ab(r"bonus", s)
        if ab:
            kinds.append("bonus")
            ratio *= 1.0 + ab[0] / ab[1]
        else:
            kinds.append("other")
    if re.search(r"\brights?\b", s):
        kinds.append("rights")
    applied = [k for k in kinds if k in APPLIED_KINDS]
    if applied:
        kind = applied[0] if len(applied) == 1 else "+".join(applied)
        return {"kind": kind, "ratio": ratio, "detail": detail}
    if "rights" in kinds:
        return {"kind": "rights", "ratio": None, "detail": detail}
    return {"kind": "other", "ratio": None, "detail": detail}


# Row S27 part 1 (EXR-12, owner "OK"; the owner's S7 rule: the company's own
# announcement decides). A cash dividend is not a share action: holders get
# cash, the price drops by about the dividend on the ex-date. The amount that
# follows each "dividend" word, in rupees per share ("Rs 10", "Rs.4.50",
# "Re.0.75", "Rs 10/-"); a row naming several (final + special) is their sum.
# A dividend with no rupee amount (an old "50%" row, "Nil") is not parsed -
# never a guessed number.
_DIV_AMOUNT = re.compile(r"(?:dividend|divdend|dividned|divident)\s*(?:-|:)?\s*(?:of\s*)?"
                         r"(?:rs|re|inr)\.?\s*-?\s*(\d+(?:\.\d+)?)")


_DIV_TYPES = re.compile(r"\b(interim|final|special)\b")


def _div_kind(subject: str) -> str:
    """A dividend's type words ("final", "interim+special", "" for none), with
    revision notes and an AGM prefix ignored - used to tell a revised ex-date
    of the SAME dividend from a second dividend of the same amount."""
    return "+".join(sorted(set(_DIV_TYPES.findall(str(subject or "").lower()))))


def parse_dividend(subject: str) -> Optional[float]:
    """NSE subject text -> rupees per share of cash dividend, or None."""
    s = re.sub(r"\s+", " ", str(subject or "")).strip().lower()
    if not re.search(r"divid|divdend", s):
        return None
    total = 0.0
    for m in _DIV_AMOUNT.finditer(s):
        v = _f(m.group(1))
        if v is None or not math.isfinite(v) or v <= 0:
            continue
        total += v
    return round(total, 4) if total > 0 else None


def dividend_key(div: dict) -> str:
    return f"DIV|{div['symbol']}|{div['ex_date']}"


def parse_dividends(rows) -> list:
    """Raw CA rows -> [{symbol, ex_date, amount, subject, source}], one per
    symbol|ex_date. Review 16 Dec: NSE lists one dividend under several rows
    (a book-closure and a record-date row; a row reworded in place, which the
    store keeps beside the old one), so the amount is the LARGEST single row,
    never a sum of rows - a row naming a final and a special already sums them
    itself. Two separate rows that really are two dividends on one day are
    under-credited by the smaller one (stated in the release record)."""
    seen: dict = {}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        subj = re.sub(r"\s+", " ", str(r.get("subject") or "")).strip()
        ex = iso_date(r.get("exDate") or r.get("ex_date"))
        sym = str(r.get("symbol") or "").strip().upper()
        amt = parse_dividend(subj)
        if not subj or not ex or not sym or amt is None:
            continue
        seen.setdefault((sym, ex), {})[subj.lower()] = (amt, subj, str(r.get("source") or ""))
    out = []
    for (sym, ex), subs in seen.items():
        # Second review, 16 Dec: rows of DIFFERENT dividend types (a final and
        # a special listed apart - NESTLEIND, LT) are two dividends and are
        # added; rows of the same type, or with no type word, are one dividend
        # listed again (a book-closure and a record-date row, a reworded row)
        # and count once - the row marked "revised" if any (a rate revised
        # down), else the largest.
        groups: list = []                       # [[types, [(amt, subj, src), ...]], ...]
        for amt, subj, src in subs.values():
            types = set(_DIV_TYPES.findall(subj.lower()))
            for g in groups:
                if (not types and not g[0]) or (types & g[0]):
                    g[0] |= types
                    g[1].append((amt, subj, src))
                    break
            else:
                groups.append([set(types), [(amt, subj, src)]])
        total, subjects = 0.0, []
        for _, rows in groups:
            revised = [r for r in rows if "revised" in r[1].lower() and "date revised" not in r[1].lower()]
            amt, subj, _ = max(revised or rows, key=lambda t: t[0])
            total += amt
            subjects.append(subj)
        out.append({"symbol": sym, "ex_date": ex, "amount": round(total, 4),
                    "subject": " + ".join(subjects), "rows": len(subs),
                    "source": ",".join(sorted({src for _, _, src in subs.values() if src}))})
    return sorted(out, key=lambda d: (d["ex_date"], d["symbol"]))


def dividends_for_many(symbols) -> dict:
    """{SYMBOL: dividends} from the day's market list, the daily NSE fetch (the
    store) and this process's own fetch; ONE store read. The committed file is not read: its
    index keeps only share actions."""
    syms = sorted({bare(s) for s in symbols or [] if s})
    if not syms:
        return {}
    stored: dict = {}
    for r in store_rows(syms):
        if isinstance(r, dict):
            stored.setdefault(str(r.get("symbol") or "").strip().upper(), []).append(r)
    return {sym: [d for d in parse_dividends(rows_in_force(sym, stored.get(sym, []) + remembered_rows(sym)))
                  if d["symbol"] == sym] for sym in syms}


def iso_date(s) -> Optional[str]:
    """'06-Oct-2026' / '2026-10-06' / '06-10-2026' → '2026-10-06'; None otherwise."""
    s = str(s or "").strip()
    if not s or s == "-":
        return None
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y", "%d-%B-%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


# Which copy of one action wins when several sources carry it: NSE's own
# API first (the store holds NSE rows), the committed file last.
_SOURCE_RANK = {"nse_api": 0, "store": 1, "audit": 2, "committed_file": 3}


def _rank(src: str) -> int:
    return _SOURCE_RANK.get(src or "", 2)


def parse_rows(rows, source: str = "") -> list:
    """Raw CA rows (NSE API or the committed file — same columns) → the
    split/consolidation/bonus/rights ones: [{symbol, ex_date, kind, ratio,
    subject, isin, source}], ascending by ex-date. Dividends, AGMs and
    unreadable subjects are left out.

    ONE share action per symbol|ex_date, deduped per KIND. The NSE API and
    the committed file word the same split differently ("Face Value Split
    (Sub-Division) - From Rs 10/- …" vs "Fv Split Rs.10 To Rs.5"); a dedupe
    on the subject text would keep both and the adjuster would double the
    qty twice. So per symbol|ex_date each kind (split / consolidation /
    bonus) is taken once, from the best source that carries it (NSE first,
    the committed file last); kinds from different rows are multiplied into
    one action, and a row whose kinds another row already covers is
    dropped. A kind only a lower source lists still counts (NSE carrying
    the split, the file the same-day bonus). Rights rows stay separate
    (reported, never applied)."""
    parsed: list = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        subj = str(r.get("subject") or "").strip()
        ex = iso_date(r.get("exDate") or r.get("ex_date"))
        sym = str(r.get("symbol") or "").strip().upper()
        if not subj or not ex or not sym:
            continue
        p = parse_subject(subj)
        if p["kind"] == "other":
            continue
        if p["ratio"] is not None and abs(p["ratio"] - 1.0) < 1e-9:
            continue
        parsed.append({
            "symbol": sym, "ex_date": ex, "kind": p["kind"], "ratio": p["ratio"],
            "subject": p["detail"], "isin": str(r.get("isin") or "").strip(),
            "source": str(r.get("source") or source or ""),
        })
    out: list = []
    rights: dict = {}
    groups: dict = {}
    for row in parsed:
        if row["kind"] == "rights":
            k = (row["symbol"], row["ex_date"])
            if k not in rights or _rank(row["source"]) < _rank(rights[k]["source"]):
                rights[k] = row
            continue
        groups.setdefault((row["symbol"], row["ex_date"]), []).append(row)
    for (sym, ex), rs in groups.items():
        # best source first; inside one source the combined row first
        rs = sorted(rs, key=lambda r: (_rank(r["source"]), -len(r["kind"].split("+"))))
        covered: set = set()
        merged = None
        for r in rs:
            kinds = set(r["kind"].split("+"))
            if kinds & covered:
                continue                    # the same action again, or part of one
            covered |= kinds
            if merged is None:
                merged = dict(r)
            else:
                merged["ratio"] = float(merged["ratio"]) * float(r["ratio"])
                merged["subject"] = f"{merged['subject']} + {r['subject']}"
        merged["kind"] = "+".join(sorted(covered, key=lambda k: APPLIED_KINDS.index(k)))
        out.append(merged)
    out.extend(rights.values())
    return sorted(out, key=lambda x: (x["ex_date"], x["symbol"], x["kind"]))


def ca_key(ca: dict) -> str:
    return f"{ca['symbol']}|{ca['ex_date']}"


# ---------------------------------------------------------------------------
# sources: committed file (indexed once per process), store reader, NSE API
# ---------------------------------------------------------------------------
_FILE_INDEX: Optional[tuple] = None     # (file key, {SYMBOL: [raw rows]})
_KEEP = ("split", "bonus", "sub-division", "subdivision", "rights", "consolidat")


def _file_index(path: str = _CA_CSV) -> dict:
    """{SYMBOL: [raw split/bonus/rights rows]} from the committed file,
    read once per process (the dividend/AGM rows — most of the 34,792 —
    are dropped at read time, so the index is small)."""
    global _FILE_INDEX
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _FILE_INDEX is not None and _FILE_INDEX[0] == key:
        return _FILE_INDEX[1]
    idx: dict = {}
    try:
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                subj = (row.get("subject") or "").lower()
                if not any(k in subj for k in _KEEP):
                    continue
                sym = (row.get("symbol") or "").strip().upper()
                if sym:
                    idx.setdefault(sym, []).append({**row, "source": "committed_file"})
    except OSError as e:
        log.warning("corporate-actions file unreadable: %s", e)
        return {}
    _FILE_INDEX = (key, idx)
    return idx


def clear_file_index() -> None:
    global _FILE_INDEX
    _FILE_INDEX = None


def committed_rows(symbol: str, path: str = _CA_CSV) -> list:
    return list(_file_index(path).get(bare(symbol), []))


_STORE_READER: Optional[Callable] = None


def set_store_reader(fn) -> None:
    """fn(symbols: list[str]) -> raw CA rows stored by the daily fetch
    (Mongo `corporate_actions`). Attached by web/state at boot."""
    global _STORE_READER
    _STORE_READER = fn


def store_rows(symbols) -> list:
    if _STORE_READER is None:
        return []
    try:
        return list(_STORE_READER(list(symbols)) or [])
    except Exception as e:                      # noqa: BLE001
        log.warning("corporate-actions store read failed: %s", e)
        return []


def _nse_get(url: str, timeout: float = NSE_TIMEOUT_S):
    """The one network call of this module (tests replace it). JSON or None."""
    import httpx
    r = httpx.get(url, headers=NSE_HEADERS, timeout=timeout, follow_redirects=True)
    if r.status_code != 200:
        log.info("NSE CA %s -> %s", url, r.status_code)
        return None
    return r.json()


def fetch_nse_actions(symbol: str, get: Optional[Callable] = None,
                      timeout: float = NSE_TIMEOUT_S) -> Optional[list]:
    """The symbol's corporate actions from NSE's own API (browser headers;
    answered 200 from the sandbox 2026-10-21). Raw rows, or None when the
    call fails — None is "unknown", never "no actions"."""
    from urllib.parse import quote
    sym = bare(symbol)
    # Row S7: "M&M" sent as it is ends the symbol at the "&"; NSE then answers
    # 200 with an empty list, which reads as "no actions" (23 Dec 2026: M&M 0
    # rows, M%26M 20; the same for GVT&D and J&KBANK).
    url = NSE_CA_URL.format(symbol=quote(sym, safe=""))
    try:
        if get is None:
            data = _nse_get(url, timeout)
        else:
            data = get(url)
    except Exception as e:                      # noqa: BLE001
        log.info("NSE CA fetch failed for %s: %s", sym, e)
        return None
    if not isinstance(data, list):
        return None
    # one stamp for the whole answer: rows_in_force reads it to know which
    # answer is the newest (it is stored with the row)
    at = datetime.now(timezone.utc).isoformat()
    return [{**row, "source": "nse_api", "read_at": at} for row in data if isinstance(row, dict)]


# ---------------------------------------------------------------------------
# Row S7 part 1 (EXR-01): NSE's list for every equity, asked once a day
# ---------------------------------------------------------------------------
# One snapshot, replaced whole and never merged into the per-symbol store: a
# row NSE later moves to another date must not stay behind for a name bought
# afterwards. {"day": IST day it was read, "at": UTC time, "from", "to", "rows"}.
_WINDOW: dict = {}


def fetch_nse_window(today: date, get: Optional[Callable] = None,
                     timeout: float = NSE_TIMEOUT_S) -> Optional[dict]:
    """Every equity's corporate actions with an ex-date from two weeks back to
    a month ahead, in one call. The snapshot, or None when NSE did not give a
    list. An empty list is None too: the whole market has never been without
    one action in six weeks, so it is a refusal, not an answer."""
    start, end = today - timedelta(days=WINDOW_BACK_DAYS), today + timedelta(days=WINDOW_AHEAD_DAYS)
    url = NSE_CA_WINDOW_URL.format(start=start.strftime("%d-%m-%Y"), end=end.strftime("%d-%m-%Y"))
    try:
        data = get(url) if get is not None else _nse_get(url, timeout)
    except Exception as e:                      # noqa: BLE001
        log.info("NSE CA window fetch failed: %s", e)
        return None
    if not isinstance(data, list):
        return None
    keep = ("symbol", "exDate", "subject", "isin", "series", "faceVal", "recDate")
    rows = [{**{k: r.get(k) for k in keep}, "source": "nse_api"} for r in data
            if isinstance(r, dict) and r.get("symbol") and r.get("subject") and iso_date(r.get("exDate"))]
    if not rows:
        return None
    return {"schema": 1, "day": today.isoformat(), "from": start.isoformat(), "to": end.isoformat(),
            "at": datetime.now(timezone.utc).isoformat(), "rows": rows}


def set_window(snapshot) -> bool:
    """Hold `snapshot` as the only one. False (and nothing changes) for a shape
    this module did not write, or for a day older than the one held."""
    global _WINDOW
    if (not isinstance(snapshot, dict) or snapshot.get("schema") != 1
            or not isinstance(snapshot.get("rows"), list) or not iso_date(snapshot.get("day"))):
        return False
    if _WINDOW and str(_WINDOW["day"]) > str(snapshot["day"]):
        return False
    by: dict = {}
    for r in snapshot["rows"]:
        if isinstance(r, dict):
            by.setdefault(str(r.get("symbol") or "").strip().upper(), []).append(r)
    _WINDOW = {**snapshot, "by_symbol": by}
    return True


def clear_window() -> None:
    global _WINDOW
    _WINDOW = {}


def window_in_use(today: Optional[date] = None) -> bool:
    """Is a list held that is not over a week old?"""
    if not _WINDOW:
        return False
    today = today or _ist_date(datetime.now(timezone.utc))
    try:
        return (today - date.fromisoformat(str(_WINDOW["day"]))).days <= WINDOW_MAX_AGE_DAYS
    except (KeyError, ValueError):
        return False


def window_info() -> dict:
    """What is held, without the rows (the health page prints it)."""
    return {k: _WINDOW.get(k) for k in ("day", "at", "from", "to")} | {
        "rows": len(_WINDOW.get("rows") or []), "in_use": window_in_use()}


def window_rows(symbol: str, today: Optional[date] = None) -> list:
    """The held list's rows for one symbol; [] when it is over a week old."""
    return list(_WINDOW["by_symbol"].get(bare(symbol), [])) if window_in_use(today) else []


def rows_in_force(symbol: str, rows, dropped: Optional[list] = None) -> list:
    """Row S7 review: of everything NSE has said about one stock, what it says
    NOW. `rows` are the stock's own answers (store and this process); the held
    market list is added here.

    The NEWEST answer that names the stock speaks alone for the ex-dates it
    covers - the list for its from-to range, the stock's own answer from its
    oldest row on (NSE gives the last 20) - so a date it has moved, a ratio it
    has corrected or a row it has worded differently is not read a second time
    from an older answer. An answer that does not name the stock at all (an
    empty one, or a list without it) overrules nothing. Rows stored before the
    stamp existed count as the oldest. `dropped` receives the rows that were
    overruled: the adjuster must still know them (a bonus already applied under
    the date NSE has since moved is not a second bonus)."""
    sym = bare(symbol)
    day = lambda r: iso_date(r.get("exDate") or r.get("ex_date")) or ""     # noqa: E731
    rows = [r for r in rows or [] if isinstance(r, dict)]
    win, speaks = window_rows(sym), []                                    # [(read at, first, last)]
    win_at = str(_WINDOW.get("at") or "") if win else ""
    if win:
        speaks.append((win_at, str(_WINDOW.get("from")), str(_WINDOW.get("to"))))
    newest = max((str(r.get("read_at") or "") for r in rows), default="")
    covered = [day(r) for r in rows if newest and str(r.get("read_at") or "") == newest and day(r)]
    if covered:
        speaks.append((newest, min(covered), "9999"))

    def kept(r, at):
        return not any(a > at and first <= day(r) <= last for a, first, last in speaks)
    out = []
    for r, at in [(r, win_at) for r in win] + [(r, str(r.get("read_at") or "")) for r in rows]:
        if kept(r, at):
            out.append(r)
        elif dropped is not None:
            dropped.append(r)
    return out


# ---------------------------------------------------------------------------
# Row S29 (VAL-17): every split, bonus and consolidation since the companies'
# last yearly statements, for stocks the app does not hold
# ---------------------------------------------------------------------------
# One list, replaced whole. ONLY the valuation target's check reads it; the
# ex-date adjuster never does (it works from the day's window above).
SHARE_LOG_START_SLACK = 60      # NSE lists several splits a month (150 in 760 days, 23 Dec 2026)
SHARE_LOG_BACK_DAYS = 760       # a March year-end is up to ~26 months old before the next one is read
_SHARE_LOG: dict = {}


def fetch_share_log(today: date, get: Optional[Callable] = None,
                    timeout: float = NSE_TIMEOUT_S) -> Optional[dict]:
    """The market's split/bonus/consolidation rows of the last two years, in
    one call (about 1.2 MB, 150 rows kept). None when NSE did not give a list."""
    start, end = today - timedelta(days=SHARE_LOG_BACK_DAYS), today + timedelta(days=WINDOW_AHEAD_DAYS)
    url = NSE_CA_WINDOW_URL.format(start=start.strftime("%d-%m-%Y"), end=end.strftime("%d-%m-%Y"))
    try:
        data = get(url) if get is not None else _nse_get(url, timeout)
    except Exception as e:                      # noqa: BLE001
        log.info("NSE share-action list fetch failed: %s", e)
        return None
    if not isinstance(data, list):
        return None
    rows = [{k: r[k] for k in ("symbol", "ex_date", "kind", "ratio", "subject")}
            for r in parse_rows(data) if r["kind"] != "rights"]
    # Two years of the whole market without a single split is a refusal, and so
    # is an answer that does not reach back to where it was asked to start (a
    # cut list, NSE's default range): it would read as "no split since".
    if not rows or min(r["ex_date"] for r in rows) > (start + timedelta(days=SHARE_LOG_START_SLACK)).isoformat():
        return None
    return {"schema": 1, "day": today.isoformat(), "from": start.isoformat(),
            "at": datetime.now(timezone.utc).isoformat(), "rows": rows}


def set_share_log(snapshot) -> bool:
    """Hold `snapshot` as the only one; False (nothing changes) for another shape."""
    global _SHARE_LOG
    if (not isinstance(snapshot, dict) or snapshot.get("schema") != 1 or not isinstance(snapshot.get("rows"), list)
            or not iso_date(snapshot.get("day")) or not iso_date(snapshot.get("from"))):
        return False
    if _SHARE_LOG and str(_SHARE_LOG["day"]) > str(snapshot["day"]):
        return False
    if _SHARE_LOG and len(snapshot["rows"]) < len(_SHARE_LOG["rows"]) / 2:
        log.warning("share-action list of %s refused: %d rows, %d held", snapshot["day"],
                    len(snapshot["rows"]), len(_SHARE_LOG["rows"]))
        return False                            # half a market's splits do not disappear overnight
    _SHARE_LOG = dict(snapshot)
    return True


def share_log_info() -> dict:
    return {k: _SHARE_LOG.get(k) for k in ("day", "from")} | {"rows": len(_SHARE_LOG.get("rows") or [])}


def share_actions_between(symbol: str, after: str, today: date) -> Optional[list]:
    """The splits, bonuses and consolidations of `symbol` with an ex-date after
    `after` and not later than `today`; None when the app cannot know: no list,
    one that starts later than `after`, or none read in the last week (the
    day's window carries it on when the two touch)."""
    if not _SHARE_LOG or str(_SHARE_LOG["from"]) > str(after):
        return None
    known_to = str(_SHARE_LOG["day"])
    if _WINDOW and str(_WINDOW.get("from")) <= known_to:
        known_to = max(known_to, str(_WINDOW["day"]))
    if (today - date.fromisoformat(known_to)).days > WINDOW_MAX_AGE_DAYS:
        return None
    sym = bare(symbol)
    seen: dict = {}
    recent = [r for r in parse_rows(window_rows(sym, today)) if r["kind"] != "rights" and r["symbol"] == sym]
    for r in recent + [r for r in _SHARE_LOG["rows"] if r.get("symbol") == sym]:
        if str(after) < str(r["ex_date"]) <= today.isoformat():
            seen.setdefault(r["ex_date"], r)
    return [seen[k] for k in sorted(seen)]


def bare(ticker: str) -> str:
    t = (ticker or "").strip().upper()
    for suf in (".NS", ".BO"):
        if t.endswith(suf):
            t = t[: -len(suf)]
    return t


# Rows the daily NSE fetch returned in THIS process, kept so a Mongo outage
# (save refused) never hides a split the fetch did see. ≤ ~60 held names.
_FETCHED: dict = {}


def remember_rows(symbol: str, rows) -> None:
    """Keep the NSE rows fetched for a symbol in process (latest fetch wins)."""
    sym = bare(symbol)
    if sym and rows is not None:
        _FETCHED[sym] = [dict(r) for r in rows if isinstance(r, dict)]


def remembered_rows(symbol: str) -> list:
    return list(_FETCHED.get(bare(symbol), []))


def clear_remembered() -> None:
    _FETCHED.clear()


def actions_for(symbol: str, extra_rows=None) -> list:
    """Every parsed split/consolidation/bonus/rights row in force for the
    symbol: NSE's newest answer (the market list, the store, this process's
    own fetch, rows the caller fetched itself) + the committed file."""
    sym = bare(symbol)
    raw = rows_in_force(sym, list(store_rows([sym])) + remembered_rows(sym)
                        + list(extra_rows or [])) + committed_rows(sym)
    return [c for c in parse_rows(raw) if c["symbol"] == sym]


def actions_for_many(symbols, overruled: Optional[dict] = None) -> dict:
    """{SYMBOL: parsed rows} for several symbols with ONE store read (the
    engine calls this on every exit pass; a query per held name would be
    ~60 round trips each time). `overruled` receives {SYMBOL: parsed rows NSE's
    newest answer has replaced}."""
    syms = sorted({bare(s) for s in symbols or [] if s})
    if not syms:
        return {}
    stored: dict = {}
    for r in store_rows(syms):
        if isinstance(r, dict):
            stored.setdefault(str(r.get("symbol") or "").strip().upper(), []).append(r)
    out = {}
    for sym in syms:
        old: list = []
        raw = rows_in_force(sym, stored.get(sym, []) + remembered_rows(sym), old) + committed_rows(sym)
        if overruled is not None and old:
            overruled[sym] = [c for c in parse_rows(old) if c["symbol"] == sym]
        out[sym] = [c for c in parse_rows(raw) if c["symbol"] == sym]
    return out


# ---------------------------------------------------------------------------
# which actions a held position still has to absorb
# ---------------------------------------------------------------------------
def _ist_date(dt) -> date:
    """Engine stamps are naive UTC; the ex-date is an IST calendar day. A
    bare date (a legacy date-only entry) is already a calendar day."""
    if not isinstance(dt, datetime):
        return dt
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (dt + timedelta(hours=5, minutes=30)).date()


def recent_sessions(today: date, n: int = LOOKBACK_SESSIONS) -> list:
    """The last n trading days ending today (today included when it trades)."""
    from .calendars import is_trading_day
    out, d, guard = [], today, 0
    while len(out) < n and guard < 40:
        if is_trading_day(d):
            out.append(d.isoformat())
        d -= timedelta(days=1)
        guard += 1
    return out


# On the ex-date itself the restatement waits for the market open: before
# 09:15 IST the quote is still yesterday's unadjusted last trade, and a
# doubled qty marked at it would inflate equity (and the persisted drawdown
# peak) for a pre-open scan. From the open the quote is the adjusted one.
OPEN_IST = (9, 15)


def pending_for_position(pos, actions: list, today: date,
                         lookback: int = LOOKBACK_SESSIONS,
                         now_ist: Optional[datetime] = None) -> list:
    """The split/consolidation/bonus rows this position must still absorb:
    ex-date after the entry day (a buy on or after the ex-date already paid
    the adjusted price), on or before today, within the last `lookback`
    sessions, with a ratio, and not in pos.ca_applied. `now_ist` (the real
    IST clock) holds back an action whose ex-date is that day until 09:15."""
    entry_day = _ist_date(pos.entry_date).isoformat()
    window = set(recent_sessions(today, lookback))
    applied = set(getattr(pos, "ca_applied", None) or [])
    preopen_day = None
    if now_ist is not None and (now_ist.hour, now_ist.minute) < OPEN_IST:
        preopen_day = now_ist.date().isoformat()
    out, seen = [], set()
    for ca in actions:
        if ca["kind"].split("+")[0] not in APPLIED_KINDS or not ca.get("ratio"):
            continue
        if ca["ex_date"] <= entry_day or ca["ex_date"] > today.isoformat():
            continue
        if ca["ex_date"] == preopen_day:
            continue                            # restated at the open, not before
        if ca["ex_date"] not in window:
            continue
        # one application per SYMBOL|ex_date, however many rows describe it
        if ca_key(ca) in applied or ca_key(ca) in seen:
            continue
        seen.add(ca_key(ca))
        out.append(ca)
    return out


# ---------------------------------------------------------------------------
# Row S20 (owner "OK", CA-01 / EXR-02): confirm the price moved by the ratio
# ---------------------------------------------------------------------------
# The largest real move one session can make that the check must not mistake
# for an action, in log terms: ln(1.35) = a rise of 35% or a fall of 26%.
# ASSUMED. Measured (2026-12-15 S20 map, committed panels): no real ex-date move
# beyond 20% in 737 back-adjusted ex-dates; F&O names have no fixed band (the
# worst non-action close in the 191-name panel is -35%, 1 day in 532,786; 17
# days at or below -25%). Across k sessions the allowance is k times as wide.
MAX_SESSION_MOVE_LOG = math.log(1.35)
# Session marks kept per position (the latest days).
SESSION_MARKS_KEPT = 7


def decisive(ratio, sessions: int = 1) -> bool:
    """True when the price can tell a carried-out action (price x 1/ratio) from
    one that was not (price x 1): the two answers are more than two real
    one-session moves apart. A small bonus (1:10, 1:2) never is: then the
    company's announced ratio is applied as before (the owner's S7 rule).
    The engine asks with one session (review of 15 Dec, round 2: widening the
    allowance with the sessions since the reference let an open action go
    silent after one day with no price, while a real move across the
    midpoint over a few sessions is far rarer than that gap). `sessions` is
    kept for the measurements that use it."""
    r = _f(ratio)
    k = max(1, int(sessions or 1))
    return bool(r) and r > 0 and abs(math.log(r)) >= 2 * k * MAX_SESSION_MOVE_LOG - 1e-12


def basis_verdict(ratio, ref_price, price, sessions: int = 1) -> Optional[str]:
    """Which basis `price` is on: 'moved' when it is nearer the reference
    restated by the action (ref / ratio) than the reference itself, else
    'not_moved'; None for an unusable price. Direction counts (review of
    15 Dec): a rally the wrong way is never read as a split. Only meaningful
    when decisive(ratio, sessions): then the two answers are more than two
    real moves apart, so a real move never crosses the midpoint. `sessions`
    is kept for the callers' readability; decisive() is where it matters."""
    r, ref, q = _f(ratio), _f(ref_price), _f(price)
    if not r or not ref or not q or r <= 0 or ref <= 0 or q <= 0:
        return None
    return "moved" if abs(math.log(q * r / ref)) < abs(math.log(q / ref)) else "not_moved"


def near_new_basis(ratio, ref_price, price) -> bool:
    """Is `price` where this ratio puts it, within one session's real move? 'moved'
    only says it is nearer to the new basis than to the old one. BOSCHLTD, 23 Dec
    2026: a split of 5 and a bonus of 4 on one day; with only the split on record
    2,045 reads as moved, four times below the 8,171 a split of 5 gives. The
    allowance never grows with the days since the old price: a bonus missing from
    the record (1.5 to 2 times) would pass for a fall on the second day."""
    r, ref, q = _f(ratio), _f(ref_price), _f(price)
    return bool(r and ref and q) and abs(math.log(q * r / ref)) <= MAX_SESSION_MOVE_LOG


def beyond(ratio, ref_price, price) -> bool:
    """Did the price move the way this ratio moves it, but by much more? For a small
    ratio too, where a price on the old basis cannot be told from one on the new."""
    r, ref, q = _f(ratio), _f(ref_price), _f(price)
    if not r or not ref or not q:
        return False
    x = math.log(q * r / ref)
    return x < -MAX_SESSION_MOVE_LOG if r > 1 else x > MAX_SESSION_MOVE_LOG


# Records of a split/bonus that is neither applied nor ruled out yet: while one
# stands, a price on the other basis is kept out of every sale, mark and check.
UNRESOLVED = ("waiting", "unconfirmed", "duplicate")
# A same-ratio action applied within this many sessions of another is most
# likely the same action under a revised ex-date (EXR-02); farther apart it is
# a second real action (review of 15 Dec: the check had no bound).
DUPLICATE_SESSIONS = 10


def no_trade_since(price, ref_price) -> bool:
    """True when `price` equals the reference mark to the paisa: the last price
    has not changed since that mark - a name with no trade since (halted, or
    before its first trade) - so it is no evidence about the action."""
    q, ref = _f(price), _f(ref_price)
    return bool(q) and bool(ref) and round(q, 2) == round(ref, 2)


def _record_reference(pos, key: str, rec: dict, today_iso: str) -> Optional[tuple]:
    sym = key.split("|")[0]
    return reference_mark(pos, {"symbol": sym, "ex_date": rec.get("ex_date", "")}, today_iso)


def price_conflict(pos, price, today_iso: str) -> Optional[str]:
    """Why `price` must not be used for this holding now, or None.
    'pending': an action that is neither applied nor ruled out (UNRESOLVED)
    can be told by the price, and the price shows it carried out - the
    holding is still on the old basis. 'applied_today': an action the price
    confirmed today, and this price is still on the old basis (a quote from
    before the restatement). Reads the holding only."""
    q = _f(price)
    if not q or q <= 0:
        return None
    for key, rec in (getattr(pos, "ca_pending", None) or {}).items():
        if not isinstance(rec, dict):
            continue
        r = _f(rec.get("ratio"))
        if not r or r <= 0:
            continue
        state = rec.get("state")
        if state in UNRESOLVED:
            if rec.get("price_not_asked"):
                return "pending"
            ref = _record_reference(pos, key, rec, today_iso)
            if ref is None:
                continue
            if decisive(r) and basis_verdict(r, ref[1], q) == "moved":
                return "pending"
            if rec.get("beyond") and beyond(r, ref[1], q):
                return "pending"
        elif (state == "applied" and rec.get("check") == "confirmed"
              and rec.get("applied_day") == today_iso and _f(rec.get("ref_price"))):
            if decisive(r) and basis_verdict(r, rec["ref_price"], q) == "not_moved":
                return "applied_today"
        elif unproven_old_price(rec, q):
            return "unproven"
    # row S7 part 2: a split no announcement has named, until the exit pass applies it
    return "pending" if action_from_history(pos, today_iso, q) else None


def prove_new_basis(pos, price, today_iso: str, when: str) -> list:
    """Row S21: an executable price on or after the ex-date that is on the new
    basis (nearer the reference divided by the ratio than the reference) proves
    a trade on it for every action applied on the company's ratio: from then on
    prices are used again. Replaces the records (never changes one in place).
    Returns the keys it proved (the caller journals each)."""
    pend = getattr(pos, "ca_pending", None) or {}
    hits = [k for k, rec in pend.items()
            if isinstance(rec, dict) and rec.get("state") == "applied"
            and rec.get("check") in UNPRICED_CHECKS and not rec.get("proven_at")
            and str(rec.get("ex_date", "")) <= today_iso and _f(rec.get("ref_price"))
            and not unproven_old_price(rec, price)]
    if not hits:
        return []
    new = dict(pend)
    for k in hits:
        new[k] = {**pend[k], "proven_at": when, "proven_price": round(float(price), 4)}
    pos.ca_pending = new
    return hits


def note_old_price(pos, price, today_iso: str, when: str) -> list:
    """Row S21: a price held as the old one (unproven) is remembered on its
    record (up to 5 distinct). Two different ones on a day after the ex-date
    mean the name is trading on the old basis: the applied action looks not
    carried out. Returns the keys that became 'suspect' now (journaled once;
    the hold stands - using the price would book the restated quantity)."""
    pend = getattr(pos, "ca_pending", None) or {}
    px = round(float(price), 2)
    new, suspect = dict(pend), []
    for k, rec in pend.items():
        if not (isinstance(rec, dict) and unproven_old_price(rec, price)):
            continue
        seen = [round(float(x), 2) for x in (rec.get("held_prices") or [])]
        if px in seen and rec.get("suspect_at"):
            continue
        seen = (seen + ([px] if px not in seen else []))[-5:]
        fields = {"held_prices": seen}
        if (not rec.get("suspect_at") and len(seen) >= 2
                and today_iso > str(rec.get("ex_date", ""))):
            fields["suspect_at"] = when
            suspect.append(k)
        new[k] = {**rec, **fields}
    if new != pend:
        pos.ca_pending = new
    return suspect


# Row S21 (EXR-03): an action applied on the company's ratio without a price
# that showed it (S7). Until a price on the new basis is seen, a price still on
# the old basis is yesterday's undivided trade (no trade yet today, or a halted
# name) and must not meet the restated levels.
UNPRICED_CHECKS = ("not_decisive", "no_reference", "window_end_unpriced")
# The ratios this hold can tell: the line between the two bases (the
# geometric midpoint, sqrt(ratio)) lies beyond the biggest real ex-date move.
# ln(1.2) x 2: ASSUMED from the S20 map (no real ex-date moved more than 20%
# beyond its ratio in 737 back-adjusted ex-dates; 170 ex-dates in 2025-26 by
# NSE bhavcopy: max 14%). Held: a 1:2 bonus (1.5) and up, a consolidation to
# 0.69 or less. Not held: 1:3 (1.33) and smaller, where a real ex-date move can
# cross the line (review of 15 Dec: the 3% band held real prices).
HOLD_RATIO_LOG = 2 * math.log(1.2)


def unproven_old_price(rec: dict, price) -> bool:
    """Row S21: True when `price` is still on the old basis (nearer the
    reference than the reference divided by the ratio) for an action applied
    on the company's ratio that has not yet been seen on the new basis.
    Direction-aware (review of 15 Dec: a stale price more than 3% from a stale
    reference 'proved' itself)."""
    q, ref, r = _f(price), _f((rec or {}).get("ref_price")), _f((rec or {}).get("ratio"))
    if not q or not ref or not r or q <= 0 or ref <= 0 or r <= 0:
        return False
    if rec.get("state") != "applied" or rec.get("check") not in UNPRICED_CHECKS or rec.get("proven_at"):
        return False
    if abs(math.log(r)) < HOLD_RATIO_LOG:
        return False
    return basis_verdict(r, ref, q) == "not_moved"


def unresolved(pos) -> bool:
    return any(isinstance(r, dict) and r.get("state") in UNRESOLVED
               for r in (getattr(pos, "ca_pending", None) or {}).values())


def sessions_between(day_from: str, day_to: str) -> int:
    """Trading sessions after `day_from` up to and including `day_to` (at least 1)."""
    from .calendars import is_trading_day
    try:
        a, b = date.fromisoformat(day_from), date.fromisoformat(day_to)
    except (TypeError, ValueError):
        return 1
    n, d, guard = 0, a + timedelta(days=1), 0
    while d <= b and guard < 400:
        n += is_trading_day(d)
        d += timedelta(days=1)
        guard += 1
    return max(1, n)


def record_session_mark(pos, day_iso: str, price, keep: int = SESSION_MARKS_KEPT) -> None:
    """The last executable quote of an IST day, on the position. The caller
    records only in-session prices that do not conflict with an open action
    (price_conflict), so a mark is always on the holding's own basis."""
    px = _f(price)
    if not px or px <= 0 or not math.isfinite(px):
        return
    marks = dict(getattr(pos, "session_marks", None) or {})
    marks[day_iso] = round(px, 4)
    pos.session_marks = {d: marks[d] for d in sorted(marks)[-keep:]}


def reference_mark(pos, ca: dict, today_iso: str) -> Optional[tuple]:
    """(day, price) the price check compares with: the latest session mark from
    before the ex-date - or, for an action already judged 'not moved', the
    latest one before today (judged on the old basis; marks on the other basis
    are never recorded, so the reference rolls forward on the old one). With no
    such session mark, the holding's last mark received before 09:00 IST on
    the ex-date (review of 15 Dec, round 2: every holding starts with no
    session marks on the day this deploys)."""
    rec = (getattr(pos, "ca_pending", None) or {}).get(ca_key(ca)) or {}
    before = today_iso if rec.get("state") == "unconfirmed" else ca["ex_date"]
    marks = getattr(pos, "session_marks", None) or {}
    days = sorted(d for d in marks if isinstance(d, str) and d < before and _f(marks[d]))
    if days:
        return days[-1], float(marks[days[-1]])
    return old_basis_mark(pos, ca["ex_date"])


def old_basis_mark(pos, ex_date_iso: str) -> Optional[tuple]:
    """(day, price) of the holding's last mark certainly on the old basis, or
    None. A live quote counts when received before 09:00 IST on the ex-date
    (the pre-open match from ~09:08 already trades on the new basis), dated by
    its receipt day. A stored close counts only when it was received before the
    ex-date itself and traded before it, dated by its own trading day (review
    of 15 Dec: the ex-date's 08:30 top-up can store back-adjusted bars)."""
    from .portfolio_marks import last_mark
    mark = last_mark(pos)
    if not mark:
        return None
    try:
        t = datetime.fromisoformat(str(mark.get("received_at")).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    t = t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
    recv_day = (t + timedelta(hours=5, minutes=30)).date().isoformat()
    if mark.get("source") == "stored_close":
        asof = str(mark.get("asof") or "")[:10]
        if not asof or asof >= ex_date_iso or recv_day >= ex_date_iso:
            return None
        return asof, float(mark["price"])
    if t >= _ex_preopen_utc(ex_date_iso):
        return None
    return recv_day, float(mark["price"])


# ---------------------------------------------------------------------------
# Row S7 part 2: the ratio from Upstox's price history (owner, 3 Dec: "You can
# fetch from Upstox the ratio")
# ---------------------------------------------------------------------------
# Upstox divides its past prices by the ratio on the ex-date (BOSCHLTD, 23 Dec:
# done before 08:36). Then every day the app itself priced this holding on stands
# off Upstox's price of that same day by the ratio, which no fall can do. It leaves
# them alone for a demerger (five measured: TMPV, ITC, SIEMENS, RAYMOND, HINDUNILVR).
#
# The ratios at least two NSE companies have announced since 2010 and the price
# can tell from a real move: 897 of the 908 such splits and bonuses on record.
HISTORY_RATIOS = (2.0, 2.5, 3.0, 3.5, 4.0, 5.0, 6.0, 7.5, 10.0, 11.0, 15.0, 20.0, 30.0)
# Beside an announcement the whole ratio can also be the announced one times any of these
# or a small one: a split and a bonus on one day with only one of them on record.
SMALL_RATIOS = (1.1, 1.125, 1.2, 1.25, 4 / 3, 1.5)
HISTORY_TOLERANCE = 0.04            # a day against the middle of all: the app's last price is not the official close
RATIO_TOLERANCE = 0.045             # the middle of all against a company's ratio, in log terms
HOLD_SESSIONS = 10                  # a price no ratio explains is not used for so long at most
ANNOUNCED_TOLERANCE = 0.10          # ... and against the announced one, which is right unless clearly not
_FROM_HISTORY: dict = {}            # {"day": IST day, "rows": {symbol: ratio}}: one morning's readings


def same_ratio(a, b) -> bool:
    return abs(math.log(float(a) / float(b))) <= RATIO_TOLERANCE


def ratio_from_history(marks: dict, closes: dict, today_iso: str, announced=()) -> Optional[float]:
    """`marks` = the holding's own prices by day (session_marks), `closes` =
    Upstox's closes of the same days as it gives them now. The exact company ratio by
    which the days before today stand off, all of them or, from three days on, all but
    one (a price taken long before the close). None when no such ratio is clearly the nearest; the measured number itself is
    never used. With an announcement (`announced` = its ratios) that ratio comes first,
    and 1.0 says that Upstox has divided nothing."""
    x = []
    for day, mark in (marks or {}).items():
        m, c = _f(mark), _f((closes or {}).get(day))
        if day < today_iso and m and c and m > 0 and c > 0:
            x.append(m / c)
    if not x:
        return None
    x.sort()
    mid = (x[(len(x) - 1) // 2] + x[len(x) // 2]) / 2
    off = [abs(v / mid - 1) for v in x]
    if sum(o > HISTORY_TOLERANCE for o in off) > 1 or max(off) > 0.20:           # of two days both are off
        return None
    told = [float(r) for r in announced]
    if len(told) > 1:
        told.append(math.prod(told))
    if told:
        r = min((1.0, *told), key=lambda r: abs(math.log(mid / r)))
        if abs(math.log(mid / r)) <= ANNOUNCED_TOLERANCE:
            return r
    known = {*HISTORY_RATIOS, *(round(a * k, 6) for a in told for k in (*SMALL_RATIOS, *HISTORY_RATIOS))}
    near = sorted((abs(math.log(mid / r)), r) for r in known)
    if near[0][0] > RATIO_TOLERANCE or near[1][0] - near[0][0] < 0.015:
        return None
    return float(near[0][1])


def set_from_history(day_iso: str, rows: dict) -> None:
    global _FROM_HISTORY
    _FROM_HISTORY = {"day": day_iso, "rows": dict(rows)}


def from_history(day_iso: str) -> dict:
    return _FROM_HISTORY.get("rows") or {} if _FROM_HISTORY.get("day") == day_iso else {}


def reading_of(pos, day_iso: str) -> Optional[float]:
    """Today's reading of a holding; none once an action was applied to it today, for it
    was laid beside prices that have been divided since."""
    if any(isinstance(r, dict) and r.get("applied_day") == day_iso for r in (getattr(pos, "ca_pending", None) or {}).values()):
        return None
    return from_history(day_iso).get(bare(pos.ticker))


def split_in_history(pos, today_iso: str) -> Optional[float]:
    """The ratio Upstox's history shows for this holding today: not bought today, no
    share action open, a ratio companies use."""
    ratio = reading_of(pos, today_iso)
    if ratio not in HISTORY_RATIOS or _ist_date(pos.entry_date).isoformat() >= today_iso or unresolved(pos):
        return None
    return float(ratio)


def action_from_history(pos, today_iso: str, price) -> Optional[dict]:
    """The split no announcement has named, if `price` itself is on its basis. A price on
    the old one changes nothing: the holding and its stop stay as they are."""
    ratio = split_in_history(pos, today_iso)
    if not ratio:
        return None
    ca = {"symbol": bare(pos.ticker), "ex_date": today_iso, "ratio": ratio, "kind": "split", "source": "upstox_history",
          "subject": f"1 share becomes {ratio:g} (read from Upstox's price history; no announcement on record)"}
    ref = reference_mark(pos, ca, today_iso)
    return ca if ref and near_new_basis(ratio, ref[1], price) else None


def whole_action(pos, ca: dict, today_iso: str, price, together: float = 0.0) -> dict:
    """The announced action - with the ratio of Upstox's history where the two differ and
    `price` is on that one: part of an action on record, or a wrong ratio. `together` =
    all announced actions still open; where they explain the reading, each keeps its own."""
    r, a = reading_of(pos, today_iso), float(ca["ratio"])
    # a small ratio replaces only a smaller part of itself: beside a larger one the price
    # could be on the old basis just as well
    if not r or r == 1 or same_ratio(r, a) or (together and same_ratio(r, together)) or not (decisive(r) or 1 < a < r):
        return ca
    ref = reference_mark(pos, ca, today_iso)
    if not ref or not near_new_basis(r, ref[1], price) or basis_verdict(r, ref[1], price) != "moved":
        return ca
    return {**ca, "ratio": float(r), "source": "upstox_history",
            "subject": f"{ca['subject']} (1 share becomes {r:g} in Upstox's price history, not {a:g})"}


def covered_by_history(pos, day_iso: str) -> Optional[dict]:
    """The applied record whose ratio was read from Upstox and already holds every share
    action of `day_iso`, a day from the old price to its ex-date."""
    for rec in (getattr(pos, "ca_pending", None) or {}).values():
        if (isinstance(rec, dict) and rec.get("state") == "applied" and rec.get("source") == "upstox_history"
                and str(rec.get("ref_day") or "9999") < day_iso <= str(rec.get("ex_date") or "")):
            return rec
    return None


def _restate_session_marks(pos, ca: dict) -> None:
    """Every mark held when an action is applied is on the old basis: marks
    are recorded only in session and only when they do not conflict with an
    open action, so one taken after the ex-date (the action held 'not moved')
    is old-basis too. All are restated, so a second row for the same action
    (a revised ex-date) is checked against the new basis (review of 15 Dec:
    dividing only marks before the row's ex-date applied such a row twice)."""
    ratio = float(ca["ratio"])
    marks = getattr(pos, "session_marks", None) or {}
    pos.session_marks = {d: round(float(v) / ratio, 4) for d, v in marks.items()}


def _ex_preopen_utc(ex_date_iso: str) -> datetime:
    """09:00 IST on the ex-date (the pre-open session starts), tz-aware UTC."""
    d = date.fromisoformat(ex_date_iso)
    return datetime(d.year, d.month, d.day, 9, 0, tzinfo=timezone.utc) - timedelta(hours=5, minutes=30)


def _ex_open_utc(ex_date_iso: str) -> datetime:
    """09:15 IST on the ex-date, as a timezone-aware UTC time."""
    d = date.fromisoformat(ex_date_iso)
    return datetime(d.year, d.month, d.day, *OPEN_IST, tzinfo=timezone.utc) - timedelta(hours=5, minutes=30)


def leaves_whole_share(pos, ca: dict) -> bool:
    """False when the action would leave less than one whole share (a
    consolidation on a tiny holding). Applying it would book a qty-0
    position, so the engine names it for a hand settlement instead."""
    try:
        return math.floor(int(pos.qty) * float(ca["ratio"]) + 1e-9) >= 1
    except (TypeError, ValueError, KeyError):
        return False


# Per-share RUPEE fields inside pos.val_target. Index levels (sensex_entry,
# sector_entry) and beta are NOT per-share and must never be divided.
VAL_RECORD_BASIS_FIELDS = ("base", "t_entry")
VAL_POSITION_BASIS_FIELDS = ("k_atr_target", "old_target")
VAL_TARGET_PRICE_FIELDS = VAL_RECORD_BASIS_FIELDS + VAL_POSITION_BASIS_FIELDS
# ... and inside each row of its re-mark history (the close only for a
# month-end before the ex-date - see restate_val_target).
VAL_REMARK_PRICE_FIELDS = ("target", "close")
# The records that ARE a valuation target (valuation_exit.SOURCE_SET, pinned
# equal by a test - this module must not import the valuation chain). A
# k x ATR or hand-set record has no anchor the monthly re-mark reads.
VAL_TARGET_SOURCES = ("valuation", "retarget")


def _recorded_actions(vt) -> list:
    """The corporate actions a valuation target records as restated - only
    well-formed rows; anything else (a hand-edited or damaged document) reads
    as nothing recorded, which fails toward "not restated", never a crash."""
    rows = vt.get("corporate_actions") if isinstance(vt, dict) else None
    return [c for c in rows if isinstance(c, dict)] if isinstance(rows, list) else []


def restate_val_target(pos, ca: dict) -> bool:
    """Put the valuation record's per-share numbers on the post-action basis.
    Returns True when a valuation target's ANCHOR was restated.

    THE FAULT (found 2026-11-27, fixed 2026-11-30): apply_to_position restated
    qty, entry, stop, target, peak and last_mark, but never pos.val_target.
    The engine's monthly re-mark reads val_target["t_entry"] and ASSIGNS the
    result to pos.target_price - so after a 1:10 split a held position's
    target went back to ~10x the right level one month later, its +target
    exit could no longer be reached, and VAL_TARGET_DOWN, which compares that
    same number with the close, could no longer fire. The position was left
    with only its stop, trail and max-hold.

    TWO KINDS OF NUMBER LIVE IN THE RECORD, on two different bases:

      * POSITION-basis (VAL_POSITION_BASIS_FIELDS: k_atr_target, old_target)
        were read off the position itself, so they are on whatever basis the
        position was on - the one being restated now. Always divided.
      * RECORD-basis (VAL_RECORD_BASIS_FIELDS: base, t_entry - and the target
        of every re-mark row, which is computed from t_entry) came from the
        stored valuation record, valued at the close of val_target["asof"].
        They are divided only when that close is from BEFORE the ex-date. A
        record valued on or after it is already on the new basis: an action
        applied late (the adjuster looks back five sessions; the owner's
        audit restatement has no limit) must not divide it a second time -
        that would leave every later re-mark low by the ratio, an early
        take-profit and a false VAL_TARGET_DOWN. This is the same reading of
        a record's date that engine._valuation_retarget_one uses to refuse a
        re-target: before the ex-date = old basis, on or after = new.

    A re-mark row's CLOSE is its own observation: divided only when the row's
    month-end is before the ex-date (a later one was read off a post-action
    bar), whatever the anchors do. Index levels, beta, dates and the recorded
    index moves are not per-share numbers and are never touched.

    The action is recorded on the record WITH its ex-date, its ratio and
    whether the anchors were restated, so the re-mark can tell that a close
    read off a bar before that date is on an ambiguous basis (see
    engine._valuation_remark).

    Returns True only when the record IS a valuation target
    (VAL_TARGET_SOURCES) AND an anchor's value actually changed. A k x ATR or
    hand-set record still has its stored prices restated and the action
    recorded, and returns False - as does a valuation record with no usable
    anchor in it: no valuation anchor moved, and the journal must not say
    one did.
    """
    vt = getattr(pos, "val_target", None)
    if not isinstance(vt, dict) or not vt:
        return False
    try:
        ratio = float(ca["ratio"])
    except (KeyError, TypeError, ValueError):
        return False
    if not math.isfinite(ratio) or ratio <= 0:
        return False

    def _div(value):
        try:
            fv = float(value)
        except (TypeError, ValueError):
            return value
        return fv / ratio if math.isfinite(fv) and fv > 0 else value

    vt = dict(vt)
    ex_date = str(ca.get("ex_date") or "")[:10]
    basis_day = (str(vt.get("asof") or "")[:10]
                 or str(vt.get("anchor_date") or "")[:10])
    # undated on either side = cannot be shown to be on the new basis already
    anchors_old = not (basis_day and ex_date) or basis_day < ex_date
    for fld in VAL_POSITION_BASIS_FIELDS:
        if fld in vt:
            vt[fld] = _div(vt[fld])
    anchor_moved = False
    if anchors_old:
        for fld in VAL_RECORD_BASIS_FIELDS:
            if fld in vt:
                was = vt[fld]
                vt[fld] = _div(was)
                anchor_moved = anchor_moved or vt[fld] != was
    rows = vt.get("remarks")
    if isinstance(rows, list):
        new_rows = []
        for row in rows:
            if isinstance(row, dict):
                row = dict(row)
                row_end = str(row.get("month_end") or "")[:10]
                for fld in VAL_REMARK_PRICE_FIELDS:
                    if fld not in row:
                        continue
                    if fld == "close":
                        # its own observation: a close of a month-end on or
                        # after the ex-date is already on the new basis; an
                        # undated row's close is left alone
                        due = bool(row_end and ex_date and row_end < ex_date)
                    else:
                        # computed from t_entry: moves only when the anchors do
                        due = anchors_old
                    if due:
                        row[fld] = _div(row[fld])
            new_rows.append(row)
        vt["remarks"] = new_rows
    recorded = _recorded_actions(vt)
    recorded.append({"key": ca_key(ca), "ex_date": ex_date, "ratio": ratio,
                     "anchors_restated": bool(anchors_old)})
    vt["corporate_actions"] = recorded
    pos.val_target = vt
    return anchor_moved and vt.get("source") in VAL_TARGET_SOURCES


_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}$")


def _ex_day(key) -> str:
    """The ex-date of a ca_applied key ("SYMBOL|YYYY-MM-DD"), or "" when the
    key does not end in a date - a hand-edited or damaged key must not read
    as "after" every day (letters sort above digits)."""
    tail = str(key).rsplit("|", 1)[-1][:10]
    return tail if _ISO_DAY.match(tail) else ""


def applied_after(pos, day_iso) -> list:
    """Keys of the corporate actions this position has absorbed whose ex-date
    is AFTER `day_iso` (ISO dates compare chronologically). Nothing dated =
    nothing listed."""
    day = str(day_iso or "")[:10]
    if not day:
        return []
    return [str(k) for k in (getattr(pos, "ca_applied", None) or [])
            if _ex_day(k) > day]


def absorbed_actions(pos) -> list:
    """Every corporate action this position has absorbed (its ca_applied
    keys). Non-empty = the position's per-share basis has changed since it was
    bought, and a stored valuation - built from the company's statements at
    whatever share count they carried when last fetched - cannot be shown to
    include that change (measured 2026-11-30: TRENT's FY26 EPS in the
    committed statements is on the pre-bonus 355 M shares two months after its
    1:2 bonus, while the balance-sheet count beside it reads 533 M)."""
    return [str(k) for k in (getattr(pos, "ca_applied", None) or []) if str(k)]


def val_target_unrestated(pos) -> list:
    """Keys of the corporate actions this position absorbed AFTER its
    valuation target was set, which the target does not record.

    Non-empty means the target's anchors are CERTAINLY still on the
    pre-action per-share basis: the target existed when the action was
    applied, and the adjuster of the day (before 2026-11-30) restated the
    position but not the target. They cannot be repaired from the record alone
    - whether a re-mark already wrote a wrong target is not recoverable - so
    the re-mark names the position and leaves it alone rather than writing a
    target off by the ratio again. An action dated on or before the day the
    target was set is not listed here (see val_target_suspect).
    """
    vt = getattr(pos, "val_target", None) or {}
    if not isinstance(vt, dict) or vt.get("source") not in VAL_TARGET_SOURCES:
        return []                      # no valuation target = nothing to be stale
    recorded = {str(c.get("key")) for c in _recorded_actions(vt)}
    return [k for k in applied_after(pos, vt.get("anchor_date"))
            if k not in recorded]


def val_target_suspect(pos) -> list:
    """Keys of absorbed corporate actions this valuation target MAY not be
    on the right per-share basis for - neither certainly stale
    (val_target_unrestated) nor certainly restated:

      * an action dated on or before the day the target was set, not recorded
        on it: the target was set AFTER the split, from a stored valuation
        that may or may not include it (the second door - Rs 980 on a Rs 100
        share - or a healthy target; engine._valuation_retarget_one refuses
        to create one since 2026-11-30);
      * an action recorded WITHOUT its anchors being restated: applied late to
        a target whose record was valued on or after the ex-date.

    The dates cannot tell which, so nothing is frozen: the re-mark runs as
    normal - a healthy target is not stopped, a broken one is no worse off
    than before - and the Positions page asks the owner to look at it.
    """
    vt = getattr(pos, "val_target", None) or {}
    if not isinstance(vt, dict) or vt.get("source") not in VAL_TARGET_SOURCES:
        return []
    recorded = {str(c.get("key")): c for c in _recorded_actions(vt)}
    certain = set(applied_after(pos, vt.get("anchor_date")))
    out = []
    for key in absorbed_actions(pos):
        if key in certain:
            continue
        rec = recorded.get(key)
        if rec is None or rec.get("anchors_restated") is False:
            out.append(key)
    return out


def val_target_straddle(vt: dict, close_day_iso: str) -> list:
    """Recorded corporate actions that took effect AFTER the day of the close
    a re-mark is about to judge against.

    The position is on the post-action basis; a stored bar from before the
    ex-date may not be - the adjuster queues a history re-fetch that replaces
    the series with a back-adjusted one, but in the pass that applies the
    action (and until that re-fetch lands) the store still holds the old bars.
    Comparing a post-action target with a pre-action close reads as a target
    far below the price: a false VAL_TARGET_DOWN and a wrong SALE, the very
    fault class this module exists to prevent. The re-mark still moves the
    target (index moves do not depend on the action); it does not JUDGE it
    against that close.

    The caller passes the date of the bar it would use, not just the
    month-end: a month-end bar missing from the store makes the last earlier
    bar stand in for it, and that one can predate an ex-date inside the month.
    """
    day = str(close_day_iso or "")[:10]
    return [c for c in _recorded_actions(vt)
            if str(c.get("ex_date") or "")[:10] > day]


def _mark_time(mark: dict) -> Optional[datetime]:
    """When a retained mark was observed: a stored close's session date (taken
    as that day's close), else its receipt time; tz-aware UTC, or None."""
    if mark.get("source") == "stored_close" and mark.get("asof"):
        try:
            d = date.fromisoformat(str(mark["asof"])[:10])
            return datetime(d.year, d.month, d.day, 10, 0, tzinfo=timezone.utc)   # 15:30 IST
        except ValueError:
            return None
    try:
        t = datetime.fromisoformat(str(mark.get("received_at")).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


def apply_to_position(pos, ca: dict, quote_mark: Optional[dict] = None) -> dict:
    """Restate ONE held position for one action, in place. qty × ratio
    (floored to whole shares; the fractional remainder is credited to cash
    at the ADJUSTED entry price so the cost basis is unchanged), entry ÷
    ratio, stop/target/peak ÷ ratio (0 = unset, left alone), the valuation
    target's own per-share anchors and re-mark history ÷ ratio
    (restate_val_target), custom_levels untouched, the action recorded in
    pos.ca_applied. Returns the journal
    body {before, after, cash_credit, remainder_shares}. Never sells.

    ALL OR ONCE: everything the stamp and the returned body need is read off
    the action BEFORE the position is touched, so a malformed action raises
    with the position unchanged; after the core fields are restated the stamp
    is written at once and nothing below it can raise."""
    ratio = float(ca["ratio"])
    key = ca_key(ca)
    subject, ex_date, kind = ca["subject"], ca["ex_date"], ca["kind"]
    before = {"qty": int(pos.qty), "entry_price": round(float(pos.entry_price), 4),
              "stop_price": round(float(getattr(pos, "stop_price", 0.0) or 0.0), 4),
              "target_price": round(float(getattr(pos, "target_price", 0.0) or 0.0), 4),
              "peak_price": round(float(getattr(pos, "peak_price", 0.0) or 0.0), 4)}
    exact = pos.qty * ratio
    new_qty = int(math.floor(exact + 1e-9))
    remainder = max(0.0, exact - new_qty)
    new_entry = float(pos.entry_price) / ratio
    credit = remainder * new_entry
    pos.qty = new_qty
    pos.entry_price = new_entry
    for fld in ("stop_price", "target_price", "peak_price"):
        v = float(getattr(pos, fld, 0.0) or 0.0)
        if v > 0:
            setattr(pos, fld, v / ratio)
    # THE STAMP COMES NEXT, before any secondary record is touched. qty and
    # the price fields above are now restated; a raise between here and the
    # stamp would leave the position restated but unstamped, and the next pass
    # would restate it AGAIN (qty x 100 on a 1:10). Each secondary record below
    # is restated in its own guard: a damaged one is logged and left, and the
    # function still returns the body the caller credits cash and journals from.
    applied = list(getattr(pos, "ca_applied", None) or [])
    applied.append(key)
    pos.ca_applied = applied
    who = getattr(pos, "ticker", "?")
    # Keep retained marks on the same per-share basis as quantity/entry.
    # Preserve the original observation time; a split is not a new quote.
    # Row S20: only a mark observed before the ex-date's open is on the old
    # basis and divided; a later one may already show the action (dividing it
    # again read the holding at 1/ratio^2 of its price and could trip the kill
    # switch), so it is dropped until the next quote - unless the price check
    # hands the quote that confirmed the action, which becomes the mark.
    # an action the price check held open: every mark since was kept on the
    # old basis by the conflict filter (price_conflict), so it is divided
    held_open = ((getattr(pos, "ca_pending", None) or {}).get(key) or {}).get("state") in UNRESOLVED
    try:
        from .portfolio_marks import last_mark
        mark = last_mark(pos)
        done = (mark or {}).get("corporate_actions")
        done = (list(done) if isinstance(done, list) else []) + [key]
        if quote_mark and _f(quote_mark.get("price")):
            pos.last_mark = {"price": float(quote_mark["price"]), "source": "quote_response",
                             "received_at": quote_mark.get("received_at"), "asof": None,
                             "provider_time": None, "corporate_actions": done}
        elif mark:
            seen = _mark_time(mark)
            # row S21: only before 09:00 IST is a price certainly yesterday's;
            # the pre-open match (~09:08) already trades on the new basis
            if held_open or (seen is not None and seen < _ex_preopen_utc(ex_date)):
                pos.last_mark = {**mark, "price": float(mark["price"]) / ratio,
                                 "corporate_actions": done}
            else:
                pos.last_mark = {}
    except Exception:                               # noqa: BLE001
        log.exception("last mark not restated for %s", who)
    try:
        _restate_session_marks(pos, ca)
        pend = dict(getattr(pos, "ca_pending", None) or {})
        if isinstance(pend.get(key), dict):
            # replaced, never changed in place (a save may be reading it)
            pend[key] = {**pend[key], "state": "applied"}
            pos.ca_pending = pend
    except Exception:                               # noqa: BLE001
        log.exception("session marks not restated for %s", who)
    try:
        val_restated = restate_val_target(pos, ca)
    except Exception:                               # noqa: BLE001
        # a valuation target left behind is caught by val_target_unrestated:
        # named on the Positions page, never re-marked
        log.exception("valuation target not restated for %s", who)
        val_restated = False
    try:
        if getattr(pos, "orig_qty", 0):
            pos.orig_qty = int(math.floor(pos.orig_qty * ratio + 1e-9))
    except Exception:                               # noqa: BLE001
        log.exception("orig_qty not restated for %s", who)
    after = {"qty": int(pos.qty), "entry_price": round(pos.entry_price, 4),
             "stop_price": round(float(getattr(pos, "stop_price", 0.0) or 0.0), 4),
             "target_price": round(float(getattr(pos, "target_price", 0.0) or 0.0), 4),
             "peak_price": round(float(getattr(pos, "peak_price", 0.0) or 0.0), 4)}
    return {"ticker": pos.ticker, "subject": subject, "ex_date": ex_date,
            "kind": kind, "ratio": ratio, "before": before, "after": after,
            "remainder_shares": round(remainder, 6), "cash_credit": round(credit, 2),
            "val_target_restated": bool(val_restated),
            "source": ca.get("source", "")}
