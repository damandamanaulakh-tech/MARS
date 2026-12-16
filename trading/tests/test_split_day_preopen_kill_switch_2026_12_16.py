"""Row S23 (EXR-06, exit-rule audit U4; owner "OK": do not judge a holding on a
price taken while its split/bonus is due but not applied).

Reproduced on eaa8f37 through the real exit pass: on a held stock's 1:2 bonus
ex-date, a refresh at 09:10 IST (an owner Refresh tap, the login catch-up, a
boot) read Upstox's pre-open price - already on the new basis - against the
old quantity (the adjuster applies at the open, and a ratio the price cannot
decide has no record before it). The book read a fake loss, the daily kill
switch latched, and the 09:30 check sold EVERY quoted holding as KILL_SWITCH.
A 1:1 bonus was already safe (row S20 settles a decisive ratio on that quote).
"""
from __future__ import annotations

from datetime import datetime

import pandas as pd
import pytest

import trading.engine as E
from trading import corporate_actions as ca
from trading import portfolio_marks as pm
from trading import quote_evidence as qe
from trading.config import Config
from trading.engine import TradingEngine
from trading.paper import PaperPosition, Portfolio

EX = "2026-12-15"
KEY = "BLSE|" + EX
PRE_OPEN = datetime(2026, 12, 15, 3, 40)     # 09:10 IST on the ex-date
OPEN = datetime(2026, 12, 15, 4, 0)          # 09:30 IST


def _pos(ticker, qty, px, entry_date=datetime(2026, 12, 1, 4, 0)):
    p = PaperPosition(ticker=ticker, qty=qty, entry_price=px, entry_date=entry_date, sector="IT",
                      peak_price=px, entry_score=70.0, reasoning="fixture", stop_price=px * 0.8,
                      target_price=px * 1.5, mode="nifty200_momentum")
    p.session_marks = {"2026-12-14": px}
    # yesterday's mark, as every live holding carries one (without it the
    # kill switch is never judged - "marks incomplete")
    pm.remember(p, px, "quote", datetime(2026, 12, 14, 9, 50))
    return p


def _subject(ratio):
    return {2.0: "Bonus 1:1", 1.5: "Bonus 1:2", 4.0 / 3.0: "Bonus 1:3", 1.25: "Bonus 1:4"}[ratio]


@pytest.fixture()
def book(tmp_path, monkeypatch):
    monkeypatch.delenv("SB_IGNORE_MARKET_HOURS", raising=False)
    cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum")
    cfg.apply_mode_preset()
    p = Portfolio.fresh(cfg)
    p.cash = 2_000_000.0
    p.positions = {"BLSE.NS": _pos("BLSE.NS", 1000, 1000.0), "OTH.NS": _pos("OTH.NS", 1000, 500.0)}
    p.equity_history = [("2026-12-14T10:00:00", 3_500_000.0)]
    p.dd_peak_equity = 3_500_000.0
    p.risk_day, p.risk_day_equity = "2026-12-14", 3_500_000.0
    eng = TradingEngine(cfg, p)
    idx = pd.bdate_range(end="2026-12-14", periods=520)
    frame = pd.DataFrame({"Open": 1000.0, "High": 1010.0, "Low": 990.0, "Close": 1000.0, "Volume": 1e6}, index=idx)
    monkeypatch.setattr(E, "fetch_daily", lambda tickers, period="6mo": {
        t: frame for t in ([tickers] if isinstance(tickers, str) else tickers)})
    from trading import danger
    monkeypatch.setattr(danger, "externals_for", lambda *a, **k: {})
    yield eng
    ca.set_store_reader(None)


def _rows(ratio, ex="15-Dec-2026"):
    ca.set_store_reader(lambda syms: [{"symbol": "BLSE", "exDate": ex, "subject": _subject(ratio),
                                       "series": "EQ"}] if "BLSE" in syms else [])


def _pass(eng, monkeypatch, now, prices):
    class Clock(datetime):
        @classmethod
        def utcnow(cls):
            return now
    monkeypatch.setattr(E, "datetime", Clock)
    monkeypatch.setattr(E, "routed_fetch_quotes", lambda tickers, upstox_client=None: qe.QuoteBatch(
        {t: prices[t] for t in tickers if t in prices},
        evidence={t: qe.make(prices[t], "upstox", now) for t in tickers if t in prices}))
    eng.refresh()


def _acts(eng, name):
    return [e for e in eng.portfolio.decision_journal if e.get("action") == name]


