# Row S53 (OWN-STOPRESET-01): one-time reset of stops the old danger code narrowed below the entry width

Owner, 22 Dec 2026: "Add a reset row" (asked after rows S25+S26: the fix stops NEW narrowing; stops the old
code had already narrowed stay narrow, because the danger layer never lowers a stop).

## Problem

Before row S25 went live (22 Dec 2026, 15:03 IST) a danger tighten read the stop width "accepted at entry"
off the CURRENT stop. After a first tighten had lifted the stop, that width read smaller - 0 once the stop
was above the buy price - and the next tighten's leash fell to the 2.5% / category floor (traced 12% -> 5%).
Those holdings carry a stop closer to the price than the risk accepted at the buy, so an ordinary dip sells
them where the entry-width leash would have held.

This row repairs THAT rule's narrowing (5 Oct - 22 Dec: a first tighten at the entry width, a later one
narrower). The still older leash rules (2.5% until 16 Sep, then the live mode's stop until 4 Oct) could
narrow a stop at its FIRST tighten; such a holding fails the first-tighten proof and is listed, not reset
(Known limits).

## Change

A ONE-TIME step, on the live book only.

- Rule (`trading/stop_reset.py`, pure): for each non-intraday holding whose levels were moved,
  1. PROVE the record: its DANGER_TIGHTEN journal lines since the buy, in time order, must reproduce
     today's stop (each line consistent with itself, each stop above the one before, the last equal to
     the stop now), and the first tighten must not be narrower than the entry width on record. THE
     CHAIN: no tighten may use a leash narrower than the width between the buy price and the stop of the
     line before it (neither the old nor the fixed code ever did) - a narrower one means a tighten in
     between is missing from what was read. THE SECOND WITNESS: the holding's own two logs - the
     stop-move log (kept since 9 Dec, newest 64 rows) and the amendment rows (kept since 12 Nov; their
     8 KB cap leaves the newest one or two danger tightens) - must agree: every danger tighten in them
     has its journal line, and nothing else
     moved the stop once the tightening began. A split or bonus, a dividend, a pyramid add or a
     corrected buy price = not replayed (a corrected buy price is read from the fill record and from
     the owner's TRADE_PRICE_CORRECTED journal lines of the holding; those lines are never folded as
     copies of one another). The entry width must come from a record of the
     entry itself: the fill, or the owner's ticket. Two prices are "the same" only when they are the same
     to the paisa (114.00 is not 114.01).
  2. REPLAY with the fixed leash: at each tighten that WAS narrower than the entry width, the stop the
     fixed code would have set is price x (1 - entry width); a tighten that was not narrower keeps its own
     recorded stop; an "existing stop already tighter" alert is replayed with max(its leash, entry width)
     (a leash that is the entry width rounded to two decimals is replayed with the width itself; a
     category floor a hair above the width is kept as the floor).
  3. WRITE only when the replay is below today's stop by 5 paise or more, compared to the paisa. A
     replay that comes out above today's stop is never written: the holding is listed. (The replay
     starts at the entry stop and only rises, so it is never below the entry stop.)
- A holding that fails any proof is LISTED with its reason and left exactly as it is.
- Apply (`web/stop_reset_apply.py`): stop lowered, `custom_levels` kept, target / trail peak / quantity
  untouched; one STOP_RESET amendment on the holding's record (and its stop-move log; the Trade check
  words it "the one-time stop reset of 22 Dec moved the stop down to the entry-width leash"), which also
  writes one TRADE_AMENDMENT journal line per reset holding; ONE journal line `STOP_RESET`: its words
  name the first 15 resets (old -> new) and the first 15 listed holdings with their reasons, and its
  `detail` text names EVERY one; the phone gets a short line of its own (counts, "Nothing sold.", the
  first six holdings moved, "Full list: Reports > Stop reset.").
- Reports page: once the reset has run, one more download, `stop_reset.csv` - every holding moved (old
  stop, new stop) or left as it is (with the reason in words), written from the stamp saved with the
  book. It stays for good; the journal line itself leaves the journal download once 20,000 newer lines
  are archived (a day or two of trading - fifth review).
  The order is stamped on the book (`owner_orders["stop_reset_2026_12_22"]`), so the
  changes and the "done" mark are saved together or not at all.
- Job (`web.scheduler.stop_reset_job`): 15 minutes after start-up, off the start-up path; reads the danger
  journal strictly from memory, the overflow file and the archive (bounded to the day before the oldest
  tightened holding was bought - `db.find_journal_archive_lines(since=)`); a failed read, a book not loaded
  from the database (or still waiting for a two-book recovery) or a busy book = nothing changed, tried
  again in 15 minutes (8 tries), at 16:05 IST on weekdays and at the next start-up. Under the audit, mode
  and share-action locks; lines written while the archive was read are read again from memory under the
  locks, and when the newest line of the first read has meanwhile been moved out of memory (a save during
  the wait) nothing is judged and the job tries again - a newer danger line may have gone with it. A
  second run that arrives while the first is working finds the order done.
