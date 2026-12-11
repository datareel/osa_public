# OSA premarket readiness (automate/osa_premarket_ready.sh)

A READ-ONLY preflight so the 04:00-20:00 paper trading day starts with confidence. One PASS / WARN / FAIL row per
check, a summary line (`== READY: n pass, n warn, n fail` or `NOT READY`); exit 0 only when no check FAILs, 1 a
FAIL, 64 bad options. Code: `python/osa_sip/osa_sip/premarket_ready.py`; tests:
`automate/tests/run_osa_premarket_ready_tests.sh` (offline, fakes).

```
osa_premarket_ready.sh [--json] [--no-write] [--no-remote] [--no-network] [--no-broker]
osa_premarket_ready.sh --remedy [--dry-run]     # the 02:30 run
osa_premarket_ready.sh --record                 # after each install (on each node)
```

| # | check | FAIL when |
|---|-------|-----------|
| 1 | crontab | a `#HALT_` or `#OSA_PAUSED#` line, the `# >>> / <<< OSA crontab` markers broken, an ensure line (SIP manager, trader paper, news manager, regression sip / sip_trader, core engine, gxrepl, step runner) not active; WARN: a readiness line (22:00 / 02:30 / 03:30 `--alert`) not active |
| 2 | managers | SIP / trader paper / news (+ its osa_ingest child) / regression sip + sip_trader not running, heartbeat over 180 s, not the C++ build, switch file not cpp; core engine feed / main / market not running (main heartbeat), read in DEV's engine folder `$OSA_DEV_DATA/var/osa_core_engine` (never the main root's, production's); any `$OSAvar/osa_manager/*.fallback` |
| 3 | binaries | a cpp/bin md5 differs from this node's install record (`~/.config/osa_ready/install_record.json`) or it is missing (a program not in the record: WARN) |
| 4 | git | HEAD is not the newest `osa-prod-*` tag (`git ls-remote`, nothing fetched) or `<remote>/main`, or a tracked file changed |
| 5 | dev cores | not exactly personal, candles, news_trader on (china_timing, claude_ai off) |
| 6 | paper config | a live switch is on (trading/live_switches.json), or `TradeSettings.load_for_mode(TradePaths(data), 'paper')` raises |
| 7 | Webull paper | `osa_trader.sh check --mode paper` (read-only) fails twice (one retry after 20 s: a check that meets a trader cycle; the row then shows the first error's last lines with ids masked); the 2FA token (`token.txt` line 2) has 24 h or less (no token file = 2FA off: PASS). Its output is parsed in memory, never shown |
| 8 | Finviz token | `FINVIZ_AUTH_TOKEN` does not load from the EPDB (`osa_keys.sh finviz` in a subshell, nothing echoed) |
| 9 | calendar | the holiday list ends before the coming trading day (today before noon, else tomorrow); a weekend / holiday is a WARN, a half day is shown |
| 10 | disk | 10 GB or less free on the osa_data file system |
| 11 | news worker | cpp_worker.py not running or RSS 600 MB or more |
| 12 | step runner | a pending step other than report / preflight / premarket_ready inside 03:50-04:15, 09:25-09:35, 15:50-16:05, 19:50-20:05 |
| 13 | data feeds | Yahoo / Finviz / Alpaca do not answer one HEAD request (curl, 10 s, no key; 429 = WARN) |
| 14 | last runs | the last SIP run or the last paper trader cycle did not finish ok (over 26 h old: WARN) |
| 15 | kill switches | `trading/KILL` or `trading/KILL_paper` exists |
| 16 | replication | the gxrepl client not running / connected, a set not ok or last ok over 10 min (stream lag over 100: WARN); the backup (`ssh backup`, read-only): HEAD differs from <remote>/main or the tree is dirty, gxrepl not running, cpp/bin differs from the backup's OWN install record (a record naming another host, e.g. the workstation's copied by the mirror, never counts; no backup record: WARN `run --record on the backup`, and the newest `~/backups/aws_cpp_bin_*` must match) |
| 17 | C++ choice | on either node a `*.fallback` marker, or a manager whose switch file says cpp has a `.choice` not starting with cpp (a `.choice` without a switch file, like the old dry_run one, is ignored) |
| 18 | program files | on either node a running manager, core engine process, osa_ingest or gxrepl whose program file changed under it: exe `(deleted)` or the file's ctime after the process start (11/11 13:32: an in-place copy into cpp/bin crashed every manager) |

Result: `$OSAproc/admin/premarket_ready.json` + `.txt` (`--no-write` skips); `proc_check.py` shows it as the
"premarket readiness" row (its verdict within 12 h, INFO when older or missing).

