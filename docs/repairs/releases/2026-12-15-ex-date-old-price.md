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
1.5: 14.9% of share actions since 2021), or the end of an action's window with no price that showed
trading. Reproduced on the S20 code: 300 @ 880, target 1,056, 1:2 bonus → 450 @ 586.67, target 704;
the stale 905 → TAKE_PROFIT, and the booking guard let it through.

## Change

- **The reference for an action applied on the company's ratio.** `_ca_apply_one` stores the
  freshest price certainly on the old basis, read before the restatement moves the mark:
  - the session mark the check used; or
  - the holding's last mark (`corporate_actions.old_basis_mark`), when it traded later: a live
    quote received before 09:00 IST on the ex-date, or a stored close that traded before the ex-date
    and was received before it (the ex-date's 08:30 top-up can store back-adjusted bars).
- **A price still on the old basis is held.** `corporate_actions.unproven_old_price`: nearer the
  reference than the reference divided by the ratio (the same nearer-basis test as S20).
  `price_conflict` names it **unproven**, so the S20 machinery keeps it out:
  - out of the pass's quotes after each priced adjuster call, the X8 re-fetch and the rotation's
    fetch (no exit check, stop sweep, trail peak, danger tighten, mark, kill switch or drawdown point
    reads it); CORPORATE_ACTION_PRICE_HELD once a day, with its own wording;
  - out of the marks (`portfolio_marks.collect`);
  - refused at every booking (`quote_stale_corporate_action:unproven`), the owner's typed and live
    prices included; the owner sees "the price you sold at is still on the old share basis"
    (`split_old_price`), and Close all / Sector exit name it the same way.
- **Only ratios the hold can tell.** The line between the two bases (the square root of the ratio)
  must lie beyond the biggest real ex-date move: |ln ratio| ≥ 2 · ln 1.2 (`HOLD_RATIO_LOG`,
  **ASSUMED** from the S20 map: no real ex-date moved more than 20% beyond its ratio in 737 ex-dates;
  NSE bhavcopies for 170 ex-dates in 2025-26: at most 14%). Held: a 1:2 bonus (1.5) and larger, a
  consolidation to 0.69 or below. Not held: a 1:3 bonus (1.33) and smaller.
- **The hold lifts only on proof.** The first executable price on or after the ex-date on the new
  basis marks the action proven (`prove_new_basis`; CORPORATE_ACTION_NEW_BASIS_SEEN with the price,
  its source and the reference). There is no time limit: a halted name's stale price is still held
  the next morning, and lifting it at the end of a window would bring back the false TAKE_PROFIT.
- **An action that looks not carried out.** Two different prices on the old basis after the ex-date
  mean the name is trading on the old basis: CORPORATE_ACTION_SUSPECT once, and Positions says "looks
  not carried out; exits held, check by hand". The hold stands: using the price would book the
  restated quantity at the old price.
- **A real loss is never held.** For a split or bonus the old price is ratio times above the new
  basis; a falling price is nearer the new basis and is used at once.
- **The mark.** A mark seen from 09:00 IST on the ex-date is no longer divided blindly on apply (the
  pre-open match from ~09:08 already trades on the new basis, so dividing it read the holding at a
  quarter - the U4 remnant). For an action applied on the company's ratio, such a mark is kept on the
  new basis instead: divided when it is on the old basis, kept as it is when it already shows the
  action. The book never loses its mark (review: without one, every scan entry and the kill switch
  wait).
- **Positions** shows "applied on the company's ratio — waiting for a price on the new basis" while
  the hold stands, with its own tooltip.
- `web/scheduler.py`: the comment EXR-03 names ("the 09:15 pass is the FIRST exit pass") now says the
  first exit pass on the 30-minute interval is the 09:20 rotation's or the 09:30 one.

Actions S20 confirmed by price are not this rule: their old price is already refused on the day of
the restatement (`applied_today`).

## Money impact

- On an ex-date, a holding's exits wait until its first trade on the new basis (171 of 172 ex-dates
  in 2025-26 traded in the first minute; all 123 that pass the app's Rs 5 Cr liquidity gate did).
- No false TAKE_PROFIT, trailing or danger stop from yesterday's undivided price.
- A real fall is sold at the same pass as before.

## Review

An independent review (three readers, two skeptics per finding, a completeness check) on a frozen
copy upheld 15 findings and 4 from the completeness check. Among them:
- a stale price more than 3% from a stale reference (a missed afternoon) "proved" itself and sold;
- the 3% band held real prices for small ratios, and a 1:16 bonus was held although the record said
  it was not;
- a dropped mark left the holding with no mark, pausing every scan entry and the kill switch;
- a stored close received on the ex-date morning could become the "old" reference;
- the live-price Sell and Close all named the hold with the S20 message, the opposite of the truth;
- the hold lifted without a journal line;
- a test of the next morning ran no next-morning pass.

All are fixed and pinned by tests; the rule is now the nearer-basis test with a ratio threshold, not
a band.

## Known limits

- **What Upstox's live LTP shows before a name's first trade on an ex-date** cannot be observed from
  a session (it needs the login token). The rule does not depend on it: an old price is held whether
  or not it appears.
- **A holding with no old-basis price at all** (no session mark and no mark received before 09:00 on
  the ex-date) has no reference and is not held, as before.
- **Pyramid adds** (off by default) are buys and have no corporate-action guard.

## Deployment

PR #260 was squash-merged on 15 Dec 2026 at 19:29 IST, on the owner's "ship S21 after S20 once all 12
checks pass".
- Before the merge, at 19:29:13 IST: all twelve CI checks were green on 4678032; the live book's last
  save was confirmed at 17:35:03 IST, `write_error` None, pending exports 0; the day's rotation had
  finished 5 of 5 segments; the market was closed.
- Main and deployed revision: 78a69273aea60138105f9036f6a13126b1e290d5.
- `/healthz` at 19:31:12 IST: `build_commit` 78a6927, book save confirmed 19:31:02 IST, `write_error`
  None, pending exports 0.
- Runtime proof still owed: the next split or bonus on a held name applied on the company's ratio reads
  CORPORATE_ACTION_PRICE_HELD "unproven" until its first trade on the new basis, then
  CORPORATE_ACTION_NEW_BASIS_SEEN.
