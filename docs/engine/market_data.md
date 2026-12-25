# Market data

The market data service, `osa_services market`: the bar feed, the SIP 1-minute bar cache, the TAM / FAM bar history,
quotes, snapshots, the gainers scan, the screener and fundamentals tables, the FAM company fundamentals, and the
TAM report data files, all through the provider chains.

Python twin: [Market data](../market_data.md)

## The guard

Every fetch needs the feeds owner set to the engine, the job enabled and `--live` on the command line. The source
files that name a provider endpoint are checked by a guard test: they may only name exact endpoint paths, and only
while every job that runs them ships disabled.

## Commands

| Command | Job | What |
|---|---|---|
| `market feed --live [--once] [--symbols A,B]` | `market_feed` (service) | daily and 5-minute bars of the watched symbols, the SIP 1-minute cache, the intraday caches other programs read |
| `market quotes --live` | `sip_quote_poller` | the day picks' quotes, every 5 minutes |
| `market history --live --model tam\|fam ...` | `market_history_*` | the TAM / FAM bar history (daily and hourly) |
| `market info-table --live` | `market_info_table` | the info table refresh |
| `market screener --live` | `market_screener` | the screener tables and the universe file |
| `market fundamentals --live` | `market_fundamentals` | the profile table and the run inputs |
| `market fam-fundamentals --live` | `market_fam_fundamentals` | the FAM company fundamentals cache |
| `market gainers --live` | `market_gainers` | the gainers scan |
| `market snapshots --live --feed sip\|boats` | `market_snapshots_*` | live quote snapshots for the news hot path |
| `market tam-report --live` | `market_tam_report` | the TAM report: bars, options and summary CSVs per ticker, its pages and charts |
| `market splits --live` | `market_splits` | stock splits and dividends of the hold symbols and every held stock |
| `market runners --live` | `market_runners` | the runner_shorts edge core's list of the day; a private core stub here, it lists no stock ([Edge cores](edge_cores.md)) |
| `market hour-marks` | `market_hour_marks` (no request) | the whole market's day volume at each hour |
| `market hourly-bars --live` | `market_hourly_bars` | the half hour bar store of every common stock |
| `market hv-picks --live` | `market_hv_picks` | the hourly volume picks |
| `market tech-bars --live` | `market_tech_bars` | the technical entry checks' bars before the day |
| `market replay <kind> --recorded DIR --now EPOCH` | | any of the above on recorded answers, no network |
| `market status` | | each service's status |
| `market keys` | | the key store record names the sources need |

## One poll of the feed

The feed reads its symbol list (the plan's candidates, the hold books, the options project's underlyings from
`market/inputs/extra_symbols.txt`; the day cores' held and working-order symbols from `var/cores/day_symbols.json`,
so a position whose ticker left the SIP lists keeps its bars and its stop; the stocks with strong news of the last 2
hours from `var/news/news_symbols.json`, at most 60), asks the quotes chain for the bars it is missing, appends them to the day's
`market/feed/<day>/bars.jsonl`, refreshes the 1-minute cache under `var/osa_sip/cache/bars1m/<day>/`, and touches
its heartbeat. The 1-minute symbols go in up to three groups by the age of their last bar (15 minutes, 2 hours,
older), each asked from its own oldest bar, so a stock that has not traded today does not make the others' day be
read again. A provider that fails part of a cycle counts as a fallback.

## The hold history's symbols

With no `--symbols`, `market history --model tam|fam` works out the model's symbols itself: SPY, each hold core's
stock pool, the active plans of its plan book and of every watch list book, every watch list ticker and the news hot
list's up names, joined with `market/hold_symbols_<model>.txt` when it is under 4 days old (each plan run writes it).
The first run, before any plan run wrote that file, fetches the whole set. The FAM history uses the day's frozen hot
names (`market/hold_hot_fam.json`, written by `market fam-fundamentals`); the TAM history, the only nightly TAM data
job, writes the TAM freeze itself (`market/hold_hot_tam.json`) and uses it ([Hold plans](hold_plans.md)). The history
jobs run before the full plan runs: TAM at 02:25 and 19:55, FAM at 20:55.

