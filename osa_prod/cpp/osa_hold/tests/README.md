# cpp/osa_hold/tests

Small C++ test programs of the TAM / FAM hold code, run by the automate/tests suites (no network, scratch folders).

| | |
|---|---|
| Status | production tests |
| Language | C++17 |
| Builds | `yahoo_serve_test`, `hold_pool_test`, `hold_manager_holiday_test`, `hold_run_cache_test`, `hold_manager_slots_test`, `hold_manager_sim_test` -> cpp/bin |
| Runs from | automate/tests/run_yahoo_serve_tests.sh, automate/tests/run_osa_hold_features_tests.sh |

## Files

| File | What it is for |
|---|---|
| yahoo_serve_test.cpp | hold::YahooServe against fake reader children (the backup chain, hung / dead children, the data feeds switch) |
| hold_pool_test.cpp | one TAM / FAM stock pool (stock_pool with the Finviz Elite export and Nasdaq screener sources) as JSON, on recorded answers (OSA_HOLD_POOL_REPLAY) |
| hold_manager_holiday_test.cpp | osam::hold::Manager::due on fixed days: the NYSE holidays by rule and the SIP manager's holidays list are not run days |
| hold_run_cache_test.cpp | hold::HoldData keeps each symbol's own hourly start (a symbol fetched from a later day is fetched again for an earlier one), for the parity with osa_hold data.py (run_osa_hold_features_tests.sh cache) |
| hold_manager_sim_test.cpp | the hold manager on a script of ticks with a fake clock and fake children (yield windows, SIP's run lock, the light jobs, uploads, the agent after a run), for the parity with manager.py |
| hold_manager_slots_test.cpp | the hold manager's day slots with the hold trader off and on, its config checks and keys, for the parity with manager.py (run_osa_hold_trader_tests.sh) |

NOTICE: Rules based estimate from public market data. It is not financial advice.
