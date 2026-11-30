# VAL-16 — a split or bonus restates the valuation target's own anchor

Found 2026-11-27 while checking a claim of my own ("exits are untouched")
for PR #235. The owner chose on 2026-11-30 to have it fixed in **its own PR**.

## The fault

When a held stock splits, the ex-date adjuster
(`corporate_actions.apply_to_position`, owner order 2026-10-21) restates the
position so the exit pass compares like with like: quantity × ratio, and
entry, stop, target, peak and the last mark ÷ ratio.

It never restated `pos.val_target` — the valuation target's own record. That
record keeps the level the target was set at (`t_entry`), and the monthly
re-mark computes

    T_m = t_entry × (1 + beta × Sensex move) × (1 + (sector move − Sensex move))

and **assigns** it to `pos.target_price`. So the adjuster got the target right
on the ex-date, and the first re-mark after it wrote the pre-split level back.

Reproduced on `334c836` with the production functions, a position at ₹1,000
with a valuation target of ₹1,200 and a 1:10 split:

| | Right | Old code |
|---|---|---|
| Target straight after the split | ₹120.00 | ₹120.00 |
| Target after the next monthly re-mark (Sensex +10%, sector +15%, beta 1.2) | **₹141.12** | **₹1,411.20** |
| Same, indices −20% — target vs a ₹95 month-end close | ₹91.20 → **exit** | ₹912.00 → no exit |

Two consequences for a position this happens to:

* its take-profit sits ~10× above the price and cannot be reached;
* `VAL_TARGET_DOWN` compares that same number with the month-end close, so
  the valuation exit can no longer fire either.

Its stop, trail and max-hold were restated correctly and kept working. So the
position was never unprotected on the downside — it had lost both of its
*valuation* exits.

Scope: only a position whose target came from the valuation layer
(`source` `valuation` or `retarget` — about a third of entries in the item-19
study), and only after a split, bonus or consolidation on that name.

## What changed

