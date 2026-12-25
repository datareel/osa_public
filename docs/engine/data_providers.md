# Data providers and the feeds owner

How the engine gets market data, news and calendars: one provider chain per data type, a paid provider first and
free ones as the backup, and one hand-set flag that says which program may poll the providers at all.

Python twin: [Data providers](../data_providers.md)

## The rules

* **Paid primary, free backup.** Each data type has one chain in `etc/providers.json`; the paid provider comes
  first. A fallback from a paid primary is a FAIL with an alert.
* **One poller per provider.** Providers cap calls per account, so two programs polling one provider would get it
  capped. No fetch runs unless the feeds owner file names the engine, the job is enabled and the command was given
  `--live`.

Every data service runs its chain through one component, the provider chain (`cpp/src/data/provider_chain`).

## The chains

| Data type | Chain | Supplements (always polled) | Used by |
|---|---|---|---|
| quotes (bars, quotes) | a paid market data feed, then free backups | | the market feed, the bar history, the gainers scan, the snapshots |
| screener | a paid table export, then the paid market data feed's snapshots of every listing, then free screens | | the screener, the SIP run's screens |
| fundamentals | a paid table export, then a free backup | company filings, splits | the profile table, the FAM fundamentals |
| news | three paid news sources, all asked every cycle, then a free backup asked only when none answered; a paid source that fails while another answers is a WARN naming it | free news sources (two more free article sources added), the trading halts feed, company filings, press release wires | the news chain and one job per supplement |
| calendar | a free calendar source | official release schedules | the economic and earnings calendar |
| options | the broker's read-only option contract list and snapshots (paid), then the options project's shared files, then a free option chain | | the TAM report ([Market data](market_data.md)) |

The options chain never polls options live: the options project stays the one live options poller. The contract
list is read once a run by the TAM report, for the open interest the options project's files do not carry; its
limits are typed settings (`etc/market.json` `tam_options`). A provider failure stops it for the rest of the run and
the rest go to the free backup (the fallback FAIL); a ticker past the cap, or one not listed, goes on down the chain
without a failure.

A supplement is a source with no paid alternative. It is polled beside the chain by its own job, as a chain of one,
with its own status, backoff and alert.

## providers.json

