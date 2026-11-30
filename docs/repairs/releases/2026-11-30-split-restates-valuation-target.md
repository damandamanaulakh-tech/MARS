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

## A second door to the same damage — found by review, closed here

The first cut of this fix was read by an independent reviewer told to find
defects. Its main finding, reproduced with the production rule functions:

The valuation record the app holds on the morning of an ex-date was computed
the evening before, from pre-split prices. The adjuster runs first and makes
the entry ₹100; the re-target of held positions then compares that old record
with the new entry.

| Record of the evening before: base ₹980 | Entry | Rule `base > entry × 1.05` | Result |
|---|---|---|---|
| Before the split | ₹1,000 | 980 > 1,050 — no | stays on k×ATR |
| The morning of the split | ₹100 | 980 > 105 — yes, "upside 880%" | **re-targeted to ₹980 on a ₹100 share** |

The position then carries a valuation target ~10× the price, re-marked from
₹980 every month — the same loss of both valuation exits, reached without any
re-mark. It existed before this change, and the first cut did not close it.

## What changed

**1. The anchors move with the shares.** `corporate_actions.restate_val_target`,
called from `apply_to_position`, divides the valuation record's per-share
numbers by the ratio — `base`, `t_entry`, `k_atr_target`, `old_target`, and the
`target` of every row of the re-mark history (the Positions page prints the
last row's target beside the live price). A row's `close` is divided only when
the row's month-end is **before** the ex-date: a close recorded on or after it
was read off a post-split bar already (an action applied late would otherwise
divide it twice). Index levels at entry, beta, dates and the recorded index
moves are not per-share numbers and are left exactly as recorded. The action is
recorded on the record itself (`val_target["corporate_actions"]`: key, ex-date,
ratio).

The field lists are pinned against every place that builds or writes such a
record — `engine.py`'s two valuation builders and its k×ATR builders, the
hand-set record in `orders.py`, and every keyed write — read as code (`ast`).
A per-share field added later fails a test until it is added to the restated
set.

**2. A held position is not re-targeted from a record that predates its
split** (the second door). `engine._valuation_retarget_one` refuses when the
stored record's `asof` is before the ex-date of an action the position has
absorbed (`corporate_actions.applied_after`), journals
`VALUATION_RETARGET_WAITING` once a day for that name, and waits for a record
valued on or after the ex-date — normally that evening's precompute. No number
is assumed: a record dated before a split is on the old per-share basis by
construction.

**3. A month is not judged against a close that may be on the old basis.**
This guard exists *because of* change 1. The position is on the new basis; a
stored bar from before the ex-date may not be — the adjuster queues a history
re-fetch that replaces the series with a back-adjusted one, but in the pass
that applies the action, and until that re-fetch lands, the store still holds
the old bars. A ₹141 target against a stored ₹1,000 close reads as "target far
below the price", which is `VAL_TARGET_DOWN` and a **sale**. With change 1
alone the fault would have turned from a missed exit into a wrong one.

The date compared with the ex-date is the day of the bar **actually used**
(`engine._month_end_bar`), not the month-end: when the month-end bar is missing
from the store, the last earlier bar stands in for it, and that one can predate
an ex-date inside the month. The re-mark still moves the target (index moves do
not depend on the split); it does not compare it with that close, says so in
the journal (`judgement: skipped_corporate_action`), and the judgement resumes
the next month.

Both halves were checked by switching them off: without the guard the test
reads `exit_due True` — the wrong sale; judging by the month-end date instead
of the bar's reads `exit_due True` against a stand-in close of ₹1,000.

**4. A position already affected is named and left alone.** Its anchors are on
the old basis and its record does not say so. Whether an earlier re-mark
already overwrote its target is not readable from the record, so nothing is
repaired by guesswork. `corporate_actions.val_target_unrestated` finds it: an
applied action whose ex-date is after the day the target's **record** is dated
(`asof`; the day the target was set when there is none), not recorded on the
target. Dating by the record, not by the day the target was set, is what lets
it also catch a position the old code sent through the second door (target set
on the ex-date itself, from the evening-before record). The re-mark skips such
a position, once a month, with a journal line that prints its target beside
its entry; and the **Positions page marks the row** — "⚠ target NOT re-marked —
set before a split/bonus; check it". Its target is left exactly where it is.

**5. The adjuster is all-or-once.** A raise between the price fields and the
`ca_applied` stamp left the position restated but unstamped, so the next pass
restated it again (quantity × 100 on a 1:10) — and the caller lost its cash
credit and its journal line. Two such places existed before this change (a
damaged stored mark, a damaged `orig_qty`); the first cut added a third and
guarded only its own. Now: everything the stamp and the returned body need is
read off the action **before** the position is touched, so a malformed action
raises with the position unchanged; the stamp is written straight after the
core fields; and each secondary record (stored mark, valuation record,
`orig_qty`) is restated in its own guard — a damaged one is logged and left.

**6. The journal says an anchor moved only when one did.** The
`CORPORATE_ACTION_APPLIED` line carries `val_target_restated` and the words
"the valuation target's own anchor ÷ ratio". The first cut set both for any
non-empty record — which is nearly every position, since a k×ATR position and
a hand-set one carry a record too, with no valuation anchor in it. It is true
now only for a `valuation` / `retarget` record. A k×ATR record's own stored
target is still restated.

## Money

**Exit side.** Nothing changes for a position until its stock has a split,
bonus or consolidation.

* A valuation-targeted position keeps a reachable target after one, and
  `VAL_TARGET_DOWN` can fire again — both are what the owner's rule of
  2026-10-21 already says.
* A held k×ATR position is no longer handed a pre-split valuation target on
  the morning of a split. It keeps its k×ATR target until a record valued on
  or after the ex-date qualifies it in the ordinary way.
* A month whose stored close may be on the old basis is not judged for a
  valuation exit. One month's judgement is given up to rule out a wrong sale.
  This is taken even when, on some paths, the history re-fetch has in fact
  already landed — the app cannot tell from the stored bar which basis it is
  on, so it does not guess.
* A position already affected is **not moved**. See "Not done".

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
* **A NEW buy on an ex-date is not guarded — recorded as VAL-17, open.** The
  same evening-before record sets the target of a position *bought* on the
  ex-date (reproduced: base ₹980 accepted against a fill of ₹100). The fix
  above cannot reach it: the guard reads the actions a held position has
  absorbed, and the app fetches corporate actions for held names only, so it
  knows nothing about a name it is about to buy. On that same morning the
  stop width and k×ATR target of such a buy are also computed from pre-split
  bars (read from the code, not reproduced). Needs corporate-action data for
  names not held, or a decision on a sanity bound — an assumed number, so the
  owner's call.
* **A record valued on or after the ex-date is trusted.** Whether it is on the
  new basis depends on the fundamentals behind it having been restated for the
  split, which is the valuation data layer's open finding (VAL-14). Not traced
  here.
* **Before 09:15 on an ex-date** the adjuster deliberately holds the action
  back, while a marking pass may still re-mark. If the stored history had
  already been replaced by a back-adjusted series by then, an old-basis target
  would be judged against a new-basis close. The old code did the same; the
  guard here reads recorded actions and cannot see a pending one. Plausible,
  not traced to a path that produces it.

## Positions adjusted before this change — what detection covers

| Position | Detected and named? |
|---|---|
| Valuation target set, split applied later, anchors never restated | Yes |
| Held on k×ATR, split applied, then re-targeted the same morning from the evening-before record (the second door) | Yes |
| Bought on the ex-date itself from the evening-before record (VAL-17) | **No** — it has absorbed no action, so nothing marks it |

## A guard test repointed, and why

`test_corporate_actions_imports_nothing_from_web_or_the_valuation_chain`
asserted that the bare word "valuation" appears nowhere in
`corporate_actions.py`. Its subject is the import graph; the adjuster now
restates the valuation *target* and says so in its prose. The test now reads
the file's imports from its syntax tree — no `web`, nothing with `valuation`
in the module path — and a second test proves that reader catches a valuation
import written five ways. Because a static reader cannot see a dynamic import,
which the word check did catch, `importlib`, `__import__` and `sys.modules`
are now refused in that file outright.

## What the review found in the first cut

Recorded because the first cut was pushed (as a draft) with these in it:

1. the second door above — pre-existing, not closed, and the note's "its
   valuation target stays reachable" was not true for it;
2. `val_target_restated: true` and the anchor sentence for records with no
   valuation anchor — which also made this note's own runtime check useless;
3. a history row's close divided although already on the new basis;
4. the wrong-sale guard compared the ex-date with the month-end rather than
   with the bar used;
5. two unguarded raise points beside the one the first cut guarded;
6. this note described the undetected legacy case the wrong way round
   ("anchored on or before an ex-date" for "on or after");
7. four tests that did less than their names said — a "JSON round trip" that
   never serialised, a "save mirror" test that never saved, an "inside the
   month" test that called only a pure helper, and a field pin that saw only
   two of the record builders — and no test for the owner's audit route.

All seven are fixed in this PR. The reviewer found no case where the
restatement arithmetic writes a wrong target or a wrong exit.

## Tests

`trading/tests/test_split_restates_valuation_target_2026_11_30.py` — 40 tests,
through the real path (`engine.apply_corporate_actions` →
`engine._valuation_pass`). Against `334c836` the wrong numbers themselves
appear: 1,411.20 for 141.12; 912.00 for 91.20; a second wrong number, 1,488,
written over an already-wrong 1,411.20. Against the first cut (`e784393`) the
13 tests added for the review's findings fail, including `'retarget' ==
'k_atr'` (the second door), `10.0 == 100.0` (the twice-divided close) and a
lost `CORPORATE_ACTION_APPLIED` body on a damaged stored mark.

`web/tests/test_split_val_target_page_2026_11_30.py` — 5 tests: the real
Positions page with a real `PaperPosition` in the live dict (the chip shows the
post-split base and re-mark, exactly one row is marked); the restated record
through JSON text, the Mongo hydrate, the save wrapper and the book file on
disk; and the owner's audit restatement (`trade_audit.apply_corrections`), the
adjuster's second caller, restating a valuation target.

Mutation checks, each run by switching one piece off: the wrong-sale guard
(`exit_due True`), the bar-date rule (`exit_due True` against ₹1,000), the
legacy check (1,488 written over 1,411.20), the re-target guard (`'retarget'`).

A fixture note: the first run failed because 2026-10-20 is Dussehra — an
ex-date cannot be a market holiday, and the adjuster correctly ignored it.

## Runtime

Nothing here is deployment proof. First live evidence to look for: a
`CORPORATE_ACTION_APPLIED` journal line for a valuation-targeted name carrying
`val_target_restated: true`, and on the following month's first pass a
`VALUATION_REMARK` for that name whose `old_target` and `new_target` are on the
same scale.
