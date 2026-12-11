# Setting up OSA: the comprehensive guide

This guide covers how anyone can set up OSA (Open Stock Analysis) the way it runs in production: the C++ production
programs (`osa_prod`, published here as `osa_prod/`), the data store, the process managers, the cores, secrets, the
crontab, and the optional pieces. The short version for the production checkout is `osa_prod/docs/SETUP.md`.

NOTICE: Rules based automation from public market data. It is not financial advice. Live trading is off by default
(the per-broker live switch, docs/safeguards.md). Start with virtual and paper trading.

## 1. What runs where

| Part | Where | What it is |
|---|---|---|
| production programs | `osa_prod/` (C++; `cpp/bin/`) | the SIP day trade model and trader, TAM swing and FAM long hold models and traders, news, regressions, forecast cone, core scoreboard, process managers |
| development | this repository (`python/`) | the Python twin of every production part; changes start here and reach C++ once ported and proven by the parity tests |
| data | `~/osa_data` (`OSAdata`) | the production data store: settings, lists, ledgers, databases, logs. Development reads it and writes only its own root, `$OSA_DEV_DATA` (section 6) |
| schedule | the crontab + the C++ process managers | the crontab starts the jobs and keeps the managers up; the managers run the SIP, trader, news, TAM and FAM cycles (and the daily jobs, the AI trader) |

## 2. Install, step by step

`osa_prod/automate/setup/osa_setup.sh` does all of this. `check` reports, and `install` does the work. It never
overwrites an existing file.

1. **Prerequisites**: Linux, bash, git, cmake, make, g++ with C++17, pkg-config, python3, curl, flock, plus the
   development packages for libcurl, pcre2, expat, OpenSSL (libcrypto), zlib, cairo and pango (pangocairo).
2. **Build**: `cmake -S cpp -B cpp/build && cmake --build cpp/build -jN` builds every program into `cpp/bin/`. The
   DataReel 7.5.2 object database library ships in `cpp/3plibs/`. OSA is released as source code only, so every
   install builds its own; the full guide (packages, settings, Python, tests, no RPM) is docs/BUILDING.md.
3. **Stand-in for the production-only node gate**: setup installs a generic version. There is no plain-file secrets
   loader: `automate/drsecrets.sh` reads only the encrypted password database (nothing stays plain text for keys).
   - `automate/drtrade_node_gate.sh` is the single-server gate (`automate/setup/drtrade_node_gate_single.sh`). It
     always says yes. A two-node cluster, where a standby takes over, needs a gate that asks the cluster manager
     which node is active, so no job ever runs on both nodes.
4. **Data folders**: `bash/env/set_vars.sh` defines the paths (`OSAdata`, `OSAvar`, `OSAetc`, `OSAlogs`, `OSAdb`,
   `OSAprofiles`, `OSAscreeners`), and `bash/env/make_osa_dirs.sh` creates them. Setup also adds `trading`,
   `cores`, `etc/osa_ready`, `db`, `news` and `screeners/sip/reports`.
5. **The production core**: `cores/registry.json` names the production core `public`. Dev cores (candidates run
   beside it on the same data and compared every night) are added with `automate/osa_core.sh init NAME`, and the
   readiness lineup in `etc/osa_ready/dev_cores` lists which ones you run.
