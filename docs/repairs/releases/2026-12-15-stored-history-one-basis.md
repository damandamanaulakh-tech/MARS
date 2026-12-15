# EXR-04 — one share basis inside a held stock's stored price history (row S22)

Owner, MARS Upgrade Table row S22 ("Split day: stored history shows a fake one-day crash"): "OK". The
owner's S7 answer applies: stored history is adjusted with the company's own ratio. 15 Dec 2026:
"start S22 next after S21", "ship S22 after S21 once all 12 checks pass"; asked whether to correct
only what the exit checks read or also the stored history, the owner chose **"Also rewrite stored
history"**.

## Fault

The exit-rule audit (1 Dec, item U12) found that after a real split or bonus on a held stock, the
stored daily history can show a fake one-day crash. It happens when Upstox serves the first post-split
day while its older days are still on the old share price, and the app merges the two. The score
check, the score-tightened trail and the danger tripwires T12W_0089 / T12W_0092 read that chart.

Reproduced on main 78a6927 through the real exit pass (`engine.refresh`). The morning after a 1:1
bonus on a holding with an up-trend, the danger layer sold half: two tripwires, T12W_0089 and
T12W_0092. The score check then sold the rest (SCORE_DECAY), for a fall that never happened.

Measured on public candles on 15 Dec 2026 (175 split/bonus events, Jan 2025 to Dec 2026):
- Upstox usually adjusts its older bars, but **3 were never adjusted**. VRLLOG's 1:1 bonus of
  Aug 2025 still shows a 50% "crash" in its Upstox history today.
- **4 more are only partly adjusted.** DHARAN has a patch of raw days inside an adjusted stretch;
  FISCHER, MONEYBOXX and SUMEETINDS each have a raw first bar.
- **When** Upstox adjusts relative to the ex-date has never been observed. TECHM was adjusted by
  the evening of its ex-date; CHOICEIN was still raw 3 sessions before its ex-date.

The app's own 1-year top-up merge adds a fourth mixture. A re-based year merged over raw older days
leaves a fake step about a year back.

## Change

**The rule** (`trading/history_basis.py`, pure). Every stored day before the action is put on the new
share basis with the company's ratio. Prices are divided by the ratio and volume is multiplied by it,
as Upstox does on the days it adjusts. This happens only where the app's own evidence says that day
is still on the old price. A day already on the new basis is never divided twice. The evidence, all
compared on the same day, so no market move is involved:
- **The pre-ex copy:** the stock's stored closes the app copied before the ex-date. Each day carries
  its own label, and a day already copied keeps its first value.
- **The holding's own old-basis prices:** the session marks recorded before the action was applied
  (now kept on the S20 record as `old_marks`) and the record's reference price.
- **The doc's stamp:** a stored history already restated by this rule.

Two tolerances apply:
- A same-source comparison allows 0.5%, widened at low prices to 0.6 of a tick. This is ASSUMED from
  the measured Upstox rounding: max 0.164% on 169 adjusted bars, and DHARAN 0.515 served as 0.52.
- A mark allows 2% (ASSUMED) and decides only ratios beyond twice that.

For ratios no real one-day move reaches (|ln r| ≥ 2·ln 1.2, the S21 line), a ratio-sized one-day
step is a basis seam:
- Days between two seams share one basis, so evidence for one day decides the whole run.
- **The first day a write put on the new basis is a run boundary** (read neither way): the days
  before it were not decided by that write, and once divided, a real ratio-sized move there no
  longer looks like a step.
