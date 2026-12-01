# XR-060 — the danger layer counted only the tripwires that happened to return a Python bool

Status: **implemented and locally tested on the PR234 branch; NOT merged, NOT
deployed.** The deployment hold in
[the intraday record](2026-11-26-intraday-pipeline.md) applies. **This is a
money-path repair:** it changes which held positions the danger layer acts on.

**Update 1 Dec 2026: merged to main in e6634c8 (PR #234, 27 Nov 2026). Build af09504, which contains it, was seen serving on /healthz at 11:09 IST on 1 Dec (no commit id was read); no live observation of this repair itself is recorded yet.**


## Owner decision

27 November: "go", against the recommendation to take XR-060 next — the
highest-priority confirmed money-path row on the open list. The fault was
first recorded in the 2026-10-14 upload review and had been parked since,
because the owner had placed their tables 1-3 in a later batch.

## The fault

`danger.evaluate_stock` decided a tripwire had fired with `result is True`.

Eight of the ten price tripwires return **`numpy.bool`**, which is never
`True` by identity. Their fires were computed and thrown away. Only
`T12W_0079` and `T12W_0096` return a real Python `bool`; the two panel-fed
tripwires (`T12W_0094`, `T12W_0095`) already wrapped their answer in
`bool()`. So **4 of 12 VERIFIED tripwires could ever reach the engine**, and
the owner's danger layer had been running at a third of its cover since it
went live on 2026-08-11.

**Why it survived every reading of this file.** Under NumPy 2 the type is
*named* `bool` — `np.bool_.__name__` is `"bool"` — and it prints as `True`.
A reader checking the return type sees `bool`, and a reader printing the
value sees `True`. Only an identity test tells them apart.

The same mistake also mislabelled the record: a fired tripwire was written
to the decision evidence as **`unavailable`** rather than `passed`, because
the state expression tested identity too. So the journal under-reported the
layer exactly as the engine did.

## Reproduced before anything was changed

`trading/tests/test_danger_verdict_2026_11_27.py` on the unrepaired code:
**20 of its 24 tests fail.** On a synthetic shock (calm uptrend, then one
-12% day on nine times the volume) four tripwires fire by value and
`evaluate_stock` returns an empty list. Measured return types on that frame:

| Returns a real `bool` | Returns `numpy.bool` |
|---|---|
| T12W_0079, T12W_0096 | T12W_0068, 0072, 0080, 0085, 0089, 0091, 0092, 0093 |

## Implemented behavior

- `danger._verdict(result)` reads an answer **by value**: `bool(result)` for
  either boolean kind, `None` for anything else. An int, a float, a string
  or an array is unknown and abstains — a stop must never tighten on a value
  nobody meant as a verdict.
- Every call site reads through it: both tripwire loops and the decision
  record. No raw trigger result is compared by identity any more
  (syntax-tree pinned, so a comment or docstring cannot satisfy the test).
- A tripwire that abstains (too few bars, or one that raised) still abstains.
  Nothing new fires on thin data.

**Also repaired, found while reading for this one:**
`triggers._cluster_fired` counted a cluster member with the same identity
test, so the owner's accumulation (`T12W_0032`) and distribution
(`T12W_0081`) cluster counts under-reported. Measured on one real-shaped
series: distribution counted **1** by identity against **3** by value. The
review measured it across the whole committed panel and the change is much
larger than that one series suggested: **T12W_0032's verdict flips on 88 of
191 names and T12W_0081's on 43**. It stays display-only all the same —
across those 191 names the owner's gate verdicts changed on **none**, because
`triggers.evaluate` already coerced the values the gates read. Those
two feed the owner's own gates, the selection-sequence ladder and the
/triggers screens, and are **display only** — no money path reads them
(`trading/triggers` is barred from the engine by the standing boundary
test). This half can be reverted on its own.

**Two more defects found in the adversarial review of this change, both
reproduced, both repaired here.** Each was latent while the layer was blind;
counting its fires is what made them live.

1. **The once-per-ticker-per-day guard did not hold on a real book.** It was
   read back out of `decision_journal[-300:]`, but that journal is
   BYTE-capped (`paper.JOURNAL_BYTES_CAP`, 2 MiB) and trimmed inside the save
   the danger pass itself calls. One pass on a 56-position book writes about
   112 rows — a `DANGER_*` row and a `SELL_PARTIAL` row per acted name — of
   which only ~103 survive, so **four names lost their own guard every pass
   and were half-sold again**. Measured over one day's thirteen passes: 56
   intended half-sales became **104**, and the worst position was cut from
   1,000 shares to **250**. The record now lives on the book
   (`Portfolio.danger_acted`, persisted to JSON and Mongo both ways, rolling
   over by date), where the cap cannot evict it. Re-measured after the fix:
   56 of 56, every position halved once.
2. **Thin history could act.** `evaluate_stock` called the tripwire functions
   directly with no minimum-history gate, relying on them to return None —
   which they do not. Every danger tripwire needs **70 bars**, and
   `engine._danger_pass` admits a position at **60**. Measured: at 30, 60, 65
   and 69 bars the repaired layer fired four tripwires and would have
   half-sold. It now honours each tripwire's own `_MIN_BARS` and records the
   skip as `unavailable`, which is what this module's docstring always
   promised. Re-measured: nothing fires below 70 bars, four fire at 70.

**An entry-side change, which an earlier draft of this record wrongly denied.**
`engines/ocean.py` rail R4 is a BUY veto fed by `danger.evaluate_stock`
(`engine.py:4229`). With the tripwires counted it vetoes Ocean candidates it
previously waved through. **Measured on the committed 191 x 12-year panel:
152 of 275 Ocean candidate bars flip from pass to veto, and the bars clearing
both stock rails fall from 20 to 10.** Ocean's own funnel has produced
essentially no entries in twelve years, so the effect on trades is still
negligible, but "the practical effect is nil" overstated it and "entries are
not changed" was simply false. Both are withdrawn.

Not changed: the tripwire formulas, their calibrated verdicts, the VERIFIED
list, `TIGHTEN_PCT`, the leash floor, the half-exit rule, the alert-only
window, scores, momentum/intraday/short/swing/positional entries, sizing or
targets.

## What it changes for the money

The engine acts on a held name only (`engine._danger_pass`):

- **1 tripwire → the stop becomes a trailing leash off the live price**,
  whose width is floored at the wider of 2.5%, the position's own category
  stop and its entry-stop width (the 2026-09-16 and 2026-10-04 owner rules).
  It ratchets a winner's stop up, and on the FIRST danger day it cannot be
  tighter than the width accepted at entry.
  **CORRECTION, recorded as XR-060B.** An earlier draft of this record, and
  what was said to the owner, claimed that guarantee holds for every fire. It
  does not. The floor derives the entry width from the CURRENT `stop_price`
  under the guard `0 < stop < entry`, so once a tighten has lifted the stop
  above entry the guard fails, the width reads 0 and the floor falls to the
  category stop. Traced on a momentum position bought at 100 with an 88 stop
  as the price rises: **12% leash on day one, 5% on every day after**. The
  position cannot lose money below entry at that point, so this gives up
  upside rather than creating a loss — but the claim was wrong and is
  withdrawn. Pre-existing since the 2026-10-05 ATR stop; unreachable while
  the layer was blind, reachable now. NOT repaired in this batch, to keep it
  bounded: it needs the accepted width remembered on the position rather than
  recomputed, which is a new persisted field on every entry path.
- **2+ tripwires → half the position is sold** (a real closed trade; a full
  close when the quantity is 1).
- Alerts only during the first `ALERT_DAYS`; once per ticker per day; no
  action without a live quote and an open session.

### Measured, 251 real names at the 26 November close

Live tokenless daily candles for the owner's 172-name list plus the
committed 191-stock panel (251 distinct names, every one read). The same
histories scored twice: once under the old identity rule, once under the
repair.

| | Before | After |
|---|---|---|
| Names with 1+ fire — **stop becomes a trailing leash** | 1 | **7** |
| Names with 2+ fires — **half the position sold** | 0 | **1** |
| Total fires counted | 1 | 8 |

Which tripwires fired, after: Volatility Tripwire 4, Bearish Wide Range
Close 2, Crash Candle After Failed Breakout 1, ATR Shock + Close Low 1. The
one name that would now be half-sold and would not have been before:
**ZYDUSLIFE**.

So on a calm day (market state BULL_EXTENSION) this is **2.8% of names given
a trailing stop and 0.4% half-sold**, against 0.4% and none before.

**On a bad day it is far larger, and that is the point of the repair.** The
2026-10-15 reading of the same layer on 220 names recorded 141 names firing
a price tripwire, 192 fires and 31 names with two or more — of which the
engine counted 12. Scaled to that day this repair moves roughly 5% of held
names being acted on to roughly 64%, with about 14% half-sold instead of
almost none. A one-day reading is not a forecast; both numbers are given so
the range is visible rather than implied.

## Validation

- `trading/tests/test_danger_guard_2026_11_27.py` (4): one action per ticker
  per day on a 56-position book across three passes; the guard does not
  depend on the byte-capped journal (the fixture is asserted to overflow it);
  the record survives a restart; a new day re-arms. **All four fail before
  the guard repair.**
- `trading/tests/test_cluster_count_2026_11_27.py` (4): the cluster count
  equals what its members really say; the members are shown to answer with
  NumPy so it is not a corner case; an abstaining, array-returning or
  integer-returning member is not counted; a member below its own minimum
  history is skipped. The first fails before the repair.
- `trading/tests/test_danger_verdict_2026_11_27.py` (28): the shock is
  counted; the NumPy majority is proven to be the common case and the
  name-collision trap pinned; both boolean kinds read by value; ten
  non-boolean values each abstain; an abstaining tripwire never becomes a
  fire; a quiet stock fires nothing; a NumPy fire is recorded as `passed`
  rather than `unavailable`; the two panel tripwires keep their `bool()`
  real `bool` (asserted on the VALUE, not on their source text); thin
  history at 30, 60 and 69 bars fires nothing and is recorded `unavailable`;
  and a syntax-tree pin that every tripwire answer is read through
  `_verdict` — name-independent, and verified to FAIL when the wrap is
  removed.

  **Three of these were weak in the first cut and the review caught them**:
  the abstention test compared the layer with the functions it calls (true by
  construction, and it ran at 30 bars where the layer really did half-sell);
  the panel-pair test asserted on source text a comment would satisfy; and
  the source pin named a variable the repair had already renamed, so it
  guarded nothing.
- `web/tests/test_danger_blind_cleared_2026_11_27.py` (5): nothing reads as
  blind and all ten price tripwires count; a tripwire returning something
  that is not a verdict IS still reported blind (so the probe is not
  hard-wired to pass); an abstention is not called blindness; the Den stops
  printing the red warning; and it comes back if the layer ever goes blind
  again.
- **On the code before the repair, 20 of those 24 tests fail.** The 4 that
  pass pin behaviour that must not change.
- Existing danger and trigger suites: 98 passed, unchanged.
- Full local suite from a clean state directory, on the complete repair:
  **4,025 passed, 0 failed, 0 errors, 0 skipped** (649 s).
- Earlier in this repair CI and the local suite both gave 4,012 passed and
  one failure — `test_blind_reading_matches_what_the_layer_really_counts`,
  written on 2026-10-15, which asserted the fault's own symptom. It was
  repointed to the invariant it is named for and checked in both directions;
  verified to fail (2 of 8) against the pre-repair commit.

## Limitations and open items

- Not observed live. Acceptance is a normal session on a deployed revision
  whose journal shows a DANGER action with its tripwire named; no position
  will be induced into one.
- The tripwires' calibrated lifts (1.6-4.1x, strict labels for ten of them,
  main labels for the two panel-fed ones) were measured on their **formulas**,
  not on this engine's tighten/half-exit response. This repair makes the
  layer behave as the 2026-08-11 approval described; it does not re-earn that
  approval.
