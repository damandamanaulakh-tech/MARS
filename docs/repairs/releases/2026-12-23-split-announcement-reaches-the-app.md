# EXR-01 part 1 — the company's split or bonus announcement reaches the app before the stop is checked (row S7)

Owner, MARS Upgrade Table row S7: the ratio comes from the company's own announcement; only when none is on record
is it read from Upstox's adjusted prices; with neither, the fall is real and the stop works. 23 Dec 2026: "Keep
shipping the pending approved".

This is part 1, the announcement. Part 2 (the ratio from Upstox) is described at the end and is not in this change.

## The fault

On an ex-date the price of a share divides by the ratio. If the app has no record of the split, the stop rule reads
a crash and sells: BLSE, 6 Oct 2026, was booked at about -49% on a real move of about -1%. The records came from
**one question to NSE per held stock, once a day**:

- the day was marked done even when NSE refused every question, so nothing asked again until the next day;
- a stock whose symbol has an "&" was **never** answered. The symbol was sent unencoded, NSE read "M&M" as "M"
  and returned a valid empty list, which the app read as "no actions". Checked 23 Dec: M&M 0 rows as sent, 20
  when encoded; the same for GVT&D and J&KBANK. M&M, GVT&D and M&MFIN are on the owner's own scan list.

## Change

- `corporate_actions.fetch_nse_actions` encodes the symbol.
- **One list for the whole market.** NSE serves every equity's corporate actions between two dates in one call (5 KB,
  0.7 s on 23 Dec). The app asks for ex-dates from 14 days back to 30 days ahead: with the 08:50 job, again
  every 5 minutes from 08:55 to 09:10 until it has been answered, then before each exit check until it has -
  the checks of a rotation, a strategy batch and your Refresh button included - and once at 18:40 to refresh it for the night. An ask never takes
  more than 10 seconds however slowly NSE sends, and is made at most every 4 minutes; an exit check that finds one
  under way waits for its answer. What was read before 08:00 (a restart at night) does not count as that day's.
- The list is kept as **one snapshot, replaced whole**, in memory and as one document in the database, so a restart
  before NSE answers still knows what it announced. It is never merged into the per-stock store: a date NSE
  moves must not stay behind and split a stock bought later. A copy older than 7 days is not read.
- **NSE's newest answer decides.** The adjuster, the dividend credit, the history repair and the owner's trade check
  now read one function, `rows_in_force`. The newest answer that names the stock - the market list for its date
  range, or the stock's own answer from its oldest row on - speaks alone for the dates it covers. A date NSE has
  moved, a ratio it has corrected (1:1 to 4:1) or a row it has worded differently is not read a second time from
  an older answer, and an older list never overrules the answer a stock got today. An answer that does not
  name the stock overrules nothing. The adjuster still sees the overruled rows for one purpose: a bonus already applied
  under the date NSE has since moved is not applied a second time.
- An empty answer counts as no answer: the whole market is never without one action in six weeks.
- When an exit check starts and NSE has given neither the list nor an answer for every holding, the journal says so
  once that day (`CORPORATE_ACTIONS_NOT_READ_TODAY`), with the date of the list in use, or that the last one is over a
  week old and not used. An empty answer to every question is not an answer. The stop still works.
- `/healthz` `corporate_actions`: the day the list was read, its range, the number of rows, and since when the ask has
  been failing. No stock names.

The per-stock questions are unchanged and still run once a day.

## Money impact

EXIT: on a split or bonus day the holding is restated before its stop is checked even when that stock's own
question failed, instead of being sold for a fall that did not happen. Dividends announced only in the list are
credited too. No buy, size, stop or target rule changes, and a real fall sells exactly as before. All checks
of rows S20 and S21 (did the price really move by the ratio) apply to these rows as to any other.

## Known limits

- A stock bought in the last few days whose split was announced after the last list the app could read, while NSE
  stays silent through every ask that morning, is still not covered. That is part 2.
- Both questions go to the same NSE host. If it refuses the live server altogether, neither works; `/healthz` and the
  journal now show that, which nothing did before.
- **Found by the review, not changed here (NEW-31):** when only part of a day's actions is on record (a split without its
  same-day bonus), the price check of row S20 accepts it because the price is nearer the new basis than the
  old, and the holding is restated with too small a ratio. The market-wide list makes this rarer: it carries both
  rows in one answer (BOSCHLTD, 23 Dec: split and 3:1 bonus, ratio 20).

- A list the database refused to take is used at once but saved again only at 18:40; a restart before that asks NSE
  again.
- **Found while checking a review point, not changed here (NEW-32):** a holding NSE renames (ICICIPRULI is now
  ICICILIFE, HEG is now HEGAM) loses its price altogether, so no stop, target or split can act on it.

## Independent review, 23 Dec

Two readers and a skeptic: 14 points, two of them found by both readers. Two were serious and new with this change:
a list up to a week old overruled the answer NSE gave today for the same stock, and an exit check that found an ask
under way did not wait for it. Both are fixed, and so are: moved or re-worded rows counted twice, a dividend worded
differently credited twice, night restarts using up the morning's asks, the rotation's own exit checks, a slowly sent
answer holding the stop check, the stored list after a start without the database, empty answers, the trade check,
and a sentence that called an unused list used. Recorded and not fixed: the rename (NEW-32) and the refused save.

A second reviewer attacked the fixes: four points, all reproduced, all fixed. The first exit check after a restart did not
wait for an ask under way; the Refresh button and the strategy batch checked stops without asking; answers read at night
counted as the morning's; and a bonus already applied could be applied again when NSE moved its date. A test now fails if
a new caller of the exit check does not ask first.

Checked against NSE on 23 Dec: for the eight stocks compared, six of them with a split, bonus or rights row, the
stock's own answer and the market list carried the same rows.

## Part 2, not in this change

The owner's second step - the ratio from Upstox's adjusted history when no announcement is on record - was mapped and
attacked by a second reader, who showed that a small inferred ratio can restate a holding that never split and
hide a real fall. It will be built narrower: only for ratios where the price itself can tell (a 1:2 bonus is
too small), only when both the quote and the app's own earlier price show it, and read before 09:15, never
inside an exit check. Until then the behaviour for that case is unchanged: the stop works.

## Tests

- `trading/tests/test_ca_window_2026_12_23.py` (36): the one call and its range, what is not an answer, the encoded
  symbol, every reader, the same rows from two sources count once, a corrected ratio, replaced whole, age limit.
- `web/tests/test_ca_window_jobs_2026_12_23.py` (28): a holding whose own ask is refused is restated 100 to 200 shares
  before the exit check and not sold; asked once, asked again while silent, never the per-stock loop again;
  yesterday's list named; nothing said when every holding answered; the jobs, the store, the health page.
- Mutation check: 54 of 54 guards caught.
- Full local suite: 5,565 passed, none failed.

## Deployment

PR damandamanaulakh-tech/MARS#278 squash-merged 16:32 IST 23 Dec 2026 under the owner's standing go of 23 Dec ("Keep shipping the pending
approved"). All 12 CI checks passed on 466420e; market closed, both rotations complete, write_error None, pending exports 0. Main =
`150e110299a5925066ed067f5371b844cbc2b899`. Live 16:34 IST: `/healthz` `build_commit` = `150e110299a5925066ed067f5371b844cbc2b899`, book save confirmed 16:33:50 IST by the new process,
write_error None, pending exports 0. Still to see: tomorrow's `/healthz corporate_actions` with the day's list read before the first exit check, and
the next split or bonus of a held stock.
