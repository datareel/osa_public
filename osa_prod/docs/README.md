# docs

Documents for osa_prod that are not one directory's README.

| | |
|---|---|
| Status | being built |

## Directories

| Directory | What it is for |
|---|---|
| automation/ | how-to documents of the automate/ tools (it has its own README.md) |

## Files

| File | What it is for |
|---|---|
| BUILDING.md | building from source with the vendored DataReel 7.5.2: packages, CMake settings, the Python bridges, tests, why there is no RPM (source code only) |
| DEPLOYMENT_KEYS.md | a node's key setup: the secrets database groups, the key store, the 2FA token migration, what the backup node holds |
| ML_FILES.md | how every learned file (priors, regressions, confidence, forecast cones, pattern edges, learning databases) is built, scheduled, rebuilt and checked |
| SETUP.md | a new install: build, data folders, config files, production and development, keys, run |
| DEVELOPMENT_MODEL.md | the Python (osa_public, development) / C++ (osa_prod, production) split: why, the port and parity gates, cores and promotion, settings without restarts |
| README_FORMAT.md | the README.md format every osa_prod directory uses, and how `automate/readme_check.sh` checks it |
| osa_data_archive.md | automate/osa_data_archive.sh: every archive folder moved to osa_data_archive with a link left behind, the reviewed list, the mirror gate, rollback |
| keys.md | keys and session tokens: the secrets database, OSA's encrypted key store (the Webull 2FA token and the OAuth tokens at rest), the one-time migration, the live key rule (the live switch, the primary node), backup nodes |
| safeguards.md | the live switch (off by default, on with a typed confirm), the throttles, the kill switch and HALT button, trade-only keys, no telemetry, the disclaimer and the regulatory background |
