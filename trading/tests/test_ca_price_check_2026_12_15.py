"""Row S20 (owner "OK", CA-01 / EXR-02): a split / bonus / consolidation is
applied only when the price confirms it.

The ex-date adjuster applied any stored NSE ratio row on its ex-date with no
price check: a row the market did not carry out (or an ex-date NSE revised)
doubled the quantity and halved the levels -> a false TAKE_PROFIT on twice the
shares; a false consolidation -> a false STOP_LOSS. Reproduced 30 Nov (CA-01).
These tests pin the check, the wait, the hold, the fallbacks (the owner's S7
rule: the company's announced ratio is the authority when the price cannot
tell), the booking guard that keeps the BLSE fault closed while an action
waits, and the readers that must not trust stored history meanwhile.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

import pytest

from trading import corporate_actions as ca
from trading import quote_evidence as qe
from trading.config import Config
from trading.engine import TradingEngine
from trading.paper import PaperPosition, Portfolio

EX = "2026-12-15"                       # a Tuesday, a trading day
TODAY = date(2026, 12, 15)
AT_10 = datetime(2026, 12, 15, 4, 30)   # 10:00 IST on the ex-date
PRE_OPEN = datetime(2026, 12, 15, 3, 35)  # 09:05 IST
KEY = "BLSE|" + EX


def _act(ratio=2.0, ex=EX, kind="bonus", subject="Bonus 1:1"):
    return {"symbol": "BLSE", "ex_date": ex, "kind": kind, "ratio": ratio,
            "subject": subject, "isin": "", "source": "test"}


def _pos(qty=100, entry=320.0, marks=None, **kw):
    d = dict(ticker="BLSE.NS", qty=qty, entry_price=entry, entry_date=datetime(2026, 12, 1, 4, 0),
             sector="IT", peak_price=330.0, entry_score=70.0, reasoning="fixture",
             stop_price=304.0, target_price=384.0, mode="nifty200_momentum")
    d.update(kw)
    p = PaperPosition(**d)
    p.session_marks = dict({"2026-12-14": 320.0} if marks is None else marks)
    return p


def _quotes(price, now=AT_10, source="upstox", ticker="BLSE.NS"):
    return qe.QuoteBatch({ticker: price}, evidence={ticker: qe.make(price, source, now)})


@pytest.fixture()
def eng(tmp_path):
    cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum")
    cfg.apply_mode_preset()
    p = Portfolio.fresh(cfg)
    p.cash = 1_000_000.0
    return TradingEngine(cfg, p)


def _run(eng, act, quotes=None, now=AT_10, today=TODAY):
    acts = act if isinstance(act, list) else [act]
    return eng.apply_corporate_actions(today=today, actions_for=lambda s: acts, now=now, quotes=quotes)


def _journal(eng, action):
    return [e for e in eng.portfolio.decision_journal if e.get("action") == action]


# ----------------------------------------------------------------- rule --
def test_the_rule_decides_only_ratios_the_price_can_tell():
    assert ca.decisive(2.0) and ca.decisive(5.0) and ca.decisive(10.0) and ca.decisive(0.1)
    assert not ca.decisive(1.1) and not ca.decisive(1.25) and not ca.decisive(1.5)
    # the allowance grows with the sessions between the two prices
    assert ca.decisive(2.0, 1) and not ca.decisive(2.0, 2)
    assert ca.decisive(10.0, 3) and not ca.decisive(10.0, 4)
    m = ca.MAX_SESSION_MOVE_LOG
    assert ca.basis_verdict(2.0, 100.0, 100.0 * math.exp(m) * 0.999) == "not_moved"
    assert ca.basis_verdict(2.0, 100.0, 100.0 * math.exp(-m) * 0.999) == "moved"
    assert ca.basis_verdict(2.0, 100.0, 51.0) == "moved"
    assert ca.basis_verdict(2.0, 100.0, float("nan")) is None
    assert ca.basis_verdict(2.0, 0.0, 51.0) is None
    assert ca.sessions_between("2026-12-14", "2026-12-15") == 1
    assert ca.sessions_between("2026-12-11", "2026-12-14") == 1      # over a weekend
    assert ca.sessions_between("2026-12-24", "2026-12-28") == 1      # over Christmas
    assert ca.sessions_between("2026-12-10", "2026-12-15") == 3


# ---------------------------------------------------------- the check --
def test_a_real_bonus_the_price_confirms_is_applied_with_that_quote_as_the_mark(eng):
    pos = _pos()
    pos.last_mark = {"price": 320.0, "source": "quote_response",
                     "received_at": "2026-12-14T09:55:00+00:00", "asof": None, "provider_time": None}
    eng.portfolio.positions = {pos.ticker: pos}
    applied = _run(eng, _act(), _quotes(161.0))
    assert len(applied) == 1 and pos.qty == 200 and pos.entry_price == pytest.approx(160.0)
    check = applied[0]["price_check"]
    assert check["status"] == "confirmed" and check["ref_price"] == 320.0 and check["quote"] == 161.0
    assert pos.last_mark["price"] == 161.0 and pos.last_mark["corporate_actions"] == [KEY]
    # marks from before the ex-date are restated with the shares; today's is the new basis
    assert pos.session_marks == {"2026-12-14": 160.0, EX: 161.0}
    assert pos.ca_pending[KEY]["state"] == "applied" and pos.ca_pending[KEY]["check"] == "confirmed"


def test_a_row_the_market_did_not_carry_out_is_held_and_named_once_a_day(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    assert _run(eng, _act(), _quotes(318.0)) == []
    assert pos.qty == 100 and pos.entry_price == 320.0 and pos.ca_applied == []
    rec = pos.ca_pending[KEY]
    assert rec["state"] == "unconfirmed" and rec["last"]["quote"] == 318.0
    assert _run(eng, _act(), _quotes(319.0, AT_10 + timedelta(minutes=30)),
                now=AT_10 + timedelta(minutes=30)) == []
    lines = _journal(eng, "CORPORATE_ACTION_UNCONFIRMED")
    assert len(lines) == 1 and lines[0]["key"] == KEY and "NOT applied" in lines[0]["why"]
    assert pos.ca_pending[KEY]["checks"] == 2


def test_a_stale_first_price_waits_and_the_first_real_trade_applies_it(eng):
    """Before a name's first trade the LTP can still be yesterday's price: read
    as 'not moved' it is consistent with the unadjusted holding; the next pass's
    real trade confirms the action."""
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    assert _run(eng, _act(), _quotes(320.0)) == []
    later = AT_10 + timedelta(minutes=30)
    applied = _run(eng, _act(), _quotes(159.5, later), now=later)
    assert len(applied) == 1 and pos.qty == 200
    assert applied[0]["price_check"]["status"] == "confirmed"


def test_without_a_quote_a_decisive_action_waits_and_stored_history_is_not_trusted(eng):
    import pandas as pd
    from trading.portfolio_marks import collect
    from trading.stop_watch import stop_at
    pos = _pos()
    pos.last_mark = {"price": 320.0, "source": "quote_response",
                     "received_at": "2026-12-14T09:55:00+00:00", "asof": None, "provider_time": None}
    eng.portfolio.positions = {pos.ticker: pos}
    assert _run(eng, _act()) == [] and pos.qty == 100
    assert pos.ca_pending[KEY]["state"] == "waiting"
    # a stored close (possibly merged back-adjusted) never replaces the mark
    frame = pd.DataFrame({"Close": [160.0]}, index=pd.DatetimeIndex([EX]))
    collect(eng.portfolio, {}, {pos.ticker: frame}, {}, AT_10)
    assert pos.last_mark["price"] == 320.0
    # and the S5 day's-close stop check does not judge it meanwhile
    assert stop_at(pos, datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc), eng.cfg) is None


def test_a_small_bonus_is_applied_on_the_company_ratio_as_before(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    applied = _run(eng, _act(ratio=1.5, subject="Bonus 1:2"))
    assert len(applied) == 1 and pos.qty == 150
    assert applied[0]["price_check"]["status"] == "not_decisive"
    assert "company's announced ratio" in applied[0]["why"]


def test_no_price_from_before_the_ex_date_applies_as_before(eng):
    pos = _pos(marks={})
    eng.portfolio.positions = {pos.ticker: pos}
    applied = _run(eng, _act(), _quotes(318.0))
    assert len(applied) == 1 and pos.qty == 200
    assert applied[0]["price_check"]["status"] == "no_reference"


def test_the_ex_date_open_still_governs_every_apply_the_price_does_not_decide(eng):
    pos = _pos(marks={})                                   # no reference: S7 fallback
    eng.portfolio.positions = {pos.ticker: pos}
    assert _run(eng, _act(), now=PRE_OPEN) == [] and pos.qty == 100
    small = _pos(ticker="BLSE.NS")
    eng.portfolio.positions = {small.ticker: small}
    assert _run(eng, _act(ratio=1.5, subject="Bonus 1:2"), now=PRE_OPEN) == []


def test_a_pre_open_quote_decides_a_decisive_action_either_way(eng):
    """The 09:08-09:15 kill-switch window (EXR-06): with the price check the
    action is settled on the very quote the pass marks the book with."""
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    applied = _run(eng, _act(), _quotes(160.0, PRE_OPEN), now=PRE_OPEN)
    assert len(applied) == 1 and pos.qty == 200


def test_a_never_priced_action_is_applied_on_its_last_window_session(eng):
    pos = _pos(marks={"2026-12-08": 320.0})
    eng.portfolio.positions = {pos.ticker: pos}
    last = date(2026, 12, 21)                    # 15, 16, 17, 18, 21: EX is the oldest
    assert ca.recent_sessions(last)[-1] == EX
    # 50 stays decisive over all five sessions; with no quote at all it waits ...
    act = _act(ratio=50.0, kind="split", subject="Fv Split Rs.50 To Re.1")
    pos.session_marks = {"2026-12-14": 320.0}
    assert ca.decisive(50.0, ca.sessions_between("2026-12-14", "2026-12-21"))
    for day in (16, 17, 18):
        assert _run(eng, act, today=date(2026, 12, day), now=datetime(2026, 12, day, 5, 0)) == []
        assert pos.ca_pending[KEY]["state"] == "waiting" and pos.qty == 100
    # ... and on its last session in the window the company's ratio is applied
    applied = _run(eng, act, today=last, now=datetime(2026, 12, 21, 5, 0))
    assert len(applied) == 1 and pos.qty == 5000
    assert applied[0]["price_check"]["status"] == "window_end_unpriced"
    assert "whole window" in applied[0]["why"]


def test_a_held_action_is_judged_next_session_against_the_last_old_basis_price(eng):
    """Once judged 'not moved', the reference rolls to the last price taken on
    the old basis: the allowance stays one session wide, so a 1:1 bonus the
    market did not carry out is not applied on the company ratio the next day
    just because two sessions now separate it from the pre-ex price."""
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    assert _run(eng, _act(), _quotes(318.0)) == []
    assert pos.session_marks[EX] == 318.0
    nxt = datetime(2026, 12, 16, 4, 30)
    assert _run(eng, _act(), _quotes(317.0, nxt), now=nxt, today=date(2026, 12, 16)) == []
    rec = pos.ca_pending[KEY]
    assert pos.qty == 100 and rec["state"] == "unconfirmed"
    assert rec["last"]["ref_day"] == EX and rec["last"]["sessions"] == 1
    # the day after, a price that halved from that mark still applies it
    nxt2 = datetime(2026, 12, 17, 4, 30)
    applied = _run(eng, _act(), _quotes(158.0, nxt2), now=nxt2, today=date(2026, 12, 17))
    assert len(applied) == 1 and pos.qty == 200
    assert applied[0]["price_check"]["status"] == "confirmed"


def test_a_held_action_leaving_its_window_is_named_not_carried_out_once(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, _act(), _quotes(318.0))
    later = date(2026, 12, 22)                   # EX no longer in the 5-session window
    assert EX not in ca.recent_sessions(later)
    _run(eng, _act(), today=later, now=datetime(2026, 12, 22, 5, 0))
    _run(eng, _act(), today=later, now=datetime(2026, 12, 22, 5, 30))
    assert pos.ca_pending[KEY]["state"] == "expired" and pos.qty == 100
    assert len(_journal(eng, "CORPORATE_ACTION_NOT_CARRIED_OUT")) == 1


def test_a_waiting_action_that_was_never_priced_is_named_unchecked(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    pos.ca_pending = {KEY: {"state": "waiting", "ratio": 2.0, "ex_date": EX, "subject": "Bonus 1:1"}}
    later = date(2026, 12, 22)
    _run(eng, [], today=later, now=datetime(2026, 12, 22, 5, 0))
    assert pos.ca_pending[KEY]["state"] == "unchecked" and pos.qty == 100
    assert len(_journal(eng, "CORPORATE_ACTION_UNCHECKED")) == 1


def test_a_plain_price_or_a_yahoo_close_never_decides(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    assert _run(eng, _act(), {"BLSE.NS": 160.0}) == []              # no evidence
    assert _run(eng, _act(), _quotes(160.0, source="yf_close")) == []
    assert pos.ca_pending[KEY]["state"] == "waiting" and pos.qty == 100


def test_a_revised_ex_date_is_never_applied_twice(eng):
    """EXR-02's revised-row class: the real action is applied on its new date;
    the stale row for a later date then reads 'not moved' against the restated
    marks and is held, never applied a second time."""
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    real, stale = _act(), _act(ex="2026-12-17")
    assert len(_run(eng, [real, stale], _quotes(161.0))) == 1 and pos.qty == 200
    day = datetime(2026, 12, 17, 4, 30)
    _run(eng, [real, stale], _quotes(162.0, day), today=date(2026, 12, 17), now=day)
    assert pos.qty == 200 and pos.ca_pending["BLSE|2026-12-17"]["state"] == "unconfirmed"


def test_the_fallback_never_applies_a_second_row_with_the_same_ratio(eng):
    """A small-ratio revised row cannot be judged by the price at all: it is
    held (named as a likely duplicate), never applied a second time; a second
    action with a different ratio is applied as before."""
    pos = _pos(marks={})
    eng.portfolio.positions = {pos.ticker: pos}
    first = _act(ratio=1.5, subject="Bonus 1:2")
    again = _act(ratio=1.5, ex="2026-12-17", subject="Bonus 1:2")
    other = _act(ratio=1.25, ex="2026-12-17", subject="Bonus 1:4")
    assert len(_run(eng, first)) == 1 and pos.qty == 150
    day = datetime(2026, 12, 17, 5, 0)
    assert _run(eng, [first, again], today=date(2026, 12, 17), now=day) == []
    assert pos.qty == 150 and pos.ca_pending["BLSE|2026-12-17"]["duplicate_of"] == [KEY]
    line = _journal(eng, "CORPORATE_ACTION_UNCONFIRMED")[-1]
    assert "revised ex-date" in line["why"]
    eng.portfolio.positions = {}
    pos2 = _pos(marks={})
    eng.portfolio.positions = {pos2.ticker: pos2}
    _run(eng, first)
    assert len(_run(eng, [first, other], today=date(2026, 12, 17), now=day)) == 1
    assert pos2.qty == 187                                # 150 x 1.25, floored


def test_session_marks_keep_the_latest_seven_days():
    pos = _pos(marks={})
    for d in range(1, 11):
        ca.record_session_mark(pos, f"2026-12-{d:02d}", 100 + d)
    assert sorted(pos.session_marks) == [f"2026-12-{d:02d}" for d in range(4, 11)]
    ca.record_session_mark(pos, "2026-12-11", float("nan"))
    assert "2026-12-11" not in pos.session_marks


def test_every_pass_records_the_days_executable_price(eng):
    pos = _pos(marks={})
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, [], _quotes(321.0))
    _run(eng, [], _quotes(322.5, AT_10 + timedelta(minutes=30)), now=AT_10 + timedelta(minutes=30))
    assert pos.session_marks == {EX: 322.5}


def test_the_record_survives_a_save_and_a_damaged_one_reads_empty():
    pos = _pos()
    pos.ca_pending = {KEY: {"state": "unconfirmed", "ratio": 2.0, "ex_date": EX}}
    back = PaperPosition.from_dict(pos.to_dict())
    assert back.session_marks == {"2026-12-14": 320.0} and back.ca_pending[KEY]["state"] == "unconfirmed"
    raw = pos.to_dict()
    raw["session_marks"], raw["ca_pending"] = "bad", ["bad"]
    bad = PaperPosition.from_dict(raw)
    assert bad.session_marks == {} and bad.ca_pending == {}


# ------------------------------------------------- the booking guard --
@pytest.mark.parametrize("state", ["waiting", "unconfirmed"])
def test_a_sale_at_a_price_that_shows_a_waiting_action_is_held(eng, state):
    """The BLSE fault while an action waits: a re-fetched post-split price met
    against the unadjusted stop would book the old quantity at half the price."""
    pos = _pos()
    pos.ca_pending = {KEY: {"state": state, "ratio": 2.0, "ex_date": EX, "subject": "Bonus 1:1"}}
    eng.portfolio.positions = {pos.ticker: pos}
    with pytest.raises(ValueError, match="^quote_stale_corporate_action"):
        eng._close(pos.ticker, 160.0, "STOP_LOSS", AT_10)
    with pytest.raises(ValueError, match="^quote_stale_corporate_action"):
        eng._exit_half(pos.ticker, 160.0, "DANGER_EXIT_HALF", AT_10)
    assert eng.portfolio.positions[pos.ticker].qty == 100 and eng.portfolio.trades == []
    assert eng._held_for_later(ValueError("quote_stale_corporate_action"))


def test_a_sale_on_the_unchanged_basis_still_goes_through(eng):
    pos = _pos()
    pos.ca_pending = {KEY: {"state": "unconfirmed", "ratio": 2.0, "ex_date": EX, "subject": "Bonus 1:1"}}
    eng.portfolio.positions = {pos.ticker: pos}
    eng._close(pos.ticker, 300.0, "STOP_LOSS", AT_10)          # a real -6% fall is still sold
    assert pos.ticker not in eng.portfolio.positions and len(eng.portfolio.trades) == 1


def test_a_sale_at_an_old_basis_price_on_the_day_of_the_restatement_is_held(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, _act(), _quotes(161.0))
    assert pos.qty == 200
    import trading.engine as engine_mod

    class Clock(datetime):
        @classmethod
        def utcnow(cls):
            return AT_10
    real = engine_mod.datetime
    engine_mod.datetime = Clock
    try:
        with pytest.raises(ValueError, match="^quote_stale_corporate_action"):
            eng._close(pos.ticker, 320.0, "TAKE_PROFIT", AT_10)   # a quote from before it
        eng._close(pos.ticker, 162.0, "TAKE_PROFIT", AT_10)
    finally:
        engine_mod.datetime = real
    assert pos.ticker not in eng.portfolio.positions


def test_a_judged_not_carried_out_verdict_travels_with_the_closed_trade(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, _act(), _quotes(318.0))
    eng._close(pos.ticker, 318.0, "OWNER_SELL", AT_10)
    check = eng.portfolio.trades[-1].trade_evidence["exit"]["corporate_action_check"]
    assert check[KEY]["state"] == "unconfirmed" and check[KEY]["ratio"] == 2.0


# ------------------------------------------------------ the exit pass --
def test_refresh_settles_the_action_on_its_own_quotes_before_the_stop(eng, monkeypatch):
    """The pass's own quotes confirm a real bonus before the stop sweep reads
    them: no fake -50% stop-loss."""
    import numpy as np
    import pandas as pd
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    lookup = lambda s: [_act()]                                      # noqa: E731
    monkeypatch.setattr("trading.corporate_actions.actions_for_many", lambda syms: {"BLSE": [_act()]})

    def frame():
        idx = pd.bdate_range(end=pd.Timestamp("2026-12-14"), periods=300)
        close = np.linspace(300.0, 320.0, 300)
        return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99,
                             "Close": close, "Volume": np.full(300, 5e6)}, index=idx)
    monkeypatch.setattr("trading.engine.fetch_daily",
                        lambda tickers, period="6mo": {t: frame() for t in
                                                       ([tickers] if isinstance(tickers, str) else tickers)})
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: _quotes(160.0, datetime.utcnow()))
    eng.refresh()
    assert eng.portfolio.trades == [] and pos.ticker in eng.portfolio.positions
    assert pos.qty == 200 and not any(e["action"] == "SELL" for e in eng.portfolio.decision_journal)
    assert lookup  # the engine read the stored rows, not this lambda
