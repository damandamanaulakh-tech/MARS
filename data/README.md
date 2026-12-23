# data/ — committed datasets (survive session/container death)

| File | What | Source | Rows |
|---|---|---|---|
| `upstox_nse_equities.csv` | Full NSE cash-equity universe: EQ-series only (excludes BE/BZ trade-to-trade, SM/ST SME). Columns: `ticker` (yfinance `.NS`), `trading_symbol`, `name`, `isin`, `instrument_key` (Upstox), `mis_allowed` (1 = in Upstox NSE_MIS intraday list). | Upstox instrument master (NSE.json.gz + NSE_MIS.json.gz), auto-refreshed DAILY by the 08:50 job (repo copy = last committed snapshot; 2,428 rows at 2026-08-09) | ~2,400+ |
| `fii_dii_cash.csv` | Daily FII & DII net cash-market flows (₹ crore). Columns: `date`, `fii_cash_net`, `dii_cash_net`. Real data, coverage 2024-01 → 2025-03-29 (dii blank from 2024-12 — SEBI FII disclosure archive has no DII). Live feed 403s from cloud; staleness guard returns neutral past 45 days. | Hand-fed rows + scripts/build_fii_cash_from_disclosures.py | 265 |

Usage: `trading.universes.load_universe_from_csv("data/upstox_nse_equities.csv")`
loads a capped (default 200) scan universe from any slice of this master.
This file is a SOURCE catalogue — never scan the whole list at once on Render 512 MB.

## Chityy archive — GitHub Release `chityy-archive` (published 2026-07-27)

https://github.com/damandamanaulakh-tech/AM07/releases/tag/chityy-archive

Owner-uploaded archive (~1.5 GB total). Two storage areas, one important
difference for Claude sessions:

**A. Release ASSETS (74 files, 1.32 GB) — fetchable from sessions** via
`https://github.com/damandamanaulakh-tech/AM07/releases/download/chityy-archive/<name>`.
Monthly zips of TRANSACTION-LEVEL FII disclosure records (registrar format:
one row per FII trade — fund id, scrip, ISIN, date, rate, quantity, value,
buy/sell type). E.g. `2021_03.zip` -> `Mar_2021.csv`, 161k rows. This is the
raw material for per-stock FII behaviour research (the Chityy FII
sell-cluster family). Month coverage: 2009 (2), 2014 (4), 2017 (1),
2018 (11), 2019 (12), 2020 (12), 2021 (6), 2022 (7), 2023 (12),
2024 (Jan/Feb/Mar/Dec), 2025 (Jan/Feb/Mar). NOT a current feed — newest
month is Mar 2025; `data/fii_dii_cash.csv` staleness (F6) is unchanged.

**B. Release DESCRIPTION links (31 files) — browser-only** (they live on
`github.com/user-attachments/...`, which the session proxy blocks).
Chityy engine packs: volume/delivery/cash batch checks v0_1, UNIQUE_TRIGGER
_MINER v0_3, IFR_Expansion_Check v0_4, IFR_FII_Cash_Stack_Test v0_6 (x2),
PRE RISE_FALL_TRIGGER_LAYER CSV+CODE v0_2, MICRO_SPLIT_CSV_PACK v0_6,
fii_volume_derivatives_review v0_3, volume_derivatives_review v0_3,
FII DII Nifty.zip, FO Gold COmm.zip, BhavCopy_NSE_FO 2026-06-08, aqu.zip,
5 years for Stocks.zip, 15 stock 10 years trades.zip, Back Test Claude.zip,
nse_all_stock_data.csv, and 12 xlsx of NSE stock data (2011-2016 yearly,
NSE 2017/2018/2019/2020-24, January_Equity_2022, April 2023).
For a session to read any of these, the owner must re-attach that file in
the ASSETS box (edit release -> drag into "Attach binaries" -> Update).

### Rescued from the release into the repo (2026-07-27, second pass)
Owner re-attached 5 key zips as ASSETS (AM.07.Parameter.Files, aqu,
Back.Test.Claude, FII.DII.Nifty, FII). Rescued into version control:
- `research/chityy_archive/` — Chityy parameter registry (JSON+CSV;
  1,500 + 1,200 params committed — the "22k" figure from old notes counted
  spreadsheet cells, not parameters), signal correlation/forward-return studies, top combo & pre-fall
  triggers, Q1 FII 20d stats, industry coverage, n200 live report,
  early-warning + data-format docs, and `master_30000_stock_list.csv`
  (the file docs/archive/KEEP_DELETE.md marked absorbed but never landed).
- `data/chityy/master_extended_chityy.csv` — REBUILT clean from
  `master_extended.xlsx` (31 rows x 59 cols); the old copy was corrupt
  (zero line breaks).
