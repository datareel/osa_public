# osa_asset_names

The trader's ETF guard name cache, nightly: every active US equity / ETF name from Alpaca.

| | |
|---|---|
| Status | production |
| Language | C++ |
| Builds | `osa_asset_names` -> cpp/bin/osa_asset_names |
| Runs from | automate/osa_sip_asset_names.sh (cron 20:40) |
| Reads | Alpaca /v2/assets |
| Writes | var/osa_sip_run_cpp/asset_names.json |
| Development version | osa_public python/osa_sip/osa_sip/asset_names.py |

## Files

| File | What it is for |
|---|---|
| osa_asset_names.cpp | osa_asset_names: the trader's ETF guard name cache in C++, the |

## Build and test

    cmake --build cpp/build -j4 --target osa_asset_names

Parity is tested in osa_public (the development side) before a change comes here.
