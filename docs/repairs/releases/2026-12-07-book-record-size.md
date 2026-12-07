# BOOK-002 — the saved book stays under the database's 16 MiB limit (row S51)

## Live fault (incident RUN-20261207-01)

Read from `/healthz` on 7 Dec 2026 at 18:35 IST, right after PR #246 merged:

- `db.write_error`: `DocumentTooLarge: 'update' command document too large`, repeated every save;
- `portfolio_save_confirmed_at`: 09:01:02 UTC (14:31 IST); every save after it was refused;
- `entry_block_reason`: `portfolio_save_failed` — new buys paused from the first refused save;
- `mongo.collections.portfolio`: 14.0 MB (the last copy that saved).

The whole book is one Mongo document, and the server refuses a document over 16 MiB. The
PR #246 deploy restarted the app at 18:36 IST; the restart reloaded the 14:31 copy and its
first save was accepted (book save confirmed 18:36:10 IST, write error cleared). So any sale
made between 14:31 IST and the close is back as an open position. The exit passes judge
those positions again at the next prices. This session cannot read the live journal; the
owner's Reports → Trades download from before 18:36 would list those sales.

## What makes the document big (measured 7 Dec, two readers and two skeptics)

Run on main 07031b8 with the real engine (`engine.scan` opening positions on the committed
191-name panel, frames cast to float32 as the price store returns them) and the real save
wrapper (`web/state.py`) with the database stubbed so the exact document is captured:

