# NEW-43 — "New strategy": change a floor or a limit, test it on your closed trades, use it with one click (A20 / A21)

MARS Upgrade Table rows A20 and A21. The owner, 2-3 Dec 2026: "keep changing the floor of parameters, like score from 62 to 58 ... Show it under Closed Trades
below 'Win / loss by segment', header 'New strategy'. It must have a press button and run"; "in rupees"; "in the evening ... rerun having all those parameters
in hand ... and deliver as new rule"; "It only suggests. A suggestion becomes a rule only after it passes on trades it never saw ... when I say yes, on one
click there. ADD TO MARS DEN"; "Yes, with an Undo". 23 Dec 2026: "Keep shipping the pending approved".

## Changes

- **New strategy, under Closed Trades (owner only; the shared viewer login does not get the section).** Choose a segment, a score range and up to three more readings, each at least / at most any number, and
  press Run. It shows in rupees after charges: the closed trades the change would have left out (winners too), and, for a floor below today's, what the
  stocks it would have added made. Run changes nothing.
- **What can be limited:** the score, its twelve parts, the two volume readings, the 20-session return and rank, the ASH08 score and the 34 candle structures
  (with "breakout" and "urr"): the readings the scan itself makes of each stock. Not the timing gate or "up over 6 months": no stock is bought without
  them, so no closed trade can show what a limit on them would do.
- **The test.** The trades are split at the middle buying day; a trade bought in the older half and sold in the newer is in neither. A change passes only if
  in BOTH halves there are at least 30 winners, 30 losers and 40 buying days, money is saved, and more is saved than by 90 of 100 random picks of as many
  trades. Added stocks must have made money in both halves, with as many trades. These numbers are the ones the owner approved; they are choices, not
  measurements. A change is judged only on the trades that today's floor and the limits already in use would still buy, and on those that have the
  reading; the page says how many were not counted.
- **The evening search (18:52, Monday to Friday)** only suggests. Every reading of the closed trades is tried as a limit on the older half; the best three are
  tested on the newer half, at 97 of 100 because three are tried. What passes is frozen and waits: it is tested once more, on trades bought AFTER the day it
  was found, with the same numbers, and at least 10 of those must be trades it would have left out. Reason: the search meets almost the same trades every
  evening, so within months luck alone would pass something. In made-up books of pure luck, searched through 180 days, 23 limits were suggested and none
  passed. The page shows how far each is; the journal says when one is suggested (`NEW_STRATEGY_SUGGESTED`), passes (`NEW_STRATEGY_FOUND`) or is
  dropped (`NEW_STRATEGY_DROPPED`). At most three wait per segment.
  - The trades that suggested a limit never prove it, nor another limit on the same end of that reading. From that evening on, each new end of a change needs
    the trades bought since every suggestion there, also when that was dropped, came to rest, or passed itself. The only exceptions: the very limit of a
    suggestion that did pass on them, and a lower score floor, which is judged on stocks the search never saw. An end that is in force already needs nothing, and
    is neither shown, tested nor stored again: a looser limit typed beside a tighter one would otherwise hold, untested, once the tighter one is undone. An
    end that can refuse nothing ("score 80 to 100") is no limit. When the suggestions cannot be read, no Run passes.
  - One that passed stays until trades it would have left out turn against it. One that waits is dropped when the later trades speak against it; when hardly
    any trade of 120 buying days could judge it, it goes on waiting but no longer takes one of the three places. One that the floor or the limits in force
    already cover rests, and is there again after Undo; a floor that a later one replaced is not in force. None is ever deleted.
  - While Intraday buying is off no find is made there, and one from before stands still; the page says so.
- **"Cannot tell".** A half in which the change would have left out fewer than 10 trades, and which does not pass, proves nothing either way; the Run says so
  unless something else in it failed. It happens after a limit has been in use for a while: it kept away the trades that could judge it. The same for a
  new limit typed beside a lower floor that would have left out no closed trade: it needs its own proof, because it holds for the ordinary buys too.
- **"Yes, use this"** appears only on a change that passes, and the test is run again on the click. The limits hold from that segment's next scan. A new
  floor is used in place of the one in Settings while it is in use (the last one put to use counts), and every screen shows it; the size of a buy is
  still counted from the floor in Settings, so no other buy changes size. A stock at or below that floor, let in by a lower one, is bought at the smallest
  size (Rs 1.5 lakh), after that segment's other picks, and that pass sells nothing held to pay for it. Journal `NEW_STRATEGY_IN_USE`, and
  `NEW_STRATEGY_BLOCKED` with the stocks refused.
