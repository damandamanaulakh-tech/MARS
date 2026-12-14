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

**1. The anchors move with the shares — but only what is still on the old
basis.** `corporate_actions.restate_val_target`, called from
`apply_to_position`, restates the valuation record's per-share numbers. Two
kinds of number live in that record, on two different bases:

| Numbers | Where they came from | Divided by the ratio |
|---|---|---|
| `k_atr_target`, `old_target` | read off the position itself | always — the position is what is being restated |
| `base`, `t_entry`, and the `target` of every re-mark row (computed from `t_entry`) | the stored valuation record, valued at the close of `asof` | only when that close is from **before** the ex-date |
| a re-mark row's `close` | a stored bar | only when the row's month-end is before the ex-date |

A record valued on or after the ex-date is already on the new basis. An action
applied late — the adjuster looks back five sessions, and the owner's audit
restatement (`web/trade_audit.apply_corrections`, the adjuster's second
caller) has no limit — must not divide it a second time: that would leave
every later re-mark low by the ratio, an early take-profit and a false
`VAL_TARGET_DOWN`, where the old code healed at the next re-mark. This is the
same reading of a record's date the re-target guard (change 2) uses: before
the ex-date = old basis, on or after = new.

Index levels at entry, beta, dates and the recorded index moves are not
per-share numbers and are left exactly as recorded. The action is recorded on
the record itself (`val_target["corporate_actions"]`: key, ex-date, ratio, and
whether the anchors were restated).

The field lists are pinned against the places that build or write such a
record today — the dict literals in `engine.py` and `orders.py` and every
`vt[...] = ...` write in them, read as code (`ast`) — and the row-field list is
the one the function loops over. A per-share field added to one of those
builders fails a test until it is added to the restated set; a write made some
other way (`.update`, another file) would not be seen.

