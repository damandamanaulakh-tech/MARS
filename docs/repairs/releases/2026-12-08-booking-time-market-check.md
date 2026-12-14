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
- the pyramid add, inside the book lock (through `_booking_check` since the review of 9 Dec).

**On refusal** nothing is booked, and one `MARKET_CLOSED_AT_BOOKING` journal line is written per
holding, side and day. It records the side, the rule, when the decision was taken
(`decided_at`), when the booking was checked (`checked_at`), and "It waits for the next session
(09:15 IST)". The method raises `market_closed_at_booking`.

**How each caller treats it.** One predicate `_held_for_later` covers an old price,
a holding the owner sold, and the market closing:
- **exit loop:** the name is held and journaled; the pass finishes and saves. A rule still due is
  judged again at the next session's first check (the 09:20 rotation or 09:30). A day's close under the stop is carried by S5.
- **kill switch:** stops at the market's close (its own branch, also for an intraday holding's
  refusal); the rest stays held, and the new day resets it (owner). An old price or an expired
  1-minute candle holds that name and goes on (review of 9 Dec).
- **drawdown ladder:** the same: stops at the close, the pending cut finishes in the next session;
  an old price or expired candle holds that name and goes on.
- **danger half exit:** waits (`DANGER_EXIT_HALF_WAITING`, not marked acted on, so it is judged
  again).
- **rotation:** the group stops. The owner chose no cutoff before 15:30. A group cut part-way
  journals `ROTATION_GROUP_CUT` (which members sold, which did not, the pick); a sale whose funded
  buy is then refused journals `ROTATION_BUY_NOT_MADE`, and the sold trade's record carries
  `buy_opened` for the trade check page (review of 9 Dec).
- **scan:** no later pick is re-fetched, sized or booked (skip reason `market_closed_at_booking`). A
  loop-top check stops the loop as soon as the market closes. The pass is not recorded as a live
  scan. The next session's scan rescores.
- **limit orders:** the order stays open and is tried again.
- **owner BUY and Sell:** the button says markets are closed; the refusal is saved, and a refused
  BUY's decision is journaled. An intraday holding's own after-close refusal reads the same.
  Close all and Sector exit leave the rest open and journal it.

**Day limit orders** (owner "Expire at 15:25"; rule tightened by the review of 9 Dec). An order is
valid until the first 15:25 IST on a trading day at or after it was placed; one placed at or after
15:25, or on a closed day (an evening or weekend "for the next session"), belongs to the next
trading day. No limit order fills at or after 15:25 (one placed later waits for the next session).
A fill after the validity ended expires the order (`OWNER_ORDER_EXPIRED`) even when the 15:25 job
waited behind a scan or never ran; the 15:25 job expires only orders past their validity.

**Bounded fill wait.** A limit fill waits at most 30 s for the mode lock. Otherwise the order stays
open with a note and is tried at the next check.

**15:20 exit check.** One more run of the in-session exit check at 15:20; the 15:30 check can now
only record. It is registered only when 15:20 is not already a slot of the regular check. It holds
the mode lock, so the 15:25 square-off job waits for it: the exit check itself squares off due
intraday holdings once 15:25 passes, at the top of whichever holding it is on and at its end; a
busy 15:25 job logs "deferred" (review of 9 Dec).

Money impact:
- No sale or buy is booked after 15:30:00 IST. A rule due at the close is judged again at the next
  session's first check (a day's close under the stop by S5).
- No limit order fills at or after 15:25; a day order never fills after its day's 15:25.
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

Review of 9 Dec (below) added: the 15:25 sweep inside a long exit check (in its loop and at its
end); the pyramid add at the close; the kill switch stopping at the close and holding an expired
candle; the drawdown cut holding a refused name; a rotation group cut and a funded buy refused
after the sale (directly and through the scan); a rotation sale refused by an intraday holding's
own close; the full day-validity table (a missed 15:25 job, an evening order, a 15:27 order, a
Saturday order, an order before the Christmas holiday); no fill after 15:25; the 15:25 job
expiring only orders past validity.

