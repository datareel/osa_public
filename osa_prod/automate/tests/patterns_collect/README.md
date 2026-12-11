# patterns_collect

The recorded day of `automate/tests/run_osa_patterns_collect_tests.sh` (cpp/bin/osa_patterns_collect against
osa_public's `osa_patterns.py collect`), its default: the same answer every day, no keys, no network.

| | |
|---|---|
| Status | production tests |
| Reads | nothing outside this folder (the test copies the lists and candles into its work folder) |

## Files

| File | What it is for |
|---|---|
| daily.json | daily bars of the made-up tickers ({symbol: [[YYYY-MM-DD, open, high, low, close, volume], ...]}), read by both sides through OSA_PATTERN_DAILY_FILE in place of Alpaca / Yahoo; SYNI has none (the no-daily path) |
| catalog.jsonl | the pattern catalog (catalog.jsonl of the pattern database, the definitions only) |
| make_fixture.py | remakes this folder from ~/osa_data (read only): made-up tickers SYNC..SYNJ with the shapes of real 2026-11-20 candles and daily bars, every price and volume times a made-up factor, 7 made-up daily sessions after the recorded ones |

## Directories

| Directory | What it is for |
|---|---|
| lists/ | four archived SIP files of 2026-11-20 cut to Ticker, Session_Day, Source, Change: the pre, regular and post day trade lists and a candidates scan (a gainer, a non gainer and a row of another day, both left out) |
| candles/ | candles/2026-11-20/<SYM>_1m.csv.gz, the cached 1 minute candles of the 8 made-up tickers (no minute download) |
