# EXR-12 part 1 — row S27: a cash dividend on a held name is credited and its levels move

Owner on the MARS Upgrade Table, row S27: "OK" (store these actions and adjust levels, or hold exits,
on their ex-date; the owner's S7 rule: the company's own announcement decides). On 16 Dec the owner
asked for the critical S rows within the weekly quota. Part 1 covers cash dividends (regular and
special); demergers, capital reductions and rights stay for part 2.

## Fault (pre-existing, exit-rule audit 1 Dec, critic 2)

The daily NSE fetch stores every corporate-action row for held names, but `parse_rows` keeps only
share actions. On a dividend's ex-date the price drops by about the dividend; the app neither credited
the cash nor moved the levels. The drop read as a loss, and a large special dividend could fire the
stop: a Rs 20 special dividend on a Rs 320 holding opens it at about 300, under a 304 stop - a
STOP_LOSS on a holding whose owner lost nothing, with the dividend never credited.

## Change

- `corporate_actions.parse_dividend(subject)`: the rupees per share after each "dividend" word
  ("Rs 10", "Rs.4.50", "Re.0.75", "Rs 4/-"); a final + special row is their sum; no rupee amount
  (an old "50%" row, "Nil") = None, never a guess. `parse_dividends(rows)`: one per symbol|ex-date,
  the same subject from two sources counted once. `dividends_for_many(symbols)`: the store (daily
  NSE fetch) + this process's own fetch, one store read.
- `engine._apply_dividends`, run inside `apply_corporate_actions` (so at the top of every exit pass
  and scan, and in the scheduler's adjuster job), after the share actions: for every held name whose
  dividend ex-date is after the buy, on or before today and inside the last 5 sessions, not yet in
  `pos.ca_applied` (key `DIV|SYMBOL|ex-date`): cash `qty x rupees` credited; stop, target and trail
  peak lowered by the same rupees per share; buy price and quantity unchanged. On the ex-date it
  waits for 09:15 IST. Journal `DIVIDEND_CREDITED` once per dividend; an amendment row
  `DIVIDEND_EX_DATE` on the holding. No sale, ever. Dividend lines do not trigger the split history
  re-fetch.

## Unchanged

Share actions (S20-S22), stops' and targets' rules, buys, sizes.

## Known limits

- A dividend whose ex-date passed while the app was down for more than 5 sessions is not credited
  late (the split window).
- The cash is credited to the book; the trade's own P&L (exit minus buy price) does not include it,
  so Closed Trades and the measured-Kelly sample read the price change only.
- A valuation target re-marked monthly from its record may move the target back up by the dividend.
- Demergers, capital reductions and rights are still not adjusted (part 2).

## Tests

`trading/tests/test_dividends_ex_date_2026_12_16.py`: amounts read from eight wordings; no amount
means no dividend; one row per ex-date; credited and levels moved once; waits before the open; no
dividend for a buy on the ex-date; not credited late past 5 sessions; not credited before the
ex-date; an unreadable lookup changes nothing; the daily fetch rows reach the step; a large special
dividend no longer fires the stop.
