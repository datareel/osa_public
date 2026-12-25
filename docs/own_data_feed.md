# Running your own data feed

The twin normally fetches nothing: every data service reads saved answers. If you want fresh data on your own
machine, the twin can also fetch market data, news and the calendar itself, with your own provider keys, into its own
data folder. This is off by default. It is opt-in, and four gates guard it.

**On a machine where the production engine owns the feeds, the twin must not take them.** One poller per provider
is the rule. Running both would ask every provider twice and could break the engine's rate limits or terms of use.
On such a machine, leave the twin's `etc/feeds_owner.json` absent or set to `old_osa`, and use saved answers.

## What it is

The package `python/osa/data/feeds/` is the twin's only network code. It is standard library only (`urllib.request`, `ssl`,
`http.client`). It is a live transport for the same requests the twin already builds for its replays:

- the market requests: bars, quotes, snapshots, screeners, fundamentals and the free backup;
- the news sources;
- the economic and earnings calendar;
- the daily bars of the list builders.

Each request names its provider with a tag and a path, never a host. The feeds package maps it onto one table of
public endpoints, `python/osa/data/feeds/endpoints.py`. Each table entry matches an endpoint the engine marks as public in
`osa_prod/cpp/src/data/`: the same host, path, extra parameters and headers. The answer then goes to the service's existing
parser. So a live run writes the same files that a replay of the same answers writes, byte for byte. A test checks
this.

The table has no broker host. The bars vendor's trading host is left out, so no order request can be built. The
asset list lives on that host too, so the asset list is never fetched live: `lists build asset_names --live` and the
asset filter of `market snapshots` are refused by name, and the chain falls back as it would for any failed provider.

## The four gates

Every live run passes all four gates. The first closed gate refuses the run (exit 2), and the message names it:
`live feed refused by gate N (name): why`.

| Gate | Open when |
|---|---|
| 1 feeds owner | `$OSA_PUBLIC_DATA/etc/feeds_owner.json` is `{"schema": "feeds_owner/1", "owner": "osa_public"}`. A missing or bad file, `old_osa` (historical: the older stock program, not the C++ engine) or `osa` (the production engine) keeps it closed |
| 2 `--live` | the command was given `--live` |
| 3 keys | keys come only from your environment variables or from a key file you name (see below); a bad key file closes the gate |
| 4 data folder | `OSA_PUBLIC_DATA` is set and is neither the stock project's data nor the source tree, and every file the command writes is inside it |

The scheduled jobs of `etc/jobs.json` stay disabled. A live run is a command you start yourself.

## Your keys

The twin ships no key. It reads no key store. It never logs or writes a key. In an error, each key value is replaced
by `<key>`. A key is only sent, and only to the host whose request names it.

A request names a key as a key record and a field, for example the record `news/fred` with the field `api_key`.
Give each key in one of two ways:

- **An environment variable** named `OSA_PUBLIC_KEY_` followed by the record and field in upper case, with every
  character other than A-Z and 0-9 written as `_`. For example: `OSA_PUBLIC_KEY_NEWS_FRED_API_KEY`.
- **A key file** named by `OSA_PUBLIC_KEYS_FILE`: a JSON object of records, each an object of fields. The file
  must be owned by you and have mode 600 (`chmod 600`). It must sit outside the source tree and outside the data
  folder. An environment variable wins over the file.

```json
{"news/fred": {"api_key": "..."}, "market/finviz": {"auth_token": "..."}}
```

`osa_services market keys` lists the market records and fields. These records are used:

| Record | Fields | Used by |
|---|---|---|
| `market/alpaca` | `key_id`, `secret_key` | bars, snapshots, corporate actions |
| `market/finviz` | `auth_token` | the screener and fundamentals tables |
| `market/sec_edgar` | `user_agent` | SEC filings (the contact header the SEC asks for) |
| `news/alpaca` | `id`, `secret` | company news (paid chain) |
| `news/finviz` | `token` | company news (paid chain) |
| `news/finnhub` | `token` | company news and the earnings calendar |
| `news/sec` | `user_agent` | the latest filings |
| `news/fred` | `api_key` | the release dates and actuals of the macro calendar |
| `lists/alpaca` | `key_id`, `secret` | the daily bars of the ETF and premium lists |

You can give no key at all. Then only the free sources answer: the Yahoo backup, the Nasdaq screener, Google News,
the trading halts, the press release wires and the official schedules. A request whose key is missing sends nothing
and answers `no key for <record> field <field> (set <variable> or the key file)`.

## Pacing and rate limits

The feed follows the engine's limits:

- the Yahoo backup waits 2 seconds between requests, sends at most 60 a cycle, and stops for the cycle after an HTTP
  429;
- the calendar waits 1 second between two sources;
- the news sources keep their own backoff per request label after 401, 403, 429 or 5xx (their status files);
- the provider chains rest a failed provider for `probe_sec * 2^(n-1)`, at most `probe_cap_sec`
  (`etc/providers.json`).

The transport adds two more limits. Each host has a floor between two requests (a fraction of a second to a second).
After an HTTP 429, a host rests for its service's chain backoff from `etc/providers.json`: the data folder's copy
when it exists, else the repo's. If the host sends a longer `Retry-After`, the rest uses that, up to an hour. A
resting host is not asked; its requests answer 429 at once.

## Commands

```sh
export OSA_PUBLIC_DATA=/path/to/your/twin/data
mkdir -p "$OSA_PUBLIC_DATA/etc"
mkdir -p "$OSA_PUBLIC_DATA/etc"
echo '{"schema": "feeds_owner/1", "owner": "osa_public"}' > "$OSA_PUBLIC_DATA/etc/feeds_owner.json"
export OSA_PUBLIC_KEYS_FILE=/path/outside/the/tree/osa_keys.json   # mode 600, or the variables

osa_services market quotes --live                 # any market replay command, without "replay", with --live
osa_services market feed --live --symbols QZAA
osa_services market screener --live
osa_services news poll --source google --live      # one news supplement
osa_services news poll --chain --live              # the paid news chain
osa_services news calendar fetch --live
osa_services lists build etf --live
```

The market commands take the options of their replay form (`--now`, `--out`, `--in`, `--symbols` and so on), except
`--recorded`. Without `--now` they read the clock. `news poll` reads its watch list from `--watch FILE`, else
`$OSA_PUBLIC_DATA/news/watch_input.json`, else the stock project's `news/watch.json` (read only). It prints the
engine's report line.

To stop the feed, remove `etc/feeds_owner.json` or set it back to `old_osa`. Every live command is then refused
again by gate 1.

## Tests

No test ever reaches the network. `python/tests/test_feeds.py` installs a fake sender in place of the real one
(`feeds.transport.install`). The fake answers from the synthetic fixtures' recorded answers, looked up by the real
URL the transport built. The tests check:

- each gate's refusal in the gate module and in every command that takes `--live`, with nothing sent;
- that a key never appears in a log line, a printed report, an error or a written file;
- the floor per host, the 429 rest and its doubling, and `Retry-After`;
- that the table has no broker host and only its own paths;
- that live output equals replay output byte for byte: market bars, history, quotes, the screener, fundamentals and
  the Yahoo backup; a news supplement and the news chain; three calendar fetches, with the same requests in the same
  order.

The guard test `python/tests/guards/test_no_market_data_feeds.py` allows network modules only in `python/osa/data/feeds/`. A plant
test shows that a network import outside the package is caught, and the same import inside it is allowed. Inside
the package, a data host must sit on a line marked `public-endpoint: <vendor>`, and a broker host is refused even
when marked.