## Live snapshots and their sessions

`market snapshots --feed sip|boats` writes the news hot path's quote snapshots to
`market/snapshots/<feed>/<epoch>.json`. Outside a feed's session it sends no request and prints
`{"feed": ..., "skipped": ...}` (exit 0). The sip session is 04:00-20:00 ET. The overnight venue (`boats`) trades
from 20:00 ET on a day whose next day is a trading day to 04:00 ET of that day: there is no session from Friday 20:00
to Sunday 20:00, and none the night before a market holiday. The boats job runs daily so that it covers Sunday night;
the command decides.

## Hourly market volume

How much every stock traded in the last hour against its own normal for that hour, for the whole market. Three
parts, each its own switch (`cpp/src/data/market/market_hourly.h`):

1. **The hour marks** (job `market_hour_marks`, off as shipped; no request). At each hour 04:00-20:00 ET of a trading day the live
   snapshot nearest the hour gives every stock's day volume so far, last price and last close, saved to
   `market/hourly/marks/<day>.json` (30 days kept; an hour with no snapshot is listed in `missed`). Whether the
   vendor's daily volume counts the pre- and post-market prints is tested each day and written down
   (`premarket_test`, `postmarket_test`, each mark's `volume_basis`), not assumed.
2. **The half hour bar store** (job `market_hourly_bars`, off). The 30-minute bars 04:00-20:00 ET of every common stock
   over the last 20 trading days, to `market/hourly/bars/<day>.json` (32 slot volumes and closes a stock). A day is
   written whole or not at all; never in the regular session. Its requests use a limiter name of their own in
   `etc/rate_limits.json`, so the other jobs keep their pace. The 20-day dollar volume floor takes its `adv20` from
   this store.
3. **The hourly volume picks** (job `market_hv_picks`, off; a core uses them with `sel_universe` `hourly_volume`,
   [SIP plan](sip_plan.md)). One minute after each half hour 04:30-20:00 ET, for every common stock with a 20-day
   mean volume of 50,000 shares or more: H = its shares in the last hour, n = the same slots' mean over the 20 stored
   days, rel = H / max(n, 100), the same for the hour before, growth = rel / max(rel before, 0.05). Picked: at least
   50,000 dollars in the hour, rel >= 3, a change from the prior close of 0 to 10%; the top 50 by growth, to
   `market/hourly/picks/<day>/<HHMM>.json` (10 days kept). Fewer than 20 stored days writes nothing. Each SIP gather
   takes the newest picks of the last 35 minutes and adds their stocks to the run's bars.

A common stock is read from the broker's asset list: warrants, rights, units, preferreds, notes, acquisition
companies and funds (by name words, or an ARCA / BATS listing) are left out.

## Stock splits and dividends

`market splits --live` (job `market_splits`, 02:15, 08:45 and 19:45 on trading days) writes `market/splits.json`
(`splits/1`: the splits with `ex_date`, `new_rate`, `old_rate`, and the `dividends`) for every TAM / FAM symbol and
every stock a core holds, from 30 days back to 7 days ahead. A failed request keeps the previous file whole. The hold
books (the start step) and the plan runs read it ([Hold plans](hold_plans.md)); the arithmetic is in
`cpp/src/core/splits.h`.

## The TAM report

`market tam-report --live` (job `market_tam_report`, 03:05 and 20:35 on weekdays, five minutes after `hold_tam_full`,
so it reads the plan book that run just wrote) writes the TAM report's CSV files and also its pages and charts: per
ticker the fragment `<SYM>.inc.html`, the page `<SYM>.html` and its dated copy, the trend chart and, with an option
chain, the options positioning (gamma) chart; then the summary page and the stylesheet. The tickers are the watch
lists, the TAM / FAM top 10 and every TAM and FAM card's symbol (the active plans of the plan books), so every card
links its report. Public copies (`<SYM>_public.inc.html`, `<SYM>_gamma_public_<stamp>.png`,
`all_stocks_summary_public.csv`) leave out the vendor's raw numbers (open interest, short interest, float).

- Options: the broker's option contract list and option snapshots first (provider `alpaca_contracts`, settings
  `tam_options` in `etc/market.json`: the ticker cap, the request rate, timeouts, the 429 backoff), merged
  by OCC symbol into the old column layout; a free option chain source is the backup. A provider failure stops it
  for the rest of the run (a FAIL on the chain). Where a snapshot has a price but no implied volatility, the engine
  computes it (Black-Scholes, bisection); an adjusted contract is never solved.
