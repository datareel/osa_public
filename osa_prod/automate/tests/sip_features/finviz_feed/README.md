# finviz_feed

The Finviz hot picks feed and check after a run: two recorded Finviz exports, a data folder as a run left it, and the development after_run outputs (feed and check on).

| | |
|---|---|
| Status | test fixtures |
| Used by | automate/tests/run_osa_sip_features_tests.sh |

## Files

| File | What it is for |
|---|---|
| meta.json | the recorded run's meta (time, phase, keys) |

## Directories

| Directory | What it is for |
|---|---|
| data/ | the data folder before the step (a driver run folder 20261118_101000 with its screens and hot list, the published lists' internal twins, picks/requests.jsonl with a manual pick, a manual remove and two feed picks); recorded data, not checked inside (.readme_skip) |
| expected/ | the development outputs: requests.jsonl, active.json, finviz_check_state.json, the day file and learning.jsonl |
| finviz/ | the recorded Finviz exports (v111 gainers and losers), read through OSA_FINVIZ_CHECK_REPLAY |
