# News

The news service, `osa_services news`: one poller per source, one store of day files, the files the options and
trading-tool projects read, the hot lists, the news veto, the economic and earnings calendar and the facts cache.

Python twin: [News service](../news_service.md)

## Pieces

| Piece | What it does |
|---|---|
| sources | one class per source (three paid news sources, free feeds (two more free article sources, `massive` and `marketaux`, with their own small daily budgets), the trading halts feed, company filings, press release wires, an e-mail alert source) |
| items | one item per story: times, an id from the normalized title, the store line, merging |
| rating | 38 rating rules, 13 tags and the halt codes (PCRE2) |
| feeds | RSS and Atom read with expat; a well-formed page that is not a feed is a failure |
| store | append-only day files, deduped |
| service | poll a source, apply its answer, check staleness, replay recorded answers |
| stream | the live news stream of one paid source (`news_stream`, `sources/alpaca_stream.cpp`) |
| watch | the watch list the per-symbol sources ask about (`news_watch.h`) |
| hot list | the hot list the SIP gather and the hold plans read (`news_hot_list.h`) |

## Commands

| Command | Job | What |
|---|---|---|
| `news poll --chain --live`, `news poll --source NAME --live` | `news_chain`, `news_source_*` | one poll |
| `news check` | `news_check` | staleness per source and overall, and the contract files |
| `news status`, `news view SYMBOL` | | each source's status; a symbol's recent items |
| `news replay --recorded DIR` | | a recorded poll, no network |
| `news hot minute\|boats\|runners` | `news_hot_*` | the hot lists the trading tools read |
| `news feed [options]` | | the news feed other projects read (as `automate/osa_news.sh feed`) |
| `news backcheck --from T --to T` | | ask every source again for a window: the takeover's news gate |
| `news calendar fetch\|set\|show` | `news_calendar` | the economic and earnings calendar, and the macro calendar refresh |
| `news facts` | `news_facts` | the nightly facts cache |
| `news stream --live` | `news_stream` (service, disabled) | the live news stream |
| `news hot list --live` | `news_hot_list` | the hot list |
| `news watch` | | build the watch list now and print its counts |
| `news sec-tickers --live` | `news_sec_tickers` | the filings source's ticker table, 03:20 and 15:20 |
| `news event --text "..." [--symbols A,B]`, `news event list` | | an event the owner types, for the cores that wake on news |

## Reliability

Each source keeps its own status and backoff; a failing source is alerted once, never once per poll.

The news chain is `"poll": "all"`: each run of `news_chain` asks all three paid sources (`finviz`, `benzinga`,
`alpaca`), one after another, each at its own interval and under the shared rate limiter
([Data providers](data_providers.md) "Rate limits"). All three write to the one store, merged by the source's own id
and by the item id (never by URL).

* **WARN per source.** A paid source that fails a cycle, or rests after a failure, while another paid source
  answered makes the `news` service a WARN that names it (A284). Its own alert `provider_failed:news:<name>` stays
  level error (on the change and once a day). A failed source rests 60, 120, 240, then 300 s (`probe_cap_sec`).
* **The free backup.** `nasdaq` is the chain's last entry, `"paid": false`, with no job of its own. It is asked only
  when no paid source answered that cycle; landing on it is the fallback FAIL (`provider_fallback:news`). When it is
  asked: the top 20 watched symbols, 10 s per request, 60 s for the whole poll.
* **Hard fail.** None answering is `provider_down:news`. The supplements keep their own jobs and statuses. A free
  supplement that is down is a `warn` alert (not pushed to the phone); the halts feed stays an error.
* **A refused key** (401 / 403) rests the source's `auth_rest_sec` (30 minutes for the paid sources). Benzinga's rest doubles with each refusal in a row up to 6 hours (`auth_rest_cap_sec`: 30 min, 1 h, 2 h,
  4 h, 6 h ...), so a key refused for days is tried about 4 times a day. While any feed of a source is blocked for a
  refused key, the staleness check raises one WARN a day, `news_key_refused_<src>`, in place of `news_stale_` /
  `news_failing_` / `news_feed_failing_` at every check (the source is still listed in `news check`; the chain's own
  `provider_failed` for a paid provider is unchanged).
* **The free supplements' budgets**. `massive`: the first 25 watched stocks, one request each, every
  10 minutes, hourly while the market is closed, 5 a minute. `marketaux`: the first 20 watched stocks in one request,
  every 30 minutes from 04:00 to 15:00 US Eastern (22 a day), nothing outside those hours; 10 a minute, 24 a day (its
  free plan allows 25). Marketaux's HTTP 402 is the plan's "used up for the day": the status gets `quota_day`,
  `next_try` is 04:00 the next day and one WARN is raised (`news_quota_marketaux`, once a day). It is not a failed
  poll (the job exits 0, the supplement chain counts it as an answer), and no stale or failing alert is raised for
  the source that day.
* **Polls under a minute.** The halts feed polls every 20 s and the filings and wires every 30 s inside one run of
  their every-minute job; a block moves the next try past the run.
