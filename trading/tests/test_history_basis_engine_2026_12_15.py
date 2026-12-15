"""Row S22 (EXR-04, audit U12) through the real exit pass (engine.refresh).

The audit's reproduction: a held stock's 1:1 bonus is applied on its ex-date;
the next morning the stored history holds the old days on the old share price
and the first post-split day at half - a fake one-day crash. On the live code
before this row, the danger layer's T12W_0089 + T12W_0092 half-sold it and the
score check sold the rest (SCORE_DECAY), for a fall that never happened. These
tests run the same pass with the rule in place, and check that a REAL fall is
still sold, that a stock whose basis cannot be told pauses only its early
warnings, and that the paused stock reaches no other holding's checks.
"""
from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from trading import quote_evidence as qe
from trading.config import Config
from trading.engine import TradingEngine
from trading.paper import PaperPosition, Portfolio

T = "2026-12-14"                                 # ex-date (Monday)
KEY = "BLSE|" + T
NEXT_MORNING = datetime(2026, 12, 15, 4, 30)     # 10:00 IST, the day after


def _clean(n=520, end=T, p0=100.0, drift=0.0008, vol=0.006, seed=3):
    """A steady up-trend on the NEW basis (momentum score well above its
    floor), ending on the ex-date: the T+1 08:30 top-up has stored the first
    post-split day and the next one is not posted yet."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(end=end, periods=n)
    c = p0 * np.exp(np.cumsum(drift + rng.normal(0, vol, n)))
    o = c * (1 + rng.normal(0, 0.002, n))
    h, l = np.maximum(o, c) * 1.006, np.minimum(o, c) * 0.994
    v = rng.integers(2_400_000, 2_600_000, n).astype(float)
    f = pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c, "Volume": v}, index=idx)
    f.attrs.update(interval="1d", source="ohlcv_store", price_basis="unverified")
    return f


def _u12(clean, r=2.0):
    """The stored mixture: every day before the ex-date still on the old price."""
    out = clean.copy()
    pre = out.index < pd.Timestamp(T)
    out.loc[pre, ["Open", "High", "Low", "Close"]] *= r
    out.loc[pre, "Volume"] /= r
    out.attrs.update(clean.attrs)
    return out


def _pos(last_close, ratio=2.0, check="confirmed", mode="nifty200_momentum", ticker="BLSE.NS",
         key=KEY, **kw):
    d = dict(ticker=ticker, qty=200, entry_price=last_close * 0.9, entry_date=datetime(2026, 11, 2, 4, 0),
             sector="IT", peak_price=last_close, entry_score=80.0, reasoning="fixture",
             stop_price=last_close * 0.8, target_price=last_close * 1.5, mode=mode)
    d.update(kw)
    p = PaperPosition(**d)
    p.ca_applied = [key]
    p.ca_pending = {key: {"state": "applied", "ratio": ratio, "ex_date": T, "check": check,
                          "applied_day": T, "subject": "Bonus 1:1", "kind": "bonus"}}
    return p


@pytest.fixture()
def eng(tmp_path):
    cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum")
    cfg.apply_mode_preset()
    p = Portfolio.fresh(cfg)
    p.cash = 1_000_000.0
    p.danger_alerts_start = "2026-11-01"         # the danger layer acts (mode B)
    return TradingEngine(cfg, p)


def _wire(monkeypatch, eng, frames, price_of, now=NEXT_MORNING):
    import trading.engine as engine_mod
    from trading import danger
    bench = _clean(seed=9, drift=0.0004)

    def fetch(tickers, period="6mo"):
        names = [tickers] if isinstance(tickers, str) else list(tickers)
        return {t: (frames[t] if t in frames else bench) for t in names}
    monkeypatch.setattr("trading.engine.fetch_daily", fetch)
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: qe.QuoteBatch(
                            {t: price_of[t] for t in tickers if t in price_of},
                            evidence={t: qe.make(price_of[t], "upstox", datetime.utcnow())
                                      for t in tickers if t in price_of}))
    monkeypatch.setattr("trading.corporate_actions.actions_for_many", lambda syms: {})
    monkeypatch.setattr(danger, "externals_for", lambda *a, **k: {})

    class Clock(datetime):
        @classmethod
        def utcnow(cls):
            return now
    monkeypatch.setattr(engine_mod, "datetime", Clock)


def _acts(eng, *names):
    return [e for e in eng.portfolio.decision_journal if e.get("action") in names]


def test_u12_the_morning_after_a_bonus_sells_nothing(eng, monkeypatch):
    clean = _clean()
    last = float(clean["Close"].iloc[-1])
    pos = _pos(last)
    eng.portfolio.positions = {pos.ticker: pos}
    _wire(monkeypatch, eng, {pos.ticker: _u12(clean)}, {pos.ticker: last})
    eng.refresh()
    assert pos.ticker in eng.portfolio.positions and pos.qty == 200
    assert eng.portfolio.trades == []
    assert not _acts(eng, "SELL", "SELL_PARTIAL", "DANGER_EXIT_HALF", "DANGER_TIGHTEN")
    line, = _acts(eng, "HISTORY_BASIS_RESTATED")
    assert line["key"] == KEY and line["ratio"] == 2.0 and line["bars"] == int((clean.index < pd.Timestamp(T)).sum())
    hold = [e for e in _acts(eng, "HOLD") if e.get("ticker") == pos.ticker][-1]
    assert hold["current_score"] is not None and hold["current_score"] > 60
    state = eng.portfolio.history_basis["state"][KEY]
    assert state["state"] == "restated" and state["ticker"] == pos.ticker
    # the next pass journals nothing new
    eng.refresh()
    assert len(_acts(eng, "HISTORY_BASIS_RESTATED")) == 1


def test_a_real_crash_after_the_bonus_is_still_sold(eng, monkeypatch):
    clean = _clean()
    crash = clean.copy()
    crash.iloc[-1, :4] *= 0.5
    crash.iloc[-1, 4] *= 4
    last = float(crash["Close"].iloc[-1])
    pos = _pos(float(clean["Close"].iloc[-1]))
    eng.portfolio.positions = {pos.ticker: pos}
    _wire(monkeypatch, eng, {pos.ticker: _u12(crash)}, {pos.ticker: last})
    eng.refresh()
    assert pos.ticker not in eng.portfolio.positions
    assert eng.portfolio.trades and eng.portfolio.trades[-1].reason in ("STOP_LOSS", "TRAILING_STOP")


def test_a_real_crash_the_stop_does_not_reach_still_meets_the_danger_layer(eng, monkeypatch):
    """With the stop far below the crash, the tripwires still see the real fall
    on the restated frame (protection reacts to real losses)."""
    clean = _clean()
    crash = clean.copy()
    crash.iloc[-1, :4] *= 0.6
    crash.iloc[-1, 4] *= 4
    last = float(crash["Close"].iloc[-1])
    pos = _pos(float(clean["Close"].iloc[-1]), stop_price=last * 0.5, peak_price=last)
    eng.portfolio.positions = {pos.ticker: pos}
    _wire(monkeypatch, eng, {pos.ticker: _u12(crash)}, {pos.ticker: last})
    eng.refresh()
    assert _acts(eng, "DANGER_EXIT_HALF", "DANGER_TIGHTEN") or eng.portfolio.trades


def test_undecided_pauses_the_score_and_the_danger_layer_but_not_the_stop(eng, monkeypatch):
    """A 1:10 bonus (ratio 1.1) with no copy and no marks: the app cannot tell
    which stored days are on the old price. The score and the tripwires pause
    for this stock; a real fall through the stop still sells."""
    clean = _clean()
    last = float(clean["Close"].iloc[-1])
    pos = _pos(last, ratio=1.1, check="not_decisive")
    eng.portfolio.positions = {pos.ticker: pos}
    _wire(monkeypatch, eng, {pos.ticker: _u12(clean, 1.1)}, {pos.ticker: last})
    seen = {}
    real_pass = eng._danger_pass
    monkeypatch.setattr(eng, "_danger_pass", lambda prices, history, now: seen.update(history) or real_pass(prices, history, now))
    eng.refresh()
    assert pos.ticker in eng.portfolio.positions
    assert pos.ticker in seen and seen[pos.ticker] is None       # no tripwire target, no peer
    hold = [e for e in _acts(eng, "HOLD") if e.get("ticker") == pos.ticker][-1]
    assert hold["current_score"] is None and hold["score_paused"] == "history_basis"
    und, = _acts(eng, "HISTORY_BASIS_UNDECIDED")
    assert und["reason"] == "ratio_too_small" and set(und["paused"]) == {"score", "danger"}
    assert eng.portfolio.history_basis["state"][KEY]["state"] == "undecided"
    # the stop still sells a real fall
    _wire(monkeypatch, eng, {pos.ticker: _u12(clean, 1.1)}, {pos.ticker: pos.stop_price * 0.95})
    eng.refresh()
    assert pos.ticker not in eng.portfolio.positions
    assert eng.portfolio.trades[-1].reason == "STOP_LOSS"


def test_the_undecided_line_repeats_once_a_day_not_every_pass(eng, monkeypatch):
    clean = _clean()
    last = float(clean["Close"].iloc[-1])
    pos = _pos(last, ratio=1.1, check="not_decisive")
    eng.portfolio.positions = {pos.ticker: pos}
    _wire(monkeypatch, eng, {pos.ticker: _u12(clean, 1.1)}, {pos.ticker: last})
    for _ in range(3):
        eng.refresh()
    assert len(_acts(eng, "HISTORY_BASIS_UNDECIDED")) == 1


def test_a_paused_stock_reaches_no_other_holdings_sector_check(eng, monkeypatch):
    """Critic hole 2: a composite holding's sector leg averages the other held
    names of its sector - a paused name's mixed frame must not drag it."""
    clean = _clean()
    last = float(clean["Close"].iloc[-1])
    a = _pos(last, ratio=1.1, check="not_decisive")
    b = PaperPosition(ticker="PEER.NS", qty=100, entry_price=last, entry_date=datetime(2026, 11, 2, 4, 0),
                      sector="IT", peak_price=last, entry_score=60.0, reasoning="fixture",
                      stop_price=last * 0.8, target_price=last * 1.5, mode="swing")
    eng.portfolio.positions = {a.ticker: a, b.ticker: b}
    eng.cfg.sector_map = {**eng.cfg.sector_map, a.ticker: "IT", b.ticker: "IT"}
    _wire(monkeypatch, eng, {a.ticker: _u12(clean, 1.1), b.ticker: clean}, {a.ticker: last, b.ticker: last})
    import trading.scoring as S                      # the composite's outside feeds stay offline
    monkeypatch.setattr(S, "fetch_earnings_growth", lambda t: None)
    monkeypatch.setattr(S, "_analyst_revision_score", lambda t: 50.0)
    import trading.signals.news as N
    monkeypatch.setattr(N, "fetch_sentiment", lambda t: type("x", (), {"score": 50.0})())
    monkeypatch.setattr(S, "_short_interest_score", lambda t, c: 50.0)
    universes = []
    import trading.engine as engine_mod
    real = engine_mod.score_for_mode
    monkeypatch.setattr(engine_mod, "score_for_mode",
                        lambda mode, t, f, bench, uni, cfg, **k: universes.append((t, set(uni))) or real(mode, t, f, bench, uni, cfg, **k))
    eng.refresh()
    assert ("PEER.NS", {"PEER.NS"}) in universes
    assert not any(t == a.ticker for t, _ in universes)


