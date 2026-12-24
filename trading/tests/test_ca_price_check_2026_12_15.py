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


#: a pass that asked for the holding's price and got none (row S7 part 2: only such a
#: pass, or one with a price, applies a ratio the price cannot tell)
NO_PRICE = qe.QuoteBatch({}, evidence={})


def _run(eng, act, quotes=None, now=AT_10, today=TODAY, asked=None):
    acts = act if isinstance(act, list) else [act]
    if asked is None and isinstance(quotes, qe.QuoteBatch) and not quotes:
        asked = list(eng.portfolio.positions)    # the pass asked for every holding
    return eng.apply_corporate_actions(today=today, actions_for=lambda s: acts, now=now,
                                       quotes=quotes, asked=asked)


def _journal(eng, action):
    return [e for e in eng.portfolio.decision_journal if e.get("action") == action]


# ----------------------------------------------------------------- rule --
def test_the_rule_decides_only_ratios_the_price_can_tell():
    assert ca.decisive(2.0) and ca.decisive(5.0) and ca.decisive(10.0) and ca.decisive(0.1)
    assert not ca.decisive(1.1) and not ca.decisive(1.25) and not ca.decisive(1.5)
    # the allowance grows with the sessions between the two prices
    assert ca.decisive(2.0, 1) and not ca.decisive(2.0, 2)
    assert ca.decisive(10.0, 3) and not ca.decisive(10.0, 4)
    # the verdict is the nearer basis: for a 1:1 bonus the line is 1/sqrt(2)
    # of the reference (-29.3%); review of 15 Dec: direction counts
    line = 100.0 / math.sqrt(2.0)
    assert ca.basis_verdict(2.0, 100.0, line * 0.99) == "moved"
    assert ca.basis_verdict(2.0, 100.0, line * 1.01) == "not_moved"
    assert ca.basis_verdict(2.0, 100.0, 51.0) == "moved"
    # a real rally of +60% is never read as a bonus the market carried out
    assert ca.basis_verdict(2.0, 100.0, 160.0) == "not_moved"
    # a consolidation (ratio 0.1) moves the price UP ten times
    assert ca.basis_verdict(0.1, 100.0, 990.0) == "moved"
    assert ca.basis_verdict(0.1, 100.0, 40.0) == "not_moved"
    # a normal session move never crosses the line of a decisive ratio
    m = ca.MAX_SESSION_MOVE_LOG
    for r in (1.8225, 2.0, 5.0, 10.0, 0.1, 1 / 1.8225):
        assert ca.decisive(r, 1)
        assert ca.basis_verdict(r, 100.0, 100.0 * math.exp(m) * 0.999) == "not_moved"
        assert ca.basis_verdict(r, 100.0, 100.0 * math.exp(-m) * 1.001) == "not_moved"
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
    # one reading on the old basis is not yet a verdict (it can be the
    # official close before the first trade): two different prices are
    rec = pos.ca_pending[KEY]
    assert rec["state"] == "waiting" and rec["seen_old"] == [318.0]
    assert _journal(eng, "CORPORATE_ACTION_UNCONFIRMED") == []
    t2, t3 = AT_10 + timedelta(minutes=30), AT_10 + timedelta(minutes=60)
    assert _run(eng, _act(), _quotes(319.0, t2), now=t2) == []
    assert pos.ca_pending[KEY]["state"] == "unconfirmed" and pos.ca_pending[KEY]["last"]["quote"] == 319.0
    assert _run(eng, _act(), _quotes(318.5, t3), now=t3) == []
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
    assert _run(eng, _act(ratio=1.5, subject="Bonus 1:2")) == [] and pos.qty == 100        # its price has not been asked yet
    applied = _run(eng, _act(ratio=1.5, subject="Bonus 1:2"), NO_PRICE)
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
    # ... on its last session the quote-less first call of a pass still waits
    # (review of 15 Dec: it must not pre-empt the pass's own quotes) ...
    assert _run(eng, act, today=last, now=datetime(2026, 12, 21, 5, 0)) == []
    # ... and the pass's own call, with no price for the name, applies the
    # company's ratio
    applied = _run(eng, act, qe.QuoteBatch({}), today=last, now=datetime(2026, 12, 21, 5, 0))
    assert len(applied) == 1 and pos.qty == 5000
    assert applied[0]["price_check"]["status"] == "window_end_unpriced"
    assert "5-session window" in applied[0]["why"]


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
    assert pos.session_marks["2026-12-16"] == 317.0
    # the day after, the reference has rolled to the last old-basis price
    # (16 Dec), and a price that halved from it applies the action
    nxt2 = datetime(2026, 12, 17, 4, 30)
    applied = _run(eng, _act(), _quotes(158.0, nxt2), now=nxt2, today=date(2026, 12, 17))
    assert len(applied) == 1 and pos.qty == 200
    assert applied[0]["price_check"]["status"] == "confirmed"
    assert applied[0]["price_check"]["ref_day"] == "2026-12-16"


