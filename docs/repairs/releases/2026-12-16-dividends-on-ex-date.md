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
  ("Rs 10", "Rs.4.50", "Re.0.75", "Rs 4/-", "Rs - 26", and the typos "Divdend" / "Dividned"); a
  final + special row is their sum; no rupee amount (an old "50%" row, "Nil") = None, never a guess.
  `parse_dividends(rows)`: one per symbol|ex-date. Rows of different dividend types (a final and a
  special listed apart) are added; rows of the same type or with no type word (a book-closure and a
  record-date row, a row reworded in place that the store keeps beside the old one) count once - the
  row marked "revised" (a rate revised down), else the largest.
  `dividends_for_many(symbols)`: the store (daily NSE fetch) + this process's own fetch.
- `engine._apply_dividends`, run inside `apply_corporate_actions` (so at the top of every exit pass
  and scan, and in the scheduler's adjuster job), after the share actions: for every held name whose
  dividend ex-date is after the buy, on or before today and inside the last 5 sessions, not yet in
  `pos.dividends_applied` (key `DIV|SYMBOL|ex-date`; kept apart from `ca_applied`, which the split
  machinery reads): cash credited for the shares held before the ex-date; stop, target, trail peak
  and a last mark from before the ex-date lowered by the rupees per share; buy price and quantity
  unchanged. On the ex-date it waits for 09:15 IST. A split or bonus on the SAME ex-date is settled
  first and the dividend paid on the old shares (cash = amount x qty / ratio, levels lowered by
  amount / ratio); while that share action still waits, so does the dividend. The same amount and
  the same dividend type under another ex-date within 10 days (a revised date) is not credited again
  (`DIVIDEND_NOT_CREDITED_TWICE`); an interim and a final of the same amount are two dividends. Journal `DIVIDEND_CREDITED` once per dividend; an amendment row
  `DIVIDEND_EX_DATE`. No sale, ever. Dividend lines do not trigger the split history re-fetch.
- `portfolio_marks.collect`: a stored close from before a credited dividend's ex-date is not used as
  the mark (it is on the cum-dividend price while the cash is booked).
- `stop_watch.overdue` / `still_due` (row S5): a close judged from before a credited dividend is
  compared with the stop on the same basis (today's stop plus the dividend), so a sale owed for a
  close under the stop the day before the ex-date still happens.

## Unchanged

Share actions (S20-S22), stops' and targets' rules, buys, sizes.

## Independent review (16 Dec: two lenses, a skeptic per lens, a critic)

Upheld and fixed, each with a test: the same dividend under two NSE rows (or a reworded row) was
summed - now the largest single row; a split or bonus on the same ex-date had the dividend paid on
the post-split shares - now settled first and paid on the old shares; "Rs - 26" wording and typos were
missed; the dividend key in `ca_applied` read as a split of unknown ratio to the history-basis check
(score and danger checks paused for months), froze the valuation re-mark, made the overdue-stop check
and the owner's typed SELL refuse, and mislabelled the trade check - now kept in `dividends_applied`;
a revised ex-date credited twice; a holding without a fresh quote was marked at the cum-dividend price;
the overdue-stop check compared yesterday's close with the lowered stop.

## Second review (16 Dec: a reviewer and a critic over the rework)

Fixed, each with a test: an interim and a final of the same amount a few days apart were read as a
revised date (now the type must match too); same-day rows of different types were under-credited and a
rate revised down over-credited (now added by type, the revised row wins); a mark received before 09:15
IST on the ex-date was not lowered (the receipt is read in IST). Mutation: 29 of 29.

## Known limits

- A dividend whose ex-date passed while the app was down for more than 5 sessions is not credited
  late (the split window).
- The cash is credited to the book; the trade's own P&L (exit minus buy price) does not include it,
  so Closed Trades and the measured-Kelly sample read the price change only.
- A valuation target re-marked monthly from its record may move the target back up by the dividend.
- A rollback to a build before this change drops `dividends_applied` from the saved book; redeploying
  inside the 5-session window would credit the same dividend again.
- A dividend that waits for a same-day split or bonus is not credited if that action settles after the
  5-session window.
- A holding whose stop or target is 0 (an owner import before its first restart) has the cash credited
  but no level moved; the exit fallback reads the unchanged buy price.
- A holding with a blank or unknown mode has its stop and target rebuilt from the buy price at every
  restart (trading/exits.retag_positions_per_mode, a sealed research input), which undoes the dividend's
  level move.
- The store read is capped at 5,000 rows (also for splits); the process's own daily fetch backs it up.
- Pre-2019 "Int Div-Rs.N" abbreviations are not read (outside every 5-session window).
- Demergers, capital reductions and rights are still not adjusted (part 2).

## Tests

`trading/tests/test_dividends_ex_date_2026_12_16.py` (34): amounts read from eleven wordings; no amount
means no dividend; one row per ex-date; credited and levels moved once; waits before the open; no
dividend for a buy on the ex-date; not credited late past 5 sessions; not credited before the
ex-date; an unreadable lookup changes nothing; the daily fetch rows reach the step; a large special
dividend no longer fires the stop. Also: never a share action to the valuation or history checks; a same-day bonus settled first; a waiting share action holds the dividend; a revised ex-date not credited twice; marks move with the dividend; a stored close from before the ex-date is not the mark; a close under the stop before the ex-date is still sold. Mutation: 29 of 29 (with the second review's tests: 37 tests).

## Deployment

PR damandamanaulakh-tech/MARS#267 squash-merged 21:14 IST 22 Dec 2026 on the owner's orders ("ship S27 after
S25 once all 12 checks pass"; 22 Dec: "One at a time"), after all 12 CI checks passed on 5f6a5c3, the full
local suite passed (5,217) and with live health clean (market closed, no job running; last book save 16:51
IST, write_error None, pending exports 0). Main = `12713510d8716e81f553c0863a21f9800ad3106d`.
Live 21:16 IST: `/healthz` `build_commit` = `12713510d8716e81f553c0863a21f9800ad3106d`, book save confirmed 21:16:15 IST by the new process,
write_error None, pending exports 0.

Runtime proof owed: the first `DIVIDEND_CREDITED` journal line on a held stock's ex-date (cash credited once,
stop / target / trail peak lowered by the rupees per share, nothing sold). Part 2 of EXR-12 (demergers,
capital reductions, rights) is not built.

