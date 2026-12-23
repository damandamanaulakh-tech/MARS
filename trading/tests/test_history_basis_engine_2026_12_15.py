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
    monkeypatch.setattr("trading.corporate_actions.actions_for_many", lambda syms, *a: {})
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


def _capture_frames(monkeypatch, eng):
    """What the danger layer and the score read this pass (review of 15 Dec:
    the stop sweep used to sell before S22 ran, so a test proved nothing)."""
    seen = {"danger": {}, "score": {}, "peer": {}}
    real_pass = eng._danger_pass
    monkeypatch.setattr(eng, "_danger_pass", lambda prices, history, now, **kw: (
        seen["danger"].update(history), seen["peer"].update(kw.get("peer_history") or {}),
        real_pass(prices, history, now, **kw))[2])
    import trading.engine as engine_mod
    real = engine_mod.score_for_mode
    monkeypatch.setattr(engine_mod, "score_for_mode", lambda mode, t, f, *a, **k: (
        seen["score"].__setitem__(t, f), real(mode, t, f, *a, **k))[1])
    return seen


def test_a_real_crash_after_the_bonus_stays_in_what_the_checks_read(eng, monkeypatch):
    """The real -50% day after the bonus reaches the danger layer and the score
    unchanged, and the protection reacts (stop below the crash, so it is the
    danger layer / score that act, not the early stop sweep)."""
    clean = _clean()
    crash = clean.copy()
    crash.iloc[-1, :4] *= 0.5
    crash.iloc[-1, 4] *= 4
    last = float(crash["Close"].iloc[-1])
    pos = _pos(float(clean["Close"].iloc[-1]), stop_price=last * 0.5, peak_price=last)
    eng.portfolio.positions = {pos.ticker: pos}
    _wire(monkeypatch, eng, {pos.ticker: _u12(crash)}, {pos.ticker: last})
    seen = _capture_frames(monkeypatch, eng)
    eng.refresh()
    for read in (seen["danger"][pos.ticker], seen["score"][pos.ticker]):
        assert float(read["Close"].iloc[-1]) == pytest.approx(last)
        assert float(read["Close"].iloc[-1] / read["Close"].iloc[-2]) == pytest.approx(
            float(crash["Close"].iloc[-1] / crash["Close"].iloc[-2]), rel=1e-5)
    assert _acts(eng, "DANGER_EXIT_HALF", "DANGER_TIGHTEN") or eng.portfolio.trades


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
    seen = _capture_frames(monkeypatch, eng)
    eng.refresh()
    assert pos.ticker in eng.portfolio.positions
    assert pos.ticker in seen["danger"] and seen["danger"][pos.ticker] is None    # no tripwire target
    assert pos.ticker in seen["peer"] and seen["peer"][pos.ticker] is None        # unknown days in the last 22: no peer
    hold = [e for e in _acts(eng, "HOLD") if e.get("ticker") == pos.ticker][-1]
    assert hold["current_score"] is None and hold["score_paused"] == "history_basis"
    und, = _acts(eng, "HISTORY_BASIS_UNDECIDED")
    assert und["reason"] == "ratio_too_small" and set(und["paused"]) == {"score", "danger"}
    assert eng.portfolio.history_basis["state"][KEY]["state"] == "undecided"
    # the stop still sells a real fall: the early stop sweep reads the quote,
    # not the stored history, so the pause cannot hold it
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
    monkeypatch.setattr("trading.corporate_actions.actions_for_many", lambda syms, *a: {"BLSE": [row]})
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
    monkeypatch.setattr("trading.corporate_actions.actions_for_many", lambda syms, *a: {})
    eng._ca_rows_cache = None
    marks = eng._freshest_marks({}, {pos.ticker: frame})
    assert marks[pos.ticker] == 160.0


def test_history_basis_survives_the_json_save(eng, tmp_path):
    eng.portfolio.history_basis = {"copies": {KEY: {"ex_date": T, "closes": {"2026-12-11": [320.0, "raw"]}}},
                                   "state": {KEY: {"state": "restated", "ticker": "BLSE.NS"}}}
    eng.portfolio.save()
    back = Portfolio.load_or_fresh(eng.cfg)
    assert back.history_basis == eng.portfolio.history_basis


