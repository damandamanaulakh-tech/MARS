"""Company figures: what the company's statements, the app's valuation, the ownership filings and the option market
said on the session before a buy.

The statements are the ones stored with the app (200 companies, read from Yahoo in August 2026), cut to the years and
quarters published before the buy: the real results day where the app has it, else 45 days after the period. Yahoo
restates profit a share and the share count after a split, so the price that fits them is the candle's (restated too),
moved only for a split that came after the statements were stored. A company with a split or bonus between its year
end and that storing has figures half restated (seen: Trent, Tata Investment): its price-a-share readings stay empty.

Three things could reach a reading from after the buy and are cut by date here: the statements (results day), the
ownership filings (the later of the day submitted and the date in the link) and the parts a conglomerate or a holding
company is valued by (the day filed). A split or bonus later than the app's own list (read in August 2026) is seen from
the prices: the app's copy of the candles of July 2026 against the candles in use."""
from __future__ import annotations

import csv
import functools
import gzip
import importlib.util
import io
import json
import math
import re
import statistics
import zipfile
from bisect import bisect_right
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from .core import F, Ctx, Trade, num

STAGE = "Company figures"
STORED = "approx: yearly statements as stored with the app in August 2026, cut to what was published before the buy; later restatements are in them"
A_SHARE = STORED + ("; empty after a split or bonus since the year end: one in the app's list (read in August 2026) or a later one seen from the "
                    "prices (the app's July 2026 copy against the candles in use; a stock outside that copy cannot be checked)")
VALUED = ("approx: today's rule (since 21 Oct 2026) rebuilt from the stored statements, with the stored companies as peers; MARS kept its own "
          "record for at most 120 names a day; a split or bonus after August 2026 is known only from the prices (the app's July 2026 copy "
          "against the candles in use); a company valued by its parts is read only once those parts were filed; the 10-year yield of the pack ends on 8 June "
          "2026 and the rupee on 13 August 2026 (MARS reads both live): a company valued on its book (banks, lenders, general insurers, power companies) is left empty more than 15 "
          "days after the first, an IT company more than 10 days after the second")
OWNED = ("approx: NSE's filing, counted from the later of the day it was submitted and the date in its link; a filing revised later (16 of the "
         "386 stored ones) counts from its revision, its first version is not held; the newest filing held is of 4 August 2026 (June quarter), so a buy "
          "after mid-October 2026 shows June's figures")
FREE = ("approx: NSE's filing, counted from the later of the day it was submitted and the date in its link (the 12-year test counted from the day submitted); "
        "the newest filing held is of 4 August 2026")
EARN = A_SHARE + "; the last four quarters when all four are held (newest June 2026), else the last year"
RULE_YEAR = ("approx: the study's rule on one buy, with the share count of August 2026; it counts a year's figures from 60 days after the year "
             "end, not from the real results day, so it can read another year than the P/E above (early for a company that told later)")
# the app's own copies of the candles as traded until July 2026, never restated since: the 191 stocks of its studies, then every stock.
# The third is the pack's small copy of the second (each stock's last ten days, cut by pack.py): 46 MB would not fit an upload.
OLD_PRICES = (("data/history_upstox_export_2026-07-19.zip", "{}.csv"), ("data/full_universe_2392.zip", "full_universe/{}.csv"),
              ("data/full_universe_2392_last_days.zip", "full_universe/{}.csv"))
LINK_DAY = re.compile(r"_(\d{2})(\d{2})(20\d{2})\d{6}_")       # ..._21072026050353_WEB.xml: the day NSE took the file in
UNNAMED = "segment not on file (a target unless it was an Intraday buy)"
LATE_SPLIT = "split or bonus after August 2026, read from the prices"
STUDY = "research/company_figures_2026_12_24"
STUDY_FILES = (STUDY + "/run.py", STUDY + "/result.csv", STUDY + "/verdict.json", "research/formula_batch_2026_12_24/formula_tests.py")
IV_YEAR, IV_NEED, IV_OLD = 250, 120, 5          # web/option_card.py:20-21: sessions ranked against, fewest that say anything, days a level stays fresh
YIELD_OLD = 15                                  # days: the app refuses an older 10-year yield (trading/valuation_context.py YIELD_MAX_AGE_DAYS)
STALE_IN = {"book": "the 10-year yield", "it": "the rupee rate"}
FRESH = 10                                      # days: an index level or exchange rate older than this is not that day's (the app's FEED_STALE_DAYS)

