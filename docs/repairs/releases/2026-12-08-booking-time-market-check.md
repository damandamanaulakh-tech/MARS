# EXR-13 / R07 — nothing books after 15:30: market hours re-checked at every booking (row S13)

Owner, MARS Upgrade Table row S13 (goal R07, "Recheck market hours at every final fill"): "OK".
On 8 Dec: "start S13 next after S12" and "ship S13 after S12 once all 12 checks pass", with four
answers on the options cards:
- rotation cutoff before the close: **"No cutoff"**;
- a kill-switch sale cut by the close: **"Reset next day (Recommended)"**;
- **"Add 15:20 check (Recommended)"**;
- day limit orders: **"Expire at 15:25 (Recommended)"**.

## Fault

A read-only map (two readers and a completeness critic, every cited line checked) found:

- **The 15:30 minute counted as open.** The shared calendar has minute precision and reads the whole
  15:30 minute as open. That calendar is a sealed research input, so it is not changed. The same
  view was held by the engine's `_trading_allowed`, `market_gate.trading_blocked` and every job
  guard. The 15:30 exit check fires at 15:30:00 and passes. The live export shows a DABUR exit
  booked at 15:30:25 IST.
- **Bookings were not re-checked.** No booking re-checked the clock for non-intraday holdings:
  - `_open`, `_close` and `_exit_half` checked only the intraday deadline;
  - the scan checked the clock once, before quote fetches, the rotation, re-fetches, sizing and
    book-lock waits (minutes for a pass with many picks);
  - the exit loop read `marking_only` once, before the history load and re-scoring;
  - the kill switch, drawdown ladder, danger half exit, rotation, pyramid, limit fills, owner BUY
    and owner sale buttons checked once, if at all.
- **Day limit orders** could fill after their 15:25 validity, when the 15:25 expiry waited behind a
  running scan.
- **A fill waiting for the mode lock had no time limit.** It could stall its scheduler job for a whole
  rotation, and the next 30-minute check was then skipped.

## Change

**The session ends at 15:30:00 to the second.**
- `TradingEngine._trading_allowed` is `is_market_open` and `intraday_recovery.in_session`, the rule
  intraday recovery already used.
- `_market_state` reads "after_close" for the rest of the 15:30 minute.
- `market_gate.trading_blocked` matches, for the owner's buttons.
- `trading/calendars.py` is not touched.

**Every booking re-checks the clock itself** (`_booking_check`, on the engine's own clock after every
slow step):
- `_open` (non-intraday; intraday keeps its 15:25 deadline), before anything is written;
- `_close` and `_exit_half` (intraday keeps `intraday_market_closed`);
- the pyramid add, inside the book lock.

**On refusal** nothing is booked, and one `MARKET_CLOSED_AT_BOOKING` journal line is written per
holding, side and day. It records the side, the rule, when the decision was taken
(`decided_at`), when the booking was checked (`checked_at`), and "It waits for the next session
(09:15 IST)". The method raises `market_closed_at_booking`.

**How each caller treats it.** One predicate `_held_for_later` covers an old price,
a holding the owner sold, and the market closing:
- **exit loop:** the name is held and journaled; the pass finishes and saves. A rule still due is
  judged again at 09:15. A day's close under the stop is carried by S5.
- **kill switch:** stops; the rest stays held, and the new day resets it (owner).
- **drawdown ladder:** stops; the pending cut finishes in the next session.
- **danger half exit:** waits (`DANGER_EXIT_HALF_WAITING`, not marked acted on, so it is judged
  again).
- **rotation:** the group stops. The owner chose no cutoff before 15:30; a group cut by the close is
  logged.
- **scan:** no later pick is re-fetched, sized or booked (skip reason `market_closed_at_booking`). A
  loop-top check stops the loop as soon as the market closes. The pass is not recorded as a live
  scan. The next session's scan rescores.
- **limit orders:** the order stays open and is tried again.
- **owner BUY and Sell:** the button says markets are closed. Close all and Sector exit leave the
  rest open and journal it.

**Day limit orders.** A limit order placed today before 15:25 never fills after 15:25: it expires
(`OWNER_ORDER_EXPIRED`) even when the 15:25 expiry waited behind a scan.

**Bounded fill wait.** A limit fill waits at most 30 s for the mode lock. Otherwise the order stays
open with a note and is tried at the next check.

**15:20 exit check.** One more run of the in-session exit check at 15:20, before the 15:25 intraday
square-off; the 15:30 check can now only record. It is registered only when 15:20 is not already a
slot of the regular check.

Money impact:
- No sale or buy is booked after 15:30:00 IST. A rule due at the close is judged again at the next
  session's first check (a day's close under the stop by S5).
- A day limit order no longer fills after 15:25.
- One more exit check runs at 15:20.

No rule, level or size changes.

## Tests

`trading/tests/test_booking_time_market_check_2026_12_08.py`, on Tue 8 Dec 2026 with the engine
clock frozen and moved by hand, `SB_IGNORE_MARKET_HOURS` unset:
- the session boundary to the second (15:29:59, 15:30:00, 15:30:00.5, 15:30:25, 15:31, 09:14:59,
  09:15);
- "after_close" in the 15:30 minute; the switch off still allows;
- the booking guard on `_close` and `_exit_half` (nothing booked, one line across two tries, both
  times recorded);
- intraday keeps its own refusal;
- `_open` after the close books nothing; inside the session a sale still books;
- an exit pass whose re-scoring crosses 15:30 holds both due names, journals them and still saves;
- the day-validity rule and a day order never filling after 15:25;
- a fill waiting behind a scan gives up and stays open;
- the real start-up registers the 15:20 check.