def test_an_action_not_carried_out_leaves_a_later_real_crash_as_it_traded(eng, monkeypatch):
    """rule-2 at the exit pass: an expired 1:2 bonus with its copy and a real
    -32% last day: the danger layer reads the crash as it traded."""
    clean = _clean()
    crash = clean.copy()
    crash.iloc[-1, :4] *= 0.68
    last = float(crash["Close"].iloc[-1])
    pos = _pos(float(clean["Close"].iloc[-1]), stop_price=last * 0.5, peak_price=last)
    pos.ca_applied = []
    pos.ca_pending = {KEY: {"state": "expired", "ratio": 1.5, "ex_date": T}}
    from trading import history_basis as hb
    cp, _ = hb.update_copy(None, pos.ticker, T, 1.5, crash[crash.index < pd.Timestamp(T)])
    eng.portfolio.history_basis = {"copies": {KEY: cp}}
    eng.portfolio.positions = {pos.ticker: pos}
    _wire(monkeypatch, eng, {pos.ticker: crash}, {pos.ticker: last})
    seen = _capture_frames(monkeypatch, eng)
    eng.refresh()
    assert float(seen["danger"][pos.ticker]["Close"].iloc[-1]) == pytest.approx(last)


def test_a_small_bonus_the_market_did_not_carry_out_sells_nothing(eng, monkeypatch):
    """engine-1: a false 1:3 bonus applied on the company ratio, the copy taken,
    the first post-ex day on the old price: no fake rally, no half-sale."""
    from trading import history_basis as hb
    clean = _clean()
    old_all = clean * (4 / 3)
    old_all["Volume"] = clean["Volume"]
    last = float(old_all["Close"].iloc[-1])
    pos = _pos(last, ratio=4 / 3, check="not_decisive")
    cp, _ = hb.update_copy(None, pos.ticker, T, 4 / 3, old_all[old_all.index < pd.Timestamp(T)])
    eng.portfolio.history_basis = {"copies": {KEY: cp}}
    eng.portfolio.positions = {pos.ticker: pos}
    _wire(monkeypatch, eng, {pos.ticker: old_all}, {pos.ticker: last})
    eng.refresh()
    assert not _acts(eng, "DANGER_EXIT_HALF", "SELL", "SELL_PARTIAL")
    und, = _acts(eng, "HISTORY_BASIS_UNDECIDED")
    assert und["reason"] == "not_seen_at_open"


def test_a_holding_missing_from_one_pass_keeps_its_record(eng, monkeypatch):
    """engine-4: one pass without the holding's frame does not erase its record,
    so RESTATED is journaled once, not again when the frame comes back."""
    clean = _clean()
    last = float(clean["Close"].iloc[-1])
    pos = _pos(last)
    other = PaperPosition(ticker="OTH.NS", qty=10, entry_price=last, entry_date=datetime(2026, 11, 2, 4, 0),
                          sector="IT", peak_price=last, entry_score=60.0, reasoning="f",
                          stop_price=last * 0.8, target_price=last * 1.5, mode="nifty200_momentum")
    eng.portfolio.positions = {pos.ticker: pos, other.ticker: other}
    _wire(monkeypatch, eng, {pos.ticker: _u12(clean), other.ticker: clean}, {pos.ticker: last, other.ticker: last})
    eng.refresh()
    _wire(monkeypatch, eng, {other.ticker: clean}, {pos.ticker: last, other.ticker: last})
    import trading.engine as engine_mod
    monkeypatch.setattr(engine_mod, "fetch_daily",
                        lambda tickers, period="6mo": {t: clean for t in ([tickers] if isinstance(tickers, str) else tickers)
                                                       if t != pos.ticker})
    eng.refresh()
    assert eng.portfolio.history_basis["state"][KEY]["state"] == "restated"
    _wire(monkeypatch, eng, {pos.ticker: _u12(clean), other.ticker: clean}, {pos.ticker: last, other.ticker: last})
    eng.refresh()
    assert len(_acts(eng, "HISTORY_BASIS_RESTATED")) == 1