# id, name, the app's term, read against the price of a share, shown in percent, better side, MARS's mark
TERMS = (
    ("pe", "Price to profit a share (P/E)", "P/E (trailing, forward)", True, False, "low", ""),
    ("pb", "Price to book value a share (P/B)", "P/B", True, False, "low", ""),
    ("ps", "Company value to a year's sales (P/S)", "P/S, EV/Sales", True, False, "low", ""),
    ("ey", "Profit a share as % of the price (earnings yield)", "Earnings yield", True, True, "high", ""),
    ("roe", "Return on equity, % (ROE)", "ROE", False, True, "high", ""),
    ("roce", "Return on capital employed, % (ROCE)", "ROCE", False, True, "high", ""),
    ("roa", "Return on assets, % (ROA)", "ROA", False, True, "high", ""),
    ("de", "Debt to equity", "Debt / equity", False, False, "low", ""),
    ("cover", "Interest cover (operating profit ÷ interest)", "Interest coverage", False, False, "high", "MARS flags less than 2"),
    ("margin_op", "Operating margin before depreciation, % (EBITDA margin)", "EBITDA / margin", False, True, "high", ""),
    ("margin_net", "Net profit margin, %", "PAT margin / conversion", False, True, "high", ""),
    ("g_sales", "Sales growth over the last year, %", "Revenue growth", False, True, "high", ""),
    ("fcf", "Free cash flow as % of the company's value", "FCF / FCF yield", True, True, "high", ""),
    ("cash", "Cash from operations ÷ net profit", "Cash conversion", False, False, "high", "MARS flags less than 0.7 three years running"),
    ("div", "Dividend as % of the price", "Dividend yield / payout", True, True, "high", ""),
    ("piotroski", "Piotroski score (health tests passed, of 9)", "Piotroski F", False, False, "high", ""),
    ("altman", "Altman Z (distress score)", "Altman Z", True, False, "high", "below 1.8 distress, above 3 safe"),
    ("peg", "P/E ÷ profit growth (PEG)", "PEG", True, False, "low", ""),
)
# how valuation_exit.target_from_record and share_basis begin their reason, and the owner's words for it
WHY = (("judged", "judged, base value more than 5% above the buy price"), ("below_margin", "base value not 5% above the buy price"),
       ("intraday", "Intraday keeps its own target"), ("no_statements", "no stored statements"), ("disabled", "switched off"),
       ("share_action_after", "split or bonus since the yearly statements"), ("not_judged:insufficient", "the valuation could not judge"),
       ("not_judged:unattractive", "judged too dear"), ("not_judged", "no value range"), ("stale", "no price in the 35 days before"))
SAID = {"one half only": "it helped in one half only", "better in both halves, not sure": "it helped in both halves, not surely enough to pass", "NO ANSWER": "no answer"}


def _root():
    """The folder that holds trading/, data/ and research/, found without importing trading (core.boot comes first)."""
    spec = importlib.util.find_spec("trading")
    return Path(spec.origin).resolve().parents[1] if spec and spec.origin else None


def _tested(rule: str, kept: str = "the buys it kept") -> str:
    """What the study of 24 Dec 2026 found for one rule, from its own result files."""
    try:
        rows = [r for r in csv.DictReader(open(_root() / STUDY / "result.csv")) if r["rule"] == rule]
        said = json.loads((_root() / STUDY / "verdict.json").read_text())[rule]
        first, second = (f"{float(r['gain_pts']):+.2f}" for r in rows)
        few, more = (f"{int(r['kept']):,}" for r in rows)
    except (OSError, TypeError, KeyError, ValueError):
        return ""
    return (f"Test on {int(rows[0]['trades']) + int(rows[1]['trades']):,} Momentum buys, {rows[0]['start'][:4]} to {rows[0]['end'][:4]}: {kept} ({few} buys in "
            f"the first half, {more} in the second) against all buys, {first} points a trade in the first half and {second} in the second; "
            f"{SAID.get(said, said)}. Not used.")


def _why(reason: str) -> str:
    return next((words for start, words in WHY if reason.startswith(start)), reason)


def _f(key, name, kind="number", role="shown only", exact=STORED, **kw) -> F:
    return F("C." + key, name, STAGE, kind, role, exact=exact, **kw)


IV_TEST = ("Test on 5,930 stock-months, July 2024 to Dec 2026: when it stood in the top fifth of its past year the stock then moved less than the "
           "options had priced in; it said nothing on direction.")
TARGET_TEST = ("Test half, Jan 2024 to June 2026, return of the Rs 5 crore book over those 2.5 years (not a trade's): +5.46% with the ATR target, "
               "+5.63% with the valuation target set at the buy alone (this reading), +5.68% with it, its monthly re-marking and the later "
               "re-targeting of held buys together (what MARS runs; drawdown 0.07 points deeper); 33% of buys took a valuation target.")
