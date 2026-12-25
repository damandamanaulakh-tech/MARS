# Formula web for Colab (owner's order of 24 Dec 2026, row S56)

Owner, 24 Dec 2026: "For new formula integration we need to make formula web and run on the closed trades which will assist me to review and
revise the changes. For that you give file to download the closed trades, full 100% formula and other requirements and will run in colab".

A program the owner runs in Google Colab. It reads **728 formulas** for each closed trade as they stood on the session before the buy, using the
app's own code (`trading/`), and writes one page: for every formula, how the owner's buys did where it said yes and where it said no, beside
what the 12-year tests found, and a "Try a change" box that shows the same trades as if MARS had asked for a rule. **Nothing in the app reads
this folder; no trading rule changes.**

## What is here

| File | What it is |
|---|---|
| `formula_web/core.py`, `tradesfile.py`, `prices.py`, `run.py`, `main.py`, `page.html` | the frame: one buy, one formula, the trades file, the prices, the page |
| `formula_web/f_market.py` (65), `f_entry.py` (119), `f_sale.py` (235), `f_triggers.py` (200), `f_company.py` (36), `f_others.py` (25), `f_recorded.py` (48) | the seven families of formulas |
| `formula_web/test_f_*.py`, `test_frame.py`, `dev.py` | each family's own test, and the frame's and `f_recorded.py`'s, on 159 made-up buys of the 191 stocks that come with the app (to 17 Jul 2026) |
| `check_all.py`, `bite.py` | the whole-program check: no reading that claims to be known before a buy may change when every later price is tripled; `bite.py` proves the check notices a deliberate leak |
| `pack.py` | builds `mars_formula_pack.zip` (the app's code and the files a run reads, about 16 MB) and `MARS_formula_web.ipynb` |
| `try_notebook.py` | runs the notebook's own cell outside Colab |
| `tools/` | `make_full_sample.py` (a fuller trades file made by the app's own engine and writer), three page checks for a browser |
| `CONTRACT.md` | the agreement every family was written against |

## The two trades files it reads

- Reports > **trades with buy record.json** (NEW-53, row S55; live since 24 Dec 2026): each trade's segment, the owner's own settings, and what MARS
  stored at the buy (its checks, score parts, stop and target). The page then also says how far the rebuilt score is from the stored one, by segment.
- Reports > **Trades** (`trades.csv`): names the segment since 25 Dec 2026 (NEW-45). In an older copy only Momentum, Ocean and an Intraday square-off
  can be told, from a trade's own text.
- In both files a trade MARS itself has no segment on record for (sold before about 5 Oct 2026) reads "not on file". It is read under every segment it
  may have been: never Momentum when its text or MARS's own word ("other") rules that out.

## How to build and check (from the repo root)

```
export PYTHONPATH=research/formula_web_2026_12_24:.
for f in market entry sale triggers company; do python3 research/formula_web_2026_12_24/formula_web/test_f_$f.py; done   # each ends "OK <formulas> <seconds>"; at most three at a time
python3 research/formula_web_2026_12_24/formula_web/test_frame.py                         # the trades file, what MARS recorded, prices, tables; ends "OK <checks>"
python3 research/formula_web_2026_12_24/check_all.py 6        # look-ahead, three times over; ends "OK"
python3 research/formula_web_2026_12_24/bite.py               # ends "THE CHECK BITES"
FORMULA_WEB_FILES=/tmp/read.txt python3 -m formula_web.main <trades file> --out /tmp/out      # a real run (asks Upstox and NSE for public daily prices)
python3 research/formula_web_2026_12_24/pack.py /tmp/dist /tmp/read.txt                       # the pack and the notebook
python3 research/formula_web_2026_12_24/try_notebook.py /tmp/dist/MARS_formula_web.ipynb /tmp/dist/mars_formula_pack.zip <trades file>
```

The pack must be rebuilt when `trading/` changes: it carries a copy of the app's formula code as of the day it was built.

## What was checked, 24 and 25 Dec 2026

- First review (24 Dec): every family read by an independent reviewer, every point fixed: 31 points in the five large families, 13 in the frame.
- Second review (25 Dec, on the app's code of that day): five readers and two checkers who tried to refute every point: 37 points, all upheld in whole
  or in part, and 7 more from the checkers. All are fixed or stated on the page, one excepted (below). The ones that changed what the owner reads:
  buys that cannot be Momentum's are no longer replayed as Momentum; "how it was sold" shows the replay's own average beside the real one; a replay not
  yet sold counts at its last price in "result less the real result"; a buy whose rebuilt score already stood under the sale mark is left out of the
  sale-rule replay; MARS's highest price and stop at the sale are read on the sale's own share basis; what MARS stored at the buy is shown in plain
  words and units (23 checks instead of 57 code words); NSE's own evening flow figures are used where the app has them; a lender or an IT company has no
  valuation once the pack's yield or rupee is too old.
- Confirming check of those fixes (25 Dec, two readers): one wrong number (a buy whose rebuilt score stood under the sale mark was left out of the
  sale-rule replay only when it did not also hit its stop that day) and 13 texts or small points; all fixed.
- Not changed: on the offline test files only, the register pairs a stock with Nifty by position and Nifty lacks 1 Feb 2026. Upstox's own prices hold that
  day: on 603 real readings the difference was 0.0.
- Tests: market "OK 65", entry "OK 119", sale "OK 235", triggers "OK 200", company "OK 36", frame "OK 20"; 32 of 32 one-line breakages of the last
  two rounds' fixes are caught.
- Whole program: 728 formulas on 159 test buys, 516 readings claimed known before the buy, none moved when all later prices were tripled, the same
  answers on a second run. A deliberate leak (the buy day's own bar) was reported 125 times.
- Real prices (Upstox public daily candles, NSE delivery files): 728 formulas on 230 sample buys of Sept to Dec 2026 in about 2 minutes, on a plain
  Trades file and on the fuller one.
- The notebook's cell was run outside Colab from the pack alone, on both files: every one of the 728 columns equals the run on the full app code.
- The page: no script error; it opens in under a second with 728 formulas and 230 buys.

## Limits the page itself states

- A difference on a few months of trades is a lead to test, not proof; with hundreds of formulas some large differences appear by luck.
  "Enough" means at least 20 buys and 10 different buy days on each side.
- Intraday's own readings need 5-minute bars and stay empty. News, earnings and analyst parts of a score cannot be read offline and count as
  a neutral 50, as the app does without those feeds.
- Sale rules are replayed on daily bars, not on the app's 30-minute checks; valuation targets, rotation sales and drawdown steps are not replayed.
- Sizes are counted on a Rs 5 crore book; what was held at each buy is rebuilt from the closed trades alone.
- Files of the app that end before the trades (futures open interest and large deals end in August 2026) leave their four triggers empty.

## Deployment

In the repository since PR damandamanaulakh-tech/MARS#297, main = `a94af6c7a418d63bd17d1a6b4b776ac2c343b879`, live 10:06 IST 25 Dec 2026 (save 10:05:36 IST, write_error None).
No app code reads this folder. The notebook and the pack were sent to the owner on 25 Dec, about 08:10 IST; their result file is awaited.