def test_a_pause_that_lifts_into_a_restatement_says_the_checks_run_again(eng, monkeypatch):
    """critic-5: undecided (S20 still checking), then applied and restated: the
    owner gets the line that the score and danger checks run again."""
    clean = _clean()
    last = float(clean["Close"].iloc[-1])
    pos = _pos(last)
    pos.ca_applied = []
    pos.ca_pending = {KEY: {"state": "unconfirmed", "ratio": 2.0, "ex_date": T}}
    eng.portfolio.positions = {pos.ticker: pos}
    _wire(monkeypatch, eng, {pos.ticker: _u12(clean)}, {pos.ticker: last})
    monkeypatch.setattr(eng, "_absorb_corporate_actions", lambda *a, **k: {})
    eng.refresh()
    assert _acts(eng, "HISTORY_BASIS_UNDECIDED")
    pos.ca_applied = [KEY]
    pos.ca_pending = {KEY: {"state": "applied", "ratio": 2.0, "ex_date": T, "check": "confirmed", "applied_day": T}}
    eng.refresh()
    names = [e["action"] for e in _acts(eng, "HISTORY_BASIS_DECIDED", "HISTORY_BASIS_RESTATED")]
    assert names == ["HISTORY_BASIS_DECIDED", "HISTORY_BASIS_RESTATED"]


def test_the_undecided_line_names_only_what_is_paused(eng, monkeypatch):
    """critic-3: a score-only pause is not told as 'score and danger'."""
    clean = _clean()
    last = float(clean["Close"].iloc[-1])
    pos = _pos(last, ratio=1.1, check="not_decisive")
    eng.portfolio.positions = {pos.ticker: pos}
    pre = np.flatnonzero(clean.index < pd.Timestamp(T))
    deep = clean.copy()
    deep.iloc[pre[:-100], :4] *= 1.1                 # unknown days 100+ sessions back only
    from trading import history_basis as hb
    recent = {d.strftime("%Y-%m-%d"): [float(clean.loc[d, "Close"]) * 1.1, "raw"] for d in clean.index[pre[-100:]]}
    eng.portfolio.history_basis = {"copies": {KEY: {"closes": recent}}}
    _wire(monkeypatch, eng, {pos.ticker: deep}, {pos.ticker: last})
    eng.refresh()
    und, = _acts(eng, "HISTORY_BASIS_UNDECIDED")
    assert und["paused"] == ["score"] and "the danger alarms run" in und["why"]


def test_a_rebase_for_an_action_not_carried_out_is_put_back_and_said_so(eng, monkeypatch):
    """rule-2 / engine-3: the bonus expired (not carried out) but Upstox
    re-based the older days anyway: the checks read them multiplied back by
    the ratio, and the journal says 'put back on the old share price'."""
    from trading import history_basis as hb
    clean = _clean()
    old_all = clean * 2.0
    old_all["Volume"] = clean["Volume"]
    last = float(old_all["Close"].iloc[-1])
    rebased = old_all.copy()
    pre = rebased.index < pd.Timestamp(T)
    rebased.loc[pre, ["Open", "High", "Low", "Close"]] /= 2.0
    pos = _pos(last, stop_price=last * 0.5, peak_price=last)
    pos.ca_applied = []
    pos.ca_pending = {KEY: {"state": "expired", "ratio": 2.0, "ex_date": T}}
    cp, _ = hb.update_copy(None, pos.ticker, T, 2.0, old_all[pre])
    eng.portfolio.history_basis = {"copies": {KEY: cp}}
    eng.portfolio.positions = {pos.ticker: pos}
    _wire(monkeypatch, eng, {pos.ticker: rebased}, {pos.ticker: last})
    seen = _capture_frames(monkeypatch, eng)
    eng.refresh()
    read = seen["danger"][pos.ticker]
    assert np.allclose(read["Close"].to_numpy(), old_all["Close"].to_numpy(), rtol=1e-4)
    line, = _acts(eng, "HISTORY_BASIS_RESTATED")
    assert line["carried"] is False and "put back on the old share price" in line["why"]
    assert not _acts(eng, "DANGER_EXIT_HALF", "SELL_PARTIAL")


