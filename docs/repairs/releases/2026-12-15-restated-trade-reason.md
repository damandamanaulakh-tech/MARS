# CA-03 — a trade restated for a split/bonus reads CORPORATE_ACTION_RESTATED (row S6)

Owner, MARS Upgrade Table row S6 ("A restated trade keeps its old exit reason"): "OK". 14 Dec 2026:
"start S6 next after S36".

## Fault

The owner's trade audit (`/trades?audit=1`, `web/trade_audit.apply_corrections`) restates a closed
trade when a split or bonus fell between its buy and its sell. Under the owner's rule of 21 Oct, the
sell is kept as booked, the buy is restated on the post-action basis (entry ÷ ratio, qty × ratio), and
gross, costs and net are recomputed. The **exit reason was left as booked**.

The owner's 163-trade export (5 Oct–1 Dec 2026) shows the result: **BLSE read STOP_LOSS at +1.86%**
(12,424 shares, 159.65 → 162.62). Its stop fired because the price it was checked against had not been
adjusted for the 06-Oct-2026 split, which halved it. Once restated, the trade made money. The
measured-Kelly check (`trading/measured_kelly.classify`) still read STOP_LOSS as a verdict of the
strategy and counted the trade in the momentum sample.

## Change

- **`ClosedTrade.reason_before`** (new, blank by default; saved in the book and the archive). It holds
  the reason a trade was sold under.
- **The Correct tap**, for a closed restatement only:
  - sets the reason to **`CORPORATE_ACTION_RESTATED`** and keeps the booked reason as
    `reason_before`. On a live trade this happens before its new id is taken: the id carries the
    reason, so it moves with it, as it already moved with the quantity. A trade restated a second time
    keeps the reason it was first sold under.
  - for an archived row, sends both fields through `db.update_trade_prices`. That helper writes no
    reason other than this one.
  - writes `reason_before` / `reason_after` into the TRADE_PRICE_CORRECTED journal line, and names
    both in its "why".
  - A plain price correction (no corporate action) keeps its reason.
- **`measured_kelly.EXCLUDED_REASONS`** lists `CORPORATE_ACTION_RESTATED` with its why. The measured
  Kelly check leaves the trade out and counts it under "excluded".
  - The daily loss halt is not changed: it counts losses when a trade closes, not afterwards.
  - The same-day intraday re-buy block is not changed: since S36 no fill is corrected from the session
    before an ex-date to the session after, so a trade closed today cannot be restated today.
- **The exit-rule check** (`/trades?check=1`, `web/exit_rule_check.check_trade`):
  - judges a relabelled trade on the rule it was sold under, and adds a note saying so. The label alone
    is never "not one of the engine's exit rules" (NOT MET).
  - A relabelled trade whose booked reason was not kept reads CHECK.
- **Screens**:
  - Closed Trades prints "sold as STOP_LOSS" under the label.
  - The trade check prints "(sold as STOP_LOSS)".
  - The trades CSV gains a last column, `reason_before`.
  - The Risk page and the Den name restated exits among the excluded ones.
  - The audit page explains the relabel.
