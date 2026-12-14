# CA-02 — the trade audit counts only corporate actions effective by the audit day (row S36)

Owner, MARS Upgrade Table row S36 (goal R10, "prevent future corporate actions in owner
corrections"): "OK". The owner's S7 answer applies: only the company's announced action, effective on
or before the audit day. 14 Dec 2026: "start S36 next after S35".

## Fault

The owner's trade audit (`/trades?audit=1` and its Correct buttons, `web/trade_audit.py`) took every
split or bonus whose ex-date came after a fill, with no upper date (`ca_after`: ex-date > fill day).
NSE publishes announced future ex-dates, and the audit's corporate-action rows include NSE's live
per-symbol answer, so an action announced for a later day was used as if it had happened:

1. **An open holding was restated early.** `audit_position` restated quantity × ratio and entry ÷
   ratio, and the Correct button applied it through `corporate_actions.apply_to_position` (no date
   guard; the audit route is its second caller, outside the ex-date adjuster's five-session window).
   The entry halved while the market price was still pre-split.
2. **Every fill before it, open or closed, was read against scaled candles.** `audit_side` multiplies
   the day's candles by every later action's factor, because Upstox back-adjusts its history for them.
   Upstox adjusts only for actions that have happened, so a future action doubled the "real" price. A
   right fill then read OUT_OF_RANGE, and a correction would rewrite it at that price and move cash.
   The table row named only the first; reading the code found the second.

## Change

`web/trade_audit.py`:

- **`audit_day(now)`** = the audit's IST day and, before 09:15 IST, that same day as the day whose
  actions still wait for the open. It uses the ex-date adjuster's own rule
  (`corporate_actions.OPEN_IST`): on its ex-date an action is in the price from the open, not before.
- **`effective_actions(ca, asof)`** splits the rows into effective (ex-date on or before the audit
  day, and not today before 09:15) and announced. `audit_trade` and `audit_position` keep only the
  effective ones for everything: the candle factor, the restatement, the rights note and the ratio
  hints. `audit_all` takes one audit day for every row and reports it (`ca_asof`).
- **Announced actions are shown, never applied.** An open row lists them (`ca_announced`), and the
  audit page prints "announced, not effective yet - not applied by this audit; the ex-date adjuster
  restates the holding on its ex-date". A closed trade cannot be touched by a later action, so it lists
  none.
- **The Correct button refuses a restatement whose action is not effective at the moment of the tap**
  (`not_yet_effective`): "corporate action not effective yet (...) - nothing changed". Nothing moves:
  quantity, entry, cash and journal stay as they were.
- **A cached audit result is reused only on the same audit day and the same side of 09:15**
  (`run_audit`'s cache key carries `audit_day()`), so a result read the evening before an ex-date is
  not served the next morning.

Money impact: only the owner's audit taps change. The engine's ex-date adjuster, the scan and every
exit are untouched.

## Tests

Each guard below is pinned by a test that fails without it (9 mutations at the first cut; 29 after the two review rounds, each caught).

`web/tests/test_trade_audit_future_actions_2026_12_14.py`:

- The audit day is the IST day; the ex-date before 09:15 holds the action back; 00:30 IST reads as
  the IST day, not the UTC one.
- An open holding audited the day before the ex-date, and on the ex-date before 09:15: not restated,
  candles not scaled, no cash, the split listed as announced.
- From 09:15 on the ex-date, and the day after: restated once (200 at 160.08).
- An effective split plus a later announced bonus: only the split restates (ratio 2, not 4).
- A closed trade sold before the ex-date and audited the evening before it: both fills read OK on
  unscaled candles, nothing flagged, no cash.
- The Correct button: a restatement applied at a moment before its ex-date is refused and changes
  nothing; after it, it restates once and records the action; a repeat is refused.
- One audit day for every row; a cached result is reused on the same day and recomputed on the next.
- The audit page lists the announced action and no restatement.

## Review, 14 Dec

An independent review (three readers, two skeptics per finding, a completeness critic) upheld five
findings and the critic added four; all are fixed, each pinned by a test that fails without it (22
mutations, each caught):

1. **Money: the 09:15 cut-over guessed when Upstox adjusts its candles.** Nothing measures whether
   Upstox back-adjusts the evening before an ex-date, at the open or later. A candle series read at
   09:10 and reused at 09:16 (the candle cache is 30 minutes) was scaled x2: a right fill read wrong,
   and a Correct tap would rewrite it at double the price or restate a holding at twice its cost.
   Guessing early instead credits cash and lets the adjuster split the holding again. **Now no fill of
   a name is corrected from the session before its ex-date to the session after** (`unsettled_dates`:
   trading sessions on the shared calendar, holidays skipped). The row is shown with the reason; the
   ex-date adjuster handles the ex-date, as it always has. The tap re-checks it.
2. **The "announced" note promised the adjuster would restate every action.** A rights issue is never
   applied, and a consolidation that leaves less than one share is not applied by the adjuster either.
   Announced rights are listed apart ("never applied automatically"), a sub-share consolidation is
   named as one ("settle by hand"), and the note says the adjuster acts from 09:15 on the ex-date if
   the app runs within 5 sessions of it.
3. **A Correct tap could book a holding of 0 shares** (a consolidation on a tiny holding; the adjuster
   refuses it). The row is shown and never corrected.
4. **An audit restatement never queued the stock's history re-fetch** (the adjuster's own re-fetch
   skips a key already recorded): the stored series stayed half raw, half adjusted, which the exit pass
   reads as a -50% crash. The tap now queues the re-fetch, and a restart still owes it (the journal's
   TRADE_PRICE_CORRECTED line of an open restatement counts like CORPORATE_ACTION_APPLIED).
5. **A holding the old fault already restated before its ex-date** was hidden by the fix and offered a
   wrong correction. It is now flagged ("restated before its ex-date by an earlier audit tap") and
   never corrected by the audit; it needs a hand fix.
6. **A page read on one audit day and tapped on another** (or across 09:15) applied rows the owner
   never saw. The Correct forms carry the page's audit day; a tap on a different one changes nothing
   ("the audit changed since you opened it").
7. The "one audit day for every row" claim now has its own test, and the "Correct all N flagged" count
   leaves out the rows held back.

Rejected by the skeptics, not changed: the acceptance wording for closed trades (it means "an action
after the fill that has not happened"), and test-quality notes that did not reproduce.

## Review of the fixes, 14 Dec

A review of those fixes (three readers, two skeptics per finding, a completeness critic) upheld three
findings and the critic added two; all are fixed (29 mutations, each caught):

1. **Money: the edge hold skipped an action the book had already absorbed** - the normal case on an
   ex-date, when the 09:20 adjuster has restated the holding (qty x2, entry / 2, key recorded) while
   Upstox may still serve the unadjusted candle. A Correct tap could then rewrite the entry to the raw
   price on the doubled quantity (about the whole position's value), and a closed trade sold on the
   ex-date carried the same gap. The edge watch now counts every split, bonus or consolidation after the
   entry, applied ones included, for open holdings and closed trades, and the tap re-checks it.
2. **An early-restated holding was held only until its ex-date.** A key an owner audit tap recorded
   before its ex-date is now read from the journal's TRADE_PRICE_CORRECTED lines
   (`audit_restated_early`) and stays held after the ex-date. Only the journal still in the book is
   read; older lines live in the archive. A key dated today is the adjuster's own work from 09:15 and is
   not called an early tap (it is held for the edge instead).
3. **The summary said cash would change "if every flagged row were corrected"** while held rows are
   left out of that figure; it now says "correctable" and gives the held count.
4. **A sub-share consolidation row showed two contradicting lines** ("the same restatement the 09:20
   adjuster applies", then "the adjuster does not apply it"). The restatement line now names a
   consolidation as one, and for a sub-share one says neither the audit nor the adjuster applies it.
5. Tests now pin that each Correct form carries the page's audit day, and that a tap from a page read
   on the same audit day corrects.

## Deployment

PR #257 was squash-merged on 14 Dec 2026 at 23:29 IST, on the owner's "ship S36 after S35 once all
12 checks pass".
- Before the merge: all twelve CI checks were green on d61391c, the live book's last save was
  confirmed (the market closed, nothing pending), and the rotation was complete.
- Main and deployed revision: f1457d94de31566072a7d2f4d31e591cb036f13d.
- `/healthz` at 23:30:56 IST: `build_commit` f1457d9, book save confirmed 23:30:45 IST, `write_error`
  None, pending exports 0.
- Runtime proof still owed: the owner's next trade audit lists an action announced for a later day as
  announced, and a Correct tap near an ex-date reads a refusal and changes nothing.
