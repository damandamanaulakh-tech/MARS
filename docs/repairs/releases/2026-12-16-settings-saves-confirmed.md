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
- Review 22 Dec: a Settings save whose Custom Universe box came back unchanged still WRITES the list
  in use, so the read-back covers it (before, "save again" after an unstored universe edit - or after
  a weekly rebuild whose write was refused - wrote every field but the list and said "saved").
- Review 22 Dec: the Den 13 "clear draft" and the Den 11 "remove target" read back too; a clear the
  database did not take answers `fa=clear_memory` / `val=clear_memory` with a red notice (the section
  reads the stored copy first, so it would keep the old draft / target while saying "cleared").
- Review 22 Dec: a Den 11 target (or assumption box) typed as `nan` / `inf` is refused like any other
  non-number; a stored NaN in Settings reads back as stored (two NaNs are the same stored value).

## Unchanged

Every rule and the in-memory config. The other `save_settings` callers are unchanged: the ledgers
and markers, and four more owner-facing Den saves listed under Known limits. The one thing saved
that was not saved before is the unchanged scan list on a Settings save (the same list the app is
already running).

## Known limits

- The dashboard's mode quick-switch saves `{"mode"}` and shows no notice either way.
- After a refused Den save the section still reads the copy stored before (NEW-14's second half:
  prefer the newer in-process copy) - the notice says so.
- Four more Den saves still say "stored" without a read-back, and so do their removals: the Den 12
  inputs row ("Row stored"), the sector table ("Sector table stored"), the sandbox draft ("Draft
  stored") and a sequence-walk branch ("Branch stored."). All four are display drafts that no
  trading rule reads; they stay open under ROOT-ROUTE-10 / NEW-14.
- The weekly scan-list rebuild writes its list without a read-back (a ledger write); a Settings save
  after it now writes the list in use, which closes the stale-list case from the owner's side.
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

## Tests

`web/tests/test_settings_saves_confirmed_2026_12_16.py` (14; the first 7 fail on the code before the
row, the review's 7 on the code before the review): the db return value; stored means handed back
(tuples, a different value, database down, nothing to store); a run with no database keeps the old
"saved"; a Settings save and a reset the database did not store say so; the Den 13 draft and the Den
11 target, each through its route; the fixture leaves no Den copy behind; saving again after an
unstored universe edit writes the list; a stored NaN reads back as stored; a refused Den 13 clear and
Den 11 removal say so; a refused Den write with an older copy stored is not "stored"; a `nan` / `inf`
target is refused. Mutation: 31 of 31.
