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

Each guard below is pinned by a test that fails without it (9 mutations, each caught).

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
