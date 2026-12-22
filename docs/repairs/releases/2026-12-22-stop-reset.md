# Row S53 (OWN-STOPRESET-01): one-time reset of stops the old danger code narrowed below the entry width

Owner, 22 Dec 2026: "Add a reset row" (asked after rows S25+S26: the fix stops NEW narrowing; stops the old
code had already narrowed stay narrow, because the danger layer never lowers a stop).

## Problem

Before row S25 went live (22 Dec 2026, 15:03 IST) a danger tighten read the stop width "accepted at entry"
off the CURRENT stop. After a first tighten had lifted the stop, that width read smaller - 0 once the stop
was above the buy price - and the next tighten's leash fell to the 2.5% / category floor (traced 12% -> 5%).
Those holdings carry a stop closer to the price than the risk accepted at the buy, so an ordinary dip sells
them where the entry-width leash would have held.

## Change

A ONE-TIME step, on the live book only.

- Rule (`trading/stop_reset.py`, pure): for each non-intraday holding whose levels were moved,
  1. PROVE the record: its DANGER_TIGHTEN journal lines since the buy, in time order, must reproduce
     today's stop (each line consistent with itself, each stop above the one before, the last equal to
     the stop now), and the first tighten must not be narrower than the entry width on record. THE
     CHAIN: no tighten may use a leash narrower than the width between the buy price and the stop of the
     line before it (neither the old nor the fixed code ever did) - a narrower one means a tighten in
     between is missing from what was read. THE SECOND WITNESS: the holding's own stop-move log (kept
     since 9 Dec) must agree - every danger tighten in it has its journal line, and nothing else moved
     the stop once the tightening began. A split or bonus, a dividend, a pyramid add or a corrected buy
     price = not replayed (a corrected buy price is read from the fill record and from the owner's
     TRADE_PRICE_CORRECTED journal lines of the holding). The entry width must come from a record of the
     entry itself: the fill, or the owner's ticket. Two prices are "the same" only when they are the same
     to the paisa (114.00 is not 114.01).
  2. REPLAY with the fixed leash: at each tighten that WAS narrower than the entry width, the stop the
     fixed code would have set is price x (1 - entry width); a tighten that was not narrower keeps its own
     recorded stop; an "existing stop already tighter" alert is replayed with max(its leash, entry width)
     (a leash that is the entry width rounded to two decimals is replayed with the width itself).
  3. WRITE only when the replay is below today's stop by 5 paise or more and not below the entry stop.
- A holding that fails any proof is LISTED with its reason and left exactly as it is.
- Apply (`web/stop_reset_apply.py`): stop lowered, `custom_levels` kept, target / trail peak / quantity
  untouched; one STOP_RESET amendment on the holding's record (and its stop-move log; the Trade check
  words it "the one-time stop reset of 22 Dec moved the stop down to the entry-width leash"); ONE journal
  line `STOP_RESET` in plain words with every reset (old -> new) and every listed holding with its
  reason; the phone gets a short line of its own (counts, then the first holdings moved, "Nothing sold").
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
  wherever it could change the result (it breaks the reproduction, the chain, or the holding's own stop
  log), with one exception: a lost middle line between two stops already above the buy price, from before
  the stop log began on 9 Dec. While the category floor is the same on every line such a line cannot
  change the replay (the later, higher price decides; checked on 60,000 random histories by the second
  reviewer: no case differed from the fixed code). If the floor on the LOST line was different from its
  neighbours' (the category stop was edited between two tightens, or - before 4 Oct - the app's live mode
  was another one), the replay can land lower than the fixed code would hold (Rs 44 on a Rs 1,187 stop in
  the critic's example). It needs a lost journal line and a floor change at that very line.
- Holdings with a split / bonus, dividend, pyramid add or corrected buy price are listed, not replayed.
  They keep their narrow stop until the owner decides (the journal line names each).
- HOLDINGS BOUGHT BEFORE 12 NOV (before the app recorded each buy's stop) WITH NO OWNER TICKET ARE ALL
  LISTED "its entry stop width is not on record" and keep their stop - how many, the journal line says.
  The live danger code reads a width for them off the stop before their first recorded move; that is
  the entry stop only if no tighten came earlier, and the journal cannot prove it (a lost early line
  looks the same). A version that accepted it when the journal agreed was built after the second
  review and taken out after the third: in a model of such holdings it reset about 1 in 100, and it
  could reset on a width that was not the entry width. Reading the entry stop of older holdings from
  their BUY journal line would be its own row.
- The holding's own stop-move log exists since 9 Dec and keeps its newest rows; for older tightens the
  journal lines and the chain are the only witnesses.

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

## Tests

`trading/tests/test_stop_reset_2026_12_22.py` (21): the reset; an untouched holding; rounding of the
recorded leash; skips; owner tickets; every "listed" reason; untrusted widths; records that do not
reproduce the stop; a missing middle tighten (the chain); the holding's own stop log as second witness;
alerts of the old code, of alert week and of the fixed code since 22 Dec; an alert whose rounded leash is
the entry width; a cheap share on a ticket note; a holding bought before entry records (listed); one
paisa is not the same stop; a corrected buy price read from the journal; a ticket holding with an
unexplained tighten in either of its own logs; the holding's own lines only; the write check; and 600 random price paths on which the
replay is compared with a simulation of the fixed code (never above the old stop, never below the entry
stop). `web/tests/test_stop_reset_job_2026_12_22.py` (20): apply (the holding, its record, the journal
line, the stamp); a holding that cannot be judged or applied is left whole; a stop that moved meanwhile;
the job reads the three journal copies, applies once and saves; nothing to do; unreadable journal / no
database / book not from the database / recovery pending / busy book change nothing and try again; no
database configured; a refused save; a tighten written during the read; lines moved out of memory during
the read; a second run arriving meanwhile; the start-up slot; `/healthz`; the phone line through the
real push and the Trade check words; the archive's time bound.
Mutation check: 86 of 86 guards caught. Whole queue (S40 to S53) full suite: 5,382 passed on the commit
before the third review's fixes.
