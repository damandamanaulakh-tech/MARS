# OWN-QUOTE-01 — a real-time price fills only within 60 seconds (row X8)

Owner, 7 Dec 2026, MARS Upgrade Table row X8 (goal R06, "Enforce quote freshness at execution"):
maximum age **"60 seconds"**; when no fresh price is available at a **sale**: **"Wait for next
check"**; a **buy** on an old price is skipped. Then: "ship X8 once all 12 checks pass".

## Fault

`quote_evidence.executable` accepted any positive quote tagged `upstox` with no age test (the age was
computed, never used for that source; exit evidence called it "advisory"). The Upstox LTP carries no
trade time, so the only age is the receipt age. Paths that could fill on an old real-time price:

- **Scan buys:** one quote batch for all picks, fetched before the gate pass (one `bid_ask` call per
  pick), the rotation (up to 40 rehearsals and its sales) and the earlier picks' bookings.
- **Exit loop:** the refresh's quotes, used after the history load, intraday bars, context, the
  danger and valuation passes and the re-scoring of every earlier holding (tens of seconds to minutes).
- **Kill switch and drawdown ladder:** the same quotes, after the whole loop.
- **Rotation sales:** the candidate quotes, used after up to 40 rehearsals.
- **Intraday square-off:** each name's quote, used after the save that follows each earlier close.
- **Owner SELL, close-all and sector exit:** the screen's price cache, which keeps quotes up to 120 s.
- **Resting limit orders:** quoted, then waiting for the mode lock with no time limit (a whole
  rotation), then booked at the pre-wait price.
- **Pyramid add** (off by default): the refresh's quotes after the loop.

The owner strategy batch already fetched each pick again before sizing.

## Change

- `quote_evidence.FILL_MAX_AGE_SECONDS = 60`; `fill_fresh(batch, ticker, now)`: executable (the
  existing rule, including the 1-minute candle's own validity) **and**, for a real-time `upstox` price,
  at most 60 s since receipt. A receipt stamped after `now` is not old. A plain mapping (legacy
  injected adapters without evidence) keeps its old contract. `executable` is unchanged, so screens,
  marks, the danger filter and the equity curve read exactly as before - only fills read the new rule.
- Engine helpers: `_refetch_quotes` (one batched call, merged into the batch in place, never raises),
  `_freshen_for_fill` (re-fetch the given names once if any is executable but older than 60 s),
  `_fresh_fill_price` (fresh as given, or one re-fetch and re-check, else None).
- **Buys.** The opening loop, on finding a pick's price older than 60 s, fetches all remaining picks
  again in ONE call. `_plan_entry` skips a buy whose price is still not fresh (`quote_older_than_60s`,
  evidence gate `quote_age`). `_open` refuses a real-time price older than 60 s at the booking itself
  (`quote_stale_before_booking`, gate `quote_age_final`); the scan, the owner BUY button and limit
  orders treat it as a skip (a limit order stays open with that note and is tried again next check).
  Rehearsals (dry runs) keep the scan's quote; the live loop re-fetches.
- **Sales.** `_close` / `_exit_half` refuse a real-time price older than 60 s
  (`quote_stale_before_exit`). Before every engine sale the price is made fresh first:
  - **exit loop:** one batched re-fetch of the book when a name's price is older than 60 s; no fresh
    price = held, `quote_older_than_60s_no_fresh_price`;
  - **kill switch:** the same re-fetch per name; no fresh price = the name stays open;
  - **drawdown ladder:** the book is re-fetched once, and only fresh names are eligible;
  - **danger half exit:** re-fetched; no fresh price = `DANGER_EXIT_HALF_WAITING`, and the name is NOT
    recorded as acted on today, so the next check retries it;
  - **rotation:** the group is re-fetched before it is sold; every member needs a fresh price or none
    sells, and the sale fills at the fresh price;
  - **square-off:** re-fetched; no fresh price = `waiting_quote` with `quote_older_than_60s`;
  - **early stop check (X2):** a refusal leaves that name to the full loop, which re-fetches; the
    other names in the check go on.

  Each caller catches a `quote_stale` refusal and holds that name; the pass goes on.
- **Owner sale buttons** (SELL, close-all, sector exit) read prices at most 30 s old
  (`state.marks(max_age=30)`, forcing a fresh fetch), so they are under 60 s at booking. A refusal
  says "price was more than 60 seconds old ... press SELL again" (SELL) or leaves the name open
  (close-all, sector exit). **A price the owner types is the owner's own and is not age-checked** (it
  is not a quote).
- **Pyramid add:** a fresh price or no add this pass.

Money impact (stated to the owner before building): fills use a price at most 60 s old. A buy whose
price cannot be refreshed is skipped. A sale whose price cannot be refreshed waits for the next
30-minute check - the existing behaviour when a quote is missing. No rule, level or size changes.

## Tests