FORMULAS = [
    _f("has", "One of the 200 companies with stored yearly statements", "yesno", exact="exact", source="trading.valuation.pipeline.statement_symbols"),
    _f("year_end", "Year end of the statements in use", "label", source="trading.valuation.snapshot.snapshot"),
    *(_f(k, name, good=good, rule=rule, source=f"trading.valuation.terms.compute_all: {term}",
         exact=EARN if k in ("pe", "ey", "peg") else A_SHARE if a_share else STORED,
         record={"pe": _tested("C02", "buys outside the dearest third of the day by P/E"), "altman": _tested("C03", "buys with 1.81 or more")}.get(k, ""))
      for k, name, term, a_share, _pct, good, rule in TERMS),
    _f("g_profit", "Net profit growth over the last year, %", good="high", source="trading.valuation.terms.growth (net income)"),
    _f("graham", "Price ÷ Graham number", good="low", exact=A_SHARE, source="trading.valuation.terms.compute_all: Graham number"),
    _f("val", "Valuation verdict", "label", exact=VALUED, source="trading.valuation.pipeline.evaluate, assess.assess",
       rule="attractive: price 10% or more below the base value; unattractive: above the range's high or 10% above the base; insufficient: no range, or one "
            "wider than 60% of the base; watch: the rest"),
    _f("val_gap", "Price against the valuation's base value, %", good="low", rule="read only when the verdict is not 'insufficient'", exact=VALUED,
       source="trading.valuation.pipeline.evaluate"),
    _f("val_target", "The buy gets the valuation's base value as its target", "yesno", "sets a level", where="all but Intraday",
       rule="verdict attractive or watch, and base value more than 5% above the buy price", record=TARGET_TEST, exact=VALUED,
       source="trading.valuation_exit.target_from_record, share_basis"),
    _f("val_why", "Valuation target: why or why not", "label", exact=VALUED, where="all but Intraday", source="trading.valuation_exit.target_from_record"),
    _f("r_pe", "P/E at or below its own 5-year middle value", "yesno", "tested, not used", good="yes", record=_tested("C01"),
       exact=RULE_YEAR, source=STUDY + "/run.py flag (C01)"),
    _f("r_z", "Altman Z 1.81 or more", "yesno", "tested, not used", good="yes", record=_tested("C03"),
       exact=RULE_YEAR, source=STUDY + "/run.py flag (C03)"),
    _f("r_div", "Five years of steady dividends, 2% or more of the price", "yesno", "tested, not used", good="yes", record=_tested("C05"),
       exact="exact", source=STUDY + "/run.py flag (C05)"),
    _f("r_free", "Shares outside the promoters' hands, %", role="tested, not used", good="low", exact=FREE, source=STUDY + "/run.py outside",
       record=_tested("C06", "the third of the day's buys with the fewest such shares")),
    _f("own_prom", "Promoters hold, %", exact=OWNED, source="trading.company_facts.quarters; older quarters " + STUDY + "/run.py outside"),
    _f("own_fii", "Foreign institutions hold, %", exact=OWNED, source="trading.company_facts.quarters"),
    _f("own_dii", "Indian institutions hold, %", exact=OWNED, source="trading.company_facts.quarters"),
    _f("own_pledge", "Promoters have pledged shares", "yesno", good="no", exact=OWNED, source="trading.company_facts.quarters"),
    _f("iv", "Option volatility, % a year", exact="exact", record=IV_TEST, source="web/option_card.py _seed"),
    _f("iv_rank", "Option volatility against its own past year (% of days below)", exact="exact", record=IV_TEST, source="web/option_card.py rank (43-46)"),
]


# ------------------------------------------------------------------ once a run

def prepare(ctx: Ctx):
    from trading import corporate_actions as ca, register_v4, results_dates
    from trading.valuation import pipeline
    root = _root()
    st = ctx.extra["company"] = SimpleNamespace(root=root, ca=ca, syms=pipeline.statement_symbols(), acts={}, basis={}, frames={}, pubs={}, base={}, peer_day=None, peers={})
    st.rd = {s: results_dates.of(s, stored=False) for s in st.syms}
    st.stored = (re.search(r"\d{4}-\d{2}-\d{2}", register_v4._STMT_ZIP.name) or ["2026-08-09"])[0]         # the day the statements were read
    st.sector_map = dict(ctx.cfg("nifty200_momentum").sector_map)

    def sensex():
        ix = pd.read_csv(root / "data/index_daily_15y.csv", usecols=["trade_date", "sensex_close"])
        return pd.Series(pd.to_numeric(ix.sensex_close, errors="coerce").to_numpy(), index=pd.to_datetime(ix.trade_date, format="%d-%m-%Y")).dropna().sort_index()

    def bond():                                         # month first (web/valuation_view.py:276)
        b = pd.read_csv(root / "data/india_10y_bond_yield.csv", encoding="utf-8-sig")
        return pd.Series(b.Price.astype(float).to_numpy(), index=pd.to_datetime(b.Date, format="%m/%d/%Y")).sort_index()

    def option_volatility():                            # web/option_card.py:26-41: one line a stock, the first line holds the days
        with gzip.open(root / "data/option_iv_2024_2026.csv.gz", "rt") as f:
            days = f.readline().rstrip("\n").split(",")[1:]
            return {x[0]: {d: float(v) for d, v in zip(days, x[1:]) if v} for x in (line.rstrip("\n").split(",") for line in f)}
    for name, what, read, empty in (
            ("names", "the list of company names", lambda: {r["ticker"].upper(): r["name"] for r in csv.DictReader(open(root / "data/upstox_nse_equities.csv", encoding="utf-8"))}, {}),
            ("sensex", "the Sensex file", sensex, None), ("bond", "the 10-year yield file", bond, None), ("iv", "the option volatility file", option_volatility, {}),
            ("count", "the share counts", lambda: pd.read_csv(root / "data/shares_outstanding.csv").set_index("symbol").shares_outstanding.dropna().to_dict(), {}),
            ("study", "the company-figures study", lambda: _study(root), None)):
        try:
            setattr(st, name, read())
        except Exception as e:                                                                               # noqa: BLE001
            setattr(st, name, empty)
            ctx.say(f"Company figures: {what} could not be read, its readings are empty ({type(e).__name__}: {e})")
    return st


