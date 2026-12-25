# Health

The manager's health checks. Each one exists because a job, a service or a core once failed quietly for days. Each
check flags the problem in the manager's status and raises one alert through the one alert path.

Production engine: [Health and alerts](engine/health_alerts.md)

Code: `python/osa/manager/health.py`, `python/osa/manager/alerts.py`, wired into the manager's cycle. Tests:
`python/tests/test_health.py`, `python/tests/test_manager.py`.

## The checks

| Problem | Check |
|---|---|
| A job fails on every run for days | **Failure streaks.** A job failing `fail_alert_after` runs in a row (`jobs.json`, default 3) is flagged (`health.jobs.<name>.fail_streak`) and alerted once. A good run clears it; a job with `clear_after` N (jobs.json) needs N good runs in a row, and failures in between raise no new alert. A start that fails counts as a failed run. |
| A service hangs while it still looks alive | **Heartbeats.** A service with `heartbeat_file` and `stale_sec` whose file stops changing is flagged, alerted once and stopped, so its restart policy starts it again. A fresh start gets `stale_sec` for its first beat. |
| A core makes no trades for weeks because one setting refuses every entry | **Core watch.** A running core with at least `refusal_min` refusals and no placed entry by `refusal_check_at` is flagged and alerted once that day. |
| A gate refuses entries because its input is missing | **A missing input is never a refusal reason by itself.** The cores place an entry with no bar seen yet, the options lean and the news view are absent rather than refusing, and the switches skip a rule whose input is missing. |
| Alerts are noise, sent from many places | **One alert path.** Every alert is one line of `var/alerts.jsonl`, at most `alert_daily_cap` lines per key per day. The counts are rebuilt from the file, so a restart does not reset the cap. |
| A reader in another program falls back to its own fetch when an output file is missing or old | **Contract files.** `osa check --contracts [ROOT]` reports each file other programs read by path when it is missing or too old (below). |
| A news source fails with errors for days | Each news source keeps its own status and backoff, and a failing source is alerted once ([News service](news_service.md)). |

## The contract files

`osa check --contracts [ROOT]` reads, never writes. ROOT defaults to the handed-over output root, else `OSA_PUBLIC_OSA_DATA`.
Exit 1 when any file is missing or stale:

| File | Most age |
|---|---|
| `screeners/sip/reports/sip_candidates.csv` | must exist |
| `screeners/tam/reports/tam_top10.csv` | 26 hours |
| `screeners/fam/reports/fam_top10.csv` | 26 hours |
| `market/inputs/inputs.json` | 26 hours |

A writer in the twin never rewrites a file it did not change, so an old file never looks fresh.

## The settings (etc/health.json)

`$OSA_PUBLIC_DATA/etc/health.json`; missing means the defaults. Re-read every cycle by content hash. Unknown keys
and out-of-range values are refused, and the last good settings stay.

| Key | Default | Meaning |
|---|---|---|
| `refusal_check_at` | `11:00` | when the core watch looks |
| `refusal_min` | 20 | refusals with no placed entry that flag a core |
| `alert_daily_cap` | 3 | lines per alert key per day |

## The alerts file

```json
{"time": "2026-12-11T11:00:30", "day": "2026-12-11", "key": "job_fail_streak:regression_fit",
 "level": "warn", "text": "...", "source": "osa_manager"}
```

Delivery is not part of the twin. A report's messages go to a file outbox ([Reports](reports.md)), and the FAIL
alerts go there too through `osa alerts push` (below).

## Phone alerts (osa alerts push)

`osa alerts push` (job `alert_push`, every minute, off) reads `var/alerts.jsonl` from where its last run stopped
(`var/alert_push/state.json`) and picks the alerts to push with the engine's rules: every alert of level `error`
(a FAIL) and the production core's scorecard red alerts, never a WARN; a key pushed in the last 30 minutes is quiet;
at most 10 pushes an hour (the next one says how many were held back); an alert older than 120 minutes is logged,
not pushed. The text is `OSA <host>: <LABEL> <HH:MM>: <alert text>`, at most 250 characters.

