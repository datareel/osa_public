# Manager and jobs

One process, `osa manager`, runs every core minute by minute and every scheduled job of the engine. The job list is
one JSON file; the system scheduler only keeps the manager running.

Python twin: [Manager jobs](../manager_jobs.md)

## The manager

    osa manager run       run in the foreground (Ctrl-C or TERM stops it)
    osa manager ensure    start it in the background unless it is running
    osa manager stop      TERM the running manager and wait up to 10 seconds
    osa manager status    running or not, and the last status file

Each takes `--group all|rules|ai` (default `all`, one manager for every core); `stop` also takes `--wait SEC`.

The system scheduler holds two lines, `@reboot` and every minute, both running `osa manager ensure` behind the node
gate, which runs the manager only on the active computer ([Deployment](deployment.md)). The line sets the minute lag
(`OSA_LAG_SEC=75`) and the data roots; jobs inherit the manager's environment (fork and exec, no shell), and a
manager started without `OSA_PROD_DATA` or `OSA_OOA_DATA` sets them to the roots it uses itself before it runs a job
(A215). With the two managers (below) there are four lines: the same two with `ensure --group rules`, and two with
`ensure --group ai`. No other job is a system scheduler line.

One cycle about every 5 seconds (at once on SIGHUP):

1. The core host reads every core.json; changed ones apply now.
2. The job list is re-read; due jobs start, finished ones are reaped.
3. Each running SIP / AI core trades every finished minute it has not traded yet, `OSA_LAG_SEC` (75) seconds
   after the minute ends, so its bars are there (A180). Manual order requests are taken here. A plan row goes to the
   first minute that ends at or after the time the row came, never to an earlier minute (A198); each row read for the
   first time is kept in the day's `inputs.jsonl` (`rows_seen`), so a restart holds a row it read but did not trade
   yet until its minute.
4. The hold cores make the step of the day that is due: start, open, the 5-minute fills and trading passes, close
   ([Cores](cores.md) "Hold cores").
5. The health checks run; the day end (reports, gate files) runs once every day core has finished, or at 20:30.

A restart in the day replays each core's `inputs.jsonl` into a fresh journal and goes on. A restart after the close
writes the day end once, and the next day carries the positions once. A core's newest earlier day that was never
finished (the manager was down at its 20:00 end: no `summary.json`) is replayed from its inputs and finished at the
core's first day of the next run, before today starts, so an AI core's overnight positions are carried in (virtual
days only; alert `late_finish:<core>:<day>`, A144).

A core whose day throws (a damaged file, a reply the code did not expect) never stops the process or the other cores
(A141), nor itself for the day (A268): its new entries are held (its working entries cancelled; an `entries_held`
record in its `inputs.jsonl`, so a restart replays the same), its day is rebuilt from its inputs on the next cycle,
and its positions keep their stops, targets, trail and day-end sale. The entries are tried again after 1, 2, 5, then
15 minutes. Each failure is alerted (`core_exception:<core>:<day>[:<n>]`), the recovery too (`core_recovered:...`),
and the status flags it (`stopped`, `entries_held`). A hold core's error is contained the same way (A183).

| File (under `$OSA_PROD_DATA`) | What |
|---|---|
| `var/manager.lock`, `var/manager.pid` | the one-instance lock and the pid |
| `var/manager_status.json` | written every cycle: each core's day, cash, shares, refusals, the jobs, services and health flags |
| `logs/osa_manager.log` | the manager's log |
| `logs/jobs/<name>.log` | each job's output |
| `var/ready/full_virtual_session.ok` | written once a day when every SIP core finished the day with no errors |

## Two managers

`--group` splits the cores between two processes, so a crash in AI code never stalls the rules cores (A210). An AI
call that hangs does not either, in any group: the AI Trader's decision and review (A165, A181) and the hold AI's calls
and review (A223) are started and polled each cycle, never waited on, and a call past `ai.timeout_sec` is killed with
its process group (A157). The default, `all`, is the one manager of before, with the same files.

