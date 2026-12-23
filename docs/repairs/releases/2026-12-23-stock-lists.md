# NEW-34 — which stocks exist, whose keys prices are asked with, and who is read first when a list is cut (rows D12, D13, D16, D28)

MARS Upgrade Table rows D12, D13, D16 and D28: approved. 23 Dec 2026: "Keep shipping the pending approved".

## The faults

- **D28.** The 08:50 job writes the day's stock list to disk. A deploy or restart brings back the copy shipped with the app
  (21 Oct), until the next morning. The restart catch-up decided "fetched today" by the file's own time, which on a fresh
  checkout is today, so it did not fetch the list again.
- **D12.** When the download of Upstox's key list failed, the old saved copy was used and labelled `upstox_master`; its age was
  shown nowhere.
- **D13.** The weekly rebuild ranked every stock the price store holds. A stock that was delisted or suspended keeps its old
  turnover there, so it could take one of the 1,200 places.
- **D16.** The daily option-chain read takes at most 120 stocks. They were cut in alphabetical order from holdings, picks, watch
  list and your own list (172 names alone), so a holding late in the alphabet was never read.

## Change

- **D28** (`web/universe_store.py`): after each good fetch the list goes to the database with its day; at start-up it is put back
  before anything reads the list. A copy that is short, malformed, over 45 days old or dated ahead is not used. The catch-up
  goes by the list's day. If the database does not take the copy, the 08:50 journal line says so. A list that lost over a tenth
  of the last one in one fetch is taken for a partial answer and not stored. A holding re-listed under a new ISIN is noted
  before the copy is stored, and its history re-fetch stays owed across a restart until it has landed.
- **D12**: the label is now "stale copy from <date>" and `/healthz` shows, under `universe`, the day and source of the stock list
  and of the key list.
- **D13** (`trading/universe_select.py`): a stock that is not on the tradeable list, or whose last bar is more than 15 days behind the day
  most of the store reaches, is not ranked. Holdings, watched names and your own list ride along as before. A tradeable list
  under 1,000 names, over a week old, partial, or the copy shipped with the app decides nothing: no check, no purge, and the
  journal and the Scan page say so. Each dropped stock carries its real reason in the move list.
- **D16**: holdings first, then today's picks, the watch list, your list. A stock whose options were read before leads its group;
  one found without options waits behind everyone, longest-waiting first, so only free places ask it again. One empty answer for
  a stock whose options were read before is a failed request. The journal says how many were cut and names any holding among them.

## Money impact

ENTRY, small: the weekly list no longer gives places to stocks that stopped trading, so the next-ranked traded stocks take
them. The first rebuild after this ships shows the count. No buy, sell, stop, target or size rule changes. The option readings
are display (trigger T12W_0102, two register rows).

## Known limits

- 15 days, 1,000 names, one week and one tenth are ASSUMED.
- With more than 120 holdings that have options, the last ones alphabetically among those never read before are still cut; the
  journal names them.
- An old key list is still used for prices when nothing newer can be had: a wrong label was the fault, not the fallback.

## Tests

- `web/tests/test_stock_lists_2026_12_23.py` (26). Mutation check: 54 of 54 guards caught.
- Independent review (one reader on this batch, then a skeptic): eight points, each reproduced, all fixed: the shipped list could
  drop recent listings; the restored list hid a re-listed holding's owed history; "no options" was remembered for one run only;
  one failed answer skipped a holding; three wrong reasons; a partial list; a silent lost copy; the purge button's list.
- Full local suite 5,721 passed, none failed.

## Deployment

PR damandamanaulakh-tech/MARS#283 squash-merged 23:28 IST 23 Dec 2026 under the owner's standing go of 23 Dec ("Keep shipping the pending
approved"). All 12 CI checks passed on f8a9ca6; full local suite 5,721 passed; market closed, both rotations complete, no job running,
write_error None, pending exports 0. Main = `e0410840508af7da608519c26ba5c9bc78d1a157`. Live 23:30 IST: `/healthz` `build_commit` = `e0410840508af7da608519c26ba5c9bc78d1a157`,
book save confirmed 23:30:23 IST by the new process, write_error None, pending exports 0. `/healthz` `universe` says "shipped with the app": the
list of 21 October is in use until the 08:50 fetch of 24 December, the first one that is kept. Still to see: that fetch, the list after the next
restart, and the first weekly rebuild without delisted stocks.
