# NEW-25 + NEW-06 — time limits on the scan's price fetch and the morning top-up (row S30)

Owner, MARS Upgrade Table row S30, 21 Dec 2026: "ship S30 after S40 and S41 once all 12 checks
pass", and on the limits card: "10 min scan, 25 min top-up (Recommended)".

## Fault

- **NEW-25 (scan).** `data.fetch_daily` capped how MANY names one call fetches over the network
  (`MAX_NETWORK_FALLBACK = 120`) but not how LONG. Names are fetched one at a time; Upstox's
  30-second timeout applies to each wait, and Yahoo then gets every name Upstox did not serve in one
  call. On a network that accepts and then stalls, one scan pass could wait about an hour (120 x
  30 s, then Yahoo), holding the mode lock: the 30-minute exit check waited 60 s and stood down.
- **NEW-06 (top-up).** The morning top-up (`scheduler._daily_universe_topup`, ~1,000-1,400 names)
  had no time limit. When the app slept through 08:30 it runs first inside the 09:20 job, before the
  scans, so on a bad network the day's buying started as late as the top-up took. (Exits were not
  held by it: the top-up takes the rotation lock, not the mode lock the exit check needs - review 1
  corrected an earlier draft of this record that said otherwise.)

## Change

Scan (`trading/data.py`, `trading/engine.py`):
- `data.network_time_limit(seconds)` sets a deadline for the network part of every `fetch_daily`
  made by the SAME thread inside the block (nested blocks keep the sooner deadline; other threads,
  such as page fetches, are never limited).
