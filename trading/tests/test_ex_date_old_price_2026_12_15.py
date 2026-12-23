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

import math

from datetime import date, datetime, timedelta

import pytest

from trading import corporate_actions as ca
from trading import quote_evidence as qe
from trading.paper import PaperPosition
from trading.tests.test_ca_price_check_2026_12_15 import (  # noqa: F401
    AT_10, EX, KEY, NO_PRICE, PRE_OPEN, _act, _journal, _quotes, _run, eng)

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
    applied = _run(eng, _act(**(act or BONUS_1_2)), NO_PRICE)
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
    """A next-morning pass driven on its own clock: the stale price is still
    the old one, held out of the pass and refused at booking."""
    pos, _ = _applied(eng)
    nxt = datetime(2026, 12, 16, 4, 30)
    batch = _quotes(905.0, nxt)
    eng.apply_corporate_actions(today=date(2026, 12, 16), now=nxt, actions_for=lambda s: [],
                                quotes=batch, asked=[pos.ticker])
    held = eng._drop_ca_conflicts(batch, nxt, "refresh_quotes")
    assert held == {pos.ticker: "unproven"} and pos.ticker not in batch
    assert not pos.ca_pending[KEY].get("proven_at")
    with pytest.raises(ValueError, match="^quote_stale_corporate_action:unproven$"):
        eng._close(pos.ticker, 905.0, "TAKE_PROFIT", nxt)
    assert ca.price_conflict(pos, 905.0, "2027-01-20") == "unproven"     # no time lift


def test_with_no_session_mark_the_last_mark_received_before_the_pre_open_is_the_reference(eng):
    pos = _pos()
    pos.session_marks = {}
    pos.last_mark = {"price": 905.0, "source": "quote_response",
                     "received_at": "2026-12-14T10:00:00+00:00", "asof": None, "provider_time": None}
    eng.portfolio.positions = {pos.ticker: pos}
    applied = _run(eng, _act(**BONUS_1_2), NO_PRICE)                  # 1:2 bonus, no session mark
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
    applied = _run(eng, _act(**BONUS_1_2), NO_PRICE)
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
    applied = _run(eng, _act(**BONUS_1_2), NO_PRICE)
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


@pytest.mark.parametrize("ratio, held", [(1.5, True), (1.45, True), (1.4, False), (1.3333, False),
                                         (0.69, True), (0.75, False)])
def test_only_ratios_whose_line_lies_beyond_a_real_ex_date_move_are_held(ratio, held):
    """The line between the bases (sqrt of the ratio) must lie beyond the
    biggest real ex-date move (20%, ASSUMED from the S20 map); below that a
    real price can cross it (review of 15 Dec: the 3% band held real prices)."""
    assert ca.HOLD_RATIO_LOG == pytest.approx(2 * math.log(1.2))
    rec = {"state": "applied", "check": "not_decisive", "ratio": ratio, "ref_price": 900.0}
    assert ca.unproven_old_price(rec, 900.0) is held


def test_a_stale_price_away_from_a_stale_reference_does_not_prove_itself(eng):
    """Review of 15 Dec: the app's last price was 905 at 13:00; the close it
    never saw was 940. The stale 940 at 09:16 used to 'prove' the new basis
    (more than 3% away) and sold as TAKE_PROFIT."""
    pos, _ = _applied(eng)
    batch = _quotes(940.0)
    eng._absorb_corporate_actions("refresh_quotes", batch)
    assert pos.ticker not in batch and not pos.ca_pending[KEY].get("proven_at")
    with pytest.raises(ValueError, match=":unproven$"):
        eng._close(pos.ticker, 940.0, "TAKE_PROFIT", AT_10)


def test_a_stored_close_counts_only_from_before_the_ex_date(eng):
    """Review of 15 Dec: the ex-date's 08:30 top-up can store back-adjusted
    bars; a stored close received that morning is no old-basis price."""
    pos = _pos()
    pos.last_mark = {"price": 603.33, "source": "stored_close", "asof": "2026-12-14",
                     "received_at": "2026-12-15T03:15:00+00:00", "provider_time": None}
    assert ca.old_basis_mark(pos, EX) is None
    pos.last_mark["received_at"] = "2026-12-14T12:00:00+00:00"
    assert ca.old_basis_mark(pos, EX) == ("2026-12-14", 603.33)
    pos.last_mark.update(asof="2026-12-15", received_at="2026-12-14T12:00:00+00:00")
    assert ca.old_basis_mark(pos, EX) is None


