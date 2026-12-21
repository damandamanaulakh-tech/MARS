# OWN-DAYKILL-01 — row S10 part 1: the daily -2% rule is switched off

Owner answers on row S10 (1-3 Dec 2026): "2% for book sell is not a rule anymore ... sure
confirmed: not for whole book ever" and "New buy will not stop: remove this rule too, as well as
the whole sell". On 16 Dec the owner asked for the critical S rows within the weekly quota; this
part needs no further answer. Part 2 (the drawdown ladder measured from the day's high, selling
from green holdings) waits for the owner's two answers on row S10.

## Change

- `Config.daily_kill_switch_enabled` (default **True**, so tests, the committed replays and every
  study are unchanged). `risk.kill_switch_enabled(cfg)` reads it.
- With it **False**: `RiskState.check_kill_switch` never latches and releases a latch it holds;
  `risk.can_open` never refuses `kill_switch_active`; the exit pass never sells a holding as
  `KILL_SWITCH`; `engine._roll_risk_day` never restores a latch stored earlier the same day; the
  day-roll journal line says the rule is off.
- **Live app:** a one-time start-up step `state._migrate_daily_kill_off` stores
  `daily_kill_switch_enabled = False`, reads it back, then stores marker
  `daily_kill_off_2026_12_16` and journals `DAILY_KILL_SWITCH_OFF`. With the database down or not
  handing the value back the order holds for that run and is retried at the next boot; a run with
  no database configured is untouched. After the marker the owner's own Settings edit ("Daily Kill
  Switch On (1/0)") governs.
- Screens: `/healthz` carries `daily_kill_switch` (true/false); the Den risk-governor line and the
  Risk page's filter list say OFF; the Settings row explains both states. Owner's manual and the
  live-set page carry a dated note.

## Independent review (16 Dec: two lenses, a skeptic per lens, a critic)

Upheld and fixed, each with a test:
- **Reset to defaults** copied every editable field from a fresh Config, so it would have switched the
  retired rule back ON (the code default) and, with the marker stored, no boot would switch it off
  again. `settings_routes.RESET_KEEPS` leaves this switch as it is; only the Settings box changes it.
- **The Dashboard's "why no buy" card** read the stored latch alone and could say "Kill switch tripped
  today — no entries until tomorrow" while buys went through. It now names the latch only while the
  rule is on, and the start-up step clears a latch stored earlier the same day.
- **The marker is read strictly** (`db.load_settings_strict`): a failed read no longer looks like "no
  marker" and cannot store OFF over a later choice of the owner's; the order holds for that run.
- **A test that never reached the exit-pass guard** (the day-loss check releases the latch first when
  every holding has a mark): a new test makes the marks incomplete so the latch reaches the sale block.

Critic (fixed): after the marker the stored value is read strictly, so a restart whose first settings
read fails no longer runs with the code default (ON); the rule stays on only when the store says True.
The daily journal line, the Den and the Risk page now say it is the -2% rule that sells nothing, and that
the drawdown ladder still applies.

## Known limit, put to the owner

The OLD drawdown ladder is unchanged by part 1: from the saved peak, -10% cuts half the book, -15% cuts
80% and -20% sells every quoted holding (DRAWDOWN_LADDER). The owner's S10 answers replace it with
10% / 20% sells from the day's high taken from green holdings (part 2, waiting on two answers). Until
then a deep fall from the peak can still sell most or all of the book. The owner is asked whether to
hold the -15% and -20% rungs off now.

## Unchanged

The -2% number, the drawdown ladder (-5/-8/-10/-15/-20 from the peak), stops, targets, trails,
sizes, every buy rule, the per-category loss halt and the owner's own buttons.

## Tests

- `trading/tests/test_daily_kill_off_2026_12_16.py` (9): default stays on; off never latches and
  releases a held latch; can_open never refuses on a latch; a latched day sells nothing (on: sold
  as KILL_SWITCH, off: kept); a real losing day measured by the exit check latches only when on;
  a latch stored earlier today is not restored after a restart; the day-roll line; a latch the
  day-loss check never reaches still sells nothing.
- Mutation: 25 of 25 guards caught.
- `trading/tests/test_daily_kill_off_scan_2026_12_16.py` (2): a latched day blocks every entry when
  on and refuses no buy for the kill switch when off.
- `web/tests/test_daily_kill_off_startup_2026_12_16.py` (11): once and never again; only that field
  changes; already off; no database; live app with the database down / not handing back; the real
  start-up runs the step; /healthz, Den and Risk page; a failed marker read; the latch cleared; reset
  leaves the switch; the why-no-buy card.
- Against the old code 9 of the 10 engine tests fail (the one that pins today's behaviour with the
  rule on passes on both).

## Runtime proof owed

`/healthz` `daily_kill_switch` reads **false** after the deploy (readable from a session). The
journal line `DAILY_KILL_SWITCH_OFF` (owner's login).

## Deployment

Merged as PR #264 (squash `baf05a91fc05a200db5a2c39116e857e5ceb0bf7`) on 21 Dec 2026 at 15:42 IST, after all 12 CI checks passed and with live
health clean (last save 15:37 IST, write_error None, pending exports 0, no rotation running, after the 15:35
marks job). Live at 15:43 IST: `/healthz` `build_commit` `baf05a91fc05a200db5a2c39116e857e5ceb0bf7`, `daily_kill_switch` false, book save
confirmed 15:43:30 IST, write_error None, pending exports 0, saved book 11.07 MiB of 16.

Runtime proof still owed: the start-up journal line `DAILY_KILL_SWITCH_OFF` (owner's Journal CSV) and, on the
next day the book closes 2% or more down, no `KILL_SWITCH` sale and no `kill_switch_active` refusal.
