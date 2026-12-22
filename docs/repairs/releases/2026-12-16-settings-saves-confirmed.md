# ROOT-ROUTE-10 + NEW-14 (the "saved" message) — row S44: a save says "saved" only when stored

Owner on the MARS Upgrade Table, row S44: "OK" (make each save confirm it landed, read it back, and
show saved / kept for this run only / refused). On 16 Dec the owner asked for the critical S rows
within the weekly quota.

## Fault

`db.save_settings` returned nothing and only logged a failure. So the Settings save and the reset
redirected with "Saved. Persisted to MongoDB", the Den 13 draft said "Draft stored" and the Den 11
target said "Target stored and read" while the database had refused the change; after a restart the
stored older values came back. A money setting changed in Settings could quietly revert at the next
restart.

## Change

- `db.save_settings` returns whether the write was acknowledged (False offline or on a refusal).
- `settings_routes._settings_stored(overrides)`: writes, then reads back every key (tuples compared as
  the lists the database returns). The Settings save and the reset redirect `saved=ok` / `saved=reset`
  only when every key came back; otherwise `saved=unsaved` / `saved=reset_unsaved` and a red notice:
  the change is in use now but NOT stored, it holds until the next restart.
- Den 13 (`valuation_chain_view.save_assumptions`) and Den 11 (`valuation_view.save_target`) read their
  value back; when it did not land the route answers `fa=memory` / `val=memory` with a red notice
  that the draft / target is NOT stored and the section may still read the copy stored before.
- A run with no database configured (dev, tests) has nothing to confirm and keeps the old "saved".
- Review 22 Dec: while the scan list in use is known to be AHEAD of the stored one (a Settings edit
  or a weekly rebuild whose write the database did not take - `state.UNIVERSE_UNSAVED`), a Settings
  save whose Custom Universe box came back unchanged WRITES the list, so the read-back covers it
  (before, "save again" wrote every field but the list and said "saved"). At any other time the
  unchanged box writes nothing, as before: after a start-up that could not read the stored settings
  the list in use is the code default, and writing it would replace the stored weekly list.
- Review 22 Dec: the Den 13 "clear draft" and the Den 11 "remove target" read back too; a clear the
  database did not take answers `fa=clear_memory` / `val=clear_memory` with a red notice (the section
  reads the stored copy first, so it would keep the old draft / target while saying "cleared").
- Review 22 Dec: a Den 11 target (or assumption box) typed as `nan` / `inf` is refused like any other
  non-number; a stored NaN in Settings reads back as stored (two NaNs are the same stored value).

## Unchanged

Every rule and the in-memory config. The other `save_settings` callers are unchanged: the ledgers
and markers, and four more owner-facing Den saves listed under Known limits. The one thing saved
that was not saved before is the unchanged scan list on a Settings save, and only while that list
is known to be unstored. The weekly rebuild notes whether its own write was taken; it does not read
back.

## Known limits

- The dashboard's mode quick-switch saves `{"mode"}` and shows no notice either way.
- After a refused Den save the section still reads the copy stored before (NEW-14's second half:
  prefer the newer in-process copy) - the notice says so.
