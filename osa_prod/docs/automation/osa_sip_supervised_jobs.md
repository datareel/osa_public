# SIP manager supervised jobs (12/04/2026)

personal (11/24 and 12/04/2026): fewer cron jobs, the SIP / TAM / FAM process managers run them. On 12/04 the
workstation's crontab had about 37 every-minute lines, about 700 process starts a minute, all of them at the minute
boundary, on a host that was swapping. Six OSA lines moved into the production SIP manager.

## What the SIP manager runs every minute

| Job (log `$OSAdata/logs/osa_sip_job_<name>.log`) | Was the crontab line |
|---|---|
| `news_manager` | `osa_news_manager.sh ensure` |
| `core_engine` | `osa_core_engine.sh ensure` |
| `hold_tam` | `. osa_keys.sh; osa_hold_manager.sh --model tam ensure` |
| `hold_fam` | `. osa_keys.sh; osa_hold_manager.sh --model fam ensure` |
| `step_runner` | `osa_scheduled_steps.sh run` |
| `core_promote` | `osa_core.sh promote-due >> osa_core_promote_cron.log; osa_cron_alert.sh osa_core_promote ...` |

The list is `cpp/osa_managers/supervised_jobs.h`. `automate/osa_sip_job.sh` does the `--keys` (source
`osa_keys.sh`) and `--alert NAME` (`osa_cron_alert.sh`) parts the crontab lines did.

Each job starts once a minute (only when the previous run has ended), on every day, with a time limit, while:

- the SIP manager's node gate allows it (`drtrade_node_gate.sh`, asked once a minute instead of once a line),
- the SIP manager is not paused or draining,
- `osa_update.sh` has not paused cron (`$OSAvar/osa_update/paused`).

Since the manager ticks every 2 seconds, the jobs start spread over the minute, not all at :00.

## Still on cron (by design)

- `osa_sip_manager.sh ensure`: the supervisor's own watchdog.
- `osa_trader_manager.sh --mode paper ensure`: `halt_paper.sh` / `resume_paper.sh` halt paper trading by putting
  `#HALT_<tag># ` on that line.
- `osa_sip_regression_manager.sh --model sip|sip_trader ensure`: not gated (each places itself on a node and checks
  its peer).
- The replication hub (`osa_objrepl.sh hub primary --run` under `hub.lock`): `osa_ready` check 16 reads that flock.

## Checks

The SIP manager's `state.json` lists the needles it runs (`"supervised"`). `osa_ready` (crontab check and remedy),
`osa_scheduled_steps` (runner line) and `automate/osa_steps/preflight.sh` count a job listed there as active, the
same as its crontab line.

## Off switch

`"supervised_jobs": false` in `$OSAvar/osa_sip_manager/config.json` (hot reloaded), then put the six lines back in
the crontab (they are in `automate/osa_models_prod.crontab` before this change).

Test: `automate/tests/run_osa_sip_supervised_tests.sh`.
