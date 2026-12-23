# OPS-05 — how big the stored data is, how fast it grows, a keep-rule for each kind, and a restore test (row D11)

MARS Upgrade Table row D11: approved ("Measure growth per collection, write a keep-rule per kind of data for your approval, and
prove one restore into a separate database."). 23 Dec 2026: "Keep shipping the pending approved".

## The gap

Nothing said how fast each kind of stored data grows, there was no keep-rule, and no copy had ever been proved to come back
whole. The sizes themselves were on /healthz only.

## Change (`web/storage_care.py`, Reports > Stored data)

- **Sizes and growth.** One reading an evening (21:40 IST) of every collection, kept for 120 days. The page shows the size now,
  the growth a day measured between readings of the last 30 days, and what a year of that would be. With one reading the
  growth reads "not known yet"; it is never guessed.
- **A proposed keep-rule for every collection**, with its reason. They are proposals. **Nothing is removed**: this row contains no
  code that can delete the app's data (pinned by a test on the source). Any removal is a change of its own.
- **The restore test**, by itself once a month at 21:40, or on the owner's tap outside market hours. The records no feed can give
  back (the book, closed trades, trade evidence, run settings, the last full day of the journal) are written to files; the
  files are loaded into a separate database; every record is compared byte for byte; that database is removed. The result is
  kept, journaled (RESTORE_TEST_PASSED / _FAILED) and shown. It only ever writes to, and removes, the database it made: one
  with that name that it did not make is left alone and the test refuses to run. The broker login is never copied.

## Measured, 23 Dec 2026 (/healthz, 09:49 IST)

| Kind | Size | Records | |
|---|---|---|---|
| Journal archive | 1,316 MB | 619,450 | 236 MB and 120,696 on 27 Nov: about 41 MB and 19,000 lines a day |
| Daily prices | 137 MB | 2,924 | |
| Decision records | 34 MB | 3,157 | |
| Trade evidence | 16 MB | 402 | |
| The book | 13 MB | 1 | |
| everything else | about 50 MB | | |

At that rate the journal archive alone reaches about 16 GB in a year. Nearly all of it is one line for each stock a scan looked at
and did not buy (94% on 26 Nov, RUN-20261126-01).

Restore test on a real MongoDB 8 server with a 12 MB book, 1,200 trades, 400 evidence records and 24,000 journal lines: 0.7 s,
9,791 records identical, source unchanged, nothing left behind, a foreign database of the same name refused and kept.

## Money impact

None. Nothing here reads or changes a trading rule, a holding or an order.

## Known limits

- The test proves that the copy, the files and the load are faithful for the records it covers. It is not a backup: the files
  are removed at the end and live on the same machine. A copy kept somewhere else is Atlas's own backup setting or a later row.
- Whether the live database user may create a second database is known only after the first live run; if not, the page says so.
- The first growth figure for kinds other than the journal needs two evenings.

## Tests

- `web/tests/test_storage_care_2026_12_23.py` (16). Mutation check: 27 of 27 guards caught.
- Full suite pending.
