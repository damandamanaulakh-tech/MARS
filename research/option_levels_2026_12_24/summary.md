# Result (24 Dec 2026): option levels predicted nothing; dear options were dear

608 evening files of NSE, 8 July 2024 to 22 December 2026, 285 stocks, 5,930 stock-expiries over 29 expiry days. `result.json` holds every figure.

| Question | First half (to 30 Sep 2025) | Second half | Answer |
|---|---|---|---|
| Price ends beyond the strike with the most open calls (chance in brackets) | 27.8% (26.8%) | 27.0% (27.1%) | the "call wall" does not hold |
| Price ends beyond the strike with the most open puts | 26.9% (26.9%) | 34.0% (34.5%) | the "put wall" does not hold |
| Price ends nearer to max pain than to its mirror point (chance 50%) | 45.4% | 52.8% | no pull |
| Volatility in the top fifth of its past year: priced in, then seen | 36.4%, 32.4% | 36.4%, 33.0% | the stock moved less than priced in: 4.0 points (error 2.7) and 3.4 (1.3) |
| Volatility in the bottom fifth: priced in, then seen | 25.0%, 23.0% | 23.1%, 25.2% | no clear answer |
| Return after high or low volatility against the other stocks, 20 sessions | -0.35 to +0.27 points | -0.25 to +0.28 points | says nothing on direction |

- A wall at 5% away is passed in about 27 of 100 cases because a stock moves that far that often; the open contracts there change nothing.
- One reading a stock and expiry. All stocks share the same expiry days, so the 29 days are what counts: the uncertainty of a wall figure is 3 to 6 points, of max pain 3 to 4.
- Max pain is judged on the 4,929 cases where it stood 0.5% or more from the price; with all of them 46.5% and 52.0%, the same answer.
- The price ended inside the move the options priced in in 69 of 100 cases.
- **Read a week before the expiry** (added after the review of 24 Dec, `last_days` in `result.json`): 5,957 cases; past the wall in 18.3 of 100, by chance 17.5; nearer to max pain in 43.6
  (error 2.5 over the 29 expiry days: if anything the price ended away from it). The page shows the set that fits the days left, each side by itself.
- The page prints this answer beside the levels. `python run.py <folder> history` writes the file of past volatilities that comes with the app.
