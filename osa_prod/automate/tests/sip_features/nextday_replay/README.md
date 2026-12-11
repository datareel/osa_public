# nextday_replay

osa_sip_nextday replay on recorded inputs (--inputs): 300 daily bars of 9 symbols (yfinance, 2026-11-20) and the development replay's table and odds.json.

| | |
|---|---|
| Status | test fixtures |
| Used by | automate/tests/run_osa_sip_features_tests.sh |

## Files

| File | What it is for |
|---|---|
| bars_2y_1d.jsonl | the recorded daily bars (osa_fetch bars lines) |
| expected_odds.json | the development replay --write-odds odds.json |
| expected_table.txt | the development replay's hit rate table |
| meta.json | the recorded run's meta (time, phase, keys) |
