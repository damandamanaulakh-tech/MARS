# DISP-002 / OPS-10 / P5 / P9 — the owner's pending list, steps 5 and 6

Status: **implemented and locally tested on this branch; not merged.** Owner's
order, 1 Dec 2026: "fix the 5 & 6 first / no skipping, no changes in others".

**Money: nothing changes.** No rule, number, score, gate, size, stop, target or
exit is touched. Step 6 is screen text; step 5 is tracker records, one
research folder, and one new field on the public health page.

Method: each group of rows was specified by one reader against the code and
attacked by a second reader told to disprove it; two more reviewers then read
the finished change. Their corrections are folded in below. Numbers that are
settings or code constants are printed from code at render (typed numbers
going stale is how these rows arose); schedule times (09:20, 14:30, every 5
minutes) and the liquidity windows (5 days, 20 days) stay written as words.

## Step 6 — Den text that no longer matched the code (DISP-002)

| Row | Where | Change |
|---|---|---|
| Q1 | Den §1 | Re-dated 2026-12-01; the table now reads 26 stages · 18 exist · 6 partly · 2 not yet. Stage 04 not yet → partly; 02 and 05 re-worded. "24-stage" removed from code comments. |
| Q6 | Den §1 stage 06 | partly → exists: progress saved after every segment; the 09:20 rotation is resumed (up to `RESUME_MAX_ATTEMPTS_PER_DAY` tries); the 14:30 one is not. |
| Q10 | Den §1 stages 22, 24 | partly / not yet → exists, since 12 Nov 2026; the check counts print `len(ENTRY_GATES)` / `len(EXIT_GATES)`. |
| Q13 | Den §1 stages 03, 15, 17b, 20, 21 | 5-minute Intraday pass named; the three sheet corrections TT01-03 named; §12 "use as §11 target" named; the capped segments printed from config; all twelve valuation-target conditions listed with the margin, age and ceiling read from `trading/valuation_exit.py`. |
| E5 | Den §2 | New block: the Budget / election halt, the one-stock results blackout, the look-alike (correlation) check, the IFR size cut, the Intraday rules and the Intraday buying switch. The halt days, blackout days and 0.85 are read out of `engine.scan`'s own source. |
| E6 | Den §2 exit bracket | The valuation target, its conditions, the one-time re-target and the monthly re-mark (VAL_TARGET_DOWN). |
| E22 | `trading/regime.py`, /engine | "half-size" / "full-size" removed (nothing reads the multipliers, XR-053). The Everest card's badge, border and headline now come from one reading that mirrors the engine: whether the regime allows scored buys (brake off in a correction; on an untrusted feed only a last measured correction or panic brakes) and the cash held back. Regime switches already in the journal keep their old wording. |
| W11 | Den §3 Intraday table | Intraday-only descriptions in 5-minute bars and minutes of trading, counts from config; the shared descriptions (/strategy, daily segments) unchanged. |
| T7 | Den §4, /triggers | Both calibration runs printed per danger tripwire; every chip on a stock's trigger page names its run, and a danger tripwire carries a second chip with the run the danger layer acts on; the index footer no longer says the calibration is "the next step" and says a price tripwire also blocks an Ocean dip buy. `danger.VERIFIED` unchanged (test-pinned). |
| R17 | /register | Notes print the universe file size, the scan list, the book ceiling, the liquidity floor, the momentum floor and the WATCH floor from code; U-03, U-05, S-01, S-11 regenerated; three coverage items say they are not computed; W-030 / W-031 read "not built". |
| S2 | Den §9 hints | Intraday card says it scores 5-minute bars; the Kelly hint prints the live fraction and its growth / halving numbers; the cash-share hint names the capped segments from config. |
| L29 | Den §12 | "the pre-registered test, not yet run" replaced: the exit target was tested on 21 Oct 2026 (Momentum only) and is live; the verdict and range as an entry rule are still untested. |

## Step 5 — records and small shipments

- **P5:** 23 merged records brought up to date with their merge commits
  (#234-#238): 21 to `MERGED_RUNTIME_PENDING`, VIX-001 to
  `MERGED_SWITCH_DEFAULT_OFF_TEST_NOT_SUPPORTED`, NEW-04 to
  `PARTIAL_MERGED_RUNTIME_PENDING` (time cap done, rebuild reorder not); "Not merged, not deployed" sentences replaced; dated notes on
  six older release records and in GOALS.md / EXECUTION_PLAN.md (their
  leftover "deployment hold" sentences too); two incidents; dated notes on
  XR-031, OPS-07, ALLOC-001, XR-057, XR-068 and OWN-KELLY-01. The ten original
  audit records keep their audit label in `updated_state`; NEW-04's time cap
  is recorded as done and its rebuild reorder as not done. INTRA-002 was
  checked and needs no change. OPS-01 now reads decided (OPS-01B) and VAL-17's
  next step reads "decide (a) or (b)". No record is called deployed: build
  af09504, which contains all five merges, was seen serving at 11:09 IST on
  1 Dec (the `intraday_buying` field exists only in that build), but no
  commit id was read and no repair's own live behaviour is recorded yet.
- **P9:** five new records — NEW-25 (scan fetch has no time limit), NEW-26
  (14:30 rotation has no catch-up), OPS-01B (per-job memory logging, your
  27 Nov choice), ALLOC-002 (Momentum scanned first, no floor per segment —
  watch item, the floor was declined), NEW-27 (below-minimum refusals not on
  the Risk page). Nothing is built for them.
- **P13 / OPS-10:** `/healthz` prints `build_commit` (Render's
  `RENDER_GIT_COMMIT` when it reads as a commit id, else null), in its own
  guard on the probe path. A commit id only names which version is running;
  process restarts are already visible on the same page.
- **P2:** `research/val17_split_basis_2026-11-30/` committed (in this pull
  request: only one branch can be pushed from this session, so it could not
  open as its own). The two scripts that need the internet now refuse to
  connect to the app's database and say they use the default temporary
  folder; the README states which steps need the internet, why two tables
  show different bases for one name, and the owner's 30 Nov words on TECHM.
  `measure.py` reproduces `affected.json` byte for byte offline. VAL-17's
  record points at the folder.

## Not done

- Step 3 (the 2027 Intraday holiday calendar) was removed on the owner's word.
- Same-class wording outside these rows, left alone: /strategy's day-worded
  Intraday text, the Engine page's Ocean ACTIVE/DORMANT badge and the
  correction text "Everest off" while the brake is off, /lens "½-Kelly".
- Nothing here is deployment proof.

## Update 1 Dec 2026 - live

Merged as #239 (squash `adfb1bee6c57a9e79381c6e241b3feec2fb11ed0`) on the owner's "go" at 15:58 IST, all twelve
CI checks green, rotation idle. At 16:00 IST /healthz answered with
`build_commit` = `adfb1bee6c57a9e79381c6e241b3feec2fb11ed0` (OPS-10's own field is the proof) and
`intraday_buying` still false. DISP-002 and XR-053 change screens behind the
owner login, so their text is not yet seen live from a session.
