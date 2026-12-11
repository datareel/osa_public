# OSA hot updates: hot_install (install a tested commit while production trades)

the owner, 11/11: "We need the ability to fix bug and add features in real time and keep production moving".
`automate/osa_steps/hot_install.sh` installs a tested commit without halting trading: it rebuilds only the touched
C++ programs in the build clone, swaps each one atomically into cpp/bin, restarts only the affected managers, one at
a time, between SIP runs / trader cycles and outside the no-switch windows, checks each one's health and rolls
everything back by itself when a check fails. It is the osa_prod port of open_stock's
`automate/osa_steps/hot_install.sh` (11/11); osa_public has the twin for its managers. Usable directly and as a
queued step (`STEP_NO_SWITCH=1`: the runner refuses it inside the no-switch windows, at add and at run).

`automate/osa_update.sh` stays the full update (pause cron, stop everything, pull, build, restart). hot_install is
for one or a few programs while the rest keeps running.

```
A=~/git/osa_prod/automate/osa_steps
$A/hot_install.sh --mark-tested 1a2b3c4d --note "run_x_tests.sh 41/41 + parity" --by personal   # required first
$A/hot_install.sh --rev 1a2b3c4d --targets sip_manager,trader:paper --dry-run
$A/hot_install.sh --rev 1a2b3c4d --targets sip_manager,trader:paper
osa_scheduled_steps.sh add --at "2026-11-24 10:05" --step hot_install --args "--rev 1a2b3c4d --targets news_manager"
$A/hot_install.sh --rollback ~/osa_data/etc/osa_steps/backups/hot_20261124_100500     # the one-line rollback
$A/hot_install.sh --targets-table
```

## Targets

One table in the script (`target_table`); binary = the CMake target of cpp/CMakeLists.txt.

| target | binary (cpp/bin) | restart | waits for |
|---|---|---|---|
| `sip_manager` | osa_sip_manager | osa_sip_manager.sh stop --wait 30 + start | no SIP run; health: the next run ok |
| `news_manager` | osa_news_manager | osa_news_manager.sh | no SIP run, no child |
| `trader:paper` (any mode but live) | osa_sip_trader_manager | osa_trader_manager.sh --mode M | no SIP run, no cycle, next cycle >= 60 s away, flat or exits working; health: the next cycle ok |
| `regression:sip`, `regression:sip_trader` | osa_sip_regression_manager | osa_sip_regression_manager.sh --model M | no SIP run, no fit running |
| `hold:tam`, `hold:fam` | osa_hold_manager | osa_hold_manager.sh --model M | no SIP run, no TAM / FAM run |
| `core_engine:feed` / `:market` / `:<core>` | osa_market_feed / osa_market / osa_core_eval | osa_core_engine.sh stop + start NAME | no SIP run |
| `bin:<program>` | that program (e.g. osa_sip_run) | none: a per-run program, used at its next run | - |
| `none` | - | none: a code-only pull (per-run shell code is used at its next run) | - |

Every restart also waits until the clock is outside the no-switch windows (03:50-04:15, 09:25-09:35, 15:50-16:05,
19:45-20:05 ET, moved on an early close day by `cpp/bin/osa_calendar no-switch`). The news manager's own workers
(osa_news_hot, osa_news_db --follow, osa_ingest --follow) are its children: name them as `bin:` targets too when they
change, and the news_manager restart brings them up on the new binaries. A core whose evaluator was swapped by
`osa_core_engine.sh swap` runs its own copy under `$OSAvar/osa_core_engine/<core>/bin`: cpp/bin does not reach it
(the install warns).

## The trader rule

A trader manager is switched only when its account is flat or has its exits working: `osa_trader.sh check --mode M`
(read-only) shows no positions, or at least as many working orders at the broker as positions. It is checked in the
pre-checks (refused, exit 2, nothing changed) and again just before the restart (else it waits up to `--idle-wait`,
then rolls back). The live trader is never a target.

## Steps

1. **Pre-checks** (exit 2, nothing changed): known targets; the no-switch windows, cron paused by osa_update.sh, the
   node gate; the live checkout on master and clean (untracked files allowed); after `git fetch git-server`, the rev is on
   git-server/master and fast-forwards from HEAD; the test marker `$OSAetc/osa_steps/tested/<sha>` exists; the trader rule.
2. **Backup** `$OSAetc/osa_steps/backups/hot_<stamp>[_step<id>]/`: `head`, `install` (rev + targets), `bin/<binary>`
   copies, `md5`, the build logs.
3. **Build** in the build clone (`HOT_BUILD_CLONE`, default `~/build/hot/osa_prod`: a clone of the live checkout,
   detached at the rev; only changed files get new mtimes, so builds stay incremental): `cmake -S cpp -B cpp/build
   -DCMAKE_BUILD_TYPE=Release -DOSA_BIN_DIR=<clone>/cpp/bin`, `cmake --build cpp/build --target <bin> -j2`, nice 19 +
   ionice -c3. Never in the live cpp/: the CMake programs write straight into bin/. A failed build stops here with
   production unchanged.
4. **Code**: `git merge --ff-only <rev>` in the live checkout (after the fetch: the same as `git pull --ff-only git-server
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

## Rollback by hand

`hot_install.sh --rollback <backup dir>` (the line the summary prints): the backup's binaries back (`cp` to
`.X.rollback`, `mv -f`), `git reset --keep` to the backup's head, and the backup's targets restarted on the old
binaries with the same guards, quiet-moment waits and health checks. `--dry-run` shows it.

## What needs a restart

| Process | Kind | New code / settings |
|---|---|---|
| the trader's cycle / flatten / night / report (`osa_trader.sh`, a trader manager's child) | a fresh process each run | at its next run |
| SIP run (`run_osa_sip_model.sh` -> `osa_sip_driver`), the cron jobs (TAM, FAM, validation, archive, ...) | fresh each run | at its next run: `bin:<program>` |
| SIP manager, trader managers, regression managers, news manager, hold managers | long-running C++ | a restart: hot_install, one manager at a time |
| core engine: feeder, bar store writer, evaluators | long-running C++ | `core_engine:<name>`, or `osa_core_engine.sh swap CORE BINARY` for one core |
| settings (trade settings, model params, manager configs, core.json, the core registry) | re-read while running | no restart (docs/DEVELOPMENT_MODEL.md "Settings, not restarts") |

## Not ported

open_stock's same-named document also covered `osa_update.sh core-update`, `osa_param_check.sh` and `osa_ctl.sh`.
osa_prod has no core-update (`osa_core.sh managers stop NAME / start NAME` around a dev core's change) and its
`osa_ctl` is `cpp/bin/osa_ctl`; those parts stay in osa_public's docs.

## Tests

    automate/tests/run_osa_hot_install_tests.sh      (offline: a throw-away git-server remote and live checkout, fake managers,
                                                      trader check, cmake and crontab; the queued-step checks need
                                                      cpp/bin/osa_scheduled_steps)
