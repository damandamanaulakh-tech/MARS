# EXR-04 — one share basis inside a held stock's stored price history (row S22)

Owner, MARS Upgrade Table row S22 ("Split day: stored history shows a fake one-day crash"): "OK". The
owner's S7 answer applies: stored history is adjusted with the company's own ratio. 15 Dec 2026:
"start S22 next after S21", "ship S22 after S21 once all 12 checks pass"; asked whether to correct
only what the exit checks read or also the stored history, the owner chose **"Also rewrite stored
history"**.

## Fault

The exit-rule audit (1 Dec, item U12) found that after a real split or bonus on a held stock, the
stored daily history can show a fake one-day crash. It happens when Upstox serves the first post-split
day while its older days are still on the old share price, and the app merges the two. The score
check, the score-tightened trail and the danger tripwires T12W_0089 / T12W_0092 read that chart.

Reproduced on main 78a6927 through the real exit pass (`engine.refresh`). The morning after a 1:1
bonus on a holding with an up-trend, the danger layer sold half: two tripwires, T12W_0089 and
T12W_0092. The score check then sold the rest (SCORE_DECAY), for a fall that never happened.

Measured on public candles on 15 Dec 2026 (175 split/bonus events, Jan 2025 to Dec 2026):
- Upstox usually adjusts its older bars, but **3 were never adjusted**. VRLLOG's 1:1 bonus of
  Aug 2025 still shows a 50% "crash" in its Upstox history today.
- **4 more are only partly adjusted.** DHARAN has a patch of raw days inside an adjusted stretch;
  FISCHER, MONEYBOXX and SUMEETINDS each have a raw first bar.
- **When** Upstox adjusts relative to the ex-date has never been observed. TECHM was adjusted by
  the evening of its ex-date; CHOICEIN was still raw 3 sessions before its ex-date.

The app's own 1-year top-up merge adds a fourth mixture. A re-based year merged over raw older days
leaves a fake step about a year back.

## Change

**The rule** (`trading/history_basis.py`, pure). Every stored day before the action is put on the new
share basis with the company's ratio. Prices are divided by the ratio and volume is multiplied by it,
as Upstox does on the days it adjusts. This happens only where the app's own evidence says that day
is still on the old price. A day already on the new basis is never divided twice. The evidence, all
compared on the same day, so no market move is involved:
- **The pre-ex copy:** the stock's stored closes the app copied before the ex-date. Each day carries
  its own label, and a day already copied keeps its first value.
- **The holding's own old-basis prices:** the session marks recorded before the action was applied
  (now kept on the S20 record as `old_marks`) and the record's reference price.
- **The doc's stamp:** a stored history already restated by this rule.

Two tolerances apply:
- A same-source comparison allows 0.5%, widened at low prices to 0.6 of a tick. This is ASSUMED from
  the measured Upstox rounding: max 0.164% on 169 adjusted bars, and DHARAN 0.515 served as 0.52.
- A mark allows 2% (ASSUMED) and decides only ratios beyond twice that.

For ratios no real one-day move reaches (|ln r| ≥ 2·ln 1.2, the S21 line), a ratio-sized one-day
step is a basis seam:
- Days between two seams share one basis, so evidence for one day decides the whole run.
- The step into the first day after the ex-date is read at the midpoint (S20/S21's basis test). This
  holds only over consecutive sessions. A first post-ex day that came more than 5 days late is a
  break, read neither way.

Where the app cannot tell, nothing is divided.

**What reads it.** In the exit pass (`engine.refresh`), each held stock's frame is put on one basis
before any score, tripwire or peer reading:
- **Score paused:** a stock with an undecided day inside the score's look-back (260 bars momentum,
  70 composite) gets no score. That uses the existing "score unavailable" path, so decay and the
  tightened trail wait. The HOLD line carries `current_score: null` and `score_paused`, and Positions
  shows no older number.
- **Danger paused:** a stock with an undecided day inside 70 bars is no tripwire target. As a peer it
  counts as missing, instead of being re-read from the store.
- **Other holdings protected:** the stock is also left out of other holdings' sector score (review
  hole 2).
- **Unchanged frames:** the stop watch and the valuation re-mark keep the frames as stored; each has
  its own corporate-action guard.
- **Journal:** HISTORY_BASIS_RESTATED (once), HISTORY_BASIS_UNDECIDED (when it starts, then once a
  day), HISTORY_BASIS_DECIDED (when it lifts). The state lives on the book (`history_basis`), saved
  to the file and to Mongo both ways, not read back from the trimmed journal.

**What is written to the store.** Every write of a stored history runs the same rule first: the
daily and weekly top-up merge, the 12-year re-fetch after an action, and your N200 download button:
- **Stamped rows stay on the new basis.** On rows the doc's stamp says are already restated, a raw
  row from a new download is divided. A row that matches neither keeps the stored value, for example
  after a revised print.
