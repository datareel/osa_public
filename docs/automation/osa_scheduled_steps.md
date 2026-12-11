# OSA scheduled steps (one-shot operations steps from cron)

`automate/osa_scheduled_steps.sh` runs one-shot operations steps (resume paper trading at 03:30, a preflight at
03:23, a report after the close) from the **system crontab**. Nothing personal asks for may depend on a chat session's
in-memory scheduler: on 11/11 an approved 03:30 paper-trading resume was lost when a session restarted. A step
queued here is a record in a durable file; the every-minute cron line runs it once, on the active node.

Code: `python/osa_sip/osa_sip/scheduled_steps.py` (queue, runner, status rows; stdlib, Python 3.6+), the step
library `automate/osa_steps/*.sh`, tests `automate/tests/run_osa_scheduled_steps_tests.sh` (offline).

## Commands (times are US Eastern)

```
osa_scheduled_steps.sh add --at "YYYY-MM-DD HH:MM" --step NAME [--args "..."] [--note TEXT]
                           [--late-ok MIN] [--timeout SEC] [--by NAME] [--dry-run]
osa_scheduled_steps.sh list [--all] [--json]       pending, running and the last 7 days (--all: everything)
osa_scheduled_steps.sh cancel ID                   a pending step only
osa_scheduled_steps.sh status [--json]             pending, the last 24 h, and the check rows
osa_scheduled_steps.sh steps                       the step library with each step's late_ok / timeout
osa_scheduled_steps.sh run [--dry-run]             cron, every minute
```

Examples:

```
A=~/git/osa_public/automate
# Thursday: preflight at 03:23, then resume paper at 03:30 (remove the #HALT_1110# prefixes)
$A/osa_scheduled_steps.sh add --at "2026-11-12 03:23" --step preflight --args "--expect-halt 2" --note "before the resume"
$A/osa_scheduled_steps.sh add --at "2026-11-12 03:30" --step resume_paper --args "--tag 1110 --cores personal,candles,news_trader" --note "personal OK 11/11"
$A/osa_scheduled_steps.sh list
$A/osa_scheduled_steps.sh run --dry-run          # what would run now
$A/osa_scheduled_steps.sh cancel 2
$A/osa_scheduled_steps.sh add --at "2026-11-12 16:20" --step report --args "ctl-stats"
```

`add` refuses an unknown step, a time in the past, the same step already queued for the same minute
(`--allow-duplicate`), and a switching step (resume_paper / halt_paper) whose time is inside a no-switch window.
`add --dry-run` prints the record and writes nothing. To test what a step would do, queue it with
`--args "--dry-run ..."` or run the step script itself with `--dry-run`.

## Files

| what | where |
|---|---|
| the queue | `$OSAetc/osa_steps/steps.json` (atomic replace under the queue lock) |
| each run's result | `$OSAetc/osa_steps/results/<id>.json` (status, rc, start, end, host, summary) and `<id>.log` (stdout + stderr) |
| a step's summary | `$OSAetc/osa_steps/results/<id>.summary.txt` |
| the event log | `$OSAetc/osa_steps/runner.log` (added / running / done / failed / missed / cancelled, one line each) |
| the halt record | `$OSAetc/osa_steps/halt_record.json` (written by halt_paper, read by resume_paper) |
| crontab / record backups taken by steps | `$OSAetc/osa_steps/backups/` |
| the locks | `$OSAvar/osa_steps/steps.lock`, `run.lock` (node-local) |
| the cron log | `$OSAlogs/osa_scheduled_steps_cron.log` (the last minute only; the history is runner.log) |

