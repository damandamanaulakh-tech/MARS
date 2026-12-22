# EXR-08 + XR-060B + EXR-09 — rows S25 + S26: the danger layer keeps the entry stop width and the bar it acted on

Owner on the MARS Upgrade Table: S25 "OK", S26 "OK". On 16 Dec the owner asked for the critical S
rows within the weekly quota.

## Faults (pre-existing, from the 1 Dec exit-rule audit, U8 and U9)

- **S25 (EXR-08 / XR-060B).** `engine._danger_pass` floors each danger tighten at the wider of 2.5%,
  the holding's category stop and its entry-stop width, but read that width off the CURRENT stop
  under the guard `0 < stop < entry`. After one tighten lifted a winner's stop above its buy price,
  the width read 0 and every later leash fell to the category's 5%: a momentum holding with a 12%
  ATR stop got a 12% leash on the first danger day and 5% on every one after, and an ordinary dip
  sold it as STOP_LOSS at a level the owner's rule says should not exist.
- **S26 (EXR-09).** The layer kept no memory of which daily bar it judged. When a held name's stored
  bar did not advance (the morning top-up missed it), the same bar's tripwires fired again the next
  day and sold another half (1,000 -> 500 -> 250 -> 125).

## Change

- `PaperPosition.entry_stop_width` (fraction of the buy price) + `entry_stop_width_source`, set by
  `engine._open` for every buy (scan, owner ticket, limit fill) and by `orders.apply_custom_levels`
  for the owner's own ticket stop. Saved to the file and Mongo with the holding; an older file loads
  with 0 and "".
- `engine._entry_stop_width(pos)` reads, in order: the kept width; the owner's own ticket stop applied
  right after the buy (an `OWNER_LEVELS` row with a stop, before any danger tighten: "owner_ticket");
  the fill's own stop and price in the holding's entry evidence ("entry_record", every buy since
  decision evidence, 12 Nov); for a holding bought before that, the stop before its first recorded
  move when nothing was dropped from the record ("first_recorded_move"); the stop while still below
  the buy price ("current_stop", the old reading); else 0 ("unknown": the floor is 2.5% and the
  category stop, as before). A width read the first time is kept on the holding, so
  it cannot shrink later. A fraction, so a split or bonus leaves it unchanged.
- `PaperPosition.danger_bar`: the date of the daily bar that caused a tighten or a half sale. The
  same bar never acts again (journal `DANGER_SAME_BAR` once per holding per bar per day, held line
  `danger_already_acted_on_bar_<date>`); a new bar is new evidence. A same-bar skip does not use up
  the once-a-day guard, so a bar the morning top-up lands after the first check is judged at the next
  check. A half sale that waits for a fresh price does not mark the bar.
- Each danger journal line now carries `entry_width_pct`, `entry_width_source` and `bar`.

## Unchanged

The 12 tripwires, the 2.5% leash, the "1 fire = tighten, 2+ = half" rule, the once-a-day guard, the
alert-only window, stops, targets and every buy rule.

## Independent review (16 Dec: two lenses, a skeptic per lens, a critic)

Upheld and fixed, each with a test: a holding booked before this change with the owner's ticket stop
read the engine's replaced stop from the entry record (now the `OWNER_LEVELS` row is read first, both
ways); a same-bar skip used up the once-a-day guard, so a new bar landing later the same day was never
judged (now it is not counted; the line is written once per bar per day); a holding bought before
entry evidence and tightened since had its original stop on record but unread (now read from the first
recorded move). Refuted as design choices and listed below: a corrected entry price and a pyramid add.
Mutation: 22 of 22 guards caught.

## Second review (21 Dec: two lenses, a skeptic per lens, a critic)

Upheld and fixed, each with a test that fails on the code before it:
- An owner ticket bought before the stop-move log (9 Dec) whose `OWNER_LEVELS` row was later pushed out
  of the 8 KB record by two danger tightens read the engine's replaced stop from the fill. The ticket
  also wrote its stop into the holding's own note ("Custom levels: stop -10% (Rs 90)"), which is never
  trimmed; that note is now read before the fill's stop (source `owner_ticket_note`).