@functools.cache
def _study(root):
    """The study's own program, loaded once beside the app. A company's years do not depend on the day asked (the price
    goes in only for the six that also report in dollars), so they are read once a company."""
    for part in STUDY_FILES:                            # by name: an import may read a compiled copy, which core's watch of the files in use does not see
        open(root / part).close()
    spec = importlib.util.spec_from_file_location("formula_web_company_figures", root / STUDY / "run.py")
    run = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run)
    read, kept = run.years, {}

    def years(n, close):
        if n[:-3] in run.SN.USD_SUSPECTS:
            return read(n, close)
        if n not in kept:
            kept[n] = read(n, close)
        return kept[n]

    @functools.cache
    def outside(n):
        """The study's own list, each filing dated by the later of the day it was submitted and the date in its link (a filing
        revised later is held in its last form only), as _told reads the newer list. Each day carries the newest quarter known
        by then: an old quarter revised after a newer one came out does not take its place."""
        p = root / "data/shareholding" / f"{n[:-3]}.json"
        if not p.is_file():
            return []
        out = []
        for r in json.loads(p.read_text()):
            day, v = pd.to_datetime(r.get("submissionDate"), format="%d-%b-%Y", errors="coerce"), num(r.get("pr_and_prgrp"))
            if pd.isna(day) or v is None:
                continue
            m = LINK_DAY.search(str(r.get("xbrl") or ""))
            link = pd.to_datetime(f"{m[3]}-{m[2]}-{m[1]}", errors="coerce") if m else pd.NaT
            out.append((day if pd.isna(link) else max(day, link), pd.to_datetime(r.get("date"), format="%d-%b-%Y", errors="coerce"), 100 - v))
        rows, newest = [], pd.Timestamp.min
        for day, quarter, free in sorted((x for x in out if pd.notna(x[1])), key=lambda x: x[:2]):
            if quarter >= newest:
                newest = quarter
                rows.append((day, free))
        return rows
    run.years, run.dividends, run.outside = years, functools.cache(run.dividends), outside
    return run


@contextmanager
def _swap(obj, name, new):
    old = getattr(obj, name)
    setattr(obj, name, new)
    try:
        yield
    finally:
        setattr(obj, name, old)


# ------------------------------------------------------------------ share basis

def _acts(st, ticker) -> list:
    """[(ex-date, ratio, words)] of the stock's splits, bonuses and consolidations in the file that comes with the app."""
    if ticker not in st.acts:
        st.acts[ticker] = [(r["ex_date"], float(r["ratio"]), r["subject"]) for r in st.ca.parse_rows(st.ca.committed_rows(ticker)) if r["kind"] != "rights"]
    return st.acts[ticker]


@functools.cache
def _zip(path):
    try:
        return zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile):
        return None


@functools.cache
def _old_closes(root, ticker):
    """A stock's closes in the app's own copy of the candles (as traded until July 2026, never restated since); None when it is in neither file."""
    for part, name in OLD_PRICES:
        if not (Path(root) / part).is_file():                   # the pack holds the small copy in place of the 46 MB one
            continue
        try:
            c = pd.read_csv(io.BytesIO(_zip(str(Path(root) / part)).read(name.format(ticker))), index_col=0, parse_dates=True).Close.astype(float)
        except (OSError, KeyError, AttributeError, ValueError):
            continue
        c = c[~c.index.duplicated(keep="last")].sort_index().dropna()
        if len(c):
            return c
    return None


def _restated(ctx, st, ticker, day):
    """(the copy's last day, how many of today's shares one share of that day has become), read from the prices alone:
    the close in the app's own copy over the close of the candles in use, on the last session before `day` that both
    hold. 1 = the candles were not restated since; None = it cannot be told (the stock or the day is not in the copy)."""
    old, now = _old_closes(str(st.root), ticker), ctx.bars.get(ticker) if day is None else ctx.cut(ticker, day)
    if old is None or now is None:
        return None
    days = (old.index if day is None else old.index[old.index < pd.Timestamp(day)])[-5:].intersection(now.index)
    a, b = (num(old[days[-1]]), num(now.Close[days[-1]])) if len(days) else (None, None)
    return (old.index[-1].date().isoformat(), a / b) if a and b and a > 0 and b > 0 else None


def _shares(ctx, st, ticker, tr: Trade | None = None, day=None) -> tuple:
    """(factor, late). The factor puts a stock's candles on the share basis of the stored statements: 1 unless a split
    or bonus fell between the day they were stored and the last candle. The app's list of share actions was read in
    August 2026. A later one after the buy shows in the fill, which no longer fits its candle (core.on_basis). `late` is
    what neither the list nor the fill explains of the way the candles were restated since the app's July 2026 copy:
    the ratio of a split or bonus after August 2026 and before the buy; 1.0 = none; None = the copy cannot tell."""
    acts, last = _acts(st, ticker), ctx.bars[ticker].index[-1].date().isoformat()
    prod = lambda a, b: math.prod(r for d, r, _ in acts if a < d <= b)                                       # noqa: E731
    moved = tr.raw_px / tr.px if tr is not None and tr.px else 1.0
    unseen = moved / prod(tr.day.date().isoformat(), last) if abs(moved - 1) > .03 else 1.0                  # what the list does not explain
    unseen = 1.0 if abs(unseen - 1) < .03 else unseen
    was = _restated(ctx, st, ticker, tr.day if tr is not None else day)
    late = None if was is None else was[1] / (prod(was[0], last) * unseen)
    late = 1.0 if late is not None and abs(late - 1) < .03 else late
    return unseen * (late or 1.0) * prod(st.stored, last) / prod(last, st.stored), late