- Under a deadline the Upstox loop checks it before each name, and Yahoo is asked in small batches
  (one pool's worth, 4 names) with the deadline checked before each batch. A dead network can
  therefore overrun the limit by one request's timeout, not by a whole download.
- Names not reached are left out of that fetch and listed in `LAST_FETCH_STATS`
  (`not_fetched_time`, `time_limited`). Names served by the store are never cut.
- `engine.scan` fetches the scanned list under `SCAN_FETCH_LIMIT_S = 600` (the owner's 10 minutes)
  and writes one `SCAN_FETCH_TIME_LIMIT` journal line for a pass that hit it: mode, count, and the
  first 30 names with "and N more". It is written where the fetch happens, so the 5-minute Intraday
  pass that reuses its kept daily panel does not repeat it. `SCAN_COVERAGE_SHORT` says the names
  were not reached within the limit instead of "had no usable history".
- No caller sets a deadline anywhere else, so backtests, studies, page fetches, the exit pass and
  the Friday pull fetch exactly as before (tested: one Yahoo call, every name tried).

Top-up (`trading/history_store.py`, `web/scheduler.py`):
- `_daily_universe_topup` passes `time_budget_s = DAILY_TOPUP_LIMIT_S = 1500` (25 minutes) to
  `top_up_history`, which already stopped cleanly between names.
- `top_up_history` now also returns `remaining_tickers`: the names a bounded run did not reach.
- Order: held names first, those the last run's limit left out at their head; then the 191 study-panel
  names the breadth gate reads; then the other names it left out (kept in the `data_refresh` settings
  doc under `daily_topup_carry`, filtered to the current list); then the rest. A held name cut one
  morning goes first the next; any other cut name comes right after the held names and the panel.
- The 30-minute exit check (`_session_refresh`): when no rotation holds the mode lock, the holder is a
  single scan (the 5-minute Intraday pass refetching its daily panel, an owner Refresh), so the exit
  check now waits up to `SESSION_EXIT_SCAN_WAIT_S = 810` s for it and then runs: the 10-minute fetch
  limit + up to 30 s for the request running at the limit + 30 s for the benchmark + the 90 s
  intraday-bar budget + a minute of scoring (review 2; 660 s was shorter than that pass). Before, it
  gave up after 60 s and lost the whole slot (next check 30 minutes later). It stands down after 60 s
  only while a ROTATION holds the mode lock (`_ROTATION_HOLDS_MODE`, set by `_run_category_rotation`
  for as long as it holds it): that rotation runs the exit pass itself before its next category. The
  holder is looked at again every 5 s while waiting (review 2: a resume or the 14:30 catch-up holds
  the rotation lock while it prepares, without the mode lock, and may then stand down - reading the
  rotation lock once lost the slot).
- A run that stops counts as the day's top-up: the ledger is written and 09:20 does not start a
  second 25 minutes. The journal line `DATA_REFRESH_DAILY` says it STOPPED at the 25-minute limit,
  with the count and the first 30 names. An unreadable carry only loses the order; the run goes on.

## Money impact

- No buy, sell, size or exit rule changes. On a bad network the price fetch of a scan pass now stops
  at about 10 minutes with the names it could read, instead of waiting up to an hour. For the
  Momentum pass that is the whole network wait; the Intraday, Short, Swing and Positional passes also
  look up news per scored stock (review 3: Intraday weights the catalyst 10%; see Known limits), which
  this row does not bound. A stock left out of one pass is simply not considered for a buy in that pass.
- With the app asleep at 08:30, the 09:20 job's top-up now stops at 25 minutes, so the day's scans
  (and buys) start at most about 25 minutes late instead of as late as a bad network made them.
- On a full morning the top-up takes about 25 minutes (the 14 Oct keep-alive reading: ~25 minutes
  for ~1,300 names), so some names may be left a day older on some mornings; the next morning the held
  ones among them go first and the rest come right after the held names and the panel (a name cut two
  mornings running is two days older). The scan keeps using a stored history up to 5 days old
  (`STORE_MAX_AGE_DAYS`), so those names are still scanned, on older bars.

## Known limits

- The 810 s exit wait covers the 5-minute Intraday pass's price fetch, benchmark, intraday bars and
  scoring, but not the news call each scored name makes (Intraday gives the catalyst a 10% weight, Short,
  Swing and Positional more). On a network where Yahoo stalls while Upstox answers, a pass can hold the
  scan lock longer than 810 s; the exit check then stands down for that slot with its warning, and the
  next check runs 30 minutes later. Bounding the news call is its own change.

- The limit covers the scanned list's price fetch. The one benchmark fetch after it (one name, its
  own 30-second timeout) and other network calls inside a pass are not bounded by this row: the
  per-stock news fetch inside scoring (Short, Swing and Positional give the catalyst a weight, so one
  Yahoo news call per scored stock, 30-second timeout, no cache - on a stalled network that alone can
  hold a pass far longer than 10 minutes), the PIB policy feed (feedparser opens the URL with no
  timeout; cached 15 minutes once it returns), the flows read, and the quote fallback. Bounding them
  is its own row (review 1).
- The deadline cannot stop a request already in progress; the overrun is one request (Upstox
  30-second timeout per wait, Yahoo one 4-name batch).
- The order of a cut is deterministic: held names first, then the scan list's own order (held,
  then alphabetical). The scan's network names are those the store lacks or holds over 5 days old,
  so with the daily top-up working they are few.

## Review 1 (21 Dec)

Two reviewers (scan fetch, top-up), a skeptic each and a critic. Upheld and fixed: a held name the
top-up's limit cut went back to its alphabetical place and was cut again every morning. Refuted: the
'not reached within the limit' label for names whose Yahoo step the deadline cut (accurate), and the
news-fetch wait (it predates this row; the wording above now says so plainly). The critic's points,
each checked in the code and fixed: the exit check gave up after 60 s behind a single bounded scan
(now waits up to 660 s when no rotation runs); the study panel now goes before the carry; and this
record's first draft said the top-up held exits back, which it does not (it delayed buying).

## Review 2 (22 Dec)

