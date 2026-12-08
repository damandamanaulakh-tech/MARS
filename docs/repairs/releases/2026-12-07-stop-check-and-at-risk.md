# OWN-STOP-01 + DISP-006 — every stop checked before re-scoring, and the At-risk list (row X2 parts 1-2)

Owner answers on MARS Upgrade Table row X2, 2 Dec 2026: "Stop will also be checked, and when a
stock is in negative already or near to stop hit, it should put that on open trades below Event
watch, with full details and recommendations as well" ... "Stop means stop loss. Ship it." On 7 Dec:
"start X2 next". Part 3 of the row (a losing trade moves up one segment instead of being sold) waits
for the owner's answer on its money impact and is NOT in this change.

## Part 1 — the stop loss is checked before re-scoring (OWN-STOP-01)

### Fault

`TradingEngine.refresh` (the 30-minute exit pass, also run between the rotation's category passes)
fetches quotes first, then loads two years of daily history for every holding, intraday bars and
market context, and then re-scores each position before calling `check_exit`. A delayed quote (the
Upstox 1-minute candle used before the owner's daily login) is executable only while its bar is the
current one, so it can expire during that work. The loop then held a position that was already under
its stop, journaling `quote_unavailable_or_non_executable` (or `quote_expired_during_rescoring`), and
the stop waited for the next pass.

### Change

- `exit_levels.stop_hit(position, price, cfg)`: the stop-loss rule of `check_exit`, alone (at or below the
  position's own stop price; no stored stop = `cfg.stop_loss_pct` from entry; off under buy-and-hold).
  `check_exit` itself is unchanged (see "Sealed research inputs" below); a test compares the two.
- `TradingEngine._stop_sweep(prices)`, called in `refresh` right after the quotes arrive and before
  the history load, only while trading is allowed: for each holding with an executable quote whose
  stop is hit, it runs `check_exit` under the usual decision evidence and sells through `_close`, as
  the full loop would. It re-checks the quote and the market session immediately before each sale.
  The decision carries `stop_checked_before_rescoring: true`.
- Only the stop loss moves earlier. Target, trailing stop, score decay, max-hold, the valuation target
  and the danger layer stay in the full loop, unchanged. A name without an executable quote, or due
  for its intraday square-off, is left to the full loop exactly as before. A fault in the sweep is
  logged and leaves every position to the full loop.

Money impact: none to the rule; a stop that was already hit is sold on that pass instead of a later
one. The danger layer only ever tightens a stop and runs later in the same pass, so the early check
can never sell something the full loop would have kept.

## Part 2 — the At-risk list under Event watch (DISP-006)

`web/at_risk.py` reads the rows the Positions page already builds and lists every holding with a live
price that is below its buy price or within 2% above its stop, closest to the stop first. Each line
shows quantity, buy date, buy and live price, P&L, stop and its distance, target, days held of the
holding's own time limit (its segment's exit settings), score against its floor, and markers, plus
"What happens next": what the app's existing rules will do (stop already reached; stop close; a score
sale likely soon; time limit within 5 days; or protected by the stop). Holdings without a live price
are named as not judged. Display only: nothing reads it, nothing sells from it.

The two thresholds (2% "near the stop", 5 days "time limit soon") are display settings the owner did
not set; the 2% is printed on the card with "tell me another number".

## Tests

- `trading/tests/test_stop_before_rescoring_2026_12_07.py` (10 at first, 40 after the review; real `refresh` with only the network
  seams replaced): a position under its stop on a quote that expires during the history load is sold
  as STOP_LOSS with `stop_checked_before_rescoring`; a position above its stop is left to the full loop
  (held as before); one sale only; a closed market sells nothing; buy-and-hold turns the early stop off;
  no executable quote, no early sale; `stop_hit` equals `check_exit`'s stop rule (four cases).
  Mutation check: with the early check switched off, 2 fail.
- `web/tests/test_at_risk_list_2026_12_07.py` (10 at first, 22 after the review): what is listed and what is not, each kind of
  recommendation, an owner pick or Ocean holding gets no score advice, no live price = not judged,
  order, and the real `/positions` page (card placed above the markers legend, money shown as
  "−₹200", each holding's own time limit).

## Review and fix-up, 7 Dec night

The full suite on the first cut (4,496 passed, 6 failed) and an independent review (three readers:
money path, display, tests; each finding attacked by three skeptics, 14 of 42 agents finished before
a usage limit) found the following. All are fixed in this change.

1. **A stop sale lost its same-window market context** (4 suite failures, `test_context_adapters`,
   `test_market_context`). The full loop's stop sale carried a context read after the history load;
   the early check sold before that read. Reading it first would put back the delay the check removes
   (a store read can fall back to a per-name network fetch), so the sale comes first and records
   `market_context = unavailable(reason="stop_sold_before_context_load")`, and the same pass appends
   one `EXIT_CONTEXT` journal line per early sale, linked by `for_trade_id` / `for_decision_id`, with
   the same-window context, bar and benchmark (`TradingEngine._journal_early_stop_context`). It has
   its own evidence id, so `/decisions/<sale id>` still opens the sale; the market-context page shows
   it as the latest exit for that holding. Append-only: the sale row is never rewritten. An intraday
   name sold early is added to the pass's 5-minute reads so its line has the 5-minute context. The two
   context tests now assert the honest marker on the sale and the computed context on the line.
2. **Two intraday tests expected the stop to wait** (`test_intraday_recovery`): both used a price
   under DAY.NS's stop as their probe. The stop now sells at 15:24 on the fresh quote, before the slow
   re-scoring crosses the close (pinned by the new `test_a_stop_hit_before_slow_rescoring_sells_on_the_fresh_quote`).
   Their subjects (an exit decided after re-scoring never executes an old quote after the close; the
   15:25 recovery never reuses the earlier refresh quote) are kept with probes above the stop (a
   target at 105; a price of 99). Removing the re-scoring deadline guard still fails the first.
3. **At-risk advice ignored the trailing stop** (upheld 3/3): "no sale rule is close yet" while
   `check_exit` already returned TRAILING_STOP. New `exit_levels.trail_level(...)` mirrors check_exit's
   trailing branch (peak, 0.6 tighten when the score fell 15+ below entry, Ocean never tightened); a
   test compares it with `check_exit` across all five segments, Ocean or not, two scores, four peaks
   and eight prices. The Positions row carries `trail_level` from the holding's own exit settings
   (intraday tightening only when the entry score was on the 5-minute frame, as the engine does).
4. **A time limit already passed read "protected"** (upheld 3/3): now `time_exit_due`. A score
   already below its floor is `score_decay_due`. The advice follows check_exit's order (stop, trailing
   stop, score, time), then the intraday square-off, then "near" the nearer of stop and trailing stop.
5. **"Not judged" names hidden unless another holding was at risk** (upheld 3/3): the card now shows
   whenever a holding has no price, with "No holding with a price to judge is below its buy price or
   near its stop" when nothing else is listed.
6. **Intraday advice never named the 15:25 square-off** (nit): now `intraday_square_off`, or
   "square-off is overdue" from the row's own close record.
7. **A yfinance daily close was labelled "(delayed)" and called "reached"** (nit): the card labels it
   "(last daily close, not a live price)" and says the stop sells it only if a live price confirms.
8. **Test gaps** (eight, from mutation runs): new tests pin the pre-sale quote and session re-checks,
   "only the stop moves earlier" (target, trail and max-hold holdings are not sold early), the
   buy-and-hold guard of `stop_hit`, the fault handler, the intraday square-off skip, a router-shaped
   1-minute delayed quote with no `executable` patch (the old order held it; the new one sells it),
   the card's place between Event watch and the markers legend, each holding's own time limit with
   the live mode on a different segment, and the trailing stop on the real page.

Mutation runs after the fix: of nine guards removed one at a time in the early check, seven fail a
test; the two that pass are duplicates whose twin still blocks the sale (the `STOP_LOSS` reason check
behind `stop_hit`, and the call-site session check behind the pre-sale one) - same outcome either way.
Six display mutations (live time limit, card moved to the page end, not-judged hidden, no trail-due,
no time-due, no trail on the row) each fail a test.


## Second review, 8 Dec 00:00 IST

A fresh review of the fix-up (two lenses, two skeptics per finding; every finding upheld) found:

1. **Card skipped the target and the valuation exit**: "no other sale rule is close" while check_exit
   would sell at TAKE_PROFIT or the engine at VAL_TARGET_DOWN. Fixed at the root: the Positions page
   now runs `check_exit` itself on a copy of each position at the shown price (the copy keeps the real
   peak untouched), then the valuation target as the engine applies it, and puts the result on the row
   (`rule_due`). The card names whichever rule that is (stop, trailing stop, target, score floor, time
   limit, valuation target); its own computation remains only as a fallback for rows without the key.
2. **A winner near or under its armed trailing stop never appeared** while the card said "near"
   includes the trailing stop: the list now takes any holding below its buy price, within 2% of its
   stop or trailing stop, with a rule met, or with an overdue square-off. Rows with a rule met sort first.
3. **Overdue intraday square-off named the wrong rule and was not marked due**: now `square_off_due`,
   first, because the exit pass retries the square-off before any other rule.
4. **"Reached ... you can also sell it now" outside market hours, and for an expired 1-minute candle**:
   the card says markets are closed and the next in-session check (from 09:15 IST) sells it if a live
   price still meets the rule; an expired candle is labelled and treated like a daily close.
5. **The trailing-stop price and "score sale due" used the latest journaled score for the ticker, which
   can belong to an earlier holding of the same name**: a score journaled before the position's entry is
   not used (this also corrects the existing decay marker, which read the same number).
6. **The early sale's context could not be reached from a trade screen, and not at all once the journal
   is trimmed**: the trade's own exit evidence now gains `market_context_after_sale` beside the honest
   marker (so the trade evidence page and the trade evidence archive carry it), and the sale's decision
   page shows it (display only; the saved decision and its JSON download are unchanged).
7. **An intraday name sold early was added back to the 5-minute reads (up to the fetch budgets ahead of
   the rest of the book's exits), and that context could include bars finished after the sale**: no
   longer. The post-sale context is the daily one the pass has already loaded, labelled
   "daily context: the 5-minute context is not read for a name already sold".

8. **The market-context page showed the post-sale line in place of the sale** (it lists the latest row
   per holding, segment and path): the line's path is now `exit_context`, so both are listed.
9. Full suite on the rebase found two tests to adjust: the post-sale context carries
   `read_after_sale: true` (assertion widened to that one key, and the trade's copy asserted), and the
   markers-legend fixture stamped its same-day holding at 09:30 against a 04:00 score row - the entry is
   now stamped 03:00 (days held unchanged), since a score from before the buy is no longer used.

Tests: `trading/tests/test_stop_before_rescoring_2026_12_07.py` 42; `web/tests/test_at_risk_list_2026_12_07.py`
32. Mutation runs: removing `rule_due`, using the real position instead of a copy, dropping the valuation
exit, "sell it now" with markets closed, a winner near its trailing stop left out, an expired candle
treated as tradable, the earlier-holding score accepted, the sale-page lookup removed, the trade
evidence not updated, the 5-minute re-read restored - each fails a test.


## Sealed research inputs (CI, 8 Dec 01:00 IST)

The first push of this PR passed the application suite in CI (4,557 passed) but failed the four
frozen-research jobs (`sizing-research` and `reentry-research`, twice each) with
`sealed_inputs_changed; no retuning an opened holdout`. `trading/exits.py` is a sealed input of three
frozen studies (sizing, re-entry, profit protection, 16 Nov 2026), together with `trading/fees.py`,
`trading/calendars.py`, `trading/intraday_bars.py`, `trading/targets.py`, `trading/modes.py` and
`requirements.txt`. Their CI replays hash those bytes, and the repair workflow forbids changing a
sealed input: a changed input needs a new study and a new untouched holdout.

The change kept `check_exit`'s behaviour, but not its bytes: `check_exit` called a new
`_stop_rule_hit` helper, and two helpers were added to the file. So:

- `trading/exits.py` is restored byte for byte;
- the helpers moved to a new module, `trading/exit_levels.py` (`stop_hit`, `trail_level`). Each copies
  check_exit's arithmetic, and the existing tests compare it with `check_exit` itself (four stop
  cases; the trailing grid over five segments, Ocean or not, two scores, four peaks, eight prices);
- no seal was re-made and no study re-run.

## Deployment

PR #251 was squash-merged on 8 Dec 2026 at 15:49 IST, on the owner's "ship X2 once all 12 checks
pass" and "ok, merge X2 after 15:35".
- Before the merge: all twelve CI checks were green on b307467, the live book's last save was
  confirmed (15:48:10 IST), nothing was pending, and the rotation was complete.
- Main and deployed revision: f42ebdf009482c2951bd198cee73f89a3ccc2bbc.
- `/healthz` at 15:50 IST: `build_commit` f42ebdf, book save confirmed 15:50:22 IST, `write_error`
  None, `entry_block_reason` None, `pending_exports` 0, `db.book_doc` 11.03 MiB of 16.
- Runtime proof still owed:
  - a stop sale whose evidence carries `stop_checked_before_rescoring`;
  - the At-risk card on the live Positions page.
