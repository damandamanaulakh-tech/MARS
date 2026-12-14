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
  - The stop then (`stop_at`) is the current stop walked back through every recorded change made after
    the close: danger tightening, owner levels, boot re-tag, split/bonus restatement. A stored stop of
    0 means check_exit's segment percentage from the entry of that time.
  - The changes are read from a small log of their own (`trade_evidence.stop_moves`). Every amendment
    now also writes its stop and entry there, about 150 bytes a row, 64 rows kept. The amendment tail
    itself is byte-capped at 8 KB, and one danger tightening with its full decision is about 5.5 KB,
    so a second one trims the first. For the part before a trade's log began (positions opened before
    this change), the amendment tail is read.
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
  - The flag is kept on the position's own record (`trade_evidence.stop_overdue`: date, close, both
    stops), so a long or trimmed journal never writes it twice and the screen reads it from there.
  - In session, a holding whose stored history lacks the judged session's bar (its morning top-up
    failed) gets its daily bars fetched from Upstox (`data.fetch_daily_network`):
    - at most `STOP_WATCH_FETCH_MAX = 10` names a pass;
    - names tried fewest times first;
    - each name at most `STOP_WATCH_FETCH_TRIES = 3` times a session;
    - fetched bars kept for the rest of the session.

    So a gap wider than one pass is worked through. A holding the rule cannot judge anyway is never
    fetched. Outside the session nothing is fetched.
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
  - The push reads the last 5,000 journal lines, not 300.
  - It also reads the push-worthy lines a save moved out of memory since the last push
    (`paper.JOURNAL_TRIM_HOOKS`, called by both journal trims). One exit pass over a ~200-holding
    book writes about 2.3 MB of journal against the 2 MiB kept in memory.
  - The cursor still decides what is new.
- **Measured record.** `STOP_OVERDUE` counts in the measured-Kelly record, a verdict on the trade like
  `STOP_LOSS`.
- **Trade-check page.** It reads `STOP_OVERDUE` as met when the recorded close is at or under the
  recorded level.
- **At-risk list (row X2).** It shows a flagged holding as due ("It closed at Rs X on D, at or under
  its stop (Rs S), and was not sold that day; the next in-session check sells it").
  - It reads the holding's own flag (not the journal line) only while `stop_watch.still_due` holds: the line is about
    the session the next in-session check judges (after 15:30 that is today's close, so an older line
    drops), the holding entered before that close, and the close is still at or under the current stop.
  - A flagged holding with no live price is named with what happens next.

Money impact: a holding whose last completed session closed at or under its stop is sold at the next
in-session check even if the price has recovered. Before, it stayed open until a live price was at or
under the stop again. No other rule, level or size changes. The 30-minute check's events (sales,
flags) now reach the phone every 30 minutes instead of at the next scheduled push.

## Tests

- `trading/tests/test_stop_overdue_2026_12_08.py` (36). Every test runs on a fixed date (Tue 8 Dec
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
- `web/tests/test_stop_overdue_card_2026_12_08.py` (9):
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
- **A store gap larger than 10 held names** is worked through 10 a pass, every 30 minutes, names
  never tried first. A name Upstox will not serve three times in a session is not judged that day.

## Review, round 2 (8 Dec 14:00 IST)

Full suite on the round-1 fixes: 4,625 passed, 0 failed. A fresh independent review (two lenses, two
skeptics per finding) upheld 3 findings and refuted 10. All 3 are fixed and pinned:

1. **The bounded fetch starved** (high). The same first 10 missing names were fetched every pass and
   never kept, so an 11th name under its stop was never judged. The accepted limit written in round 1
   ("fetched over the following passes") was false. Fixed: fetched bars are kept for the session,
   untried names come first, and each name is tried at most 3 times.
2. **Review fault 2 came back through the amendment tail's byte cap** (high). One real danger
   tightening is about 5.5 KB against the 8 KB tail, so a second one trimmed the first. The stop then
   became unknown, and a close under both stops was not sold. The round-1 test appended small rows and
   never met the cap. Fixed: the small `stop_moves` log, tested through `de.amendment` with real-sized
   rows.
3. **The 2 MiB journal cap, not the line window, decided what was pushed and shown** (medium).
   - A stop-loss sale written early in a long pass was moved out of memory before the push read it.
   - A flagged holding with no price lost its card line after one pass.

   Fixed: trimmed lines reach the push, and the card reads the holding's own flag.

Mutation runs after round 2: 31 guards removed one at a time.
- 30 fail a test (the rotation test was added for the one that first survived).
- The remaining one is equivalent: it walks the amendment rows the small log already covers a second
  time, which ends on the same stop.

## Deployment

PR #253 was squash-merged on 9 Dec 2026 at 15:41 IST, on the owner's "ship S5 after X8 once all 12
checks pass".
- Before the merge: all twelve CI checks were green on 8c3dd5b, the live book's last save was
  confirmed (15:37:03 IST, after the 15:35 marks), nothing was pending, the rotation was complete,
  and the market was closed.
- Main and deployed revision: 67672c74545f031bb1e7965f6804278ddd2d73e7.
- `/healthz` at 15:42:47 IST: `build_commit` 67672c7, book save confirmed 15:42:28 IST, `write_error`
  None, `db.book_doc` 11.57 MiB of 16.
- Runtime proof still owed: a `STOP_OVERDUE` line (and its sale at the next in-session check) on the
  live journal when a holding closes a session at or under its stop unsold.

