# XR-056 + XR-057 — rows S40 + S41: Ocean's company-health check and danger veto

Owner on the MARS Upgrade Table: S40 "OK"; S41 "Block with label", replaced on 21 Dec by "Buy and
record why" after the review below. On 16 Dec the owner asked for the critical S rows within the weekly
quota. Ocean holds a 5% pool (Rs 25 L) and up to 14 slots.

## Faults

- **S40 (XR-056).** `engines/ocean.survival_check` took debt, equity and free cash flow each from its
  own newest date, so one year's debt could be divided by another year's equity; and a missing number
  (NaN) failed none of its tests (`e <= 0`, `de >= 0.5`, `fcf <= 0` are all False for NaN), so the
  stock passed.
- **S41 (XR-057).** The danger veto on an Ocean dip candidate called `danger.evaluate_stock(df)` with no
  readings, so the sector-contagion and index-overlay tripwires (the two panel-fed ones) never ran for
  Ocean buys, although held stocks get them.

## Change

- S40: the newest year for which all three series exist is judged; no common year, or a missing
  number in that year, fails and is named.
- S41: `engine._ocean_picks` builds the readings with `danger.externals_for` over the scan's own
  history (the builder the held book uses) and passes each candidate's to `evaluate_stock`, inside the
  candidate's decision record, with the readings' context attached. A sector or index fire blocks the
  dip buy like any other tripwire.
- Owner, 21 Dec, "Buy and record why": when the sector check (T12W_0094) or the index check (T12W_0095)
  cannot run - no verified peers, no exact index window, or the builder failing - the candidate is
  judged on the checks that did run. If bought, its buy reason (the BUY journal line and the position)
  ends with, for example, "; sector check not run (unverified_identity_or_no_calibrated_peers); index
  check not run (missing_exact_index_window)". A check that ran and stayed quiet is not named.

## Unchanged

Ocean's selection (30% under the 200DMA, weekly RSI, climax volume), the market rails, the reclaim
rail, the ticket and the slots.

## Expected effect

- S40: fewer Ocean buys of companies whose health numbers are missing or come from different years.
- S41, as the independent review measured it on 21 Dec (each point reproduced): it changes **no live
  buy decision today**.
  - The panel builder hands back a reading for every candidate, even when nothing could be built, so
    the first cut's "danger panels unavailable" block could fire only if the builder itself crashed;
    that block is removed by the owner's 21 Dec rule (a builder crash is now treated like any check
    that cannot run: the candidate is judged on the other checks and the buy reason names it).
  - The sector-contagion tripwire (T12W_0094) can judge a stock only when its industry peers are
    verified; with the committed identity seed that is 0 of the 191 panel names, and it is never true
    for a name outside the sector map, which is most of the 1,205-name scan list.
  - The index-overlay tripwire (T12W_0095) needs the stock's own support broken (close at or below
    its prior 20-session low), and the reclaim rail R3 refuses exactly those candidates, so it can
    never block a candidate R3 would pass: on the committed 12-year panel, 0 of 1,316 Ocean-depth
    stock-days that pass R3 have support broken.
  - From 1 Jan 2027 both readings abstain for every candidate until NSE's 2027 holiday list is in the
    app (`intraday_bars.VERIFIED_CALENDAR_YEARS`); the buy reason then says
    "session_calendar_unverified" (review fix: the builder used to report "target_history_unavailable").
  - Where a peer reading does exist, T12W_0094 fired on 51 of 1,310 such stock-days (3.9%).
- The owner chose "Buy and record why" on 21 Dec over blocking, which in practice would have stopped
  nearly every Ocean buy. So S41's live effect is: a sector or index fire blocks the buy where the
  reading exists, and every Ocean buy says which of the two checks did not run and why.

## Tests

`trading/tests/test_ocean_health_and_panels_2026_12_16.py` (13): a healthy company passes; a missing
number fails (debt, equity, cash flow); the same year is used both ways; no common year fails; the
newest common year is judged; the panel-fed tripwires see the candidate's readings and a fire blocks
the buy; with no readings (builder returning nothing, or raising) the candidate is bought and both
checks are named as not run, and a price tripwire still blocks; with the real panel builder and the
real tripwire check, an accepted pick's record carries all twelve tripwire verdicts and the readings'
context, and its buy reason names each abstaining check with the builder's reason; a check that ran
and stayed quiet is not named. The record test fails on the pre-review code. Second review (5 more):
a fresh-20-day-low refusal is journaled as ocean_fresh_low and a tripwire refusal as ocean_danger, never
a quiet tripwire; from 2027 the buy reason names the missing calendar; `decision_evidence.refusals`
leaves out the tripwires' own verdicts and is the one rule all three reason sites use (pinned by `ast`);
`web/tests/test_ocean_den_r4_2026_12_21.py` pins the Den's R4 text. All four behaviour tests fail on the
pre-fix code. Mutation: 17 of 17.

## Second review (21 Dec, after the owner's rule)

Two reviewers with a skeptic each, then a critic. Upheld and fixed: (1) a refused Ocean candidate's
decision journal named a quiet price tripwire as its reason ("danger:T12W_0068") because the tripwires'
own verdicts (role exit_trigger, "failed" = checked and quiet) now sit in the candidate's record ahead of
the real refusal - the three places that pick a decision's reason (Ocean's refused candidates, the
scan's decisions, the side pass) now skip exit_trigger gates, so the reason is ocean_fresh_low /
ocean_danger / ocean_stock again; (2) from 1 Jan 2027 the builder reported the wrong cause - it now says
session_calendar_unverified, or the stock history's own reason; (3) the MARS Den still said the two panel
tripwires do not run for Ocean - corrected; (4) this record's stale line about the removed block -
corrected. Refuted: an empty panel-fed list (the calibration file is committed and pinned by a test).

## Review (21 Dec)

One independent reviewer, three findings, each reproduced by the reviewer and confirmed in the code:
(1) the block on unbuildable readings was unreachable in production, and following it literally
would block nearly every Ocean buy: put to the owner, who chose "Buy and record why" (above);
(2) T12W_0095 cannot veto a candidate R3 passes (above; text corrected, no code change);
(3) the accepted pick's record called the danger veto "passed" without the two abstentions: fixed,
`evaluate_stock` now runs inside the candidate's record and the readings' context is attached, the
way the held book's danger record does.

## Deployment

PR damandamanaulakh-tech/MARS#269 squash-merged 02:19 IST 23 Dec 2026 on the owner's order ("ship S40 and S41
after S44 once all 12 checks pass"; 22 Dec: "One at a time"), after two independent review rounds, all 12 CI
checks passed on 5b07da7, the full local suite passed (5,256) and with live health clean (market closed, no
job running; last book save 23:23 IST 22 Dec, write_error None, pending exports 0). Main = `0187b671df55d683d4e3728bda5d7310e6db59c1`.
Live 02:20 IST 23 Dec: `/healthz` `build_commit` = `0187b671df55d683d4e3728bda5d7310e6db59c1`, book save confirmed 02:20:33 IST by the new
process, write_error None, pending exports 0.

Open part of XR-056, not in this change: Ocean's health numbers are loaded once per process
(`engines/ocean._fund_cache`), so a monthly fundamentals refresh reaches Ocean only after the next restart.
XR-056 is recorded as part-shipped for that reason.

Runtime proof owed: an Ocean BUY journal line whose reason names a check that did not run (or an
`ocean_danger` refusal naming T12W_0094 / T12W_0095), and an Ocean candidate refused for a missing or
mixed-year health number. Ocean buys are rare by design, so this may take weeks.