def test_the_old_marks_are_kept_on_the_record_at_apply(eng):
    from trading.tests.test_ca_price_check_2026_12_15 import _act, _pos as s20_pos, _run, _quotes
    pos = s20_pos(marks={"2026-12-11": 318.0, "2026-12-14": 320.0})
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, _act(), _quotes(160.0))
    rec = pos.ca_pending["BLSE|2026-12-15"]
    assert rec["state"] == "applied" and rec["old_marks"] == {"2026-12-11": 318.0, "2026-12-14": 320.0}
    assert pos.session_marks["2026-12-14"] == pytest.approx(160.0)          # the marks themselves divided


def test_before_the_open_on_the_ex_date_a_stored_close_is_not_a_mark(eng, monkeypatch):
    """Goal R09: at 08:45 IST on the ex-date the action is not applied yet and
    the 08:30 top-up may have stored an adjusted close: the holding keeps its
    last observed mark instead of being valued at half."""
    pos = PaperPosition(ticker="BLSE.NS", qty=100, entry_price=300.0, entry_date=datetime(2026, 12, 1, 4, 0),
                        sector="IT", peak_price=320.0, entry_score=70.0, reasoning="fixture",
                        stop_price=285.0, target_price=360.0, mode="nifty200_momentum")
    from trading import portfolio_marks as pm
    pm.remember(pos, 320.0, "quote_response", datetime(2026, 12, 10, 9, 50))
    eng.portfolio.positions = {pos.ticker: pos}
    row = {"symbol": "BLSE", "ex_date": T, "kind": "bonus", "ratio": 2.0, "subject": "Bonus 1:1"}
    monkeypatch.setattr("trading.corporate_actions.actions_for_many", lambda syms: {"BLSE": [row]})
    idx = pd.bdate_range(end="2026-12-11", periods=30)
    frame = pd.DataFrame({"Close": np.full(30, 160.0)}, index=idx)
    import trading.engine as engine_mod

    class Clock(datetime):
        @classmethod
        def utcnow(cls):
            return datetime(2026, 12, 14, 3, 15)     # 08:45 IST on the ex-date
    monkeypatch.setattr(engine_mod, "datetime", Clock)
    marks = eng._freshest_marks({}, {pos.ticker: frame})
    assert marks[pos.ticker] == 320.0
    # with no row due, the stored close is used as before
    monkeypatch.setattr("trading.corporate_actions.actions_for_many", lambda syms: {})
    eng._ca_rows_cache = None
    marks = eng._freshest_marks({}, {pos.ticker: frame})
    assert marks[pos.ticker] == 160.0


def test_history_basis_survives_the_json_save(eng, tmp_path):
    eng.portfolio.history_basis = {"copies": {KEY: {"ex_date": T, "closes": {"2026-12-11": [320.0, "raw"]}}},
                                   "state": {KEY: {"state": "restated", "ticker": "BLSE.NS"}}}
    eng.portfolio.save()
    back = Portfolio.load_or_fresh(eng.cfg)
    assert back.history_basis == eng.portfolio.history_basis
