# EXR-10 — rotation rehearses the buy before it sells (row S11)

Owner order, 2 Dec 2026 night (MARS Upgrade Table row S11, Priority Sequence
goal R15): "yes check the buy first, other simple rule could be, in todays pick
if there is anything to buy in only it should [sell]". The understanding the
owner approved: rotation sells a near-target winner only when today's scan has a
pick waiting and that replacement buy has passed every check (cash, ticket size,
sector, live price); otherwise nothing is sold.

## Fault

Rotation (owner order 2026-09-04) sells a holding at 90%+ of its target to fund
a fresh pick. On 27 Nov (XR-052, "only sell when the new buy can actually go
through") a read-only pre-check, `risk.blocked_regardless_of_cash`, was added.
A read-only map of the code (three readers and a completeness critic) and a
reproduction found that in production it could catch only the kill switch:

- **A — price:** it read `pick["close"]` / `pick["price"]`; real picks carry
  `last_close`, so every pick was priced at Rs 1 and the one-share and
  sector-capital tests were dead.
- **B — sale set:** it read `getattr(p, "owner_pick")`; owner picks are a TAG,
  so every holding (the owner's own included) counted as sold and a full
  sector always read as free.
- **C — ticket:** it judged the flat Rs 1.25 L ticket, not the slab/Kelly one.

Rotation's own cash arithmetic then counted each sale at its GROSS value
(before slippage and charges), sized on cost-basis equity while the buy uses
marked equity, and ignored the IFR/drawdown throttle, the Rs 1.5 L round-up and
the 10-position Intraday cap. Reproduced on the old code (c14d169): with a share
dearer than the cash the sale frees, another sector's holding sold for a full
sector, the owner's own holding counted as sold, and a sale whose net proceeds
fall short of the buy, the old code sold OLD.NS each time for a buy that could
not happen. The tests that pinned rotation passed only because they fed picks
with no price and books too small to buy anything.

## Change

- `TradingEngine._plan_entry` — the opening loop's sizing and checking code
  (quote, fill, slab/Kelly ticket, Ocean ticket, measured-Kelly cap, VIX
  multiplier, initial stop, `risk.can_open`, the throttle, the minimum value)
  moved UNCHANGED into one method. The loop calls it live; rotation calls it in
  a dry run on a copy of the book. One rule, so the two can never disagree.
- `TradingEngine._simulate_opens` — rehearses the loop in its own order (entry
  deadline, the intraday cap with the copy's count, `_plan_entry`, then the two
  booking checks `_open` makes: cost within cash, segment room at retained
  marks), booking each pick that would open into the copy. Nothing on the real
  book, picks or decision records changes (pinned).
- `TradingEngine._rotation_exits` — rehearses the picks first as the book
  stands, then with near-target holdings sold (highest progress first; each
  credited at its live price less selling costs via `fees.prepare_exit`, as
  `_close` credits it; the rest of the book stays at the scan's own marks,
  exactly what the opening loop sizes with). A holding is sold only when that
  lets one more pick open, or lets the picks buy at least one minimum ticket
  (Rs 1.5 L, `min_position_value`) more - the top-up a pick held small by cash
  or its segment share has always had. One sale at a time first; when no single
  sale is enough, the fewest holdings, in progress order, that TOGETHER let a
  pick buy are planned as one group (any member the others do not need is
  dropped), and if any member of a group can no longer be sold as rehearsed
  when selling starts, none of that group is sold. Nothing is sold when no sale
  changes the outcome, when every waiting pick is refused for a reason no sale
  can change (kill switch, no estimated edge, no usable quote, a bad stop, the
  entry deadline - then no holding quote is even fetched), or when the
  rehearsal itself cannot run (a check that cannot run is not a check that
  passed). A pick counts as short of money only by what cash or its share held
  back, not by the IFR/drawdown throttle, which no sale can lift.
- The owner's 2026-09-10 rule (b), "cash below 5% of the book", is kept and now
  gated: it frees a ticket only on a day a pick of today's scan passes the full
  rehearsal (journal `ROTATION_CASH_TRIGGER`, exit line `short_of: cash_floor`).
- Journal: `ROTATION_EXIT` keeps its fields and adds `enables` (the picks the
  sale let open), `refused_before` (why each could not open just before THIS
  sale), `buys_more` and `together_with` (the other sales of its group);
  `ROTATION_STOOD_DOWN` lists each waiting pick's reason;
  `ROTATION_BUDGET_FULL` is kept for a full segment share. The trade's own
  record carries the same fields, so the trade check words each kind of sale
  (a pick let open, a top-up, a group, the 5% cash rule).
- `risk.blocked_regardless_of_cash` removed (a control that cannot fire must not
  stay looking live - R-10 / F-009). The per-group cash-reservation recursion
  in `_rotation_exits` is gone: one rehearsal of the whole loop decides.
- The owner's trade check (`/trades?check=1`) says what a rehearsed sale let
  through; a sale made before 3 Dec says its buy was not rehearsed. Den row 05,
  the Dashboard rotation card and the Settings hint describe the new rule.
- No score, floor, stop, target, size or entry rule changes. Buys are booked
  exactly as before.

## Independent review (3 Dec), and what it changed

Four reviewers (equivalence, decision, purity, tests) and three skeptics per
finding read the first cut. The equivalence reviewer found no difference in
the opening loop. The decision reviewer's finding that the rehearsal valued the
book at fresher prices than the loop was upheld by all three skeptics
(reproduced: a holding sold for a buy the loop then refused on
`reserve_breached`). The other findings were reproduced by their reviewers;
their skeptic pass was cut short by the account's usage limit, so each was
re-checked by hand and fixed:
1. book valued at the scan's marks, not the rotation's fresher quotes;
2. sales planned as a group when no single sale is enough (a fully deployed
   book with the Ocean pool held back sold nothing and journaled that no sale
   would help);
3. `refused_before` is the reason just before that sale, not before any sale;
4. a pick no sale can help costs no holding quote and no false
   `ROTATION_HELD_NO_QUOTE` line;
5. the throttle no longer reads as a cash shortfall;
6. the trade check words a 5%-rule sale truthfully (it said "let today's picks
   buy more" when it bought nothing more);
7. four older tests that had stopped testing their subject were repaired (an
   Ocean-full test whose picks had no price, the shared-cash test at Rs 31 L,
   the expired-batch guard, a moved source pin).

## Second independent review (3 Dec), and what it changed

Three more reviewers (planner, consistency, records) read the fixes above, with
three skeptics per finding; the account's weekly usage limit stopped most of
the skeptic pass, so each finding was re-checked by hand on 7 Dec:
1. a later planned sale could knock out a pick an earlier sale was planned for
   (upheld 3/3) - a step is now accepted only if every pick already planned
   to open still opens, so each sale's record names a buy that happens;
2. trimming a group dropped the holdings nearest their target first (upheld
   3/3) - members are now dropped from the lowest progress up;
3. planning re-ran the whole rehearsal for every holding on every step - one
   sweep of single sales now continues instead of restarting, and one
   rotation may run at most 40 rehearsals (`ROTATION_MAX_REHEARSALS`); if it
   hits that limit it journals `ROTATION_PLAN_CAPPED` and sells only what was
   already planned;
4. every check is made for a whole group before its first sale, so a group is
   never half sold;
5. `short_of` now says what the sale freed (`cash`, `sector`, `intraday_slot`,
   `category_share`, `top_up`, `cash_floor`), and a 5%-rule sale records the
   buying it adds;
6. wording: a top-up names the total and the pick that grew most;
   `ROTATION_HELD_NO_QUOTE` counts picks held below their ticket too.
Not changed: adding `intraday_rebuy_after_stop` to the "no sale can help" list
(refuted 3/3: it cannot reach the rotation).

## Third independent review (7 Dec), and what it changed

Three reviewers and three skeptics per finding read the second-review fixes;
seven findings were upheld 3/3, all caused by the new rehearsal limit, and all
fixed with a test that fails on the version before:
1. reaching the limit while a group was being trimmed sold the whole untrimmed
   group (a holding the buy did not need was sold) - a group the limit stopped
   trimming is no longer sold;
2. a long fruitless pass could use up the budget so the owner's 5% cash rule
   (b) never ran - rule (b) now has its own budget;
3. a capped rotation also wrote ROTATION_STOOD_DOWN ("no sale would help") -
   only ROTATION_PLAN_CAPPED is written now;
4. a limit reached inside rule (b) was not journaled - it is, with
   `cash_floor_rule_capped`;
5. ROTATION_HELD_NO_QUOTE now counts every pick held below its ticket when
   those shortfalls together are what let the rotation run.
One finding was refuted 3/3 (a group member in another sector recording
`sector`); the record is made exact anyway (`sector_freed`), with a test.

## Fourth independent review (7 Dec), and what it changed

One reviewer and three skeptics read the third-review fixes (head cfc358a). Two
findings, both about the journal; no sale changes:
1. when the search reached the limit and the 5% cash rule then planned sales
   with its own allowance, `ROTATION_PLAN_CAPPED` listed those sales as
   "already planned" and said "no further holding was considered" (upheld 3/3).
   The line now names who planned what (`planned_before_limit`,
   `planned_by_cash_floor_rule`), counts both allowances (`rehearsals` =
   `rehearsals_search` + `rehearsals_cash_floor_rule`), and says the 5% rule
   ran (`cash_floor_rule_ran`);
2. the 5% rule can reach its limit only after the search did (it runs only when
   the search planned nothing, and rehearses at most one sale per holding the
   search already tried), so the wording "limit reached for the cash-floor
   rule" alone could never appear, and the test for it could not tell the two
   apart. The dead wording is gone; the test now checks the line's own fields,
   and a new test shows the same book sells the same two holdings at the
   production limit with no limit line at all.
Three assertions fail on cfc358a and pass now.

## Tests

`trading/tests/test_rotation_stands_down_2026_11_27.py` (rewritten; every
scenario of the 27 Nov file kept except "ceiling reached" - the ceiling itself
was removed the same day, row Z14 - driven through the real rotation with picks
shaped as `scan()` builds them on a Rs 5 Cr book): a sale is made when it lets
the pick open and the line names it; nothing is sold when the pick opens
without a sale; a kill-switch day and a pick with no estimated edge sell
nothing and say why; a share dearer than the cash freed (defect A), another
sector's holding for a full sector, the owner's own holding (defect B) and a
sale short after its costs sell nothing; a same-sector sale that frees the slot
is made; a rehearsal that cannot run sells nothing (flipped from 27 Nov's "a
read failure never stops a rotation"); the rehearsal changes nothing on the
real book or pick; the 5% cash rule frees a ticket only when a pick passes; the
old pre-check is gone. On the old code 10 of these 14 fail; the four that sell
for nothing fail by selling OLD.NS.

Fixtures corrected, each with a dated comment (never loosened): picks now carry
`last_close` (and the scan's own history where the ticket depends on it); books
are Rs 5 Cr with a holding of the owner's own, because on the old Rs 11,000 to
Rs 3.5 lakh books no buy could open and the old code sold anyway; two Ocean
tests size the Ocean holding so its share is genuinely full at MARKED equity
(the measure `can_open` uses); a test that pinned the removed reservation
estimate now checks `enables` / `refused_before`; two measured-Kelly pins follow
the cap into `_plan_entry` (one call site now, stricter than two); the scan
order pin reads `self._plan_entry(`. `web/tests/test_trade_check_2026_12_01.py`
gains a rehearsed-sale case and a test that reads the records the real
rotation writes for each kind of sale.

Added after the first review, each failing on the first cut except two that
pin new behaviour (the group check and the Intraday cap on the copy), proven
instead by a mutation that removes it, and the "pick let open" case of the
records test, which the first cut already worded correctly: the book at the scan's
marks; two sales made together; a group not started when one member cannot be
sold; the reason just before each sale; no holding quote for a pick no sale
can help; a throttled pick is not short of money; the Intraday cap counted on
the rehearsal's copy; the engine-written records read true on the trade check.
Added after the second review, all failing on the version before it: a later
sale never drops an earlier sale's pick; a group keeps the holdings nearest
their target; planning stops at the rehearsal limit and says so; each sale
says what it freed.

## Limits

- Not rehearsed, because they depend on the moment of booking: a strategy
  batch's own per-pick quote re-fetch (the scan's quote stands in), the intraday
  bars still being current, and a delayed (tokenless) quote expiring between the
  rehearsal and the booking. The live loop still checks all three.
- The Rs 1.5 L top-up threshold is the app's own minimum trade
  (`min_position_value`), not a measured number.
- With the Ocean pool (5%) held as cash, the 5% cash rule can rarely fire; that
  is the owner's open row R17, not changed here.
- Still no check afterwards that a sale's cash went to the pick it was rehearsed
  for (Den row 05 says so); the journal names the pick.
- Older than this change, not altered: a pass that fails after a rotation sale
  is re-run and can sell again; a rotated-out name can be bought back the same
  day; a rotation sale counts in the measured-Kelly record as a strategy exit.

## Deployment

PR #247 squash-merged 7 Dec 2026 19:45 IST on the owner's "merge S11 this evening once checks
pass", after all twelve CI checks were green on 4cebb86. Main and deployed revision
c0097403c66bb090e50138fc1a8ebd5feeb87823. `/healthz` at 19:46 IST: `build_commit` c009740,
book save confirmed 19:46:37 IST, `write_error` None, `pending_exports` 0. Runtime proof still
owed: the first live rotation that wants to sell, with its reason on `/trades?check=1`.
