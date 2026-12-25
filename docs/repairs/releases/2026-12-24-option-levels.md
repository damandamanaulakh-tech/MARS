# NEW-50 — a stock's option levels from NSE's evening file (rows P9, P10; Shipment set 2, part 5)

Owner, 24 Dec 2026: "make a fresh set of shipment with all formula addition which n where table say not in mars".

## Changes

- **Test first** (`research/option_levels_2026_12_24/`, plan written before the result): 608 days of NSE's file. The strikes with the most open contracts do not hold
  the price, max pain does not pull it, and high implied volatility says nothing on direction; it does say that options are dear.
- **A stock's page > More on this stock > Options:** the three strikes with the most open calls above the price and puts below it, max pain, the move the options
  price in by their expiry, and implied volatility against the stock's own past year. The test's answer stands beside them, for readings as far from the expiry as
  this one. Nothing is shown when the file is old, has nothing under the stock's name, comes from before a split or bonus NSE has announced, or stands more than
  15% from the newest stored close.
- **Evening job:** the open-interest file NSE publishes each evening already holds all of it, so nothing more is downloaded. The levels are stored a day at a time
  (61 KB a day). A day with fewer than 100 readable stocks is asked for three times in all, the data page names it for a week, and until then the day before it is shown. The past year comes with the app (`data/option_iv_2024_2026.csv.gz`, 0.26 MB) and is continued from the stored days.
- No Upstox login is needed. The "read the chain now" button on the triggers page stays as it is.

## Money impact

None. No buy, sale, score, stop or size reads any of it; a test checks it.

## Limits

- Stocks with options only (about 210). Levels are those of the evening before.
- A stock NSE renames (ICICIPRULI became ICICILIFE on 23 October) shows nothing under its old name, and its volatility has no rank until 120 days are stored.
- The newest stored close is usually yesterday's: a fall during the day is not seen before the evening. The page's "with the stock at" says what the levels belong to.
- The expiry read is the nearest one at least a week away. Interest in the option formula is a fixed 6.5% (ASSUMED); dividends are not counted.
- After the first start the days from 23 December are filled from the next evening run on; until then the page says that the file is not stored yet.

## Tests and checks

- `web/tests/test_option_card_2026_12_24.py` (36): the formula both ways, max pain by hand, NSE's file with a missing or damaged column, the evening job's order and its poor
  days, both database reads, every figure the page prints, what it refuses to show as today's, the study on made-up walls with a known answer.
- Read and written against a real MongoDB 8: 244 days, 4 ms a page.
- Mutation check: 68 of 68 caught.
- Independent review, a reader and a skeptic: 9 points, all upheld, all fixed. The main ones: a changed file of NSE would have been fetched again for ever and nobody told; the test's
  figures were for readings a month before the expiry and stood beside levels a week before it too; on the day of a split the old levels were shown; the tests did not check
  most of what the page prints. A second one, of the fixes: 5 points, all fixed (a split is now read from NSE's announcements; each side's own figure; "did not predict anything"
  was too firm for the week before the expiry).
- Full suite pending.

## Deployment

Shipped in Shipment set 2: PR damandamanaulakh-tech/MARS#296, main = `e964897a464e630e32793a3158ee91f68e63dfc8`, live 06:36 IST 25 Dec 2026. The full record is in
`docs/repairs/releases/2026-12-24-stop-on-close-switch.md`. Runtime proof is a stock's page after the first evening file of NSE's options (28 Dec).
