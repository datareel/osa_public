# osa_hold

The TAM / FAM hold plan engine, the OSA TAM swing trades and the OSA FAM long holds in C++: the C++ production versions of osa_public's
python/osa_hold (plans, data, market days, pages, profiles, the run) and python/osa_tam/osa_tam/swing.py (the Python
stays the development version and the reference): the full run (the stock pool, every stock scored, the top 10
plans, every watch list, the pages), the watch-lists-only run and the follow run (every hour of the session). The
detailed per-stock reports come next. FAM (python/osa_fam/osa_fam/longhold.py): the full, watch-lists-only and follow
runs; its company fundamentals (the cache misses, fam_fund.h), trend lines and company report pages are C++ too. The
raw Yahoo reads go through python/osa_yahoo/ticker_serve.py (yfinance; yahoo_serve.h).

| | |
|---|---|
| Status | production code: the TAM full run (cron 20:30 and 03:00) and follow run (cron :35 10-15 and 16:10, 13:10 on early-close days) |
| Language | C++17 |
| Builds | `osa_tam_swing`, `osa_fam_hold` -> cpp/bin |
| Runs from | automate/run_osa_tam_model.sh, automate/run_osa_fam_model.sh (full and --follow) |
| Reads | var/stock_market_data screener tables, all_stocks/summary_reports/all_stocks_summary.csv (next earnings), screeners/tam/reports (tam_plans.json, tam_summary.json), var/internal/screeners/tam/reports/tam_rows.json, profiles/<user>/watchlists and their plan books, news/hot/hot_list.json, the news database (db/news), Yahoo daily / hourly bars through python/osa_yahoo (hold_history) |
| Writes | screeners/tam (css/osa_hold.css, reports: plan book, top 10 page / public copy / CSV / summary, archive copies), profiles/<user>/reports/tam (each watch list's page, CSV, plan book, watchlists.json), var/internal twins of the CSVs, logs/osa_tam_swing_run_<stamp>.log |
| Development version | osa_public python/osa_hold, python/osa_tam/osa_tam/swing.py |

## Files

| File | What it is for |
|---|---|
| gen_hold_text.py | writes hold_text.h from osa_public's python/osa_hold htmlkit and static/osa_hold.css |
| hold_text.h | generated: the table script, the icon, the disclaimer, the site names, the stylesheet |
| hold_time.h | US Eastern times in pandas' ISO form, NYSE trading days, closes (market_days.py) |
| hold_fmt.h | Python forms: JSON, number formats, html.escape, the atomic writes and the public text check (storage.py) |
| hold_html.h | htmlkit.py: formats, badges, breadcrumbs, the fragment, the stand-alone page, the sortable table |
| hold_params.h | a core's live params (var/osa_hold/MODEL/CORE/params.json over the built-in values, read every run) |
| hold_macro.h | the macro events for the TAM / FAM hold side (osa_public osa_macro/hold.py): entry / hold advice, the score tilt, the macro line, read from proc/macro/events.json; called by hold_run.h (scoring; the macro line on the cards, in a last Macro column of the levels CSV files and in the summary) and osa_trader/hold_trader.h (the entry and hold stages) only when the hold settings' "macro" block is enabled (off by default) |
| hold_plans.h | plans.py: creation, hourly tracking, warnings, time limits, what to do now, the plan book |
| hold_model.h | the model interface (run.py HoldModel) and the daily bars |
| params_fam.example.json | the FAM params with their built-in values (generated from fam_model.h) |
| params_tam.example.json | the TAM params with their built-in values (generated from tam_model.h) |
| hold_report.h | report.py and public.py: the top 10 page, the watch list pages, the open website's copy |
| hold_frames.h | the CSV files as pandas writes them (levels_frame, the public frame and its internal twin) |
| hold_run.h | run.py / data.py / profiles.py: the bars, the watch lists, the full, watch-lists-only and follow runs |
| hold_universe.h | universe.py: the stock pool from the first source that answers: the saved screener tables (pandas' float parser), the Finviz Elite export, the Nasdaq screener, the seed list (`--pool-source auto\|tables\|elite\|nasdaq\|seed`) |
| hold_pool_sources.h | the pool's two network sources (universe.elite_tables, nasdaq_table) as hold_universe.h hooks; OSA_HOLD_POOL_REPLAY / OSA_HOLD_POOL_RECORD replay and record their raw answers |
| hold_cli.h | the argparse checks the TAM / FAM programs share: int / float values, the --log-level and --pool-source choices, the version text |
| seed_pool.txt | the seed stock pool (copied from osa_public python/osa_hold/osa_hold/seed_pool.txt) |
| tam_model.h | swing.py: the TAM analysis, plan levels and sell warnings |
| fam_model.h | longhold.py: the FAM analysis (weekly bars, fundamentals, trend), plan levels and sell warnings |
| fam_fund.h | pipeline.company_fundamentals: the Finviz Elite tables joined by ticker, the Yahoo profile, the FAM score, the toxic asset checks (split history, Altman Z'', the Nasdaq split calendar), the cache entry. OSA_FAM_RECORD / OSA_FAM_REPLAY and OSA_FAM_SOURCES_RECORD / _REPLAY record and replay the reads. |
| yahoo_serve.h | the per-ticker Yahoo reads through python/osa_yahoo/ticker_serve.py (one child a run, one throttle), shared with osa_tam_report |
| osa_fam_hold.cpp | the FAM program: the command line, the fundamentals reader, the company reports; `--fetch-funds-only TICKER ...` (test hook); the fundamentals options `--min-coverage X`, `--include-etfs`, `--no-split-calendar` (osa_fam_analyzer.py's) |
| osa_tam_swing.cpp | the program: the command line, Yahoo or canned bars, the run lock, the run log |

## Directories

| Directory | What it is for |
|---|---|
| tests/ | yahoo_serve_test (the reader children), hold_pool_test (one stock pool as JSON), hold_manager_holiday_test (the manager's run days) |

## Notes

The ports of 11/20 (osa_public's Python, automate/tests/run_osa_hold_features_tests.sh): the stock pool's Finviz Elite
export (overview + ownership, average volume over 500K, price over 5; FINVIZ_AUTH_TOKEN from the environment only) and
Nasdaq screener sources with the auto chain tables -> elite -> nasdaq -> seed; `--pool-source` refuses anything else
(exit 64); `--version`, the `--log-level` choices, a negative `--request-delay` (exit 64) and bad numbers (exit 64, not a
crash) as cli.py; the public text check (hold_fmt.h public_text) logs a WARNING for a banned word left in a public file
and fails the write with OSA_PUBLIC_STRICT=1; the FAM split history dates 'YYYY-MM-DD' count again (fam_fund.h to_day
dropped them, so Reverse_Splits_3Y missed the older reverse splits). Parity with the Python on the same recorded answers:
the pool (elite, nasdaq, auto; both rankings) row for row, the FAM cache entries of the option cases, the public check's
messages, the exit codes.

Dev cores (automate/osa_hold_core.sh): a dev core's root is $OSA_DATA/cores/hold/MODEL/CORE (its own plan books, pages and
logs; the screener tables, news, fundamentals cache, all_stocks and watch lists linked read only to main's), its params
$OSA_DATA/var/osa_hold/MODEL/CORE/params.json. The main core's run keeps the bars it fetched
(var/osa_hold/MODEL/bars_latest.json, --record-bars); a dev core of the same slot reads them (--bars-file
--bars-fallback: Yahoo only for the symbols they lack), never uploads and runs no detailed reports. The manager
(osa_hold_manager) runs every core of its cores list, main first. SIP keeps first say over the shared databases and
traders (11/18): a dev core only reads them.

Core params (11/18, the models with cores): $OSA_DATA/var/osa_hold/tam (or fam)/main/params.json holds the settings
and rule numbers of the production core (params_*.example.json: every name with its built-in value); a run reads it at
its start (the run log names the file, or says why it was refused: then the built-in values). The command line's
--top / --pool / --min-score / --keep-runs go over it. Parity with every value built in: unchanged (11/18, all four runs).


FAM parity 11/18 (fam_cmp.py, recorded bars, fundamentals from the cache): follow 9,136 of 9,136 files, full run 9,522 of
9,522 (the company pages included) byte for byte.


Parity 11/18: the full run at 20:30 against Python's Runner.run with 202 recorded symbols, 648 of 648 written files byte for
byte (new plans, the candidates CSV, the rows file, the archive pruning). Follow run: on copies of the live data with recorded Yahoo bars: the C++ follow run against Python's Runner.follow_run,
645 of 645 written files byte for byte, also with forced stops, sell points, expiries, time stops and a news sell at
14:35, 16:10 and the next morning. `--now ISO` and `--bars-file FILE` are the test hooks.
