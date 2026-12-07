# OWN-DESK-01 — the Buy Desk is removed (row S1)

Owner order, 3 Dec 2026 (MARS Upgrade Table row S1), with a screenshot of the
desk: "yes go with a only, in real time, it will not going to to be in the app,
infect buy desk show in attached picture is no more needed, u should remove it
entirely, as we allocated the fund now, so no big or after hour buy is need to
feed the app, remobve it fully".

## What the desk was

The Buy Desk (owner order 2026-09-24) was a card on the Scan page: a shortlist
of the last scan's names above the floor, sized through the slab ladder up to a
rupee budget (default Rs 2.5 Cr), bought in one tap at live prices, with a
checkbox to bypass the market-hours rule "this order only". It did not run the
engine's risk gates or the measured-Kelly cap (rows S1/S2 of the table: the
"one-time" bypass worked every time and filled at a stale price).

## Change

- Removed: `web/buy_desk.py`, `POST /scan/buy-desk`, the Scan page's preview
  (`_buy_desk_preview`) and card (`buy_desk_marker`) and its two messages
  (`buy_desk_empty`, `buy_desk_nothing`).
- Screen text that said "your own BUY button and the Buy Desk are not gated"
  (Dashboard intraday notice, Settings hints and the intraday switch message,
  Risk page, Den, APP_BRIEF) now names only the owner's own BUY button. Code
  comments that named the desk are updated.
- Kept on purpose: the `buy_desk` tag handling. Positions the desk bought stay
  in the book with their tag, their Momentum segment, the Positions legend
  ("BUY DESK", now noting the removal) and their place in the measured-Kelly
  record. The journal's old `OWNER_BATCH_BUY` lines are still read by the trade
  audit. The momentum pass's own record (`momentum_shortlist`), which the desk
  read, stays: the trigger and news scope reads it.
- Kept, by the owner's answer of 7 Dec ("keep strategy batch, remove only buy
  desk"): the Scan page's separate dated "strategy batch" box (Review and open
  eligible paper positions, with the one-time performance override; row S37
  shipped for it on 3 Dec).
- `XR-083` (the desk could overspend by 5 bps) is moot and says so.

No score, floor, stop, target or size rule changes for the scan, Ocean or the
owner's own BUY button.

## Tests

`web/tests/test_buy_desk_removed_2026_12_03.py`: the route answers 404/405 and
is not registered; `web.buy_desk` cannot be imported; the Scan page has no desk
card or link and keeps the owner's BUY ticket; a held position tagged
`buy_desk` still shows on Positions with its tag and counts under Momentum.

Tests whose subject was the desk itself are removed, each with a dated note
where it stood: `test_buy_desk_2026_09_24.py` (the whole file), two in
`test_owner_segment_entries.py`, one each in `test_audit_display_web_2026_10_02`,
`test_portfolio_save_guard_2026_11_20`, `test_final_allocation_owner_refusals_2026_11_25`
and `test_fund_units_out_2026_10_16`, and the desk card's source-line test in `test_audit_display_web_2026_10_02`; the Buy Desk case of
`test_intraday_data_2026_11_12` (market and limit paths kept). Repointed with a
note: the owner-entry provenance pin (BUY button and limit fill), the Scan-page
allocation text pin, the Den text pin (now also asserts the desk is not named),
the VIX no-call-site list, and the strategy-batch route fixture.

## Found while testing

With the desk's tests gone, the full suite showed an old test-isolation fault:
two Settings-warning tests in `web/tests/test_audit_fixes_web_2026_07_31.py`
set the shared live config to a +12% target and "restored" it to +12%, and a
later owner-BUY test inherited it (it expects the live +20%). The desk's tests
had reset the config in between by accident. Both tests now set the config
through `monkeypatch`, which restores the real values. No app code changed.

Review (two lenses, three skeptics per finding, 3 Dec): no defect in the
removal; two low findings fixed - the one-time intraday start-up journal line
in `web/state.py` no longer names the desk, and the new Positions test now
checks the row's own `buy_desk` marker (the legend text alone proved nothing).

## Deployment

PR #249 squash-merged 7 Dec 2026 22:46 IST after all twelve CI checks were green on e9b505d, with
the live book's last save confirmed (21:17 IST) and nothing pending. Main and deployed revision
dcb90a6d953d03e12dbac49fa4c49a473578131c. `/healthz` at 22:48 IST: `build_commit` dcb90a6, book
save confirmed 22:48:08 IST, `write_error` None, `pending_exports` 0, `db.book_doc` 8.47 MiB;
`POST /scan/buy-desk` answers 404.
