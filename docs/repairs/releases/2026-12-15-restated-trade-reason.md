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
    corporate action. It reads the in-memory journal and the archived journal
    (`db.find_journal_archive_lines`, a filtered read of the archive's `action` field).
  - `ca_applied` is not used: a holding that absorbed a split while held carries it too, and its exit
    is real.
  - A live trade is relabelled in the book. An archived row goes through `db.relabel_archived_trade`,
    which keeps the booked reason and never overwrites one already kept.
  - Each relabel writes one TRADE_REASON_RELABELED journal line. Nothing but the reason changes.
  - The marker `restated_reason_2026_12_15` is stored only when the archived journal was read, every
    relabel landed and the book save was confirmed. Otherwise the step runs again at the next
    start-up. A scan holding the book makes it wait 10 minutes (up to 6 tries).
  - It runs after start-up, not inside it: a slow start-up fails Render's health check
    (28 Sep 2026).
  - The "already corrected" guard reads the relabel lines too, so a relabelled trade is still refused
    as already corrected.

## What does not change

- Prices, quantities, P&L and cash are untouched.
- Stops, targets and the buy and sell rules are untouched.
- The forward-validation exports already sent keep the reason they were sent with.
- The owner's removed-history list matches trades by a fingerprint that includes the reason. Removed
  trades are not in the book, so the start-up step cannot reach them. An archived row is shown with or
  without that list, so relabelling one changes nothing that is hidden.

## Tests

`web/tests/test_restated_reason_2026_12_15.py`, 22 tests. Each S6 guard is pinned: switching any of 29
of them off turns a test red (29 of 29 mutations caught). They cover:

- a live and an archived restatement relabelled, with the booked reason kept;
- a second restatement that keeps the first booked reason;
- a plain correction that keeps its reason;
- the archive helper writing only the restated reason;
- the measured-Kelly sample with and without the relabel, using the BLSE figures;
- a save round trip, and an old record that reads blank;
- the exit-rule check on the booked rule: met, not met, and booked reason missing;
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
- the database helpers relabelling once and raising when they cannot read;
- Closed Trades, the trade check and the CSV showing the booked reason.
