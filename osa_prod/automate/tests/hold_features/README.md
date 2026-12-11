# automate/tests/hold_features

The recorded fixtures of run_osa_hold_features_tests.sh: the inputs (synthetic bars and answers, no market data from a
vendor) and the expected outputs of the TAM / FAM features ported from osa_public's Python on 11/20. Every expected
output was compared byte for byte with the Python on the same inputs before it was recorded here, so the suite needs
no development Python.

| | |
|---|---|
| Status | test data |
| Language | JSON lines, CSV, JSON, sha256 lists |
| Runs from | automate/tests/run_osa_hold_features_tests.sh |
| Reads | - |
| Writes | the sha256 lists and expect_*.json again with `run_osa_hold_features_tests.sh --record` (only after a parity run) |

## Directories

| Directory | What it is for |
|---|---|
| tam_replay/ | osa_tam_report analyze cases (intraday_1h, intraday_15m, weekly, daily_default, daily_tuned): CASE/SYMBOL.jsonl the replayed reads (OSA_TAM_REPLAY), CASE.args the options, CASE.sha256 every output file but the charts |
| wl_single/ | the single watch list mode: summary_reports/all_stocks_summary.csv, tickers.txt (a -f file), CASE.sha256 the pages |
| pool/ | the stock pool sources: elite_overview.csv and elite_ownership.csv (the raw export, every exchange), nasdaq.json (the screener's answer), expect_SOURCE_RANKING.json the pools |
| fam/ | osa_fam_hold --fetch-funds-only: TICKER.jsonl the replayed Yahoo reads (OSA_FAM_REPLAY), sources.json the Nasdaq split calendar (OSA_FAM_SOURCES_REPLAY), CASE.sha256 the cache entries without their epoch |

NOTICE: Rules based estimate from public market data. It is not financial advice.
