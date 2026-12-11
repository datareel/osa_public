# screens

osa_fetch screens without Finviz Elite: the recorded answers (OSA_FETCH_HTTP_REPLAY) and the development universe.build_universe output for each source.

| | |
|---|---|
| Status | test fixtures |
| Used by | automate/tests/run_osa_sip_features_tests.sh |

## Files

| File | What it is for |
|---|---|
| 756e58d09d4518af.body | a recorded HTTP answer (the Nasdaq screener; the name is the FNV hash of the URL) |
| expected_universe_nasdaq.csv | the development universe of --source nasdaq |
| expected_universe_seed.csv | the development universe of --source seed |
| expected_universe_yahoo.csv | the development universe of --source yahoo |
| settings_nasdaq.json | the settings record of the run (dataclasses.asdict(Settings(source=...)) minus the token) |
| settings_seed.json | the settings record of the run (source seed) |
| settings_yahoo.json | the settings record of the run (source yahoo) |
| sip_seed.txt | the seed watch list (comments, commas, a bad ticker, a duplicate) |
| yahoo_screen_day_gainers.json | a Yahoo screen answer (synthetic quotes) |
| yahoo_screen_day_losers.json | a Yahoo screen answer (synthetic quotes) |
| yahoo_screen_most_actives.json | a Yahoo screen answer (synthetic quotes) |
