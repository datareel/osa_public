# OSA hot updates: per-core restarts, live parameter reloads, osa_param_check, osa_ctl

the owner, 11/03: "we need to be able to do a hot core update without restarting everything" and "the cores need to
re-read params in real time". This note covers:

- `automate/osa_steps/hot_install.sh`: install a tested commit (rebuilt binaries, one manager restart at a time) while
  production trades, with auto-rollback
- `osa_update.sh core-update`: restart (and optionally pull for) ONE dev core while main paper and the other cores
  keep trading
- what picks up new code or settings by itself and what needs a restart (read from the code, 11/03)
- live parameter reloads in every long-running process, with a log line and a record of what changed
- `osa_param_check.sh`: is a change HOT, or is a restart needed, and did the running process pick it up
- `osa_ctl.sh`: read-only stats / params / check / jobs
- `osa_update.sh stop`: safe-to-abort jobs no longer hold a stop for 300 s; the SIP run and the validation stop
  at their next safe point (cooperative cancel)

The one table behind all of it is `python/osa_sip/osa_sip/hot_reload.py` (SOURCES, PROCESSES, CODE_TABLE):
`osa_param_check.sh table` prints it.

## hot_install: install a tested commit while production trades

the owner, 11/11: "We need the ability to fix bug and add features in real time and keep production moving".
`automate/osa_steps/hot_install.sh` installs a tested commit without halting trading: it rebuilds only the touched
C++ programs in the build clone, swaps each one atomically into cpp/bin, restarts only the affected managers, one at
a time, between SIP runs / trader cycles and outside the no-switch windows, checks each one's health and rolls
everything back by itself when a check fails. It is the twin of osa_prod's `automate/osa_steps/hot_install.sh` (both
ported from open_stock's, 11/11; the same commands, files and checks): here a manager restart runs the new Python
code, and the rebuilt C++ build when `osa_manager_select.sh` picks C++. Usable directly and as a queued step
(`STEP_NO_SWITCH=1`). `osa_update.sh core-update` (below) is the hot update of one dev core; hot_install is for
production's managers and programs.

```
A=~/git/osa_public/automate/osa_steps
$A/hot_install.sh --mark-tested 1a2b3c4d --note "run_x_tests.sh 41/41 + parity" --by personal   # required first
$A/hot_install.sh --rev 1a2b3c4d --targets sip_manager,trader:paper --dry-run
$A/hot_install.sh --rev 1a2b3c4d --targets sip_manager,trader:paper
osa_scheduled_steps.sh add --at "2026-11-24 10:05" --step hot_install --args "--rev 1a2b3c4d --targets news_manager"
$A/hot_install.sh --rollback ~/osa_data/etc/osa_steps/backups/hot_20261124_100500     # the one-line rollback
$A/hot_install.sh --targets-table
```

### Targets

One table in the script (`target_table`); binary = the CMake target of cpp/CMakeLists.txt.

| target | binary (cpp/bin) | restart | waits for |
|---|---|---|---|
| `sip_manager` | osa_sip_manager (its C++ build) | osa_sip_manager.sh stop --wait 30 + start | no SIP run; health: the next run ok |
| `news_manager` | osa_news_manager (its C++ build) | osa_news_manager.sh | no SIP run, no child |
| `trader:paper` (any mode but live) | osa_sip_trader_manager (its C++ build) | osa_trader_manager.sh --mode M | no SIP run, no cycle, next cycle >= 60 s away, flat or exits working; health: the next cycle ok |
| `regression:sip`, `regression:sip_trader` | osa_sip_regression_manager (its C++ build) | osa_sip_regression_manager.sh --model M | no SIP run, no fit running |
| `hold:tam`, `hold:fam` | - (Python) | osa_hold_manager.sh --model M | no SIP run, no TAM / FAM run |
| `core_engine:feed` / `:market` / `:<core>` | - (Python) / osa_market / osa_core_eval | osa_core_engine.sh stop + start NAME | no SIP run |
| `bin:<program>` | that program (e.g. osa_sip_run) | none: a per-run program, used at its next run | - |
| `none` | - | none: a code-only pull (per-run Python / shell code is used at its next run) | - |