**2. A held position that has been through a split is not re-targeted from a
valuation at all** (the second door). `engine._valuation_retarget_one` refuses
whenever the position has absorbed a corporate action
(`corporate_actions.absorbed_actions`), says so once on the journal
(`VALUATION_RETARGET_HELD_BACK`, with the record's base beside the entry) and
leaves the position on its k×ATR target.

The second pass of this fix waited instead for "a record valued on or after
the ex-date". A reader traced why that only **delays** the fault, and it was
then measured with the production valuation builder
(`valuation_chain_view.row_for`, the tested rule): a hypothetical 1:1 bonus at
the last bar, the statements left exactly as committed, and the price history
fully re-fetched — the best case for the record.

| Route | Stock | Base before | Base after the bonus | Against a price of |
|---|---|---|---|---|
| book | SBIN | 1,144 | 1,144 — unchanged | 562 |
| book | ICICIBANK | 1,150 | 1,150 — unchanged | 797 |
| EV/EBITDA | TRENT | 2,698 | 2,698 — unchanged | 1,637 |
| earnings | TCS | 4,590 | 3,539 | 1,286 |
| earnings | NESTLEIND | 1,263 | 886 | 659 |
| earnings | TECHM | 1,482 | 1,256 | 454 |

On the book and EV/EBITDA routes the base does not move at all; on the
earnings route it falls 15–30% where it should halve. A record's date is the
date of the *price* it was valued at; its base follows the company's
statements, and for every valued name those are one file fetched on
2026-08-09. The evening after a split the record reads a fresh date and a base
still wholly or mostly on the old share count. Nothing on a record says
whether it includes a given split, so no number and no date can decide it; the
position is simply not re-targeted.

The cost is small and stated: such a position keeps the target every k×ATR
position has. The re-target of held positions measured +5.68% against +5.46%
in the item-19 study.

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
the next month. Only a stored bar is doubted: when none reaches the month-end
the month waits for one as it always has, and after the wait the pass's own
live price is used — that is on the current basis, so the comparison is made.

Both halves were checked by switching them off: without the guard the test
reads `exit_due True` — the wrong sale; judging by the month-end date instead
of the bar's reads `exit_due True` against a stand-in close of ₹1,000.

**4. A position already affected is named — and frozen only when it is
certain.** Nothing is repaired by guesswork: whether an earlier re-mark already
overwrote the target is not readable from the record. Two classes, told apart
by dates the position already carries:

| Class | How it is recognised | What the app does |
|---|---|---|
| **Certain** — the target existed when the split was applied | an absorbed action dated *after* the day the target was set, not recorded on it (`corporate_actions.val_target_unrestated`) | the monthly re-mark **skips** it, journals it once a month with its target beside its entry, and the Positions page marks the row "⚠ target NOT re-marked — set before a split/bonus; check it" |
| **Suspect** — the target was set on or just after the split, from a valuation dated before it | `corporate_actions.val_target_suspect` | **still re-marked**; the re-mark's journal line and the Positions page ask for a look: "⚠ check this target — set right after a split/bonus" |

The suspect class cannot be frozen, because the dates do not say which it is.
It may be a product of the second door (₹980 on a ₹100 share). It may equally
be healthy: after a split the stored history is replaced by a back-adjusted
series, and a record computed that evening is valued at the bar of the day
*before* the ex-date — already on the new basis. Re-marking a healthy one is
right, and re-marking a broken one leaves it no worse than it is today;
freezing would have stopped a healthy target's re-mark for good. The second
pass of this fix dated the *certain* class by the record too and would have
done exactly that — caught by reading the code that writes those records, not
by a test.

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
The engine's own caller had the same hole one line later: the trade-evidence
record was written between the restatement and the cash credit, so a raise
there lost the credit, the journal line and — because it is found from that
line — the history re-fetch. It is guarded now.

**6. The journal says an anchor moved only when one did.** The
`CORPORATE_ACTION_APPLIED` line carries `val_target_restated` and the words
"the valuation target's own anchor ÷ ratio". The first cut set both for any
non-empty record — which is nearly every position, since a k×ATR position and
a hand-set one carry a record too, with no valuation anchor in it. It is true
now only for a `valuation` / `retarget` record whose anchor was actually
divided. A k×ATR record's own stored target is still restated. The owner's
audit route writes its own journal line (`TRADE_PRICE_CORRECTED`); it now
carries the same flag and sentence.

## Money

**Exit side.** Nothing changes for a position until its stock has a split,
bonus or consolidation.

* A valuation-targeted position keeps a reachable target after one, and
  `VAL_TARGET_DOWN` can fire again — both are what the owner's rule of
  2026-10-21 already says.
* A held k×ATR position that has been through a split is no longer handed a
  valuation target at all — not the morning of the split, and not later. It
  keeps its k×ATR target.
* A month whose stored close may be on the old basis is not judged for a
  valuation exit. One month's judgement is given up to rule out a wrong sale.
  This is taken even in the usual scheduled path, where the history re-fetch
  runs before the exit pass and the stored bar is in fact already
  back-adjusted: the app cannot tell from a stored bar which basis it is on,
  so it does not guess. (The ordinary target rule still sells on that pass if
  the price is at or above the re-marked target.)
* A position already affected is **not repaired**. One that certainly is
  affected stops being re-marked and is marked on the Positions page; one that
  only may be is re-marked as before and flagged for a look. See change 4.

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
  stop, trail and max-hold. The journal line and the row's tooltip name those
  two; neither suggests an action the app does not have.
* **A NEW buy of a stock that has split is not guarded — recorded as VAL-17,
  open.** The fix above reads the actions a *held* position has absorbed. A
  position bought on or after an ex-date has absorbed none, and the app
  fetches corporate actions for held names only, so at the moment of a buy it
  knows nothing about that name's splits. Two cases, both pre-existing:
  on the ex-date itself the record is the evening-before one (reproduced: base
  ₹980 accepted against a fill of ₹100), and the stop width and k×ATR target
  of that buy are computed from pre-split bars (read from the code, not
  reproduced); and afterwards, for as long as the statements behind a
  valuation carry the old share count, a buy of that name can take a target
  too high by the ratio. How many names that is today is not measured. Needs
  either corporate-action data for scan candidates and a share-count basis on
  the valuation record, or a sanity bound on a valuation target relative to
  the price — an assumed number, so the owner's call.
* **A valuation target set in the gap before a late-applied action** is left
  as it is and flagged, because the app cannot tell whether the record behind
  it included the action. If it did not, the target stays high by the ratio —
  as it did before this change — and the Positions page asks for a look.
* **Before 09:15 on an ex-date** the adjuster deliberately holds the action
  back, while a marking pass may still re-mark. If the stored history had
  already been replaced by a back-adjusted series by then, an old-basis target
  would be judged against a new-basis close. The old code did the same; the
  guard here reads recorded actions and cannot see a pending one. Plausible,
  not traced to a path that produces it.

* **The position's own target in one late-applied corner.** When an action is
  applied late to a position whose valuation target was set in the gap from a
  record already on the new basis (possible only for a small ratio, such as a
  1:10 bonus), the adjuster divides `pos.target_price` with the stop and peak,
  as it always has, although that one number was already right. The anchor is
  now left alone, so the next monthly re-mark rewrites the target correctly —
  the same as before this change; until then it is low by the ratio.
* **Two threads.** The monthly re-mark holds the mode lock; three of the
  adjuster's call sites hold only the adjuster's own lock. If a split were
  applied on another thread in the instant a position is being re-marked, the
  re-mark would write back the record it started with. The outcome is the
  "certain" class above — named, not silently wrong — and it needs the first
  pass of a month and a newly known action to coincide. The lock design is
  older than this change and is not touched here.
* **The audit route with two actions at once** puts the whole ratio on the
  first and 1.0 on the rest, so the ratios recorded on the valuation record
  read 4.0 and 1.0 rather than 2.0 and 2.0, and a history close between the
  two ex-dates is not rescaled. Anchors, targets, quantity and entry come out
  right; nothing on the money path reads the other two.
* **The audit route does not check that an ex-date is in the past** (the
  engine's adjuster does). Older than this change. If it ever restated a
  position for a future-dated action, the guard in change 3 would withhold the
  valuation-exit judgement until that date. *(Closed by CA-02, row S36, 14 Dec 2026: the audit
  counts only actions effective by the audit day - see
  `2026-12-14-audit-future-corporate-actions.md`.)*

## Found while measuring VAL-17 — recorded as CA-01, not fixed here

The adjuster this change builds on applies an NSE corporate-action row without
checking that the market executed it. On 2026-11-30 NSE's API lists TECHM
"Bonus 1:1" with ex-date 30-Nov-2026; TECHM closed ₹907.0 on 27 Nov and traded
₹904–950.5 on 30 Nov — the price did not halve. The two sources disagree and
a session cannot say which is right. Run through the production functions, a
300-share position bought at ₹880 becomes 600 shares at ₹440 with a target of
₹528, and the exit check at the day's traded prices returns `TAKE_PROFIT` — a
sale worth ₹5.70 L against a true holding value of ₹2.85 L. Whether TECHM was
held that day is not known from here. Older than this change (the adjuster has
trusted the row since 2026-10-21); with this change such a row also halves the
valuation anchor. A confirmation rule is a design decision — see CA-01.

## Positions adjusted before this change — what detection covers

| Position | Detected? | Re-marked? |
|---|---|---|
| Valuation target set, split applied later, anchors never restated | Yes — "target NOT re-marked" | No |
| Held on k×ATR, split applied, then re-targeted from a stored valuation (the second door — or a healthy target; nothing on the record can tell) | Yes — "check this target" | Yes |
| Valuation target set in the gap before a late-applied action | Yes — "check this target" | Yes |
| Bought on or after the ex-date from a valuation that does not include the split (VAL-17) | **No** — it has absorbed no action, so nothing marks it | Yes |

## A guard test repointed, and why

`test_corporate_actions_imports_nothing_from_web_or_the_valuation_chain`
asserted that the bare word "valuation" appears nowhere in
`corporate_actions.py`. Its subject is the import graph; the adjuster now
restates the valuation *target* and says so in its prose. The test now reads
the file's imports from its syntax tree — no `web`, nothing with `valuation`
in the module path — and a second test proves that reader catches a valuation
import written five ways. A static import reader cannot see a reach that is
not an import statement, which the word check did catch, so two more checks
keep that reach for code while leaving prose free: no identifier in the file
may contain the word, and the dynamic routes are refused by spelling
(`importlib`, `__import__`, `sys.modules`, `pkgutil`, `exec(`, `eval(`,
`from sys import`). A reach written some other way would not be caught.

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

All seven are fixed in this PR.

A second pass — three readers on those fixes, each with one angle — and my own
read of the code that writes the evening records found more, **in the fixes**:

8. dating "already affected" positions by their record would have frozen a
   healthy target (change 4);
9. a late-applied action divided an anchor already on the new basis — the one
   case where the change was worse than the old code (change 1);
10. the engine could still lose the cash credit and journal line one line
    after the adjuster returned (change 5);
11. the audit route's journal line still described the old restatement
    (change 6).

12. the re-target guard of the first fixes only delayed the second door by a
    session or two (change 2) — the base does not follow the record's date;
13. a damaged key with no date in it read as "after" every date.

Fixed here too. Everything a reader raised that is *not* fixed is in "Not
done" above.

## Tests

`trading/tests/test_split_restates_valuation_target_2026_11_30.py` — 46 test
cases. 20 of its test functions go through the real path
(`engine.apply_corporate_actions` → `engine._valuation_pass`); the other
12 pin the pure helpers. None runs a full `refresh()`: they stop at the
target and the `exit_due` flag, and the sale that flag causes is covered by the
existing item-19 tests. Each stage was proved against the code before it:

| Against | What the new tests read there |
|---|---|
| `334c836` (main) | 1,411.20 for 141.12; 912.00 for 91.20; a second wrong number, 1,488, written over an already-wrong 1,411.20 |
| the first cut | `'retarget' == 'k_atr'` (the second door); `10.0 == 100.0` (a close divided twice); a lost journal body on a damaged stored mark |
| the first set of review fixes | `999.99 == 1100.0` (an anchor already on the new basis divided again); two rows marked "NOT re-marked" where one is only suspect; a lost cash credit when the evidence record raises; a position re-targeted to ₹980 the evening after its split, from a record with a fresh date and the same base |

`web/tests/test_split_val_target_page_2026_11_30.py` — 5 tests: the real
Positions page with a real `PaperPosition` in the live dict (the chip shows the
post-split base and re-mark; exactly one row reads "NOT re-marked" and a
different one "check this target"); the restated record through JSON text, the
Mongo hydrate, the save wrapper and the book file on disk; and the owner's
audit restatement restating a valuation target and saying so in its own
journal line.

Mutation checks, each run by switching one piece off: the wrong-sale guard
(`exit_due True`), the bar-date rule (`exit_due True` against ₹1,000), the
legacy check (1,488 written over 1,411.20), the re-target guard (`'retarget'`).

A fixture note: the first run failed because 2026-10-20 is Dussehra — an
ex-date cannot be a market holiday, and the adjuster correctly ignored it.

## Suite

Full local zero-skip suite on the final code (`0418a0f`): **4,247 passed,
0 failed, 0 errors, 0 skipped** (869.80 s, from a clean state directory). The
three earlier stages each had their own full run — 4,227 on the first cut,
4,241 on the first fixes — and each was pushed only after it.

## Runtime

Nothing here is deployment proof. First live evidence to look for: a
`CORPORATE_ACTION_APPLIED` journal line for a valuation-targeted name carrying
`val_target_restated: true`, and on the following month's first pass a
`VALUATION_REMARK` for that name whose `old_target` and `new_target` are on the
same scale.
