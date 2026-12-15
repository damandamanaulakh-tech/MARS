# EXR-03 — on an ex-date, a price older than the restatement never meets the restated levels (row S21)

Owner, MARS Upgrade Table row S21 ("Ex-date morning: first exit pass can read yesterday's undivided
price"): "OK". The owner's S7 answer applies: adjust with the company's own ratio before any price
is checked on the ex-date. 15 Dec 2026: "start S21 next after S20"; "ship S21 after S20 once all 12
checks pass".

## Fault

On an ex-date the holding is restated from 09:15, but the first quote an exit reads can still be
yesterday's undivided last trade: Upstox's live LTP carries no trade time, and a name that has not
traded yet (or is halted) shows its last trade. Against the restated levels that old price reads
about ratio times too high:
- a false TAKE_PROFIT on a split or bonus (+50% on a 1:2 bonus, +100% on a 1:1);
- a trailing peak raised to the old price, so the first real price later sells as TRAILING_STOP;
- a danger-layer stop tightened from the old price, then a STOP_LOSS;
- an inflated mark and drawdown peak.

Row S20 closed this for every action the price can tell: the action is applied only when a price
shows it, so an old price never meets restated levels. It stays open where S20 applies the
company's ratio without a price (S7): a ratio too small for the price to tell (a 1:2 bonus, ratio
1.5: 14.9% of share actions since 2021), a reference two or more sessions old, or a holding with no
reference at all (every holding on the day S20 deploys). Reproduced on the S20 code: 300 @ 880,
target 1,056, 1:2 bonus → 450 @ 586.67, target 704; the stale 905 → TAKE_PROFIT, and the booking
guard let it through.

## Change

- **The reference for an action applied on the company's ratio.** `_ca_apply_one` stores the
  freshest price certainly on the old basis: the session mark the check used, or the holding's last
  mark received before 09:00 IST on the ex-date (`corporate_actions.old_basis_mark`), whichever is
  newer. It is read before the restatement moves the mark.
- **A price still at that level is the old price.** `corporate_actions.unproven_old_price`: within 3%
  of the reference (`PRICE_BAND_LOG` = ln 1.03, **ASSUMED** from the measured gap between a session's
  last trade and its official close: 400 name-days, max 1.87%). `price_conflict` names it
  **unproven**, so the S20 machinery keeps it out:
  - out of the pass's quotes after each priced adjuster call, the X8 re-fetch and the rotation's
    fetch (no exit check, stop sweep, trail peak, danger tighten, mark, kill switch or drawdown point
    reads it); CORPORATE_ACTION_PRICE_HELD once a day, with its own wording;
  - out of the marks (`portfolio_marks.collect`);
  - refused at every booking (`quote_stale_corporate_action:unproven`), the owner's typed prices
    included; the owner sees "the price you sold at is from before it" (`split_old_price`).
- **The hold lifts only on proof.** The first executable price on or after the ex-date that is not
  the old price marks the action proven (`prove_new_basis`, `proven_at` on the record). There is no
  time limit: a halted name's stale price is still held the next morning, and lifting it at the end
  of a window would bring back the false TAKE_PROFIT.
- **A real loss is never held.** For a split or bonus the old price is ratio times above the new
  basis; a falling price is far from the old one and is used at once. A ratio whose new basis falls
  inside the 3% band itself (a bonus of 1:16 or smaller) cannot be told and is never held.
- **A mark seen 09:00-09:15 on the ex-date is no longer divided on apply.** The pre-open match
  (~09:08) already trades on the new basis, so dividing it read the holding at a quarter (the U4
  remnant). It is dropped until the next quote; a mark from before 09:00 is still divided.
- **Positions** shows "applied on the company's ratio — waiting for a price on the new basis; the old
  price is not used" while the hold stands.

Actions S20 confirmed by price are not this rule: their old price is already refused on the day of
the restatement (`applied_today`).

## Money impact

- On an ex-date, a holding's exits wait until its first trade on the new basis (171 of 172 ex-dates
  in 2025-26 traded in the first minute; all 123 that pass the app's Rs 5 Cr liquidity gate did).
- No false TAKE_PROFIT, trailing or danger stop from yesterday's undivided price.
- A real fall is sold at the same pass as before.

## Known limits

- **What Upstox's live LTP shows before a name's first trade on an ex-date** cannot be observed from
  a session (it needs the login token). The rule does not depend on it: an old price is held whether
  or not it appears.
- **A holding with no old-basis price at all** (no session mark and no mark received before 09:00 on
  the ex-date) has no reference and is not held, as before.
- **Pyramid adds** (off by default) are buys and have no corporate-action guard.
