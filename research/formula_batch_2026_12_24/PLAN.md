# Formulas from the "not in MARS" list: test plan, written before any result was read

24 December 2026. Owner: "make a fresh set of shipment with all formula addition where the table says not in MARS ... to run
few test we take all closed trades as universe, I can run on Colab". Written and committed before `formula_tests.py` was run on
any trade. Looked at beforehand: column lists, the row count of the observation table, and the live exit numbers.

## Two universes, one program

1. **The owner's closed trades** (Reports, Trades download; run by the owner on Colab). It answers: which rule would have kept us out of
   our losers, or sold them better? It cannot show stocks MARS never bought, and it covers one market of about three months.
2. **The 12-year panel** (this repository; run here): the 11,055 month-end picks of the Momentum scan of 2015 to 2026 (`am07 >= 62`, 6-month
   return above 0) from `research/ash_formula_study/observations.csv.gz`, prices from `data/history_upstox_export_2026-07-19.zip`. Judged in
   two halves: to 30 June 2020, and after. Survivors only, so levels are flattered; differences between rules are what counts.

A rule goes on only when the panel supports it. Our own trades alone never switch a rule on: too few, one market.

## The base every rule is compared with

The live exits replayed on daily bars: Momentum stop = max(5%, 2 x ATR14) capped at 15%, target 8 x ATR14 held within 10 to 60%, trail 15% from
the highest price once above entry, 200 calendar days. Other segments: their own live numbers. Within a day: a gap through a level fills at the
open; stop before target when both are touched. Costs 0.25% a round trip. No score-decay exit, danger layer, rotation or cash limit: a
rule that passes here still needs the full-book replay before a switch is offered.

## Entry rules (keep the buy only when true). Published settings, none tuned

| Id | Row | Rule at the signal close |
|---|---|---|
| E01 | P16 | score without the latest 21 sessions is still 62 or more |
| E02 | P18 | score with downside-only volatility (semi-deviation x root 2) is 62 or more |
| E03 | P19 | score crossed 62 within the last 5 sessions |
| E04 | P20 | closed above its 200-day average 10 or more sessions in a row |
| E05 | P21 | close above the weekly and the monthly Supertrend(20,2), completed bars only |
| E06 | P27 | 252-day volatility 60% or less |
| E07 | P24 | Nifty above its daily Supertrend(10,3) (market rule) |
| E08 | P11 | a pocket pivot within the last 5 sessions (up day, volume above every down-day volume of the 10 sessions before, close above the 50-day average) |
| E09 | app rule 91 | 100-day EMA above 300-day EMA |
| E10 | app rule 312 | 12-day EMA above 26-day EMA |
| E11 | app rule 313 | MACD(12,26,9) line above its signal line |
| E12 | app rule 308 | ATR(20) above ATR(20) of 40 sessions ago |
| E13 | app rule 354 | Heikin Ashi: EMA20 above EMA50, ADX14 25 or more, last candle up |
| E14 | app rule 490 | pulled back 25% or more of its 60-session rise (low to high) and still above the 50-day average |
| E15 | app rule 317 | 5-day average crossed above the 50-day average within 5 sessions |
| E16 | F12 | no more than 8% above the 20-day average and up no more than 15% in 5 days (tested before; repeated on our trades) |
| E17 | U20 | share price Rs 50 or more |
| E18 | P15 | the Rs 1.5 lakh minimum ticket is 2% or less of the 5-day average traded value |
| E19 | U8 | average delivery 25% or more over 20 sessions (data from June 2019 only: halves split at 31 Dec 2022) |
| E20 | F19 / U22 | 20-day return above 0 and close above the 50-day average |
| E21 | P13 | not in the three calendar months that were worst before 30 June 2020 (chosen there, judged after) |
| E22 | U30 | bought no more than 0.5% above the signal close (our trades only: the panel buys at the signal close) |
| E23 | F21 | 60-day correlation with every pick bought earlier the same day is 0.85 or less (our trades only) |
| E24 | F10 | buy only if the price trades 1% above the signal within 3 sessions, at that price (panel and our trades) |

## Exit and size rules (same buys, other sale)