def test_a_held_action_leaving_its_window_is_named_not_carried_out_once(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, _act(), _quotes(318.0))
    _run(eng, _act(), _quotes(319.0, AT_10 + timedelta(minutes=30)), now=AT_10 + timedelta(minutes=30))
    assert pos.ca_pending[KEY]["state"] == "unconfirmed"
    later = date(2026, 12, 22)                   # EX no longer in the 5-session window
    assert EX not in ca.recent_sessions(later)
    # a call with no quotes settles nothing (review of 15 Dec, round 2) ...
    _run(eng, _act(), today=later, now=datetime(2026, 12, 22, 5, 0))
    assert pos.ca_pending[KEY]["state"] == "unconfirmed"
    # ... the pass's own call does, once
    _run(eng, _act(), qe.QuoteBatch({}), today=later, now=datetime(2026, 12, 22, 5, 0))
    _run(eng, _act(), qe.QuoteBatch({}), today=later, now=datetime(2026, 12, 22, 5, 30))
    assert pos.ca_pending[KEY]["state"] == "expired" and pos.qty == 100
    assert len(_journal(eng, "CORPORATE_ACTION_NOT_CARRIED_OUT")) == 1


def test_a_waiting_action_never_priced_in_its_window_is_applied_on_the_company_ratio(eng):
    """Review of 15 Dec: a halted name (no trade all window) left unapplied met
    the old levels with the new price once trading resumed - the BLSE fault.
    The owner's S7 rule: the price could not tell, so the company's ratio."""
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    pos.ca_pending = {KEY: {"state": "waiting", "ratio": 2.0, "ex_date": EX, "subject": "Bonus 1:1",
                            "kind": "bonus", "symbol": "BLSE", "ref_price": 320.0, "ref_day": "2026-12-14"}}
    # a mark taken after the ex-date's open while the action was open: the
    # conflict filter kept it on the old basis, so it is divided, not dropped
    pos.last_mark = {"price": 320.0, "source": "quote_response",
                     "received_at": "2026-12-18T05:00:00+00:00", "asof": None, "provider_time": None}
    later = date(2026, 12, 22)
    assert _run(eng, [], today=later, now=datetime(2026, 12, 22, 5, 0)) == []     # no quotes: waits
    applied = _run(eng, [], qe.QuoteBatch({}), today=later, now=datetime(2026, 12, 22, 5, 0))
    assert len(applied) == 1 and pos.qty == 200 and pos.entry_price == 160.0
    assert applied[0]["price_check"]["status"] == "window_end_unpriced"
    assert applied[0]["price_check"]["late"] is True
    assert "after its 5-session window ended" in applied[0]["why"]
    assert pos.ca_pending[KEY]["state"] == "applied" and KEY in pos.ca_applied
    assert pos.last_mark["price"] == 160.0
    assert _run(eng, [], qe.QuoteBatch({}), today=later, now=datetime(2026, 12, 22, 5, 30)) == []   # once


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
    assert pos.qty == 200 and pos.ca_pending["BLSE|2026-12-17"]["state"] == "duplicate"
    assert pos.ca_pending["BLSE|2026-12-17"]["duplicate_of"] == [KEY]