@pytest.mark.parametrize("ratio", [1.5, 4.0 / 3.0, 1.25])
def test_a_pre_open_price_of_a_split_due_at_the_open_never_latches_the_kill_switch(book, monkeypatch, ratio):
    eng = book
    _rows(ratio)
    _pass(eng, monkeypatch, PRE_OPEN, {"BLSE.NS": 1000.0 / ratio, "OTH.NS": 500.0})
    p = eng.portfolio
    assert not p.risk_day_killed and not eng.risk.kill_switch
    held, = _acts(eng, "CORPORATE_ACTION_PRICE_HELD")
    assert held["ticker"] == "BLSE.NS" and held["reason"] == "due_at_open" and "row S23" in held["why"]
    assert not _acts(eng, "EXIT_DUE_MARKET_CLOSED")          # no false "stop due" from the new-basis price
    assert (p.positions["BLSE.NS"].last_mark or {}).get("price") in (None, 1000.0)
    assert all(v >= 3_499_000.0 for _, v in p.equity_history)  # no fake dip on the equity curve
    # 09:30: the bonus is applied on the open, nothing is sold
    _pass(eng, monkeypatch, OPEN, {"BLSE.NS": 1000.0 / ratio, "OTH.NS": 500.0})
    assert sorted(p.positions) == ["BLSE.NS", "OTH.NS"] and p.trades == []
    assert p.positions["BLSE.NS"].qty == round(1000 * ratio)


def test_a_real_loss_elsewhere_still_latches_the_kill_switch_before_the_open(book, monkeypatch):
    """The held split name carries its last mark; the rest of the book is
    still judged on its own prices - a real 20% pre-open fall in OTH (Rs 1 L
    of Rs 35 L is not enough; make it Rs 1.5 L, ~4.3%) still trips -2%."""
    eng = book
    eng.portfolio.positions["OTH.NS"].qty = 3000
    eng.portfolio.cash -= 1_000_000.0
    _rows(1.5)
    _pass(eng, monkeypatch, PRE_OPEN, {"BLSE.NS": 666.67, "OTH.NS": 450.0})
    assert eng.portfolio.risk_day_killed


def test_only_a_split_due_today_and_not_absorbed_holds_the_price(book, monkeypatch):
    eng = book
    p = eng.portfolio
    q = {"BLSE.NS": 666.67, "OTH.NS": 500.0}
    # ex tomorrow, or yesterday: not this rule
    for ex in ("16-Dec-2026", "14-Dec-2026"):
        _rows(1.5, ex)
        eng._ca_rows_cache = None
        assert eng._ca_due_not_applied(list(q), EX) == set()
    _rows(1.5)
    eng._ca_rows_cache = None
    assert eng._ca_due_not_applied(list(q), EX) == {"BLSE.NS"}
    # already absorbed (applied, or an open S20 record): not this rule
    p.positions["BLSE.NS"].ca_applied = [KEY]
    assert eng._ca_due_not_applied(list(q), EX) == set()
    p.positions["BLSE.NS"].ca_applied = []
    p.positions["BLSE.NS"].ca_pending = {KEY: {"state": "waiting", "ratio": 1.5, "ex_date": EX}}
    assert eng._ca_due_not_applied(list(q), EX) == set()
    # bought on the ex-date itself: on the new basis already
    p.positions["BLSE.NS"].ca_pending = {}
    p.positions["BLSE.NS"].entry_date = datetime(2026, 12, 15, 4, 0)
    assert eng._ca_due_not_applied(list(q), EX) == set()


def test_the_scan_and_the_owner_sale_filter_hold_it_too(book, monkeypatch):
    eng = book
    _rows(1.5)

    class Clock(datetime):
        @classmethod
        def utcnow(cls):
            return PRE_OPEN
    monkeypatch.setattr(E, "datetime", Clock)
    for where in ("scan_quotes", "owner_sale_quote"):
        q = {"BLSE.NS": 666.67, "OTH.NS": 500.0}
        held = eng._absorb_corporate_actions(where, q)
        assert q == {"OTH.NS": 500.0} and held == {"BLSE.NS": "due_at_open"}


def test_a_one_to_one_bonus_is_still_settled_on_the_pre_open_quote(book, monkeypatch):
    """Row S20's path, unchanged: a decisive ratio is applied on the very quote
    that shows it, so the price is kept and the book reads it on the new basis."""
    eng = book
    _rows(2.0)
    _pass(eng, monkeypatch, PRE_OPEN, {"BLSE.NS": 500.0, "OTH.NS": 500.0})
    assert eng.portfolio.positions["BLSE.NS"].qty == 2000
    assert not _acts(eng, "CORPORATE_ACTION_PRICE_HELD") and not eng.portfolio.risk_day_killed


def test_only_a_share_count_change_with_a_real_ratio_holds_the_price(book, monkeypatch):
    """Defensive: a row the adjuster would never apply (rights, a dividend) or a
    ratio of 1 never holds a price, whatever the parser hands over."""
    eng = book
    base = ca.parse_rows([{"symbol": "BLSE", "exDate": "15-Dec-2026", "subject": "Bonus 1:2", "series": "EQ"}])[0]
    for row in ({**base, "kind": "rights"}, {**base, "kind": "other"}, {**base, "ratio": 1.0}):
        monkeypatch.setattr(eng, "_ca_rows_cached", lambda syms, r=row: {"BLSE": [r]})
        assert eng._ca_due_not_applied(["BLSE.NS", "OTH.NS"], EX) == set(), row
    monkeypatch.setattr(eng, "_ca_rows_cached", lambda syms: {"BLSE": [base]})
    assert eng._ca_due_not_applied(["BLSE.NS", "OTH.NS"], EX) == {"BLSE.NS"}
