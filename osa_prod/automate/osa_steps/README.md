# osa_steps

The step library of the scheduled one-shot operations steps (automate/osa_scheduled_steps.sh, cpp/bin/osa_scheduled_steps):
each <step>.sh is one step the runner can start at its queued time; _lib.sh holds the shared helpers (not a step).

| | |
|---|---|
| Status | production code |
| Language | bash (+ jq) and osa_prod's C++ tools (cpp/bin/osa_ready, osa_ctl, osa_trader); no Python |
| Runs from | cpp/bin/osa_scheduled_steps run (cron every minute) |
| Reads | the crontab, the trader managers' status, $OSAetc/osa_steps |
| Writes | the crontab (#HALT_<tag># prefixes only, re-read and compared), $OSAetc/osa_steps (halt record, backups, summaries, hot_install's tested / hot_installed markers); hot_install: the live checkout (git merge --ff-only), cpp/bin (X.new + mv), the build clone ~/build/hot/osa_prod |
| Development version | osa_public automate/osa_steps |

## Files

| File | What it is for |
|---|---|
| _lib.sh | shared helpers: the guards (no-switch windows, osa_update pause, node gate), crontab edit checks, the flat check, the halt record (jq) |
| halt_paper.sh | halt paper trading: #HALT_ the paper trader manager ensure lines, drain and stop it, record the dev cores that were on |
| resume_paper.sh | resume paper trading: remove the #HALT_ prefixes, ensure the manager, the flat check, the recorded dev cores on |
| report.sh | a read-only report (trader status / check, osa_ctl check / stats / jobs) into the step's results |
| premarket_ready.sh | the readiness check: automate/osa_premarket_ready.sh (cpp/bin/osa_ready) |
| preflight.sh | the go-live preflight: checkout, C++ managers, cpp/bin/osa_ctl check and settings-check, HALT count, no live switch on, load |
| hot_install.sh | install a tested commit while production trades (port of open_stock's hot_install): --mark-tested gate, build in the build clone, X.new + mv into cpp/bin, restart only the affected managers one at a time outside the no-switch windows (the trader only flat or with exits working), health checks, auto-rollback, `--rollback BACKUP` (docs/automation/osa_hot_update.md) |
| manual_flatten.sh | one-off PAPER sell of carried positions: `osa_trader.sh manual-flatten --place` (C++ port of osa_public osa_manual_flatten.py), `--dry-run` shows only |

## Build and test

    bash -n automate/osa_steps/*.sh
    automate/tests/run_osa_hot_install_tests.sh       # hot_install.sh, offline (needs cpp/bin/osa_scheduled_steps)

The step suite is osa_public's automate/tests/run_osa_scheduled_steps_tests.sh; on 11/18 it passed 104 of 105 on this
library and the C++ runner, the same as on the Python runner (the one failure is date-dependent in both).
