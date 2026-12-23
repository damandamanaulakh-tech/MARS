# NEW-40 — news, filings, order sizes, price labels (D6, D23, D40, D41)

MARS Upgrade Table rows D6, D23, D40 and D41: approved. 23 Dec 2026: "Keep shipping the pending approved".

## Changes

- **D6, news on every stock card.** A stock's page (/chart) now asks Google News (up to 30 headlines, newest first) and NSE (what the company told the
  exchange in the last 45 days) when it is opened, for any listed stock, and keeps the answer 30 minutes. A source that does not answer says so; it
  is never shown as "no news". Held stocks' headlines are read again at 12:14 and 17:34; one that cannot be read keeps the morning's.
- **D41, the size of an order.** Since about 17 December 2026 NSE writes a short summary of most filings. The app reads the order's rupee value from
  it and shows "Order = X% of last year's sales". Checked on 16 real order filings: 14 values right, 2 where the company gave none. A number counts
  only beside a rupee word, so a quantity or a steel grade is not read as money. For a joint venture, a change from one value to another or a range
  the app shows no number and sends the reader to the document.
- **D41, the whole scan list.** Four times on weekdays (08:24, 12:14, 17:34, 21:34) the app stores what scan-list companies told NSE since the day before.
  Scan shows the new orders, the biggest share of sales first, and the rest below.
- **D41, re-value.** On a stock's page the owner types a change in sales (%) or margin (points) and sees the fair value with it, its range, and the
  present one. It is one answer: not stored, and no target, stop or trade reads it.
- **D6 and D41, new news families:** lowest bidder (L1), product launch, investor or plant visit and management meeting. They label a headline and count
  nothing: a stock with a news "event" stays on the scan list at the weekly rebuild, and a new label must not change what can be bought.
- **D40, world headlines.** The Den's valuation section shows headlines on war, elections, tariffs, sanctions, and the rupee and money policy, each with its
  source and day. Beside the fixed 5% risk premium it shows the range India VIX would put it in today.
- **D40, the option pool.** The stock's page shows options and convertibles not yet turned into shares, from the company's quarterly shareholding
  filing (Infosys, 30 September 2026: 1.36 crore, 0.34% of the shares).
- **D23, where a price comes from.** Dashboard, Positions, Risk and the download use the same words: live price, about 1 minute delayed, last daily close,
  last traded price (after the close), last kept price, entry price. The header shows three facts: whose Upstox account, until when the login works (or
  that Upstox refused it), and when the last live price came. The download leaves out a price on the wrong side of a split, as the two pages did already.

## Money impact

None on buys, sells, stops, scores or targets. Displayed numbers do change for a holding without a quote: the Dashboard, Positions and the positions
download now value it at its last kept price, as the engine already does, instead of its entry price; its profit, its distance to stop and target
and the page totals move with it. The download's `price_source` column holds the new words ("live price", "last traded price, 23 Dec",
"1-minute price, 10:02", "last kept price, ...", "entry price, not the market") in place of live / delayed_close / entry.

## Known limits

- Order values come from NSE's summary, which is short and new; a filing whose value could not be read says so. Only rupee values are read. When a
  filing names several orders, the total is shown if the summary gives one, else the first.
- "Last year's sales" is known only for companies whose yearly figures the app stores, and not when the newest stored year ended over 18 months ago.
- A book of more than 60 holdings keeps fewer headlines a stock, because they are part of the one book record.
- News cannot be tested on the past: Google News keeps about a week. That is why nothing here decides anything.
- The risk premium's range is an assumption (between the square root and the whole of VIX's distance from its ten-year middle), not a measurement.
- A company that runs its option plan through a trust reports no options in the filing. No fair value on the Den counts the pool yet.
- Google News is asked without a contract; when it stops answering, the page says so.

## Tests

- `web/tests/test_news_and_filings_2026_12_23.py` (28), `trading/tests/test_company_filings_2026_12_23.py` (70), `web/tests/test_price_labels_2026_12_23.py` (28).
- A test with the real book object found a wrong field name in the new job before release.
- The new order-value reader agrees with the reviewed one on all 33 orders NSE summarised in the week to 23 December.
- Independent review by two readers and a third as skeptic (23 Dec): 19 points, 18 upheld and one an older fault; all 19 fixed. The main ones: a quantity
  read as rupees, "lakh crore" read as lakh, launches making a news event, Google's "unusual traffic" page read as "no news", a failed re-reading
  shown as just checked, a weekend's orders gone by Monday noon, a purchase price called a close, the last trade called live after hours, a
  refused login called working.
- Mutation check pending. Full suite pending.
