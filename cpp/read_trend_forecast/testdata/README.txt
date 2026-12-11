read_trend_forecast test data
-----------------------------
daily/      two runs of squeeze_forecast.py on 2026-10-29 (SPY AAPL TSLA NVDA AMD GME, then
            AAPL MSFT PLTR AMC: AAPL is in both runs), 1d bars
intraday/   one run of squeeze_forecast.py on 2026-10-29 (SPY QQQ TSLA), 15m bars
  Made with the last squeeze_forecast.py that wrote Bullish_Score and the HTML report
  (python/technical_analysis/examples/TREND at git ff716a7^, with trend_report.py), so the
  summary files have every column the program reads. The bar, options and gamma by strike
  CSV files are left out (the program does not read them) and the charts are 1x1 PNG
  files (only their names matter). Some files are removed on purpose so the reports cover
  the missing cases: GME has no gamma chart and AMC no catalysts CSV in daily/, QQQ has no
  forecast chart in intraday/.

edge/       hand made files written by make_edge_cases.py: quoted fields, doubled quotes and
            line breaks in quotes, a UTF-8 BOM with CRLF line ends, short rows, blank lines,
            blanks and NaN, HTML special characters, very large numbers, more than 8
            catalysts with odd URLs, the alpaca_ prefix, files with different and reordered
            columns, a ticker repeated in another case, a row with no ticker, an empty file,
            a header only file and names that are not summary file names.
            trend_report.py stops on the bad file names, and it reads the BOM as part of the
            first column name while the C++ program skips it, so edge/ is only for
            comparing two C++ builds (run_parity.sh), not for check_html_parity.sh.

trend_report.py   the last trend_report.py (git ff716a7^), the reference for
                  ../check_html_parity.sh
run_parity.sh     ./run_parity.sh NEW_BINARY REFERENCE_BINARY: runs both binaries over 51
                  input and argument cases on fresh copies of this data and compares
                  stdout, stderr, the exit code and every file written (names, bytes, modes)

Results on 2026-10-29 (DataReel 7 build against the DataReel 5.10 build of git 4b7e74c):
  run_parity.sh                   51 same, 0 different
  check_html_parity.sh daily      2 reports SAME
  check_html_parity.sh intraday   1 report SAME
One intended difference that run_parity.sh does not cover: a folder given through a
symbolic link is now read (the 5.10 build treated it as a file and warned).