Every restart also waits until the clock is outside the no-switch windows (03:50-04:15, 09:25-09:35, 15:50-16:05,
19:45-20:05 ET, moved on an early close day by `osa_early_close.sh no-switch`). The news manager's own workers
(osa_news_db --follow, osa_ingest --follow) are its children: name them as `bin:` targets too when they change, and
the news_manager restart brings them up on the new binaries. A core whose evaluator was swapped by
`osa_core_engine.sh swap` runs its own copy under `$OSAvar/osa_core_engine/<core>/bin`: cpp/bin does not reach it
(the install warns).

### The trader rule

A trader manager is switched only when its account is flat or has its exits working: `osa_trader.sh check --mode M`
(read-only) shows no positions, or at least as many working orders at the broker as positions. It is checked in the
pre-checks (refused, exit 2, nothing changed) and again just before the restart (else it waits up to `--idle-wait`,
then rolls back). The live trader is never a target.

### Steps

1. **Pre-checks** (exit 2, nothing changed): known targets; the no-switch windows, cron paused by osa_update.sh, the
   node gate; the live checkout on master and clean (untracked files allowed); after `git fetch <remote>`, the rev is on
   <remote>/master and fast-forwards from HEAD; the test marker `$OSAetc/osa_steps/tested/<sha>` exists; the trader rule.
2. **Backup** `$OSAetc/osa_steps/backups/hot_<stamp>[_step<id>]/`: `head`, `install` (rev + targets), `bin/<binary>`
   copies, `md5`, the build logs.
3. **Build** in the build clone (`HOT_BUILD_CLONE`, default `~/build/hot/osa_public`: a clone of the live checkout,
   detached at the rev; only changed files get new mtimes, so builds stay incremental): `cmake -S cpp -B cpp/build
   -DCMAKE_BUILD_TYPE=Release -DOSA_BIN_DIR=<clone>/cpp/bin`, `cmake --build cpp/build --target <bin> -j2`, nice 19 +
   ionice -c3 (osa_public's CMake writes into the clone's cpp/bin). Never in the live cpp/: the CMake programs write
   straight into bin/. A failed build stops here with
   production unchanged.
4. **Code**: `git merge --ff-only <rev>` in the live checkout (after the fetch: the same as `git pull --ff-only <remote>
   master` up to the rev, also when master has moved past it).
5. **Swap**: `install -m755` to `cpp/bin/<bin>.new`, `mv -f` over `cpp/bin/<bin>` (the path never holds a partial
   file; a running process keeps the old one until it restarts).
6. **Restart one at a time**, each after a quiet moment (`--idle-wait`, default 900 s) and followed by its
   **health**: a new pid, `status` OK, no new `$OSAvar/osa_manager/*.fallback`, and for sip_manager / the trader the
   first run / cycle after the restart `ok` (`--run-wait`, default 1500 s; when the manager's next run is due later
   than that, the pid / status / fallback checks only).
7. **Auto-rollback** on any failed check (or no quiet moment within `--idle-wait`): every swapped binary back
   (atomic), `git reset --keep` to the old HEAD when it moved, every target already restarted restarted again (last
   first; an earlier healthy one only at a quiet moment, else it is reported to restart by hand), the step fails with
   the reason.
8. **Summary** (the step's summary.txt): per target the old / new pid, the binary md5 before / after, the wait,
   restart and health seconds, and the rollback line. `$OSAetc/osa_steps/hot_installed/<sha>.<targets>` records a
   finished install: a second run for the same rev and targets does nothing.

Exit 0 done, 1 failed (rolled back), 2 refused, 64 bad options.

### Rollback by hand

`hot_install.sh --rollback <backup dir>` (the line the summary prints): the backup's binaries back (`cp` to
`.X.rollback`, `mv -f`), `git reset --keep` to the backup's head, and the backup's targets restarted on the old
binaries with the same guards, quiet-moment waits and health checks. `--dry-run` shows it.

