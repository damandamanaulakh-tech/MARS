# NEW-48 — a refused read at a start-up never repeats an old order, and nothing is bought before the owner's settings are read

Found on 24 Dec 2026 by the skeptic reading New strategy's last fixes (NEW-43). Older than that row: it is in the live app.

## The faults

- **One-time orders.** Eleven orders of the past (the capital of 30 July, the fixed ticket of 4 August, Ocean on, the breadth band,
  the capital of 10 September ...) were carried out once and left a marker in the database. At every start the app asked for the
  marker with a read that answers "nothing there" when the database refuses it. One refused read out of fourteen, and the order was
  carried out again and stored over the owner's settings, for good. Reproduced on the live code with a stored capital of Rs 6 crore:
  the first of them stored **Rs 50 lakh** and moved the book's cash; others took away the Ocean switch and the capital.
- **The settings themselves.** Read once, the same way. Refused, or with the database down at the start and back before 09:20, the app
  bought on its own floors, switches, stock list and sizes, and stored the segment shares of 21 November over the owner's.
- **Settings saved from such a page** wrote the app's own values over the owner's; a factory reset stored the app's own category.
- The morning's three tries to finish the rotation were used up while nothing could be bought.
- **Four more places built a change on a read that may have failed**, and then wrote the result over everything stored: the owner's own
  branches in MARS Den's walk, the valuation inputs table, the stored valuation targets, and the phone's private topic (a new one: the
  phone goes silent). Each only after a restart, before the app holds its own copy.
- One refused read of the kept stock list left the list shipped with the app (weeks old) in use until the next fetch.

## Change

- `web/state.py`: `step_due` asks strictly. "The database did not say" is not "never done": the step waits for the next start. The
  settings are asked for three times. Not handed over: no one-time step and no capital change is made, and `buying_block` keeps
  every buy back ("settings_not_read"), at the one place that already did so while the book cannot be saved.
- The record of the steps is read twice at a start, not fourteen times. A late reading asks first without the lock an exit check needs,
  and takes it only to put the answer to use, so a database that does not answer holds no exit check up.
- `settings_ready` asks again every minute no pass is running, before each buying pass and before a scan started by hand, once the book
  itself is back. What a start does with the settings (`_settle`, `_settle_book`) is one piece of code used by both, so a late
  reading ends where a normal start ends, field by field. "Read" is said last, when every value is in: a page that asks meanwhile is told no. The exit checks move to the owner's interval. The first
  exit check of the day, which the 09:20 rotation makes, is made without it.
- The Dashboard says so in red, MARS Den's settings form too, and the journal has one line at the start and one at the end. The phone gets
  both, but its own settings are in the same database: usually only once that answers again. The owner's
  own BUY and a resting limit order wait with the reason.
- A Settings page opened before they were read cannot be saved, and a factory reset waits. The owner's last tap on the
  Intraday switch stands over a late reading.
- A line that only says the database was away no longer makes an old local book look newer than the stored one.
- `db.load_settings_to_change`: a failed read is an error, not an empty answer, wherever a change is built on it (the four places above).
- A settings save is given up after 20 seconds, the Dashboard's category buttons and Intraday switch included: a save is made under the lock an exit check needs, and one that
  never answered would have held every check up. The category buttons now say when the database did not confirm the change. A save given up on may still land a few seconds later;
  a second save of the same setting within those seconds could then be overtaken by the first.
- `web/scheduler.py`: a rotation try that could not have bought anything is not counted; the kept stock list is asked for again.

## Money impact

None on an ordinary start: the settings in use are the same, value by value. After a start on which the database refuses the settings,
nothing new is bought until they are read (before: bought on the app's own numbers). The owner's own BUY waits too, with the reason.

## Known limits

- A change made in Settings during such a time that the database never took is lost when the stored settings come, as at any restart;
  the page already says "in use now but NOT stored". A stock list rebuilt meanwhile and refused by the database stays in use.
- A one-time order of a new build whose marker cannot be read is left for the next start.
- One refused read of the weekly block's ledger still runs the block on a wrong day; that was chosen so in August (a missed week is worse).
- The start-of-day figure of the daily loss rule stays the app's own until the next exit check. The rule is off since 21 Dec.
- Books bought by hand ("record an existing holding") are not a buy of the app and are not held back.

## Tests

- `web/tests/test_startup_settings_2026_12_24.py` (61): whole start-ups on a stand-in that refuses the reads it is told to, every one
  in turn; a late reading against a normal start, every field, with and without each stored key. On the live code of 24 Dec
  one refused read turned a stored capital of Rs 6 crore into Rs 50 lakh.
- Mutation check: 88 of 88 caught, 12 of 12 and 4 of 4 in the later changes.
- Two independent reviews. The first: nine points and the four older places above. The second compared 215 normal starts with the live
  code (the same settings, book, cash and writes in every one) and 508 late readings (no buy before the reading, no lock left held,
  nothing blocked for good); its eight points: seven fixed, one is the start-of-day figure above. A reader of New strategy (row A20) found the last two:
  "read" was said before every value was in, and a settings save had no time limit.
- Full local suite on top of more data: 5,972 passed, none failed.
  GitHub's first run failed ten tests of the 14:30 catch-up: it runs every test in one process, and an older test had left the shared book marked "save not confirmed", which the
  catch-up now reads first. No fault of the app; every web test starts with a clean mark now, and the suite was run in GitHub's order too: 5,972 passed.

## Deployment

PR damandamanaulakh-tech/MARS#289 squash-merged 13:39 IST 24 Dec 2026 under the owner's order of 24 Dec ("ship S54 after more data once all 12
checks pass"). All 12 CI checks passed on 427b777 at 09:33 IST; full local suite 5,972 passed, in three parts and in GitHub's own order. Merged in
market hours as the owner allowed on 22 Dec: the 09:20 rotation was complete, no job running, the 13:30 exit check had saved (13:36:48 IST),
write_error None, pending exports 0. Main = `25615e5ec82fa141732d50572d14320b8c26dbe9`. Live 13:41 IST: `/healthz` `build_commit` = `25615e5ec82fa141732d50572d14320b8c26dbe9`, book save confirmed
13:40:49 IST by the new process, write_error None, pending exports 0, `db.settings_read` true (the settings were read at this start).
The merge waited from 09:33 to 13:39 IST: the morning rotation was running, then the session was stopped by the owner's usage limit.
