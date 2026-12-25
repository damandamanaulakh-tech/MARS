# NEW-56 — scan refusals older than 90 days go into a file, the file is checked, then they leave the journal (row S57)

Owner, 25 Dec 2026, asked how long MARS should keep the lines of stocks a scan looked at and did not buy: **"keep 90 days"**. This is the
journal's rule of row D11 (OPS-05), approved. The other proposals on Reports > Stored data are still proposals.

## The gap

The journal archive holds one line for every stock at every scan: 1,402 MB and 695,113 lines on 25 Dec 2026 (236 MB on 27 Nov; both without
their index), about 41 MB a day, about 15 GB a year. Nearly all of it is the scans' own lines: `SCAN_DECISION` was 94% of the bytes on 26 Nov (RUN-20261126-01; that
figure includes the few buys and owner orders written with the same action).

## Change

`web/journal_files.py`, every evening at 23:10 IST, one India day at a time:

1. **Write** the day's refusals to a file (JSON text, one line per decision, compressed with xz), kept in the database (`journal_files`: one
   record a day; `journal_file_parts`: the file in pieces of 4 MB). A form that does not give back exactly the same bytes is not used; a line
   that has no such form stays in the journal, and Reports and the journal say how many.
2. **Check**: the file is read back from the database and compared, byte for byte and in order, with the lines still in the journal.
3. **Remove** exactly those lines, 500 at a time, after the file's size and fingerprint were read once more to the end.

The state of the day is stored between the steps. A run that dies while writing starts that day again; a checked file is never written again,
only read. Any doubt (a line that differs, a missing or changed piece, pieces without their record) leaves that day as it is and goes on with the
next day; the journal says why once, Reports shows it until it is over, and every evening tries again. One copy of the app at a time (a lease of 30 minutes); a copy that lost its turn
stops without a word, the other one does the work. Every file has its own id, in its record and in its pieces: a run can replace only a record
that still names the unfinished file it read, and clear only that file's pieces, so a copy that slept can never touch a finished file. All of it
is asked of the primary and acknowledged by the majority of the cluster. No new day is started after 10 minutes.

**What can go:** only a line that is a scan's or Ocean's own decision (`SCAN_DECISION`, path `scan` or `ocean`) that ended `blocked`,
`unavailable` or `not_selected`, whose India day ended more than 90 full days ago. **What always stays:** every buy, sale, exit check, stop
change, order, the owner's own buys and refusals of them, strategy batches, imports, and every other kind of line.

**Reports > Stored data** names the next day to go and its evening, lists the files by month with a download (owner only; the days of a month
are one file, `mars_scan_refusals_2026-11.jsonl.xz`; each day can be downloaded alone as well), and shows why a run stopped. The files stay in the
database for good; a download is a copy. `journal_files.put_back` puts a day's lines back byte for byte, for a repair by hand. The saved page of a
decision that went says where it is. `/healthz` `journal_files` shows the last run since the app started. The monthly restore test now copies the
list of files and the newest file too, and every evening a thirtieth of all stored files is read again to its end: one that is no longer whole is
named on Reports and in the journal. A removal is told in the journal even when the app ended before it could say so.

**When:** these lines exist since 12 Nov 2026 (row SEQ-03), so nothing is 90 days old yet. The first day to go is 12 Nov 2026, on the evening of
**11 Feb 2027**; after that one day an evening.

## Measured

A real MongoDB 8 server; the lines are 196 real ones (the engine over the committed 191-stock panel), repeated with new ids and scores.

