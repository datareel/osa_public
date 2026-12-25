# Health and alerts

How the engine makes every failure visible: failure streaks, heartbeats, the core watch, one alert file, delivery
of reports to the owner's own programs, and the maintenance script.

Python twin: [Health](../health.md)

## The checks

| Problem | What the engine does |
|---|---|
| a job fails run after run | a job failing `fail_alert_after` runs in a row (the default follows how often it runs) is flagged in `osa manager status` and alerted once; a good run clears it (with `clear_after` N in `jobs.json`, N good runs in a row; failures in between raise no new alert) |
| a restart loses job runs and nobody hears | a cycle whose jobs had due times pass while the manager was not running raises one `jobs_missed` alert naming them (job, first and last time, count; five jobs at most). The first start without `var/scheduler_done.json` only logs them |
| a service hangs while it says it is fine | a service with `heartbeat_file` and `stale_sec` whose file stops changing is flagged, alerted and stopped, so its restart policy starts it again |
| a core refuses every entry for days | from `refusal_check_at` a core with at least `refusal_min` refusals and no placed entry is flagged and alerted |
| a gate refuses entries when its reads fail | a missing or failed input is never a refusal reason by itself |
| noisy alerts on many scripts | one alert path, at most `alert_daily_cap` lines per key per day |
| logs and archives that grow forever | one maintenance script, run by jobs, with fixed retention |
| a reader quietly falls back when a file it reads is missing or old | `osa check --contracts [ROOT]` checks every file other programs read |

## The settings (etc/health.json)

| Key | Default | Range | Meaning |
|---|---|---|---|
| `refusal_check_at` | 11:00 | 04:00-20:00 | from this time a core with every entry refused is flagged |
| `refusal_min` | 20 | 1-100000 | refusals needed, with no placed entry |
| `alert_daily_cap` | 3 | 1-1000 | alert lines per key per day; past it a key is written again once its last line is 4 hours old |
| `loop_warn_sec` | 30 | 1-3600 | a manager cycle longer than this is noted and counted |
| `loop_alert_sec` | 120 | 5-7200 | a cycle longer than this is alerted (`loop_stall`); `osa manager ensure` alerts `loop_hung` when the running manager's status file is older than this |
| `loop_start_grace_sec` | 900 | 0-7200 | no `loop_hung` in the manager's first seconds (the start replays the day) |
| `loop_restart_sec` | 900 | 0, or `loop_alert_sec`-86400 | `osa manager ensure` restarts a manager hung this long; 0 = only alert |
| `late_bars_alert` | 5 | 1-100000 | bars that landed after their minute was traded (`late_bars` in the day summary), alerted once a core and day from this many. A late bar is applied before the next minute, for exits only: a stop or target it reached fills at the price it would have filled at then; it never fills an entry |
| `held_no_bar_min` | 15 | 2-390 | a held symbol with no bar for this many regular-session minutes is alerted once a symbol and day (`held_no_bars:<core>:<day>:<symbol>`, error): its stop and target are not being checked on bars. With `quote_exits` its exits are checked on the feed's quotes instead and the alert says so; a PROD core whose quote reached an exit raises `quote_exit:...` (nothing is sent). A position (a long or a short) carried past its day end because the flatten found no bar raises `carried:...`, and `carried_again:...` when it is carried a second time; an AI core's own overnight hold in virtual raises neither, and its short's first carry raises none |

Per job in `jobs.json`: `fail_alert_after` (1-1000; default 1 for a job with one or two runs a day, 2 for up to 8, else 3), `clear_after` (1-1000, default 1: the good runs in a row that clear a flagged job), and for services `heartbeat_file` with `stale_sec`. The file is
re-read every cycle; a bad one keeps the last good settings and says why in the status.

## The watchdog outside the manager

The manager can say nothing when its own loop hangs or when it dies at each start, and the phone alerts are one of
its jobs. `osa manager ensure` (cron, every minute, a process of its own; `cpp/src/manager/watchdog.{h,cpp}`)
therefore

* **restarts a hung manager**: no cycle returned for `loop_restart_sec`, and the same old status seen for 4 minutes
  (so a computer that slept is no reason). TERM, 10 s, then KILL with its children, except jobs with
  `survive_restart`. At most one restart in 30 minutes and 3 in 24 hours, each an alert (`manager_restarted`); after
  that it only alerts;
* **alerts a manager that keeps ending** (`manager_crash_loop`): started 4 times in 15 minutes;
* **sends the phone alerts itself** in those cases, and when the `alert_push` job has not run for 5 minutes: the same
  run as the job's, one lock, one read position, the same switch.

Its state is `var/manager_watch.json` (`manager_ai_watch.json` for the ai group).

## Is this still the computer that should trade?