def _basis(ctx, st, ticker, tr: Trade | None = None, day=None) -> float:
    return _shares(ctx, st, ticker, tr, day)[0]


def _told(row: dict):
    """The day an ownership filing was known in the form the app holds: the later of the day it was submitted and the
    date in its link. A filing revised later keeps its first day and gets a new link; the first version is not held."""
    from trading import company_facts
    day, m = company_facts.day_of(row.get("submitted")), LINK_DAY.search(str(row.get("source") or ""))
    try:
        link = date(int(m[3]), int(m[2]), int(m[1])) if m else None
    except ValueError:
        link = None
    return max(day, link) if day and link else day


@contextmanager
def _filed_before(iso: str, late: set):
    """The app's two lists of the parts some companies are valued by (a conglomerate's segment profits, a holding
    company's stakes: trading/valuation/segments.py), cut to the rows filed with the exchange before the buy day.
    `late` gets the companies that lost a row: their valuation would rest on figures from after the buy. The lenders' own
    filed net worth (trading/valuation/filings.py) is cut the same way; without it the app itself uses the stored book value."""
    from trading.valuation import filings as FL, segments as SG
    read, lenders = SG._read, FL.rows

    def before(path):
        keep = []
        for r in read(path):
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(r.get("filed") or "")[:10]) and str(r["filed"])[:10] < iso:
                keep.append(r)
            else:
                late.add(SG._bare(r.get("symbol") or r.get("holdco")))
        return keep
    with _swap(SG, "_read", before), _swap(FL, "rows", lambda path=None: [r for r in lenders(path) if str(r.get("filed") or "9999")[:10] < iso]):
        yield


def _split_since(st, ticker, since, day: str) -> str:
    """Why per-share figures of the year to `since` cannot meet a price of `day`: a split or bonus after them, up to
    that day (the app's rule, row S29) or up to the day the statements were stored (they may be half restated)."""
    hit = [a for a in _acts(st, ticker) if str(since)[:10] < a[0] <= max(day, st.stored)] if since else []
    return f"{hit[-1][2]} on {hit[-1][0]}" if hit else ""


def _on(series, when, stale=None):
    """The value on or before `when` (web/valuation_chain_view.py price_at); None when it is over `stale` days older."""
    if series is None or not when:
        return None
    s = series[series.index <= pd.Timestamp(when)]
    return None if not len(s) or (stale is not None and (pd.Timestamp(when) - s.index[-1]).days > stale) else float(s.iloc[-1])


# ------------------------------------------------------------------ the valuation

def _frames(st, sym) -> dict:
    """A company's stored statements, read once a run: the app keeps 64 companies and opens the zip again for the next."""
    if sym not in st.frames:
        from trading import register_v4
        st.frames[sym] = register_v4.load_statements(sym)
    return st.frames[sym]


def _pubs(st, sym) -> list:
    """The days a company's yearly statements became known (trading/valuation/snapshot.py:533-546)."""
    if sym not in st.pubs:
        from trading.valuation import snapshot as S
        frames, lag = _frames(st, sym), timedelta(days=int(S.ASSUMED["publication_lag_days"]))
        ends = {str(c)[:10] for k in ("is", "bs", "cf") if k in frames for c in frames[k].columns}
        st.pubs[sym] = sorted(st.rd[sym].get(e) or (date.fromisoformat(e) + lag).isoformat() for e in ends)
    return st.pubs[sym]


def _same_side(check: dict, px) -> bool:
    """Does a price fall on the same side of the snapshot's dollar check (snapshot.py:649-655) as the price a kept row was read with?"""
    if check.get("implied_pe") is None:
        return (check.get("price") is None) == (px is None)
    return px is not None and (px * check["implied_pe"] / check["price"] > check["signature_pe"]) == check["signature"]