- **Only the step into the first day after the ex-date is read across.** It is read at the midpoint
  (S20/S21's basis test), on the read side only, and only over consecutive sessions; a first post-ex
  day that came more than 5 days late is a break, read neither way. A ratio-sized drop deeper in the
  old days is never crossed: it may be a real crash, so a run behind it with no same-day evidence of
  its own is undecided.
- **Did the action show at the open?** For a carried action of ratio 1.21 or more (2·ln 1.1), with the
  app's own old-basis close of the day before: a first post-ex open nearer that close than the
  close ÷ ratio means the market did not carry it out that day. Nothing is divided; it is paused.
- **Nothing before the first day after the ex-date.** While the frame holds no day after an action
  and its stored days are on one basis, nothing is divided or stamped (the ex-date's own re-fetch
  ends the day before): whether the market carried it out shows only from that day.

Where the app cannot tell, nothing is divided.

**What reads it.** In the exit pass (`engine.refresh`), each held stock's frame is put on one basis
before any score, tripwire or peer reading. An older action's evidence is compared through the
ratios of the newer ones only once the frame holds a day after them (a split held back on the
morning of its ex-date moved nothing):
- **Score paused:** a stock with an undecided day inside the score's look-back (260 bars momentum,
  70 composite) gets no score. That uses the existing "score unavailable" path, so decay and the
  tightened trail wait. The HOLD line carries `current_score: null` and `score_paused`, and Positions
  shows no older number.
- **Danger paused:** a stock with an undecided day inside 70 bars is no tripwire target. As a peer it
  counts as missing, instead of being re-read from the store.
- **Other holdings protected:** while an undecided day sits in the last 22 closes (what the sector
  basket of T12W_0094 and the composite sector score read), the stock is left out of other
  holdings' peer and sector readings (review hole 2). As a target of its own tripwires the window
  stays 70 bars.
- **Unchanged frames:** the stop watch and the valuation re-mark keep the frames as stored; each has
  its own corporate-action guard.
