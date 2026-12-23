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
- `sector_identity.health(snapshot)`: per list - last read, last attempt, failing or not, since when, and
  which lists were never read. No network and no store read of its own.
- The data page (`/resources`, Source status) gets one row, "NSE sector membership lists (sector peers for the
  danger check)": STORED / PARTIAL / FAILED / STALE / DATA_NEEDED, with
  "Cement: refresh failed since 2026-12-20 08:50 IST (ReadTimeout); no earlier copy is held" style text in
  India time, and "still using the list read <time>" when an older copy is in use. A fault while reading the
  lists costs that one row, not the page.
- `/market-context` (Source freshness and failed attempts): a failing list's line now ends
  "refresh failed since <time> · still using the list read <time>" (or "no earlier copy is held"), with the
  HTTP status when there is one.

### Money impact

No buy, sell, stop or size rule changes. The danger layer's sector check (T12W_0094) can only judge a stock
whose peers are in a verified list; with the Cement list read, cement holdings can be judged where before
that check abstained for them. The check can tighten a stop on a held stock; it never buys.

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
  `KITE_REQUEST_TOKEN`. `--auth <token>` is refused with a message that does not repeat the token, and
  nothing is sent to Kite.
- The access token is written straight to a private file (created owner-read/write only; an older, looser
  file is tightened before the new token goes in) and is never printed. Default `.kite_access_token` in the
  folder the script runs from (now in `.gitignore`); `KITE_TOKEN_FILE` moves it. `--sample` reads
  `KITE_ACCESS_TOKEN` if set, else that file, and stops with a plain message when neither exists.
- The Kite client is built on first use, so the script can be loaded and tested without the `kiteconnect`
  package or any key. `python-dotenv` is optional.
- `research/tools/fetch_kit/README_FETCH_GUIDE.md` is not changed: it is one of the files the combined study
  pins by hash, and its one Kite line (`--sample 25`) is still right. The new usage is in the script's own
  header.

### Money impact

None. The script is a research tool run by hand; the live app does not import it.

## Tests

- `trading/tests/test_sector_lists_failed_since_2026_12_23.py` (8): first failure dated, repeat keeps the
  date, a good read ends the run, an old record uses its own time, a moved address keeps its HTTP status, the
  fetch sends a browser header with redirects off, the health summary, the seed has no Cement list.
- `web/tests/test_sector_lists_pages_2026_12_23.py` (8): the `/resources` row in every state (stored, failing
  with and without an older copy, all failing, seed only, stale, future-dated, empty), a fault costs only the
  row, the page prints it and a viewer is still refused; `/market-context` marks only the failing list, renders
  records stored before this row and a moved address.
- `trading/tests/test_kite_script_tokens_2026_12_23.py` (11): no token on screen, private file (also where the
  mode cannot be changed afterwards), command-line token refused and not repeated, hidden prompt, environment
  first, empty token sends nothing, file location, the fetch reads the stored token, the file is git-ignored.
- 26 of the 27 fail on the code before this change (the other pins that a fault reading the lists cannot
  take the page down, which is true without the row too).
- Mutation check: 37 of 37 guards caught.
