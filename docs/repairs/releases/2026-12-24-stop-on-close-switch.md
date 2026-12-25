# NEW-54 — the stop judged on the day's close, behind a switch that starts off (row U18; Shipment set 2, part 8)

Owner, 24 Dec 2026: "build part 8 switched off and ship it with set 2". The question they answered: "Shall I build it as a switch
that starts off, for Momentum only? A stock would be sold when it CLOSES under its stop; in the day only at twice the distance."

## Changes

- **One switch, off as shipped**: `stop_on_close_enabled` (MARS Den, Algo settings, group Risk: "Stop Judged On The Day's Close On").
  It covers the segments of `stop_on_close_modes`: Momentum only. Ocean dip buys are their own segment and are left out (the test had
  none). A blank segment counts as Momentum, as everywhere in the book.
- **With the switch off nothing is sold, held or recorded differently**: every stop acts at each check, as before.
- **With the switch on**, for a Momentum holding (`trading/stop_on_close.py`):
  - a price at or under the stop in the day does not sell;
  - a hard stop one more buy-time stop distance below the stop sells at once. For a stop still where the buy put it that is twice the
    distance below the buy price (buy 100, stop 95: hard stop 90). A stop moved since (the danger layer raises it, a cash dividend
    lowers it) keeps the same extra distance below itself;
  - from 15:15 IST any check that can sell judges the stop on its own price: at or under the stop = sold. The 15:20 check is the day's
    last that can sell;
  - a day whose official close ended at or under the stop without a sale is sold at the next in-session check by the rule of row S5
    (`STOP_OVERDUE`), which is not changed. Once that close has decided, the holding's plain stop acts again, so it is sold exactly as
    with the switch off: as `STOP_LOSS` when the price is at or under the stop, as `STOP_OVERDUE` when it has recovered;
  - row S5 is the safety net of this rule, so **a holding whose last close row S5 could not judge** (no price bar for that session, a
    split or bonus not yet applied, no record of its stop then, or a failed read) **keeps its plain stop for that check** too: at or
    under its stop it is sold, as before. A holding bought after that close has nothing to judge and follows the rule;
  - those two kinds of holding (the close decided, or was not read; every covered holding when the read itself failed) are judged by
    a **second stop check** that follows the stop-watch read, on a price fetched again when theirs has expired. The early stop check
    held them only to their hard stop, and the slow exit loop can find a 1-minute delayed quote expired. This applies only while a
    sale can be booked: out of session the next check that can sell judges a newer close;
  - a close that decided is marked on the holding's own record by row S5 (its `STOP_OVERDUE` mark). While that mark holds
    (`stop_watch.still_due`: the same session, the holding in the book at that close, the close still at or under the stop), the
    early stop check of every later pass and the screens read it from there: the plain stop acts at once, and a name sold and bought
    again is a new holding that waits;
  - the fetch of missing daily bars stays bounded to 10 names a pass, fewest tries first as before; among names asked equally often
    a covered holding at or under its stop is asked first (whether it is sold now turns on that close). With the switch on such a
    holding stays in the book and takes a place in that fetch, so another segment's missing bar can be asked for one check later
    than with the switch off;
  - target, trailing stop, score floor, holding limit and the valuation exit act in the day as before. A price under the stop now
    reaches them (before, the stop sold first). **The danger layer acts as before too**: a stop it tightens is judged like any stop,
    and its half sale on two alarms still sells half of a holding that waits under its stop;
  - no add (pyramid) is bought for a covered holding at or under its stop.
- **How, without touching the sealed exit code.** `trading/exits.py` is hashed by three frozen studies and returns at the stop before
  it looks at any other rule. In the day the engine hands it a shallow copy of the holding whose stop is the hard stop, in both places
  that sell on a stop (the early stop check and the main exit loop). The holding itself is never changed; only the highest price noted
  on the copy is written back.
