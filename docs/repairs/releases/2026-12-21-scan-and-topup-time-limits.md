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
  had no time limit. When the app slept through 08:30 it runs first inside the 09:20 job under the
  rotation lock, and the 30-minute exit check counts a held rotation lock as covered, so exits
  waited as long as the top-up took.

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
- Order: held names first, then the names the last run's limit left out (kept in the
  `data_refresh` settings doc under `daily_topup_carry`, filtered to the current list), then the
  rest. A name cut one morning goes first the next.
- A run that stops counts as the day's top-up: the ledger is written and 09:20 does not start a
  second 25 minutes. The journal line `DATA_REFRESH_DAILY` says it STOPPED at the 25-minute limit,
  with the count and the first 30 names. An unreadable carry only loses the order; the run goes on.

## Money impact

- No buy, sell, size or exit rule changes. On a bad network a scan pass now finishes within about
  10 minutes with the names it could read, and the exit check runs instead of waiting up to an
  hour. A stock left out of one pass is simply not considered for a buy in that pass.
- On a full morning the top-up takes about 25 minutes (the 14 Oct keep-alive reading: ~25 minutes
  for ~1,300 names), so some names may be left a day older on some mornings; they go first the next
  morning. The scan keeps using a stored history up to 5 days old (`STORE_MAX_AGE_DAYS`), so those
  names are still scanned, on bars one session older.

## Known limits

- The limit covers the scanned list's price fetch. The one benchmark fetch after it (one name, its
  own 30-second timeout) and other network calls inside a pass are not bounded by this row: the
  per-stock news fetch and the PIB policy feed inside scoring, the flows read, and the quote
  fallback. They are separate calls with their own timeouts except the PIB feed, which has none
  (feedparser opens the URL with no timeout; cached 15 minutes once it returns).
- The deadline cannot stop a request already in progress; the overrun is one request (Upstox
  30-second timeout per wait, Yahoo one 4-name batch).
- The order of a cut is deterministic: held names first, then the scan list's own order (held,
  then alphabetical). The scan's network names are those the store lacks or holds over 5 days old,
  so with the daily top-up working they are few.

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
  the names it did not reach.