- Analysts and dividends: the upgrades and downgrades of the last 30 days and an ex-dividend date within 30 days go
  in the catalysts, an extra that never changes the chain status.
- Gamma charts: a thin chain (fewer than 4 strikes with open interest inside the 30% window) draws every strike;
  each bar is 0.8 of the gap to its nearest neighbour, so no two bars overlap; the net gamma axis takes the unit of
  its largest bar ($M, $K or $); the header's call / put wording is the summary's over the whole chain.
- The run's children get the options project's data root and the output root from the manager.

## FAM fundamentals

`market fam-fundamentals` reads the FAM pool, then the TAM cards' companies, then every other symbol the FAM plan
run analyzes (at most 300 companies a cycle). A company the paid export lacks goes to the backup (at most 20 a
cycle) and is a partial answer in `services/fundamentals_fam/status.json` with the alert
`provider_partial:fundamentals_fam`: a WARN for a few companies, a FAIL for many or for one left unanswered two days
in a row ([Data providers](data_providers.md) "A partial answer").

**OSA-calculated ratios** (`cpp/src/data/market/fam_calc.{h,cpp}`, CTest `fam_calc`): the engine computes its own
market cap, EV, P/E, P/B, P/S, EV / EBITDA, free cash flow yield and margin, EPS (trailing 12 months), ROE, ROA,
margins, growth, debt / equity, current ratio and cash runway from raw filed items (the SEC company facts), its own
daily bars and the profile's raw counts. A vendor's pre-computed ratio is never read, not even as an input (a test
sets them to a sentinel and checks no OSA value moves). Per share figures follow every split after their filing; a
foreign filer uses the profile's share count; a bank's cash flow ratios are "n/a (a bank)". What cannot be computed
says why (`osa_calc.not_computable`). With a loss, `EPS_Flag` names the kind of loss (cash positive, one-time
charge, growth stage funded, funded, new listing, cash flow unknown, burning cash) and the trend. OSA's own score is
kept in `osa_calc.score`; the plans still use the old score unless `osa_drives` is on. The company report's OSA copy
(`fam/<T>/<T>.osa.inc.html`) is its own upload set, held until the owner approves it.

## Settings

`etc/market.json` (`feed`: interval, days kept, history periods, index symbols, the bars chain, the 1-minute cache
switch and symbols, the higher-timeframe refresh, the failed-poll alert; `quotes`: the band, days kept, the volume
filter, retries; `tam_options`: the TAM report's option requests). See [Configuration](configuration.md).

## Files

The paths and formats are the older stock program's, byte for byte, so its readers keep working:
`market/feed/<day>/bars.jsonl`, `market/feed/writer.json`, `var/osa_sip/cache/bars1m/`, the hold bar history
`var/osa_hold/<tam|fam>/bars_latest.json`, `screeners/sip/quotes/<day>.csv`, the FAM fundamentals
`var/osa_fam/fundamentals/<T>.json`, and the TAM report CSVs under `all_stocks/<T>/`. `cpp/bin/osa_market
--export / --dump` answers other programs' bar requests from the feed files. Every file and its reader:
[File contracts](file_contracts.md).

## Parity

A recorded day's answers run through each command and the files must equal the older program's own, byte for byte
(CTest `market`, `market_parity`).

## Not in this service

The watch list pages of the TAM report (`profiles/<user>/reports/...`) are local only and never uploaded.