| Id | Row | Rule |
|---|---|---|
| X01 | R1 | stop moves to entry + cost once the price is up 1 x ATR; X01b +5%; X01c +8% |
| X02 | R3 | chandelier: highest high of 22 days less 3 x ATR22, in place of the 15% trail |
| X03 | P25 | sale at the close below the daily Supertrend(10,3), in place of the trail |
| X04 | R16a | half sold half-way to the target, the rest runs on |
| X05 | R16b | a third at 1/3, a third at 2/3 of the target distance, the rest runs on |
| X06 | U29 | half sold at 2R (R = distance to the stop), the rest on the trail without a target |
| X07 | U28 | sale at session 10 (X07b: 20) when the gain is under 1R |
| X08 | U18 | stop judged on the close, with a hard stop at twice the distance |
| X09 | U14 | a stop within 0.5% under the 10-day low, the prior day's low or a round number moves 0.5% below that level |
| X10 | R5 | at the target, no sale: the stop goes to the target less 1 x ATR and the 15% trail runs on |
| X11 | R4 | lock and trail: at +10% lock +5%, then 5% more for each further 5% |
| X12 | Z13 | add half a ticket at +8% and at +16% (the code that exists, off) |
| X13 | Z12 | add half a ticket once at half the stop distance, total risk kept by a closer stop |
| X14 | T8 | sold at the close of session 5, stop and target as live |
| X15 | R1 | live trail armed only after +0.5 x ATR above cost (Short, Swing: our trades only) |
| X16 | U2 | stop max(fixed, 2 x ATR14) capped at 15% for Short, Swing, Positional (our trades only) |
| S01 | app rule 141 | the same rupee risk on every trade (size = 1 / stop distance), same total money |
| S02 | Z2 | equal tickets against size by score and volatility (the live slab formula, same total money) |

Left out here because the data is missing or needs its own study: P17, P22, P23 (company figures from May 2023 only), P28 (no history of
estimates), P26, F20, U22 on 5-minute bars and X10-limit orders (Intraday buying is off), P9, P10 (no option history), Z11, U5 (book rules).

## Reading the result

- Entry rule: average net result of the kept buys against all buys, and of the refused buys, in each half. PASS when the kept buys beat
  all buys in both halves by at least 0.10 points a trade, a 6-month block resample (2,000 draws) agrees 9 times in 10 in both halves, and it
  refuses no more than 70% of the buys. STRONG when, besides, the refused buys lost money in both halves.
- Exit and size rule: average net result a trade against the base in each half, same resample. PASS when better in both halves, 9 in 10 in both,
  and the worst 6-month block is not more than 1 point worse.
- Everything is reported, also what fails. No setting is changed after a result is seen. Where a rule has two settings (X01, X07) the one
  better before July 2020 is the one that is judged.
- 24 entry and 18 exit or size rules are tried. By luck alone about one in a hundred passes both halves, so 0 or 1 false pass is expected.
- A PASS means "worth a full-book replay", not "switch on". The switch stays with the owner.

## Correction after the first run (24 December 2026, before any result was reported as a finding)

`panel_first_run/` is that run, kept. Reading X13 (add when the price is down) showed two mistakes of the replay, both in its favour:
- a day that fell through the add price and on through the closer stop counted as sold only when it also closed under that stop. Falling
  to the lower price it must pass both, so it is now sold at the closer stop that same day;
- its losers hold 1.5 tickets and its other trades 1, so an average per trade made losses look smaller. X12 and X13 are now read per rupee
  put in, and the money result per first ticket is shown beside it.
No rule, setting or pass mark changed. Sessions held are printed for information only.

## Part 2: the full book for the rule that passed (written before this run)

After the correction one of the 42 rules passes: X08, the stop judged on the day's close with a hard stop at twice the distance. One pass in 42 can be
luck, so it goes through the whole-book replay of `scripts/stop_cooldown_study.py`: real cash, position and sector limits, costs, daily buying,
six windows, the same 191 stocks. Arms: `live` (stop max(5%, 2 x ATR14), touched in the day; run again on today's code) and `close`
(the same stop judged on the close; touched in the day only at twice the distance). Pass mark of that study, unchanged: more total return than `live`
before July 2020 and after it, and no window's deepest fall more than 2 points worse. The same stocks and years as the first test, so this
checks the size and the cash effect; it is not new evidence.
