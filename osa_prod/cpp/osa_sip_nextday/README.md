# osa_sip_nextday

The next-day runner scan (watch only): scan after the close and at 20:00, review at 20:10, and the replay of the rules on past days (replay --write-odds: the R1 / R5 / R6 odds the list shows). Early closes move the regular session's end, the after hours and the default phase with the close (market_calendar.h).

| | |
|---|---|
| Status | production |
| Language | C++ |
| Builds | `osa_sip_nextday` -> cpp/bin/osa_sip_nextday |
| Runs from | automate/osa_sip_nextday_scan.sh (cron) |
| Reads | Alpaca stock + OPRA bars, var/osa_sip_run_cpp/premium_effective.json |
| Writes | screeners/sip/nextday |
| Development version | osa_public python/osa_sip/osa_sip/nextday_scan.py |

## Files

| File | What it is for |
|---|---|
| nextday_py.h | the Python / numpy / pandas number rules the next-day |
| osa_sip_nextday.cpp | osa_sip_nextday: the C++ twin of the next-day runner scan |

## Build and test

    cmake --build cpp/build -j4 --target osa_sip_nextday

Parity: automate/tests/run_osa_sip_features_tests.sh (the replay and the scan on recorded inputs, byte for byte against the development Python; OSA_PARITY_DEV runs it live).