* **Per feed.** Each request label of a source (a wire's feed) counts its own failures; at `alert_after_failures` it
  is listed in `feeds_failing` and alerted (`news_feed_failing_<src>:<feed>`).
* **When stale.** A source is stale with no success within `stale_min` from 04:00 to 20:00 on a trading day; news as
  a whole is stale when no source answered in 30 minutes, or no new item came in 30 minutes of the regular session
  (90 minutes outside it).
* **The back-check never hangs.** Every source's request has a time limit, connect included. `news/status.json` holds the staleness per source;
the cores' news veto uses it (`news_stale_policy`). The e-mail source reads saved alert messages from its mailbox
and moves them to a processed folder; its account and mailbox are never in the repository.

## The live stream

`news stream --live` (job `news_stream`, a service; it ships disabled) keeps one connection to a paid source's news stream and
gets every story seconds after it is published. The items go into the same store under the same source name and
article ids as the polls', so a story that comes both ways is one item; strong news goes on the bus at once. While
the stream covers the news (connected 5 minutes with nothing missed, a fresh status, a message in the last 30
minutes of 04:00-20:00) the chain does not poll that source. After a drop it reconnects with a growing wait, and the
polls run for the first 5 minutes of the new connection to read the gap. A refused key rests half an hour; one
alert, `news_stream_down`. Status: `news/stream/status.json`, every 15 s, also the heartbeat. One connection per
account.

## The watch list

The per-symbol and batch sources ask about the symbols of `news/watch_input.json`, best tier first: 0 the traders'
ledgers of today and the 1-minute movers, 1 the SIP lists (and each enabled SIP core's own day list), 2 the SIP
movers, 3 the TAM / FAM top 10, active plans and the profile watch lists, 4 the SIP candidates, 5 the symbols the
market wide sources named in the last 24 hours. Each `news check` builds it again; a poll builds it when it is missing
or over 10 minutes old. A list file whose last write is more than 2 trading days old, or missing, is skipped, listed
in `skipped` and raised once a day as a warn alert (`watch_source_stale:` / `watch_source_missing:`).

## Store and contract files

Items go to `news/items/<day>.jsonl` and the store day files; the bus (`events.jsonl`), the wake file, the halts
alert file and `watch.json` are the files the options and trading-tool projects read. Their bytes are the older
program's (CTest `news_contract`). Day files over 90 days old are removed at each `news check`.

Two bus kinds are not made from a news item: `macro`, an economic release at its time (sent once by `news check`),
and an event the owner types (`news event`). They are information for the cores that wake on them, never a rule or a
refusal. `news hot runners` puts one `spike` event per runner on the bus, once a day.

The e-mail source keeps the items of a poll whose store write failed in `news/email/pending.jsonl` and adds them
first at the next poll (the messages were already moved out of the searched mailbox).

## The hot list

`news hot list --live` (job `news_hot_list`, every minute) writes `news/hot/hot_list.json` from the engine's store; the
SIP gather, the hold plans (event warnings on a held stock) and the hold model's symbols read it. An entry is a hot
rating at `rating_conf` 0.5 or more, or a reaction rule's up_little item seen within 60 minutes; about 1 to 3 stocks;
seen within 240 minutes of publication; liquid by the facts cache. News of the closed market is aged from the next
trading day's 04:00 (`closed_max_hours`, `etc/news_hot.json`). A stock moving now (up 10% on 50,000 dollars, from
`news/hot/movers_1m.json`) needs only `rating_conf` 0.2. One entry per story: later copies go in `copy_keys`. A live
run also writes `var/news/news_symbols.json` (at most 60 stocks with strong news of the last 2 hours, which the price
feed follows) and the hot picks the next SIP run analyzes ([Lists](lists.md)). The per-item `symbol_ratings` are
kept; `subjects` is not.

## The news veto

A core with `news_veto` refuses an entry on fresh dilution, offering, bankruptcy or delisting news within
`news_veto_hours`; `news_stale_policy` says what happens when the news itself is stale. The session asks it for every
long entry of such a core, after the other entry guards; the manager reads the store at most once a minute and keeps
every answer in the core's `inputs.jsonl`, so a restart answers the same. A refusal is a `news_veto` decision; a
recorded day's replay sets no veto.

## The calendar

`news calendar fetch` (job `news_calendar` at 05:45, 12:45 and 18:45; it ships disabled) builds `db/news/calendar/<day>/calendar.jsonl` from the calendar chain and the official
release schedules, then refreshes `etc/macro_calendar.json` for the fetched window. `set` adds a manual override.
The calendar chain has one free source and no fallback, so `etc/ready.json` marks it `alert_only`: a failed or stale
calendar is a WARN in readiness, never a block; the macro calendar keeps its last good file.

## The facts cache

`news facts` writes `news/facts/facts.json` nightly: recent SIP gainers first, the FAM cache, then the fundamentals
chain, then the float fill from the newest profile table.
