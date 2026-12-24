# EXR-01 part 2 / NEW-42 — a split whose announcement never reached the app (S7 part 2)

MARS Upgrade Table row S7. The owner, 3 Dec 2026: the ratio comes from the company's announcement; "You can fetch from Upstox the ratio" when none is
on record; with neither, the stop works. 23 Dec 2026: "Keep shipping the pending approved". Part 1 (NSE's market-wide list, asked until answered)
is `2026-12-23-split-announcement-reaches-the-app.md`; this is the second line behind it.

## Changes

- **Read before the open.** On the ex-date Upstox divides its past prices by the ratio. At 08:57 and 09:06 the app asks Upstox for the last days of
  every held stock (four at a time, the ones not yet read first) and lays them beside the prices it held the stock at on those same days (up to seven,
  kept with the holding since 15 December). The company ratio those days stand off by (each within 4%; from three days on, one may be off by a day's
  move) is kept in memory for the day as soon as that stock has answered, and named in the journal (`CORPORATE_ACTION_SEEN_IN_PRICES`). Nothing is changed at that moment.
- **After a restart** the first exit check, or the first 5-minute Intraday pass, reads it before it looks at a stop (at most 60 seconds); another check
  that starts meanwhile waits for it. Stocks Upstox did not answer for are asked again at
  later exit checks (at most 10 seconds, at most every ten minutes); from the 09:06 reading on each such stock is named once a day
  (`CORPORATE_ACTION_PRICES_UNREAD`).
- **Used only when the price agrees.** With no announcement on record, the holding is restated at an exit pass after 09:15 (more shares at a lower buy
  price, stop, target and peak divided) only if the live price itself is on the new basis, within one session's real move. A price on the old basis
  changes nothing: the stop works as always.
- **No sale in between.** Until that pass has run, a price on the new basis is not used for a sale, a mark or a screen total of that holding, nor is a
  stored close that Upstox has already divided.
- **An announcement in part.** Bosch had a split of 5 and a bonus of 4 on one day (23 December). With only one of them on record the old check read the
  20-times lower price as "confirmed" and would have restated by 5, then sold at a quarter of the value. Now the price must be near where the ratio puts
  it. If Upstox's own ratio differs from the announced one and the price is on Upstox's, the holding is restated by Upstox's. If the price moved by much
  more than the announced ratio and Upstox's is not known, nothing is restated and nothing is sold until NSE's list or the next morning's reading gives
  the ratio that fits, for ten sessions at most; then the announced ratio is used, as before this row.
- **Small bonuses (1:2, 1:10)** used to be applied at once, before any price was asked. Now only a step that asked for that stock's own price (exit check,
  scan, Intraday close, your sale at a typed price) decides one, so a small bonus that is only a part of the day's action is held in the same way. Until
  then the action stays open on the holding and its price is not used on a screen, for a mark or for a sale.
- **Two announced actions on different days**, with no price between them, are judged together and applied in turn.
- **A real crash is still sold.** When Upstox shows from the third session on that it has divided nothing, the announced action was not carried out: the
  hold ends and the stop works again.
- **Never twice.** A reading holds every share action since the old price. A row NSE sends later for one of those days is a part of it, and a dividend of
  that day is paid on the old number of shares. After a restatement the morning's reading of that stock is not used again. A dividend
  dated after a split that is still open waits for it, and is paid on the day the split is settled, however long the hold was.
- **Positions** names such a holding in its own words, and so does a refused sale.

## Which ratios

With no announcement: the 13 ratios at least two NSE companies have announced since 2010 and the price can tell from a real move (2, 2.5, 3, 3.5, 4, 5,
6, 7.5, 10, 11, 15, 20, 30): 897 of the 908 such splits and bonuses on record. Beside an announcement: the announced ratio itself when the prices are
within 10% of it, else it times one of these or a small one (1.1 to 1.5), when one of them is clearly the nearest. A measured number is never used.
Nothing is read for a stock NSE names in a demerger, merger or rights issue, in a dividend above 3% of its price, or in a split still to come.

## Checked against Upstox

23 December, public prices: Bosch's closes of 10 and 17 July as this app stored them in July (41,815 and 40,855) against Upstox's of today (2,090 and
2,045) give 20. For five real demergers (Tata Motors, ITC, Siemens, Raymond, Hindustan Unilever) Upstox left the past prices alone, so none reads as a
split. One answer takes about 0.35 seconds. SBC Exports' bonus of 24 December was not yet divided on the 23rd at 14:00; Choice International's of 18 December is divided back to the 10th.

## Limits

- It works only once Upstox has divided its prices. Bosch's were done before 08:36 of the ex-date; one earlier case (Tech Mahindra) was seen only that
  evening. If Upstox is late and NSE's announcement is missing too, the stop still reads the split as a fall.
- A holding bought today, or one the app has no price for from an earlier day, is left alone; one single earlier day counts only when it is near the
  buy price.
- A holding whose price moved by much more than its announced ratio has no working stop until the whole ratio is known, for ten sessions at most. It is
  named in the journal once a day and on Positions. If neither NSE nor Upstox has named it by then, the announced ratio is used and the stop may sell.
- A small bonus is applied on the company's ratio at the first check that asked for its price, also when none came for that stock. In a complete price
  outage it stays open until a check gets prices again.

## Money impact

It can stop a false sale of a held stock on its split day, and nothing else: no buy, score, stop rule or target changes.

## Tests

`trading/tests/test_split_from_history_2026_12_23.py` (63), `web/tests/test_split_from_upstox_2026_12_23.py` (45) and two in
`web/tests/test_ca_price_check_page_2026_12_15.py`; the later ones run the real exit check (`engine.refresh`). Mutation check: 109 of 109 guards caught.
Independent reviews (readers and a skeptic each): the first, 15 points, 13 upheld (10 separate faults); the second, 16 points, 15 upheld (14
separate); the third, 8 points, all upheld, none high. All are fixed. The most serious: the hold on a partial announcement ended by itself on the second
or third session (first review), and a small part was applied by a step that runs before any price is asked (second review); both ended in a false stop
loss. The third found the owner's sale and the Intraday close deciding small bonuses for stocks whose price they had not asked. Full suite pending.

## Deployment

PR damandamanaulakh-tech/MARS#294 squash-merged 23:32 IST 24 Dec 2026 under the owner's order of 24 Dec ("ship S7 part 2 after
newest ownership once all 12 checks pass"). All 12 CI checks passed on e3d84c8 at 21:56 IST; full local suite 6,342 passed, in
three parts and in GitHub's own order. Merged after the close: book save confirmed 21:42:30 IST, write_error None, pending exports 0, no job running. Main = `a0428c78db79e06a533c34107dce3809a6e851b6`.
Live 23:34 IST: `/healthz` `build_commit` = `a0428c78db79e06a533c34107dce3809a6e851b6`, book save confirmed 23:33:43 IST by the new process,
write_error None, pending exports 0. Runtime proof is the first held stock whose split NSE did not announce in full: its journal
line and `/healthz` `corporate_actions` on that morning.
