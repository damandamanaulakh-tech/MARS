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
- The scan route latched the same way: a pre-open scan (a restart's boot catch-up, the login
  catch-up) judges the kill switch before it stops at MARKET_CLOSED_NO_ENTRY.
- A 1:1 bonus was already safe: S20 applies a decisive ratio on that very quote.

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

The same "due today, not applied" set is used by:
- the screens (dashboard and Positions value the holding at its last mark, so they show no false
  loss and no false "under stop");
- the stop watch (no "stop overdue" flag or alert from a stored close that may already be adjusted
  while the stop is not);
- the exit pass's no-quote branch (a price held out on purpose is recorded as held for the
  corporate action, never as "No live quote ... Reconnect Upstox", which went to the phone);
- the owner's Sell button and Close all (their own message: the action is due today and not applied
  to the holding yet).

The journal line is written once a day per stock AND reason, so a pre-open hold never hides a
different hold later that day. After the open its text says the app has NOT applied the action
(an action it cannot apply), never that it applies it at the open.

## Money impact

On a held stock's split or bonus day, a price check before 09:15 can no longer latch the daily loss
halt on the stock's new-basis price, so the book is not sold at the open for a loss that never
happened. A real loss in other holdings still trips the halt (tested). That one stock's exits wait
for the open (from 09:15 the action is applied and its price is used again).

## Known limits

- If the corporate-action rows cannot be read, nothing is held: before the open the original fault
  can come back for that minute (the rows are read once a minute).
- If the adjuster cannot apply the action on the ex-date (a consolidation that would leave less than
  one share, or a fault inside the adjuster for that stock), its price stays held for the whole day
  and its exits wait; the journal (CORPORATE_ACTION_UNAPPLIED and the PRICE_HELD line) says so, and
  the owner can sell at a typed price.
- A ratio action that Upstox and NSE date differently is S20's case (revised ex-dates).

## Tests

`trading/tests/test_split_day_preopen_kill_switch_2026_12_16.py` (13) and
`web/tests/test_split_day_preopen_screens_2026_12_16.py` (3), through the real exit pass, the real
scan and the real pages, market hours on:
- the pre-open price of a 1:2, 1:3 and 1:4 bonus never latches the kill switch, journals no false
  "stop due" and no false "no live quote", leaves no fake equity point, and the 09:30 check applies
  it and sells nothing;
- a pre-open scan never latches the kill switch;
- a real loss elsewhere still latches it;
- only an action due today and not absorbed holds a price (not tomorrow's, yesterday's, an applied
  one, an open S20 record, one on a stock bought on the ex-date, a row the adjuster never applies,
  a ratio of 1);
- the scan and owner-sale filters hold it too; a 1:1 bonus is still settled on the pre-open quote;
- a pre-open hold never hides a later hold of another kind; an action the app cannot apply is
  explained as not applied after the open;
- no "stop overdue" from an adjusted stored close before the action is applied;
- the screens show no false loss; the Sell button and Close all give their own message.

Each fixture holding carries yesterday's mark, as every live holding does. On main eaa8f37, 11 of the
13 engine tests fail (the 1:1 and real-loss tests pass on both, as they should).

Mutation check: 17 guards switched off one at a time, each caught by a failing test.

## Independent review (16 Dec)

Two lenses (money path, records), two skeptics per finding, a critic. Upheld and fixed: the screens
still showed the fake pre-open loss; the once-a-day journal line hid a later hold of another kind;
an action the app cannot apply was held all day with false wording on the journal and the owner's
sale messages; the known-limits text was backwards about unreadable rows; the record understated
the scan route and no test ran scan(); the test count was wrong; a held price produced a false "no
live quote, reconnect Upstox" phone alert (critic); the stop watch still flagged a false "stop
overdue" from an adjusted stored close (critic). None moved money.

## Deployment

PR damandamanaulakh-tech/MARS#263 squash-merged 15:38 IST 16 Dec 2026 on the owner's order ("Move for s23"),
after all 12 CI checks passed on 536651f and with live health clean (save confirmed 15:37:17 IST,
write_error None, pending exports 0, after the close). Main = `94cc9f58b38db7cbd2645bf55659c19d2b845ae5`.
Live 15:40 IST: `/healthz` `build_commit` = `94cc9f58b38db7cbd2645bf55659c19d2b845ae5`, book save confirmed 15:39:40 IST, write_error None,
pending exports 0, saved book 12.13 MiB of 16.

Runtime proof owed: the next held stock's split/bonus ex-date (a pre-open pass journals PRICE_HELD with
reason `due_at_open`; no KILL_SWITCH latch from a pre-open price).