- `TIGHTEN_PCT` (-2.5%) remains an ASSUMED number, as recorded since
  2026-09-16. It binds only where it is wider than the position's own stop.
- The cluster-count half changes two display triggers. Their gates were never
  calibrated as gates, and the owner's own rule keeps them off the money path.

## Follow-up, 2026-11-27 — the history gate reached only ten of the twelve

An independent verification pass over this repair found one residual in it. The
minimum-history gate that this repair introduced was applied to the ten price
tripwires and **not** to the two panel-fed ones (`T12W_0094` sector contagion,
`T12W_0095` index overlay), which run in a second loop against
`ext.target_frame` rather than `x`. So a position with 60-69 stored bars could
still have its stop tightened on a reading the registry marks not computable —
the very thing the gate exists to prevent, on the two tripwires whose answers
also feed Ocean's R4 buy veto.

**Owner's choice, 2026-11-27, from an options card: 70 bars — the same bar as
the other ten**, so the danger layer has ONE minimum rather than two. (The
alternative offered was 30 bars, matching what `triggers.evaluate` uses for
externals; it was declined.)

`trading/danger.py` now computes `need` from the same `triggers._MIN_BARS` /
`_MIN_BARS_DEFAULT` in both loops, against the frame each loop actually scores.

Tests added to `trading/tests/test_danger_verdict_2026_11_27.py` (now 33 in the
file, 46 across the four files): the pair abstains at 30, 60 and 69 bars and is
recorded `unavailable` with the reason naming the bar; the gate opens again at
80 bars; and a source pin asserts **both** loops read `_MIN_BARS` with the
`_MIN_BARS_DEFAULT` fallback, so neither can drift to a different number.
Verified by removing the new gate: 4 of the 5 new tests fail. The fifth
(`test_the_gate_opens_once_the_history_is_long_enough`) passes with and without
the gate by design — it guards against a future gate that is too tight, and
says so in its own docstring rather than pretending to prove the repair.

Still open and deliberately not in this change: **XR-060B** (the trailing leash
floor narrows from 12% to 5% once a winner's stop rises above entry), and the
record's own acceptance criterion — a journal line showing a DANGER action with
its tripwire named, on a deployed revision.
