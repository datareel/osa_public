# Open Stock trend pages for https://ocacore.com/stocks/

Web pages for the trend forecasts written by `squeeze_forecast.py` (yfinance) and
`alpaca_squeeze_forecast.py` (Alpaca Markets).

| File | Purpose |
|---|---|
| `trend_table.html` | Sortable table of the latest forecast for every ticker, most bullish first. Click any column heading to sort by it. |
| `trend_data.php` | Reads the `*squeeze_trend_forecast_summary_*.csv` files in `data/` and returns the newest row per ticker as JSON for the table. |
| `index.php` | Sends `https://ocacore.com/stocks/` to `trend_table.html`. |
| `.htaccess` | Apache only: no directory listings, a few security headers. |
| `data.htaccess` | Copied to `data/.htaccess`: no directory listing, no scripts run from `data/`, caching for charts. |

The per-run HTML reports (`data/trend_report_<stamp>.html`) are written by the Python scripts.
Each ticker in the table links to its card in the newest report.

## Site layout

```
openstock/
  index.php
  trend_table.html
  trend_data.php
  .htaccess
  data/
    .htaccess
    squeeze_trend_forecast_summary_20261014_160000.csv
    trend_report_20261014_160000.html
    AAPL_squeeze_forecast_20261014_160000.png
    AAPL_gamma_20261014_160000.png
    ...
```

## Publish a run

`--site-dir` writes the run into a local copy of the site folder. The page files are copied the
first time only; add `--update-site-files` to replace them with the versions from this folder.

```bash
cd python/technical_analysis/examples/TREND
./squeeze_forecast.py AAPL MSFT NVDA TSLA GME AMC --outdir ~/openstock_runs --site-dir ~/openstock_site --no-show
```

Then upload the site folder to the web server, for example:

```bash
rsync -av ~/openstock_site/ user@datareel.com:/path/to/webroot/openstock/
```

If the Python scripts run on the web server itself, point `--site-dir` straight at the `openstock`
folder in the web root and nothing needs uploading.

### Daily update with cron

Weekdays at 4:30 PM US Eastern (after the close), on a machine whose clock is set to Eastern time:

```
30 16 * * 1-5  cd /path/to/osa_public/python/technical_analysis/examples/TREND && ./squeeze_forecast.py AAPL MSFT NVDA TSLA --outdir /path/to/openstock_runs --site-dir /path/to/webroot/openstock --no-show >> /path/to/openstock_runs/cron.log 2>&1
```

## Requirements

- PHP 7.4 or newer on the web server (no extensions beyond the standard build).
- The `data/` folder must be readable by the web server user.
- `trend_data.php` reads at most the newest 500 summary files. Old summaries, reports and charts
  can be deleted from `data/` at any time; tickers that only appear in deleted files drop out of the table.

## Test locally

```bash
php -S localhost:8000 -t ~/openstock_site
# open http://localhost:8000/
```

## Notes

- Everything shown is a rules based estimate from public market data and is labelled as not financial advice.
- The table builds every cell as plain text, so headlines and other values from the CSV files cannot inject HTML.
- `trend_data.php?file=NAME` returns only one summary file; NAME must be one of the files in `data/`.
