read_trend_forecast
-------------------
DataReel C++ program that reads the trend forecast CSV files written by
python/technical_analysis/examples/TREND/squeeze_forecast.py and
alpaca_squeeze_forecast.py:

  <prefix>squeeze_trend_forecast_summary_<YYYYMMDD_HHMMSS>.csv   one row per ticker per run
  <TICKER>_<prefix>catalysts_<stamp>.csv                          used for the HTML reports
  <TICKER>_<prefix>squeeze_forecast_<stamp>.png                   used for the HTML reports
  <TICKER>_<prefix>gamma_<stamp>.png                              used for the HTML reports

Build (all the OSA C++ programs, with the DataReel 7 copy in cpp/3plibs/datareel)
  cd cpp
  cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
  cmake --build build -j            # writes cpp/bin/read_trend_forecast

Usage
  read_trend_forecast [args] [folder or summary CSV ...]      (default folder: .)

  Text ranking of the newest forecast for every ticker, most bullish first:
    read_trend_forecast ~/openstock_runs

  CSV of the same rows (all columns, plus Rank and Summary_File):
    read_trend_forecast --csv ~/openstock_runs > latest.csv

  Sort by any CSV column, ascending or descending, first N rows, every row of every run:
    read_trend_forecast --sortby=Short_Percent_Of_Float --top=10 ~/openstock_runs
    read_trend_forecast --sortby=Ticker --ascending --all ~/openstock_runs

  Rebuild each run's HTML report, byte for byte the same as trend_report.py writes:
    read_trend_forecast --html ~/openstock_runs
    read_trend_forecast --html --outdir=/path/to/webroot/openstock/data ~/openstock_runs

  One HTML report of the newest forecast for every ticker across all runs:
    read_trend_forecast --html_latest ~/openstock_runs
    read_trend_forecast --html_latest=latest.html --table_url=../trend_table.html --outdir=site/data ~/openstock_runs

  With --outdir, the chart PNG files are copied next to the reports.

Keeping the HTML in step
  The report markup, CSS and number formats copy trend_report.py. After changing either
  one, run ./check_html_parity.sh FOLDER on a folder of forecast output: it rebuilds every
  report with both programs and compares them byte for byte. trend_report.py is no longer
  in python/technical_analysis/examples/TREND; its last version is testdata/trend_report.py.
    ./check_html_parity.sh testdata/daily
    ./check_html_parity.sh testdata/intraday

Tests (testdata/, see testdata/README.txt)
  daily, intraday   real squeeze_forecast.py runs (charts replaced by 1x1 PNG files)
  edge              hand made files from make_edge_cases.py
  run_parity.sh NEW REF compares two builds (stdout, stderr, exit code, files written) over
                    51 argument and input cases, for example the DataReel 7 build against
                    a DataReel 5.10 build:
    testdata/run_parity.sh ../bin/read_trend_forecast /path/to/5.10/read_trend_forecast

Notes
  - The CSV reader handles quoted fields, doubled quotes and line breaks inside quotes.
  - Rows are matched to the newest run by the Generated column; files are read in run order.
  - Output is a rules based estimate from public market data. It is not financial advice.
