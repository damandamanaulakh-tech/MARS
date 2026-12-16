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

## Unchanged

What is saved, every rule, the in-memory config. The other ~40 `save_settings` callers (ledgers and
markers) are unchanged; only the owner-facing saves read back.

## Known limits

- The dashboard's mode quick-switch saves `{"mode"}` and shows no notice either way.
- After a refused Den save the section still reads the copy stored before (NEW-14's second half:
  prefer the newer in-process copy) - the notice says so.

## Tests

`web/tests/test_settings_saves_confirmed_2026_12_16.py` (7, all fail on the old code): the db return
value; stored means handed back (tuples, a different value, database down, nothing to store); a run
with no database keeps the old "saved"; a Settings save and a reset the database did not store say so;
the Den 13 draft (route) and the Den 11 target. Mutation: 15 of 15.
