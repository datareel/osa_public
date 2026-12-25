# Manager and jobs

One process, `osa manager`, runs every core's day and the job list. Every scheduled job is an entry in one JSON
list, `etc/jobs.json`. In the twin every job ships off, and the manager starts a job only through a spawn function
its caller passes in.

Production engine: [Manager jobs](engine/manager_jobs.md)

Code: `python/osa/manager/` (`sip_manager.py`, `scheduler.py`, `health.py`, `alerts.py`, `notify.py`). Tests:
`python/tests/test_manager.py`, `python/tests/test_scheduler.py`, `python/tests/test_health.py`.

## The manager

```sh
osa manager run    [--group all|rules|ai]              # run in the foreground (Ctrl-C or TERM stops it)
osa manager stop   [--group all|rules|ai] [--wait SEC] # TERM the running manager and wait for it
osa manager status [--group all|rules|ai]              # running or not, and the last status file
```

`--group` runs, stops or shows the rules cores or the AI cores apart; `run` defaults to `all` (every core), and
`stop` and `status` without it act on both groups.

There is no crontab line and no `osa manager ensure`: the twin starts no background process. One cycle about every
5 seconds:

1. The core host reads every `core.json`; changed ones apply now ([Core settings](core_settings.md)).
2. The job list is re-read; due jobs start (through the spawn function), finished ones are reaped.
3. The hold cores make the step of the day that is due: start, open, the 5-minute fills and trading passes, close
   ([Hold plans](hold_plans.md) "The hold cores").
4. Each running SIP and AI core trades every finished minute of the day it has not traded yet, `lag_sec` after the
   minute ends. Manual order requests are taken here.
5. The health checks run. The day end (the daily report, the gate files, the production alerts) runs once every day
   core has finished, or at 20:30.

| File (under `OSA_PUBLIC_DATA`) | What |
|---|---|
| `var/manager.lock`, `var/manager.pid` | the one-instance lock and the pid |
| `var/manager_status.json` | written every cycle: each core's day, the jobs, the services, the health flags |
| `var/ready/full_virtual_session.ok` | written once a day when every running SIP core finished the day with no error |

## Restarts

Each minute's inputs (bars, plan rows, AI replies) are written to the day's `inputs.jsonl` before the minute is
traded. A restart in the day replays `inputs.jsonl` into a fresh journal, with the same code and so the same answer,
and then goes on live. A config change made while the manager was down applies on the next cycle.

A replay that differs from the journal it replaced is alerted (`replay_diverged`) and the old journal stands: the
day is pinned to it (`OSA_PIN_REPLAY=0` keeps the replay instead). Its working entries are cancelled and its held
positions adopted again. As in the engine (`python/osa/cores/runner.py`, `pin_to_journal`):

- a ticker whose last own entry had ended unfilled before the restart (expired, cut off at the last entry time,
  broken, halted) stays done, as in the run that never restarted, so `reenter_after_unfilled` false still refuses the
  list's next row for it; the `replay_pinned` note lists them as `done`;
- a core with no executor of its own (such as an edge core) keeps its working exits, its protective stops, as the
  journal has them, listed as `kept_exits`; before, they were cancelled and the positions were left with no stop.

Tests: `python/tests/test_pinned_restart.py`.

## A job

```json
{"name": "hold_tam_follow", "command": ["osa_services", "hold", "tam", "follow"],
 "days": "trading", "at": ["close+10"], "timeout_sec": 900, "enabled": false,
 "description": "TAM swing trades: the follow run of the main core."}
```

| Key | Meaning |
|---|---|
| `name` | `[a-z0-9_]+`, unique |
| `command` | the program and its arguments (no shell) |
| `days` | `trading` (the default: weekdays that are not market holidays), `weekdays`, `daily`, `before_trading` (the evening before a trading day), or a list of day names |
| `at` | times: `HH:MM`, or an anchor: `open+5`, `close+5`, `close-10`, `post_end+10` (close and post_end follow early closes) |
| `every_min`, `from`, `to` | every N minutes from `from` through `to` (each a time or an anchor) |
| `kind` | `scheduled` (the default) or `service` (kept running; `restart` `always`, `on_failure` or `never`) |
| `timeout_sec` | a scheduled run is stopped after this; 0 means no limit. The engine hands each run `OSA_JOB_DEADLINE` (start plus `timeout_sec`); in the twin the spawn function's owner sets it. With it, a rate-limit wait that would pass the deadline answers "rate limited" at once ([Data providers](data_providers.md) "Rate limits") |
| `catchup_min` | a due minute missed by more than this (default 2) is logged as missed, not run |
| `fail_alert_after` | failed runs in a row that flag the job and raise one alert; the default follows how often it runs: 1 for 1 or 2 runs a day, 2 for up to 8, else 3 |
| `clear_after` | a flagged job is cleared only after this many good runs in a row (1-1000, default 1: the first good run). Failures while it is flagged raise no new alert, so a flapping job alerts once and a real outage stays flagged. `webull_depth_shadow` uses 10 |
| `heartbeat_file`, `stale_sec` | a service whose file stops changing is flagged and restarted |
| `survive_restart` | a scheduled run goes on when the manager stops or restarts; the next manager takes it over (its log, timeout and exit status). The Python twin starts no process and only leaves such a run alone |
| `wake_on`, `wake_gap_min`, `wake_from`, `wake_to`, `wake_closed_max_h` | the news bus events that also run the job (`news_strong`, `news`, `spike`, `halt`, `gap_plan`, `macro`, `owner`, `any`): an event under 10 minutes old wakes it from `wake_from` to `wake_to` (default 04:00-20:00), at most once every `wake_gap_min` (default 15), never while it runs; a slot due during a wake run is logged `covered`. Closed-market news waits for the next trading day's 04:00 unless older than `wake_closed_max_h` (default 96) |
| `enabled` | false for every shipped job |
| `not_in_build` | why this build has no such command; such a job must stay off (the file is refused, naming the job, if it is turned on) and the runner refuses to start it by name |

