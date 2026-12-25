# Readiness

`osa ready` is the daily readiness check: it tests what each process does, not only that a file is there, and
tells the owner what is wrong. It holds no core's entries: a FAIL is an alert, never a block.

Python twin: [Readiness](../readiness.md)

## The command

    osa ready [--now T] [--print] [--json] [--sip] [--only IDS] [--quota-probes] [--site | --site-at HH:MM]

* Reads the data root, the older program's data and the options project's files, all read only.
* Prints one row per check, `PASS`, `WARN`, `FAIL` or `SKIP`, with a one-line reason (`--json`: as JSON).
* Writes `$OSA_PROD_DATA/var/ready/<day>_<HHMM>.json` and `var/ready/latest.json` (`ready/1`). **`--print` writes
  nothing.**
* `--sip`: the pre-open subset. `--only`: chosen checks. `--quota-probes`: probe the daily-quota providers after
  05:00 too. `--site` / `--site-at HH:MM`: read the live site pages.
* Exit 0 no FAIL, 1 a FAIL, 64 bad options.

The jobs `premarket_ready` (03:30 and 09:00, through the rules script below) and `sip_trader_check` (07:58, the
subset) run it on trading days. The job `evening_ready` runs the same check at 22:00 the evening before each trading
day: its file carries the evening's own day, so its FAIL raises the alert, and the next day's 03:30 and 09:00 runs
decide that day.

## The checks

| # | Id | FAIL when |
|---|---|---|
| 1 | `cores` | a core.json is refused, or the production core has no folder |
| 2 | `regime` | (WARN only: the regime is unknown) |
| 3 | `bars`, `plans:<core>`, `news`, `ooa_feed`, `service:<s>`, `news_status`, `news_email` | the 1-minute bars are stale in the session; a data service is down or on a paid fallback; the news status is stale while the engine owns the feeds. Missing plan rows, news or options files are WARN; so is a mailbox news source that only reads (the mail is not marked read or moved) |
| 4 | the AI login | an enabled AI core's AI command is not logged in |
| 5 | `scorecard`, `refused:<core>` | a core traded yesterday and there is no report; a core refused every entry yesterday |
| 6 | `memory` | the trade memory store is damaged |
| 7 | `disk` | free space under `disk_fail_gb` (10); WARN under `disk_warn_gb` (25) |
| 8 | `manager`, `jobs` | the manager is not running, its status is stale, or jobs.json is refused |
| 9 | `replication` | the send job is off or failing (SKIP while replication is off) |
| 10 | `live_keys`, `live_limits`, `live_switch`, `broker_probe` | a PROD core misses a key or its limits |
| 11 | `key:<provider>`, `broker:<api>` | a paid provider's key fails; a free one with no backup fails |
| 12 | `feeds_owner` | an engine fetcher job is enabled while the older program owns the feeds |
| 13 | `site:<file>` | never: a site export file that is invalid or older than `site_max_age_min` in its hours is a WARN (the site is an output). The file holds the SIP and the TAM / FAM rows |
| 14 | `site_page:<path>` | a live site page does not answer or its update stamp is stale (only with `--site`) |
| 15 | `audit_anchor` | (WARN: an anchoring method is not ready; SKIP while anchoring is off) |
| 16 | `feed_probe` | from 03:40 on, today's live feed probe is missing, was held, ran before 03:30 or has a FAIL (before 03:40: WARN). A failed row whose service another provider answered is a WARN ("backed up"), and so are the FAILs of an `alert_only` service (the economic calendar). SKIP while the older program owns the feeds |
| 17 | `feeds`, `feeds_paid:<chain>` | a chain has every paid provider disabled in `etc/feeds.json` while a free one runs, or every broker account is disabled while a paper / live core needs one. A chain with every provider disabled is DISABLED |

A row can also be **DISABLED**: a provider, broker or service disabled in `etc/feeds.json` is not used, so it is
counted apart and is never a FAIL. Check 3 shows a status written during a feed test, read while the older program
owns the feeds again, as a WARN "from the feed test at <time>, not current".

Check 16 reads the probe's file only (it makes no call). The probe runs at 03:40 and again at 08:55, so the 09:00
readiness run reads the newer probe. `etc/ready.json` keys `feed_probe_after` (03:30) and `feed_probe_due` (03:40).

