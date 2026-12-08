# OWN-STOP-02 — a day's close under the stop sells at the next check (row S5)

Owner, 2 Dec 2026, MARS Upgrade Table row S5 (overdue-stop watchdog): "Sell at the next pass." Owner,
8 Dec 2026, on what "under its stop" means: **"day's close only"**. Same day: "start S5 next after X8"
and "ship S5 after X8 once all 12 checks pass".

## Fault

The stop is checked on live prices at each 30-minute check. A holding can close a day under its stop
between two checks - or on a day a check was held for want of a price - and open above it the next
day, and then the stop never fires. The owner's trades show it: KALYANKJIL (stop 684.14) closed under
its stop on 17-19 Nov and was sold on 20 Nov; JUSTDIAL opened under its stop on 26 Oct and was sold
on 27 Oct. Nothing flagged a holding sitting under its stop with no sale.

## Change

`trading/stop_watch.py` (new; display-free, reads only the stored daily history and the position):

- **The day judged** is the last trading session before today (IST), `judged_session`. Only a bar dated
  exactly that session counts (`session_close`): a bar dated today (maybe still forming) never counts,
  and a store running a day behind never makes an older close decide.
- **The level** is the lower of two stops: the one in force at that close and the one in force now.
  - The stop then (`stop_at`) is the current stop walked back through every recorded amendment made
    after the close: danger tightening, owner levels, boot re-tag, split/bonus restatement. A stored
    stop of 0 means check_exit's segment percentage from the entry of that time.
  - Taking the lower of the two means: a stop raised after the close (the danger layer, earlier in the
    same pass) still sells a close that was under the old stop. A stop the owner lowered since does not
    sell. Across a split the comparison can only miss a sale, never invent one, whether the stored
    close is split-adjusted or not.
- **Not judged** when the record cannot tell what the stop was at that close: amendments trimmed from
  the position's tail where a trimmed one may be after the close, or a split applied after the close
  with no restatement on record.
- **The holding was in the book at that close** (`entered_at`): the later of its entry date and the time
  its entry was recorded. An owner import with a back-dated entry date is not judged on a close before
  it was booked.
- Intraday holdings (squared off the same day) and buy-and-hold (exits off) are left out.
- `trading/exits.py` is a sealed research input and is not touched.

Engine (`refresh`):

- **Before the exit loop**, after the danger and valuation passes, `_stop_overdue_flags` judges every
  holding, priced or not, and writes one `STOP_OVERDUE` journal line per holding per closing day.
  - The once-per-day mark is kept on the position's own record (`trade_evidence.stop_overdue`), so a
    long or trimmed journal never writes it twice.
  - In session, a holding whose stored history lacks the judged session's bar (its morning top-up
    failed) gets its daily bars fetched once from Upstox (`data.fetch_daily_network`), at most
    `STOP_WATCH_FETCH_MAX = 10` names a pass. Outside the session nothing is fetched.
  - The stale-data branch (no live quote for any name) writes the flags too.
- **In the loop**, when no other rule fires, a flagged holding is sold with reason `STOP_OVERDUE`:
  - the sale uses the fresh price (row X8), even if the price has recovered above the stop since -
    that is the owner's rule;
  - the decision records a `stop_close` gate (the close against the level, with both stops in the
    reason);
  - with markets closed the sale waits for the first in-session check, recorded as
    `EXIT_DUE_MARKET_CLOSED` as for every rule. Without a fresh price it waits for the next check.

Elsewhere:

- **Phone.** The 30-minute check now pushes its events, as the scans and the 15:35 pass already did.
  The push reads the last 5,000 journal lines, not 300: one exit pass over a ~200-holding book writes
  about 400 lines. The cursor still decides what is new.
- **Measured record.** `STOP_OVERDUE` counts in the measured-Kelly record, a verdict on the trade like
  `STOP_LOSS`.
- **Trade-check page.** It reads `STOP_OVERDUE` as met when the recorded close is at or under the
  recorded level.
- **At-risk list (row X2).** It shows a flagged holding as due ("It closed at Rs X on D, at or under
  its stop (Rs S), and was not sold that day; the next in-session check sells it").
  - It reads the latest `STOP_OVERDUE` line only while `stop_watch.still_due` holds: the line is about
    the session the next in-session check judges (after 15:30 that is today's close, so an older line
    drops), the holding entered before that close, and the close is still at or under the current stop.
  - A flagged holding with no live price is named with what happens next.

Money impact: a holding whose last completed session closed at or under its stop is sold at the next
in-session check even if the price has recovered. Before, it stayed open until a live price was at or
under the stop again. No other rule, level or size changes. The 30-minute check's events (sales,
flags) now reach the phone every 30 minutes instead of at the next scheduled push.