- **The close check is made up when it would be missed.** The 15:20 check stands down behind a running rotation, whose own exit check
  was due only every 30 minutes and only before a category. With the switch on the close check is owed from 15:15 until a check that
  began inside 15:15 to 15:30 has judged a covered stop. The engine notes a stop as judged when a check that can sell had a price a
  sale could be booked at (a real-time price at most 60 seconds old) and booked a sale of the holding, or found it above its stop
  with nothing due. A note is taken back when a later check sees a price of the holding at or under its stop as it stands
  at that moment (the early stop check, on a price a sale may use or not, whatever becomes of that pass; the exit loop when it
  leaves the holding for want of a price a sale may use, on the price it came with or the one a re-fetch brought, and also when
  row S5 flagged its close in that pass) or finds any sale of it due, until that sale is booked. And whatever was noted, a covered holding
  whose last close has decided a sale that is not booked (its own row S5 mark) counts as not judged: that is asked when the state
  is read, so it holds by every route (a check that got no quotes, a check that broke off). While it is owed: the rotation runs its exit check before a category whatever the 30
  minutes say; a check still owed when the rotation ends, after its last category or stopped early, runs there; and two late looks
  at 15:23 and 15:27 IST run the ordinary exit check (a restart across 15:20, a scan that held the lock, quotes that were missing at
  15:20). The late looks, and only they, also run it while one covered holding is still unjudged (it had no price). A late look asks
  again once it holds the lock, so a check it waited behind is not run twice. With the switch off none of this ever applies; the two
  late looks return at once. The exit check's own two questions (`_exit_pass_due`, `_session_refresh`) keep their old form.
- **Records.** A sale by the rule keeps the reason `STOP_LOSS` and says which stop sold it (`stop_on_close.sold_by`: `hard_stop`,
  `close_check`, or `plain_stop` with its reason: the last close was at or under the stop of that day, could not be judged, or the
  hard stop cannot be worked out); the check record shows the level it was judged on and the holding's own stop beside it. A sale by the second
  stop check carries the market context that check had already loaded and the mark `stop_checked_after_stop_watch_read`; it gets no
  "context read just after the sale" line, which is true only of the early stop check. One journal line a holding a day,
  `STOP_WAITS_FOR_CLOSE`, written in the session only, the first time a check finds it under its stop and leaves it. Out of session
  (after 15:30, before the open, at a weekend) a holding under its stop is recorded as "the day's close decides", not as waiting for
  a check that is over, and no "stop sale is due" line is written for it; one is written under its hard stop, and (`STOP_OVERDUE`,
  as before) once the judged close is known to be at or under its stop.
- **Screens.** With the switch on: Positions shows "judged at 15:20 · hard stop ₹…" under the stop; after hours "judged on the
  close"; from 15:15 to 15:30 "judged at today's close check (15:20), then on the day's close" (the page cannot know whether the
  check has run); "last close at or under the stop: sold at the next check" (from the holding's own mark); and "last close not
  read: the next check judges it on that close if it can read it, else on its stop". For an unread close the screens read the last
  finished stop-watch read of a check that could sell, and not for a holding bought since. The At-risk list says a
  holding under its stop is not sold now, when it will be judged and at what level it is sold in the day (the trailing stop when
  that stands above the hard stop), that two danger alarms still sell half, and with the market closed that the day's close decides
  (also for a holding near its stop, near its trailing stop or under its hard stop); in the close check a met or near stop reads
  "sold at today's close check if it has not run yet, otherwise the day's close decides"; for a met or near stop on an unread close it says both
  things the next check can find (still unread: sold on the stop; read: sold if that close was at or under the stop, else the stop
  waits for 15:20); on a price that is not live the "stop is met" and "not sold now" texts name the price as not live, promise no
  sale on that price and do not offer "sell it now"; while no check has read the last close yet (see Limits) the in-day line and every in-day text
  that does not already promise a sale at the next check say so, for a holding that was in the book at that close (one bought
  since has nothing to judge and is not told so); with the market closed a row whose close has decided the sale does not repeat the hard-stop fact beside it. The trade check names the
  hard stop, the close check or why the stop acted in the day. The risk sheet says how many holdings are sold in the day only at
  their hard stop (or at a trailing stop that stands higher), the same count from 15:15 to 15:30,
  and that its "at risk" figures end at the stop (no rupee total: one figure cannot be right for a holding already under its stop
  or on a trailing stop); the Settings notes on a trailing stop that
  cannot fire and the New strategy page's sale replay each say what the rule changes for them; MARS Den states the rule, its state and
  its test; `/healthz` carries `stop_on_close`. With the switch off the Positions page does not ask the engine about the rule at all.

## Money impact

None while the switch is off: tests sell the same holding at the same check with the same record as before.

When the owner switches it on: fewer stop sales on dips that recover by the close; a larger loss when a fall goes on (about twice the
stop distance in one day, more on a gap); more time in a losing holding. In the test the average losing trade was larger (-5.9% to
-6.8%), more trades won (33.9% to 37.9%) and the average result was better (see below).

## Evidence (written before this build; `research/formula_batch_2026_12_24`, rule X08)

- 11,043 finished trades of 11,055 Momentum buys of 191 stocks, 2015 to 2026: +0.43 and +0.38 points a trade before and after July
  2020 (0.89% to 1.31%, 3.05% to 3.43%); better in 9 of 12 buy years (worse for buys of 2015, 2022 and 2026). Trade by trade: better
  in 672, worse in 5,124, the same in 5,247: a few large savings against many slightly larger losses. The worst trade under the live
  rule was -56% (the same trade under both). The worst under this rule was -60%, a trade the live rule had stopped at -10%. Those are
  one-day steps of 54% to 65% in the price file (STAR on 6 Dec 2024, VEDL on 30 Apr 2026), which look like demergers the file does
  not adjust for, not losses a holder took; not checked against the exchange.
- The whole Rs 5 crore book: +4.0 and +3.8 points of return in total over each half's three test periods (about Rs 20 lakh and Rs 19
  lakh), no period's deepest fall more than 2 points worse (the largest: 1.46 points). Worse in two of the three losing periods, the
  latest among them.
