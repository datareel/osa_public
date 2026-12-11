# OSA news reader, news database and news process manager

News feeds OSA SIP (the catalyst score, the session lists), TAM and FAM (news on the cards and in the CSV
files). Until 10/2026 SIP's only source was yfinance `Ticker.news`, and it has returned nothing for every
stock since about 2026-10-16. yfinance 1.7.0 (the newest release) POSTs to
`finance.yahoo.com/xhr/ncp?queryRef=latestNews`, which now answers 404, and yfinance hides the error and
returns `[]`. So `News_Count` was 0 for every stock and the catalyst score was always 0.

The news stack replaces it: many sources read by one background process into one database that all three
models read.

```
 news APIs (python/osa_news/osa_news/apis)          news manager (osa_news_manager.sh)
   finviz  yahoo  nasdaq  sec  sec_filings   --->   polls each API on its own cadence     --->  $OSA_DATA/news
   wires  nasdaq_halts  google  (benzinga,                                                       store/ by_symbol/
   alpaca with keys; 7 frameworks)                                                              watch.json
                                                                                                    |
   SIP  (news_source.py: the database, else a direct fetch, 15 min cache) <-------------------------+
   TAM / FAM  (osa_hold Runner.attach_news: cards + CSV columns)         <-------------------------+
```

Code: `python/osa_news/` (package `osa_news`), `python/osa_sip/osa_sip/news_source.py`,
`python/osa_hold/osa_hold/run.py` + `report.py`. Tests: `python/osa_news/tests` (offline, canned answers for
every API), `python/osa_sip/tests/test_news_source.py`, `python/osa_hold/tests/test_news.py`.

## The API stack

The same layout as the SIP trader's `broker/apis`: `apis/<name>.py`, `NEWS_API_NAMES`, `get(name)`. Each API
has `NAME`, `TITLE`, `IMPLEMENTED`, `KIND` (`per_symbol`, `batch`, `market_wide`), `KEYS`, `DEFAULTS` and
`fetch(symbols, since)`, which returns items in one format (`items.py`).

| API | Kind | What | Keys / needs | Default cadence (fast / slow) |
|---|---|---|---|---|
| `finviz` | batch (10) | Finviz Elite news export CSV | `FINVIZ_AUTH_TOKEN` (secrets database) | 1 min / 30 min |
| `benzinga` | batch (50) | Benzinga news API | `BENZINGA_API_KEY` | 1 min / 15 min |
| `alpaca` | batch (30) | Alpaca news API (Benzinga sourced) | `APCA_API_KEY_ID`, `APCA_API_SECRET_KEY` | 1 min / 15 min |
| `massive` | per symbol | Massive ticker news (`/v2/reference/news`); Benzinga news (`/benzinga/v2/news`) with the Benzinga add-on: add `benzinga` to `sources` | `MASSIVE_API_KEY` | 10 min / 1 h, 5 a minute |
| `finnhub` | per symbol | Finnhub company news | `FINNHUB_API_KEY` | 10 min / 1 h, 50 a minute |
| `alphavantage` | per symbol | Alpha Vantage news and sentiment (one ticker a request) | `ALPHAVANTAGE_API_KEY` | 1 h / 6 h, 20 requests a day |
| `marketaux` | batch (20) | Marketaux news (3 articles a request on the free tier) | `MARKETAUX_API_TOKEN` | 15 min / 2 h, 90 requests a day |
| `yahoo` | per symbol | REMOVED 11/20/2026 (as in PROD: no yfinance news). A disabled framework slot, never polled | - | - |
| `nasdaq` | per symbol | api.nasdaq.com news by symbol | - | 10 min / 1 h |
| `sec` | market wide | EDGAR latest filings feed: 8-K, 6-K, S-1, S-3, 424B, SC 13D/G | `user_agent` with a contact e-mail | 30 s / 15 min |
| `sec_filings` | per symbol | data.sec.gov submissions of each watched company | `user_agent` | 30 min / 6 h |
| `wires` | market wide | PR Newswire, Business Wire, GlobeNewswire, Accesswire RSS; tickers from "(NASDAQ: XYZ)" | - | 30 s / 15 min |
| `nasdaq_halts` | market wide | Nasdaq Trader trading halts and resumptions | - | 20 s / 15 min |
| `google` | per symbol | Google News RSS, only for symbols nothing else covered in 72 h; headline must name the ticker | - | 30 min / 6 h |
| `polygon`, `tiingo`, `webull`, `stocktwits` | | frameworks only (`IMPLEMENTED False`, off): settings, key names and endpoint notes (Polygon stays its own API, apart from Massive) | | |

The fast window is 4:00-20:00 ET on weekdays; overnight and on weekends each API polls at `slow_poll_sec`.
On an early close day (the SIP manager's `early_closes` over the built-in NYSE half days) `fast_to` moves back
with the close as the SIP schedule does (20:00 -> 17:00 on a 13:00 close), and with it the wake and content check
windows (PROD Calendar::in_fast_window).

**Settings** per API: `$OSA_DATA/news/<api>/api_settings.json` (`osa_news.sh apis --init` writes them with
the defaults): `enabled`, `poll_sec`, `slow_poll_sec`, `rate_per_min`, `batch_size`, `max_symbols` (per
poll), `timeout_sec`, `lookback_hours`, `sip_direct`, plus the API's own (`sources` for yahoo, `forms` and
`user_agent` for sec, `feeds` for wires, `only_uncovered_hours` and `require_symbol` for google).

**Keys**, the same way as the SIP trader's: production reads them from the encrypted secrets database
(`automate/drsecrets.sh`, group `news`, one EPDB record per service: `news/sec`, `news/alpaca`, `news/massive`,
`news/finnhub`, `news/alphavantage`, `news/marketaux`, `news/benzinga`, `news/polygon`, `news/tiingo`);
`osa_news.sh` and `osa_news_manager.sh` source them before Python starts. A key the store does not have is read
from the encrypted secrets database only (automate/osa_keys.sh news, docs/automation/osa_keys.md; no key file is read,
a plaintext one is refused and named: `automate/osa_key_files_migrate.sh` moves it). Variables: `OSA_SEC_USER_AGENT`,
`APCA_API_KEY_ID`, `APCA_API_SECRET_KEY`, `MASSIVE_API_KEY`, `FINNHUB_API_KEY`, `ALPHAVANTAGE_API_KEY`,
`MARKETAUX_API_TOKEN`, `BENZINGA_API_KEY`, `POLYGON_API_KEY`, `TIINGO_API_KEY`. The Finviz token is the one the
SIP screens use (`~/.finviz_auth` -> drsecrets group `finviz`). Keys never go on a command line, into a settings
file or a log; every error message has them replaced by `<redacted>`. An API without its key is skipped quietly.

