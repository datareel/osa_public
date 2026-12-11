# tests

The tests of OSA's encrypted key store (cpp/osa_keys), ported from OOA's. Every database is a scratch one with
made-up values; the person's own database is never opened.

| | |
|---|---|
| Status | being built |
| Language | C++ and bash |
| Builds | `osa_keys_test` -> cpp/bin/osa_keys_test |
| Runs from | automate/tests/run_osa_keys_tests.sh |

## Files

| File | What it is for |
|---|---|
| test_keys.cpp | osa_keys_test: the store, key sources, live key refusal, session tokens, the memory folder |
| test_main.h | the small test runner osa_keys_test uses |
| test_keys_cli.sh | osa_keystore (or the Python twin) end to end: init, set / get / rm, source, kms, smart card wiring, token import / verify / status / rm |

## Directories

| Directory | What it is for |
|---|---|
| fakes/ | made-up aws / gcloud / az / vault / password command CLIs and a fake epdb_auth_tool (no network, no account) |
