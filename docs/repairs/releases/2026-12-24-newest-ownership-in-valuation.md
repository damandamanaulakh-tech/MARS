# NEW-44 — valuation targets use the newest ownership figures

Upgrade table row D30, the part held back for the owner. 23 Dec 2026: "show me the before-and-after list for valuation targets";
24 Dec 2026, after the list: "Use newest ownership".

## Problem

The valuation adds half a percent to a stock's price-to-earnings multiple for each percentage point foreign and Indian institutions bought since the
year-end its figures come from. "Now" was the newest quarter in a file fetched once in August 2026: June 2026. Since NEW-41 the app reads every newer
filing from NSE, and the valuation did not look at it.

## Change

- `macro_feeds.inst_holding` takes both quarters from `company_facts.quarters`: the app's own reading of NSE's filings, with the August file behind it.
- A filing counts only when its parts make sense: both figures there, not negative, not more than the public part, and all owners adding up to 100%
  within half a point (597 of 597 filings read on 23 December are within 0.01). A filing that fails is passed over for the quarter before it. The
  August file has no column for employee trusts, so its rows may add up to as little as 90% (Swiggy: 94.4%); all 386 are still read.
- The stored filings of a batch of stocks are read once, through the same database guard as the prices. When the database does not answer, the August
  file does.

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
- When the database cannot be read during the valuation, that day's records use June's figures again for the stocks above.
- 24 of the 200 companies have no year-end quarter in the August file. They gain this step only once their own year-end filing is stored; measured with one
  more quarter: no target moves by it.

## Tests

- `web/tests/test_newest_ownership_2026_12_24.py` (17): real filings of LENSKART, filings with a slip, the August file whole, one read a batch, the closed
  guard, the record of the 16:50 job for a stock that moves and a bank that does not.
- `test_the_valuation_still_reads_its_august_file` (NEW-41) pinned the old state and is removed with it, on the owner's word.
- Mutation check: 19 of 19 guards caught (a 20th showed a test without effect in the code; it is gone).
- No independent review yet: the helper reviewers are out until 28 December. It is on that day's review list. Full suite pending.
