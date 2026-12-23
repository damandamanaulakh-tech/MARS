# VAL-17 — a new buy never takes a valuation target from before a split (row S29)

Owner, MARS Upgrade Table row S29: approved; 23 Dec 2026: "Keep shipping the pending approved".

## The fault

A valuation target is built from per-share figures in the company's last yearly statements. After a split or bonus
the price divides; those figures do not, until the next statements. A stock that split 1:10 and is bought at
Rs 100 could take a target of Rs 980: the take-profit can never be reached and the monthly "target down" exit is
dead, leaving only the stop, the trail and the holding limit. The stored valuation's own date does not help: it
is the date of the price it was valued at. Holdings that went through a split were covered in November (VAL-16);
a stock bought **after** its split was not, and a check at the buy alone would be undone by the re-target at the
next pass.

## Change

- **What the app now knows.** Once a day (18:40, and at start-up when the stored list is over a day old) it reads
  NSE's corporate-action list for the last 760 days in one call and keeps the splits, bonuses and
  consolidations, about 150 rows, as one document replaced whole. Checked 23 Dec: the call takes about 1.3
  seconds and contains every split and bonus in the app's committed file for the same period. The daily list
  of row S7 carries it on. The ex-date adjuster of held stocks does **not** read it.
- **The rule** (`valuation_exit.share_basis`): the valuation target is used only when no split, bonus or consolidation
  has taken effect after the year-end the figures come from and up to today. When the app cannot know (no list,
  one that starts too late or is over a week old, a record that names no year), it is not used either.
- **Where:** at every buy, at the later re-target of a holding, and on the stock card, which says why in words.
  The buy then takes the standard k x ATR target, and the BUY journal line names the action, its date and ratio.
- **Peers.** The base of many stocks comes from the median multiple of the companies on the same route. A peer that split or
  consolidated since its own statements is left out of that median (its price is on the new share count, its figures
  are not), as is a holding company's stake filed before the subsidiary's split. The peer table names who was left out and
  is rebuilt as soon as the list is read. A list not read leaves nobody out; the stock's own check refuses then anyway.
- An answer that does not reach back to where it was asked to start, or holds under half the splits already held, is refused.
- "Not known" is a delay, not a loss: the re-target asks again at every pass and gives the holding its valuation target
  once the list is read.
- The stored valuation record carries the year-end (`statement_period_end`).
- `/healthz` `corporate_actions.share_log`: day read, start, number of rows.

## Money impact

EXIT level of new buys: a valuation target ratio-times too high is no longer possible for a split, bonus or
consolidation NSE lists, of the stock itself or of a peer its range is built from. Measured on 23 Dec for the 200 stocks with statements: 4 are refused - **BOSCHLTD (split and
bonus, ratio 20, ex-date that very day)**, TECHM (30 Nov), TRENT (4 Jun) and NESTLEIND (Aug 2025, still on the March
2025 statements here) - and take the k x ATR target. No score, size, stop or buy rule changes.

**On the day this ships:** the records stored before it name no year, so new buys take the k x ATR target until the
16:50 rebuild; those holdings take their valuation target at the first pass after it.

## Known limits

- A few statements may already be restated for the action (NESTLEIND's are). They are refused too: the app cannot
  tell, and a wrong target is worse than the standard one.
- A rights issue does not refuse the target. Of the 200 valued stocks two had one since April 2025 (M&MFIN, ADANIENT), both
  small against the price; a deep one (IDEA 2019) would leave the target too high until the next statements.
- The sector totals on the Den page still add a split peer's market value on its filed share count; display only.
- Demergers are not covered: NSE gives no ratio for them. (Row S27 part 2.)
- A holding that already took such a target before this change is not repaired; none is known.
- On the ex-date morning, a stock the 08:30 price top-up did not reach still has pre-split bars, so its ATR target and
  stop can be up to the ratio too wide for that day. Not buying a stock on its own ex-date would close that; it is
  a new buy rule and needs the owner's word.

## Independent review, 23 Dec

One reviewer and a skeptic: four points; three upheld and fixed or listed above, the fourth (a short NSE answer) refuted as
unproven but closed all the same. The one that mattered: the check looked only at the stock being bought. With the July
prices, a 10:1 consolidation of one peer (IDEA) more than doubled INDUSTOWER's target, 553.64 to 1,208.62.

## Tests

- `trading/tests/test_new_buy_valuation_basis_2026_12_23.py` (32): the rule on every date edge, the unknown cases, the
  two lists joined, the reproduced Rs 980 target at the buy and at the re-target, delay not loss, the list itself,
  the adjuster never reads it.
- `web/tests/test_share_log_job_2026_12_23.py` (12): when it is read, a refusal, the store, the health page, the record's year.
- Fixtures of `test_valuation_exit_2026_10_21.py`, `test_split_restates_valuation_target_2026_11_30.py`,
  `test_valuation_precompute_2026_10_21.py` and `test_stock_card_2026_11_26.py` now name the statement year and a
  known list; their assertions are unchanged, and the stock card's test gained two.
- Mutation check: 42 of 42 guards caught.

## Deployment

PR damandamanaulakh-tech/MARS#279 squash-merged 17:31 IST 23 Dec 2026 under the owner's standing go of 23 Dec ("Keep shipping the pending
approved"). All 12 CI checks passed on a3ef324; full local suite 5,609 passed; market closed, both rotations complete, write_error None,
pending exports 0. Main = `0019e02c0c21dc791f6d806e2f50f90836442679`. Live 17:33 IST: `/healthz` `build_commit` = `0019e02c0c21dc791f6d806e2f50f90836442679`, book save confirmed 17:33:09 IST by the new process,
write_error None, pending exports 0, and `/healthz corporate_actions share_log` shows the list since 23 Nov 2024 read that day (194 rows).
Still to see: the next 16:50 valuation rebuild, whose records name the statement year; until then a new buy takes the normal ATR target.
