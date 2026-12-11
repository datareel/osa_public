# legacy_readers

Python twins of the three legacy C++ readers in cpp/ (read_finviz_stocks_list, read_sar_macd_data,
read_trend_forecast): the same command line flags and the same stdout, stderr, exit codes and files, byte for byte,
on the same inputs. Standard library only. automate/top10_screener.sh and highrisk_screener.sh run
read_finviz_stocks_list.py (and read_sar_macd_data.py in their unfinished daily report tail). The C++ readers in cpp/
stay for now; osa_prod builds the same C++ (cpp/osa_legacy_readers) and checks it against these.

| File | What it is for |
|---|---|
| read_finviz_stocks_list.py | Finviz tables (finvizfinance, Finviz Elite, Elite export): top 10 lists, filters, sorts, joins, CSV / HTML |
| read_sar_macd_data.py | the SAR and MACD reports (legacy combined report, trend bar files): sorts, filters, text / CSV / HTML |
| read_trend_forecast.py | the squeeze trend forecast summaries: the ranked list, CSV, the HTML reports (--html, --html_latest) |
| tests/ | python3 -m unittest discover -s python/legacy_readers/tests -t . (from the repo root): each twin against outputs recorded from the C++ (golden/), and live against cpp/bin/<reader> when it is built |

Re-record the golden outputs from the C++ (after a C++ change): `python3 tests/test_read_finviz_stocks_list.py
--regen`, `python3 tests/test_read_sar_macd_data.py --regen`, `READ_TREND_FORECAST_REGEN=1 python3 -m unittest
python.legacy_readers.tests.test_read_trend_forecast`.
