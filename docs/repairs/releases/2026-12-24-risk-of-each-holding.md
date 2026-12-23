# NEW-46 — the risk of each holding and pick (rows U1, U13, U24, Z3, F8 step 1, U30 step 1, B4, A10; Shipment set 2, part 2)

Owner, 24 Dec 2026: "make a fresh set of shipment with all formula addition which n where table say not in mars".

## Changes

- **Open Positions > Risk of each holding** (`/positions/risk`, owner only, `web/risk_sheet.py`; the Scan page links to its picks part). For every holding:
  rupees lost if the stop is hit, also as a share of the book; the result against the buy price; how far the stop is, in percent and in average daily
  ranges; the share of such trades that must win to break even after charges; the deepest fall from a close to the next opening in two years; the
  holding against a usual day's trading. The same for the last scan's picks at the size, stop and target a buy would get, with the charges of buying and
  selling and how many times the target covers them.
- **Trade report card > How good the paper prices were** (`web/trade_report.py`): how far above the price the score had read each stock was bought, and
  what those trades made; buys and sales against the middle of their day's prices.
- **Risk dashboard > Picks refused as too small**: each segment's latest pass, with the names. A pass keeps the names from this version on.

## Money impact

None. No buy, size, stop, target or sale reads any of this.

## Limits

- Prices are the last stored closes, not live quotes; a stock bought after that shows its buy price.
- Gaps are overnight gaps of any day; a results day is not told apart (the app stores results dates only since company facts).
- "The middle of the day" is (high + low + close) / 3: the exchange's own average price is not stored.
- Intraday picks are not in the picks part: their stop and target come from 5-minute prices at the moment of the buy.
- The 2% mark for a large holding and the 30% mark for a split are display settings, not rules.
- U13's smallest-reward rule, F8's charge rule and U30's no-chasing rule are not built: each needs its own test first.

## Tests and checks

- `web/tests/test_risk_sheet_2026_12_24.py` (18), `web/tests/test_trade_report_2026_12_24.py` (32).
- Independent review pending. Mutation check pending. Full suite pending.
