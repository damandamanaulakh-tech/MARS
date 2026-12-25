"""The frame every family of formulas plugs into: the trades, the prices, the settings, the list of formulas.

A buy made during a session could know only the bars of the sessions before it, so every reading is
taken on bars strictly before the buy day (Ctx.cut). Nothing here trades or calls the app."""
from __future__ import annotations

import sys
import types
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

SEGMENTS = ("nifty200_momentum", "intraday", "short", "swing", "positional")
LABELS = {"nifty200_momentum": "Momentum", "intraday": "Intraday", "short": "Short", "swing": "Swing", "positional": "Positional",
          "ocean": "Ocean", "": "not on file"}
# the order a buy goes through in MARS, then the families that only read
STAGES = ("Market state", "Score", "Timing and volume", "Checks before a buy", "Size", "Stop and target", "Sale rules", "Danger alarms",
          "Triggers", "Candles", "Company figures", "Other apps' rules", "Other readings", "What MARS recorded")
ROLES = ("refuses a buy", "sizes a buy", "sets a level", "sells", "shown only", "tested, not used", "not in MARS")
RATIOS = (1 / 10, 1 / 5, 1 / 4, 1 / 3, 1 / 2, 2 / 3, 3 / 4, 4 / 5, 5 / 6, 10 / 11, 2, 5, 10)


MISSING: set = set()        # files of the app's folder a formula asked for and the pack does not hold
OPENED: set = set()         # files of the app's folder that were read (the pack builder asks for this)


def _watch(root):
    """Note every file of the app's folder that is asked for: a formula that lacks its file must not pass unseen."""
    import os
    base = str(root) + os.sep

    def hook(event, args):
        if event != "open" or not isinstance(args[0], str):
            return
        path = os.path.normpath(os.path.abspath(args[0]))            # the app writes trading/../data/x: the same file as data/x
        if path.startswith(base) and "__pycache__" not in path:
            (OPENED if os.path.exists(path) else MISSING).add(path[len(base):])
    sys.addaudithook(hook)


def boot():
    """Call before the first `import trading`: no Yahoo and no news feed can be reached, so the app's
    functions read prices only; what they cannot know is said as missing, not guessed."""
    for name in ("yfinance", "feedparser"):
        sys.modules[name] = types.ModuleType(name)
    try:
        import httpx  # noqa: F401
    except ImportError:                                     # the app's feed modules import it at the top
        sys.modules["httpx"] = types.ModuleType("httpx")
    from trading import data
    from trading.signals import policy
    data.set_backtest_mode(True)                            # this thread only: every reading is made in the main thread
    policy.active_sector_boosts = lambda *a, **k: {}        # a live government feed with no history
    if not OPENED and not MISSING:
        _watch(root())
    return root()


def root() -> Path:
    """The folder that holds trading/, data/ and research/."""
    import trading
    return Path(trading.__file__).resolve().parents[1]


@dataclass(frozen=True)
class F:
    """One formula or reading of the web."""
    id: str                 # short and stable: "M.score", "T.T12W_0079", "E14"
    name: str               # plain words
    stage: str              # one of STAGES
    kind: str               # "yesno" (True = the rule says yes) | "number" | "label"
    role: str               # one of ROLES: what MARS does with it today
    where: str = "all"      # segments it applies to in MARS: "all", "Momentum", "Ocean", "Short, Swing" ...
    rule: str = ""          # MARS's pass mark in words; "" when it has none
    good: str = ""          # the side that is meant to be the better one: "yes" | "no" | "high" | "low" | ""
    record: str = ""        # what a longer test said about it, in plain words; "" when never tested
    source: str = ""        # the app's function, module.name
    exact: str = "exact"    # "exact" | "approx: why" | "today's rule: since when"
    after: bool = False     # True = it uses prices from the buy day on (a result or a path), so it is no reading before the buy
    pair: str = ""          # a "label" of a replay: the id of that replay's own result, shown beside each answer

    def __post_init__(self):
        assert self.stage in STAGES and self.kind in ("yesno", "number", "label") and self.role in ROLES, self.id


@dataclass
class Trade:
    """One buy of the Trades file (its part sales added up)."""
    key: str                # ticker|entry time
    ticker: str             # "TCS.NS"
    seg: str                # segment on file or told by the trade's own text; "" = not on file
    when: pd.Timestamp      # the buy, Indian time
    day: pd.Timestamp       # its date
    raw_px: float           # the fill as booked
    px: float | None        # the fill on the basis of today's candles (a split since moves it); None = fits no candle
    qty: float
    ticket: float           # rupees paid
    out: pd.Timestamp       # the last sale, Indian time
    out_px: float           # last sale price as booked
    net: float              # rupees after charges, all parts
    actual: float           # net / ticket
    reason: str             # the last sale's reason
    reasons: tuple          # every part's reason
    entry_score: float | None
    tags: str = ""
    reasoning: str = ""
    record: dict = field(default_factory=dict)     # what MARS stored at the buy and the sale, when the fuller file gave it
    not_mom: bool = False   # no segment on file, but surely not a Momentum buy: its text or MARS's own word says so

    @property
    def held(self) -> int:
        return int((self.out.normalize() - self.day).days)


