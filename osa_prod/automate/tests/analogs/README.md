# analogs

The recorded data and the recorded DEV outputs of `automate/tests/run_osa_analogs_tests.sh` (cpp/bin/osa_analogs
against osa_public's osa_analogs.py).

| | |
|---|---|
| Status | production tests |
| Reads | nothing outside this folder (the test copies root/ into its work folder) |

## Directories

| Directory | What it is for |
|---|---|
| root/ | a pattern root: candles/<day>/<SYM>_1m.csv.gz of 12 tickers on 2026-11-12 .. 2026-11-20 and candles/<day>.jsonl with only their regular-session candle records (2026-11-11 .. 2026-11-20), copied read only from the pattern database's candles; no keys |
| expected/ | the Python's answers, recorded with `run_osa_analogs_tests.sh --record`: rng.txt, build*.txt, corpus_<day>.txt.gz (osa_analogs dump of numpy's files), py_2026-11-12.npz (one numpy-written corpus file), query_*.txt, study1_* / study2_*, status.txt |