- One pass in 41 tried rules can be luck. Both tests use the same stocks and years. Momentum only.

## Limits

- **The test sold at the day's own close; the app cannot.** It sells at the 15:20 check's price, or the next morning when the close ended
  under the stop after a higher 15:20 price or the close check did not run. That difference is not measured.
- **The test knew no danger layer, no raised stop and no 30-minute checks.** With the switch on, a stop the danger layer has pulled up
  is judged at the close too; in the day it sells one stop distance lower.
- **A close check can still be lost**: a restart that is not back by 15:27, quotes that stay missing until 15:30, a single category
  scan or an owner's strategy batch that holds the lock from before 15:15 to after 15:30, or a database call that stalls. The holding
  is then sold the next morning if the day closed at or under its stop; if that close cannot be read, at the next check on its plain
  stop; if the day closed above the stop it is held.
- **More than 10 missing bars in one pass**: the fetch reaches 10 names; a covered holding it did not reach counts as "close not
  read" for that pass and its stop acts as before (the old rule, not a new one). On the first pass after a start the second stop
  check is the first that knows which closes were read.
- **A close under the stop, a price back above it, and no fresh price in the exit loop** (a delayed quote that expires while it
  runs, or a real-time price whose re-fetch brings nothing): the sale is row S5's own, made by the slow exit loop, which then waits
  for the next check. This is the same with the switch off. Inside 15:15 to 15:30 the holding does not count as judged, so the
  late looks try again; if they fail too and the day then closes above the stop, the sale the earlier close decided is not made
  (with the switch off it is not made either).
- **The first check that learns of a close under the stop, with a delayed quote and a re-fetch that brings nothing**: that check
  keeps the holding (with the switch off the early stop check had sold it). The next check's early stop check sells it (inside
  15:15 to 15:30 a late look is that next check).
- **Another segment's missing bar** can be asked for one check (30 minutes) later than with the switch off, when more than 10 bars
  are missing and covered holdings under their stop are among them (see Changes).
- **A price that never comes**: a covered holding with no price cannot be judged. The two late looks look at it again every day (two
  short extra checks). When NO covered holding can be judged (no quotes at all) and a rotation is running inside 15:15 to 15:30, the
  rotation runs an exit check before each of its remaining categories and one at its end: at most six short checks, all before 15:30.