- `/healthz` `stop_reset`: state and counts (no names).

## Money impact

Only DOWN: no stop is raised, so the step cannot cause a sale. A reset holding gets MORE room - the room
the fixed rule gives every holding tightened since 22 Dec. The cost, stated: a reset holding that keeps
falling is sold lower than its old (too tight) stop would have sold it. Nothing else changes: no buy rule,
no target, no size, no other exit.

## Known limits

- Row S26 ("the same daily bar never acts twice") is not replayed - old journal lines carry no bar. The
  full fixed code would have skipped a repeat on a stale bar and may have acted later that day at another
  price, so its stop could sit a little above or below the replay.
- "Already tighter" alert lines are load-bearing since 22 Dec: on a narrowed holding the fixed code
  computes price x (1 - entry width), finds the narrow stop above it and writes an alert; the replay uses
  that price. An alert line that never reached the journal (an archive write refused and the overflow
  file lost in a restart) cannot be detected - the stop is then written lower than the fixed rule would
  have, never below the entry-width leash of the last recorded tighten. A missing TIGHTEN line is caught
  wherever it could change the result (it breaks the reproduction, the chain, or one of the holding's
  own two logs), with one exception: a lost MIDDLE line that is in neither log (the stop log keeps the
  newest 64 moves since 9 Dec; the amendment rows exist since 12 Nov but their 8 KB cap leaves only the
  newest one or two danger tightens, so for a middle line from before 9 Dec the chain is in practice
  the only witness - fifth review), when the NEXT line's
  leash still covers the gap between the buy price and the stop before the lost line - a stop at or
  above the buy price is the plain case of that, but the stops may also sit below it (fourth review).
  While the category floor is the same on every line such a line cannot change the replay (the later,
  higher price decides; checked on 60,000 random histories by the second reviewer and again on 150,000
  by the fourth: no case differed from the fixed code). If the floor on the LOST line was larger than
  on the next one (the category stop was edited between two tightens, or - before 4 Oct - the app's
  live mode was another one), the replay can land lower than the fixed code would hold (Rs 44 on a
  Rs 1,187 stop in the second critic's example; Rs 2.38 on a Rs 66.78 stop in the fourth's). It needs a
  lost journal line, a floor change at that very line, and that line gone from both of the holding's
  own logs.
- A healthy holding can, rarely, be listed "the replay came out above today's stop": an "already
  tighter" alert whose rounded leash equals the entry width's own rounding although the leash was a
  category floor a hair above the width, at the price of the deciding tighten. Nothing is changed for
  it (the fourth reviewer met the wider form of this 9 times in 510,000 histories; the common form is
  fixed).
- Holdings with a split / bonus, dividend, pyramid add or corrected buy price are listed, not replayed.
  They keep their narrow stop until the owner decides (Reports > Stop reset names each, with the reason).
- A holding whose FIRST tighten was made before 5 Oct under the older leash rules (see Problem), ticket
  or not, is listed "the entry width on record does not match its first tighten" and keeps its stop.
  Expected few: the book was nearly empty in mid-September.
- An alert line keeps its leash to 0.01 of a percent. A category stop typed to a THIRD decimal of a
  percent (12.126%; not possible from the Settings box, which steps by 0.5) could make the replay of an
  alert land up to 0.005% of the price below the fixed code (Rs 1 at Rs 20,000) with no line lost.
- If the job's own book save does not land and the app restarts before a later save does, the job runs
  again from the old stops - as designed - but a holding it had reset, and which the danger layer
  tightened in between, is then listed (its journal now shows that extra tighten) and keeps its narrow
  stop; the owner may also see the reset's journal line and phone message twice. It needs a refused
  save at the job, a tighten on a reset holding and a restart before the next good save.