The twin sends nothing and starts no process: each push is one JSON line
`{"kind": "alert_push", "priority": N, "text": "..."}` appended to `var/notify_outbox.jsonl`, for any delivery
program you run yourself. `etc/notify.json` `"alerts_push": true` turns it on; otherwise each alert is logged
`would push` in `logs/alert_push.log` and the read position still moves on. `--print` shows what a run would push
and records nothing. Code: `python/osa/manager/alert_push.py`. Tests: `python/tests/test_alert_push.py`.

## Delivery settings (etc/notify.json)

The engine hands report messages to sender programs named in `etc/notify.json`. The twin loads that file just as
strictly (unknown keys, credential-like keys, a relative program path or a wrong kind refuse the whole file) and
reports what it names, but never runs a sender. Each message is appended to `var/notify_outbox.jsonl` instead.

```json
{"schema": "notify/1", "push": ["/abs/path/to/push_sender"], "mail": ["/abs/path/to/mail_sender"], "trade_report": true,
 "alerts_push": false}
```

## The job check (osa jobs check)

`osa jobs check` (job `job_check`, hourly; `list_check` for the lists only) answers whether the day's jobs ran when
`etc/jobs.json` says they should, and whether the SIP lists are fresh. It reads files only: the job list, the
manager's log with the day's rotated ones, the lists. It writes `var/job_check/<day>.json` and `.txt` and raises
`job_check:<job>` and `list_stale:<list>`, each once while it lasts. Code: `python/osa/manager/job_check.py`.

A slot skipped because the job's last run is still going (`skip_running`) is judged as in the
engine:

- skipped while the job's own run, whose start is in the log, is still inside its `timeout_sec`: the job is busy, not
  failing (a poll that outlasts its 1 minute slot). It is counted as `overlap`, named in the row, and is no WARN or
  FAIL by itself;
- skipped while that run is over a minute past its `timeout_sec` (the timeout stop did not end it): a stuck run, a
  FAIL and `job_check:<job>`;
- skipped while the run's start is not in the log (a run adopted after a manager restart): judged as before, raised
  when skipped more often than run, or 30 in a row.

`job_check`'s own exit 1 (another row failed, which is its own row) is not counted as a failure of `job_check`
itself, so one FAIL does not make every later hour fail too; its exit 2 (the job list or the log unreadable) still
is. Test: `python/tests/test_job_check.py` (`test_a_skip_inside_the_own_timeout_is_no_failure_but_a_stuck_run_is`).

## Warnings that were failures

Several checks that failed on a small, expected gap warn instead, in the twin as in the engine, and
still fail on a real outage:

- **A TAM / FAM full run with a few stocks missing data** is a WARN naming them (exit 0). It is a FAIL (exit 2) when
  more than max(2, 2% of those analyzed) are missing in one run, or one stock is missing 3 full runs in a row. The
  streaks are kept in `var/hold/missing_<model>_<core>.json` for a full run on the default folders only, not for a
  test or a replay with `--out` or `--core-in` (`python/osa/data/hold_data/run.py`, `judge_missing`; test
  `python/tests/test_hold_data_parity.py`).
- **A core's SIP list run that scores nothing** (`osa_services sip cores`, before the core's first hour of volume) is
  "waiting for the first picks": its old lists stay and the job does not fail. 12 such production runs in a row are a
  FAIL and the job exits 1 (`python/osa/data/sip/core_lists.py`; test `python/tests/test_sip_core_lists.py`).
- **The fast gainers pass at 04:00** that runs before the day's first gainers scan is in waits (exit 0) in the first
  10 minutes of the pre-market, then fails on a stale scan as before (`python/osa/data/sip/cli.py`). Like the news hot
  list's first-snapshot wait ([News service](news_service.md)), this is for a live pass: a pass given `--recorded`
  never waits.
- **Bars refilled when a stock rejoins a list.** A stock that left the list and rejoins it is read again with the
  feed's refill of its day; those minutes are not late bars and are not counted or alerted. Late bars of a stock
  followed minute by minute still are (`python/osa/manager/sip_manager.py`; test `python/tests/test_manager.py`,
  `test_late_bars_only_for_stocks_followed_minute_by_minute`).
- **A paid provider leaving a few symbols out** ([Data providers](data_providers.md) "A partial answer").

The learning update before the clean start and the replay archive's lock skip are engine only
([What only the engine does](engine_only.md)).

## Not in the twin

The engine's maintenance script (log rotation, archive, purge) is not ported. The replay archive is
([Replay archive](replay_archive.md)).