def test_the_fallback_never_applies_a_second_row_with_the_same_ratio(eng):
    """A small-ratio revised row cannot be judged by the price at all: it is
    held (named as a likely duplicate), never applied a second time; a second
    action with a different ratio is applied as before."""
    pos = _pos(marks={})
    eng.portfolio.positions = {pos.ticker: pos}
    first = _act(ratio=1.5, subject="Bonus 1:2")
    again = _act(ratio=1.5, ex="2026-12-17", subject="Bonus 1:2")
    other = _act(ratio=1.25, ex="2026-12-17", subject="Bonus 1:4")
    assert len(_run(eng, first, NO_PRICE)) == 1 and pos.qty == 150
    day = datetime(2026, 12, 17, 5, 0)
    assert _run(eng, [first, again], NO_PRICE, today=date(2026, 12, 17), now=day) == []
    assert pos.qty == 150 and pos.ca_pending["BLSE|2026-12-17"]["duplicate_of"] == [KEY]
    assert pos.ca_pending["BLSE|2026-12-17"]["state"] == "duplicate"
    line = _journal(eng, "CORPORATE_ACTION_UNCONFIRMED")[-1]
    assert "revised ex-date" in line["why"]
    eng.portfolio.positions = {}
    pos2 = _pos(marks={})
    eng.portfolio.positions = {pos2.ticker: pos2}
    _run(eng, first, NO_PRICE)
    assert len(_run(eng, [first, other], NO_PRICE, today=date(2026, 12, 17), now=day)) == 1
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
    assert eng._held_for_later(ValueError("quote_stale_corporate_action:pending"))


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
    with pytest.raises(ValueError, match="^quote_stale_corporate_action:applied_today$"):
        eng._close(pos.ticker, 320.0, "TAKE_PROFIT", AT_10)       # a quote from before it
    # the guard reads the booking's own day (review of 15 Dec): the next day
    # the same price is no longer refused on that ground
    nxt = datetime(2026, 12, 16, 4, 30)
    assert ca.price_conflict(pos, 320.0, "2026-12-16") is None
    eng._close(pos.ticker, 162.0, "TAKE_PROFIT", AT_10)
    assert pos.ticker not in eng.portfolio.positions


def test_a_judged_not_carried_out_verdict_travels_with_the_closed_trade(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, _act(), _quotes(318.0))
    _run(eng, _act(), _quotes(319.0, AT_10 + timedelta(minutes=30)), now=AT_10 + timedelta(minutes=30))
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
    monkeypatch.setattr("trading.corporate_actions.actions_for_many", lambda syms, *a: {"BLSE": [_act()]})

    def frame():
        idx = pd.bdate_range(end=pd.Timestamp("2026-12-14"), periods=300)
        close = np.linspace(300.0, 320.0, 300)
        return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99,
                             "Close": close, "Volume": np.full(300, 5e6)}, index=idx)
    monkeypatch.setattr("trading.engine.fetch_daily",
                        lambda tickers, period="6mo": {t: frame() for t in
                                                       ([tickers] if isinstance(tickers, str) else tickers)})
    calls = []
    monkeypatch.setattr("trading.corporate_actions.actions_for_many",
                        lambda syms, *a: calls.append(list(syms)) or {"BLSE": [_act()]})
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: _quotes(160.0, AT_10))
    import trading.engine as engine_mod

    class Clock(datetime):                       # 10:00 IST on the ex-date, whatever today is
        @classmethod
        def utcnow(cls):
            return AT_10
    monkeypatch.setattr(engine_mod, "datetime", Clock)
    eng.refresh()
    assert eng.portfolio.trades == [] and pos.ticker in eng.portfolio.positions
    assert pos.qty == 200 and not any(e["action"] == "SELL" for e in eng.portfolio.decision_journal)
    line = _journal(eng, "CORPORATE_ACTION_APPLIED")[-1]
    assert line["price_check"]["status"] == "confirmed" and line["price_check"]["quote"] == 160.0
    assert calls and calls[0] == ["BLSE.NS"]     # the engine read the stored rows


# ------------------------------------------ review of 15 Dec (each finding) --
MON, TUE, WED = date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 16)


def _at(d, hh=4, mm=30):
    return datetime(d.year, d.month, d.day, hh, mm)


def test_a_late_action_under_a_revised_ex_date_is_applied_once(eng):
    """Reviewer's case: an old row ex Mon held 'not moved' Mon and Tue, the
    revised row ex Wed, the market acts on Wed: one restatement, not two."""
    pos = _pos(marks={"2026-12-11": 320.0}, entry_date=datetime(2026, 12, 1, 4, 0))
    eng.portfolio.positions = {pos.ticker: pos}
    old, revised = _act(ex="2026-12-14"), _act(ex="2026-12-16")
    for d, px in ((MON, 319.0), (TUE, 321.0)):
        assert _run(eng, [old], _quotes(px, _at(d)), now=_at(d), today=d) == []
    applied = _run(eng, [old, revised], _quotes(161.0, _at(WED)), now=_at(WED), today=WED)
    assert len(applied) == 1 and pos.qty == 200 and pos.entry_price == 160.0
    assert pos.ca_pending["BLSE|2026-12-16"]["state"] == "duplicate"
    # every mark held at the apply was on the old basis and is restated
    assert pos.session_marks["2026-12-15"] == 160.5 and pos.session_marks["2026-12-14"] == 159.5


