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
  - acts from 14:35 (the slot itself owns 14:30) to before 15:00 IST, at most 3 attempts on fixed slots
    (14:35, 14:45, 14:55: a 590-second cooldown against checks 5 minutes apart, so scheduler jitter cannot push
    one out), never while a rotation holds the rotation lock; a try that found a lock busy (the 5-minute
    Intraday pass holds the mode lock at 14:35 and 14:40) ran nothing and is given back, so the next check
    retries (review 1 critic);
  - a slot slept through (no record, no stamp), a slot skipped on a busy lock (stamp) and a rotation cut short
    (record) are all caught up; the run is the same 14:30 job with the mode-lock wait bounded (the resume path
    never parks on the lock);
  - journal `ROTATION_RESUME` with `slot: "14:30"` when it starts one;
  - from 15:00, an afternoon rotation still owed is journaled once as `ROTATION_AFTERNOON_SKIPPED` and not run;
    a rotation still running at 15:00 is not cut and not called skipped;
  - the morning resume keeps priority while it still has tries; once the morning has nothing left to try (or
    never fired), the afternoon is considered, and past 15:00 the skip line is written whatever the morning's
    state (review 1);
  - the catch-up checks the clock again just before its scans start: after a restart the corporate-action
    step can take minutes, and a catch-up never starts scanning at or after 15:00 (review 1);
  - a skipped afternoon record is marked `skipped_after_cutoff`, so /healthz does not show a dead record as
    running (review 1).
- `/healthz` `rotation.afternoon`: date, status, segments done, complete today, owed, catch-up attempts; and
  `rotation.running_now`: whether a rotation (either slot) holds the rotation lock right now - a stored status
  can outlive a killed process, this cannot.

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

## Review 1 (21 Dec)

Two reviewers, skeptics and a critic. Fixed: a morning that could never finish shut the afternoon catch-up
and its skip line off for the day; an exception for a late-finishing morning read the morning record's finish
time, so a morning resume that re-ran one segment after 14:30 cancelled the 14:30 pass for the other four -
the exception is removed (a late morning is followed by the afternoon pass if it can start before 15:00); the
15:00 cut-off is checked again before the scans start; a skipped record no longer reads 'running'. The critic
added two: a try that met the busy mode lock (the Intraday pass at 14:35/14:40) used up an attempt and the
10-minute cooldown, and a strict 600-second cooldown against checks 600 seconds apart let jitter drop a slot -
both fixed.

## Tests

`web/tests/test_afternoon_catchup_2026_12_21.py`: a slept-through slot runs before 15:00 with a bounded lock
wait and says so; an unfinished afternoon is resumed; not before 14:35; a complete afternoon is left alone;
past 15:00 skipped and said once; a rotation running at 15:00 is not called skipped; nothing starts while the
lock is held; a morning rotation that ran after 14:30 is not followed by another; at most 3 tries 10 minutes
apart; an unfinished morning still comes first; the slot keeps and resumes its own record (and leaves the
morning's alone); the slot stamps itself owed even on a busy lock; a catch-up does not stamp and a complete
afternoon never re-runs; the catch-up re-runs only the unfinished segments (real rotation); `/healthz` shows
the afternoon rotation; (review 1) a morning that finished after 14:30 does not cancel the afternoon; a morning
that cannot finish, or never fired, does not block it; past 15:00 the skip line is written whatever the
morning's state; a skipped record no longer reads running; a catch-up never starts its scans at or after
15:00 (the scheduled slot is never stopped by the clock); `/healthz` says whether a rotation runs now; a try
that found the lock busy does not count; the cooldown fixes the slots against jitter; the job says when it
stood down. Existing tests: the 14:30 source pin now reads the slot label (stricter: it pins the
default "14:30"); two tests that run the 14:30 job start from an empty rotation record; the bounded
rotation-history test makes its distinct rotations with a non-slot label (same-day 14:30 runs now resume one
record) and pins that three same-day 14:30 runs leave one entry. Mutation check: 25 of 25 guards caught (one
duplicate guard removed first).

## Deployment

PR damandamanaulakh-tech/MARS#271 squash-merged 05:25 IST 23 Dec 2026 on the owner's order ("ship S31 after
S30 once all 12 checks pass"; cut-off "Until 15:00"; 22 Dec: "One at a time"), after the independent review
rounds, all 12 CI checks passed on 54d22c1, the full local suite passed (5,313) and with live health clean
(market closed, no job running; last book save 03:55 IST, write_error None, pending exports 0). Main = `25cc36f4a471a5b87eeef7402f4a672cdabb3a3c`.
Live 05:26 IST 23 Dec: `/healthz` `build_commit` = `25cc36f4a471a5b87eeef7402f4a672cdabb3a3c`, book save confirmed 05:26:27 IST by the new
process, write_error None, pending exports 0; `/healthz` `rotation.afternoon` is present and
`rotation.running_now` reads false.

Runtime proof owed: on a day the app restarts or sleeps across 14:30 IST, the afternoon rotation running or
finishing from a 14:35 / 14:45 / 14:55 check (`/healthz` `rotation.afternoon`), or, past 15:00, the one
journal line saying the afternoon rotation was skipped for the day. On a day the 14:30 slot runs normally
nothing new is journaled.
