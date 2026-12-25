"""Shipment set 2, part 3 (owner, 24 Dec 2026): "Grades and formula checks" on a stock's page.
Rows A24 (Graham number), B2 (every tested app formula, yes or no today, with its record),
B3, P7, P8, U7, U19.

Read only and worked out when the section opens. The formulas are the very program that was
tested (research/formula_batch_2026_12_24/formula_tests.py); the test read every stored day, the
page the last 1,500, where about 1 answer in 250 to the monthly trend still differs.
None of the buy formulas passed its test; no buy reads this."""
from __future__ import annotations

import csv
import json
import logging
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import numpy as np

from trading import category_budget as cb
from trading import stock_profile as SP

from . import option_card, score_record

log = logging.getLogger("sourceborn.web")
FOLDER = Path(__file__).resolve().parents[1] / "research" / "formula_batch_2026_12_24"
BARS = 1500                     # days read: the slow averages remember far back
NEEDS = {"E05": 750, "E09": 620}        # fewer days than this give another answer than the whole history too often

#: rule -> what it says of the stock today
FORMULAS = (
    ("E01", "Momentum score 62 or more without the last month"),
    ("E02", "Momentum score 62 or more when only falls count as risk"),
    ("E03", "Momentum score crossed 62 within the last 5 days"),
    ("E04", "Closed above its 200-day average 10 days in a row"),
    ("E05", "Weekly and monthly trend both up (Supertrend 20, 2)"),
    ("E06", "Yearly volatility 60% or less"),
    ("E08", "Pocket pivot within 5 days"),
    ("E09", "100-day average (EMA) above the 300-day"),
    ("E10", "12-day average (EMA) above the 26-day"),
    ("E11", "MACD above its signal line"),
    ("E12", "Daily range growing against 40 days ago"),
    ("E13", "Heikin Ashi trend up, with strength (ADX 25)"),
    ("E14", "Pulled back 25% or more of its 60-day rise, still above the 50-day average"),
    ("E15", "5-day average crossed above the 50-day within 5 days"),
    ("E16", "Not stretched: under 8% above its 20-day average, up 15% at most in 5 days"),
    ("E17", "Share price ₹50 or more"),
    ("E18", "₹1.5 lakh is 2% or less of a day's trading"),
    ("E20", "Up over 20 days and above the 50-day average"),
)


@lru_cache(maxsize=1)
def records() -> dict:
    """{rule: {before, after, verdict}}: percentage points a trade made more (or less) with the rule."""
    out, words = {}, json.loads((FOLDER / "panel" / "verdict.json").read_text())
    with open(FOLDER / "panel" / "result.csv", newline="") as f:
        for r in csv.DictReader(f):
            out.setdefault(r["rule"], {"verdict": words.get(r["rule"], "").split(" (")[0].lower()})["before" if r["half"] == "first" else "after"] = float(r["gain_pts"] or "nan")
    return out


def formulas(df) -> list:
    """[{name, today: True / False / None, before, after, verdict}] of one stock's stored days,
    those since its last split or demerger."""
    from research.formula_batch_2026_12_24.formula_tests import Stock
    s, rec, out = Stock(SP.one_basis(df)[0]), records(), []
    for rule, name in FORMULAS:
        v = np.nan if len(s.c) < NEEDS.get(rule, 0) else s.pullback(len(s.c) - 1) if rule == "E14" else s.t[rule][-1]
        out.append({"name": name, "today": None if np.isnan(v) else bool(v), **rec[rule]})
    return out


def graham(ticker: str, price: float, since=None, industry: str = "") -> dict:
    """The Graham number MARS Den shows, against the price. {value, times, year} or {why}.
    `since` = the day of the stock's last split or demerger in the stored bars."""
    from trading import corporate_actions as CA
    from trading.valuation import snapshot as SN
    from trading.valuation import terms as T
    snap = SN.snapshot(ticker, price=price)
    got, year = T._t_graham(snap, price, {})["value"], str(snap.get("period_end") or "")[:10]
    if not year:
        return {"why": "no company figures are stored"}
    if industry == SP.LENDERS:
        return {"why": "it says nothing about a bank, lender or insurer"}
    if isinstance(snap.get("currency"), dict):
        return {"why": "it is not certain that the stored figures are in rupees"}
    eps, equity = (SN.num((snap.get("fields") or {}).get(k)) for k in ("basic_eps", "equity"))
    if equity is not None and equity <= 0:
        return {"why": "the company's debts are larger than what it owns"}
    if eps is not None and eps <= 0:
        return {"why": "the company made a loss"}
    if isinstance(got, dict) or not got:
        return {"why": "the earnings or the book value a share are missing"}
    if since is not None and since.isoformat() > year:
        return {"why": f"the price jumped by 30% or more on {since:%d %b %Y} (a split, or a part of the company split off), after the year of the stored figures"}
    actions = CA.share_actions_between(ticker, year, (datetime.utcnow() + timedelta(hours=5, minutes=30)).date())
    if actions:
        return {"why": f"the shares were split or multiplied on {date.fromisoformat(str(actions[-1]['ex_date'])[:10]):%d %b %Y}, after the year of the stored figures"}
    return {"value": float(got), "times": price / float(got), "year": year, "unsure": actions is None}