| | rules | ai | all |
|---|---|---|---|
| day cores | `sip_rules`, `simple_rules` (and their short sides), `edge_rules` | `ai_trader` | every one |
| hold cores | `tam_rules`, `fam_rules` | `hold_ai` | every one |
| jobs, job health, service heartbeats, ready marker, day-end scoring | yes | no | yes |
| lock | `var/manager.lock` | `var/manager_ai.lock` | both |
| pid, status, log | `var/manager.pid`, `var/manager_status.json`, `logs/osa_manager.log` | the same with `_ai` | the rules names |
| day / hold symbols for the feed | `var/cores/day_symbols.json`, `var/hold/hold_symbols.json` | the same with `_ai` | the rules names |

* **Who owns a core** is read from disk, so both processes agree: a day core by the model of its day's
  `config_start` record (a day keeps the process it started in), else by its model now; a hold core by its model now;
  a core with no good config: rules. Each core's status and config journal are written by its owner only.
* **The all manager holds both locks**, so it never runs beside either group's manager.
* **`stop` and `status` with no `--group` act on both.** The ai manager gets the largest `ai.timeout_sec` of the AI
  cores plus 30 seconds before it is killed with its children's process groups; the next start rebuilds its day from
  `inputs.jsonl`.
* `ensure --group ai` raises `loop_hung_ai` for a stalled ai loop. `osa ready` check 8 adds a `manager_ai` row; the
  site export, the cockpit and the market feed read both status and symbols files.
* Known limits: the per-ticker cap (shadow) does not count the AI cores' holdings for the rules cores; the AI cores
  get bars only while the rules manager runs its jobs; a shared alert key can reach twice its daily cap.

## A job

```json
{"name": "hold_tam_follow", "command": ["osa_prod/cpp/bin/osa_services", "hold", "tam", "follow"],
 "days": "trading", "every_min": 60, "from": "10:35", "to": "close", "at": ["close+10"],
 "timeout_sec": 900, "catchup_min": 30, "enabled": false,
 "description": "TAM swing trades: the follow run of the main core."}
```

| Key | Meaning |
|---|---|
| `name` | `[a-z0-9_]+`, unique |
| `command` | the program and its words, relative to the checkout, run with execvp (never a shell) |
| `kind` | `scheduled` (default) or `service` (kept running) |
| `days` | `trading` (NYSE trading days), `weekdays`, `daily`, `before_trading` (the evening before a trading day), or a list of day names |
| `at` | `HH:MM` US Eastern, or `open±N`, `close±N`, `post_end±N` minutes |
| `every_min`, `from`, `to` | every N minutes in a window (the same anchors; `close` is 13:00 on an early-close day) |
| `timeout_sec` | TERM past this, KILL 10 seconds later (default 3600; 0 = none). The run gets `OSA_JOB_DEADLINE` (its start plus `timeout_sec`): a provider rate-limit wait that would pass it answers "rate limited" at once ([Data providers](data_providers.md) "Rate limits") |
| `catchup_min` | a due time missed by more than this is logged `missed`, not run late (default 2) |
| `restart` | services: `always`, `on_failure`, `never`. One that keeps ending is started again at once 3 times, then after 5 seconds, doubling to 5 minutes; a run of 10 minutes clears it (A415) |
| `enabled` | false: listed but not run |
| `fail_alert_after` | failed runs in a row before the job is flagged and alerted; the default follows how often it runs: 1 for 1 or 2 runs a day, 2 for up to 8, else 3 |
| `clear_after` | a flagged job is cleared only after this many good runs in a row (1-1000, default 1: the first good run). Failures while it is flagged raise no new alert, so a flapping job alerts once and a real outage stays flagged. `webull_depth_shadow` uses 10 |
| `heartbeat_file`, `stale_sec` | services: a file the service touches; older than `stale_sec` means hung |
| `survive_restart` | a scheduled run goes on when the manager stops or restarts; the next manager takes it over (its log, timeout and exit status). The Python twin starts no process and only leaves such a run alone |
| `wake_on`, `wake_gap_min`, `wake_from`, `wake_to`, `wake_closed_max_h` | the news bus events that also run the job (`news_strong`, `news`, `spike`, `halt`, `gap_plan`, `macro`, `owner`, `any`): an event under 10 minutes old wakes it from `wake_from` to `wake_to` (default 04:00-20:00), at most once every `wake_gap_min` (default 15), never while it runs; a slot due during a wake run is logged `covered`. Closed-market news waits for the next trading day's 04:00 unless older than `wake_closed_max_h` (default 96) |
| `description`, `old_cron`, `not_in_build` | documentation (`not_in_build`: why the Python twin does not run the job's command) |

The scheduler never overlaps a job with itself (`skip_running`), never runs a missed time late, stops a timed-out
run's whole process group, and re-reads the file each cycle by content hash: a bad file keeps the last good list. The last slot handled per job is kept across a restart (`$OSA_PROD_DATA/var/scheduler_done.json`,
`scheduler_done/1`): a slot handled before the restart is not logged again, and one that passed while the manager was
down is logged `missed` once. A job added, switched on or given new times counts its slots from that moment.

