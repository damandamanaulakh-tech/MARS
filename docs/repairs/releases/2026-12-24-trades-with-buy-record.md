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
  - every change of its stop, target or quantity afterwards, with what stood before and after, and the log of stop moves;
  - what the app stored when it sold it: the trigger, the stop, target and highest price at that moment, and the result;
  - whether the record was found: "stored", "none" (a trade from before the app kept records) or "not found";
  - at the top: how many trades have a record, each segment's own eight numbers (stop, target, trail, score floor, holding limit, score-decay
    mark, the two timing marks) with the owner's stored changes, and the other rule settings in use on the day of the download.
- **Records the book has moved to the database are read back for this file.** The book keeps the newest stored records in memory (3 MiB) and
  moves the rest to the database, leaving a mark. `db.read_trade_records` reads all the moved ones in one read, without the two heavy copies.
- The plain Trades download is unchanged, and so is every page view of Reports: the new file is not made on a page view.
- A download that is not a CSV is named and served by its own kind (`.json`).

## What is left out, on purpose

- The price bars stored with a buy, the settings manifest stored with a sale and the fee tables: copies of things kept elsewhere. A trade
  bought and sold by the engine in the tests goes from 48,000 characters to under 3,000; a buy made by the scan carries about 35 checks and
  comes to about 10,000.
- A check the buy never reached (it says nothing). A check that is no refusal (a quiet danger alarm reads "failed") keeps its role, so it is
  not taken for one.
- Stock lists, the sector map, folders, and any setting whose name could be a key, token, password, topic, address or e-mail.

## Money impact

None. It reads the closed trades and the settings; nothing stored changes. Tests check that a stored record and the shared settings are the
same after the file is made.

## Limits

- The settings are today's. What was in force on the day of an old buy is in that buy's own record (the pass mark beside each value).
- Trades closed before the app stored records (12 Nov 2026) are rows without a buy or sale record, and say "none".
- The file is made whole or not at all: if the database does not answer the archive of older trades or the moved records, the download says
  the report is missing and no file is left. (The plain Trades download keeps its old way: it is made from what could be read.)
- The parts of a score are in the record of a buy made by the scan; a buy the owner made by hand has none.

## Tests and checks

- `web/tests/test_trades_full_2026_12_24.py` (24): a trade bought, changed and sold by the engine itself keeps its readings, its changes and
  its result and loses its heavy copies, and is the same afterwards; a check's value, role and reason; long lists; the segment of each kind
  of trade; an old trade without a record; a moved record read back or said missing; settings that are rules only, each segment's own
  numbers with the owner's change, the shared settings untouched; a setting named like a key never leaves; the file reads back, one trade a
  line, archive first, with its counts; an unreadable row of the archive or the book is counted, not guessed; a database that does not
  answer leaves no file; six downloads at once each get a whole file; the two database reads (one read, no heavy copies, loud when refused,
  the old quiet way kept for the plain download); the Reports page lists it without making it; the download's kind and name; no download
  without the owner's login or for a viewer.
- Independent review (one reader, then a skeptic): 8 points upheld in whole or part and 2 more from the skeptic, all fixed. The largest: most
  trades would have had an empty record, because the book moves older records to the database; the settings were those of one segment only.
- Mutation check: every breakage caught (56 of 56). Full local suite SUITE.
- The Colab program for the owner's review (the formula web) reads a file made by this code: segment, record and settings arrive as written.