`web/tests/test_owner_booking_after_close_2026_12_08.py`: a Sell, a Close all and an owner BUY
reaching their booking after the close (each saved; the BUY's decision journaled); the page's own
check ends the session at 15:30:00; an intraday holding's Sell refused at the close shows the
market-closed notice. Each fails on the code before its fix.

## Review, 9 Dec

An independent review (four lenses: coverage of every booking path, consequences of a refusal, test
quality, S35; two skeptics per finding; a completeness critic). 8 findings on S13 were upheld; all
are fixed above:

1. **(money)** A day order placed on an earlier day, a weekend or after 15:25 escaped the 15:25 expiry
   and could fill on a later day (the old rule matched only same-day orders; a 15:25 job missed by a
   restart left a morning order open into the next session).
2. **(money)** The 15:20 check holds the mode lock for its whole run; the 15:25 square-off takes it
   with no wait, so a long check pushed the square-off past 15:25 - past 15:30 meant held overnight.
3. **(record)** A rotation sale's line said the funded buy opens even when the close (or another
   refusal) then cut in; a group could be cut part-way with no line naming it. One skeptic called
   this older than S13 (from S11) and decided by the owner ("No cutoff"); the sale stays allowed and
   only the record is corrected.
4. **(record)** The pyramid add wrote an unnamed once-a-day line, not the promised named one.
5. **(tests)** No test drove the kill switch, drawdown ladder, rotation, pyramid or limit fill across
   the close.
6. An intraday holding's own after-close refusal aborted the danger pass and rotation and gave the
   owner "not sold: intraday_market_closed".
7. The kill switch and drawdown ladder still listed held reasons by hand; an expired 1-minute candle
   aborted the whole pass.
8. An owner BUY or Sell refused at the close was not saved, and the BUY's decision was not journaled.

Mutation runs: 15 of these guards removed one at a time; each fails a test.

The review's remaining findings, re-verified after a usage limit stopped their skeptics (all upheld),
are fixed too:
- **The owner BUY's tag and levels** are written in one step with the buy under the book lock (an
  owner Sell landing in the gap gave a 500 with the buy unsaved).
- **A limit fill refused by the close** is recorded under the market-hours gate
  (`market_session_final`), not a missing-data gate. Since no limit order fills after 15:25, this
  path is now reached only in a race.
- **The trade check page** reads a sale's time to the second: a sale at 15:30:25 (the DABUR case) is
  noted as outside 09:15-15:30.
- **The owner's manual** (APP_BRIEF) names the 15:20 check and says a rule due at 15:30 waits for the
  next session's first check (09:20-09:30); this record said 09:15, and no check runs at 09:15.
- **Tests:** the 15:20 registration test sets the interval itself and covers intervals where 15:20 is
  already a slot (5, 10, 20: no extra job) and where it is not (7, 15, 30); the scan-crossing test
  keeps the scan's own start "open" so the live-stamp guard is what it tests, and checks that no pick
  is planned and no booking line written after the close (the loop-top check); the once-a-day line
  returns on the next day; a sale at 15:30:25 is noted and one at 15:30:00 is not. Five more
  mutations, each caught. The scan test's docstring no longer claims the boot catch-up rescores a
  cut pass (it reads the rotation report, not the live stamp).

## Review of the fixes, 9 Dec (round 3)

A review of this round's fixes (four lenses including cross-cutting regressions; two skeptics per
finding) upheld seven more S13 findings; all are fixed, each pinned by a test that fails without
its fix (7 mutations, each caught):

1. **The 15:25 fill cutoff read the real clock even in tests** - every suite run between 15:25 IST
   and midnight failed about eight limit-order tests (the CI checks would have gone red every
   evening). It now obeys the test-only `SB_IGNORE_MARKET_HOURS` switch, like `is_market_open` and
   `in_session`; day validity does not, and production never sets the switch.
