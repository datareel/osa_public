# automate/tests/china_timing

The recorded Python replay summaries of `automate/tests/run_osa_china_timing_tests.sh`: osa_public's trader
(`python -m osa_sip.validate_cpp replay`, through `run_osa_trader_core_replay.sh china_timing DAY`) for the
china_timing core in dry_run. The C++ replay of the same day on the same frozen inputs must equal them.

## Files

| File | What it is for |
|---|---|
| 2026-11-11.py.json | the core's own lists of its last run day; no 1 minute bars left in the cache: two "no 1 minute bars" refusals |
| 2026-11-19.py.json | the candles core's lists of 11/19 under the china_timing settings: one China timing trade (GMM), the VWAP and grid refusals |
| README.md | this file |
