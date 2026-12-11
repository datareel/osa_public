# OSA TAM

OSA TAM (Open Stock Analysis Technical Analysis Model) by Datareel Software Development.

- **Swing trades top 10** (`osa_tam_swing_trades.py`, `osa_tam/swing.py`): the best 10 swing trades (buy and hold
  for days, weeks, possibly months) among the most traded US stocks, each with a dated plan. This is the public TAM
  page.
- **Watch lists**: every stock of every profile's watch lists gets the same swing trade analysis, under the profile.
  Watch list stocks never join the public top 10.
- **Detailed report** (`osa_tam_analyzer.py`, below): the trend, options, catalysts and short interest report of a
  stock. The swing trade cards link to it.

## Swing trades top 10

The plan engine is shared with the OSA FAM long holds: see `python/osa_hold/README.md`.

**Pool.** The 150 most traded US stocks (by dollar volume) with a price of $10+, a market cap of $2B+, $20M+ of daily
dollar volume and 220 daily bars. Each is read on closed daily bars (16:00 ET).

**Score (0-100):** trend (the price over rising averages), momentum against SPY, the setup (a pullback to support or a
breakout) and the room to the next resistance. A score of 55 or more in an uptrend rates BUY (within 1 ATR of the 21 day EMA:
buy now) or PULLBACK (stretched: the entry waits at the EMA); both get a plan. WATCH is overheated or under 55, AVOID
has no uptrend.

**The plan** (trading days):
- Entry: half the full size inside the zone, by the 3rd (BUY) or 7th (PULLBACK) daily close.
- Average down 1 and 2: a quarter each, only before Sell 1.
- Stop: 1 ATR under the second add (about 4 ATR under the entry, at most 25%); a trade under it closes the plan.
  After Sell 1 it moves to break-even.
- Sell 1 (a third), Sell 2 (half of the rest) and Sell 3 (the rest) at 2, 4 and 7 ATR over the entry (or just under
  the prior highs), each with an expected date from the stock's own trend speed.
- A time stop (sell if Sell 1 is not reached by then) and a max hold of 126 trading days. After a stop or SELL, 3 days
  of cooldown.
- Warnings on daily closes: SELL (under the 50 day average, a death cross), TRIM (two closes under the 21 day EMA,
  RSI 80+), WATCH (a MACD cross down, SAR above the price, SPY weak, earnings within 5 trading days).

```bash
./osa_tam_swing_trades.py                    # full run: pool, scores, top 10, plans, watch lists
./osa_tam_swing_trades.py --follow           # move the active plans on the latest hourly bars
./osa_tam_swing_trades.py --help
../../automate/run_osa_tam_model.sh [--follow]   # with the detailed reports, logging and uploads, for cron
```

`automate/run_osa_tam_model.sh` (a full run): the swing trades, then the detailed report of every top 10 stock (and
the FAM top 10) and every watch list stock with each list's technical analysis table (`osa_tam_watchlists.sh -x`), then a swing `--follow` so the cards
link to the reports, then the uploads. With `--follow` it only moves the plans and uploads the pages. Cron (OSA block
of `automate/osa_models_prod2.crontab`): full runs at 20:30 and 03:00 on weekdays, follow runs at :35 from 10:35 to 15:35 and at
16:10.

Exit codes: 0 done, 2 some stocks failed, 1 error, 3 another run holds the plan lock, 64 bad options.

## Detailed report

For every ticker, `osa_tam_analyzer.py`:

1. **Detects the trend** — bullish, bearish or sideways. Seven indicators vote: Parabolic SAR, MACD,
   SMA 50 vs SMA 200, EMA 9 vs EMA 20, close vs VWAP, RSI 14 vs 50, and +DI vs -DI. ADX 14 below the
   threshold means sideways.
2. **Confirms the trend with the options market:**
   - call/put volume and open interest
   - unusual contracts
   - the at-the-money implied move
   - a **gamma squeeze** check from Black-Scholes gamma, built from the call wall, put wall and gamma
     exposure by strike
3. **Adds recent catalysts:**
   - news headlines, tagged by type
   - analyst upgrades and downgrades
   - the next earnings date
   - the ex-dividend date
4. **Checks the short interest pattern:**
   - short % of float
   - days to cover
   - change vs the prior month
   - whether the pattern confirms the trend
   - a **short squeeze** score
5. **Projects how long the trend will last**, from the ticker's own past trends. It states **BUY,
   HOLD, SELL or SHORT SELL**, with buy targets for buying on a downtrend and sell targets for selling
   into an uptrend, a stop and squeeze targets.
