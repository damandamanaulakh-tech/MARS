"""OWNER ORDER 2026-12-02 (table row S34, Priority Sequence goal R05).

After a database outage the restart compares the two books' journal times to
keep the newer one (XR-070). A time written with a zone ("+05:30", "Z") and one
written plain cannot be ordered in Python - the comparison raised TypeError,
the recovery stopped, and the book was never saved. Every time is now put
into one form (plain UTC) before it is compared.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from web import db, state
# the XR-070 rig: an isolated store, an outage book and a durable book
from web.tests.test_book_conflict_2026_11_27 import NOW, store, two_books  # noqa: F401

IST = timezone(timedelta(hours=5, minutes=30))


# ------------------------------------------------------------ one form

@pytest.mark.parametrize('raw, want', [
    ('2026-12-01T04:30:00', datetime(2026, 12, 1, 4, 30)),           # app's own form
    ('2026-12-01T10:00:00+05:30', datetime(2026, 12, 1, 4, 30)),     # IST offset
    ('2026-12-01T04:30:00Z', datetime(2026, 12, 1, 4, 30)),          # Z suffix
    ('2026-12-01T04:30:00+00:00', datetime(2026, 12, 1, 4, 30)),
    ('2026-12-01', datetime(2026, 12, 1)),                           # date only
    (datetime(2026, 12, 1, 10, 0, tzinfo=IST), datetime(2026, 12, 1, 4, 30)),
    (datetime(2026, 12, 1, 4, 30), datetime(2026, 12, 1, 4, 30)),    # from the database
])
def test_every_readable_form_becomes_plain_utc(raw, want):
    got = state._journal_time_utc(raw)
    assert got == want and got.tzinfo is None


@pytest.mark.parametrize('raw', [None, '', '   ', 'yesterday', 12345, {'a': 1},
                                 '2026-13-45T99:00:00'])
def test_an_unreadable_time_is_skipped_not_guessed(raw):
    assert state._journal_time_utc(raw) is None


def test_one_journal_mixing_both_forms_no_longer_crashes():
    journal = [{'ts': '2026-12-01T04:00:00'},
               {'ts': '2026-12-01T10:15:00+05:30'},     # 04:45 UTC - the newest
               {'ts': 'not a time'}, {'action': 'NO_TS'},
               {'ts': '2026-12-01T04:40:00Z'}]
    assert state._book_activity_ts(journal) == datetime(2026, 12, 1, 4, 45)


# ------------------------------------------------- across the two books

def _stamp(book, when):
    book['decision_journal'] = [{'ts': when, 'action': 'BUY', 'why': 'durable'}]


def test_a_zoned_durable_book_against_a_plain_session_book(tmp_path, monkeypatch, store):
    # session (plain UTC) acted at NOW; durable book acted 6 h earlier, in IST
    p, persisted = two_books(tmp_path, monkeypatch, store, session_newer=True)
    _stamp(persisted, (NOW - timedelta(hours=6)).replace(tzinfo=timezone.utc)
           .astimezone(IST).isoformat())
    monkeypatch.setattr(db, 'load_portfolio', lambda **kw: deepcopy(persisted))
    state.heal_after_reconnect()
    assert set(p.positions) == {'OUTAGE.NS'}           # the newer book is kept
    assert db.recovered_pending() is False             # recovery completed
    assert db.LAST_WRITE_ERROR is None
    assert set(store.book['positions']) == {'OUTAGE.NS'}


def test_an_ist_stamp_that_looks_later_but_is_earlier_loses(tmp_path, monkeypatch, store):
    """10:00 IST is 04:30 UTC: read as written it would beat a 05:00 UTC
    session; read properly it is older, and the session book is kept."""
    p, persisted = two_books(tmp_path, monkeypatch, store, session_newer=True)
    p.decision_journal = [{'ts': '2026-11-27T05:00:00', 'action': 'BUY', 'why': 's'}]
    _stamp(persisted, '2026-11-27T10:00:00+05:30')
    monkeypatch.setattr(db, 'load_portfolio', lambda **kw: deepcopy(persisted))
    state.heal_after_reconnect()
    assert set(p.positions) == {'OUTAGE.NS'} and p.cash == 222_222.0
    # kept by choice, not left behind by a refused recovery
    assert db.recovered_pending() is False
    assert [r['kept'] for r in p.decision_journal
            if r.get('action') == 'MONGO_RECOVERED_CONFLICT_RESOLVED'] == ['session']


def test_a_zoned_durable_book_that_really_is_newer_wins(tmp_path, monkeypatch, store):
    p, persisted = two_books(tmp_path, monkeypatch, store, session_newer=True)
    p.decision_journal = [{'ts': '2026-11-27T05:00:00', 'action': 'BUY', 'why': 's'}]
    _stamp(persisted, '2026-11-27T05:01:00Z')
    monkeypatch.setattr(db, 'load_portfolio', lambda **kw: deepcopy(persisted))
    state.heal_after_reconnect()
    assert set(p.positions) == {'OLD1.NS', 'OLD2.NS'}
    assert db.recovered_pending() is False


def test_the_same_moment_in_two_forms_is_a_tie_and_keeps_the_durable_copy(
        tmp_path, monkeypatch, store):
    p, persisted = two_books(tmp_path, monkeypatch, store, session_newer=True)
    p.decision_journal = [{'ts': '2026-11-27T04:30:00', 'action': 'BUY', 'why': 's'}]
    _stamp(persisted, '2026-11-27T10:00:00+05:30')
    monkeypatch.setattr(db, 'load_portfolio', lambda **kw: deepcopy(persisted))
    state.heal_after_reconnect()
    assert set(p.positions) == {'OLD1.NS', 'OLD2.NS'}
    assert db.recovered_pending() is False
    assert [r['kept'] for r in p.decision_journal
            if r.get('action') == 'MONGO_RECOVERED_CONFLICT_RESOLVED'] == ['database']


def test_a_heal_call_after_a_completed_recovery_changes_nothing(tmp_path, monkeypatch, store):
    p, persisted = two_books(tmp_path, monkeypatch, store, session_newer=True)
    _stamp(persisted, '2026-11-26T10:00:00+05:30')
    monkeypatch.setattr(db, 'load_portfolio', lambda **kw: deepcopy(persisted))
    state.heal_after_reconnect()
    assert db.recovered_pending() is False            # the first call completed it
    before = (set(p.positions), p.cash, len(store.archive))
    state.heal_after_reconnect()                       # nothing left to recover
    assert (set(p.positions), p.cash, len(store.archive)) == before
