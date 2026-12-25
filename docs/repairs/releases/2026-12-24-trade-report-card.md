# NEW-45 — the trade report card (rows B1, P1, P2, P3, P6, A2, A3, A6, A17, U16; Shipment set 2, part 1)

Owner, 24 Dec 2026: "make a fresh set of shipment with all formula addition which n where table say not in mars". Set 2 of the MARS Upgrade Table
has eight parts; this is the first.

## Changes

- **Closed Trades > Trade report card** (`/trades/report`, owner only, `web/trade_report.py`). Each segment side by side: profit after charges, charges,
  return on the money in it, winners, average win and loss, what a trade makes, profit per rupee risked, worst fall and days under the peak with the
  holdings counted at every day's stored close, Sharpe and Sortino, longest run of losses, best and worst while held, what winners kept, losers that
  were up first. "Bad luck alone" puts the same trades in 10,000 other orders. Also: the average and the middle price path 1 to 60 trading days after
  a buy with the first stop and target, what stocks did 5, 10 and 20 days after the sale, Intraday picks nobody bought, and wins by weekday, time and
  size of the buy.
- One buy is one trade: one stock bought at one moment, its partial sales together, through a split and through shares added later. Your buys, a holding you typed in,
  your sales, book-wide sales and trades corrected for a split stand on their own line. A figure from fewer than ten trades is not shown.
- **Net % is after charges** (row A17): Closed Trades, the Trades file, a sale's journal line and the losing-Intraday list showed the price change under
  that name, so a trade that lost money after charges could show a plus. The price change is still there under its own name. The journal file works both
  out for every sale line, old ones too.
- **The Trades file names the segment** (row B1) in a new last column, empty when the record does not say.
- A finished skipped pick keeps its result when the same stock is skipped again (row A17); before, the new one overwrote it. One that is still followed is
  never dropped to keep a finished one; the Scan page lists both kinds with the day they were skipped.
- **The study behind Set 2** (`research/formula_batch_2026_12_24/`): 41 published rules of other apps on 11,055 Momentum buys, 2015 to 2026. No buy rule
  passed. One sale rule did, narrowly: the stop judged on the day's close (row U18). None is built. The same folder makes the Colab notebook that runs
  the rules on the owner's own closed trades.

## Money impact

None. No buy, sale, size, stop or target reads any of this.

## Limits

- The Intraday line lacks the worst half of its losing trades, taken out on the owner's order of 1 December; the page says so.
- A stock whose stored prices do not fit its fills (a split in between, no stored day) gives its profit on the day of the sale only; the page counts them.
- Records of older trades that were moved to the database are read back for their first stop. Buys before 12 November have no first stop on record and are left out of "per rupee risked".
- Intraday picks nobody bought: the stored passes start when New strategy goes live; before that, the journal line of the day names its first 20.
- The book keeps the newest 5,000 closed trades; the card reads those.

## Tests and checks

- `web/tests/test_trade_report_2026_12_24.py` (45): every figure on trades worked out by hand, a split, damaged records, a refused database read, the page.
- `trading/tests/test_formula_batch_2026_12_24.py` (10): the study's rules and its replay.
- Independent review, 24 Dec, by two readers and a skeptic, over this part and part 2: 24 points, 22 upheld, all fixed. The serious ones: 164 of 200 trades fell out of "per rupee risked" as the book
  moved their records away; a segment that bought nothing any more showed a growing loss; followed picks were dropped for finished ones.
- Mutation check: 123 of 123 guards caught over parts 1 and 2.
- Full local suite with parts 1 and 2: 6,468 passed, none failed.

## Deployment

Shipped in Shipment set 2: PR damandamanaulakh-tech/MARS#296, main = `e964897a464e630e32793a3158ee91f68e63dfc8`, live 06:36 IST 25 Dec 2026. The full record is in
`docs/repairs/releases/2026-12-24-stop-on-close-switch.md`. Runtime proof is the owner opening the page.
