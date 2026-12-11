# OSA SIP process manager

`automate/osa_sip_manager.sh` is the one background process that starts the SIP (stocks in play)
runs. It replaces the SIP run lines of the crontab. TAM, FAM, the SIP validator, the quote poller,
the archiver and the SIP trader stay on cron.

## Why not cron

Cron starts a run at fixed times and cannot see what a run is doing. A run normally takes ~7.5 min,
but one can take much longer (the 5:00 run once took 36 min). The analyzer's run lock then makes the
next run exit 3 and do nothing. If that run was the 9:30 open run, the site kept pre-market picks
into the regular session. The manager knows what each run is doing and plans around it.

## Requirements

- Linux (RHEL 8, 9 or 10). It uses `fcntl` locks and process groups. No root and no systemd.
- `python3` 3.6 or newer, standard library only. The system Python is enough. The runs themselves
  still use `OSA_PYTHON` with pandas and the other analyzer dependencies.
- The keys loader (`automate/osa_keys.sh`: the secrets database, docs/automation/osa_keys.md; or `FINVIZ_AUTH`). It is sourced by each run, so a new
  token needs no restart. The token travels only in the environment and never in a command line.

## How runs are scheduled

All times are US Eastern, Monday to Friday, minus the `holidays` in the config. The planner decides
again every 2 seconds:

**Early closes (half days).** On a day in `early_closes` (merged over the built-in NYSE list in
`osa_sip/market_calendar.py`: 2026-11-27, 2026-12-24, 2027-11-26, 2028-07-03, 2028-11-24 close at
13:00, after hours end at 17:00; `null` turns a day off) every window and anchor time keyed to the
close moves: 15:00-20:00 back by 3 hours, 12:00-15:00 becomes 12:00. So the close anchor starts at
13:00:00, the after-hours close at 17:00:00, the five minute close window is 12:00-13:00, the post
windows 13:00-13:30 (5 min) and 13:30-17:00 (30 min). The C++ manager reads the same list
(`cpp/osa_managers/market_calendar.h`). The trader manager, the trader, the SIP list phase, the
process checker and the close-keyed cron lines (`automate/osa_early_close.sh`) use the same rule.
`automate/osa_early_close.sh list` prints the list in force.

1. **Anchor runs start on time.** A run starts at exactly **9:30:00** (open), **16:00:00** (close)
   and **20:00:00** (after-hours close). If a run is still going 30 seconds before the open or the
   close, the manager stops it, so the run lock is free. It sends SIGINT to the run's process group,
   so Python unwinds and releases the lock, then SIGTERM, then SIGKILL. This applies even to a run
   the manager did not start, such as a leftover cron line or a run by hand (`stop_external`). A
   preempted run does not delay the anchor run.
2. **Pre-anchor runs finish just in time.** A *pre-open* run is timed to finish at **9:29:30**,
   which gives the freshest pre-market picks (the list the validator replays). A *pre-close* run is
   timed to finish at **15:59:30**. Each starts at 9:29:30 (or 15:59:30) minus its predicted run
   time.
3. **Cadence runs fill the rest of the day.** The windows match the old crontab: every 30 min from
   4:00, every 15 from 7:00, every 5 from 9:30 to 10:30 (back to back, since a run is longer than
   5 min), every 15 midday, every 5 from 15:00 to 16:30, then every 30 until 20:00. A cadence run
   starts only if it can finish before the next pre-anchor run's start. Otherwise it waits.
4. **Runs never overlap.** There is a 10-second gap between runs. A failed or stopped run is retried
   after 2 minutes, and a busy one (exit 3) after 30 seconds. A run longer than 45 minutes is
   stopped.

### Profiles: full, fast, slim

