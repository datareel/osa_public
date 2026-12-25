# Data providers

Every data service gets its data through one provider chain per data type: the paid providers first, then the free
ones as the backup. In the twin every provider is a file reader. It parses saved answers and never opens a
connection.

Production engine: [Data providers](engine/data_providers.md)

Code: `python/osa/data/provider_chain.py`. Tests: `python/tests/test_providers.py`, `python/tests/test_news_providers.py`.

## The chains

From `etc/providers.json` (schema `providers/1`):

| Data type | Chain (in order) | Supplements (always asked) |
|---|---|---|
| quotes | `alpaca_sip` (paid), `yfinance`, `alpaca_iex` | |
| screener | `finviz_elite` (paid), `nasdaq_screener`, `yfinance_screens` | |
| fundamentals | `finviz_elite` (paid), `yfinance` | `sec_edgar`, `nasdaq_splits` |
| news | `finviz`, `benzinga`, `alpaca` (all paid, all asked every cycle), then `nasdaq` (free, backup only) | `nasdaq_halts`, `sec`, `wires`, `finnhub`, `google` |
| options | `ooa_opra` (the options project's shared files), `yfinance_options` | |
| calendar | `finnhub` | `fomc`, `bea`, `census`, `bls_file`, `fred` |

```sh
osa_services providers show    # each chain, and who owns the feeds
osa_services providers check   # each service's status: PASS, WARN, FAIL, HELD, NONE or DISABLED (exit 1 on a FAIL)
osa_services providers check --probe --answers DIR   # the feed probe, judged from saved answers
```

## One cycle

A chain cycle tries the providers in order and stops at the first that answers. A provider that fails rests on a
short backoff (`probe_sec` doubled each failure, at most `probe_cap_sec`), so the primary is tried again within
minutes.

## A fallback from a paid primary

When a chain answers from a provider after its paid primary failed, the fallback is:

- logged to `$OSA_PUBLIC_DATA/services/<service>/events.jsonl` and to stderr;
- shown in `services/<service>/status.json` (schema `service_status/1`) and `chain.json`;
- counted: a paid primary on a fallback is a FAIL; a free-only chain on its fallback is a WARN;
- alerted once on the change and once each day while it lasts (`provider_fallback:<service>`; nothing answering is
  `provider_down:<service>`).

## A partial answer

A service that asks per symbol (the FAM company fundamentals) may get a paid answer that leaves some symbols out.
Those go to the next usable provider of the chain, a bounded number a cycle, and the status file carries `partial`
(`provider`, `paid`, `backup`, `missing`, `answered`, `fail`), and the answer is alerted as
`provider_partial:<service>`. A free provider's partial answer is a WARN (warn). A paid provider's, as in the
engine, is a WARN naming the symbols when only a few are left out; it is a FAIL (error) when more
than max(2, 2% of those asked) are left out in one cycle (an outage), or when a symbol no provider answered stays
unanswered 2 cycles in a row. The streaks are kept in `services/<service>/partial_streak.json`; a cycle that answers
every symbol clears them and is a PASS again (`python/osa/data/provider_chain.py`,
`python/osa/data/market/fam_fund.py`; tests in `python/tests/test_providers.py`).

## The status file

`services/<service>/status.json` holds the provider in use, the primary, whether it is on a fallback, whether that
is a paid fallback, the last error and the update time. The readiness check and the window models read it
([Readiness](readiness.md)).

## One poller per provider: the feeds owner

Two programs must never poll the same provider. Before any fetch, the chain reads
`$OSA_PUBLIC_DATA/etc/feeds_owner.json`:

```json
{"schema": "feeds_owner/1", "owner": "old_osa"}
```

`old_osa` (the stock project), `osa` (the engine; a literal value) or `osa_public` (the twin's own data feed).
The value `old_osa` is historical: it names the older stock program that polled the feeds before the takeover, not the C++ engine in `osa_prod/`; the engine is `osa`. The literal is kept so the files stay readable. Missing
or bad means the stock project owns the feeds, and then every fetch is refused with the level HELD. With `osa` the twin
still fetches nothing: the answers come from saved files. Only `osa_public` lets the twin's own feed send a request,
and only with its other three gates open ([Running your own data feed](own_data_feed.md)). The engine reads
`osa_public` as not its own. On a machine where the engine owns the feeds, never set `osa_public`.

## Requests and saved answers

A source builds its requests and parses the answers; it never fetches. A request is a name for a saved answer,
`<provider tag>:<path>?<query>`, with no host. A key never appears in a request: a header or parameter holds a
placeholder naming the key record. The answers come from:

- a folder of saved answers with an `index.tsv` (market data, the lists, the TAM report);
- a folder of recorded bodies (news, the news calendar);
- a fetcher a test passes in.

## The feeds registry

`etc/feeds.json` (schema `feeds/1`) lists every provider of the three API stacks once (`market`, `news`, `broker`)
and says whether it is still used. The repo's copy is the catalog, every provider enabled; `osa feeds` writes the
data folder's copy, whose entries win:

```sh
osa feeds list [--json]                    # every provider: enabled or DISABLED, why, since when
osa feeds disable PROVIDER --reason TEXT   # tell every stack the feed is no longer used (audited)
osa feeds enable PROVIDER                  # use it again
```

`PROVIDER` is a name (`wires`) or `stack/name` (`news/alpaca`). A disabled provider is skipped in its chain without a
try (not a fallback, not a FAIL), not probed, shown DISABLED in `osa ready` and `osa_services providers check`, and
its key record is not loaded. A chain whose providers are all disabled is DISABLED. Disabling the last paid provider
of a chain is a FAIL: the command warns and raises `feeds_paid_disabled:<chain>`, and the chain raises it again once
a day while it runs on free providers only. The loader refuses unknown keys, a stack outside the three, a provider
the catalog does not list, a name twice, a disabled entry with no reason, a bad date and a host in the reason; a
refused data folder copy keeps the last good registry. Every reader sees a change on its next cycle (no restart).
Code: `python/osa/data/feeds_registry.py`. Tests: `python/tests/test_feeds_registry.py`.

## Rate limits

Some providers count every request from a machine together, and the callers are separate processes. So every request
of the twin's own data feed takes its slot from one shared limiter first (`python/osa/data/rate_limit.py`, the
engine's rules). `etc/rate_limits.json` (schema `rate_limits/1`, provider names only; a copy in the data folder wins)
has one entry per provider, named by its domain label:

| Provider | Spacing | 429 with no Retry-After | Retries after the block | Longest wait |
|---|---|---|---|---|
| finviz | 30 a minute | 60 s, doubled, at most 900 s | 3 | 900 s |
| benzinga | 30 a minute | 60 s, doubled, at most 900 s | 1 | 300 s |
| finnhub | 50 a minute | 60 s, doubled, at most 600 s | 1 | 300 s |

The state is one file per provider, `$OSA_PUBLIC_DATA/var/rate_limits/<name>.json`, under a lock. An HTTP 429
blocks the provider for every caller until `Retry-After` (else a length the body names, else the doubling backoff);
nothing is sent during a block, and the 429'd request is sent again after it. A wait that would pass the job's
deadline (`OSA_JOB_DEADLINE`) or `max_wait_sec` is not started: the request answers "rate limited" at once. A
provider with no entry keeps the feed's own per-host floor. Tests: `python/tests/test_rate_limit.py`.

## The feed probe

The engine's daily feed probe (`osa_services providers check --probe`, job `feed_probe`) makes one small read-only
call per feed of every chain and per news source, and readiness check 16 reads its result. The twin asks no provider
here: `--probe --answers DIR` judges one saved answer per feed (`<feed>.json`: `answered`, `http`, `latency_ms`,
`reason`) exactly as the engine judges a live one:

| Row | When |
|---|---|
| PASS | the feed answered |
| WARN | a free backup or supplement failed; an answer slower than 15 s; no probe or no saved answer for a feed |
| FAIL | a paid feed failed, or a chain's only provider failed |
| SKIP | not run: held, disabled in `etc/feeds.json`, or the Level 2 read's switch |

Each chain also gets a line: a paid primary that failed is a FAIL even when a backup answered. Exit 1 on any FAIL.
The result is `$OSA_PUBLIC_DATA/var/ready/feed_probe_<day>.json` (schema `feed_probe/1`); a FAIL raises
`feed_probe:<day>`. While the feeds owner is not the engine or the twin's own feed, or the job is off, every row is
SKIP and the file says held. Code: `python/osa/data/feed_probe.py`. Tests: `python/tests/test_feed_probe.py`.

The twin runs no Level 2 read, so the probe's Level 2 row is judged from its saved answer like any other. How the
engine's probe finds the key script for that read is engine only; it is on the engine's
[Data providers](engine/data_providers.md) page.

## Keys

The twin reads no key. A settings file holding a credential-like key is refused.