6. **Writes the output:**
   - CSV files (data for your own analysis; the pages do not link to them)
   - charts with date and time stamps
   - an HTML report per ticker
   - an all-stocks summary page with a sortable table (on the website, the left menu and the data feed show only
     the swing trades top 10 stocks)

   Every HTML report is written twice: as an **include fragment** (`.inc.html`, one
   `<div class="osa">` with no `<html>`, `<head>` or `<body>`) for PHP pages that have their own
   header and top, left and bottom menus, and as a **stand-alone page** for opening from disk. Both
   use the separate stylesheet `osa_trend.css`, link back to `https://ocacore.com/stocks/` and
   fit desktop and phone screens.

Charts use: SAR **green** (below price) and **red** (above price), VWAP **yellow**, SMA 200
**black**, SMA 50 **blue**, EMA 9 **gray**, EMA 20 **light purple**. Charts and pages do not name the
market data provider.

> Not financial advice. Output is a rules based estimate from public market data.

## Install

```bash
cd python/osa_tam
pip3 install -r requirements.txt
```

## Run

```bash
./osa_tam_analyzer.py AAPL MSFT NVDA TSLA GME AMC
./osa_tam_analyzer.py --tickers-file tickers.example.txt --log-level WARNING
./osa_tam_analyzer.py --help        # every option and its default
```

**Request spacing.** The analyzer waits `--request-delay` seconds between data downloads. The
default is 2 seconds, and the wait is counted from the start of the previous download.

- It covers every download: price history, the option expiration list, each option chain, news,
  analyst actions, the earnings calendar and short interest.
- It also applies between tickers and between retries.
- One ticker makes about 12 downloads with the default 6 option expirations, so allow about 25
  seconds per ticker. Use `--max-expirations` to download fewer chains.
- `--pause` adds extra seconds between tickers on top of that; the default is 0.
- The log ends with how many downloads were made and how long was spent waiting.

Exit status:

| Status | Meaning |
|---|---|
| 0 | Every ticker done |
| 2 | Some tickers failed (the rest are written) |
| 1 | Every ticker failed |
| 3 | Another run is still writing |
| 64 | Bad arguments |

## Output: `~/osa_data`

Set `$OSA_DATA` or `--data-dir` to use another folder.

```
~/osa_data/
  logs/
    osa_tam.log                      every run (rotates at 10 MB, 10 files kept)
    run_<stamp>.log                    one file per run
  all_stocks/
    AAPL/
      AAPL.html                        latest report, stand-alone page (desktop and mobile)
      AAPL.inc.html                    latest report, include fragment for PHP pages
      AAPL_report_<stamp>.html         report of each run (stand-alone page)
      AAPL_summary_<stamp>.csv         one row: action, targets, projection, every check
      AAPL_bars_<stamp>.csv            every bar with date/time stamps, indicators, votes, trend, action
      AAPL_options_<stamp>.csv         option contracts with gamma and gamma exposure
      AAPL_gamma_by_strike_<stamp>.csv open interest, volume and gamma exposure by strike
      AAPL_catalysts_<stamp>.csv       news, analyst actions, earnings and dividend dates
      AAPL_trend_<stamp>.png           price, indicators and forecast chart
      AAPL_gamma_<stamp>.png           options positioning chart
    summary_reports/
      all_stocks_summary.csv           newest row of every ticker, most bullish first
      all_stocks_summary.html          sortable summary, stand-alone page
      all_stocks_summary.inc.html      sortable summary, include fragment for PHP pages
      all_stocks_summary_<stamp>.csv   the tickers of each run
    css/
      osa_trend.css                    stylesheet of every report (rewritten on every run)
```

- Each run's results replace that ticker's row in `all_stocks_summary.csv`. Tickers from earlier runs
  stay listed; use `--replace-summary` to list only this run's tickers.
- Only the newest `--keep-runs` runs (default 10) are kept per ticker.
- Files are written under a temporary name and renamed, so the web pages never read a half-written
  file.
- A lock file stops two runs from writing at the same time.

## Schedule

There are examples in `deploy/`:
- cron lines: `deploy/osa_tam.cron` (one tickers file, or every watch list)
- a systemd service and timer: `deploy/osa-tam.service` and `deploy/osa-tam.timer`

## Watch lists: `automate/osa_tam_watchlists.sh`