A skipped slot is judged by the job check: skipped while the job's own run is still inside its
`timeout_sec` it is busy (`overlap`, named, no WARN or FAIL; the news polls that outlast their 1-minute slot), skipped
while that run is over a minute past its timeout it is a stuck run and a FAIL ([Health and alerts](health_alerts.md)
"The job check"). The every-5-minute replay archive pass (`replay_archive_runs`) skips quietly when another archive
run holds the lock (one line, exit 0); a lock that stays held still fails the nightly run after its 600 s wait.

## A trading day

US Eastern, with every job on:

| Time | What |
|---|---|
| 01:10, 01:40 | logs rotated; old archive items listed |
| 02:15, 02:25 | splits; the TAM bar history |
| 03:00, 03:05 | TAM full plan run; the TAM report |
| 03:30, 03:40 | readiness check; paid feeds check and the live feed probe |
| 04:00 | pre-market: SIP plan runs every 5 minutes; the SIP and AI cores trade each finished minute |
| 07:58, 08:55, 09:00 | readiness: pre-open subset; the second feed probe; then the full check |
| 09:25 | the runners scan for the edge short core |
| 09:30 | regular session; rules cores enter from 09:35; hold cores' start step |
| 09:40 | hold cores' open step (the first trading pass), then the 5-minute fills; TAM passes every 15 minutes, FAM hourly |
| 15:30, 15:55 | rules cores' last entry; flatten |
| 16:00 | close (13:00 on an early-close day) |
| 16:30 | AI cores' daily memory review |
| 16:15 | the loss review |
| 16:40 | hold cores' close step |
| 20:00 | post-market ends; day cores' summaries written |
| 19:45, 19:55 | splits; the TAM bar history |
| 20:30 | the day end at the latest: reports, gate files, alerts; old day folders archived; TAM full plan run (the report at 20:35) |
| 20:45, 20:55 | FAM fundamentals (and the FAM hot list freeze); the FAM bar history |
| 20:50 | memory backup; the learning database update |
| 21:00 | the replay archive's nightly pass |
| 21:05 | the daily report built again, now with the learning tables' lines |
| 21:30 | FAM full plan run |
| 22:00 | the evening readiness check, the night before a trading day |

## Every job

Every job of the public `etc/jobs.json` ships `enabled: false`; production runs its own copy of the job list. A test keeps `osa help` and `osa_services help` in step with every command a job
names. The data service jobs also need the feeds owner set to the engine ([Data providers](data_providers.md)). The
readiness jobs run the rules script `automate/osa_ready_policy.py` over `osa ready`'s facts ([Readiness](readiness.md)).