- `osa_news.sh keys`: per variable, whether the encrypted store, the dev file and the loaded environment have
  it (never a value). `osa_news.sh check` prints the same table first.
- `osa_news.sh keys --import` (dry run) / `--import --apply`: copies the dev file's keys into the encrypted
  store on the workstation (`epdb_auth_tool --update-record`, or `--add-record` for a new record, values only
  on its stdin), then `drsecrets.sh check news`.

**SEC**: the SEC requires every program to send a User-Agent naming the operator with a contact e-mail
("Name admin@example.com") and at most 10 requests a second. Without one, `sec` and `sec_filings` stay off.
Set `OSA_SEC_USER_AGENT` in the secrets database (record news/sec) or `user_agent` in `news/sec/api_settings.json`.

Checked live 2026-10-31: GlobeNewswire answers 403 Access Denied to programs from the workstation and
Accesswire's public RSS address is unknown (empty in `feeds`); both are read once a working address is set.
Yahoo's RSS feed answers 429 after a few dozen requests, so it only stands in when the search API fails.

## The item and the database

An item: `id`, `symbols`, `time` (UTC), `title`, `summary`, `url`, `publisher` / `publishers`, `api` /
`apis`, `kind` (`news`, `filing`, `press_release`, `analyst`, `halt`), `tags`, `fetched`. The id is a hash of
the normalized title and the item's US Eastern day, so the same headline from several APIs is one item:
the symbols, publishers, APIs and tags are joined and the earliest time is kept. Tags: the SIP catalyst
tags (`osa_sip/catalysts.py CATALYST_TAGS`, kept the same by a test) plus `Offering`, `13D` and `Halt`.

Under `$OSA_DATA/news`:

| Path | What |
|---|---|
| `store/YYYY-MM-DD/news.jsonl` | every item of that ET day, append only; a merged item is appended again (the last line of an id wins) |
| `store/.lock`, `store/last_write` | the writers' lock (manager, SIP direct fetch, CLI); the time of the last new or changed item |
| `by_symbol/<SYM>.json` | the symbol's items of the last 90 days, newest first (at most 400): what the reader reads |
| `archive/YYYY-MM-DD.news.jsonl.gz` | days older than 90, gzipped by `osa_log_rotate.sh rotate` (`osa_news.sh archive --apply`) |
| `watch.json` | the manager's watch list with each symbol's tier and last poll (SIP's coverage check) |
| `<api>/api_settings.json` | each API's settings; `sec/company_tickers.json` the SEC CIK map (a day) |

Items older than 90 days (some APIs send a year of history) are not stored. `osa_news.sh rebuild` writes
every `by_symbol` file again from the day files.

**Merge batching** (`merge_batch_min`, default 5, hot reloaded; 0 = off, every merge written at once; 11/23/2026).
Most lines of a day file were merges that only added a symbol: nasdaq's per-symbol queries return the same
market-wide story for every symbol asked, and each one appended the whole item again (11/20: 89,401 lines, 110 MB,
for 5,740 items whose final lines are 4.7 MB). The news manager now holds a merge that changes nothing but
`symbols` / `subjects` / `symbol_ratings` in memory and writes each item at most once per `merge_batch_min`
minutes. Any other change (a summary, a publisher, an API, a rating, an earlier time) and every new item is written
at once, and that line carries the held symbols with it. The held merges are written on the stop, at the Eastern day
rollover and before a rebuild, so a restart loses nothing. A reader of the files (by_symbol, SIP, TAM / FAM,
osa_ingest, osa_news_db) sees a held symbol up to `merge_batch_min` late, and **a crash of the manager loses at most
`merge_batch_min` minutes of symbol additions** (the next poll of those symbols adds them again). The other writers
(SIP's direct fetch, the CLI) write at once as before; a newer line of theirs is merged under the held symbols.

**The reader** (`osa_news/reader.py`, standard library): `news_for(symbol, since=None, kinds=None,
days=None, limit=None)`, `summarize(items)` (count, tags, APIs, publishers, kinds, latest, age), and
`Coverage(data).covered(symbol)`: the manager runs (holds its lock, fresh heartbeat, not paused) and polled
the symbol in the last 20 minutes.

## The news rating and the hot list

Every item is rated one of six by what it should do to the price (`osa_news/rating.py`, applied when the item
is made and again after a merge; `rating`, `rating_rule`, `rating_conf` on the item and in the index):

| Rating | Rules (first match wins, strongest first) |
|---|---|
| `explode` | buyout / go private / per share in cash, FDA approval / breakthrough designation, short squeeze |
| `up_lot` | beat and raise / raised guidance, positive pivotal data, upgrade to buy, a billion dollar contract or a deal with a major, surge 30%+, S&P index add |
| `up_little` | beat, price target raised, buyback / dividend raise, contract / launch / partnership, regains compliance, no rule (neutral) |
| `down_little` | law firm "investors with losses" ads, downgrade / target cut, miss, lawsuit / probe / recall, executive leaving |
| `down_lot` | offering (registered direct, ATM, S-1 / S-3, 424B1/3/4/5), guidance cut / dividend suspended, failed trial / CRL / clinical hold, delisting notice / going concern / reverse split, plunge 30%+ |
| `dumped` | fraud / SEC charges, bankruptcy, FDA rejection, auditor resigns / restatement, SEC trading suspension |

No rule: up_little or down_little by its good and bad words. A news-pending halt has no direction (up_little,
low confidence: never hot alone). `osa_news.sh rate "headline"` shows how a headline is rated. Later stages
calibrate the rules against the price move after each item.

**Subjects** (`osa_news/subject.py`, 2026-10-31 after "Zdit stock plunges as a search giant cuts its traffic" was
rated down_lot for GOOG): each item records the symbols it is ABOUT (`subjects`): the ticker or the company's name
(facts: the screener tables, the SEC ticker list) in the headline, or a source that names the company (an SEC
filer, a halt, a Finviz / Alpaca / Benzinga / Marketaux item tagging 1-2 tickers). Only subjects make an item
hot or feed the news gate (and through them SIP's news slots and TAM / FAM's warnings); every symbol still keeps
the item as context in its news. `osa_news.sh hot --refilter [--apply]` drops older hot entries that only
mention their ticker; `osa_news.sh rebuild` adds `subjects` to items indexed before.

**The hot list** (`osa_news/hot.py`, `$OSA_DATA/news/hot/hot_list.json`, 24 hours): new items rated
explode, up_lot, down_lot or dumped with confidence 0.5+, read at most 4 hours after they were published,
about a stock with price $1+ and average volume 300K+ (the facts in the Finviz screener tables, the nightly
facts cache and the last SIP candidates, `facts.py`; a stock they do not know is kept with liquidity
"unknown"). `hot/events.jsonl` logs each one with its timings (published, seen, rated). The manager puts hot
symbols on watch tier 0 at once. Settings: `hot/settings.json` (`ratings`, `min_conf`, `max_age_min`,
`keep_hours`, `min_price`, `min_avg_volume`). `osa_news.sh hot` lists it.

- **SIP**: each run reads the hot list of the last `news_hot_max_age_min` (240). Up-rated stocks (explode,
  up_lot) are analyzed even when no screen found them (Source `News hot`) and get 5 minute bars; up to
  `daytrade_news_slots` (3; `--daytrade-news-slots`) with a plan scoring `news_hot_min_score` (35) hold a spot
  on the day trade list and the pre-market / after-hours session lists. A stock with fresh down_lot / dumped
  news is kept off the long lists (`news_hot_block_down`). Columns: `News_Rating` (the strongest of its
  news), `News_Hot_Rating`, `News_Hot_Title`, `News_Hot_Time`, `News_Slot`. `--no-news-hot` turns it all off.
  A run's snapshot keeps the hot list it read, so shadow runs replay it.
- **TAM / FAM**: each run adds the up-rated hot stocks of the last 24 hours to the pool (scored like any
  other); down_lot news after a plan was issued raises a TRIM warning and dumped news a SELL warning on it
  (follow runs too).

## The closed-market queue (weekends, holidays, overnight)

News is read, rated and checked all the time. A hot item read while the market is closed (20:00-04:00, a
weekend, a holiday: the manager's `holidays` plus the SIP manager's list) waits on the hot list (past
`keep_hours`, up to a week). From `queue_open_at` (03:58) on the next trading day the manager requeues them
(`hot.requeue`, `queue_days` 5): a fresh instant check with a fresh quote, and the ones still explode / up_lot /
down_lot / dumped get `fresh_at` = the 4:00:00 open (not fresh before it: `read_hot` skips a future
`fresh_at`), so SIP's 4:00:00 run finds the list already written and picks them (hot picks within
`news_hot_max_age_min` of the open, by their rating after the check), the news gate counts them from the
open (live too), and TAM / FAM read them. A second pass at 4:00 (`fast_from`) requeues what was read in
between and, when it finds any, asks the SIP manager for a run. `events.jsonl` logs a `requeued` line each.
`cpp/bin/osa_news --queued` shows the queue (queued with the recheck time, fresh, dropped).
Settings: `queue_enabled`, `queue_days`, `queue_open_at`, `fast_from` / `fast_to` and `queue_ratings` (the ratings,
after the open's check, that become fresh) in `$OSAvar/osa_news_manager/config.json`, and the hot list's
`ratings`, `min_conf`, `calibrated_conf`, `max_age_min`, `keep_hours`, `min_price`, `min_avg_volume` in
`$OSA_DATA/news/hot/settings.json`: the settings window's **News queue and hot list** page edits both, with the
change history (`osa_sip_settings.py gui --window news`; `show|check|history news-queue|news-hot`), then
`osa_news_manager.sh reload` (which re-reads both files). `osa_sip_settings.py catalog` prints every settings
page as JSON for other settings windows.

## News 24x7 (2026-11-01)

personal: "The news queue and hot picks run 24x7". Besides the fetching, rating and hot list (always on):
- **Provisional checks**: a check without bars of the current session (the market closed, or no quote) scores no
  VWAP / volume and is marked `provisional`; it never makes an entry stronger than its last real check
  (`check.kept_rating`). In the fast window the news manager checks provisional entries again every
  `provisional_recheck_sec` (300, at most `provisional_max` 20 a pass) until a check has the session's bars.
- **Slow checks**: a queue pass checks for at most `queue_pass_budget_sec` (60) a tick, writes each entry as soon
  as it is checked and beats the heartbeat after each one, so a pass of slow quotes is never taken for a hang
  (hang_sec 180); the next tick resumes with the rest. An Alpaca refusal, timeout or network error pauses Alpaca
  for 5 minutes (Yahoo answers meanwhile).
- **Bars**: the check's quote comes from today's 1 minute bars, Alpaca SIP first and Yahoo when Alpaca fails (no
  keys, the plan refuses recent SIP, an HTTP error, no bars: `bars.py`); the check records the `source` and why
  Alpaca was passed over (`fallback`), and the volume in the 1 / 5 / 15 / 30 minutes after the news against the
  stock's own pace before it (`volume_after`, a note for now). A market-wide scan can't fall back to Yahoo.
- **The night refresh**: at 20:00 on the nights from Sunday to Thursday, while overnight trading is on
  (`night_poll`), the queue's items get a check and count as fresh from then (`requeued_for: night`), and the
  trader manager is woken (news/hot/trader_wake: a night pass at once). The night trader counts an item from its
  fresh_at (within `news_night_max_age_min`). The open's 03:58 pass checks them again and makes them fresh from
  4:00. `queue_night` turns it off.
- **Options activity** (`options.py`, a note, 0 points until the learning job can measure it): today's option volume
  of the expiries within 30 days from Alpaca's OPRA snapshots, Yahoo's chain when Alpaca fails - call / put volume and
  their ratio, volume over open interest (Yahoo only: Alpaca's snapshots have none), near-the-money calls expiring
  within 14 days, and the call volume's jump since the item's previous check; the check records `options` with its
  `source` and `fallback`.
- **The Yahoo shadow** (the Alpaca month, `shadow_yahoo`): when Alpaca SIP answered, the check also reads Yahoo's
  bars and records `shadow` (Yahoo's volume after the news and its lag) next to Alpaca's (`volume_after`, `lag_sec`),
  with no effect on the score; each 'checked' line in events.jsonl carries both, for the learning job to compare
  lead time and catch rate.
- **Closed-market pace**: on weekends, holidays and overnight the APIs in `closed_poll_apis` poll at least every
  `closed_poll_sec` (300; never under their own poll_sec).
- **Run probability**: `hot.run_probability` puts `run_prob` on each requeued entry from the runner study's priors
  once the learning package (branch news-learn) is installed; None until then.

### Install order and failover (news queue settings)

- **Install the code before using the settings page on a node.** A config.json saved with keys newer than the
  manager's code (`queue_enabled`, `queue_ratings`; and the 24x7 keys `queue_night`, `queue_pass_budget_sec`,
  `closed_poll_*`, `provisional_*`, which a manager on the settings page's own commit also rejects) makes a news
  manager older than the page's code refuse to load it (unknown settings), so update a node's code (osa_update.sh)
  first.
- **Per node**: `$OSAvar/osa_news_manager/config.json` is the node's own and is not synced, so a queue change on the
  workstation does not reach the backup (save it there too). `news/hot/settings.json` is under `$OSA_DATA` and is synced:
  a failback sync overwrites a workstation save made while the backup held the resources (save it again after the
  failback).

## The instant check, the wake and the timings

Each new hot item is checked at once on a worker thread (`osa_news/check.py`, manager settings `check`,
`check_quote`): lookups (the facts: screener tables, `news/facts/facts.json`, the FAM fundamentals cache, the
news database) plus one quote (today's 1 minute bars with the extended hours). Measured live 10/31: 0.1-0.9 s
a stock.

| Check | Effect |
|---|---|
| price over / under today's VWAP | +1 in the news' direction, -1 against it |
| volume already 2x+ the daily average | +1 |
| RSI over 85 on up news | -1 (already run) |
| today's move over 3 ATRs on up news | -1 (the move may be done) |
| float under 20M on explode / up_lot | +1 |
| short float 15%+ on up news | +1 (squeeze fuel) |
| cash runway under 6 months on up news | -1 (an offering is likely) |
| an offering / shelf filing or headline in the last 90 days on up news | -1 |
| trend vs the 20 / 50 day averages, 52 week high within 3%, market cap under $50M | notes |

Verdict: -2 or worse (-1 for explode / dumped) downgrades one step (explode -> up_lot ...), +3 or better
upgrades up_lot / down_lot one step, else confirm. The result goes on the hot entry (`check`,
`rating_after`) and `events.jsonl` (`checked`, with seconds after publication).

A checked item still explode / up_lot after the check, in the fast window, **wakes** the SIP trader manager
(`news/hot/trader_wake`, which it watches like a new SIP list) and asks the SIP manager for a run now (so the
hot pick is analyzed and listed), at most once every `wake_gap_sec` (300). Manager settings `wake_trader`,
`wake_sip`.

**Timings** per hot item in `hot/events.jsonl`: published, seen (first read: the poll cadence decides it; the
market-wide feeds poll every 20-30 s in the fast window), rated, checked (`seen_sec`, `rated_sec`,
`checked_sec`, `check_sec`); ordered comes with the news trading stage.

**Facts cache** (`osa_news.sh facts`, cron 02:40 commented in `osa_models_prod2.crontab`): the cash runway (cash,
operating cash flow, months of cash at the yearly burn) that the Finviz Elite tables do not have; price, volume,
float, short float and market cap come from the tables every SIP run downloads. Yahoo is asked only for companies
under `--runway-max-cap` ($2B) or of unknown size, 6 requests at once (`--workers`), at most 300 a minute in all
(`--rate`); the FAM fundamentals cache when under 72 h old. Into `news/facts/facts.json`. About 700 symbols in
2-3 minutes (measured 0.2 s a symbol; the first, serial version took 28 minutes for 1,470). It prints its progress
and saves the file every 100 symbols, and skips symbols read less than `--fresh-hours` (20) ago, so a run stopped half
way (Ctrl-C) resumes where it was when started again (`--fresh-hours 0` reads them all; `--max N` caps the list).
Bounded so the 02:40 run never reaches the next one: a Yahoo request unanswered for `--request-timeout` (30 s)
counts as failed, after `--max-minutes` (30) the run saves what it has and stops, and `news/facts/facts.lock` lets one
run at a time (a second one exits 3).

## News trading: size, counts, the runner detector, the ladder, the news_trader core

Trade settings (`broker/settings.py`, explained in the settings GUI's "News picks" group):

| Setting | Default | What |
|---|---|---|
| `news_size_factor` | 2.0 | explode / up_lot news picks (News_Hot_Rating on the SIP list): the position limits x this |
| `news_outside_trade_counts` | true | news buys do not count toward `max_trades_per_day`; they still count toward the daily loss, the kill switch, exposure, open positions, orders and settled cash, and keep their stops |
| `news_min_score` | 35 | a news pick's score floor (the lower of it and the normal floor) |
| `news_only` | false | trade only news picks (the news_trader core) |
| `runner_ladder_shares` | [1000, 5000, 10000] | runner mode: shares by strength 0-2 (gain 2x / 4x the minimum, detector score 5+, explode news) |
| `runner_max_capital_pct` | 50 | the ladder's cap: % of the day's working capital (settled cash) |
| `runner_max_volume_pct` | 5 | the ladder's cap: % of the session's volume so far |
| `runner_detector` | true | runner mode also tries the news runner detector's runners |

| `news_gate` | true | before every entry, long and short (`broker/news_gate.py`): no long on fresh down_lot / dumped news, no short on fresh explode / up_lot news (the rating after the instant check) |
| `news_gate_hours` | 6 | how recent "fresh" is |
| `news_only_sessions` | [] | sessions (pre, regular, post) in which only fresh-news entries are made: longs on up news, shorts on down news |

Live (`live_settings`, `live_rules`) always trades news at factor 1, counted, without the ladder. Each news
buy writes a `news_entry` ledger line and its `ordered` timing to `news/hot/events.jsonl`.

**The news runner detector** (`osa_news/runners.py`, the news manager every `runner_sec` (60) in the fast
window, `news/hot/runners.json`): candidates are the hot list's explode / up_lot items of the last 2 hours,
today's halts and the session's gainers screen (top 25); one batched request gets their 1 minute bars (2 days,
extended hours; 33 stocks in 5.6 s live). Points: explode news +2 / up_lot +1, volume surge +1 (last 15 min 2x
the session's average, or the session volume over the daily average), accelerating +1, float under 20M +1,
up-halt +1. A runner has a 10%+ session gain and 3+ points. The trader's runner mode adds them to its
candidates (fresh within 3 minutes); a core decides by its own `runner_mode` / `runner_detector`.

**The news_trader core**: `osa_core.sh init news_trader --preset news_trader` (virtual, shadow data): only
news picks (`news_only`), runner mode with the detector and the ladder, the personal core's runner exits
(pressure exits, trail from 5% / 3%, wide trail 5% from 20%, breakeven from 3%), 4:00-20:00
(`extended_hours`), news x2 and outside the counts. Its results show in `osa_core.sh replay --core news_trader`
like any core (the replay has the SIP lists' news picks; the detector's live runners are not in the snapshots).
Dev cores read production's news database (`OSA_CORE_MAIN_DATA`).

Not built yet: a re-entry after a halt or a pullback (the trader buys a ticker once a day; changing that is a
trader rule change of its own).

## Overnight news trading (Webull's NIGHT session)

`broker/night.py` (design rule 2026-10-31, "the news plays can happen anytime"): Webull's overnight session,
20:00-04:00 ET on the nights from Sunday to Thursday (the morning after must be a trading day: the SIP manager's
holidays), `support_trading_session` NIGHT, LIMIT orders, whole shares. **Paper only and off by default**: live
refuses it (`live_settings` / `live_rules` force `news_overnight` off, the CLI refuses `night --mode live`) and the
virtual broker cannot simulate it (no overnight bars). Turn it on with `news_overnight: true` in
`trade_settings_paper.json` (the settings GUI's "Overnight news" group); the paper trader manager then runs
`osa_trader.sh night --mode paper` itself (`night_cycles` auto) and the news manager polls at `poll_sec`
overnight (`night_poll` auto). No crontab change.

| What | How |
|---|---|
| ledger | `trading/webull/paper/night/<evening YYYY-MM-DD>.jsonl`, apart from the day ledgers (the day's counts, limits and kill switch never see a night trade); client order ids carry the evening's date and `n` legs |
| entries | until `news_night_last_entry` (03:00): hot list explode / up_lot items (the rating after the check) published in the last `news_night_max_age_min` (60), whose stock is the item's subject (by_symbol `subjects`), at `news_min_price`+, not refused by the news gate, at most `news_night_max_positions` (3), one buy a ticker a night |
| size | `news_max_position_dollars` x `news_night_size_factor` (0.5), within the news book's exposure room and the settled cash; a limit `news_night_entry_pad_pct` (1%) over the quote, cancelled after `news_night_entry_ttl_min` (10) |
| prices | Webull quote snapshots, FRESH only: a price whose trade (the snapshot's trade time) is older than `night_quote_max_age_min` (15) is stale. Webull's snapshot keeps the after-hours price all night (11/1-11/2 paper: AMZN 240.80 on every pass while it traded 240.88-242.40 overnight), so Alpaca's overnight feed (`night_quote_feed`, `boats`: the latest overnight trade, or the bid/ask midpoint when that is newer and under a 2 % spread) prices it instead. With no fresh price: no entry, no stop decision, no P&L mark (a `night_quote_stale` line); the flatten still sells at the stale price. `night_quote` lines carry `source` and `age_s` |
| exits | a resting take-profit LIMIT (session NIGHT) at tonight's overnight list Target 1 for the ticker when it is over the cost (`night_take_profit_from_list`), else `night_take_profit_pct` (3%) over the cost (a `night_target` line with the basis; it was `news_target_cap_pct`, 100 %, a placeholder never hit); a WATCHED stop `news_night_stop_pct` (8%) under the cost, trailing the highest quote by `news_night_trail_pct` (8%) once it is `news_night_trail_from_pct` (10%) up; it sells only after `news_night_stop_confirm` (2) passes in a row, a minute apart, at or under it |
| end of night | from `news_night_flatten` (03:40) buys cancelled, everything sold at a limit under the quote, re-priced each pass; still held at 4:00: sold in the pre-market (session ALL), from 9:30 at the market |
| eligible | before a buy the trader asks Webull whether the stock trades overnight (the instrument's `overnight_trading_supported`, once an evening per ticker, kept in `night/overnight_<evening>.json`); a stock it can't trade overnight gets a `refused` line and no order, so its news stays queued for the 4:00 pre-market; an `OPENAPI_OVERNIGHT_CANT_SUPPORT_TICKER` refusal is recorded the same way, never as a reject (it does not count toward `news_night_reject_trip`); any refused buy also puts the ticker on `night/ineligible.json` for 14 days (the fallback when Webull can't answer); `night/eligible.txt` (one ticker a line), when it exists, is the only tickers tried |
| settled cash | `night_min_settled_cash` (0 = not set): when set, settled cash only (never unsettled sale proceeds) must cover it plus the buy, else a `refused` line and the news stays queued for 4:00; Webull's cash accounts buy overnight from "Available to Withdraw" (settled) cash, and same-day sale proceeds can't fund that night |
| live | an OPTION, off: `live_night` (with `live_night_size_factor` 0.5, `live_night_max_positions` 1, `live_night_exit` flatten_by_0355 or carry) lets `night --mode live` run only when the broker's live switch is on AND live_night is true (`live_night_refusal`; the CLI, the night trader and the trader manager's live night slot all ask it); live always needs settled cash for the buy, and keeps the overnight-eligible check, limit orders, the watched stop, the kill switches, max_orders_per_day and skip_account_held |
| risk | the news kill switch (`KILL_NEWS_paper`: a news kill from the day still holds at night); `news_night_max_loss` (1000) on the night's P&L trips it and sells; `news_night_reject_trip` (5) refusals a night trip it; the regular kill switch stops the night only for broker trouble; `trading/KILL` stops everything |
| manager | a night pass every `night_min` (5) minutes 20:00-04:00, every `night_fast_sec` (60) while the night holds or works something (in the morning too, until sold) |
| updates | `osa_update.sh` refuses from 5 minutes before `news_night_flatten` (or earlier when its pause would reach it) until 04:00 on Monday-Friday mornings while a paper profile (production's or a core's) has `news_overnight` on; `--force` overrides (`automate/tests/run_osa_update_guard_tests.sh`) |

**Live overnight, before enabling it.** Before `live_night` is ever turned on, know two limits: (1) `live_night_exit: carry` is not a true overnight hold: selling starts at 03:59 in the overnight session and continues from 04:00 through the pre-market and into the regular session until it fills. (2) `max_daily_loss` does not count the night ledger: overnight, only `news_night_max_loss` (which trips the news kill switch and sells) and the regular kill switch apply.

Every read of the news database in the trader fails open (bad or missing data = no news): the news gate, the
runner detector's file, the halt check, the order timing record, and the night's hot list and subject checks
(no proof that an item is about the stock = no night entry).

## The news window (C++)

`cpp/bin/osa_news` (`cpp/osa_news/README.md`): a native wxWidgets window that tails the day's news file and the
hot list every second, newest first, coloured by the six ratings, filters by rating / source / session /
ticker / hot only, hot items in bold with their check, details of the selected item, double-click opens the
article. `--dump` prints the filtered items as CSV, `--snapshot=FILE.png` draws the list. Builds on RHEL 10
and RHEL 9.

## Public files and the technical gate

None of this reaches the website. Public files carry technical reasons only. Every list and every entry, news
picks included, must pass the technical confirmation gate. See osa_technical_gate.md.

## How SIP, TAM and FAM read it

**SIP** (`news_source.NewsStackProvider`, wrapped around the market data provider in `cli.py`):
`ticker(symbol).news` answers from the database when the manager covers the symbol (no request at all);
otherwise the run fetches it directly through the APIs with `sip_direct` (Finviz for every symbol in
batches, Yahoo for the run's first 30, Benzinga / Alpaca with keys) within 30 s, keeps each symbol's answer
15 minutes in `$OSA_DATA/proc/osa_sip/cache/news_stack` (the SIP disk cache, `OSA_SIP_CACHE=off`) and writes
the items to the database. `pipeline.prefetch_news` does that for the whole run at once before the analysis.
The snapshot recorder sits on top, so a shadow run replays the news its production run read.
New candidate columns: `News_Sources` (the APIs that had the stock's news in `news_days`) and
`News_Age_Min` (minutes from the newest headline to the run's time). The catalyst score formula is unchanged
(tagged news 10, other news 6). `OSA_SIP_NEWS=off` reads no news; `OSA_SIP_NEWS=yahoo` reads no news either
(as osa_prod: yfinance `Ticker.news` has been empty since about 2026-10-16).

**TAM / FAM** (`osa_hold Runner.attach_news`, both models): every stock on a page gets `News_Count`,
`News_Tags`, `Latest_News`, `Latest_News_Time`, `News_Sources` (also in the top 10 / watch list CSV files)
and its card a folded "News (N in D days)" list of its newest headlines with links. TAM shows 7 days, FAM
30 (`news_days` on the model). They read the database only (the manager watches their top 10s, plans and
every profile watch list); no score changes yet.

## Rating calibration (osa_news.sh calibrate)

`osa_news/calibrate.py`: for each stored item of the last `--days` (90) and each symbol it is ABOUT (its subjects),
the reaction day is the first session whose close came after the item (published before 16:00 ET on a trading day:
that day), against the close before it: close, high, low, next close (Yahoo daily bars, cached in
`news/calibration/daily.json`). A rating is right when: explode high +15%; up_lot high +5% and the close up;
up_little the close up; down_little the close down; down_lot low -5% and the close down; dumped low -15%. Per rule,
the calibrated confidence is the hit rate shrunk toward the rule's own confidence (10 items of it), for rules with 20+
items. Writes `news/calibration/calibration.json` and `report.txt`; 95 days (5,112 item-stock pairs) took 29 s.

The hot list's min_conf filter uses each rule's calibrated confidence (`calibrated_conf` in `news/hot/settings.json`,
on since the owner's choice 2026-10-31; false = the rules' fixed confidences); rules with fewer than 20 measured items and
an item before the first calibration keep their fixed confidence. Cron runs it nightly at 03:10 (node gated, after
the 02:40 facts; at most 20 minutes of Yahoo requests, 3,000 symbols, one run at a time). With the first run's
numbers, "surge" (0.47) and "offering" (0.44) items fall under min_conf 0.5 and no longer go on the hot list.

First run (2026-10-31, 95 days, read only): down ratings are right far more often than up ones - down_little 77%,
down_lot 66% (plunge 74%, guidance cut 92%), downgrade 81%; up_lot 48% (beat and raise 69%, surge 47%), up_little
45% (price target raised 71%, beat 69%, neutral items 43%); explode and dumped too few (5 each) to say; offering
(down_lot) only 38%.
## Streaming news (Alpaca's real-time news WebSocket)

Polls find a headline when its symbol's turn comes (minutes on weekdays, hours at the weekend); the stream gets
every headline the moment it is published. `osa_news/stream.py` (AlpacaStream) keeps one connection to
`wss://stream.data.alpaca.markets/v1beta1/news` (Benzinga sourced, all symbols), authenticated with the alpaca API's
keys (sent in the auth message, never logged; errors are redacted), on a standard library WebSocket client
(`wsclient.py`, so it runs on the RHEL 8/9/10 system python3). The news manager drains it every second into the
same path as a poll's items (store, rating, hot list, instant check, wake), as API `alpaca_stream`. A ping every 30 s;
a drop reconnects after 5 s, doubling to 120 s. Config `stream_alpaca` (auto = when the alpaca API has its keys;
true / false). Alpaca allows one news stream connection per account, so it runs only while the node gate allows the
manager: the standby node never holds a second connection. `osa_news_manager.sh status` shows the connection, the
items today and the last item's seconds from publishing to stored.

## The object database (osa_ingest, DataReel 7)

`cpp/bin/osa_ingest --follow` (cpp/osa_ingest/README.md) writes every news item and hot list event, the moment the
news manager writes it, into the day's DataReel 7 object database under `$OSAvar/osa_monitor/realtime/<day>/`
(events.gxd with by_time / by_ticker / by_rating / by_source / by_id B-tree indexes and a commit block readers
check). The news manager keeps it running beside itself (config `ingest`: auto = when the binary is there; restarted
after `ingest_restart_sec` (10 s), doubling after each quick exit or failed start up to `ingest_restart_max_sec` (10 min)
and back to 10 s after `ingest_stable_sec` (10 min) of uptime, one log line a try; stopped with the manager); `osa_news_manager.sh status` shows it. The JSONL
files stay the source of truth and the rebuild source.

**Journal** (`ingest_journal`, default true): DataReel commits go through the 7.3 write-ahead journal (`<day>/news.jnl`);
a crash restart recovers the day from it instead of remaking it from the JSONL. false = `--no-journal` (fdatasync).

**Ship log** (`ingest_ship_log`, 11/10/2026, default empty = off): the gxrepl set root osa_ingest's journal commits
also go to (`--ship-log`), so gxrepl sends each commit to the backup at once (docs/automation/gxrepl_install.md section 9).
The only value accepted is the realtime root, `"${OSAvar}/osa_monitor/realtime"` (`${NAME}` and a leading `~` are
expanded, the same way in the C++ and the Python manager); anything else (a number, true, `$OSAvar/...` without
braces, the old `${OSAvar}/osa_monitor`) is refused with one log line ("ingest_ship_log ... refused") and osa_ingest
runs without the ship log. A reload that changes it restarts osa_ingest.

**Storage backend** (`ingest_backend` in `$OSAvar/osa_news_manager/config.json`): `datareel` (default) or `sqlite`.
To switch: set it, then `osa_news_manager.sh reload` (or restart the manager); osa_ingest starts with the new backend
and remakes the followed days from the JSONL day files (a few seconds); the gate table is filled again from them; days
before stay readable in the backend they were written with. Both run on Linux and Windows (cpp/osa_ingest/README.md).

## The news object database writer (osa_news_db, shadow)

`cpp/bin/osa_news_db --follow` (cpp/osa_news_db/README.md, docs/design/osa_news_oodb.md) builds the news object
database: typed DataReel persistent objects with narratives, one POD per day in `$OSAvar/osa_news_db/oodb`. It runs in
**shadow**: nothing reads it yet. The news manager keeps it running beside osa_ingest, the same way.

| Config key | Default | What it does |
|---|---|---|
| `news_db_enabled` | true | false = off: not started, and stopped if running |
| `news_db_nice` | 10 | it runs as `nice -n 10 osa_news_db --follow` |
| `news_db_restart_sec`, `news_db_restart_max_sec`, `news_db_stable_sec` | 30 / 600 / 600 | the restart backoff: 30 s doubling to 600 s, reset after 600 s up (11/13) |
| `news_db_hang_sec` | 900 | the writer's heartbeat (`writer.json` in its folder) older than this: killed and restarted, counted as a hang |

**Exit 4 and the outage alert (11/13).** `osa_news_db --follow` rolls back a pass that fails half way and goes on;
after 20 failed passes in a row (a line that always fails) it exits with code 4 so it is seen. The manager restarts it
with the backoff above. `automate/osa_news_db_alert.py --alert` (cron every 5 min) sends ONE email + text + push when
an outage starts (an exit 4 not followed by 600 s up, or not running for 10 min) and ONE recovered message; the
manager's restarts in between send nothing. proc_check shows an exit 4 as a FAIL row; the pre-market readiness check
(11 news worker) shows it as a WARN: it does not block trading.

- **Heartbeat:** the writer writes `writer.json` (pid, heartbeat, last commit, created / updated, phase) every pass and
  every batch, at most every 2 s.
- **First start:** it reads every open store day, back to 08/08 on the workstation, which takes about 15 minutes. It
  keeps beating all along, so the hang check leaves it alone. Its phase reads `first pass` until then.
- **Status:** `osa_news_manager.sh status` and `status --json` (`news_db`) show running, pid, phase, heartbeat, last
  commit, restarts and hangs.
- **osa_update.sh:** drain, stop and start go through the news manager. Its stop terminates the writer, which ends its
  batch (one journal transaction) and closes the days.
- **Process checker rows (news):**
  - `news object database writer`: WARN when it is down, since it's a shadow.
  - `news object database commits`: WARN when there's no commit for 30 min in the 4:00-20:00 weekday window after the
    first pass.
  - `news object database check`: `osa_news_db --check` on yesterday. FAIL when the day is not sound, INFO when there
    is no database yet.
- **Nightly step:** the cron line (`osa_news_db --nightly`, 00:35) is still commented out in the OSA block. A running
  writer does the step on request.

## Nightly learning (automate/osa_news_learn.sh)

Cron runs it at 04:30 Tuesday to Saturday, for the last trading day (Monday to Friday). It runs `osa_news.sh learn --day D`
(runners, signals, misses, the closed-market priors, phrases and trends, written to $OSA_DATA/learn), then
`cpp/bin/osa_learn_ingest --once`, which builds the learning database in $OSAvar/osa_learn for the osa_learn window.
- The priors give the overnight list its run probability (hot.run_probability -> learn/priors.score_entry). The probability stays empty until the first run.
- One run at a time (a lock in $OSAvar). A day takes about 2 minutes, about 10 % of a core and 200 MB.
- Each run writes logs/osa_news_learn_<stamp>.log. The process checker's "news learning" rows FAIL when no run has finished by 06:00 on those days, and WARN when the priors or the database are missing.

```
automate/osa_news_learn.sh --dry-run                               # what it would run
automate/osa_news_learn.sh --from 2026-10-19 --to 2026-10-30       # one-time backfill (about 2 min a day)
```

## The news process manager

`automate/osa_news_manager.sh` -> `python/osa_news/osa_news_manager.py` -> `osa_news/manager.py`. One
background process (no root, no systemd, system python3), the same machinery as the SIP, SIP trader and
regression managers (`osa_sip/manager.py`): `manager.lock`, `state.json`, `history.jsonl`, `control/`,
`heartbeat`, a supervisor that restarts it within seconds, cron `@reboot` + every-minute `ensure` as the
backstop, and the DRCM node gate (`automate/drtrade_node_gate.sh`,
asked every minute; a refusing node polls nothing). Files: `$OSAvar/osa_news_manager`
(`config.json` there overrides the defaults; `osa_news_manager.sh config` prints them).

Every second it beats, reads its commands, collects finished polls (written to the store by this one thread)
and starts the polls that are due: one poll per API at a time on `workers` (6) threads, each request within
the API's `rate_per_min`. A failing API waits twice as long after each failure (up to 30 min); a poll running
over 15 min is reported stuck. Settings files edited by hand take effect at the next watch refresh (5 min) or
`reload`. On `stop` each running poll ends after its current request (at most `stop_grace_sec`, 20 s).

**Watched symbols** (`watch.py`, refreshed every 5 min), by tier; a per-symbol or batch API polls a symbol
every `poll_sec` x its tier factor, the most overdue for its own tier first (never polled = most overdue),
up to `max_symbols` a poll, so no tier starves another:

| Tier | Symbols | Factor |
|---|---|---|
| 0 | tickers in today's SIP trader ledgers (held / working) | 1 |
| 1 | the three session top 10s, the day trade top 10, the long / short top 10 | 1 |
| 2 | the session movers / gainers lists (top 25 each) | 1 |
| 3 | TAM and FAM top 10s and active plans, every profile watch list | 2 |
| 4 | every stock of the last SIP run (`sip_candidates.csv`) | 3 |
| 5 | tickers the market-wide feeds (SEC, wires, halts) named in the last 24 h | 4 |

### Commands

```
osa_news_manager.sh start [--foreground]     start (with its supervisor)
osa_news_manager.sh ensure                   cron process check
osa_news_manager.sh stop [--wait SEC]
osa_news_manager.sh status [--json]          per API: state, last good poll, items, new today, errors
osa_news_manager.sh history [-n N]           the last polls
osa_news_manager.sh run [--api NAME]         poll now (one API: with every watched symbol)
osa_news_manager.sh pause | resume | drain | reload | config

osa_news.sh fetch SYM ... [--api A,B] [--no-store]
osa_news.sh show SYM [--days N] [--kinds K,K] [--json]
osa_news.sh status | apis [--init] | check [--symbols A,B] [--api A,B] | hot [--hours N] | rate "headline"
osa_news.sh facts [--symbols A,B] | rebuild | archive [--apply]
```

`osa_news.sh check` is read-only: it asks each usable API once (nothing stored) and shows its status,
items, time and newest headline. Keys are never printed.

### Cron, updates, checks

- `osa_models_prod2.crontab` (OSA block) has the `@reboot` and every-minute `ensure` lines, gated by
  `${DRTRADE_GATE:-~/git/osa_public/automate/drtrade_node_gate.sh} osa_news_manager.sh`, **commented out until it is installed**.
- `osa_update.sh` drains the manager (no new polls), stops it with the other managers and starts it again
  (not on a node the gate refuses); `osa_update.sh status` shows it.
- `osa_sip_process_check.sh` (once the cron line is active): `news manager` (FAIL when not running on a
  weekday 4:00-20:00, or hung), `news API <name>` (WARN when failing or no good poll in 3 of its intervals),
  `news database` (FAIL when no new item was stored for `store_stale_sec`, 30 min, between 10:00 and 16:00).
- `osa_log_rotate.sh rotate` archives the store days older than `OSA_NEWS_KEEP_DAYS` (90).
- Logs: `$OSAlogs/osa_news_manager.log` (self-rotating, 10 MB x 5) and `osa_news_manager_cron.log`.

## Installing (the owner's go)

1. Merge `sip-news-sources` and install with `osa_update.sh update --remote server --crontab ...` (dry run
   first), after un-commenting the two `osa_news_manager.sh ensure` lines.
2. Put the SEC contact User-Agent and any keys in the secrets database (drsecrets.sh group news), then
   `osa_news.sh check` to see every source answer.
3. `osa_news_manager.sh start` (or wait for cron), `osa_news_manager.sh status`; the first SIP run after it
   shows `News_Sources` / `News_Count` in `sip_candidates.csv`.

## The C++ build (cpp/bin/osa_news_manager, 11/09)

The production build of the news manager (design rule 11/04: "we develop in Python and once fully tested we put into
compiled code"). manager.py stays the development version; nothing is deleted. Same files (config, state.json,
history.jsonl, control/, manager.lock, supervisor.lock, heartbeat, stopped, watch.json, the store, by_symbol, the hot
list, trader_wake), same commands (`start [--foreground]`, `ensure`, `stop --wait`, `status [--json]`, `run [--api]`,
`pause`, `resume`, `drain`, `reload`, `config`, `history`), same children (osa_ingest --follow, osa_news_db --follow).

| part | where it runs |
|---|---|
| the schedule, the per-API polls (a pool of `workers` threads, rate limits, budgets, backoff), the store writes, watch.json, state.json, history.jsonl, the log, the commands, the node gate, the supervisor, osa_ingest / osa_news_db | C++ (cpp/osa_managers/news_manager.cpp, news_plan.cpp) |
| every plain HTTP API: finviz, benzinga, alpaca, massive, finnhub, marketaux, alphavantage, nasdaq, sec, sec_filings, wires, nasdaq_halts, google (+ the four frameworks) | C++ (news_apis.cpp, news_http.cpp on libcurl, news_feed.cpp on expat) |
| items, ratings, subjects, merge, the store and by_symbol files | C++ (news_items.cpp on PCRE2, news_store.cpp), byte for byte the Python lines |
| the Alpaca news WebSocket | C++ (news_stream.cpp) |
| yahoo | removed 11/20/2026: a disabled slot (the Python child answers "framework only") |
| the hot list, the instant check (yfinance quotes), the trader wake + SIP run asks, the queue passes, the provisional rechecks, the runner detector (yfinance bars), the watch list build, the config / hot settings reload records | one persistent Python child: python/osa_news/osa_news/cpp_worker.py (the Python NewsManager's own methods, JSON lines over its stdin / stdout) |

osa_public runs the Python news manager only (11/23/2026): the C++ build and its switch (osa_manager_select.sh) are
osa_prod's. This section describes osa_prod's C++ manager, the one the parity tests compare with.

Fallback to Python: the crash / hang / failed start fallbacks of mgr_core, and the content fallback (fast window only,
only when the wrapper set up the fallback): no news item stored (new or merged, polls and stream) for 15 min
(OSA_NEWS_FALLBACK_QUIET_SEC), or more than half (OSA_NEWS_FALLBACK_ERR_RATE) of at least 6 polls
(OSA_NEWS_FALLBACK_MIN_RUNS) failing over 15 min (OSA_NEWS_FALLBACK_ERR_SEC) on the APIs that were healthy the hour
before (a success and under half failing; OSA_NEWS_FALLBACK_HEALTHY_SEC), or the hot list worker down 5 min
(OSA_NEWS_FALLBACK_WORKER_SEC), checked every 30 s (OSA_NEWS_FALLBACK_CHECK_SEC). The manager logs `CONTENT FALLBACK: <why>`, writes
`<state dir>/cpp_content_fallback.json`, stops in order and exits 3; the supervisor writes
`$OSAvar/osa_manager/osa_news_manager.fallback` and starts the Python manager (`FALLBACK TO PYTHON` in the log). The
11/06 history's longest gap between stored items in the fast window was 5.2 min.

Shadow (`--shadow` or OSA_NEWS_SHADOW=1; refuses the live ~/osa_data folders and needs OSA_UPLOAD=0): no stream, no
osa_ingest / osa_news_db, no trader wake, no SIP run asks; each poll's item ids go to `<state dir>/poll_ids.jsonl`;
the content check only logs `WOULD FALL BACK TO PYTHON (shadow)`. `python3 python/osa_news/osa_news/cpp_shadow.py
setup --scratch DIR [--run]` builds the scratch data folder and `compare --scratch DIR` compares it with the live
Python manager.

Tests (skipped without the binaries): python/osa_news/tests/test_manager_cpp.py (schedule, the daemon against the
Python manager on the same answers, the content fallback, the shadow refusals), test_manager_cpp_items.py,
test_manager_cpp_apis.py, test_manager_cpp_stream.py. Build: `cmake -S cpp -B cpp/build && cmake --build cpp/build
-j2 --target osa_news_manager`.

Results 11/08 (branch news-manager-cpp): schedule parity 17,280 minute times over 12 days (weekdays, weekend, 11/26
holiday + eve, DST start) plus 200 exact boundary seconds x 18 APIs: equal. Recorded-response parity: every API on the
fixtures and on live answers recorded 11/08 (411 items: alpaca, finviz, finnhub, massive, nasdaq, google, sec,
sec_filings, wires, nasdaq_halts), byte for byte. Live shadow 21:45-22:50 ET beside the Python manager: sec 130 polls /
282 items each = Python's, wires and nasdaq_halts the same per poll (both sides see GlobeNewswire 403 and the Nasdaq
Trader bot page), every item the shadow stored for finviz / nasdaq found in the live store (7/7, 95/96); skipped there:
marketaux, alphavantage (daily quotas), finnhub, massive (per-minute quotas), yahoo (a Python child either way); the
Alpaca stream was never opened by the shadow.

11/08 23:02 first switch: the C++ manager crashed (SIGSEGV) about 8 s after start, at the first wss:// Alpaca connect:
libcurl offered HTTP/2 by ALPN for the stream's CONNECT_ONLY TLS socket, stream.data.alpaca.markets chose h2, and
curl_easy_recv ran the bytes through libcurl's HTTP/2 filter (on_frame_recv). Fixed: HTTP/1.1 and no ALPN, like
wsclient.py (test_manager_cpp_stream.CurlWebSocketTls: a local wss:// server that prefers h2). Its osa_ingest /
osa_news_db were orphaned and kept their locks: fixed for every C++ manager in mgr_core (children.json,
PR_SET_PDEATHSIG, the supervisor stops a dead manager's children; osa_sip tests OrphanTests). A scratch full-mode run
(stream on a local wss:// server, the hot list worker, real osa_ingest / osa_news_db, the check and the wake) ran
under valgrind with 0 errors (OSA_NEWS_PCRE2_NO_JIT=1: the PCRE2 JIT's vector reads are valgrind false positives).