- HOLDINGS BOUGHT BEFORE 12 NOV (before the app recorded each buy's stop) WITH NO OWNER TICKET ARE ALL
  LISTED "its entry stop width is not on record" and keep their stop - how many, the journal line says.
  The live danger code reads a width for them off the stop before their first recorded move; that is
  the entry stop only if no tighten came earlier, and the journal cannot prove it (a lost early line
  looks the same). A version that accepted it when the journal agreed was built after the second
  review and taken out after the third: in a model of such holdings it reset about 1 in 100, and it
  could reset on a width that was not the entry width. Reading the entry stop of older holdings from
  their BUY journal line would be its own row.
- The holding's own stop-move log exists since 9 Dec and its amendment rows since 12 Nov, each keeping
  its newest rows; for tightens older than both, or trimmed out of both, the journal lines and the
  chain are the only witnesses.

## Independent review (22 Dec: a rule lens, a job/apply lens, then a skeptic-critic)

Before any code, the first design was attacked by three reviewers (23 of 25 findings upheld) and
replaced. On the built code: 9 findings, all upheld by the critic, all fixed with tests - a missing
MIDDLE tighten line passed every proof and gave a stop Rs 2.64 too low in the example (the chain check
and the second witness); a fixed-code alert was replayed with its rounded leash (a few paise low); a
danger line written and moved out of memory while the job waited for the book was never read (the
"journal moved" retry); the phone line was cut at 60 characters before the first holding; the Trade
check printed the raw code STOP_RESET; the guards against two runs meeting and against a pending
two-book recovery had no test; two sentences of this record were not exact (row S26; how common the
alert lines are). No finding raised a stop, changed a holding without proof or ran the step twice.

## Second review (22 Dec: a reviewer on the fixes and the whole rule, then a skeptic-critic)

Six points, none of them a raise, a second run or a change without proof; all fixed or stated. Fixed with
tests: a healthy ticket holding on a share under about Rs 40 was listed on paisa rounding (a width read
from the ticket note now gets half a paisa on the buy price of room); the phone line could lose its last
words (shorter text, wider cut); holdings bought before entry records were ALL listed although the live
danger code reads and uses their width (accepted when the journal confirmed it - TAKEN OUT AGAIN after
the third review, below); a ticket
holding whose own stop log shows a danger tighten the journal read did not return was skipped silently
(listed now). Stated under Known limits: a missing middle tighten is caught only where it could change the
result, and the one exception to that. The reviewer's 60,000 and the critic's 30,000 random histories (old
code, then fixed code, alerts, tickets): every reset equalled a simulation of the fixed code to the paisa
and none raised a stop.

## Third review (22 Dec: a reviewer and a skeptic-critic on the second review's fixes)

Seven points, all upheld; none a raise or a second run. Fixed with tests: (1) one paisa counted as "the
same stop" - a fixed-code tighten that lifted the stop by a paisa and whose journal line was lost passed
the reproduction and was skipped in the stop log, and the stop was written Rs 8.41 under what the fixed
code itself had set (prices are now equal only to the paisa); (2) a corrected buy price on a holding
with no fill record was replayed - on an owner ticket bought before 12 Nov the stop landed Rs 4.50 under
the fixed code's level with no line lost (the owner's correction lines are read; such a holding is
listed); (3) a ticket holding whose full record shows a danger tighten from before the stop log began
was still skipped silently (listed now). TAKEN OUT: the second review's acceptance of holdings bought
before entry records - it could reset on a width the journal did not confirm (a one-paisa coincidence; a
lost early tighten line) and reached about 1 in 100 of such holdings; they are all listed again (Known
limits). The critic's walk of the apply step found no gap: after a reset the live danger code reads the
same width, neither re-narrows nor lowers the stop, and the overdue-stop watchdog cannot sell on the
lowered stop.

## Fourth review (23 Dec: a reviewer and a skeptic-critic on the third review's fixes)

