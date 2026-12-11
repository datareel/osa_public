# osa_cores: the SIP core registry in C++

`cores.h` is the production twin of osa_public's `python/osa_sip/osa_sip/cores/registry.py` (the Python file stays
the development version). `cpp/bin/osa_core` (wrapper `automate/osa_core.sh`) is its command line.

Every core in osa_prod runs on the C++ managers and trader. A core that is not the registry's production core is a
production candidate (the owner 2026-11-18). The files still say role `dev`, the word the Python side and the website read.

## Files

| File | What it is for |
|---|---|
| core_presets.json | the trade settings presets init / preset lay over a candidate. PRIVATE (personal 12/09): OSA's real presets, never published; osa_public's Python registry reads them through `OSA_CORE_PRESETS` |
| core_presets.public.json | the generic example presets (same names and keys, neutral values) the public copy gets in place of core_presets.json (osa_public automate/osa_prod_staging_sync.sh) |
| cores.h | the registry, manifests, resolve / activate, core env, broker scrub, live / paper / own-account gates |
| osa_core.cpp | osa_core: the command line (automate/osa_core.sh) |
| promote.h | promote --when now / weekend / a time: the settings carry-over, the scheduled requests, promote-due |
| README.md | this file |

Files: `$OSA_DATA/cores/registry.json` (which cores, which one is production) and `$OSA_DATA/cores/<name>/core.json`
(a manifest). Without a registry there is one core, `public`, on the main `$OSA_DATA`.

## Commands (osa_core / automate/osa_core.sh)

- `list`, `devcores`, `show [NAME] [--json]`, `webinfo`: read only; output equal to the Python registry
- `env [--core NAME]`: exports that select a core; a candidate's lines unset the broker variables (names only, never values)
- `keygate CORE`: an AI core runs only with an API key configured
- `gate live|paper`: live: production on the main root only; paper: production, or a candidate with run_mode paper and its own account
- `init`, `preset`: add a candidate / lay a preset (`core_presets.json`, made from the Python PRESETS) over its paper settings; preset is a dry run without `--apply`
- `promote NAME --when now|weekend|"YYYY-MM-DD HH:MM"`: make NAME production with its settings (promote.h): stop the candidate's own managers, carry the trade settings / params / core.json over (.bak kept), switch the registry, the old production becomes a C++ candidate with its own settings; production's managers keep running (no restart); production must be flat (`--force` skips that), never in the no-switch windows; `--dry-run`
- `promotions`, `promote-cancel [NAME]`, `promote-due`: the scheduled requests (cores/promotions.json); promote-due runs from cron every minute (a request waits up to 60 min for a flat production / the end of a no-switch window, then fails)
- `registry-switch NAME [--force]`: the registry alone (the Python registry's promote)
- `paper-files`: the paper settings files the paper settings scripts may change

Library calls for the trader and the managers: `resolve`, `activate` (environment + broker scrub), `core_env`,
`broker_env`, `live_refusal`, `paper_refusal`, `own_account_refusal`, `trade_api`, `analyzer_options`.

Differences from the Python file: the API names are the trader's broker registry (`osa_trader/broker_apis.h`); the
broker pattern adds `TRADESTATION_` and `ETRADE_`; `env` keeps the Alpaca market data pair and unsets other cores'
Alpaca paper pairs; promote carries the settings over without a restart (the Python one switches the registry only) and has no "C++ matches Python" check (every core here already runs C++); `replay` stays the
Python study tool.

Tests: `automate/tests/run_osa_core_tests.sh` (offline, scratch roots). With
`OSA_CORE_PY_DIR=~/git/osa_public/python/osa_sip` every command also runs through the Python registry and must match
(108 checks with the promote flow on stub manager scripts, 11/18; OSA_CORE_TEST_NOW sets the clock).
