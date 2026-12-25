"""Row S9 / NEW-57 (owner, 2 Dec 2026: "yes add holiday list"): NSE's 2027
trading holidays, from its circular NSE/CMTR/78111 of 22 Dec 2026.

Without them, from 1 Jan 2027 no holding could be sold on the public one-minute
prices before the owner's daily login, the Intraday scan and the two sector /
index alarms stood still, and the app took nine NSE holidays for open days.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from trading import calendars, intraday_bars as ib, nse_holidays, quote_evidence as qe

ROOT = Path(__file__).resolve().parents[2]
CIRCULAR = (Path(__file__).parent / "fixtures/nse_cmtr78111_holidays_2027.txt").read_text()
CLOSED = ["2027-01-26", "2027-03-10", "2027-03-22", "2027-03-26", "2027-04-14",
          "2027-04-15", "2027-04-19", "2027-05-17", "2027-06-16", "2027-10-29"]
# NSE Clearing NCL/CMPT/78129: no settlement on these four, trading as usual.
BANK_HOLIDAYS_ONLY = ["2027-02-19", "2027-04-01", "2027-04-07", "2027-05-20"]


def _days(first: date, last: date):
    while first <= last:
        yield first
        first += timedelta(days=1)


def _untouched(name: str):
    """The file as it stands on disk, without the package's own additions."""
    src = (ROOT / f"trading/{name}.py").read_text().replace("from .calendars", "from trading.calendars")
    spec = importlib.util.spec_from_loader(f"_untouched_{name}", loader=None)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod.__name__] = mod                          # its dataclass looks the module up
    try:
        exec(compile(src, name, "exec"), mod.__dict__)
    finally:
        del sys.modules[mod.__name__]
    return mod


def test_the_list_is_nse_s_circular_day_by_day():
    rows = re.findall(r"^\s+\d+\s+([A-Z][a-z]+) (\d{2}), ?(\d{4})\s+([A-Z][a-z]+day)\s+(.+?)\*?\s*$",
                      CIRCULAR, re.M)
    printed = {}
    for month, day, year, weekday, name in rows:
        d = datetime.strptime(f"{month} {day} {year}", "%B %d %Y").date()
        assert d.strftime("%A") == weekday, d                # NSE's own cross-check
        printed[d] = " ".join(name.split())
    assert len(rows) == len(printed) == 19
    held = nse_holidays.EQUITY_HOLIDAYS[2027]
    assert held["days"] == printed
    assert held["circular"] in CIRCULAR and f"{held['dated']:%B %d, %Y}" in CIRCULAR


def test_every_weekday_of_2027_is_open_but_the_ten_holidays():
    shut = [d.isoformat() for d in _days(date(2027, 1, 1), date(2027, 12, 31))
            if d.weekday() < 5 and not calendars.is_trading_day(d)]
    assert shut == CLOSED
    assert not any(calendars.is_trading_day(d) for d in _days(date(2027, 1, 1), date(2027, 12, 31))
                   if d.weekday() >= 5)


@pytest.mark.parametrize("day", BANK_HOLIDAYS_ONLY + ["2027-01-01"])
def test_a_bank_holiday_or_new_year_s_day_is_still_a_trading_day(day):
    assert calendars.is_trading_day(date.fromisoformat(day))


def test_no_other_year_changes_and_nothing_is_there_twice():
    """2026 and before, which the frozen studies replay, and 2028 on."""
    frozen = _untouched("calendars")
    for d in _days(date(2010, 1, 1), date(2030, 12, 31)):
        if d.year != 2027:
            assert calendars.is_trading_day(d) == frozen.is_trading_day(d), d
    before = list(calendars.NSE_FIXED_HOLIDAYS)
    assert len(before) == len(set(before))
    nse_holidays.install()
    assert calendars.NSE_FIXED_HOLIDAYS == before
    assert ib.VERIFIED_CALENDAR_YEARS == {2026, 2027} == _untouched("intraday_bars").VERIFIED_CALENDAR_YEARS | {2027}


def test_the_two_files_the_frozen_studies_fingerprint_are_untouched():
    seal = json.loads((ROOT / "research/sizing_2026_11_16/selection.json").read_text())["hashes"]
    for name in ("trading/calendars.py", "trading/intraday_bars.py"):
        assert hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == seal[f"repo:{name}"]


@pytest.mark.parametrize("ask", [
    "from trading.calendars import is_trading_day as t; from datetime import date; print(t(date(2027, 3, 10)))",
    "import trading.intraday_bars as b; print(2027 not in b.VERIFIED_CALENDAR_YEARS)",
    "from trading.market_context import daily_grid as g; from datetime import datetime as d; print(len(g(d(2027, 3, 11, 12), 21)) != 21)",
    "import web.nse_files; from trading import calendars as c; from datetime import date; print(c.is_trading_day(date(2027, 10, 29)))"])