def test_once_the_price_says_not_moved_the_company_ratio_never_overrules_it(eng):
    """Reviewer's case: held 'not moved' on Mon, no price at all on Tue, then
    two sessions separate Wed from the last mark - the fallback used to apply."""
    pos = _pos(marks={"2026-12-11": 320.0}, entry_date=datetime(2026, 12, 1, 4, 0))
    eng.portfolio.positions = {pos.ticker: pos}
    act = _act(ex="2026-12-14")
    _run(eng, act, _quotes(319.0, _at(MON)), now=_at(MON), today=MON)
    _run(eng, act, _quotes(318.5, _at(MON, 5, 0)), now=_at(MON, 5, 0), today=MON)
    assert pos.ca_pending["BLSE|2026-12-14"]["state"] == "unconfirmed"
    assert _run(eng, act, now=_at(WED), today=WED) == []
    assert _run(eng, act, _quotes(320.0, _at(WED)), now=_at(WED), today=WED) == []
    assert pos.qty == 100 and pos.ca_pending["BLSE|2026-12-14"]["state"] == "unconfirmed"
    # and the price, not the gap, still decides: a halved price two sessions on applies it
    applied = _run(eng, act, _quotes(160.0, _at(WED, 5, 0)), now=_at(WED, 5, 0), today=WED)
    assert len(applied) == 1 and applied[0]["price_check"]["status"] == "confirmed"


def test_a_rally_the_wrong_way_is_never_read_as_the_split(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    # +45%: beyond one session's allowance, so the round-1 band read it as
    # 'moved' and applied the bonus; it is nearer the old basis
    assert _run(eng, _act(), _quotes(465.0)) == []
    assert pos.qty == 100 and pos.ca_pending[KEY]["state"] in ca.UNRESOLVED
    cons = _act(ratio=0.1, kind="consolidation", subject="Consolidation Re 1 To Rs 10")
    pos2 = _pos(ticker="BLSE.NS")
    eng.portfolio.positions = {pos2.ticker: pos2}
    assert _run(eng, cons, _quotes(224.0)) == []                   # a -30% fall, not x10
    assert pos2.qty == 100 and pos2.ca_pending[KEY]["state"] in ca.UNRESOLVED


def test_an_unchanged_last_price_is_no_evidence_and_the_window_end_applies_the_ratio(eng):
    """Reviewer's case: a halted name's LTP stuck at the pre-ex trade read
    'not moved' every day and the real split expired as not carried out."""
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    act = _act(ratio=50.0, kind="split", subject="Fv Split Rs.50 To Re.1")   # decisive all window
    assert _run(eng, act, _quotes(320.0)) == []                    # equals the mark: no trade since
    assert pos.ca_pending[KEY]["state"] == "waiting"
    assert _journal(eng, "CORPORATE_ACTION_UNCONFIRMED") == []
    last = date(2026, 12, 21)
    applied = _run(eng, act, _quotes(320.0, _at(last)), now=_at(last), today=last)
    assert len(applied) == 1 and applied[0]["price_check"]["status"] == "window_end_unpriced"
    assert pos.qty == 5000


def test_the_duplicate_check_is_bounded_to_a_few_sessions(eng):
    """Reviewer's case: a 1:1 bonus applied in June made a genuine December
    2:1 split read as its duplicate, held, and then sold for a fake stop."""
    pos = _pos(marks={}, entry_date=datetime(2026, 5, 1, 4, 0))
    pos.ca_pending = {"BLSE|2026-06-15": {"state": "applied", "ratio": 2.0, "ex_date": "2026-06-15"}}
    eng.portfolio.positions = {pos.ticker: pos}
    applied = _run(eng, _act())                                    # no reference: company ratio
    assert len(applied) == 1 and pos.qty == 200
    assert applied[0]["price_check"]["status"] == "no_reference"


@pytest.fixture()
def frozen(monkeypatch):
    """The engine's clock at 10:00 IST on the ex-date, whatever today is
    (review of 15 Dec, round 2: these tests read the real clock)."""
    import trading.engine as engine_mod

    class Clock(datetime):
        @classmethod
        def utcnow(cls):
            return AT_10
    monkeypatch.setattr(engine_mod, "datetime", Clock)


def test_a_price_that_shows_an_open_action_is_kept_out_of_the_pass(eng, frozen):
    """Reviewer's case: while a real split waits, the scan marked the
    unadjusted holding at the new price and latched the kill switch."""
    from trading import portfolio_marks as pm
    pos = _pos()
    pos.last_mark = {"price": 320.0, "source": "quote_response",
                     "received_at": "2026-12-14T09:55:00+00:00", "asof": None, "provider_time": None}
    pos.ca_pending = {KEY: {"state": "waiting", "ratio": 2.0, "ex_date": EX, "subject": "Bonus 1:1"}}
    eng.portfolio.positions = {pos.ticker: pos}
    q = {pos.ticker: 160.0}                                       # a plain price: never decides
    eng._absorb_corporate_actions("scan_quotes", q)
    assert q == {} and pos.qty == 100
    held = _journal(eng, "CORPORATE_ACTION_PRICE_HELD")
    assert len(held) == 1 and held[0]["reason"] == "pending"
    marks = pm.collect(eng.portfolio, {pos.ticker: 160.0}, {}, {}, AT_10)
    assert marks[pos.ticker] == 320.0 and pos.last_mark["price"] == 320.0
    # a price on the holding's own basis passes
    q2 = {pos.ticker: 318.0}
    eng._absorb_corporate_actions("scan_quotes", q2)
    assert q2 == {pos.ticker: 318.0}


def test_a_refetched_price_on_the_other_basis_never_replaces_the_pass_quote(eng, monkeypatch, frozen):
    pos = _pos()
    pos.ca_pending = {KEY: {"state": "unconfirmed", "ratio": 2.0, "ex_date": EX, "subject": "Bonus 1:1"}}
    eng.portfolio.positions = {pos.ticker: pos}
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: _quotes(160.0, datetime.utcnow()))
    prices = _quotes(318.0, datetime.utcnow())
    eng._refetch_quotes([pos.ticker], prices)
    assert prices[pos.ticker] == 318.0


