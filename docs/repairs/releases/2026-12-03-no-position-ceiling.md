# OWN-CEILING-01 — the 222 open-positions ceiling is removed (row Z14)

Owner order, 2 Dec 2026 night (MARS Upgrade Table row Z14): "kindly remove 222
bar forever, for trade selection fund allocation will be max 5% capital, score
basis changes as it is, and it will stop only with fund insufficient rule from
now" and, asked what else it touched: "just remove the 222 bar, if anything get
impacted, ask me for that change ... Three other number limits - keep them as it
is."

## Why now

On 3 Dec at 03:27 IST the owner's screenshot of the Buy Desk showed most
momentum picks with `ENGINE SAID: max_positions_reached`: the ceiling, not money,
was what refused the buys.

## Change

- `Config.max_positions` (222 since 2026-09-10, 80 before) is removed, and with
  it the `max_positions_reached` gate in `risk.can_open` and the `slots` line of
  the decision record (`decision_evidence.ENTRY_GATES`).
- Nothing replaces it: buying stops only when the money runs out - cash, the
  market-state reserve, the Ocean pool, a segment's bar (Intraday, Ocean), the
  Rs 1.5 L minimum, the 5% per-name cap and the portfolio-heat cap, all as
  before. Score-based sizing is unchanged.
- Kept, by the owner's answer: 12 positions per sector, 10 Intraday, 14 Ocean
  (stored since 2 Dec).
- `state._migrate_remove_position_ceiling` (every boot): drops a ceiling a
  stored Settings override put on the running config; once, with a database,
  unsets the stored `max_positions` key (marker
  `position_ceiling_removed_2026_12_03`). The two old start-up steps that set 80
  and 222 no longer set it.
- Screens: the Settings row "Max Open Positions" is gone; the Scan page slot
  card counts money only; Positions, Risk, the Dashboard's entry-gate line, the
  Den's sizing line and the Register's U-02 note say there is no limit on the
  number of positions. The BUY journal's config snapshot and the backtest's no
  longer carry the field.
- Records: `docs/FINAL_SET_V1_3.md` (the test-pinned live record) and
  `docs/APP_BRIEF.md` are updated in place with a dated pointer, the precedent
  of the 2026-11-30 and 2026-10-21 changes.

## Tests

`web/tests/test_no_position_ceiling_2026_12_03.py`: a book of 222 positions still
buys when the money is there; money still stops a buy; the three kept limits are
unchanged; the Settings page no longer offers the ceiling; a saved 222 is cleared
once and the marker holds; with no database the running config still drops it.
Pins updated with dated notes (none loosened): `test_slots` (now: only money
limits a slot, a 220-name book shows its cash slots), `test_capital_sync` and
`test_owner_bars...` (the field is gone; the sector cap is 12),
`test_candle_advisory` (its risk blocker is now a full portfolio-heat budget), `test_lens_page`
(the config fields the lens must not change), `test_den_pending_text` (the U-02
note), `test_final_set_v1_3` (the live record says "No limit").

## Limits

- The CI research replays run archived source or import only the fee and calendar
  code, so their committed results are unaffected.
- `scripts/param_search_v1.py` (a July study) still sets `cfg.max_positions = 8`
  on its own config; that no longer limits anything, so a re-run would not
  reproduce its committed numbers. It has no reader in the app and is left as
  history.
- More positions on the book means more names for each 30-minute exit pass and
  each danger pass to check, so each pass takes longer as the book grows.
