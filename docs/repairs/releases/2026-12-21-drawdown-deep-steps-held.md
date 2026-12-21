# OWN-DDHOLD-01 — row S10 part 1b: the drawdown ladder's -15% and -20% sell steps held off

Owner, 21 Dec 2026, answering "Also hold off the old ladder's -15% and -20% sell steps until S10 part 2?":
**"Hold both steps off"**; then "Keep the -10% step"; then "ship S10 part 1b after S10 once all 12 checks
pass". Asked because the S10 part 1 review named the old ladder as the whole-book sale
that remains once the daily -2% rule is off.

## The ladder before

From the book's peak equity, each level acting once (a recovery re-arms it):

| Fall from peak | Level | Action |
|---|---|---|
| -5% | watchful | new buys at 75% size |
| -8% | stop_adding | no new buys |
| -10% | cut_half | sell half the holdings (worst first), no new buys |
| -15% | mostly_cash | sell 80% of the holdings, no new buys |
| -20% | full_halt | sell every holding, no new buys |

## Change

- `Config.drawdown_deep_steps_enabled` (default True, so tests, the committed replays and every study read the
  old ladder). The live app gets False once at start-up from `state._migrate_drawdown_deep_steps_off`: written,
  read back, then marker `drawdown_deep_off_2026_12_21` and journal `DRAWDOWN_DEEP_STEPS_HELD`. The same
  pattern as the daily -2% order: database down or not confirming = off for this run, retried next boot; after
  the marker the owner's stored value governs (only a stored True brings the steps back).
- `risk_v2.DEEP_SELL_STEPS = {"mostly_cash", "full_halt"}`; `DrawdownGovernor.held_levels` - the governor never
  climbs to a held level, so at -15% or -20% it stays at `cut_half` (sell half once, no new buys) and its reason
  says the step is held off.
- `engine._update_drawdown` sets the held levels from the switch on every pass; a level read before the switch
  changed is capped at `cut_half`; an unfinished -15%/-20% cut sells nothing more (journal
  `DRAWDOWN_LADDER_STEP_HELD` names the level, the count and the holdings not sold) and the -10% step counts as
  done, so the ladder sells again only after the book recovers above -10% and falls back.
- Den algo settings: "Drawdown -15/-20% Sell Steps On (1/0)"; a factory reset keeps it (`RESET_KEEPS`).
  `/healthz` `drawdown_deep_steps`. The Den's ladder line marks the two steps HELD OFF; the Risk page says so;
  the owner's manual (APP_BRIEF) and the live-set record (FINAL_SET_V1_3) say so.

## Unchanged

The -5%, -8% and -10% steps; stops, targets, trails, sizes and every buy rule; the empty-book peak reset.

## Expected effect

A fall of 15% or more from the peak sells at most the -10% step's half of the holdings instead of 80% or all.
New buys stay stopped from -8%, as before.

## Known limits

- The -10% step still sells half the holdings, once. My question to the owner named only the -15% and -20%
  steps; asked separately, the owner answered "Keep the -10% step" (21 Dec).
- If an unfinished -15% cut had taken over an unfinished -10% cut, the rest of the -10% cut is not sold either
  (it counts as done).

## Tests

`trading/tests/test_drawdown_deep_hold_2026_12_21.py` (15): the governor stops at `cut_half` at -16% and -25%
when held and is unchanged when on; the -5/-8/-10% steps are untouched; held at -17% sells half, not 80%; on,
-17% still sells 80%; after the half cut a deeper fall sells nothing more; an unfinished deep cut stops and is
journaled once; an unfinished cut-half plan still finishes; switched off mid-session with no fresh marks plans no
deep cut; a completed deep cut reads back as cut_half.
`web/tests/test_drawdown_deep_hold_startup_2026_12_21.py` (11): once and never again; only that one field
changes; already off; no database configured; database down / not confirming; failed marker read; after the
marker only a stored True brings the steps back; the real start-up runs it; reset keeps it; the Den row; /healthz,
Den and Risk page.

Full local suite: 5,130 passed, 0 failed (on top of S10 part 1). Mutation: 22 of 22.
