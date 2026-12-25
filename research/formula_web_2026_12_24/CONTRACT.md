# Formula web: the contract every family file follows

The owner of MARS (a paper-trading app; he is not a programmer) wants one program, run in Google Colab on the file of
his closed trades, that reads EVERY formula the app has for each closed trade as of the session before it was bought,
and shows what each formula would have kept or left out. It imports the app's own `trading` package (never copies of
its formulas) from `fw/src` and the frame in `fw/build/formula_web` (core.py, tradesfile.py, prices.py, dev.py: read them first).

Run anything with:  `cd fw/build && PYTHONPATH=$PWD:$PWD/../src python3 ...`
Test data, offline:  `from formula_web import dev; ctx = dev.ctx()`  (191 stocks to 17 July 2026, 159 made-up buys Jan-May 2026).

## What a family file is
`formula_web/f_<family>.py` with
- `FORMULAS: list[core.F]`: every reading the file can return (built in code when there are many, e.g. 112 triggers).
- `compute(ctx: core.Ctx, tr: core.Trade) -> dict`: `{F.id: value}` for this one buy.
- optional `prepare(ctx)`: called once before the first trade (trades come oldest first), for day-by-day state or files; keep it in `ctx.extra["<family>"]`.

Values: `yesno` -> True / False / None; `number` -> float / None; `label` -> short str / None.
**None means "cannot be known offline"**. Never guess, never return the app's neutral 50 as if it were measured.

## Rules that are not negotiable
1. **No look-ahead.** A buy-day reading uses only `ctx.cut(ticker, tr.day, tail)` (bars strictly before the buy day),
   `ctx.pool(tr.day)`, `ctx.cut("^NSEI", tr.day)`, `ctx.vix_before(tr.day)`. Readings of what happened after the buy
   (sale replays, paths) belong to stage "Sale rules" only and are named as outcomes.
2. **The app's functions, called as the app calls them** (the inventories in `fw/inv/*.txt` give each call, its traps
   and what must be stubbed). No re-implementation unless the app has no importable function; then copy the rule
   exactly and name the line in `F.source`.
3. **Today's rules.** Readings are today's formulas on that day's prices, not what MARS decided then. Where a rule
   began later than some trades, put it in `F.exact` as "today's rule: since <date>".
4. **Approximations are labelled** in `F.exact` ("approx: <why>"), e.g. the pool stands in for that day's scan list.
5. `compute` never raises: guard each block, return None for what failed and call `ctx.say("...")` once with the reason.
6. Every clock default is passed a date (`today=`, `now=`, `when=`): nothing may read today's date.
7. Speed: a family reads the 159 test buys in 60 seconds or less. Cache per day what is the same for all buys of a day.
8. Prices in `ctx.bars` are on the basis of today's candles; `tr.px` is the fill on that basis (`tr.raw_px` as booked).
9. Plain words. `F.name` is read by the owner: short, no code names, no abbreviations he has not seen in the app
   (he knows: score, floor, stop, target, trail, ATR, VIX, Nifty, breadth, segment names Momentum/Intraday/Short/Swing/Positional/Ocean).
   `F.rule` = MARS's pass mark in words ("62 or more for Momentum"). `F.record` = what a longer test said, in one
   plain sentence, taken from the result files the inventory names; "" when never tested.
10. Write only your own two files: `formula_web/f_<family>.py` and `formula_web/test_f_<family>.py`. Never edit
    core files, `fw/src`, or anything else; never run the app's test suite; no network.

## The test file (run it as a script; it must end with "OK <n formulas> <seconds>")
- every key `compute` returns is in FORMULAS, ids are unique, values have the declared kind;
- **look-ahead check**: for 25 buys, build a second Ctx whose bars from the buy day onward are multiplied by 3
  (and Nifty/VIX alike) and assert every buy-day reading is identical;
- at least five hand checks of a reading against a direct call of the app's function on `ctx.cut(...)`;
- the share of None per formula is printed, so that a silently dead reading is seen;
- time for all test buys is printed.

## Stages (core.STAGES) and roles (core.ROLES)
Use exactly those strings. `where` names the segments in the owner's words.
