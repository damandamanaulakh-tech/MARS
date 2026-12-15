"""Row S21 (owner "OK", EXR-03): on an ex-date, a price older than the
restatement must not meet the restated levels.

Row S20 settles a split/bonus the price can tell. Where it cannot - a small
bonus (1:2), a reference two sessions old, or no reference at all - the owner's
S7 rule applies it on the company's ratio at the first pass after 09:15. The
next quote can still be yesterday's undivided trade (no trade yet today, or a
halted name): against the halved target it read TAKE_PROFIT at about +50% on a
1:2 bonus (reproduced 15 Dec, the S21 map). These tests pin the hold: a price
still at the pre-ex level is kept out of every exit, mark and check until the
first price on the new basis, and a real loss is never held.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from trading import corporate_actions as ca
from trading import quote_evidence as qe
from trading.paper import PaperPosition
from trading.tests.test_ca_price_check_2026_12_15 import (  # noqa: F401
    AT_10, EX, KEY, PRE_OPEN, _act, _journal, _quotes, _run, eng)

BONUS_1_2 = dict(ratio=1.5, subject="Bonus 1:2")


def _pos(**kw):
    d = dict(ticker="BLSE.NS", qty=300, entry_price=880.0, entry_date=datetime(2026, 12, 1, 4, 0),
             sector="IT", peak_price=905.0, entry_score=70.0, reasoning="fixture",
             stop_price=836.0, target_price=1056.0, mode="nifty200_momentum")
    d.update(kw)
    p = PaperPosition(**d)
    p.session_marks = {"2026-12-14": 905.0}
    return p


def _applied(eng, **act):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    applied = _run(eng, _act(**(act or BONUS_1_2)))
    assert len(applied) == 1
    return pos, applied[0]


def test_a_stale_undivided_price_is_kept_out_of_the_pass_and_refused_at_booking(eng):
    pos, line = _applied(eng)
    assert line["price_check"]["status"] == "not_decisive" and pos.qty == 450
    assert round(pos.target_price, 2) == 704.0
    batch = _quotes(905.0)
    eng._absorb_corporate_actions("refresh_quotes", batch)
    assert pos.ticker not in batch and pos.ticker not in batch.evidence
    held = _journal(eng, "CORPORATE_ACTION_PRICE_HELD")
    assert len(held) == 1 and held[0]["reason"] == "unproven" and "row S21" in held[0]["why"]
    with pytest.raises(ValueError, match="^quote_stale_corporate_action:unproven$"):
        eng._close(pos.ticker, 905.0, "TAKE_PROFIT", AT_10)
    assert eng.portfolio.trades == [] and pos.qty == 450


def test_the_first_price_on_the_new_basis_lifts_the_hold(eng):
    pos, _ = _applied(eng)
    batch = _quotes(604.0)
    eng._absorb_corporate_actions("refresh_quotes", batch)
    assert batch[pos.ticker] == 604.0
    assert pos.ca_pending[KEY]["proven_at"] and pos.ca_pending[KEY]["proven_price"] == 604.0
    assert ca.price_conflict(pos, 905.0, EX) is None       # proven: prices are used again


def test_a_real_loss_is_never_held(eng):
    pos, _ = _applied(eng)
    crash = round(pos.entry_price * 0.8, 2)                 # -20% on the new basis
    assert ca.price_conflict(pos, crash, EX) is None
    eng._close(pos.ticker, crash, "STOP_LOSS", AT_10)
    assert pos.ticker not in eng.portfolio.positions and eng.portfolio.trades[-1].qty == 450


def test_a_halted_name_is_still_held_the_next_morning(eng):
    pos, _ = _applied(eng)
    nxt = datetime(2026, 12, 16, 4, 30)
    batch = _quotes(905.0, nxt)
    eng._absorb_corporate_actions("refresh_quotes", batch)
    # the adjuster's own clock is the real one here; the conflict itself is
    # read for the next day directly
    assert ca.price_conflict(pos, 905.0, "2026-12-16") == "unproven"
    assert ca.price_conflict(pos, 905.0, "2027-01-20") == "unproven"     # no time lift


def test_with_no_session_mark_the_last_mark_received_before_the_pre_open_is_the_reference(eng):
    pos = _pos()
    pos.session_marks = {}
    pos.last_mark = {"price": 905.0, "source": "quote_response",
                     "received_at": "2026-12-14T10:00:00+00:00", "asof": None, "provider_time": None}
    eng.portfolio.positions = {pos.ticker: pos}
    applied = _run(eng, _act(**BONUS_1_2))                  # 1:2 bonus, no session mark
    assert applied[0]["price_check"]["status"] == "not_decisive" and pos.qty == 450
    rec = pos.ca_pending[KEY]
    assert rec["ref_price"] == 905.0 and rec["ref_day"] == "2026-12-14"
    assert ca.price_conflict(pos, 905.0, EX) == "unproven"
    assert ca.price_conflict(pos, 600.0, EX) is None


def test_with_no_old_basis_price_at_all_nothing_is_held(eng):
    """The stated limit: no session mark and no mark received before 09:00 IST
    on the ex-date - the company's ratio is applied and no price can be told."""
    pos = _pos()
    pos.session_marks = {}
    pos.last_mark = {"price": 905.0, "source": "quote_response",
                     "received_at": "2026-12-15T03:40:00+00:00", "asof": None, "provider_time": None}
    eng.portfolio.positions = {pos.ticker: pos}
    applied = _run(eng, _act(**BONUS_1_2))
    assert applied[0]["price_check"]["status"] == "not_decisive" and pos.qty == 450
    assert ca.price_conflict(pos, 905.0, EX) is None


