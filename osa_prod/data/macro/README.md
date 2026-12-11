# data/macro

The macro events calendar the C++ macro code reads until a data root has its own copy (cpp/osa_macro/macro.h
template_path; `automate/osa_macro.sh install --yes` copies it to `$OSA_DATA/etc/macro_calendar.json`).

| | |
|---|---|
| Status | production reference data (nothing reads it while every macro rule is off) |
| Development version | osa_public python/osa_macro/osa_macro/data/macro_calendar.json (the same file, byte for byte: run_osa_macro_tests.sh checks it with OSA_PARITY_DEV) |

## Files

| File | What it is for |
|---|---|
| macro_calendar.json | the scheduled US macro events with US Eastern times: CPI, FOMC + press conference (enabled), PPI, NFP, FOMC minutes, PCE (off); BLS and Federal Reserve schedules fetched 2026-11-10 (CPI / PPI / jobs Oct 2026 - Nov 2027, FOMC 2025-2027) |
