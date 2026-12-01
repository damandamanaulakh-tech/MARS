# DISP-003 - Trade check: losing Intraday trades, and was each trade closed by a rule that was really met

Owner, 1 December 2026, verbatim:

1. **"also remove the indtrday trade which are nagetive, 50% of negative but
   keep the rest"** - asked on an options card which trades they meant (open
   positions or closed history), they chose **"Closed trades (history)"**,
   whose card said: closed trades cannot be deleted (their own rule: the
   record is never rewritten); they are listed separately for review and the
   totals stay the same.
2. **"apart from that i noticed, some trades are closed without meeting any
   exit rule, verify that as well if any"**.

A session cannot read the live book, and the downloadable trades and journal
CSVs carry neither a trade's segment nor the checks its sale recorded. So the
check runs on the live box, from the owner's own page.

## What changed

`/trades?check=1` (owner only; a link under the page title) adds one section:

- **Losing Intraday trades - for your review.** Every closed trade of the
  Intraday segment with a net loss, worst first; the worst half (rounded up)
  shaded and marked, then "the other half". Above it: how many of the closed
  Intraday trades lost, the total loss, the worst half's and the rest's
  share, the Intraday winners and their gain, and the loss by exit reason.
  Each row also carries the rule check below. **Nothing is removed; no total
  on the page moves.**
- **Was each trade closed by a rule that was really met?** Every closed trade
  (and, once the book has reached its 5,000-trade cap, the archived overflow;
  pre-MARS trades stay out as on the rest of the page) reads one of:
  - **MET** - the rule named by the exit reason fired on the numbers recorded
    at the sale (stop: price at or below the stop; target: at or above;
    trailing: the drop from the peak at or past the trail - and whether a
    falling score had tightened the trail; score decay; maximum hold; the
    15:25 square-off on an Intraday position; rotation at 90% or more of the
    way to its target, naming the stock it funded; the danger layer).
  - **NOT MET** - the record shows that rule did not fire, the recorded value
    is not past its level, a square-off was recorded on a non-Intraday
    position, or a rotation sold below its 90% bar.
  - **CHECK** - the rule fired, but on a stop or target another layer had
    moved after the buy (the note names the layer and the move: danger leash,
    valuation re-mark or re-target, a split/bonus, the boot retag, the owner's
    own levels), on levels restated for a split/bonus (confirm the market
    executed it), on a quote more than 15 minutes old (**ASSUMED** limit -
    half the 30-minute pass - printed on the page) or not from a live source;
    or a record that cannot be fully read.
  - **BOOK RULE** - the stock hit no rule; the whole book did (the daily kill
    switch, with the day's book move it read; the drawdown ladder).
  - **YOUR TAP** - OWNER_SELL, Close-all, the sector square-off.
  - **NO RECORD** - closed before the app stored its exit checks (SEQ-03,
    12 Nov 2026). Prices alone can show one contradiction, a TAKE_PROFIT
    below the buy price, which reads CHECK.
  Every NOT MET, CHECK and BOOK RULE trade is listed with the reason in words
  and its notes (sale outside 09:15-15:30 IST, the delayed public candle,
  level changes with their time in IST).

## What it reads

Only what each `ClosedTrade` already stores: `trade_evidence.exit.gates` (the
state, value and level of each exit rule as the sale recorded it),
`.protection` (stop, target, peak, segment at the sale), `.quote` (source and
age), `.fill`, `trade_evidence.amendments`, `ca_applied`, `reason`, `mode`,
prices and dates. No network, no quote, no setting of today.

## Money

None. `web/exit_rule_check.py` imports nothing the engine reads and writes
nothing; the route only renders. A crash in the check prints its reason in the
section and leaves the page.

## Tests

`web/tests/test_trade_check_2026_12_01.py` (24). The trades are made by the
engine's own exit path - `exits.check_exit` recording its gates and
`engine._close` writing the trade under one capture, on a routed quote batch
the way the quote router hands it to the engine - so the check reads the shape
the live book stores. Covered: each standard rule reads MET when it fired; a
sale booked under a rule its record says did not fire reads NOT MET; a passed
check whose numbers contradict it reads NOT MET; a danger-moved stop reads
CHECK and names the layer and the move; a split restatement reads CHECK;
owner taps; NO RECORD and the TAKE_PROFIT-below-buy contradiction; the danger
half-exit text; a sale outside market hours; one unreadable record never hides
the rest; square-off on Intraday vs on another segment; the kill switch as a
book rule with its numbers; rotation above and below its bar; a stale quote
and a fresh one; the delayed candle named; the score-tightened trail; the
losing Intraday list (only Intraday, only losers, worst first, worst half
rounded up, sums, nothing mutated); the page for the owner (book, cash and
journal unchanged after the render), a viewer sees neither link nor section,
and a crash shows its reason.

## Not done

- No trade is deleted, hidden or re-totalled (the owner's own record rule).
- The code-side question - which paths in the app can close a trade without
  its rule being met - is answered separately (the exit-rule audit of
  1 Dec 2026); this page shows which of the owner's real trades carry the
  marks of those paths.