- A holding that acted before this build loads with no remembered bar, so a stuck bar the morning after
  the deploy could act once more on the very bar it already acted on. The bar of that action is already
  on record (the `DANGER_TIGHTEN` row's decision, and the exit record of a danger half sale of the same
  trade); it is now read once and kept on the holding. Only a danger half sale counts.
Refuted: a stale-bar check that ends in an alert ("existing stop already tighter") uses up the
once-a-day guard - unchanged behaviour, an alert moves no stop and sells nothing; and a stop-move log
that began after the first moves gives a lower-bound width labelled "first_recorded_move" - the leash
is never narrower than the decided fallback (the label is the only thing that is off).
Critic (listed under Known limits, not changed): a stop the old code already narrowed before this
deploy stays where it is.
Mutation: 29 of 29 guards caught.

Third review (22 Dec, of the second-review fixes; a skeptic per lens, a critic): no defect upheld. One
cheap follow-up taken: "only a danger half sale counts" looked for a danger gate on the exit record, but
every exit record carries one (missing gates are filled in as "skipped"), so the check filtered nothing.
It now requires the danger gate to have PASSED, and its test sets the gate to "skipped" (a record the app
does produce) instead of deleting it.

## Known limits

- A holding bought before decision evidence (before 12 Nov) whose stop was already moved before then
  has no record of its entry width: the reading falls back to the stop it has now (the old reading),
  which can be narrower than the width accepted at entry. It is kept from the first read, so it never
  shrinks further.
- The same-bar memory reads the last bar of the history the exit pass loads. A bar the store holds
  for today (an intraday partial, only on the Yahoo last-resort path) counts as a new bar, and the
  finished bar of that date the next day counts as the same bar.
- A stop the OLD code already narrowed before this deploy (a second tighten that read the width off
  the moved stop) stays where it is: the danger layer never moves a stop down, so the fixed pass
  journals "existing stop already tighter" with the entry-width leash beside it, and that holding can
  still sell at the narrower stop. Putting such stops back to the entry width would lower a stop the
  danger layer set, which its "never loosened" rule forbids - an owner decision, not part of this row.
  The affected holdings can be told from the record (each DANGER_TIGHTEN carries its leash and the
  stops before and after).
- The kept width is the width accepted at the buy. An owner price correction of an open holding
  (/trades/correct) or a pyramid add (off by default) re-prices the entry but not the kept width.

## Tests

- `trading/tests/test_danger_entry_width_and_bar_2026_12_16.py` (24; 5 from the second review): the 12% trace never narrows after
  the stop passes the buy price; entry-record reading kept; unmoved-stop reading kept; unknown falls
  back; owner ticket width; save/load and older file; same bar sells no second half (journal once a
  day); same bar tightens no second time, a new bar does; a waiting half exit does not mark the bar.
- `trading/tests/test_danger_guard_2026_11_27.py::test_a_new_day_re_arms_the_layer` now feeds a new
  bar on the new day (it pinned the re-firing on the same bar, which is the fault).

## Deployment

PR damandamanaulakh-tech/MARS#266 squash-merged 15:01 IST 22 Dec 2026 on the owner's orders ("ship S25 after
S10 part 1b once all 12 checks pass"; 22 Dec: "do not wait for 3:30 or market off hours, proceed for pending"),
after all 12 CI checks passed on faf99b0 and with live health clean (save confirmed 15:01:17 IST, right after
the 15:00 exit check; write_error None, pending exports 0). Main = `b17221d3a282268626a0878204a40b8e2a30d29d`.
Live 15:03 IST: `/healthz` `build_commit` = `b17221d3a282268626a0878204a40b8e2a30d29d`, book save confirmed 15:02:53 IST by the new process,
write_error None, pending exports 0.

Runtime proof owed: the next `DANGER_TIGHTEN` journal line on a holding bought with a wide stop (a Momentum
volatility-based stop or an owner ticket), whose `leash` is not narrower than the entry width; and no second
`DANGER_TIGHTEN` or `SELL_PARTIAL` for one holding on one price bar. Stops the old code narrowed before
15:03 IST 22 Dec stay as they are until row S53 (shown to the owner first).
