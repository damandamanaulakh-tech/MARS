# XR-070B — the two-book recovery reads every journal time in one form

Owner order, 2 Dec 2026 night (MARS Upgrade Table row S34, Priority Sequence
goal R05): "OK, I don't know much for this" to "recovery after a database outage
turns every journal time into one form before comparing, so it cannot crash".

## Fault

When a restart meets two books (the one the session traded on during a database
outage and the durable copy), XR-070 keeps the one whose journal acted last
(`state._resolve_book_conflict`, owner decision 27 Nov). It read each journal
time with `datetime.fromisoformat` and compared them as written. The app writes
most stamps as plain UTC, but a stamp carrying a zone ("...+05:30", "...Z") can
sit in the same journal or the other book. Python refuses to order a zoned time
against a plain one: `TypeError: can't compare offset-naive and offset-aware
datetimes` (reproduced). The error escaped `heal_after_reconnect` into the
save-retry job (`scheduler._portfolio_save_retry`), and every retry hit it again:
the recovery never completed, the save guard kept refusing the book
(`recovered_pending`), and new buys stayed paused.

## Change

- `state._journal_time_utc(raw)`: a zoned time is moved to UTC and its zone
  dropped; a plain time is read as UTC, as the app writes it; a datetime handed
  back by the database is accepted; anything unreadable is skipped, never
  guessed at.
- `_book_activity_ts` reads every stamp through it, so both books' "last action"
  times are in one form before `_resolve_book_conflict` compares them.
- Unchanged: a tie keeps the durable copy; a book with no readable time is not
  guessed between (the old refuse-and-journal path); both books are filed away
  before either is chosen.

## Tests

`web/tests/test_book_conflict_mixed_times_2026_12_03.py`: every readable form
(plain, +05:30, Z, +00:00, date only, zoned and plain datetimes) becomes plain
UTC; unreadable values are skipped; one journal mixing both forms no longer
crashes and finds the true newest; the fault itself shown on the plain library;
across two books - a zoned durable book against a plain session book completes
the recovery; an IST stamp that looks later but is earlier loses; a zoned book
that really is newer wins; the same moment in two forms is a tie and keeps the
durable copy; a second recovery after the first changes nothing. The XR-070
tests (`test_book_conflict_2026_11_27.py`) are unchanged and still pass.

## Limits

No money rule changes. Runtime proof needs a real outage with two books; the
journal line `MONGO_RECOVERED_CONFLICT_RESOLVED` shows which was kept and both
"last action" times in UTC.
