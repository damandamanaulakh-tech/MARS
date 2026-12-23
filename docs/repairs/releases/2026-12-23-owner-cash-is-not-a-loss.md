# EXR-07 / XR-058 — cash you put in or take out is not read as a loss (row S24)

Owner, MARS Upgrade Table row S24: approved; 23 Dec 2026: "Keep shipping the pending approved".

## The fault

The drawdown ladder and the daily loss rule compare today's total with a remembered total and act on the
**percentage** between them. When Starting Capital changes, the cash moves; the remembered numbers did not move
with it in a way that keeps the percentage:

| What the owner does | What the rule read before | What happened |
|---|---|---|
| Peak 5.50 Cr, book 5.00 Cr (-9.1%), takes 1 Cr out | 4.00 against 4.50 = **-11.1%** | the -10% step sells half the holdings (live today) |
| Same book, puts 5 Cr in | 10.00 against 10.50 = **-4.8%** | the -8% buy stop lifts and the -10% step arms again |
| Takes cash out during the day | the day's start did not move at all | a "loss" of the cash taken out |
| Any change after the day's last pass | the next day starts from the last equity point, which still holds the old cash | a "loss" or a hidden loss the next morning |

The last two act only through the daily -2% rule, which the owner switched off (S10 part 1); the first two are
live. The same evening case existed for a price correction on `/trades/correct`.

## Change

- `trading/paper.py` `sync_capital`: the drawdown peak and the day's start are **scaled with the book** (both are
  multiplied by new total / old total), so every rule reads the same percentage just after the change as just
  before. One equity point is added - the last real reading plus the cash moved - so the next day starts from
  the right number. The real reading before it is kept.
- The whole change is one block under the book lock. An owner sale takes only that lock, so before this its cash
  could be lost between the read and the write, or its save could land half way through the change.
- The `CAPITAL_ADJUST` journal line says what moved, from and to (`baselines_moved`).
- `web/trade_audit.py` `shift_baselines` (price corrections): **the rule is unchanged** - peak and day start move by
  the same rupees - and the restated equity point is added. A correction is different from new cash: the peak
  was read on a book that held the same wrong rupees, so peak + correction is the peak the book really had.
  The point is added only when the last reading was taken **with the wrong fill in the book** (typed wrong at
  18:00, corrected at 18:05, last reading 15:35: that reading was right and stays).
- A Settings save that does not change Starting Capital returns before it takes the lock, as before.

## One thing that differs from the first plan, for the owner

The backlog's proposed fix said "move them by the same amount". For a capital change that is what the peak
already did, and it is what produced the -11.1% above. The change uses **the same share** instead.

## Money impact

EXIT and BUY: changing Starting Capital no longer sells holdings, lifts the -8% buy stop or re-arms the -10%
step by itself. No other rule, stop, size or target changes; nothing happens until Starting Capital changes or
a correction is tapped.

## Known limits (stated, not changed here)

- After cash is taken out, the same rupee fall is a bigger percentage of a smaller book, so later falls count for
  more. Taking cash out and putting it back is therefore not perfectly neutral if prices moved in between.
- The change is measured on the last stored prices. If those are old, the percentage read at the next pass is
  the real one, which can differ from the one shown when the change was made.
- A correction tapped before any reading held the wrong fill still moves the peak by those rupees (as before this
  row), so the peak can sit a little too high until the book passes it.
- A deposit is still refused while free cash is below zero (`CAPITAL_ADJUST_BLOCKED`), as before.
- The dashboard's "cash at the start of the day" line still counts a same-day capital change as cash the day
  started with (display only).
- The added point is stamped with the time of the change but carries the last reading's prices. A later fix that
  judges how old the last point is (EXR-05) must not take its time as the age of a price.

## Tests

- `trading/tests/test_owner_cash_is_not_a_loss_2026_12_23.py` (25): through the real exit pass - taking cash out
  sells nothing at -9.1%, putting cash in does not hide a real -12%, a deposit does not arm the half-sale
  again, the -8% buy stop holds; the daily rule mid-day and the next morning; a refused withdrawal; an emptied
  all-cash book; the journal line, save and load, no second application; no other thread can enter the
  change; the validation report reads a withdrawal as flat; corrections keep their rupee rule and leave one point.
- `test_exit_ruler_ocean_ladder_2026_10_02.py::test_the_peak_moves_with_a_capital_change`: the pin changed on
  purpose, 4.20 Cr to 4.16 Cr, and now also checks that the percentage is unchanged.
- `web/tests/test_correction_and_last_reading_2026_12_23.py` (4): the owner's tap on real audit rows, an open holding and a
  closed trade, with the last reading before and after the wrong fill.
- Mutation check: 24 of 24 guards caught.
- Independent review, 23 Dec: two points, both upheld by a skeptic and fixed (the reading older than the wrong
  fill; a Settings save waiting for the book lock).
- Full local suite: 5,501 passed, none failed (23 Dec 2026).

## Deployment

PR damandamanaulakh-tech/MARS#277 squash-merged 15:03 IST 23 Dec 2026 under the owner's standing go of 23 Dec ("Keep shipping the pending
approved"). All 12 CI checks passed on 2713962, the 15:00 exit check had saved (15:01:25 IST), write_error None, pending exports 0. Main =
`b94580418c6e04c4b1d19c558b3514df692c3751`. Live 15:04 IST: `/healthz` `build_commit` = `b94580418c6e04c4b1d19c558b3514df692c3751`, book save confirmed 15:04:15 IST by the new process,
write_error None, pending exports 0. Still to see: the next change of Starting Capital, which journals the moved peak and the moved baseline.
