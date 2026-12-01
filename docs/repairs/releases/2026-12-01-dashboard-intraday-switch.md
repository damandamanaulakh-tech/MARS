# OWN-INTRA-02 - Intraday buying OFF, and the switch as one tap on the Dashboard

Owner request, 1 December 2026. Asked whether the Intraday switch of
30 November (OWN-INTRA-01) stops new buys while still scanning, the owner was
told yes and where the box is (MARS Den, section 9, type 0 and Save). Their
answer, verbatim: **"no / give me a single click on dashboard"**.

Shown the button, the owner then gave the order itself, verbatim: **"nothing
need to change, / just stop buying intraday, but scan the stock for that, /
... no formula n rules which change, only stop buying the intraday so i can
review why trades are more negative"**.

So this release does two things and nothing else:

1. **Intraday buying is switched OFF** - once, by the app itself, the first
   time this build starts with its database.
2. **The switch is one tap on the Dashboard**, so buying can be switched back
   on after the review.

No score, floor, stop, target, size or rule changes. The Intraday pass still
scans, scores and shows its picks.

## What existed

`cfg.intraday_entries_enabled` - a number box on the Den's Algo settings
form. Changing it meant opening the Den, finding the row, typing 0 and
saving the whole form. That save goes through the mode lock, so while the
09:20 or 14:30 rotation (or a 5-minute Intraday pass) is running it answers
"busy, nothing changed" - at exactly the moments the app is buying.

## What changed

| Piece | Change |
|---|---|
| Dashboard header | One button, owner only: `INTRADAY BUYING: ON - tap to stop` (green) or `INTRADAY BUYING: OFF - tap to resume` (amber) |
| Route | `POST /settings/intraday-entries` with `entries=on` or `entries=off`. The form names the state it asks for, never "toggle", so a stale page or a double tap cannot flip it the wrong way |
| After the tap | A bar on the Dashboard says what happened, in plain words |
| Fund summary | The Intraday row carries `buying OFF` while it is off |
| Journal | One `INTRADAY_ENTRIES_SWITCH` line per real change: from, to, source, whether the database confirmed it |
| Den section 9 | The same flag; the hint now says the Dashboard button exists |

The engine is not touched. The flag, what it gates and what it leaves alone
are exactly OWN-INTRA-01: off = the Intraday segment still scans, scores and
shows its picks and opens none; held intraday positions keep their stops,
targets and the 15:25 square-off; the owner's own BUY button and the Buy Desk
are not gated.

## The one-time OFF

`web/state._migrate_intraday_buying_off(cfg, portfolio)`, called in the
start-up sequence after the book is loaded:

- writes `intraday_entries_enabled = False` to the stored settings and reads
  it back; only when the database hands it back does the running config
  change and the marker `intraday_buying_off_2026_12_01` get stored;
- runs once: with the marker stored, a later start-up does nothing, so a tap
  that switches buying back on is never undone by a restart;
- the live app's database down, or a write that is not handed back: the
  order still holds for that run (buying off in memory), nothing is stored,
  no marker, and the next start-up tries again. A run with no database
  configured at all (dev, tests, the committed replays) is left untouched;
- one `INTRADAY_ENTRIES_SWITCH` journal line (source "owner order 2026-12-01,
  applied once at start-up"); none if the owner had already switched it off.

**The default in `Config` stays ON.** Tests, the committed replays and every
study read the default, and the owner asked that no rule change. The order is
applied to the running app's stored settings, not to the code's default.

## Three decisions in the route, and why

1. **It does not wait for, and is not refused by, the mode lock.** The switch
   changes neither the mode nor a preset: it is one boolean on the config
   object the scan already reads (`engine.scan`: `cfg = self.cfg`), so there
   is nothing for a running pass to restore over it and no engine to rebuild.
   A pass reads the flag once, before its buy step, so the tap takes effect at
   the **next** Intraday pass; one already in its buy step finishes it. The
   notice says so.
2. **"Saved" is said only when the database hands the value back.**
   `db.save_settings` swallows its own failure and does nothing at all while
   the database is offline. The route writes the key, reads it back, and when
   the value does not come back the Dashboard bar and the journal line both
   say the switch holds for this run and is forgotten at a restart. The
   switch is still applied - the owner asked to stop buying.
3. **The book is saved by this route only when no scan pass is working on
   it.** The journal line rides the book. A running pass saves the book, and
   the line with it, at its own end.

It is not a trade, so the market-hours gate does not apply: it can be
switched off the evening before.

## Money

From the first start-up of this build the app opens no new intraday
position, until the owner taps the button back to ON. The Intraday segment's 10% stays as cash; it is not lent
to the other segments.

## Tests

`web/tests/test_dashboard_intraday_switch_2026_12_01.py` - 28 cases on the
real pages and the real route:

- the button shows the state and asks for the other one; no confirm box; the
  label can wrap on a phone;
- one tap off and on: the flag on the object the engine reads
  (`state.engine().cfg is state.cfg()`), the journal line, the bar, the fund
  row tag, no engine rebuild, no other setting moved;
- the Den box and the Dashboard button are one switch, both ways;
- a tap for the state it is already in, and a request naming neither state,
  change nothing and write no line; an unknown notice code prints no bar;
- saved / not saved: a store that hands the value back, one that does not,
  one whose write raises;
- a stored off is applied at boot;
- the tap works while another thread holds the mode lock, where the mode
  switch answers busy; the route does not save the book then, and does once
  the lock is free;
- the market-hours gate does not apply;
- a stranger is refused; a viewer gets 403 and sees no button.
- the one-time OFF: applies once and never again, even after the owner taps
  ON; changes that one field and no other (`dataclasses.asdict` before and
  after); with no database configured it does nothing; on the live app with
  the database down or not handing the value back it is off for the run,
  unstored, and retried; writes no second line when already off; is called
  once in the start-up sequence, after the book is loaded (read from the
  syntax tree). `Config().intraday_entries_enabled` is still True.
- `/healthz` carries `intraday_buying` (true / false, read from memory in its
  own guard), so the state can be confirmed from outside without a login; a
  broken config read gives `null`, never a failed health check.

The page was rendered for real at 1366 and 390 pixels wide, switch on and
off: no sideways scroll at either width (page width equals the screen).

## Not done

- The flag is read once per pass, so a pass already buying when the owner
  taps finishes its buy step. Reading it per pick would change the engine.
- No phone alert is sent for the switch.
- Nothing here is deployment proof.

## Update 1 Dec 2026 - live

Merged as #238 (`af09504b40eb8a1d8af7dd8f9235bc3ebd034ee7`) at 11:07 IST. At 11:09 IST a fresh process on
/healthz carried `intraday_buying` (a field that exists only in this build)
reading false. Still to see once: an Intraday pass that scores and stores its
picks and opens none (skip reason `intraday_entries_off`).
