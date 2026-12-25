# Market data

The market data service: the bar feed, the SIP trader's bar caches, the TAM / FAM bar history, the quote poll, the
quote snapshots, the gainers scan, the screener and fundamentals tables, the FAM company fundamentals and the TAM
report's data. Every file is written in the stock project's format, byte for byte, because other programs read it.
In the twin every command answers from saved answers, unless you run the twin's own data feed (`--live` behind four
gates, [Running your own data feed](own_data_feed.md)).

Production engine: [Market data](engine/market_data.md)

Code: `python/osa/data/market/`, `python/osa/data/tamreport/`. Tests: `python/tests/test_market.py`, `python/tests/test_market_parity.py`,
`python/tests/test_market_fam.py`, `python/tests/test_market_store.py`, `python/tests/test_tam_report.py`.

## The guard

In the engine a fetch is allowed only when all three hold:

1. the command was given `--live`;
2. its job in `etc/jobs.json` is enabled (every market job ships off);
3. the engine owns the feeds (`etc/feeds_owner.json`, [Data providers](data_providers.md)).

The fetch is injected: a `RecordedFetcher` answers from a folder of saved answers (`index.tsv`: `<file>\t<request
name>`). The twin's own data feed answers the same requests live, through `python/osa/data/feeds`, only when its four gates
are open: `etc/feeds_owner.json` says `osa_public`, the command was given `--live`, the keys are your own, and every
write is in `OSA_PUBLIC_DATA` ([Running your own data feed](own_data_feed.md)). The same command without `replay`
and with `--live` (`osa_services market quotes --live`) is the live form.

## Commands

```sh
osa_services market replay KIND --recorded DIR --now EPOCH [--out DIR] [--in DIR] [options]
osa_services market KIND --live [--now EPOCH] [--out DIR] [--in DIR] [options]   # the twin's own feed, gated
osa_services market status
osa_services market keys
```

`KIND` is one of:

| Kind | What it writes |
|---|---|
| `feed` | the bar feed and the SIP bar caches |
| `history` | a hold model's bar history (`--model tam\|fam`) |
| `info-table` | the info table the news facts read |
| `quotes` | one quote poll of the SIP picks |
| `snapshots` | the quote snapshots (`--feed sip\|boats`) |
| `gainers` | the gainers scan |
| `screener` | the screener tables and the universe |
| `fundamentals` | the profile table and `market/inputs/inputs.json` |
| `fam-fundamentals` | the FAM company fundamentals cache |
| `tam-report` | the TAM report's CSV files |