- One day of 19,000 refusals with 17 other lines and 300 of the next day: file, check and removal in 24 s, 14 MB of extra memory, exactly the
  19,000 gone. 40,000 lines on one processor core beside the running app: 45 s, 33 MB, the web pages were not slower (a reviewer's measurement).
- File size: 130 bytes a line with the repeats, 180 to 250 with the numbers varied: 3.5 to 5 MB for 19,000 lines, about a tenth of what the lines
  take in the journal, or about 1.2 to 1.7 GB a year.
- The lines of 12 to 20 Nov 2026 were stored before the packed form and carry the server's own ids: they come out like all others, only the id
  is written differently, and go back byte for byte.
- At the pace since 27 Nov the journal reaches about 4 GB at the end of February, at the faster pace of 23 to 25 Dec about 5 GB a month later; from
  then on only the lines that stay add to it. Journal and files together then grow by about 2 to 3 GB a year in place of about 15.
- A full month is several GB once unpacked: pandas needs about 2.5 GB of memory for each day opened at once, and 0.5 GB when it reads in parts,
  which is what Reports tells the owner to do.

## Money impact

None. No trading rule, holding or order reads these lines.

## Known limits

- MongoDB reuses the freed space but does not give it back to the disk, so the figure Atlas bills by does not shrink.
- A stock a scan refused and the owner then bought by hand: the buy keeps its own full record, but the scan's line it points to
  (`selection_reference`) moves to the file with the others, and its page then says where it is.
- A file harmed between its check and the end of the removal is the one case in which a run can lose lines (a finished file harmed later is what
  the monthly reading looks for). The app then says how many lines the file had and how many of that day are in the journal; the way back is a copy
  of the file or the database's own backup. A checked day whose file is harmed stays as it is until then, and Reports names it as the next day.
- A run that ends at the wrong moment while starting a day again can leave the pieces of the abandoned file behind, up to 5 MB; nothing reads or
  clears them.
- A line that reaches the archive more than 90 days late (a spill file replayed months afterwards) stays in the journal.
- The other lines (about 6% of the bytes) are kept for good and go on growing.
- A removed line cannot be found by its id on the Decisions page any more, only in the file.
- The files live in the same database as the journal. A copy kept elsewhere is the owner's download or Atlas's own backup.

## Tests

`web/tests/test_journal_files_2026_12_25.py` (97), on a small stand-in in CI and, with `SB_TEST_MONGO` set, the same 97 on a real MongoDB 8, alone
and as a replica set; `web/tests/test_storage_care_2026_12_23.py` (22, one new).

## Independent review (25 Dec, two rounds: losing a line, living inside the app, is every sentence true; then the steps and the words again; a skeptic each time)

No reviewer could make a run lose a line: killed or cut off before and after each of its database calls, forced step-downs and a stopped replica on a
three-server cluster, three copies at once. One dangerous case was found by a reviewer and by the author at the same time: a copy of the app that
slept through another's whole turn, more than 30 minutes, could have cleared the finished file. Fixed by the file ids above and tested at each call;
the skeptic tried the same fix on 5,900 combinations of killed, sleeping and overlapping runs and lost nothing.
Also fixed: the form of the November lines, the download line that could not open a month, a page that said "no file yet" when the list could not be
read, stored files that nobody would have read again until a download, a removal that could go untold, an old error that stayed after a clean run, server names in the open health page, a damaged day that blocked its whole month, and tests that did
not notice a weaker question to the database.

The second round replayed 19,000 more combinations (killed, sleeping, up to four overlapping runs, writes applied twice behind a cut line) on the
corrected version and lost nothing. Its points, all fixed or stated as limits: one day that cannot be done held up all later days and the reading
again; a finding could go untold or be told every evening; a harmed first piece stopped the run without naming the day; the page calmed the owner
when lines of a harmed file were gone; the test that lists every removal call did not count them.

A last look at that version found nothing that loses a line, and nine small points, fixed: a stuck day that was never told when the app ended at the
wrong moment, or told again whenever another day joined it; a copy that lost its turn in the middle of a day went on to the next; harmed text just
before a step of the unpacker ended the run without naming the day; a count and a date range that could mislead.

On the final version: 18,509 replayed combinations of killed, sleeping and overlapping runs, no line lost; 105 steps broken on purpose, one at a
time, every one noticed by a test.

## Deployment

PR damandamanaulakh-tech/MARS#298, all 12 CI checks passed on head `9133762`; merged 15:59 IST 25 Dec 2026 as main = `3f249c6ddbf745979f1ca1ae7381ae7170da6f59`, live 16:00 IST
(`/healthz build_commit`, save 16:00:44 IST, write_error None, pending 0). `/healthz journal_files` then read `keep_days` 90, `first_removal` 2027-02-11,
`last_run` null (no evening run since the start-up). Still to be seen on the live app: the 23:10 IST run of 25 Dec, which has nothing to remove, and the
first removal, the evening of 11 Feb 2027.

First evening run, 25 Dec 2026, 23:10 IST (read from `/healthz` at 23:25 IST): no day was due, no line was removed, no error; first removal 11 Feb 2027.