6. **Secrets**: make the encrypted secrets database (section 7) and put in only the keys you use, one record per
   key (`automate/drsecrets.sh groups` lists each variable's record and field), then run `automate/drsecrets.sh
   check`. It prints names only, never values. A plaintext key file from an older setup is refused at run time;
   `automate/osa_key_files_migrate.sh --dry-run`, then without `--dry-run`, moves it into the database.

   | group | variables |
   |---|---|
   | webull | WEBULL_PAPER_APP_KEY / _APP_SECRET / _ACCOUNT_ID (and the LIVE ones) |
   | finviz | FINVIZ_AUTH_TOKEN (the screener export) |
   | news | the SEC User-Agent and the news API keys (Alpaca, Finnhub, Alpha Vantage, Marketaux, Benzinga, Polygon, Tiingo, FRED, Massive) |
   | alpaca-paper | OSA_CORE_<NAME>_ALPACA_PAPER_KEY_ID / _SECRET: one paper account per dev core |
   | schwab, tradestation, alpaca-live | live broker keys (not needed for paper / virtual) |
   | coinbase, databento, upload | crypto market data, level 2 data, the website upload key path |

7. **Crontab**: `etc/osa_setup/crontab.generated` is the production template (`automate/osa_models_prod.crontab`)
   rewritten for your paths. Review it, then install it with `crontab FILE` or merge its `# >>> OSA crontab` block
   into yours. Every line starts with the node gate. Code updates pause and resume the block with
   `automate/osa_update.sh stop | start`.
8. **Check**: `automate/osa_premarket_ready.sh` runs the readiness checks (git, binaries, managers, data feeds, the
   lineup, replication). On a single server, the replication check stays a warning or fail until you set up a
   standby.

## 3. Trading settings

The trader reads `trading/trade_settings_paper.json` (and each core's own copy) live, with no restart needed. A
missing key falls back to the code default (`cpp/osa_trader/settings_defaults.h`); review them with
`cpp/bin/osa_settings`. Useful keys to start with: `max_risk_per_trade` (about 1% of the capital),
`max_position_dollars`, `max_open_positions`, `goal_trades_per_day`, `max_daily_loss` (a pause on the live trader
only), `confirm_entry`, `similar_setups` (the learning database gate), `cone_skip_p_t1` (the forecast cone),
`regime_overlays` (smaller risk in a correction or bear market). The live settings file is separate. Keep live off
until a core has proven itself in virtual and paper.

## 4. Day to day

- `automate/osa_update.sh status` shows the managers, the jobs, and whether cron is paused.
- To update the code: `osa_update.sh stop`, put the new binaries in (`cp X.new` + `mv` in `cpp/bin`, never a copy
  over a running binary), then `osa_update.sh start`.
- The core scoreboard (20:35 ET on market days, run by the SIP manager) compares every core and recommends; a
  promotion stays the owner's call (`automate/osa_core.sh promote NAME`).
- The journal, the trade report and the website pages are written under `~/osa_data`.

## 5. The learned files

The models, priors, regressions and cones the jobs learn from the data are built by the managers on a schedule;
how each one is built, where it goes and how to rebuild it from scratch: docs/ml_files.md.

## 6. Production and development data

| | Production (`osa_prod/`, C++) | Development (this repository's Python and C++ twins) |
|---|---|---|
| Runs | the live install: crontab + process managers | nothing scheduled in production; tests, research, dev cores |
| Reads | `~/osa_data` | `~/osa_data` and its databases, read only (`python3 python/osa_devdb.py status`) |
| Writes | `~/osa_data` | only `$OSA_DEV_DATA` (default `~/osa_public_data`): dev cores, their ledgers and agent files, standalone database copies, dev learned files. A write outside it is refused (`osa_devdb.check_dev_write`) |

docs/DEVELOPMENT_MODEL.md has the full table.

## 7. Keys

- API keys: an encrypted EPDB secrets database read by `automate/drsecrets.sh`, loaded per job by
  `automate/osa_keys.sh GROUP...` (groups finviz, news, webull, alpaca-paper, upload, ...). `drsecrets.sh check`
  prints names only.
- Broker session tokens (the Webull 2FA token, OAuth tokens): an encrypted key store per node,
  `~/.config/osa/keys/osa_keys.ehd`, password from the `osa-keys` group. A plain token file is refused; move old ones
  with `automate/osa_webull_2fa_migrate.sh --dry-run`, then without `--dry-run`.
- This public source accepts no live trading key.
- Details: docs/automation/osa_keys.md.

## 8. Optional pieces

- **AI trader cores**: an AI agent (Claude Code or any other CLI or API) places its own trades in a core of its
  own, with a kill switch and cost controls. See `docs/agents/osa_ai_trader.md`.
- **A standby server**: replication (`osa_repl_hub`), the cluster manager, and the production node gate.
- **Live trading**: a live broker account, its keys, `trade_settings_live.json`, and the code's live switch. That's
  your decision, made only after the virtual and paper results.
