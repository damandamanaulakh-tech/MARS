# NEW-28, NEW-29 — sector lists say when they stop refreshing; the Kite script never shows a token (rows D37, S47)

Owner, MARS Upgrade Table rows D37 and S47: "OK" on both, and 23 Dec 2026: "Keep shipping the pending approved".

## Row D37 (NEW-28): the sector-membership lists

### What the row asked

"NSE now redirects some addresses; the sector-membership refresh that tells the danger layer which stocks are
peers does not follow redirects, so it may be failing quietly and keeping an old list." Approved change: one
probe of archives.nseindia.com; if it redirects, follow redirects there (and in `online_resources.py`), and
show "refresh failed since <date>" on the data page when it fails.

### The probe (23 Dec 2026, 08:33 IST, from the session host, through the app's own `sector_identity.refresh`)

- `archives.nseindia.com/content/indices/...` answers **HTTP 200 with no redirect** for all 14 lists it serves.
  The four display feeds in `trading/online_resources.py` (two NSE, SEBI, the Federal Reserve) also answer
  200 with no redirect. **So redirects stay switched off in both places**: the row's condition is not met.
- **The 15th list was failing quietly.** The Cement list comes from `niftyindices.com`. That site never
  answers a client that sends no browser `User-Agent`: the request ran to its 8-second limit (and to 30
  seconds when given longer) and answered in 0.3-0.7 s with a browser header. `sector_identity.refresh` sent
  none (every other NSE fetcher in the app already does). The seed shipped with the app (13 Nov) has no
  Cement list either, so the Cement list was most likely never held: the page said "14 of 15" with one line
  reading `unavailable · ReadTimeout` inside a folded section.
- Side effect of that one failure: `web/sector_context.refresh` skips a slot only when all 15 lists were read
  today, so every 08:50 / 12:50 / 16:50 slot re-read the other 14 and waited the full 8 seconds for Cement.

### Change

- `trading/sector_identity.py`: the list fetch sends `HEADERS` (a browser `User-Agent`). Redirects stay off;
  a moved address fails by name and its HTTP status is recorded on the attempt (`http_status`, 301/302).
  After the change the same production call read **15 of 15** lists (Cement: 12 names).
- A failed attempt now carries `failed_since`: the time of the first failed attempt since the last good
  read. A repeat failure keeps that time, a good read ends the run, a later failure starts a new one. A
  failure stored before this row has no start, so its own time is used (the earliest failure on record).
- `sector_identity.age_reason(observed_at)`: the one rule for "may this copy be used now" (time known, not in the
  future, at most 7 days old). `resolve` (decisions) and the pages both read it, so a page can never say "still
  using" a copy that decisions refuse. No decision changes: the rule itself is the one `resolve` already had.
- `sector_identity.read_snapshot()` says where the lists came from: the saved copy, the copy shipped with the app
  because none is saved, or the shipped copy because the database could not be read. `health(snapshot)`: per
  list - last read, usable or not, failing or not, since when.
- The data page (`/resources`, Source status) gets one row, "NSE index and sector membership lists": STORED,
  PARTIAL, FAILED, STALE, DATA_NEEDED, UNKNOWN (the database could not be read) or NOT_STORED (the last refresh
  could not be saved), with "Cement: refresh failed since 2026-12-20 08:50 IST (ReadTimeout); no earlier copy is
  held" style text in India time; "still using the list read <time>" while an older copy is in date, and "is over
  7 days old and is no longer used" once it is not. A fault while reading the lists costs that one row.