def _peers(ctx, st, day, iso) -> dict:
    """{method: rows} of the app's peer table for one buy day: each stored company's statements cut to the session
    before (the app's own table reads the newest, pipeline.py:1253), priced at that session's close. A company's row is
    read again only when another of its years has come out, or its price has crossed the snapshot's dollar check."""
    from trading.valuation import pipeline, snapshot as S
    if st.peer_day == (day, iso):
        return st.peers
    read, checks, seen = S.snapshot, {}, {}

    def price(t):                                       # the close of the session before, on the statements' share basis
        if t not in seen:
            if t not in st.basis:
                st.basis[t] = _basis(ctx, st, t, day=day) if t in ctx.bars else None
            b = ctx.cut(t, day, 1) if st.basis[t] else None
            seen[t] = float(b.Close.iloc[-1]) * st.basis[t] if b is not None and len(b) else None
        return seen[t]

    def snapshot(t, **kw):
        rec = read(t, asof=iso, result_dates=st.rd, **kw)
        checks[st.ca.bare(t)] = rec.get("currency_check") or {}
        return rec
    out = {s: bisect_right(_pubs(st, s), iso) for s in st.syms}                                              # yearly statements out by then
    late = [s for s in st.syms if s not in st.base or st.base[s][0] != out[s] or not _same_side(st.base[s][1], price(f"{s}.NS"))]
    if late:
        with _swap(pipeline, "statement_symbols", lambda: late), _swap(S, "snapshot", snapshot):
            rows = {r["ticker"][:-3]: r for r in pipeline.peer_base(price, st.sector_map, st.names)}
        st.base.update({s: (out[s], checks.get(s, {}), rows.get(s)) for s in late})
    base = [row for _n, _check, row in st.base.values() if row]
    st.peer_day, st.price, st.peers = (day, iso), price, pipeline.peer_rows_from_base(base, price, lambda t, since: _split_since(st, t, since, iso))
    return st.peers


def _medians(table: dict, method: str, exclude: str) -> dict:
    """web/valuation_chain_view.py:1046 peer_multiples: the middle multiple of the same-route companies."""
    rows = [r for r in table.get(method) or [] if r.get("ticker") != exclude and not r.get("left_out")]
    med = lambda k: statistics.median(xs) if (xs := [r[k] for r in rows if num(r.get(k)) and r[k] > 0]) else None          # noqa: E731
    return {"n": len(rows), "pe_median": med("pe"), "pb_median": med("pb"), "ev_ebitda_median": med("ev_ebitda"), "ev_sales_median": med("ev_sales")}


def _owned_by_institutions(sym, period_end, day: date) -> dict:
    """macro_feeds.inst_holding, from the filings told before the buy only."""
    from trading import company_facts, macro_feeds
    real = company_facts.quarters
    before = lambda r: (_told(r) or date.max) < day                                                           # noqa: E731
    with _swap(company_facts, "quarters", lambda s, ask=True, fit=None: real(s, ask=ask, fit=lambda r: before(r) and (fit is None or fit(r)))):
        got = macro_feeds.inst_holding(sym, period_end)
    return {"inst_holding_start": got[0], "inst_holding_end": got[1]} if got else {}


def _macro(ctx, st, tr, w):
    """The market inputs of the app's P/E bridge (web/valuation_chain_view.py:1334), as they stood on the session before."""
    from trading import macro_feeds, valuation_context as vc
    from trading.valuation import snapshot as S

    def fx(d):
        got = S.usdinr_at(d) if d else None
        return got[0] if got and (date.fromisoformat(d) - date.fromisoformat(got[1])).days <= FRESH else None

    def read(snap):
        end, nifty, vix = snap.get("period_end"), ctx.cut("^NSEI", tr.day).Close, ctx.vix_before(tr.day)
        repo = lambda d: (macro_feeds.at("rbi_repo", d) or (None,))[0] if d else None                         # noqa: E731
        return {"sensex_start": _on(st.sensex, end, FRESH), "sensex_end": _on(st.sensex, w.iso, FRESH), "nifty_start": _on(nifty, end, FRESH),
                "nifty_end": _on(nifty, w.iso, FRESH), "vix": float(vix.iloc[-1]) if vix is not None and len(vix) else None,
                "rf_pct": _on(st.bond, w.iso, YIELD_OLD), "beta": vc.beta(w.close, nifty).get("beta"), "price_now": w.px, "period_end": end,
                "usdinr_now": fx(w.iso), "usdinr_base": fx(end), "repo_start_pct": repo(end), "repo_end_pct": repo(w.iso),
                **(_owned_by_institutions(w.sym, end, tr.day.date()) if end else {})}
    return read


def _too_old(st, rec, iso: str) -> str:
    """The input this company's valuation rests on and the pack's file no longer holds for that day, in words; "" = none."""
    from trading.valuation import snapshot as S
    route = rec.get("route") or {}
    if route.get("family") == "book" and _on(st.bond, iso, YIELD_OLD) is None:
        return STALE_IN["book"]
    if str(route.get("sector") or "").startswith("IT services"):       # the app's own test (pipeline.py: the rupee step of the P/E bridge)
        got = S.usdinr_at(iso)
        if not got or (date.fromisoformat(iso) - date.fromisoformat(got[1])).days > FRESH:
            return STALE_IN["it"]
    return ""