A run never overlaps itself: a job still running when it is due again is skipped, and the skip is logged. Times are
US Eastern and follow the market calendar. The last slot handled per job is kept across a restart (`var/scheduler_done.json under the data folder`,
`scheduler_done/1`): a slot handled before the restart is not logged again, and one that passed while the manager was
down is logged `missed` once. A job added, switched on or given new times counts its slots from that moment.

## Every job

The list is the engine's, kept so the scheduler and its tests match. Every job is off. Many of the commands ask for
`--live`, which the twin refuses unless its own data feed is set up ([Running your own data feed](own_data_feed.md)).
Thirteen jobs name commands this build does not run, and each carries `not_in_build`:

| Job | Why the twin has no such command |
|---|---|
| `learning_update` | the learning database (`osa_learn`) is engine only in this release |
| `memory_backup` | `osa memory backup` is the engine's; the twin keeps no record database |
| `memory_repl_send` | `osa memory repl` is the engine's; the twin replicates nothing |
| `standby_check`, `standby_settings` | `osa_standby.sh` is the engine's (not in the public copy): the twin has no standby computer |
| `premarket_ready` | `osa ready --site-at`: the twin fetches no site page |
| `feed_probe` | `osa_services providers check --probe` asks the live feeds; the twin judges saved answers only (`--answers DIR`) |
| `loss_review` | `osa journal losses` is engine only in this release |
| `news_source_email` | the twin reads no mailbox |
| `news_hot_list` | the news hot list job is engine only in this release |
| `market_runners` | its list needs a broker call; engine only |
| `webull_depth_shadow`, `webull_watchlist` | broker reads (`osa broker depth-shadow`, `osa broker watchlist`); the twin makes no broker call |

A test checks each mark, so a port that adds one of those commands must drop its mark. See
[What only the engine does](engine_only.md).

Every job, by group:

| Group | Jobs |
|---|---|
| Trading checks and reports | `sip_trader_check`, `premarket_ready`, `evening_ready`, `paid_feeds_check`, `feed_probe`, `alert_push`, `job_check`, `list_check`, `trade_report`, `daily_report_refresh` (the day's report built again once the learning tables are there), `sip_trader_report`, `loss_review`, `site_export`, `site_upload` (runs the engine's upload script; the twin uploads nothing), `audit_anchor` |
| News | `news_source_*` (eight sources: `nasdaq_halts`, `sec`, `wires`, `finnhub`, `google`, `massive`, `marketaux`, `email`), `news_chain` (the three paid sources every cycle, the free backup `nasdaq` only when none answered), `news_stream` (a service: the live news stream), `news_check`, `news_facts`, `news_calendar`, `news_sec_tickers`, `news_hot_minute`, `news_hot_boats`, `news_hot_runners`, `news_hot_list` |
| Market data | `market_feed` (a service), `sip_quote_poller`, `market_info_table`, `market_screener`, `market_fundamentals`, `market_fam_fundamentals`, `market_gainers`, `market_snapshots_sip`, `market_snapshots_boats`, `market_hour_marks`, `market_hourly_bars`, `market_hv_picks`, `market_tech_bars`, `market_tam_report`, `market_history_tam`, `market_history_fam`, `market_history_tam_follow`, `market_history_fam_follow`, `market_splits`, `market_runners` |
| SIP plan | `sip_gather`, `sip_plan`, `sip_fast_gainers`, `sip_core_lists`, `sip_validate`, `sip_validate_close`, `sip_session_scores`, `sip_chart_retention` |
| Hold plans | `hold_tam_full`, `hold_tam_follow`, `hold_fam_full`, `hold_fam_follow` |
| Lists | `lists_etf`, `lists_premium`, `lists_asset_names`, `lists_night` |
| Broker | `webull_depth_shadow` (the engine's Level 2 shadow read), `webull_watchlist`; never in the twin |
| Replay archive | `replay_archive_runs`, `replay_archive_nightly` ([Replay archive](replay_archive.md)) |
| Maintenance | `archive`, `log_rotate`, `log_purge`, `memory_backup` (the engine's `osa_maint.sh`) |
| Learning | `learning_update` |
| Standby and replication | `standby_check`, `standby_settings`, `memory_repl_send` |

`etc/jobs.json` has each job's times and description.

## Turning a job on

In the twin a job runs only when the program embedding the manager passes a spawn function
(`ManagerOptions.spawn`). With one, set `"enabled": true` in the data folder's `etc/jobs.json`; the next cycle reads
it. From `osa manager run` there is no spawn function: an enabled job's start fails each time it is due (a failed run, exit 127;
the reason is in the manager's output), and after `fail_alert_after` such runs the job is flagged.
