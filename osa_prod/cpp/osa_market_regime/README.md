# osa_market_regime

The shared market regime (the S&P 500 drawdown state): the SIP run's record (for-run, moved to the live SPY price) and the nightly refresh.

| | |
|---|---|
| Status | production |
| Language | C++ |
| Builds | `osa_market_regime` -> cpp/bin/osa_market_regime |
| Runs from | osa_sip_driver (for-run), automate/osa_market_regime.sh (refresh, show) |
| Reads | var/market_regime, var/osa_sip/cache/bars1m |
| Writes | var/market_regime/regime.json (the driver writes the moved record) |
| Development version | osa_public python/osa_sip/osa_sip/market_regime.py |

## Files

| File | What it is for |
|---|---|
| osa_market_regime.cpp | osa_market_regime: the shared market regime in C++ (the S&P 500 drawdown state), the production twin of |

## Build and test

    cmake --build cpp/build -j4 --target osa_market_regime

    automate/tests/run_osa_market_regime_tests.sh      show, against recorded answers of market_regime.py show

`osa_market_regime show [--data DIR]` is market_regime.py show: the one line regime, then regime.json with today's
config (exit 1 without a regime file). Parity of the compute is tested in osa_public (the development side).
