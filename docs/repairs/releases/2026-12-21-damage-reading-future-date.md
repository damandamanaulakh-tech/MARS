# XR-046 — a market-damage reading dated in the future is not fresh (row S39)

Owner, MARS Upgrade Table row S39 ("A market-damage reading dated in the future counts as fresh"): "OK", and
21 Dec 2026: "ship S39 after S31 once all 12 checks pass".

## Fault

`trading/internals.is_fresh` trusted a stored damage reading for `MAX_AGE_DAYS` (5) from its date but had no
lower bound: a reading dated AFTER today has a negative age, which is below any limit, so it passed as fresh.
Reproduced on main: asof 2026-12-31 against today 2026-12-21 -> fresh True. Its consumers:
- Ocean's market rail R2 (`engines/ocean.crash_guard_market`) - a future-dated calm reading would let a dip buy
  through on a reading that cannot be today's;
- the register's FII-08/09 - it would print a future reading as the canonical store.
Only a corrupt or wrongly dated store can carry such a date (the engine writes the panel's newest bar date), so
this is a guard against bad data, not a fault seen live.

## Change

- `internals.freshness(reading, today)` returns `fresh`, `missing`, `stale` or `future`; `is_fresh` is
  `freshness(...) == "fresh"`. "Today" for the future check is the date passed in when a caller gives one;
  with none (every production caller), it is the later of the UTC date and the India date, so a real
  reading dated by an IST session is never refused in the hours the two dates differ (00:00-05:30 IST).
  The age check itself is unchanged.
- Ocean R2 refuses a future-dated reading with its own reason, `damage_reading_dated_in_future` (the decision
  record says "the reading is dated after today"); a missing or stale reading keeps
  `damage_reading_missing_or_stale`.
- The register falls back to its page-panel computation as for a stale reading, and its note says the stored
  reading is dated after today (with that date) and was not used.

## Money impact

Ocean can no longer buy on a damage reading dated after today; it treats it as unknown and blocks, as it does a
missing reading (rails are fail-safe). Nothing else reads this check.

## Known limits

- The valuation context's "damage q90" sentiment gauge (Den section 11 and the valuation market legs,
  display only) reads `damage_store["q90_cluster"]` with no date check, so a future-dated or stale
  reading still switches that gauge. Pre-existing and display only (no buy, sell or size reads it);
  not changed by this row.

The same missing lower bound exists in `trading/breadth.is_fresh` (the breadth gate's stored reading) and
`trading/options_chain.is_fresh`; they are outside this row and unchanged (noted for the owner).

## Review (22 Dec: with S30 and S46, a skeptic per lens, a critic)

Upheld and fixed: the docstring and this record said a passed date was also compared with the India
date; the code does that only when no date is passed (wording fixed; no production caller passes one).
Refuted: a short register panel that shows only "panel too small" for a future reading (the stored
reading is still not trusted, and both production panels are 320-340 bars); the Den's R2 rule text not
naming the future case (true as written). Upheld as pre-existing and outside this row (listed below): the
valuation context's sentiment gauge reads the damage store with no date check.

## Tests

- Whole-queue suite (22 Dec): the strategy-batch Ocean test froze its clock on 26 Nov while the shared
  Ocean fixture (`trading/tests/test_ocean_guard.py`) dated its price history by pandas' own clock, which
  the freeze does not control - so the damage reading was dated 22 Dec, after the frozen today, and this
  row correctly refused it. The fixture now dates its frames by `date.today()` (the clock a test's freeze
  controls; the same date without a freeze). No application code changed.

`trading/tests/test_damage_future_date_2026_12_21.py`: a reading dated after today is not fresh; every
freshness case (fresh, the 5-day edge, stale, future, unreadable, empty); no reading is missing; an India-dated
reading is not refused while the UTC date is a day behind; Ocean R2 refuses a future reading with its own
reason and the decision says why, while a calm reading of today passes and a stale one keeps its reason; the
register ignores a future reading, says so with the date, and keeps the stale wording.
All 11 fail on the code before this change. Mutation check: 7 of 7 guards caught.
