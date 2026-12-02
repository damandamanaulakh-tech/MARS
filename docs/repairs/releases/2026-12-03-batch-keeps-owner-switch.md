# OWN-BATCH-01 — a strategy batch keeps the owner's Intraday switch

Owner order, 2 Dec 2026 night (MARS Upgrade Table row S37, Priority Sequence
goal R17): "yes, right" to "your last tap always wins, and a running batch
picks up the change at once".

## Fault

`web/strategy_batch._run` took `deepcopy(vars(engine.cfg))` at the start of a
batch and, in its `finally` block, cleared the live config and wrote the whole
snapshot back. The Dashboard Intraday switch (`settings_routes.
set_intraday_entries`) changes the same config object in place and on purpose
takes no mode lock, so a tap made while a batch ran was undone in memory when
the batch ended. (Settings saves and the mode quick-switch answer "busy" while a
batch holds the rotation lock, so the switch is the one path that can change a
setting mid-batch.)

## Change

- `strategy_batch.PRESET_FIELDS` (pinned equal to
  `settings_routes.PRESET_OWNED_FIELDS`, itself pinned against what
  `Config.apply_mode_preset` writes).
- `_batch_owned_fields(snapshot)` = mode + the preset fields + the owner's
  per-mode override keys for the batch modes and the starting mode + the regime
  cash reserve the engine sets on every scan.
- `_restore_batch_fields(cfg, snapshot)` puts back only those; every other
  setting keeps the value it holds when the batch ends. The batch's final
  journal line `OWNER_STRATEGY_BATCH` carries
  `settings_changed_during_batch_kept` (for example
  `["intraday_entries_enabled"]`).
- No score, floor, stop, target, size or entry rule changes.

## Tests

`web/tests/test_batch_keeps_owner_switch_2026_12_03.py` (8): an OFF tap and an
ON tap during a batch both survive it; later passes of the same batch read the
tap at once; every batch-owned field is still put back (including the regime
reserve); the journal line names the kept setting; a crashed batch also keeps
the tap; the field list matches the Settings page's; per-mode overrides are
batch-owned. Mutation check: with the old full restore 4 of the 8 fail (the
"later passes read the tap" test passes on both, as the running batch already
read the live object).

## Limits

Runtime proof needs a batch run with a tap during it; the journal line shows it.
