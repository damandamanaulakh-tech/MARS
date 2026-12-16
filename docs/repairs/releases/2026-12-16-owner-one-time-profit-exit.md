# OWN-EXIT5-01 — sell every holding up 5% or more, once, from the back end

Owner, 16 Dec 2026: "Also exit from all trade which are at 5% plus margin on positive". Asked
whether it was one time or a rule, and whether to add a button: "Its one time no button, nothing is
needed just do it from back end", "No button its for now one time from back end".

## Change

A session cannot reach the live book, so the order is a one-time step in the exit pass
(`engine.refresh`), run when this build is live:
- **Which holdings:** every holding whose fresh, tradeable price (the same quote check every exit
  uses) is at least 5% above its buy price. "5%" is the price against the buy price, before the
  sale's charges.
- **Armed once, on the live book only:** a start-up step (`state._arm_owner_orders`, saved by the start-up checkpoint, no save of its own) arms the
  order on a book loaded from the database (journal OWNER_ORDER_ARMED), once, and not after its
  last day. The exit pass acts only on an armed order, so a test book, a replay or a JSON-only run
  is never touched (the first full test run caught exactly this: 45 tests that price a holding 5%
  or more above its buy price saw it sold).
- **When:** the first exit check in market hours after the deploy, right after the early stop
  sweep. Outside market hours it waits.
- **How:** the same sale path as every exit (`_close`): the S13 booking check, the S20/S21
  split/bonus holds, the trade evidence. Reason `OWNER_EXIT_5PCT`; the decision records it as an
  explicit owner command.
- **Which holdings, settled at the order:** at that first check a holding is judged by that
  check's own price, even one not usable for a sale (an expired 1-minute candle, a closing price),
  else a mark stored that same day. A holding below 5% then is not part of the order, even if it
  rises later; each one left out is listed in the record (`left_out`: ticker, gain, the price it
  was judged on). A mark from an earlier day never decides: a holding with no price and no mark
  from that day waits with its gain unknown and is judged by its first tradeable price.
- **Saved every 10 sales:** the book and the order's record are saved after every 10 sales, so a
  mass sale never rides on one save that could cross the 16 MiB document limit (the S52 size map's
  critic: each sale adds about 80 KB of closed-trade evidence until it is archived). If the database
  refuses one of these saves, nothing more is sold at that check; the rest wait for the next check
  (journal `paused_for_save`). A restart after a checkpoint reruns the order on the holdings left.
- **Held back:** a holding up 5% or more with no tradeable price at that check, or one the booking
  check or a split/bonus hold refuses, is retried at the next checks while it is still up 5% or
  more. One holding's fault never stops the rest (listed as failed).
- **Once:** the record lives on the book (`owner_orders`, saved to the file and to Mongo both ways),
  so the sales and the "done" mark are saved together; a save that never lands leaves both undone
  and the next process runs it on the book it reloads. The order closes when nothing waits, or
  lapses after 17 Dec (journaled).
- **Journal:** one OWNER_PROFIT_EXIT line: the holdings sold (price, buy price, gain), the ones
  waiting, the ones below 5%, any that failed. Each sale also has its SELL line.

## Money impact

Every holding up 5% or more is sold once, at its live price. Nothing else changes: targets (k x
ATR, about +20% for a typical momentum stock), stops, the trail, scores, sizes and entries stay as
they are. The sale is the owner's, not a strategy verdict: measured Kelly and the loss halt leave it
out (as with every owner sale), and the trade check on Closed Trades names it as your order.

