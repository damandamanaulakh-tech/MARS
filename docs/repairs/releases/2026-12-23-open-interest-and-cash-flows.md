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
- The reading compares the same two dates, and says nothing when the record is over ten days old, has a gap, or is dated ahead.
- **It is not put back into the score.** Tested first (`research/futures_oi_2026-12-23/`): over 76,807 readings it says nothing about the next 5, 20
  or 60 sessions. The switch "Futures Open Interest in Score" is off by default; a backtest never uses it.
- NSE's evening cash figure is stored. It is the figure used for its day; NSDL's settled figure fills the days it is missing. The data-sources
  page says so.

## Money impact

- Open interest: none while the switch is off, which is the state since August. On, a Swing or Positional score moves by at most 1.25 points.
- Cash flows: the money-flow part of the score of every segment except Momentum now reads the true last five sessions. On 22 Dec the window
  changes from 11-17 Dec (+8,699 crore) to 15-21 Dec (+5,650 crore); both score 90, so no score moves that day. In a week when flows turn,
  it turns up to four sessions sooner. The formula and its weight are unchanged. FII flow was itself tested on 25 Aug and showed no edge.

## Known limits

- The five stored days before the first evening still come from NSDL.
- The first runs fill the gap from November; the days from 12 Aug to then stay missing (no reading compares across a gap).

## Tests

- `web/tests/test_open_interest_2026_12_23.py` (25). Mutation check: 40 of 40 guards caught.
- `trading/tests/test_futures_oi.py`: its price series now carries dates, as real ones do.
- Full suite pending.