- **Read first, bought after.** The limits are among the owner's stored settings. After a start-up on which the database did not hand those over, nothing
  is bought until they are in use (row S54, NEW-48: the general rule, for floors, switches and limits alike). Until then Run, "Yes, use this", Undo, "Store
  again" and the evening search do nothing and say why, and the page and MARS Den say that the stored limits are not read yet.
- The evening search, "Store again" and a click on Undo wait for each other, so an undone limit cannot come back into the scan. When only the owner's limits
  refused the stocks, the dashboard and the phone name them as the reason. A factory reset that ends limits is written in the journal
  (`NEW_STRATEGY_RESET`).
- **Undo** is on the same page and in MARS Den. "Reset to factory defaults" ends every limit too. When the database does not confirm a change, the page says
  so and offers "Store again"; the app tries again every minute, so that a restart later does not bring back what was undone. For four minutes after a save that
  was given up it also compares the stored limits with those in use: that write may still land, over a newer one.
  - Limits put to use with one click were tested together, so Undo of one ends the others of that click too; the list says so beside the button.
  - A floor lower than the one it replaced lets stocks in, and was tested on what the limits in use let through. Undo of a limit that was in use before it
    therefore ends that floor too, also when a later, tighter limit covers it: the list says so beside the button, and the journal names it
    (`ended_with_it`).
  - When the segment's limits, floor, stop or target are no longer those the change was tested with (one undone, put to use or saved in Settings on another page
    meanwhile, or a start-up that could not read the stored ones), it is not used, the page says why, and the next Run is read with the right ones. For a lower floor the other segments'
    limits count too, because the added stocks are weighed against their real buys.
- **The record behind it.** After every pass that could buy (the rotation, the Scan button) the exact readings of all its stocks are stored, about 50 KB a
  pass, 500 days; a 5-minute Intraday pass stores the stocks it bought. A trade is read from the pass that opened it, never from another. Trades whose buy
  record has moved out of the book are read from the database.
- **The 5-minute Intraday pass** now ranks its stocks by 20-session return as the ordinary pass does, so that a limit on the rank holds in it too.

## Not counted, and said on the page

The owner's own buys and sales, book-wide sales (kill switch, drawdown steps, one-time orders), Ocean, a trade with no segment on record, a buy still partly
held, and a trade with no buy record.

## Limits

- Refused stocks are known only from the day this goes live: a lower floor cannot pass before the stored passes hold enough of them, some months from now.
- For trades bought before it, only the score, its parts and the volume readings are known; a limit on a candle leaves them out and says how many.
- **What a lower floor costs elsewhere.** A stock bought early this way stays at the smallest size when its score rises later; where the app really bought it
  while the added one would have been held, the Run takes that trade's result off, but only if today's limits and this very change would still let that buy
  in, and its segment buys at all (Intraday is off). The added buys use cash and stocks that segments scanned later in the
  same rotation would have had, and a later segment short of cash may then sell a holding near its target, as rotation always does. The Run does not count
  that; the page says so beside the button. Lowered from a raised floor that is still above the one in Settings, the added stocks are bought at their
  normal size, not at the Rs 1.5 lakh the Run counts; the page says that too.
- A limit put to use beside another was tested on the trades the other one let through. After Undo of that other one it also judges stocks it was never
  tested on. It can only refuse them, never let one in, so it stays in use.
- A lower floor is weighed against the other segments' buys as their limits stood on that day. A limit put to use there later is not read back into it.
- **A floor under the segment's own sell score is refused** (45; Momentum and Intraday 40): its stocks would be sold again at the next check.
- About 1 useless limit in 100 passes the Run by luck (11 of 1,200 in made-up books); the page says so under every pass.
- **A lower floor for Intraday cannot be tested**, and the page says so: its readings come from bars after the day's opening, and only daily prices are kept.
  Followed from the opening, prices without any direction showed a profit of Rs 5 lakh.
