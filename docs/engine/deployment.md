# Deployment on a cloud server

How to run the C++ engine on a generic Linux cloud server: the packages, the build, a service user, the data
folders, scheduling through the manager, logs, updates and rollback. No provider, host or address is assumed.

Python twin: [Operations](../operations.md)

## The shape of a deployment

One server runs one engine: one manager process (`osa manager`) under one service user, with one data root. The
manager starts every scheduled job itself; the only system scheduler entries are the two that keep the manager
running. `osa manager run --group rules|ai` splits the rules cores and the AI cores into two processes (stop and
status with no group: both; [Manager and jobs](manager_jobs.md)). A second server can be a standby (it receives the
memory databases by replication and a copy of the files; see [Memory and replication](memory_replication.md) and
[The standby computer](standby.md)).

## 1. The server

* A current 64-bit Linux with the system packages of [Install and build](install_build.md).
* Enough disk for the data root: the day folders, logs and, when used, the replay archive (its cap is 150 GB).
  The readiness check warns under 25 GB free and fails under 10 GB.
* The clock synced (chrony or systemd-timesyncd). Every schedule is US Eastern time and follows the market
  calendar, whatever the server's own time zone.
* Outbound HTTPS only to the data providers and broker APIs the engine is configured for; no inbound port is
  needed by the engine.

## 2. A service user

Create an unprivileged user that owns the checkout and the data root, and run everything as it:

    useradd --create-home --shell /bin/bash osa
    sudo -iu osa

The engine needs no root rights. Keep the data root's `etc/` and `brokers/` readable by this user only
(`chmod 700`); the live limits file and the broker log are written mode 600.

## 3. Source and build

As the service user, check out the source tree in the service user's home and, from inside its `osa_prod/` folder, build and run the whole
suite:

    automate/osa_build.sh

Install only a tree whose suite passed. With several servers, build on one and copy `cpp/bin/` (see
[Install and build](install_build.md) "Build once, copy the binaries").

## 4. The data folders

Every path comes from the environment; nothing is hard-coded. Set them in the service user's profile (and in the
environment of the scheduler lines below):

| Variable | What |
|---|---|
| `OSA_PROD_DATA` | the data root: everything the engine writes |
| `OSA_DATA` | the older stock program's data root, read only (only while it still runs beside the engine) |
| `OSA_OOA_DATA` | the options project's shared files, read only (the options lean, the readiness check) |
| `OSA_REPO` | the checkout the manager runs its programs, cores, `etc/` and prompts from |
| `OSA_LAG_SEC` | how long after a minute ends the manager trades it (default 75) |
| `OSA_ARCHIVE` | the replay archive's folder ([Retention and the replay archive](retention_replay_archive.md)) |