- `data/fii_dii_daily_2014_2023.csv` — daily FII/DII net + Nifty close,
  2014-01 -> 2023-07 (2,339 rows), exported from the owner's historical
  study workbook. RESEARCH data — the live-regime feed (fii_dii_cash.csv,
  newest 2024-09) is still stale; F6 stays open for a current source.
NOT rescued (not in any asset): the `sourceborn_chityy` .py code — none of
the 5 asset zips contains code. Likely candidate holding it:
`PRE RISE_FALL_TRIGGER_LAYER_CSV_CODE_v0_2.zip` (description-link,
browser-only). Owner can asset-attach it if the code should be preserved.
`Back.Test.Claude.zip` = 191 tickers 2014->2026-07-17, same panel as
`data/history_upstox_export_2026-07-19.zip` — kept in the release only.

`india_10y_bond_yield.csv` — India 10-year government bond yield, daily,
2016-01-01 -> 2026-06-08 (2,550 rows, newest first, US date format
MM/DD/YYYY, from the owner's AM.07.Parameter.Files pack; committed verbatim
2026-07-27, owner: "BOND u can go"). Macro-research input (rate regime vs
equity momentum) — not wired into any live signal.

### Release update (2026-07-27 evening): 106 assets, code question CLOSED
Owner moved nearly all description-link files into ASSETS (79 -> 106) —
sessions can now fetch the batch-check packs, trigger miner, IFR packs,
NSE yearly xlsx (1991-2019), the big masked FII data-loads (Jan-2022,
Apr-2023) and more directly. PRE RISE_FALL_TRIGGER_LAYER_CSV_CODE_v0_2
contained NO .py files — the "code" is 8 CSV design maps (trigger params
T12W_*, score gates, clusters, pyramid insert map, paper running map,
reverse-backtest design, proof-gap ledger v0_2, data-extraction request),
now committed under `research/chityy_archive/trigger_layer_v0_2/`.
CONCLUSION: the sourceborn_chityy .py code was never saved in any upload;
the design maps are the surviving record. F6 note: still no CURRENT
FII/DII feed data in the release (newest remains Mar 2025 monthly /
Jul 2023 daily) — F6 stays open for a current source.

### Uploads batch 2026-08-09 (10 files, session review — full verdicts in docs/UPLOADS_REVIEW_2026-08-09.md)
- `data/fo_mwpl_2026-06.csv` — NSE Market-Wide Position Limits, June 2026,
  211 F&O symbols (symbol, MWPL contracts). REAL published limits,
  extracted from the owner's AM07_FO_OI_Signals_Report upload.
- `data/fo_oi_top_contracts_2026-06-08.csv` — top-25 stock-futures
  contracts by open interest for bhavcopy date 2026-06-08 (OI, change,
  volume, buildup/unwinding label). One-day slice, reference only.
- `research/chityy_archive/reverse_pattern_v0_4/` — the owner's Chityy
  Reverse Pattern Parameter Engine v0.4, all 14 sheets as CSV (1,200-param
  locked bank, 42 adopted params, 16-pattern reverse library, scoring
  rules, source-hash audit, P0 data gaps). Sample-data sheet verified
  against the committed Upstox panel (TCS/RELIANCE exact match).
- `research/external/ASHSTOCKS_Flaw_Register_2026-08-09.csv` — 15-flaw
  self-audit of the separate ASH-STOCKS build; kept because its F-003/
  F-005 flags settled two files in this same batch.
- REJECTED from the same batch: FPI category positions (synthetic —
  mechanically 30/20/10% of MWPL, confirmed by arithmetic); India-VIX
  history CSV (real but a subset of index_daily_15y.csv); three backtest
  workbooks recorded as narrative, not evidence (no ledgers/panels).

### Data fetch round 2026-08-09 (owner: "fix all 5 and commit the kit / Fetch the data as well")
Fetched THIS SESSION via the fixed kit (research/tools/fetch_kit/) — Upstox
historical candles proved PUBLIC (no token; verified live). Full detail:
docs/DATA_FETCH_2026-08-09.md.
- `data/nifty200_daily.csv` — Nifty 200 daily OHLC 2004-01-01 -> 2026-08-07
  (7,284 rows) — the honest benchmark series, offline at last.
- `data/index_daily_15y.csv` — EXTENDED 2026-06-05 -> 2026-08-07 (44 rows,
  all four indices; 80 overlap values byte-checked, 0 disagreements).
- `data/corporate_actions_2010_2026.csv` — NSE corporate actions 2010 ->
  2026-08, 34,792 rows (566 splits, 613 bonuses), 17 yearly API windows.
- `data/index_constituents/2026-08-09_*.csv` — N50/N200/N500 dated
  snapshots. The forward PIT record STARTS here; add a dated file per
  refresh, never overwrite.