Fifteen points (5 + 10, several the same case from two sides), every one reproduced; none a raise or a
second run. Fixed with tests that fail on the code before: (1) HIGH - the third review's correction
lines were folded "one per time, action, price", and a correction line has no price: when the owner's
one tap corrected a closed trade and the held one of the same stock, the held one's line was dropped as
a copy whenever the closed one came first (always in memory, about half the time from the archive), and
the ticket holding of review 3 was again reset Rs 4.50 under the fixed code (correction lines are never
folded now; the job test sends both orders through the real job); (2) a category floor a hair above the
entry width on an alert line was read as the width and a healthy holding was listed (the leash is the
width only when it is the width's own rounding); (3) the amendment rows on the holding were a witness
only when the journal had no tighten line at all - they are read in every case now, which closes the
lost-middle-line exception for every tighten still in them; (4) a stop exactly 5 paise above the replay
was written at some prices and not at others (compared to the paisa now); (5) the journal words name 15
holdings and the rest could be read nowhere (every name is in the line's detail, a column of the
download). Removed: two guards no input could reach ("replay below the entry stop", "replay not a
price"). Corrected in this record: the wording of the lost-middle-line limit (the stops around it may
also sit below the buy price), "5 paise or more", "the journal line names each", the witnesses for older
tightens, and the Tests section. Checked and found clean by both: every writer of a stop or a buy price
is covered by a listed reason; no path to a raised stop or a second run; the archive's time bound is
right for correction lines; the lock order matches the owner's correction route.

## Fifth review (23 Dec: a reviewer and a skeptic-critic on the fourth review's fixes)

No finding that raises a stop, runs the step twice or writes a stop below the fixed code's without a lost
line. Fifteen points again (6 + 9), all coverage or wording; every one checked. Done: the full list no
longer depends on the journal download (Reports > Stop reset, from the stamp saved with the book; the
phone line and the journal words point there); a negative price is refused by a test of its own; one
unrealistic test line replaced. Stated under Problem / Known limits: narrowings made by the leash rules
from before 5 Oct are listed, not reset; the failed-save-and-restart case; a category stop with a third
decimal; and the true reach of the amendment rows (one or two tightens, not 32 - the fourth review's
fix (3) is harmless but closes little). Both reviewers re-ran wide random searches on the round-4 code:
120,000 complete histories (18,291 resets, none above the old stop, none more than a paisa per Rs 100
from a simulation of the fixed code), 951,445 alert lines (no step more than a paisa below the fixed
code with floors of up to two decimals), one line dropped at a time over 866,996 runs (no reset below
the fixed code outside the stated limit). The critic's proposal for a wider cover - read the entry stop
of holdings bought before 12 Nov from their own BUY journal line, so they can be reset too - changes
who is reset and is its own row.

## Tests

`trading/tests/test_stop_reset_2026_12_22.py` (26): the reset; an untouched holding; rounding of the
recorded leash; skips; owner tickets; every "listed" reason; untrusted widths; records that do not
reproduce the stop; a missing middle tighten (the chain); the holding's own stop log as second witness;
alerts of the old code, of alert week and of the fixed code since 22 Dec; an alert whose rounded leash is
the entry width; a cheap share on a ticket note; a holding bought before entry records (listed); one
paisa is not the same stop; a corrected buy price read from the journal; a ticket holding with an
unexplained tighten in either of its own logs; the holding's own lines only; the write check; 600 random
price paths on which the replay is compared with a simulation of the fixed code (never above the old
stop, never below the entry stop); and (fourth review) a held stock's correction line beside a closed
trade's at the same time, in both orders; a category floor a hair above the width on an alert; a replay
above today's stop is listed, never written; the amendment rows as a witness (and the stated limit,
pinned); 5 paise to the paisa. Every "listed" reason of the rule has a behaviour test.
`web/tests/test_stop_reset_job_2026_12_22.py` (19 functions, 24 cases): apply (the holding, its record, the journal
line, the stamp); a holding that cannot be judged or applied is left whole; a stop that moved meanwhile;
the job reads the three journal copies, applies once and saves; nothing to do; unreadable journal / no
database / book not from the database / recovery pending / busy book change nothing and try again; no
database configured; a refused save; a tighten written during the read; lines moved out of memory during
the read; a second run arriving meanwhile; the start-up slot; `/healthz`; the phone line through the
real push and the Trade check words; the archive's time bound; (fourth review) correction lines through
the real job in both orders; every name readable in the journal download with 17 resets and 18 listed;
(fifth review) the Reports download: absent before the reset, all 35 rows after it with the journal line
gone, served only to a signed-in owner.
Mutation check: 105 of 105 guards caught. Whole queue (S31 to S53) full suite: 5,393 passed on the fifth
review's code (23 Dec).

## Deployment

PR damandamanaulakh-tech/MARS#274 squash-merged 10:02 IST 23 Dec 2026. The change list was shown on 22 and 23 Dec; the owner
answered "Ship S53 once its 12 checks pass?" with "Keep shipping the pending approved" (23 Dec). All 12 CI checks passed on
de49341, the 09:20 rotation was complete, the 10:00 exit check had saved (10:01 IST), write_error None, pending exports 0.
Main = `6eb73c03be1aeeeb40630c8394de3ba764c06e8d`. Live 10:03 IST: `/healthz` `build_commit` = `6eb73c03be1aeeeb40630c8394de3ba764c06e8d`, book save confirmed 10:03:33 IST by the new
process, write_error None, pending exports 0, `stop_reset` "not_run" (it waits 15 minutes after start-up). The step's own
result is recorded with the next row's deploy.

### The one-time step, 23 Dec 2026

Ran once at 10:19:17 IST, about 16 minutes after start-up. `/healthz` `stop_reset`: state "done", **16 stops moved back down to the entry width,
1 holding listed and left as it was, 28 not affected**. The book was saved at 10:19:23 IST, write_error None. The names and both stop levels
are in Reports > Stop reset. A restart does not run it again: after the 11:22 IST restart the state still reads "done".