Then make the running copies of the reviewed files:

    mkdir -p $OSA_PROD_DATA/etc $OSA_PROD_DATA/cores
    cp ../etc/jobs.json ../etc/health.json $OSA_PROD_DATA/etc/     # from inside osa_prod/
    cp -r ../cores/* $OSA_PROD_DATA/cores/

The repository's `etc/` and `cores/` are the reviewed copies; the manager runs what is under `$OSA_PROD_DATA`. With no
`$OSA_PROD_DATA/etc/run_cleanup.json` the replay archive removes nothing more (`remove_copied_runs`,
`remove_checked_days` off; `automate/osa_replay_archive.sh cleanup-list` names what would go and writes nothing). Every
other file and what its absence means: [Configuration](configuration.md).

## 5. Keys

No key is ever in a file of the repository, a command line or a log. Keys live in an encrypted key store and are
loaded into the environment of the one process that needs them; `osa broker check` and `osa_services market keys`
print the key names each part needs (never a value). Keep the key store's unlock out of the data root.

## 6. Scheduling

The manager is the scheduler. The system scheduler holds two lines for it, for example in the service user's
crontab:

    @reboot   /path/to/osa_prod/cpp/bin/osa manager ensure >> $OSA_PROD_DATA/logs/osa_manager_cron.log 2>&1
    * * * * * /path/to/osa_prod/cpp/bin/osa manager ensure >> $OSA_PROD_DATA/logs/osa_manager_cron.log 2>&1

`ensure` starts the manager when it is not running and does nothing when it is (it holds `var/manager.lock`). It is
also the watchdog: it restarts a hung manager and sends the phone alerts when the manager cannot
([Health and alerts](health_alerts.md)). With a node gate (`DRTRADE_GATE`) it starts a manager only on the computer
the gate names.
A systemd service that runs `osa manager run` with `Restart=always` works the same way. Every job, its times and
its switch are in `$OSA_PROD_DATA/etc/jobs.json`; all ship off. Turn them on a group at a time
([Manager and jobs](manager_jobs.md)).

## 7. Logs

| Path (under `$OSA_PROD_DATA`) | What |
|---|---|
| `logs/osa_manager.log` | the manager's own log |
| `logs/osa_manager_cron.log` | the `ensure` lines' output |
| `logs/jobs/<name>.log` | each job's output |
| `logs/old/` | rotated logs (gzip) |
| `var/alerts.jsonl` | every alert, one line each ([Health and alerts](health_alerts.md)) |
| `var/manager_status.json` | the manager's state, written every cycle (two managers: also `var/manager_ai_status.json`) |

The phone gets the alerts that need the owner; the cockpit's alert log shows all. The job `memory_backup` also packs
the settings (`etc/*.json`, the core presets, the registry, the core files) into `backup/settings/<day>.tgz` each day.
The jobs `log_rotate`, `archive` and `log_purge` keep the logs and old day folders in bounds
([Retention and the replay archive](retention_replay_archive.md)).

## 8. Health of a running server

    osa manager status        # running, each core's day, the jobs, the health flags
    osa ready --print         # the readiness check, writing nothing
    osa_services providers check  # each data service on its paid primary or not
    osa audit verify --all    # the audit trail's hash chain

## 9. Updates and rollback

The production install runs two operator scripts that are not in the public tree: a release gate, run in a clean
checkout of the commit to install (it builds, runs the full suite, counts the crontab's engine lines before and after,
and writes `cpp/build/release_gate/<commit>.ok`), and an install script that takes the gated checkout, shows what it
would do, and with `--run` backs up and swaps the binaries (sha256 checked), fast-forwards the live checkout and lets
cron's `ensure` line start the manager again; it prints its own undo line. The steps by hand:

1. Pull the new source into the checkout (or a second checkout beside it), build and run the whole suite.
2. Stop the manager between sessions, preferably after the day end (`osa manager stop`). A stop in the day is
   safe: a restart replays each core's day from its `inputs.jsonl`. A core whose replay differs keeps the journal
   it had (alert `replay_diverged` naming the first differing fill, `replay_pinned`; the replay is kept in the day's
   `restarts/` folder, and `OSA_PIN_REPLAY=0` keeps the replay instead). In a pinned journal a
   ticker whose entry had ended unfilled before the restart (expired, cut off at the last entry time, broken, halted)
   stays done, as in the run that never restarted (the `replay_pinned` note lists them as `done`;
   `reenter_after_unfilled` true and a halt still allow the entry again), and a core that places its own exits keeps
   its working protective stop and target.
3. Switch the checkout (or the `OSA_REPO` it points at) to the new tree, copy any changed reviewed config into
   `$OSA_PROD_DATA/etc/` by hand, and let `ensure` start the manager on the next minute.
4. Check `osa manager status` and `osa ready --print`.

The programs read the checkout they sit in: `$OSA_REPO` if set, else the checkout above their `cpp/bin` (when its
`etc/` is there), else the build path compiled in. `cpp/bin/osa repo-dir` prints which (`<path> env|program|build`),
so binaries built in a worktree and copied into the live checkout read the live checkout.

To roll back, point back to the previous checkout and its binaries; the data root's formats only grow, so an older
build reads it. Config changes never need a restart: edit the file and the next cycle uses it.

## 10. Before any real order

As shipped every core is virtual and no broker call can be made. Paper and live need the owner's limits file, a
promotion record, the owner's switch and the broker network switch, in that order
([Brokers and the live path](brokers_live_path.md)).
