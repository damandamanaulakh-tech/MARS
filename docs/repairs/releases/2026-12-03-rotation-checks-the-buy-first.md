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
  stands, then with each near-target holding sold in turn (highest progress
  first; credited at its live price less selling costs via
  `fees.prepare_exit`; the copy is valued at the same live prices). A holding
  is sold only when that lets one more pick open, or lets the picks buy at
  least one minimum ticket (Rs 1.5 L, `min_position_value`) more - the top-up a
  pick held small by cash or its segment share has always had. Nothing is sold
  when no sale changes the outcome, or when the rehearsal itself cannot run (a
  check that cannot run is not a check that passed).
- The owner's 2026-09-10 rule (b), "cash below 5% of the book", is kept and now
  gated: it frees a ticket only on a day a pick of today's scan passes the full
  rehearsal (journal `ROTATION_CASH_TRIGGER`, exit line `short_of: cash_floor`).
- Journal: `ROTATION_EXIT` keeps its fields and adds `enables` (the picks the
  sale let open), `refused_before` (why each could not open before) and
  `buys_more`; `ROTATION_STOOD_DOWN` lists each waiting pick's reason;
  `ROTATION_BUDGET_FULL` is kept for a full segment share.
- `risk.blocked_regardless_of_cash` removed (a control that cannot fire must not
  stay looking live - R-10 / F-009). The per-group cash-reservation recursion
  in `_rotation_exits` is gone: one rehearsal of the whole loop decides.
- The owner's trade check (`/trades?check=1`) says what a rehearsed sale let
  through; a sale made before 3 Dec says its buy was not rehearsed. Den row 05,
  the Dashboard rotation card and the Settings hint describe the new rule.
- No score, floor, stop, target, size or entry rule changes. Buys are booked
  exactly as before.

## Tests

`trading/tests/test_rotation_stands_down_2026_11_27.py` (rewritten; every
scenario of the 27 Nov file kept, driven through the real rotation with picks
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
gains a rehearsed-sale case.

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
