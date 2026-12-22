# Row S53 (OWN-STOPRESET-01): one-time reset of stops the old danger code narrowed below the entry width

Owner, 22 Dec 2026: "Add a reset row" (asked after rows S25+S26: the fix stops NEW narrowing; stops the old
code had already narrowed stay narrow, because the danger layer never lowers a stop).

## Problem

Before row S25 went live (22 Dec 2026, 15:03 IST) a danger tighten read the stop width "accepted at entry"
off the CURRENT stop. After a first tighten had lifted the stop, that width read smaller - 0 once the stop
was above the buy price - and the next tighten's leash fell to the 2.5% / category floor (traced 12% -> 5%).
Those holdings carry a stop closer to the price than the risk accepted at the buy, so an ordinary dip sells
them where the entry-width leash would have held.

## Change

A ONE-TIME step, on the live book only.

- Rule (`trading/stop_reset.py`, pure): for each non-intraday holding whose levels were moved,
  1. PROVE the record: its DANGER_TIGHTEN journal lines since the buy, in time order, must reproduce
     today's stop (each line consistent with itself, each stop above the one before, the last equal to
     the stop now), and the first tighten must not be narrower than the entry width on record. A split or
     bonus, a dividend, a pyramid add or a corrected buy price on record = not replayed. The entry width
     must come from a record of the entry (the fill, or the owner's ticket).
  2. REPLAY with the fixed leash: at each tighten that WAS narrower than the entry width, the stop the
     fixed code would have set is price x (1 - entry width); a tighten that was not narrower keeps its own
     recorded stop; an "existing stop already tighter" alert is replayed with max(its leash, entry width).
  3. WRITE only when the replay is below today's stop by 5 paise or more and not below the entry stop.
- A holding that fails any proof is LISTED with its reason and left exactly as it is.
- Apply (`web/stop_reset_apply.py`): stop lowered, `custom_levels` kept, target / trail peak / quantity
  untouched; one STOP_RESET amendment on the holding's record (and its stop-move log); ONE journal line
  `STOP_RESET` in plain words with every reset (old -> new) and every listed holding with its reason; the
  phone gets that line. The order is stamped on the book (`owner_orders["stop_reset_2026_12_22"]`), so the
  changes and the "done" mark are saved together or not at all.
- Job (`web.scheduler.stop_reset_job`): 15 minutes after start-up, off the start-up path; reads the danger
  journal strictly from memory, the overflow file and the archive (bounded to the day before the oldest
  tightened holding was bought - `db.find_journal_archive_lines(since=)`); a failed read, a book not loaded
  from the database or a busy book = nothing changed, tried again in 15 minutes (8 tries), at 16:05 IST on
  trading days and at the next start-up. Under the audit, mode and share-action locks; lines written while
  the archive was read are read again under the locks.
- `/healthz` `stop_reset`: state and counts (no names).

## Money impact

Only DOWN: no stop is raised, so the step cannot cause a sale. A reset holding gets MORE room - the room
the fixed rule gives every holding tightened since 22 Dec. The cost, stated: a reset holding that keeps
falling is sold lower than its old (too tight) stop would have sold it. Nothing else changes: no buy rule,
no target, no size, no other exit.

## Known limits

- Row S26 ("the same daily bar never acts twice") is not replayed - old journal lines carry no bar. A
  tighten the fixed code would have skipped as a repeat stays in the replay, which leaves the stop tighter
  than the full fixed code, never looser.
- An "already tighter" alert that never reached the journal cannot be seen; the replay may then sit lower
  than the fixed code would have set. In practice an alert raises the replay only when the category stop
  was widened between two tightens.
- Holdings with a split / bonus, dividend, pyramid add or corrected buy price are listed, not replayed.
  They keep their narrow stop until the owner decides (the journal line names each).
- A holding whose entry width is not on record (bought before entry records, 12 Nov, with no owner ticket)
  is listed.
- The danger journal of the last weeks must be readable: lines lost in a past outage make the record fail
  its proof, and the holding is listed.

## Tests

`trading/tests/test_stop_reset_2026_12_22.py` (12): the reset; an untouched holding; rounding of the
recorded leash; skips; owner tickets; every "listed" reason; untrusted widths; records that do not
reproduce the stop; alerts; the holding's own lines only; the write check; and 600 random price paths on
which the replay is compared with a simulation of the fixed code (never above the old stop, never below
the entry stop). `web/tests/test_stop_reset_job_2026_12_22.py` (17): apply (the holding, its record, the
journal line, the stamp); a holding that cannot be judged or applied is left whole; a stop that moved
meanwhile; the job reads the three journal copies, applies once and saves; nothing to do; unreadable
journal / no database / book not from the database / busy book change nothing and try again; no database
configured; a refused save; a tighten written during the read; the start-up slot; `/healthz`; the phone
line; the archive's time bound.
Mutation check: 60 of 60 guards caught.