class Ctx:
    """Prices, settings and trades for one run."""

    def __init__(self, bars: dict, nifty: pd.DataFrame, vix: pd.Series | None, trades: list, settings: dict | None = None,
                 panel: tuple = (), extra: dict | None = None):
        self.bars = bars                    # {ticker: Open High Low Close Volume, ascending tz-naive days}
        self.nifty = nifty                  # the same for Nifty 50 (Volume 0)
        self.vix = vix                      # India VIX closes, or None
        self.trades = trades                # [Trade], oldest buy first
        self.settings = settings or {}      # the owner's stored settings, when the fuller file gave them
        self.panel = tuple(panel)           # the 191 stocks the market gauges were measured on
        self.extra = extra or {}            # anything else a family loaded once (delivery, files ...)
        self.notes: list = []               # things the owner must be told
        self._cfg: dict = {}
        self._pool: tuple = (None, None)

    def say(self, text: str):
        if text not in self.notes:
            self.notes.append(text)

    def cut(self, ticker: str, day, tail: int = 0):
        """The stock's bars of the sessions before `day` (the last `tail` of them), or None."""
        df = self.nifty if ticker == "^NSEI" else self.bars.get(ticker)
        if df is None:
            return None
        i = int(df.index.searchsorted(pd.Timestamp(day), side="left"))
        return df.iloc[max(0, i - tail) if tail else 0:i]

    def after(self, ticker: str, day):
        """Bars from `day` on: for what happened next, never for a buy-day reading."""
        df = self.bars.get(ticker)
        return None if df is None else df.iloc[int(df.index.searchsorted(pd.Timestamp(day), side="left")):]

    def vix_before(self, day):
        return None if self.vix is None else self.vix.iloc[:int(self.vix.index.searchsorted(pd.Timestamp(day), side="left"))]

    def pool(self, day, tail: int = 420) -> dict:
        """Every stock with prices, cut to before `day`: the stand-in for that day's scan list (sector
        parts, hot sectors and ranks need the other stocks). Kept for one day at a time."""
        if self._pool[0] != (pd.Timestamp(day), tail):
            got = {t: self.cut(t, day, tail) for t in self.bars}
            self._pool = ((pd.Timestamp(day), tail), {t: d for t, d in got.items() if d is not None and len(d) >= 30})
        return self._pool[1]

    def cfg(self, seg: str):
        """The app's settings for one segment: its preset, then the owner's stored changes when known."""
        seg = seg if seg in SEGMENTS else "nifty200_momentum"
        if seg not in self._cfg:
            from trading.config import Config
            c = Config()
            for k, v in self.settings.items():
                if k in c.__dataclass_fields__ and k != "mode":
                    setattr(c, k, tuple(v) if isinstance(getattr(c, k), tuple) and isinstance(v, list) else v)
            c.mode = seg
            c.apply_mode_preset()
            for k, v in ((self.settings.get("_segments") or {}).get(seg) or {}).items():      # the app's own numbers for this segment
                if k in c.__dataclass_fields__ and v is not None:
                    setattr(c, k, v)
            c.disable_exits = False
            self._cfg[seg] = c
        return self._cfg[seg]

    def segs_for(self, tr: Trade) -> tuple:
        """The segments a segment-bound formula is read under for this trade: its own, or every one it may be when not on file."""
        if tr.seg in SEGMENTS:
            return (tr.seg,)
        return ("nifty200_momentum",) if tr.seg == "ocean" else SEGMENTS[1:] if tr.not_mom else SEGMENTS


def on_basis(px: float, lo: float, hi: float, close: float):
    """A booked price on the basis of a candle that Upstox restated after a split; None when it fits none.
    As booked it may lie 3% outside the day's range (a fill is not a candle); moved by a ratio it must lie inside."""
    if .97 * lo <= px <= 1.03 * hi:
        return px
    near = px * min(RATIOS, key=lambda r: abs(close / px / r - 1))
    return near if lo <= near <= hi else None


def fii_rows() -> list:
    """Foreign investors' daily net buying, newest day first, as the app lays its sources over each other (flows.get_flows):
    NSE's own evening figure where the app's files hold it, else the depository's figure, published later."""
    from trading.signals import flows
    by_day = {f.trade_date: f for f in flows.fetch_flows_from_csv(str(root() / "data" / "fii_dii_cash.csv")) or []}
    try:
        nse = pd.read_csv(root() / "data" / "fii_dii_net_recent.csv")
        for r in nse.itertuples():
            if num(r.fii_net_cr) is not None:
                day = pd.Timestamp(r.date).date()
                nan = float("nan")
                by_day[day] = flows.FlowReading(day, nan, nan, float(r.fii_net_cr), None, None, num(r.dii_net_cr))
    except OSError:                                         # the file is not in the pack: core.MISSING tells of it
        pass
    return sorted(by_day.values(), key=lambda f: f.trade_date, reverse=True)


FII_TEXT = ("approx: NSE's own evening figure from 29 June to 7 August 2026; before that the depository's figure, published later, stands in for it "
            "(the flow score differed by 15 points on average, by up to 38, on the days both are held); nothing after 7 August 2026")


def panel_names() -> tuple:
    """The 191 stocks the app's market gauges were measured on."""
    from trading import breadth
    return tuple(sorted(breadth.study_panel()))


def num(x):
    """A float, or None for anything that is not a finite number."""
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if np.isfinite(x) else None
