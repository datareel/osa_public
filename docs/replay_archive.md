# Replay archive

The replay archive keeps the SIP run inputs as they were, so a change to a core can be replayed on the days it
would have traded. `osa_services archive` copies each run-input set into the archive and then keeps the archive small
with the engine's retention rules. The twin ports the run-input part of the engine's archive tool: `runs`, `trim`,
`pack` and `cap`.

Production engine: [Retention and the replay archive](engine/retention_replay_archive.md)

**A dry run is the default.** Without `--run` every command prints what it would do and changes nothing. The
engine's script is the other way round: it changes things unless `--dry-run` is given. The twin accepts `--dry-run`
too, and its dry run prints the same text as the engine's, word for word.

```sh
OSA_PUBLIC_ARCHIVE=/path/to/archive osa_services archive trim            # what trim would remove
OSA_PUBLIC_ARCHIVE=/path/to/archive osa_services archive trim --run      # remove it
osa_services archive runs|trim|pack|cap|nightly|status [--run] [--day YYYYMMDD] [--min-age-min N]
```

## Folders

| Variable | What it is |
|---|---|
| `OSA_PUBLIC_ARCHIVE` | required: the archive base; everything is written under its `replay/` folder. The twin never guesses a folder |
| `OSA_PUBLIC_DATA` | the twin's data folder: its own run-input sets, read; each archived set gets an `.archived` marker |
| `OSA_PUBLIC_OSA_DATA` | the stock project's data folder, read only (optional): its run-input sets, archived lists, ledgers and AI plan files |

The archive may not be inside a data folder, and no data folder may be inside the archive; the archive may not be
`/` or the home folder. Each of these is refused (exit 2) before anything is read. A removal goes only to
`replay/sip_run_inputs`, `replay/<YYYY>/...` or `replay/.work`, after the path is resolved: a link that points out
is refused. Links inside a run-input set are never copied, and a set that is a link is skipped. Nothing is ever
removed, moved or changed in a data folder.

## The commands

| Command | What it does |
|---|---|
| `runs [--min-age-min N]` | copies every run-input set of the stock project's production root, of its cores a twin core ports, and of the twin's own (archive folders `v2` for its production core and `v2_<core>` for the others) to `replay/sip_run_inputs/<YYYYMMDD>/<core>/<stamp>/`, with `SHA256SUMS`, `.done` and `expected/` (the stock project's archived lists of that run). A set with a file changed in the last N minutes (2) waits. Identical files of a day become hard links; archived files are read only. A twin set gets `.archived` (the twin's `sip gather` prunes only marked sets while the archive exists) |
| `trim [--day D]` | applies the retention rule to each closed, unpacked day and marks it `.trimmed`. Each removed set is a `copy.log` line. The decision times of a core-day are kept beside its pack (`<core>.decisions.txt`) |
| `pack [--day D]` | checks every set's `SHA256SUMS`, packs each trimmed closed core-day as `replay/<YYYY>/<MM>/<DD>/sip_run_inputs/<core>.t<tier>.tar.gz`, reads it back and counts its files, writes a `MANIFEST.tsv` line, then removes the unpacked day. A day whose sums fail is kept, and each failing file is printed |
| `cap` | moves packs down a tier by age (a tier-1 pack is repacked with only the tier-2 sets; a tier-2 pack goes at tier 3), then checks the size cap: over `cap_gb`, the oldest packed days move one tier down, never the last `protect_trading_days`. A hit writes `replay/CAP_HIT` and a `copy.log` line |
| `nightly` | `trim`, `pack` and `cap` |
| `status` | the unpacked days, the packed core-days, the manifests, the size, and the pause and cap flags |

A day is closed when it is before today (US Eastern), or today after `close_after`.

## Retention

`replay/retention.json` (`replay_retention/1`) holds the rules. A missing file means the defaults; a file with an
unknown key, a wrong kind or a value out of range is refused (exit 2).

```json
{"schema": "replay_retention/1", "close_after": "20:10", "spacing_min": 30, "tier1_trading_days": 30,
 "tier2_trading_days": 252, "cap_gb": 150, "protect_trading_days": 20, "extra_cores": [], "decision_events": []}
```

| Tier | Age | Sets kept |
|---|---|---|
| 1 | 1 to 30 days | the sets a core traded from, the first set of each 30 minutes, and the day's last set |
| 2 | to 252 days | the sets a core traded from and the day's last set |
| 3 | older | none (the day's other archived files stay) |

The sets a core traded from: for each decision of the core's ledgers (the events in `decision_events`, or the
engine's list when it is empty) and each AI plan file, the newest set at or before the decision time and the one
before it, since a run may not have been published when the decision was made. A core no twin core ports keeps no
sets. The ported cores are `production`, the `osa_core` of each `cores/*/core.json` and `extra_cores`.

Ages count weekdays, as the engine counts them, so a holiday still adds a day of age.

## Safety

- Below `OSA_PUBLIC_ARCHIVE_MIN_FREE_GB` (100) free, nothing is written, `replay/PAUSED_LOW_DISK` is made and
  the command exits 1.
- One run at a time: a second `--run` while `replay/.lock` is held is refused.
- A dry run takes no lock, makes no folder and writes nothing.
- Exit codes: 0 done, 1 something failed (the rest still ran), 2 refused.
- `OSA_PUBLIC_ARCHIVE_TODAY` and `OSA_PUBLIC_ARCHIVE_NOW` set the clock for tests.

## Jobs

`replay_archive_runs` (every 5 minutes, 04:00 to 20:55) and `replay_archive_nightly` (20:30) are in
`etc/jobs.json`, both off, with `--run` in their commands ([Manager jobs](manager_jobs.md)).

## How the twin differs from the engine

| Engine | Twin |
|---|---|
| changes things unless `--dry-run` | a dry run unless `--run` |
| packs `.tar.zst` with zstd | packs `.tar.gz` with the standard library (gzip level 9) |
| the archive defaults to a folder in the home folder | `OSA_PUBLIC_ARCHIVE` is required |
| `runs` also copies the TAM / FAM inputs the stock project overwrites; `news`, `bars`, `ledgers` commands; `nightly` runs them too | not ported: `runs` copies the run-input sets only and `nightly` is `trim`, `pack`, `cap` |
| the manifest's last column is the engine's git commit | the twin's version (`version.txt`): the twin runs no outside program |
| `status` prints `du -sh` | `status` prints the size in MB |

## Tests

`python/tests/test_replay_archive.py` builds an invented scene (`tests/fixtures/replay_archive_synth/make_inputs.py`:
invented cores, sets, ledgers and packs). Each dry run's output and exit code equal the engine script's own dry run
on the same scene (`expected/`, made by `make_goldens.sh` with `REPLAY_ENGINE` naming the engine's script, dry runs
only). With `--run` the tests check each tier, the 30-minute buckets, the decisions, the year tier, packing and
reading back, the cap and its protected days, the log lines, the refusals, the pause and the lock.
