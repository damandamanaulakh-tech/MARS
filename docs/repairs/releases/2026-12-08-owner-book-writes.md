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

## Review, 8 Dec 16:00 IST

The full suite on the first cut: 4,645 passed, 11 failed. Two were real, and both are fixed:

- Sell had lost the "finite price" check on a fetched live price.
- The split-first step could raise on an unusual engine object.

The other nine: a test stand-in book without the lock, and limit-order fixtures without a status
(an order without a status now reads as open).

An independent review (two lenses, two skeptics per finding) upheld 10 findings; 4 were refuted.
Most come from "Sell anytime": an owner sale no longer waits for a running pass, so a pass must
never meet a holding that vanished under it. Fixed:

1. **The root cause** (high): `_close` and `_open` now REPLACE the holdings dict instead of
   changing it in place, as does manual add. A pass iterating the book keeps the dict it started
   with and never meets "dictionary changed size during iteration". That covers the scan's
   per-holding loops, `risk.can_open`'s sums, intraday recovery, the drawdown map and
   `portfolio_marks`. Only these three writers ever change the dict during trading.
2. **A scan stopped with KeyError when the owner sold a name the same pass had just bought**
   (high, found twice). The entry record is now captured right after each open
   (`_entry_record`, which falls back to the closed trade), and the bookkeeping reads that.
3. **A pyramid add could debit cash for a holding the owner sold** (high). Inside the book lock the
   holding is checked to still be the one planned; a sale during the re-fetch skips that name only.
4. **The split refusal depended on which check applied the split** (high). The Sell form now
   carries the quantity the page showed (`shown_qty`). A typed price is refused when the quantity
   has changed since, whoever changed it.
5. **A filled limit order could be flipped to "cancelled" by a second order check** (medium, found
   twice). The "already held" check before the mode lock is removed. It runs only inside the lock,
   after the status check.
6. **Direct holding reads were left in the valuation pass, the valuation re-target and rotation
   sales** (medium and low). They now skip a sold name (rotation: `position_gone`).
7. **The book-value test also passed on the old code** (low). It now holds an owner sale on the
   book while the value is read.

Mutation runs after the review: 22 guards removed one at a time. 21 fail a test. The remaining one
is equivalent: the order status check before the lock, which the check inside it covers.


## Review round 2, 8 Dec 20:00 IST

A fresh review of the round-1 fixes (two lenses, two skeptics per finding; 20 agents, none
failed). 7 findings survived, 5 distinct; 2 were refuted. Each skeptic reproduced its finding with
the real code. All five are fixed and pinned by a test that fails on the code before the fix:

1. **A limit fill could buy the same name twice** (low likelihood, money). `_fill_locked` held the
   mode lock but released the book lock when `engine._open` returned, then read the holding by key
   to tag it and set the owner's levels. An owner sale in that gap (sales take only the book lock,
   "Sell anytime") made that read raise; the order stayed "open", OWNER_ORDER_FILLED was never
   written, and the next check filled it again. The open and the order's record-keeping are now
   one step under the book lock, and the holding is read with `.get`. Test
   `test_a_limit_fill_and_its_record_are_one_step_a_sale_cannot_split`.
2. **A typed-price Sell refused for a changed quantity said "split or bonus applied"** (medium,
   found twice) even when the change was a danger half exit, a pyramid add or a sale and re-buy.
   The refusal stays (round-1 fix 4); it now has its own code `qty_changed` and banner ("the app
   sold part of it, added to it, or applied a split"). The split-first refusal keeps
   `split_applied`. Test `test_a_typed_sell_after_an_app_half_exit_says_the_quantity_changed_not_a_split`.
3. **The 5-minute Intraday pass recorded a name it just bought as "not selected"** when the owner
   sold it before the pass's bookkeeping (medium, found twice). Round-1 fix 2 covered the main scan
   only; `_finish_side_pass` now receives the entry records captured at each open. Test
   `test_a_side_pass_buy_the_owner_sells_before_the_bookkeeping_stays_recorded_bought`.
4. **The book-value test still passed on the pre-S12 code** (low). It held the book before the
   read started, so the old unlocked code read both halves before the sale. It now stops the reader
   between its two reads (cash read, holdings not yet) and the sale tries to land there; on the
   unlocked code a whole position goes missing (₹10,000 in the test).
5. **The "/healthz answers while a Sell waits" test passed with the sale on the event loop** (low):
   a test client that is not entered gives each request its own event loop. The client is now
   entered, so both requests share one loop as on the live server.

Refuted: the early stop sweep reading `trades[-1]` after `_close`, and rotation's "freed" amount
including an owner sale's proceeds.

## Review round 3, 9 Dec

A review of the round-2 fixes (together with S13 and S35's fixes) upheld four S12 findings; all are
fixed, each pinned by a test that fails without its fix:

1. **The limit-fill test did not prove the lock** - with the lock removed and `.get` kept, every
   assertion still passed. It now checks that the owner's sale landed after the fill's record-keeping
   (the sold holding already carries the owner's tag).
2. **The entry record read the book without the lock**, so a sale part-way through `_close` (the
   holding gone, its trade not yet written) returned no record. `_entry_record` now reads under the
   book lock.
3. **A ticker with "&" (M&M.NS) was cut in the message link** - the Sell redirects now URL-encode
   the ticker.
4. **A code comment claimed the quantity check sees a sale and re-buy** - it cannot when the quantity
   is the same; the comment now says so.


## Deployment

PR #254 was squash-merged on 14 Dec 2026 at 12:04 IST, on the owner's "ship S12 once healthz is
clean" (the owner's earlier order: "ship S12 after S5 once all 12 checks pass").
- Before the merge: all twelve CI checks were green on 1c5263d (since 9 Dec, main unchanged), the
  live book's last save was confirmed (12:01:40 IST), nothing was pending, the 09:20 rotation was
  complete. The market was open; the merge was timed between the 12:00 and 12:30 exit checks,
  right after a confirmed save.
- Main and deployed revision: 67d63a2d02b254eeb1bc78885681e7ce30b915d2.
- `/healthz` at 12:06 IST: `build_commit` 67d63a2, book save confirmed 12:05:38 IST, `write_error`
  None, pending exports 0.
- Runtime proof still owed: the owner's Sell, Close all and BUY on the live book, each booked once
  and journaled once.
