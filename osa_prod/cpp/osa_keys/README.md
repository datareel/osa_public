# osa_keys

OSA's encrypted key store (a port of OOA's keys, 12/10/2026) and the brokers' session tokens in it: Webull's 2FA
token and the Schwab / TradeStation OAuth tokens are keys, so they are encrypted at rest (owner 12/10/2026). The
trader keeps them only here and in memory; a plain token file is refused and named for the one-time migration
(automate/osa_webull_2fa_migrate.sh). Live broker keys are read through `live_key()` (the same setup as OCA and
OOA: no source switch, no owner's record; the gates are the store, the primary node and the live switch). See [docs/keys.md](../../docs/keys.md).

| | |
|---|---|
| Status | being built (branch release-gate-20261210-keys) |
| Language | C++ |
| Builds | `osa_keys` (static library, linked into osa_trader, osa_broker_login and their tests), `osa_keystore` -> cpp/bin/osa_keystore, `osa_keys_test` |
| Runs from | the trader and osa_broker_login (library); osa_keystore by hand and from automate/osa_webull_2fa_migrate.sh |
| Reads | ~/.config/osa/keys/osa_keys.ehd ($OSA_KEYS_DB) |
| Writes | ~/.config/osa/keys/osa_keys.ehd; /dev/shm/osa-<uid>/ (the private memory folder, 0700: lock files only) |
| Databases | EPDB (epdb_auth_tool): one record per key or token, field notes for a session token |
| Development version | osa_public python/osa_sip/osa_sip/keys (`python3 -m osa_sip.keys`) |

## Files

| File | What it is for |
|---|---|
| key_source.h | where every key comes from (`secret(NAME)`: the environment first, else the store), `live_key()` for the broker code (the environment, then the store), the session token calls (`session_token_get` / `_put` / `_remove`, records `<api>/<mode>/<kind>`) |
| key_source.cpp | the store opened once a process: OSA_KEYS_DB_PASSWORD (read once, then dropped from the environment), OSA_KEYS_KEY_FILE / _RSA / _SMARTCARD (OSA_KEYS_PASSWORD_FILE and --password-file are refused: no password file), the saved KMS settings, or the password at a terminal |
| keystore.h | the EPDB database through `epdb_auth_tool`: open, list, get, set, remove |
| keystore.cpp | its implementation: every secret on the tool's standard input only (--password-fd=0, --record-fd=0), never an argv |
| unlock.h | the database password from AWS KMS, Google Cloud KMS, Azure Key Vault, HashiCorp Vault or a command |
| unlock.cpp | its implementation through their own CLIs, base64, the settings file |
| sysutil.h | the POSIX layer: run a program with no shell, private folders and files, the tmpfs memory folder (`runtime_dir`), `wipe_file` |
| sysutil.cpp | its implementation |
| keys_cmd.h | `osa_keystore`: the command's entry point |
| keys_cmd.cpp | `osa_keystore` path / init / list / set / get / rm / source / kms / smartcard / token (status, import, verify, rm; values never printed) |

## Directories

| Directory | What it is for |
|---|---|
| tests/ | osa_keys_test (scratch EPDB databases) and the osa_keystore command end to end with made-up cloud CLIs (it has its own README.md) |

## Build and test

    nice -n 19 cmake --build cpp/build -j4 --target osa_keys_test osa_keystore
    automate/tests/run_osa_keys_tests.sh

## Notes

Live keys (12/10/2026): no source switch (`TRADE_KEYS_ACCEPTED` and `_ok_trade_keys_accepted` are retired) and no
owner's exception record. A live key is loaded only on the primary node while that broker's live switch is `view` or
`on` (automate/osa_keys.sh, docs/safeguards.md). An AI agent never reads a key value.
