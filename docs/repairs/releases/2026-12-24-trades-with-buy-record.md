# NEW-53 — closed trades with their segment and stored buy record, as one download (row S55)

Owner, 24 Dec 2026: "For new formula integration we need to make formula web and run on the closed trades which will assist me to review and
revise the changes. For that you give file to download the closed trades, full 100% formula and other requirements and will run in colab".

## Changes

- **Reports > "trades with buy record.json"** (`web/trades_full.py`), made when the owner presses download: every closed trade, the archived
  ones first, one trade a line, with
  - the facts of the plain Trades download (times in UTC, as there) and the buy's notes;
  - its segment, read the way the app itself reads it (`measured_kelly.trade_category`); "other" where the record does not say;
  - what the app stored when it bought it: each check the buy went through with its value and pass mark, the parts of its score where the
    scan stored them, its stop and target and how each was set, its size record, the price and bar it was judged on;
  - the changes of its stop, target or quantity afterwards that the app still keeps (the newest 32, or 8 KB), each with what stood before
    and after and what decided it (an alarm's reading), the number of older ones left out, and the log of stop moves (the newest 64);
  - what the app stored when it sold it: the trigger, the stop, target and highest price at that moment, and the result;
  - whether the record was found: "stored", "sale only" (held from before the app kept records, sold after), "none" (a trade from before
    the app kept records) or "not found";
  - at the top: how many trades have a record, each segment's own eight numbers (stop, target, trail, score floor, holding limit, score-decay
    mark, the two timing marks) with the owner's stored changes, and the other rule settings in use on the day of the download.
- **Records the book has moved to the database are read back for this file.** The book keeps the newest stored records in memory (3 MiB) and
  moves the rest to the database, leaving a mark. `db.read_trade_records` reads the moved ones without the two heavy copies, a hundred
  trades at a time, each read bounded at 20 seconds; the file is written as they come, so the number of trades does not decide the memory
  the download takes (measured by the review: 2,000 records decoded at once would have taken about 190 MB on a 512 MB machine).
- The record of each trade is taken as it stands when the file is begun: a save that moves it to the database meanwhile cannot turn it into
  "not found". A trade archived while the file is made is written once.
- The plain Trades download is unchanged, and so is a page view of Reports: the new file is not made on a page view, and its row count asks
  the database only once the book is full (5,000 trades), as the Trades page does.
- A report that could not be made is now written to the engine log (the page has always said "check engine logs"; nothing was written).
- A download that is not a CSV is named and served by its own kind (`.json`).

## What is left out, on purpose

- The price bars stored with a buy, the settings manifest stored with a sale and the fee tables: copies of things kept elsewhere. A trade
  bought and sold by the engine in the tests goes from 48,000 characters to under 3,000; a buy made by the scan carries about 35 checks and
  comes to about 10,000.
- A check the buy never reached (it says nothing). A check that is no refusal (a quiet danger alarm reads "failed") keeps its role, so it is
  not taken for one.
- The market reading stored with a decision (index levels of that minute; the formula web reads the market from its own candles).
- Stock lists, the sector map, folders, and any setting whose name could be a key, token, password, topic, address or e-mail.
- Trades closed before 15 Sep 2026 (archived as the time before MARS), as in the plain Trades download; the file's first line says so.

## Money impact

None. It reads the closed trades and the settings; nothing stored changes. Tests check that a stored record and the shared settings are the
same after the file is made.

## Limits

- The settings are today's. What was in force on the day of an old buy is in that buy's own record (the pass mark beside each value).
- The eight numbers are given for the five scanned segments. Ocean has no preset of its own (its buys use Momentum's exits and their own
  size), and a Momentum stop can be the wider ATR stop: the stop a buy really got is in its own record.
- Trades closed before the app stored records (12 Nov 2026) are rows without a buy or sale record, and say "none".
- The file is made whole or not at all: if the database does not answer the archive of older trades or the moved records, the download says
  the report is missing and no file is left. (The plain Trades download keeps its old way: it is made from what could be read.)
- The parts of a score are in the record of a buy made by the scan; a buy the owner made by hand has none.

## Tests and checks

- `web/tests/test_trades_full_2026_12_24.py` (30): a trade bought, changed and sold by the engine itself keeps its readings, its changes and
  its result and loses its heavy copies, and is the same afterwards; a check's value, role and reason; long lists; the segment of each kind
  of trade; an old trade without a record; a moved record read back or said missing; settings that are rules only, each segment's own
  numbers with the owner's change, the shared settings untouched; a setting named like a key never leaves; the file reads back, one trade a
  line, archive first, with its counts; an unreadable row of the archive or the book is counted, not guessed; a database that does not
  answer (the archive, the records, or the records half way through the file) leaves no file; records read a few trades at a time give the
  same file; a record moved while the file is made; a holding from before records; six downloads at once each get a whole file; the two
  database reads (rows read inside their time bound, no heavy copies, oldest first, loud when refused, the old quiet way kept for the plain
  download); the page's count, with and without an archive; the Reports page lists it without making it; the download's kind and name; no
  download without the owner's login or for a viewer.
- Independent review (one reader, then a skeptic): 8 points upheld in whole or part and 2 more from the skeptic, all fixed. The largest: most
  trades would have had an empty record, because the book moves older records to the database; the settings were those of one segment only.
- Second independent review (a reader, then a skeptic): 7 points and 4 inexact lines of this record, upheld in whole or part; all fixed
  (memory of a large download, a record moved during the download, the page's count, the silent failure, the unbounded archive read, the
  "sale only" state, a trade archived meanwhile). It checked and found right: the ids of moved records, the database projection, the
  per-segment numbers against the engine's own, no write to the book or the database, nothing private in the file.
- Mutation check: every breakage caught (78 of 78). Full local suite 6,205 passed, none failed, in three parts and in GitHub's own order (on top of company facts).
- The Colab program for the owner's review (the formula web) reads a file made by this code: segment, record and settings arrive as written.

## Deployment

PR damandamanaulakh-tech/MARS#292 squash-merged 18:53 IST 24 Dec 2026 under the owner's order of 24 Dec ("Ship S55 next"). All 12 CI
checks passed on 5a0ad81 at 18:51 IST; full local suite 6,205 passed, in three parts and in GitHub's own order. Merged after the
close: the app idle, no job running, write_error None, pending exports 0. Main = `99b2b1d675c5a150fffbab35b0be118522f711d8`.
Live 18:55 IST: `/healthz` `build_commit` = `99b2b1d675c5a150fffbab35b0be118522f711d8`, book save confirmed 18:54:57 IST by the new process,
write_error None, pending exports 0. Reports now offers "trades with buy record.json"; the owner's own download is the runtime proof.