- `/market-context` (Source freshness and failed attempts): a failing list's line now ends
  "refresh failed since <time> · still using the list read <time>" (or "no earlier copy is held", or "is too old
  and is no longer used"), with the HTTP status when there is one.

### Money impact

None. No buy, sell, stop or size rule changes. The danger layer's peer check (T12W_0094) reads each stock's
industry from the **Total Market** list, which was not failing. Checked with today's real lists: the same 32
stocks can be judged with and without the Cement list, and no cement name is among them (their peer group mixes
four official industries, so the check abstains). The Cement list only names the sector index a cement stock's
decision is compared with in its record.

(The first draft of this record said cement holdings could now be judged by the danger check. The independent
review measured it and that was wrong.)

### Known limits

- Whether the live box was missing the Cement list is not readable from a session (the page is behind the
  owner's login). The proof is the owner's `/resources` row after deploy: 15 of 15, STORED.
- A list that an exchange removes for good stays "failed since" until someone edits `FILES`; the page says so
  with its date, which is the point of the row.
- Redirects are not followed. If NSE moves the archive address, the page shows the list as failed with
  HTTP 301 and its date; following the new address is then a one-line change on evidence.

## Row S47 (NEW-29): the optional Kite research script

`research/tools/fetch_kit/fetch_kite_ohlcv.py` (not imported by the app; the app uses the Upstox login) printed
the day's access token on screen and took the one-time login token as a command-line word (`--auth <token>`),
where other programs on the machine and the shell history can read it.

### Change

- The login token is read from a hidden prompt (`getpass`), or from the environment variable
  `KITE_REQUEST_TOKEN` when another program starts the script (it says so when it uses it). Where the typing
  cannot be hidden the script stops instead of showing it. Any word it does not know on the command line
  (`--auth <token>`, `--auth=<token>`, `<token>`, `--sample <token>`) is refused without repeating it, and
  nothing is sent to Kite. `--auth --sample 25` logs in and then fetches; `--help` prints help.
- The access token is written straight to a file created owner-read/write only (an older, looser file is
  tightened first) and is never printed. Default `.kite_access_token` in the folder the script runs from (now
  in `.gitignore`); `KITE_TOKEN_FILE` moves it, `~` included. The file is opened **before** the login token is
  asked for, because that token works once: a path that cannot be written stops the login instead of losing it.
- The fetch reads the saved file first and `KITE_ACCESS_TOKEN` only when there is none, so a day-old token left
  in `.env` by the old instructions cannot beat today's login.
- The Kite client is built on first use and `.env` is read only when the script is run, so it can be loaded and
  tested without the `kiteconnect` package, a key, or touching the machine's own environment.
- `research/tools/fetch_kit/README_FETCH_GUIDE.md` is not changed: it is one of the files the combined study
  pins by hash, and its one Kite line (`--sample 25`) is still right. The new usage is in the script's own
  header.

### Money impact

None. The script is a research tool run by hand; the live app does not import it.

## Tests

- `trading/tests/test_sector_lists_failed_since_2026_12_23.py` (15): the failure date, the browser header with
  redirects off, one age rule for decisions and pages, where the lists came from, any stored shape.
- `web/tests/test_sector_lists_pages_2026_12_23.py` (15): the `/resources` row in every state, an expired copy never
  called "in use", an unreadable database, an unsaved refresh, a fault costs only the row, a viewer is still
  refused; `/market-context` marks only the failing list.
- `trading/tests/test_kite_script_tokens_2026_12_23.py` (25): no token on screen in any command-line form, private file,
  path checked before the token is spent, today's token wins, no `.env` read on import.
- Mutation check: 60 of 60 guards caught.
- Independent review, two rounds (23 Dec): 14 points, then 3 on the fixes; every one reproduced was fixed. On Windows the
  token file is only as private as its folder; the script says so there instead of calling it private.
- Full suite: 5,446 passed, none failed (23 Dec 2026).

## Deployment

PR damandamanaulakh-tech/MARS#275 squash-merged 11:20 IST 23 Dec 2026 under the owner's standing go of 23 Dec ("Keep shipping the pending
approved"). All 12 CI checks passed on 183d495, the 11:00 exit check had saved, write_error None, pending exports 0. Main =
`5020c139d55c8f71b2b51f9da951a346d7d6d95e`. Live 11:22 IST: `/healthz` `build_commit` = `5020c139d55c8f71b2b51f9da951a346d7d6d95e`, book save confirmed 11:22:07 IST by the new process,
write_error None, pending exports 0. Still to see: the sector-lists row on /resources with no failing list (owner login).
