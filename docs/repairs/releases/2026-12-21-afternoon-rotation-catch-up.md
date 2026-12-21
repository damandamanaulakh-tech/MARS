# NEW-26 — a lost 14:30 rotation catches up until 15:00 IST (row S31)

Owner, MARS Upgrade Table row S31, 21 Dec 2026: "ship S31 after S30 once all 12 checks pass", and on the
cut-off card: "Until 15:00 (Recommended)" - a missed 14:30 rotation runs at the next 5-minute check if it is
before 15:00 IST; after 15:00 it is skipped for the day and the journal says so.

## Fault

The resume tick (OWN-RESUME-01) re-ran only the MORNING rotation: it read only the `daily` record and the
`daily_owed` stamp, and both were written only for the 09:20 slot. The 14:30 job stamped nothing, and when the
rotation lock was busy at 14:30 it logged "skipped" and returned. A 14:30 rotation that the app slept through,
that a restart killed, or that died part-way was not re-run that day: the afternoon second pass of all five
categories was simply lost.

## Change

- `web/rotation_progress.py`: the 14:30 rotation keeps its own record, `rotation_report["afternoon"]`
  (`SLOT_KEYS`), written at every checkpoint exactly as the morning's `daily` record; `begin` resumes today's
  afternoon record, so a catch-up re-runs only the segments that did not finish.
- `web/scheduler.py` `_deployment_topup_scan`: the scheduled slot stamps `afternoon_owed` (today's IST date)
  before anything can stop it; a complete afternoon record is never re-run; it takes `lock_wait` and a slot
  label for the catch-up.
- `_afternoon_catchup_tick` (called by the 5-minute resume tick once the morning rotation is complete):
  - acts from 14:35 (the slot itself owns 14:30) to before 15:00 IST, at most 3 attempts 10 minutes apart,
    never while a rotation holds the rotation lock;
  - a slot slept through (no record, no stamp), a slot skipped on a busy lock (stamp) and a rotation cut short
    (record) are all caught up; the run is the same 14:30 job with the mode-lock wait bounded (the resume path
    never parks on the lock);
  - journal `ROTATION_RESUME` with `slot: "14:30"` when it starts one;
  - from 15:00, an afternoon rotation still owed is journaled once as `ROTATION_AFTERNOON_SKIPPED` and not run;
    a rotation still running at 15:00 is not cut and not called skipped;
  - when the morning rotation itself finished after 14:30 (a late catch-up) it already scanned at afternoon
    prices, so no second rotation is added.
- `/healthz` `rotation.afternoon`: date, status, segments done, complete today, owed, catch-up attempts.

## Money impact

On a day the app restarts or sleeps across 14:30, the afternoon pass of the five categories now runs (or
finishes) if it can start before 15:00 IST, so buys the afternoon pass would have made can still happen; a
catch-up that starts at 14:55 buys until the rotation ends. Nothing starts at or after 15:00. Exits are
unchanged (they run on their own 30-minute timer and inside the rotation).

## Known limits

- The tick runs only while the market is open: if the app sleeps from before 14:30 until after 15:30, nothing
  is journaled for that day's lost afternoon pass.
- A catch-up holds the rotation lock like the 14:30 slot does; the 30-minute exit check runs inside the
  rotation between categories, as for the scheduled slot.

## Tests

`web/tests/test_afternoon_catchup_2026_12_21.py`: a slept-through slot runs before 15:00 with a bounded lock
wait and says so; an unfinished afternoon is resumed; not before 14:35; a complete afternoon is left alone;
past 15:00 skipped and said once; a rotation running at 15:00 is not called skipped; nothing starts while the
lock is held; a morning rotation that ran after 14:30 is not followed by another; at most 3 tries 10 minutes
apart; an unfinished morning still comes first; the slot keeps and resumes its own record (and leaves the
morning's alone); the slot stamps itself owed even on a busy lock; a catch-up does not stamp and a complete
afternoon never re-runs; the catch-up re-runs only the unfinished segments (real rotation); `/healthz` shows
the afternoon rotation. Existing tests: the 14:30 source pin now reads the slot label (stricter: it pins the
default "14:30"); two tests that run the 14:30 job start from an empty rotation record; the bounded
rotation-history test makes its distinct rotations with a non-slot label (same-day 14:30 runs now resume one
record) and pins that three same-day 14:30 runs leave one entry. Mutation check: 17 of 17 guards caught (one
duplicate guard removed first).
