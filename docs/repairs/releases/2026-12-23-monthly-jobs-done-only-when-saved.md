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
  comes back the next trading day for them. When the database refuses that note too, the end of the block writes it again
  together with its own stamp. One refused batch does not hold up the others; two in a row mean the
  database itself, and the run ends. A row that can never be stored (no name, field or date) is not counted as
  refused. As before, and by the owner's note on this row, a stock the source answers nothing for still counts as asked.
- **A step past its limit** learns that it was given up on and stops at its next checkpoint: between two batches of
  company figures, before the member lists are saved, between two days of the NSE archive (the days already fetched are
  stored, so a slow archive still moves on), between two stocks of the price pull, and before the buy list is
  replaced. It records no completion after that. The journal line `DATA_REFRESH_STEP_TIMEOUT` says so.

## Money impact

None on buys, exits or sizes. The buy list can no longer be replaced by a rebuild that finished after the block gave up on it.

## Known limits

- A step stuck inside one single request stops only when that request ends; it then records nothing.
- Steps without a checkpoint finish late in the background: the ones that make one short request each (index tail, sector
  indices, FII tide, SEBI orders) and the three recomputes after the price pull (breadth, register, valuation). Their
  writes are repeatable, are read from the stored prices of that evening, and mark neither the month nor the block as done.
- The morning price top-up, the last part of XR-069, is row D27.

## Independent review, 23 Dec

One reviewer: seven points, all reproduced, all fixed. The two that mattered: when the database was down, the note that names
were owed was refused with them, so the block did not come back although the journal said it would; and an archive
catch-up given up on threw away the days it had fetched. The others were wording that was untrue in rare cases and names
counted as refused although nothing had come for them.

## Tests

- `web/tests/test_monthly_jobs_owed_2026_12_23.py` (20): each missing part, the resume, last month's record, one and two refused
  batches, a row that is never written; every checkpoint with a step that is really given up on.
- `web/tests/test_weekly_step_timeout_2026_11_27.py`: the journal wording follows the new behaviour.
- Mutation check: 31 of 31 guards caught.

## Deployment

PR damandamanaulakh-tech/MARS#280 squash-merged 18:46 IST 23 Dec 2026 under the owner's standing go of 23 Dec ("Keep shipping the pending
approved"). All 12 CI checks passed on 374a7df; full local suite 5,629 passed; market closed, both rotations complete, no job running,
write_error None, pending exports 0. Main = `b48eff65381c751f576e9790ed20d8c15286ca4f`. Live 18:47 IST: `/healthz` `build_commit` = `b48eff65381c751f576e9790ed20d8c15286ca4f`,
book save confirmed 18:47:27 IST by the new process, write_error None, pending exports 0. Still to see: the first weekly block and the first
monthly jobs after this build (January's lists and company figures).
