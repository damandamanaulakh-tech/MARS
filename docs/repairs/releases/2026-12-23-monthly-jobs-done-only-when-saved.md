# XR-069 / NEW-04 — a data job is done only when what it fetched was saved, and a step that was given up on stops (rows D7 and D10)

Owner, MARS Upgrade Table rows D7 and D10: approved ("OK."). 23 Dec 2026: "Keep shipping the pending approved".

Both rows sit in the evening data block and change no trading rule, so they are one change.

## The faults

**D7.** Two monthly jobs marked themselves done although part of the work was missing, so the missing part waited a month:

- *Nifty 50 / 200 / 500 member lists:* the month was stamped when **any one** of the three lists was saved.
- *Company figures (about 1,200 stocks, in batches of 50):* a batch counted as done whatever the database answered. A refused
  batch was written down as finished.

**D10.** A weekly step that passes its time limit cannot be stopped from outside, so the block moves on and the step was left
running. It could finish minutes later and write over what came after it: a late buy-list rebuild, a "month done" stamp,
a journal line saying the price pull was complete when the block had just recorded it as unfinished.

## Change

- **Member lists:** the month is stamped only when all three are stored. The ones already stored are remembered and not
  fetched into the store again; the journal names what is still owed, and the next weekly slot asks again.
- **Company figures:** when the database does not confirm every row of a batch, those names are owed and the evening block
  comes back the next trading day for them. One refused batch does not hold up the others; two in a row mean the
  database itself, and the run ends. A row that can never be stored (no name, field or date) is not counted as
  refused. As before, and by the owner's note on this row, a stock the source answers nothing for still counts as asked.
- **A step past its limit** learns that it was given up on and stops at its next checkpoint: between two batches of
  company figures, before the member lists are saved, between two days of the NSE archive, between two stocks of the price
  pull, and before the buy list is replaced. It records no completion after that. What it had stored stays stored. The
  journal line `DATA_REFRESH_STEP_TIMEOUT` says this instead of "left running".

## Money impact

None on buys, exits or sizes. The buy list can no longer be replaced by a rebuild that finished after the block gave up on it.

## Known limits

- A step stuck inside one single request stops only when that request ends; it then records nothing.
- The steps that make one short request each (index tail, sector indices, FII tide, SEBI orders) have no checkpoint of their
  own: their writes are repeatable and mark nothing as done.
- The morning price top-up, the last part of XR-069, is row D27.

## Tests

- `web/tests/test_monthly_jobs_owed_2026_12_23.py` (14): each missing part, the resume, last month's record, one and two refused
  batches, a row that is never written; every checkpoint with a step that is really given up on.
- `web/tests/test_weekly_step_timeout_2026_11_27.py`: the journal wording follows the new behaviour.
- Mutation check: 22 of 22 guards caught.
