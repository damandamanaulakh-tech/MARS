# DISP-004 - NSE industry labels on the Positions page, and "Allocated" renamed

Owner, 1 December 2026, verbatim:

1. **"in other pic, mostly stocks are under unknown, i hope NSE/BSe must
   listed it already, app should take the segement from there such as IT,
   Metal etc"** - asked on an options card whether the labels should also
   count for the 12-per-sector buying limit, they chose **"Show only
   (Recommended)"**: labels appear on the screens, the buying limit stays as
   it is.
2. **"in screen short, if u see, % is removed but still funds are allocated
   to each segament, that is still holdiong the bar"** - answered: nothing is
   held; "Allocated" was the money already spent buying each segment's open
   positions. Offered a rename; they chose **"Rename 'Allocated'"**.

## What changed

- **`web/sector_labels.py` (new, display only).** A company's label is, in
  order: the app's own label (the one stored on the position at its buy, or
  `cfg.sector_map`) - unchanged wherever it was already shown; else NSE's
  official industry from NSE's broad-market list (749 companies, the dated
  copy in `data/sector_identity_snapshot.json` or the stored refresh), in the
  app's own words; else "Unknown". The NSE-to-app word table is the app's own
  map read back: each NSE industry takes the word the app already gives most
  of its companies (a test recomputes it). "Services" (split four ways) and
  "Forest Materials" (no mapped company) keep NSE's word. The list is read at
  most once an hour per process.
- **Positions page.** Each position's detail tile shows the label, with a
  small "NSE" tag (hover: NSE's own industry and the list's date) when it came
  from NSE, and the reason when it is still "Unknown". The Event watch card
  groups by the same labels and says so in one line.
- **The Event watch square-off buttons act on exactly the names the card
  lists.** The owner-only "Square off all N in <sector>" button now includes
  a holding the card shows under that sector because of its NSE label. Before,
  that holding sat under "Unknown". It is the owner's tap, market-hours gated,
  through the normal close path; nothing sells by itself.
- **Dashboard fund table.** "Allocated" is now **"Invested at buy price"**
  (totals strip) and **"Invested (buy price)"** (segment column), with the
  line "spent on open positions - back to cash when sold, not a limit".

## What did NOT change

- The buying limits. `trading/risk.py` reads `cfg.sector_map` only; this
  change never writes it, and no money-path module imports the new file
  (test-pinned). "Unknown" names stay exempt from the 12-per-sector count cap
  and the sector money cap exactly as before.
- The number in the renamed column, every total, cash, P&L, any position.

## Limits, stated

- NSE's broad-market list covers about 7 of every 10 "Unknown" holdings on
  the owner's screenshot (71 of 101). The rest are small companies outside
  it. BSE's scrip list was not reachable from the build session; those names
  stay "Unknown", with the reason on hover.
- The NSE list in the repo is dated 13 Nov 2026; a company's industry rarely
  changes, and the date is printed on hover.

## Tests

`web/tests/test_sector_labels_2026_12_01.py` (8): app label unchanged, NSE
fill-in, "Unknown" with the reason, a broken NSE read never raises, the word
table recomputed from the app's map, the money path never imports the module,
`cfg.sector_map` unchanged by a render, the Event watch grouping, and the
square-off button closing exactly the listed names. The two grouping tests
fail when the old grouping (`cfg.sector_map` only) is swapped back in.
`web/tests/test_dashboard_mars_2026_10_12.py` pin moved to the new label.
