# OWN-BARS-01 / OWN-INTRA-01 — the segment shares stop barring the four, and Intraday gets its own switch

Two owner requests of 2026-11-30, both verbatim:

> "next i want to add a switch on intraday / it can show me the trade but if i
> switch it off it will not add position in that"

> "also i had given the fund %, but i feel its stopping the new positons /
> apart from the Intrday & Ocean there will be no bar for fixed capital use in
> total, per trade rule will remain same"

## Their diagnosis was right, and here is the measurement

The six shares on the ₹5 crore book, before this change:

| Segment | Share | Could deploy | Positions at ₹1.5 L |
|---|---|---|---|
| Momentum | 30% | ₹1.50 Cr | 100 |
| Intraday | 10% | ₹50 L | 33 |
| Short | 24% | ₹1.20 Cr | 80 |
| Swing | 24% | ₹1.20 Cr | 80 |
| Positional | 10% | ₹50 L | 33 |
| Ocean | 2% | ₹10 L | 6 |

The shares are not individually small — together they allow 332 positions,
more than the 222 ceiling. **The fault is that they cannot lend to each
other.** With 300 qualifying momentum picks and nothing in short, swing or
positional, momentum stops dead at ₹1.50 Cr and ₹2.9 Cr sits idle. That is the
measured 2024 replay shape already recorded in this repo: the book ran ~50%
deployed with ₹2.5-2.7 Cr in cash at every pass "because the four smaller
shares did not fill".

The "a remainder under the slab reads full" rounding, by contrast, is trivial:
up to ₹1.5 L per segment, about ₹9 L total, 0.18% of the book.

**One correction given to the owner before building**, because it changes the
diagnosis: the thing *hard-stopping* new momentum positions was not the fund %
at all — it was the measured-Kelly veto on nine closed trades, fixed in
OWN-KELLY-01. The fund % limited how much could be deployed; the veto stopped
buying outright.

## The cost, measured and shown to them before they chose

The shares exist because of the owner's own order of 2026-10-04 ("fix it so all
5 categories get cash"). Momentum is scanned FIRST in `_DAILY_MODE_ORDER`, so
without a bar it gets first call on everything. Measured over one month:

| | Momentum | Intraday | Short | Swing | Positional |
|---|---|---|---|---|---|
| No shares | **158** | 2 | 1 | 0 | 0 |
| With shares | 65 | 27 | 30 | 32 | 1 |

They were offered a middle option (each of the four keeps a small reserved
floor, the rest a free pool) and a minimal one (keep the structure, raise
momentum's share). They chose **"exactly as I said — no bar on the four"**, and
separately chose to **keep the regime crash reserve** (20% in a correction, 40%
in a panic).

## What changed — the bar

`cfg.budget_capped_segments = ("intraday", "ocean")`. `category_budget.share()`
returns `None` for any segment outside that tuple, so `limit()` and `room()`
read `None` too — and `None` already means "no budget applies" to every caller.

**All six call sites were checked before relying on that contract**, because a
widened meaning is how guards break silently: `slots.py:112`,
`owner_allocation.py:35`, `engine.py:2438` (pyramid) and `engine.py:3457`
(rotation) each test `is not None`; `engine.py:3590` short-circuits on
`not same_category_only`; `engine.py:3623` sits inside the same guard. Nothing
needed a sweep.

A config whose field is **absent or None keeps every bar**, so an older stored
config cannot silently lose its ceilings.

The four `budget_share_*` values are kept, now inactive, so restoring a bar is
one edit — adding the segment back to `budget_capped_segments`.

## What changed — the Intraday switch

`cfg.intraday_entries_enabled = True` by default, i.e. today's behaviour; the
owner switches it OFF.

OFF leaves the intraday pass scanning, scoring and **storing** its picks and
the scan matrix, so every screen still lists the trades — their words were
"it can show me the trade". Each pick is then refused in the gate pass with
reason `intraday_entries_off` and lands in `last_scan_skipped`, so the page
reads *shown, not bought* rather than going silently empty. One
`INTRADAY_ENTRIES_OFF` line a day is journaled, not one per stock: the intraday
pass can list ~100 names.

Deliberately **not** gated, each pinned by a test: held intraday positions keep
their stops, targets and the 15:25 square-off; the owner's own BUY button and
the Buy Desk still work; and other segments are untouched.

## Screens that would otherwise have lied

This is the part that needed the most care. Left alone, the freed segments
would have rendered as **0% share and ₹0 limit** — which reads as *no money
allowed*, the exact opposite of the truth.

* `/risk` now prints **NO BAR** and "whole book" for a freed segment instead of
  `0%` / `₹0`, with a note naming which segments are freed, that Momentum is
  scanned first and gets first call, and that the ring-fenced 12% (Intraday +
  Ocean) is the only per-segment ceiling left.
* `risk.html` said *"A share a category does not use stays as cash; it is never
  lent to another category."* **False** once the four are freed. It now
  distinguishes barred from freed.
* The total line said *"the six shares add up to X%, not 100% — the rest stays
  as cash no category can spend."* It would have read **12%** and claimed the
  other 88% unspendable. Replaced.
* The Den sandbox made the same "never lent" claim, and a share typed there for
  a freed segment now changes nothing — it says so.
* `/scan` hid its share line entirely for a freed segment (silent, not wrong);
  it now states that the segment has no bar.
* Settings marks the four share fields **INACTIVE** with the reason, and keeps
  Intraday's and Ocean's marked ACTIVE.

## Money

**Entry side, deployment.** Momentum alone can go from ₹1.50 Cr to the full 88%
— about ₹4.4 Cr — when the other segments have no picks. Expect materially more
capital deployed, and expect Short, Swing and Positional to get less than they
do today, by the measurement above.

**Per-trade rules are untouched, as the owner required** and as a test pins:
slab sizing at m=0.29, the ₹1,50,000 minimum, the 5% per-name ceiling
(`kelly_max_pct` — note `max_position_pct` 0.025 is only the fallback), the 222
ceiling, the regime cash reserve, and the sector, heat and correlation gates.

## Tests

`trading/tests/test_owner_bars_and_intraday_switch_2026_11_30.py` — 12 tests,
**8 verified to fail on `eb1306f`**. The 4 that pass there pin what this change
leaves alone: Intraday keeping its bar, the per-trade rules, momentum being
unaffected by the switch, and a held intraday position still exiting.

The intraday tests use the repo's own `intraday_engine` harness, which supplies
the 5-minute bars. My first attempt built its own fixture and the pass never
reached the new gate at all — it stopped at
`intraday_data_intraday_provider_unavailable`, so the test would have passed
while testing nothing.

`/risk` was rendered for real (200, four NO BAR cells, the note present, the
false sentence gone) rather than trusted from the template.
