# osa_premium_list

The SIP premium list, nightly: the seeds + the allowlist + the newest run's universe stocks that pass the premium numbers, checked on their daily bars.

| | |
|---|---|
| Status | production |
| Language | C++ |
| Builds | `osa_premium_list` -> cpp/bin/osa_premium_list |
| Runs from | automate/osa_sip_premium_list.sh (cron 20:35) |
| Reads | osa_premium_inputs output, var/stock_market_data (profile table) |
| Writes | var/osa_sip_run_cpp/premium_effective.json |
| Development version | osa_public python/osa_sip/osa_sip/premium_policy.py |

## Files

| File | What it is for |
|---|---|
| osa_premium_list.cpp | osa_premium_list: the SIP premium list in C++, the production twin of |

## Build and test

    cmake --build cpp/build -j4 --target osa_premium_list

Parity is tested in osa_public (the development side) before a change comes here.
