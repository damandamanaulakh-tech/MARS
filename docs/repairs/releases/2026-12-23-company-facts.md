# NEW-41 — company figures with their origin, ownership, results dates (D17, D21, D30, D33)

MARS Upgrade Table rows D17, D21, D30 and D33: approved. 23 Dec 2026: "Keep shipping the pending approved".

## Changes

- **D17, where a figure comes from.** Each yearly and quarterly figure is stored with its currency, its source and the day it was read. When a figure
  changes at a later reading, the earlier values stay beside it (the newest five). A stock's page says where its figures come from and names the ones
  that were restated.
- **D30, who owns a company.** Shareholding came from one file of 193 companies that ends in June 2026. Every weekday evening (22:10) the app now
  reads the newest filings at NSE for held and scan-list stocks, up to 150 a run, and once a week NSE's list of promoters' pledged shares (1,444
  companies matched). The stock's page and Scan show the holdings, the change over one quarter and the pledged share. Three faults of the old
  reading are gone: quarters were taken in file order (19 files were out of order, 177 quarters told twice), a missing promoter part was
  written as 0%, and a change could be shown over two quarters.
- **D33, files fetched once in August.** Brokers' ratings and estimates, the free float and announced results dates are read again (ratings once a month
  a stock from Yahoo, results dates every evening from NSE), each shown with the day it was read. NSE's insider-trade feed has been empty since
  2 May 2026: the screens say so. The rupee rate for statements in US dollars continues after the old file's last day (13 August) with the RBI
  rates the app stores.
- **D21, when results were told.** The Den assumed every company told its results 45 days after the period. It now uses the day NSE first got them
  (199 of the 200 companies with full statements; every evening the app reads NSE's list of all results told since the last reading, one call), and says so
  when it still has to assume.

## Measured for D21

864 year-ends from 2022 to 2026: the real day came after 9 to 61 days, 40 as a rule; 303 of them later than 45 days. Of the 7,722 monthly valuations the October
study of valuation targets could make (May 2023 to July 2026), 173 (2.2%, all in April) had newer results out than the study used, and 2 used results not
told yet. The study was not run again: the difference is small and on the careful side.

## Money impact

None. A valuation target and a valuation exit are made by the rule the study tested, from the newest statements stored; that rule never reads a
publication date, and a test holds its answer to be the same whatever the date. The FII and Indian-institution holdings that move some valuation
targets still come from the August file: newer ones would move targets, so the owner sees a list of the changes first. The US-dollar rate changes
nothing until statements for a period after 13 August 2026 are stored.

## Known limits

- Yahoo may refuse the server. Then the ratings keep their old day and the job's note says so. A stock Yahoo no longer knows keeps its last rating, with its day.
- A new quarter's holdings are due 21 days after its end; the whole scan list then takes about eight evenings. A stored quarter is looked at once more 45
  days later, for a corrected filing.
- NSE's pledge list gives names, not symbols: 89 names match no listed company (most are suspended) and are left out, never guessed.
- A share count older than one quarter is still used in a valuation when the balance sheet has none. Refusing it would change targets, so it needs a test first.
- MCX has no results day in NSE's lists; the assumed one stays, named as assumed.

## Tests

- `web/tests/test_company_facts_2026_12_23.py` (34) on trimmed real filings of ITC, M&M and KEC and NSE's pledge list of 23 December. The evening job was also run
  once against NSE and a real MongoDB 8. NSE's one-call list gives the same day as the committed file for all 199 companies (quarter to September 2026).
- Independent review by one reader and a second as skeptic (23 Dec): 10 points, all upheld, all fixed: a rating without a target blanked a stock's Register
  page, a refusing NSE or Yahoo was asked on and its silence counted as an answer, new results days came three months late, a dead database was asked for every Den
  row, stored holdings vanished when NSE refused, a past meeting shown as coming, a corrected filing never read.
- Mutation check: 71 of 71 guards caught. Full local suite: 6,175 passed, none failed, in three parts and in GitHub's own order.

## Deployment

PR damandamanaulakh-tech/MARS#291 squash-merged 17:36 IST 24 Dec 2026 under the owner's order of 23 Dec ("ship company facts after news and
labels once all 12 checks pass") and of 24 Dec ("Keep shipping the earlier approved"). All 12 CI checks passed on a34ce75 at 17:34 IST; full
local suite 6,175 passed, in three parts and in GitHub's own order. Merged after the close: the 17:30 news job had finished and the book had saved (17:36:02 IST), no job running, write_error None, pending exports 0. Main = `b586b056196f42a12be024e69d92987005948756`.
Live 17:38 IST: `/healthz` `build_commit` = `b586b056196f42a12be024e69d92987005948756`, book save confirmed 17:37:57 IST by the new process,
write_error None, pending exports 0.
