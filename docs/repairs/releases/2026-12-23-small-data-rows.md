# NEW-38 — seven small data rows (D5, D22, D24, D34, D36, D42, D43)

MARS Upgrade Table rows D5, D22, D24, D34, D36, D42 and D43: approved. 23 Dec 2026: "Keep shipping the pending approved".

## Changes

- **D34, world prices.** The Dashboard strip gains Brent, copper, the US 10-year yield, the dollar index (FRED), gold and India's inflation, each
  with its date. FRED stopped gold in 2022 and its Indian inflation ends in March 2025, so gold is the daily close of the GOLDBEES fund (Upstox)
  and inflation comes from the statistics ministry (6.17% for November 2026). No rule reads them.
- **Found on the way:** FRED leaves a client that calls itself a browser waiting until it times out, and answers a plain one in 1 to 3 seconds (three
  tries each). The app sent a browser's name, so its present US indices and currencies may have been failing. It no longer does.
- **D43, the watch list.** The weekly rebuild keeps the stocks the Dashboard's watch list shows (score 55 and up), like held, listed and watched
  ones, for as long as they are on the tradeable list and still trade. The Scan page names each carried group, instead of calling them all "held", and says how many of the carried ones are held now.
- **D42, the alert.** A change of the market state writes one journal line and sends one phone message. The Slack message is as before. When one
  price feed fails for a pass the app's state can flip and flip back; that is not announced, and neither is a reading of the 5-minute pass.
- **D24, market against stocks.** The index and every stock are read on the same two days: the newest index day at least half of the stocks have, and
  the day 20 or 60 index sessions before. The card prints the days and how many stocks were left out.
- **D22, the Den's yield.** The 10-year yield file ends on 8 June 2026. After it the Den now uses the daily yield the app stores. A yield more than 15
  days before the day asked for is DATA_NEEDED, not that day's yield.
- **D5, memory.** /healthz lists for each background job its memory at the start, the highest, at the end and which jobs ran beside it, the biggest rise first. A job that
  rises by 50 MB or more writes a warning to the server log, and one each further 100 MB while it runs, so a job cut off by a restart is named.
- **D36, unused files.** `data/RESEARCH_ONLY.md` labels the eight files no part of the app reads, and says where the app gets the same thing today.

## Money impact

- D43 only, small: stocks the weekly rebuild would drop for low turnover stay scanned and can be bought. Every buy check still applies, the Rs 5 crore
  turnover floor included, so a stock below it can be scored but not bought.
- The other six: none.

## Independent review (23 Dec: two reviewers, then a skeptic)

Twelve points, ten upheld and fixed, two refuted. The two that mattered: a stock that had left the tradeable list came back every week for its good
last score (it could be bought again); and a failed VIX request made up to four false market-state messages in one rotation. The others: a job that
started too late, and the rotation after a restart, were not listed rightly; a job with a big rise dropped off the list; a refused gold request
counted as a success; an error for the new year hid last year's inflation; two sentences on the Den and the Dashboard were not true.

## Known limits

- Job memory is kept in memory only and starts again with the app. Work started by a login or a button is not a background job and is not listed. A
  spike shorter than a second is seen only when it is a new record for the app.
- The 15-day limit on a yield, and the half-of-stocks rule for the last day, are chosen, not measured.
- D43 carries the list of the last scan before the rebuild, up to its 50 best stocks, as the Dashboard shows it.

## Tests

- `web/tests/test_small_data_rows_2026_12_23.py` (28). Mutation check: 66 of 66 guards caught.
- The full suite found a race before release: the scheduler announces a job's start after handing it over, so a quick job could end first and stay
  listed as running. Such a job is now recorded once and never left running.
- The full suite after the review fixes hung in two old tests that run threads in line: the memory looker now uses its own thread class.
- An old test gave the market-feeds job a hundredth of a second and failed on a busy machine; it now has room.
- Four older test files now expect eleven series, with real saved FRED files and the ministry's answer.
- Full suite: 5,847 passed, 0 failed.
- First push stopped by CI: the labels stood in `data/README.md`, a file the frozen study of 17 November keeps a fingerprint of. They have their own file now;
  no other row changes a file of that study.

## Deployment

PR damandamanaulakh-tech/MARS#287 squash-merged 05:49 IST 24 Dec 2026 under the owner's order of 23 Dec ("ship small rows after open interest once all 12
checks pass"). All 12 CI checks passed on 8be0f5e; full local suite 5,847 passed; market closed, no job running, write_error None, pending exports 0.
Main = `cbef2c3999eecfcd4fca0ab3557ba49696c1b632`. Live 05:51 IST: `/healthz` `build_commit` = `cbef2c3999eecfcd4fca0ab3557ba49696c1b632`, book save confirmed 05:50:49 IST by the new process,
write_error None, pending exports 0; `/healthz` `memory.jobs` (memory per job) is there. Still to see: the world prices on the Dashboard after the 09:20 refresh.
