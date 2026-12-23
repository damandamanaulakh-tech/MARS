"""Rows D30, D40: who owns a company, from its quarterly shareholding filing at NSE.

Promoter, foreign, Indian-institution and fund holdings, what promoters have
pledged, and options and convertibles not yet turned into shares. The valuation reads
the foreign and Indian institutions' part (owner, 24 Dec 2026: "Use newest ownership").
A company that reports no options may still run a plan through a trust, so a page
says "none reported", never "none".
"""
from __future__ import annotations

import re
from datetime import date, datetime

import httpx

URL = "https://www.nseindia.com/api/corporate-share-holdings-master"
PLEDGE_URL = "https://www.nseindia.com/api/corporate-pledgedata?index=equities"
NAMES_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
           "Accept": "*/*", "Referer": "https://www.nseindia.com/"}
#: our name -> the filing's group, its share of all shares in percent
GROUPS = {"promoter_pct": "ShareholdingOfPromoterAndPromoterGroup", "public_pct": "PublicShareholding", "trust_pct": "EmployeeBenefitsTrusts",
          "fii_pct": "InstitutionsForeign", "fpi_cat1_pct": "InstitutionsForeignPortfolioInvestorCategoryOne",
          "fpi_cat2_pct": "InstitutionsForeignPortfolioInvestorCategoryTwo", "dii_pct": "InstitutionsDomestic", "mf_pct": "MutualFundsOrUTI",
          "insurance_pct": "InsuranceCompanies", "banks_pct": "Banks", "non_institutions_pct": "NonInstitutions"}
HOLDERS = {"fii_holders": "InstitutionsForeign", "dii_holders": "InstitutionsDomestic", "mf_holders": "MutualFundsOrUTI", "public_holders": "PublicShareholding"}
WHOLE = "ShareholdingPattern"
WHOLE_IS = 99.5                     # row XR-100: public and trust together this near to 100% leave no room for a promoter
_LINK = re.compile(r"https://nsearchives\.nseindia\.(?:com|in)/[\w./-]+\.xml", re.I)


def _facts(xml: str, tag: str) -> dict:
    """{group: number} of one fact."""
    out = {}
    for m in re.finditer(rf'<[\w-]+:{tag}\s[^>]*contextRef="(\w+)_ContextI"[^>]*>\s*([-\d.]+)\s*<', xml):
        try:
            out[m[1]] = float(m[2])
        except ValueError:
            continue
    return out


def read(xml: str) -> dict | None:
    """One filing's figures; None when it does not say how many shares there are."""
    shares = _facts(xml, "NumberOfFullyPaidUpEquityShares").get(WHOLE)
    if not shares or shares <= 0:
        return None
    pct, holders = _facts(xml, "ShareholdingAsAPercentageOfTotalNumberOfShares"), _facts(xml, "NumberOfShareholders")
    out = {k: round(pct[g] * 100, 4) if g in pct else None for k, g in GROUPS.items()}
    if out["promoter_pct"] is None and (out["public_pct"] or 0) + (out["trust_pct"] or 0) >= WHOLE_IS:
        out["promoter_pct"] = 0.0                           # a company without a promoter leaves the group out
    out.update({k: int(holders[g]) if g in holders else None for k, g in HOLDERS.items()})
    flag = re.search(r"<[\w-]+:WhetherAnySharesHeldByPromotersAreEncumberedUnderPledgedForPromoterAndPromoterGroup[^>]*>([^<]+)<", xml)
    pledged = _facts(xml, "EncumberedShareUnderPledgedAsPercentageOfTotalNumberOfShares").get(GROUPS["promoter_pct"])
    options = _facts(xml, "NumberOfSharesOutstandingESOPGranted").get(WHOLE) or 0.0
    waiting = max(_facts(xml, "NumberOfSharesUnderlyingOutstandingConvertibleSecuritiesWarrantsAndESOP").get(WHOLE) or 0.0, options)
    return {**out, "promoter_pledged": flag[1].strip().lower() if flag else None, "pledged_pct": round(pledged * 100, 4) if pledged is not None else None,
            "shares": shares, "options": options, "waiting": waiting, "pct": round(waiting / shares * 100, 2)}


def quarter_of(day: date) -> tuple:
    return day.year, (day.month - 1) // 3


