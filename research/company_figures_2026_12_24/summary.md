# Result (24 Dec 2026): no company-figure rule passes

Momentum buys of the 191-stock panel, live stop, target and trail, costs taken. "Gain" = points a trade by which the kept buys beat all buys; "sure" = how
often a resample of whole quarters says the same (9 in 10 needed, in both halves).

| Rule | First half: buys, kept, gain, sure | Second half | Verdict |
|---|---|---|---|
| C01 P/E at or below its own median (P17) | 744, 247, +0.63, 78% | 863, 298, +1.52, 98% | better in both halves, not sure |
| C02 not in the dearest third of the day (P17) | 1,946, 1,293, -0.13, 32% | 845, 558, +0.13, 58% | one half only |
| C03 Altman Z 1.81 or higher (P22) | 1,519, 1,326, -0.30, 12% | 565, 496, +0.02, 50% | one half only |
| C04 C01 only when Nifty is under its 200-day average (P23) | 744, 744, no refusal | 863, 664, +1.14, 100% | no answer: the first half had no such days |
| C05 steady dividends, 2% or more (B5) | 4,439, 68, +1.85, 81% | 6,604, 22, -2.13, 24% | one half only |
| C06 the third with the fewest shares outside the promoters (B5) | 2,268, 743, +1.38, 97% | 2,054, 674, +0.05, 55% | better in both halves, not sure |

- **P/E against its own past is the nearest one**, and it is the same answer as C04: in 2025 and 2026 the dear buys lost more. But for most companies the first
  stored profit is that of March 2023, so nearly all its buys lie between June 2024 and June 2026: two years, one falling market. It also refuses two of three
  buys. Worth a second look when two more years of figures exist.
- **Altman Z refused the better buys** until November 2024. The app keeps showing it; it does not earn a gate.
- **Steady dividend payers are almost never Momentum buys**: 90 of 11,043. As a rule for this strategy it would stop buying.
- **Few free shares** helped before 2024 and not since.

## One correction after the first run

`first_run/` is that run. NSE writes a regular and a special dividend in one line ("Interim Dividend - Rs 19 ... Special Dividend - Rs 10"). The first program
dropped the whole line, so Hindustan Unilever, ITC and Infosys seemed to have cut. Now only the special part is dropped, as the plan says. Only C05 changed (kept 61 and
20 before, 68 and 22 after); its verdict did not.
