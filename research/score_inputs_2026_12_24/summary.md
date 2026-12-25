# Result (24 Dec 2026)

93,968 readings of 191 stocks on 530 days, July 2015 to April 2026 (the past odds use all 96,260, to July 2026). `result.json` is what the app shows; `python run.py 2` makes it again in about three minutes.

| Input | Top fifth less bottom fifth over 63 sessions, to June 2020 | after | t | verdict |
|---|---|---|---|---|
| 6 and 12-month return over volatility | +2.38 | +2.56 | 2.6 | earned |
| Quality (low volatility, shares traded) | -2.76 | -2.60 | -3.4 | against |
| Momentum score (65% and 35% of the two above) | +1.56 | +1.69 | 1.6 | no clear record |
| Strength against Nifty, 3 months | +1.10 | +2.50 | 2.5 | earned |
| Sector's 1-month return | +1.61 | +0.74 | 2.7 | earned |
| 1-month return | +0.37 | +0.91 | 1.7 | no clear record |
| 1-month return over volatility | +0.38 | +0.91 | 1.6 | no clear record |
| Volume on a rising day | +0.36 | +0.20 | 1.4 | no clear record |
| Closeness to the 20-day high | +0.30 | +0.12 | 0.5 | no clear record |

- **Quality.** The panel holds today's large companies only. Volatile companies that failed are not in it, so calm stocks look worse than they were; and the
  table counts return, not risk. It is no case for dropping quality. It is a case for testing the Momentum score with less of it on the whole book.
- **Past odds.** Above the 200-day average, a score of 80 and over was followed by a higher price after 3 months in 60 of 100 cases, against 58 of all stocks on
  the same days; the lower bands lie within two of theirs. The score sorts by a little.
- **One change after the first run.** Many stocks share a value of 0 or 100. The first program dropped the days on which such a group covered a whole fifth (half
  the days or more for four inputs). Now a group counts in each fifth by its share. Only "closeness to the 20-day high" (earned to no clear record) and the sector
  (no clear record to earned) changed their word.
- **Demergers** (Adani Enterprises, Vedanta, Siemens and four others) stand in the price file as falls of 35% to 83% in a day: 89 readings have one in what followed. Without them
  all nine answers are the same; the Momentum score's t is 1.9 instead of 1.6.