- `trading/tests/test_fill_price_age_2026_12_08.py` (24) and
  `web/tests/test_owner_sale_price_age_2026_12_08.py` (4):
  - the rule itself;
  - each sale path: exit loop re-fetch and fill at the fresh price, no fresh price = held, a fresh
    price not re-fetched, the booking guard, a refusal in the loop holding one name while the pass
    goes on, the kill switch with and without a fresh price and with a price that aged after the
    loop, the early stop check going on after one refusal, the danger half exit filling on a fresh
    price or waiting and being retried, rotation selling at the fresh price or not at all, square-off
    re-priced or waiting;
  - each buy path: scan re-priced before sizing, skipped without a fresh price, not re-fetched when
    fresh, the booking guard, limit orders, the pyramid add;
  - the owner buttons: price at most 30 s old, refused at 90 s with the message, a typed price
    accepted, close-all leaving the old-priced name.
- Mutation runs: removing the age rule, either booking guard, the exit-loop re-fetch or its refusal
  handling, the kill-switch re-fetch, the scan's batched re-fetch, the limit-order and owner-route
  handling, the owner buttons' 30 s read, the square-off re-fetch, the early check's per-name
  handling, the danger re-fetch or its not-acted rule, the rotation group re-fetch and the pyramid
  re-fetch each fail at least one test.

## Review, 8 Dec 01:00 IST

Full suite on the first cut: 4,552 passed, 30 failed, 3 errors. The fixes:
- Every failure came from test stubs of the price cache that did not accept the new `max_age`
  argument (now `**_k`), and from fixtures that dated quotes weeks in the past without freezing the
  engine clock. The trade-check fixture now freezes the engine at its own date. Its stale-quote case
  ages the record after a fresh sale, since the engine no longer books on such a quote. The owner-path
  expiry test now receives its quote at the current time.
- An owner strategy batch already fetches each pick again before sizing. The opening loop's batched
  re-fetch is skipped while one is active (it was fetching twice), and the batch's own refusal is
  checked first at booking.

An independent review (two lenses, two skeptics per finding) found the following; each is fixed and
pinned by a test:
1. **Rotation could sell at a re-fetched price below the one its buy was rehearsed on** (high): the
   group now waits for the next check (`ROTATION_PRICE_FELL`) when a fresh price is lower. A higher
   one sells at the fresh price, and the evidence records both prices.
2. **A danger half exit was refused when the re-fetched price equalled the old one** (the old receipt
   stayed on the decision): the decision now always takes the fresh quote.
3. **A failed re-fetch was repeated for every later name of the pass** (one full-book call per name
   during a provider outage): a name a re-fetch could not freshen in the last 30 s is not fetched again.
4. **A partial re-fetch could overwrite a kept old price's evidence with 'unavailable'** (raised, then
   refuted by both skeptics for the router's actual output; kept as a safe tidy-up): only names that come
   back priced replace their quote and evidence together.
5. **Owner BUY refused at booking without a re-fetch, and the Scan page then said "Scan failed"**: the
   button fetches the price again once the book is free, before sizing. With no fresh price it says
   "the price was more than 60 seconds old ... tap BUY again".
6. **A pyramid add had no age check inside the book lock**: added.
7. **Close-all and sector exit called an age-refused name "no live quote"**: the message now says no
   live price at most 60 seconds old.

Accepted as the owner's rule, not changed:
- **A price that crosses 60 s between the pre-sale check and the booking** (a wait for the book lock
  behind a save) is refused, and the sale waits for the next check. Re-fetching there would need the
  rule re-run at the new price inside the booking.
- **A failed re-fetch in the exit loop skips that name's check this pass**, so its peak is not moved by
  the old price. It moves on the next check with a fresh one.
- **The drawdown ladder's eligible names are those with a fresh price**, as they already were those
  with an executable one. A name without one is passed over this check. (Raised as a finding and refuted
  by both skeptics.)
- **A buy whose price ages past 60 s after the pre-check** (the gap between the opening loop's re-fetch
  and the booking, or a resting limit order waiting for the book) is skipped at the booking guard
  without another re-fetch. That is the owner's rule for a buy; a limit order stays open and is tried
  again on the next check.

## Deployment

PR #252 was squash-merged on 8 Dec 2026 at 19:44 IST, on the owner's "ship X8 once all 12 checks
pass".
- Before the merge: all twelve CI checks were green on 44d164f, the live book's last save was
  confirmed (16:50 IST, after the evening jobs), nothing was pending, and the rotation was complete.
- Main and deployed revision: a4e2e06a6756c64fe2abf852834e27dcfc9eef43.
- `/healthz` at 19:45 IST: `build_commit` a4e2e06, book save confirmed 19:45:31 IST, `write_error`
  None, `entry_block_reason` None, `pending_exports` 0, `db.book_doc` 11.02 MiB of 16.
- Runtime proof still owed: a held line or a re-fetched fill carrying `quote_older_than_60s` or a fresh
  receipt on the live journal.