Writes the detailed report of every watch list stock. `run_osa_tam_model.sh` calls it with `-a` (analysis only:
the watch list pages are now the swing trade plans under the profile) and `-x FILE` (extra tickers: the top 10). On
its own it also writes the older report per watch list described below. It uses
the settings of `bash/env/set_vars.sh` (`OSA_PUBLIC_REPO`, default `~/git/osa_public`; `OSAdata`,
default `~/osa_data`), like the other scripts in `automate/`.

```bash
automate/osa_tam_watchlists.sh                       # analyze, then write the reports
automate/osa_tam_watchlists.sh -n                    # dry run: list the watch lists and tickers
automate/osa_tam_watchlists.sh -r                    # only rewrite the reports from the last results
automate/osa_tam_watchlists.sh -a -x extra.txt       # detailed reports only (no per-list pages), plus extra.txt
automate/osa_tam_watchlists.sh -- --request-delay 3  # options after -- go to osa_tam_analyzer.py
```

1. **Reads** every `*.txt` file in `~/osa_data/profiles/*/watchlists`, including subfolders but
   skipping `archive` folders. In each file:
   - `# ...` comment lines and empty lines are ignored (text after `#` on a ticker line too)
   - `# NAME:` names the watch list (the file name is used when there is no `# NAME:` line)
   - a file with a `# PROC:NO` line is skipped entirely
   - a line may hold more than one ticker, separated by spaces or commas
2. **Analyzes** all the tickers in one `osa_tam_analyzer.py` run. A ticker in several watch lists
   is analyzed once. The tickers of each run are kept in
   `~/osa_data/proc/osa_tam/osa_tam_tickers_<stamp>.txt` (`osa_tam_tickers.txt` is the latest).
3. **Writes a report per watch list** to the `reports` folder of its profile:
   `~/osa_data/profiles/<profile>/reports/<file name>.html` (stand-alone page) and `.inc.html`
   (include fragment). The report is the sortable OSA TAM table of the watch list's tickers, titled
   with the `# NAME:` line. Its ticker links and stylesheet are relative paths to
   `~/osa_data/all_stocks`. Tickers that failed are listed on the page.
4. **Writes an index per reports folder**: `~/osa_data/profiles/<profile>/reports/index.html` and
   `index.inc.html` list every watch list of the profile by name. Each watch list is a collapsible
   section (Expand all / Collapse all) with its action counts, a link to its full report and a simple
   table of its tickers: action, trend, close, buy targets 1 and 2, sell targets 1 and 2, stop,
   projected trend end date and price, next earnings date and the as of date. The page shows the
   statistics of the last run.
5. **Prints run time statistics** at the end (also in the run log): start and finish times, total
   run time, the time to read the watch lists, analyze (with seconds per ticker) and write the
   reports, watch lists processed and skipped, unique, duplicate and invalid tickers, tickers
   analyzed and failed (by name) and pages written. Each run also adds a line to
   `~/osa_data/logs/osa_tam_runtimes.csv`, for tracking run times over time.

Example watch list:

```
# NAME:Space Exploration Stocks
# PROC:YES
ASTS
LUNR
RKLB
```

The script logs to `~/osa_data/logs/osa_tam_watchlists_<stamp>.log`. Exit codes: 0 done,
1 error, 2 done but some tickers or reports failed, 3 another run is busy.

To write the report of one watch list yourself:

```bash
./osa_tam_watchlist_report.py --name "Space Exploration Stocks" \
    --output ~/osa_data/profiles/openstock/reports/space.html ASTS LUNR RKLB
```

## Web site: `https://ocacore.com/stocks/tam/`

Copy `web/tam/` to the `openstock/tam` folder of the web root:

```bash
rsync -av web/tam/ user@datareel.com:/path/to/webroot/openstock/tam/
```

| URL | Shows |
|---|---|
| `/stocks/tam/` | The swing trades top 10 (on the datareel.com site from the websites repository) |
| `/stocks/tam/ticker.php?t=AAPL` | The latest AAPL report with its charts |
| `/stocks/profiles/?p=openstock&w=space&m=tam` | A watch list's swing trade plans (`watchlists.php` redirects there) |
| `/stocks/tam/file.php?f=all_stocks/AAPL/<file>.png` | A chart. Only PNG files are served; CSV files are not downloadable. |
| `/stocks/tam/data.php` | Summary rows of the top 10 stocks as JSON |

**Page layout.** `index.php` and `ticker.php` include the report fragment between the site's own
header and menus:

