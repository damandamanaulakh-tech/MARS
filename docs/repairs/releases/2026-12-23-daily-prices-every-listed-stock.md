# NEW-33 / XR-069 — a daily price for every listed stock, and a morning top-up that says what it did not get (row D27)

Owner, 2 Dec: daily prices for every universe stock. MARS Upgrade Table row D27: approved. 23 Dec 2026: "Keep shipping the
pending approved".

## The faults

- **Coverage.** The stocks the app scans, holds or measures the market with get yesterday's bar every morning. The other
  listed stocks (about 1,500) got new bars only from the weekly pull, so the whole-market breadth figure, the
  register's market view and their charts were up to a week old.
- **"Done" that was not done.** The morning top-up counted a stock as refreshed when the database had refused the save; a
  stock with no Upstox key dropped out of the count without a word; a failed stock waited a day; and a history that was too
  short but recent waited for its two years of bars.

## Change

**Part 1, the evening file** (`web/nse_bars.py`, 19:40 IST, again at 21:10 for a late file). NSE's end-of-day file holds the
day of every listed stock in one download (0.3 s). The step adds that bar to the stored history of the stocks outside
the scan list, holdings and the 191 study stocks, which are never touched. A bar is added only when

- NSE's own previous close is the close already stored, so no day is missing in between;
- no split, bonus, rights issue or demerger has its ex-date between the two (NSE's list, row S7);
- the move is within 30%: beyond that only a split explains it.

Anything else waits for the weekly Upstox pull. The stored record keeps the last day **Upstox** gave (`upstox_end`): the weekly
pull judges freshness by that day, not by NSE's bars, and replaces them. A chart that shows such bars says so. A missed
evening is made up for a week. A new listing gets its first bar the same evening.

**Part 2, the morning top-up.** A stock counts as refreshed only when the database confirms the save. The journal line names
the ones that failed and the ones with no Upstox key, holdings first; the failed ones are asked once more, for at most five
minutes, before the 09:20 scan. "Too short" is checked before "recent", and two years are asked for once, so a new listing
is not asked for them every day. The weekly pull's line names the same two groups.

The News & Data Sources page has two new rows: the traded stocks' daily prices, and NSE's evening file.

## Money impact

ENTRY, small: a stock whose morning save or fetch failed is asked again before the 09:20 scan, so it is scored on yesterday's
bar instead of an older one; that can delay the scan by up to five minutes on a bad morning. The weekly ranking of the
scan list reads this week's turnover for stocks outside it instead of last week's. No buy, sell, stop, target or size rule
changes, and no rule reads the evening bars of a stock the app trades.

## Measured, 23 Dec 2026

- NSE's file of 22 Dec against Upstox's bar, 28 random stocks: open, high, low, close and volume equal on all 28.
- The file covers 2,639 of the app's 2,678 listed stocks.
- NSE's "previous close" is as traded even on an ex-date (TECHM, 1:1 bonus, 30 Nov: previous close 1,813.90, open 911), so it
  proves that no day is missing but not that there was no split. That is why the other two conditions exist.

## Known limits

- A small bonus (1:10) on an evening when no NSE list of the last week is held would be stored as a fall until the weekly pull.
- NSE publishes the file in the evening; if it is not there at 21:10 the next evening adds both days.
- The weekly pull asks Upstox for these stocks exactly as before; this step does not shorten it.

## Tests

- `web/tests/test_daily_prices_every_stock_2026_12_23.py` (20): the file, each condition, a missed evening, a gap, a pull that
  lands in between, a refused save, the retry, both page rows, the chart line.
- Two older tests now say that a short history is fresh only once two years were asked for.
- Mutation check: 42 of 42 guards caught.
