# OSA log rotate and purge (`automate/osa_log_rotate.sh`)

Keeps the OSA log folder (`$OSAlogs`, default `~/osa_data/logs`) clean. Every SIP run (every 5
minutes on a busy day), TAM, FAM, validate, screener, trader and update run writes its own
timestamped log there, so the folder gains hundreds of files a day. This script keeps only today's
logs at the top level, files older ones by day (gzipped), and deletes days past the retention window.

Runs on RHEL 8, 9 and 10 with only the base packages: bash, coreutils, findutils, gzip and
util-linux (`flock`). No root, no logrotate configuration, no Finviz token.

## Commands

| Command | What it does |
|---------|--------------|
| `rotate` | Moves per-run logs (any `*.log` whose name holds a `_YYYYmmdd_HHMMSS` stamp) from before today into `logs/archive/YYYYmmdd/` (the day in the file name) and gzips them. An un-stamped log (for example a `*_cron.log`) bigger than `OSA_LOG_ROTATE_MB` is moved to `logs/archive/<today>/<name>.<stamp>.log.gz`; its job starts a new one next run. |
| `purge` | Deletes `logs/archive/YYYYmmdd/` day folders older than `OSA_LOG_KEEP_DAYS`, plus any per-run log still at the top level past that age (a warning: the rotate job is not running). With `OSA_LOG_ARCHIVE_MAX_MB` set, it also deletes the oldest days until the archive fits (today and yesterday are always kept). |
| `status` | Folder size, file counts, archive days, retention settings, free disk, and the last rotate/purge result line. |
| `all` | `rotate`, then `purge`. |

Options: `--dry-run` (show what would move or be deleted, change nothing), `-h` / `--help`.

Never touched by `rotate`:

- a log any process still has open (checked in `/proc/*/fd`, so a run going past midnight is safe),
- a log changed in the last `OSA_LOG_MIN_AGE_MIN` minutes,
- the logs the Python models rotate themselves: `osa_sip.log`, `osa_tam.log`, `osa_fam.log`,
  `osa_tam_swing.log`, `osa_fam_longhold.log`, `osa_sip_manager.log` and their `.1` .. `.N` backups
  (`OSA_LOG_SELF_ROTATING`),
- anything that is not a `*.log` (for example `osa_tam_runtimes.csv`).

Only files under `$OSAlogs` are ever deleted.

## Settings

| Variable | Default | Meaning |
|----------|---------|---------|
| `OSA_LOG_KEEP_DAYS` | 30 | days of logs kept (minimum 2) |
| `OSA_LOG_ROTATE_MB` | 50 | an un-stamped log bigger than this is rotated (0 = never) |
| `OSA_LOG_MIN_AGE_MIN` | 60 | a log changed more recently than this is left alone |
| `OSA_LOG_ARCHIVE_MAX_MB` | 0 | size cap for `logs/archive` (0 = age only) |
| `OSA_LOG_SELF_ROTATING` | `osa_sip.log osa_tam.log osa_fam.log osa_sip_manager.log osa_tam_swing.log osa_fam_longhold.log` | logs rotated by Python, skipped here |

## Schedule

In `automate/osa_models_prod2.crontab` (US Eastern, every day):

```
10 1 * * *  .../automate/osa_log_rotate.sh rotate &> .../osa_data/logs/osa_log_rotate_cron.log
40 1 * * *  .../automate/osa_log_rotate.sh purge  &> .../osa_data/logs/osa_log_purge_cron.log
```

01:10 and 01:40 sit in the quiet window: the evening TAM (20:30) and FAM (21:30) are done, the
morning TAM starts at 03:00 and the SIP manager's first run at 04:00, and the trader and quote
poller only run in market hours. Rotate and purge share a lock (`logs/.osa_log_rotate.lock`), so a
slow rotate never overlaps the purge; a second run exits 75.

Install the schedule with the usual merge (never a plain `crontab FILE`, which drops the OCA lines):

```
~/git/osa_public/automate/osa_update.sh update --remote server --crontab ~/git/osa_public/automate/osa_models_prod2.crontab
```

`osa_archive.sh` still purges old top-level per-run logs at 20:30; with rotate running there are
none left for it, so the two do not conflict.

## Output (for the SIP process checker)

- Run log: `$OSAlogs/osa_log_rotate_<YYYYmmdd_HHMMSS>.log`, `$OSAlogs/osa_log_purge_<YYYYmmdd_HHMMSS>.log`
  (`osa_log_all_<stamp>.log` for `all`). After the next rotate they are in `logs/archive/YYYYmmdd/` as `.log.gz`.
- Cron log: `$OSAlogs/osa_log_rotate_cron.log`, `$OSAlogs/osa_log_purge_cron.log`.
- Problem lines start `ERROR -` or `WARNING -`.
- The last line starts `Finished at <date>:` and ends `N error(s), N warning(s)`, for example
  `Finished at 10/24/2026 01:10:04 AM EDT: 412 per-run log(s) rotated, 0 large log(s) rotated, 0 error(s), 0 warning(s)`.
- Exit codes: 0 done, 1 something failed, 64 bad options, 75 another run holds the lock.

## Manual checks

```
osa_log_rotate.sh status
osa_log_rotate.sh all --dry-run
zcat ~/osa_data/logs/archive/20261022/osa_sip_run_20261022_093000.log.gz | less
```
