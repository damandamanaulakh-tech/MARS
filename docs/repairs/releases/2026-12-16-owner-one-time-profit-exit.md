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
- **Armed once, on the live book only:** a start-up step (`state._arm_owner_orders`) arms the
  order on a book loaded from the database (journal OWNER_ORDER_ARMED), once, and not after its
  last day. The exit pass acts only on an armed order, so a test book, a replay or a JSON-only run
  is never touched (the first full test run caught exactly this: 45 tests that price a holding 5%
  or more above its buy price saw it sold).
- **When:** the first exit check in market hours after the deploy, right after the early stop
  sweep. Outside market hours it waits.
- **How:** the same sale path as every exit (`_close`): the S13 booking check, the S20/S21
  split/bonus holds, the trade evidence. Reason `OWNER_EXIT_5PCT`; the decision records it as an
  explicit owner command.
- **Held back:** a holding with no tradeable price at that check, or one the booking check or a
  split/bonus hold refuses, is retried at the next checks while it is still up 5% or more. A holding
  below 5% at the order is not part of it, even if it rises later. One holding's fault never stops
  the rest (listed as failed).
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

A stock sold this way can be bought again by a later scan if it still clears every buy rule; the
order does not block that.

## Tests

`trading/tests/test_owner_profit_exit_2026_12_16.py` (10), through the real exit pass: a book the
order was never armed on is never touched; the start-up step arms it once, on the live book only,
and not after its last day; up 5% or more
sold once and the rest kept; nothing outside market hours; a holding with no tradeable price waits
and is sold while still up, dropped when it fell below, and a holding that rose later is not sold;
a booking refusal waits; one holding's fault never stops the order; the order lapses after 17 Dec;
the record rides the book both ways; measured Kelly leaves it out and the trade check names it.
Mutation check: 17 guards switched off one at a time, each caught by a failing test.