- **Trades restated before this build (BLSE)** are relabelled once, by
  `scheduler.restated_reason_relabel`, run 4 minutes after start-up:
  - It finds them ONLY from the journal's TRADE_PRICE_CORRECTED lines of kind closed that carry a
    corporate action and no `reason_after` (a line this build wrote was relabelled by the tap
    itself). It reads, in this order, a copy of the in-memory journal, the local overflow file and the
    whole archived journal (`db.find_journal_archive_lines`, a filtered read of the archive's `action`
    field, up to 3 minutes, off every lock). A save that moves a line out of memory meanwhile has
    already written it to the archive, which is read afterwards. A read that matches more than 20,000
    lines is refused, never taken as complete.
  - `ca_applied` is not used: a holding that absorbed a split while held carries it too, and its exit
    is real.
  - A live trade is relabelled in the book. An archived row goes through `db.relabel_archived_trade`,
    which keeps the booked reason and never overwrites one already kept.
  - Each relabel writes one TRADE_REASON_RELABELED journal line. Nothing but the reason changes.
    An archived row relabelled by an earlier start-up whose book save (and so its journal line) never
    landed gets its line at the next start-up (`journaled_late`).
  - It runs only on the durable book: a start-up whose first book read was refused works on a
    fallback book that holds none of the live trades.
  - The marker `restated_reason_2026_12_15` is stored only when the journal was read in full, every
    relabel landed and a book save was confirmed (a save is made and checked even when this try changed
    nothing, because a retry finds its own unsaved relabels already in memory). Otherwise the step tries again every 15 minutes (up
    to 8 tries) and at the next start-up. A scan holding the book counts as one of those tries.
  - Beside the marker it keeps the live trades it relabelled (`restated_reason_2026_12_15_live`, with
    their booked reasons). Every later start-up checks the book against it:
    - a trade that reads exactly its booked reason again (a book an older build saved over after a
      failed deploy, as on 28 Sep) is relabelled again, journaled `reapplied: relabel`;
    - a trade that kept the label but lost the booked reason (an older build drops a field it does not
      know) gets it back, journaled `reapplied: restore`;
    - a restatement an older build journaled meanwhile (a line in memory or in the overflow file with
      no `reason_after`) is relabelled as on the first run, and joins the record.
    This check reads no archive and locks the book only when something needs it.
  - It runs after start-up, not inside it: a slow start-up fails Render's health check
    (28 Sep 2026).
  - The "already corrected" guard reads the relabel lines too, so a relabelled trade is still refused
    as already corrected.

## Review (15 Dec)

An independent review (three readers, two skeptics per reader, one completeness critic) returned 13
findings plus one from the critic. 4 were upheld, 8 split one to one and 1 refuted. Every upheld or
split finding was either fixed or answered:

1. **The relabel could store its marker on a fallback book** (start-up after a refused book read):
   every live trade read "not found". It now waits for the durable book.
2. **The archive read was capped at 500 lines, oldest first, and a cut-off read counted as complete.**
   It now reads up to 20,000 lines and refuses more. One skeptic noted the live archive held a single
   TRADE_PRICE_CORRECTED line on 25 Nov; the guard costs nothing.
3. **A line moved from memory to the archive between the two reads was in neither.** Memory is now
   copied first, then the overflow file, then the archive.
4. **An archived row could be relabelled with its journal line lost** (save refused, then a restart).
   The next start-up writes the line, marked late.
5. **The marker was global while a live relabel lives in the book** (critic): an older build saving
   over the book after a failed deploy would undo it for good. The relabelled live trades are kept with
   the marker and checked at every start-up.
6. **Screens, the Kelly reason and the journal said the booked exit "fired on an unadjusted price"**,
   which is not true of every exit (a maximum-hold exit fires on calendar days). They now say the exit
   was booked on figures not adjusted for the split/bonus. As your row says, every restated trade gets
   the label, so a restated maximum-hold trade leaves the sample too.
7. **Tests:**
   - two job paths had no test (no marker after a failed archive write; the busy-book retry);
   - one assertion could not fail (the forced re-price of an archived row);
   - the archived half of "a second restatement keeps the booked reason" was untested.
   All are now tested, and the mutation count below is re-measured.

Refuted: that the archive scan always overruns its time limit (not measured). It runs off every lock,
with a 3-minute limit and in-process retries.

## Review of the fixes (15 Dec)

A second review (two readers, two skeptics) read the fixes. It upheld two findings and split on four,
and refuted two. All six upheld or split findings are fixed:

1. **A retry could store the marker with no confirmed save.** Try 1's save was refused, and try 2 found
   try 1's unsaved relabels in memory as "already" and saved nothing. The step now always makes and
   checks a save before the marker.
