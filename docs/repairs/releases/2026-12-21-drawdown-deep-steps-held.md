# OWN-DDHOLD-01 — row S10 part 1b: the drawdown ladder's -15% and -20% sell steps held off

Owner, 21 Dec 2026, answering "Also hold off the old ladder's -15% and -20% sell steps until S10 part 2?":
**"Hold both steps off"**; then "Keep the -10% step"; then "ship S10 part 1b after S10 once all 12 checks
pass"; then, on the deep-fall buy stop, "Keep as is for now". Asked because the S10 part 1 review named the old ladder as the whole-book sale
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
- `risk_v2.DEEP_SELL_STEPS = {"mostly_cash", "full_halt"}`. The governor itself is unchanged.
- `engine._update_drawdown`: while the switch is off, a deep reading is acted on as `cut_half` (sell half once,
  no new buys) and the governor's reason says the step is held off; the governor's real reading is kept for the
  "already cut" bookkeeping, so a held pass never rewrites a finished -15%/-20% cut as -10% (switching the steps
  back on at the same depth does not cut that level again).
- Every -15%/-20% plan keeps one tally of the -10% step, `half`: `{"owed": n, "from": the plan's count when that
  obligation began}`, or `{"armed": true}` once the obligation was met and the book recovered above -10%. A new
  fall past -10% while the plan is open opens a fresh tally (half of what is held then). A deeper plan replacing an
  earlier one carries what its tally still owes (or the rest of an unfinished -10% plan; 0 if the -10% cut had
  finished; half the holdings if the book gapped past -10%). With the steps held, an unfinished deeper plan finishes
  only what its tally still owes after the reductions made under it (its sales, stops, the owner); a plan whose
  own count is already met completes at its own level; an armed tally leaves the -10% step armed. Journal
  `DRAWDOWN_LADDER_STEP_HELD` names the level, the holdings it still covered, what is still owed and the basis.
  A plan made before this build has no tally: it sells nothing more (the -10% step counts as done unless the book
  is above -10%). With the steps on, the tally changes nothing and writes no journal line. On a running deeper
  sale the owner chose this ("go with B") over letting it finish (21 Dec).
- Switching the steps back on later starts them afresh on the holdings then: during a deep fall the -15% step
  sells 80% of what is held at that moment (the -20% step all of it), as the old ladder does after its -10% half;
  the Den row and the journal line say so.
- Den algo settings: "Drawdown -15/-20% Sell Steps On (1/0)"; a factory reset keeps it (`RESET_KEEPS`).
  `/healthz` `drawdown_deep_steps`. The Den's ladder line marks the two steps HELD OFF; the Risk page says so;
  the owner's manual (APP_BRIEF) and the live-set record (FINAL_SET_V1_3) say so.

## Unchanged

The -5%, -8% and -10% steps; stops, targets, trails, sizes and every buy rule; the empty-book peak reset.

## Expected effect

A fall of 15% or more from the peak sells at most the -10% step's half of the holdings instead of 80% or all.
New buys stay stopped from -8%, as before - and, because nothing past -10% empties the book any more, they stay
stopped until the book climbs back above -8% of its peak or the remaining holdings leave on their own stops,
targets, trails or holding limits. Under the old ladder the -20% step sold everything, the empty book reset its
peak, and buying restarted at once; that path is gone while the steps are held (review, 21 Dec). Put to the owner
with four options (keep; restart after the -10% sale; buy smaller; never stop), the owner chose "Keep as is for
now", to be revisited inside row S10 part 2.

## Known limits

- The -10% step still sells half the holdings, once. My question to the owner named only the -15% and -20%
  steps; asked separately, the owner answered "Keep the -10% step" (21 Dec).
- An unfinished -15%/-20% cut made before this build (none is expected: it needs the book 15% below its peak)
  sells nothing more and the -10% step counts as done; the journal line says so.
- In a deep fall new buys stay stopped for as long as holdings remain and the book is 8% or more below its peak
  (see Expected effect); the owner chose to keep it as is for now and revisit it in row S10 part 2.

## Review (21 Dec)

