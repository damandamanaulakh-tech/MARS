# EXR-01 part 2 / NEW-42 — a split whose announcement never reached the app (S7 part 2)

MARS Upgrade Table row S7. The owner, 3 Dec 2026: the ratio comes from the company's announcement; "You can fetch from Upstox the ratio" when none is
on record; with neither, the stop works. 23 Dec 2026: "Keep shipping the pending approved". Part 1 (NSE's market-wide list, asked until answered)
is `2026-12-23-split-announcement-reaches-the-app.md`; this is the second line behind it.

## Changes

- **Read before the open.** On the ex-date Upstox divides its past prices by the ratio. At 08:57 and 09:06, and shortly after a restart in the session,
  the app asks Upstox for the last days of every held stock and lays them beside the prices it held the stock at on those same days (up to seven,
  kept with the holding since 15 December). Where every one of those days stands off by the same known ratio, within 4%, that ratio is kept in memory
  for the day and named in the journal (`CORPORATE_ACTION_SEEN_IN_PRICES`). Nothing is changed at that moment.
- **Used only when the price agrees.** At an exit pass after 09:15 the holding is restated (more shares at a lower buy price, stop, target and peak
  divided) only if the live price itself is on the new basis, within one session's real move, and no announcement is on record. A price on the old
  basis changes nothing: the stop works as always.
- **No sale in between.** Until that pass has run, a price on the new basis is not used for a sale, a mark or a screen total of that holding.
- **An announcement in part.** Bosch had a split of 5 and a bonus of 4 on one day (23 December). With only one of them on record the old check read the
  20-times lower price as "confirmed" and would have restated by 5, then sold at a quarter of the value. The app now asks whether the price is near
  where the announced ratio puts it. If it moved by much more, nothing is restated, its prices are not used, and the journal asks for a check by hand
  until NSE's list has the whole action.

## Which ratios

The 13 ratios at least two NSE companies have announced since 2010 and the price can tell from a real move (2, 2.5, 3, 3.5, 4, 5, 6, 7.5, 10, 11, 15, 20,
30): 897 of the 908 such splits and bonuses on record. Small bonuses (1:2, 1:5), consolidations, demergers and special dividends are never read from
prices. Nor is a stock NSE names in any share action, demerger, merger or rights issue within ten days.

## Checked against Upstox

23 December, public prices: Bosch's closes of 10 and 17 July as this app stored them in July (41,815 and 40,855) against Upstox's of today (2,090 and
2,045) give 20. SBC Exports' bonus of 24 December was not yet divided on the 23rd at 14:00; Choice International's of 18 December is divided back to the 10th.

## Limits

- It works only once Upstox has divided its prices. Bosch's were done before 08:36 of the ex-date; one earlier case (Tech Mahindra) was seen only that
  evening. If Upstox is late and NSE's announcement is missing too, the stop still reads the split as a fall.
- A holding bought today, or one the app has no price for from an earlier day, is left alone; one single earlier day counts only when it is near the
  buy price.

## Money impact

It can stop a false sale of a held stock on its split day, and nothing else: no buy, score, stop rule or target changes. A holding whose price moved by
much more than its announced ratio is held without a working stop until the announcement fits or a person settles it, and is named once a day.

## Tests

`trading/tests/test_split_from_history_2026_12_23.py` (16), `web/tests/test_split_from_upstox_2026_12_23.py` (24). Mutation check pending. Review pending. Full
suite pending.
