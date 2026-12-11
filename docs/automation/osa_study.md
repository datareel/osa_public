# osa_study.sh — studies isolated from production

personal, 2026-11-11: "All studies are put in a container and must not interfere with production or impede any
production fixes or changes."

Every study, analysis, replay or backtest runs through `automate/osa_study.sh`. Fix builds and the targeted tests
for a fix stay outside it.

```
osa_study.sh build-image                       # once (and after a Containerfile change): osa-study:<YYYYMMDD>
osa_study.sh run --name NAME [--rev SHA] [--cpus 2] [--memory 6g] [--net] -- <command...>
osa_study.sh list                              # name, backend, state, cpu %, memory, age, rev, limits
osa_study.sh logs NAME                         # the study's output, then the last 30 guard lines
osa_study.sh stop NAME                         # stop + remove the container/unit and the worktree; out/ stays
```

Example: `osa_study.sh run --name replay1110 -- python3 -m osa_sip.cores.compare --from 2026-11-10 ...`
(the command runs in `/study/out`; `PYTHONPATH=/study/src/python/osa_sip`).

## What a study sees

| Path in the study | Host path | Access |
|---|---|---|
| `/osa_data` (`OSAdata`, `OSA_DATA`) | `~/osa_data` | read-only |
| `/osa_data/trading/webull`, `cores/*/trading/webull` (and alpaca/ibkr/schwab if present) | — | hidden (empty tmpfs): no broker tokens or api settings |
| `/study/src` (`OSA_PUBLIC_REPO`) | `~/osa_data_studies/NAME/src`, a git worktree at `--rev` | read-only |
| `/study/out` (`OSA_STUDY_OUT`) | `~/osa_data_studies/NAME/out` | read-write (the only one) |
| `/tmp` | private tmpfs, 1 GB | read-write |

Never mounted: `~/.config/osa`, `~/.ssh`, `~/.drsecrets`, `~/.config/gxrepl`, `~/.gnupg`, `~/.aws` or any other home
path. The image root is read-only, every capability is dropped, no-new-privileges is set.

`--rev` defaults to `origin/main`; any other rev must be an ancestor of origin/main (merged code only) or the run is
refused. The worktree comes from a bare mirror `~/osa_data_studies/.open_stock.git` (fetched from
`git@git-server:osa/open_stock` at each run), never from the live `~/git/osa_public`.

## Limits

`--cpus 2` (1-4), `--memory 6g` (swap off), `--pids-limit 512`, `nice -n 19` + `ionice -c3` (idle I/O class) inside.
Rootless podman here has the cpu, memory and pids controllers delegated but **not io**, so `--blkio-weight` is
refused by crun; the idle I/O class stands in for the lowest I/O weight.

Network: `--network none` by default. `--net` gives the study a network for data pulls only; the broker hosts
(api.webull.com, api.sandbox.webull.com, api.alpaca.markets, paper-api.alpaca.markets, ...) resolve to 127.0.0.1,
and no key is mounted, so a broker call can't authenticate anyway.

## Production always wins: the guard

`run` starts one guard per study (`osa_study.sh _guard NAME`, nice 19, detached). Every 10 s it:

- **pauses** the study (`podman pause` = cgroup freezer; systemd fallback: `SIGSTOP` to the unit) when the 1-min load
  is over 12 (`OSA_STUDY_MAX_LOAD`) or a SIP run is past its expected time
  (`~/osa_data/var/osa_sip_manager/state.json` `run.start + run.estimate + 30 s`);
- **resumes** it when the load is back to 10 or less (`OSA_STUDY_RESUME_LOAD`) and no SIP run is overdue, after at least
  60 s paused (`OSA_STUDY_MIN_HOLD`, so it does not flap);
- writes `NAME/guard.json` (state, reason, cpu %, memory, limited, checked) and logs every PAUSE / RESUME in
  `NAME/guard.log`; when the study ends it saves the output to `NAME/study.log`, its exit code to `study.json`, and exits.

`osa_ctl.sh check` lists each running study from `study.json` + `guard.json` (no podman call):
INFO `study NAME: running|paused, cpu %, mem, age (backend, cpus, memory)`; WARN when it runs over 6 h, its cgroup
has no cpu/memory/pids limit, or the guard stopped updating (unguarded: `osa_study.sh stop NAME`).

