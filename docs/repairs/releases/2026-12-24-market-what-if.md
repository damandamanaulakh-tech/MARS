# NEW-49 — market what-if (rows P5, R4, U25; Shipment set 2, part 4)

Owner, 24 Dec 2026: "make a fresh set of shipment with all formula addition which n where table say not in mars".

## Changes

- **Positions > Risk > If Nifty falls** (row P5, `web/market_whatif.py`): how much the holdings move for each rupee of Nifty (each stock's own movement
  over up to a year, `trading/valuation_context.beta`; a demerger's jump is taken out); the loss in rupees with Nifty 5% and 10% down, once if nothing is
  sold and once if every stop holds, and how many stops that reaches; what a one-month Nifty put on that amount would cost, by the standard option formula
  with India VIX.
- **Risk > Today's profit** (row R4): the day's profit at the last price check, its best and worst so far with the time, and how much of the best is gone.
  Money the owner put in or took out is no profit, and a fill corrected on its own day counts as corrected from its start. For that the book keeps a short
  list of money moved without a trade (`Portfolio.cash_moves`, the last 50; only this card reads it).
- **Scan > What each check left out** (row U25): for each segment's newest rotation pass, the stocks scored, those at the floor, the picks, the buys, and how
  many each check refused, in words. A pass now also records how many floor stocks no check named (timing, the stock's own momentum, the breadth band or
  another check of the whole market), and how many were refused in all.

## Money impact

None. No buy, size, stop, target or sale reads any of this, and no option is ever bought; a test checks it.

## Limits

- A stock with fewer than 120 common days with Nifty counts as moving one to one; the page says how many.
- In a sharp fall many stocks move more than over a quiet year (59% of them on the sharp days of 2020 to 2026), and options cost more than the formula
  says; the page says both.
- "Every stop holding" assumes a sale at the stop's own price; the page says that a real one can be lower. A holding already under its stop counts as sold
  at the stored price.
- The put is priced at today's level for 30 days with a 6.5% interest rate (ASSUMED); there is no quoted option price behind it.
- Best and worst are read when the app stores a mark: every 30 minutes, and at each 5-minute Intraday pass. The card is not shown before 09:15 or on a closed day.
- An old holding typed in by hand below its price counts its past gain as that day's profit, as it does in the book itself.
- The 5-minute Intraday pass, the Scan button and a strategy batch are not in "What each check left out"; the page says so.

## Tests and checks

- `web/tests/test_market_whatif_2026_12_24.py` (19): the fall and the put worked out by hand, the day's edges in Indian time, a changed capital through the
  book's own way, corrections of today's and of older fills, an old book without the list, passes with every kind of refusal, each page with and without its parts.
- Mutation check: 47 of 47, and 34 of 34 in the fixes of the review.
- Independent review, a reader and a skeptic: 24 points; four could show a wrong or empty main figure (a held stock that is also a pick, money put in
  counted as profit later in the day, a corrected fill of the same day, the largest checks missing from the scan card). 22 fixed; one is a limit above
  (the old holding typed in by hand); one (a whole book that moves against Nifty) cannot happen in practice.
- Full suite pending.

## Deployment

Shipped in Shipment set 2: PR damandamanaulakh-tech/MARS#296, main = `e964897a464e630e32793a3158ee91f68e63dfc8`, live 06:36 IST 25 Dec 2026. The full record is in
`docs/repairs/releases/2026-12-24-stop-on-close-switch.md`. Runtime proof is the owner opening the page.