- **Journal:** HISTORY_BASIS_RESTATED (once), HISTORY_BASIS_UNDECIDED (when it starts, then once a
  day while something is paused), HISTORY_BASIS_DECIDED (whenever a pause lifts - also when the
  undecided days age out of what the checks read, or the action stops being one of the holding's,
  as when S20 closes a revised ex-date's twin). Each line names what that action pauses and what
  runs again; an action whose ratio is not on record is never given one. A read-side restatement
  retires once the stored history no longer needs it. A HOLD line is also written when the score
  pause starts or lifts during the day, so Positions never shows a score the exit pass is not
  using. The state lives on the book (`history_basis`), saved to the
  file and to Mongo both ways, merged pass by pass (a holding missing from one pass keeps its
  record), not read back from the trimmed journal.

**What is written to the store.** Every write of a stored history runs the same rule first: the
daily and weekly top-up merge, the 12-year re-fetch after an action, and your N200 download button:
- **Stamped rows stay on the new basis.** On rows the doc's stamp says are already restated, a raw
  row from a new download is divided. A row that matches neither keeps the stored value, for example
  after a revised print. A row outside every stamp always takes the download.
- **A later re-base is followed.** When Upstox re-bases the history for a later split, one shift
  explains the rows the stamp alone does not (unstamped rows move by it; stamped rows by it, or by it
  times the stamp's ratio when the download is raw for the stamp). It must explain at least 60% of
  those rows, and at least 5 (both ASSUMED); fewer are revisions.
- **A doc that cannot be read or checked is never replaced.** The re-fetch fails and retries at the
  next pass; a top-up counts the name failed (a failed read is never "no doc", which would save a
  1-year doc over 12 years); the owner download skips it.
- **Held stocks are judged on their own evidence.** Only days decided by same-day evidence, or
  sharing a run with such a day, are written. A basis is never read from the step itself when
  writing; that inference stays on the read side, every pass.
- **The doc records what was done** (`basis`): per action, its ratio, boundary, state and the first
  day whose basis was decided. A later write that cannot decide never erases that record. If Upstox
  later re-bases the whole history for another action, the stored rows follow it instead of being
  kept on the old basis. A put-back for an action not carried out is stamped too (on the old basis),
  so a re-based download after the holding is sold is put back again.
- **Unchanged names:** a stock no one holds and never stamped is saved exactly as before.
- **Journal:** HISTORY_BASIS_STORED, only for a doc whose write landed (checked per doc). A held
  stock's landed restatement is kept on the book, so Positions can say the stored chart is corrected.

**The copy** (`portfolio.history_basis["copies"]`, keyed SYMBOL|ex-date, up to 520 bars):
- **When it is taken:** by the 08:50 job for every held stock with a split/bonus/consolidation in the
  next 14 days. It is never taken on the ex-date itself, because the 08:30 top-up may already hold
  re-based days, and never once the holding has absorbed the action.
- **Each day is labelled by its own evidence:** its overlap with the copy or a mark, else the run it
  shares with such a day, else "raw" (days before an ex-date). It starts after any earlier action's
  ex-date, unless the holding's record shows that action was not carried out. Once an early re-base
  is seen, a stretch with no evidence of its own is left out instead of labelled "raw" (it could be
  a real ratio-sized fall inside a re-based history).
- **The ex-date's own top-up** also copies from the doc it replaces, which was written before that
  day. This covers a holding bought the day before.
- **An early re-base:** a later value about one ratio below the first means Upstox re-based early.
  It is journaled once as HISTORY_ADJUSTED_EARLY, the first values are kept, and a new day is added
  only with evidence of its own basis (a mark, or the run it shares with one); the rest are left
  out.
- **Pruning:** copies are dropped for stocks no longer held and after 800 days.

**Which actions** (`history_basis.actions_for_position`):
- **Applied (S20 record):** its ratio and evidence. The boundary is the ex-date. Only when the record
  shows trading on the old basis after it (S20 `first_unconfirmed`) is the boundary the day it was
  applied (review hole 1); an app that was simply down on the ex-date moves nothing.
- **Waiting or unconfirmed (S20):** paused, but only once a day after the ex-date exists.
- **Suspect (S21):** paused until S21 proves the new basis; then judged like any applied action, with
  the boundary at the day it was proven.
- **Not carried out (expired):** days Upstox re-based anyway are put back on the old price (× ratio).
  Days on or after its ex-date are the anchor and never change.
- **A revised ex-date's twin (duplicate-closed):** it is the same action as the one applied, so it is
  skipped, never applied a second time.
- **Two actions close together:** each action's copy and marks count only for days after the latest
  earlier action's ex-date (they were taken on that basis).
- **Applied before S20 (no record):** the ratio is taken from the amendment that applied it, else the
  rows. Two ratios means paused.
- **Bought on or after the ex-date:** judged on the same evidence, but an unknown day pauses nothing,
  because there is no record to judge by.

**Before the open on an ex-date** (goal R09): a held stock with a split/bonus due today or in the
last 10 days that it has not absorbed has stored closes on an unknown basis. Its stored close is not
used as a mark; the last observed mark is carried.

**Positions** shows one of these lines under the row:
- restated: "price history: N day(s) before the ex … put on the new share price (÷ r)", with "for the
  exit checks; the stored chart is corrected once the app has its own evidence" until a write has
  landed;
- not carried out: "… put back on the old share price (× r) — it was not carried out";
- undecided: "share basis unknown", naming exactly what is paused; stop, target and trail still
  protect it.

Sealed research inputs (`exits.py`, `fees.py`, `calendars.py`, `intraday_bars.py`, `targets.py`,
`modes.py`, `requirements.txt`) are untouched.

## Money impact

- **No fake sale:** the morning after a split or bonus on a stock you hold, the danger layer and the
  score check no longer sell it for a fall that never happened.
- **A real fall still sells:** days on or after the ex-date are never changed. A real crash stays
  visible to the danger layer and is sold by the stop.
- **When the app cannot tell:** only that stock's score check, score-tightened trail and danger
  alarms pause. Its stop, target, trailing stop and holding limit still sell it on a real fall. This
  happens for a small bonus (below 1:2) with no copy, and for an action applied before this build
  with no evidence.
- **The stored chart is corrected where the app has its own evidence:** a write uses only same-day
  evidence (the copy, the holding's marks, the doc's stamp), never the step itself. Where only the
  step decides, the exit checks still read the corrected series every pass, while the stored chart
  keeps the step until evidence arrives; Positions says which.
- **Behaviour change to note:** a held stock's frame now reads restated in the score. For a
  composite holding, the sector score of its peers no longer includes a paused stock.

## Known limits

- **When Upstox re-bases relative to the ex-date** (the evening before, the morning of, or later) is
  DATA_NEEDED. A copy taken from a doc Upstox had already re-based, of a ratio too small for the
  marks to tell, is labelled "assumed raw". CHOICEIN (ex 18 Dec) and BOSCHLTD (ex 23 Dec) are the
  next chances to measure it (re-check protocol: scratchpad s22map/data.md).
- **A real move of the ratio's size inside the old days** cuts the old days into two runs. The run
  behind it is decided only by its own same-day evidence; without it, it is undecided and paused.
- **The step into the first post-ex day is read at its midpoint** on the read side. That is a
  judgement, not same-day evidence: its limit is the next point.
- **A real crash of about 30% on the ex-date itself**, for a 1:1 action with no copy and no marks,
  crosses the midpoint and would be read as the old basis. No real ex-date moved that far beyond its
  ratio in 737 measured (S21 map).
- **A small bonus (below 1:2) on a stock bought after its ex-date** is not judged: the rule pauses
  nothing for it, and entry-side readers of a split stock are VAL-17's row.
- **Peers outside the book:** a non-held peer's own split can still fake a peer break for T12W_0094.
  The app has no records for non-held stocks.
- **Share-count volume score:** the liquidity part of the quality score uses share-volume tiers. A
  consolidation lowers it whether or not the history is restated; the restatement only brings the
  drop forward. This is unchanged and is its own row.
- **Old docs never stamped:** a stored doc whose pre-ex days are missing from the new download keeps
  them as stored.
- **Two actions where the earlier one was bought after:** the later action's copy starts after the
  earlier ex-date, so older days stay undecided (the score pauses while they are within 260 bars)
  and the stored chart keeps a step at the earlier ex-date. Not upheld as a fault by the second
  review (1 of 2), stated here.
- **The order of actions:** carried actions are judged before the ones not carried out. A case where
  that order pauses a stock needlessly needs stored days the writes would already have put back; not
  upheld (1 of 2).
- **HISTORY_BASIS_STORED repeats** on every top-up while Upstox keeps serving a re-based (or raw)
  version of rows already put on one basis; each line says truthfully what that write did.
- **The wording of HISTORY_ADJUSTED_EARLY** says Upstox re-based "before the ex-date" whenever the copy
  sees a re-based day; for an overnight re-base on the evening before, that is literally true but does
  not say which evening. The timing study above is what measures it.

## Review

An independent review (3 readers: the rule, the exit pass, the store; 2 skeptics per finding; a
completeness critic) upheld 20 findings on the first build. All are fixed, each with a test that
fails on the first build:

| Finding | What went wrong | Fix |
|---|---|---|
| rule-3 (high) | A revised ex-date's not-carried twin doubled every stored day, read and write | The twin is that action: skipped |
| rule-1 | A real ratio-sized crash in the old days was read as a seam and divided away | Only the step into the first post-ex day is crossed |
| rule-2 | A not-carried action changed days after its ex-date, including today's | Anchored at its ex-date |
| rule-low-a | The first copy wrote one label on all 520 days | Each day labelled by its own evidence |
| rule-low-b | Two actions close together mixed each other's evidence | Copy and marks cut to after the earlier action |
| rule-low-c, store-3 | A stamped doc froze its rows against a later re-base | The stored rows follow a uniform re-base |
| store-4 | A later undecided write erased a doc's record | A stamp is never downgraded |
| store-1 | A first copy could be taken after the apply | No copy once the action is absorbed |
| store-5 | A refused write was journaled as stored | Checked per doc |
| store-7, critic-4 | The store's correction never showed; the release claimed every chart corrected | The landed write is kept on the book; Positions and this record say which |
| engine-1 | A small action the market did not carry out became a fake half-sale | The first-day open test |
| engine-2 | An S21 suspect stayed paused after S21 proved it | Judged once proven |
| engine-3 | A not-carried action was described as divided | Its own wording |
| engine-4 | One pass without a frame erased the record | Records merged |
| critic-1 | A late apply by the app moved the boundary | Only old-basis trading moves it |
| critic-2 | Two tests let the early stop sweep sell first and proved nothing | They now check what the danger layer and the score read |
| critic-3 | A score-only pause was shown as score and danger | Wording per pause |
| critic-5 | A pause lifting into a restatement had no DECIDED line | Journaled |

Not upheld: engine-5 (0 of 2 skeptics), store-2 (1 of 2; its wording note is in Known limits).

Mutation check after the first round's fixes: 60 of 60 guards switched off one at a time, each caught by a failing
test (`scratchpad mut_s22.py`).

### Second review

A second independent review of the fixes (same three lenses, two skeptics per finding, a critic)
reported 16 findings; 12 were upheld by both skeptics, 11 distinct (the rule and the store lens
found the same top-up fault). The rule and store skeptics and the critic re-ran after a usage limit.
All upheld ones are fixed, each with a test that fails on the first round's code:

| Finding | What went wrong | Fix |
|---|---|---|
| E0 (medium) | A write across a real ratio-sized move let older days take the stamped days' basis with no evidence, and a later correct download could then halve correct rows | The stamp's first day is a run boundary; the re-base check below |
| R0 (medium) | The re-base was never found on a top-up (untouched rows diluted it), so stamped rows went back to the old basis | Found among odd rows only |
| R1 (medium) | With a re-base found, a revised print after the re-basing split was replaced by the stored value times the shift | A row outside every stamp takes the download |
| S2 (medium) | Raw-for-the-stamp rows picked the wrong shift and the write doubled every day before the later split | One shift that explains unstamped and stamped rows alike |
| E1 (medium) | A revised twin closed by S20 left a permanent false pause | Retired with a DECIDED line |
| E2 (low) | A split held back on its ex-date morning paused an older, correct split | The divisor needs a day after the action |
| E3 (low) | A read-side restatement never retired | Retired once the store needs none |
| E4 (low) | A paused stock was left out as a peer for 70 bars, not the 22 its readings take | Peer window 22 |
| E5 (low) | DECIDED always named both checks; an aged-out pause was silent; a ratio was invented; one pause on every action | Per-action pause, exact wording |
| E6 (low) | The pause rode on the once-a-day HOLD line | A HOLD line on a pause change |
| S3 (low) | The STORED line said "divided" for an action not carried out | Per-kind wording |

The critic then found three more, each reproduced on both builds before fixing:

| Finding | What went wrong | Fix |
|---|---|---|
| C0 (high) | The ex-date's re-fetch (no day after the ex-date yet) divided and stamped a small split the market then did not carry out: a permanent fake rally | Nothing restated or stamped before the first day after it while the stored days are on one basis |
| C1 (medium) | A first copy taken after an early re-base labelled a stretch with no evidence "raw", so a real ratio-sized fall was divided away, read and stored | That stretch is left out; it pauses |
| C2 (medium) | A put-back for an action not carried out was never stamped, so after the sale the next top-up stored a fake step | Stamped on the old basis |

Also done though not upheld by both (1 of 2 each): a doc that cannot be read or checked is never
replaced without its stamp; an earlier row not carried out no longer cuts a copy.
Not upheld, stated under Known limits: the order of actions (1 of 2).

Mutation check after the second round: 84 of 84 guards switched off one at a time, each caught by a
failing test.

## Deployment

PR #261 was squash-merged on 16 Dec 2026 at 02:51 IST, on the owner's "ship S22 after S21 once all
12 checks pass".
- Before the merge, at 02:51 IST: all twelve CI checks were green on be36579; the live book's last
  save was confirmed at 19:31:02 IST on 15 Dec (nothing had run since the close), `write_error`
  None, pending exports 0; the day's rotation had finished 5 of 5 segments; the market was closed.
- Main and deployed revision: eaa8f37ffb8fead7c079bd991b7fa644b62578e2.
- `/healthz` at 02:53:36 IST: `build_commit` eaa8f37, book save confirmed 02:53:09 IST, `write_error`
  None, pending exports 0, saved book 13.44 MiB of 16.
- Runtime proof still owed: the next split or bonus on a held name journals PRE_EX_HISTORY_COPIED
  before its ex-date, then HISTORY_BASIS_STORED (or RESTATED on the read side) with no danger or
  score sale. When Upstox re-bases relative to the ex-date is still to be measured (CHOICEIN ex
  18 Dec, BOSCHLTD ex 23 Dec).
