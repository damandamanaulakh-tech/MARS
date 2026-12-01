# VAL-17 measured: valuations that do not include a split or bonus

Measured 2026-11-30 on the owner's order ("measure VAL-17 next"). Read-only:
nothing here changes the app, and nothing here is a fix. VAL-17 stays open in
`docs/repairs/backlog.json`.

## The question

A valuation is built from a company's filed statements. When the company
splits its shares or issues a bonus, the price per share falls at once but
the stored statements still carry the old share count until they are fetched
again. For how many of the valued names is that true today, and what would a
buy take as its valuation target?

## What was measured

| Step | Script | Network | Output |
|---|---|---|---|
| 1. Which valued names have a split / bonus / consolidation dated after their statement period end | `measure.py` | none | `affected.json` |
| 2. What the app's own valuation record reads for those names at the latest price, and what it would read with the statements restated | `records.py` | Upstox public candles | `records.json` |
| 3. A hypothetical 1:1 bonus on six names, statements left as committed | `whatif.py TECHM.NS NESTLEIND.NS TCS.NS SBIN.NS ICICIBANK.NS TRENT.NS` | Upstox public candles | `whatif.json` |

Step 1 needs no internet and reproduces `affected.json` byte for byte. Steps 2
and 3 need the internet (Upstox public candles, no login); step 2 reads today's
price, so a later run gives later numbers.

Steps 2 and 3 call the production row builder with the tested rule
(`web.valuation_chain_view.row_for(..., tested_rule=True)`), the call the 16:50
precompute makes, and the engine's own gate (`valuation_exit.target_from_record`).

Inputs: the committed statements zip (`data/fundamentals_yf_statements_2026-08-09.zip`,
201 symbols, 200 with a statement period), the committed corporate-actions
file (to 2026-08-09), and NSE's corporate-actions API for 1 Apr - 31 Dec 2026
(1,760 rows fetched 2026-11-30; the 50 raw rows that parse to a ratio action
are committed as `nse_ca_ratio_rows_2026-04-01_2026-12-31.json`).

`measure.py` reproduces `affected.json` byte for byte from the committed
inputs. Steps 2 and 3 fetch live prices, so their outputs are dated readings.

## Result 1 - three names, none takes a wrong target today

| Name | Action | Statements | Record at 30 Nov price | A buy today |
|---|---|---|---|---|
| NESTLEIND | Bonus 1:1, ex 2025-08-08 | FY to 2025-03-31, already on the new share count (EPS 16.63) | price 1,323.8, base 1,390.0, watch | no valuation target: below the 5% margin |
| TRENT | Bonus 1:2, ex 2026-06-04 | FY to 2026-03-31; EPS 48.37 on the pre-bonus 355.5 M shares, balance-sheet count 533.2 M already post-bonus | price 3,309.0, base 2,698.1 (EV/EBITDA route, reads the post-bonus count), unattractive | no valuation target: not judged |
| TECHM | Bonus 1:1, ex 2026-11-30 per NSE | FY to 2026-03-31, EPS 54.28 | price 950.5, base 839.8, unattractive | no valuation target: not judged |

Restating the statements consistently for the action moves each base by less
than 0.1%: for these three the per-share figures and the share counts the
routes read already agree with each other.

So on 30 Nov 2026 no buy of a valued name would take a valuation target
that is wrong because of a split.

## Result 2 - the exposure is real when a valued name next splits

A hypothetical 1:1 bonus effective at the last bar (price halves), statements
exactly as committed, price history fully back-adjusted (what a re-fetch
gives). "Base before" here differs from Result 1 for the same name (TECHM
839.8 there, 1,482.0 here; NESTLEIND 1,390.0 and 1,262.6) because the two
steps read different price windows - step 2 about 900 days, step 3 about
2,600 days, closes to 2026-11-27 - and the stock's own P/E history inside
that window sets the band:

| Name | Route | Price after | Base before | Base after | A buy at the new price |
|---|---|---|---|---|---|
| SBIN | book | 562.0 | 1,144.2 | 1,144.2 (unchanged) | judged, target 1,144.2 = +103.6% |
| ICICIBANK | book | 796.7 | 1,150.1 | 1,150.1 (unchanged) | judged, target 1,150.1 = +44.4% |
| TRENT | EV/EBITDA | 1,636.5 | 2,698.1 | 2,698.1 (unchanged) | judged, target 2,698.1 = +64.9% |
| NESTLEIND | earnings | 658.5 | 1,262.6 | 886.1 (-30%) | judged, target 886.1 = +34.6% |
| TCS | earnings | 1,286.3 | 4,589.8 | 3,539.4 (-23%) | not judged (range too wide) |
| TECHM | earnings | 453.5 | 1,482.0 | 1,256.0 (-15%) | not judged (range too wide) |

The base should halve. On the book and EV/EBITDA routes it does not move at
all; on the earnings route it falls 15-30%, because only the price history
feeding the P/E band is adjusted. A record's date is the date of the price it
was valued at, so the date cannot tell an old-basis valuation from a new one.

With the price history NOT re-fetched (only the last bar on the new price)
the earnings route does not move either: TCS reads base 4,589.8 and a buy at
1,286.3 would take that target, +256.8%.

## Found while measuring: CA-01

NSE lists TECHM "Bonus 1:1", ex-date 30-Nov-2026 (raw rows in
`nse_raw_rows_TECHM_TRENT_NESTLEIND.json`). TECHM closed 907.0 on 27 Nov and
traded 904-950.5 on 30 Nov: the price did not halve. The ex-date adjuster
applies an exchange row without checking that the market executed it. This is
recorded separately as CA-01 (reproduced, not fixed). Asked whether the live
book was touched, the owner answered on 30 Nov: "Techm - No nothing is done
for that".

## Limits

- Step 3 is a what-if on today's data, not an observed event.
- Step 2's prices were fetched on 2026-11-30 (a later run gives later
  numbers); step 3 reads closes to 2026-11-27, fixed in the script.
- The statements are one file fetched 2026-08-09. A fresh fetch can change
  which names are affected.
- 200 valued names is the statements zip; the scan list is larger and the
  other names have no valuation at all.
- NSE's full 1,760-row response is not committed. Endpoint:
  `https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date=01-04-2026&to_date=31-12-2026`
  with browser headers (`trading.corporate_actions.NSE_HEADERS`).