def one_a_quarter(rows, day_of, told_of=lambda r: "") -> list:
    """Row XR106: newest first, one row a quarter. A quarter told twice (30 and 31
    December, or once more after a change of capital) keeps its last day, then the
    filing told last. A row without a readable day is dropped."""
    best = {}
    for r in rows:
        day = day_of(r)
        if day is None:
            continue
        key = (day, told_of(r))
        q = quarter_of(day)
        if q not in best or key > best[q][0]:
            best[q] = (key, r)
    return [r for _k, r in sorted(best.values(), key=lambda x: x[0], reverse=True)]


def day_of(text) -> date | None:
    for fmt in ("%d-%b-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(text or "").strip()[:11], fmt).date()
        except ValueError:
            continue
    return None


def filings(symbol: str, timeout: float = 15.0) -> list:
    """[{day, told, link}] with figures behind them, newest quarter first. Raises when NSE refuses."""
    r = httpx.get(URL, params={"index": "equities", "symbol": symbol}, headers=HEADERS, timeout=timeout, follow_redirects=True)
    r.raise_for_status()
    rows = r.json()
    if not isinstance(rows, list):
        raise ValueError("NSE's answer is not a list of filings")
    good = [x for x in rows if isinstance(x, dict) and _LINK.fullmatch(str(x.get("xbrl") or ""))]
    told = lambda x: (day_of(x.get("submissionDate")) or date.min).isoformat()
    return [{"day": day_of(x["date"]).isoformat(), "told": told(x) if told(x) > "0001-01-01" else "", "link": x["xbrl"]}
            for x in one_a_quarter(good, lambda x: day_of(x.get("date")), told)]


def fetch(filing: dict, timeout: float = 20.0) -> dict:
    """The figures of one filing with its quarter, day told and link."""
    r = httpx.get(filing["link"], headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    got = read(r.text)
    if got is None:
        raise ValueError("the filing has no share count")
    return {**got, "quarter": filing["day"], "submitted": filing["told"], "source": filing["link"]}


def latest(symbol: str, timeout: float = 15.0) -> dict:
    """The newest filing's figures. Raises when there is none or it cannot be read."""
    rows = filings(symbol, timeout)
    if not rows:
        raise ValueError("no shareholding filing with figures")
    got = fetch(rows[0], timeout)
    return {**got, "day": got["quarter"]}


# ------------------------------------------------------------------ pledges of every company
def _name(text) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower().replace("&", "and").replace("limited", "ltd"))


def pledges(rows, companies) -> tuple:
    """({symbol: [quarter, promoter %, pledged % of promoters' shares, pledged % of all shares]}, names with no
    listed company). NSE's pledge list gives names only; `companies` is NSE's own [(symbol, name)] list, so a name
    must be the same, bar punctuation. Older quarters (a company that stopped filing) keep their own date."""
    known, twice = {}, set()
    for symbol, name in companies:
        if known.setdefault(_name(name), symbol) != symbol:
            twice.add(_name(name))
    out, unmatched = {}, []
    for r in rows:
        key, day = _name(r.get("comName")), day_of(r.get("shp"))
        try:
            figures = [float(str(r.get(k)).strip()) for k in ("percPromoterHolding", "percPromoterShares", "percTotShares")]
        except ValueError:
            continue
        if day is None:
            continue
        if key not in known or key in twice:
            unmatched.append(str(r.get("comName")))
        elif known[key] not in out or out[known[key]][0] < day.isoformat():
            out[known[key]] = [day.isoformat(), *figures]
    return out, unmatched


def fetch_pledges(timeout: float = 60.0) -> tuple:
    """pledges() of today's two lists at NSE. Raises when either is refused or far too short."""
    import csv
    import io
    names = httpx.get(NAMES_URL, headers=HEADERS, timeout=timeout, follow_redirects=True); names.raise_for_status()
    companies = [((r.get("SYMBOL") or "").strip(), r.get("NAME OF COMPANY")) for r in csv.DictReader(io.StringIO(names.text))]
    r = httpx.get(PLEDGE_URL, headers=HEADERS, timeout=timeout, follow_redirects=True); r.raise_for_status()
    rows = r.json().get("data") or []
    if len(companies) < 1000 or len(rows) < 500:
        raise ValueError(f"NSE's lists are short: {len(companies)} companies, {len(rows)} pledge rows")
    return pledges(rows, companies)
