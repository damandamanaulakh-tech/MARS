# Result (24 Dec 2026): no company-figure rule passes

Momentum buys of the 191-stock panel, live stop, target and trail, costs taken. "Gain" = points a trade by which the kept buys beat all buys; "sure" = how
often a resample of whole quarters says the same (9 in 10 needed, in both halves).

| Rule | First half: buys, kept, gain, sure | Second half | Verdict |
|---|---|---|---|
| C01 P/E at or below its own median (P17) | 802, 256, +0.60, 68% | 918, 314, +1.20, 95% | better in both halves, not sure |
| C01L the same, every loss refused at once | 871, 256, -0.15, 41% | 918, 314, +1.20, 95% | one half only |
| C02 not in the dearest third of the day (P17) | 2,163, 1,436, -0.28, 16% | 928, 610, +0.24, 65% | one half only |
| C03 Altman Z 1.81 or higher (P22) | 1,731, 1,527, -0.17, 23% | 652, 582, +0.03, 52% | one half only |
| C04 C01 only when Nifty is under its 200-day average (P23) | 802, 802, no refusal | 918, 700, +1.03, 100% | no answer: the first half had no such days |
| C05 steady dividends, 2% or more (B5) | 4,439, 68, +1.85, 81% | 6,604, 33, -1.51, 24% | one half only |
| C06 the third with the fewest shares outside the promoters (B5) | 2,268, 743, +1.38, 97% | 2,054, 674, +0.05, 55% | better in both halves, not sure |

- **P/E against its own past is the nearest one, and too young to judge.** For most companies the first stored profit is that of March 2023, so only 30 of its
  1,720 buys lie before April 2024. The gain of the first half comes from April to June 2024 alone (kept +1.9%, refused -0.2% a trade); in the two quarters after
  it, kept and refused did the same. In 2025 the kept buys made +1.9% and the refused +0.7%, in 2026 -3.0% and -4.0%. It refuses two of three buys. And it hangs on
  one reading of the plan: "a loss has no P/E" can mean that a loss is refused as soon as it is known, or only once 250 sessions with a known result exist (C01).
  Refused at once (C01L), the first half turns negative. Worth a second look when two more years of figures exist.
- **Altman Z refused the better buys** until November 2024 (+4.1% a trade against +2.8% for all). The app keeps showing it; it does not earn a gate.
- **Steady dividend payers are almost never Momentum buys**: 101 of 11,043. As a rule for this strategy it would stop buying.
- **Few free shares** helped before 2024 and not since.
- Covered: 148 to 150 of the 191 stocks for P/E, 118 for Altman Z (no lenders), 146 for free shares. The rest have no stored figures.

## Corrections, all before anything was built on it

- `first_run/`. NSE writes a regular and a special dividend in one line ("Interim Dividend - Rs 19 ... Special Dividend - Rs 10"). The first program dropped the whole
  line. Now only the special part is dropped, as the plan says.
- `second_run/`. An independent reader and a skeptic found four more: (1) the price of July 2026 went into the check of a company's currency, so companies that rose
  a lot since (Hitachi Energy, Dixon, Trent, Voltas) were missing from their earlier buys; (2) ITC's "Rs 8.50 including special dividend of Rs 2" counted in full; (3) a
  company with a loss was left out by C01 instead of refused; (4) twelve companies without a row in the share-count file (Reliance, TCS, Mahindra and nine others)
  were missing from C02 and C03; their statements hold the count. C01L was added to show what the open reading in (3) decides.
- No verdict changed in either.

## Deployment

Shipped in Shipment set 2: PR damandamanaulakh-tech/MARS#296, main = `e964897a464e630e32793a3158ee91f68e63dfc8`, live 06:36 IST 25 Dec 2026. The full record is in
`docs/repairs/releases/2026-12-24-stop-on-close-switch.md`. A test only: no screen and no rule reads it.
