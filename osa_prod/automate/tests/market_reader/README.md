# automate/tests/market_reader

The recorded answers and helpers of run_osa_market_reader_tests.sh (cpp/bin/osa_market_reader).

| | |
|---|---|
| Status | test data |
| Language | text (HTTP answers), Python (the live comparison report only) |
| Runs from | automate/tests/run_osa_market_reader_tests.sh |
| Reads | - |
| Writes | paid/ and free/ again with OSA_MARKET_READER_RECORD_FIXTURES=1 |

## Files

| File | What it is for |
|---|---|
| cases.txt | the reader cases: name, data feeds, exit code, argv (date tokens), the jq shape check |
| compare.py | the live comparison's report of one mode: reader against the yfinance child |

## Directories

| Directory | What it is for |
|---|---|
| paid/ | the paid feeds' recorded HTTP answers (Alpaca SIP / OPRA / contracts / corporate actions, Finviz Elite): `<hash>.txt` (status line + body), index.tsv (hash, URL without the auth parameter), dates.env (the recording's clock); no keys, no account data |
| free/ | the same for the free feeds (Alpaca IEX, the indicative options feed) |
