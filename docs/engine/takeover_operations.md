# Takeover operations

`automate/osa_takeover.sh` moves the data feeds, the output files and the scheduled jobs from the older stock
program to the engine in one step, outside market hours. It is a dry run unless the operator passes `--run`, and every
step it takes can be undone with `--undo`.

Python twin: [Takeover](../takeover.md)

## Commands

    automate/osa_takeover.sh                 # dry run: every check, and what each step would do
    automate/osa_takeover.sh --run           # take the steps
    automate/osa_takeover.sh --undo [DIR]    # restore everything from a run's backup folder
    automate/osa_takeover.sh --feed-test [--window HH:MM-HH:MM] [--volume-vs DAY] [--dry-run]
                                                # a time-boxed takeover of the feeds, always undone
    ... --owner-window-override "REASON"        # with --run, --feed-test or --dry-run: the premarket window (below)

The takeover script is the operator's and is not in the public tree; this page describes what it does.

Each run writes its backup and log under `$OSA_PROD_DATA/takeover/<stamp>/`. Each step is recorded in the audit trail
as a `takeover_step` event ([Audit](audit.md)).

## The steps

1. **Checks.** The engine builds and its tests pass; the readiness and provider checks pass; every gate in
   `$OSA_PROD_DATA/etc/takeover_gates.json` is set; and it is after 16:00 US Eastern on a trading day (any time on a
   non-trading day, or in the premarket window below) with no end-of-day job of the older program running.
2. **Backups** of everything the run changes. Then trade memory is put on the object database and seeded from the
   older program's ledgers, read only, while the older program still runs, so the seed does not lengthen the news gap.
3. **The older program's scheduled work is stopped**: its crontab lines are commented and its processes stopped.
4. **The hand-over.** The feeds owner and the output root switch to the engine, the trade report's delivery is set
   up, the memory stores start on the database, the SIP plan files go to one entry per position, and the engine's
   jobs are enabled (all but `sip_plan`, which `sip_gather` replaces; `feed_probe` included). `etc/notify.json` gets
   `"alerts_push": true`, the switch of the phone alerts ([Health and alerts](health_alerts.md)); `--undo` puts the
   file back. The trade memory seed runs again and adds only
   what was traded since step 2.
5. **The manager starts**, and the AI memories and the SIP outcome store are seeded from the older program's records,
   read only. Each seed runs once; a core seeded already is skipped. A disabled AI core is not seeded, and
   `ai_alt` never is: its memory starts empty when it is turned on.
6. **The website switch**, only when the operator has approved it.

**News must stay covered.** If the engine's first news poll does not come within 120 seconds of the older program
stopping, the takeover undoes itself at once. So does any failed step from the crontab change on: the older program
is never left stopped with the engine half started. A failure before the crontab change changed nothing of the older
program's and is only reported. A failure after the news check leaves the engine running and prints the `--undo`
command.

`OSA_EOD_IGNORE` is a regular expression of job names that the operator has cleared to be stopped mid-run; the
window check lets them pass and the run log names them.

## The premarket window (--owner-window-override)

By default `--run` and `--feed-test` are refused before 16:00 US Eastern on a trading day. With
`--owner-window-override "REASON"` (a one-line reason is required) the window also opens in the premarket:

| US Eastern, trading day | `--run` | `--feed-test` |
|---|---|---|
| 00:00-04:00 | refused (the 03:40 feed probe and the premarket start run then) | refused |
| 04:00-08:30 | allowed if the estimated finish (start + 30 minutes) is by 09:25 | allowed when its `--window` starts at 04:00 or later and ends by 09:00 |
| 08:30-09:25 | refused | as above |
| 09:25-16:00 | refused, even with the override | refused, even with the override |
| 16:00 on, or not a trading day | the normal window | the normal window |

The override opens only the clock; every other check stays. Step 1 shows `ok window: owner override (REASON)` and a
`--run` or `--feed-test` writes one `takeover_step` audit event before it changes anything. A premarket `--run`
differs in three places: the hold cores' start day is the previous trading day (so the 09:40 step adopts last
evening's plans); the feed probe runs once in the hand-over (WARN only), since the 03:40 probe ran while the older
program owned the feeds; and the calendar check looks at this morning's releases. Positions do not carry over: the
engine's SIP day starts empty, so the older program's SIP book should be flat before it is stopped.

## The gates

`$OSA_PROD_DATA/etc/takeover_gates.json` (schema `takeover_gates/1`) is written by the operator, never by the script.
Each gate is `{"done": true, "note": "..."}`:

| Gate | Set when |
|---|---|
| `comparison_clean` | the run comparison against the older program is clean |
| `ports_at_parity` | every port is at parity (contract files byte- or field-equal) |
| `feed_test` | the feed test, with the older program off, passed |
| `news_reliable` | the feed test's back-check found every provider item of the window, with no news gap over 120 s |
| `dry_run_clean` | this dry run has 0 FAIL |
| `website_preview_reviewed` | the website preview was reviewed |
| `outside_review_triaged` | an outside review is done and its findings triaged |

`--run` refuses while any gate is pending; nothing is changed.

## The output root

`$OSA_PROD_DATA/etc/output_root.json`:

    {"schema": "output_root/1", "root": "/absolute/existing/folder", "since": "<ISO time>"}