```
web/tam/
  inc/header.php      <html>, <head> (links css/site.css and css/osa_trend.css), header and top menu
  inc/menu_left.php   left menu: every ticker with its bullish score and action; opens <main>
  inc/footer.php      closes <main>, bottom menu and the end of the page
  css/site.css        layout of the header and menus; on phones the left menu moves above the
                      report and the top menu folds behind a Menu button
  css/osa_trend.css   report styles (the same file the analyzer writes to all_stocks/css)
  images/             the OSA icon: favicon.ico (16-64 px), osa_icon_192.png and
                      osa_icon_apple_touch.png, linked by inc/header.php
```

To use the site's own design, replace the three `inc/` files and `css/site.css`; keep the
`css/osa_trend.css` link. Every rule in `osa_trend.css` is scoped to `.osa`, so it does not change
the rest of the page, and the report layout follows the width of its container (CSS container
queries), so it fits next to a left menu as well as full width. Any other PHP page can show a report
the same way:

```php
<?php require_once __DIR__ . '/lib.php'; ?>
<!-- the page's own header and menus, with <link rel="stylesheet" href="css/osa_trend.css"> -->
<?php osa_include('all_stocks/AAPL/AAPL.inc.html'); ?>
```

When the reports are shown on pages in other folders of the site (for example a profile page
that includes a watch list index), set absolute links in `config.php`:

```php
define('OSA_TAM_URL', '/stocks/tam/');            // this folder on the web site
define('OSA_WATCHLIST_URL', '/stocks/profiles/');  // page that shows ?p=<profile>&w=<watch list>
```

Add `data-osa-theme="auto"` to `<body>` to follow the reader's dark mode setting; without it the
reports stay light. When `web/tam/css/osa_trend.css` changes, copy it from
`osa_tam/static/osa_trend.css` (a test checks they match).

The PHP pages read the files the analyzer writes in `~/osa_data`. The data stays outside the web
root.

**1. Point the pages at the data folder.** PHP does not expand `~`, so do one of these:
- set `OSA_DATA` for the web server, for example `SetEnv OSA_DATA /home/youruser/osa_data` in
  `.htaccess` or the Apache site config
- edit `config.php`

By default the pages use `osa_data` in the home folder of the user that owns `config.php`.

**2. Give the web server read access.** It needs to read `~/osa_data/all_stocks` and, for the watch
list pages, the `reports` folders of the profiles, and to traverse their parent folders:

```bash
chmod o+x ~ ~/osa_data ~/osa_data/profiles ~/osa_data/profiles/*
chmod -R o+rX ~/osa_data/all_stocks ~/osa_data/profiles/*/reports
```

The analyzer writes its files with mode 644. If `open_basedir` is set, add the data folder to it.

**3. Security.** The pages only read `.inc.html` fragments and `.png` charts that resolve, after
symbolic links, to a path inside `osa_data/all_stocks`, and the watch list fragments inside
`osa_data/profiles/<profile>/reports`. Everything else is refused, including:
- the logs
- hidden files
- `..` paths

Fragments are read as text and charts are sent with `readfile()`: a data file is shown, never run
as PHP. Links inside the reports are rewritten: charts load through `file.php` and ticker links go to
`ticker.php`. `config.php`, `lib.php` and the `inc/` templates return 404 when requested directly.

The pages also work without PHP. Open `~/osa_data/all_stocks/summary_reports/all_stocks_summary.html`
in a browser and it uses the rows embedded at the last run.

**Requirements:** PHP 7.4 or newer, with no extra extensions (`posix` is optional).

## Tests

These run offline, with no network and no API keys:

```bash
cd python/osa_tam
python3 -m unittest discover -s tests -v
```

## Modules

| Module | Purpose |
|---|---|
| `swing.py`, `swing_cli.py` | The swing trades top 10 model (on the `osa_hold` plan engine) and its command line |
| `marketdata.py` | Market data with retries and back-off. The only module that talks to the market data provider. |
| `indicators.py` | ADX, SAR, MACD, SMA 50/200, EMA 9/20, VWAP, RSI, ATR; trend votes and confirmation |
| `forecast.py` | Trend age and duration projection, action, price targets |
| `options.py` | Call/put confirmation and the gamma squeeze check |
| `catalysts.py` | News, analyst actions, earnings and ex-dividend dates |
| `squeeze.py` | Short interest pattern, short squeeze check, final squeeze-adjusted action |
| `scoring.py` | 0-100 bullish score used for ranking |
| `charts.py` | Trend and options positioning charts |
| `report_ticker.py`, `report_summary.py`, `htmlkit.py` | HTML pages |
| `storage.py` | `~/osa_data` layout, atomic writes, run lock, retention, summary merge |
| `pipeline.py`, `cli.py`, `logsetup.py` | Run orchestration, command line, logging |
