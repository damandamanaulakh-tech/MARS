# NEW-44 — valuation targets use the newest ownership figures

Upgrade table row D30, the part held back for the owner. 23 Dec 2026: "show me the before-and-after list for valuation targets";
24 Dec 2026, after the list: "Use newest ownership".

## Problem

The valuation adds half a percent to a stock's price-to-earnings multiple for each percentage point foreign and Indian institutions bought since the
year-end its figures come from. "Now" was the newest quarter in a file fetched once in August 2026: June 2026. Since NEW-41 the app reads every newer
filing from NSE, and the valuation did not look at it.

## Change

- `macro_feeds.inst_holding` takes both quarters from `company_facts.quarters`: the app's own reading of NSE's filings, with the August file behind it.
- A filing counts only when its parts make sense: both figures there, not negative, not more than the public part, all owners adding up to 100%
  within half a point (597 of 597 filings read on 23 December are within 0.01), and a quarter that had ended when it was told. A filing that fails is
  passed over for another row of its quarter, then for the quarter before it. The August file has no column for employee trusts, so its rows may add
  up to as little as 90% (Swiggy: 94.4%); all 386 are still read.
- The evening valuation reads every stock's ownership once, after which prices are read as before. The ownership read has its own limit: slow or
  failed, it can cost the newest ownership figure, never a price. A failed read is not kept as "no filings"; it is asked again after a minute.
- Each valuation record says which ownership quarter it used (`ownership_to`).

## Money impact

A valuation target of a new buy, and of a holding still on its normal target, can move when a newer filing is stored. The rule, its half percent and
the test for getting a target are unchanged. A target already set on a holding is not touched by this.

Measured on 23 December for all 200 companies with full statements (prices of 22 December, the app's own job, NSE's filings of 199; MCX's cannot be
read): 5 fair values and 4 targets move, no company gains or loses a target.

| Stock | Institutions, June to September | Target before | Target after |
|---|---|---|---|
| LENSKART | 36.33% to 45.08% | 806.19 | 835.76 |
| SWIGGY | 41.34% to 43.35% | 440.84 | 444.75 |
| ICICIAMC | 9.76% to 11.68% | 3,826.65 | 3,859.73 |
| VMM | 55.23% to 55.20% | 141.01 | 140.98 |
| LGEINDIA | 10.97% to 11.39% | none (fair value 1,621.49) | none (1,624.73) |

So few, because only stocks valued on a price-to-earnings multiple without a usable range of their own history use this step. The finished code was
run on the same data as the list: all 200 agree.

## Known limits

- The study of October measured valuation targets with the ownership known then. Reading a newer quarter is what the rule says; it was not tested again.
- A filing read in the evening (22:10) reaches the targets with the next day's valuation (16:50).
- When the ownership cannot be read during the valuation, that day's records use June's figures again for the stocks above; `ownership_to` shows it.
- A slip that makes a figure ten times smaller, with everything else right, is not noticed (none in 597 filings): what is left of the public part is
  large for real in companies the government owns.
- 24 of the 200 companies have no year-end quarter in the August file. They gain this step only once their own year-end filing is stored; measured with one
  more quarter: no target moves by it.

## Tests

- `web/tests/test_newest_ownership_2026_12_24.py` (28): real filings of LENSKART, filings with a slip, the August file whole, slow and failed reads, one
  read for the whole evening job, the closed guard, the record of a stock that moves and of a bank that does not.
- `test_the_valuation_still_reads_its_august_file` (NEW-41) pinned the old state and is removed with it, on the owner's word.
- Independent review (24 Dec, before shipping): seven points, all reproduced, all fixed. The serious one: an ownership read of 2 seconds closed the
  database guard for prices too, so the evening's targets would have been lost. Also: a fault was kept as "no filings" for 15 minutes, an answer from
  a closed guard was reused for 10, a future quarter was taken, a bad row hid a good one of its quarter.
- Mutation check: 35 of 35 guards caught. The record's list of fields in `test_valuation_precompute_2026_10_21.py` has the new one.
- Full suite: 6,232 passed, none failed, on top of S55 (main 99b2b1d), in three parts and in GitHub's own order.

## Deployment

PR damandamanaulakh-tech/MARS#293 squash-merged 20:01 IST 24 Dec 2026 under the owner's order of 24 Dec ("ship newest ownership
after S55 once all 12 checks pass"). All 12 CI checks passed on 3c0baed at 20:00 IST; full local suite 6,232 passed, in three parts
and in GitHub's own order. Merged after the close: book save confirmed 19:40:18 IST, write_error None, pending exports 0, no job running. Main = `d8585f7978c7567cf54e78892dccab03ab67f071`.
Live 20:03 IST: `/healthz` `build_commit` = `d8585f7978c7567cf54e78892dccab03ab67f071`, book save confirmed 20:03:17 IST by the new process,
write_error None, pending exports 0. The first valuation rebuild after this deploy (16:50 IST on a trading day) is the first to read
the newest ownership figures; the before-and-after list on Reports is the runtime proof.
