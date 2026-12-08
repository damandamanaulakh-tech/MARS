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
- `/upstox/callback` pops both values first (so each state is used **once**), then refuses, in this
  order:
  - `state_missing`: no state on the callback **or** none in the browser's session;
  - `state_mismatch`: the two differ (compared with `hmac.compare_digest`);
  - `state_expired`: the issue time is missing, unreadable, in the future, or more than
    `OAUTH_STATE_MAX_AGE_S = 300` seconds old (the owner's "5 minutes").
- Every refusal journals `UPSTOX_CONNECT_FAILED` with the reason and returns to the dashboard with
  `?upstox_error=<reason>`, **before** the token exchange. The current Upstox connection, the
  stored token and the engine's broker are untouched.
- `CONNECT_NOTICES` gains readable lines for `state_missing` and `state_expired`
  (`state_mismatch` already had one).
- A callback that Upstox sends back with `error=` or without a code is answered exactly as before.

Nothing else moves: the login button, the Upstox pre-check, the token save, the in-memory attach and
the dashboard notices are unchanged.

## Tests

`web/tests/test_upstox_oauth_state_2026_12_08.py` (8). A real `UpstoxClient` stands as the current
connection and the token-exchange call is patched:

- a login returned within the limit connects (one exchange);
- a callback without a state, and a callback in a browser that never started Connect, are refused
  `state_missing`;
- a wrong state is refused `state_mismatch`;
- a state issued 301 seconds earlier is refused `state_expired`; one issued 290 seconds earlier
  connects; `OAUTH_STATE_MAX_AGE_S == 300`;
- replaying a state that was already used is refused;
- for every refusal the engine's broker is the same object as before and the exchange was never
  called;
- the dashboard prints the notice for each new reason.

Against the old route, 6 of the 8 fail. The two that pass on the old code are the valid login and
the wrong state, which the old code already handled.

Repointed, not loosened:
- `web/tests/test_upstox_routes.py`: the success, token-exchange-failure, disconnect and sidebar
  tests now start Connect and return with the state the login put in Upstox's URL (`_state()`).
- `web/tests/test_upstox_stale_engine_2026_09_24.py`: `_connect` does the same.

The time is read through `_clock()` so a test can move it without moving the session cookie's own
signer: patching `time.time` makes the cookie read as signed in the future and drops the app login.

## Runtime proof owed

After the deploy, the owner's next Upstox Connect must land on `?upstox_connected=1` and the green
pill. A refused login shows the red bar with its reason and a `UPSTOX_CONNECT_FAILED` journal line.
