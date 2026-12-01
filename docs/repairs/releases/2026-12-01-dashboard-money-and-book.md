# DISP-005 - Dashboard money strip, index day change, flags card moved; BOOK-001 - the owner's one-time book true-up

Owner, 1 December 2026 (evening and night), verbatim where quoted.

## The orders

- **"Lets first fix the dashboad / total Capital 5 Cr / used 4.20 Cr / unused
  80 Lac / Released 6.77 Lac ... remove these line ... ask me, explain me for
  each and then ship / no skip no short cut."** Each point was asked on an
  options card, then asked again with more explanation when the owner said the
  first cards were hard to follow.
- **"no rules for money and buying selling or anything change with dashboard
  changes, if u did, re do"** - two things built that night touched a rule and
  were taken out before anything shipped: the "Cash Reserve fix at the source"
  (it changed which reserve % the engine uses after a restart, until the first
  scan) and taking buy charges at the sale for new buys. Neither is in this
  release.
- Shown where the listed ₹6,77,015 of profit went, the owner on the rows
  "Result of 335 older closed trades taken off the list on 20 Nov ... about
  −₹9,34,000 / Buy charges already paid on positions still open about −₹55,000":
  **"it should not exist anywhere either in app or anywhere, remove that all,
  just do plz and current intrday i said 50% from booked and lose only not even
  profit one."**

## DISP-005 - what changed on the screens (display only)

- **Dashboard money strip:** Capital · Invested · Current value · Cash ·
  **Reserved (blocked)** · **Free to buy** · Total now (= Cash + Current
  value) · Result since start · Open P&L. Owner pick "Show blocked cash
  always": Reserved + Free to buy = Cash, with the buying gate's own arithmetic
  (`risk.can_open`: money in open positions at cost may not pass Total now ×
  (1 − reserve %), and never past the cash); "short by ₹X — no new buys" when
  the cash cannot cover the reserve. Reserve base: Total now, as the engine
  already does (owner pick). The gate itself is untouched.
- **Removed from the Dashboard only:** the "Fund summary · live marks" heading,
  the big "₹5.00 Cr equity · N open positions · Market state" line (it rounded
  ₹4,99,74,869 up to "5.00 Cr"), the market-state sentence, the "spent on open
  positions" note, the "Does it add up?" block (owner: remove), and the Share
  and Free columns of the segment table.
- **Segment table:** Invested · Current value · Booked P&L · Open · Released
  today · **Bought today** · Open P&L ₹ · Open P&L %. One line under it: "Cash
  at start of day + back from sales − spent on buys (± your book correction on
  the day it runs) = Cash now", from the book's own order and trade records.
- **Index cards "+0.00":** the day change is now measured from the previous
  session's close (Upstox's own `net_change`, else the stored close of EXACTLY
  the previous trading session); before, the quote's `ohlc.close` - which
  after the bell is today's price - made every evening read +0.00 in green.
  Labels say which close ("change from the Mon 30 Nov close").
- **"30 Nov" every evening:** Upstox publishes the day's official daily bar
  late at night (still absent at 21:35 IST on 1 Dec). The app now asks again
  every hour 16:40-23:40 IST on a trading day and stops once today's bar is
  stored. No trading runs overnight and the 09:20 refresh still runs before
  every scan, so no buy or sell decision reads anything different.
- **Structural flags card:** moved unchanged (same markup, same formula, same
  reading) from the Dashboard to the Scan / Watchlist page.
- **Market state:** a small label in the top bar of every page.

## BOOK-001 - the one-time book true-up (owner's paper book)

On the first start-up of this build with its database:

1. The worst half (rounded up) of the losing closed Intraday trades closed by
   the end of 1 Dec IST - exactly the rows the Trade check marked "worst
   half" - leaves the book. Profitable Intraday trades and the other half of
   the losers stay. Their fingerprints join the 20 Nov removal list, which
   every later save honours.
2. The buy charges already paid on positions still open move to the sale:
   refunded now and taken when each position is sold, inside that trade's
   Booked P&L (the way older holdings already work). New buys are unchanged.
3. The cash is set so that **Total now = Capital + Booked P&L (the listed
   closed trades) + Open P&L**, to the rupee. This takes out the result of the
   335 trades removed on 20 Nov, the removed Intraday losses and those charges.
4. Today's loss-halt start point and the drawdown peak move by the same
   amount, so the correction never reads as a trading gain or loss.

Order of writes: selection (stored and read back) → book (saved and read back)
→ removal list (written and read back) → marker. Any failure stops there and
the next start-up repeats the same result; a retry can never take a second
"worst half". A correction above 10% of capital or a broken figure is refused.
One journal line `OWNER_BOOK_TRUE_UP` records every amount.

### Said plainly

- No buying, selling, sizing or exit rule changes. The cash goes UP, so the
  engine has more cash to buy with under its unchanged rules.
- The Intraday record will look better than the trading really was - the
  worst losers are gone from it.
- Journal lines are kept (the owner's own append-only rule); the old SELL lines
  of those trades stay in the journal download and on the Evidence page. The
  forward-validation record keeps them too.
- The equity curve shows a step on the day it runs.
- Going forward, a buy still pays its charge at purchase, so Total now can sit
  below Capital + Booked + Open P&L by the charges of positions bought after
  the true-up, until each is sold.