**The daily loss halt is not tightened by it.** The halt's limit is 10% of the book the day
started with (open holdings plus today's losers). Selling many winners at once would shrink that
book mid-day, so a category could stop buying on fewer than half the losers it needed that
morning. The holdings the order sold that day are counted back as part of that book (each sale
records its holding's own category). The scan's decision, its CONSECUTIVE_LOSS_HALT line (which
names the open holdings and the order's sales apart) and the /risk card all read that one count;
the halt is otherwise unchanged.

**The forward-validation report counts these sales**, as it counts every owner sale: a sold
scan-opened holding becomes a completed trade in the live strategy's cohort, and the report lists
it among "owner exit legs". Its win rate and expectancy will rise by these sales; read them with
that count beside them.

A stock sold this way can be bought again by a later scan if it still clears every buy rule; the
order does not block that.

## Tests

`trading/tests/test_owner_profit_exit_2026_12_16.py`, `web/tests/test_owner_profit_exit_startup_2026_12_16.py` (the real start-up arms it inside its one checkpoint save, and not after 17 Dec) and `web/tests/test_owner_profit_exit_risk_card_2026_12_16.py` (the /risk card reads the scan's count), through the real exit pass: a book the
order was never armed on is never touched; the start-up step arms it once, on the live book only,
and not after its last day; up 5% or more sold once and the rest kept; nothing outside market
hours; a holding with no tradeable price waits and is sold while still up, dropped when it fell
below, and a holding that rose later is not sold; a price that exists but is not tradeable (a
closing price) is never sold on; a booking refusal waits; one holding's fault never stops the order;
the order lapses after 17 Dec; which holdings the order covers is settled at the order (by any price or the stored mark);
the daily loss halt still counts the holdings the order sold (both halt settings); an order that
never ran says so when it lapses; a mass sale saves the book every 10 sales, and a refused save
stops the selling for that check and the rest are sold at the next; the record rides the book both ways, including the saved database
document built by the real save; a waiting holding that falls below 5%, that another check sells,
or that was sold and bought back meanwhile is named as no longer part of the order; the phone names
the order and its sales; measured Kelly leaves it out and the trade check names it as your order,
keeping its notes on the price the sale used.

Mutation check: 39 guards switched off one at a time, each caught by a failing test.

## Independent review (16 Dec)

Two lenses (money path, records and screens), two skeptics per finding, a critic.
- **Upheld and fixed:** the order acted on every book until 17 Dec, test books and replays
  included (now armed only by the start-up step on the live book); a waiting holding that dropped
  out was never recorded (now named, with a journal line); the waiting list matched by ticker only,
  so a holding sold and bought back meanwhile could be sold as part of the order (now matched by
  its buy time); the phone pushed the sales as unexplained SELLs (now "your one-time +5% order");
  the trade check skipped its notes on the sale price for these sales (they are priced by the
  engine, not typed by you, so the notes stay); the database test did not build the real saved
  document (it does now); the tradeable-price check had no test (one added).
- **Critic, upheld and fixed:** a holding whose price could not be used for a sale at the first
  check waited with its gain unread, so one below 5% at the order could be sold later (now judged
  by any price or its stored mark); selling many winners shrank the daily loss halt's book and
  tightened it for the rest of the day (now counted back); an order that never ran lapsed with a
  line that read as if it had finished (now "it NEVER RAN").
- **Second review of the fixes, upheld and fixed:** a mark of any age could decide which holdings
  the order covers, so a holding up 9% today could be left out for good on a +3% mark from days
  before (now only a price or mark from that day decides, and the ones left out are listed); the
  /risk card still judged the halt on the shrunk book and could show a category halted while the
  scan kept buying it (now the same count); the halt line called the sold holdings "open" (now
  named apart); the never-ran lapse text put the order's window in the wrong place; a test could
  not tell a holding's own category from the pass's mode (a swing holding is now tested).
- **Critic, disclosed, not changed:** the forward-validation report counts these sales in the
  live cohort, as with every owner sale (see Money impact).
- **Refuted:** a mass sale overflowing the saved book; a re-buy by a later scan (true, and stated
  above, not a fault).
- **Open, the owner's decision:** measured Kelly leaves owner sales out, so this order takes every
  current winner out of its sample while the holdings it did not sell, mostly the weaker ones, are
  counted when they close later. Momentum's size cap reads that sample, so it can stay at the
  minimum ticket longer than the strategy's record alone would say. Left as every owner sale until
  the owner decides.

## Deployment

PR #262 was squash-merged on 16 Dec 2026 at 11:33 IST, between two exit checks, on the owner's
"No button its for now one time from back end" (the order is for today).
- Before the merge, at 11:33 IST: all twelve CI checks were green on 180aba7; the 11:30 exit check
  had saved at 11:31:57 IST, `write_error` None, pending exports 0; the 09:20 rotation had finished
  5 of 5 segments.
- Main and deployed revision: 60ccd3558180157e61a7d91a9f6fe00b2b008495.
- `/healthz` at 11:34:53 IST: `build_commit` 60ccd35, book save confirmed 11:34:40 IST (the start-up
  checkpoint, which carries the armed order), `write_error` None, pending exports 0, saved book
  13.42 MiB of 16.
- Runtime proof still owed (a session cannot read the live journal): OWNER_ORDER_ARMED at start-up,
  then OWNER_PROFIT_EXIT and the SELL lines (reason OWNER_EXIT_5PCT) at the 12:00 IST exit check, on
  the owner's Closed Trades and journal.

