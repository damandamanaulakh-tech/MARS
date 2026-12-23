# OPS-05 — how big the stored data is, how fast it grows, a keep-rule for each kind, and a restore test (row D11)

MARS Upgrade Table row D11: approved ("Measure growth per collection, write a keep-rule per kind of data for your approval, and
prove one restore into a separate database."). 23 Dec 2026: "Keep shipping the pending approved".

## The gap

Nothing said how fast each kind of stored data grows, there was no keep-rule, and no copy had ever been proved to come back
whole. The sizes themselves were on /healthz only.

## Change (`web/storage_care.py`, Reports > Stored data)

- **Sizes and growth.** One reading an evening (21:40 IST) of every collection, kept for 120 days. The page shows the size now,
  the growth a day measured between readings of the last 30 days, and what a year of that would be. With one reading the
  growth reads "not known yet"; it is never guessed. Sizes are read in bytes (the server cuts scaled figures to whole MB), only
  growth is projected, and the book has no yearly figure (one document, 16 MB at most).
- **A proposed keep-rule for every collection**, with its reason. They are proposals. **Nothing is removed**: this row contains no
  code that can delete the app's data (pinned by a test on the source). Any removal is a change of its own.
- **The restore test**, by itself once a month at 21:40, or on the owner's tap (not between 08:30 and 15:45 on a trading day). The records no feed can give
  back (the book, older filed books, closed trades, trade evidence, decision records, run settings, and the last full day that has
  journal lines) are written to files; the
  files are loaded into a separate database; every record is compared byte for byte; that database is removed. The result is
  kept, journaled (RESTORE_TEST_PASSED / _FAILED) and shown. It only ever writes to, and removes, the database it made: one
  with that name that it did not make is left alone and the test refuses to run. A run marks the database as its own: a second copy of the app waits, and a run that died
  is cleared after 30 minutes. Each read of the live database uses its index order and stops at 60 seconds. The broker login is
  never copied.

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

Restore test on a real MongoDB 8 server: a 12 MB book, 3,000 decision records and one journal day of 14,000 lines out of 196,000 in
0.7 s, all identical, source unchanged, nothing left behind, a foreign database of the same name refused and kept, two runs at
once: one passes, the other waits. The journal day reads 14,000 rows to return 14,000; the first version walked all 196,000.

## Money impact

None. Nothing here reads or changes a trading rule, a holding or an order.

## Known limits

- The test proves that the copy, the files and the load are faithful for the records it covers. It is not a backup: the files
  are removed at the end and live on the same machine. A copy kept somewhere else is Atlas's own backup setting or a later row.
- Whether the live database user may create a second database is known only after the first live run; if not, the page says so.
- The first growth figure for kinds other than the journal needs two evenings.

## Independent review (23 Dec: a reviewer on a live-size copy, then a skeptic)

Seven points, all fixed: the journal day was read by walking the whole archive (620,000 rows for 19,000; an estimated minutes of
disk work on the live server); one failed settings read could wipe the stored readings or the date of the last pass; sizes cut
to whole MB; a shrinking collection projected below zero; two copies of the app failing each other's test; a quiet weekend
making the test check no journal line; decision records and older books left out of the copy.

## Tests

- `web/tests/test_storage_care_2026_12_23.py` (21). Mutation check: 39 of 39 guards caught.
- Full local suite 5,695 passed, none failed.

## Deployment

PR damandamanaulakh-tech/MARS#282 squash-merged 21:52 IST 23 Dec 2026 under the owner's standing go of 23 Dec ("Keep shipping the pending
approved"). All 12 CI checks passed on 4f99ce7; full local suite 5,695 passed; market closed, both rotations complete, no job running,
write_error None, pending exports 0. Main = `fa47f989c88e3a7860badc25a75a651ee93ff66c`. Live 21:54 IST: `/healthz` `build_commit` = `fa47f989c88e3a7860badc25a75a651ee93ff66c`,
book save confirmed 21:54:08 IST by the new process, write_error None, pending exports 0. Still to see: the first sizes read on the live
database, and the first restore test. The keep-rules wait for the owner's approval; nothing is deleted before that.