def test_no_mark_is_recorded_before_the_open_or_on_the_other_basis(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, [], _quotes(321.0, PRE_OPEN), now=PRE_OPEN)
    assert EX not in pos.session_marks                             # yesterday's price, pre-open
    pos.ca_pending = {KEY: {"state": "unconfirmed", "ratio": 2.0, "ex_date": EX, "subject": "Bonus 1:1"}}
    _run(eng, [], {pos.ticker: 160.0})                             # a price that cannot decide
    assert EX not in pos.session_marks and pos.qty == 100
    # with the rows unreadable, the open record is still judged from itself:
    # an executable halved price applies it, and its mark is on the new basis
    applied = _run(eng, [], _quotes(160.0))
    assert len(applied) == 1 and pos.qty == 200 and pos.session_marks[EX] == 160.0


def test_a_pre_open_old_price_is_no_verdict(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    assert _run(eng, _act(), _quotes(321.0, PRE_OPEN), now=PRE_OPEN) == []
    assert KEY not in pos.ca_pending and _journal(eng, "CORPORATE_ACTION_UNCONFIRMED") == []


def test_a_holding_sold_before_the_apply_lock_is_not_restated(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    eng.portfolio.positions = {}                                   # sold meanwhile (S12)
    cash = eng.portfolio.cash
    assert eng._ca_apply_one(pos.ticker, pos, _act(), {"status": "confirmed"}, AT_10) is None
    assert pos.qty == 100 and eng.portfolio.cash == cash
    assert _journal(eng, "CORPORATE_ACTION_APPLIED") == []


def test_a_published_record_is_never_changed_in_place(eng):
    """Every record published to pos.ca_pending is snapshotted at the moment it
    is published; none may change afterwards (a save may be reading it)."""
    import copy
    published = []

    class Spy(PaperPosition):
        def __setattr__(self, name, value):
            if name == "ca_pending" and isinstance(value, dict):
                published.extend((rec, copy.deepcopy(rec)) for rec in value.values()
                                 if isinstance(rec, dict))
            super().__setattr__(name, value)
    pos = Spy(**{f: getattr(_pos(), f) for f in ("ticker", "qty", "entry_price", "entry_date", "sector",
                                                 "peak_price", "entry_score", "reasoning", "stop_price",
                                                 "target_price", "mode")})
    pos.session_marks = {"2026-12-14": 320.0}
    eng.portfolio.positions = {pos.ticker: pos}
    for i, px in enumerate((318.0, 319.0, 318.5)):
        t = AT_10 + timedelta(minutes=30 * i)
        _run(eng, _act(), _quotes(px, t), now=t)
    assert pos.ca_pending[KEY]["state"] == "unconfirmed" and len(published) >= 3
    for rec, snap in published:
        assert rec == snap


def test_a_duplicate_leaving_its_window_is_named_as_one(eng):
    pos = _pos()
    pos.ca_pending = {"BLSE|2026-12-17": {"state": "duplicate", "ratio": 2.0, "ex_date": "2026-12-17",
                                          "subject": "Bonus 1:1", "duplicate_of": [KEY]}}
    eng.portfolio.positions = {pos.ticker: pos}
    later = date(2026, 12, 28)
    _run(eng, [], qe.QuoteBatch({}), today=later, now=_at(later))
    assert pos.ca_pending["BLSE|2026-12-17"]["state"] == "duplicate_closed" and pos.qty == 100
    line = _journal(eng, "CORPORATE_ACTION_DUPLICATE_CLOSED")
    assert len(line) == 1 and "same action" in line[0]["why"]
    assert _journal(eng, "CORPORATE_ACTION_NOT_CARRIED_OUT") == []


def test_the_confirmed_line_names_the_reference_day(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    applied = _run(eng, _act(), _quotes(161.0))
    assert "on 2026-12-14, the last price on the old basis" in applied[0]["why"]


def test_apply_replaces_the_record_and_never_changes_the_published_one():
    pos = _pos()
    rec = {"state": "waiting", "ratio": 2.0, "ex_date": EX, "subject": "Bonus 1:1"}
    pos.ca_pending = {KEY: rec}
    ca.apply_to_position(pos, _act())
    assert rec["state"] == "waiting"                      # the object a save may be reading
    assert pos.ca_pending[KEY]["state"] == "applied" and pos.ca_pending[KEY] is not rec


def test_the_booking_guard_reads_the_booking_day_not_the_real_clock(eng):
    """Review of 15 Dec: the guard read datetime.utcnow(), so its day was the
    real one whatever the booking's time."""
    pos = _pos(qty=200, entry_price=160.0, stop_price=152.0, target_price=192.0, peak_price=165.0)
    pos.ca_applied = ["BLSE|2027-01-05"]
    pos.ca_pending = {"BLSE|2027-01-05": {"state": "applied", "check": "confirmed", "ratio": 2.0,
                                          "ex_date": "2027-01-05", "applied_day": "2027-01-05",
                                          "ref_price": 320.0, "ref_day": "2027-01-04"}}
    eng.portfolio.positions = {pos.ticker: pos}
    with pytest.raises(ValueError, match="^quote_stale_corporate_action:applied_today$"):
        eng._close(pos.ticker, 320.0, "TAKE_PROFIT", datetime(2027, 1, 5, 4, 30))
    assert eng.portfolio.trades == []



# ------------------------------------------ review of 15 Dec, round 2 --
THU, DEC24 = date(2026, 12, 17), date(2026, 12, 24)


def test_an_open_action_never_goes_silent_after_a_day_with_no_price(eng):
    """Reviewer's case: 'unconfirmed' Tue, no price Wed, Thu 160: the
    allowance used to widen with the gap, the conflict test fell silent, the
    stop sweep sold the unadjusted holding at 160 and the 160 became the
    reference. Now the price keeps deciding."""
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, _act(), _quotes(321.5))
    _run(eng, _act(), _quotes(320.9, AT_10 + timedelta(minutes=30)), now=AT_10 + timedelta(minutes=30))
    assert pos.ca_pending[KEY]["state"] == "unconfirmed"
    assert ca.price_conflict(pos, 160.0, "2026-12-17") == "pending"
    with pytest.raises(ValueError, match="^quote_stale_corporate_action:pending$"):
        eng._close(pos.ticker, 160.0, "STOP_LOSS", _at(THU))
    applied = _run(eng, _act(), _quotes(160.0, _at(THU)), now=_at(THU), today=THU)
    assert len(applied) == 1 and pos.qty == 200 and "2026-12-17" in pos.session_marks
    assert pos.session_marks["2026-12-17"] == 160.0 and eng.portfolio.trades == []


def test_one_reading_near_the_old_price_is_no_verdict(eng):
    """Reviewer's case: the 09:15 LTP is the official close (321.5), not the
    15:35 mark (320): one reading is not 'not carried out'."""
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, _act(), _quotes(321.5))
    assert pos.ca_pending[KEY]["state"] == "waiting"
    assert _journal(eng, "CORPORATE_ACTION_UNCONFIRMED") == []
    applied = _run(eng, _act(), _quotes(160.5, AT_10 + timedelta(minutes=30)), now=AT_10 + timedelta(minutes=30))
    assert len(applied) == 1 and pos.qty == 200


def test_a_halted_name_whose_price_never_changes_takes_the_company_ratio(eng):
    """Reviewer's case: the stuck last trade (320.35) differs from the last
    mark (320.10): it was read 'not moved' and expired; the real split then
    met the old stop at the new price."""
    pos = _pos(marks={"2026-12-14": 320.10})
    eng.portfolio.positions = {pos.ticker: pos}
    act = _act(ratio=10.0, kind="split", subject="Fv Split Rs.10 To Re.1")
    for d in (date(2026, 12, 15), date(2026, 12, 16), date(2026, 12, 17), date(2026, 12, 18)):
        _run(eng, act, _quotes(320.35, _at(d)), now=_at(d), today=d)
        assert pos.ca_pending[KEY]["state"] == "waiting"
    last = date(2026, 12, 21)
    applied = _run(eng, act, _quotes(320.35, _at(last)), now=_at(last), today=last)
    assert len(applied) == 1 and applied[0]["price_check"]["status"] == "window_end_unpriced"
    assert _journal(eng, "CORPORATE_ACTION_NOT_CARRIED_OUT") == []


def test_two_waiting_rows_for_one_action_are_applied_once_after_their_window(eng):
    """Reviewer's case: a 1:10 split and its revised row both 'waiting', the
    app down past both windows: both used to be applied late (qty x100)."""
    pos = _pos(marks={"2026-12-11": 1000.0}, entry_price=1000.0, stop_price=950.0,
               target_price=1200.0, peak_price=1010.0)
    rows = [_act(ratio=10.0, ex="2026-12-14", kind="split", subject="Fv Split Rs.10 To Re.1"),
            _act(ratio=10.0, ex="2026-12-16", kind="split", subject="Fv Split Rs.10 To Re.1")]
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, rows, now=_at(date(2026, 12, 16)), today=date(2026, 12, 16))
    assert {r["state"] for r in pos.ca_pending.values()} == {"waiting"}
    applied = _run(eng, rows, qe.QuoteBatch({}), now=_at(DEC24), today=DEC24)
    assert len(applied) == 1 and pos.qty == 1000
    assert pos.ca_pending["BLSE|2026-12-16"]["state"] == "duplicate"
    _run(eng, rows, qe.QuoteBatch({}), now=_at(DEC24, 5, 0), today=DEC24)
    assert pos.ca_pending["BLSE|2026-12-16"]["state"] == "duplicate_closed" and pos.qty == 1000


