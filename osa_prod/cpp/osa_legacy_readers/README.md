# osa_legacy_readers

The legacy screeners' readers in C++: osa_public's cpp/read_finviz_stocks_list, read_sar_macd_data and
read_trend_forecast with their support library (the same sources). Their Python twins are osa_public
python/legacy_readers (the development versions, byte for byte the same output); automate/tests/
run_osa_legacy_screeners_tests.sh checks these programs against the Python's recorded answers.

| | |
|---|---|
| Status | production (the legacy screeners) |
| Language | C++ (DataReel 7.5 for the support library) |
| Builds | `read_finviz_stocks_list`, `read_sar_macd_data`, `read_trend_forecast` -> cpp/bin |
| Runs from | automate/top10_screener.sh and highrisk_screener.sh (read_finviz_stocks_list); by hand (the other two) |
| Development version | osa_public python/legacy_readers (the C++ copies there are cpp/read_*) |

## Directories

| Directory | What it is for |
|---|---|
| common/ | the support library osa_legacy_common: logging, data structures, string and file utilities |
| read_finviz_stocks_list/ | the Finviz table reader (cpp/bin/read_finviz_stocks_list): top 10 lists, filters, sorts, CSV / HTML |
| read_sar_macd_data/ | the SAR and MACD report reader (cpp/bin/read_sar_macd_data) |
| read_trend_forecast/ | the squeeze trend forecast summary reader and HTML report (cpp/bin/read_trend_forecast) |