- `data/fii_dii_net_recent.csv` — FII/DII net, last 30 sessions
  (2026-06-29 -> 2026-08-07), niftytrader API, cross-checked vs NSE
  snapshot. The 2025-04 -> 2026-06 history hole remains (monthly NSE
  reports, owner machine).
- `data/fundamentals_n200_2026-08-09.csv` — 11,377 statement datapoints,
  200/200 N200 symbols (annual ~4y + quarters), direct Yahoo timeseries
  (yfinance's wrapper returns empty here — REL FY23 revenue and TCS FY24
  profit verified vs published figures).
- `data/fo_participant_oi_2024_2026.csv` — participant-wise F&O open
  interest (Client/DII/FII/Pro/TOTAL x 14 contract columns), 641 trading
  days 2024-01-01 -> 2026-08-07, 3,205 rows. Fetched by the OWNER's Colab
  run 2026-08-09 (nsearchives blocks this cloud IP; Colab's got through).
  Verified: every file's participant totals sum to NSE's TOTAL row within
  +/-1 contract (the +/-1 on 288 days is NSE's own published arithmetic,
  left as-is); 2024-06-04 election-day FII index-futures net short matches
  the known record. This is the REAL version of the FPI-positions data an
  earlier upload had synthesized (flaw F-003). Unlocks FII-05/06 triggers.
- `data/fundamentals_yf_statements_2026-08-09.zip` — full yfinance
  statements (BS/IS/CF + quarterly IS), 200/200 N200 symbols, 801 files,
  from the same owner Colab run. Cross-checked vs
  fundamentals_n200_2026-08-09.csv (RELIANCE Q1-FY27 net income identical
  to the rupee via two independent fetch paths). Superset with full line
  items; the curated CSV remains the primary file.
- `data/delivery_daily_2019_2026.csv.gz` — daily delivery panel, EQ/BE/BZ
  series, **1,698 trading days 2019-06-27 -> 2026-08-07, 3,477,095 rows**
  (date, symbol, series, traded qty, delivered qty, delivery %). Built
  from the owner's Colab run (1,778 sec_bhavdata_full files, release
  asset `delivery-20260809T141445Z-1-001.zip` on `chityy-archive`), all
  files hash-verified against the run's own manifest (0 mismatches).
  Keyed by the date INSIDE each file, not the filename — that dropped 80
  holiday echoes AND recovered 5 Muhurat/special-Saturday sessions plus a
  stray real day (2019-06-27) the filename loop mislabeled. One file
  (08-Aug-2022) arrived as xlsx from NSE and was converted. BE/BZ rows
  carry NSE's own '-' for delivery (T2T = all delivery by definition);
  a handful of NSE's published DELIV_PER values differ slightly from
  their own qty ratio — kept verbatim, never repaired. Fills the S8 gap;
  feeds T12W_0060 and the L1.5 layer WHEN the owner orders wiring.
- FULL-UNIVERSE OHLCV (2,715 instruments + 5 indices, 2000 -> 2026-08-07,
  ~103MB gz): fetched, cleaned, auditor hard gates PASSED (0 invalid, 0
  dup) — intake report + quarantined rows committed under
  research/tools/fetch_kit/. The archive itself stays OUT of the git tree
  (Render clones the repo); delivered to the owner as a zip — attach to
  the `chityy-archive` release to make it session-fetchable forever.

## Asset re-check intake 2026-08-11 (owner: "re check on repo asset…
mostly u will get the data u needed" — they were right)
- `data/market_internals_1996_2024.csv` — 7,162 days of the owner's own
  market internals (breadth, dispersion, tails, bond yield, dbi, PX-01..12
  fire flags). SOLVED two mysteries: dbi = cross-sectional dispersion /
  |equal-weight return| (verified 6,808/7,162 rows exact; dbi_5d = 5d mean,
  7,158/7,158) → PX-01/05 now compute. And their thresholds.csv shows
  tail_down3_5d p90 = 0.212987 → the "static 0.213" damage threshold IS
  the rolling q90, frozen over 1996-2024. Both variants = one rule.
- `data/fii_dii_cash_history_2007_2022.csv` — 3,770 daily FII+DII rows
  with gross legs (net==buy−sell on 3,770/3,770). Overlap vs the older
  fii_dii_daily_2014_2023.csv agrees on ~73% of days exactly and diverges
  on ~27% uniformly across years — the new file is the better-provenanced
  record (named NSE source, internally consistent); old file kept, treat
  the new one as primary for pre-2024 research.
- `data/fo_participant_oi_2013_2023.csv` — PWOI long-format 97,635 rows
  2013→2023: extends the participant-OI record 11 years behind the
  2024-2026 panel (different column layout — long vs wide; note before
  merging).
- `data/fii_derivatives_stats_current_clean.csv`,
  `data/fo_options_pcr_oi_by_symbol_2026_06_03.csv`,
  `data/fpi_monthly_net_investments_parsed.csv` — single-day/monthly
  F&O + FPI records from the assets.