def test_the_first_day_after_deploy_uses_the_last_mark_as_reference(eng):
    """Reviewer's case: every holding has no session marks on the day this
    deploys; the last mark received before 09:00 IST is on the old basis."""
    pos = _pos(marks={})
    pos.last_mark = {"price": 320.0, "source": "quote_response",
                     "received_at": "2026-12-14T10:05:00+00:00", "asof": None, "provider_time": None}
    eng.portfolio.positions = {pos.ticker: pos}
    assert _run(eng, _act(), _quotes(318.0)) == [] and pos.qty == 100
    applied = _run(eng, _act(), _quotes(160.0, AT_10 + timedelta(minutes=30)), now=AT_10 + timedelta(minutes=30))
    assert applied[0]["price_check"]["status"] == "confirmed"
    assert applied[0]["price_check"]["ref_price"] == 320.0 and pos.qty == 200


def test_an_action_the_previous_build_applied_counts_for_the_duplicate_check(eng):
    pos = _pos(marks={}, qty=200, entry_price=160.0, stop_price=152.0, target_price=192.0)
    pos.ca_applied = ["BLSE|2026-12-14"]                # applied before this build: no record
    eng.portfolio.positions = {pos.ticker: pos}
    rows = [_act(ex="2026-12-14"), _act(ex="2026-12-16")]
    day = _at(WED)
    assert _run(eng, rows, now=day, today=WED) == []
    assert pos.qty == 200 and pos.ca_pending["BLSE|2026-12-16"]["state"] == "duplicate"



