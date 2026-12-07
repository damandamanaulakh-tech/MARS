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

- `exits.stop_hit(position, price, cfg)`: the stop-loss rule of `check_exit`, alone (at or below the
  position's own stop price; no stored stop = `cfg.stop_loss_pct` from entry; off under buy-and-hold).
  `check_exit` now calls the same helper (`_stop_rule_hit`), so the two can never disagree.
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
   `check_exit` already returned TRAILING_STOP. New `exits.trail_level(...)` mirrors check_exit's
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