| Part | Size |
|---|---|
| one open momentum position, with its trade evidence | ~45 KB (BSON) |
| of which `validation.data_zlib_base64` (compressed price frames; daily modes hold the frame twice) | ~26 KB |
| one closed momentum trade's evidence | ~83-100 KB |
| of which `exit.validation_run` (the exit's full settings manifest) | 32-50 KB |
| the same position without evidence | ~1.4 KB |

With about 222 positions, positions alone are 5-10 MiB; the closed-evidence pool (3 MiB of
JSON) is next, then the journal (2 MiB cap) and the scan table (~1 MiB). Positions had no
bound once the 222 ceiling went (row Z14, live 18:36 IST): a single 994-name momentum pass
saves once at its end, so 14-28 new momentum buys in one pass could cross 16 MiB on that
one save. Exits grow it too: a closed trade is about twice its open position until the
evidence archive moves it out.

The checkers also corrected the first reading: the per-position figure was 31.5 KB on
float64 test frames but ~44 KB on the live float32 frames (the duplicated frame no longer
fits zlib's 32 KB window), and `collStats` reports whole MB, so the headroom after the
restart was 1-2 MiB, not 2.

## Change

`web/book_doc.py` builds the positions and trades of the SAVED document. Two parts are left
out of it — never out of memory — once the database holds them elsewhere:

- `trade_evidence.validation.data_zlib_base64`: the forward-validation entry event carries
  this record whole (`input`, stored by `db.save_validation_event` as `input_zlib_base64`,
  `$setOnInsert`). Once that event's key is in `validation_state["seen"]` (added only after
  an acknowledged export) the saved copy keeps every other field and says
  `data_offloaded: true`.
- `trade_evidence.exit.validation_run`: the exit event export stores this manifest in
  `validation_runs`. Once the exit event's key is in `seen` the saved copy keeps
  `{"id": ..., "offloaded": true}`.

Everything the money path reads stays (grep-verified by both readers): `entry.bar.interval`
and `entry.bar.status` (intraday trail tightening), `entry.fill.qty` (legacy fee basis), the
`trade_id` and a non-empty evidence dict (so `ensure_trade` never mints a new id), and the
validation `run`, `path`, `original_qty`, `strategy_batch` and `data_sha256`. Exit `gates`,
`protection`, `fill` and `quote` (the trade check) stay.

After a restart the reloaded positions simply lack the two copies. `forward_validation.stage`
is the only reader of either, and only for an event whose key is not yet in `seen`; it now
never stages a slimmed record (`offloaded_not_staged` counts them). A slimmed position that
later closes still exports its exit event; only its entry event (already exported) is
skipped.

Also: every saved document is measured part by part with the driver's own encoder
(`bson.encode`), and `/healthz` → `db.book_doc` shows its size, the largest parts, how many
positions and trades were slimmed, and whether it is near the limit (12 MiB). A save refused
over the limit names its largest parts in `db.write_error` (and on the dashboard banner).

## Measured effect (same harness, 50 momentum positions bought in one pass)

| | before (4cebb86) | after |
|---|---|---|
| saved evidence of the 50 positions, after their export | 2.26 MB | 0.87 MB |
| saved evidence of 20 closed trades, after their exit export | 1.66 MB | 0.42 MB |
| whole saved document (50 bought, 20 then closed) | 5.57 MB | 3.50 MB |
| memory (the running book) | — | identical (checked) |

On the live book (about 220 positions plus the closed pool) this should free roughly 6-8 MB
of the 14. The first save after the deploy slims every position whose entry event is already
exported (live `pending_exports` was 0).

## What this does not change

No buy, sell, size, stop or target rule. The local JSON copy and the in-memory book stay
whole. New buys still carry their full record (and the pending entry event) on the save that
books them; they slim on the next save after the export. The closed-evidence archive is still
one write per trade (a mass exit therefore leans on it); the doubled float32 frame and the
manifest copied into every SELL journal line are left for later, each its own row.

## Tests

`web/tests/test_book_doc_size_2026_12_07.py` (8), all through the real save wrapper: the
prices leave the saved position only after their export is acknowledged and memory is
unchanged; the money-path fields stay; a refused export keeps them; a restart on the slim
copy stages no slimmed entry even after its key ages out of `seen`, and a slimmed position
that closes still exports its exit; a closed trade drops the manifest only after its exit
export; the helper never touches its input; the size readout equals `bson.encode` of the
saved document; a save over the limit names its largest parts; the saved position keeps
its split/bonus record (`ca_applied`), quantity, entry, stop and target. The 21 Oct source pin
(`test_ca_applied_persists_through_json_and_the_mongo_mirror_shape`) read the old one-line
mirror; it now pins the new path (`book_doc.doc_positions`, which starts from `pos.to_dict()`).
Mutation checks: with the
slimming switched off 4 fail; with the open-position staging guard off 1 fails; with the
first (wrong) exit guard that also skipped the exit export of a slimmed position, 1 fails.

## Independent review (7 Dec evening)

Three lenses (can it lose or corrupt anything; can it change a buy, sell, size, stop, target,
gate or the entry pause; are the claims and tests true) and three skeptics per finding read
3a70b74. The loss and money lenses found no defect. Of three test findings, two were refuted
3/3 and one was upheld 3/3: the closed-trade test's "the manifest is durable" check passed only
because the fixture had already stored that manifest (the exit used the entry's run id), so it
could not tell whether the exit export stores it. Production was guarded (the exit event is
acknowledged only when `validation_runs` holds its manifest), but untested. Two tests added: an
exit manifest with its own id, not stored beforehand, leaves the saved trade only after the
export stored it; a refused manifest export keeps it whole in the saved trade. With the
manifest store switched off the first fails.

## Deployment

PR #248 squash-merged 7 Dec 2026 21:15 IST on the owner's "yes ship S51 tonight once all 12
checks pass", after all twelve CI checks were green on cc77a71 and with the live book's last
save confirmed (19:46 IST) and nothing pending. Main and deployed revision
3af9a844704d9e712d30f3158e8260181e9bb057. `/healthz` at 21:17 IST: `build_commit` 3af9a84,
book save confirmed 21:17:04 IST, `write_error` None, `pending_exports` 0, and the first size
reading `db.book_doc`: 8.4 MiB (8,811,684 bytes) of 16, largest parts positions 3.82,
journal 1.85, trades 1.13 MiB; 201 positions and 34 closed trades saved slim. The saved copy
was about 14 MB before. Runtime proof still owed: every save acknowledged through the 8 Dec
session and the size after the 09:20 rotation.