def _valuation(ctx, st, tr, w) -> dict:
    """The record MARS builds each evening for the next day's buys (web/valuation_exit_feed.py record_from_row, the
    tested rule of web/valuation_chain_view.py row_for), then the engine's own steps for a new buy (engine.py:3065)."""
    from trading import valuation_exit as VE
    from trading.valuation import pipeline
    out = {"C.val_target": False, "C.val_why": _why("intraday")} if tr.seg == "intraday" else {}
    if not w.has:
        return out or {"C.val_target": False, "C.val_why": _why("no_statements")}
    if w.px is None:
        return out
    table, late = _peers(ctx, st, tr.day, w.iso), set()
    with _filed_before(tr.day.date().isoformat(), late):
        rec = pipeline.evaluate(tr.ticker, price=w.px, price_date=w.iso, asof=w.iso, sector_map=st.sector_map, company_name=st.names.get(tr.ticker, ""),
                                price_at=lambda when: _on(w.close, when), peers=lambda method, exclude: _medians(table, method, exclude),
                                macro=_macro(ctx, st, tr, w), peer_rows=table, price_of=st.price, e101_it_rupee=True,
                                left_out=lambda t, since: _split_since(st, t, since, w.iso), result_dates={w.sym: st.rd[w.sym]})
    if w.sym in late:                                   # without them the app falls back to a one-method value MARS never showed
        ctx.say("Company figures: a company valued by its parts (a conglomerate's segments, a holding company's stakes) is valued from figures "
                "filed with the exchange; a buy made before that filing has no valuation here")
        return out
    rng, year = rec["range"], rec["snapshot"]["period_end"]
    if not year:                                        # no statement of the company was out by then: MARS read older ones we do not hold
        return out
    record = {"ticker": tr.ticker, "asof": w.iso, "verdict": rec["verdict"]["verdict"], "range_status": rng.get("status") or "", "base_target": num(rng.get("base")),
              "low": num(rng.get("low")), "high": num(rng.get("high")), "family": rng.get("family") or "", "method": rec["route"].get("method") or "",
              "statement_period_end": year[:10], "drafted": False}
    today, doubt = tr.day.date(), _split_since(st, tr.ticker, year, w.iso) or w.late
    old = _too_old(st, rec, w.iso)
    if old:                                             # MARS read this input live; ours ended before the buy
        ctx.say("Company figures: the 10-year yield of the pack ends on 8 June 2026 and the rupee rate on 13 August 2026. For later buys the valuation of a "
                "company valued on its book (banks, lenders, general insurers, power companies) and of an IT company is left empty; the other companies do not use them")
        return out
    if not doubt:                                       # a range MARS calls insufficient has no base worth a comparison
        judged = record["verdict"] != "insufficient" and record["base_target"]
        out |= {"C.val": record["verdict"], "C.val_gap": (w.px / record["base_target"] - 1) * 100 if judged else None}
    if tr.seg == "intraday":
        return out
    segs = [s for s in ctx.segs_for(tr) if s != "intraday"]                                                  # a buy with no segment on file may be of any
    target, said = VE.target_from_record(record, w.fill, today, enabled=any(bool(ctx.cfg(s).valuation_exit_enabled) for s in segs))
    if target is not None or doubt:
        keep = st.ca._SHARE_LOG                         # the live list only moves forward; a replay also goes back
        try:
            st.ca._SHARE_LOG = {}
            st.ca.set_share_log({"schema": 1, "day": today.isoformat(), "from": "2010-01-01", "rows": [
                {"symbol": w.sym, "ex_date": d, "ratio": r, "kind": "", "subject": words} for d, r, words in _acts(st, tr.ticker)]})
            said = VE.share_basis(record, tr.ticker, today) or said
        finally:
            st.ca._SHARE_LOG = keep
        if w.late:                                      # it came after every stored year end and before the buy: MARS's live list refuses the target
            said = {"reason": "share_action_after_statements"}
    why = said.get("reason") or ""
    if doubt and why != "share_action_after_statements":            # the split came after the buy: MARS judged on figures we no longer have
        ctx.say("Company figures: a split or bonus fell between a company's year end and the day its statements were stored; the valuation of such buys is left empty")
        return out
    if why == "judged" and not tr.seg:                  # yes in four segments, no in Intraday: a "no" holds in all five
        ctx.say("Company figures: where a buy's segment is not on file and the valuation target would be yes, the answer is left empty: an Intraday buy gets none")
        return out | {"C.val_target": None, "C.val_why": UNNAMED}
    return out | {"C.val_target": why == "judged", "C.val_why": _why(why)}


# ------------------------------------------------------------------ the other blocks

def _statements(ctx, st, tr, w) -> dict:
    from trading.valuation import snapshot as S, terms as T
    out = {"C.has": w.has}
    if not w.has:
        return out
    snap = S.snapshot(w.sym, asof=w.iso, price=w.px, result_dates={w.sym: st.rd[w.sym]})
    if not snap.get("period_end"):
        return out
    got, doubt = T.compute_all(snap, w.px, {}), _split_since(st, tr.ticker, snap["period_end"], w.iso) or w.late
    if doubt:
        ctx.say("Company figures: after a split or bonus the stored yearly figures may be half restated; price-a-share readings of such buys are left empty")
    for k, _name, term, a_share, pct, _good, _rule in TERMS:
        v = None if a_share and doubt else num(got[term])
        out["C." + k] = v * 100 if pct and v is not None else v
    growth, graham = num(T.growth(T._f(snap, "net_income"), T._prev(snap, "net_income"))), num(got["Graham number"])
    return out | {"C.year_end": f"{date.fromisoformat(snap['period_end']):%d %b %Y}", "C.g_profit": None if growth is None else growth * 100,
                  "C.graham": w.px / graham if graham and w.px and not doubt else None}


