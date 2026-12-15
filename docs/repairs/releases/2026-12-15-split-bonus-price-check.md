# CA-01 / EXR-02 — a split or bonus is applied only when the price confirms it (row S20)

Owner, MARS Upgrade Table row S20 ("An NSE split/bonus row the market never carried out is applied
anyway"): "OK". The owner's S7 answer applies: the company's announced ratio is the authority where
the price cannot tell. 15 Dec 2026: "start S20 next after S6"; "ship S20 after S6 once all 12 checks
pass".

## Fault

The ex-date adjuster (`engine.apply_corporate_actions`) applied any stored NSE split, bonus or
consolidation row to a held position on its ex-date, from 09:15, with no look at the price. NSE rows
are upserted and never deleted, so a row the market did not carry out, or an ex-date NSE later
revised, was applied as if it had happened:

- a false 1:1 bonus doubled the quantity and halved entry, stop and target, and the next exit pass
  sold the holding as TAKE_PROFIT on twice the real share count (reproduced 30 Nov, CA-01: 300 @ 880
  → 600 @ 440, `check_exit` at the day's price → TAKE_PROFIT);
- a false consolidation multiplied the levels, and the next pass sold it as STOP_LOSS;
- a revised ex-date was a second row with a second key, so the same action could be applied twice.

No live instance is known: the TECHM row cited for CA-01 was a real bonus misread from back-adjusted
candles (EXR-02 re-grade, 1 Dec). The mechanism is real.

## The rule

A ratio the price can tell apart from a real move is applied only when an executable quote shows it.

- **Reference.** Each holding keeps its own last executable price of each session
  (`PaperPosition.session_marks`, the latest 7 days). The reference is the last mark before the
  ex-date, or, once the action has been seen trading on the old basis, the last mark before today.
  With no session mark (every holding on the day this deploys), it is the holding's last mark
  received before 09:00 IST on the ex-date (`old_basis_mark`).
  - Never fetched history: Upstox back-adjusts its candles after an ex-date, so a real action would
    read "not moved" (the TECHM misread).
- **Can the price tell?** `corporate_actions.decisive(ratio)`: |ln ratio| ≥ 2 · ln(1.35).
  - ln(1.35) is the biggest normal one-session move (**ASSUMED**). No real ex-date moved more than 20%
    beyond its ratio in 737 back-adjusted ex-dates, and the worst non-action close in the 191-name
    panel is −35%.
  - A 1:1 bonus (ratio 2) or a 1:10 split can be told. A 1:2 bonus (ratio 1.5) cannot.
  - The test does not widen with the days since the reference (second review round: widening let an
    open action go silent after one day with no price, while a real move past the line over a few
    sessions is much rarer than such a gap).
- **Which basis is the price on?** `basis_verdict`: whichever of the reference and the reference ÷
  ratio the price is nearer to, in log terms. For a 1:1 bonus the line is 29.3% below the reference.
  - A rally the wrong way is never read as the action.
  - For a decisive ratio, a normal session move never crosses the line.
- **"Not carried out" needs trading.** One reading on the old basis can be the official close before
  the first trade, or a halted name's last trade. The action is held as unconfirmed only after two
  different prices on the old basis after the ex-date.

What happens to a pending action at each pass:

| Price check | What the app does |
|---|---|
| Executable quote on the new basis | Applied. That quote becomes the holding's mark. Journal CORPORATE_ACTION_APPLIED, "the price confirmed it". |
| A second, different executable quote on the old basis, in session | Held as **unconfirmed**. CORPORATE_ACTION_UNCONFIRMED once a day. Checked again every pass. |
| No executable quote, a first reading on the old basis, or a last price equal to the reference to the paisa (no trade since) | **Waiting**. No evidence either way. |
| An old-basis quote before 09:15 | No verdict (before the open the last price is yesterday's trade). |
| Ratio the price cannot tell (not decisive), or no old-basis price at all | Applied on the company's announced ratio (S7), from 09:15 as before. |
| End of its 5-session window (its 5th session or later), settled by the first pass that carries quotes: waiting | Applied on the company's ratio (S7); "late" once the window is behind it. |
| … unconfirmed | **Not carried out**: never applied. CORPORATE_ACTION_NOT_CARRIED_OUT once; kept as `expired`. |
| … duplicate | Closed as `duplicate_closed`, never applied. |
| The same ratio was applied to the holding within 10 sessions (this build's record, or `ca_applied` from the previous build matched to the stored rows) | Held as a **duplicate** (most likely a revised ex-date). Only a price that moves by the ratio again applies it; the company-ratio fallback never does. |

A call with no quotes for the holding (the scheduler's adjuster jobs, the first step of each pass, or
a batch that asked only for other names - an intraday square-off, an owner sale) never settles an
action at the end of its window; an empty answer from the price feed (an outage) is no evidence
either. An open action is judged from its own record at every pass, even
when its rows cannot be read or its window has passed.

Once the price has read an action "not moved" (unconfirmed) or as a duplicate, the company-ratio
fallback never overrules it.

## Nothing uses a price on the other basis than its holding

`corporate_actions.price_conflict(pos, price, day)` names such a price:
- **pending**: an action is neither applied nor ruled out, and the price already shows it;
- **applied_today**: on the day the price confirmed an action, the price is still on the old basis.

Every reader keeps it out:
- **The pass's own quotes.** After each priced adjuster call (scan, refresh, intraday close), the
  price is taken out of the pass (`engine._drop_ca_conflicts`): no exit check, stop sweep, trail peak,
  danger tighten, mark, kill switch or drawdown point reads it. CORPORATE_ACTION_PRICE_HELD once a day.
  The X8 re-fetch and the rotation's own fetch are filtered the same way.
- **Marks.** `portfolio_marks.collect` never remembers one. While an action is open, stored closes are
  not trusted either (a top-up can merge back-adjusted bars), and the S5 overdue-stop watchdog does
  not judge the holding.
- **Every sale.** The booking guard in `_close` / `_exit_half` refuses it
  (`quote_stale_corporate_action:pending` or `:applied_today`) and the sale waits for the next check.
  It reads the booking's own time. This covers the owner's typed prices too.
- **Session marks** are recorded only in session (from 09:15 IST) and only when they do not conflict.
  When an action is applied, every mark held is divided by its ratio (all of them were on the old
  basis).

## The owner's screens and taps

- **Positions** shows each open or closed check on its row: waiting, still on the old basis, held as a
  likely revised date, not carried out, or the same action as one already applied. The "no sale uses a
  price that shows it" promise appears only while the action is open.
- **Positions and the Dashboard** value a holding whose action is open at its last price on its own
  basis, never at a price that already shows the action (that read as a false loss and a false "stop
  met").
- **Owner Sell, Close all and Sector exit** pass their own live prices to the price check first, so a
  confirmed action is applied before the booking. A refused sale says which case it is:
  - `split_waiting`: the price shows the action, the holding does not. Applied once a live price shows
    it (needs the Upstox login).
  - `split_old_price`: today's action is applied and the price is from before it.
- **The trade audit** (`/trades?audit=1`) never restates a holding or a trade for an action the price
  check is still checking, took as a duplicate, or found not carried out, and names which. A trade
  sold while the action was open was booked on the old basis and is not restated. The Correct tap
  re-reads the holding's record at the tap. The cached audit is recomputed when a verdict changes.

## Money impact

- A split, bonus or consolidation the market really carried out is applied as before, on the first
  pass that sees a trade on the new basis (171 of 172 ex-dates in 2025-26 traded in the first minute).
- A row the market did not carry out is no longer applied: no false TAKE_PROFIT on twice the shares,
  no false STOP_LOSS.
- While an action is open, a holding's price on the other basis is not used: its exits wait, and the
  book is marked at its last price on its own basis.
- Small ratios (a 1:2 bonus) and holdings with no mark from before the ex-date are applied as before,
  on the company's ratio.

## Review

Two independent review rounds, each with four readers, two skeptics per finding and a completeness
check, on a frozen copy.

- **Round 1** upheld 22 findings and 5 from the completeness check, among them:
  - the verdict ignored direction (a big rally read as the action);
  - an action ruled out was applied on the company ratio a day later;
  - a revised ex-date applied twice;
  - a halted name's stuck price expired a real split;
  - the scan marked an unadjusted holding at the new price (kill switch);
  - the duplicate check had no time bound;
  - the owner's audit and Sell were not tied to the check;
  - tests that depended on the calendar.
- **Round 2** found the first fixes partly closed and one deeper fault: the allowance widened with the
  days since the reference, so after one day with no price an open action went silent - the guard,
  the price filter and the mark filter all stopped - and the new-basis price became its reference (a
  false STOP_LOSS on a real split, and a false "not carried out"). Also:
  - a late apply and the window end ran from calls with no quotes and without the duplicate check;
  - one first reading near the old price was taken as a verdict;
  - the deploy day had no reference;
  - the previous build's applies were missed by the duplicate check;
  - the screens and the bulk sales used every price;
  - a batch carrying only another holding's quote counted as this holding's priced pass;
  - wording and calendar-dependent tests.

Every upheld finding is fixed and pinned by a test.

## Known limits (stated, not fixed here)

- **Row S21 (EXR-03).** An action applied on the company's ratio without a price (a small bonus, or no
  reference) can still meet a stale undivided quote on the ex-date morning. S21 closes it.
- **A single old-basis reading at the end of a window** (the app saw the name only once, as on a long
  outage) is no proof of trading, so the company's ratio is applied (S7). If that price really was on
  the old basis, row S21 keeps it out of every exit until a price on the new basis appears.
- NSE's list to 31 Mar 2027 holds one share action: BOSCHLTD, split ratio 5, ex 23 Dec.
- **Live LTP before a name's first trade on an ex-date** cannot be observed from a session (it needs
  the login token). A stale price equal to the reference is no evidence; one that differs is judged.

## Deployment

PR #259 was squash-merged on 15 Dec 2026 at 17:33 IST, on the owner's "ship S20 once all 12 checks
pass".
- Before the merge, at 17:33:29 IST: all twelve CI checks were green on 52cd86f; the live book's last
  save was confirmed at 16:51:20 IST, `write_error` None, pending exports 0; the day's rotation had
  finished 5 of 5 segments; the weekly block had run on 14 Dec (not due); the market was closed.
- Main and deployed revision: 1b4a0024acb3f2f651c557692330fa29b454171b.
- `/healthz` at 17:35:36 IST: `build_commit` 1b4a002, book save confirmed 17:35:03 IST,
  `write_error` None, pending exports 0.
- Runtime proof still owed: the next split or bonus on a held name (the next one listed by NSE is
  BOSCHLTD, ratio 5, ex 23 Dec) shows CORPORATE_ACTION_APPLIED with its price check in the journal,
  or CORPORATE_ACTION_UNCONFIRMED / PRICE_HELD and the row on Positions while it waits.
