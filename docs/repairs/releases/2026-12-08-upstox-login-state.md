# ROOT-ROUTE-08 / R05 — the Upstox login's security state is required, checked and kept 5 minutes (row S35)

Owner, MARS Upgrade Table row S35 (goal R05, "Fix login state check"): "OK. Time can be up to
120 sec ... || 3 Dec (2): 5 minutes." On 8 Dec: "start S35 next after S13".

## Fault

`/upstox/login` stores a random security state in the browser's session and sends the same value to
Upstox. On the way back, `/upstox/callback` refused the login only when **both** values existed and
**differed**:

- a callback with **no** state went on to the token exchange;
- a callback where the browser's session held **no** state (no Connect started in this browser, or
  the session already used) went on too;
- a state had **no age limit**.

Any of these reached `exchange_code`, then replaced the engine's Upstox connection with the new
token. Money impact: none. Paper only, and the person must already be logged in to the app (the
callback is behind the app login). At worst a different Upstox account becomes the quote and
history source until the owner reconnects.

## Change

`web/routes/upstox.py`:

- `/upstox/login` also stores `upstox_oauth_state_at`, the time the state was issued
  (`_clock()`, wall-clock seconds).
- `/upstox/callback` pops both values first, on every return from Upstox (a declined or code-less
  one included), then refuses, in this order:
  - `state_missing`: no state on the callback **or** none in the browser's session;
  - `state_mismatch`: the two differ (compared with `hmac.compare_digest` on the UTF-8 bytes, so a
    non-ASCII state is refused, never a server error);
  - `state_missing` again when the state matched but **the server has already seen it come back**
    (`_USED_STATES`, kept twice the state's lifetime in this process) - an old copy of the browser
    cookie still carries a used state;
  - `state_expired`: the issue time is missing, unreadable, in the future, or more than
    `OAUTH_STATE_MAX_AGE_S = 300` seconds old (the owner's "5 minutes").
  Each state is therefore used once: by the cookie's pop, and by the server's memory until a restart.
- Every refusal journals `UPSTOX_CONNECT_FAILED` with the reason (under the book lock) and returns to
  the dashboard with `?upstox_error=<reason>`, **before** the token exchange. The current Upstox
  connection, the stored token and the engine's broker are untouched.
- `CONNECT_NOTICES` gains readable lines for `state_missing` and `state_expired` that name every cause
  the route sends there (`state_mismatch` already had one).
- A callback that Upstox sends back with `error=` or without a code gives the same answer and journal
  line as before; it now also uses up its state.
- Disconnect clears both values.

Nothing else moves: the login button, the Upstox pre-check, the token save and the in-memory attach are
unchanged.

## Tests

`web/tests/test_upstox_oauth_state_2026_12_08.py`. A real `UpstoxClient` stands as the current
connection and the token-exchange call is patched; each refusal test checks the redirect, that the
engine's broker is the same object, that the exchange was never called, and exactly one new
`UPSTOX_CONNECT_FAILED` line with its reason (found by identity, not position):

- a login returned within the limit connects; one returned 290 s after Connect connects;
- a callback without a state, and one in a browser that never started Connect: `state_missing`;
- a wrong state, and a non-ASCII state: `state_mismatch`;
- a state 301 s old, and one whose start time is missing, unreadable or in the future: `state_expired`;
- replaying a state already used, a declined return followed by a code with the same state, and an
  old copy of the browser cookie: `state_missing`;
- a refused callback keeps this browser's Upstox session;
- the dashboard prints the notice for each reason.

The fixture stubs the two background jobs a connect starts and restores the history broker, the last
token-save error, the server's used-state memory and the journal.

Repointed, not loosened:
- `web/tests/test_upstox_routes.py`: the success, token-exchange-failure, disconnect and sidebar
  tests now start Connect and return with the state the login put in Upstox's URL (`_state()`); its
  fixture stubs the two background jobs.
- `web/tests/test_upstox_stale_engine_2026_09_24.py`: `_connect` does the same; its fixture stubs the
  two background jobs.

The time is read through `_clock()` so a test can move it without moving the session cookie's own
signer: patching `time.time` makes the cookie read as signed in the future and drops the app login.

## Runtime proof owed

After the deploy, the owner's next Upstox Connect must land on `?upstox_connected=1` and the green
pill. A refused login shows the red bar with its reason and a `UPSTOX_CONNECT_FAILED` journal line.

## Review, 9 Dec

The same independent review as S13 (four lenses, two skeptics per finding). Six S35 findings were
upheld; all are fixed:

1. **A state with a non-ASCII character crashed the callback** (HTTP 500, no journal line, no
   notice): `compare_digest` refuses a non-ASCII str. The two states are compared as UTF-8 bytes.
2. **A declined or code-less return did not use up its state** - it stayed valid for up to 5
   minutes. Both values are now popped before that branch; its answer is unchanged.
3. **Two notices misstated the cause in some cases.** `state_missing` now also names a state
   already used, replaced by another login tab or cleared; `state_expired` also names a start time
   that cannot be read (a Connect begun before an update) or a clock that moved.
4. **Tests did not check the journal line,** the unknown and future age, a non-ASCII state, a
   declined return, or that a refused callback keeps the browser's Upstox session. Each refusal test
   now checks exactly one new `UPSTOX_CONNECT_FAILED` line with its reason; the other cases have
   their own tests.
5. **The success-path tests left process-wide values behind** (two background jobs, the history
   broker, the last token-save error, journal lines). The fixture stubs the jobs and restores the rest.
6. The branch had been built on an earlier S13 head; it is now on the shipping S13.

Mutation runs: 9 guards removed or weakened one at a time (the byte compare, each of the three
refusals, the unknown, future and 300 s ages, the journal line, the pop before the declined branch,
the issue time stored at Connect); each fails a test.

## Review of the fixes, 9 Dec (round 3)

A review of the round-2 fixes upheld eight more S35 findings; all are fixed:

1. A missing start time (a Connect begun before the update) was not tested - now one of three cases.
2. Refusal tests counted journal lines by position; a save can trim the journal's front. They now
   find new lines by identity.
3. Disconnect cleared the state but not its start time - it clears both.
4. The `state_expired` notice did not name a start time in the future - it does.
5. This record and the backlog row described the first version - rewritten above.
6. Two other test files' success paths started background jobs that outlived them - their fixtures
   stub the jobs.
7. "Used once" was held only by the browser's cookie; an old copy of the cookie could reuse a state.
   The server now remembers the states it has seen (in this process) and refuses a repeat.
8. The connect and refusal journal lines were appended outside the book lock (a save's journal trim
   could drop one) - both are written under it.


Each round-3 guard is pinned by a test that fails without it, including an old cookie copy replayed
after an accepted and after a declined return, the session cookie after Disconnect, and both journal
lines waiting while another step holds the book. The server's used-state memory is per process: a
restart forgets it, and the cookie's own one-time pop still applies.

A review of round 3 (14 Dec; two skeptics per finding) upheld one more: no test pinned how long the
server remembers a used state, so shrinking that memory below a state's 5-minute life would have gone
unnoticed. A test now replays a copied cookie 299 s after a successful login and expects the refusal
from that memory alone (15 of 15 mutations caught).

## Deployment

PR #256 was squash-merged on 14 Dec 2026 at 20:09 IST, on the owner's "ship S35 after S13 once all
12 checks pass".
- Before the merge: all twelve CI checks were green on 6767078, the live book's last save was
  confirmed (18:24 IST; the market closed, nothing pending), and the rotation was complete.
- Main and deployed revision: 8248fb4011388a471baf36561725096f0e205ace.
- `/healthz` at 20:11:05 IST: `build_commit` 8248fb4, book save confirmed 20:10:45 IST, `write_error`
  None, pending exports 0.
- Runtime proof still owed: the owner's next Upstox Connect succeeds; a stale or replayed callback
  reads a refusal notice and leaves the connection as it was.
