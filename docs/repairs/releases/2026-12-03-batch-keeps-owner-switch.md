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
the batch ended. Settings saves and the mode quick-switch answer "busy" while a
batch holds the rotation lock. Two other paths can still change a setting while a
batch runs, because neither takes that lock: the Intraday switch, and the 16:30
weekly universe rebuild (`scheduler.refresh_liquid_universe` writes
`cfg.custom_universe` in place). Before this change the batch undid both in
memory; now it keeps both. The universe purge route (`POST /positions/purge-universe`)
rebuilds the config object with `state.reload_config()`; a batch already running
keeps working on the object it started with until it ends. That behaviour is
older than this change and this change does not alter it.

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

Already pinned elsewhere, not added again: the Dashboard route and the engine
read the very same config object
(`web/tests/test_dashboard_intraday_switch_2026_12_01.py`,
`assert state.engine().cfg is state.cfg()`).

## Limits

- Runtime proof needs a batch run with a tap during it; the journal line shows it.
- The regime cash reserve (`cash_reserve_pct`) is put back to the value it held
  when the batch started, as before this change. The next scan sets it again from
  the market state, so this changes no money decision.

## Deployed

- PR #245 squash-merged 3 Dec 2026 03:12 IST on the owner's "ship S37 once all
  12 checks pass" (main `c14d169`, explicit commit message, no skip tag;
  outside market hours), after all 12 CI checks were green on `0798070`.
- `/healthz` read 03:13 IST: `build_commit` c14d169, memory rss 211 / peak
  252 MiB (fresh process), book save confirmed 03:13:28 IST, `write_error`
  None, `entry_block_reason` None, `intraday_buying` false (the 1 Dec owner
  order held across the restart), readiness all green.
- Runtime proof: a strategy batch run with an Intraday tap during it; the
  batch's final `OWNER_STRATEGY_BATCH` journal line names the kept setting.
