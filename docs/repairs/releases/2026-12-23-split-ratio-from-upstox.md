# EXR-01 part 2 / NEW-42 — a split whose announcement never reached the app (S7 part 2)

MARS Upgrade Table row S7. The owner, 3 Dec 2026: the ratio comes from the company's announcement; "You can fetch from Upstox the ratio" when none is
on record; with neither, the stop works. 23 Dec 2026: "Keep shipping the pending approved". Part 1 (NSE's market-wide list, asked until answered)
is `2026-12-23-split-announcement-reaches-the-app.md`; this is the second line behind it.

## Changes

- **Read before the open.** On the ex-date Upstox divides its past prices by the ratio. At 08:57 and 09:06 the app asks Upstox for the last days of
  every held stock (four at a time, the ones not yet read first) and lays them beside the prices it held the stock at on those same days (up to seven,
  kept with the holding since 15 December). The ratio every one of those days stands off by, within 4%, is kept in memory for the day as soon as that
  stock has answered, and named in the journal (`CORPORATE_ACTION_SEEN_IN_PRICES`). Nothing is changed at that moment.
- **After a restart** the first exit check reads it before it looks at a stop (at most 60 seconds). Stocks Upstox did not answer for are asked again at
  later exit checks (at most 10 seconds, at most every ten minutes) and named once a day (`CORPORATE_ACTION_PRICES_UNREAD`).
- **Used only when the price agrees.** With no announcement on record, the holding is restated at an exit pass after 09:15 (more shares at a lower buy
  price, stop, target and peak divided) only if the live price itself is on the new basis, within one session's real move. A price on the old basis
  changes nothing: the stop works as always.
- **No sale in between.** Until that pass has run, a price on the new basis is not used for a sale, a mark or a screen total of that holding, nor is a
  stored close that Upstox has already divided.
- **An announcement in part.** Bosch had a split of 5 and a bonus of 4 on one day (23 December). With only one of them on record the old check read the
  20-times lower price as "confirmed" and would have restated by 5, then sold at a quarter of the value. Now the price must be near where the ratio puts
  it. If Upstox's own ratio differs from the announced one and the price is on Upstox's, the holding is restated by Upstox's. If the price moved by much
  more than the announced ratio and Upstox's is not known, nothing is restated and nothing is sold, on that day or any later one, until NSE's list or the
  next morning's reading gives the ratio that fits. Small bonuses (1:2, 1:10) are held in the same way.
- **A real crash is still sold.** When Upstox shows from the third session on that it has divided nothing, the announced action was not carried out: the
  hold ends and the stop works again.
- **Never twice.** A reading holds every share action since the old price. A row NSE sends later for one of those days is a part of it, and a dividend of
  one of those days is paid on the old number of shares.
- **Positions** names such a holding in its own words, and so does a refused sale.

## Which ratios

With no announcement: the 13 ratios at least two NSE companies have announced since 2010 and the price can tell from a real move (2, 2.5, 3, 3.5, 4, 5,
6, 7.5, 10, 11, 15, 20, 30): 897 of the 908 such splits and bonuses on record. Beside an announcement any ratio counts that two or more days agree on.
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
- A holding whose price moved by much more than its announced ratio has no working stop until the whole ratio is known. If Upstox never answers for that
  stock either, it stays so; it is named in the journal once a day and on Positions.

## Money impact

It can stop a false sale of a held stock on its split day, and nothing else: no buy, score, stop rule or target changes.

## Tests

`trading/tests/test_split_from_history_2026_12_23.py` (40), `web/tests/test_split_from_upstox_2026_12_23.py` (35) and two in
`web/tests/test_ca_price_check_page_2026_12_15.py`. Mutation check: 77 of 77 guards caught. Independent review: two readers and a skeptic, 15 points, 13
upheld (10 separate faults), all fixed. The first had the hold on a partial announcement ending by itself on the second or third session, followed by a
false stop loss. Second review pending. Full suite pending.