- **Before the first check of a day, after a restart, or after the switch is turned on**, the screens know neither which closes
  could not be read nor (on a new day) which closes were at or under the stop: row S5 writes its mark at the first check that
  judges that close, the 15:35 pass still judges the session before, and a reading taken with the switch off names no holding.
  From 09:15 until that first check (the 09:20 rotation's own exit check, or 09:30) the line of a covered holding that was in the
  book at that close reads "judged at 15:20 · hard stop ₹… · last close not read yet" and its At-risk text, unless it already
  promises a sale at the next check, ends "The next check
  has still to read the last session's close: if that was at or under the stop, it sells the holding then; if it cannot read
  that close, the holding's stop acts at that check as before." After a restart later in the day, or after switching on, the
  same words show until the next check (from 15:15 to 15:30 the close-check wording shows instead, without this sentence); a
  close that decided and is marked on the holding shows at once. Until that first check
  the risk sheet's count of holdings "sold in the day only at their hard stop" still includes such a holding.
- **A mark and a revised price bar**: the holding's mark keeps the close it was written with. If the store later replaces that
  session's bar with one above the stop, row S5 no longer sells on it, but the early stop check still treats the close as decided:
  at or under its stop the holding is sold as `STOP_LOSS` (the sale the switch-off app makes too); above its stop nothing is sold,
  and the close check stays owed that day: both late looks run, and when it is the only covered holding a rotation inside 15:15 to
  15:30 runs its exit check before each remaining category (at most six short checks). The same holds when that close can no
  longer be judged after the mark was written (its bar missing, a split pending, a failed read; where the price itself is held out for that split or bonus, nothing is
  sold at or under the stop either, as with the switch off). In both cases the Positions cell
  and the At-risk text go on saying "sold at the next check" for that day although nothing is sold above the stop. It ends with
  the next session. If instead the bar is revised down and the stop lowered, so that row S5 flags the close but the older mark
  no longer says so, a check that got no quotes, or held the price out for a split, leaves an earlier note standing, so no late look is owed for it,
  and the screens show the in-day words for it; the next check that day that has a price sells it by row S5 (as with the switch
  off), and from the next morning row S5 judges the newer close. Not seen in a real top-up.
- **A note is kept by the stock's name for the day.** A holding sold in the close check and bought again before 15:30 counts as
  judged at once, and a stop raised after the holding was judged (the danger layer in a pass that then breaks off before its
  exit loop) does not take the note back: no late look prices it again. Row S5 judges its close the next morning.
- **A holding above its stop on an unread close** (more than 2% above) keeps the ordinary "the stop protects it" text; the table
  cell beside it says the next check will judge the close.
- **The risk limit on new buys is unchanged**: it still counts each holding at its stop. With the switch on a Momentum holding can lose
  about twice that in a day; the risk sheet and the Den say so, the limit does not count it.
- **Not rewritten**: the market what-if table ("If Nifty falls") and the trade report card's "risk = buy price down to the first stop"
  count each holding at its stop; the risk sheet says so for the first. The stock card and chart draw the stop with no word on the
  hard stop. A download gives `STOP_LOSS` for both a hard-stop and a close-check sale; the trade check tells them apart.
- **The backtest** judges every stop on the day's close and has no hard stop; with the switch on its warning says so.
- **A start with the settings unread** runs with the switch off (stops act at each check) until the settings are read; a holding that
  was waiting under its stop is then sold on it. The Settings hint says so.
- **`docs/FINAL_SET_V1_3.md` is not changed**: no live number moves while the switch is off. Switching it on makes that page's
  Momentum stop paragraph and its "total risk at stop" row incomplete; a new page version is the owner's word at that time.
- **Forward-validation record**: the two new settings are part of the settings fingerprint, so trades open across this deploy count
  once under "settings changed" though no rule changed; each later flip of the switch starts a new group, as any setting does.
- **Two new timed looks** (15:23 and 15:27 IST, weekdays) exist with the switch off too; each reads the switch and returns.
- **The risk sheet gives no rupee figure for the extra distance**, only the count and the distance in words. The count includes a
  holding whose trailing stop stands above its hard stop (the sentence says so); the page does not work out which those are.

## Tests and checks

- `trading/tests/test_stop_on_close_2026_12_24.py` and `web/tests/test_stop_on_close_page_2026_12_24.py`: the rule alone (who is covered,
  the hard stop for an unmoved, a raised and a lowered stop, no number = the stop acts as before, the clock to the second, the copy and
  the write-back, the closed-market state, a close that could not be judged, the same answers as the sealed exit code on a grid of
  prices); the engine on a fixed clock with the switch off (sold at once, the main loop's hold and after-hours records unchanged) and
  on (not sold at 10:00, one wait line a day, sold at the hard stop, sold at the 15:20 check, 15:14:59 against 15:15:00, trail, score
  floor, holding limit and target still sell under the stop, Ocean and the other segments unchanged, a day's close under the stop still
  sold the next check with the same reason as with the switch off, a missing bar or a failed read = the plain stop, each of those
  with a delayed quote that expires, the order of the bounded bar fetch over two passes with another segment in the book, a holding
  bought today waits, no add under the stop, the danger half sale, the record out of session with and without the bar, which stops
  a close check judged (a price above the stop, a sale by either seller, a refused sale of any rule, an old real-time price, no
  price, a price under the stop that no sale may use in the early check and at each of the exit loop's three exits, a close row S5
  flags whose mark no longer says so at each of those exits, a stop hit in a pass that then breaks off, a decided close with a
  failed read or after a note by another route, a mark of an older session, the exit loop's own note, nothing asked with the
  switch off), the holding's own mark (an older session, a lowered stop, a name bought again), the screens' reading (a holding
  bought since, a reading taken with the switch off), a fault leaves the
  plain stop, switched off again = sold at the next check); both stop sellers go through the view; the pages (one engine read a
  page, the closed market, the unread close in the day and in the close check, what the engine then does when the next check reads
  it, a close that decided, before any check has read the last close (every in-day text, the cell and its title; not for a holding bought
  since), a price that is not live (each text), the closed market with a decided close on a rendered page, the trailing stop above the hard stop, the close check, a narrow stop, a met
  hard stop or trailing stop after hours), the risk sheet's sentence on a real page, the New strategy block on a real page, the
  Den, the health page, the trade check, the decision page of a second-stop-check sale, a stored value and a factory reset; the
  real rotation (its last category ending at 15:23, stopped early, a check that judged nothing, the owner's mode restored first,
  market hours), the real 15:20 check with no quotes or with a refused sale followed by the late look, the real checks of 15:16 and
  15:20 and the late look for a close that decided after a note, and a late look that waited behind a running check.
- Independent review: eight rounds on 24 and 25 Dec 2026, each on the fixes of the round before (round 1: three readers and a
  checker; rounds 2 to 8: two readers and a checker who tried to refute every point). Rounds 1 to 3 found 14, 16 and 17 points.
  Rounds 4 to 8 found no wrong sale and no change with the switch off: the readers compared 80, 40, 60, 150 and 200 random books
  of mixed segments, over several checks each, with the code before part 8 and found the same trades, holdings, journal, cash and
  fetches. Their switch-on points (13, 10, 11, 11 and 4) grew narrower each round; every upheld one is fixed and tested, or
  stated under Limits. Round 8, the confirming round, found no fault opened by the last fixes and nothing blocking: its points
  were three sentences of this record and one test line.
- Mutation check: 224 of 224 one-line breakages of the row's code are caught by its two test files. Full local suite 6,919 passed, none failed, in three parts and in GitHub's own order.

## Deployment

PR damandamanaulakh-tech/MARS#296 (Shipment set 2, eight parts: NEW-45, 46, 47, 49, 50, 51, 52, 54) squash-merged 06:34 IST
25 Dec 2026 under the owner's orders of 24 Dec ("ship set 2 after New strategy once all 12 checks pass"; "build part 8 switched
off and ship it with set 2"). All 12 CI checks passed on 8193a4c at 03:14 IST; full local suite 6,919 passed on 25 Dec IST, in
three parts and in GitHub's own order; part 8's breakage check ran again on the merged tree, 224 of 224. Merged: write_error
None, pending exports 0, no job running, market closed (25 December is a holiday). Main = `e964897a464e630e32793a3158ee91f68e63dfc8`.
Live 06:36 IST: `/healthz` `build_commit` = `e964897a464e630e32793a3158ee91f68e63dfc8`, book save confirmed 06:35:56 IST by the new process, write_error None,
pending exports 0, `stop_on_close` false. Runtime proof of the switch is the owner's: it is off, and nothing changes until they turn it on in MARS Den.
