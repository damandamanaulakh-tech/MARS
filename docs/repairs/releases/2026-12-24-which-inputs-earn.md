# NEW-51 — which score inputs earned, and past odds beside a pick (rows P12, A5; Shipment set 2, part 6)

Owner, 24 Dec 2026: "make a fresh set of shipment with all formula addition which n where table say not in mars".

## Changes

- **Study** (`research/score_inputs_2026_12_24/`, plan written first): for each input of the scores, how much more the fifth of stocks with the highest value
  made over 60 sessions than the lowest fifth, before and after June 2020.
- **MARS Den > Weights > Which inputs earned in 11 years** (row P12, `web/score_record.py`): that record beside the weight each input has now in each
  segment. Four inputs have no stored past; the table says so.
- **Scan** (row A5): what followed a Momentum score, by band, against all stocks on the same days; and beside a pick its strongest signal with a record, with
  how often it came true and how often that happens anyway.
- **A stock's page** (row A5): the same for its own score, and every signal of the last signal pass that has a record.

## With it: part 7, the tests with company figures (NEW-52, rows P17 P22 P23 B5)

`research/company_figures_2026_12_24/`: six published rules on P/E, distress, dividends and free shares against Momentum's buys. None passes; nothing is added
to the app. `summary.md` there holds every figure.

## Money impact

None. No score, weight, buy, sale or size reads any of it; a test checks it. Nothing is re-weighted.

## Limits

- Both studies hold only companies that are still large today: all levels flatter, and calm stocks (quality) look worse than they were. The pages say so.
- Return only; a calmer stock's smaller falls are not counted.
- The odds are shown for the Momentum score alone: the other segments' scores contain inputs without a past.
- Signals are read once a day for up to 80 stocks; a pick outside them shows none.

## Tests and checks

- `web/tests/test_score_record_2026_12_24.py` (10): the study on made-up prices with a known answer and with many equal values, every live weight against the
  table, each page with and without its parts.
- Mutation check: 21 of 21 caught.
- Independent review pending. Full suite pending.