def _rules(ctx, st, tr, w) -> dict:
    """The study's own flags for one buy: 1 keeps it, 0 refuses it, empty = not known."""
    if w.close is None or st.study is None:
        return {}
    got = st.study.flag(pd.DataFrame({"ticker": [tr.ticker], "day": [w.day]}), {tr.ticker: w.close}, st.count).iloc[0]
    yes = lambda k: None if pd.isna(got[k]) else bool(got[k])                                                 # noqa: E731
    paid = bool(st.study.SH.load_corporate_actions(tr.ticker))                                               # no line at all: renamed or newly listed, not "paid nothing"
    if not paid:
        ctx.say("Company figures: a stock with no line in the app's list of dividends (a renamed or newly listed company) has no answer to the dividend rule")
    return {"C.r_pe": yes("E_C01"), "C.r_z": yes("E_C03"), "C.r_div": yes("E_C05") if paid else None, "C.r_free": num(got["free"])}


def _owners(ctx, st, tr, w) -> dict:
    """Ownership as filed before the buy. The stored quarters start in March 2026; NSE's older list holds the promoters only."""
    from trading import company_facts
    rows = company_facts.quarters(tr.ticker, fit=lambda r: (_told(r) or date.max) < tr.day.date())
    old = [float(100 - free) for told, free in st.study.outside(tr.ticker) if told < tr.day] if st.study else []
    row = rows[0] if rows else {}
    pledged, promoters = str(row.get("promoter_pledged") or "").lower(), num(row.get("promoter_pct"))
    if w.iso > "2026-10-15" and (row or old):
        ctx.say("Company figures: the newest ownership and quarterly profit in the pack are those of June 2026. For buys after mid-October 2026 MARS may "
                "already have had September's, so these readings can be a quarter old")
    return {"C.own_prom": old[-1] if promoters is None and old else promoters, "C.own_fii": num(row.get("fii_pct")), "C.own_dii": num(row.get("dii_pct")),
            "C.own_pledge": pledged == "true" if pledged in ("true", "false") else None}


def _iv_rank(now: float, past: list):
    """web/option_card.py:43-46 rank: the share of the past year's readings below today's, in percent."""
    past = [v for v in past if v is not None][-IV_YEAR:]
    return 100 * sum(v < now for v in past) / len(past) if len(past) >= IV_NEED else None


def _options(ctx, st, tr, w) -> dict:
    """The implied volatility of NSE's last evening file before the buy, against the days before it (web/option_card.py view)."""
    past = sorted((d, v) for d, v in st.iv.get(w.sym, {}).items() if d < tr.day.date().isoformat())
    if not past or (tr.day.date() - date.fromisoformat(past[-1][0])).days > IV_OLD:
        return {}
    return {"C.iv": past[-1][1] * 100, "C.iv_rank": _iv_rank(past[-1][1], [v for _d, v in past[:-1]])}


def compute(ctx: Ctx, tr: Trade) -> dict:
    from trading.valuation import snapshot as S
    out, st = dict.fromkeys(f.id for f in FORMULAS), ctx.extra.get("company")
    if st is None:
        try:
            st = prepare(ctx)
        except Exception as e:                                                                               # noqa: BLE001
            st = ctx.extra["company"] = False
            ctx.say(f"Company figures: nothing could be read ({type(e).__name__}: {e})")
    if not st:
        return out
    bars = ctx.cut(tr.ticker, tr.day)
    w = SimpleNamespace(sym=tr.ticker.rsplit(".", 1)[0], day=None, iso=(tr.day.date() - timedelta(days=1)).isoformat(), close=None, px=None, fill=None, late="")
    w.has = w.sym in st.syms
    if bars is not None and len(bars):
        try:
            k, late = _shares(ctx, st, tr.ticker, tr)
        except Exception as e:                                                                               # noqa: BLE001
            ctx.say(f"Company figures: the share basis of some stocks could not be read, their readings are empty ({type(e).__name__}: {e})")
            return out
        if late is None and tr.day.date().isoformat() > st.stored:
            ctx.say("Company figures: a split or bonus after August 2026 is seen from the prices, the app's July 2026 copy against the candles in use; "
                    "for a stock outside that copy it cannot be seen, and its price-a-share readings would be off by the split's ratio")
        elif late not in (None, 1.0):
            w.late = LATE_SPLIT
            ctx.say("Company figures: the candles of some stocks were restated since July 2026 by a ratio that neither the app's list of splits nor the "
                    "fill of the buy explains (a split or bonus after August 2026, before the buy); their price-a-share readings are left empty")
        w.day, w.close, w.fill = bars.index[-1], bars.Close * k, (tr.px or tr.raw_px) * k
        w.iso, w.px = w.day.date().isoformat(), float(w.close.iloc[-1])
    read = S.snapshot                                   # every reader of statements below gets them from the run's own copy
    with _swap(S, "snapshot", lambda t, **kw: read(t, **{"statements": _frames(st, st.ca.bare(t)), **kw})):
        for what, block in (("the statements", _statements), ("the valuation", _valuation), ("the study's rules", _rules), ("the ownership", _owners),
                            ("the option volatility", _options)):
            try:
                out |= block(ctx, st, tr, w)
            except Exception as e:                                                                           # noqa: BLE001
                ctx.say(f"Company figures: {what} could not be read for some buys ({type(e).__name__}: {e})")
    return out