def test_a_batch_for_other_names_settles_nothing_for_this_one(eng):
    """Completeness check, round 2: a batch that carries only another
    holding's quote (an intraday square-off, an owner sale) is no evidence
    about this holding at the end of its window."""
    pos = _pos()
    act = _act(ratio=50.0, kind="split", subject="Fv Split Rs.50 To Re.1")
    pos.ca_pending = {KEY: {"state": "waiting", "ratio": 50.0, "ex_date": EX, "subject": act["subject"],
                            "kind": "split", "symbol": "BLSE"}}
    eng.portfolio.positions = {pos.ticker: pos}
    last = date(2026, 12, 21)
    other = _quotes(100.0, _at(last), ticker="XXX.NS")
    assert _run(eng, act, other, now=_at(last), today=last, asked=["XXX.NS"]) == []
    assert pos.qty == 100 and pos.ca_pending[KEY]["state"] == "waiting"
    # the call that asked for BLSE and got nothing settles it on the company ratio
    applied = _run(eng, act, qe.QuoteBatch({}), now=_at(last), today=last, asked=["BLSE.NS"])
    assert len(applied) == 1 and pos.qty == 5000


def test_a_price_back_at_the_reference_is_no_evidence(eng):
    """After a first reading, a price exactly at the reference is the last
    price unchanged since that mark - not a second trade on the old basis."""
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, _act(), _quotes(321.5))
    t2 = AT_10 + timedelta(minutes=30)
    _run(eng, _act(), _quotes(320.0, t2), now=t2)
    assert pos.ca_pending[KEY]["state"] == "waiting"


