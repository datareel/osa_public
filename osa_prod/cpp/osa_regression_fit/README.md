# osa_regression_fit

The SIP and SIP trader regression models' fits in C++: they read the learning store and the session scores and
write the live corrections (score / level / size / floor adjustments the SIP run and the trader apply) and the
reports. reg_py.h is also the Python behavior the trader port needs bit for bit (JSON with NaN, float repr, CPython's
Neumaier sum, round, format specs).

| | |
|---|---|
| Status | production |
| Language | C++ |
| Builds | `osa_regression_fit` -> cpp/bin/osa_regression_fit |
| Runs from | automate/osa_sip_regression.sh fit (each regression manager's fit) |
| Reads | var/osa_regression/<model> (the learning store), screeners/sip/validation, the trader ledgers |
| Writes | var/osa_regression/<model>/corrections.json, var/osa_regression_cpp/<model> (last fit, history), proc/admin/osa_regression |
| Development version | osa_public python/osa_sip/osa_sip/regression (the parity reference) |

## Files

| File | What it is for |
|---|---|
| osa_regression_fit.cpp | the fit program: --model sip / sip_trader, --live writes the live corrections and reports |
| reg_py.h | the Python behavior the fits and the trader depend on, bit for bit |
| reg_sip.h | the SIP model's fit (sip_model.py) |
| reg_store.h | the regression store reads (store.py) |
| reg_trader.h | the SIP trader model's fit (trader_model.py) |

## Build and test

    cmake --build cpp/build -j4 --target osa_regression_fit

Parity is tested in osa_public (tests/test_regression_cpp.py, regression/cpp_replay.py).
