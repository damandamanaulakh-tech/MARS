# NEW-03B — the two side writes of the book save get the 20 s limit

Owner order, 2 Dec 2026 night (MARS Upgrade Table row S33, Priority Sequence
goal R02): "OK" to "give the two database writes inside the book save the same
20-second limit and keep unsent work queued for the next save".

## Fault

NEW-03 (27 Nov) put a 20 s limit (`db.bounded`, `LOCKED_PATH_TIMEOUT_S`) on the
database calls made while the engine holds a lock: the book write, its archive
copy, the trade and journal archives and the scan's history read. Two more calls
run inside every book save and were left out:

- `db.save_validation_event` (the forward-validation export, called by
  `trading/forward_validation.flush` after an acknowledged book write);
- `db.archive_trade_evidence` (moves bulky trade evidence out of the book once it
  passes 3 MB, called from `state._archive_trade_overflow`).

Both run under the book lock. With no limit, a database that accepts a request
and then stops answering held the book lock for ever: the exit pass, the owner's
SELL button and the Buy Desk all wait on that lock. And the evidence pass asked
the database once per trade, so even with a limit one stalled save could cost
20 s for every trade over the cap.

## Change

- Both calls run inside `with bounded(...)`, the same 20 s limit as the book
  write. A timeout is caught by each call's own handler and returns False.
- `_archive_trade_overflow`: the first refused or timed-out evidence archive ends
  that save's pass (`break`). The evidence stays whole in the book and the next
  save starts again from the same record. A record with no exit id (which the
  archive refuses without asking the database) is skipped and never stops the
  records after it.
- `forward_validation.flush` already stopped at the first unacknowledged event
  and kept it queued; unchanged.
- Nothing about buying or selling changes. A failed side write does not mark the
  book unsaved: the book write itself was acknowledged, so buying is not paused
  for it (as before).

## Tests

`web/tests/test_book_save_side_writes_bounded_2026_12_03.py`: every database
call of the three shapes production sends carries the book-save deadline (read
from pymongo's own state) and it does not leak past the call - the evidence
archive, an event whose run manifest is new, and the usual event whose run is
already stored (`find_one` then `update_one`); a timed-out call still returns
False and raises nothing (a regression guard: the handlers existed before); one
failed archive stops the pass (one call, not three) and loses nothing; a record
with no exit id does not block the ones after it; a good save still archives
every record it needs to; the next save retries from the same record and each
record is sent once it lands. The NEW-03 syntax-tree pin
(`test_db_bounded_calls_2026_11_27.py`) now lists both calls. An independent
review (three readers, three skeptics per finding) found no defect in the
change; its notes on weak tests were applied (one call shape was unpinned).

## Limits

- The limit is pymongo's client-side deadline; it cannot be exercised against a
  real stalled server here. What is pinned is that the deadline is set during
  both calls.
- A database that is slow but answering in under 20 s per call is not affected.