@pytest.mark.parametrize("seen, expected", [(905.0, 603.33), (603.0, 603.0)])
def test_a_mark_the_restatement_drops_is_kept_on_the_new_basis(eng, seen, expected):
    """Review of 15 Dec: a mark seen after 09:00 on the ex-date was dropped and,
    with the old price held out, the holding had no mark at all (every scan
    entry and the kill switch wait for a full set of marks)."""
    pos = _pos()
    pos.last_mark = {"price": seen, "source": "quote_response",
                     "received_at": "2026-12-15T03:40:00+00:00", "asof": None, "provider_time": None}
    eng.portfolio.positions = {pos.ticker: pos}
    _run(eng, _act(**BONUS_1_2), NO_PRICE)
    assert pos.last_mark["price"] == pytest.approx(expected, abs=0.01)
    assert KEY in pos.last_mark["corporate_actions"]


def test_the_hold_lifts_with_a_journal_line(eng):
    pos, _ = _applied(eng)
    eng._absorb_corporate_actions("refresh_quotes", _quotes(604.0))
    seen = _journal(eng, "CORPORATE_ACTION_NEW_BASIS_SEEN")
    assert len(seen) == 1 and seen[0]["key"] == KEY and seen[0]["price"] == 604.0
    assert seen[0]["ref_price"] == 905.0


def test_two_old_prices_after_the_ex_date_name_the_action_suspect(eng):
    """A row applied on the ratio that the market did not carry out: prices keep
    trading on the old basis. The hold stands (the restated quantity at the old
    price would be a false sale) and the owner is told once."""
    pos, _ = _applied(eng)
    for i, px in enumerate((906.0, 910.0, 912.0)):
        t = datetime(2026, 12, 16, 4, 30) + timedelta(minutes=30 * i)
        eng.apply_corporate_actions(today=date(2026, 12, 16), now=t, actions_for=lambda s: [],
                                    quotes=_quotes(px, t), asked=[pos.ticker])
        if i == 0:                                   # one old price is no evidence
            assert not pos.ca_pending[KEY].get("suspect_at")
            assert not _journal(eng, "CORPORATE_ACTION_SUSPECT")
    lines = _journal(eng, "CORPORATE_ACTION_SUSPECT")
    assert len(lines) == 1 and "looks not carried out" in lines[0]["why"]
    assert pos.ca_pending[KEY]["suspect_at"] and ca.price_conflict(pos, 912.0, "2026-12-16") == "unproven"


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


def test_two_old_prices_on_the_ex_date_itself_are_no_evidence(eng):
    """Before a name's first trade on the ex-date its LTP is yesterday's last
    trade, which differs from yesterday's stored close: two different old
    prices that day are no sign the action was not carried out."""
    pos, _ = _applied(eng)
    for i, px in enumerate((905.0, 907.5)):
        t = AT_10 + timedelta(minutes=30 * i)
        eng.apply_corporate_actions(today=date.fromisoformat(EX), now=t, actions_for=lambda s: [],
                                    quotes=_quotes(px, t), asked=[pos.ticker])
    assert len(pos.ca_pending[KEY].get("held_prices") or []) == 2
    assert not pos.ca_pending[KEY].get("suspect_at")
    assert not _journal(eng, "CORPORATE_ACTION_SUSPECT")


def test_a_price_before_the_ex_date_proves_nothing(eng):
    pos, _ = _applied(eng)
    day_before = (date.fromisoformat(EX) - timedelta(days=1)).isoformat()
    assert ca.prove_new_basis(pos, 604.0, day_before, AT_10.isoformat()) == []
    assert not pos.ca_pending[KEY].get("proven_at")
    assert ca.prove_new_basis(pos, 604.0, EX, AT_10.isoformat()) == [KEY]
