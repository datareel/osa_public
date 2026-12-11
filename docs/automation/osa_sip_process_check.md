# OSA SIP process checker

`automate/osa_sip_process_check.sh` checks that a day's SIP processing ran the way the schedule says
it should, and says what went wrong when it did not. It reads only what the SIP jobs leave behind
(the process manager's history and config, the run logs, the cron job logs, the archive folders and
the crontab), so it is safe to run at any time, by hand or from cron.

The code is in `python/osa_sip/osa_sip/proc_check.py` (standard library, Python 3.6+, RHEL 8, 9 and
10). The PNG needs matplotlib, so the wrapper runs it with `OSA_PYTHON` (the analyzer's Python) when
that is set. With the plain system `python3` everything but the PNG works.

## Running it

```
osa_sip_process_check.sh                      # today, so far (what is not due yet is INFO)
osa_sip_process_check.sh --date yesterday     # a whole past day
osa_sip_process_check.sh --date 2026-10-23 --days 5
osa_sip_process_check.sh --quiet --upload     # one line per day, then upload for the website
```

| option | what it does |
|---|---|
| `--date D` | the (last) day to check: `YYYY-MM-DD`, `today` (default) or `yesterday` |
| `--days N` | check N days ending with `--date` |
| `--quiet` | one summary line per day instead of the full report |
| `--no-png` | skip the PNG |
| `--color auto\|always\|never` | terminal colors (auto: only on a terminal; `NO_COLOR` turns them off) |
| `--keep-days N` | days of output files kept (default 90) |
| `--crontab FILE` | read the crontab from a file instead of `crontab -l` |
| `--upload` | afterwards upload `~/osa_data/proc/admin` to the website (`osa_admin_upload.sh`) |

Exit code: 0 no FAIL or ERROR (warnings allowed), 1 a FAIL or ERROR was found or the upload failed,
64 bad options.

## Status colors

| status | color | meaning |
|---|---|---|
| PASS | green | the check passed |
| FAIL | bold red | the schedule or a requirement was not met (a missing or late anchor run, a job that did not run) |
| ERROR | red | a processing error (a failed run, a traceback, a failed upload, a job that logged errors) |
| WARN | yellow | worth a look, the data was still produced (a slow run, a missed cadence slot, a rate limit) |
| NO IMPACT | blue | went wrong but was recovered (an upload retried, a ticker skipped, a run stopped for an anchor as designed) |
| INFO | blue | facts (counts, sizes) and checks that are not due yet |

The day's overall status is the worst of FAIL, ERROR and WARN; NO IMPACT and INFO leave it a PASS.

## The checks

The report is organized by date and time: each row has the time of the event it checks (the run, the
job, the anchor), and day-level checks come last.

| category | checks |
|---|---|
| manager | (today) the manager and its supervisor are running, the heartbeat is fresh, it is not paused or draining; the manager log of the day has no crashes, hangs or errors |
| schedule | the **open** run started at 9:30:00, the **close** run at 16:00:00 and the **after-hours close** run at 20:00 (WARN after 60 s, FAIL after `late_minutes`); the open run published within `publish_within_min`; nothing held the run lock at 9:30 / 16:00; the **pre-open / pre-close** runs finished by 9:29:30 / 15:59:30 (and not more than 15 min before); every **cadence window** of the manager config was served (a slot is missed when no run started within its interval plus the run that was going and the retry waits); no two runs overlapped; the first run of the day; (today) a run within the last 45 min inside a window |
| runs | the day's runs by result and profile; each failed run (ERROR), lock-busy run (NO IMPACT) and stopped run (NO IMPACT when stopped for an anchor, ERROR when stopped for `max_run_minutes`, WARN otherwise); runs over 1.5x their expected time |
| run log | every run log is found (live, or rotated to `logs/archive/<YYYYmmdd>/` gzipped); the Finviz Elite token was set; the universe came from Finviz; **the stocks analyzed match the run's profile options** (no more than `--candidates` + `--daytrade-gainers`, at least `--candidates` when the universe has that many); the gainers screen ran for the right session (pre before 9:30, regular, post from 16:00); tracebacks, ERROR lines, rate limits (429), failed or retried uploads, an empty day trade list |
| cron | (today) the crontab has the manager `ensure` lines and no old `run_osa_sip_model.sh` lines, and lines for validate, archive, log rotate and log purge; `osa_sip_validate.sh` ran (5:32 weekdays) and finished without errors; (today) the quote poller ran in the last 15 min and the SIP trader's 15:55 flatten ran |
| archive | every good run has its archived report set (`screeners/sip/reports/archive`, or `archive/history` after pruning); the archive holds no more than `--keep-runs` (60) runs; `osa_archive.sh` ran at 20:30 without errors; (today) the website update stamp matches the last good run, the size of `screeners/sip` and the free disk space (WARN under 10%, ERROR under 5%) |
| logs | `osa_log_rotate.sh rotate` (01:10) and `purge` (01:40) ran and finished with 0 errors; (today) the log folder size, `osa_sip.log` / `osa_sip_manager.log` within their rotation size, no per-run logs or `logs/archive` day folders older than `OSA_LOG_KEEP_DAYS`, no per-run logs from before yesterday left unrotated; one run log per run |

Job times come from the crontab (a plain minute and hour) and default to the production times above
for past days or when the crontab cannot be read. A job checks as FAIL when it has not run 30 min
after its time.

## Output files

All in `~/osa_data/proc/admin/osa_process_checking/sip` (`$OSAproc/admin/...`, or `--out`):

| file | contents |
|---|---|
| `sip_process_check_<YYYYmmdd>.csv` | the check rows: `date,time,category,check,status,detail` |
| `sip_process_runs_<YYYYmmdd>.csv` | one row per SIP run: start, end, minutes, expected, profile, kind, result, exit code, stocks analyzed, gainers, day trade list size, source, errors, log |
| `sip_process_check_<YYYYmmdd>.txt` | the terminal report without colors |
| `sip_process_check_<YYYYmmdd>.png` | the day's timeline (runs by profile colored by result, cron jobs colored by status, cadence windows, anchors), each run's time against its estimate, and the checks by category and status |
| `sip_process_check_index.json` | the days checked, newest first, with their overall status and counts (read by the website) |

Files older than `--keep-days` are deleted.

## Website upload and the admin page

`automate/osa_admin_upload.sh [FOLDER ...]` is the shared upload for everything under
`~/osa_data/proc/admin` (later TAM / FAM checkers can use it too). It uses `osa_upload.sh` (rsync over
ssh with timeouts and retries, `OSA_UPLOAD_*` settings) with `--relative`, so the server gets
`osa_data/proc/admin/<FOLDER>`, outside the web root. Uploads wait for each other (flock).

The website (datareel/websites, `/stocks/osa_admin_page/sip_processing.php`) shows the report only
on the admin page, which has its own `.htaccess` and htpasswd file (see `docs/website/README.md`).
User Login users and the public pages never see it.

## Cron

`automate/osa_models_prod2.crontab` runs it hourly at :07 from 4:00 to 23:00, and at 02:07 for
yesterday and today, after the 01:10 rotation and 01:40 purge have run:

```
7 4-23 * * *  ~/git/osa_public/automate/osa_sip_process_check.sh --quiet --upload &> ~/osa_data/logs/osa_sip_process_check_cron.log
7 2 * * *     ~/git/osa_public/automate/osa_sip_process_check.sh --days 2 --quiet --upload &> ~/osa_data/logs/osa_sip_process_check_cron.log
```

## Testing

```
cd python/osa_sip && python3 -m unittest tests.test_proc_check
```

The tests build a fake `osa_data` with a day of runs simulated by the manager's own planner, then
break it (a late open run, a missed window, a failed run, a profile mismatch, a traceback, a missing
token, the wrong gainers session, missing jobs and archive sets, rotated gzipped logs).