Schema `providers/1`, one block per data type under `services`: `chain` (each provider's `name`, `title`, `paid`),
`supplements`, `probe_sec`, `probe_cap_sec`. The loader refuses an unknown key or type (all six are required), a
credential-like key, a host or URL, a bad or repeated name, a missing `paid`, **a paid provider after a free one**,
an empty chain or one over 12, and probe times out of range. The running copy under `$OSA_PROD_DATA/etc/` is read
when it exists.

## One cycle

1. Check the feeds owner; if the engine does not own the feeds, stop: nothing is fetched.
2. Try the providers in order, skipping one that is resting; the first that answers ends the cycle.
3. A failed provider rests `probe_sec × 2^(n-1)`, at most `probe_cap_sec`, so the paid primary is tried again
   within minutes and used again in the first cycle it answers.
4. Write the status, the chain state (`services/<service>/chain.json`) and any event, and raise the alerts.

## The status file

Each service writes `$OSA_PROD_DATA/services/<service>/status.json` (`service_status/1`):

| State | Level |
|---|---|
| on the primary | PASS |
| on a backup, paid primary | FAIL, alert `provider_fallback:<service>` (on the change, then once a day) |
| on a backup, free primary | WARN |
| nothing answers | FAIL, alert `provider_down:<service>` |
| the engine does not own the feeds | HELD |
| every provider disabled in `etc/feeds.json` | DISABLED (no fetch, no alert) |
| every paid provider disabled, a free one answers | FAIL, alert `feeds_paid_disabled:<chain>` |
| a status written during a feed test, read while the older program owns the feeds again | HELD ("from the feed test at <time>, not current"), never a FAIL |

**A partial answer.** A service that asks per symbol (the FAM company fundamentals) may get a paid answer that leaves
some symbols out. Those go to the next usable provider of the chain, a bounded number a cycle, and the status carries
`partial` (`provider`, `paid`, `backup`, `missing`, `answered`). A paid provider's partial answer of a few symbols
is a **WARN** naming them, alerted as `provider_partial:<service>` at level warn. It is a **FAIL** (alert level
error, `partial.fail` true) when more than max(2, 2% of those asked) are left out in one cycle (an outage), or when a
symbol no provider answered stays unanswered 2 cycles in a row (the FAM job is daily: a full day; the streaks are in
`services/<service>/partial_streak.json`). A free provider's is a WARN. The next cycle that answers every symbol is a
PASS again and ends the streaks.

Events (`fallback`, `down`, `recovered`, `held`) go to `services/<service>/events.jsonl`.

    osa_services providers show     each chain and the feeds owner
    osa_services providers check    each service as PASS / WARN / FAIL / HELD / NONE / DISABLED; exit 1 on a FAIL
    osa_services providers check --probe [--symbol S]    the live feed probe (below)

## The feeds owner

`$OSA_PROD_DATA/etc/feeds_owner.json`, set by hand:

```json
{"schema": "feeds_owner/1", "owner": "old_osa"}
```

The owner is `old_osa` (the older stock program, the default) or `osa` (this engine). The value `old_osa` is a
historical literal kept in the code (`provider_chain.h`): here it names the older program, not the C++ engine copy
in this tree's `osa_prod/` folder. A missing or bad file means
the older program owns the feeds. While it does, every fetch is refused with the level HELD, and the readiness check
fails when an engine fetcher job is enabled. The takeover switches the owner ([Takeover and operations](takeover_operations.md)).

## The feeds registry

When a feed is no longer used, every API stack is told through one file: `etc/feeds.json` (schema `feeds/1`,
`cpp/src/data/feeds_registry`) lists every provider of the `market`, `news` and `broker` stacks once. The repo's copy
is the catalog (CTest `feeds` keeps it equal to the chains, the news sources, the broker accounts, the key map and
the readiness feeds); `$OSA_PROD_DATA/etc/feeds.json` holds the changes and wins.

    osa feeds list [--json]                    every provider: enabled or DISABLED, the reason, the day it changed
    osa feeds disable PROVIDER --reason TEXT   tell the stacks the feed is no longer used (audited: feed_change)
    osa feeds enable PROVIDER                  use it again

A disabled provider is not tried in its chain (not a fallback, not a FAIL), its supplement job does not poll, its
key record is not loaded (the environment included), a disabled broker account makes no broker, the feed probe
skips it and readiness shows it DISABLED. Disabling the last paid provider of a chain, or the last broker account,
is a FAIL: a warning, the alert `feeds_paid_disabled:<chain>` (on the change and once a day) and readiness check 17
(an alert only: readiness never blocks an entry).
Every reader re-reads the file when it changes: no restart. A refused data root copy keeps the last good registry.

## Rate limits

Some providers count every request from the node together, and the engine's callers are separate processes. Every
live fetch goes through one shared limiter (`cpp/src/data/rate_limit`; CTest `rate_limit` checks every live fetcher
is wrapped). Settings: `etc/rate_limits.json` (`rate_limits/1`, provider names only). State: one file per provider,
`$OSA_PROD_DATA/var/rate_limits/<name>.json`, under a lock; the provider is the request host's domain label.

* **Spacing:** each request waits for its slot; taking it moves the slot on for every process.
* **HTTP 429:** the provider is blocked for every caller until `Retry-After`, else a length the body names, else
  `backoff_base_sec` doubled per 429 in a row up to `backoff_cap_sec`. Nothing is sent during a block; the 429'd
  request is sent again after it, up to `retries_after_block` times.
* **Deadlines:** the manager gives each run `OSA_JOB_DEADLINE`. A wait that would pass it (15 s margin), or
  `max_wait_sec` without one, is not started: the request answers "rate limited" at once.

| Provider | Spacing | 429 with no Retry-After | Retries | Longest wait |
|---|---|---|---|---|
| finviz | 30 a minute | 60 s doubled, at most 900 s | 3 | 900 s |
| benzinga | 30 a minute | 60 s doubled, at most 900 s | 1 | 300 s |
| finnhub | 50 a minute | 60 s doubled, at most 600 s | 1 | 300 s |
| the two newer free news sources | 5 and 10 a minute | 60 s / 600 s doubled, at most 1800 s / 7200 s | 0 | 60 s |

One news source with a host shared with market data is paced per source instead (its `settings.rate_per_min`), so
the market data on that host is not slowed. The SIP gather's table exports keep their retry settings in
`etc/sip_gather.json`, equal to the limiter's (CTest `rate_limit`).

Each paid news source also has a time budget a poll (`poll_budget_sec`; each request ends at 15 s): it stops starting
requests at the budget and the next poll goes on from the first symbol not asked, so the every-minute news job fits
its minute. A refused key (401 / 403) rests the source 30 minutes (`auth_rest_sec`), one try each rest;
Benzinga's rest doubles with each refusal in a row, up to 6 hours ([News](news.md)).

## The feed probe

`osa_services providers check` alone reads status files: what the last poll saw. `--probe` (job `feed_probe`, 03:40 and
08:55 on trading days) makes one small read-only live call per feed of every chain, paid and free, and per news
source (`cpp/src/data/probe`): the screener job's own first table export and parser (the same request as the job, so
the probe cannot fail where the job works), one option contract of one symbol, one daily bar, one screen row, one option chain file, each
news source's own first request, a read-only mailbox search, the calendar pages, and the Level 2 depth read only
when its switch allows. Every call uses the services' own request builders, HTTP layer, key store and the shared
rate limiter.

The Level 2 read runs as a child. With no broker key in its environment it runs as the `webull_depth_shadow` job
does, through bash sourcing a key script for the broker's group, so the key reaches only that child. The key script
is `$OSA_KEYS_SCRIPT`, else the file the `webull_depth_shadow` job itself sources in its command (the data root's
`etc/jobs.json` first, then the repo's). No path is built in (before, a fixed path inside the older
program's checkout broke when it was renamed); when neither names a file that exists, the read runs directly and the
row fails for the missing key.

| Row | When |
|---|---|
| PASS | the feed answered with its own answer |
| WARN | a free backup or supplement failed; an answer slower than 15 s; no probe on this build |
| FAIL | a paid feed failed, or a chain's only provider failed |
| SKIP | held, disabled in `etc/feeds.json`, the Level 2 switch, a saved file |

A paid primary that failed is a FAIL even when a backup answered. Exit 1 on any FAIL. The result goes to
`$OSA_PROD_DATA/var/ready/feed_probe_<day>.json`, which readiness check 16 reads; a FAIL raises `feed_probe:<day>`.
While the engine does not own the feeds, or the job is off, the probe calls nothing (every row SKIP, the file says
held).

## Keys

The key store holds every provider key; `etc/key_map.json` names the key store record of each source, and
`osa_services market keys` prints the record names the sources need (never a value).
Each record also names the feeds it serves (`"feeds": ["news/finnhub", "market/finnhub"]`): a record whose every
feed is disabled in `etc/feeds.json` is not loaded.
