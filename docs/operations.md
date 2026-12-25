# Operations

Running the twin day to day: setting up a data folder, the manager, a trading day, status and health, alerts and the
common checks. As shipped every job is off, every core is virtual and the twin makes no network call.

Production engine: [Deployment](engine/deployment.md)

## Setting up a data folder

The repo's `etc/` and `cores/` folders are the reviewed copies. The running copies live in the data folder:

```sh
export OSA_PUBLIC_DATA=/path/to/data
mkdir -p "$OSA_PUBLIC_DATA/etc" "$OSA_PUBLIC_DATA/cores"
cp etc/jobs.json etc/health.json "$OSA_PUBLIC_DATA/etc/"
cp -r cores/* "$OSA_PUBLIC_DATA/cores/"
```

| File in the data folder | When it is missing |
|---|---|
| `etc/jobs.json` | no jobs |
| `etc/health.json` | the built-in defaults |
| `etc/ready.json`, `etc/providers.json`, `etc/market.json`, `etc/macro_calendar.json`, `etc/charts.json`, `etc/sip_plan.json`, `etc/ticker_cap.json` | the repo's copy is read |
| `cores/<name>/core.json`, `cores/registry.json` | that core does not run; there is no production core |
| `etc/feeds_owner.json` | the stock project owns the feeds, and every fetch is refused (the safe default) |
| `etc/ocacore_site.json` | the site export writes nothing |
| `etc/output_root.json` | the data services write to `$OSA_PUBLIC_DATA/staging/osa_data` |
| `etc/notify.json` | no report sender is configured |

## The manager

```sh
osa manager run       # run it in the foreground (stop with Ctrl-C)
osa manager status    # running or not, and the last status file
osa manager stop      # stop a running manager (TERM)
```

The manager is one process for every core's day and the job list. What it does each cycle is on
[Manager and jobs](manager_jobs.md). A config change never needs a restart: edit a `core.json` (or a file in
`etc/`) and the next cycle uses it.

Two things differ from the engine:

- There is no `osa manager ensure`. The twin starts no background process; run `osa manager run` yourself.
- `osa manager run` starts no job. The twin runs a job only through a spawn function a caller passes in (the tests
  pass a fake one). From the command line every due job is refused and logged, and only the cores trade.

## A trading day

US Eastern times. The cores' times are their settings' defaults; the jobs are the engine's list in `etc/jobs.json`,
all shipped off.

| Time | What |
|---|---|
| 03:00 | TAM full plan run (job `hold_tam_full`) |
| 03:30, 09:00 | the readiness check (job `premarket_ready`). A FAIL raises an alert; it never holds entries |
| 04:00 | pre-market: SIP plan runs every 5 minutes; the SIP and AI cores trade each finished minute, `lag_sec` late |
| 09:30 | the regular session; the rules cores enter from their `regular_entry_not_before` |
| 09:30 | the hold cores' start step: earlier DAY orders expire, splits and dividends applied, the held shares' stops and targets work from the open |
| 09:40 | the hold cores' open step: the first trading pass, new plans adopted, the day's orders placed |
| 09:40 to the close | the hold cores' intraday steps: every 5 minutes the new 5-minute bars fill their orders; TAM passes every 15 minutes (09:50 to 15:50) and FAM every hour (10:35 to 15:35, then 15:50) read the plan book again ([Hold plans](hold_plans.md)) |
| 15:30, 15:55 | the rules cores' last entry (`entry_end`) and flatten (`flatten_at`) |
| 16:00 | the close (13:00 on an early close day; every time follows the calendar) |
| 16:40 | the hold cores' close step: the last bars, DAY orders cancelled, marks, exits for the next open |
| 20:00 | post-market ends: open orders are cancelled. In virtual what is still held is carried to the next session: an AI core keeps its longs; a rules core's long (its flatten found no bar) is sold, and any short is covered, at the next session's first real bar or usable quote (A201). `summary.json` is written |
| 20:30 | TAM full run again; the day-end scoring and the reports |
| 21:30 | FAM full plan run (job `hold_fam_full`) |

An AI core in virtual is not flattened: it carries its long positions into the next session ([AI cores](ai_cores.md)).

## Status and health

| Question | Command or file |
|---|---|
| Is the manager running, and what is each core doing? | `osa manager status` (`var/manager_status.json`) |
| Is anything flagged? | `health` in the status ([Health](health.md)) |
| Is today ready? | `osa ready --print` (writes nothing), or `var/ready/latest.json` |
| What is each data service's state? | `osa_services providers check` |
| Does every core file load? | `osa cores "$OSA_PUBLIC_DATA"`, or `osa check FILE` |
| Is a core's config in use the one on disk? | `cores/<core>/var/status.json` |
| What did a core do today? | `cores/<core>/<day>/journal.jsonl` and `decisions.jsonl` |
| How are the cores doing? | `osa report daily` ([Reports](reports.md)) |
| Is the audit trail whole? | `osa audit verify --all` ([Audit trail](audit.md)) |
| Is the kill switch on? | `osa broker status` |
| The trade memory? | `osa memory status` ([Memory](memory.md)) |
| A data service's last runs | `osa_services market status`, `osa_services lists status` |

## Alerts

Every alert is one line of `$OSA_PUBLIC_DATA/var/alerts.jsonl`, written by the one alert path. A key is written
at most a few times a day (`alert_daily_cap`); further raises are only counted.

```json
{"time":"2026-12-11T10:02:05","day":"2026-12-11","key":"job_fail_streak:fit","level":"warn","text":"...","source":"osa_manager"}
```

| Key | Raised by |
|---|---|
| `job_fail_streak:<job>`, `service_stale:<job>`, `core_all_refused:<core>` | the manager's health checks ([Health](health.md)) |
| `ready_fail:<day>`, `ready_guard:<core>:<day>` | the readiness check ([Readiness](readiness.md)) |
| `red_day:...`, `red_days_3:...`, `red_week:...`, `review_core:...` | the day-end scoring, production core only ([Reports](reports.md)) |
| `provider_fallback:<service>`, `provider_down:<service>` | the provider chains ([Data providers](data_providers.md)) |
| `audit:write_failed` | the audit trail ([Audit trail](audit.md)) |
| `ai_rate_limited:<login>` | the AI login's cooldown after a rate limit or overload answer, one per block, off as shipped ([AI cores](ai_cores.md)) |

Nothing delivers an alert anywhere. Read the file, or let a program of your own read it.

## Backups and retention

The engine's maintenance script (log rotation, the archive of old day folders, the memory backup) is not in the
twin. The replay archive, its trim included, is ported: `osa_services archive` (runs, trim, pack, cap, nightly, status)
is a dry run by default and changes things only with `--run` ([Replay archive](replay_archive.md)). The twin's own
retention rules are:

- The SIP chart folders: `osa_services sip charts prune` ([SIP charts](sip_charts.md)).
- The quote poll's day files and the snapshot files keep a set number of files ([Market data](market_data.md)).

Everything the twin writes is under `OSA_PUBLIC_DATA`, so a copy of that folder is a full backup.

## The takeover

In production a one-time script moved the data feeds, the output files and the jobs from the older stock program to
the engine; that step is done. The twin never ports it ([Takeover](takeover.md)). The twin reads the same switch files the takeover writes
(`etc/feeds_owner.json`, `etc/output_root.json`), with one more rule: a handed-over output folder must be inside the
twin's own data folder.
