# Does the futures open-interest reading say anything about later returns? (row D2, 23 Dec 2026)

The reading (`trading/signals/futures_oi.py`) compares the change in a stock's open futures over five sessions with its price change:
rising positions with a falling price read as shorts building (low), falling positions with a rising price as shorts covering (high).
It carries 5% of the Swing and Positional score, so it can move a score by at most 1.25 points.

**Data.** The committed open-interest history (8 July 2024 to 17 July 2026) on the 174 study stocks that have futures: 501 sessions,
76,807 readings. Returns are each stock's next 5, 20 and 60 sessions minus that day's median stock. The two halves are judged apart.

**Result: no information.** The average daily rank correlation is between -0.015 and +0.014 in all six cells. The bands do not line up in order at
any horizon. At 5 sessions both the lowest and the highest readings trail the middle; at 20 and 60 sessions the lowest band ("shorts
building") is the best of the first half and one of the two worst of the second.

**So** the score keeps the neutral 50 it has had since the file went stale in August. The switch (MARS Den, Algo settings) "Futures Open Interest in Score" turns
it on. The stock card shows the reading either way.

**Splits.** Open interest is counted in shares, so a 1:5 split read as "+400%, shorts building" for five sessions. The reading now says nothing
when a share action or a one-day jump beyond x0.55 to x1.9 lies between the two days (`jumps.py`: 129 of 109,776 stock-days). The study above
was run before that; those days are 0.1% of it.

`study.py` regenerates `output.txt`. `readings_2026-12-22.csv`: what the switch would do on 22 Dec, 218 stocks, average -0.31 points.
Limits: two years, large and mid caps that exist today, no costs.
