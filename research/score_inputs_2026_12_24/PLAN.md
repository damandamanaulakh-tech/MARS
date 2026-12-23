# Which score inputs earned? (rows P12, A5; Shipment set 2, part 6)

Written on 24 Dec 2026, before any result was looked at.

**Data.** The 191 stocks of `data/history_upstox_export_2026-07-19.zip` (daily, 2014 to July 2026) and Nifty. Every fifth session, each stock's inputs from
the app's own functions on the days up to then: the two halves of the Momentum score (6 and 12-month return over volatility; low volatility and traded
shares) and the six technical inputs of the other segments' score (1-month return, volume, strength against Nifty, return over volatility, closeness to the
20-day high, sector). Earnings growth, analysts, news and open interest have no past to test and are said to have none.

**Question 1 (P12).** For each input: the average return over the next 60 sessions of the fifth of stocks with the highest value that day, less that of the
lowest fifth. Before and after 30 June 2020. "Earned" = above 0 in both halves and 2 standard errors above 0 over all days (errors from 60-session blocks).
"Against" = the mirror image. Anything else = "no clear record". Also, for each fifth, the share of stocks that beat the average stock of the same day.

**Question 2 (A5).** What followed a Momentum score in the past, by band (under 62, 62 to 70, 70 to 80, 80 and over) and above or below the 200-day
average: how many were higher after 1, 3, 6 and 12 months, and the middle result, beside the same for every stock on the same days.

**Known in advance.** The panel holds today's survivors, so all levels are flattered; only differences count. Earlier studies found that no entry signal
tested here held up after 2020. Nothing is re-weighted from this: it is shown in MARS Den and beside a pick. A change of weights would be its own row.

*Added after the review of 24 Dec:* the program follows a stock for 63 sessions (three months of trading), not the 60 written above. At a true 60 all nine answers
are the same (momentum +2.19 and +2.55, t 2.6).