**--remedy** (02:30 only): when check 2 FAILs, each manager that is not alive gets the command of its own active
every-minute crontab ensure line run once (with the crontab's variables, so the node gate applies as in cron); a
manager whose line is halted or missing, or any manager while osa_update.sh has cron paused, is never started.
Nothing else is stopped, restarted or edited. Then check 2 runs again (up to 45 s) and both results are reported.

**--record** writes this node's install record, `~/.config/osa_ready/install_record.json` (`OSA_READY_RECORD`
overrides): the md5 of every regular file in cpp/bin, git HEAD, host and time (the previous record moves to
`~/.config/osa_ready/backups/`). Run it after every install, on the workstation AND on the backup (the backup gets the
workstation-built binaries by rsync, never builds). It is node-local, outside osa_data, on purpose: the DRCM mirror copies `$OSAetc` from the workstation to
the backup with `--delete`, so a record under `$OSAetc` on the backup would be the workstation's (11/11: "AWS cpp/bin: 19 md5
differ") and the backup's own would be deleted. A record under `$OSAetc/osa_ready/` (the .35 / .36 installs) still counts
on the host it names.

Schedule (since 11/13): permanent lines in `automate/osa_models_prod2.crontab`, inside the OSA block, so nobody has to
queue them every evening (11/12 the one-off steps were not queued and the runs were missed):

| When | Line | Prepares |
|---|---|---|
| Sun-Thu 22:00 | `osa_premarket_ready_cron.sh` (`--alert`) | the next trading day |
| Mon-Fri 02:30 | `osa_premarket_ready_cron.sh` (`--alert`) | today |
| Mon-Fri 03:30 | `osa_premarket_ready_cron.sh` (`--alert`) | today |

Two lines (`0 22 * * sun-thu` and `30 2,3 * * mon-fri`: the crontab's comment budget, see below). Each line is gated (`${DRTRADE_GATE:-~/git/osa_public/automate/drtrade_node_gate.sh} osa_premarket_ready.sh || exit 0`, the active node only) and runs
`automate/osa_premarket_ready_cron.sh`: one `flock -n $OSAvar/osa_premarket_ready.lock` (a slow run never overlaps
the next), `timeout 900` (a hung run cannot hold the lock and silently skip the later runs), `nice -n 19`,
`osa_premarket_ready.sh --alert`. The wrapper is never silent: a timeout (exit 124), a run skipped because the lock
is held (exit 75) or any exit other than 0 / 1 sends an email (osa_alert_mail.sh) and a push (osa_alert_push.sh):
"OSA readiness did not complete on <host> at HH:MM (timeout|lock held|exit N)". Exit 1 is a normal FAIL, alerted by
`--alert` itself. Logs: `$OSAlogs/osa_premarket_ready_{2200,0230,0330}_cron.log`. `--alert` only: no `--remedy` in cron (design rule 11/13); a
`--remedy` run stays a by-hand or one-off step choice (`osa_scheduled_steps.sh add --step premarket_ready --args
"--remedy"`). Do not also queue premarket_ready steps at these times (the step runner is outside the flock: it would
run twice).

**Holidays:** the cron lines do not skip market holidays (no cron-side calendar helper; check 9 reads the calendar).
A holiday run is harmless: the preflight is read-only, check 9 shows the holiday as a WARN, and an `--alert` is sent
only on a FAIL. Check 1 WARNs (never FAILs) when one of the three lines is not active in the installed crontab.

cronie refuses a crontab with a run of more than 32,768 bytes of comments and blank lines (MAX_GARBAGE), and
osa_update.sh's pause step comments out every OSA job line, so the readiness lines are two, their notes live in
`osa_models_prod2.crontab.notes`, and an active env line `OSA_BLOCK_SPLIT=1` mid-block (kept by the pause) splits the run.

**On the backup after a takeover:** the same lines run from `/etc/cron.d/osa_oca_failover` (DRCM resource osaoca), built by
`automate/make_failover_crontab.py` from this template and open_crypto's (gated job lines only; the workstation-only
gxrepl ensure / stall-check lines are left out: the backup runs its replication copy hubs from its own user crontab).
The ssh peer of checks 16-18 is node-aware: `backup` from the workstation, `primary-drcm` on the DRCM backup
(BACKUP_FILESYSTEMS_HOST in `/etc/drcm/my_cluster_conf/my_cluster_info.sh`, else ip-172-31-46-68); there an
unreachable peer is a WARN "peer unreachable (failover?)", not a FAIL. `OSA_READY_SSH_HOST` still overrides.
On the backup, check 16's local part checks the gxrepl SERVER (running, server role, sets served); no client
connected is a WARN "no client connected (failover?)", and the peer's client not running is a WARN too.

The lines are installed only with the crontab merge (`osa_update.sh ... --crontab
~/git/osa_public/automate/osa_models_prod2.crontab`), never by this program.
