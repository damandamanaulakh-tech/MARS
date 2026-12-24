# NEW-37 — open futures of each stock and the day's FII and DII cash figures (rows D2, D45 part 1)

MARS Upgrade Table rows D2 and D45: approved. 23 Dec 2026: "Keep shipping the pending approved".

## The faults

- **D2.** Open interest came from a file that ends on 11 Aug 2026. Since then its part of the Swing and Positional score has been the neutral 50
  for every stock, and the register and two triggers showed August. Price and positions were compared over each series' own last days,
  not the same ones. A day dated ahead passed as fresh here and in the option-chain check.
- **D45 (1).** NSE's figure of what foreign and domestic institutions bought and sold is read when stocks are scored and then thrown away. The
  window of five sessions was filled from NSDL's weekly page, so in mid-week it ended with last week's days.

## Change

- NSE's daily F&O file is stored each evening (`web/nse_files.py`), newest day first, nine days a run until 25 sessions are held. It equals the
  committed history on 844 of 844 stock-days compared. The register, the two triggers and the stock card read it.
- One rule says when two days may be compared, for the score, the stock card and both triggers: the newest is at most ten days old and not ahead,
  none is missing in between, and no share action or one-day jump lies between them. Open interest is counted in shares, so a 1:5 split used to
  read as "+400%, shorts building" for five sessions.
- **It is not put back into the score.** Tested first (`research/futures_oi_2026-12-23/`): over 76,807 readings it says nothing about the next 5, 20
  or 60 sessions. The switch "Futures Open Interest in Score" is off by default; a backtest never uses it.
- NSE's evening cash figure is stored. It is the figure used for its day; NSDL's settled figure fills the days it is missing. The data-sources
  page says so.

## Money impact

- Open interest: none while the switch is off, which is the state since August. On, a Swing or Positional score moves by at most 1.25 points.
- **Cash flows: a small change to the score of every segment except Momentum.** The newest day was already read live from NSE; what was missing in
  mid-week were the days between last Thursday and yesterday. On the morning of 22 Dec the old window is 14, 15, 16, 17 and 21 Dec (+973 crore,
  money-flow reading 58) and the new one 15, 16, 17, 18 and 21 Dec (+5,650 crore, reading 90), because foreign investors bought 7,039 crore on
  the missing 18 Dec. That adds about 1.3 points to an Intraday, Short or Swing score and 0.6 to a Positional one that day; on another day it can
  take as much away. The formula and its weight are unchanged. FII flow was itself tested on 25 Aug and showed no edge. The market state does
  not depend on it (the figure is only named in its sentence).
- The window never reaches back more than 14 days. Before, when a database read failed, it could join today's figure to four days of August.

## Independent review (23 Dec: a reviewer, then a skeptic)

Seven points, six upheld and fixed; the seventh was older than this change and is fixed too. The two triggers still read July for the 174 stocks of
the price file; a split read as shorts building; the triggers compared across the August gap; one failed read removed the reading for the day; the
22 Dec example above left out the live day; five sentences on the screens were not true.

## Known limits

- No reading for five sessions after a one-day jump beyond x0.55 to x1.9 (129 of 109,776 stock-days since July 2024, `jumps.py`).

- The five stored days before the first evening still come from NSDL.
- The first runs fill the gap from November; the days from 12 Aug to then stay missing (no reading compares across a gap).

## Tests

- `web/tests/test_open_interest_2026_12_23.py` (31). Mutation check: 56 of 56 guards caught.
- `trading/tests/test_futures_oi.py`: its price series now carries dates, as real ones do.
- Full local suite 5,819 passed, none failed.

## Deployment

PR damandamanaulakh-tech/MARS#286 squash-merged 04:08 IST 24 Dec 2026 under the owner's order of 23 Dec ("ship open interest after evening files once all
12 checks pass"). All 12 CI checks passed on 800754a; full local suite 5,819 passed; market closed, no job running, write_error None, pending exports 0.
Main = `ac25104b45b2d4b011259a9c426b90bd7002f022`. Live 04:09 IST: `/healthz` `build_commit` = `ac25104b45b2d4b011259a9c426b90bd7002f022`, book save confirmed 04:09:33 IST by the new process,
write_error None, pending exports 0. Still to see: the first evening's open interest and cash figure (24 Dec, after 18:52 IST).
