read_sar_macd_data
------------------
DataReel C++ program that reads the SAR and MACD values from the per bar CSV files written
by the Python trend scripts in python/technical_analysis/examples/TREND (multi_indicator_trend.py,
trend_forecast.py, finviz_trend_forecast.py, squeeze_forecast.py, options_catalyst_forecast.py
and their alpaca/alphavantage/finviz/yfinance copies):

  <TICKER>_<name>_<YYYYMMDD_HHMMSS>.csv
    name: trend, forecast_bars, finviz_forecast_bars, squeeze_forecast_bars, ...
    columns used: Date, Time, Open, High, Low, Close, Volume, PSAR, SAR_Trend, MACD,
                  MACD_Signal, MACD_Hist, and when present RSI_14, ADX_14, Score, Trend,
                  Trend_Age, Action

For every ticker the newest file (by the stamp in its name) is used. The last bar gives
the current values. The bar history gives:
  SAR buy     last bar where SAR_Trend flipped from -1 to 1 (dots moved below price)
  SAR sell    last bar where SAR_Trend flipped from 1 to -1 (dots moved above price)
  MACD cross  last bar where MACD crossed its signal line, up or down
Days are calendar days from the signal bar to the last bar; for intraday bars the
output shows bars ago instead.

Signal: Bullish when SAR is below price and MACD is above its signal line, Bearish when
both are the other way round, Mixed otherwise.

The older combined report (sar_csv1: and macd_csv1: lines, see sar_macd_combined_report.txt)
is still read when a file without a trend CSV header is named on the command line.

Build (all the OSA C++ programs, with the DataReel 7 copy in cpp/3plibs/datareel)
  cd cpp
  cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
  cmake --build build -j            # writes cpp/bin/read_sar_macd_data

Usage
  read_sar_macd_data [args] folder|file [folder|file ...]

  CSV (with a header row) of the newest readings for every ticker in a folder:
    read_sar_macd_data ~/osa_data/trend > sar_macd.csv

  Text table, most recent SAR buy first:
    read_sar_macd_data --text --sortby=buy ~/osa_data/trend

  HTML page with a sortable, filterable table and Finviz quote links:
    read_sar_macd_data --html --quote_link --html_title="SAR and MACD Signals" \
      --html_date="-- $(date +%m/%d/%Y)" ~/osa_data/trend > sar_macd.html

  The same table without <html>/<body>, to add to another page (styles are scoped):
    read_sar_macd_data --html_fragment --sortby=buy ~/osa_data/trend >> daily_report.html

  Only SAR buy with MACD at or above its signal line, largest volume first, top 20:
    read_sar_macd_data --buy_signals --sortby=volume --top=20 --text ~/osa_data/trend

  Sort keys (--sortby): ticker (default), buy, sell, volume, change, close, macd, hist,
  rsi, adx, score. buy and sell list the most recent signal first, the numbers largest
  first; --reverse flips the order. Rows without a value always sort last.

HTML page
  - Click a column title to sort, click again to reverse; the page opens sorted by --sortby.
  - Summary tiles (Bullish, Bearish, SAR buy, SAR sell, MACD above signal) filter the table
    when clicked; the All / Bullish / Bearish / Mixed buttons and the ticker search do too.
  - Follows the light or dark setting of the browser; works on phone screens (the table
    scrolls sideways with the ticker column fixed).
  - Columns without data in any row are left out (the older combined report has no RSI,
    ADX, score, trend or change from the previous close).

Notes
  - The CSV reader handles quoted fields, doubled quotes and line breaks inside quotes.
  - Files whose header has a Ticker column (run summaries) are skipped.
  - Output is a rules based reading of public market data. It is not financial advice.
