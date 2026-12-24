# Research only: files no part of the app reads (row D36, 23 Dec 2026)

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