A missing input is reported, never a refusal by itself; stale data that would mislead is a FAIL. No check calls a
broker or makes a trade. A key is looked for by name: a `key_store` key is `set` when its record maps a field to the
key's name in `etc/key_map.json` (`$OSA_PROD_DATA/etc` first, else the repo's), an `env` key in the environment of the
process that uses it; the check never reads a value, so a wrong value shows as an auth error in the process's own
log, which is read for auth errors and fallbacks. In a log shared by several sources (the news chain writes one JSON
line a cycle for all of them) a `"source":"<name>"` tag counts only that source's own part of the line, so another
source's HTTP 401, or a count such as `"items":401`, is never held against it.

## A FAIL: an alert, never a block

No readiness check holds any core's entries: production or dev, virtual, paper or live ("readiness is just to let
the owner know what is wrong").

* Each row has a scope, named where the check makes it: `system`, `prod` (the production core's own), `dev:<core>`
  or `site` (checks 13 and 14).
* A FAIL is a FAIL line of the run and one error alert `ready_fail:<day>` naming the failed checks and saying every
  core keeps trading. A `site` FAIL shows on the run without that alert (the website has its own).
* Every row's `blocks` and the run's `blocks_prod` are false. A run file of an older binary that says
  `blocks_prod: true` gives the manager a shadow record only (`entry_guard` kind `ready_guard`) and, for the
  production core, the `ready_guard:<core>:<day>` warn alert: nothing is refused.
* One failing source is a WARN while another source answers its data: a news source while any other news source in
  use works (the rules script's `news_pool`, below), a provider while one of its `backup` providers works, a feed
  probe row whose every service another provider answered. The provider's own chain still alerts on its own key.
* Not readiness, and unchanged: HALT, the KILL files, stops, the broker live and network switches, the upload hold.

`osa ready release --why REASON [--waive CHECK_ID ...]` is kept as an acknowledgement so the scripts that call it
do not break: nothing is held, it appends one line to `var/ready/<day>_release.jsonl` (`ready_release/1`) and the
audit event `readiness_release`. It is refused only without a reason or when the line cannot be written.

The cockpit's readiness line (the newest run and its FAIL / WARN rows) and the daily report show each run.

## The rules script

The checks stay in C++; the levels are decided by a script that can be changed at any time with no rebuild:

    automate/osa_ready_policy.py [the options of osa ready]

* It runs `osa ready --print --json` with the same options, applies the rules of `etc/ready_policy.json`
  (`$OSA_PROD_DATA/etc/ready_policy.json` wins over the repo's copy) and prints the run as `osa ready` prints it.
  Without `--print` it hands the run to `osa ready write`, which writes the same `ready/1` files (plus `policy`: the
  script, the rules file and the rows it changed) and raises the FAIL alert and the audit lines as `osa ready`
  does. Exit codes are those of `osa ready`.
* The facts: every provider row of check 11 (`key:<provider>`) carries `facts` (provider, group, paid, used, bad,
  disabled, log_bad, backed, reason_base); the C++ level is still in `status`.
* `news_pool`: the news sources in use, the mailbox source included, are one pool. A source down is a WARN whose
  reason ends `degraded: news sources down: <every source down> (<n> of <m> in use answer)`; only when every one is
  down is each a FAIL. Unused and disabled sources are not in the pool; market data providers, brokers and every
  other check keep the C++ level.
* `levels`: a row's level changed by hand, `{"id": "<shell pattern>", "from": "FAIL", "to": "WARN", "why": "..."}`,
  applied after `news_pool`; the reason says `(rules file: FAIL -> WARN: <why>)`.
* A refused rules file keeps the C++ levels and adds the WARN row `ready_policy` saying why. When `osa ready` gives
  no run (a crash, no JSON) the script runs `osa ready` on its own: the C++ check is the fallback and can always be
  run by hand.
* `osa ready write` refuses (exit 64, nothing written) a run that is not `ready/1` with a day, an HHMM run, a ts, a
  verdict and rows that each have a check, an id and a known status.

## Settings

`etc/ready.json` (`ready_config/1`): probes on or off, the first broker, the disk floors, the freshness limits and
hours, the fetcher job prefixes, the services and providers to check, and the site pages ([Configuration](configuration.md)).

A service is judged by its interval (stale at 3 x the interval; news 300 s): the once- or twice-a-day services
(calendar, facts, the TAM history and report, the screener) per their jobs, and a service with `nightly_at` ("HH:MM",
ET) and `grace_min` (default 60) by its last due run, so a weekend or holiday never makes it stale and a missed run
does (the nightly FAM quotes history and fundamentals). `alert_only: true` makes the FAILs of a service, its status
row and its chain in the feed probe, a WARN "alert only"; the economic calendar is alert only.