- Four more Den saves still say "stored" without a read-back, and so do their removals: the Den 12
  inputs row ("Row stored"), the sector table ("Sector table stored"), the sandbox draft ("Draft
  stored") and a sequence-walk branch ("Branch stored."). All four are display drafts that no
  trading rule reads; they stay open under ROOT-ROUTE-10 / NEW-14.
- The weekly scan-list rebuild writes its list without a read-back; a write it knows was refused is
  repaired by the next Settings save, one that was acknowledged but lost is not.
- Pre-existing, not changed here: a Settings form opened BEFORE a weekly rebuild and saved after it
  counts as an edit of the list and puts the older list back (refused instead when that list is
  over the 1,200 cap). A stale-form check would be its own row.
- A restart forgets the "unstored" mark; it also puts the stored list back in use, so nothing is
  ahead any more.
- Settings still accepts the text `nan` in a number box sent by hand (a browser number box cannot);
  row S46 refuses it.

## Independent review (22 Dec: two lenses, a skeptic per lens, a critic)

Nine findings, all upheld, all low except the first (medium); each fixed with a test or stated above:
the unchanged universe box was not written (false "saved" after the instructed re-save, reachable
after a refused weekly rebuild write too); a stored NaN read back as "NOT stored"; the Den 11 route's
not-stored redirect had no test; the new Den 11 test left a target in the process-wide copy for later
tests; the two Den clears said "cleared" on a refused write; the record called the remaining callers
"ledgers and markers" although four owner-facing Den saves are among them; the Den read-backs were
tested only against an empty hand-back, not the older copy a refused write leaves; a NaN target was
accepted and made every later save of the card say "NOT stored"; `_settings_stored` carried a
`doc_id` parameter no caller used (removed).

## Second review (22 Dec: a reviewer and a skeptic; the critic did not run - usage limit)

Three upheld, one refuted (the stale-form case above: older than this row). Fixed, each with a test:
the Den "cleared" notices still said cleared when the write was refused AND the read-back failed
(the lenient reader hands back an empty document for a failed read) - the Den read-backs now use
the strict reader, which raises; the review-1 fix wrote the list in use on EVERY save with an
unchanged box, so after a start-up that could not read the stored settings it would have written
the 172-name code default over the stored weekly list - it now writes only while the list is known
to be unstored; the Settings read-back counted a key that did not come back as stored when its
value was None; the record's test line overstated which tests fail on the earlier code.

## Third review (22 Dec: a reviewer and a critic over the second review's fix)

One upheld by both, fixed with tests: a Settings save with an unchanged box (list marked unstored) and
the weekly rebuild at the same moment - the save read the list, the rebuild put its new list in use
and stored it, the save then stored the older list and cleared the mark, so nothing repaired it and
the next restart would scan the older list. "Put the list in use, store it, set the mark" is now one
step under `state.UNIVERSE_LOCK` for the rebuild and for the Settings save, and the save writes the
list only while it is still the list in use (a rebuild that landed meanwhile has replaced it, as the
weekly rebuild replaces any hand-typed list, and stored its own; the other fields of the form are
still saved). A save that cannot get the lock in 5 seconds (a rebuild whose write is stalled) writes
nothing and says "not stored". The reviewer walked every other state on its list (start-up without
settings, refused rebuild then refused edits, reset, mode switch, blank box): no other path stores a
wrong list and none can raise.

## Tests

`web/tests/test_settings_saves_confirmed_2026_12_16.py` (20). The first 7 fail on the code before
the row. Of the first review's 7, five fail on the app code before that review, one adds coverage
of the refused-write case (it passes on the earlier app code) and one checks the test fixture. The
second review's 4 and the third review's 2 fail on the code before them. Covered: the db return value; stored means handed
back (tuples, a different value, database down, nothing to store, a missing key); a run with no
database keeps the old "saved"; a Settings save and a reset the database did not store say so; the
Den 13 draft and the Den 11 target through their routes; the fixture leaves no Den copy behind;
saving again after an unstored universe edit writes the list; an unchanged box writes nothing
unless the list in use is known to be unstored; the mark follows the scan list only; a weekly
rebuild the database did not take sets it; a stored NaN reads back as stored; a refused Den 13
clear and Den 11 removal say so; a failed read is never "cleared" or "stored"; a refused Den write
with an older copy stored is not "stored"; a `nan` / `inf` target is refused. Mutation: 44 of 44.

## Deployment

PR damandamanaulakh-tech/MARS#268 squash-merged 23:22 IST 22 Dec 2026 on the owner's order ("ship S44 after
S27 once its review is clean"; 22 Dec: "One at a time"), after three independent reviews, all 12 CI checks
passed on 34c3bdc, the full local suite passed (5,237) and with live health clean (market closed, no job
running; last book save 21:29 IST, write_error None, pending exports 0). Main = `f25153a8282133e2781ff5b984393de3eab3c3e2`.
Live 23:23 IST: `/healthz` `build_commit` = `f25153a8282133e2781ff5b984393de3eab3c3e2`, book save confirmed 23:23:38 IST by the new process,
write_error None, pending exports 0.

Runtime proof owed: a Settings save on the live app answering "saved" (the owner's login), and - only if
the database ever refuses one - the red "in use for this run, NOT stored" notice.

