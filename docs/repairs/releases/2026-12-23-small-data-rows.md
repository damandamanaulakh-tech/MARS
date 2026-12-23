# NEW-38 — seven small data rows (D5, D22, D24, D34, D36, D42, D43)

MARS Upgrade Table rows D5, D22, D24, D34, D36, D42 and D43: approved. 23 Dec 2026: "Keep shipping the pending approved".

## Changes

- **D34, world prices.** The Dashboard strip gains Brent, copper, the US 10-year yield, the dollar index (FRED), gold and India's inflation, each
  with its date. FRED stopped gold in 2022 and its Indian inflation ends in March 2025, so gold is the daily close of the GOLDBEES fund (Upstox)
  and inflation comes from the statistics ministry (6.17% for November 2026). No rule reads them.
- **Found on the way:** FRED leaves a client that calls itself a browser waiting until it times out, and answers a plain one in 1 to 3 seconds (three
  tries each). The app sent a browser's name, so its present US indices and currencies may have been failing. It no longer does.
- **D43, the watch list.** The weekly rebuild keeps the stocks the Dashboard's watch list shows (score 55 and up), like held, listed and watched
  ones. The Scan page names each carried group, instead of calling them all "held", and says how many of the carried ones are held now.
- **D42, the alert.** A change of the market state writes one journal line and sends one phone message. The Slack message is as before.
- **D24, market against stocks.** The index and every stock are read on the same two days: the newest index day at least half of the stocks have, and
  the day 20 or 60 index sessions before. The card prints the days and how many stocks were left out.
- **D22, the Den's yield.** The 10-year yield file ends on 8 June 2026. After it the Den now uses the daily yield the app stores. A yield more than 15
  days before the day asked for is DATA_NEEDED, not that day's yield.
- **D5, memory.** /healthz lists for each background job its memory at the start, the highest, at the end and which jobs ran beside it. A job that
  rises by 50 MB or more writes a warning to the server log, and one each further 100 MB while it runs, so a job cut off by a restart is named.
- **D36, unused files.** `data/README.md` labels the eight files no part of the app reads, and says where the app gets the same thing today.

## Money impact

- D43 only, small: stocks the weekly rebuild would drop for low turnover stay scanned and can be bought. Every buy check still applies, the Rs 5 crore
  turnover floor included, so a stock below it can be scored but not bought.
- The other six: none.

## Known limits

- Job memory is kept in memory only and starts again with the app. Work started by a login or a button is not a background job and is not listed. A
  spike shorter than a second is seen only when it is a new record for the app.
- The 15-day limit on a yield, and the half-of-stocks rule for the last day, are chosen, not measured.
- D43 carries the list of the last scan before the rebuild, up to its 50 best stocks, as the Dashboard shows it.

## Tests

- `web/tests/test_small_data_rows_2026_12_23.py` (22). Mutation check: 44 of 44 guards caught.
- The full suite found a race before release: the scheduler announces a job's start after handing it over, so a quick job could end first and stay
  listed as running. Such a job is now recorded once and never left running.
- Four older test files now expect eleven series, with real saved FRED files and the ministry's answer.
- Full suite pending.