**1. The anchors move with the shares.** `corporate_actions.restate_val_target`,
called from `apply_to_position`, divides the valuation target's per-share
numbers by the ratio — `base`, `t_entry`, `k_atr_target`, `old_target`, and the
`target` / `close` of every row of the re-mark history (the Positions page
prints the last row's target beside the live price). Index levels at entry,
beta, dates and the recorded index moves are **not** per-share numbers and are
left exactly as recorded. The action is recorded on the target itself
(`val_target["corporate_actions"]`: key, ex-date, ratio).

The two field lists are pinned against the engine's own target builders as
code (`ast`), so a per-share field added to a valuation target later fails a
test until it is added to the restated set.

**2. A split after a month-end does not let that month be judged.** This guard
exists *because of* change 1. If the ex-date falls after the month-end being
re-marked (a split on the first sessions of the new month, or a delayed
re-mark), the position is already on the new basis while the stock's stored
close of the month-end may still be on the old one — the adjuster queues a
history re-fetch, but it lands later. A ₹141 target against a stored ₹1,000
close reads as "target far below the price", which is `VAL_TARGET_DOWN` and a
**sale**. With change 1 alone the fault would have turned from a missed exit
into a wrong one. The re-mark still moves the target (index moves do not depend
on the split); it does not compare it with that close, says so in the journal
(`judgement: skipped_corporate_action`), and the judgement resumes the next
month, whose month-end bar is after the ex-date.

Switched off in a mutation check, the test reads `exit_due True` — the wrong
sale — so the guard is doing the work, not the fixture.

**3. A position the old adjuster already restated is named and left alone.**
A position that went through a split before this change has anchors on the old
basis and no record of the action on its target. Whether an earlier re-mark
already overwrote its target is not readable from the record, so nothing is
repaired by guesswork. `corporate_actions.val_target_unrestated` finds it (an
applied action dated after the target's anchor, not recorded on the target);
the re-mark skips it, once a month, with a journal line that prints its target
beside its entry; and the **Positions page marks the row** — "⚠ target NOT
re-marked — set before a split/bonus; check it". Its target is left exactly
where it is.

**4. The split is stamped whatever happens to the target.** The restatement
runs between the price fields and the `ca_applied` stamp. A raise there would
leave the position restated but unstamped, and the next pass would restate it
again (quantity × 100 on a 1:10). It is wrapped: a failure is logged, the split
is stamped, the journal line records `val_target_restated: false`, and change 3
then names the position. Pinned.

## Money

**Exit side, valuation-targeted positions only.** Nothing changes for a
position until its stock has a split, bonus or consolidation.

* From then on its valuation target stays reachable and `VAL_TARGET_DOWN` can
  fire again — both are what the owner's rule of 2026-10-21 already says.
* The month a split straddles is not judged for a valuation exit. One month's
  judgement is given up to rule out a wrong sale.
* A position already affected is **not moved**. See "Not done" below.

Entries, sizing, stops, the trail, max-hold, the danger layer and every
non-valuation target are untouched.

**Timing.** The re-mark for a closed month runs on the first pass of the next
one. Tuesday 2026-12-01 is the first session of December, so November is
re-marked then. A valuation-targeted position that absorbed a split during
November is re-marked from its un-restated anchor on that pass by the code now
live; with this change it is skipped and named instead.

## Not done, and why

* **No automatic repair of a position already affected.** The anchors could be
  recovered from the action's ratio, but the app cannot see from the record
  whether the target itself is still right, and a wrong guess restates it
  twice. Whether any such position exists is not known from here — the live
  book is not visible to a session. After a deploy the Positions page answers
  it: a marked row is one. A repair for a specific position can then be decided
  with its numbers on screen.
* **The owner cannot type a target on a held position.** No route sets one
  (the gap recorded as row 24 of the 27 Nov review). For a marked position the
  available actions are SELL from the Positions page, or leaving it on its
  stop, trail and max-hold. The journal line and the page say that, and do not
  suggest an action the app does not have.
* **A narrow legacy case is not detected:** a target anchored on or before an
  ex-date whose action was applied *after* that anchor (the adjuster looks back
  five sessions, so this needs a target set within days after an ex-date that
  the app learned of late, or a re-target before 09:15 on the ex-date itself).
  The rule used — ex-date after the anchor — cannot see it, and widening the
  rule would freeze the re-mark of healthy positions. New actions are restated
  whatever their dates, so this applies only to positions adjusted before this
  change.

## A guard test repointed, and why

`test_corporate_actions_imports_nothing_from_web_or_the_valuation_chain`
asserted that the bare word "valuation" appears nowhere in
`corporate_actions.py`. Its subject is the import graph; the adjuster now
restates the valuation *target* and says so in its prose. The test now reads
the file's imports from its syntax tree — no `web`, nothing with `valuation`
in the module path, and only the two sibling modules it has always used — and
a second test proves that reader catches a valuation import written five ways.
Stricter on its subject than the word check was.

## Tests

`trading/tests/test_split_restates_valuation_target_2026_11_30.py` — 27 tests,
through the real path (`engine.apply_corporate_actions` →
`engine._valuation_pass`). On `334c836` all 27 fail: **8 by the wrong number
itself** (1,411.20 for 141.12; 912.00 for 91.20; a second wrong number, 1,488,
written over an already-wrong 1,411.20), the rest because the helpers they pin
did not exist.

`web/tests/test_split_val_target_page_2026_11_30.py` — 4 tests on the real
Positions page with a real `PaperPosition` in the live dict: the chip shows the
post-split base and re-mark, exactly one row is marked, a healthy and a
non-valuation position are not, and the restated target survives the Mongo
hydrate and save mirror.

Mutation checks, each run by switching one helper off: without the straddle
guard the straddle test fails on `exit_due True`; without the legacy check both
legacy tests fail (1,488 written over 1,411.20).

A fixture note: the first run failed because 2026-10-20 is Dussehra — an
ex-date cannot be a market holiday, and the adjuster correctly ignored it.

## Runtime

Nothing here is deployment proof. First live evidence to look for: a
`CORPORATE_ACTION_APPLIED` journal line carrying `val_target_restated: true`,
and on the following month's first pass a `VALUATION_REMARK` for that name
whose `old_target` and `new_target` are on the same scale.