- **Held stocks are judged on their own evidence.** Only days decided by same-day evidence, or
  sharing a run with such a day, are written. A basis is never read from the step itself when
  writing; that inference stays on the read side, every pass.
- **The doc records what was done** (`basis`): per action, its ratio, boundary, state and the first
  day whose basis was decided.
- **Unchanged names:** a stock no one holds and never stamped is saved exactly as before.
- **Journal:** HISTORY_BASIS_STORED, only when the write landed.

**The copy** (`portfolio.history_basis["copies"]`, keyed SYMBOL|ex-date, up to 520 bars):
- **When it is taken:** by the 08:50 job for every held stock with a split/bonus/consolidation in the
  next 14 days. It is never taken on the ex-date itself, because the 08:30 top-up may already hold
  re-based days.
- **The ex-date's own top-up** also copies from the doc it replaces, which was written before that
  day. This covers a holding bought the day before.
- **An early re-base:** a later value about one ratio below the first means Upstox re-based early.
  It is journaled once as HISTORY_ADJUSTED_EARLY, the first values are kept, and new days are
  labelled as already adjusted.
- **Pruning:** copies are dropped for stocks no longer held and after 800 days.

**Which actions** (`history_basis.actions_for_position`):
- **Applied (S20 record):** its ratio and evidence. The boundary is the day it was applied: a split
  the market executed days after the row date leaves its old days in between on the old basis
  (review hole 1).
- **Waiting or unconfirmed (S20):** paused, but only once a day after the ex-date exists.
- **Suspect (S21):** paused.
- **Not carried out (expired or duplicate-closed):** days Upstox re-based anyway are put back on the
  old price.
- **Applied before S20 (no record):** the ratio is taken from the amendment that applied it, else the
  rows. Two ratios means paused.
- **Bought on or after the ex-date:** judged on the same evidence, but an unknown day pauses nothing,
  because there is no record to judge by.

**Before the open on an ex-date** (goal R09): a held stock with a split/bonus due today or in the
last 10 days that it has not absorbed has stored closes on an unknown basis. Its stored close is not
used as a mark; the last observed mark is carried.

**Positions** shows one of two lines under the row:
- restated: "price history: N day(s) before the ex … put on the new share price";
- undecided: "share basis unknown … score and danger checks paused; stop, target and trail still
  protect it".

Sealed research inputs (`exits.py`, `fees.py`, `calendars.py`, `intraday_bars.py`, `targets.py`,
`modes.py`, `requirements.txt`) are untouched.

## Money impact

- **No fake sale:** the morning after a split or bonus on a stock you hold, the danger layer and the
  score check no longer sell it for a fall that never happened.
- **A real fall still sells:** days on or after the ex-date are never changed. A real crash stays
  visible to the danger layer and is sold by the stop.
- **When the app cannot tell:** only that stock's score check, score-tightened trail and danger
  alarms pause. Its stop, target, trailing stop and holding limit still sell it on a real fall. This
  happens for a small bonus (below 1:2) with no copy, and for an action applied before this build
  with no evidence.
- **The stored chart is corrected:** charts, the trigger page and a later re-buy read the right
  series.
- **Behaviour change to note:** a held stock's frame now reads restated in the score. For a
  composite holding, the sector score of its peers no longer includes a paused stock.

## Known limits

- **When Upstox re-bases relative to the ex-date** (the evening before, the morning of, or later) is
  DATA_NEEDED. A copy taken from a doc Upstox had already re-based, of a ratio too small for the
  marks to tell, is labelled "assumed raw". CHOICEIN (ex 18 Dec) and BOSCHLTD (ex 23 Dec) are the
  next chances to measure it (re-check protocol: scratchpad s22map/data.md).
- **A real move of the ratio's size inside the old days** is read as a seam. Without same-day
  evidence for both sides, that run is undecided and paused, never guessed.
- **A real crash of about 30% on the ex-date itself**, for a 1:1 action with no copy and no marks,
  crosses the midpoint and would be read as the old basis. No real ex-date moved that far beyond its
  ratio in 737 measured (S21 map).
- **A small bonus (below 1:2) on a stock bought after its ex-date** is not judged: the rule pauses
  nothing for it, and entry-side readers of a split stock are VAL-17's row.
- **Peers outside the book:** a non-held peer's own split can still fake a peer break for T12W_0094.
  The app has no records for non-held stocks.
- **Share-count volume score:** the liquidity part of the quality score uses share-volume tiers. A
  consolidation lowers it whether or not the history is restated; the restatement only brings the
  drop forward. This is unchanged and is its own row.
- **Old docs never stamped:** a stored doc whose pre-ex days are missing from the new download keeps
  them as stored.
