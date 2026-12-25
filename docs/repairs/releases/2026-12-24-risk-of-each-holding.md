# NEW-46 — the risk of each holding and pick (rows U1, U13, U24, Z3, F8 step 1, U30 step 1, B4, A10; Shipment set 2, part 2)

Owner, 24 Dec 2026: "make a fresh set of shipment with all formula addition which n where table say not in mars".

## Changes

- **Open Positions > Risk of each holding** (`/positions/risk`, owner only, `web/risk_sheet.py`; the Scan page links to its picks part). For every holding:
  rupees lost if the stop is hit, also as a share of the book; the result against the buy price; how far the stop is, in percent and in average daily
  ranges; the share of such trades that must win to break even after charges; the deepest fall from a close to the next opening in two years; the
  holding against a usual day's trading. The stop is the price the app really sells at: the trailing stop once
  that stands higher. The same for the last scan's picks at the size, stop and target the engine would give a buy (the measured-Kelly cap, the crowd-fear and
  drawdown cut and valuation targets included), with the charges of buying and selling and how many times the target covers them.
- **Trade report card > How good the paper prices were** (`web/trade_report.py`): how far above the price the score had read each stock was bought, and
  what those trades made; buys and sales against the middle of their day's prices.
- **Risk dashboard > Picks refused as too small**: each segment's latest pass, with the names. A pass keeps the names from this version on.

## Money impact

None. No buy, size, stop, target or sale reads any of this.

## Limits

- Prices are the last stored closes, not live quotes; a stock bought after that shows its buy price, one with a split or dividend after it the price the app last
  saw. A trailing stop tightens further when the score falls; that is not counted.
- A pick's size is before the limits of cash and sectors, and before the India VIX size switch when that is on (the page says so).
- Gaps are overnight gaps of any day; a results day is not told apart (the app stores results dates only since company facts).
- "The middle of the day" is (high + low + close) / 3: the exchange's own average price is not stored.
- Intraday picks are not in the picks part: their stop and target come from 5-minute prices at the moment of the buy.
- The 2% mark for a large holding and the 30% mark for a split are display settings, not rules.
- U13's smallest-reward rule, F8's charge rule and U30's no-chasing rule are not built: each needs its own test first.

## Tests and checks

- `web/tests/test_risk_sheet_2026_12_24.py` (29), `web/tests/test_trade_report_2026_12_24.py` (45); sizes, stops and targets are compared with the engine's own functions.
- Independent review, 24 Dec, by two readers and a skeptic, over parts 1 and 2: 24 points, 22 upheld, all fixed. The serious ones here: picks showed a size (Rs 22 lakh
  for Rs 1.5 lakh) and a target the engine would not give; holdings ignored the trailing stop.
- Mutation check: 123 of 123 guards caught over parts 1 and 2.
- Full local suite with parts 1 and 2: 6,468 passed, none failed.

## Deployment

Shipped in Shipment set 2: PR damandamanaulakh-tech/MARS#296, main = `e964897a464e630e32793a3158ee91f68e63dfc8`, live 06:36 IST 25 Dec 2026. The full record is in
`docs/repairs/releases/2026-12-24-stop-on-close-switch.md`. Runtime proof is the owner opening the page.