def test_the_freshest_old_basis_price_is_the_reference(eng):
    """A session mark two sessions old against a last mark from yesterday's
    close: yesterday's is the stale price a quote would repeat."""
    pos = _pos()
    pos.session_marks = {"2026-12-11": 860.0}
    pos.last_mark = {"price": 905.0, "source": "quote_response",
                     "received_at": "2026-12-14T10:00:00+00:00", "asof": None, "provider_time": None}
    eng.portfolio.positions = {pos.ticker: pos}
    applied = _run(eng, _act(**BONUS_1_2))
    assert applied[0]["price_check"]["status"] == "not_decisive"
    assert applied[0]["price_check"]["ref_price"] == 860.0          # what the check read
    assert pos.ca_pending[KEY]["ref_price"] == 905.0                # the freshest old price


def test_a_mark_from_the_pre_open_is_not_an_old_basis_price():
    pos = _pos()
    pos.last_mark = {"price": 452.0, "source": "quote_response",
                     "received_at": "2026-12-15T03:40:00+00:00", "asof": None, "provider_time": None}
    assert ca.old_basis_mark(pos, EX) is None               # 09:10 IST: may be the new basis
    pos.last_mark["received_at"] = "2026-12-15T03:20:00+00:00"   # 08:50 IST: yesterday's
    assert ca.old_basis_mark(pos, EX) == ("2026-12-15", 452.0)


def test_on_apply_a_pre_open_mark_is_dropped_not_divided_again():
    """The U4 remnant: a mark seen 09:00-09:15 on the ex-date can already be the
    pre-open match on the new basis; dividing it read the holding at a quarter."""
    pos = _pos()
    pos.session_marks = {}
    pos.last_mark = {"price": 452.0, "source": "quote_response",
                     "received_at": "2026-12-15T03:40:00+00:00", "asof": None, "provider_time": None}
    ca.apply_to_position(pos, _act())
    assert pos.last_mark == {}
    pos2 = _pos()
    pos2.last_mark = {"price": 905.0, "source": "quote_response",
                      "received_at": "2026-12-15T03:20:00+00:00", "asof": None, "provider_time": None}
    ca.apply_to_position(pos2, _act())
    assert pos2.last_mark["price"] == 452.5


def test_a_bonus_too_small_to_tell_is_never_held(eng):
    pos, line = _applied(eng, ratio=1.05, subject="Bonus 1:20")
    assert line["price_check"]["status"] == "not_decisive"
    assert ca.price_conflict(pos, 905.0, EX) is None


def test_a_confirmed_action_is_not_this_rule(eng):
    pos = _pos()
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, _act(), _quotes(452.0))                       # S20 confirms a 1:1 bonus
    assert pos.ca_pending[KEY]["check"] == "confirmed"
    assert not ca.unproven_old_price(pos.ca_pending[KEY], 905.0)


def test_a_refetched_stale_price_never_replaces_the_pass_quote(eng, monkeypatch):
    pos, _ = _applied(eng)
    monkeypatch.setattr("trading.engine.routed_fetch_quotes",
                        lambda tickers, upstox_client=None: _quotes(905.0, datetime.utcnow()))
    prices = _quotes(600.0, datetime.utcnow())
    eng._refetch_quotes([pos.ticker], prices)
    assert prices[pos.ticker] == 600.0


def test_the_proof_replaces_the_record(eng):
    pos, _ = _applied(eng)
    before = pos.ca_pending[KEY]
    snap = dict(before)
    assert ca.prove_new_basis(pos, 604.0, EX, AT_10.isoformat())
    assert before == snap and pos.ca_pending[KEY] is not before
    assert not ca.prove_new_basis(pos, 600.0, EX, AT_10.isoformat())      # once