`status` prints the service's state; `keys` lists the key records a live run would need, by name only. The
environment: `OSA_PUBLIC_DATA` (where it writes), `OSA_PUBLIC_OSA_DATA` (the input folder, read only) and
`OSA_PUBLIC_OOA_DATA` (the options project's files, for the TAM report).

## Output files

Under the output root (the staging root `$OSA_PUBLIC_DATA/staging/osa_data` unless one is handed over):

| File | What |
|---|---|
| `market/feed/<day>/bars.jsonl` | the bar feed, append only: daily lines (`"k": "d"`) and 5-minute lines (`"k": "m"`); a bar is written again only when it changed |
| `market/feed/state.json`, `market/feed/writer.json` | which symbols had their daily history today; the writer's heartbeat |
| `var/osa_sip/cache/bars1m/<day>/<SYM>.json` | today's 1-minute records, merged |
| `var/osa_sip/cache/mtf/<day>/<SYM>.json`, `htf/<day>/<SYM>.json` | the SIP trader's multi-day 1-minute and daily / hourly caches |
| `var/osa_hold/<model>/bars_latest.json` | the hold models' daily and hourly bars |
| `screeners/sip/quotes/<day>.csv` | the quote poll: `Time,Ticker,Price,Volume`, one tick per pick; `keep_days` files kept |
| `market/snapshots/<feed>/<epoch>.json` | the quote snapshots of every listed stock; the newest files kept |
| `var/osa_sip/scan/alpaca_scan.json` | the gainers scan |
| `var/stock_market_data/finvizelite_<table>_stock_table_<stamp>.csv` | the screener tables |
| `var/osa_screener/universe.csv`, `universe.json` | the screener universe |
| `market/inputs/inputs.json` | the float, short and name fields by symbol |
| `var/osa_fam/fundamentals/<T>.json` | each company's fundamentals for the FAM model |
| `all_stocks/<SYM>/<SYM>_bars_<stamp>.csv` and the other TAM report CSV files | the TAM report (below) |

## The market store reader

Other programs read the feed through a small reader with two modes, answered straight from the feed files:

```sh
PYTHONPATH=python python3 -m osa.data.market.store --export [--tickers A,B | --tickers-file F] [--bars N] [--since DAY] [--data DIR]
PYTHONPATH=python python3 -m osa.data.market.store --dump TICKER [--minute DAY] [--since DAY] [--data DIR]
```

`--export` prints a head line, then one line per ticker with its daily bars. `--dump` prints one bar a line. The last
line of a bar wins, except that a provisional bar never replaces a final one. The folder is `--data`, else
`OSA_PUBLIC_DATA`.

## Settings (etc/market.json)

The data folder's copy, else the repo's, else the defaults. Every field is typed and checked; unknown keys, wrong
kinds, unknown sources and anything that looks like a credential are refused, and the loader keeps the defaults.
Two blocks: `feed` (the poll interval, the history periods, the index symbols, the bar chain, the cache settings) and
`quotes` (the price band, `keep_days`, the table filter).

## The free backup

The free backup's answers are saved quote, quote summary, screen and option chain responses
(`python/osa/data/market/yahoo.py`). Each parser returns the value or the reason it could not.

## The TAM report

The TAM technical report of each ticker on the watch lists and the TAM / FAM top 10: the indicators, the trend votes,
the forecast and targets, the options summary and the gamma squeeze check, the short interest check and the bullish
score. Its data comes through the chains: daily bars (quotes chain), option chains (options chain), the float and
short fields (fundamentals chain) and the catalysts (the news store). The twin writes its CSV files:

| File | What |
|---|---|
| `all_stocks/<SYM>/<SYM>_bars_<stamp>.csv` | every bar with its indicators, votes and trend |
| `all_stocks/<SYM>/<SYM>_options_<stamp>.csv` | the option contracts |
| `all_stocks/<SYM>/<SYM>_summary_<stamp>.csv` | the ticker's summary row |
| `all_stocks/<SYM>/<SYM>_gamma_by_strike_<stamp>.csv`, `_catalysts_<stamp>.csv` | gamma by strike, the catalysts |
| `all_stocks/summary_reports/all_stocks_summary.csv` | every ticker's summary, merged and ranked |
| `all_stocks/summary_reports/all_stocks_summary_public.csv` | the web host's copy, without the vendor's raw values (A224) |
| `all_stocks/<SYM>/<SYM>.inc.html`, `<SYM>.html`, `<SYM>_report_<stamp>.html` | the ticker's report page: the include fragment, the latest stand-alone page and the run's copy (A218) |
| `all_stocks/<SYM>/<SYM>_public.inc.html` | the public copy: no short % of float, days to cover or open interest (A221) |
| `all_stocks/<SYM>/<SYM>_trend_<stamp>.svg`, `_gamma_<stamp>.svg`, `_gamma_public_<stamp>.svg` | the trend chart (five panels), the options positioning chart and its derived-only public copy |
| `all_stocks/summary_reports/all_stocks_summary.inc.html`, `all_stocks_summary.html` | the all-stocks summary page |
| `all_stocks/css/osa_trend.css` | the pages' stylesheet |
| `profiles/<user>/reports/<list>.html`, `index.html` (and `.inc.html`) | each watch list's page and each user's index, after a whole run (A431) |
| `all_stocks/osa_tam_last_update.txt` | the website's TAM date, after a whole run (A437) |

Option open interest can come from Alpaca's option contracts (provider `alpaca_contracts`, etc/market.json
`tam_options`, A231), and where a snapshot has no implied volatility the report computes its own (Black-Scholes,
A234). The options project's shared files carry no open interest, so its provider cannot answer the report: the chain
goes on to the next provider and says FAIL.

The pages are the engine's byte for byte. The engine draws its charts as PNG files (cairo); the twin draws the same
charts as SVG with the standard library (python/osa/data/tamreport/chart.py on python/osa/charts/plot.py), so its
pages name `.svg` files where the engine's name `.png`. The charts are checked by their geometry
(`python/tests/test_tam_charts.py`), as the SIP charts are ([SIP charts](sip_charts.md)).

## Parity

Each replay is checked byte for byte against the engine's output on synthetic fixtures (`market_synth`,
`market_chain_synth`, `market_store_synth`, `tam_report_synth`). See [Testing](testing.md).

## Differences from the engine

- Request names carry no host, and the header names are generic.
- There is no live fetcher.
- The store reader never guesses a data folder.

Not a difference: a paid provider's partial answer of the FAM company fundamentals is a WARN when a few companies are
left out, and a FAIL for many in one cycle or one left unanswered two cycles in a row, in the twin as in the engine
([Data providers](data_providers.md) "A partial answer").

## The SIP screens

The SIP run's inputs gather (`osa_services sip gather`) and the SIP screens (the export tables, the movers, gainers and
after-hours screens, the scan rows and the pre-screen) read saved answers only; see [SIP plan](sip_plan.md).
