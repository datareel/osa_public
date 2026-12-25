# News service

The news has to be reliable, because a core may veto an entry on it. The news service reads the news sources, rates
each item, keeps one store and writes the files other programs read. In the twin every source is a file reader: it
parses recorded answers. The one exception is the twin's own data feed: `news poll` and `news calendar fetch --live`
ask the sources live behind four gates ([Running your own data feed](own_data_feed.md)).

Production engine: [News](engine/news.md)

Code: `python/osa/data/news/`, `python/osa/data/newscal/`. Tests: `python/tests/test_news.py` and the other `python/tests/test_news_*.py`
files.

## Pieces

| Module | What |
|---|---|
| `item.py` | one news item and its store line |
| `rating.py`, `rules_table.py` | the rating of an item, its rule and confidence, the catalyst tags |
| `sources.py`, `source.py` | the sources as parsers, each source's status and backoff |
| `service.py` | one poll of one source, the staleness check, the replay of recorded answers |
| `store.py` | the store: one file per day, dedupe, merge |
| `view.py` | the news veto a core asks before a long entry |
| `contract.py`, `feed.py`, `hot.py` | the files and the feed other programs read |
| `email.py` | e-mail as a news source, from message files |
| `backcheck.py` | the completeness check of the store against the sources |
| `facts.py` | the nightly facts cache |
| `newscal/` | the economic and earnings calendar |

## Sources

The company news sources are one provider chain: the three paid sources `finviz`, `benzinga` and `alpaca`, all
asked every cycle (`"poll": "all"`), then the free backup `nasdaq`, asked only when no paid source answered. A paid
source that fails while another source answers is a WARN (A284: there is backup news); it still raises its own
error alert naming it (`provider_failed:news:<name>`). Landing on the free backup is the fallback FAIL; none
answering is `provider_down:news`, a FAIL. The market-wide sources with no paid
alternative (trading halts, SEC filings, press wires) and the free `finnhub` and `google` are its supplements
([Data providers](data_providers.md)). A provider disabled in `etc/feeds.json` is not asked. A source builds
its requests (a label and the symbols, never an address) and parses an answer body into items. In the twin the
answers come from:

- `DisabledFetcher`, the default: every request answers "fetch disabled";
- `RecordedFetcher`: the recorded bodies of a replay folder;
- a test's scripted fetcher.

Each source keeps a status file, `$OSA_PUBLIC_DATA/news/status/<source>.json`: the last try and success, the
items, failures in a row, the last error, the next try and a block per request after an HTTP 401, 403, 429 or 5xx
(doubled each failure, up to a cap). A poll never runs before its next try.

A refused key (401 / 403) rests the source's `auth_rest_sec` (30 minutes for the paid sources). The twin has the
engine's rules (`python/osa/data/news/service.py`, `source.py`, `sources.py`):

- **A key refused for days.** A source with `auth_rest_cap_sec` doubles its rest for each refusal in a row up to that
  cap; `benzinga` rests 30 minutes, 1, 2, 4 hours, then 6 hours at most, so a key refused for days is tried about four
  times a day. A good answer ends the rest at once. While a source's polls fail on a refused key, the staleness check
  raises one `news_key_refused_<source>` WARN a day (after `alert_after_failures` failed polls in a row) in place
  of its stale and failing alerts.
- **Marketaux's free plan.** The free supplement `marketaux` asks 20 watched stocks in one request every 30 minutes
  from 04:00 to 15:00 US Eastern (nothing outside those hours), with a budget of 24 requests a day; once the budget is
  spent it asks nothing until the next day.
- **Its quota answer.** An HTTP 402 from `marketaux` (the plan used up) spends the day's budget and rests the source to
  04:00 the next day with one WARN, `news_quota_marketaux`. It is not a failed poll: the poll job exits 0 and the
  staleness check raises no stale or failing alert for the source that day.

Tests: `python/tests/test_news_watch.py` (`test_marketaux_402_is_used_up_until_the_next_day`,
`test_a_key_refused_for_days_rests_longer_and_is_told_once_a_day`).

The minute pass of the news hot list waits, in the engine and in the twin's code alike, when it
runs in the first 5 minutes of the pre-market before the day's first quote snapshot is in (`"waiting"`, exit 0), and
fails on a stale snapshot after them. That wait is for a live pass only; the twin refuses `--live`, so a replay never
takes it.

## Items and the store

A store line is compact JSON with UTF-8 kept, in this key order: `id`, `symbols`, `time`, `title`, `summary`, `url`,
`publisher`, `publishers`, `api`, `apis`, `kind`, `tags`, `fetched`, [`extra`], `rating`, `rating_rule`,
`rating_conf`, `subjects`, [`symbol_ratings`]. The id is the first 8 bytes (hex) of the SHA-1 of the normalized title
and the US Eastern day, so the same headline from two sources on one day is one item.

