# XR-056 + XR-057 — rows S40 + S41: Ocean's company-health check and danger veto

Owner on the MARS Upgrade Table: S40 "OK"; S41 "Block with label". On 16 Dec the owner asked for the
critical S rows within the weekly quota. Ocean holds a 5% pool (Rs 25 L) and up to 14 slots.

## Faults

- **S40 (XR-056).** `engines/ocean.survival_check` took debt, equity and free cash flow each from its
  own newest date, so one year's debt could be divided by another year's equity; and a missing number
  (NaN) failed none of its tests (`e <= 0`, `de >= 0.5`, `fcf <= 0` are all False for NaN), so the
  stock passed.
- **S41 (XR-057).** The danger veto on an Ocean dip candidate called `danger.evaluate_stock(df)` with no
  readings, so the sector-contagion and index-overlay tripwires (the two panel-fed ones) never ran for
  Ocean buys, although held stocks get them.

## Change

- S40: the newest year for which all three series exist is judged; no common year, or a missing
  number in that year, fails and is named.
- S41: `engine._ocean_picks` builds the readings with `danger.externals_for` over the scan's own
  history (the builder the held book uses) and passes each candidate's to `evaluate_stock`. A
  candidate whose readings cannot be built is blocked and named in `OCEAN_STOCK_BLOCKED` ("danger
  panels unavailable"), never assumed safe.

## Unchanged

Ocean's selection (30% under the 200DMA, weekly RSI, climax volume), the market rails, the reclaim
rail, the ticket and the slots.

## Expected effect

Fewer Ocean buys: a dip candidate now also needs the sector and index readings to be clean and
buildable, and fundamentals from one year with no missing number.

## Tests

`trading/tests/test_ocean_health_and_panels_2026_12_16.py` (9; 7 fail on the old code): a healthy
company passes; a missing number fails (debt, equity, cash flow); the same year is used both ways; no
common year fails; the newest common year is judged; a candidate without readings is blocked and
named; the panel-fed tripwires see the candidate's readings and a fire blocks the buy. Mutation: 7 of 7.
