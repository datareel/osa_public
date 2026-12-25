# Readiness

`osa ready` is the daily readiness check: is everything a trading day needs in place? Each check gives one or more
rows, PASS, WARN, FAIL, SKIP or DISABLED (a provider disabled in `etc/feeds.json`: not used, never a FAIL, counted apart), with a one-line reason. In the twin it reads no key, makes no network call and starts
no process.

Production engine: [Readiness](engine/readiness.md)

Code: `python/osa/ready/ready.py`, `python/osa/report/ready_guard.py`. Tests: `python/tests/test_ready.py`.

## The command

```sh
osa ready [--now T] [--print] [--json] [--sip] [--only IDS] [--policy]
osa ready write
osa ready release --why REASON [--waive CHECK_ID ...] [--now T]
```

| Option | Meaning |
|---|---|
| `--print` | print the rows and write nothing |
| `--json` | print the result as JSON |
| `--sip` | the pre-open subset for the SIP cores |
| `--only IDS` | only these checks (names, comma separated) |
| `--now T` | the check's clock (tests and replays) |
| `--policy` | apply the levels of `etc/ready_policy.json` (the readiness rules) to the run before it is written |

`osa ready write` reads a `ready/1` run on the standard input (the readiness rules script's output) and writes it
as `osa ready` writes its own.

Without `--print` each run writes `var/ready/<day>_<HHMM>.json` and a copy as `var/ready/latest.json` (schema
`ready/1`). The engine runs it from the job `premarket_ready` at 03:30 and 09:00 on trading days; in the twin that
job ships off.

## The checks

| # | Check | What it looks at |
|---|---|---|
| 1 | `cores` | every `core.json`, through the manager's own loader (no file written) |
| 2 | `regime` | today's market regime (read, not kept) |
| 3 | `inputs` | the stock project's bar cache, each day core's plan rows for today, the news store, the options project's feed, every data service status file and the news status |
| 4 | `ai_login` | SKIP: the twin calls no AI model |
| 5 | `scorecard` | yesterday's daily report written; no core had every entry refused |
| 6 | `memory` | the trade memory store is readable |
| 7 | `disk` | free space on the data folder (`disk_warn_gb`, `disk_fail_gb`) |
| 8 | `manager` | the manager's lock held, its status fresh, `etc/jobs.json` valid |
| 9 | `replication` | SKIP: the twin has no backup node |
| 10 | `live` | SKIP; a WARN names any `core.json` that asks for paper or live |
| 11 | `keys` | SKIP: the twin reads no keys |
| 12 | `feeds_owner` | `etc/feeds_owner.json`: PASS while the stock project owns the feeds and no fetcher job is on; FAIL when one is (it would duplicate the feeds) |
| 13 | `site` | the site export's file: missing, not valid or too old is a WARN, never a FAIL (the website is an output) |
| 14 | `site_pages` | SKIP: no network in the twin |
| 15 | `audit_anchor` | the daily anchoring of the audit seals: off is SKIP; never a FAIL |
| 16 | `feed_probe` | today's feed probe file (`var/ready/feed_probe_<day>.json`, [Data providers](data_providers.md) "The feed probe"): PASS when it ran after 03:30 with no FAIL; WARN for WARN rows, or a missing / failed probe before 03:40; FAIL from 03:40 on when it is missing, held, too early or has a FAIL; SKIP while the stock project owns the feeds and on a non-trading day |
| 17 | `feeds`, `feeds_paid:<chain>` | the feeds registry (`etc/feeds.json`): lists the disabled providers; WARN when the data folder's copy is refused; FAIL when a chain has every paid provider disabled while a free one runs; DISABLED when every provider of a chain is |

A row has a scope: `system`, `prod` (the production core), `dev:<core>` or `site` (checks 13 and 14).

## A FAIL: an alert, never a block

No readiness check holds any core's entries: production or dev. A FAIL:

- is a FAIL line of the run;
- raises one error alert `ready_fail:<day>` naming the failed checks and saying every core keeps trading. A `site`
  row raises no such alert;
- holds nothing. Every row's `blocks` and the run's `blocks_prod` are false. A run file of an older build that says
  `blocks_prod: true` gives the manager a shadow record only (entry guard `ready_guard`, read through
  `python/osa/report/ready_guard.py`): nothing is refused.

`osa ready release --why REASON [--waive CHECK_ID ...]` is kept as an acknowledgement: nothing is held. It appends
one line to `var/ready/<day>_release.jsonl` (`ready_release/1`) and the audit event `readiness_release`; it is
refused without a reason.

## Where it shows

- `var/ready/latest.json` and the dated files.
- The manager's status and the readiness line of the window models ([Window models](gui.md)).
- The daily report ([Reports](reports.md)).

## etc/ready.json

`$OSA_PUBLIC_DATA/etc/ready.json`, else the repo's copy (schema `ready_config/1`). It holds the thresholds
(`disk_fail_gb`, `disk_warn_gb`, `bars_max_age_min`, `news_max_age_min`, `ooa_max_age_min`, `site_max_age_min`, the
hours they apply in), the job name prefixes that count as fetchers (`fetcher_job_prefixes`), the services' poll
intervals and the providers the service status rows judge. It has no key, probe, broker, ssh or site page entry.

## The status file contract

Each data service writes `$OSA_PUBLIC_DATA/services/<service>/status.json` (schema `service_status/1`): its level
(PASS, WARN, FAIL, HELD or NONE), the provider in use and whether it is the primary. Check 3 reads them all: a paid
primary on a fallback is a FAIL, a free one on a fallback a WARN, a stale or failing service a FAIL, and a service
held because the stock project owns the feeds a SKIP. See
[Data providers](data_providers.md).
