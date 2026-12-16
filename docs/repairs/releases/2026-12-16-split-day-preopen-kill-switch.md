# EXR-06 — a price taken before the open on a split day never latches the kill switch (row S23)

Owner, MARS Upgrade Table row S23 ("A refresh just before 09:15 on a split day can trip the kill
switch"): "OK" - do not evaluate the kill switch on a position with an unapplied ratio action.
16 Dec 2026: "Go for S23".

## Fault

Exit-rule audit 1 Dec, item U4. Reproduced on main eaa8f37 through the real exit pass
(`engine.refresh`), for a 1:2 bonus (ratio 1.5), a 1:3 and a 1:4:
- A refresh at 09:10 IST on the ex-date (an owner Refresh tap, the login catch-up, a restart's
  boot catch-up) read Upstox's pre-open price, already on the new share basis.
- The ex-date adjuster applies a split at the open, and row S20's price check settles only a ratio
  the price can decide (1:1 and larger). So before 09:15 a 1:2 bonus had no record at all, and its
  price went into the pass against the OLD quantity.
- The book read a fake loss (one third of the holding's value), the daily kill switch latched, and
  a false "STOP_LOSS is due ... market is pre open" line was journaled. The latch holds all day, so
  the 09:30 check sold EVERY quoted holding as KILL_SWITCH, although the bonus was applied by then.
- A 1:1 bonus was already safe: S20 applies a decisive ratio on that very quote. The scan route no
  longer latches before the open (it stops at MARKET_CLOSED_NO_ENTRY).

On the live book one holding is capped at 5%, so a 1:2 bonus alone fakes about 1.7%; other
holdings' real pre-open dips can carry it over the 2% line. Rare, and it sells the whole book.

## Change

`engine._ca_due_not_applied` and the S20 price filter (`_drop_ca_conflicts`): a held stock whose
split, bonus or consolidation is due TODAY and that it has not absorbed (no applied key, no S20
record; bought before the ex-date) takes no price from a quote until the action is applied. The
quote leaves the pass - exits, the early stop sweep, marks, the kill switch, the drawdown ladder and
the equity point - and the holding keeps its last mark. Journal CORPORATE_ACTION_PRICE_HELD, reason
`due_at_open`, once a day. The same filter serves the scan and the owner's bulk sale. From the open,
the adjuster applies the action first (S20/S21), so the rule no longer matches.

## Money impact

On a held stock's split or bonus day, a price check before 09:15 can no longer latch the daily loss
halt on the stock's new-basis price, so the book is not sold at the open for a loss that never
happened. A real loss in other holdings still trips the halt (tested). That one stock's exits wait
for the open (from 09:15 the action is applied and its price is used again).

## Known limits

- If the adjuster cannot apply the action on the ex-date (its rows unreadable), that stock's price
  stays held for the day and its exits wait; the journal says why.
- A ratio action that Upstox and NSE date differently is S20's case (revised ex-dates).

## Tests

`trading/tests/test_split_day_preopen_kill_switch_2026_12_16.py`, through the real exit pass with
market hours on: the pre-open price of a 1:2, 1:3 and 1:4 bonus never latches the switch, journals
no false "stop due", leaves no fake equity point, and the 09:30 check applies it and sells nothing; a
real loss elsewhere still latches; only an action due today and not absorbed holds a price (not
tomorrow's, yesterday's, an applied one, an open S20 record, or one on a stock bought on the
ex-date); the scan and the owner sale filters hold it too; a 1:1 bonus is still settled on the
pre-open quote. A row the adjuster never applies (rights, a dividend) or a ratio of 1 never holds a price
(defensive; the parser never produces one). 8 tests; 5 fail on main eaa8f37 (the kill switch
latches); the real-loss and 1:1 tests pass on both, as they should. Each fixture holding carries
yesterday's mark, as every live holding does (without one the kill switch is never judged).

Mutation check: 8 guards switched off one at a time, each caught by a failing test.
