# NEW-35 — bad price bars, holes in the sector index, the FII flow's day, and prices a scan downloads (rows D14, D15, D18, D29)

MARS Upgrade Table rows D14, D15, D18 and D29: approved. 23 Dec 2026: "Keep shipping the pending approved".

## The faults

- **D14.** The price store wrote every bar it was given: a date in the future, a price of zero or none, a high below the low.
- **D15.** A sector index that missed one day kept that hole for ever: the refresh asks only for days newer than the last one.
- **D18.** NSDL's report of foreign investors' flows carries the session before it, so each flow is moved to the previous report's
  date. The first row of the two-month window has no previous report there: its day was guessed. After a bank holiday the guess is
  wrong and the same flow stood on two days. A session without a report was not mentioned anywhere.
- **D29.** Prices a scan had to download (a stock whose morning top-up failed) were used once and dropped, so each of the later
  passes that day downloaded them again.

## Change

- **D14** (`trading/history_store.py`): every bar is checked before it is stored, and before it is merged, so a bad one never
  replaces the good one already there. A price may sit 0.5% outside its day's range (rounding, split-adjusted prices). A missing or
  negative volume becomes 0 and the day is kept. The 08:30 journal line names the stock, the day and the reason.
- **D15** (`web/scheduler.py`): a day more than half of the sector indices have and one lacks, in the last 45 days, is asked for again once
  a day. What is still missing is named in the journal.
- **D18** (`trading/signals/fii_nsdl.py`): the guessed first row is no longer stored; an earlier run stored that flow under its real
  day. The journal names each session without a flow of its own.
- **D29** (`trading/data.py`, `web/scheduler.py`): a scan's Upstox downloads go to the store on their own thread, merged like a top-up,
  with the same split check. Yahoo's prices are never stored. A stock with under 300 stored days, or whose download does not reach
  back to its stored days, is left to the morning top-up: a half-year stored alone would hide it from the momentum score.

## What D18 does not change, and why

The row proposed taking the previous trading day from the calendar. Measured first against NSE's own daily figures: of the 17 reports of
2018-2022 that followed a session without one, 11 carry both days together, 6 the earlier day alone and none the later day alone. The
calendar rule would have moved every one of them to the wrong day. The present rule stays.

## Money impact

None by rule: no buy, sell, stop, target or size rule changes. Prices: none of the 532,977 bars in the committed study panel is
refused. FII: the guessed row was one to two months old, outside the five days the score adds up.

## Known limits

- 0.5%, 45 days and "more than half" are ASSUMED.
- Bad bars stored before this ships stay until their stock is written again; its next write drops them.
- A price that is wrong but possible (a spike inside a sane range) is not caught here; that is row D30's subject.

## Tests

- `web/tests/test_price_bars_2026_12_23.py` (26). Mutation check: 40 of 40 guards caught.
- Full suite pending.
