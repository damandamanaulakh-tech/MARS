# NEW-36 — NSE's evening files: watch lists, deals, short selling, what each investor group traded (rows D1, D31, D32, D45 parts 2 and 3)

MARS Upgrade Table rows D1, D31, D32 and D45: approved. 23 Dec 2026: "Keep shipping the pending approved".

## What was missing

Whether NSE has a stock on a watch list, in a tight price band or under an F&O ban was on no screen. Bulk and block deals stopped on 3-4 Aug
in a file cut at 70 rows a month, so two triggers said DATA_NEEDED for ever. Short selling was not read. What foreign investors
hold in futures and options was stored, what they bought and sold that day was not. The data-sources page did not say what uses each source.

## Change

- `trading/nse_daily.py` reads NSE's files; `web/nse_files.py` stores one record a day of each (19:50 and 21:20 IST, and 08:40 and 12:40 for a late file) in a new
  collection, `nse_daily`, about 0.1 MB a day.
- **D1**: a tag beside the stock on Scan, Positions and its card: ASM, ESM or GSM stage, insolvency, BZ series, pledge watch, a price band under
  20%, tomorrow's F&O ban. The pointer shows what it means and its date. The card also shows how much of the position limit is used. Lists
  older than five days are not shown beside a stock; a ban is shown for its own session only.
- **D31**: every bulk and block deal, with the client, on the stock card. The two deal triggers count them once every session of their 20-day window is
  stored (about three weeks after this ships) and say "counting from <date>: n of m" until then. NSE does not publish a past day
  again, so a lost day is journaled at 12:40 the next session, with the reason: not received, not readable, or refused by the database.
- **D32**: shares sold short on the stock card, with NSE's own (one session older) date.
- **D45 (2)**: contracts foreign investors bought and sold, beside what they held that evening, on the register.
- **D45 (3)**: a "Used by" column for every source on the data-sources page.

## Checked against NSE

On 22 Dec: the stages in the combined file equal NSE's own ASM, ESM and GSM lists (114 of 114 long-term, 43 of 43 short-term, 198 of 198, 73 of 73);
5 stocks in the ban; 160 bulk and 6 block deals; 107 short-selling lines.

## Money impact

None. No buy, sell, score, stop or size reads any of it (a test pins that). Blocking a buy by these lists is row F9, not built. The two deal
triggers are display only and are not among the danger alarms.

## Known limits

- NSE's rupee figures for foreign investors' derivatives come in an old Excel format the app cannot read; contracts are shown.
- Stock-lending figures did not answer (404).
- The app reads NSE from its own server; if NSE refuses it there, the data-sources page says DATA_NEEDED or STALE.
- D45 part 1 (NSE's daily cash figures for the money-flow score) changes a score input and comes with row D2.

- A weekday with no file of any kind at two looks, once a later day's files are stored, counts as a holiday the app's list lacks.

## Independent review (23 Dec: a reviewer, then a skeptic)

Eight points, all fixed: one renamed column stopped the whole evening, deals included (each file now stands alone, deals first); the card said "no F&O
ban" when the ban list had not come (it names what is not known); a ban list that came late was dropped when another part failed (parts now
join); one failed database read hid the stored deals for the day; an unlisted holiday was called a lost day and held the triggers for 20 days;
a refused save was called "not received"; two threads could see a half-loaded list; two "Used by" lines were wrong.

## Tests

- `web/tests/test_nse_files_2026_12_23.py` (41), five of the real pages rendered. Mutation check: 73 of 73 guards caught.
- Full local suite: 5,787 of 5,788 passed together; the other, a test with a time limit, passed alone.

## Deployment

PR damandamanaulakh-tech/MARS#285 squash-merged 03:05 IST 24 Dec 2026 under the owner's order of 23 Dec ("ship evening files after price bars once all 12
checks pass"). All 12 CI checks passed on 72a0249; full local suite 5,788 passed; market closed, no job running, write_error None, pending exports 0.
Main = `cfe0af113859d5f3e00aa11f3ca13e5e2759f06d`. Live 03:07 IST: `/healthz` `build_commit` = `cfe0af113859d5f3e00aa11f3ca13e5e2759f06d`, book save confirmed 03:07:10 IST by the new process,
write_error None, pending exports 0. Still to see: the first evening's files from NSE (24 Dec).