Cron asks the cluster's node gate (the program named by `DRTRADE_GATE`) before it starts a manager. The running
manager asks the same program every minute in the background (`cpp/src/manager/node_check.{h,cpp}`). After three
refusals in a row it raises `node_not_primary` (`node_not_primary_ai` for the ai group), sends the phone alerts and
stops as `osa manager stop` does; cron starts it again once the gate allows it. A gate that is missing, fails or
takes over 50 seconds stops nothing, and without `DRTRADE_GATE` nothing is asked. A computer cut off from the
network still counts itself as the primary.

## The job check

`osa jobs check` answers "did the day's jobs run when jobs.json says they should, and are the SIP lists fresh?".
The failure streaks only see a run that ended badly; a job never started, or skipped all day because its last run
hangs, leaves no trace. It reads files only (jobs.json, the manager's log with the day's rotated ones, the lists) and
prints one line per job that is not in order (`cpp/src/manager/job_check`).

* **FAIL**: a job with up to 8 runs a day not run at a due time, or whose last run failed; a frequent job with over a
  fifth of its runs missing; a job skipped more often than run. **WARN**: single missing slots of a frequent job,
  failed runs, slots before the job list last changed. A slot counts 3 minutes after its time.
* **Skipped slots** (`skip_running`): a slot skipped while the job's own run, whose start is in the
  log, is still inside its `timeout_sec` is busy, not failing (a news poll that outlasts its 1-minute slot): it is
  counted (`overlap`) and named in the row, and is no WARN or FAIL by itself. A slot skipped while that run is over a
  minute past its `timeout_sec` (the timeout stop did not end it) is a **stuck run: FAIL** and `job_check:<job>`. A
  skip whose run's start is not in the log (a run adopted after a manager restart) is judged as before: FAIL when
  skipped more often than run or 30 in a row.
* **The check's own row**: `job_check` exits 1 when another row fails; that exit is not counted as a
  failure of `job_check` itself (the failing row is already its own row), so one FAIL does not make every later hour
  fail too. Its exit 2 (jobs.json or the log unreadable) still fails.
* **Lists**: the session's SIP list and the gainers scan, at most 15 minutes old, from 12 minutes after a session's
  start.
* **Job `job_check`** (hourly at :07, before 04:00 for the day before) writes `var/job_check/<day>.json` and `.txt`;
  **job `list_check`** (`--lists`, every 5 minutes in the sessions) looks at the lists only. Alerts:
  `job_check:<job>` (once a day) and `list_stale:<list>` (once while it lasts), both pushed. `--print` writes and
  alerts nothing.

## The alert file

Every alert is one line of `$OSA_PROD_DATA/var/alerts.jsonl`, written by the one alert path:

    {"time":"2026-12-11T10:02:05","day":"2026-12-11","key":"job_fail_streak:fit","level":"warn","text":"...","source":"osa_manager"}

| Key | Raised by |
|---|---|
| `job_fail_streak:<job>`, `service_stale:<job>`, `core_all_refused:<core>`, `jobs_missed`, `loop_stall`, `loop_hung` | the manager's health checks |
| `manager_restarted`, `manager_crash_loop`, `node_not_primary` | the watchdog and the node check |
| `job_check:<job>`, `list_stale:<list>` | the job check |
| `ready_fail:<day>`, `ready_guard:<core>:<day>` | the readiness check |
| `red_day:...`, `red_days_3:...`, `red_week:...`, `review_core:...`, `prod_regime_guard:...` | the day-end report, production core only |
| `provider_fallback:<service>`, `provider_down:<service>`, `provider_failed:news:<source>` | the provider chains (a paid news source failing while the others answered) |
| `feeds_paid_disabled:<chain>` | the feeds registry: a chain left without a paid provider |
| `feed_probe:<day>` | the live feed probe |
| `news_stale_<src>`, `news_failing_<src>`, `news_stale_all`, `market_feed_failing` | the news and market services |
| `news_key_refused_<src>`, `news_quota_marketaux` | the news service: a source whose key is refused, once a day in place of its stale and failing alerts; Marketaux's daily plan used up ([News](news.md)) |
| `provider_partial:<service>` | a paid provider that left symbols out: warn for a few, error for many or a lasting gap ([Data providers](data_providers.md)) |
| `borrow_list:<day>` | the day's broker asset list still missing after `borrow_list_warn_after` ([Brokers and the live path](brokers_live_path.md) "The borrow check") |
| `audit:write_failed` | the audit sink |
| the breaker, the reconcile, a missing resting stop | the LiveGuard |
| `trade_report:not_sent`, the calendar's keys | the trade report, the news calendar |

### Warnings that were failures

Several checks that failed on a small, expected gap now warn, and still fail on a real outage:

* a TAM / FAM full run with a few stocks missing data is a WARN naming them; it fails (exit 2) when over max(2, 2% of
  those analyzed) are missing in one run, or one stock is missing 3 full runs in a row;