2. **The start-up check knew only the stored trades.** A trade an older build restated during a
   failed-deploy window was never relabelled. The check now also reads the in-memory journal and the
   overflow file.
3. **An older build could drop the booked reason and keep the label.** The check now restores it.
4. **A false "journaled late" line could be written** for an archived row that this build's own
   Correct tap had already relabelled. The tap's TRADE_PRICE_CORRECTED line, which carries
   `reason_after`, now counts as the row's journal line.
5. **A line seen in memory and in the archive could be counted twice.** The archive's copy comes back
   without `_id`. Lines are now matched by time and ids, and the live record keeps one entry per trade.
6. **The Tests section said "met"** where a restated trade reads CHECK: its restated levels always
   make the exit-rule check say CHECK. The test now asserts CHECK.

Refuted: a "twin" trade sharing a key with a restated one. A restatement multiplies the quantity, so the
keys differ. The check matches only the exact booked reason anyway.

## What does not change

- Prices, quantities, P&L and cash are untouched.
- Stops, targets and the buy and sell rules are untouched.
- The forward-validation exports already sent keep the reason they were sent with.
- The owner's removed-history list matches trades by a fingerprint that includes the reason. Removed
  trades are not in the book, so the start-up step cannot reach them. An archived row is shown with or
  without that list, so relabelling one changes nothing that is hidden.

## Tests

`web/tests/test_restated_reason_2026_12_15.py`, 42 tests. Each S6 guard is pinned: switching any of 55
of them off turns a test red (55 of 55 mutations caught). They cover:

- a live and an archived restatement relabelled, with the booked reason kept;
- a second restatement that keeps the first booked reason;
- a plain correction that keeps its reason;
- the archive helper writing only the restated reason;
- the measured-Kelly sample with and without the relabel, using the BLSE figures;
- a save round trip, and an old record that reads blank;
- the exit-rule check on the booked rule: the stop fired (CHECK, because the levels were restated),
  it did not fire (NOT MET), and booked reason missing (CHECK);
- the start-up step:
  - relabels BLSE once and leaves prices and cash alone;
  - does not relabel a trade the journal does not name, a plain-fix line or an open-position line;
  - relabels an archived row;
  - reports a failed archive write and a row that cannot be found, and counts a line held in RAM and
    in the archive once;
  - keeps a relabelled trade refused as already corrected;
- the job:
  - stores its marker only after a confirmed save;
  - retries after an unread archive or a refused save;
  - reads the in-memory journal;
  - is scheduled 4 minutes after start-up on its own clock;
- the start-up check: a book an older build saved over, a restatement an older build journaled, a
  dropped booked reason, a twin with another reason left alone, a refused save, a fallback book;
- no marker until a save is confirmed, across retries;
- no false late line after this build's own tap, and a line in memory and the archive counted once;
- the database helpers relabelling once, refusing a cut-off read, and raising when they cannot read;
- Closed Trades, the trade check and the CSV showing the booked reason.

## Deployment

PR #258 was squash-merged on 15 Dec 2026 at 10:16 IST, on the owner's "merge S6 now before S21
start" (an earlier word, "ship S6 once healthz is clean", had been scheduled for after the close).
- Before the merge, at 10:15:55 IST: all twelve CI checks were green on c4f0b36; the live book's last
  save was confirmed at 10:11:37 IST, `write_error` None, pending exports 0; the 09:20 rotation had
  finished 5 of 5 segments. The merge fell between the 10:00 and 10:30 exit checks.
- Main and deployed revision: 475e1fe5244348d7936cbb22ff1a6d03724f44e8.
- `/healthz` at 10:17:52 IST: `build_commit` 475e1fe, book save confirmed 10:17:26 IST, `write_error`
  None, pending exports 0.
- Runtime proof still owed: BLSE reads CORPORATE_ACTION_RESTATED with "sold as STOP_LOSS" under it on
  Closed Trades (owner login), and the journal holds one TRADE_REASON_RELABELED line for it.
