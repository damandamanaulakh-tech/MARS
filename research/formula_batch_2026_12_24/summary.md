# The formulas the Upgrade Table marks "not in MARS": what 12 years say

24 December 2026. Plan and pass marks: `PLAN.md`, committed before each run. Program: `formula_tests.py` (its score equals the app's on all 11,055
buys; stops, targets and replay checked in `trading/tests/test_formula_batch_2026_12_24.py`). Results: `panel/`, `book/`. The first run, with a mistake in
two rules, is kept in `panel_first_run/`.

## Answer

41 rules were tried on the 11,055 Momentum buys of 2015 to 2026 (22 buy rules, 19 sale and size rules; the four others of the plan need the owner's own trades). **No buy rule passes. One sale rule passes: the stop judged on the day's close (U18).**

## The rule that passes

| | Before July 2020 | After |
|---|---|---|
| Net result a trade, live rule | 0.89% | 3.05% |
| Stop judged on the close, hard stop at twice the distance | 1.31% | 3.43% |
| Block resamples in which it is better | 99% | 97% |

Whole book (Rs 5 crore, cash and sector limits, costs), pass mark of the October stop study:

| Window | Live | On the close | Deepest fall, live | On the close |
|---|---|---|---|---|
| 2015-16 | -6.32% | -7.15% | -11.14% | -11.85% |
| 2017-18 | +23.68% | +28.19% | -16.18% | -15.77% |
| 2019-20H1 | -1.15% | -0.82% | -2.37% | -2.55% |
| 2020H2-22 | +26.52% | +30.99% | -17.34% | -15.96% |
| 2023-24 | +58.45% | +58.91% | -13.57% | -12.92% |
| 2025-26H1 | -5.18% | -6.30% | -5.71% | -7.17% |

More total return in both halves (+4.0 and +3.8 points, about Rs 20 lakh and Rs 19 lakh) and no window falls more than 2 points deeper: **PASS**. With these
reservations: it was worse in two of the three losing windows, the latest one among them; one pass in 41 tries can be luck (0 or 1 false pass was
expected); the replay sells the live rule at every touch while the app looks every 30 minutes, so the live rule is a little better than shown;
both tests use the same stocks and years; Momentum only. It is worth a switch that starts off, not a switch-over.

## Buy rules: none passes

Better in both halves but not surely: score without the latest month (+0.15, +0.01 points a trade), downside volatility (+0.01, +0.00: it changes
almost no buy), a 25% pullback (+0.30, +0.38, refuses 7 buys in 10), leaving out the three worst months (+0.58, +0.31, 82% sure after 2020).
One half only: fresh cross of 62, ten closes above the 200-day average, weekly and monthly trend, Nifty's Supertrend, EMA 100/300, MACD, Heikin
Ashi, not stretched, price above Rs 50. Worse in both: volatility cap, pocket pivot, EMA 12/26, growing range, 5/50-day cross, delivery 25%, 20-day
trend, waiting for +1%. The 2%-of-turnover ticket limit touches 1 buy in 100.

## Sale and size rules

Worse in both halves: stop to cost (three settings), chandelier, Supertrend trail, selling in halves or thirds, 10 or 20 sessions without progress,
profit locks, averaging down, a 5-session hold, equal rupee risk. One half only: half at 2R with the rest running (-0.15, +0.52), running past the
target (-0.07, +0.73), adding to winners (+0.01, -0.21). Moving a stop off an obvious level changes nothing. Equal tickets beat the size by score
by 0.3 points in both halves, not surely (90%, 81%).

## Limits

Survivors only, so levels are flattered. Month-end buys only. The replay has no score exit, danger layer, rotation or cash limit (the book run has cash
limits). Short, Swing, Positional and Intraday are not tested here: the owner's closed trades do that (`own_trades.py`, the Colab notebook).