2. **The in-pass and end-of-pass square-off sweeps also fired for a holding already due when the pass
   began** (handled or found unpriced by the recovery at the top), re-saving and re-fetching. They now
   fire only for a deadline that passes during the pass.
3. **Rotation records:** every kind of rotation sale now records whether its buy opened - a sale for
   a pick it let open, the cash-floor ticket and the top-up of today's picks - and the trade check
   prints "the buy was then not made" for each. `ROTATION_GROUP_CUT` no longer claims the buy cannot
   open in the same pass (the opening loop still decides on the cash the book has; a
   `ROTATION_BUY_NOT_MADE` line follows if it does not).
4. **An intraday holding's Sell refused at the close left no journal line** (its own refusal comes
   before the booking check). The held decision is journaled.
5. **An order whose 15:25 expiry was missed read "open" all next session.** The next order check
   expires it (never waiting for a running pass; that pass's own fills expire it otherwise).
6. **The day-window checks ran before the fill waited for the book**, so a fill could book a moment
   after 15:25. They run again inside the book lock, right before the booking.


## Final check for anything missed, 9 Dec (corrected 14 Dec)

A final reader looked for findings the three rounds had missed; a review of those fixes (14 Dec)
corrected two of them. As shipped, each is pinned by a test that fails without it (9 mutations,
each caught):

1. **Money: a rotation pass running past 15:25 squared off intraday holdings only at its start and
   end.** A scan holds the mode lock, so the 15:25 square-off job waits for it; on a long pass an
   intraday holding stayed open past its deadline, and past 15:30 overnight if the pass ended after
   the close. The scan now watches the deadline throughout: after the history fetch, at every name
   of the scoring loop (scoring ~1,200 names is the slowest part of a composite pass - the first
   cut missed it), at every pick of the gate loop, after the gate pass, at every booking, and through
   the scan-matrix build after booking. The watch is a clock read; once a deadline that lay ahead
   when the pass began has passed, it squares off once (the scan's last line still squares off too).
2. **Corrected: `intraday_market_closed` is raised only outside the session**, not "past 15:25" as
   the first cut said. It means the market has closed for every holding, so the kill switch and the
   drawdown ladder treat it as the close: journal it and stop (the first cut let them go on to the
   next name, a change that described a case that cannot happen; it is undone). The real path meets
   it only when 15:30:00 passes between a holding's price check and its booking.
3. **The order ticket said "valid for the day" / "expires at 15:25".** It now states the rule: valid
   until 15:25 of its trading day; an order placed after 15:25, or on a closed day, lasts until the
   next trading day's 15:25. The same words are in the `OWNER_ORDER_PLACED` journal line and in the
   owner's manual (docs/APP_BRIEF.md). The resting-orders table showed the placement time in UTC,
   which under this rule could make a live order look expired (15:40 IST read as 10:10): it now shows
   the placement in IST and a "Valid until" column (the moment the order ends, IST). A test pins the
   wording, the IST times and the journal line.

## Deployment

PR #255 was squash-merged on 14 Dec 2026 at 18:22 IST, on the owner's "ship S13 after S12 once all
12 checks pass".
- Before the merge: all twelve CI checks were green on 2128c3b, the live book's last save was
  confirmed (16:51 IST; the market closed, nothing pending), and the rotation was complete.
- Main and deployed revision: 1f5099fc66c6a484eace4b10f35ef9e3bcafe37b.
- `/healthz` at 18:24:31 IST: `build_commit` 1f5099f, book save confirmed 18:24:12 IST, `write_error`
  None, pending exports 0.
- Runtime proof still owed: a `MARKET_CLOSED_AT_BOOKING` line when a pass crosses 15:30, and no buy
  or sale booked after 15:30:00 on the live journal.
