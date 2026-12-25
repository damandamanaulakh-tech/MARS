# Do option levels say anything? (rows P9, P10; Shipment set 2, part 5)

Written on 24 Dec 2026, before any result was looked at.

**Data.** NSE's own evening file of all futures and options, every session from 8 July 2024 (the first day of the present format) to 22 December 2026. For
each stock and day the expiry read is the nearest one at least 7 days away. The stock's price is the file's own.

**Levels.** The strike with the most open calls above the price ("call wall"), the one with the most open puts below it ("put wall"), max pain (the strike at
which option holders would be paid least), and the implied volatility at the price (mean of call and put at the nearest strike that traded).

**Questions, one reading a stock and expiry (the first day the expiry is the one read), judged on the price on the expiry day:**

1. Walls. Does the price end beyond a wall less often than its distance alone says? Expected: the share of all stock-expiries whose move, counted in units
   of its own implied volatility, went at least as far. A wall "holds" if the real share is lower by 2 points or more, in both halves of the period.
2. Max pain. Does the price end nearer to max pain than to the point as far away on the other side? 50% is chance. "Pulls" = 53% or more in both halves.
3. Implied volatility against its own past year (percentile, 120 days or more of past). Are the next 20 sessions' moves larger than implied when it is
   high, smaller when it is low? And is the average return different? Shown as a table, by fifths.

The halves split at 30 September 2025. Stocks with a split or a bonus between the two days (price step beyond 30% in a day) are left out. Whatever the
answer, the levels are for the screen only: no buy, sale, stop or size reads them. The page prints the answer beside them.
