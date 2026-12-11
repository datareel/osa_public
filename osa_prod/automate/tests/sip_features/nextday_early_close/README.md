# nextday_early_close

osa_sip_nextday scan of 2026-11-18 as a 13:00 early close: synthetic 5 minute bars (flat to 13:00, 6 % up after), the daily bars come from ../nextday_replay; the normal day's development output.

| | |
|---|---|
| Status | test fixtures |
| Used by | automate/tests/run_osa_sip_features_tests.sh |

## Files

| File | What it is for |
|---|---|
| bars_5m.jsonl | the synthetic 5 minute bars of 2026-11-18 |
| expected_normal_watchlist.csv | the development scan's nextday_watchlist.csv (normal day) |
| meta.json | the recorded run's meta (time, phase, keys) |
| opra.json | no option chains |
| premium_effective.json | the premium list the scan reads |