| profile | analyzer options (after run_osa_sip_model.sh's defaults) |
|---|---|
| full | none (50 candidates, 25 + 10 movers + 10 gainers get bars) |
| fast | `--candidates 30 --daytrade-candidates 15 --daytrade-mover-bars 5` |
| slim | `--candidates 15 --daytrade-candidates 10 --daytrade-mover-bars 3 --daytrade-gainers 5` |

Every finished run is logged in `history.jsonl`. A profile's **expected run time** is the 80th
percentile of its last 8 successful runs. It prefers runs from the same session band
(pre-market / regular / after hours), so one slow outlier is ignored. Until a profile has 3 runs,
its time is scaled from a profile that has them, or taken from `default_minutes` (8 / 5 / 3).

For each run the manager uses the **richest profile that fits** before the next deadline. The
**9:30 open run** must publish within `publish_within_min` (6 min), so it normally runs *fast*.
The 16:00 and 20:00 runs use *full*.

See a day's plan with the current estimates. You can also try what-ifs:

```
osa_sip_manager.sh plan
osa_sip_manager.sh plan --minutes full=12,fast=7,slim=4 --slow 09:15-09:20=20
```

## Seeing what SIP is doing

Each run gets `OSA_SIP_PROGRESS_FILE` and reports its stages there (`osa_sip/progress.py`):
universe, gainers, analyze *i/N* (ticker), bars *i/N*, timing, charts, reports and upload.
`status` shows the stage, progress, elapsed time and an ETA computed from the per-ticker rate.

```
$ osa_sip_manager.sh status
Manager: running, pid 41022, since 10/23 03:58
Run:     pid 51877, fast profile, open (open run at 09:30)
         started 09:30:00, up 2.1 min, stage analyze 22/40 (NVDA)
         expected 5.0 min, ETA 09:35:04 (in 2.9 min)
         log ~/osa_data/logs/run_osa_sip_model_mgr_20261023_093000.log
Expected run time: full 7.6 min, fast 5.0 min, slim 3.1 min
Last run: 10/23 09:21:52-09:29:24 full pre-open: ok (exit 0), 7.5 min
```

## Commands

| command | what it does |
|---|---|
| `start [--foreground] [--no-supervisor]` | start the supervisor and manager in the background. `--foreground` stays attached and logs to the console. `--no-supervisor` runs the manager alone (debugging) |
| `ensure` | process check (cron, every minute): start the supervisor and manager if they are gone, restart them if they are stuck |
| `stop [--wait SEC]` | start no new runs, give the current run SEC seconds, then stop it, then exit |
| `status [--json]` | the manager, the current run, the next planned run and why. Exit 3 when not running |
| `run [full\|fast\|slim]` | a run now (default: the richest profile that fits). It waits only in the 30 s before the open or close |
| `pause` / `resume` | no new runs until resumed. The current run finishes. Survives a restart |
| `stop-run` | stop the current run now |
| `plan`, `history`, `config`, `reload` | simulate a day, list the last runs, print the config, re-read the config |

## Files

Everything is under `$OSAvar/osa_sip_manager` (`~/osa_data/var/osa_sip_manager`), or
`OSA_SIP_MANAGER_DIR`:

- `manager.lock`: flock-held by the running manager (its pid). A second manager cannot start.
- `state.json`: what `status` reads.
- `history.jsonl`: one line per run: start, end, profile, kind, exit code, stage times.
- `control/`: commands for the manager, one JSON file each.
- `config.json` (optional): your settings. Start from
  `automate/osa_sip_manager.config.example.json` in the repo, which documents every setting with its
  default. Keep only the keys you change (the rest keep their defaults), then run
  `osa_sip_manager.sh reload`. A typo in a key name is refused. `osa_sip_manager.sh config` prints
  what is in effect, and `osa_sip_manager.sh plan` shows the day the change gives.
- `heartbeat`: touched on every pass of the manager's loop, checked by the supervisor and `ensure`.
- `supervisor.lock`: flock-held by the supervisor (its pid). `stopped`: written by a manager that
  stopped on request, so the supervisor exits instead of restarting it.
- `progress.json`: the current run's stage.
- `children.json`: the manager's children (pid, process group, /proc start time, tag), as PROD mgr_core.
- `exits.jsonl` / `alert.json`: the bad exits (crash, hang, `hung (ensure)`) and the alert quiet time.

Logs: `$OSAlogs/osa_sip_manager.log` (rotating) and one `run_osa_sip_model_mgr_<stamp>.log` per run.
`osa_archive.sh` purges the latter with the other per-run logs.

## One node runs SIP (the node gate)

Cron asks the DRCM node gate (`automate/drtrade_node_gate.sh`) only when `ensure` starts the manager, so a
manager already running would keep starting runs on the backup standby after the workstation came back, or on
the workstation while the standby's failback copy is pending. The manager asks the same gate
(`drtrade_node_gate.sh osa_sip_manager`) itself, the helper shared with the trader and regression managers
(`manager.ask_gate`):

- Refused (exit not 0, or no answer in `gate_timeout_sec`, 25 s): no run starts (nor the dev cores' managers),
  the decision shows "giving way to the node gate", and `status` shows `Gate: NO RUNS ON THIS NODE`.
- One answer is used for `gate_check_sec` (60 s) and it is refreshed while no run is going, so an anchor run
  (9:30:00, 16:00:00) never waits for a slow standby answer. A run already going is not stopped.
- `gate` = `auto` (default: `<repo>/automate/drtrade_node_gate.sh` when it exists, else no gate, as before),
  a command path, or `""` for none. Off the DRCM cluster the gate always allows; `DRTRADE_NODE_GATE=off`
  skips it.
- `osa_update.sh start|update` starts the SIP and trader managers again only where the gate allows (their
  cron `ensure` lines start them once it does).

## Cron, boot and code updates

### Supervision

`start` runs two processes: a small **supervisor** and the **manager** as its child.

- **Crash:** if the manager exits without being asked to (an exception, a kill), the supervisor
  restarts it within about 2 seconds. A manager that keeps crashing is restarted after 2, 4, 8 ...
  up to 60 seconds.
- **Hang:** if the manager's loop has not touched the `heartbeat` file for `hang_sec` (120 s), the
  supervisor kills it (SIGTERM, then SIGKILL) and starts a new one. It touches the heartbeat itself while
  it restarts the manager (and when it starts one), so cron `ensure` never takes that for a second hang.
- **Children (as PROD kill_orphans):** a crashed or hung manager's children named in `children.json` (a
  SIP run, the night list, a trader cycle, osa_ingest ...) are stopped with their process groups (SIGTERM,
  SIGKILL after 10 s) before the new manager starts, and `stop` stops any it left running. A running
  flatten (`trader:flatten`) is never stopped: it finishes on its own.
- **Stop:** `stop`, or SIGTERM to the manager, is a requested stop. The supervisor exits too. SIGTERM
  to the supervisor stops both.
- **Runs not in the registry keep going:** a run started outside the manager (its own process group,
  not in `children.json`) survives a manager restart. The new manager follows it as "another run" until it
  releases the run lock.
- **Adoption:** if the supervisor is killed, a new one (from `ensure`) adopts the manager that is
  still running instead of replacing it.

`automate/osa_models_prod2.crontab` starts all this with two lines and keeps the old SIP run lines
commented out as a fallback. The second line is the backstop **process check every minute**.
`ensure` starts the supervisor and manager if they are gone. It kills and restarts both if the
heartbeat is stale for `hang_sec` + `supervisor_grace_sec` (90 s), which means the supervisor did not
fix it; then it also stops the manager's children, records `hung (ensure)` in `exits.jsonl` and sends one
alert (mail + text + push, at most one every 30 min) once the new manager is up, as PROD. It does nothing while they are healthy. `status` shows the supervisor and warns when the
heartbeat is stale.

```
@reboot       ~/git/osa_public/automate/osa_sip_manager.sh ensure
* * * * *     ~/git/osa_public/automate/osa_sip_manager.sh ensure
```

The `ensure` is the Python one for every core (11/23/2026: osa_public is Python; the compiled `osa_ensure` fast path
and the C++ managers are osa_prod's only).

`osa_update.sh` (stop / start / update) works with the manager:

- **pause cron:** the two lines above are paused like the other OSA lines.
- **drain:** the manager is told to start no new run. Its current run is waited for (`--wait`)
  like any other job.
- **stop:** the manager is stopped, along with its run if one is still going. The run is not
  recorded as a cron job, because the restarted manager plans its own runs.
- **start:** the manager is started again (unless `--no-restart`, in which case the cron `ensure`
  process check brings it back within a minute).

The SIP trader stays on cron, so the **15:55 flatten** never depends on the manager.
`osa_update.sh` still refuses to pause cron across 15:55 (see its `--force`). The trader's cycles
read whatever `sip_daytrade_top10.csv` the latest run published. The pre-close run (finishing
15:59:30) and the close run (16:00) come after the flatten.

### Going back to cron

```
osa_sip_manager.sh stop --wait 300
crontab -e   # comment out the two manager lines and un-comment the run_osa_sip_model.sh lines
```

## The overnight list (night session, 8 PM - 4 AM ET)

From 20:00 to 04:00 on Sunday to Thursday evenings (not before a holiday morning) the manager runs
`automate/osa_sip_night_list.sh` every `night_list_every_min` (30) minutes and after each news wake
(`news/hot/trader_wake`), never during a SIP run and never starting after 03:50 (so a pass never runs into the
04:00 SIP run), production core only (`night_list_enabled`,
`night_list_timeout_sec`; log `osa_sip_night_list.log`). Each pass (python/osa_sip/osa_sip/night_list.py):

- candidates: the news hot list's explode / up_lot / up_little items fresh for the night (the queue's 20:00
  refresh, or published in the last 24 hours) and the evening's after-hours list and after-hours gainers;
- only stocks Webull trades overnight (its instrument flag, from `osa_trader.sh overnight --mode paper`,
  read-only: the broker keys stay in the trader's wrapper); a stock it can't answer about is left out;
- ranked by the news run probability, then the rating, then the move since the 8 PM after-hours close (the
  Webull overnight quote); levels from the stock's own after-hours bars (Alpaca SIP, Yahoo backup), centred on
  the overnight quote;
- writes `sip_daytrade_top10_night.csv`, `sip_daytrade_night.inc.html` (the website's Overnight tab, run
  stamp phase=night), `charts/sip_daytrade_summary_night.png` (each pick's move from 8 PM, pass by pass,
  20:00-04:00 across midnight) and the night's quotes in `proc/osa_sip/night/<evening>.jsonl` (30 days), then
  uploads the reports folder.

The night trader still trades the news hot list (broker/night.py); the list is what the website and the C++
windows show. Session scores score the night before each day ('Overnight') on that morning's pre-market bars
(04:00-09:30): did the night's picks run by the open. It is its own score card; the combined score stays the
pre-market, day and after-hours sessions (comparable with its history, and final without waiting for the night).

## The 5 minute gainer pickup (fast gainers)

The 11/02-11/06 winner funnel audit found 26 of 95 clear winners analyzed only after their high: outside the
open and close hours the full runs come every 15 / 30 minutes. Between the full runs the manager starts a light
pass, `automate/osa_sip_fast_gainers.sh` (python/osa_sip/osa_sip/fast_gainers.py), every `fast_gainers_every_min`
(5) minutes inside the cadence windows (04:00-20:00), never during a SIP run and not within 5 minutes of a run's
start (that run scanned the gainers itself); production core only, log `osa_sip_fast_gainers.log`.

- A pass is the Alpaca SIP gainers scan only (about 12 snapshot requests and a few 1 minute bar pages; no Finviz
  request, so it adds nothing to the Finviz Elite budget that 429s in market hours). It also refreshes the
  cockpit's gainers / losers files.
- A NEW gainer: in the scan's top 40 by move (`--top`, default the run's gainer cut `daytrade_gainers`), up at least 10 % (`--min-move`; the capped replay of 11/02-11/06 caught 4 of 5 late winners at +10 %, 2 of 5 at +20 %) with the scan's $250K
  session $ volume and spread floors, not analyzed by the last full run (its input snapshot's symbols,
  `reports/archive/inputs/<stamp>/manifest.json`) and not already woken for in this session.
- A pass that finds one writes `fast_gainers/wake.json` (next to `state.json`, in the manager's folder); the
  planner then starts a full run right away (kind `gainer-wake`, reason "gainer wake"), unless a cadence slot is
  due within `fast_gainers_quiet_min` (4) minutes, the pre-open / pre-close run comes first, or no profile fits
  before the next anchor, and at most `fast_gainers_max_wakes_per_hour` (4) wake runs in any hour,
  `fast_gainers_min_wake_gap_min` (8) minutes apart. A held wake is logged with its names, moves and reason (the
  manager log and `fast_gainers/held.jsonl`) for the evening review. That run analyzes the new names through the normal gainers path (select_symbols' top
  `daytrade_gainers`, the session lists' gainer spots for movers up 20 %+) and the trader reads the lists as after
  any run: pickup = up to 5 minutes + about 2.5 minutes of run.
- Settings: `fast_gainers_enabled` (true; false stops the passes and ignores wakes), `fast_gainers_every_min`,
  `fast_gainers_timeout_sec` (120), `fast_gainers_quiet_min`, `fast_gainers_max_wakes_per_hour`,
  `fast_gainers_min_wake_gap_min`, `fast_gainers_args` (e.g.
  `["--min-move", "0.15"]`); `reload` applies them.

Why a wake and not a run that analyzes only the new names: the C++ part of a run is ~16 s of ~2.3 min, and the
lists are ranked over the whole analyzed pool, so a partial publish needs a second list builder in C++ and in the
Python shadow (and their parity check). The wake gives the same pickup time with no new list logic and costs a
full run only when a new gainer shows up.

### The gainer cut and the run-time estimate

`daytrade_gainers` (the gainer cut) went from 20 to 40 on 11/06: about 20 more names analyzed, ~25 s more a run
(1.24 s a name on the 11/05-11/06 runs). Each history record now keeps the `gainer_cut` its run had (records
without one ran at 20, or at their profile's own `--daytrade-gainers`); the estimator adds
`estimate_sec_per_gainer` (1.24) for each name the current cut has more, so the first pre-open / pre-close runs
after a cut change are started early enough and not stopped at 9:29:30 / 15:59:30. Rolling back to 20
(`"--daytrade-gainers", "20"` in `extra_args`) scales the other way.

## The primary screener and the every_min daily jobs (12/02)

DEV twin of osa_prod's multi-screener change (sip_manager.cpp `refresh_screener`, `DailyJobs`). The production
core's manager reads `<data>/etc/osa_screeners/primary.json` every tick (no restart): its runs use the args of
the primary screener, `<data>/etc/osa_screeners/<primary>.json`, in place of the config's `extra_args` (the gainer
pickup's cut follows). No `primary.json`: `extra_args` as before. A primary that cannot be read keeps what the runs
use now (the last good primary, or `extra_args`), logged once. A dev core's manager never uses it. The screeners and
the screener AI are in [osa_screener.md](osa_screener.md).

A `daily_jobs` entry with `"every_min": N` runs every N minutes instead of at its `"at"` (quietly: only a failure is
logged), and `"all_days": true` runs it on every day, not only market days. The default config has one,
`screener_ai`: `automate/osa_screener.sh ai-tick` every 5 minutes, every day; the tick does nothing unless the
screener AI is due (and nothing at all in a root with no `primary.json`).