Two reviewers with a skeptic each, then a critic. Upheld and fixed: (1) an unfinished -15%/-20% cut open when
the steps were held cancelled the -10% step's half as well (at -17% it could sell 0 of 10 when 5 were owed) -
it now finishes only what the -10% step owes; (2) the held line listed holdings already sold - it is written
after the plan is pruned against the live book; (3) the same as (1) for a book that gapped past -10%.
Disclosed, not changed (owner's decision): a deep fall now keeps buys stopped while holdings remain. Refuted:
one weak screen assertion.

## Review round 2 (21 Dec)

Two reviewers with a skeptic each, then a critic; seven findings upheld, all fixed by a rework rather than
patches: the round-1 conversion estimated what the -10% step owed and could sell MORE than it owed (after a
recovery it sold the half a second time; a plan that replaced a part-done -10% plan forgot the earlier sales; the
estimate for older plans left stop exits out), and a held pass rewrote a finished -15% cut as -10%, so switching
back on cut it twice. Now the owed count is stored with every plan and the governor's real reading drives the
bookkeeping. Critic: a start-up that could not store the order (database down) held it in memory only, and the
next boot overwrote an owner's switch-back stored meanwhile - an explicit stored True now stands (also for the
daily -2% order); the held line no longer calls holdings "not sold" that the -10% step sells in the same pass.

## Review round 3 (21 Dec)

One finding upheld: a held pass (even a scan pass that sells nothing) replaced an unfinished -15% plan, so
switching the steps back on at the same depth re-sized that cut on the smaller book (34 or 38 of 40 instead of 32).
The first fix kept the plan aside to resume it unchanged. Refuted: a failed marker read with a readable stored
True; the start-up journal decision read from memory; the deploy order of the daily step's switch-back fix.

## Review round 4 (21 Dec)

Two reviewers with a skeptic each, then a critic. The round-3 fix was itself faulty (both upheld, high): a set-aside
plan outlived its own drawdown and, switched back on in a later fall, blocked that fall's -15% cut and recorded it
as done; and merging its count with an open -10% plan could leave a cut with more to sell than holdings eligible,
which never finishes and keeps new buys stopped for good. The critic also showed that the old ladder itself sizes
the -15% step on what is left after its -10% half in a gradual fall (36 of 40), so "resume as it stood" was not a
well-defined target. Decision: the set-aside mechanism is removed. Switching the steps back on starts them afresh
on the holdings then (round 3's 34-of-40 case is that rule; it stays within what the old ladder sells in a gradual
fall), and this is written beside the switch. Also fixed (low): the held line for a plan made before this build
said the -10% half "is done"; it now says it "counts as done". Refuted: one Settings-text point.

## Review round 5 (21 Dec)

Two reviewers with a skeptic each, then a critic; no high or medium finding. Upheld (low), all in one line - a held
conversion that owed nothing always recorded the -10% step as done: (1) when the book had recovered above -10%
while the -15%/-20% plan was open, that wrote over the re-armed -10% step, so a later fall's half was not cut
(now: a plan open across such a recovery is marked `half_rearmed`, and its conversion leaves the -10% step armed);
(2) when stops had already met the deeper plan's whole count, it recorded -10% instead of the plan's own level, so
switching back on cut that level again (now: it completes at its own level, as with the steps on). An unfinished
-10% half is still finished after a recovery, as an unfinished cut always has been. Refuted: the drawdown phone
alert naming the level the ladder acts on while held; the "Settings" wording (the same as the live daily rule).

## Review round 6 (21 Dec)

One reviewer, a skeptic and a critic, on the round-5 change. Upheld (all owner on/off sequences in a recovery and
a second fall): sales made under an open plan in a second fall were not counted against that fall's fresh -10%
half, so switching off could sell one holding more than leaving the steps on; a deeper plan replacing a re-armed
one lost the re-arm; with the steps on, the round-5 key wrote an extra journal line; an older plan's held line said
"counts as done" where the code left the step armed. Asked whether a running deeper sale should finish or be cut
back to the -10% share, the owner chose cut back ("go with B"); the three counts were then replaced by the one
tally above. Mutation after the change: 40 of 40.

## Review round 7 (21 Dec)

