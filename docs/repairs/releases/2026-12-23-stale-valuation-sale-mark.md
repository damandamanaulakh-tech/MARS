# EXR-11 — an old "valuation target down" sale mark goes when a newer month says hold (row S28)

Owner, MARS Upgrade Table row S28: approved; 23 Dec 2026: "Keep shipping the pending approved".

## The fault

Once a month each valuation target is re-marked with the market. When the new target is at or under the
month-end close, the holding is marked for sale (`val_target["exit_due"]`) and sold at the next in-session pass
as `VAL_TARGET_DOWN`. Nothing ever removed that mark. If the sale could not happen for a whole month - the
valuation exit switched off across a month-end, or no price the app may sell at - the next month could judge
the target healthy, write "Above the month-end close - held" in the journal, and the holding was sold anyway.

## Change (`trading/engine.py`, `_valuation_remark`)

- A newer month that really compares the re-marked target with a close and finds it healthy removes the mark.
- A month that compares nothing leaves the mark exactly as it is: a split or bonus that straddles the
  month-end close; no close and no price at all; a split or bonus still waiting for its price check (the stored
  close can already be divided while the holding is not, so a true "down" can read "held"); no close stored
  in the judged month itself (a suspended stock: the last bar may be the very close that set the mark); and every month that ends early (the Sensex or the stock's own
  close not stored yet, a missing leg level, a target never restated for an old split, the switch off).
- A month that is "down" again keeps the mark and records its month (`exit_due_month`, new).
- The journal line `VALUATION_REMARK` now says what the holding carries after the pass (`exit_due`), and
  `exit_due_cleared` / `exit_due_was_set_for` when an old mark went, with the reason in words. The trade's own
  amendment record carries `exit_due_cleared` too.
- The line names what the target was really compared with - the close and its day (`close_day`), a stand-in bar
  from before the month-end, or this pass's own price - instead of always calling it the month-end close.
- One untrue sentence corrected: a month with no close and no price printed "Above the month-end close - held",
  a check that was never made. It now says it was not judged (`judgement: skipped_no_close`).

A mark set before this change has no month; it is removed by the same rule and the journal says "set by an
earlier month".

## Money impact

EXIT: a holding whose newest monthly judgement is "hold" is no longer sold on an older one. A fresh mark still
sells at the next pass, exactly as before; the stop, the trail, the take-profit and the time limit are not touched.
No buy, size or stop rule changes. First effect: the December re-mark, on the first pass of January.

## Known limits

- **Found while reviewing this row, not changed here:** a cash dividend lowers the target on the book (row S27) but
  not the level the monthly re-mark starts from (`val_target["t_entry"]`), so the next re-mark writes the target
  back up by the dividend, and a close between the two reads "held" where it should read "down". Recorded as
  NEW-30; it is a small completion of row S27.
- The mark is not aged. If a holding is marked and then nothing can be judged for months, it still sells when
  it can: the newest judgement the app has is still "down".
- After five days without the month-end close the pass's own live price is used, as before. That judgement
  can set the mark, so it can remove it too.

## Tests

- `trading/tests/test_stale_valuation_sale_mark_2026_12_23.py` (24): the mark goes on a newer healthy month
  (unit and through the whole pass, switch off then on); an undated old mark goes; down again keeps it; a
  straddling split, a split still being checked, no close, and five kinds of un-marked month leave it; the live-price judgement; a fresh mark
  still sells; an unmarked holding gets no new words; the mark survives a save and load.
- `test_split_restates_valuation_target_2026_11_30.py`: the list of known non-price fields gained
  `exit_due_month` (that test exists to make a new field declare itself).
- Mutation check: 21 of 21 guards caught.
- Independent review, 23 Dec: two low points (the stand-in bar, the wrong words for a live price), both fixed.
- Full local suite: 5,472 passed, none failed (23 Dec 2026).

## Deployment

PR damandamanaulakh-tech/MARS#276 squash-merged 13:02 IST 23 Dec 2026 under the owner's standing go of 23 Dec ("Keep shipping the pending
approved"). All 12 CI checks passed on 82283d6, the 13:00 exit check had saved (13:01:49 IST), write_error None, pending exports 0. Main =
`ae0899f3f713e69367455154e568989cb664727d`. Live 13:04 IST: `/healthz` `build_commit` = `ae0899f3f713e69367455154e568989cb664727d`, book save confirmed 13:04:00 IST by the new process,
write_error None, pending exports 0; the one-time stop reset still reads "done" and did not run again. Still to see: the next month's
re-mark on a holding that carries an old sale mark.
