# AUD-003 / ROOT-ROUTE-14 — the owner's buttons that change the book (row S12)

Owner, MARS Upgrade Table row S12 (goals R04 "make owner portfolio mutations atomic" and R19, including
ROOT-ROUTE-14 the Seed button): "Simple rule when the manual add position - OK". On 8 Dec: "start S12
next after S5", and five answers on the options cards:
- the Seed button: **"Remove it"**;
- the sale buttons: **"Sell anytime"**;
- + ADD MANUAL with too little cash: **"Refuse if short"**;
- a cancelled limit order that can still fill: **"Yes, fix in S12"**;
- owner sales on a split's ex-date: **"Yes, apply first"**.

## Fault

A read-only map (two readers and a completeness critic, every cited line checked) found:

- **+ ADD MANUAL** checked "already held", then debited cash and inserted the holding outside any lock.
  - Two taps debited twice and kept one holding.
  - A scan buying the same name between its own check and its booking overwrote the import (or the
    reverse). Both debits stayed and one holding was lost.
  - A save running meanwhile could see the cash debit without the holding.
  - It had no cash check and could drive cash below zero.
- **Seed my holdings** re-created the six June-2026 starter holdings at June prices whenever one was not
  held, with no lock, no journal line and no record.
- **Sell, Close all and Sector exit** read the holding without a lock and sold it with `_close`.
  - If an exit pass sold the name in between, `_close` raised `KeyError`. Sell showed an error page.
  - Close all and Sector exit stopped half-way, before their journal line and save, so the sales made
    so far lived only in memory until another save.
  - The reverse also held: an owner sale during an exit pass stopped that pass. The rest of the book's
    stops, the kill switch, the drawdown ladder and the save were skipped.
  - Sell and Sector exit ran on the web server's event loop, so a wait for the book behind a save
    froze every page, `/healthz` included. That is the 28 Sep outage class: a failed health check
    restarts the app and loses the book since the last save.
  - An intraday holding sold in the 15:30 minute raised an error page.
  - The market-hours check ran once before the work, so a Close all crossing 15:30 sold after the close.
- **The book's value** read cash and then the holdings separately. A sale landing between the two reads
  showed the book a whole position lower. The daily kill switch reads that number.
- **Owner sales never applied today's split or bonus first**, unlike every engine pass. On an ex-date,
  before the 09:15 pass, a Sell booked an unadjusted quantity at the post-split price: a fake 50% loss.
- **Limit orders**: the fill never re-checked that the order was still open after waiting for the mode
  lock. A cancel or a second check could leave an order both filled and cancelled, or buy one the owner
  had cancelled.

## Change

**Seed.** The route, its six-row list, the button and its banner are removed (POST
`/positions/seed-mine` now answers 404). The system tags `seed_june_2026` and `real_holding` stay, as
older holdings carry them.

**+ ADD MANUAL** (`/positions/new`) is one operation:
- the input checks first;
- then the mode lock (no scan or exit pass runs meanwhile; a 30 s wait, then "busy, nothing changed",
  `add_busy`);
- inside it, the book lock around the duplicate check, the cash check (`cash_short`, the amount short
  shown), the holding with its record, the debit and the journal line;
- then the save.

**Sell anytime.**
- `_close` and `_exit_half` refuse a name no longer held with `position_gone`, under the book lock.
- Every engine sale site skips such a name and goes on: the exit loop, kill switch, drawdown ladder,
  danger half exit, rotation, the early stop check and pyramid. Their direct reads of the holding now
  skip a missing one.
- The owner's buttons share `_owner_close`. Under the book lock it re-checks that the name is still
  held, builds the decision from that holding and books it; no network call happens inside the lock.
  Each outcome:
  - `already_sold` (another check sold it first);
  - `no_fresh_price` (row X8);
  - `left_open` with the reason (for example `intraday_market_closed`);
  - `closed`.
- **Sell** reports `already_sold` instead of an error page.
- **Close all and Sector exit** list `already_sold` and `left_open` in their journal line, which is
  always written with the save (try/finally). They re-check the market hours before each name.
- **Sell and Sector exit** run off the event loop (`run_in_threadpool`). Sell re-checks market hours
  after fetching its price.
- `Portfolio.equity` reads cash and holdings together under the book lock.

**Split first.** Sell, Close all and Sector exit call the engine's own ex-date adjuster before
selling, as every engine pass does. If it changed the holding being sold and the owner typed a price,
the sale is refused (`split_applied`): the price was typed on the pre-split screen. A live price sells
the restated holding.

**Limit orders.**
- `_fill_locked` does nothing unless the order is still open.
- `cancel` and the 15:25 expiry run under the mode lock, so a fill already under way finishes first.
- Cancel waits up to 30 s, then says busy (`cancel_busy`). Cancelling an order that already filled,
  expired or was cancelled says so (`order_not_open`) instead of "cancelled".

Money impact: none on any rule, level or size. A manual add with too little cash is refused, where
it used to drive cash below zero. On a split's ex-date an owner sale books the restated quantity. A
name already sold is never sold twice; it was not before either, but the button used to fail.

## Tests

Mutation runs: each of 14 guards removed one at a time fails a test (the re-check under the book lock, the exit loop and kill switch skipping a name, the per-name market check, the sale off the event loop, the cash check, the add under the mode lock, the split refusal and split-first, the already-sold report, the fill status check, the cancel under the lock, the order-not-open message, the value read under the lock).

- `web/tests/test_owner_book_writes_2026_12_08.py`:
  - the Seed route and button are gone;
  - manual add: recorded once, a second tap refused; refused when cash is short; busy while a pass
    holds the mode lock; two concurrent adds debit once;
  - Sell of a name sold meanwhile says so;
  - Close all: skips a name sold meanwhile and always journals and saves; a refused sale leaves the
    name open and still journals; stops when the market closes mid-way;
  - the web server answers `/healthz` while a Sell waits for the book;
  - a Sell and a Close all apply today's split first, and a typed price after a split is refused;
  - a cancelled order never fills; Cancel waits its turn and says busy; cancelling a filled order
    says so.
- `trading/tests/test_owner_sold_meanwhile_2026_12_08.py`:
  - `_close` / `_exit_half` refuse a name no longer held;
  - the exit pass and the kill switch go on when the owner sold a name meanwhile;
  - the book's value waits for a sale holding the book.

## Raised to the owner, not changed (outside the row)

- Purging the universe reloads the engine mid-rotation (no money moves).
- Other screens that save on the event loop: Settings save/reset and the Den precompute.
- A Sell button on a page loaded before a same-day sale and re-buy sells the new holding (the form
  carries the ticker, not the trade).
- Manual add still turns a bad date into today and stamps a made-up score of 70 (ROOT-ROUTE-14
  residuals).