# ---------------------------------------------- review round 2 (exit pass) ---
def test_a_revised_twin_closed_as_the_same_action_retires_its_pause(eng, monkeypatch):
    """E1: while NSE's revised row is open (S20 'duplicate') it pauses; once
    S20 closes it as the same action, the record retires and DECIDED says so."""
    clean = _clean(end="2026-12-15")                  # a bar on the twin's ex-date
    last = float(clean["Close"].iloc[-1])
    pos = _pos(last)
    twin = "BLSE|2026-12-15"
    pos.ca_pending[twin] = {"state": "duplicate", "ratio": 2.0, "ex_date": "2026-12-15"}
    eng.portfolio.positions = {pos.ticker: pos}
    _wire(monkeypatch, eng, {pos.ticker: clean}, {pos.ticker: last})
    eng.refresh()
    assert eng.portfolio.history_basis["state"][twin]["state"] == "undecided"
    pos.ca_pending[twin]["state"] = "duplicate_closed"
    eng.refresh()
    assert twin not in eng.portfolio.history_basis["state"]
    dec, = _acts(eng, "HISTORY_BASIS_DECIDED")
    assert dec["key"] == twin and "no longer an open split/bonus" in dec["why"]


def test_a_read_side_restatement_retires_once_the_store_needs_none(eng, monkeypatch):
    """E3: the exit pass restated the raw store; later the store is on one
    basis (Upstox adjusted it): the record that said 'the stored chart is not
    corrected yet' retires."""
    clean = _clean()
    last = float(clean["Close"].iloc[-1])
    pos = _pos(last)
    eng.portfolio.positions = {pos.ticker: pos}
    _wire(monkeypatch, eng, {pos.ticker: _u12(clean)}, {pos.ticker: last})
    eng.refresh()
    st = eng.portfolio.history_basis["state"][KEY]
    assert st["state"] == "restated" and st["stored"] is False
    _wire(monkeypatch, eng, {pos.ticker: clean}, {pos.ticker: last})
    eng.refresh()
    assert KEY not in eng.portfolio.history_basis.get("state", {})


def test_old_unknown_days_pause_the_stock_as_a_target_but_not_as_a_peer(eng, monkeypatch):
    """E4: unknown days 31+ sessions back: inside the 70 bars the tripwires
    read on this stock, outside the 22 closes another holding's peer reading
    takes from it."""
    clean = _clean()
    last = float(clean["Close"].iloc[-1])
    pos = _pos(last, ratio=1.1, check="not_decisive")
    raw = _u12(clean, 1.1)
    pre = raw.index[raw.index < pd.Timestamp(T)]
    eng.portfolio.history_basis = {"copies": {KEY: {"ex_date": T, "closes": {
        d.strftime("%Y-%m-%d"): [float(raw.loc[d, "Close"]), "raw"] for d in pre[-30:]}}}}
    eng.portfolio.positions = {pos.ticker: pos}
    _wire(monkeypatch, eng, {pos.ticker: raw}, {pos.ticker: last})
    from trading import danger
    ext_seen = {}
    monkeypatch.setattr(danger, "externals_for", lambda held, history, now: ext_seen.update(history) or {})
    seen = _capture_frames(monkeypatch, eng)
    eng.refresh()
    assert seen["danger"][pos.ticker] is None
    assert ext_seen[pos.ticker] is not None         # what the peer readings really received
    peer = ext_seen[pos.ticker]
    assert float(peer["Close"].iloc[-2]) == pytest.approx(float(clean["Close"].iloc[-2]), rel=1e-4)


def _report(t, key, state, paused, reason="no_evidence", ratio=2.0, restated=0, undecided=None):
    a = {"key": key, "ex_date": T, "ratio": ratio, "state": state, "reason": reason,
         "undecided": state == "undecided" if undecided is None else undecided,
         "restated": restated, "carried": True, "paused": paused, "unknown_days": 5}
    return {t: {"paused": {"score": "x" if "score" in paused else None,
                           "danger": "x" if "danger" in paused else None},
                "peer": False, "actions": [a]}}