| Job | Command | When | Days |
|---|---|---|---|
| `sip_trader_check` | `osa_ready_policy.py --sip` | 07:58 | trading |
| `sip_quote_poller` | `osa_services market quotes --live` | every 5 min 04:00-20:55 | trading |
| `archive` | `osa_maint.sh archive --days 30` | 20:30 | daily |
| `replay_archive_runs` | `osa_replay_archive.sh runs` | every 5 min 04:00-20:55 | trading |
| `learning_update` | `osa_learn update` | 20:50 | trading |
| `replay_archive_nightly` | `osa_replay_archive.sh nightly` | 21:00 | trading |
| `daily_report_refresh` | `osa report daily --apply` | 21:05 | trading |
| `log_rotate` | `osa_maint.sh rotate` | 01:10 | daily |
| `log_purge` | `osa_maint.sh purge --days 180` | 01:40 | daily |
| `memory_backup` | `osa_maint.sh backup --days 30` | 20:50 | daily |
| `standby_check` | `osa_standby.sh check` | 08:00 | sat |
| `standby_settings` | `osa_standby.sh settings --run` | every 5 min 00:02-23:57 | daily |
| `memory_repl_send` | `osa memory repl send` | every 1 min 00:00-23:59 | daily |
| `audit_anchor` | `osa audit anchor` | 00:20 | daily |
| `premarket_ready` | `osa_ready_policy.py --site-at 09:00` | 03:30, 09:00 | trading |
| `evening_ready` | `osa_ready_policy.py` | 22:00 | before_trading |
| `paid_feeds_check` | `osa_services providers check` | 03:40, 11:00 | trading |
| `feed_probe` | `osa_services providers check --probe` | 03:40, 08:55 | trading |
| `trade_report` | `osa report trades --send` | every 5 min 00:00-23:55 | daily |
| `alert_push` | `osa alerts push` | every 1 min 00:00-23:59 | daily |
| `job_check` | `osa jobs check` | every 60 min 00:07-23:07 | daily |
| `loss_review` | `osa journal losses --write` | 16:15, 20:15 | trading |
| `list_check` | `osa jobs check --lists` | every 5 min 04:12-post_end | trading |
| `sip_trader_report` | `osa report trader` | every 15 min 04:02-20:47 | trading |
| `news_source_nasdaq_halts` | `osa_services news poll --source nasdaq_halts --live` | every 1 min 00:00-23:55 | daily |
| `news_source_sec` | `osa_services news poll --source sec --live` | every 1 min 00:00-23:55 | daily |
| `news_source_wires` | `osa_services news poll --source wires --live` | every 1 min 00:00-23:55 | daily |
| `news_sec_tickers` | `osa_services news sec-tickers --live` | 03:20, 15:20 | daily |
| `news_source_finnhub` | `osa_services news poll --source finnhub --live` | every 1 min 00:00-23:55 | daily |
| `news_source_google` | `osa_services news poll --source google --live` | every 1 min 00:00-23:55 | daily |
| `news_stream` | `osa_services news stream --live` | service | daily |
| `news_source_massive` | `osa_services news poll --source massive --live` | every 1 min 00:00-23:55 | daily |
| `news_source_marketaux` | `osa_services news poll --source marketaux --live` | every 1 min 00:00-23:55 | daily |
| `news_chain` | `osa_services news poll --chain --live` | every 1 min 00:00-23:55 | daily |
| `news_check` | `osa_services news check` | every 1 min 00:00-23:55 | daily |
| `news_facts` | `osa_services news facts --live` | 02:40 | daily |
| `news_calendar` | `osa_services news calendar fetch --live` | 05:45, 12:45, 18:45 | daily |
| `site_export` | `osa export site` | 20:40; every 10 min 04:00-20:10 | trading |
| `site_upload` | `osa_upload.sh --run` | every 5 min 00:00-23:55 | daily |
| `news_source_email` | `osa_services news poll --source email --live` | every 2 min 00:00-23:58 | daily |
| `news_hot_minute` | `osa_services news hot minute --live` | every 1 min 04:00-20:00 | trading |
| `news_hot_boats` | `osa_services news hot boats --live` | every 5 min 00:00-23:55 | daily |
| `news_hot_runners` | `osa_services news hot runners --live` | every 1 min 04:00-20:00 | trading |
| `news_hot_list` | `osa_services news hot list --live` | every 1 min 00:00-23:59 | daily |
| `lists_etf` | `osa_services lists build etf --live` | 20:30 | trading |
| `lists_premium` | `osa_services lists build premium --live` | 20:35 | trading |
| `lists_asset_names` | `osa_services lists build asset_names --live` | 20:40 | trading |
| `market_feed` | `osa_services market feed --live` | service | daily |
| `market_info_table` | `osa_services market info-table --live` | every 10 min 04:00-20:00 | trading |
| `market_screener` | `osa_services market screener --live` | every 30 min 04:00-20:00 | trading |
| `market_fundamentals` | `osa_services market fundamentals --live` | every 30 min 04:00-20:00 | trading |
| `market_fam_fundamentals` | `osa_services market fam-fundamentals --live` | 20:45 | trading |
| `market_gainers` | `osa_services market gainers --live` | every 5 min 04:00-20:00 | trading |
| `market_snapshots_sip` | `osa_services market snapshots --live --feed sip` | every 1 min 04:00-20:00 | trading |
| `market_snapshots_boats` | `osa_services market snapshots --live --feed boats` | every 5 min (runs 20:00-04:00 before a trading day) | daily |
| `market_hour_marks` | `osa_services market hour-marks` | every 5 min 04:00-20:20 | trading |
| `market_hourly_bars` | `osa_services market hourly-bars --live` | every 30 min | daily |
| `market_hv_picks` | `osa_services market hv-picks --live` | every 1 min 04:31-20:10 | trading |
| `market_tech_bars` | `osa_services market tech-bars --live` | every 2 min 03:50-19:58 | trading |
| `market_tam_report` | `osa_services market tam-report --live` | 03:05, 20:35 | weekdays |
| `market_history_tam_follow` | `osa_services market history --live --model tam --start-1d 600 --start-60m 30` | close+5; every 60 min 10:30-close | trading |
| `market_history_fam_follow` | `osa_services market history --live --model fam --start-1d 1900 --start-60m 30` | close+15; every 60 min 10:45-close | trading |
| `market_splits` | `osa_services market splits --live` | 02:15, 08:45, 19:45 | trading |
| `market_runners` | `osa_services market runners --live` | 09:25, 09:27 | trading |
| `market_history_tam` | `osa_services market history --live --model tam --start-1d 600 --start-60m 30` | 02:25, 19:55 | trading |
| `market_history_fam` | `osa_services market history --live --model fam --start-1d 1900 --start-60m 30` | 20:55 | trading |
| `sip_gather` | `osa_services sip gather --live --run --charts` | every 5 min 04:00-20:05 | trading |
| `sip_plan` | `osa_services sip run --latest --charts` | every 5 min 04:00-20:05 | trading |
| `sip_core_lists` | `osa_services sip cores --latest` | every 1 min 04:00-20:10 | trading |
| `sip_validate` | `osa_services sip validate` | 05:32 | trading |
| `sip_validate_close` | `osa_services sip validate --close` | close+35 | trading |
| `sip_session_scores` | `osa_services sip session_scores` | every 60 min 05:12-20:12 | trading |
| `sip_chart_retention` | `osa_services sip charts prune` | 20:40 | daily |
| `sip_fast_gainers` | `osa_services sip fast-gainers` | every 5 min 04:00-20:00 | trading |
| `hold_tam_full` | `osa_services hold tam run` | 03:00, 20:30 | trading |
| `hold_tam_follow` | `osa_services hold tam follow` | close+10; every 60 min 10:35-close | trading |
| `hold_fam_full` | `osa_services hold fam run` | 21:30 | trading |
| `hold_fam_follow` | `osa_services hold fam follow` | close+20; every 60 min 10:50-close | trading |
| `lists_night` | `osa_services lists night build` | every 30 min 00:00-23:30 | daily |
| `webull_depth_shadow` | `osa broker depth-shadow` | every 1 min 04:00-20:00 | trading |
| `webull_watchlist` | `osa broker watchlist` | every 1 min 04:00-20:15 | trading |

Production also runs the private hold core's plan runs (A103); they are not in the public job list. The standby
jobs (`standby_check`, `standby_settings`, [Standby](standby.md)) are in the list but run
`automate/osa_standby.sh`, which is not in the public tree. The older program's process check and
stale list alarm are `job_check` and `list_check` (A419, [Health and alerts](health_alerts.md)).
