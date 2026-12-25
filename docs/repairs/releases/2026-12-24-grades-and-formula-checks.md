# NEW-47 — grades and formula checks on a stock's page (rows P7, P8, B3, B2, P4, A24, U7, U19; Shipment set 2, part 3)

Owner, 24 Dec 2026: "make a fresh set of shipment with all formula addition which n where table say not in mars".

## Changes

- **A stock's page > Grades and formula checks** (`/chart/<stock>/checks`, `web/stock_checks.py`, `trading/stock_profile.py`), worked out when the page
  opens:
  - where its score stands among all stocks of the last scan, and each score input as a word (excellent 80, good 65, average 45, weak 30, poor
    below); an input the segment gives no weight is left out, one that was not read says "no reading";
  - the shape of its trend (rising, falling, range, turning) from its last two highs and lows, and the price that would prove it wrong;
  - the Graham number against the price, the same number as in MARS Den, with the year of the figures; or why there is none (a lender, a loss, a
    figure missing, a split or demerger since);
  - sales growth, margin and return on equity ranked within its NSE industry; of lenders only the return, on the net worth they filed;
  - price levels: last day, last finished week, 52 weeks, round numbers, open gaps, where most shares changed hands;
  - 18 buy formulas of other apps, yes or no on the last stored day, each with what it did to 11,043 finished Momentum trades before July 2020 and after. The page runs the very
    program that was tested. None passed, and the page says so.
- **Scan page:** beside each score, the share of the other scanned stocks below it. **Pick details** (Dashboard, Positions): the word for each input.
  Levels, shape and formulas start at the stock's last split or demerger, and say so.
- **Trade report card > Momentum buys in weak companies** (row P4): finished Momentum trades in companies with a low return on equity (lowest third), debt
  above the equity or no equity left, against the others, on the figures known on the day of the buy.
- The stock page no longer runs off a phone's right edge (one long line in the volume part).

## Money impact

None. No buy, size, stop, target or sale reads any of this; a test checks it.

## Limits

- The bands of the grade words, the 5-day turning points and the 24 price bands are display choices.
- Company figures are the yearly ones Yahoo Finance reports, counted as known 45 days after the year's end, for the stocks whose figures the app stores. No
  rank is shown with fewer than five companies.
- Formulas on Nifty's trend, the calendar, delivery shares, or on what else was bought that day are left out.
- A formula with a long look back says "—" for a stock with too few stored days (the monthly trend under 750, the 100/300-day average under 620). The
  test read every stored day, the page the last 1,500: the skeptic measured 1 answer in 250 of the monthly trend that differs at that length.
- No margin and no return for a company with a profit beside an operating loss; no growth for figures in US dollars (Infosys).
- "Heavy trading" spreads a day's shares evenly over its range; the daily bar does not say more.

## Tests and checks

- `web/tests/test_stock_checks_2026_12_24.py` (65): levels, gaps, shapes and ranks worked out by hand, TCS and ITC against MARS Den's Graham numbers,
  the page's answers against the tested program on the whole history, each part failing alone, both pages.
- Independent review (one reader, then a skeptic): 27 points, 26 upheld in whole or part, none touching money; all fixed. Among them: a 52-week high
  from before a demerger, a "range" sentence nobody could read, words given to inputs that were never read, HDFC Bank's return on a book value 40% too
  high, a fault in the company figures that would have taken the whole report card along.
- Mutation check: every breakage caught (113 of 113). Full local suite 6,533 passed, none failed.

## Deployment

Shipped in Shipment set 2: PR damandamanaulakh-tech/MARS#296, main = `e964897a464e630e32793a3158ee91f68e63dfc8`, live 06:36 IST 25 Dec 2026. The full record is in
`docs/repairs/releases/2026-12-24-stop-on-close-switch.md`. Runtime proof is the owner opening the page.
