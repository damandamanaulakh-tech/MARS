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
- `engine._entry_stop_width(pos)` reads, in order: the kept width; the fill's own stop and price in
  the holding's entry evidence ("entry_record", every buy since decision evidence, 12 Nov); the stop
  while still below the buy price ("current_stop", the old reading); else 0 ("unknown": the floor is
  2.5% and the category stop, as before). A width read the first time is kept on the holding, so
  it cannot shrink later. A fraction, so a split or bonus leaves it unchanged.
- `PaperPosition.danger_bar`: the date of the daily bar that caused a tighten or a half sale. The
  same bar never acts again (journal `DANGER_SAME_BAR`, held line `danger_already_acted_on_bar_<date>`);
  a new bar is new evidence. A half sale that waits for a fresh price does not mark the bar.
- Each danger journal line now carries `entry_width_pct`, `entry_width_source` and `bar`.

## Unchanged

The 12 tripwires, the 2.5% leash, the "1 fire = tighten, 2+ = half" rule, the once-a-day guard, the
alert-only window, stops, targets and every buy rule.

## Known limits

- A holding bought before decision evidence (before 12 Nov) whose stop was already moved before then
  has no record of its entry width: the reading falls back to the stop it has now (the old reading),
  which can be narrower than the width accepted at entry. It is kept from the first read, so it never
  shrinks further.
- The same-bar memory reads the last bar of the history the exit pass loads. A bar the store holds
  for today (an intraday partial) counts as a new bar.

## Tests

- `trading/tests/test_danger_entry_width_and_bar_2026_12_16.py` (9): the 12% trace never narrows after
  the stop passes the buy price; entry-record reading kept; unmoved-stop reading kept; unknown falls
  back; owner ticket width; save/load and older file; same bar sells no second half (journal once a
  day); same bar tightens no second time, a new bar does; a waiting half exit does not mark the bar.
- `trading/tests/test_danger_guard_2026_11_27.py::test_a_new_day_re_arms_the_layer` now feeds a new
  bar on the new day (it pinned the re-firing on the same bar, which is the fault).