Tests: `automate/tests/run_osa_hot_install_tests.sh` (offline: a throw-away "server" remote and live checkout, fake
managers, trader check, cmake and crontab, the Python step runner).

## Per run vs long-running (what new code reaches by itself)

| Process | Kind | New code / settings |
|---|---|---|
| trader cycle / flatten / night / report (`osa_trader.sh`, cron or a trader manager's child) | a fresh python process each run | at its next run (cycle every 5 min) |
| fast pass as a process (live, virtual, dry run) | fresh process each pass | at its next pass (30 s) |
| SIP run (`osa_sip_screener.sh`, the SIP manager's child) | fresh process each run | at its next run |
| every other cron script (TAM, FAM, validation, archive, journal, session scores, ...) | fresh each run | at its next run |
| paper fast worker (`osa_trader.sh fast-worker`) | long-running | its trader manager restarts it at the next pass after HEAD changes (and on a new day, after a failed pass, and now when webull.env changes); its settings are re-read every pass (it calls broker/cli.main again) |
| SIP manager, trader managers (+ their supervisors) | long-running | restart: `core-update` for a dev core, the full stop / start for production |
| regression managers, news manager (with its poll threads), `osa_ingest --follow` | long-running, production only | full stop / start |
| GUIs (osa_cockpit, osamon windows, settings / journal / picks / manual trade) | long-running | close and open the window |

## osa_update.sh core-update

    osa_update.sh core-update --core NAME [--mode virtual|paper] [--wait SEC] [--verify-wait SEC] [--dry-run]
    osa_update.sh core-update --core NAME --pull --remote server [...]

1. Refuses the production core (`public`, main paper): production still needs the full `stop` / `start`. Refuses
   while a full update is in progress (cron paused or jobs recorded), and a second core-update of the same core.
   A core that is off (`managers.off`) is not started (with `--pull` the pull still happens).
2. `--pull`: `git fetch`, the files of the fast-forward, each classified by CODE_TABLE:
   - **core-only**: a module only that core's settings turn on (`broker/china_timing.py` for china_timing,
     `broker/personal_quota.py` for personal, `broker/candles.py` for candles, `cores/<name>/...`);
   - **inert**: docs, `*.md`, tests: no running process loads them;
   - **shared**: everything else, unknown files included (broker/trader.py, settings.py, the managers,
     automate/*, cpp/bin, osa_news, ...). Another core's own module counts as shared too.

   Any shared file: refused, the files listed, "run the full update". Core-only: `broker/trader.py` imports every
   core's module in every trader run (main paper's too), so the new code is extracted to a temp folder and must
   compile, import (trader, cli, the managers) and load every core's trading profile before anything is paused.
3. Pauses ONLY that core: `cores/NAME/var/managers.off` (so production's managers do not start it again), its own
   crontab lines (`--core NAME` / `OSA_CORE=NAME`, tag `#OSA_PAUSED_CORE_NAME# `; the standard crontab has none),
   and `drain` to its SIP and trader managers.
4. Waits up to `--wait` (300 s) for its in-flight trader run (its trader lock, its trader manager's child) and SIP
   run. A trader run still going at the timeout aborts the update: the core is resumed exactly as it was. A SIP
   run still going is stopped with the manager (it reruns on the next snapshot).
5. `osa_core.sh managers stop NAME`, then anything still running for that core (`--core NAME` on its command line
   or `OSA_CORE=NAME` in its environment) gets SIGINT / SIGTERM / SIGKILL - never another core's process.
6. `--pull`: `git merge --ff-only` of exactly the commit that was classified.
7. Removes `managers.off`, un-pauses its crontab lines, `osa_core.sh managers ensure NAME`, and waits up to
   `--verify-wait` (420 s) for the first trader run after the restart in the core's trader manager history:
   rc 0 = exit 0; a failed run = exit 1; no run in time (outside 4:00-19:50) = exit 2.

Tests: `automate/tests/run_osa_core_update_tests.sh` (a sandbox: a throw-away checkout and remote, a temp
OSA_DATA with three cores, a fake crontab, fake managers that run dummy processes).

## Parameters re-read while running

Every long-running process stats its files each loop tick (mtime); a changed file is loaded with the process's own
validating loader. Applied: a WARNING line `settings reloaded (<source>, <file>) by <process> pid N: key old ->
new; ...` and a record in `<core root>/var/hot_reload/loads.jsonl` (plus `state/<process>.json`: what it last
loaded). A bad file: `settings NOT reloaded ...: <error> - the last good configuration stays`, recorded with
ok false, logged once per version of the file.

The trader runs (fresh each run) record the trading profile they load the same way when it changed since the last
run. A broken or out-of-range edit (TradeSettings refuses it, or a CHANGED key fails the settings catalog's range /
kind check) makes the run use the last good copy (`var/hot_reload/last_good/`) and log the error every run until
the file is fixed - before, every cycle failed (rc 2) and nothing managed the exits. Live never falls back.

Unknown keys in a trading profile are a WARNING and ignored (a key from a newer version, a typo), except live
(refused, as before) and the settings window's saves (still refused). `params_version` (an int, default 0) is the
file's own version number: raise it with each edit; `osa_ctl.sh params` shows the version each core runs.

| Parameter source | Read by | Takes effect | Before 11/03 |
|---|---|---|---|
| trading profile `trading/trade_settings_paper.json` (every TradeSettings key: stops, sizing, toxicity points, pre_buy_profiles / grid weights, personal_quota_*, china_timing_*, candle_*, *_kill) | every trader run; fast worker each pass; trader manager (news_overnight) | the next cycle (<= 5 min), the next fast pass (30 s) | per run already; the trader manager cached news_overnight 60 s; a broken file failed the cycles |
| kill switches `trading/KILL`, `KILL_<mode>` | every trader run / pass | next run | per run already |
| API settings `trading/<api>/api_settings.json` | every run / pass | next run | per run already |
| trader manager `etc/osa_sip_trader_manager/<mode>/config.json` | the trader manager | next 1 s tick | **start-only** (only the `reload` command) |
| SIP manager `etc/osa_sip_manager/config.json` | the SIP manager | next tick (2 s) | **start-only** (reload / SIGHUP; night_list_* kept even then) |
| regression `etc/osa_regression/config.json` | both regression managers | next tick | **start-only** (reload command) |
| news manager `etc/osa_news_manager/config.json`, `news/hot/settings.json` | the news manager | next tick | **start-only** (keep_days / max_per_symbol even past a reload) |
| news_overnight for the news manager's night polls | the news manager | next tick | cached 300 s |
| dev core `cores/<name>/core.json`: data_mode, agent | the core's SIP and trader managers | next tick | **start-only** |
| core.json `run_mode`, `broker_accounts` | the trader manager's mode / the fast worker's env | **core restart** (`core-update`) | start-only |
| `cores/registry.json` `production` | every process's role | **full restart** (promote is off-hours only) | start-only |
| `cores/<name>/var/managers.off` (the core on / off flag) | production's DevCores (60 s); now the core's own managers | the core's managers stop on their next tick; removed: production starts it within 60 s | the running core ignored it |
| the secrets database `~/.drsecrets/drtrade_secrets.ehd` (mtime only) | trader runs; the paper fast worker | next run; the worker restarts at its next pass | the worker kept its start-time keys until a new day / code change |

The core settings scripts (install_20261103o) need no restart: `china_timing_core.py --on` / `--off` run
`osa_core.sh managers ensure` / `stop` (immediate); `--kill` / `--unkill` write china_timing_kill (the next cycle)
and --kill also stops the managers; `personal_quota_core.py --apply` / `--kill` / `--rollback` write the personal core's
trading profile (the next 5 minute cycle).

## osa_param_check.sh

    osa_param_check.sh --core NAME | --all [--file F] [--key K --value V] [--confirm [--timeout S]] [--no-code]
    osa_param_check.sh table | classify --core NAME FILE... | stale

- `--key K --value V` (JSON value; default file: the core's trading profile): validates the proposed value
  (TradeSettings + the settings catalog; manager configs with their loaders; core.json with the registry's check)
  and classifies it from SOURCES: `hot` (when, and which running process), `core restart` or `full restart`.
- Without --key: the pending edits - every settings file of the core whose sha differs from what the running
  processes last loaded (their records), key by key old -> new - and the code: each long-running process started
  before the last HEAD move whose files changed since (CODE_TABLE: core-only = core restart, shared = full).
- `--confirm`: waits (default 360 s) for a running process to record loading the edited file:
  `applied at HH:MM:SS by trader cycle (virtual) pid N: key old -> new`, or `REFUSED ...`, or `NOT confirmed`.
- The last line is exactly `RESTART NEEDED: none`, `RESTART NEEDED: core <name>[,<name>]` or
  `RESTART NEEDED: full`. Exit 0 none, 1 invalid, 2 core, 3 full, 4 not confirmed. Read-only.

## osa_ctl.sh (read-only)

    osa_ctl.sh stats  [--core NAME | --all] [--json]
    osa_ctl.sh params [--core NAME] [--diff] [--json]
    osa_ctl.sh check  [--json]
    osa_ctl.sh jobs   [--json]

`stats`: manager pids and up since, heartbeat, cycles today (last time and rc, avg / max duration, overruns,
failed), trades today vs the quota (pre / regular / post, forced / organic, for a personal_quota core), open positions,
P&L today, the last ERROR line. `params`: every effective trading setting with its source (default or the core's
file), the version, the last reload and by whom, `--diff`: only what differs from main paper. `check`: managers
running and heartbeats, the last cycle's rc, feed ages (SIP bar cache, the day trade list, Webull quotes, order book
depth, the news database), depth snapshots today, NTP sync, disk, OSA_PAUSED crontab lines, the live switches (report
only), a stop / core-update that has been going too long, processes holding old code. `jobs`: every OSA process
with its core, age and class (long-running / must-finish / safe-to-abort) and what each manager says it runs now.
No lock is taken (pids come from the lock files and /proc), nothing is written, nothing is signalled.

## osa_update.sh stop: safe-to-abort jobs, countdown, cooperative cancel

11/03 05:53 a stop waited the full 300 s on `osa_sip_validate.sh` (not drain-aware). Now:

- SAFE_ABORT_JOBS (osa_update.sh; `osa_ctl.py` keeps the same list, a test compares them): the validation,
  screener runs, model runs, patterns, session scores, outcome labels, regression fits, the night list, news
  learning. They rerun, and write their outputs whole at the end: stopped at once (SIGINT, SIGTERM after 15 s,
  `OSA_UPDATE_ABORT_GRACE`), recorded and restarted by `start` like any job.
- Must-finish (the trader's cycles, flattens and night passes, uploads, archives, anything unknown): waited for
  up to --wait as before; every 15 s the stop prints each job it waits on with its age and the time left.
- Cooperative cancel (`osa_sip/cancel.py`): the SIP command line turns the first SIGINT / SIGTERM into a flag,
  checked between stages, between tickers and in the download worker threads (which never get SIGINT), and in the
  validation between picks: the run ends within seconds with exit 130 and nothing written (the last check is
  before the outputs; once writing starts it finishes). A second signal interrupts at once.
- The core engine (feeder, bar store writer, one evaluator per core; docs/automation/osa_core_engine.md) is a
  set of resident daemons, safe to abort: stopped with its own `osa_core_engine.sh stop` after the jobs (cron
  paused, so its ensure line cannot restart it), restarted by `start` (`osa_core_engine.sh ensure`). core-update
  --core X restarts only X's evaluator (paused by `X/eval.off` meanwhile); the shared feeder, writer and ensure line
  keep running. With the bridge on, a cancelled SIP run writes no engine parity report.

## Tests

    cd python/osa_sip && python3 -m unittest tests.test_hot_reload tests.test_cancel tests.test_osa_ctl
    automate/tests/run_osa_core_update_tests.sh
    automate/tests/run_osa_hot_install_tests.sh