- `research/chityy_archive/trigger_pre_1_2_week_engine.py` — the original
  Chityy trigger engine code, RECOVERED (the 2026-07-27 note "the
  sourceborn_chityy .py was never saved anywhere" was WRONG — it sat in
  the release assets as trigger_pre_1_2_week_engine.py).
- `research/chityy_archive/prior_calibration/` — the owner's own earlier
  calibration outputs (thresholds, top pre-fall/combo triggers, event fire
  matrix, parameter manifest, definer table). Their top pre-fall result
  (tail_down3_5d>0.213 → lift 1.91) independently agrees with our
  BT01-BT08 danger-side verdict.

## Colab v2 + release intake 2026-08-13 (owner: "colab data is also there on
## drive fetch that too" / "zip is uploaded on release, fetch it")
Every file below was verified against the Colab run's own MANIFEST_v2.csv
(byte size + sha256 prefix) before it was committed; nothing unverified was
kept.
- `data/fo_oi_daily_2024_2026.csv` — 110,054 rows, 518 trading days
  2024-07-08 -> 2026-08-11, 278 F&O symbols (futures + CE + PE open interest
  per symbol-day, summed across expiries when read). 0 all-zero rows, 0
  duplicate symbol-days; cross-checked against the committed 2026-06-08
  top-contracts snapshot. CONSUMED BY: triggers T12W_0100/0101 (OI short
  build, long unwinding) and register W-022 (PCR, OI basis).
- `data/block_deals_2019_2026.csv` (4,002 rows) and
  `data/bulk_deals_2019_2026.csv` (6,440 rows), 2019-01 -> 2026-08.
  **TRUNCATED AT SOURCE**: NSE returns at most 70 rows per month — all 92
  bulk months and 39 of 91 block months sit exactly at that cap. So an
  absent symbol is NOT evidence of "no deal", and the code says so:
  `external_panels` marks those windows capped and the deal triggers report
  DATA_NEEDED rather than a quiet False. A complete pull (paged) would light
  them up with no code change.
  Note on semantics, learned from the data: BLOCK deals report BOTH
  counterparties, so their buy and sell quantities cancel exactly — presence
  is meaningful, direction is not. Only BULK rows (per-client, >0.5% of
  shares) carry a direction.
- `data/shareholding/*.json` — 193 NSE shareholding-pattern records, 20
  quarters each (~5 years). These carry ONLY the promoter+group % and public
  %; the FII / DII / mutual-fund split and pledge % live in the XBRL file
  each record links to (`nsearchives`, which blocks this app's IP). So
  register H-01 (promoter %) and X-06 (free-float proxy) compute, while
  H-02..H-06 and X-07 stay DATA_NEEDED with a known free path (Colab).
  `data/shareholding/MANIFEST_v2.csv` is the verification anchor.
- `data/insider_pit.csv` — 54,150 SEBI PIT insider disclosures, 1,652
  symbols, 32 columns, disclosure dates 2023-01-02 -> 2026-05-02. 26 rows
  (0.05%) carry impossible transaction dates (1923, 3034) — NSE filing typos,
  left as-is so the file still matches its source hash; the loader ignores
  them. CONSUMED BY: register H-25. Fetched via a one-shot GitHub Actions job
  because a session cannot download this private repo's release assets
  directly (18MB, over the Drive transfer cap too).
- NOT in this intake: TRI (absent from the Colab manifest — niftyindices' WAF
  blocked Colab as well as us) and a current FII/DII daily feed.

## Research only: files no part of the app reads (row D36, 23 Dec 2026)

| File | What it is | Where the app gets this today |
|---|---|---|
| `fii_derivatives_stats_current_clean.csv` | two days (5 and 8 June 2026) of foreign investors' futures and options trades | NSE's daily file, stored each evening (Register) |
| `fo_mwpl_2026-06.csv` | June 2026 position limits | NSE's daily file (tags on Scan, Positions and the stock card) |
| `fo_oi_top_contracts_2026-06-08.csv` | the 25 largest contracts of one day | NSE's daily F&O file (open interest) |
| `fo_options_pcr_oi_by_symbol_2026_06_03.csv` | put/call open interest of one day | NSE's daily F&O file; Upstox's option chain |
| `fii_dii_net_recent.csv` | 30 days of net flows, summer 2026 | `fii_dii_cash.csv`, NSDL and NSE's daily figure |
| `fii_dii_daily_2014_2023.csv` | net flows with the Nifty close, 2014 to 2023 | nothing: research only |
| `fpi_monthly_net_investments_parsed.csv` | monthly foreign flows | nothing: research only |
| `india_broad_money.csv` | 62 yearly figures | nothing: too coarse for a daily app |

They are kept as the record behind committed studies. Do not wire one without checking its dates and units.
