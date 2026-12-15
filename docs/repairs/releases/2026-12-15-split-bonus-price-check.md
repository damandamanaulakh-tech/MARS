# CA-01 / EXR-02 — a split or bonus is applied only when the price confirms it (row S20)

Owner, MARS Upgrade Table row S20 ("An NSE split/bonus row the market never carried out is applied
anyway"): "OK". The owner's S7 answer applies: the company's announced ratio is the authority where
the price cannot tell. 15 Dec 2026: "start S20 next after S6"; "ship S20 after S6 once all 12 checks
pass".

## Fault

The ex-date adjuster (`engine.apply_corporate_actions`) applied any stored NSE split, bonus or
consolidation row to a held position on its ex-date, from 09:15, with no look at the price. NSE rows
are upserted and never deleted, so a row the market did not carry out, or an ex-date NSE later
revised, was applied as if it had happened:

- a false 1:1 bonus doubled the quantity and halved entry, stop and target, and the next exit pass
  sold the holding as TAKE_PROFIT on twice the real share count (reproduced 30 Nov, CA-01: 300 @ 880
  → 600 @ 440, `check_exit` at the day's price → TAKE_PROFIT);
- a false consolidation multiplied the levels, and the next pass sold it as STOP_LOSS;
- a revised ex-date was a second row with a second key, so the same action could be applied twice.

No live instance is known: the TECHM row cited for CA-01 was a real bonus misread from back-adjusted
candles (EXR-02 re-grade, 1 Dec). The mechanism is real.

## The rule

A ratio the price can tell apart from a real move is applied only when an executable quote shows it.

- **Reference.** Each holding keeps its own last executable price of each session
  (`PaperPosition.session_marks`, the latest 7 days). The reference is the last mark before the
  ex-date, or, once the action has been seen "not moved", the last mark before today.
  - Never fetched history: Upstox back-adjusts its candles after an ex-date, so a real action would
    read "not moved" (the TECHM misread).
- **Can the price tell?** `corporate_actions.decisive(ratio, k)`: |ln ratio| ≥ 2 · k · ln(1.35).
  - `k` is the number of sessions between the reference and today.
  - ln(1.35) is the biggest normal one-session move (**ASSUMED**). No real ex-date moved more than 20%
    beyond its ratio in 737 back-adjusted ex-dates, and the worst non-action close in the 191-name
    panel is −35%.
  - A 1:1 bonus (ratio 2) or a 1:10 split can be told from a one-session reference. A 1:2 bonus
    (ratio 1.5) cannot.
- **Which basis is the price on?** `basis_verdict`: whichever of the reference and the reference ÷
  ratio the price is nearer to, in log terms. For a 1:1 bonus the line is 29.3% below the reference.
  - A rally the wrong way is never read as the action.
  - For a decisive ratio, a normal session move never crosses the line.

What happens to a pending action at each pass:

| Price check | What the app does |
|---|---|
| Executable quote on the new basis | Applied. That quote becomes the holding's mark. Journal CORPORATE_ACTION_APPLIED, "the price confirmed it". |
| Executable quote on the old basis, in session | Held as **unconfirmed**. CORPORATE_ACTION_UNCONFIRMED once a day. Checked again every pass. |
| No executable quote, or a last price equal to the reference to the paisa (no trade since: a halted name, or before its first trade) | **Waiting**. No evidence either way. |
| An old-basis quote before 09:15 | No verdict (before the open the last price is yesterday's trade). |
| Ratio the price cannot tell (not decisive), or no mark from before the ex-date | Applied on the company's announced ratio (S7), from 09:15 as before. |
| Last session of its 5-session window, the pass's own quotes gave no evidence | Applied on the company's ratio (S7). |
| A waiting action whose window ended (no pass at its last session) | Applied on the company's ratio, said to be late. |
| Unconfirmed when its window ends | **Not carried out**: never applied. CORPORATE_ACTION_NOT_CARRIED_OUT once; kept as `expired`. |
| The same ratio was applied to the holding within 10 sessions | Held as a **duplicate** (most likely a revised ex-date). Only a price that moves by the ratio again applies it; the company-ratio fallback never does. Closed as `duplicate_closed` when its window ends. |

Once the price has read an action "not moved" (unconfirmed) or as a duplicate, the company-ratio
fallback never overrules it.

## Nothing uses a price on the other basis than its holding

`corporate_actions.price_conflict(pos, price, day)` names such a price:
- **pending**: an action is neither applied nor ruled out, and the price already shows it;
- **applied_today**: on the day the price confirmed an action, the price is still on the old basis.

Every reader keeps it out:
- **The pass's own quotes.** After each priced adjuster call (scan, refresh, intraday close), the
  price is taken out of the pass (`engine._drop_ca_conflicts`): no exit check, stop sweep, trail peak,
  danger tighten, mark, kill switch or drawdown point reads it. CORPORATE_ACTION_PRICE_HELD once a day.
  The X8 re-fetch and the rotation's own fetch are filtered the same way.
- **Marks.** `portfolio_marks.collect` never remembers one. While an action is open, stored closes are
  not trusted either (a top-up can merge back-adjusted bars), and the S5 overdue-stop watchdog does
  not judge the holding.
- **Every sale.** The booking guard in `_close` / `_exit_half` refuses it
  (`quote_stale_corporate_action:pending` or `:applied_today`) and the sale waits for the next check.
  It reads the booking's own time. This covers the owner's typed prices too.
- **Session marks** are recorded only in session (from 09:15 IST) and only when they do not conflict.
  When an action is applied, every mark held is divided by its ratio (all of them were on the old
  basis).

## The owner's screens and taps

- **Positions** shows each open or closed check on its row: waiting, still on the old basis, held as a
  likely revised date, not carried out, or the same action as one already applied. The "no sale uses a
  price that shows it" promise appears only while the action is open.
- **Owner Sell** passes its own live price to the price check first, so a confirmed action is applied
  before the booking. A refused sale says which case it is:
  - `split_waiting`: the price shows the action, the holding does not. Applied once a live price
    confirms it (needs the Upstox login), or on the company's ratio when its window ends.
  - `split_old_price`: today's action is applied and the price is from before it.
- **The trade audit** (`/trades?audit=1`) never restates a holding or a trade for an action the price
  check is still checking, took as a duplicate, or found not carried out, and names which. A trade
  sold while the action was open was booked on the old basis and is not restated. The Correct tap
  re-reads the holding's record at the tap. The cached audit is recomputed when a verdict changes.

## Money impact

- A split, bonus or consolidation the market really carried out is applied as before, on the first
  pass that sees a trade on the new basis (171 of 172 ex-dates in 2025-26 traded in the first minute).
- A row the market did not carry out is no longer applied: no false TAKE_PROFIT on twice the shares,
  no false STOP_LOSS.
- While an action is open, a holding's price on the other basis is not used: its exits wait, and the
  book is marked at its last price on its own basis.
- Small ratios (a 1:2 bonus) and holdings with no mark from before the ex-date are applied as before,
  on the company's ratio.

## Known limits (stated, not fixed here)

- **Row S21 (EXR-03).** An action applied on the company's ratio without a price (a small bonus, or no
  reference) can still meet a stale undivided quote on the ex-date morning. S21 closes it.
- **The first days after deploy.** Every holding starts with no session marks, so an action in those
  days has no reference and is applied on the company's ratio, as before. NSE's list to 31 Mar 2027
  holds one share action: BOSCHLTD, ratio 5, ex 23 Dec; marks exist by then.
- **Live LTP before a name's first trade on an ex-date** cannot be observed from a session (it needs
  the login token). A stale price equal to the reference is no evidence; one that differs is judged.