- Added stocks are followed on daily prices from that day's opening at Rs 1.5 lakh each. A stock held at the time, one without the volume spike where the
  segment asks for it, one under the scan's turnover rule, and one the three-formula filter refuses while that is on, are left out. Cash, sector limits, the market gates, valuation targets, news and danger exits
  and the score's decay are not counted; when a day touches both stop and target, the stop is taken first.
- The backtest page does not know these limits.
- Losing Intraday trades the owner had removed from the book (1 December) are not in Intraday's record, so its past looks better than it was.
- A reading that is missing for a stock refuses nothing, and the buy's record says it was not read. The owner's own BUY button is not limited.

## Money impact

None until "Yes, use this" is pressed; then it changes which stocks that segment buys, and with a lower floor what cash and stocks are left for the segments scanned after it. No other size, no
stop and no target changes.

## Tests

`trading/tests/test_entry_rules_2026_12_23.py` (56) and `web/tests/test_new_strategy_2026_12_23.py` (112): among them real scan buys under a higher and a lower
floor, a real 5-minute pass, a real sale, a record read back from the database, made-up books of pure luck searched as they grow, and a planted limit the
search does find. One test judges 400 plays of random uses and undos stock by stock: nothing under the segment's own floor is let in that no test saw. One test plays random evenings, Runs, uses, undos and restarts over a growing book and checks the rule above, and that what is stored is exactly what was tested, after each (62 books). Mutation check: 236 of 236 guards caught, 37 of 37 in the fixes of 24 December and 9 of 9 in the last ones. Eleven independent reviews: the first, 21 points, 20 upheld (18 separate); the second, 15 points, all
upheld (14 separate); the third to eleventh, each only of the fixes before it, 8, 7, 5, 5, 5, 4, 3, 3 and 2 points, all upheld but two. A twelfth review, 24 Dec, by two fresh
readers and a skeptic, read the whole life of a limit from the page to the scan and back: 10 points, 9 upheld, none severe, all fixed (see "Read first,
bought after"). All are fixed or, where the effect is the rule itself,
said on the page. The most serious: a floor written into Settings also changed the size of every buy in the segment (11% at 58 for 62); the evening search was
sure to offer a lucky limit within months; a lower floor could pass while it kept the segment from its own full-size buys of the same stocks; that deduction
also took off old losers today's limits already refuse, so a losing floor could pass; and a floor that had been replaced still hid finds, which could then be
used without waiting. A thirteenth reading, 24 Dec, by a fresh reader and a skeptic: 11 points, all upheld. The serious ones are older than this row and are row S54's; the rest are fixed here.
A fourteenth, the same day, by a fresh reader of those fixes: 7 points, reproduced one by one, all fixed. Three were serious: "Store again" on a database that never answers
held the lock every exit check needs; an Undo the database did not take waited for the evening and came back at a restart before it; a change could be used after a floor
or stop was saved between its test and the click. Breakage check of these fixes: 13 of 13.
A fifteenth, of those fixes again: 5 points, all fixed; none could lose money in ordinary use. The main ones: a save given up after 20 seconds could land later and undo a newer one,
and on a very slow database the retry never finished. Breakage check: 16 of 16.
Full suite pending.

## Deployment

PR damandamanaulakh-tech/MARS#295 squash-merged 01:36 IST 25 Dec 2026 under the owner's order of 24 Dec ("ship New strategy
after S7 part 2 once all 12 checks pass"). The first run of its checks (head f81e50f, 00:12 IST 25 Dec) failed on one older
test, `web/tests/test_startup_settings_2026_12_24.py::test_a_try_that_could_not_buy_is_not_used_up` (row S54, on main since
PR #289): it took the date owed from the real clock and "today" from a clock fixed at 24 Dec, so it passed on 24 December
India time only. The test was fixed in this PR (6ef01e4, test only). All 12 CI checks passed on 6ef01e4 at 01:35 IST; full
local suite 6,512 passed on 25 Dec IST, in three parts and in GitHub's own order. Merged: write_error None, pending exports 0, no job running (after midnight, market closed). Main = `134e297a0b1b58b7fd635dc0a7e1e0112232d993`.
Live 01:38 IST: `/healthz` `build_commit` = `134e297a0b1b58b7fd635dc0a7e1e0112232d993`, book save confirmed 01:37:54 IST by the new process,
write_error None, pending exports 0. Runtime proof is the owner's first Run on the New strategy page and the first evening
search at 18:52 IST.