def test_whichever_module_is_loaded_first_knows_the_list(ask):
    out = subprocess.run([sys.executable, "-c", ask], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert out.stdout.strip() == "False", out.stderr[-600:]


@pytest.mark.parametrize("start,now,reason", [
    ("2027-01-01T09:20", "2027-01-01T09:21:20", None),                        # the first session of the year
    ("2027-03-11T10:00", "2027-03-11T10:01:20", None),
    ("2027-03-10T10:00", "2027-03-10T10:01:20", "non_trading_session"),       # Id-Ul-Fitr
    ("2026-12-31T15:29", "2027-01-01T09:15:30", "previous_session"),          # last year's last price
    ("2027-01-01T09:20", "2027-01-01T09:23:01", "stale_bar"),
    ("2028-01-03T10:00", "2028-01-03T10:01:20", "session_calendar_unverified")])
def test_a_one_minute_price_of_2027_can_be_traded_on_a_session_day_only(start, now, reason, monkeypatch):
    clock = datetime.fromisoformat(now + "+05:30")
    assert ib.bar_status(start + ":00+05:30", 1, clock) == reason
    batch = qe.QuoteBatch({"X.NS": 90.0})
    batch.evidence["X.NS"] = qe.make(90.0, "upstox_1min_delayed", provider_at=start + ":00+05:30",
                                     interval="1m", timestamp_kind="bar_start")
    assert qe.observation(batch, "X.NS", clock)["execution_eligible"] is (reason is None)


def test_the_five_session_window_runs_over_new_year_and_over_a_holiday():
    ist = lambda s: datetime.fromisoformat(s + "+05:30")      # noqa: E731
    assert [d.isoformat() for d in ib.session_days(ist("2027-01-04T10:00:00"))] == [
        "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01", "2027-01-04"]
    assert [d.isoformat() for d in ib.session_days(ist("2027-04-20T10:00:00"))] == [
        "2027-04-09", "2027-04-12", "2027-04-13", "2027-04-16", "2027-04-20"]


def _refresh_at(tmp_path, monkeypatch, utc: str, bar: str | None):
    """One holding 10% under its buy price and the real exit check, on a public
    one-minute price (no login) or, with no bar, on Upstox's own last price."""
    from freezegun import freeze_time
    from trading.config import Config
    from trading.engine import TradingEngine
    from trading.paper import PaperPosition, Portfolio
    monkeypatch.delenv("SB_IGNORE_MARKET_HOURS", raising=False)      # the real clock rule
    with freeze_time(utc):
        cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum")
        cfg.apply_mode_preset()
        e = TradingEngine(cfg, Portfolio.fresh(cfg))
        idx = pd.bdate_range(end=pd.Timestamp(utc).normalize() - pd.Timedelta(days=1), periods=300)
        close = 100 * np.cumprod(1 + np.random.default_rng(3).normal(0, 0.004, 300))
        frame = pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99, "Close": close,
                              "Volume": np.full(300, 5e6)}, index=idx)
        last, entry = float(close[-1]), float(close[-1]) / 0.90

        def quotes(tickers, upstox_client=None):
            b = qe.QuoteBatch({t: last for t in tickers if t == "DOWN.NS"})
            for t in b:
                b.evidence[t] = (qe.make(last, "upstox_1min_delayed", provider_at=bar, interval="1m",
                                         timestamp_kind="bar_start") if bar else
                                 qe.make(last, "upstox", datetime.fromisoformat(utc)))
            return b
        monkeypatch.setattr("trading.engine.routed_fetch_quotes", quotes)
        monkeypatch.setattr("trading.engine.fetch_daily", lambda t, period="6mo": {
            x: frame.copy() for x in ([t] if isinstance(t, str) else t)})
        e.portfolio.positions["DOWN.NS"] = PaperPosition(
            ticker="DOWN.NS", qty=100, entry_price=entry, entry_date=datetime(2026, 12, 14),
            sector="Test", peak_price=entry, entry_score=70.0, reasoning="fixture",
            mode="nifty200_momentum", stop_price=entry * 0.95, target_price=entry * 1.20)
        e.portfolio.cash -= 100 * entry
        e.refresh()
        return e.portfolio


def test_on_the_first_session_of_2027_a_stop_is_sold_before_the_login(tmp_path, monkeypatch):
    p = _refresh_at(tmp_path, monkeypatch, "2027-01-01 04:31:20", "2027-01-01T10:00:00+05:30")
    assert [t.reason for t in p.trades] == ["STOP_LOSS"] and "DOWN.NS" not in p.positions
    assert p.trades[-1].trade_evidence["exit"]["quote"]["source"] == "upstox_1min_delayed"


@pytest.mark.parametrize("day,sold", [("2027-03-09", True), ("2027-03-10", False), ("2027-03-11", True)])
def test_logged_in_on_a_holiday_yesterday_s_price_sells_nothing(day, sold, tmp_path, monkeypatch):
    """After a login Upstox answers on a closed day too, with its last trade and
    no time on it: only the calendar can stop that sale."""
    p = _refresh_at(tmp_path, monkeypatch, day + " 04:31:20", None)
    assert bool(p.trades) is sold and ("DOWN.NS" in p.positions) is not sold


def test_the_monthly_expiry_moves_off_a_2027_holiday():
    assert calendars.fno_monthly_expiry(2027, 1) == date(2027, 1, 25)          # 26 Jan is a Tuesday


def test_mars_den_names_both_checked_years():
    from web import state
    from web.routes.den_routes import _entry_rules_block
    assert _entry_rules_block(state.cfg(), state.portfolio())["intraday"]["years"] == [2026, 2027]


def test_a_decision_page_does_not_call_a_2027_session_calendar_2026():
    from web.routes.evidence_routes import _text
    _, info = ib.validate(None, datetime.fromisoformat("2027-01-04T10:30:00+05:30"), min_bars=2)
    assert info["calendar_status"] == "verified_regular_sessions_2026"         # as stored: the file may not change
    assert "calendar status: verified NSE sessions;" in _text(info) + ";" and "2026" not in _text(info)
