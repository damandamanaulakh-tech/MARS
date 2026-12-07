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

- `trading/tests/test_stop_before_rescoring_2026_12_07.py` (10, real `refresh` with only the network
  seams replaced): a position under its stop on a quote that expires during the history load is sold
  as STOP_LOSS with `stop_checked_before_rescoring`; a position above its stop is left to the full loop
  (held as before); one sale only; a closed market sells nothing; buy-and-hold turns the early stop off;
  no executable quote, no early sale; `stop_hit` equals `check_exit`'s stop rule (four cases).
  Mutation check: with the early check switched off, 2 fail.
- `web/tests/test_at_risk_list_2026_12_07.py` (10): what is listed and what is not, each kind of
  recommendation, an owner pick or Ocean holding gets no score advice, no live price = not judged,
  order, and the real `/positions` page (card placed above the markers legend, money shown as
  "−₹200", each holding's own time limit).