@lru_cache(maxsize=2)
def in_dollars(day: str) -> frozenset:
    """The companies whose stored figures are in US dollars: their growth is not the rupee's."""
    from trading.valuation import snapshot as SN

    from .candle_chart import load_ohlcv
    out = set()
    for s in SN.USD_SUSPECTS:
        df = load_ohlcv(f"{s}.NS", tail=5)
        if df is not None and not df.empty and str(SN.snapshot(f"{s}.NS", price=float(df["Close"].iloc[-1])).get("currency")).startswith("USD"):
            out.add(s)
    return frozenset(out)


def company_table(today: str) -> tuple:
    """({symbol: figures known today}, {symbol: NSE industry})."""
    from .trade_report import companies
    everyone, industry = companies()
    table = SP.figures(everyone, today)
    for s in in_dollars(today) & set(table):
        table[s] = {**table[s], "growth": None}
    for s, y in table.items():
        if y["roe"] and industry.get(s) == SP.LENDERS:      # only lenders' filings are stored
            table[s] = {**y, "roe": filed_return(s, y)}
    return table, industry


def filed_return(symbol: str, year: dict) -> float:
    """A lender's return on equity, on the net worth it filed itself where Yahoo's is more
    than 10% off it (the rule of the valuation, 21 Oct 2026)."""
    from trading.valuation import pipeline as PL
    filed = PL._filing_net_worth(symbol, year["year"])
    if not filed or abs(year["equity"] / PL.CR - filed[0]) <= filed[0] * float(PL.ASSUMED["lender_filing_tolerance_pct"]["value"]) / 100:
        return year["roe"]
    return year["roe"] * year["equity"] / PL.CR / filed[0]


def scan_standing(portfolio, ticker: str) -> dict | None:
    """Where the stock's score stands among all stocks the last scan pass scored."""
    m = portfolio.scan_matrix if isinstance(getattr(portfolio, "scan_matrix", None), dict) else {}
    rows = m.get("rows") or {}
    mine = rows.get(ticker) or {}
    got = SP.standing(mine.get("score"), [r.get("score") for r in rows.values() if isinstance(r, dict)])
    return {**got, "score": float(mine["score"]), "segment": cb.LABELS.get(m.get("mode"), m.get("mode") or ""), "at": m.get("ts")} if got else None


def beats(portfolio) -> dict:
    """{ticker: percent of the other scanned stocks with a lower score}, for the Scan page."""
    rows = (portfolio.scan_matrix or {}).get("rows") or {}
    scores = {t: float(r["score"]) for t, r in rows.items() if isinstance(r, dict) and isinstance(r.get("score"), (int, float)) and r["score"] == r["score"]}
    if len(scores) < 20:
        return {}
    order = np.sort(list(scores.values()))
    return {t: 100 * int(np.searchsorted(order, s)) / (len(order) - 1) for t, s in scores.items()}


def parts(portfolio, ticker: str) -> dict:
    """{words, when}: the inputs of the stock's score at the last scan, or when it was bought."""
    m = portfolio.scan_matrix if isinstance(getattr(portfolio, "scan_matrix", None), dict) else {}
    got = ((m.get("rows") or {}).get(ticker) or {}).get("c")
    if got:
        return {"words": SP.words(got, m.get("mode")), "when": "at the last scan"}
    buy = next((e for e in reversed(portfolio.decision_journal or []) if e.get("ticker") == ticker and e.get("action") == "BUY" and e.get("components")), None)
    pos = portfolio.positions.get(ticker)
    return {"words": SP.words(buy["components"], pos.mode), "when": "when it was bought"} if buy and pos else {"words": [], "when": ""}


def view(ticker: str) -> dict:
    """Everything the section shows. Each part fails on its own and says so."""
    from . import state
    from .candle_chart import load_ohlcv
    p, df = state.portfolio(), load_ohlcv(ticker, tail=BARS)
    day = (datetime.utcnow() + timedelta(hours=5, minutes=30)).date()
    today, out, symbol = day.isoformat(), {"ticker": ticker, "failed": []}, ticker.rsplit(".", 1)[0]

    def part(name, work):
        try:
            out[name] = work()
        except Exception:                                   # noqa: BLE001
            log.exception("stock checks: %s of %s", name, ticker)
            out[name] = None
            out["failed"].append(name)
    df = df.dropna(subset=["Close"]) if df is not None else None
    out["stored"] = df is not None and not df.empty
    part("standing", lambda: scan_standing(p, ticker))
    part("signals", lambda: score_record.signals(p, ticker))
    part("parts", lambda: parts(p, ticker))
    part("options", lambda: option_card.view(symbol, day, df["Close"] if out["stored"] else None))
    part("peers", lambda: SP.among_peers(symbol, *company_table(today)))
    if out["stored"]:
        from .sector_labels import nse_index
        out["day"] = df.index[-1].date()
        c = df["Close"]
        part("momentum", lambda: score_record.momentum_score(p, ticker))
        if out["momentum"] and len(c) >= 200:
            part("odds", lambda: score_record.odds(out["momentum"]["score"], c.iloc[-1] > c.iloc[-200:].mean()))
        part("levels", lambda: SP.levels(df, day))
        part("shape", lambda: SP.shape(df))
        part("graham", lambda: graham(ticker, float(df["Close"].iloc[-1]), SP.one_basis(df)[1], (nse_index()["rows"].get(ticker) or {}).get("industry", "")))
        part("formulas", lambda: formulas(df))
    return out