## Tests

- `trading/tests/test_stop_overdue_2026_12_08.py` (29). Every test runs on a fixed date (Tue 8 Dec
  2026, 10:00 IST) with the engine clock frozen.
  - The session judged: weekends, holidays, after 15:30, the next check's session.
  - The rule:
    - under, at and above the stop;
    - today's bar never counts;
    - a store a day behind is not judged;
    - a stop raised after the close still sells a close under the old stop, and a close between the
      two stops does not sell;
    - a stop the owner lowered;
    - split and consolidation, adjusted and unadjusted closes;
    - a split with no record;
    - a trimmed amendment tail;
    - a holding entered after the close, including an owner import with a back-dated entry date;
    - intraday and buy-and-hold;
    - the segment percentage;
    - broken history;
    - `still_due`.
  - The real exit pass:
    - sells `STOP_OVERDUE` on a recovered price with the `stop_close` gate and one journal line;
    - no close under the stop, no sale;
    - markets closed: one line across two passes and 900 filler lines, and nothing fetched;
    - flagged with no price for that name, and in a full quote outage;
    - a store a day behind fetches the missing session once and does not sell on Friday's close;
    - a fetched close under the stop sells;
    - a failed fetch judges nothing;
    - the fetch is bounded per pass;
    - no fetch outside the session;
    - a danger tightening before the check does not erase the sale.
- `web/tests/test_stop_overdue_card_2026_12_08.py` (6):
  - the card lists a flagged holding as due;
  - an older day's line is not shown;
  - a stop lowered under the close ends the flag;
  - a flagged holding without a price is named;
  - a line written early in a 450-line pass reaches the phone;
  - the 30-minute check pushes.
- Mutation runs: each of 19 guards removed one at a time fails a test:
  - stop_watch: session bar only, amendment walk, the lower of the two stops (both sides), trimmed
    tail, split without record, booking time, entry gate, the card's session and current-stop checks;
  - engine: the fetch fallback, its bound, no fetch outside the session, the per-position mark, the
    outage flags, the pre-loop pass;
  - display and phone: the session push, the push window, the no-price card.

## Review, 8 Dec 11:00 IST

Full suite on the first cut (with X2 and X8 below it): 4,607 passed, 0 failed. An independent review
(two lenses, two skeptics per finding, 24 agents) upheld 11 findings, none refuted. They group into
four faults; all are fixed above and pinned by the tests:

1. **The newest stored bar decided, whatever its date** (high, found twice).
   - A store one session behind sold on Thursday's close on Monday although Friday closed above the
     stop.
   - A late top-up made a close under the stop never count.
   - The card hid such a line while the engine sold.

   Fixed: only the judged session's own bar counts, with a bounded fetch when it is missing.
2. **Any stop move after the close erased the sale** (high, found twice).
   - The danger layer's tightening runs earlier in the same pass and wrote a newer "stop set" time, so
     a close under both stops did not sell.
   - A split restatement did the same.

   Fixed: the level is the lower of the stop then (walked back through the amendments) and now.
3. **An owner import with a back-dated entry date** was judged on a close before it was booked (high,
   one skeptic of two). Fixed: the booking time on the record bounds the entry.
4. **The flag did not reliably reach the owner** (medium, four findings):
   - a holding with no price was never flagged;
   - the 30-minute check never pushed;
   - the push read only the last 300 lines;
   - the card kept promising a sale after a stop was lowered, a split, or once a newer close decided;
   - the journal de-duplication looked back only 400 lines (low, found twice).

   Fixed as above.

Also fixed: the first cut's engine test built its bars from the real date and failed on Sundays and
Mondays (medium).

Accepted, stated:

- **A split after an under-stop close can miss that sale.** When the stored close is not split-adjusted,
  it is compared with the restated (lower) stop and does not sell. The next close is judged on the new
  basis. This is the safe direction: a wrong sale is never made.
- **A store gap larger than 10 held names in one pass** is fetched over the following passes (10 a
  pass, every 30 minutes).
