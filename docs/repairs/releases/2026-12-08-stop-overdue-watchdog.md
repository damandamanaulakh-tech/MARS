# OWN-STOP-02 — a day's close under the stop sells at the next check (row S5)

Owner, 2 Dec 2026, MARS Upgrade Table row S5 (overdue-stop watchdog): "Sell at the next pass." Owner,
8 Dec 2026, on what "under its stop" means: **"day's close only"**. On 7 Dec: "start S5 next after X8".

## Fault

The stop is checked on live prices at each 30-minute check. A holding can close a day under its stop
between two checks - or on a day a check was held for want of a price - and open above it the next
day, and then the stop never fires. The owner's trades show it: KALYANKJIL (stop 684.14) closed under
its stop on 17-19 Nov and was sold on 20 Nov; JUSTDIAL opened under its stop on 26 Oct and was sold
on 27 Oct. Nothing flagged a holding sitting under its stop with no sale.

## Change

`trading/stop_watch.py` (new; display-free, reads only the stored daily history and the position):

- `overdue(position, frame, now, cfg)` returns the close, date and stop when:
  - the most recent COMPLETED session's close (a daily bar dated before today, IST - today's bar may
    still be forming and never counts) is at or under the position's stop. That is check_exit's
    stop: the position's own stop price, or the segment's stop percentage from entry when none is
    stored;
  - that stop was already in force at that close. `stop_set_since` takes the latest of three times:
    the entry, a recorded amendment that moved the stop (the danger layer's tightening, the owner's
    levels, a corporate action), and a split/bonus ex-date. A close at or before that time does not
    count;
  - the holding is not intraday (squared off the same day) and exits are not turned off (buy-and-hold).
- `trading/exits.py` is a sealed research input and is not touched.

Engine (`refresh`, the exit loop): when no other rule fires, `stop_watch.overdue` on the holding's
stored daily history:

- if it says so, the holding is sold with reason `STOP_OVERDUE`. The sale uses the fresh price (row
  X8), even if the price has recovered above the stop since - that is the owner's rule;
- the decision records a `stop_close` gate (the close against the stop);
- one `STOP_OVERDUE` journal line is written per holding per closing day, and it reaches the phone
  (push);
- with markets closed the sale waits for the first in-session check, recorded as
  `EXIT_DUE_MARKET_CLOSED` as for every rule.

Elsewhere:

- `STOP_OVERDUE` counts in the measured-Kelly record (a verdict on the trade, like `STOP_LOSS`);
- the trade-check page reads it as met when the recorded close is at or under the recorded stop;
- the At-risk list (row X2) shows a flagged holding as due: "It closed at Rs X on D, at or under its
  stop (Rs S), and was not sold that day; the next in-session check sells it". It reads the latest
  `STOP_OVERDUE` line written after the holding's entry, about the last completed session.

Money impact: a holding whose last completed day closed at or under its stop is sold at the next
in-session check even if the price has recovered. Before, it stayed open until a live price was at or
under the stop again. No other rule, level or size changes.

## Tests

- `trading/tests/test_stop_overdue_2026_12_08.py` (14):
  - the rule: under / at / above the stop; today's forming bar never counts; a stop raised after
    the close; a holding bought after it; a close before a split; intraday and buy-and-hold left out;
    the segment percentage when no stop is stored; missing or broken history;
  - the real exit pass: sells `STOP_OVERDUE` on a recovered price with the `stop_close` gate and one
    journal line; no close under the stop, no sale; markets closed records once and sells nothing;
  - the trade check, the measured record, the phone, and the previous session across weekends and
    holidays.
- `web/tests/test_stop_overdue_card_2026_12_08.py` (2): the At-risk card lists a flagged holding as
  due with its close and stop; a line about an older day is not shown.
- Mutation runs: removing the engine hook, the "stop in force at that close" check, the "today never
  counts" check, the split check, the once-a-day journal, the old-line check on the page, the card's
  fallback, or the intraday exclusion each fails a test.
