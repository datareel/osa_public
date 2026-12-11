# Setting up OSA: the essentials

How to build, set up and start a new OSA install from this checkout, the way the production server runs it. The
comprehensive guide (every folder, the secrets groups, two-node clusters, dev cores, the AI trader) is
`osa_public/docs/osa_setup.md`.

NOTICE: Rules based automation from public market data. It is not financial advice. Live trading is off in the code.

## 1. Prerequisites

Linux, bash, git, cmake, make, g++ (C++17), pkg-config, python3, curl, flock, and the development packages of
libcurl, pcre2, expat, OpenSSL (libcrypto), zlib, cairo and pango (pangocairo). The DataReel database library
(7.5.2) is vendored in `cpp/3plibs/datareel`. `automate/setup/osa_setup.sh check` lists what is missing. The full
build guide (CMake settings, Python bridges, tests, why there is no RPM) is docs/BUILDING.md.

## 2. Install

```
git clone <your osa_prod remote> ~/git/osa_prod
cd ~/git/osa_prod
automate/setup/osa_setup.sh check        # what is there, what is missing (changes nothing)
automate/setup/osa_setup.sh install      # build, data folders, production core, secrets file, crontab
```

Options: `--data DIR` (default `~/osa_data`), `--no-build`, `--jobs N`, `--dry-run`. It never overwrites a file that
exists, so it is safe to run again.

What it does:

| Step | Result |
|---|---|
| build | `cpp/bin/` (cmake + make) |
| stand-in | `automate/drtrade_node_gate.sh` (single server: always yes), only when the checkout has none |
| data | `~/osa_data` and its folders (`bash/env/make_osa_dirs.sh`) |
| cores | `cores/registry.json` with the production core `public`; `etc/osa_ready/dev_cores` |
| secrets | a check: the encrypted secrets store `~/.drsecrets/drtrade_secrets.ehd`, and no plaintext key file |
| crontab | `etc/osa_setup/crontab.generated`: the production template with your paths |

## 3. Finish

1. Make the encrypted secrets store and put in only the keys you use (section 6), then run `automate/drsecrets.sh check`.
2. Review `~/osa_data/etc/osa_setup/crontab.generated` and install it (`crontab FILE`, or merge its OSA block).
   The jobs and the C++ process managers (SIP, trader, news, TAM, FAM) start from it.
3. Run `automate/osa_premarket_ready.sh`.

## 4. Data folders and config files

`bash/env/set_vars.sh` defines the paths and `bash/env/make_osa_dirs.sh` creates them (setup runs it):

| Variable | Default | Holds |
|---|---|---|
| `OSAdata` | `~/osa_data` | the one production data root |
| `OSAetc` | `$OSAdata/etc` | settings the jobs read (`osa_setup/`, `osa_ready/dev_cores`, the managers' configs) |
| `OSAvar` | `$OSAdata/var` | state and learned files (`osa_forecast/`, `osa_hold/`, `osa_update/`, ...; docs/ML_FILES.md) |
| `OSAdb` | `$OSAdata/db` | the DataReel object databases (realtime, learning, patterns, news, journal, forecast) |
| `OSAlogs`, `OSAproc` | `$OSAdata/logs`, `$OSAdata/proc` | logs; status files the pages and checks read |
| `OSAprofiles`, `OSAscreeners` | `$OSAdata/profiles`, `$OSAdata/screeners` | profile tables; screener output and reports |
| | `$OSAdata/trading`, `$OSAdata/cores` | the trader's settings and ledgers (`trade_settings_paper.json`, `trade_settings_live.json`); the core registry and each core's root |

Per-user config, outside the data root. On a two-node install `automate/osa_config_sync.manifest` lists which files
go to the backup node (`file`) and which never do (`never`: the secrets database, its conf and key, the key store):

| File | What |
|---|---|
| `~/.drsecrets/` | the encrypted secrets database and its `drsecrets.conf` (production loader, docs/DEPLOYMENT_KEYS.md) |
| `~/.config/osa/keys/osa_keys.ehd` | the encrypted key store for broker session tokens (per node; docs/keys.md) |
| `~/.config/osa/trader_switches.env` | the trader's plain `OSA_*` on / off switches: names and plain values only, a key is refused (`automate/osa_trader_switches.sh`). Live trading is not one of them: it is the live switch in the data folder (`osa_trader.sh switch`, docs/safeguards.md) |
| `~/.config/osa/alerts.env` | alert and export switches (`OSA_ALERT_EMAIL`, `OSA_ALERT_PUSH`, `OSA_OCACORE_UPLOAD`, `OSA_OCACORE_HIDE`) |
| `~/.config/osa/publish_names.list` | owner-only name list the public copy is scrubbed with (osa_public `automate/osa_prod_staging_sync.sh`) |

## 5. Production and development

osa_prod (this tree, C++) is the only place OSA runs from; osa_public is the Python development version and runs
nothing in production (docs/DEVELOPMENT_MODEL.md). osa_public's dev twins read production's data and databases read
only and write only under their own root, `$OSA_DEV_DATA` (default `~/osa_public_data`): dev cores, their ledgers,
standalone database copies, dev learned files. A dev write outside it is refused (`osa_devdb.check_dev_write`).

## 6. Keys

Every key comes from the encrypted secrets database through `automate/osa_keys.sh GROUP...`; broker session tokens
live in the encrypted key store. Setup for a node, the standby store and the one-time token migration:
docs/DEPLOYMENT_KEYS.md (the rules: docs/keys.md, available after branch `release-gate-20261210-keys` is merged).
There is no plain-file loader: nothing stays plain text for keys (12/10/2026). A new store: `epdb_auth_tool
--generate-key-file=FILE` (keep it on an encrypted volume), `epdb_auth_tool --key=FILE --create-db
~/.drsecrets/drtrade_secrets.ehd`, a `~/.drsecrets/drsecrets.conf` with `DRSECRETS_KEY_SOURCE=master` and
`DRSECRETS_MASTER_KEY=FILE`, then one record per key (`automate/drsecrets.sh groups` lists the record and field of each
variable; `read -rs V; printf 'title=NAME\nfieldN=%s\n' "$V" | epdb_auth_tool --key=FILE --non-interactive
--add-record=NAME --record-fd=0 ~/.drsecrets/drtrade_secrets.ehd; unset V`: the value only on its standard input). Plaintext key files from an older setup
are refused at run time; `automate/osa_key_files_migrate.sh --dry-run`, then without `--dry-run`, moves them.

## 7. Run and maintain

- Status: `automate/osa_update.sh status`. Readiness: `automate/osa_premarket_ready.sh`.
- Code update: `automate/osa_update.sh stop`, then the new binaries (`cp X.new` + `mv` into `cpp/bin`), then
  `automate/osa_update.sh start`.
- Cores: `automate/osa_core.sh list | show NAME | init NAME | managers stop NAME`.
- AI trader: `docs/automation/osa_ai_trader.md`.
