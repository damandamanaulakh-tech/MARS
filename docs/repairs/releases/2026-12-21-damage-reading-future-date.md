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
  `freshness(...) == "fresh"`. "Today" for the future check is the later of the given/UTC date and the India
  date, so a real reading dated by an IST session is never refused in the hours the two dates differ
  (00:00-05:30 IST). The age check itself is unchanged.
- Ocean R2 refuses a future-dated reading with its own reason, `damage_reading_dated_in_future` (the decision
  record says "the reading is dated after today"); a missing or stale reading keeps
  `damage_reading_missing_or_stale`.
- The register falls back to its page-panel computation as for a stale reading, and its note says the stored
  reading is dated after today (with that date) and was not used.

## Money impact

Ocean can no longer buy on a damage reading dated after today; it treats it as unknown and blocks, as it does a
missing reading (rails are fail-safe). Nothing else reads this check.

## Known limits

The same missing lower bound exists in `trading/breadth.is_fresh` (the breadth gate's stored reading) and
`trading/options_chain.is_fresh`; they are outside this row and unchanged (noted for the owner).

## Tests

`trading/tests/test_damage_future_date_2026_12_21.py`: a reading dated after today is not fresh; every
freshness case (fresh, the 5-day edge, stale, future, unreadable, empty); no reading is missing; an India-dated
reading is not refused while the UTC date is a day behind; Ocean R2 refuses a future reading with its own
reason and the decision says why, while a calm reading of today passes and a stale one keeps its reason; the
register ignores a future reading, says so with the date, and keeps the stale wording.
All 11 fail on the code before this change. Mutation check: 7 of 7 guards caught.
