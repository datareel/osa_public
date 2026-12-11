# automate/tests/macro/expected

The recorded development (Python) answers run_osa_macro_tests.sh compares the C++ against offline. Recorded with
`OSA_PARITY_DEV=<osa_public> automate/tests/run_osa_macro_tests.sh --record`.

| | |
|---|---|
| Status | production test fixtures |
| Development version | osa_public branch parity-macro (python/osa_macro, broker/macro_gate.py) |

## Files

| File | What it is for |
|---|---|
| parity.jsonl | dev_macro.py's answer to every case of cases.json (one line each) |
| cli.txt | dev_cli.py's output of the CLI steps on a scratch data root (stdout and exit code of each, then readings.json, events.json, the installed calendar's hash and etc/) |