**Why etc/**: var/, proc/ and logs/ are temporary and node-local (not backed up, not mirrored). `$OSAetc` is
durable and in the DRCM mirror, like the manager switch files and config. The queue is therefore also on the backup
standby: only the node the gate allows runs it (see below). The repo ships no queue: **empty by default**.

Each step record: `id`, `time` (ET) + `ts`, `step`, `args`, `note`, `added_by`, `added`, `late_ok`, `timeout`,
`status` (pending | running | done | failed | missed | cancelled), and after a run `start`, `end`, `rc`, `reason`.

## Run rules

- **Once.** pending -> running -> done | failed. A failed step is **never re-run automatically**; queue it again by
  hand after looking at `results/<id>.log`.
- **Missed.** A step still pending more than **10 minutes** (+ its `late_ok` minutes) past its time is **not run
  late**: it is marked `missed` (the machine was down, cron was paused by osa_update.sh, the runner line was not
  installed). `late_ok` comes from `--late-ok`, else the step's `# STEP_LATE_OK=` line: resume_paper, halt_paper and
  preflight 0, report 30.
- **Lock.** One runner at a time (`run.lock`, non-blocking): a minute that overlaps a running step exits at once.
  Due steps run one at a time, oldest first; a step waiting behind a long one is still subject to the missed rule.
- **Timeout.** `--timeout`, else `# STEP_TIMEOUT=` (resume / halt 900 s, preflight / report 600 s): the step's
  whole process group gets SIGTERM, SIGKILL 15 s later, and the step fails with rc 124.
- **Interrupted.** A step found `running` while no runner holds the lock (the machine went down under it) is
  marked `failed` (interrupted), never re-run.
- **Node gate.** `run` asks `DRTRADE_GATE` (automate/drtrade_node_gate.sh) like the cron lines do (the cron line
  asks it too). On a node it refuses (the standby, a failback pending) nothing runs and nothing is marked.

## The steps (automate/osa_steps)

Every step takes `--dry-run`, is idempotent (a second run finds nothing to do and passes) and logs what it does.
Shared helpers: `automate/osa_steps/_lib.sh`.

### resume_paper `[--tag TAG|all] [--cores a,b|all|none] [--wait SEC]`

a. back up the crontab; b. remove the `#HALT_<tag># ` prefixes (default every tag): the lines are printed first
(the dry run of the edit), then a guarded edit installs it: only those lines may change, each must be an
open_stock job line once un-halted, and the installed crontab is re-read and compared; c. verify the HALT count is
0; d. remove `cores/<name>/var/managers.off` for **exactly** the dev cores that were on before the halt (below);
e. stop the dry_run trader manager if it runs; f. `osa_trader_manager.sh --mode paper ensure` (not run when an
earlier part failed); g. wait for the paper manager's pid, then the read-only flat check
`osa_trader.sh check --mode paper`: 0 positions, 0 open orders at the broker, kill switch clear; h. a summary.

**Which dev cores come back on.** halt_paper writes `$OSAetc/osa_steps/halt_record.json` (tag, time, host and the
cores that were ON: no managers.off). resume_paper with no `--cores` turns on exactly that set, nothing more, so a
core kept off on purpose stays off; a recorded core that no longer exists is skipped with a warning; after a
successful resume the record gets `resumed` (a second resume is then a no-op). It **refuses** (exit 2, nothing
changed) when:

- there is no record (the halt was made by hand): the message names the cores that have managers.off now;
- the record was already used by a resume and the crontab has `#HALT_` lines again (a later hand halt);
- `--tag X` is not the record's tag.

`--cores NAME,NAME` always overrides (no record needed); `--cores none` turns no core on; `--cores all` removes every
managers.off (only when that is really meant).

Example, the 11/11 halt (made by hand, so there is no record): the cores ON before it were personal, candles and
news_trader; china_timing and claude_ai were already off and must stay off. Its resume is therefore queued with the
list:

```
osa_scheduled_steps.sh add --at "2026-11-12 03:30" --step resume_paper --args "--tag 1110 --cores personal,candles,news_trader"
```

### halt_paper `[--tag TAG] [--cores a,b|all|none] [--wait SEC] [--allow-open]`

The reverse: a read-only flat check (refused with positions or open orders unless `--allow-open`), back up the
crontab, prefix the active `osa_trader_manager.sh --mode paper ensure` lines with `#HALT_<tag># ` (default the
day, MMDD; guarded edit), drain and stop the paper trader manager (`stop --wait`, default 300 s), write the halt
record (the dev cores ON now; an older record is kept in `backups/`; a second halt with the same tag keeps the
first record), and `osa_core.sh managers stop NAME` (managers.off) for the dev cores.

Both switching steps **refuse** inside **03:50-04:15, 09:25-09:35, 15:50-16:05 and 19:50-20:05 ET**, while
osa_update.sh has cron paused, and on a node the DRCM gate refuses (exit 2).

### preflight `[--expect-halt N] [--expect KEY=VALUE]... [--remote REMOTE] [--managers "..."] [--no-ctl]`

Read-only PASS / WARN / FAIL / INFO table: the checkout is on main and equals the git server's master (`git ls-remote`), the
manager switch files say cpp (osa_sip_manager, osa_sip_trader_manager_paper, osa_news_manager) and no
`$OSAvar/osa_manager/*.fallback`, `osa_ctl.sh check`, the `#HALT_` count (FAIL when `--expect-halt` differs), no
`#OSA_PAUSED` line, the runner line, `trade_settings_paper.json` parses with only settings-catalog keys (and the
`--expect` values), no live switch on (trading/live_switches.json), the 1-min load under 12. Exit 1 on any FAIL (the step then shows as
failed in osa_ctl check).

### premarket_ready `[--remedy] [--dry-run] [osa_premarket_ready.sh options]`

The read-only premarket readiness preflight (docs/automation/osa_premarket_ready.md): 18 PASS / WARN / FAIL rows, the
result in `$OSAproc/admin/premarket_ready.json|.txt`, a FAIL fails the step. Late ok 20 min, timeout 900 s.
`--remedy` (the 02:30 run only) runs the crontab ensure line of a manager that is not alive, once, and checks again.
Allowed inside the no-switch windows like `report` (it switches nothing). Queue it at 22:00, 02:30 and 03:30.

### report `NAME [ARGS]`

One named read-only report into the step's log: ctl-check, ctl-stats, ctl-jobs, param-check, process-check (no
upload), trader-status, trader-check, steps-status. `--upload`, `--apply`, `--confirm`, `--force` are refused.

### hot_install `--rev SHA --targets LIST [--dry-run] [--health-wait SEC] [--run-wait SEC] [--idle-wait SEC]`

the owner, 11/11: "We need the ability to fix bug and add features in real time and keep production moving". Installs
a tested commit without halting trading: rebuild only the touched C++ programs in the build clone, swap each one
atomically into cpp/bin (X.new + mv), restart only the affected managers, one at a time, at a quiet moment (no SIP
run, the manager's own run done, outside the no-switch windows; the trader also its next cycle >= 60 s away and
flat or with its exits working), check each one's health and roll everything back by itself when a check fails.
`--mark-tested SHA --note TEXT` is required first; `--rollback BACKUP_DIR` is the one-line rollback the summary
prints; `--targets-table` lists the targets (sip_manager, news_manager, trader:<mode> but live, regression:sip|
sip_trader, hold:tam|fam, core_engine:feed|market|<core>, bin:<program>, none). The twin of osa_prod's step of the
same name. The full description: osa_hot_update.md ("hot_install"). Tests:
`automate/tests/run_osa_hot_install_tests.sh` (offline).

```
A=~/git/osa_public/automate/osa_steps
$A/hot_install.sh --mark-tested 1a2b3c4d --note "run_x_tests.sh 41/41 + parity" --by personal   # required first
$A/hot_install.sh --rev 1a2b3c4d --targets sip_manager,trader:paper --dry-run
osa_scheduled_steps.sh add --at "2026-11-24 10:05" --step hot_install --args "--rev 1a2b3c4d --targets news_manager"
```

A new step: `automate/osa_steps/<name>.sh` with `# STEP_ABOUT=`, `# STEP_LATE_OK=`, `# STEP_TIMEOUT=` (and
`# STEP_NO_SWITCH=1` for a trading switch) lines, `--dry-run`, idempotent, sourcing `_lib.sh`.

## Checks

`osa_ctl.sh check` and the SIP process checker (admin page, the `cron` section) show the same rows:
INFO for each upcoming step; WARN when one is due within 15 minutes and its preconditions look wrong (its time in a
no-switch window, cron paused, no runner line, resume_paper with no `#HALT_` line to remove, halt_paper with no
active ensure line); WARN when steps are pending and the crontab has no active runner line; FAIL for every step
`missed` or `failed` in the last 24 h; PASS "none missed or failed in 24 h" otherwise.

## Install

The every-minute line is in the OSA block of `automate/osa_models_prod2.crontab`:

```
* * * * *  ${DRTRADE_GATE:-~/git/osa_public/automate/drtrade_node_gate.sh} osa_scheduled_steps.sh || exit 0; .../automate/osa_scheduled_steps.sh run &> $OSAlogs/osa_scheduled_steps_cron.log
```

Merge it with osa_update.sh (dry run first, outside the no-switch windows); the halt guard keeps any `#HALT_<tag>#`
line halted through the merge:

```
osa_update.sh update --remote server --crontab automate/osa_models_prod2.crontab --dry-run
osa_update.sh update --remote server --crontab automate/osa_models_prod2.crontab
osa_scheduled_steps.sh status
```

## Rollback

Comment out (or remove) the `osa_scheduled_steps.sh run` line in the crontab: nothing runs, the queue stays as it
is. Pending steps can be cancelled with `cancel ID`. A crontab edit a step made is undone from its backup in
`$OSAetc/osa_steps/backups/` (`crontab FILE` only after checking it still has the OCA lines), or by the reverse
step (halt_paper / resume_paper).
