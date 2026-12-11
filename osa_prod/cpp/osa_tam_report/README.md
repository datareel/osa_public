# osa_tam_report

The OSA TAM detailed reports in C++. The Python version in osa_public's python/osa_tam stays the development version
and the reference: every output is compared with it byte for byte.

## Files

| File | What it holds |
|---|---|
| osa_tam_report.cpp | The program. Commands: `analyze` (every ticker's analysis, CSV files, report page and the all-stocks summary; osa_tam_analyzer.py) and `watchlists` (the watch list reports and the index pages of every profile). |
| tam_ind.h | The indicators, the trend votes and the trend runs, on pandas' arithmetic (Kahan rolling sums, ewm alpha 1 / (1 + com), numpy and Python rounding). |
| tam_analyze.h | The forecast, the options call / put summary, the gamma squeeze check, the short interest check, the squeeze-adjusted action and the bullish score. |
| tam_write.h | The CSV files as pandas writes them (column types, concat, round, the public frame), prune_runs and merge_summary. |
| tam_page.h | The ticker report page. |
| tam_chart.h | The two report charts in C++ (cairo + pango on osa_sip_run/sip_run_plot.h): the five panel trend chart and the options positioning chart. Piece 3b, live since the look was approved on 11/19. `OSA_TAM_CPP_CHARTS_DIR=DIR` also writes the C++ charts to DIR for reviews. |
| tam_data.h | The data of one ticker in C++: the option contracts with Unusual / Gamma / GEX, the four strikes nearest the price, the catalysts, the slope of the last 20 closes, the run order. The raw Yahoo reads go through python/osa_yahoo/ticker_serve.py (yfinance). OSA_TAM_RECORD=DIR / OSA_TAM_REPLAY=DIR record and replay those reads. |
| tam_run.h | The child process, analyze_ticker and write_summary. |
| tam_core.h | pandas' `read_csv` column types, the frame as records, `json.dumps(ensure_ascii=False)`, the htmlkit helpers. |
| tam_watchlist.h | `report_summary.render_table_page` and `watchlist.py`: the watch list reports and the index pages. |
| tam_text.h | The scripts, stylesheet, icon and site text, generated from the Python by gen_tam_text.py. Do not edit. |
| gen_tam_text.py | Writes tam_text.h from osa_public's python/osa_tam. Run it again when the Python's page text changes. |

    osa_tam_report analyze [TICKER ...] [--tickers-file FILE] [--data-dir DIR] [--interval 1d|1wk|1h|30m|15m|5m] [--period P]
                   [--adx-threshold X] [--score-threshold N] [--confirm-bars N] [--fresh-bars N] [--horizon N] [--plot-bars N]
                   [--option-days N] [--max-expirations N] [--unusual-volume N] [--bullish-pc X] [--bearish-pc X]
                   [--near-days N] [--rate X] [--news-days N] [--analyst-days N] [--keep-runs N] [--request-delay S]
                   [--retries N] [--retry-wait S] [--pause S] [--replace-summary] [--no-charts] [--log-level LEVEL]
                   [--site-url URL] [--version] [--now ...]
    osa_tam_report watchlists --manifest FILE [--run-info TEXT] [--data-dir DIR] [--now "YYYY-MM-DD HH:MM:SS"]
    osa_tam_report watchlists --name NAME --output PAGE.html [TICKER ...] [-f FILE] [--data-dir DIR] [--now ...]

The options, defaults and exit codes are osa_tam_analyzer.py's and osa_tam_watchlist_report.py's (bad arguments exit 64;
the Python's argparse exits 2 on a bad choice). Intraday bars (`--interval 1h` ...; 60 days by default, 7 for 1m) get
the session VWAP, time stamps on As_Of / Expected_End and the projected bars at the session's times of day; weekly
bars project on Fridays. The run lock is <data dir>/.osa_tam.lock: a second analyze exits 3 (osa_tam_watchlists.sh
passes it on, run_osa_tam_model.sh logs "Another TAM detailed analysis is active"). A banned word left in a public page
is logged as a WARNING (osa_tam.storage), and fails the write with OSA_PUBLIC_STRICT=1.

`automate/osa_tam_watchlists.sh` runs both, inside the TAM full run (`automate/run_osa_tam_model.sh`). There is no
Python rollback (removed 11/20).

Parity, in claude_code_docs osa_prod_parity_20261118/tam_reports:
- `wl_cmp.py`: 28 of 28 watch list pages equal on the live summary and watch lists (11/19).
- `an_cmp.py`: 229 of 229 files equal (85 on a fresh root). That covers the CSVs, pages, charts and the merged
  summary of 112 earlier tickers, for 9 tickers on Yahoo answers recorded 11/19. It also passed with made-up news
  items injected.

Parity of the 11/20 options (automate/tests/run_osa_hold_features_tests.sh, the fixtures in
automate/tests/hold_features): 1h with tuning options, 15m, 1wk, 1d default and 1d tuned with --period: 85 of 85 output
files (all but the charts) equal to the Python's on the same synthetic bars; the single watch list mode 3 of 3 cases and
its 5 usage errors equal.

Known risk: the four at-the-money contracts and the run CSV's row order come from numpy's argsort, which is not
stable. The data child gives those picks, so the C++ never reorders ties on its own.

NOTICE: Rules based estimate from public market data. It is not financial advice.
