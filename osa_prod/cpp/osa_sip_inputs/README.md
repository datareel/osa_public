# osa_sip_inputs

The SIP run's inputs gather: the run inputs folder osa_sip_run reads (select, hot list, news, Finviz profile table, corrections, bars). osa_sip_driver includes sip_inputs.h and gathers in process; the binary is the stand-alone version.

| | |
|---|---|
| Status | production |
| Language | C++ |
| Builds | `osa_sip_inputs` -> cpp/bin/osa_sip_inputs |
| Runs from | osa_sip_driver (in process) |
| Reads | news/, picks/, var/stock_market_data, var/osa_regression, var/osa_sip/cache/news_stack |
| Writes | the run inputs folder |
| Development version | osa_public cpp/osa_sip_inputs (the same files) |

## Files

| File | What it is for |
|---|---|
| feeds.h | the gather's pluggable profile feeds (the owner 2026-11-04: "keep |
| osa_sip_inputs.cpp | osa_sip_inputs: the SIP run's inputs gather in C++ (sip_inputs.h; |
| pickle_lite.h | read the plain-data pickles of the SIP disk cache |
| py_json.h | Python's json.dumps in C++, byte for byte, for the files |
| sip_inputs.h | the SIP run's inputs gather in C++ (osa_sip_inputs): |

## Build and test

    cmake --build cpp/build -j4 --target osa_sip_inputs

Parity is tested in osa_public (the development side) before a change comes here.
