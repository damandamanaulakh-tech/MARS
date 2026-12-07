"""OWNER ORDER 2026-12-02 (table row S33, Priority Sequence goal R02).

Two database writes run inside every book save, while the book lock is held:
the forward-validation export and the trade-evidence archive. NEW-03
(27 Nov) gave the book write itself a 20 s limit; these two had none, so one
stalled request could hold the book lock for ever. They now share the same
limit, and one failed evidence archive stops that save's pass instead of
trying every remaining trade (up to 20 s each) under the lock.
"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from web import db
# the isolated book of the SEQ-03 evidence tests (no production writes)
from web.tests.test_decision_evidence_2026_11_11 import NOW, book  # noqa: F401


# ------------------------------------------------------------ the limit

# The three call shapes production sends: the evidence archive; a validation
# event whose run manifest is not stored yet (update_one on validation_runs,
# then on validation_events); and the usual per-event shape, whose run is
# already stored (find_one on validation_runs, then update_one on events).
SHAPES = {
    'evidence': lambda: db.archive_trade_evidence({'trade_id': 't', 'exit': {'id': 'x1'}}),
    'event_with_new_run': lambda: db.save_validation_event({
        '_id': 'e1', 'kind': 'entry', 'observed_at': 'now',
        'run': {'id': 'r1', 'settings': {'mode': 'swing'}}}),
    'event_with_stored_run': lambda: db.save_validation_event({
        '_id': 'e2', 'kind': 'equity', 'observed_at': 'now', 'run': {'id': 'r1'}}),
}


@pytest.mark.parametrize('shape', sorted(SHAPES))
def test_every_database_call_of_both_side_writes_carries_the_deadline(monkeypatch, shape):
    import pymongo._csot as csot
    seen = []

    def spy(name):
        def call(*a, **k):
            seen.append((name, csot.get_timeout()))
            return {'_id': 'r1'} if name == 'find_one' else SimpleNamespace(acknowledged=True)
        return call

    class Coll:
        update_one = staticmethod(spy('update_one'))
        find_one = staticmethod(spy('find_one'))
    monkeypatch.setattr(db, '_CONNECTED', True)
    monkeypatch.setattr(db, '_DB', SimpleNamespace(
        trade_evidence=Coll(), validation_runs=Coll(), validation_events=Coll()))
    assert csot.get_timeout() is None
    assert SHAPES[shape]() is True
    want = {'evidence': ['update_one'], 'event_with_new_run': ['update_one', 'update_one'],
            'event_with_stored_run': ['find_one', 'update_one']}[shape]
    assert [n for n, _ in seen] == want, seen
    assert all(t == db.LOCKED_PATH_TIMEOUT_S for _, t in seen), seen
    assert csot.get_timeout() is None, "the limit must not leak past the call"


@pytest.mark.parametrize('shape', sorted(SHAPES))
def test_a_timed_out_side_write_still_reports_false_and_raises_nothing(monkeypatch, shape):
    """A regression guard, not proof of the change: each call already had its
    own handler. It pins that the limit's timeout is caught there and never
    escapes into the book save."""
    from pymongo.errors import NetworkTimeout

    def stall(*a, **k):
        raise NetworkTimeout('timed out')

    class Coll:
        update_one = staticmethod(stall)
        find_one = staticmethod(stall)
    monkeypatch.setattr(db, '_CONNECTED', True)
    monkeypatch.setattr(db, '_DB', SimpleNamespace(
        trade_evidence=Coll(), validation_runs=Coll(), validation_events=Coll()))
    assert SHAPES[shape]() is False


# ------------------------------------------------------- one failure stops

def _three_closed_trades(e):
    for tk in ('BBB.NS', 'CCC.NS'):
        e._open({'ticker': tk, 'score': 80., 'reasoning': 'fixture'}, 10, 100., NOW)
    for tk in ('AAA.NS', 'BBB.NS', 'CCC.NS'):
        e._close(tk, 105., 'OWNER_SELL', NOW)
    assert len(e.portfolio.trades) == 3


def _save_with(monkeypatch, e, archive):
    monkeypatch.setattr('trading.paper.TRADES_BYTES_CAP', 1)
    monkeypatch.setattr(db, 'closed_history_policy', lambda: {})
    monkeypatch.setattr(db, 'is_connected', lambda: True)
    monkeypatch.setattr(db, 'archive_trade_evidence', archive)
    monkeypatch.setattr(db, 'save_portfolio', lambda doc: True)
    return e.portfolio.save()


def test_one_failed_evidence_archive_stops_the_pass(book, monkeypatch):
    e, _ = book
    _three_closed_trades(e)
    before = [deepcopy(t.trade_evidence) for t in e.portfolio.trades]
    calls = []
    assert _save_with(monkeypatch, e, lambda ev: calls.append(ev['trade_id']) or False)
    # before the change this asked the database once per trade (3 x 20 s)
    assert len(calls) == 1
    # nothing is lost: every record stays whole in the book for the next save
    assert [t.trade_evidence for t in e.portfolio.trades] == before


def test_a_record_with_no_exit_id_never_blocks_the_ones_after_it(book, monkeypatch):
    e, _ = book
    _three_closed_trades(e)
    first = e.portfolio.trades[0]
    first.trade_evidence = {k: v for k, v in first.trade_evidence.items() if k != 'exit'}
    asked = []

    def archive(ev):
        asked.append(ev['trade_id'])
        return True
    assert _save_with(monkeypatch, e, archive)
    rest = [t.trade_evidence for t in e.portfolio.trades[1:]]
    assert len(asked) == 2 and all(ev.get('archived') for ev in rest)
    assert not first.trade_evidence.get('archived')


def test_a_good_save_still_archives_every_trade_it_needs_to(book, monkeypatch):
    e, _ = book
    _three_closed_trades(e)
    asked = []
    assert _save_with(monkeypatch, e, lambda ev: asked.append(ev['trade_id']) or True)
    assert len(asked) == 3
    assert all(t.trade_evidence.get('archived') for t in e.portfolio.trades)


def test_the_next_save_retries_and_each_record_is_sent_once_it_lands(book, monkeypatch):
    """A failed archive leaves the book saved (buying is not paused for it);
    the next save retries from the same record and nothing is sent twice
    once acknowledged (the archive itself is keyed by exit id)."""
    e, _ = book
    _three_closed_trades(e)
    answers = iter([False, True, True, True])
    sent = []

    def archive(ev):
        sent.append(ev['exit']['id'])
        return next(answers)
    assert _save_with(monkeypatch, e, archive) is True       # the book itself saved
    assert len(sent) == 1
    assert _save_with(monkeypatch, e, archive) is True
    assert all(t.trade_evidence.get('archived') for t in e.portfolio.trades)
    # first record asked twice (refused, then acknowledged), the others once
    assert sent[0] == sent[1] and len(sent) == 4 and len(set(sent)) == 3
    assert _save_with(monkeypatch, e, archive) is True       # a third save sends nothing
    assert len(sent) == 4