## Backends (checked on primary-host, 2026-11-11)

**podman (default, used here).** Rootless podman 5.8.2, cgroup v2, systemd cgroup manager; the user manager
delegates `cpu memory pids` (`/sys/fs/cgroup/user.slice/user-<uid>.slice/user@<uid>.service/cgroup.controllers`;
`podman info` shows only `[memory pids]` for its own cgroup, so the script reads the user manager's file). Verified in a
container: `cpu.max 200000 100000`, `memory.max 6442450944`, `pids.max 512`, nice 19, ionice idle, network
unreachable, `/osa_data` and `/study/src` read-only, `out/` writable, the webull folder empty; `podman pause` freezes
it and `unpause` resumes.

Two settings are forced by this box:
- This user has **no /etc/subuid range**, so the namespace maps one id: container root = the invoking user
  (`--userns=keep-id` fails). With every capability dropped that root can't override file permissions.
- **SELinux is enforcing** and `~/osa_data` is `user_home_t`: a container (`container_t`) can't read it unless the files are
  relabeled (`:z`), which would change production files. So the study container runs with
  `--security-opt label=disable`. Lost: SELinux container separation. Kept: the user namespace, read-only mounts,
  no capabilities, no-new-privileges, seccomp, no network, no key paths.

Image: `automate/osa_study/Containerfile` — UBI 10 (= RHEL 10, python 3.12, same libstdc++ as `cpp/bin`) with the
live box's pinned pandas/numpy/matplotlib/yfinance/finvizfinance/requests/lxml/bs4/pytz. Built once with
`osa_study.sh build-image` (nice 19, idle I/O, `--cpu-shares 128`); `run` picks the newest `osa-study:<date>` and never
builds. (`osa-build-r9` is the Rocky 9 C++ build image, without the Python packages.)

**systemd fallback** (`OSA_STUDY_BACKEND=systemd`, or auto when the user manager lacks cpu/memory/pids): a
`systemd-run --user` service `osa-study-NAME` with `CPUQuota=200% MemoryMax=6G MemorySwapMax=0 TasksMax=512
IOWeight=10 Nice=19 IOSchedulingClass=idle NoNewPrivileges PrivateTmp RemainAfterExit`, `ReadOnlyPaths=~/osa_data`
and the worktree, `ReadWritePaths=out/`, `InaccessiblePaths=` the key paths and broker folders, `PrivateNetwork=yes`
(unless --net). Verified here too (limits in the unit's cgroup, nice 19, idle I/O, ~/.ssh and trading/webull denied,
src read-only, no network). Lost compared to podman: it runs the host's python and libraries (not the pinned image),
sees the rest of the home folder read-write except the paths listed, and `--net` can't blackhole the broker hosts.

**Neither** (no root here is needed today): if a future node's user manager doesn't delegate cpu/memory/pids, personal
adds, as root:
```
mkdir -p /etc/systemd/system/user@.service.d
printf '[Service]\nDelegate=cpu cpuset io memory pids\n' > /etc/systemd/system/user@.service.d/delegate.conf
systemctl daemon-reload     # then log the user out and in (or reboot)
```
(adding `io` there would also let podman apply `--blkio-weight`).

## Files

`~/osa_data_studies/NAME/`: `study.json` (name, backend, rev, sha, limits, command, started, ended, rc),
`guard.json`, `guard.log`, `guard.pid`, `study.log`, `src/` (the worktree, removed by stop), `out/` (kept).

## Tests

`automate/tests/run_osa_study_tests.sh` — fake podman / systemd-run / systemctl in PATH and a local git "server" repo:
the run flags, refusals (a --rev not on origin/main, bad names/limits), the guard (pause at load 20, hold at 11, resume at
3; pause on an overdue SIP run), list / logs / stop, the osa_ctl rows, the systemd fallback.
`OSA_STUDY_SMOKE=1` adds one real podman run (`python3 -c 'print(1)'`) with the limits read inside, then its cleanup.

## Rollback

`osa_study.sh` is new and nothing calls it from cron; the only change to existing code is the study rows in
`osa_ctl.sh check` (`osa_ctl.study_rows`, read-only). Rollback = revert the merge commit.
