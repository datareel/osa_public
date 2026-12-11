# osa_data_archive: every archive folder outside osa_data

the owner, 2026-11-16: "create an osa_data_archive dir and move all the archive files there in the same directory
structure", "add any scripts needed to make this automated".

`automate/osa_data_archive.sh` moves every folder named `archive` under `~/osa_data` to `~/osa_data_archive`, in the
same relative path, and leaves a symlink at the old path. Today's code keeps reading and writing `<dir>/archive` through
the link, so new archive files land in osa_data_archive with no code change. That covers the SIP runs, validation and
session scores, `osa_archive.sh`, TAM / FAM, and the dev cores. Both trees are on the same filesystem, so a move is one
rename.

It also moves the paths in the reviewed list `automate/osa_data_archive.list`. That list holds other old data the
website and the trading models don't read: internal research, the pre-11/02 news tree (rebuild input), the stopped dev
cores, replay compare work, studies, old exports and backups (the owner, 11/16: "anything we don't need for the web or trading
models that is archive data should get moved to osa_data_archive"). The listed paths move first, and each gets a link
too. A path joins the list only after a review that nothing live reads it.

| Command | What it does |
|---|---|
| `osa_data_archive.sh status` | archive root size, mirror line present, folders moved / still to move / excluded |
| `osa_data_archive.sh check` | every link points at `<archive root>/<same path>` and resolves (exit 1 otherwise) |
| `osa_data_archive.sh move` | dry run: lists what would move |
| `osa_data_archive.sh move --run` | moves, links, logs to `$OSAlogs/osa_data_archive_<stamp>.log`, then a check |

- **Excluded** (`OSA_ARCHIVE_EXCLUDE`):
  - `var/osa_monitor/archive`: the realtime database's archive, a database that the gxrepl config names.
  - `logs/archive`: rotated logs, purged after 30 days. The backup mirror leaves logs out on purpose.
- **A writer re-created a folder** between two runs: its files are merged into the archive copy. A missing file is
  moved, an identical file is dropped, and a different file is kept beside the original as `.dup_<stamp>`. Nothing is
  overwritten.
- **Backup node:** the DRCM sync list mirrors `osa_data` only, so `move --run` refuses (exit 2) until
  `/etc/drcm/my_cluster_conf/osa_sync_list.sh` has the line
  `RsyncMirror /home/user/osa_data_archive`. Without that line, the next sync would delete
  the backup's copy of the moved archives. `OSA_ARCHIVE_MIRROR_CHECK=off` skips the check on a node without DRCM.
- **Cron:** not scheduled yet (it is in no crontab). The plan is 20:50 daily `move --run`, after `osa_archive.sh` at 20:30,
  node-gated like the other jobs, so a folder a run or the archiver creates is moved the same evening.
- **Rollback** of one folder: `rm <link> && mv ~/osa_data_archive/<path> ~/osa_data/<path>`.
- **Tests:** `bash automate/tests/run_osa_data_archive_tests.sh` (a scratch tree, 47 checks).
