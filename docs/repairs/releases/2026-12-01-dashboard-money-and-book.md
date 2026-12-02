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
  the cash cannot cover the reserve. The % shown is the market-state rule the
  next scan applies (bull extension / neutral 0%, correction 20%, panic 40%),
  never a number left over from a restart; an open loss is blocked too
  (positions count at cost) and the tile says so. Reserve base: Total now, as
  the engine already does (owner pick). The gate itself is untouched; a test
  asks the gate how much a buy may take and compares it with Free to buy.
- **The owner's equation, on one line** under "Result since start": Booked
  P&L + Open P&L − buy charges already paid on open positions (+ anything
  else, named). So Capital + that line = Total now, to the rupee.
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
  every hour 16:40-23:40 IST on a trading day, for the index bars and the
  sector bars separately, until today's are all stored; a partial index row
  (one index posted, another not yet) is completed and merged, never left. No trading runs overnight and the 09:20 refresh still runs before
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
2. The buy charges already paid on positions bought up to 1 Dec move to the
   sale: refunded now and taken when each position is sold, inside that
   trade's Booked P&L (the way older holdings already work). Buys after 1 Dec
   keep paying at purchase - unchanged.
3. The cash is set so that **Total now = Capital + Booked P&L (the listed
   closed trades) + Open P&L − buy charges still paid on open positions**, to
   the rupee. This takes out the result of the 335 trades removed on 20 Nov
   (and anything else the listed trades do not explain), the removed Intraday
   losses and those charges.
4. The equity history, today's loss-halt start point and the drawdown peak
   move by the same amount, so the correction never reads as a trading gain or
   loss (the kill switch and the drawdown ladder see no change).

Safety, each pinned by a test (independent readers found the first four):
- It runs only on a book loaded from the database, and its reads are strict:
  a failed read stops it; it never looks like "not done yet".
- The choice of trades is made ONCE, stored and read back, and kept with the
  removal list and with the book; nothing can ever choose a second "worst
  half".
- A stamp travels with the book. If a deploy's old process saves its old copy
  over the corrected one, the next start-up re-applies the same result.
- The book is saved and read back before the removal list is written; if the
  save or read-back fails, the change is rolled back in memory.
- A correction that would LOWER the cash, or exceed 10% of capital, or meet a
  broken figure, or a book at the 5,000-trade archive cap, is refused,
  journaled once, and shown on the Dashboard; a pending one (including a
  start-up without the database) is shown too.
- A rolled-back correction leaves no journal line (removed by identity: the
  save trims the journal from the front).

## Final review (before showing the owner)

Three reviewers on the whole change (money rules, the true-up, the screens),
every finding attacked by a separate refuter: 14 findings, 13 kept, 1
refuted, none touching a buy, sell, sizing or exit rule. All 13 fixed or
stated: the rolled-back journal line; the day line reading the correction
from the book's stamp (the journal in memory is trimmed through the day);
the Trade check falling back to that stamp while the removal list is
unsaved; the split labelled from the stored choice on a re-apply; a pending
notice when the database is down at start-up; the archive-cap refusal; the
strip wrapping on laptops (9 tiles were too narrow at 1,024-1,280 px); the
evening re-ask completing partial index rows and asking for sectors on their
own; the index hover naming no date it cannot vouch for; and the /validation
step, stated above. Each fix has a test that fails with the fix removed.
One journal line `OWNER_BOOK_TRUE_UP` records every amount.

### Said plainly

- No buying, selling, sizing or exit rule changes. The cash goes UP, so the
  engine has more cash to buy with under its unchanged rules.
- The Intraday record will look better than the trading really was - the
  worst losers are gone from it.
- Journal lines are kept (the owner's own append-only rule); the old SELL lines
  of those trades stay in the journal download and on the Evidence page. The
  forward-validation record keeps them too.
- The whole equity history moves by the same amount (so no step, and the
  month's % is unchanged); its past levels are higher than they were. A fresh
  point at the new level is added.
- The /validation page (the append-only forward record, Goal11) keeps its old
  points and shows the correction as one step up on that day; that record is
  never rewritten.
- The Closed Trades page says that Intraday's record leaves out the removed
  half, and the Trade check names the removal instead of marking a new half.
- Going forward, a buy still pays its charge at purchase, so the equation line
  shows "buy charges on open positions" for buys after 1 Dec until each sale.
- More cash means more room to buy under the unchanged rules, and slab-sized
  tickets grow slightly with equity.

## Deploy note (2 December 2026)

Merged on the owner's "go" at 01:41 IST as `062743a`. Render did **not**
deploy it: the squash commit's message body listed every commit on the branch,
and one of them carried `[skip render]` (the branch began as a records-only
pull request). Render skips any push whose commit message contains that tag,
so no deploy was started (the owner's Render Deploys list showed none). The
build goes live with the follow-up pull request that records this, merged in a
quiet window; the book true-up runs on that build's first start-up. From now
on every squash merge passes its own commit message.