One reviewer, a skeptic and a critic, on the round-6 tally. Upheld (an owner switch while an old deeper plan is
open across a recovery): once stops met the old -15% plan's own count, a held pass completed it at its own level
and threw away the -10% step's fresh half for the new fall, so two stop exits sold 0 of 8 where one sold 4; and
switched off on the -9% pass where those stops landed, the plan completed at -15% while the book was above -10%,
so the next fall sold nothing. Now the -10% tally decides first: an armed tally leaves the step armed, and a
fresh half is sold (half of what is held, as held from the start) even when the old plan's count is met; a plan
completes at its own level only below -10%. With the steps on nothing changes (baf05a9 parity checked by the
reviewer). Refuted: a non-numeric tally in a hand-edited saved book (the app writes only whole numbers, and the
same corruption already breaks the plan's other fields). The critic added two more toggle cases: (a) a new fall's
half was taken only from the old plan's names, so holdings bought during the fall (owner buys) were left out and
fewer than half were sold - fixed: when the old names cannot cover the half, it is taken from everything held,
worst first; (b) when the steps were still on and the old ladder finished its deeper cut before being switched
off, nothing more is sold in that fall - DECIDED, not changed: that is exactly what leaving the steps on does,
and switching off never sells more than the ladder already decided. Mutation after the change: 44 of 44.

## Tests

`trading/tests/test_drawdown_deep_hold_2026_12_21.py` (39): the default keeps every step; the governor itself is
unchanged; the -5/-8/-10% steps are untouched when held; held at -17% sells half, not 80%, and says why; on, -17%
sells 80%; after the half cut a deeper fall sells nothing more; a held pass never rewrites a finished deep cut
(switching back on does not cut it again); a deep cut made by this build finishes only the -10% half; reductions
and stop exits under it count; an older plan without counts sells nothing more and says so; the held line names
only holdings still held; a deep cut that replaced a part-done half cut owes only its rest (real code path); after
the -10% cut and a recovery a held deep cut sells nothing; an unfinished -10% plan still finishes; switched off
mid-session without fresh marks plans no deep cut; new plans store what the -10% step owes; (round 4) switching back on mid-fall starts the deep steps afresh on
the holdings then (24 more of the 30 held); the held line says how the -10% half was counted; (round 5) a deep
cut whose count was met while held completes at its own level; after the half and a recovery a new fall gets its
own half when held; a gapped cut that sold its half then recovered leaves the -10% step armed; a conversion at a
recovery does not undo the re-arm; an unfinished half still finishes after a recovery; (round 6) sales in a second
fall count against its fresh half; a deeper plan replacing a re-armed one owes the new fall's half; one replacing a
part-sold plan carries what its tally still owes; with the steps on the tally alone writes no journal line; an
older plan held above -10% leaves the step armed and says so; (round 7) stops that meet the old plan never cancel
a new fall's half (0, 1 or 2 stops: 5, 4, 4 sold); switched off at the recovery the -10% step stays armed (1 or
2 stops); an older plan whose count stops met says so and completes at its own level; a new fall's half counts
holdings bought after the old plan (5 of 10, not 3).
`web/tests/test_drawdown_deep_hold_startup_2026_12_21.py` (14): once and never again; only that field; already
off; no database configured; database down / not confirming; failed marker read (alone, and with the settings
read); after the marker only a stored True brings the steps back; an owner switch-back stored before the order
could be stored stands (and the same for the daily -2% order); the real start-up runs it; reset keeps it; the Den
row; /healthz, Den and Risk page.

Full local suite: 5,130 passed before review round 1, 5,136 after it, 5,139 after round 2, 5,146 after round 3,
5,141 after round 4 (the set-aside tests removed), 5,146 after round 5, 5,150 after round 6, 5,157 after round 7; mutation after round 7: 44 of 44.

## Deployment

PR damandamanaulakh-tech/MARS#265 squash-merged 12:02 IST 22 Dec 2026 on the owner's orders ("ship S10 part 1b
after S10 once all 12 checks pass"; 22 Dec: "do not wait for 3:30 or market off hours, proceed for pending"),
after all 12 CI checks passed on 3dca696 and with live health clean (save confirmed 12:01:25 IST, right after
the 12:00 exit check; write_error None, pending exports 0, no rotation running). Main = `c4ed90cf69b9e52e56734150d60cd34aeea93c94`.
Live 12:03:52 IST: `/healthz` `build_commit` = `c4ed90cf69b9e52e56734150d60cd34aeea93c94`, book save confirmed 12:03:24 IST, write_error None,
pending exports 0, `drawdown_deep_steps` false, `daily_kill_switch` false.

Runtime proof owed: the journal line `DRAWDOWN_DEEP_STEPS_HELD` from the start-up step and the Den row
"Drawdown -15/-20% Sell Steps On" reading 0 (owner login); and, only if the book ever falls 15% from its peak,
a `DRAWDOWN_LADDER` line that sells nothing beyond the -10% step.
