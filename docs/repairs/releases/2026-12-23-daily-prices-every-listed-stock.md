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

- every session between the stored last day and the new one had its file read, and NSE's own previous close is the close
  already stored, so no day is missing in between;
- no split, bonus, rights issue or demerger has its ex-date between the two (NSE's list, row S7);
- the move is within 30%: beyond that only a split explains it.

A day whose file never comes was no session when the next file's previous closes are the stored closes of nearly every stock
(200 stocks, 90%): a holiday the app's list lacks then stops nothing. Anything else waits for the weekly Upstox pull. The stored record keeps the last day **Upstox** gave (`upstox_end`): the weekly
pull judges freshness by that day, not by NSE's bars, and replaces them. A chart that shows such bars says so. A missed
evening is made up for a week. A new listing gets its first bar the same evening.

**Part 2, the morning top-up.** A stock counts as refreshed only when the database confirms the save. The journal line names
the ones that failed and the ones with no Upstox key, holdings first; the failed ones are asked once more, for at most five
minutes, before the 09:20 scan. "Too short" is checked before "recent", and two years are asked for once Upstox has
answered for both: a year before the listing answers "no candles", a refused request is asked again next time, and a refused
newest year is a failed stock, not an old history saved as today's. The second try adds to the morning's report, so what the
08:30 run did not reach stays on the page. The weekly pull's line names the same two groups.

The News & Data Sources page has two new rows: the traded stocks' daily prices, and NSE's evening file.

## Money impact

ENTRY, small: a stock whose morning save or fetch failed is asked again before the 09:20 scan, so it is scored on yesterday's
bar instead of an older one; that can delay the scan by about five minutes on a bad morning. The weekly ranking of the
scan list reads this week's turnover for stocks outside it instead of last week's. No buy, sell, stop, target or size rule
changes, and no rule reads an evening bar: the scan and the exit check use only the days Upstox gave (`trading/data.py`), and so
does the breadth reading the entry gate uses (`trading/breadth.py`); the screens' whole-market number reads every day.

HELD, rare: after a split the app replaces a held stock's stored history with a full download. If Upstox refuses one of the
three newest years twice, nothing is replaced and the next pass tries again; an older year refused twice ends the download there,
and the journal says where the history now starts. Before, a shorter one could replace the full one without a word.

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

- `web/tests/test_daily_prices_every_stock_2026_12_23.py` (45): the file, each condition, a missed evening, a gap, a pull that
  lands in between, a refused save, a refused year, the retry, both page rows, the chart line. The writes also ran on a real
  MongoDB 8 server.
- Two older tests now say that a short history is fresh only once two years were asked for.
- Mutation check: 85 of 85 guards caught.
- Independent review (two readers, one skeptic), 23 Dec: 15 points, 13 of them distinct, all upheld and fixed. The ones that
  mattered: a refused second year marked as asked; only 200 failed stocks asked again; the second try replacing the
  morning's report; an evening bar read by the scan for a stock just added to it.
- Second review (a reader on the fixes, then a skeptic): seven points, all upheld and fixed: one old year refused could block a
  held stock's history after a split; an unknown holiday stopped every stock; three wrong days or reasons on the page; the entry
  gate's fallback read evening bars; "five minutes" is "about five".
- `trading/tests/test_danger_guard_2026_11_27.py` measures the trimmed journal the way the trim does, row by row. It measured the whole list as one text, up
  to 800 bytes more, and failed in CI on this row because the rows happened to end 4 bytes under the 2 MiB cap. The limit is unchanged.

## Deployment

PR damandamanaulakh-tech/MARS#281 squash-merged 20:52 IST 23 Dec 2026 under the owner's standing go of 23 Dec ("Keep shipping the pending
approved"). All 12 CI checks passed on 6048dc1; full local suite 5,674 passed; market closed, both rotations complete, no job running,
write_error None, pending exports 0. Main = `45bf6cb4cd78e42cb83b8c182725012cd1b7c0fd`. Live 20:54 IST: `/healthz` `build_commit` = `45bf6cb4cd78e42cb83b8c182725012cd1b7c0fd`,
book save confirmed 20:53:58 IST by the new process, write_error None, pending exports 0. Still to see: the first evening file stored for
every listed stock, and the first 08:30 top-up on this build.
