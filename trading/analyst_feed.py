"""Row D33: brokers' ratings and estimates of one company, and its free float, from
Yahoo. Display only. Yahoo wants a cookie and a short key first and may refuse a
server; then nothing is stored and /resources says so."""
from __future__ import annotations

import httpx

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36"}
URL = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/"
MODULES = "defaultKeyStatistics,recommendationTrend,financialData,earningsTrend"


class Refused(RuntimeError):
    """Yahoo does not answer this server: no use asking for the next company."""


def session(timeout: float = 15.0) -> tuple:
    """(client, key). Raises Refused."""
    client = httpx.Client(headers=HEADERS, timeout=timeout, follow_redirects=True)
    try:
        client.get("https://fc.yahoo.com")                  # a 404 that sets the cookie
        r = client.get("https://query2.finance.yahoo.com/v1/test/getcrumb")
    except httpx.HTTPError as e:
        client.close()
        raise Refused(type(e).__name__) from e
    key = r.text.strip()
    if r.status_code != 200 or not key or len(key) > 30 or "<" in key:
        client.close()
        raise Refused(f"no key ({r.status_code})")
    return client, key


def _raw(block, key):
    v = (block or {}).get(key)
    return v.get("raw") if isinstance(v, dict) else v


def parse(result: dict) -> dict:
    """The rows of the August files' own shape: {rating, estimates, shares}."""
    first = ((result.get("recommendationTrend") or {}).get("trend") or [{}])[0] or {}
    money, stats = result.get("financialData") or {}, result.get("defaultKeyStatistics") or {}
    estimates = []
    for t in (result.get("earningsTrend") or {}).get("trend") or []:
        now = _raw(t.get("earningsEstimate"), "avg")
        if now is not None:
            old, told = t.get("epsTrend"), t.get("epsRevisions")
            estimates.append({"period": t.get("period"), "end_date": t.get("endDate"), "eps_avg": now, "eps_7d_ago": _raw(old, "7daysAgo"),
                              "eps_30d_ago": _raw(old, "30daysAgo"), "up_last30d": _raw(told, "upLast30days"), "down_last30d": _raw(told, "downLast30days")})
    return {"rating": {"period": first.get("period"), "strong_buy": first.get("strongBuy"), "buy": first.get("buy"), "hold": first.get("hold"),
                       "sell": first.get("sell"), "strong_sell": first.get("strongSell"), "mean_rating": _raw(money, "recommendationMean"),
                       "target_mean": _raw(money, "targetMeanPrice"), "n_analysts": _raw(money, "numberOfAnalystOpinions")} if first else None,
            "estimates": estimates, "shares": {"shares_outstanding": _raw(stats, "sharesOutstanding"), "float_shares": _raw(stats, "floatShares"),
                                               "held_pct_institutions": _raw(stats, "heldPercentInstitutions")}}


def ask(client, key: str, symbol: str) -> dict | None:
    """One company; None when Yahoo says it has nothing on it. Raises Refused on 401, 403
    and 429, and on any other fault: an error page is no answer about the company."""
    from urllib.parse import quote
    r = client.get(URL + quote(symbol + ".NS", safe=""), params={"modules": MODULES, "crumb": key})
    if r.status_code in (401, 403, 429):
        raise Refused(str(r.status_code))
    said = (r.json() or {}).get("quoteSummary") or {}
    if said.get("result"):
        return parse(said["result"][0])
    if r.status_code == 404 or (said.get("error") or {}).get("code") == "Not Found":
        return None
    raise ValueError(f"Yahoo answered {r.status_code} without a result")
