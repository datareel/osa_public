# osa_market_reader

The yfinance child's reads (python/osa_yahoo/yahoo_child.py) in C++ from Alpaca market data and Finviz Elite, with the
same command line and the same one-line JSON answers, so no caller changes (the owner 2026-11-20: "replace yfinance with
Alpaca and Finviz"; "yfinance is the backup"). cpp/osa_trader/yahoo_child.h and osa_sip_validate's day bars backup ask
this program first and the yfinance child when it fails, or the other way round with the free data feeds.

| | |
|---|---|
| Status | production code |
| Language | C++17 |
| Builds | `osa_market_reader`, `osa_market_reader_test` -> cpp/bin |
| Runs from | cpp/osa_trader/yahoo_child.h (the trader, news hot list, SIP driver / jobs, market feed, patterns, TAM / FAM) and osa_sip_validate, one child a call |
| Reads | Alpaca market data (stock bars, OPRA snapshots, corporate actions) and the trading API's option contracts; the Finviz Elite export; $OSA_DATA/flags/data_feeds |
| Writes | var/osa_market_reader/finviz_info.csv (the Finviz table, a cache shared by every child of the node) |
| Tests | automate/tests/run_osa_market_reader_tests.sh (recorded answers in automate/tests/market_reader) |

## Files

| File | What it is for |
|---|---|
| osa_market_reader.cpp | the program: every mode, the Alpaca and Finviz requests, record / replay |
| osa_market_reader_test.cpp | runs yahoo_child.h's `run()` once (the source order tests with fake children) |

## Modes

Every mode answers one JSON line; a failure answers `{"error": "<Type>: <message>"}` with exit 1. Times are UTC epoch
seconds unless named; bars are oldest first, duplicates dropped. The process runs in US Eastern time (sessions). A daily
bar's time is the session day's midnight US Eastern, as Alpaca dates it and as the callers read it (localtime / et_day_of
in ET). yfinance writes midnight UTC there (pandas reads its naive daily index as UTC), which a caller reading the time
in ET puts on the day before: one more reason the reader is the primary.

| Mode | Source | Answer | Notes |
|---|---|---|---|
| yahoo_info TICKER | Finviz Elite + Alpaca corporate actions | `{"ok", "fund": {Market_Cap, Float_Shares, Shares_Outstanding, High_52W, EPS_TTM, Country, Volume, Avg_Volume_3M, Price_To_Book, Last_Split_Factor, Price_Now, Last_Split_Date}}` | splits: the last forward / reverse split of 10 years; Country is Finviz's ("USA", not "United States"); no row: ok false, note "no quote summary" |
| bars SYMBOL PERIOD INTERVAL | Alpaca bars, adjustment all | `{"bars": [[t, o, h, l, c, v]]}` | extended hours 4:00-20:00; no bars: DataError; 3 retries (2 s doubling) |
| slot SYMBOL PERIOD START [END] | Alpaca 5Min, adjustment all | `{"rows": [[ISO ET time, volume]]}` (null: no bars) | START <= time < END; times as pandas writes them (`2026-11-19T09:30:00-05:00`) |
| news_bars SYMBOL TIMEOUT | Alpaca 1Min | `{"bars": [{"t": ISO Z, o, h, l, c, v}]}` | the last session day, extended hours |
| news_options SYMBOL TODAY [NEAR MAX] | Alpaca v2/options/contracts (open interest) + v1beta1 OPRA snapshots (today's volume) | `{"contracts": [{"type", "expiry", "strike", "volume", "oi"}]}` | the MAX nearest expiries within NEAR days (30, 3); calls then puts, strikes rising; standard root contracts (adjusted roots only when there are no others); free mode: the indicative feed |
| news_runner_bars SYMBOL ... | Alpaca 1Min, adjustment split | `{"bars": {symbol: [[t, o, h, l, c, v]]}}` | 2 session days, extended hours (yfinance auto_adjust=False is split adjusted only) |
| news_info SYMBOL | Finviz Elite | `{"info": {...}}` | the facts cache's keys below |
| news_daily START END TIMEOUT SYMBOL ... | Alpaca 1Day, adjustment split | `{"bars": {symbol: [[YYYY-MM-DD, o, h, l, c]]}}` | START <= day < END |
| engine_info SYMBOL | Finviz Elite | `{"info": {...}}` | the engine feeder's keys below |
| hold_history INTERVAL START DELAY SYMBOL ... | Alpaca, adjustment all, regular hours | `{"bars": {symbol: [[time, o, h, l, c, v]]}, "failed": [...]}` | time 'YYYY-MM-DD' for 1d, else int epoch; 100 symbols a request, DELAY s apart; a failed chunk is named in failed |
| day SYMBOL DAY INTERVAL | Alpaca, adjustment all | `{"bars": [[t, o, h, l, c, v]]}` | the day 0:00-24:00 ET, extended hours |

Intervals: Nm (1-59) -> NMin; 60m / 1h and 90m are built from 30 minute bars the way Yahoo cuts them (9:30, 10:30, ...,
pre-market on clock hours, post-market from 16:00); 1d / 1wk / 1mo -> 1Day / 1Week / 1Month. Periods: Nd (trading days),
Nwk, Nmo, Ny, ytd, max (from 2015). A symbol Alpaca does not take (an HTTP 400) is left out; a multi-symbol request
refused with a 400 is asked again in halves.

## yfinance .info keys from Finviz Elite

Finviz export columns (v=152, c=1,2,3,4,5,6,11,16,24,25,30,31,63,65,67,74,76,81,84,134). Shares, market cap and short
interest are exported in millions, average volume in thousands; the reader writes base units (whole numbers).

| .info key | Finviz column | Used by |
|---|---|---|
| longName, shortName | Company | engine_info |
| sector, industry | Sector, Industry | news_info, engine_info |
| country | Country | yahoo_info (Country) |
| marketCap | Market Cap x 1e6 | all three |
| sharesOutstanding | Shares Outstanding x 1e6 | yahoo_info, news_info |
| floatShares | Shares Float x 1e6 | all three |
| sharesShort | Short Interest x 1e6 | engine_info |
| shortPercentOfFloat | Short Float (a fraction) | news_info, engine_info |
| shortRatio | Short Ratio | engine_info |
| averageVolume, averageDailyVolume3Month | Average Volume x 1e3 (3 month) | news_info, yahoo_info (Avg_Volume_3M) |
| regularMarketVolume | Volume | yahoo_info (Volume) |
| regularMarketPrice, currentPrice | Price | yahoo_info (Price_Now) |
| previousClose | Prev Close | - |
| priceToBook | P/B | yahoo_info |
| trailingEps | EPS (ttm) | yahoo_info |
| fullTimeEmployees | Employees | news_info |
| totalCash | Cash/sh x Shares Outstanding (derived, most recent quarter) | news_info |
| fiftyTwoWeekHigh, fiftyTwoWeekLow | 52-Week Range | yahoo_info (High_52W) |
| lastSplitFactor, lastSplitDate | none: Alpaca corporate actions (forward + reverse splits, 10 years) | yahoo_info |
| operatingCashflow | **none** (Finviz has no cash flow column; P/FCF is blank when negative): left out; yahoo_child.h fills it from yfinance once a symbol in 7 days | news_info (the facts cache's cash runway) |

## Empty answers, sources, the backup

An empty answer is a `DataError` (exit 1), never an empty list, so the caller's backup child asks: bars, day, slot,
news_bars, news_options (no contracts, an unknown or non-optionable underlying), and a multi-symbol mode with no
symbol answered. A multi-symbol answer (news_runner_bars, news_daily, hold_history) names the symbols without bars in
`"missing"`; yahoo_child.h asks the backup for those only and merges. Every answer carries `"source"` (alpaca_sip,
alpaca_iex, alpaca_opra, alpaca_indicative, finviz; yahoo_child.h adds yfinance); Finviz answers carry `"source_age"`
(seconds) and `"source_stale": true` over the max age. With the free feeds the volume modes (slot, news_bars,
news_runner_bars) answer `FreeFeedError`: IEX volumes are a small part of the market's and are never passed on.

yahoo_child.h gives the reader 40 % of the caller's time when yfinance follows (yfinance 60 % first in free mode) and
tells it its deadline (OSA_MARKET_READER_DEADLINE): a retry runs only when the wait and a request fit. A reader
time-out or request failure writes var/osa_market_reader/reader_failing: for 5 minutes yfinance goes first on the node,
and the reader's first good answer as the backup removes the file. news_info's operatingCashflow (no Finviz column) is
a slow key: yfinance is asked for it at most once a symbol in 7 days (var/osa_market_reader/fill/).

## The Finviz table cache

var/osa_market_reader/finviz_info.csv is the whole export (every ticker, the columns above, one request, about 1.8 MB,
under a second). Only `osa_market_reader refresh-finviz` downloads it (under a lock; exit 1 with PermissionError when
var/ is not writable): from cron, e.g. every 10 minutes 04:00-20:00 on weekdays

    */10 4-20 * * 1-5 . ~/git/osa_prod/automate/osa_keys.sh finviz; ~/git/osa_prod/cpp/bin/osa_market_reader refresh-finviz > /dev/null

or started detached by a child that finds the table older than OSA_MARKET_READER_FINVIZ_MAX_AGE (900 s), never inside a
caller's time. A child reads the table; a stale one (under 3 days) answers without its price / volume fields
(regularMarketPrice, currentPrice, previousClose, regularMarketVolume: Price_Now / Volume, which yahoo_child.h then
fills from yfinance). With no usable table, one small per-ticker export answers. A body is taken only when its first
line is the "Ticker", header. OSA_MARKET_READER_FINVIZ_CACHE=0 asks one export per ticker always (tests, recording),
OSA_MARKET_READER_NO_REFRESH=1 never starts the refresher.

## Data feeds (paid / free)

One switch for every reader (cpp/osa_fetch/data_feeds.h, `osafeeds::mode(data_dir)`): the first non-comment word of
$OSA_DATA/flags/data_feeds, `paid` or `free` (a missing file or another word: paid, with a WARNING); OSA_DATA_FEEDS overrides it; an INFO line names the mode, and a long-running process reads the file again when it changes. Paid:
this reader (Alpaca SIP, Finviz Elite, OPRA) first, yfinance the backup. Free: yfinance first; this reader is the
backup with Alpaca's free IEX feed and the indicative options feed, and no Finviz (the info modes answer
`NoSourceError`). osafetch::history_many (alpaca_bars.h) uses the IEX feed in free mode too.

## Environment

| Variable | What it does |
|---|---|
| APCA_API_KEY_ID, APCA_API_SECRET_KEY, FINVIZ_AUTH_TOKEN | the keys (environment only: automate/osa_keys.sh) |
| OSA_DATA_FEEDS | paid / free (overrides the flag file) |
| OSA_MARKET_READER_NOW | the clock in epoch seconds (fixed request URLs for the fixtures) |
| OSA_MARKET_READER_RECORD / _REPLAY | write every HTTP answer to / answer only from a folder (the URL without the auth parameter names the file; no keys are written) |
| OSA_MARKET_READER_FINVIZ_CACHE, _FINVIZ_MAX_AGE | the Finviz table cache (above) |
| OSA_MARKET_READER_DEADLINE | the caller's deadline (epoch s, set by yahoo_child.h): no retry past it |
| OSA_MARKET_READER_NO_REFRESH | 1: never start the detached Finviz refresher |
| OSA_DATA_FEEDS_LOG | 0: no data_feeds INFO / WARNING lines |
| OSA_ALPACA_TRADING_URL | the trading API for the option contracts (default the live API; the paper API after a 401 / 403) |
| OSAvar, OSA_DATA / OSAdata | where var/ is |

## Notes

The sources differ from Yahoo a little: SIP volumes are consolidated (Yahoo's are close), the open interest is Alpaca's
(the date it gives is the previous session's), option volume is the OPRA daily bar (0 for a contract without a trade).
The live comparison (`OSA_MARKET_READER_LIVE=1 automate/tests/run_osa_market_reader_tests.sh`) reports the coverage and
the differences per mode.