Three reviewers (S30, S39, S46 together), a skeptic each and a critic. Upheld and fixed on S30, each
with a test that fails on the code before it: the exit wait (660 s) was shorter than the 5-minute
Intraday pass that reaches the fetch limit (now 810 s, built from the pass's own limits); the wait was
chosen by reading the rotation lock once, so a resume or catch-up that was only preparing cost the
slot (now decided by who holds the MODE lock, looked at again while waiting); the top-up line said a
cut name "goes first" next time - only a held one does, the rest come after the held names and the
study panel - and (critic) that their prices are "a day older", which is false for a name cut twice
or just added. Refuted: the 5-minute pass's journal line saying "the next pass fetches them" (the
pass keeps its cut list for 30 minutes on purpose - refetching every 5 minutes on a bad network would
hold the lock longer); the line now says so exactly anyway.

## Review 3 (22 Dec)

Four reviewers over the 22 Dec fixes (S25, S30, S31, S46), a skeptic each and a critic. Upheld on S30 and
fixed: the owner's strategy batch holds the mode lock for all its passes and runs the exit pass before each,
but did not set the rotation flag, so the exit check waited 810 s behind it and then logged a false "stops
NOT checked" (the batch now sets `_ROTATION_HOLDS_MODE` while it holds the lock, cleared in its finally);
the 810 s note now says the per-name news call is NOT bounded (Intraday weights the catalyst 10%), see
Known limits; the top-up STOPPED line now says held names among the cut go first and the rest come after
the held names and the panel. The critic found nothing further.

## Tests

- `trading/tests/test_scan_fetch_limit_2026_12_21.py`: no deadline = the old fetch; the Upstox loop
  stops at the deadline and lists the names left; Yahoo batches under a deadline; stored names are
  never cut; nesting and restore; another thread is never limited; the scan fetches its list under
  600 s and the benchmark outside it; the journal names the names left out (30 + count); no line
  when nothing was cut; the 5-minute pass writes one line, not one per reuse.
- `web/tests/test_daily_topup_limit_2026_12_21.py`: the 1,500 s limit is passed; held, then carry,
  then the rest; a stopped run names who it left, carries them and counts as done; a fetch-cap stop
  is not called a time limit; an older summary shape still works; an unreadable carry never stops
  the run; 09:20 does not start a second 25 minutes after a stopped 08:30; `top_up_history` lists
  the names it did not reach; (review 1) a held name cut one morning goes first the next; a stop with
  no failures is still journaled; the study panel goes before the carry.
- `web/tests/test_exit_wait_for_a_scan_2026_12_21.py`: the wait covers the longest single scan (810 s
  built from its parts); a slow single scan is waited for and the exit pass then runs; a holder past
  that wait still stands down and says so; behind a rotation holding the mode lock the short wait
  still applies; (review 2) a rotation that is only preparing does not cost the slot; a rotation that
  takes the lock mid-wait ends the wait; the rotation says when it holds the mode lock, and the flag
  is cleared when a pass crashes. The existing "never blocks behind a rotation" tests now set the
  rotation's mode-lock flag, the state they name.
- `web/tests/test_strategy_batch_2026_11_26.py` (review 3): the batch says it holds the mode lock while it
  runs, clears the flag after a crash, and never sets it when another scan holds the lock.
- Mutation check: 39 of 39 guards caught.

## Deployment

PR damandamanaulakh-tech/MARS#270 squash-merged 03:53 IST 23 Dec 2026 on the owner's order ("ship S30 after
S40 and S41 once all 12 checks pass"; 22 Dec: "One at a time"), after three independent review rounds, all
12 CI checks passed on 03fbfcd, the full local suite passed (5,288) and with live health clean (market
closed, no job running; last book save 03:00 IST, write_error None, pending exports 0). Main = `774ea59203b3305084b17ba179385760cbfe4b6c`.
Live 03:55 IST 23 Dec: `/healthz` `build_commit` = `774ea59203b3305084b17ba179385760cbfe4b6c`, book save confirmed 03:55:11 IST by the new
process, write_error None, pending exports 0.

Runtime proof owed: on a bad-network day, a `SCAN_FETCH_TIME_LIMIT` journal line naming the names a pass
left out, or a `DATA_REFRESH_DAILY` line saying the top-up STOPPED at the 25-minute limit. On a normal day
neither limit is reached and nothing new is journaled.