The store is one append-only file per day, `$OSA_PUBLIC_DATA/news/items/<YYYY-MM-DD>.jsonl`. An item is new unless
its id or its source id is already known that day. A known item from a second source, or with a new symbol, is merged
and its merged line appended; the last line of an id is the item. Each add appends and fsyncs under the day file's
lock, so two writers never add the same item twice and nothing is lost on a crash. A torn last line is skipped by
every reader.

## Rating

The first rule of the rule table that matches the title and summary rates the item: `explode`, `up_lot`,
`up_little`, `down_little`, `down_lot` or `dumped`, with the rule's name and a confidence. Move words (plunge, surge)
count only in a sentence with no longer time frame. A trading halt is rated by its reason code. The per-symbol
ratings and subjects are not ported: `subjects` is `[]`.

## Staleness and alerts

The service judges each source and the whole service stale or fresh, writes `news/status.json` and raises an alert
with a daily cap per key (`var/alerts.jsonl`).

## The news veto

Before a long entry a core with `news_veto` asks the view: is there fresh dilution, offering, bankruptcy or delisting
news on this stock? The view reads today's and yesterday's store and `news/status.json` and answers `veto`, `reason`
and `stale`. The veto rules: the rating rules for an offering, an at-the-market program, an authorized share increase,
bankruptcy, delisting or going concern; or an SEC filing of form 424B*, S-1, S-3, F-1 or F-3 (with /A).

It fails safe. When the news is stale (no status, older than 15 minutes, or saying stale), the answer says so, and the
core's `news_stale_policy` decides: `block` refuses the entry, `allow` lets it through with "news stale" in the
decision's reason. Never a silent pass. See [Core settings](core_settings.md).

## Files other programs read

Written into the output root (the staging root until a root is handed over), never into the stock project's folder:

| File | What |
|---|---|
| `db/news/store/<day>/news.jsonl` | the store lines, byte for byte the day files |
| `news/watch.json` | the watched symbols, their tier, sources and last poll |
| `news/bus/events.jsonl`, `news/bus/wake` | events: new rated items, price spikes, the gap plan |
| `news/hot/pm_triggers.jsonl` | the 1-minute price and volume trigger's fires in the extended sessions |
| `news/hot/ah_watch/<day>.json`, `overnight_<day>.json` | the after-hours watch and the overnight scan |
| `news/hot/gap_plan/<day>.json` | the 04:01 gap plan |
| `news/hot/runners.json` | the runner detector |

## Commands

```sh
osa_services news feed [--since T | --hours H] [--symbols S,S] [--apis A,A] [--kinds K,K] [--cursor FILE] [--limit N]
osa_services news hot minute|boats|runners --recorded DIR [--at EPOCH] [--out DIR]
osa_services news backcheck --from T --to T --recorded DIR [--sources a,b] [--volume-vs DAY] [--json]
osa_services news calendar [show|set|fetch --replay DIR] ...
osa_services news facts [--out DIR] ...
```

- **feed** is what the options and trading-tool projects run to read the news: the store's own lines, oldest first.
  With `--cursor FILE` only the lines appended since the last run.
- **hot** runs one pass of the 1-minute trigger, the overnight scan or the runner detector on recorded bars and
  snapshots. `hot boats` runs only in the overnight venue's session (20:00 ET before a trading day to 04:00 ET of
  it). Outside the 20:00-04:00 hours, and in the session's first 10 minutes before its first snapshot, it exits 0
  with a note starting "waiting:". On a night with no session (Friday 20:00 to Sunday 20:00, the night before a
  market holiday) it exits 0 with a note starting "skipped: no overnight session" and writes nothing. In an open
  session a missing or stale snapshot (over 10 minutes old) is an error (exit 1).
- **backcheck** asks each source again, from recorded answers, for a window's items and looks each one up in the
  store: per source, the items, the ones missing and the latency. It can also compare the volume per source with a
  reference store.
- **calendar** and **facts** are below.

The engine's poll, check, status, replay and view commands are not wired in the twin yet; their parts are functions
of this package.

## E-mail as a source

Alerts sent by e-mail can be a news source. The twin opens no mail server: it reads message files from a folder,
`<dir>/<mailbox>/<n>.eml`, which models the server's search and move. Each message read is kept once in
`news/email/spool/` and remembered in `news/email/seen.json`, so it is never read twice.

## The calendar

`osa_services news calendar` keeps the economic and earnings calendar: each scheduled event's state (scheduled,
released, postponed, unconfirmed, cancelled), its time, the consensus and actual where a source has them, and every
revision. One file per scheduled day, `<output root>/db/news/calendar/<day>/calendar.jsonl`; a later line of an id is
its newer state. A person can set an event by hand (`calendar set`). The run also updates the macro events of
`etc/macro_calendar.json` that the cores pause on. In the twin `fetch` reads recorded answers (`--replay DIR`).

## The facts cache

`osa_services news facts` writes `news/facts/facts.json`: per symbol the cash, cash flow, float, short float, market cap,
average volume, shares outstanding, sector, industry, employees and the cash runway, with where each came from. The
symbols are the recent SIP gainers, the symbols already cached and the news watch list. The data comes from the FAM
fundamentals cache when it is young, else the fundamentals chain's saved table.