def test_decided_names_what_runs_again_and_an_aged_out_pause_is_said(eng):
    """E5(a)(b)(c): DECIDED names exactly what was paused; a pause whose days
    age out of the checks' look-back is journaled; an action whose ratio is
    not on record is never given one."""
    t = "BLSE.NS"
    eng.portfolio.positions = {t: _pos(100.0)}
    now = NEXT_MORNING
    eng._note_history_basis(_report(t, KEY, "undecided", ["score"]), now, read={t})
    eng._note_history_basis(_report(t, KEY, "consistent", []), now, read={t})
    dec, = _acts(eng, "HISTORY_BASIS_DECIDED")
    assert "the score check and the score-tightened trail run again" in dec["why"]
    assert "danger" not in dec["why"]
    eng.portfolio.decision_journal = []
    eng._note_history_basis(_report(t, KEY, "undecided", ["score", "danger"]), now, read={t})
    eng._note_history_basis(_report(t, KEY, "undecided", []), now, read={t})
    dec, = _acts(eng, "HISTORY_BASIS_DECIDED")
    assert "older than what the checks read" in dec["why"]
    assert eng.portfolio.history_basis["state"][KEY]["paused"] == []
    eng.portfolio.decision_journal = []
    eng.portfolio.history_basis = {}
    eng._note_history_basis(_report(t, KEY, "undecided", ["score"], reason="ratio_unknown"), now, read={t})
    und, = _acts(eng, "HISTORY_BASIS_UNDECIDED")
    assert "ratio not on record" in und["why"] and "ratio 2" not in und["why"]
    assert eng.portfolio.history_basis["state"][KEY]["ratio"] is None


def test_two_undecided_actions_each_keep_their_own_pause(eng, monkeypatch):
    """E5(d): an old action whose unknown days are past every look-back pauses
    nothing, while a recent one pauses both."""
    clean = _clean()
    last = float(clean["Close"].iloc[-1])
    old_ex = clean.index[-300].strftime("%Y-%m-%d")
    old_key = "BLSE|" + old_ex
    pos = _pos(last, ratio=1.1, check="not_decisive")
    pos.ca_applied.append(old_key)
    pos.ca_pending[old_key] = {"state": "applied", "ratio": 1.1, "ex_date": old_ex, "check": "not_decisive",
                               "applied_day": old_ex, "subject": "Bonus 1:10", "kind": "bonus"}
    eng.portfolio.positions = {pos.ticker: pos}
    frame = _u12(clean, 1.1)
    old = frame.index < pd.Timestamp(old_ex)
    frame.loc[old, ["Open", "High", "Low", "Close"]] *= 1.1
    _wire(monkeypatch, eng, {pos.ticker: frame}, {pos.ticker: last})
    eng.refresh()
    st = eng.portfolio.history_basis["state"]
    assert st[old_key]["paused"] == [] and set(st[KEY]["paused"]) == {"score", "danger"}


def test_a_hold_line_follows_the_score_pause_within_the_day(eng, monkeypatch):
    """E6: the score pause starts mid-day: a second HOLD line says so, so
    Positions never shows the morning's score; the same state later writes
    no third line."""
    clean = _clean()
    last = float(clean["Close"].iloc[-1])
    pos = _pos(last, ratio=1.1, check="not_decisive")
    eng.portfolio.positions = {pos.ticker: pos}
    pos.ca_applied, pos.ca_pending = [], {}
    _wire(monkeypatch, eng, {pos.ticker: clean}, {pos.ticker: last})
    eng.refresh()
    holds = [e for e in _acts(eng, "HOLD") if e["ticker"] == pos.ticker]
    assert len(holds) == 1 and holds[0]["current_score"] is not None
    pos.ca_applied = [KEY]
    pos.ca_pending = {KEY: {"state": "applied", "ratio": 1.1, "ex_date": T, "check": "not_decisive",
                            "applied_day": T, "subject": "Bonus 1:10", "kind": "bonus"}}
    _wire(monkeypatch, eng, {pos.ticker: _u12(clean, 1.1)}, {pos.ticker: last})
    eng.refresh()
    eng.refresh()
    holds = [e for e in _acts(eng, "HOLD") if e["ticker"] == pos.ticker]
    assert len(holds) == 2 and holds[-1]["current_score"] is None
    assert holds[-1]["score_paused"] == "history_basis"