def test_an_unconfirmed_action_with_no_reference_left_is_never_applied_on_the_ratio(eng):
    pos = _pos(marks={})
    pos.ca_pending = {KEY: {"state": "unconfirmed", "ratio": 2.0, "ex_date": EX, "subject": "Bonus 1:1",
                            "kind": "bonus", "symbol": "BLSE"}}
    eng.portfolio.positions = {pos.ticker: pos}
    assert _run(eng, _act()) == [] and pos.qty == 100


def test_an_old_price_on_the_restatement_day_is_never_a_mark(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, _act(), _quotes(161.0))
    assert pos.qty == 200 and pos.session_marks[EX] == 161.0
    t2 = AT_10 + timedelta(minutes=30)
    _run(eng, _act(), _quotes(320.0, t2), now=t2)                  # a quote from before it
    assert pos.session_marks[EX] == 161.0


def test_a_mark_from_the_pre_open_is_no_reference():
    """From ~09:08 the pre-open match already trades on the new basis: only a
    mark received before 09:00 IST on the ex-date is certainly the old one."""
    pos = _pos(marks={})
    pos.last_mark = {"price": 160.0, "source": "quote_response",
                     "received_at": "2026-12-15T03:40:00+00:00", "asof": None, "provider_time": None}
    assert ca.old_basis_mark(pos, EX) is None and ca.reference_mark(pos, _act(), EX) is None
    pos.last_mark["received_at"] = "2026-12-15T03:20:00+00:00"
    assert ca.old_basis_mark(pos, EX) == ("2026-12-15", 160.0)


def test_a_price_that_confirms_an_action_after_its_window_is_named_late(eng):
    pos = _pos()
    pos.ca_pending = {KEY: {"state": "waiting", "ratio": 2.0, "ex_date": EX, "subject": "Bonus 1:1",
                            "kind": "bonus", "symbol": "BLSE"}}
    eng.portfolio.positions = {pos.ticker: pos}
    later = date(2026, 12, 22)
    applied = _run(eng, [], _quotes(161.0, _at(later)), now=_at(later), today=later)
    assert applied[0]["price_check"]["status"] == "confirmed" and applied[0]["price_check"]["late"] is True
