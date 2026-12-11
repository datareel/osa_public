# sip_features

The recorded fixtures of run_osa_sip_features_tests.sh: the inputs of each ported SIP feature and the development (osa_public Python) outputs on them, which the C++ outputs must match byte for byte.

| | |
|---|---|
| Status | test fixtures |
| Used by | automate/tests/run_osa_sip_features_tests.sh |

## Files

| File | What it is for |
|---|---|
| dev_parity.py | the development side of the opt-in live parity mode (OSA_PARITY_DEV): runs osa_public's Python on these fixtures (screens, replay, scan, feed, confidence); development tooling, nothing in production imports it |

## Directories

| Directory | What it is for |
|---|---|
| screens/ | the free candidate sources (osa_fetch screens --source nasdaq / yahoo / seed) |
| nextday_replay/ | osa_sip_nextday replay --write-odds |
| nextday_early_close/ | osa_sip_nextday scan on a 13:00 early close and on a normal day |
| confidence/ | osa_sip_validate --confidence |
| finviz_feed/ | the Finviz hot picks feed and check (osa_sip_driver --finviz-picks-run) |