* a learning update of a day before the learning database's clean start says "nothing to do" and exits 0;
* a core whose SIP list run scores nothing (before its first hour of volume) waits for its first picks; 12 such runs
  in a row are a FAIL;
* the minute news pass and the fast gainers pass at 04:00 wait for the day's first snapshot / scan for 5 / 10 minutes,
  then fail as before;
* bars refilled when a stock rejoins a list are no late bars (only stocks followed minute by minute count);
* a paid provider leaving a few symbols out (above);
* the every-5-minute archive pass skips quietly (one line, exit 0) when another archive run holds the lock; a lock that
  stays held still fails the nightly run after its 600 s wait.

Counts per key are rebuilt from the file after a restart. The status shows the day's written and suppressed counts.

## Delivery (etc/notify.json)

Alerts stay in the file. Reports meant for the owner's phone and mail (today the trade report) are handed to the
owner's own push and mail programs, named by absolute path in `$OSA_PROD_DATA/etc/notify.json`
(`{"schema": "notify/1", "push": [...], "mail": [...], "trade_report": true}`). The text goes to the program's
standard input, with a time limit. The engine holds no key for these services. With no file nothing is sent and the
report says so.

## Phone alerts (job alert_push)

The FAILs of the alert file go to the phone. The manager makes no network call: the job `alert_push`
(`osa alerts push`, every minute, disabled as shipped) reads `var/alerts.jsonl` from where its last run
stopped (`var/alert_push/state.json`: the file's inode and byte offset) and hands each alert to push to the sender
script `osa_prod/automate/osa_alert_push.sh` (`cpp/src/manager/alert_push`).

* **What is pushed:** every alert of level `error` (the filter is the level, so a new FAIL kind needs no change), and
  the production core's scorecard red alerts. Also, at priority 0, the warnings that a part of the engine stopped
  working: `job_fail_streak:<job>` (not `alert_push` itself), `service_stale:<service>`, `core_all_refused:<core>`,
  `jobs_missed`, `live:<core>:<what>`, `trade_report:not_sent`, `job_check:<job>` and `list_stale:<list>`. Any other
  WARN or info alert stays in the file.
* **Message:** title `OSA`, text `OSA <host>: <LABEL> <HH:MM>: <alert text>` (one line, printable ASCII, at most 250
  characters). Labels: `FEED FALLBACK FAIL`, `FEED DOWN FAIL`, `FEED SOURCE FAIL`, `PAID FEEDS DISABLED FAIL`,
  `FEED CHECK FAIL`, `READINESS FAIL`, `SCORECARD RED`, `JOB FAILING`, `SERVICE HUNG`, `CORE TRADES NOTHING`,
  `JOBS MISSED`, `BROKER`, `REPORT NOT SENT`, `JOB NOT RUN`, `LIST STALE`, else `FAIL <kind>`. Priority 1; a red day at 0.
* **De-duplication and throttle:** a key pushed in the last 30 minutes is quiet (logged); at most 10 pushes an hour,
  the next push saying how many were held back (alerts held back with no push after them are told by one summary push
  as soon as the hour has room); an alert older than 120 minutes when read is logged, not pushed. The alert file's own
  cap (3 a key a day, then one every 4 hours) applies first.
* **Failures:** a failed send is tried again after 1, 2, 4, 8, 16 and 32 minutes, then given up; no key record (exit 2) is logged and not
  retried. Either makes the run exit 1, so a lasting problem becomes the job's failure streak.
* **The switch:** `etc/notify.json` `"alerts_push": true` sends. Otherwise each alert is logged `would push` and the
  read position moves on. `osa alerts push --print` shows what a run would push and records nothing.
* **The sender** reads the key store record `alerts/pushover` at send time through `drsecrets.sh`; the keys go
  through 0600 files in a private temporary folder into the HTTPS POST body, never into an argument, URL, log or
  output. Exit 0 sent, 1 not sent, 2 not configured; `--validate` checks the keys with no notification. It is the
  only file that names the push service's host.
* **Log:** `logs/alert_push.log`. Tests: CTest `alert_push`, `alert_push_cli` (a stand-in curl and key store: the
  push host is never reached).

## The maintenance script (automate/osa_maint.sh)

| Command | What |
|---|---|
| `rotate` | every non-empty `logs/**/*.log` gzipped to `logs/old/` and emptied in place; lines written meanwhile are packed too |
| `archive --days N` | day folders and rotated logs older than N days (default 30) move under `archive/` |
| `purge --days N [--purge]` | lists archive items older than N days (default 180); deletes only with `--purge` |
| `backup [--days N] [--purge]` | a consistent copy of the memory stores to `backup/memory/<today>/`, once a day; keeps N days plus each month's last |

Ages come from the date in the name. The script refuses an unset, relative or root data folder, the home folder,
or a folder inside or around the older program's data; a second run waits on its lock. Exit 1 when something
could not be done, so a failing maintenance job becomes a failure streak like any other.