With no file, the data services write to `$OSA_PROD_DATA/staging/osa_data`, and they refuse to write inside the older
program's data folder. Unknown keys, a relative path or a missing folder refuse the file and keep the staging folder.
The paths a takeover backs up and hands over are listed in `etc/output_paths.txt`.

## Other files the hand-over writes

* **`etc/sip_plan.json`** with `legacy_columns` false: one entry per position ([SIP plan](sip_plan.md)).
* **`etc/notify.json`**: the trade report's delivery, naming the existing push and mail programs by path. They read
  their own keys from the key store; the engine holds none. A file the operator wrote already is kept.
* **`memory/store.json`** set to `oodb`, and each AI core's memory moved with `osa memory ai-migrate CORE --to oodb`
  while the manager is stopped for a few seconds.

The backup keeps each file's earlier copy (or a marker that there was none), and `--undo` restores or removes it. For
an AI core that was on files, the undo moves its memory back with `ai-migrate --to files`, so nothing saved since the
takeover is lost.

## The shadow manager's tmux loop

Before the takeover the engine's shadow manager is kept alive by a tmux loop that runs `osa manager ensure` every
minute (`OSA_SHADOW_TMUX`, default `osa-manager`). Before the step that stops the manager, the script records the
session in the backup, kills it and stops the manager. A real takeover does not start it again (the engine's own
crontab lines keep the manager running). `--undo` recreates the session only when the backup says it existed. Other
practice loops with their own data roots are never touched.

## The feed test

Two gates, `feed_test` and `news_reliable`, can only pass with the older program off. `--feed-test` is a time-boxed
takeover of the feeds that always ends with the script's own undo, so the operator can decide those two gates.

* **Needs** the technical checks, the takeover window and its own window: by default 16:10 to 18:10 US Eastern
  (`--window`), started at most 30 minutes before it. It does not need the other gates and never sets one.
* **Steps:** the backup, the older program's crontab lines commented and its processes stopped, the feeds owner and
  the output root set to the engine, and only the feed jobs enabled (market feed and snapshots, screener,
  fundamentals, gainers, every news source and news job, `sip_gather`, `sip_fast_gainers`). The SIP plan files go to
  one entry for the window, so readers see what they will see after the takeover.
* **Skipped:** the seeds, the memory moves, the delivery, the hold cores' start day, the website and the backup node
  notes.
* **Sampling:** every 5 minutes (`OSA_FEED_TEST_SAMPLE_SEC`) one line goes to `takeover/<stamp>/feed_test.jsonl`:
  each feed job's runs and last exit, the news status per source, `osa check --contracts`, the market and news FAILs,
  and the age of the newest snapshot per feed.
* **At the end**, while the engine still owns the feeds, `osa_services news backcheck` asks every source again for the
  window. Then the script always runs its own undo, waits up to 5 minutes for the older program's news to be written
  again, and writes `takeover/<stamp>/feed_test.json`.
* **Every way out undoes:** a failed step, the news gap check, and a TERM or INT all run the undo once.
* **The back-check** has its own deadlines (20 s a request, 120 s a source, 480 s in all) and a 600 s backstop
  (`OSA_FT_BACKCHECK_TIMEOUT`; killed at it is a `news_backcheck` FAIL). The free news backup is skipped unless the
  chain used it in the window. The feed test does not enable `feed_probe` or set `alerts_push`.

`feed_test.json` (schema `feed_test/1`) has `result` PASS only when every check passes: `hand_over`,
`window_complete`, `news_gap`, `news_sources_polled`, `news_backcheck`, `news_hot_minute`, `market_snapshots` (the
quote snapshot no older than 180 s in its session, the overnight one no older than 600 s, checked only on a night
before a trading day: none from Friday 20:00 to Sunday 20:00 or the night before a holiday), `contracts`, `once_jobs`,
`feed_jobs_rc`, `health`, `undo` and `old_osa_back` (the older program's news written again within 5 minutes). Each
check is PASS, WARN (passed, with lines worth reading) or FAIL. The volume against a comparable earlier day is
information only. Four rules keep a healthy run from failing:

1. **Job hours.** A job's runs count only over sample intervals inside its `etc/jobs.json` window (its days, `from`
   plus one interval to `to` minus one); a once job not due in the window is a WARN, not "never ran".
2. **Start grace.** Samples within the longest `every_min` of the feed jobs (5 minutes) after the hand-over do not
   count for stale news, a failing source or a health FAIL; they are WARN lines.
3. **Failed runs.** A job that failed fails a check only when it is still failing at the last sample or its failing
   spans add up to more than half the window; one that recovered sooner is a WARN naming the spans.
4. **Fresh status.** A health FAIL counts only in a sample where its source was written since the previous sample;
   an unchanged status is counted once, then a WARN line.

After the feed test, a status a chain wrote while the engine owned the feeds is shown as HELD ("from the feed test at
<time>, not current"), never a FAIL ([Data providers](data_providers.md)).

## After the takeover

* The engine's manager runs from its crontab lines ([Deployment](deployment.md)).
* The readiness check runs before each session ([Readiness](readiness.md)).
* Memory replication stays off until the operator turns it on ([Memory and replication](memory_replication.md)).
* A second computer can stand by to take over ([The standby computer](standby.md)).
* Stop the manager by hand with `osa manager stop` (both managers when they are split).

## Tests

`takeover_auto_undo`, `takeover_feed_test` and `takeover_sip_plan` run the script on scratch data roots with stub
programs. They are production only: like the script, they are not in the public tree.
