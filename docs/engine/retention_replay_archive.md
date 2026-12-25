# Retention and the replay archive

Two scripts keep the data root tidy and the replay history safe: `automate/osa_maint.sh` (logs, day folders and
memory backups) and `automate/osa_replay_archive.sh` (the replay archive). Neither changes a source file it
archives, and both print what they would do with `--dry-run`.

Python twin: [Replay archive](../replay_archive.md)

## Housekeeping: osa_maint.sh

The script works only inside `$OSA_PROD_DATA` and deletes nothing unless asked with `--purge`.

    osa_maint.sh rotate  [--dry-run]
    osa_maint.sh archive [--days N] [--dry-run]
    osa_maint.sh purge   [--days N] [--purge]
    osa_maint.sh backup  [--days N] [--purge] [--dry-run]

| Command | What it does |
|---|---|
| `rotate` | each non-empty `logs/**/*.log` is compressed to `logs/old/**/<name>.log.<today>.gz`, then emptied in place (writers keep their open file) |
| `archive` | moves into `archive/` what is older than N days (default 30): `cores/<core>/<YYYY-MM-DD>/` and rotated logs |
| `purge` | lists `archive/` items older than N days (default 180); deletes them only with `--purge` |
| `backup` | the memory stores to `backup/memory/<today>/` (one a day); every folder up to N days old (default 30) and each month's last backup stay; the others are listed, and deleted only with `--purge` |

Ages come from the date in the name, never from file times, so a run is the same on every node. "Today" is the US
Eastern date. `$OSA_PROD_DATA` must be set, absolute, and not `/`, the home folder or another program's data folder;
symbolic links are never followed, moved or deleted. Exit: 0 done, 1 something could not be done, 2 refused.

| Job | Command | When |
|---|---|---|
| `log_rotate` | `osa_maint.sh rotate` | 01:10 daily |
| `log_purge` | `osa_maint.sh purge --days 180` (lists only) | 01:40 daily |
| `archive` | `osa_maint.sh archive --days 30` | 20:30 daily |
| `memory_backup` | `osa_maint.sh backup --days 30` | 20:50 daily |

## The replay archive: osa_replay_archive.sh

The replay archive keeps the SIP run inputs as they were, so a change to a core can be replayed on the days it would
have traded. It reads the older program's data root (`$OSA_DATA`) and the engine's (`$OSA_PROD_DATA`) and
writes only under `$OSA_ARCHIVE/replay` (default `osa_data_archive/replay` in the service user's home).

**The script changes things unless `--dry-run` is given.** Only `trim`, `pack` and `cap` remove anything, and only
inside the archive's SIP run input folders; every removal is a line in `replay/copy.log`.

| Command | What it does |
|---|---|
| `runs [--dry-run] [--min-age-min N]` | copies every SIP run-input stamp of the production root, of the cores a rules core ports, and of the engine's own runs into `replay/sip_run_inputs/<YYYYMMDD>/<core>/<stamp>/` with `SHA256SUMS`, `.done` and `expected/` (the lists that run published: the answer a replay must give). A stamp changed in the last N minutes (default 2) waits. Each pass also copies the TAM / FAM inputs that are overwritten in place, when changed |
| `trim [--day D] [--dry-run]` | applies the retention rule (below) to unpacked closed days |
| `pack [--day D] [--dry-run]` | packs each trimmed closed day into `replay/<Y>/<M>/<D>/sip_run_inputs/<core>.t1.tar.zst` after the checksums and a read-back file count; then the unpacked day is removed |
| `cap [--dry-run]` | the tiers by age and the hard size cap (below) |
| `news [--from D] [--to D] [--dry-run]` | the news store, events, triggers and calendar per day |
| `bars [--day D] [--dry-run]` | closed days of the bar caches, the market feed and the options project's activity files |
| `ledgers [--day D] [--from D] [--to D] [--dry-run]` | closed days of each core's trade ledgers and AI plan files, the engine's own core days, and each core's memory folder |
| `nightly [--dry-run]` | news (last 10 days), bars, ledgers (last 10 days), trim, pack, cap |
| `status` | days, stamps, bytes; paused or cap hit |

A day is closed when it is before today (US Eastern), or today after `close_after` (default 20:10). Archived files
are read-only and may be hard links; a changed source becomes a new dated copy. Every written file gets a line in
`replay/<Y>/<M>/<D>/MANIFEST.tsv`: its sha256, size, archived path, the source's sha256 and path, the time and the
code commit. Below `OSA_ARCHIVE_MIN_FREE_GB` (default 100) of free disk nothing is written and
`replay/PAUSED_LOW_DISK` is made. Exit: 0 done, 1 something failed, 2 refused.

### Retention

`replay/retention.json` (schema `replay_retention/1`; missing means the defaults, a bad file refuses with exit 2):

    {"schema": "replay_retention/1", "close_after": "20:10", "spacing_min": 30, "tier1_trading_days": 30,
     "tier2_trading_days": 252, "cap_gb": 150, "protect_trading_days": 20, "extra_cores": [],
     "decision_events": ["placed", ...]}

| Tier | Age | SIP run-input sets kept |
|---|---|---|
| 1 | up to 30 trading days | the sets a core traded from, one per 30 minutes per core, and the day's last set |
| 2 | up to 252 trading days (a year) | the sets a core traded from, and the day's last set |
| 3 | older | none (news, calendar, bars and ledgers stay) |

"Traded from" means, for each decision in a core's ledgers and each AI plan file, the newest stamp at or before the
decision time and the one before it. For a core that no rules core ports, every archived set may go. Ages count
weekdays.

**The cap:** over `cap_gb` (default 150 GB) the oldest packed days move one tier down, never the last
`protect_trading_days` (default 20). A cap hit writes `replay/CAP_HIT` and a `copy.log` line.

| Job | Command | When |
|---|---|---|
| `replay_archive_runs` | `osa_replay_archive.sh runs` | every 5 minutes, 04:00-20:55, trading days |
| `replay_archive_nightly` | `osa_replay_archive.sh nightly` | 20:30, trading days |

## Replay results are never published

`osa replay` results, backtests and what-if runs are never published to the website; the site export refuses replay
days ([Site export](site_export.md)).

## Tests

`maint_script` and `replay_archive` run each command on scratch roots with a fixed date (`OSA_MAINT_TODAY`,
`OSA_ARCHIVE_TODAY`, `OSA_ARCHIVE_NOW`).
