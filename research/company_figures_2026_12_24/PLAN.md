# Do company figures improve Momentum's buys? (written 24 December 2026, before any result)

Shipment set 2, part 7, rows P17, P22, P23, B5. Same buys and same results as `../formula_batch_2026_12_24` (Momentum picks of the 191-stock panel, the
live stop, target and trail, costs taken): only the question "would this rule have refused the buy?" is new.

| Rule | Row | Keeps a buy when | Source of the rule |
|---|---|---|---|
| C01 | P17 | its P/E is at or below the median of its own P/E on the sessions of the past 5 years on which a published profit was known (at least 250 of them) | Trendlyne "PE buy zone" |
| C02 | P17 | it is not in the dearest third, by P/E, of the same day's Momentum buys | smallcase / Windmill "Value and Momentum" |
| C03 | P22 | its Altman Z is 1.81 or higher (Altman's own line for distress); banks, lenders and insurers have no Z and are left out | smallcase, Tickertape |
| C04 | P23 | C01 holds, or Nifty is above its 200-day average | Trendlyne "valuation matters more in bear markets" |
| C05 | B5 | its dividends of the last five financial years (April to March, by ex-date) never fell, and averaged 2% or more of the price a year | Windmill "Dividend Stars" |
| C06 | B5 | it is in the third of the same day's Momentum buys with the smallest share outside the promoters' hands | Trade Ideas "Low float" (its 20 million shares is a US number, so a third here) |

## Figures

- Profit, assets, sales: the stored yearly statements (about 200 companies, first year mostly to March 2022). A year counts from 60 days after its end, the
  legal limit for audited results, not from the day the figures were stored.
- P/E = split-adjusted price x today's share count / net profit. Against a stock's own past the share count cancels out; new shares issued in between are
  not corrected. A loss has no P/E: C01 and C02 refuse it.
- Dividends: NSE's list of company actions from 2010, amounts divided by later splits and bonuses. Dividends NSE calls special are not counted.
- Share outside the promoters: NSE's quarterly filings from September 2021, from the day they were filed.

## Reading the result

- Test days: C01 to C04 from June 2023, C06 from October 2021, C05 from April 2015. Each rule's days are cut in two halves at their middle.
- PASS as in the formula batch: the kept buys beat all buys by at least 0.10 points a trade in both halves, a resample of whole quarters (2,000 draws; the
  window is too short for half-years) agrees 9 times in 10 in both, and no more than 70% of the buys are refused.
- Six rules are tried; three years is short, and one market phase can decide it. A PASS here means "worth a longer look", never "switch on".
- Everything is reported, also what fails. No setting is changed after a result is seen.
