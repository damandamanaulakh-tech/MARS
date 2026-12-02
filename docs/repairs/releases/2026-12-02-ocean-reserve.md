# OWN-OCEAN-RES-01 - 5% of the book kept for Ocean's dip buys

Owner order, 2 December 2026, given with the deck request, verbatim: **"How
it reserve the fund for ocean bull extension correction n panic, its 0 now,
consider 5% of capital for this n spilt as mentioned in the app, infect do in
the app too"**.

Asked on an options card what the 5% should do, the owner picked **"Kept for
Ocean dips"** and added: **"25 lac yes, then out of 25 i feel we should not
put ca, because when panic happen app need fund for that only, when
correction happen it need for that only, i mean at one time only one thing
will happen and it can use full that time, but if u feel 2-3 things can
happen at same time like correction, panic, bull, then we can raise to 9% of
captial and 3% for each"**.

## Why one pool, not three

The app's market state is ONE value at a time - bull-extension, neutral,
correction or panic (`trading/risk_v2.DYNAMIC_CASH_RESERVE`, set from the
regime reading at every scan). Two states never hold together, so one pool
serves all of them and the 9% / 3%-each alternative is not needed.

## What existed

| Piece | Before |
|---|---|
| Market-state reserve | bull-extension 0%, neutral 0%, correction 20%, panic 40% of the book - held back from EVERY segment, Ocean included |
| Ocean's money | a 2% share of the DEPLOYABLE capital (so a panic's 40% reserve cut it to 1.2% of the book), 8 slots x Rs 1,68,750 = Rs 13.5 L |
| Cash kept for Ocean | none - the other segments could spend it all first |

## What changed

| Piece | Change |
|---|---|
| `Config.ocean_reserve_pct` | NEW, default **0.0** = no reserve, the old gate (tests, committed replays and studies read the default) |
| Start-up step | `web/state._migrate_ocean_reserve`, once, first boot with the database: stores `ocean_reserve_pct = 0.05` and `ocean_max_positions = 14`, reads both back, stores the marker `ocean_reserve_2026_12_02`, journals `OCEAN_RESERVE_SET`. Database down or not handing the values back: the order holds for this run only and is retried next boot. Afterwards the owner's Settings edits govern |
| Entry gate (`risk.can_open`) | **Other segments:** their own cost may not pass Total x (100% - market-state % - Ocean %), and they may not spend the cash the pool has not used. **Ocean:** bounded by the pool and cash (new refusal `ocean_reserve_full`), not by the market-state reserve |
| Ocean's ceiling (`category_budget.limit`) | the pool replaces the 2% share while the reserve is set; the Risk page row is marked as the reserve |
| Rotation (`engine._rotation_exits`) | the unspent pool is not spendable for other picks; Ocean's spendable is the pool. Same split as the gate, so no sale is made for cash the buy could not use |
| Ocean slots | 8 -> 14 (14 x Rs 1,68,750 = Rs 23.6 L; 15 would pass Rs 25 L) |
| Dashboard | Reserved tile adds "incl. Rs X kept for Ocean dips (pool Rs Y)"; Free to buy follows the gate |
| MARS Den | Ocean card states the reserve and how the other segments are held |
| Settings | `Ocean Reserve %` (0-50%, clamped on save) and `Ocean Max Positions` |

## Money impact, stated before shipping

- On Rs 5 Cr, Rs 25 L stays in cash for Ocean. In bull-extension and neutral
  markets the other segments can now deploy 95% of the book, not 100%.
- In a correction the others stop at 75% (100 - 20 - 5), in a panic at 55%;
  Ocean can still buy from its pool in both.
- Rotation may sell a near-target winner to fund a pick where before the
  pick was paid from the cash now held for Ocean (measured in the test: no
  reserve -> nothing sold, cash Rs 4.8 L left; 5% -> one sale, the same pick
  bought, cash Rs 28.5 L left).
- Ocean's own selection and rails (30% under the 200DMA, weekly RSI < 25,
  climax volume, survival; VIX knife, damage cluster, reclaim, danger veto)
  are unchanged, so the pool is spent only when those rare candidates appear.

## Tests

- `trading/tests/test_ocean_reserve_2026_12_02.py` (17): default 0 = old
  gate; typo clamp; pool replaces Ocean's share and a panic does not shrink
  it; no other segment may spend the pool; others get only what lies outside
  it; unspent pool cash is held even inside the deploy limit; Ocean uses the
  pool in a panic (and is refused without it); Ocean stops at the pool; Ocean
  spending does not eat others' room; reserve 0 = the old answers on three
  books; rotation counts the pool (mutation-checked: removing the rotation
  term makes it fail).
- `web/tests/test_ocean_reserve_web_2026_12_02.py` (8): stored once then the
  owner governs; touches only the two Ocean numbers; 14 slots use the pool
  and 8 did not; no database = untouched; database down = held for the run
  and retried; the boot runs the step; Reserved tile matches the gate;
  Settings rows.
- Full suite: see the PR.

## Limits

- Runtime proof: the first boot after the merge journals `OCEAN_RESERVE_SET`
  and the Dashboard's Reserved tile names the pool. Whether Ocean ever spends
  it depends on Ocean's rails; it has been rare by design.

## Deployed

- PR #244 squash-merged 2 Dec 2026 21:28 IST on the owner's "merge and ship"
  (main `5e86a52`, explicit commit message, no skip tag; outside market hours).
- `/healthz` read 21:30:13 IST: `build_commit` 5e86a52, memory rss 212 /
  peak 251 MiB (fresh process), book save confirmed 21:29:59 IST,
  `write_error` None, `intraday_buying` false (the 1 Dec owner order held
  across the restart), readiness all green.
- The first boot ran the one-time start-up step on a connected database. Its
  journal line `OCEAN_RESERVE_SET` and the Dashboard's Reserved tile
  ("kept for Ocean dips (pool ₹25,00,000)") need the owner's login to read;
  Settings should show Ocean Reserve % = 5 and Ocean Max Positions = 14.
